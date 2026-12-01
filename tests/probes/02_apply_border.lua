-- Probe 2: applies the translated PNG of a Border live, without restarting the game.
-- Replace REF (the widget), IMG (the piece of the texture name) and PNG (the file in
-- images/dst) with yours before copying to <mod>/images/probe.lua.
local U = ...
local REF = "WBP_Example"
local IMG = "example"
local PNG = U.config.image_dir .. "/dst/0001_example.png"

local lib = U.krl()
for _, b in ipairs(FindAllOf("Border") or {}) do
  local name = ""
  pcall(function() name = b:GetFullName() end)
  local res = nil
  pcall(function() res = b.Background.ResourceObject end)
  local rname = ""
  if res then pcall(function() rname = res:GetFullName() or "" end) end
  rname = rname or ""
  if name:find(REF, 1, true) and rname:find(IMG, 1, true) then
    local world = U.world_of(b)
    local tex = nil
    local ok, err = pcall(function() tex = lib:ImportFileAsTexture2D(world, PNG) end)
    U.log("import ok=%s err=%s tex=%s", tostring(ok), tostring(err), tostring(tex and tex:GetFullName()))
    if tex then
      local sok, serr = pcall(function() b:SetBrushFromTexture(tex) end)
      U.log("SetBrushFromTexture ok=%s err=%s on %s", tostring(sok), tostring(serr), name)
      local now = nil
      pcall(function() now = b.Background.ResourceObject:GetFullName() end)
      U.log("brush now: %s", tostring(now))
    end
  end
end
