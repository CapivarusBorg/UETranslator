-- Probe 1: does the render target work on the game thread?
-- Replace TEX, WIDGET and BUTTON with yours (the path shows up in the uetl log or in
-- probe 0) and copy the file to <mod>/images/probe.lua with the game open on that screen.
local U = ...
local TEX = "/Game/UI/Example/Example.Example"
local WIDGET = "WBP_Example"
local BUTTON = "Button_Example"
local OUT = U.config.dump_dir

local function describe(v, depth)
  depth = depth or 0
  local t = type(v)
  if t == "table" then
    if depth > 1 then return "table{...}" end
    local parts = {}
    for k, x in pairs(v) do parts[#parts + 1] = tostring(k) .. "=" .. describe(x, depth + 1) end
    return "table{" .. table.concat(parts, ", ") .. "}"
  end
  if t == "userdata" then
    local kind, name, ok_valid = "?", "?", "?"
    pcall(function() kind = v:type() end)
    pcall(function() ok_valid = tostring(v:IsValid()) end)
    pcall(function() name = v:GetFullName() end)
    local inner = ""
    if kind == "RemoteUnrealParam" or kind == "LocalUnrealParam" then
      local ok, got = pcall(function() return v:get() end)
      inner = " get=" .. (ok and describe(got, depth + 1) or "error")
    end
    return string.format("ud<%s valid=%s %s%s>", kind, ok_valid, name, inner)
  end
  return t .. ":" .. tostring(v)
end

local function size_of(path)
  local fh = io.open(path, "rb")
  if not fh then return -1 end
  local n = fh:seek("end") or 0
  fh:close()
  return n
end

local lib = U.krl()
local pc = FindFirstOf("PlayerController")
local world = U.world_of(pc)
U.log("lib=%s pc=%s world=%s", describe(lib), describe(pc), describe(world))

-- 1. baseline: create, clear to red, export
for _, fmt in ipairs({ 2, 3 }) do
  local rt
  local ok, err = pcall(function()
    rt = lib:CreateRenderTarget2D(pc, 64, 64, fmt, { R = 0, G = 0, B = 0, A = 0 }, false, false)
  end)
  U.log("1.%d create ok=%s err=%s rt=%s", fmt, tostring(ok), tostring(err), describe(rt))
  if rt then
    pcall(function() U.log("1.%d rt SizeX=%s SizeY=%s fmt=%s", fmt, tostring(rt.SizeX), tostring(rt.SizeY), tostring(rt.RenderTargetFormat)) end)
    local cok, cerr = pcall(function() lib:ClearRenderTarget2D(pc, rt, { R = 1, G = 0, B = 0, A = 1 }) end)
    local name = "probe_clear_fmt" .. fmt .. ".png"
    pcall(os.remove, OUT .. "/" .. name)
    local eok, eerr = pcall(function() lib:ExportRenderTarget(pc, rt, OUT, name) end)
    U.log("1.%d clear ok=%s %s | export ok=%s %s | bytes=%d", fmt, tostring(cok), tostring(cerr),
      tostring(eok), tostring(eerr), size_of(OUT .. "/" .. name))
    pcall(function() lib:ReleaseRenderTarget2D(rt) end)
  end
end

-- 2 and 3. canvas on the game thread, drawing the real texture
local tex = StaticFindObject(TEX)
local w, h = U.texture_size(tex)
U.log("tex=%s size=%dx%d", describe(tex), w, h)
local rt
pcall(function() rt = lib:CreateRenderTarget2D(pc, w, h, 2, { R = 0, G = 0, B = 0, A = 0 }, false, false) end)
local canvas_out, size_out, ctx_out = {}, {}, {}
local ok, ret = pcall(function()
  return lib:BeginDrawCanvasToRenderTarget(pc, rt, canvas_out, size_out, ctx_out)
end)
U.log("2 begin ok=%s ret=%s", tostring(ok), describe(ret))
U.log("2 canvas_out=%s", describe(canvas_out))
U.log("2 size_out=%s", describe(size_out))
U.log("2 ctx_out=%s", describe(ctx_out))

local canvas = nil
for _, candidate in ipairs({ canvas_out.Canvas, canvas_out.canvas, canvas_out[1] }) do
  if candidate ~= nil then canvas = U.unwrap(candidate); break end
end
U.log("3 canvas=%s", describe(canvas))
if canvas ~= nil then
  local dok, derr = pcall(function()
    canvas:K2_DrawTexture(tex, { X = 0, Y = 0 }, { X = w, Y = h }, { X = 0, Y = 0 }, { X = 1, Y = 1 },
      { R = 1, G = 1, B = 1, A = 1 }, 0, 0, { X = 0.5, Y = 0.5 })
  end)
  U.log("3 draw ok=%s err=%s", tostring(dok), tostring(derr))
end
-- Always close the drawing: Begin without End leaked the world on a map change
-- ("Fatal world leaks detected"). ipairs over a list that starts with nil
-- runs nothing, so the call is direct.
local eok, eerr = pcall(function() lib:EndDrawCanvasToRenderTarget(pc, ctx_out) end)
U.log("3 end ok=%s err=%s", tostring(eok), tostring(eerr))
pcall(os.remove, OUT .. "/probe_canvas.png")
pcall(function() lib:ExportRenderTarget(pc, rt, OUT, "probe_canvas.png") end)
U.log("3 export bytes=%d", size_of(OUT .. "/probe_canvas.png"))
pcall(function() lib:ReleaseRenderTarget2D(rt) end)

-- 4. the mod's normal path, now on the game thread
local widget = nil
for _, img in ipairs(FindAllOf("Button") or {}) do
  local name = ""
  pcall(function() name = img:GetFullName() end)
  if name:find(WIDGET, 1, true) and name:find(BUTTON, 1, true) then widget = img; break end
end
U.log("4 widget=%s", describe(widget))
local dumped = U.dump_texture(tex, "probe_button", widget and widget:GetFullName() or "", widget,
  { probe = true })
U.log("4 dump_texture -> %s", tostring(dumped))
