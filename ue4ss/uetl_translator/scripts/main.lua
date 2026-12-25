--[[
  uetl_translator - automatic translation for Unreal Engine games (UE4/UE5).

  How it works:
    * hooks SetText on widgets (UMG/Engine) and reads the text straight from the
      function PARAMETER (more reliable than reading the property);
    * if the text is in the source language and a translation already exists, calls
      SetText with the English FText created by KismetTextLibrary::Conv_StringToText
      -> a new allocation in the engine, so the English may be LONGER than the original;
    * if there is no translation yet, notes the text in pending.txt;
    * a periodic sweep picks up texts set in the editor (which never go through
      SetText).

  Files (next to this script, in the mod folder):
    pending.txt  <- one line per new text (base64 of the UTF-8); zeroed at every boot
    cache.lua    <- the translator writes { ["original"] = "translation" }
    settings.lua <- { source_lang = "ja" | "zh-CN" | "ko" | "en", image_scan_key = "F8", translate_combos = true, font_fallback = false }, written by uetl
    uetl.log     <- diagnostics of this run
]]

local CONFIG = {
  sweep_interval_ms = 8000,
  cache_check_ms = 1000,
  max_len = 2000,
  diag_delays_ms = { 4000, 20000 },
  debug = true,
  -- Typing animation (M1): a text with no translation is only requested after it has stayed
  -- unchanged in the widget for settle_ms. 0 turns the wait off (requests every step, as before).
  settle_ms = 300,
  settle_tick_ms = 100,
}

-- ----------------------------------------------------------------- utilities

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

-- Counts characters per script. Used to decide whether a text is in the game's source
-- language (settings.lua), and so needs translation.
-- THE SAME rule is in uetl/source_text.py (M4); tests/test_numbers.py compares the two.
-- Half-width kana = U+FF66-FF9F (U+FF61-FF65 are punctuation: "｢OK｣" is not Japanese).
local function count_scripts(s)
  local c = { kana = 0, cjk = 0, hangul = 0, latin = 0 }
  local ok = pcall(function()
    for _, cp in utf8.codes(s) do
      if (cp >= 0x3040 and cp <= 0x30FF) or (cp >= 0xFF66 and cp <= 0xFF9F) then
        c.kana = c.kana + 1
      elseif (cp >= 0x3400 and cp <= 0x4DBF) or (cp >= 0x4E00 and cp <= 0x9FFF)
          or (cp >= 0xF900 and cp <= 0xFAFF) then
        c.cjk = c.cjk + 1
      elseif (cp >= 0xAC00 and cp <= 0xD7A3) or (cp >= 0x1100 and cp <= 0x11FF)
          or (cp >= 0x3130 and cp <= 0x318F) then
        c.hangul = c.hangul + 1
      elseif (cp >= 0x41 and cp <= 0x5A) or (cp >= 0x61 and cp <= 0x7A) then
        c.latin = c.latin + 1
      end
    end
  end)
  if ok then return c end
  -- text with invalid UTF-8: kana can only be recognized from the bytes
  if s:find("\227[\129\130\131]") then c.kana = 1 end
  return c
end

local SOURCE_LANG = "ja"

-- A CJK or hangul character is worth roughly one word; a Latin word is about 4 or 5
-- letters. A text where the Latin letters exceed 4 per source-language character
-- is a sentence in another language that only QUOTES a source term
-- (e.g. an English caption with 「開く」 in the middle): it is not source text. Without
-- this ratio the English sentence was "translated" into the source language.
local LATIN_PER_SOURCE_CHAR = 4

-- In a ja game a lone ideogram already counts ("戻", "高"): a one-kanji label is common
-- in menus, and the rule is the same for widget, combo and OCR (M4.2). The typing
-- animation that shows "設" before "設定" is handled by the wait (settle_ms).
local SOURCE_RULES = {
  ja = function(c)
    return (c.kana >= 1 or c.cjk >= 1) and (c.kana + c.cjk) * LATIN_PER_SOURCE_CHAR >= c.latin
  end,
  zh = function(c) return c.cjk >= 1 and c.kana == 0 and c.cjk * LATIN_PER_SOURCE_CHAR >= c.latin end,
  ko = function(c) return c.hangul >= 1 and c.hangul * LATIN_PER_SOURCE_CHAR >= c.latin end,
  en = function(c) return c.latin >= 2 and c.kana == 0 and c.cjk == 0 and c.hangul == 0 end,
}

local function rule_for(lang)
  local code = tostring(lang or "ja"):lower()
  return SOURCE_RULES[code] or SOURCE_RULES[code:match("^(%a+)") or ""] or SOURCE_RULES.ja
end

-- The pure rule (without the "is it already a translation?" check): the agreement test
-- with Python calls this one.
local function source_text_rule(s, lang)
  if type(s) ~= "string" or #s == 0 then return false end
  return rule_for(lang)(count_scripts(s)) and true or false
end

-- Some widgets come with extra whitespace, zero-width characters or different line breaks.
-- The normalized key avoids "translated in the JSON but not applied on screen".
local ZWSP = utf8.char(0x200B)
local function normalize(s)
  if not s then return "" end
  s = s:gsub(ZWSP, "")
  s = s:gsub("\r\n", "\n"):gsub("\r", "\n")
  s = s:gsub("^%s+", ""):gsub("%s+$", "")
  s = s:gsub("[\t ]+", " ")
  return s
end

-- ------------------------------------------------- changing numbers (B3)
-- Gold, HP, counters: "所持金：1,280 G", then "所持金：1,281 G"... Each value
-- would be a new text for the AI, the queue and the store. Each digit sequence becomes
-- {0}, {1}...: the AI translates the template once ("所持金：{0} G" -> "Gold: {0} G") and the
-- mod puts in the current numbers. The SAME rules are in uetl/numbers.py:
--   number = ASCII or full-width digits, with "." or "," between digits;
--   a text that already has "{" or "}" never becomes a template.

local function is_digit_cp(cp)
  return (cp >= 0x30 and cp <= 0x39) or (cp >= 0xFF10 and cp <= 0xFF19)
end

-- (template, values) or nil when the text has no number or has braces.
local function number_template(s)
  if type(s) ~= "string" or s:find("[{}]") then return nil end
  if not s:find("[0-9]") and not s:find("\239\188[\144-\153]") then return nil end
  local cps = {}
  local ok = pcall(function()
    for _, cp in utf8.codes(s) do cps[#cps + 1] = cp end
  end)
  if not ok then return nil end
  local out, values = {}, {}
  local i, n = 1, #cps
  while i <= n do
    if is_digit_cp(cps[i]) then
      local j = i
      while j <= n and is_digit_cp(cps[j]) do j = j + 1 end
      while j < n and (cps[j] == 0x2C or cps[j] == 0x2E) and is_digit_cp(cps[j + 1]) do
        j = j + 1
        while j <= n and is_digit_cp(cps[j]) do j = j + 1 end
      end
      -- The value goes to the screen with ASCII digits: every font has them, and the translation
      -- (which also uses them) ends up with a single way of writing a number.
      for k = i, j - 1 do
        if cps[k] >= 0xFF10 then cps[k] = cps[k] - 0xFF10 + 0x30 end
      end
      values[#values + 1] = utf8.char(table.unpack(cps, i, j - 1))
      out[#out + 1] = "{" .. (#values - 1) .. "}"
      i = j
    else
      out[#out + 1] = utf8.char(cps[i])
      i = i + 1
    end
  end
  if #values == 0 then return nil end
  return table.concat(out), values
end

local function fill_template(template, values)
  return (template:gsub("{(%d+)}", function(d) return values[tonumber(d) + 1] end))
end

-- Translations already applied, so we do not request the translation of a translation
-- (e.g. zh -> ja, where the result also has ideograms).
local translated_norm = {}
-- The same for translations of number templates: "Gold: {0} G" covers "Gold: 7 G".
local translated_tpl = {}
-- Templates the translator could not keep ("{0}月" became "December"): the
-- bridge exports them as false, and the mod requests those texts with the real numbers.
local refused_tpl = {}
-- Binding text -> translation (or false): avoids redoing the computation every frame.
-- Emptied when the cache reloads and when it goes over BOUND_MEMO_MAX.
local bound_memo, bound_memo_n = {}, 0
local BOUND_MEMO_MAX = 2000
-- M6: the same for the text that goes through SetText (pre and post redid the computations):
-- src -> false (not source) | translation | true (source, no translation yet).
-- Emptied together with bound_memo (new cache, new language) and when it goes over the cap.
local text_memo, text_memo_n = {}, 0
local TEXT_MEMO_MAX = 2000
-- Cap for the other tables that grow with the game (M8).
local TABLE_MAX = 5000

local function is_translation(s)
  local n = normalize(s)
  if translated_norm[n] then return true end
  local tpl = number_template(n)
  return tpl ~= nil and translated_tpl[tpl] == true
end

local function is_source_text(s)
  if not s or #s == 0 then return false end
  if is_translation(s) then return false end
  return source_text_rule(s, SOURCE_LANG)
end

-- ------------------------------------------------------------------- folders

-- Read at chunk scope (level 1 = this file). Inside a function/pcall
-- level 1 would point at the caller, not at the script.
local SELF_SOURCE = nil
if debug and debug.getinfo then
  local info = debug.getinfo(1, "S") or {}
  SELF_SOURCE = info.source
end

local function file_exists(path)
  local fh = io and io.open and io.open(path, "r")
  if fh then
    fh:close()
    return true
  end
  return false
end

local function resolve_mod_dir()
  local candidates = {}
  -- INFO has to be read at chunk scope: inside pcall level 1 would be the pcall.
  if SELF_SOURCE then
    local src = tostring(SELF_SOURCE):gsub("^@", "")
    local dir = src:match("^(.*)[/\\][^/\\]-$")
    if dir then
      candidates[#candidates + 1] = (dir:gsub("[/\\][Ss]cripts$", ""))
      candidates[#candidates + 1] = dir
    end
  end
  candidates[#candidates + 1] = "Mods/uetl_translator"
  candidates[#candidates + 1] = "Mods/uetl_translator/scripts"
  for _, c in ipairs(candidates) do
    if file_exists(c .. "/scripts/main.lua") then return c end
  end
  return candidates[1] or "Mods/uetl_translator"
end

local MOD_DIR = resolve_mod_dir()
local PENDING = MOD_DIR .. "/pending.txt"
local CACHE = MOD_DIR .. "/cache.lua"
local SETTINGS = MOD_DIR .. "/settings.lua"
local LOGFILE = MOD_DIR .. "/uetl.log"
local LOG_MAX_BYTES = 1024 * 1024

-- M10: the log only ever grew. At boot, above 1 MB it becomes uetl.log.1 and a new one starts.
local function rotate_log()
  if not (io and io.open and os and os.rename) then return end
  local fh = io.open(LOGFILE, "rb")
  if not fh then return end
  local size = fh:seek("end") or 0
  fh:close()
  if size <= LOG_MAX_BYTES then return end
  if os.remove then pcall(os.remove, LOGFILE .. ".1") end
  pcall(os.rename, LOGFILE, LOGFILE .. ".1")
end
rotate_log()

local function log(fmt, ...)
  local msg
  if select("#", ...) > 0 then
    local ok, formatted = pcall(string.format, fmt, ...)
    msg = ok and formatted or tostring(fmt)
  else
    msg = tostring(fmt)
  end
  print("[uetl] " .. msg .. "\n")
  if CONFIG.debug and io and io.open then
    local fh = io.open(LOGFILE, "a")
    if fh then
      fh:write(os.date("%H:%M:%S "), msg, "\n")
      fh:close()
    end
  end
end

-- ------------------------------------------------------- engine interop

local function unwrap(v)
  if type(v) == "userdata" then
    local kind
    pcall(function() kind = v:type() end)
    if kind == "RemoteUnrealParam" or kind == "LocalUnrealParam" then
      local ok, inner = pcall(function() return v:get() end)
      if ok then return inner end
    end
  end
  return v
end

local KTL, KTL_TRIED = nil, false
local function ktl()
  if KTL_TRIED then return KTL end
  KTL_TRIED = true
  local ok, obj = pcall(StaticFindObject, "/Script/Engine.Default__KismetTextLibrary")
  if ok and obj and obj:IsValid() then KTL = obj end
  return KTL
end

local function to_string(v, depth)
  depth = depth or 0
  if v == nil or depth > 3 then return nil end
  v = unwrap(v)
  if v == nil then return nil end
  if type(v) == "string" then return v end
  -- Text properties arrive as userdata (FText) or as a table wrapper depending
  -- on the engine/UE4SS build; both must be handled or the text is skipped.
  if type(v) ~= "userdata" and type(v) ~= "table" then return nil end
  local ok, s = pcall(function() return v:ToString() end)
  if ok and type(s) == "string" and s ~= "" then return s end
  local ok_get, inner = pcall(function() return v:get() end)
  if ok_get and inner ~= nil and inner ~= v then
    local nested = to_string(inner, depth + 1)
    if nested and nested ~= "" then return nested end
  end
  local lib = ktl()
  if lib then
    local ok2, r = pcall(function() return lib:Conv_TextToString(v) end)
    if ok2 and r then
      r = unwrap(r)
      if type(r) == "string" then return r end
      local ok3, s2 = pcall(function() return r:ToString() end)
      if ok3 and type(s2) == "string" and s2 ~= "" then return s2 end
      local ok4, inner2 = pcall(function() return r:get() end)
      if ok4 and inner2 ~= nil then
        local nested2 = to_string(inner2, depth + 1)
        if nested2 and nested2 ~= "" then return nested2 end
      end
    end
  end
  return nil
end

local function make_ftext(s)
  local lib = ktl()
  if not lib then return nil, "KismetTextLibrary unavailable" end
  local ok, r = pcall(function() return lib:Conv_StringToText(s) end)
  if not ok then return nil, "Conv_StringToText error: " .. tostring(r) end
  if r == nil then return nil, "Conv_StringToText returned nil" end
  return unwrap(r)
end

-- field: the property of the text, the function that writes it and the delegate where a binding of that
-- text sits (a class without this delegate has no binding).
local TEXT_FIELD = { prop = "Text", setter = "SetText", delegate = "TextDelegate" }
local HINT_FIELD = { prop = "HintText", setter = "SetHintText", delegate = "HintTextDelegate" }

local function write_widget_text(w, en, field)
  field = field or TEXT_FIELD
  local ft, err = make_ftext(en)
  if ft == nil then return false, err end
  local ok, res = pcall(function() w[field.setter](w, ft) end)
  if ok then return true end
  local ok2, res2 = pcall(function() w:SetPropertyValue(field.prop, ft) end)
  if ok2 then return true end
  return false, field.setter .. ": " .. tostring(res) .. " / prop: " .. tostring(res2)
end

-- Editable text box: what is inside belongs to the player (a typed name, a
-- value), and the game reads it back. It is only translated when the widget is read-only
-- (a common way to show long text). The hint (HintText) is always UI.
-- The name varies: IsReadOnly (single line), bIsReadOnly (multi-line, UE 5.6) and the
-- getter GetIsReadOnly(). With no answer, "editable" applies (the text is left alone).
local READ_ONLY_PROPS = { "IsReadOnly", "bIsReadOnly" }

local function is_read_only(w)
  for _, prop in ipairs(READ_ONLY_PROPS) do
    local ok, v = pcall(function() return w:GetPropertyValue(prop) end)
    if ok then
      v = unwrap(v)
      if type(v) == "boolean" then return v end
    end
  end
  local ok, v = pcall(function() return w:GetIsReadOnly() end)
  if ok then
    v = unwrap(v)
    if type(v) == "boolean" then return v end
  end
  return false
end

-- ------------------------------------------------------------------- state

local cache = {}
local cache_norm = {}
local requested = {}
local applied, applied_n = {}, 0
local cache_version = -1
local pending_fh
local applying = false
local need_sweep = false
local write_fail_logged = 0
local read_fail_logged = 0
local stat_hooks, stat_params, stat_ja, stat_written, stat_swept = 0, 0, 0, 0, 0

local pending_reset = false

local function open_pending()
  if pending_fh then return pending_fh end
  if not (io and io.open) then return nil end
  -- On the first open of the session the file is zeroed: what was in it has already been
  -- read by the bridge or will be requested again when the text shows up. Without this
  -- it only ever grew and the bridge re-read everything at every start.
  local mode = pending_reset and "a" or "w"
  local ok, fh = pcall(io.open, PENDING, mode)
  if ok and fh then
    pending_fh = fh
    pending_reset = true
  end
  return pending_fh
end

-- The text as it would be requested: the number template when the text has a number and the
-- template was not refused. Returns (text to write, normalized key).
local function request_form(src)
  local tpl = number_template(src)
  if tpl and not refused_tpl[normalize(tpl)] then src = tpl end
  return src, normalize(src)
end

local function request_translation(src)
  -- Text with a number: requests the template, once for all the values.
  local nk
  src, nk = request_form(src)
  if requested[nk] then return end
  local fh = open_pending()
  if not fh then
    if write_fail_logged < 1 then
      write_fail_logged = write_fail_logged + 1
      log("could not open %s for writing (%s)", PENDING, tostring(fh))
    end
    return  -- M9: do not mark it as requested; the next time the text shows up it tries again
  end
  local ok = pcall(function()
    fh:write(b64encode(src), "\n")
    fh:flush()
  end)
  if ok then requested[nk] = true end
end

local function lookup(src)
  local en = cache[src]
  if en and #en > 0 then return en end
  en = cache_norm[normalize(src)]
  if en and #en > 0 then return en end
  local tpl, values = number_template(src)
  if tpl then
    en = cache_norm[normalize(tpl)]
    if en and #en > 0 then return fill_template(en, values) end
  end
  return nil
end

-- ------------------------------------------- typing animation (M1)
-- Many games show a dialogue line letter by letter and call SetText for every letter:
-- requesting every step fills the queue with fragments. The untranslated text of each
-- widget (key = widget + field) becomes a CANDIDATE and is only requested after settle_ms
-- without changing. The wait only applies to REQUESTING: a
-- text that already has a translation is swapped immediately. The clock is the lap count
-- of the flush_settled loop (in the simulator, each run_loops() is one lap).
local settling = {}        -- key -> { req, src, tick, widget, field }
local settle_clock = 0
local IDEO_SPACE = "\227\128\128"  -- U+3000, the full-width space

local function settle_enabled()
  return (CONFIG.settle_ms or 0) > 0 and LoopAsync ~= nil
end

local function settle_laps()
  return math.max(1, math.ceil(CONFIG.settle_ms / math.max(1, CONFIG.settle_tick_ms)))
end

local function strip_end(s)
  while true do
    local t = (s:gsub("%s+$", ""))
    if t:sub(-#IDEO_SPACE) == IDEO_SPACE then t = t:sub(1, -#IDEO_SPACE - 1) end
    if t == s then return s end
    s = t
  end
end

-- The new text continues the old one: old = P .. S and new = P .. X .. S, X non-empty
-- (ignoring trailing spaces). Covers plain typing (S empty), typing that pads with
-- full-width spaces and typing with markup that closes the tag (<b>a</> -> <b>ab</>).
local function continues(new, old)
  local a, b = strip_end(old), strip_end(new)
  local na, nb = #a, #b
  if nb <= na then return false end
  local p = 0
  while p < na and a:byte(p + 1) == b:byte(p + 1) do p = p + 1 end
  if p == na then return true end
  local s = 0
  while s < na - p and a:byte(na - s) == b:byte(nb - s) do s = s + 1 end
  return p + s >= na
end

local function request_now(c)
  if not lookup(c.src) then request_translation(c.src) end
end

-- Untranslated text seen in widget `key`. `w`/`field` only when it came from the sweep:
-- when it is time to request, the mod re-reads the widget (the sweep may have caught a step).
local function offer(key, src, w, field)
  if not settle_enabled() then
    request_translation(src)
    return
  end
  local _, req = request_form(src)
  local cur = settling[key]
  if cur then
    if cur.req == req then  -- the same text again (every frame, or a counter): the age carries on
      if w and not cur.widget then cur.widget, cur.field = w, field end
      return
    end
    -- The new one does not continue the old one: the old one was a whole text swapped quickly.
    if not continues(req, cur.req) then request_now(cur) end
  end
  settling[key] = { req = req, src = src, tick = settle_clock, widget = w, field = field }
end

-- Text WITH a translation in widget `key`: resolves the candidate that was there (it was a
-- fragment of this text, or a whole text that has already left the screen).
local function settle_known(key, src)
  local cur = settling[key]
  if not cur then return end
  local _, req = request_form(src)
  if cur.req ~= req and not continues(req, cur.req) then request_now(cur) end
  settling[key] = nil
end

local function reread(c)
  local ok, text = pcall(function()
    if not c.widget:IsValid() then return nil end
    return to_string(c.widget:GetPropertyValue(c.field.prop))
  end)
  if ok then return text end
  return nil
end

local function flush_settled()
  settle_clock = settle_clock + 1
  local due = {}
  for key, c in pairs(settling) do
    if settle_clock - c.tick >= settle_laps() then due[#due + 1] = key end
  end
  for _, key in ipairs(due) do
    local c = settling[key]
    local now = c and c.widget and reread(c) or nil
    local changed = now and #now > 0 and #now <= CONFIG.max_len and select(2, request_form(now)) ~= c.req
    if changed and is_source_text(now) then
      -- The widget changed since the sweep: what it saw was the middle of an animation.
      if lookup(now) then settle_known(key, now) else offer(key, now, c.widget, c.field) end
    elseif c then
      settling[key] = nil
      request_now(c)
    end
  end
end

local function load_cache()
  if not (io and io.open) then return end
  local fh = io.open(CACHE, "r")
  if not fh then
    if cache_version ~= -2 then
      log("cache.lua does not exist yet at %s", CACHE)
      cache_version = -2
    end
    return
  end
  local first = fh:read("l") or ""
  fh:close()
  local version = tonumber(first:match("^%-%-%s*version%s*(%d+)")) or 0
  if version == cache_version then return end
  local chunk, err = loadfile(CACHE)
  if not chunk then
    log("cache.lua is invalid: %s", tostring(err))
    return
  end
  local ok, tbl = pcall(chunk)
  if not ok or type(tbl) ~= "table" then
    log("cache.lua did not return a table")
    return
  end
  local count = 0
  cache_norm = {}
  translated_norm = {}
  translated_tpl = {}
  refused_tpl = {}
  bound_memo, bound_memo_n = {}, 0
  text_memo, text_memo_n = {}, 0
  for k, v in pairs(tbl) do
    if type(k) == "string" and type(v) == "string" then
      count = count + 1
      cache_norm[normalize(k)] = v
      translated_norm[normalize(v)] = true
      if k:find("{%d+}") then translated_tpl[normalize(v)] = true end
    elseif type(k) == "string" and v == false then
      refused_tpl[normalize(k)] = true
    end
  end
  cache = tbl
  cache_version = version
  applied, applied_n = {}, 0
  log("cache reloaded: %d translations (v%d)", count, version)
end

local settings_version = -1
local IMAGE_SCAN_KEY = "F8"
local TRANSLATE_COMBOS = true
local FONT_FALLBACK = false  -- switch from the profile (off by default)
local images_mod = nil

local function push_translate_combos()
  if images_mod and images_mod.set_translate_combos then
    pcall(images_mod.set_translate_combos, TRANSLATE_COMBOS)
  end
end

-- settings.lua is written by the bridge/the UI; re-read while the game runs.
local function load_settings()
  if not (io and io.open) then return end
  local fh = io.open(SETTINGS, "r")
  if not fh then return end
  local first = fh:read("l") or ""
  fh:close()
  local version = tonumber(first:match("^%-%-%s*version%s*(%d+)")) or 0
  if version == settings_version then return end
  settings_version = version
  local chunk = loadfile(SETTINGS)
  if not chunk then return end
  local ok, tbl = pcall(chunk)
  if not ok or type(tbl) ~= "table" then return end
  if type(tbl.image_scan_key) == "string" and tbl.image_scan_key ~= IMAGE_SCAN_KEY then
    IMAGE_SCAN_KEY = tbl.image_scan_key
    if images_mod and images_mod.set_scan_key then pcall(images_mod.set_scan_key, IMAGE_SCAN_KEY) end
  end
  local combos = tbl.translate_combos ~= false  -- without the key: on
  if combos ~= TRANSLATE_COMBOS then
    TRANSLATE_COMBOS = combos
    push_translate_combos()
    log("translate combo options: %s", tostring(combos))
  end
  local fallback = tbl.font_fallback == true  -- without the key: off
  if fallback ~= FONT_FALLBACK then
    FONT_FALLBACK = fallback
    log("engine fallback font: %s", tostring(fallback))
  end
  local lang = type(tbl.source_lang) == "string" and tbl.source_lang or "ja"
  if lang ~= SOURCE_LANG then
    SOURCE_LANG = lang
    requested = {}
    settling = {}
    text_memo, text_memo_n = {}, 0
    need_sweep = true
  end
  log("source language: %s", SOURCE_LANG)
end

-- Identifies the widget for the memo mark. tostring(w) can be the same for different
-- widgets; the object address cannot.
local function widget_id(w)
  local ok, addr = pcall(function() return w:GetAddress() end)
  if ok and addr ~= nil then return tostring(addr) end
  return tostring(w)
end

-- The mod swaps the widget's REAL text; the game reading it back (GetText) would
-- start seeing the translation. We keep, per widget, what we wrote and the original: the read
-- hooks (below) return the original to whoever reads through reflection/Blueprint.
-- Direct reads in C++ do not go through a UFunction and keep seeing the translation.
local shown_original = {}
local shown_original_n = 0
local SHOWN_ORIGINAL_MAX = 5000

-- ------------------------------------------------ fallback font (optional)
-- A "subset" font in the game may lack the glyphs of the translation (in pt-BR, c-cedilla
-- and tilde vanish without even a little square). With font_fallback on, a widget that
-- receives a translated text with letters that the engine's Roboto covers (Latin, Greek,
-- Cyrillic) starts using Roboto (/Engine/EngineFonts/Roboto, UMG's default font).
-- Writing Font.FontObject in place and calling SetFont(w.Font) works; SetFont with a
-- TABLE containing the UObject crashed the game.  There is no way to know the coverage of a
-- font baked into the pak, so the rule is by the text: it only swaps when there is a letter
-- outside ASCII and all of them are in Roboto.  CJK never swaps (Roboto does not have it).
local ROBOTO_FONT = "/Engine/EngineFonts/Roboto.Roboto"
local font_swapped = {}
local font_swapped_n = 0
local font_logged = 0

local function roboto_range(cp)
  return (cp >= 0xA0 and cp <= 0x24F) or (cp >= 0x370 and cp <= 0x52F)
    or (cp >= 0x2000 and cp <= 0x206F) or cp == 0x20AC
end

-- true: there is a non-ASCII letter and Roboto covers all of them (UTF-8 text)
local function roboto_fixes(text)
  local extra = false
  local ok = pcall(function()
    for _, cp in utf8.codes(text) do
      if cp >= 0x80 then
        if not roboto_range(cp) then error("outside Roboto") end
        extra = true
      end
    end
  end)
  return ok and extra
end

local function font_fallback_for(w, shown)
  if not FONT_FALLBACK or type(shown) ~= "string" then return end
  if not roboto_fixes(shown) then return end
  local id = widget_id(w)
  if font_swapped[id] then return end
  pcall(function()
    local roboto = StaticFindObject(ROBOTO_FONT)
    if not roboto or not roboto:IsValid() then return end
    local current = w.Font and w.Font.FontObject or nil
    if current and current:IsValid() and current:GetFullName() == roboto:GetFullName() then
      font_swapped[id] = true
      return
    end
    w.Font.FontObject = roboto
    w:SetFont(w.Font)
    if font_swapped_n >= 5000 then font_swapped, font_swapped_n = {}, 0 end
    font_swapped_n = font_swapped_n + 1
    font_swapped[id] = true
    if font_logged < 5 then
      font_logged = font_logged + 1
      log("fallback font (Roboto) on %s", tostring(w:GetFullName()))
    end
  end)
end

-- Record key: widget + field (the text and the hint of the same widget are two records).
local function shown_key(w, field)
  return widget_id(w) .. "|" .. field.prop
end

local function remember_shown(w, shown, original, field)
  if type(shown) ~= "string" or type(original) ~= "string" then return end
  if field == TEXT_FIELD then font_fallback_for(w, shown) end
  local id = shown_key(w, field)
  if shown_original[id] == nil then
    if shown_original_n >= SHOWN_ORIGINAL_MAX then shown_original, shown_original_n = {}, 0 end
    shown_original_n = shown_original_n + 1
  end
  shown_original[id] = { shown = shown, original = original }
end

-- GetText post-hook: if the value read is what the mod wrote in that widget,
-- returns the original (FText; a Lua string in an FText function crashed the game).
local function read_original_post(ctx, ret)
  local ok, res = pcall(function()
    local self = ctx and ctx:get() or nil
    if not self then return nil end
    local entry = shown_original[shown_key(self, TEXT_FIELD)]
    if not entry or to_string(ret) ~= entry.shown then return nil end
    return (make_ftext(entry.original))
  end)
  if ok then return res end
  return nil
end

-- ------------------------------------------------------- hook: SetText(param)

-- M6: false (not source) | translation | true (source, no translation), one computation per text.
local function classify(src)
  local m = text_memo[src]
  if m ~= nil then return m end
  if not is_source_text(src) then m = false else m = lookup(src) or true end
  if text_memo_n >= TEXT_MEMO_MAX then text_memo, text_memo_n = {}, 0 end
  text_memo[src] = m
  text_memo_n = text_memo_n + 1
  return m
end

-- One callback pair per hook type: field says where to write (Text/HintText) and
-- read_only_only, which only applies to a read-only widget (editable text box).
local function make_hook(field, read_only_only)
  -- pre-hook: only records the source-language text that showed up
  local function on_pre(Context, Param)
    local raw = Param and Param:get() or nil
    local src = to_string(raw)
    if not src or #src == 0 then return end
    stat_params = stat_params + 1
    local self = Context and Context:get() or nil
    -- M12: the widget receives some text other than the one the mod wrote: the record of the
    -- original no longer applies (a new widget at the same address does not inherit the old one).
    if self then
      local skey = shown_key(self, field)
      local entry = shown_original[skey]
      if entry and entry.shown ~= src then
        shown_original[skey] = nil
        shown_original_n = shown_original_n - 1
      end
    end
    if #src > CONFIG.max_len then return end
    local m = classify(src)
    if m == false then return end
    if read_only_only and not is_read_only(self) then return end
    stat_ja = stat_ja + 1
    local key = (self and widget_id(self) or "?") .. "|" .. field.prop
    if m == true then offer(key, src) else settle_known(key, src) end
  end

  -- post-hook: the original ran; if we have a translation, swap it in
  local function on_post(Context, Param)
    if applying then return end
    local self = Context and Context:get() or nil
    local src = to_string(Param and Param:get() or nil)
    if not self or not src or #src == 0 or #src > CONFIG.max_len then return end
    local en = classify(src)
    if type(en) ~= "string" then return end
    if read_only_only and not is_read_only(self) then return end
    applying = true
    local ok, err = write_widget_text(self, en, field)
    applying = false
    if ok then
      stat_written = stat_written + 1
      remember_shown(self, en, src, field)
    elseif write_fail_logged < 3 then
      write_fail_logged = write_fail_logged + 1
      log("failed to write to %s: %s", tostring(self:GetFullName()), tostring(err))
    end
  end

  return on_pre, on_post
end

-- --------------------------------------------- sweep (editor text)

-- The binding of a text: the object and the name of the function Slate asks for it on every frame.
-- nil without one.
local function binding_of(w, field)
  local ok, d = pcall(function() return w:GetPropertyValue(field.delegate) end)
  if not ok or d == nil then return nil end
  local okf, fname = pcall(function() return d.FunctionName:ToString() end)
  if not okf or type(fname) ~= "string" or fname == "" or fname == "None" then return nil end
  -- GetClass() on a NULL Object reads address 0x10 and crashes UE4SS (pcall does not catch it):
  -- a TextBlock without a binding carries the delegate with a null Object. Always IsValid first.
  local okv, valid = pcall(function() return d.Object:IsValid() end)
  if not okv or valid ~= true then return nil end
  return d.Object, fname
end

-- "Class /Script/Game.Foo" + "GetHp" -> "/Script/Game.Foo:GetHp" (the class type is not part of the
-- path). A function the object's class got from a parent is under the parent's name, and RegisterHook
-- finds it only there: the class is followed upwards until one has it.
local function function_path(object, fname)
  local first = nil
  local ok, cls = pcall(function() return object:GetClass() end)
  for _ = 1, 50 do
    if not ok or not cls then break end
    local okn, full = pcall(function() return cls:IsValid() and cls:GetFullName() or nil end)
    if not okn or type(full) ~= "string" then break end
    local path = (full:match("^%S+%s+(%S+)$") or full) .. ":" .. fname
    first = first or path
    local okf, found = pcall(function() return StaticFindObject(path):IsValid() end)
    if okf and found == true then return path end
    local class = cls
    ok, cls = pcall(function() return class:GetSuperStruct() end)
  end
  return first
end

local function handle_field(w, field)
  local ok, v = pcall(function() return w:GetPropertyValue(field.prop) end)
  if not ok or v == nil then
    if read_fail_logged < 3 then
      read_fail_logged = read_fail_logged + 1
      local okn, name = pcall(function() return w:GetFullName() end)
      log("sweep: GetPropertyValue('%s') failed on %s (%s)", field.prop, tostring(okn and name or "?"), tostring(v))
    end
    return
  end
  local src = to_string(v)
  if not src or #src == 0 then return end
  local wid = widget_id(w) .. "|" .. field.prop  -- the same key as the SetText hook
  -- M3: the widget shows a translation the mod wrote; if the translation of the original
  -- changed (a fix in the Texts tab, "Retranslate"), the screen gets the new one.
  local entry = shown_original[wid]
  if entry and entry.shown == src then
    local fresh = lookup(entry.original)
    if fresh and fresh ~= src and not binding_of(w, field) then
      applying = true
      local wrote, err = write_widget_text(w, fresh, field)
      applying = false
      if wrote then
        stat_written = stat_written + 1
        remember_shown(w, fresh, entry.original, field)
      elseif write_fail_logged < 3 then
        write_fail_logged = write_fail_logged + 1
        log("sweep: failed to rewrite the new translation: %s", tostring(err))
      end
    end
    return
  end
  if not is_source_text(src) or #src > CONFIG.max_len then return end
  -- With a binding this is a leftover of the editor that nobody sees: nothing to translate. Writing it
  -- would also undo the binding for good, and the value on screen (a counter, a price) would stop changing.
  if binding_of(w, field) then return end
  local en = lookup(src)
  if not en then
    offer(wid, src, w, field)
    return
  end
  settle_known(wid, src)
  -- the mark is per WIDGET, otherwise two equal texts on screen would leave one in Japanese
  local key = wid .. "|" .. src
  if applied[key] == en then return end
  applying = true
  local wrote, err = write_widget_text(w, en, field)
  applying = false
  if wrote then
    if applied[key] == nil then
      -- M8: the key carries the current number; a counter used to create one entry per value.
      if applied_n >= TABLE_MAX then applied, applied_n = {}, 0 end
      applied_n = applied_n + 1
    end
    applied[key] = en
    stat_written = stat_written + 1
    remember_shown(w, en, src, field)
  elseif write_fail_logged < 3 then
    write_fail_logged = write_fail_logged + 1
    log("sweep: failed to write to %s: %s", tostring(w:GetFullName()), tostring(err))
  end
end

-- What the sweep reads in each class. Editable text box: the hint always; the text only
-- when the widget is read-only (the rest is the player's, see is_read_only).
local SWEEP = {
  { cls = "TextBlock", fields = { TEXT_FIELD } },
  { cls = "RichTextBlock", fields = { TEXT_FIELD } },
  { cls = "EditableTextBox", fields = { HINT_FIELD }, read_only_text = true },
  { cls = "EditableText", fields = { HINT_FIELD }, read_only_text = true },
  { cls = "MultiLineEditableTextBox", fields = { HINT_FIELD }, read_only_text = true },
  { cls = "MultiLineEditableText", fields = { HINT_FIELD }, read_only_text = true },
}

-- ------------------------------------------- binding text (TextDelegate)
-- A TextBlock with a binding does not receive SetText: Slate calls the binding function
-- every frame, and the Text property stays empty. SetText does not work (it undoes the
-- binding and would freeze the value). What works is a hook on the binding's OWN
-- function: the post receives (self, return) and, returning an FText, swaps the return.
-- Returning a Lua string instead of an FText crashed the game: FText only.
-- In a Blueprint function only the post exists (2nd argument of RegisterHook).

local bound_hooked = {}              -- function path -> true (one hook per function)
local delegate_seen, delegate_seen_n = {}, 0
local DELEGATE_SEEN_MAX = 5000

-- One post per binding function: the candidate key (M1) is the function + the object.
local function make_bound_post(path)
  return function(ctx, ret)
    local src = to_string(ret)
    if not src or #src == 0 or #src > CONFIG.max_len then return nil end
    local en = bound_memo[src]
    if en == nil then
      if is_source_text(src) then
        en = lookup(src)
        local okc, self = pcall(function() return ctx and ctx:get() or nil end)
        local key = "b|" .. path .. "|" .. ((okc and self) and widget_id(self) or "?")
        if en then settle_known(key, src) else offer(key, src) end
      end
      if bound_memo_n >= BOUND_MEMO_MAX then bound_memo, bound_memo_n = {}, 0 end
      bound_memo[src] = en or false
      bound_memo_n = bound_memo_n + 1
    end
    if not en then return nil end
    local ft = make_ftext(en)
    return ft  -- nil if it fails: the game's return stays as it is
  end
end

local function hook_binding(w, field)
  local id = widget_id(w) .. "|" .. field.delegate
  if delegate_seen[id] then return end
  if delegate_seen_n >= DELEGATE_SEEN_MAX then delegate_seen, delegate_seen_n = {}, 0 end
  delegate_seen[id] = true
  delegate_seen_n = delegate_seen_n + 1
  local object, fname = binding_of(w, field)
  local path = object and function_path(object, fname)
  if not path or bound_hooked[path] then return end
  bound_hooked[path] = true
  local function register()
    local ok, err = pcall(function()
      if path:sub(1, 8) == "/Script/" then
        RegisterHook(path, function() end, make_bound_post(path))
      else
        RegisterHook(path, make_bound_post(path))
      end
    end)
    if ok then
      log("binding: hook on %s", path)
    else
      log("binding: hook unavailable on %s (%s)", path, tostring(err))
    end
  end
  -- Register on the game thread (the probe did it this way); does not call SetText.
  if ExecuteInGameThread then ExecuteInGameThread(register) else register() end
end

local function sweep_field(w, field)
  handle_field(w, field)
  hook_binding(w, field)
end

local function handle_object(w, spec)
  if applying then return end
  if not w or not w:IsValid() then return end
  stat_swept = stat_swept + 1
  for _, field in ipairs(spec.fields) do sweep_field(w, field) end
  if spec.read_only_text and is_read_only(w) then sweep_field(w, TEXT_FIELD) end
  -- Binding text: the mod swaps the function's return (not the widget), so the fallback
  -- font looks at the text Slate shows (GetText returns the already-translated value).
  if FONT_FALLBACK and not spec.read_only_text and not font_swapped[widget_id(w)]
      and binding_of(w, TEXT_FIELD) then
    local okt, shown = pcall(function() return to_string(w:GetText()) end)
    if okt and shown then font_fallback_for(w, shown) end
  end
end

local sweep_error_logged = {}  -- per class: only the first error goes to the log
local sweep_errors = {}        -- per class: how many widgets errored (goes to the [diag])

-- M5.1: how much a sweep costs (os.clock = the process's CPU time, in s).
local perf = { sweeps = 0, widgets = 0, ms_sum = 0, ms_max = 0, last_ms = 0, since = nil }

local function clock()
  return (os and os.clock) and os.clock() or 0
end

local function perf_report(force)
  local now = (os and os.time) and os.time() or 0
  perf.since = perf.since or now
  if perf.sweeps == 0 or (not force and now - perf.since < 60) then return end
  log("[perf] sweeps=%d widgets=%d ms_avg=%.1f ms_max=%.1f",
    perf.sweeps, perf.widgets, perf.ms_sum / perf.sweeps, perf.ms_max)
  perf.sweeps, perf.widgets, perf.ms_sum, perf.ms_max, perf.since = 0, 0, 0, 0, now
end

local sweep_body

local function sweep()
  local t0, before = clock(), stat_swept
  sweep_body()
  local ms = (clock() - t0) * 1000
  perf.sweeps = perf.sweeps + 1
  perf.widgets = perf.widgets + (stat_swept - before)
  perf.ms_sum = perf.ms_sum + ms
  perf.last_ms = ms
  if ms > perf.ms_max then perf.ms_max = ms end
  perf_report(false)
end

sweep_body = function()
  for _, spec in ipairs(SWEEP) do
    local cls = spec.cls
    local ok, objs = pcall(FindAllOf, cls)
    if ok and objs and #objs > 0 then
      for _, w in pairs(objs) do
        -- A faulty widget does not stop the class (M2): the following ones go on.
        local ok2, err = pcall(handle_object, w, spec)
        if not ok2 then
          sweep_errors[cls] = (sweep_errors[cls] or 0) + 1
          if not sweep_error_logged[cls] then
            sweep_error_logged[cls] = true
            log("sweep: error in %s: %s (only the first error of each class is logged)", cls, tostring(err))
          end
        end
      end
    end
  end
end

-- --------------------------------------------------------------- diagnostics

local function diagnose(tag)
  local n = 0
  for _ in pairs(cache) do n = n + 1 end
  log(
    "[diag %s] source=%s hooks=%d params=%d in_source=%d written=%d swept=%d cache=%d (v%s)",
    tag, SOURCE_LANG, stat_hooks, stat_params, stat_ja, stat_written, stat_swept, n, tostring(cache_version)
  )
  local ok, objs = pcall(FindAllOf, "TextBlock")
  log("[diag %s] TextBlock live=%s", tag, ok and tostring(objs and #objs or 0) or "error")
  local function size(t)
    local c = 0
    for _ in pairs(t) do c = c + 1 end
    return c
  end
  -- M8: the size of the tables that grow with the game (all have a cap)
  log("[diag %s] tables applied=%d shown_original=%d delegate_seen=%d bound_memo=%d text_memo=%d requested=%d settling=%d",
    tag, size(applied), size(shown_original), size(delegate_seen), size(bound_memo), size(text_memo),
    size(requested), size(settling))
  local errors = {}
  for cls, count in pairs(sweep_errors) do errors[#errors + 1] = cls .. "=" .. count end
  table.sort(errors)
  -- M2 and M5.1: widgets that errored in the sweep, and how much the last one cost
  log("[diag %s] sweep last_ms=%.1f avg_ms=%.1f errors=%s", tag, perf.last_ms,
    perf.sweeps > 0 and perf.ms_sum / perf.sweeps or 0, #errors > 0 and table.concat(errors, ",") or "0")
  local lib = ktl()
  log("[diag %s] KismetTextLibrary=%s", tag, lib and "OK" or "nil")
  if lib then
    local ft, err = make_ftext("test")
    log("[diag %s] Conv_StringToText('test')=%s", tag,
      ft and ("OK " .. tostring(ft)) or ("FAILED: " .. tostring(err)))
  end
end

-- -------------------------------------------------------------------- hooks

-- K2_SetText is the Blueprint SetText of TextRenderComponent in the versions where
-- SetText is not a UFUNCTION; the text goes through the same K2_SetText.
local K2_TEXT_FIELD = { prop = "Text", setter = "K2_SetText" }

-- { path, field, read_only }. A function that does not exist in this engine version
-- (TextRenderComponent:SetText where it is not a UFUNCTION) is just logged.
-- No CommonUI.CommonTextBlock:SetText: that class has no SetText UFUNCTION of its own (UE 4.27
-- overrides it in C++ only, UE 5 not at all), so the path never exists; Blueprint calls on a
-- CommonTextBlock go through the TextBlock:SetText hook.
local HOOKS = {
  { "/Script/UMG.TextBlock:SetText", TEXT_FIELD },
  { "/Script/UMG.RichTextBlock:SetText", TEXT_FIELD },
  { "/Script/UMG.EditableTextBox:SetText", TEXT_FIELD, true },
  { "/Script/UMG.EditableText:SetText", TEXT_FIELD, true },
  { "/Script/UMG.MultiLineEditableTextBox:SetText", TEXT_FIELD, true },
  { "/Script/UMG.MultiLineEditableText:SetText", TEXT_FIELD, true },
  { "/Script/UMG.EditableTextBox:SetHintText", HINT_FIELD },
  { "/Script/UMG.EditableText:SetHintText", HINT_FIELD },
  { "/Script/UMG.MultiLineEditableTextBox:SetHintText", HINT_FIELD },
  { "/Script/UMG.MultiLineEditableText:SetHintText", HINT_FIELD },
  { "/Script/Engine.TextRenderComponent:SetText", TEXT_FIELD },
  { "/Script/Engine.TextRenderComponent:K2_SetText", K2_TEXT_FIELD },
}

-- GetText returns the original to whoever reads (Blueprint/reflection); only where the mod wrote.
local READ_HOOKS = {
  "/Script/UMG.TextBlock:GetText",
  "/Script/UMG.RichTextBlock:GetText",
  "/Script/UMG.EditableTextBox:GetText",
  "/Script/UMG.EditableText:GetText",
  "/Script/UMG.MultiLineEditableTextBox:GetText",
  "/Script/UMG.MultiLineEditableText:GetText",
}

local function install_hooks()
  for _, path in ipairs(READ_HOOKS) do
    local ok, err = pcall(function()
      RegisterHook(path, function() end, read_original_post)
    end)
    if not ok then log("read hook unavailable: %s (%s)", path, tostring(err)) end
  end
  for _, spec in ipairs(HOOKS) do
    local path = spec[1]
    local on_pre, on_post = make_hook(spec[2], spec[3])
    local ok, err = pcall(function()
      RegisterHook(path, on_pre, on_post)
    end)
    if ok then
      stat_hooks = stat_hooks + 1
    else
      log("hook unavailable: %s (%s)", path, tostring(err))
    end
  end
  log("%d/%d hooks installed", stat_hooks, #HOOKS)

  -- New screen = sweep right after: avoids waiting for the 8s interval.
  local ok = pcall(function()
    RegisterHook("/Script/UMG.UserWidget:Construct", function() end, function()
      need_sweep = true
    end)
  end)
  if ok then
    log("Construct hook installed (sweep when a screen opens)")
  else
    log("Construct hook unavailable (periodic sweep only)")
  end
end

-- --------------------------------------------------------------------- boot

if not StaticFindObject then
  log("FAILURE: UE4SS not loaded (this has to run as a UE4SS mod)")
  return
end

log("==============================================")
log("starting (dir=%s)", MOD_DIR)
log("cache=%s | exists=%s", CACHE, tostring(file_exists(CACHE)))
load_settings()
load_cache()
open_pending()
install_hooks()

-- The text sweeps stay on the LoopAsync thread, NOT on the game thread.
-- sweep() calls SetText, and this mod hooks SetText: from inside an
-- ExecuteInGameThread callback that re-enters our own Lua hook within UE4SS's
-- tick, and it crashed the game twice that way (an abort() and a null read,
-- both under UE4SS's game-thread queue).  From LoopAsync it ran for weeks
-- without trouble.  images.lua is different: render targets only work on
-- the game thread and it never calls SetText.

if ExecuteWithDelay then
  for _, delay in ipairs(CONFIG.diag_delays_ms) do
    ExecuteWithDelay(delay, function()
      local ok, err = pcall(function()
        sweep()
        diagnose(tostring(delay) .. "ms")
      end)
      if not ok then log("diagnostics failed: %s", tostring(err)) end
    end)
  end
else
  log("ExecuteWithDelay unavailable")
end

if LoopAsync then
  LoopAsync(CONFIG.cache_check_ms, function()
    local ok, err = pcall(function()
      local before = cache_version
      load_settings()
      load_cache()
      if cache_version ~= before or need_sweep then
        need_sweep = false
        sweep()
      end
    end)
    if not ok then log("cache loop: %s", tostring(err)) end
  end)

  LoopAsync(CONFIG.sweep_interval_ms, function()
    local ok, err = pcall(sweep)
    if not ok then log("sweep: %s", tostring(err)) end
  end)

  -- M1: requests the texts that stayed unchanged in the widget for settle_ms.
  LoopAsync(CONFIG.settle_tick_ms, function()
    local ok, err = pcall(flush_settled)
    if not ok then log("typing animation wait: %s", tostring(err)) end
  end)
  log("typing animation wait: %d ms", CONFIG.settle_ms or 0)
else
  log("LoopAsync unavailable - no periodic sweep")
end

-- ComboBoxString options are text like any other: the translation comes from
-- cache.lua (the profile's target language) and what is missing goes to pending.txt.
-- An option is usually short ("高", "中", "低"): the rule is the same as for widgets.
local function combo_option_text(src)
  if type(src) ~= "string" or #src == 0 or #src > CONFIG.max_len then return nil end
  if not is_source_text(src) then return nil end
  local translated = lookup(src)
  if not translated then request_translation(src) end
  return translated
end

-- Images with text baked into the texture (menu, logo, background). A separate module so
-- as not to risk the FText translation that already works.
do
  local ok, images = pcall(dofile, MOD_DIR .. "/scripts/images.lua")
  if ok and type(images) == "table" and images.init then
    local iok, err = pcall(images.init, { mod_dir = MOD_DIR, log = log, scan_key = IMAGE_SCAN_KEY,
                                          translate_option = combo_option_text })
    if iok then images_mod = images; push_translate_combos() else log("images.lua init failed: %s", tostring(err)) end
  else
    log("images.lua did not load: %s", tostring(images))
  end
end
