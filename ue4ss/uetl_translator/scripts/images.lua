--[[
  uetl images - texture -> OCR -> translation -> translated texture.

  This module runs inside uetl_translator.  It does three things:
    1. scans UMG widgets (Image/Border/Button) and the ComboBoxString options;
    2. writes a line to images/requests.txt for the Python side to OCR/translate;
    3. reads images/cache.lua and swaps the brushes/options for the translated version.

  The first version uses a full-size dump, because the goal is to validate the
  pipeline.  The reduced dump for triage comes later, when the scan gets big.
]]

local M = {}

local ctx = nil
local CONFIG = {
  -- Borders carry dialog text (a delete-save confirmation).  Full-screen backgrounds
  -- stay untouched: replacing one once covered the screen.
  apply_borders = true,
  border_max_cover = 0.9,
  apply_buttons = true,
  -- ComboBoxString options are text (main.lua's cache and queue), with image
  -- translation on or off; they run on the same game-thread tick.
  translate_combos = true,
  scan_interval_ms = 3500,
  min_size = 32,
  -- The Python side downscales for OCR, so the scanner no longer drops 4K+
  -- textures.  0 disables the per-texture pixel limit; the batch budget still
  -- keeps memory bounded.  The first texture in a batch is always allowed even
  -- when it alone exceeds the budget.
  max_size = 16384,
  max_scan_pixels = 0,
  max_scan_pixels_total = 128 * 1024 * 1024,
  max_dump_side = 2048,
  -- Streaming (IM9): a texture with a side of mips_min_side or more gets its full
  -- mips asked for, and is dumped mips_wait_seconds later.  The engine keeps them
  -- resident for 30 s, so an ask older than mips_keep_seconds is made again.
  mips_wait_seconds = 4,
  mips_min_side = 1024,
  mips_keep_seconds = 25,
  -- Render-target pixels one callback may draw (IM16); the first dump always goes.
  max_dump_pixels_per_tick = 16 * 1024 * 1024,
  -- A scan.now / deepscan.now with a time older than this is left from a closed game (IM21).
  trigger_max_age = 120,
  -- A targets.txt entry that failed to dump this many times is given up (IM22).
  max_target_failures = 3,
  -- A tick whose game-thread callback never ran is let go after this long (IM23).
  busy_timeout_seconds = 30,
  -- When nothing changes, the periodic apply waits up to this long between walks (IM16).
  idle_apply_max_seconds = 8,
  -- Deep scan (button "Deep scan" / images/deepscan.now): textures on screen
  -- are captured again even if a normal scan already did them, up to this
  -- side (bigger ones are reduced to it), and Python OCRs them in tiles.
  deep_dump_side = 4096,
  -- A dump draws into a render target on the game thread.  A callback tries at
  -- most this many textures (done or failed) and leaves the rest for the next
  -- one, so a big screen does not freeze the game for a whole batch.
  max_dumps_per_tick = 8,
  -- Import/apply that fails is tried again after this many seconds, at most
  -- max_retries times per texture, until the cache changes.
  retry_seconds = 30,
  max_retries = 5,
  visible_only = true,
  blend_mode = 2,
  dump_dir = nil,
  requests_path = nil,
  cache_path = nil,
  image_dir = nil,
  combo_path = nil,
}

local log = print
local dumped = {}
-- The scan in progress (IM5), normal or deep: one batch per tick until a batch
-- captures nothing and has nothing left; the Python side only reads scan.status.
-- seen: refs a deep scan already captured; tried: targets.txt entries tried in
-- this scan; total: textures captured.  nil = no scan.
local session = nil
-- targets.txt entries that failed to dump, by asset path (IM22).
local target_failures = {}
-- applied[original ref][widget key] = full name of the texture we put there.
-- The memo only holds while the widget still shows that texture (the game may
-- hand the original back), and it is dropped per ref when the cache entry changes.
local applied = {}
-- imported[original ref] = the imported texture; imported_names[its full name] =
-- the original ref.  Only textures in this set count as "ours": a transient
-- texture of the game itself (a save thumbnail, an avatar) is never touched.
local imported = {}
local imported_names = {}
-- failures[ref][what] = { count, at }: imports and setters that failed.
local failures = {}
local force_reload = false
local krl = nil
local cache = {}
local cache_version = -1
local applying = false
local failed_refs = {}
local scan_seq = 0

local B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"

local function b64encode(s)
  local out = {}
  local i, n = 1, #s
  while i <= n do
    local a = s:byte(i) or 0
    local b = s:byte(i + 1)
    local c = s:byte(i + 2)
    local i1 = math.floor(a / 4)
    local i2 = (a % 4) * 16 + (b and math.floor(b / 16) or 0)
    local i3 = b and ((b % 16) * 4 + (c and math.floor(c / 64) or 0)) or nil
    local i4 = c and (c % 64) or nil
    out[#out + 1] = B64:sub(i1 + 1, i1 + 1)
    out[#out + 1] = B64:sub(i2 + 1, i2 + 1)
    out[#out + 1] = i3 and B64:sub(i3 + 1, i3 + 1) or "="
    out[#out + 1] = i4 and B64:sub(i4 + 1, i4 + 1) or "="
    i = i + 3
  end
  return table.concat(out)
end

local function file_exists(path)
  local fh = io and io.open and io.open(path, "r")
  if fh then fh:close(); return true end
  return false
end

local function deep_scan()
  return session ~= nil and session.deep == true
end

-- A trigger holds the time it was written (uetl writes os.time-compatible
-- seconds).  ``max_age``: one older than that was left while the game was closed
-- and is dropped (IM21).  A trigger without a time (made by hand) counts.
local function take_trigger(name, max_age)
  if not CONFIG.image_dir then return false end
  local path = CONFIG.image_dir .. "/" .. name
  if not file_exists(path) then return false end
  local content = ""
  local fh = io.open(path, "r")
  if fh then
    content = fh:read("a") or ""
    fh:close()
  end
  pcall(os.remove, path)
  local stamp = tonumber(content:match("^%s*(%d+)"))
  if max_age and stamp and stamp > 1000000000 and os.time() - stamp > max_age then
    log("[img] old trigger ignored: %s (from %ds ago)", name, os.time() - stamp)
    return false
  end
  return true
end

local function images_enabled()
  return CONFIG.image_dir ~= nil and file_exists(CONFIG.image_dir .. "/enabled")
end

-- ASCII ranges spelled out: %w follows the process locale and lets bytes of
-- accented/CJK names through into file names.
local function sanitize(s)
  s = tostring(s or "texture")
  s = s:gsub("[^A-Za-z0-9_%-%.]+", "_")
  if #s > 80 then s = s:sub(1, 80) end
  return s
end

-- FNV-1a, 32 bits, over the bytes of the texture ref.
local function fnv1a32(s)
  local hash = 0x811C9DC5
  for i = 1, #s do
    hash = ((hash ~ s:byte(i)) * 0x01000193) & 0xFFFFFFFF
  end
  return hash
end

-- The id names dump/<id>.png and dst/<id>.png on the Python side, so it comes
-- from the ref and not from a counter: it is the same in every boot and two
-- textures never share it.  A deep scan captures the texture again, bigger, and
-- must not reuse the normal one.
local function dump_id(ref, name)
  return string.format("%08x%s_%s", fnv1a32(ref), deep_scan() and "_deep" or "", sanitize(name))
end

local function is_absolute(path)
  return path:match("^%a:[/\\]") ~= nil or path:sub(1, 1) == "/" or path:sub(1, 1) == "\\"
end

-- cache.lua keeps png paths relative to the images folder (the old ones were
-- absolute and still work).
local function resolve_png(png)
  png = tostring(png or "")
  if png == "" or is_absolute(png) then return png end
  return CONFIG.image_dir .. "/" .. png
end

local function retry_blocked(ref, what)
  local by_ref = failures[ref]
  local record = by_ref and by_ref[what]
  if not record then return false end
  return record.count >= CONFIG.max_retries or os.time() - record.at < CONFIG.retry_seconds
end

local function retry_note(ref, what)
  local by_ref = failures[ref]
  if not by_ref then
    by_ref = {}
    failures[ref] = by_ref
  end
  local record = by_ref[what] or { count = 0, at = 0 }
  record.count = record.count + 1
  record.at = os.time()
  by_ref[what] = record
  return record.count
end

local function retry_clear(ref, what)
  local by_ref = failures[ref]
  if by_ref then by_ref[what] = nil end
end

local function unwrap(value)
  if type(value) == "userdata" then
    local kind = nil
    pcall(function() kind = value:type() end)
    if kind == "RemoteUnrealParam" or kind == "LocalUnrealParam" then
      local ok, inner = pcall(function() return value:get() end)
      if ok then return inner end
    end
  end
  return value
end

local function valid(o)
  if not o then return false end
  o = unwrap(o)
  local ok, value = pcall(function() return o:IsValid() end)
  return ok and value == true
end

-- Full names by object address (IM16): GetFullName is a call into the engine for
-- every widget on every tick.  The cache is emptied when it grows, on every new
-- images/cache.lua and at the start of every scan, so a freed address that now
-- holds another object is not trusted for long.
local name_by_address = {}
local names_cached = 0

local function forget_names()
  name_by_address = {}
  names_cached = 0
end

local function object_address(obj)
  local address = nil
  pcall(function() address = obj:GetAddress() end)
  return address
end

local function fresh_ref(tex)
  local name = nil
  pcall(function() name = tex:GetFullName() end)
  local address = name and object_address(tex)
  if address then
    if names_cached >= 4096 then forget_names() end
    if name_by_address[address] == nil then names_cached = names_cached + 1 end
    name_by_address[address] = name
  end
  return name
end

local function texture_ref(tex)
  if not valid(tex) then return nil end
  local address = object_address(tex)
  local known = address and name_by_address[address]
  if known then return known end
  return fresh_ref(tex)
end

local function krl_obj()
  if valid(krl) then return krl end
  local ok, obj = pcall(StaticFindObject, "/Script/Engine.Default__KismetRenderingLibrary")
  if ok and valid(obj) then krl = obj end
  return krl
end

local function world_of(widget)
  local world = nil
  if widget then pcall(function() world = widget:GetWorld() end) end
  if valid(world) then return world end
  local pc = FindFirstOf("PlayerController")
  if pc then pcall(function() world = pc:GetWorld() end) end
  if valid(world) then return world end
  local w = FindFirstOf("World")
  if valid(w) then return w end
  return nil
end

local function texture_kind(tex)
  local ok, is2d = pcall(function() return tex:IsA("Texture2D") end)
  if ok and is2d then return true end
  local name = ""
  pcall(function() name = tex:GetClass():GetFName():ToString() end)
  if name:find("TextureRenderTarget") or name:find("Texture2DDynamic") then return false end
  return name:find("Texture2D") ~= nil
end

local function texture_size(tex)
  local w, h = 0, 0
  pcall(function() w = tex:Blueprint_GetSizeX() end)
  pcall(function() h = tex:Blueprint_GetSizeY() end)
  return tonumber(w) or 0, tonumber(h) or 0
end

local function write_request(id, ref, png, w, h, widget_ref)
  local fh = io and io.open and io.open(CONFIG.requests_path, "a")
  if not fh then
    log("[img] could not open %s for writing", tostring(CONFIG.requests_path))
    return false
  end
  fh:write(id, "\t", b64encode(ref), "\t", b64encode(png), "\t", tostring(w), "\t", tostring(h),
    "\t", b64encode(widget_ref or ""), "\t", deep_scan() and "deep" or "normal", "\n")
  fh:flush()
  fh:close()
  return true
end

local mips_asked = {} -- ref -> os.time() of the SetForceMipLevelsToBeResident request

local function file_size(path)
  if not file_exists(path) then return 0 end
  local fh = io.open(path, "rb")
  if not fh then return 0 end
  local size = fh:seek("end") or 0
  fh:close()
  return size
end

-- The side a texture is dumped at: reduced to the scan's limit.
local function dump_dims(w, h)
  local longest = math.max(w, h)
  local max_side = deep_scan() and CONFIG.deep_dump_side or CONFIG.max_dump_side
  if max_side and max_side > 0 and longest > max_side then
    local scale = max_side / longest
    return math.max(1, math.floor(w * scale + 0.5)), math.max(1, math.floor(h * scale + 0.5))
  end
  return w, h
end

-- IM-L4: a render target that drew nothing still exports a PNG (~49 KB at
-- 1920x1080), so "more than 512 bytes" did not tell an empty one.  The size of a
-- render target only cleared, per "WxH", is measured once and compared.
local blank_sizes = {}
-- The context kind ("pc", "widget", "world") whose render target had pixels last time.
local good_context = nil

local function blank_size(library, context_obj, dw, dh)
  local key = string.format("%dx%d", dw, dh)
  if blank_sizes[key] ~= nil then return blank_sizes[key] end
  local size = 0
  local rt = nil
  local created = pcall(function()
    rt = library:CreateRenderTarget2D(context_obj, dw, dh, 3, { R = 0, G = 0, B = 0, A = 0 }, false, false)
  end)
  if created and valid(rt) then
    local name = "_blank.png"
    local path = CONFIG.dump_dir .. "/" .. name
    pcall(os.remove, path)
    pcall(function() library:ExportRenderTarget(context_obj, rt, CONFIG.dump_dir, name) end)
    pcall(function() library:ReleaseRenderTarget2D(rt) end)
    size = file_size(path)
    pcall(os.remove, path)
  end
  blank_sizes[key] = size
  return size
end

local function looks_blank(size, blank)
  if size <= 512 then return true end
  return blank > 512 and math.abs(size - blank) <= math.max(64, blank * 0.002)
end

local function dump_texture(tex, id, widget_ref, widget, opts)
  tex = unwrap(tex)
  local probe = type(opts) == "table" and opts.probe == true
  local world = world_of(widget)
  if not valid(world) then
    log("[img] no world context for dump")
    return false
  end
  local w, h = texture_size(tex)
  if w < CONFIG.min_size or h < CONFIG.min_size or w > CONFIG.max_size or h > CONFIG.max_size then
    return false
  end
  local library = krl_obj()
  if not valid(library) then
    log("[img] KismetRenderingLibrary unavailable")
    return false
  end

  local ref = texture_ref(tex) or ""
  local dw, dh = dump_dims(w, h)
  local direct = (dw == w and dh == h)

  local function fast_export()
    local hdr_name = id .. ".hdr"
    local hdr_path = CONFIG.dump_dir .. "/" .. hdr_name
    pcall(os.remove, hdr_path)
    local hdr_ok = pcall(function()
      library:ExportTexture2D(world, tex, CONFIG.dump_dir, hdr_name)
    end)
    if not hdr_ok or not file_exists(hdr_path) then return false end
    local fh = io.open(hdr_path, "rb")
    local size = 0
    if fh then
      size = fh:seek("end") or 0
      fh:close()
    end
    if size <= 16 then return false end
    if not probe then write_request(id, ref, "dump/" .. hdr_name, w, h, widget_ref) end
    log("[img] dump HDR %s (%dx%d, %d bytes)%s", ref, w, h, size, probe and " [probe]" or "")
    return true
  end

  -- Fast path for textures that fit in the 2K work budget.  Bigger textures go
  -- through a downscaled render target so compressed/oversized textures do not
  -- have to be exported at full resolution.
  if direct and fast_export() then return true end

  -- Large UI textures may still be streaming when the scan runs.  Keeping the
  -- mips resident makes the render-target fallback draw actual pixels instead
  -- of an empty surface.
  pcall(function() tex:SetForceMipLevelsToBeResident(30, 0) end)

  local png = CONFIG.dump_dir .. "/" .. id .. ".png"

  -- Render-target fallback for compressed textures: ExportTexture2D needs the
  -- original source art, which cooked builds do not ship.  Opaque is retried
  -- after translucent because some UI atlases are fully opaque.
  local function render_export(blend, context_obj)
    local rt = nil
    local created = pcall(function()
      rt = library:CreateRenderTarget2D(context_obj, dw, dh, 3,
        { R = 0, G = 0, B = 0, A = 0 }, false, false)
    end)
    if not created or not valid(rt) then
      log("[img] CreateRenderTarget2D failed (%dx%d) ctx=%s", dw, dh, tostring(context_obj))
      return 0
    end
    local canvas_out, size_out, context_out = {}, {}, {}
    local began, begin_err = pcall(function()
      return library:BeginDrawCanvasToRenderTarget(context_obj, rt, canvas_out, size_out, context_out)
    end)
    if not began then
      -- The engine may have opened the canvas before the call raised: every
      -- Begin needs its End, or the world leaks ("Fatal world leaks detected").
      pcall(function() library:EndDrawCanvasToRenderTarget(context_obj, context_out) end)
      pcall(function() library:ReleaseRenderTarget2D(rt) end)
      log("[img] BeginDrawCanvasToRenderTarget failed ctx=%s: %s",
        tostring(context_obj), tostring(begin_err))
      return 0
    end
    local size_x, size_y = 0, 0
    pcall(function()
      local size = size_out
      if type(size) == "userdata" then size = unwrap(size) end
      if size then size_x = tonumber(size.X) or 0; size_y = tonumber(size.Y) or 0 end
    end)
    -- UE4SS often fills the out-table with a Canvas whose wrapper does not pass
    -- IsValid(), so draw whenever the pointer exists instead of giving up.
    local canvas = unwrap(canvas_out.Canvas or canvas_out.canvas)
    local drew = false
    local draw_err = ""
    if canvas ~= nil then
      drew, draw_err = pcall(function()
        canvas:K2_DrawTexture(
          tex,
          { X = 0, Y = 0 },
          { X = dw, Y = dh },
          { X = 0, Y = 0 },
          { X = 1, Y = 1 },
          { R = 1, G = 1, B = 1, A = 1 },
          blend,
          0,
          { X = 0.5, Y = 0.5 }
        )
      end)
    end
    -- Every Begin needs its End.  UE4SS fills the out-table itself
    -- (context_out = { RenderTarget = rt }).  The old code looped with ipairs
    -- over a list starting with nil, so End never ran; once Begin started to
    -- succeed (game thread) the open canvas kept the world alive and the next
    -- map change aborted with "Fatal world leaks detected".
    local ended, end_err = pcall(function()
      library:EndDrawCanvasToRenderTarget(context_obj, context_out)
    end)
    if not ended then
      ended, end_err = pcall(function()
        library:EndDrawCanvasToRenderTarget(context_obj, { RenderTarget = rt })
      end)
    end
    if not ended then log("[img] EndDrawCanvasToRenderTarget failed: %s", tostring(end_err)) end
    pcall(os.remove, png)
    pcall(function() library:ExportRenderTarget(context_obj, rt, CONFIG.dump_dir, id .. ".png") end)
    pcall(function() library:ReleaseRenderTarget2D(rt) end)
    local size = file_size(png)
    log("[img] rt %s ctx=%s blend=%d canvas=%s size=%.0fx%.0f drew=%s %dx%d -> %d bytes %s",
      ref, tostring(context_obj), blend, tostring(canvas ~= nil), size_x, size_y,
      tostring(drew), dw, dh, size, drew and "" or tostring(draw_err))
    return size
  end

  -- The engine resolves the world from the context object; a PlayerController or
  -- the widget itself works in games where passing UWorld straight returns an
  -- empty canvas.
  -- The kind that worked last time goes first.
  local contexts = {}
  local pc = nil
  pcall(function() pc = FindFirstOf("PlayerController") end)
  if valid(pc) then contexts[#contexts + 1] = { kind = "pc", obj = pc } end
  if valid(widget) then contexts[#contexts + 1] = { kind = "widget", obj = widget } end
  if valid(world) then contexts[#contexts + 1] = { kind = "world", obj = world } end
  for index, context in ipairs(contexts) do
    if context.kind == good_context and index > 1 then
      table.remove(contexts, index)
      table.insert(contexts, 1, context)
      break
    end
  end

  local size, blank, empty = 0, 0, true
  for _, context in ipairs(contexts) do
    blank = blank_size(library, context.obj, dw, dh)
    size = render_export(CONFIG.blend_mode, context.obj)
    if looks_blank(size, blank) and CONFIG.blend_mode ~= 0 then
      size = render_export(0, context.obj)
    end
    if not looks_blank(size, blank) then
      empty = false
      good_context = context.kind
      break
    end
  end
  if empty then
    log("[img] empty render target: %s (%dx%d)", ref, dw, dh)
    pcall(os.remove, png)
    if not direct then return fast_export() end
    return false
  end

  if not probe then write_request(id, ref, "dump/" .. id .. ".png", w, h, widget_ref) end
  log("[img] dump %s (%dx%d -> %dx%d, %d bytes) -> %s%s", ref, w, h, dw, dh, size, png,
    probe and " [probe]" or "")
  return true
end

local function consider(tex, widget, budget)
  tex = unwrap(tex)
  if not valid(tex) or not texture_kind(tex) then return false end
  if budget and budget.stop then return false end
  if CONFIG.visible_only then
    local visible = nil
    pcall(function() visible = widget:IsVisible() end)
    if visible == false then return false end
  end
  local ref = texture_ref(tex) or ""
  if ref == "" then return false end
  -- Transient textures (ours, a save thumbnail) are never dumped; their names
  -- change all the time, so they are not remembered either (IM-L8).
  if ref:find("/Engine/Transient", 1, true) then return false end
  if deep_scan() then
    -- A deep scan retries everything on screen once, done or failed before.
    if session.seen[ref] then return false end
  elseif dumped[ref] or failed_refs[ref] then
    return false
  end
  local w, h = texture_size(tex)
  if w < CONFIG.min_size or h < CONFIG.min_size or w > CONFIG.max_size or h > CONFIG.max_size then
    log("[img] skip size: %s (%dx%d, min=%d max=%d)",
      ref, w, h, CONFIG.min_size, CONFIG.max_size)
    dumped[ref] = true
    return false
  end
  if CONFIG.max_scan_pixels and CONFIG.max_scan_pixels > 0
      and w * h > CONFIG.max_scan_pixels then
    log("[img] skip pixels: %s (%dx%d)", ref, w, h)
    dumped[ref] = true
    return false
  end
  if budget and CONFIG.max_scan_pixels_total and CONFIG.max_scan_pixels_total > 0
      and budget.count > 0
      and budget.pixels + w * h > CONFIG.max_scan_pixels_total then
    budget.more = true
    return false
  end
  local dw, dh = dump_dims(w, h)
  if budget and budget.attempts > 0
      and (budget.attempts >= CONFIG.max_dumps_per_tick
        or (CONFIG.max_dump_pixels_per_tick and CONFIG.max_dump_pixels_per_tick > 0
          and budget.dump_pixels + dw * dh > CONFIG.max_dump_pixels_per_tick)) then
    -- A real candidate is left for the next callback (failed dumps count too).
    -- The limit is in dumps and in render-target pixels (IM16): eight 4096x4096
    -- dumps of a deep scan in one callback froze the game.
    budget.stop = true
    budget.more = true
    return false
  end
  -- Big textures are streamed: at scan time only a low mip is resident, and a
  -- dump made now is the blurred mip (OCR finds nothing).  The full mips are
  -- asked for, the texture waits mips_wait_seconds for a later batch (the scan
  -- reports "more", so it comes).  Decided by the texture's size, not by the
  -- scan's limit (IM9); the engine keeps the mips 30 s, so an older ask is made again.
  if CONFIG.mips_min_side and math.max(w, h) >= CONFIG.mips_min_side then
    local now = os.time()
    local asked = mips_asked[ref]
    if not asked or now - asked > CONFIG.mips_keep_seconds then
      pcall(function() tex:SetForceMipLevelsToBeResident(30, 0) end)
      mips_asked[ref] = now
      log("[img] mips requested (%dx%d), dump in %ds: %s", w, h, CONFIG.mips_wait_seconds, ref)
      if budget then budget.more = true end
      return false
    end
    if now - asked < CONFIG.mips_wait_seconds then
      if budget then budget.more = true end
      return false
    end
  end
  local widget_ref = ""
  pcall(function() widget_ref = widget:GetFullName() end)
  local name = ""
  pcall(function() name = tex:GetFName():ToString() end)
  if name == "" then
    pcall(function() name = ref:match("([^%.]+)$") or ref end)
  end
  local id = dump_id(ref, name)
  if budget then
    budget.attempts = budget.attempts + 1
    budget.dump_pixels = budget.dump_pixels + dw * dh
  end
  if deep_scan() then session.seen[ref] = true end
  if dump_texture(tex, id, widget_ref, widget) then
    if budget then
      budget.count = budget.count + 1
      budget.pixels = budget.pixels + w * h
    end
    dumped[ref] = true
    failed_refs[ref] = nil
    return true
  end
  failed_refs[ref] = true
  return false
end

local function visible_widget(widget)
  local visible = nil
  pcall(function() visible = widget:IsVisible() end)
  return visible ~= false
end

local function brush_refs(brush)
  local ref, mat = "", ""
  if not brush then return ref, mat end
  pcall(function()
    local tex = brush.ResourceObject
    if valid(tex) then ref = tex:GetFullName() end
  end)
  pcall(function()
    local material = brush.Material
    if valid(material) then mat = material:GetFullName() end
  end)
  return ref, mat
end

local function ftext_to_string(value)
  value = unwrap(value)
  if value == nil then return "" end
  if type(value) == "string" then return value end
  if type(value) ~= "userdata" then return tostring(value) end
  local ok, text = pcall(function() return value:ToString() end)
  if ok and type(text) == "string" then return text end
  local lib = StaticFindObject("/Script/Engine.Default__KismetTextLibrary")
  if valid(lib) then
    local ok2, result = pcall(function() return lib:Conv_TextToString(value) end)
    if ok2 and result then
      result = unwrap(result)
      if type(result) == "string" then return result end
      local ok3, text2 = pcall(function() return result:ToString() end)
      if ok3 and type(text2) == "string" then return text2 end
    end
  end
  return ""
end

local function diagnose_visible()
  -- Lines are collected and logged at once: the log opens the file per call.
  local lines = { "[diag-img] visible widgets:" }
  local images = FindAllOf("Image")
  if images then
    for _, img in pairs(images) do
      if visible_widget(img) then
        local ref, mat = "", ""
        pcall(function() ref, mat = brush_refs(img.Brush) end)
        local name = "?"
        pcall(function() name = img:GetFullName() end)
        local w, h = 0, 0
        pcall(function()
          local tex = img.Brush.ResourceObject
          if valid(tex) then w, h = texture_size(tex) end
        end)
        lines[#lines + 1] = string.format("[diag-img] Image %s ref=%s material=%s size=%sx%s",
          tostring(name), tostring(ref), tostring(mat), tostring(w), tostring(h))
      end
    end
  end
  local borders = FindAllOf("Border")
  if borders then
    for _, border in pairs(borders) do
      if visible_widget(border) then
        local ref, mat = "", ""
        pcall(function() ref, mat = brush_refs(border.Background) end)
        local name = "?"
        pcall(function() name = border:GetFullName() end)
        lines[#lines + 1] = string.format("[diag-img] Border %s ref=%s material=%s",
          tostring(name), tostring(ref), tostring(mat))
      end
    end
  end
  local texts = FindAllOf("TextBlock")
  if texts then
    for _, text in pairs(texts) do
      if visible_widget(text) then
        local value = ""
        pcall(function()
          value = ftext_to_string(text:GetPropertyValue("Text"))
        end)
        if value ~= "" then
          local name = "?"
          pcall(function() name = text:GetFullName() end)
          lines[#lines + 1] = string.format("[diag-img] TextBlock %s text=%s", tostring(name), tostring(value))
        end
      end
    end
  end
  log("%s", table.concat(lines, "\n"))
end

local function scan_targets(budget)
  local path = CONFIG.image_dir and (CONFIG.image_dir .. "/targets.txt")
  if not path or not file_exists(path) then return end
  local fh = io.open(path, "r")
  if not fh then return end
  local assets = {}
  for line in fh:lines() do
    local asset = line:gsub("^%s+", ""):gsub("%s+$", "")
    if asset ~= "" then assets[#assets + 1] = asset end
  end
  fh:close()
  for _, asset in ipairs(assets) do
    if budget.stop then return end
    -- Once per scan; a target that failed max_target_failures times is given up
    -- (IM22: eight of them kept every scan at "count=0, more=1" for good).
    local failures_so_far = target_failures[asset] or 0
    if not (session and session.tried[asset]) and failures_so_far < CONFIG.max_target_failures then
      local tex = nil
      pcall(function() tex = StaticFindObject(asset) end)
      if valid(tex) then
        local tref = texture_ref(tex)
        -- A failed dump is tried again in the next scan, not blacklisted for the boot.
        if tref then failed_refs[tref] = nil end
        local before = budget.attempts
        local done = consider(tex, nil, budget)
        if done then
          target_failures[asset] = nil
        elseif budget.attempts > before then
          target_failures[asset] = failures_so_far + 1
          if failures_so_far + 1 >= CONFIG.max_target_failures then
            log("[img] target given up after %d failures: %s", failures_so_far + 1, asset)
          end
        end
        if session and (done or budget.attempts > before) then session.tried[asset] = true end
      else
        if session then session.tried[asset] = true end
        log("[img] target not found: %s", asset)
      end
    end
  end
end

-- ``more``: this callback stopped at its limit with textures left, so a status
-- with count 0 does not mean the scan is over.
local function write_scan_status(count, more)
  if not CONFIG.image_dir then return end
  scan_seq = scan_seq + 1
  local path = CONFIG.image_dir .. "/scan.status"
  local fh = io.open(path, "w")
  if fh then
    -- The clock keeps ids unique across game restarts (scan_seq starts at 1
    -- every boot); uetl compares ids to know a scan answered.
    local id = os.time() * 1000 + (scan_seq % 1000)
    fh:write(string.format("id=%d\ncount=%d\ndeep=%d\nmore=%d\n", id, count, deep_scan() and 1 or 0,
      more and 1 or 0))
    fh:close()
  end
end

-- Widgets that keep pictures in a WidgetStyle struct (like Button) but have no
-- SetStyle: the Slate widget points at the UObject's own WidgetStyle, so the
-- whole struct is written back as a table.  The brush fields are not listed by
-- hand: every SlateBrush property of the style struct counts.
local STYLED_WIDGETS = {
  CheckBox = "/Script/SlateCore.CheckBoxStyle",
  Slider = "/Script/SlateCore.SliderStyle",
}
local styled_brushes = {}

local function brush_field_names(class_name)
  local known = styled_brushes[class_name]
  if known then return known end
  local names = {}
  -- Reflection can fail on a game's own build (IM6): no fields, not a broken scan.
  local ok, err = pcall(function()
    local ustruct = StaticFindObject(STYLED_WIDGETS[class_name])
    local current = valid(ustruct) and ustruct or nil
    while current and valid(current) do
      current:ForEachProperty(function(prop)
        local cls = prop:GetClass():GetFName():ToString()
        if cls == "StructProperty" and prop:GetStruct():GetFName():ToString() == "SlateBrush" then
          names[#names + 1] = prop:GetFName():ToString()
        end
      end)
      local sok, super = pcall(function() return current:GetSuperStruct() end)
      current = sok and super or nil
    end
  end)
  if not ok then
    log("[img] fields of %s unreadable: %s", class_name, tostring(err))
    names = {}
  end
  styled_brushes[class_name] = names
  return names
end

local BUTTON_STATES = { "Normal", "Hovered", "Pressed", "Disabled" }

-- Every widget of a class, each in its own pcall (IM6): one widget with a broken
-- brush used to abort the whole scan or apply, and the scan wrote no status.
-- ``fn`` returns "stop" to end the walk.  An error is logged once per class per
-- pass (``errors``).  ``seen``, when given, collects the widget keys walked.
local function widget_key(widget)
  local address = object_address(widget)
  return tostring(address or widget)
end

local function each_widget(class_name, fn, errors, seen)
  local ok, widgets = pcall(FindAllOf, class_name)
  if not ok or not widgets then return end
  for _, widget in pairs(widgets) do
    if seen then seen[widget_key(widget)] = true end
    local wok, result = pcall(fn, widget)
    if not wok then
      if errors and not errors[class_name] then
        errors[class_name] = true
        log("[img] %s: faulty widget skipped: %s", class_name, tostring(result))
      end
    elseif result == "stop" then
      return
    end
  end
end

-- The textures of a style struct (Button, CheckBox, Slider): each one considered once.
local function scan_style_brushes(widget, fields, budget)
  local style = widget.WidgetStyle
  if not style then return end
  local seen = {}
  for _, field in ipairs(fields) do
    if budget.stop then return "stop" end
    local brush = style[field]
    local tex = brush and brush.ResourceObject or nil
    local ref = valid(tex) and texture_ref(tex) or nil
    if ref and not seen[ref] then
      seen[ref] = true
      consider(tex, widget, budget)
    end
  end
  if budget.stop then return "stop" end
end

-- One batch of the scan.  Returns how many textures it captured and whether more are left.
-- scan.status is always written, even when a widget or the walk fails.
local function scan_batch()
  if not images_enabled() then return 0, false end
  local budget = { count = 0, pixels = 0, dump_pixels = 0, attempts = 0, stop = false, more = false }
  local errors = {}
  local ok, err = pcall(function()
    -- Explicit asset paths from images/targets.txt come first so textures that
    -- are not on screen (or that live behind a material) can still be dumped.
    scan_targets(budget)
    -- Buttons first: tab/back/quit labels usually live in FButtonStyle brushes, and
    -- the scan cap could otherwise be spent on the larger UImage backgrounds.
    if CONFIG.apply_buttons and not budget.stop then
      each_widget("Button", function(button)
        return scan_style_brushes(button, BUTTON_STATES, budget)
      end, errors)
    end
    if not budget.stop then
      each_widget("Image", function(img)
        if budget.stop then return "stop" end
        local brush = img.Brush
        consider(brush and brush.ResourceObject or nil, img, budget)
      end, errors)
    end
    for class_name in pairs(STYLED_WIDGETS) do
      if budget.stop then break end
      local fields = brush_field_names(class_name)
      each_widget(class_name, function(widget)
        return scan_style_brushes(widget, fields, budget)
      end, errors)
    end
    if not budget.stop then
      each_widget("Border", function(border)
        if budget.stop then return "stop" end
        local brush = border.Background
        consider(brush and brush.ResourceObject or nil, border, budget)
      end, errors)
    end
  end)
  if not ok then log("[img] scan failed: %s", tostring(err)) end
  write_scan_status(budget.count, budget.more)
  if budget.count > 0 then log("[img] scan: %d new texture(s)", budget.count) end
  return budget.count, budget.more
end

-- IM5: a scan is a session in the mod.  scan.now (or the scan key) starts one,
-- and every tick runs one batch until a batch is not cut by a limit; before, the next batch waited for uetl to ask, which happened only
-- between its OCR passes (minutes on a screen of 40 textures) or never.
local function start_scan(deep)
  if session and session.deep and not deep then return end  -- a deep scan covers it
  if session and session.deep == deep then return end        -- already running
  session = { deep = deep, seen = {}, tried = {}, total = 0 }
  forget_names()
  if deep then
    log("[img] deep scan: recapturing the current screen (up to %d px)", CONFIG.deep_dump_side)
  end
end

local function scan_step()
  if not session then return false end
  local captured, more = scan_batch()
  if not session then return true end
  session.total = session.total + captured
  -- A batch not cut by a limit (more = false) went through every widget: the
  -- scan is over, whatever it captured.  scan.status says so with more=0.
  if not more then
    local deep, total = session.deep, session.total
    session = nil
    log("[img] %s: finished (%d texture(s))", deep and "deep scan" or "scan", total)
    -- The visible widgets go to the log only when the whole scan found nothing (IM16).
    if total == 0 then pcall(diagnose_visible) end
    -- Mips asks long expired are forgotten (IM-L8).
    local now = os.time()
    for ref, at in pairs(mips_asked) do
      if now - at > 2 * CONFIG.mips_keep_seconds then mips_asked[ref] = nil end
    end
  end
  return true
end

local function fstring(value, depth)
  depth = depth or 0
  if type(value) == "string" then return value end
  if value == nil or depth > 4 then return tostring(value) end
  local kind = nil
  pcall(function() kind = value:type() end)
  if kind == "FString" then
    local ok, text = pcall(function() return value:ToString() end)
    if ok and type(text) == "string" then return text end
  end
  local ok, inner = pcall(function() return value:get() end)
  if ok and inner ~= nil and inner ~= value then
    return fstring(inner, depth + 1)
  end
  return tostring(value)
end

-- Options of one game: the profile's combo_text, written by uetl to
-- images/combo.lua ("-- version N" first line, then a table).  Read again when
-- the version changes, so editing the profile needs no game restart.
local extra_combo = {}
local combo_version = -1

local function load_combos()
  if not CONFIG.combo_path then return end
  if not file_exists(CONFIG.combo_path) then
    if combo_version ~= -1 then extra_combo, combo_version = {}, -1 end
    return
  end
  local fh = io.open(CONFIG.combo_path, "r")
  if not fh then return end
  local header = fh:read("l") or ""
  fh:close()
  local version = tonumber(header:match("^%-%-%s*version%s*(%d+)")) or 0
  if version == combo_version then return end
  local chunk = loadfile(CONFIG.combo_path)
  local ok, value = false, nil
  if chunk then ok, value = pcall(chunk) end
  extra_combo = (ok and type(value) == "table") and value or {}
  combo_version = version
  log("[img] game combos reloaded: v%d", version)
end

-- An option's translation: the profile's combo_text first (a fix by hand), then
-- the text translations (cache.lua, in the profile's target language; main.lua
-- queues what is missing for the AI).  No answer: the option stays as it is.
local function translate_combo_text(text)
  if not CONFIG.translate_combos then return text end
  local fixed = extra_combo[text]
  if fixed then return fixed end
  if ctx and ctx.translate_option then
    local ok, translated = pcall(ctx.translate_option, text)
    if ok and type(translated) == "string" and translated ~= "" then return translated end
  end
  return text
end

-- What each combo showed after our last rewrite, and the game's options behind
-- it.  The translations can arrive later (or be fixed in the Texts tab), so the
-- next pass has to start from the game's options, not from what we wrote.  When
-- the combo no longer shows our list, the game filled it again: start over.
local combo_state = {}

local function same_list(a, b)
  if not a or not b or #a ~= #b then return false end
  for i = 1, #a do
    if a[i] ~= b[i] then return false end
  end
  return true
end

local function combo_key(combo)
  local address = nil
  pcall(function() address = combo:GetAddress() end)
  local name = ""
  if address == nil then pcall(function() name = combo:GetFullName() end) end
  return tostring(address or name)
end

-- The game reads the combo back (GetSelectedOption == "..."): this gives the original
-- to whoever reads through reflection/Blueprint, and takes the original back to the shown
-- text when the game passes it as an argument.  The mod itself (apply_combos) sees the real one.
local reading_internal = false

local function combo_state_of(ctx)
  if reading_internal then return nil end
  local ok, self = pcall(function() return ctx:get() end)
  if not ok or not self then return nil end
  local key = nil
  if not pcall(function() key = combo_key(self) end) then return nil end
  return combo_state[key]
end

local function index_of(list, value)
  for i = 1, #list do
    if list[i] == value then return i end
  end
  return nil
end

-- Post-hook of GetSelectedOption/GetOptionAtIndex: the post-hook receives (ctx, return value,
-- parameters...); as seen in the game, the return value comes right after the context.
local function combo_read_post(ctx, ret)
  local ok, res = pcall(function()
    local state = combo_state_of(ctx)
    if not state then return nil end
    local shown = fstring(ret)
    local i = index_of(state.shown, shown)
    if i and state.originals[i] ~= shown then return state.originals[i] end
    return nil
  end)
  if ok then return res end
  return nil
end

-- Pre-hook of FindOptionIndex/SetSelectedOption: the game passes the original.
local function combo_arg_pre(ctx, param)
  pcall(function()
    local state = combo_state_of(ctx)
    if not state or param == nil then return end
    local original = fstring(param)
    local i = index_of(state.originals, original)
    if i and state.shown[i] ~= original then param:set(state.shown[i]) end
  end)
end

local COMBO_READ_HOOKS = {
  { "/Script/UMG.ComboBoxString:GetSelectedOption", nil, combo_read_post },
  { "/Script/UMG.ComboBoxString:GetOptionAtIndex", nil, combo_read_post },
  { "/Script/UMG.ComboBoxString:FindOptionIndex", combo_arg_pre, nil },
  { "/Script/UMG.ComboBoxString:SetSelectedOption", combo_arg_pre, nil },
}

local function install_combo_hooks()
  for _, spec in ipairs(COMBO_READ_HOOKS) do
    local ok, err = pcall(function()
      RegisterHook(spec[1], spec[2] or function() end, spec[3] or function() end)
    end)
    if not ok then log("[img] combo hook unavailable: %s (%s)", spec[1], tostring(err)) end
  end
end

local function apply_combos_inner()
  load_combos()
  local combos = FindAllOf("ComboBoxString") or {}
  local changed = 0
  local seen = {}
  for _, combo in pairs(combos) do
    local name = ""
    pcall(function() name = combo:GetFullName() end)
    pcall(function() seen[combo_key(combo)] = true end)
    local ok, err = pcall(function()
      local count = combo:GetOptionCount()
      if count <= 0 then return end
      local selected = fstring(combo:GetSelectedOption())
      -- The /Game/... widgets are the template/CDO; only the live widget holds
      -- the current value.  Touching the template clears its selection for nothing.
      if selected == "" and name:find("/Game/", 1, true)
          and not name:find("/Engine/Transient", 1, true) then
        return
      end
      local shown = {}
      local selected_index = -1
      for index = 0, count - 1 do
        local option = fstring(combo:GetOptionAtIndex(index))
        shown[#shown + 1] = option
        if selected_index < 0 and option == selected then selected_index = index end
      end
      local address = nil
      pcall(function() address = combo:GetAddress() end)
      local key = tostring(address or name)
      local state = combo_state[key]
      local originals = (state and same_list(shown, state.shown)) and state.originals or shown
      -- The game finds an option by its text, and "Low" and "low" are the same text to it: of two
      -- options with one translation, the first would get chosen.  A space at the end tells them apart,
      -- never on an option that stays as the game wrote it.
      local options, taken = {}, {}
      for i, option in ipairs(originals) do
        options[i] = translate_combo_text(option)
        if options[i] == option then taken[option:lower()] = option end
      end
      for i, option in ipairs(originals) do
        local text = options[i]
        if text ~= option then
          while taken[text:lower()] and taken[text:lower()] ~= option do text = text .. " " end
          taken[text:lower()] = option
          options[i] = text
        end
      end
      local open = false
      if not same_list(options, shown) then
        -- Filling the list again closes it under the player's pointer: wait for it to be closed.
        pcall(function() open = combo:IsOpen() == true end)
      end
      combo_state[key] = { shown = open and shown or options, originals = originals }
      if open or same_list(options, shown) then return end
      combo:ClearOptions()
      for _, option in ipairs(options) do combo:AddOption(option) end
      local new_selected = selected_index >= 0 and options[selected_index + 1] or translate_combo_text(selected)
      combo:SetSelectedOption(new_selected)
      changed = changed + 1
      log("[img] combo %s: %s -> %s", name, selected, new_selected)
    end)
    if not ok then log("[img] combo failed %s: %s", name, tostring(err)) end
  end
  -- Combos that no longer exist are forgotten (IM-L8).
  for key in pairs(combo_state) do
    if not seen[key] then combo_state[key] = nil end
  end
  return changed
end

local function apply_combos()
  reading_internal = true
  local ok, res = pcall(apply_combos_inner)
  reading_internal = false
  -- Switched off: a list that got its own options back is forgotten.  One the player has open still
  -- shows the translation: it stays, and the next pass tries again.
  if not CONFIG.translate_combos then
    for key, state in pairs(combo_state) do
      if same_list(state.shown, state.originals) then combo_state[key] = nil end
    end
  end
  if not ok then error(res, 0) end
  return res
end

-- A texture entry changed (new PNG, or gone) when its stamp or path differs.
local function entry_changed(old, new)
  return new == nil or new.stamp ~= old.stamp or new.png ~= old.png
end

local function load_cache()
  if not CONFIG.cache_path or not file_exists(CONFIG.cache_path) then return end
  local fh = io.open(CONFIG.cache_path, "r")
  if not fh then return end
  local header = fh:read("l") or ""
  fh:close()
  local version = tonumber(header:match("^%-%-%s*version%s*(%d+)")) or 0
  if version == cache_version and not force_reload then return false end
  local chunk = loadfile(CONFIG.cache_path)
  if not chunk then return false end
  local ok, table_value = pcall(chunk)
  if not ok or type(table_value) ~= "table" then return false end
  forget_names()
  local fresh = table_value.textures or {}
  if force_reload then
    -- F9, apply.now: redo everything on purpose.
    applied, imported, failures = {}, {}, {}
  else
    -- A new cache version rewrites the file for any entry; only the entries
    -- whose PNG changed (stamp) or that left the cache are imported again.
    for ref, old in pairs(cache) do
      if entry_changed(old, fresh[ref]) then
        applied[ref] = nil
        imported[ref] = nil
        failures[ref] = nil
      end
    end
  end
  -- Textures we imported for refs that left the cache are not ours to track.
  for name, ref in pairs(imported_names) do
    if not fresh[ref] then imported_names[name] = nil end
  end
  cache = fresh
  cache_version = version
  force_reload = false
  log("[img] cache reloaded: v%d", version)
  return true
end

local function request_reload()
  force_reload = true
end

local function import_texture(world, png)
  local library = krl_obj()
  if not valid(library) or not valid(world) or not png or png == "" then return nil end
  local tex = nil
  local ok = pcall(function() tex = library:ImportFileAsTexture2D(world, png) end)
  if ok and valid(tex) then return tex end
  return nil
end

-- The imported texture of a ref.  A failed import is remembered: it is tried
-- again every retry_seconds, at most max_retries times, until the cache changes
-- (a deleted PNG or a moved game folder used to be retried on every tick).
local function import_for_ref(ref, entry, world)
  local new_tex = imported[ref]
  if valid(new_tex) then return new_tex end
  if retry_blocked(ref, "import") then return nil end
  new_tex = import_texture(world, resolve_png(entry.png))
  if valid(new_tex) then
    imported[ref] = new_tex
    local name = fresh_ref(new_tex)  -- a new object: never a cached name
    if name then imported_names[name] = ref end
    retry_clear(ref, "import")
    return new_tex
  end
  local tries = retry_note(ref, "import")
  log("[img] import failed: %s (attempt %d/%d)", tostring(entry.png), tries, CONFIG.max_retries)
  if tries >= CONFIG.max_retries then
    log("[img] gave up importing %s until the cache changes", tostring(entry.png))
  end
  return nil
end

-- Is the widget still showing the texture we put there?  (``true`` is the memo
-- of a texture whose name could not be read: it counts as ours for good.)
local function already_applied(memo, key, tex)
  local previous = memo[key]
  if not previous then return false end
  if previous == true or texture_ref(tex) == previous then return true end
  memo[key] = nil  -- the game put another texture there (slide, new brush)
  return false
end

local function memo_for(ref)
  local memo = applied[ref]
  if not memo then
    memo = {}
    applied[ref] = memo
  end
  return memo
end

local function apply_one(widget, tex, entry, kind, original_ref)
  tex = unwrap(tex)
  if not valid(widget) or not valid(tex) or not entry or not entry.png then return false end
  local ref = original_ref
  if not ref or ref == "" then ref = texture_ref(tex) end
  if not ref or ref == "" then return false end
  local wkey = widget_key(widget)
  local memo = memo_for(ref)
  if already_applied(memo, wkey, tex) then return false end
  if retry_blocked(ref, "set|" .. wkey) then return false end
  local new_tex = import_for_ref(ref, entry, world_of(widget))
  if not new_tex then return false end
  local set_ok
  if kind == "border" then
    set_ok = pcall(function() widget:SetBrushFromTexture(new_tex) end)
  else
    set_ok = pcall(function() widget:SetBrushResourceObject(new_tex) end)
    if not set_ok then
      set_ok = pcall(function() widget:SetBrushFromTexture(new_tex, false) end)
    end
  end
  if not set_ok then
    local tries = retry_note(ref, "set|" .. wkey)
    log("[img] applying failed: %s (attempt %d/%d)", ref, tries, CONFIG.max_retries)
    return false
  end
  retry_clear(ref, "set|" .. wkey)
  memo[wkey] = texture_ref(new_tex) or true
  log("[img] applied %s", ref)
  return true
end

-- The screen in UMG units (IM-L8): the viewport size over its DPI scale, read
-- once per apply pass; 1920x1080 when the engine does not say.
local screen_w, screen_h = 1920, 1080

local function read_screen_size()
  screen_w, screen_h = 1920, 1080
  pcall(function()
    local lib = StaticFindObject("/Script/UMG.Default__WidgetLayoutLibrary")
    if not valid(lib) then return end
    local world = world_of(nil)
    if not valid(world) then return end
    local size = unwrap(lib:GetViewportSize(world))
    local scale = tonumber(unwrap(lib:GetViewportScale(world))) or 1
    local x, y = tonumber(size.X) or 0, tonumber(size.Y) or 0
    if scale <= 0 then scale = 1 end
    if x > 0 and y > 0 then screen_w, screen_h = x / scale, y / scale end
  end)
end

local function covers_screen(entry)
  local w, h = tonumber(entry.w) or 0, tonumber(entry.h) or 0
  local limit = CONFIG.border_max_cover or 0.9
  return w >= screen_w * limit and h >= screen_h * limit
end

-- The cache entry for what a widget shows now.  Besides the original texture,
-- a texture the mod imported leads back to its original; any other transient
-- texture (a save thumbnail, an avatar) is the game's own and stays alone.
local function entry_for(tex)
  local current_ref = texture_ref(tex)
  if not current_ref or current_ref == "" then return nil, nil end
  local entry = cache[current_ref]
  if entry then return entry, current_ref end
  local origin = imported_names[current_ref]
  if origin then return cache[origin], origin end
  return nil, nil
end

local function apply_to_widget(widget, kind)
  local ok, brush = pcall(function()
    return kind == "border" and widget.Background or widget.Brush
  end)
  local tex = ok and brush and brush.ResourceObject or nil
  if not valid(tex) then return false end
  local entry, original_ref = entry_for(tex)
  if not entry then return false end
  if kind == "border" and covers_screen(entry) then return false end
  return apply_one(widget, tex, entry, kind, original_ref)
end

-- A button style as plain Lua tables, read through reflection.
-- Slate caches a render handle inside each FSlateBrush the first time it draws
-- it, and that handle is not a reflected property: changing ResourceObject in
-- place and calling SetStyle with the same struct copies the old handle, so the
-- button keeps drawing the old picture (only a state never drawn yet, such as
-- Hovered, showed the translation).  Given a table, UE4SS builds the SetStyle
-- parameter from scratch, so every brush starts with an empty handle.
-- Every nested struct must be a table too: a UE4SS struct object inside the
-- table crashed the game.  Fields of parent structs count (FSlateBrush.ImageSize
-- is a type whose X and Y live in FVector2f).
local PLAIN_PROPERTY = {
  BoolProperty = true, ByteProperty = true, EnumProperty = true, IntProperty = true,
  Int8Property = true, Int16Property = true, Int64Property = true, UInt16Property = true,
  UInt32Property = true, UInt64Property = true, FloatProperty = true, DoubleProperty = true,
  NameProperty = true, ObjectProperty = true, StructProperty = true,
}
local button_style_type = nil
local button_table_warned = false

local function struct_to_table(ustruct, value)
  local result = {}
  local current = ustruct
  while current and valid(current) do
    local problem = nil
    current:ForEachProperty(function(prop)
      if problem then return end
      local name = prop:GetFName():ToString()
      local cls = prop:GetClass():GetFName():ToString()
      if not PLAIN_PROPERTY[cls] then
        problem = string.format("field %s (%s)", name, cls)
        return
      end
      local v = value[name]
      if cls == "StructProperty" then v = struct_to_table(prop:GetStruct(), v) end
      result[name] = v
    end)
    if problem then error(problem) end
    local ok, super = pcall(function() return current:GetSuperStruct() end)
    current = ok and super or nil
  end
  return result
end

local function button_style_table(style)
  if not valid(button_style_type) then
    local ok, found = pcall(StaticFindObject, "/Script/SlateCore.ButtonStyle")
    button_style_type = ok and found or nil
  end
  if not valid(button_style_type) then return nil, "ButtonStyle not found" end
  local ok, result = pcall(struct_to_table, button_style_type, style)
  if not ok then return nil, tostring(result) end
  return result
end

-- The style struct of a widget (Button, CheckBox, Slider) with its pictures
-- swapped for the imported ones, then handed back by ``commit(style)``, which
-- returns what pcall returns.  One helper for every styled widget (IM-L8).
local function apply_style(widget, label, fields, commit)
  local ok, style = pcall(function() return widget.WidgetStyle end)
  if not ok or not style then return false end
  local world = world_of(widget)
  local wkey = widget_key(widget)
  local staged = {}
  for _, field in ipairs(fields) do
    local brush = style[field]
    local tex = brush and brush.ResourceObject or nil
    if valid(tex) then
      local entry, ref = entry_for(tex)
      if entry and entry.png then
        local key = wkey .. "|" .. label .. "|" .. field
        local memo = memo_for(ref)
        if not already_applied(memo, key, tex) and not retry_blocked(ref, "set|" .. key) then
          local new_tex = import_for_ref(ref, entry, world)
          if valid(new_tex) then
            local assigned = pcall(function()
              brush.ResourceObject = new_tex
              style[field] = brush
            end)
            if assigned then
              staged[#staged + 1] = { ref = ref, key = key, tex = new_tex, field = field }
            else
              retry_note(ref, "set|" .. key)
              log("[img] %s %s: could not swap the texture of %s", label, field, ref)
            end
          end
        end
      end
    end
  end
  if #staged == 0 then return false end
  local set_ok, set_err = commit(style)
  if not set_ok then
    -- Nothing was applied: no memo, so the next try (after the wait) redoes it.
    log("[img] %s: style not accepted: %s", label, tostring(set_err))
    for _, item in ipairs(staged) do retry_note(item.ref, "set|" .. item.key) end
    return false
  end
  for _, item in ipairs(staged) do
    retry_clear(item.ref, "set|" .. item.key)
    memo_for(item.ref)[item.key] = texture_ref(item.tex) or true
    log("[img] %s %s: %s", label, item.field, item.ref)
  end
  return true
end

local function apply_to_button(button)
  return apply_style(button, "button", BUTTON_STATES, function(style)
    local fresh, why = button_style_table(style)
    if not fresh and not button_table_warned then
      -- Old way: the picture changes only on states the game has not drawn yet.
      button_table_warned = true
      log("[img] button style as table failed (%s); using SetStyle directly", tostring(why))
    end
    return pcall(function() button:SetStyle(fresh or style) end)
  end)
end

local function apply_to_styled(widget, class_name)
  return apply_style(widget, class_name, brush_field_names(class_name), function(style)
    local ustruct = nil
    pcall(function() ustruct = StaticFindObject(STYLED_WIDGETS[class_name]) end)
    if not valid(ustruct) then return false, "struct not found" end
    local tok, fresh = pcall(struct_to_table, ustruct, style)
    if not tok then return false, tostring(fresh) end
    return pcall(function() widget.WidgetStyle = fresh end)
  end)
end

-- Memos and failures of widgets that no longer exist are dropped after every
-- full pass (IM-L8): they were keyed by widget address and only grew.
local function prune_widget_tables(seen)
  local function widget_part(key)
    return key:match("^([^|]+)")
  end
  for ref, memo in pairs(applied) do
    for key in pairs(memo) do
      if not seen[widget_part(key)] then memo[key] = nil end
    end
    if next(memo) == nil then applied[ref] = nil end
  end
  for ref, by_ref in pairs(failures) do
    for what in pairs(by_ref) do
      local wkey = what:match("^set|([^|]+)")
      if wkey and not seen[wkey] then by_ref[what] = nil end
    end
    if next(by_ref) == nil then failures[ref] = nil end
  end
end

-- Returns how many widgets got a picture.
local function apply_textures()
  if applying or not images_enabled() then return 0 end
  -- Without a cache there is nothing to put on widgets: do not walk them.
  if next(cache) == nil then return 0 end
  applying = true
  local changed = 0
  local errors, seen = {}, {}
  -- Each widget runs in its own pcall (IM6): one with a broken brush no longer
  -- leaves every widget after it without the picture.  The outer pcall keeps
  -- `applying` from staying stuck on anything else.
  local function count(done)
    if done then changed = changed + 1 end
  end
  local ok, err = pcall(function()
    read_screen_size()
    each_widget("Image", function(img) count(apply_to_widget(img, "image")) end, errors, seen)
    if CONFIG.apply_borders then
      each_widget("Border", function(border) count(apply_to_widget(border, "border")) end, errors, seen)
    end
    if CONFIG.apply_buttons then
      each_widget("Button", function(button) count(apply_to_button(button)) end, errors, seen)
    end
    for class_name in pairs(STYLED_WIDGETS) do
      each_widget(class_name, function(widget) count(apply_to_styled(widget, class_name)) end, errors, seen)
    end
  end)
  applying = false
  if ok then
    prune_widget_tables(seen)
  else
    log("[img] apply failed: %s", tostring(err))
  end
  if changed > 0 then log("[img] %d widget(s) updated", changed) end
  return changed
end

-- IM16: with nothing changing, the periodic apply walks the widgets less often
-- (every tick, then every 4 s, then every idle_apply_max_seconds).  A new cache,
-- a scan, F9 or a widget that got a picture bring it back to every tick.
local idle_delay, next_apply_at = 0, 0

local function apply_now(eager)
  local now = os.time()
  if not eager and now < next_apply_at then return 0 end
  local changed = apply_textures()
  if changed > 0 or eager then
    idle_delay = 0
  else
    idle_delay = math.min(CONFIG.idle_apply_max_seconds, idle_delay == 0 and 4 or idle_delay * 2)
  end
  next_apply_at = now + idle_delay
  return changed
end

-- Live diagnostics, without restarting the game: if images/probe.lua exists, it is
-- renamed to probe.last.lua and run ONCE on the game thread.  The chunk
-- receives a table with this module's helpers (local U = ...).  Its output goes
-- to uetl.log with the [probe] prefix.
-- Rendering to a render target only works on the game thread: from the
-- LoopAsync thread BeginDrawCanvasToRenderTarget returned an empty canvas
-- (size 0x0), which is why compressed textures "could not be dumped".
local function on_game_thread(fn)
  if ExecuteInGameThread then
    ExecuteInGameThread(fn)
  else
    fn()
  end
end

local function run_probe()
  if not CONFIG.image_dir then return end
  local path = CONFIG.image_dir .. "/probe.lua"
  if not file_exists(path) then return end
  local last = CONFIG.image_dir .. "/probe.last.lua"
  local chunk, err = loadfile(path)
  pcall(os.remove, last)
  pcall(os.rename, path, last)
  if not file_exists(last) then pcall(os.remove, path) end
  if not chunk then
    log("[probe] did not compile: %s", tostring(err))
    return
  end
  local helpers = {
    log = function(fmt, ...) log("[probe] " .. tostring(fmt), ...) end,
    krl = krl_obj, world_of = world_of, unwrap = unwrap, valid = valid,
    texture_size = texture_size, file_exists = file_exists, config = CONFIG,
    dump_texture = dump_texture,
  }
  -- Called from the game-thread tick below.
  local ok, e = pcall(chunk, helpers)
  log("[probe] %s", ok and "done" or ("error: " .. tostring(e)))
end

-- Key of the image scan: chosen in uetl (settings.lua), F8 by default.
-- UE4SS does not undo a RegisterKeyBind; when the key is changed, the old one stays
-- registered but the callback checks which key is the current one.
local DEFAULT_SCAN_KEY = "F8"
local SCAN_KEY_CODES = {
  F1 = 0x70, F2 = 0x71, F3 = 0x72, F4 = 0x73, F5 = 0x74, F6 = 0x75, F7 = 0x76,
  F8 = 0x77, F10 = 0x79, F11 = 0x7A, F12 = 0x7B,
  Insert = 0x2D, Home = 0x24, End = 0x23, PageUp = 0x21, PageDown = 0x22,
  Pause = 0x13, ScrollLock = 0x91,
}
local scan_key = nil
local scan_key_bound = {}

-- Sizes of the internal tables (tests and probes: they must not only grow).
function M.stats()
  local function size(t)
    local n = 0
    for _ in pairs(t) do n = n + 1 end
    return n
  end
  return {
    applied = size(applied), failures = size(failures), combos = size(combo_state),
    dumped = size(dumped), mips = size(mips_asked), names = names_cached,
    scanning = session ~= nil,
  }
end

-- Per-profile switch (settings.lua): when off, the combos go back to what the game set.
function M.set_translate_combos(on)
  CONFIG.translate_combos = on ~= false
end

function M.set_scan_key(name)
  if not SCAN_KEY_CODES[name] then
    if name then log("[img] unknown key '%s'; using %s", tostring(name), DEFAULT_SCAN_KEY) end
    name = DEFAULT_SCAN_KEY
  end
  if name == scan_key then return end
  scan_key = name
  if RegisterKeyBind and not scan_key_bound[name] then
    scan_key_bound[name] = true
    pcall(RegisterKeyBind, SCAN_KEY_CODES[name], function()
      if scan_key ~= name then return end
      on_game_thread(function()
        -- Starts a scan; the loop runs its next batches (IM5).
        local ok, err = pcall(function()
          if not images_enabled() then return end
          start_scan(false)
          scan_step()
        end)
        if not ok then log("[img] manual scan failed: %s", tostring(err)) else log("[img] manual scan %s", name) end
      end)
    end)
  end
  log("[img] scan key: %s", name)
end

function M.init(c)
  ctx = c or {}
  log = ctx.log or print
  CONFIG.image_dir = (ctx.mod_dir or "Mods/uetl_translator") .. "/images"
  CONFIG.dump_dir = CONFIG.image_dir .. "/dump"
  CONFIG.requests_path = CONFIG.image_dir .. "/requests.txt"
  CONFIG.cache_path = CONFIG.image_dir .. "/cache.lua"
  CONFIG.combo_path = CONFIG.image_dir .. "/combo.lua"
  -- No folder is made here, and nothing in this mod may start a program (os.execute, io.popen): in a
  -- game that opens a console window, which takes the front while the game loads, and Unreal can then
  -- stay "inactive" for good: every button lights up and none of them works. UETranslator makes
  -- images\, dump\ and dst\ when the images are turned on, and Unreal's own export makes a missing folder.
  log("[img] images module loaded (dir=%s)", CONFIG.image_dir)
  install_combo_hooks()

  if ExecuteInGameThread then
    log("[img] scan/apply on the game thread")
  else
    log("[img] ExecuteInGameThread unavailable: scan/apply in the loop (compressed texture dump may fail)")
  end

  if ExecuteWithDelay then
    ExecuteWithDelay(2500, function()
      on_game_thread(function()
        if not images_enabled() then
          log("[img] disabled (uetl Images tab: images/enabled missing)")
          return
        end
        if take_trigger("scan.now", CONFIG.trigger_max_age) then
          local ok, err = pcall(function()
            start_scan(false)
            scan_step()
          end)
          if not ok then
            session = nil
            log("[img] initial scan failed: %s", tostring(err))
          end
        end
        if take_trigger("apply.now") then request_reload() end
        local aok, aerr = pcall(load_cache)
        if not aok then log("[img] load cache failed: %s", tostring(aerr)) end
        pcall(apply_now, true)
      end)
    end)
  end

  if LoopAsync then
    -- LoopAsync only schedules; the work runs on the game thread.  busy keeps a
    -- slow tick (a big scan) from queueing more ticks behind it.  A callback that
    -- never ran (the game thread dropped it) frees busy after busy_timeout_seconds (IM23).
    local busy, busy_since = false, 0
    LoopAsync(CONFIG.scan_interval_ms, function()
      if busy then
        local waited = os.time() - busy_since
        if waited < CONFIG.busy_timeout_seconds then return false end
        log("[img] the previous tick did not finish in %ds; going on without it", waited)
      end
      busy, busy_since = true, os.time()
      on_game_thread(function()
        local pok, perr = pcall(run_probe)
        if not pok then log("[probe] failed: %s", tostring(perr)) end
        -- Combo options are text: translated with image translation on or off.
        if CONFIG.translate_combos or next(combo_state) ~= nil then
          local cok, cerr = pcall(apply_combos)
          if not cok then log("[img] combos failed: %s", tostring(cerr)) end
        end
        local ok, err = pcall(function()
          if not images_enabled() then
            session = nil
            return
          end
          if take_trigger("deepscan.now", CONFIG.trigger_max_age) then start_scan(true) end
          if take_trigger("scan.now", CONFIG.trigger_max_age) then start_scan(false) end
          -- One batch per tick until the screen has nothing left to capture.
          local scanned = scan_step()
          if take_trigger("apply.now") then request_reload() end
          local reloaded = load_cache()
          apply_now(reloaded or scanned)
        end)
        if not ok then
          session = nil
          log("[img] loop failed: %s", tostring(err))
        end
        busy = false
      end)
      return false
    end)
  end

  M.set_scan_key(ctx.scan_key or DEFAULT_SCAN_KEY)
  if RegisterKeyBind then
    pcall(RegisterKeyBind, 0x78, function() -- F9
      on_game_thread(function()
        local ok, err = pcall(function()
          request_reload()
          load_cache()
          apply_now(true)
        end)
        if not ok then log("[img] manual apply failed: %s", tostring(err)) else log("[img] manual apply F9") end
      end)
    end)
  end
  return true
end

return M

