-- Probe 0: what is on screen right now?  Lists the screens (UserWidgets in the viewport)
-- and, inside them, the visible texts and textures.  Useful for any window that
-- uetl does not translate: shows whether the text is an FText (widget) or inside an image.
local U = ...

local function full(o)
  local n = ""
  pcall(function() n = o:GetFullName() end)
  return n
end

local function visible(o)
  local v = nil
  pcall(function() v = o:IsVisible() end)
  return v ~= false
end

local function text_of(w)
  local s = nil
  pcall(function() s = w:GetText():ToString() end)
  if not s then
    pcall(function() s = w:GetPropertyValue("Text"):ToString() end)
  end
  return s
end

-- open screens
local screens = {}
for _, uw in ipairs(FindAllOf("UserWidget") or {}) do
  local inview = false
  pcall(function() inview = uw:IsInViewport() end)
  if inview and visible(uw) then
    local name = full(uw)
    local short = name:match("([%w_]+_C_%d+)$") or name
    screens[#screens + 1] = short
    U.log("screen: %s", name)
  end
end

local function on_screen(name)
  for _, s in ipairs(screens) do
    if name:find(s, 1, true) then return true end
  end
  return false
end

local shown = 0
for _, cls in ipairs({ "TextBlock", "RichTextBlock", "CommonTextBlock", "EditableTextBox", "MultiLineEditableTextBox" }) do
  for _, w in ipairs(FindAllOf(cls) or {}) do
    local name = full(w)
    if on_screen(name) and visible(w) then
      local s = text_of(w)
      if s and s ~= "" then
        shown = shown + 1
        U.log("text %s | %s | %q", cls, name:match("[^%.]+%.[^%.]+$") or name, s)
      end
    end
  end
end

for _, spec in ipairs({ { "Image", "Brush" }, { "Border", "Background" } }) do
  for _, w in ipairs(FindAllOf(spec[1]) or {}) do
    local name = full(w)
    if on_screen(name) and visible(w) then
      local res = nil
      pcall(function() res = w[spec[2]].ResourceObject end)
      local rname = res and full(res) or "nil"
      local sx, sy = 0, 0
      if res then sx, sy = U.texture_size(res) end
      U.log("image %s | %s | %s %dx%d", spec[1], name:match("[^%.]+%.[^%.]+$") or name, rname, sx, sy)
    end
  end
end

for _, b in ipairs(FindAllOf("Button") or {}) do
  local name = full(b)
  if on_screen(name) and visible(b) then
    local res = nil
    pcall(function() res = b.WidgetStyle.Normal.ResourceObject end)
    U.log("button | %s | %s", name:match("[^%.]+%.[^%.]+$") or name, res and full(res) or "nil")
  end
end
U.log("screens=%d texts=%d", #screens, shown)
