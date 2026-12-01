-- Probe 3: dumps textures through the game thread (where the canvas works).
-- Replace the REFS paths with yours (see probe 0 or the uetl log).
local U = ...
local REFS = {
  "/Game/UI/Example/Example.Example",
}
for i, path in ipairs(REFS) do
  local tex = StaticFindObject(path)
  if U.valid(tex) then
    local id = string.format("probe%02d_%s", i, path:match("([^%.]+)$"))
    U.log("%s -> %s", path, tostring(U.dump_texture(tex, id, "", nil, { probe = true })))
  else
    U.log("could not find %s", path)
  end
end
