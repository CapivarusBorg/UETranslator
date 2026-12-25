"""Validates the Lua mod and the bridge (without needing the game).

- compiles main.lua (UE4SS uses Lua 5.4)
- simulates what the mod writes to pending.txt
- runs `uetl.py bridge --once` and checks the generated cache.lua by loading it in Lua
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys

from lupa import LuaRuntime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, "tests", "_tmp_ue4ss")
MOD = os.path.join(TMP, "Mods", "uetl_translator")
STORE = os.path.join(TMP, "translations.json")
MAIN_LUA = os.path.join(ROOT, "ue4ss", "uetl_translator", "scripts", "main.lua")
IMAGES_LUA = os.path.join(ROOT, "ue4ss", "uetl_translator", "scripts", "images.lua")

failures: list[str] = []

# ------------------------------------------------- images.lua simulator


class FakeFName:
    def __init__(self, name: str) -> None:
        self.name = name

    def ToString(self) -> str:
        return self.name


class FakeClass:
    def __init__(self, name: str) -> None:
        self.name = name

    def GetFName(self) -> FakeFName:
        return FakeFName(self.name)


class FakeTexture:
    def __init__(self, name: str) -> None:
        self.name = name
        self.usages = 0

    def IsValid(self) -> bool:
        return True

    def GetFullName(self) -> str:
        self.usages += 1
        return self.name

    def IsA(self, cls: str) -> bool:
        return cls == "Texture2D"

    def GetClass(self) -> FakeClass:
        return FakeClass("Texture2D")

    def Blueprint_GetSizeX(self) -> int:
        return 64

    def Blueprint_GetSizeY(self) -> int:
        return 64


class FakeWorld:
    def IsValid(self) -> bool:
        return True

    def GetFullName(self) -> str:
        return "/Game/Test.World"


class FakeBrush:
    def __init__(self, tex: FakeTexture) -> None:
        self.ResourceObject = tex


class BrokenBrush:
    """Brush that blows up when ResourceObject is read (invalid pointer in the game)."""

    def __init__(self) -> None:
        self.fail = True
        self._tex = None

    @property
    def ResourceObject(self):
        if self.fail:
            raise RuntimeError("invalid brush")
        return self._tex

    @ResourceObject.setter
    def ResourceObject(self, value):
        self._tex = value


class FakeLibrary:
    def __init__(self) -> None:
        self.imports = 0
        self.import_paths: list[str] = []

    def IsValid(self) -> bool:
        return True

    def ImportFileAsTexture2D(self, _world, png):
        self.imports += 1
        self.import_paths.append(str(png))
        return FakeTexture(f"Texture2D /Engine/Transient.Texture2D_{self.imports}")


class FakeImage:
    seq = 0

    def __init__(self, ref: str, world: FakeWorld) -> None:
        FakeImage.seq += 1
        self.address = 0x5000 + FakeImage.seq
        self.world = world
        self.Brush = FakeBrush(FakeTexture(ref))

    def IsValid(self) -> bool:
        return True

    def GetAddress(self) -> int:
        return self.address

    def GetWorld(self) -> FakeWorld:
        return self.world

    def SetBrushResourceObject(self, tex: FakeTexture) -> None:
        self.Brush.ResourceObject = tex

    def SetBrushFromTexture(self, tex: FakeTexture, _match_size=None) -> None:
        self.Brush.ResourceObject = tex


class StyleDict(dict):
    """A button style: a state the test did not set reads as nil (an empty brush), not an error."""

    def __missing__(self, _key):
        return None


class FakeButton:
    seq = 0

    def __init__(self, states: dict[str, FakeTexture], world: FakeWorld) -> None:
        FakeButton.seq += 1
        self.address = 0x6000 + FakeButton.seq
        self.world = world
        self.styles = StyleDict({name: FakeBrush(tex) for name, tex in states.items()})
        self.set_style_calls = 0

    @property
    def WidgetStyle(self):
        return self.styles

    @WidgetStyle.setter
    def WidgetStyle(self, value):
        self.styles = value

    def IsValid(self) -> bool:
        return True

    def GetAddress(self) -> int:
        return self.address

    def GetWorld(self) -> FakeWorld:
        return self.world

    def SetStyle(self, style) -> None:
        self.set_style_calls += 1
        self.styles = style


IMAGES_STUBS = """
Programs = {}  -- what the mod tried to start (it must start nothing)
os.execute = function(command) table.insert(Programs, tostring(command)) end
io.popen = function(command) table.insert(Programs, tostring(command)) end
Imgs, Borders, Buttons, Combos = {}, {}, {}, {}
Others = {}
Calls = { Image = 0, Border = 0, Button = 0 }
function FindAllOf(cls)
  if Calls[cls] then Calls[cls] = Calls[cls] + 1 end
  if Others[cls] then return Others[cls] end
  if cls == "Image" then return Imgs end
  if cls == "Border" then return Borders end
  if cls == "Button" then return Buttons end
  if cls == "ComboBoxString" then return Combos end
  return nil
end
function FindFirstOf(_cls) return nil end
Loops = {}
function LoopAsync(_ms, fn) table.insert(Loops, fn) end
function run_loops() for _, fn in ipairs(Loops) do fn() end end
function ExecuteInGameThread(fn) fn() end
function ExecuteWithDelay(_ms, fn) Delayed = fn end
Binds = {}
function RegisterKeyBind(code, fn) Binds[code] = fn end
Targets = {}
function StaticFindObject(path)
  if Targets[path] then return Targets[path] end
  if path == "/Script/Engine.Default__KismetRenderingLibrary" then return Library end
  if path == "/Script/SlateCore.ButtonStyle" then return ButtonStyleType end
  return nil
end
"""


def images_dir() -> str:
    return os.path.join(MOD, "images")


class FakeRenderTarget:
    def IsValid(self) -> bool:
        return True


class BeginFailsLibrary(FakeLibrary):
    """CreateRenderTarget works but BeginDrawCanvasToRenderTarget raises."""

    def __init__(self) -> None:
        super().__init__()
        self.end_calls = 0
        self.released = 0

    def CreateRenderTarget2D(self, *_args):
        return FakeRenderTarget()

    def BeginDrawCanvasToRenderTarget(self, *_args):
        raise RuntimeError("begin failed")

    def EndDrawCanvasToRenderTarget(self, *_args):
        self.end_calls += 1

    def ReleaseRenderTarget2D(self, _rt):
        self.released += 1


class BigTexture(FakeTexture):
    def Blueprint_GetSizeX(self) -> int:
        return 3000

    def Blueprint_GetSizeY(self) -> int:
        return 1200


def test_end_is_called_when_begin_fails() -> None:
    print("== 10. I22: a failing Begin still closes the canvas ==")
    os.makedirs(images_dir(), exist_ok=True)
    open(os.path.join(images_dir(), "enabled"), "w", encoding="utf-8").close()
    image = FakeImage("/Game/UI/A.A", FakeWorld())
    logs: list[str] = []
    lua, lib = images_mod(logs, images=[image], library=BeginFailsLibrary())
    lua.globals().TEX = BigTexture("/Game/UI/A.A")
    lua.globals().WIDGET = image
    with open(os.path.join(images_dir(), "probe.lua"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write('local U = ...\nU.dump_texture(TEX, "big01", "", WIDGET, { probe = true })\n')
    lua.execute("run_loops()")
    check(lib.end_calls >= 1, "EndDrawCanvasToRenderTarget called after the Begin that failed",
          f"end={lib.end_calls}")
    check(lib.released >= 1, "render target released", f"released={lib.released}")


class DumpingLibrary(FakeLibrary):
    """Library that actually writes the exported file (probe tests)."""

    def ExportTexture2D(self, _world, _tex, folder, name):
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), "wb") as fh:
            fh.write(b"HDR " + b"0" * 64)


def test_probe_dump_does_not_write_a_request() -> None:
    print("== 9. I20: a probe dump does not enter requests.txt ==")
    os.makedirs(images_dir(), exist_ok=True)
    open(os.path.join(images_dir(), "enabled"), "w", encoding="utf-8").close()
    requests_path = os.path.join(images_dir(), "requests.txt")
    if os.path.exists(requests_path):
        os.remove(requests_path)
    image = FakeImage("/Game/UI/A.A", FakeWorld())
    logs: list[str] = []
    lua, _lib = images_mod(logs, images=[image], library=DumpingLibrary())
    lua.globals().TEX = FakeTexture("/Game/UI/A.A")
    lua.globals().WIDGET = image
    with open(os.path.join(images_dir(), "probe.lua"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(
            'local U = ...\n'
            'U.dump_texture(TEX, "probe01", "", WIDGET, { probe = true })\n'
            'U.dump_texture(TEX, "normal01", "", WIDGET)\n'
        )
    lua.execute("run_loops()")
    ids = []
    if os.path.exists(requests_path):
        with open(requests_path, encoding="utf-8") as fh:
            ids = [line.split("\t")[0] for line in fh.read().splitlines() if line.strip()]
    check(ids == ["normal01"], "only the normal dump became a request", str(ids))
    dump_dir = os.path.join(images_dir(), "dump")
    check(os.path.isfile(os.path.join(dump_dir, "probe01.hdr")), "the probe dump was written")
    check(os.path.isfile(os.path.join(dump_dir, "normal01.hdr")), "the normal dump was written")


def write_images_cache(entries: dict[str, dict], version: int = 1) -> None:
    os.makedirs(images_dir(), exist_ok=True)
    def lua_str(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    body = []
    for ref, entry in entries.items():
        fields = ", ".join(
            f"{k} = {v if isinstance(v, int) else lua_str(str(v))}" for k, v in entry.items())
        body.append(f"  [{lua_str(ref)}] = {{ {fields} }},")
    path = os.path.join(images_dir(), "cache.lua")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(f"-- version {version}\nreturn {{ textures = {{\n" + "\n".join(body) + "\n} }\n")


def run_images(lua_source: str | None = None) -> str:
    """Return the images.lua source (or the one passed in) to serve as documentation."""
    if lua_source is not None:
        return lua_source
    with open(IMAGES_LUA, encoding="utf-8") as fh:
        return fh.read()


def images_mod(logs: list[str], images=(), borders=(), buttons=(), library=None, combos=(), translate=None):
    lua = runtime()
    lua.execute(IMAGES_STUBS)
    lib = library or FakeLibrary()
    lua.globals().Library = lib
    lua.globals().print = lambda *a: logs.append(" ".join(str(x) for x in a))
    for obj in images:
        lua.eval("function(w) table.insert(Imgs, w) end")(obj)
    for obj in borders:
        lua.eval("function(w) table.insert(Borders, w) end")(obj)
    for obj in buttons:
        lua.eval("function(w) table.insert(Buttons, w) end")(obj)
    for obj in combos:
        lua.eval("function(w) table.insert(Combos, w) end")(obj)
    src = run_images()
    chunk = lua.eval("function(src) return load(src, 'images.lua') end")(src)
    assert chunk is not None, "images.lua did not compile"
    mod = chunk()
    lua.globals().M = mod
    lua.globals().MOD_DIR = MOD
    # translate: what main.lua hands over for combo options (text cache + pending queue).
    lua.globals().TranslateOption = translate
    lua.execute("M.init({ mod_dir = MOD_DIR, log = print, translate_option = TranslateOption })")
    return lua, lib


def test_images_reapply_when_game_restores_original() -> None:
    print("== 7. I1: a widget that shows the original again gets the translation again ==")
    os.makedirs(images_dir(), exist_ok=True)
    open(os.path.join(images_dir(), "enabled"), "w", encoding="utf-8").close()
    world = FakeWorld()

    ref = "/Game/UI/Banner.Banner"
    write_images_cache({ref: {"png": "C:/tmp/dst/1.png", "w": 128, "h": 64}})
    img = FakeImage(ref, world)
    logs: list[str] = []
    lua, lib = images_mod(logs, images=[img])
    lua.execute("run_loops()")
    applied = img.Brush.ResourceObject
    check(lib.imports == 1 and getattr(applied, "name", "").find("/Engine/Transient") >= 0,
          "first application swapped the brush", f"imports={lib.imports}")

    # The game hands the original texture back to the widget (slide, rebuilt brush).
    img.Brush.ResourceObject = FakeTexture(ref)
    lua.execute("run_loops()")
    again = img.Brush.ResourceObject
    check(getattr(again, "name", "").find("/Engine/Transient") >= 0,
          "applied the translation again after the game restored the original",
          f"brush={getattr(again, 'name', again)}")

    # With the game leaving it alone, the memo still holds (no reapplication per tick).
    before = sum(1 for line in logs if "applied" in line)
    lua.execute("run_loops()")
    after = sum(1 for line in logs if "applied" in line)
    check(after == before, "no swap by the game, no reapply on every tick", f"{before}->{after}")

    btn_ref = "/Game/UI/Quit.QuitNormal"
    write_images_cache({btn_ref: {"png": "C:/tmp/dst/2.png", "w": 128, "h": 64}}, version=2)
    button = FakeButton({"Normal": FakeTexture(btn_ref)}, world)
    btn_logs: list[str] = []
    lua2, lib2 = images_mod(btn_logs, buttons=[button])
    lua2.execute("run_loops()")
    check(lib2.imports == 1 and getattr(button.styles["Normal"].ResourceObject, "name", "").find("/Engine/Transient") >= 0,
          "button got the translated texture", f"imports={lib2.imports}")
    button.styles["Normal"].ResourceObject = FakeTexture(btn_ref)
    lua2.execute("run_loops()")
    check(getattr(button.styles["Normal"].ResourceObject, "name", "").find("/Engine/Transient") >= 0,
          "button reapplied after the game restored the original",
          f"brush={getattr(button.styles['Normal'].ResourceObject, 'name', None)}")


class FakeName:
    def __init__(self, text: str) -> None:
        self.text = text

    def ToString(self) -> str:
        return self.text


class FakePropClass:
    def __init__(self, cls: str) -> None:
        self.cls = cls

    def GetFName(self) -> FakeName:
        return FakeName(self.cls)


class FakeProp:
    def __init__(self, name: str, cls: str, struct=None) -> None:
        self.name, self.cls, self.struct = name, cls, struct

    def GetFName(self) -> FakeName:
        return FakeName(self.name)

    def GetClass(self) -> FakePropClass:
        return FakePropClass(self.cls)

    def GetStruct(self):
        return self.struct


class FakeStructType:
    """A reflected struct type (UE4SS UScriptStruct object): own properties plus the parent's."""

    def __init__(self, props: list, parent=None) -> None:
        self.props, self.parent = props, parent

    def IsValid(self) -> bool:
        return True

    def ForEachProperty(self, fn) -> None:
        for prop in self.props:
            fn(prop)

    def GetSuperStruct(self):
        return self.parent


class FakeVector:
    def __init__(self, x: float, y: float) -> None:
        self.X, self.Y = x, y


class StyleBrush:
    def __init__(self, tex: FakeTexture) -> None:
        self.ResourceObject = tex
        self.ImageSize = FakeVector(420.0, 92.0)
        self.DrawAs = 3


def reflected_button_style(extra_props=()) -> FakeStructType:
    vector2f = FakeStructType([FakeProp("X", "FloatProperty"), FakeProp("Y", "FloatProperty")])
    # FDeprecateSlateVector2D: no fields of its own, X and Y come from FVector2f.
    image_size = FakeStructType([], parent=vector2f)
    brush = FakeStructType([
        FakeProp("ResourceObject", "ObjectProperty"),
        FakeProp("ImageSize", "StructProperty", image_size),
        FakeProp("DrawAs", "ByteProperty"),
    ])
    return FakeStructType([
        FakeProp("Normal", "StructProperty", brush),
        FakeProp("Hovered", "StructProperty", brush),
        *extra_props,
    ])


def test_button_style_goes_as_plain_tables() -> None:
    print("== 8b. button: SetStyle receives fresh tables (Slate does not keep the old image) ==")
    reset_images()
    ref = "/Game/UI/Quit.Quit"
    write_images_cache({ref: {"png": "C:/tmp/dst/q.png", "w": 420, "h": 92}})
    world = FakeWorld()

    button = FakeButton({}, world)
    button.styles = StyleDict({"Normal": StyleBrush(FakeTexture(ref)), "Hovered": StyleBrush(FakeTexture(ref))})
    logs: list[str] = []
    lua, lib = images_mod(logs, buttons=[button])
    lua.globals().ButtonStyleType = reflected_button_style()
    lua.execute("run_loops()")
    style = button.styles
    lua_type = lua.eval("function(v) return type(v) end")
    check(button.set_style_calls == 1 and lua_type(style) == "table",
          "SetStyle received a Lua table", f"calls={button.set_style_calls} type={lua_type(style)}")
    normal = style["Normal"] if lua_type(style) == "table" else None
    check(normal is not None and lua_type(normal) == "table" and lua_type(normal["ImageSize"]) == "table",
          "the brushes and the size are tables too (no UE4SS struct inside)")
    check(normal is not None and "/Engine/Transient" in getattr(normal["ResourceObject"], "name", "")
          and "/Engine/Transient" in getattr(style["Hovered"]["ResourceObject"], "name", ""),
          "Normal and Hovered carry the translated texture")
    check(normal is not None and normal["ImageSize"]["X"] == 420.0 and normal["ImageSize"]["Y"] == 92.0
          and normal["DrawAs"] == 3,
          "the size (parent struct fields) and DrawAs are kept", "")
    check(lib.imports == 1, "one import for both states", f"imports={lib.imports}")

    # A field the copy does not know: keep the old way instead of guessing.
    reset_images()
    write_images_cache({ref: {"png": "C:/tmp/dst/q.png", "w": 420, "h": 92}})
    button2 = FakeButton({}, world)
    original = StyleDict({"Normal": StyleBrush(FakeTexture(ref)), "Hovered": StyleBrush(FakeTexture(ref))})
    button2.styles = original
    logs2: list[str] = []
    lua2, _lib2 = images_mod(logs2, buttons=[button2])
    lua2.globals().ButtonStyleType = reflected_button_style([FakeProp("Sounds", "ArrayProperty")])
    lua2.execute("run_loops()")
    check(button2.set_style_calls == 1 and button2.styles is original,
          "unknown field: SetStyle with the game's style, as before")
    check(any("as table failed" in line and "ArrayProperty" in line for line in logs2),
          "the log says why the table was not used", str(logs2[-3:]))


class NamedStruct(FakeStructType):
    """A reflected struct type with a name (brush_field_names looks for ``SlateBrush`` by name)."""

    def __init__(self, name: str, props: list, parent=None) -> None:
        super().__init__(props, parent)
        self.name = name

    def GetFName(self) -> FakeName:
        return FakeName(self.name)


def test_checkbox_and_slider_styles() -> None:
    print("== 8c. Q5: CheckBox and Slider: brushes found by reflection, in the scan and in the apply ==")
    reset_images()
    world = FakeWorld()
    checked, plain, thumb = "/Game/UI/Check.Check", "/Game/UI/Plain.Plain", "/Game/UI/Thumb.Thumb"
    vector2f = FakeStructType([FakeProp("X", "FloatProperty"), FakeProp("Y", "FloatProperty")])
    brush = NamedStruct("SlateBrush", [
        FakeProp("ResourceObject", "ObjectProperty"),
        FakeProp("ImageSize", "StructProperty", FakeStructType([], parent=vector2f)),
        FakeProp("DrawAs", "ByteProperty"),
    ])
    margin = NamedStruct("Margin", [FakeProp("Left", "FloatProperty")])
    # the brush fields come from the parent struct too, and a struct that is not a brush is not one
    base = NamedStruct("CheckBoxBase", [FakeProp("UncheckedImage", "StructProperty", brush)])
    checkbox_style = NamedStruct("CheckBoxStyle", [
        FakeProp("CheckedImage", "StructProperty", brush),
        FakeProp("Padding", "StructProperty", margin),
    ], parent=base)
    slider_style = NamedStruct("SliderStyle", [FakeProp("NormalThumbImage", "StructProperty", brush)])

    class Padding:
        Left = 2.0

    box = FakeButton({}, world)
    box.styles = StyleDict({"CheckedImage": StyleBrush(FakeTexture(checked)),
                            "UncheckedImage": StyleBrush(FakeTexture(plain)), "Padding": Padding()})
    slider = FakeButton({}, world)
    slider.styles = StyleDict({"NormalThumbImage": StyleBrush(FakeTexture(thumb))})

    def setup(lua) -> None:
        put = lua.eval("function(k, v) Targets[k] = v end")
        put("/Script/SlateCore.CheckBoxStyle", checkbox_style)
        put("/Script/SlateCore.SliderStyle", slider_style)
        lua.eval("function(c, w) Others[c] = { w } end")("CheckBox", box)
        lua.eval("function(c, w) Others[c] = { w } end")("Slider", slider)

    # scan: the three pictures (two of the CheckBox, one of the Slider) are found
    scan_box = FakeButton({}, world)
    scan_box.styles = StyleDict({"CheckedImage": StyleBrush(SizedTexture(checked, 64, 64)),
                                 "UncheckedImage": StyleBrush(SizedTexture(plain, 64, 64)), "Padding": Padding()})
    scan_slider = FakeButton({}, world)
    scan_slider.styles = StyleDict({"NormalThumbImage": StyleBrush(SizedTexture(thumb, 64, 64))})
    lua, _lib = images_mod([], library=DumpingLibrary())
    put = lua.eval("function(k, v) Targets[k] = v end")
    put("/Script/SlateCore.CheckBoxStyle", checkbox_style)
    put("/Script/SlateCore.SliderStyle", slider_style)
    lua.eval("function(c, w) Others[c] = { w } end")("CheckBox", scan_box)
    lua.eval("function(c, w) Others[c] = { w } end")("Slider", scan_slider)
    fake_clock(lua)
    scan_images(lua, deep=True)
    tick(lua, 1005)
    found = sorted(row["ref"] for row in request_rows())
    check(found == sorted([checked, plain, thumb]), "the scan finds the CheckBox and Slider images", str(found))

    # apply: a picture with a translation is swapped; the struct goes back as a table
    reset_images()
    write_images_cache({checked: {"png": "C:/tmp/dst/c.png", "w": 64, "h": 64},
                        thumb: {"png": "C:/tmp/dst/t.png", "w": 64, "h": 64}})
    logs: list[str] = []
    lua2, lib2 = images_mod(logs)
    setup(lua2)
    lua2.execute("run_loops()")
    lua_type = lua2.eval("function(v) return type(v) end")
    style = box.styles
    check(lua_type(style) == "table", "the CheckBox gets its WidgetStyle back as a table", lua_type(style))
    ok = lua_type(style) == "table"
    check(ok and "/Engine/Transient" in getattr(style["CheckedImage"]["ResourceObject"], "name", ""),
          "the checked image gets the translated texture")
    check(ok and getattr(style["UncheckedImage"]["ResourceObject"], "name", "") == plain,
          "the image without a translation (parent struct field) stays as it was")
    check(ok and style["Padding"]["Left"] == 2.0, "the rest of the style (Padding) is copied")
    slider_style_now = slider.styles
    check(lua_type(slider_style_now) == "table"
          and "/Engine/Transient" in getattr(slider_style_now["NormalThumbImage"]["ResourceObject"], "name", ""),
          "the Slider too", str(logs[-3:]))
    check(lib2.imports == 2, "one import per texture", f"imports={lib2.imports}")


def test_images_apply_survives_an_error() -> None:
    print("== 8. I2: an error in the middle of apply does not leave applying stuck ==")
    os.makedirs(images_dir(), exist_ok=True)
    open(os.path.join(images_dir(), "enabled"), "w", encoding="utf-8").close()
    world = FakeWorld()
    broken_ref = "/Game/UI/A.A"
    good_ref = "/Game/UI/B.B"
    write_images_cache({
        broken_ref: {"png": "C:/tmp/dst/a.png", "w": 128, "h": 64},
        good_ref: {"png": "C:/tmp/dst/b.png", "w": 128, "h": 64},
    })
    broken = FakeImage(broken_ref, world)
    broken.Brush = BrokenBrush()
    good = FakeImage(good_ref, world)
    logs: list[str] = []
    lua, lib = images_mod(logs, images=[broken, good])
    lua.execute("run_loops()")
    # IM6: the pcall is per widget; before, the broken brush left every following widget without an image.
    check(lib.imports == 1 and is_ours(good.Brush.ResourceObject),
          "the good widget gets the image in the same tick as the broken brush", f"imports={lib.imports}")
    check(sum("faulty widget skipped" in line for line in logs) == 1, "the fault is logged once",
          str(logs[-3:]))

    broken.Brush.fail = False
    lua.execute("run_loops()")
    check(lib.imports == 1 and is_ours(good.Brush.ResourceObject),
          "the next tick does not redo the good widget", f"imports={lib.imports} logs={logs[-2:]}")


def reset_images() -> None:
    """images/ folder clean and enabled: each simulator test starts from scratch."""
    shutil.rmtree(images_dir(), ignore_errors=True)
    os.makedirs(images_dir(), exist_ok=True)
    open(os.path.join(images_dir(), "enabled"), "w", encoding="utf-8").close()


def fnv1a32(data: bytes) -> int:
    value = 0x811C9DC5
    for byte in data:
        value = ((value ^ byte) * 0x01000193) & 0xFFFFFFFF
    return value


def scan_images(lua, deep: bool = False) -> None:
    """Does what the UI does: leaves the trigger and lets the mod's loop run one tick."""
    name = "deepscan.now" if deep else "scan.now"
    with open(os.path.join(images_dir(), name), "w", encoding="utf-8") as fh:
        fh.write("1\n")
    lua.execute("run_loops()")


def request_rows() -> list[dict]:
    path = os.path.join(images_dir(), "requests.txt")
    rows: list[dict] = []
    if not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 7:
                continue
            rows.append({"id": parts[0], "ref": base64.b64decode(parts[1]).decode("utf-8"),
                         "png": base64.b64decode(parts[2]).decode("utf-8"), "mode": parts[6]})
    return rows


def scan_status() -> dict[str, int]:
    values: dict[str, int] = {}
    with open(os.path.join(images_dir(), "scan.status"), encoding="utf-8") as fh:
        for line in fh:
            key, _, raw = line.strip().partition("=")
            values[key] = int(raw)
    return values


def lua_name(ref: str) -> str:
    """The name images.lua uses in the id: what comes after the last dot, ASCII only."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", ref.rsplit(".", 1)[-1])


def is_ours(tex) -> bool:
    return "/Engine/Transient.Texture2D_" in getattr(tex, "name", "")


class FailingSetterImage(FakeImage):
    """Widget whose brush setter blows up while ``fail`` is true."""

    def __init__(self, ref: str, world: FakeWorld) -> None:
        super().__init__(ref, world)
        self.fail = True
        self.set_calls = 0

    def SetBrushResourceObject(self, tex) -> None:
        self.set_calls += 1
        if self.fail:
            raise RuntimeError("setter failed")
        super().SetBrushResourceObject(tex)

    def SetBrushFromTexture(self, tex, _match_size=None) -> None:
        self.set_calls += 1
        if self.fail:
            raise RuntimeError("setter failed")
        super().SetBrushFromTexture(tex, _match_size)


class FakeCombo:
    """Live ComboBoxString (transient name): what apply_combos touches."""

    seq = 0

    def __init__(self, options: list[str], selected: str) -> None:
        FakeCombo.seq += 1
        self.address = 0x7000 + FakeCombo.seq
        self.options = list(options)
        self.selected = selected
        self.opened = False
        self.refills = 0

    def GetFullName(self) -> str:
        return f"ComboBoxString /Engine/Transient.Combo_{self.address}"

    def IsOpen(self) -> bool:
        return self.opened

    def GetAddress(self) -> int:
        return self.address

    def GetOptionCount(self) -> int:
        return len(self.options)

    def GetSelectedOption(self) -> str:
        return self.selected

    def GetOptionAtIndex(self, index) -> str:
        return self.options[int(index)]

    def ClearOptions(self) -> None:
        self.options = []
        self.opened = False  # the engine closes the list (SComboBox::OnSelectionChanged_Internal)
        self.refills += 1

    def AddOption(self, option: str) -> None:
        self.options.append(option)

    def SetSelectedOption(self, option: str) -> None:
        self.selected = option
        self.selected_index = self.options.index(option) if option in self.options else -1


class NoImportLibrary(FakeLibrary):
    """ImportFileAsTexture2D never returns a texture (PNG deleted, folder moved)."""

    def ImportFileAsTexture2D(self, _world, png):
        self.imports += 1
        self.import_paths.append(str(png))
        return None


def test_dump_ids_are_stable() -> None:
    print("== 11. I5: the dump id comes from the ref (FNV-1a) and does not collide between boots ==")
    reset_images()
    refs = ["foobar", "/Game/A/Banner.Banner", "/Game/B/Banner.Banner",
            "/Game/UI/スタート.スタート", "/Game/UI/ボタン.ボタン"]
    expected = {ref: f"{fnv1a32(ref.encode('utf-8')):08x}_{lua_name(ref)}" for ref in refs}
    world = FakeWorld()

    def boot():
        images = [FakeImage(ref, world) for ref in refs]
        return images_mod([], images=images, library=DumpingLibrary())[0]

    scan_images(boot())
    first = {row["ref"]: row["id"] for row in request_rows()}
    check(first == expected, "id = FNV-1a 32 of the ref in hex + sanitized name", f"{first}")
    check(first["foobar"].startswith("bf9cf968_"), "known FNV-1a test vector (foobar)")
    check(first["/Game/A/Banner.Banner"] != first["/Game/B/Banner.Banner"],
          "same name in different folders does not collide")
    check(first["/Game/UI/スタート.スタート"] != first["/Game/UI/ボタン.ボタン"],
          "Japanese names (all become _) do not collide")

    scan_images(boot())  # another game boot: the old counter reset and the ids changed
    again = {row["ref"]: row["id"] for row in request_rows()[len(refs):]}
    check(again == first, "another boot gives the same ids", f"{again}")

    scan_images(boot(), deep=True)
    deep = {row["ref"]: row["id"] for row in request_rows() if row["mode"] == "deep"}
    check(deep and all(deep[ref] == f"{expected[ref].split('_', 1)[0]}_deep_{lua_name(ref)}" for ref in refs),
          "the deep scan uses another id (the bigger capture does not reuse the normal one)", f"{deep}")


def test_paths_are_relative_to_the_images_folder() -> None:
    print("== 12. I7: paths relative to the images/ folder (the old absolute ones still work) ==")
    reset_images()
    world = FakeWorld()
    lua, _lib = images_mod([], images=[FakeImage("/Game/UI/A.A", world)], library=DumpingLibrary())
    scan_images(lua)
    rows = request_rows()
    check(len(rows) == 1 and rows[0]["png"] == f"dump/{rows[0]['id']}.hdr",
          "requests.txt keeps the dump path relative to images/", str(rows))

    reset_images()
    absolute = os.path.join(TMP, "elsewhere", "old.png")
    write_images_cache({
        "/Game/UI/Rel.Rel": {"png": "dst/1.png", "w": 64, "h": 64},
        "/Game/UI/Abs.Abs": {"png": absolute, "w": 64, "h": 64},
    })
    lua, lib = images_mod([], images=[FakeImage("/Game/UI/Rel.Rel", world),
                                      FakeImage("/Game/UI/Abs.Abs", world)])
    lua.execute("run_loops()")
    got = [os.path.normpath(path) for path in lib.import_paths]
    check(os.path.normpath(os.path.join(images_dir(), "dst", "1.png")) in got,
          "the relative path in cache.lua becomes <images>/dst/1.png", str(got))
    check(os.path.normpath(absolute) in got, "the old absolute path still works", str(got))


def test_setter_failure_is_not_success() -> None:
    print("== 13. I7: a failing setter does not count as applied; retry every 30 s, at most 5 ==")
    reset_images()
    ref = "/Game/UI/Banner.Banner"
    write_images_cache({ref: {"png": "dst/1.png", "w": 64, "h": 64, "stamp": 1}})
    img = FailingSetterImage(ref, FakeWorld())
    logs: list[str] = []
    lua, _lib = images_mod(logs, images=[img])
    lua.execute("CLOCK = 1000; os.time = function() return CLOCK end")
    lua.execute("run_loops()")
    check(not any("[img] applied" in line for line in logs), "a setter that blew up does not log 'applied'",
          str(logs[-3:]))
    check(any("applying failed" in line for line in logs), "the setter failure is logged")
    after_first = img.set_calls
    lua.execute("run_loops()")
    check(img.set_calls == after_first, "does not retry before 30 s", f"{after_first}->{img.set_calls}")
    img.fail = False
    lua.execute("CLOCK = 1031; run_loops()")
    check(any("[img] applied" in line for line in logs) and is_ours(img.Brush.ResourceObject),
          "after 30 s it retries and applies")

    forever = FailingSetterImage(ref, FakeWorld())
    lua2, _lib2 = images_mod([], images=[forever])
    lua2.execute("CLOCK = 1000; os.time = function() return CLOCK end")
    for step in range(10):
        lua2.execute(f"CLOCK = {1000 + 31 * step}; run_loops()")
    check(forever.set_calls == 10, "at most 5 attempts (setter + fallback in each one)",
          f"set_calls={forever.set_calls}")


def test_import_failure_is_remembered() -> None:
    print("== 14. I7: a failing import is remembered (30 s, at most 5) instead of repeating on every tick ==")
    reset_images()
    ref = "/Game/UI/Banner.Banner"
    write_images_cache({ref: {"png": "dst/missing.png", "w": 64, "h": 64, "stamp": 1}})
    logs: list[str] = []
    lua, lib = images_mod(logs, images=[FakeImage(ref, FakeWorld())], library=NoImportLibrary())
    lua.execute("CLOCK = 1000; os.time = function() return CLOCK end")
    for _ in range(5):
        lua.execute("run_loops()")
    check(lib.imports == 1, "five ticks in a row try to import only once", f"imports={lib.imports}")
    lua.execute("CLOCK = 1031; run_loops()")
    check(lib.imports == 2, "after 30 s it tries again", f"imports={lib.imports}")
    for step in range(2, 12):
        lua.execute(f"CLOCK = {1000 + 31 * step}; run_loops()")
    check(lib.imports == 5, "and gives up on the fifth attempt", f"imports={lib.imports}")


def test_cache_reload_only_redoes_what_changed() -> None:
    print("== 15. I17: only re-imports the entry whose stamp changed; with no cache it does not walk widgets ==")
    reset_images()
    world = FakeWorld()
    ref_a, ref_b = "/Game/UI/A.A", "/Game/UI/B.B"
    write_images_cache({ref_a: {"png": "dst/a.png", "w": 64, "h": 64, "stamp": 1},
                        ref_b: {"png": "dst/b.png", "w": 64, "h": 64, "stamp": 1}}, version=1)
    image_a, image_b = FakeImage(ref_a, world), FakeImage(ref_b, world)
    logs: list[str] = []
    lua, lib = images_mod(logs, images=[image_a, image_b])
    lua.execute("run_loops()")
    check(lib.imports == 2, "first version imports both", f"imports={lib.imports}")

    write_images_cache({ref_a: {"png": "dst/a.png", "w": 64, "h": 64, "stamp": 1},
                        ref_b: {"png": "dst/b.png", "w": 64, "h": 64, "stamp": 2}}, version=2)
    shown_a = image_a.Brush.ResourceObject
    lua.execute("run_loops()")
    check(lib.imports == 3, "new version: only B (new stamp) is re-imported", f"imports={lib.imports}")
    check(image_a.Brush.ResourceObject is shown_a, "A is not touched")
    check(is_ours(image_b.Brush.ResourceObject) and image_b.Brush.ResourceObject is not shown_a,
          "B shows the new texture")

    lua.execute("Binds[0x78]()")  # F9: reapply everything, on purpose
    check(lib.imports == 5, "F9 still re-imports everything", f"imports={lib.imports}")

    write_images_cache({}, version=3)
    lua.execute("run_loops()")
    before = lua.eval("Calls.Image")
    lua.execute("run_loops(); run_loops()")
    check(lua.eval("Calls.Image") == before, "with an empty cache the periodic apply does not walk the widgets",
          f"{before}->{lua.eval('Calls.Image')}")


def test_scan_does_at_most_8_dumps_per_callback() -> None:
    print("== 16. I18: at most 8 dumps per callback; the rest on the next tick; diagnostics in a single log ==")
    reset_images()
    world = FakeWorld()
    refs = [f"/Game/UI/T{number:02d}.T{number:02d}" for number in range(20)]
    logs: list[str] = []
    lua, _lib = images_mod(logs, images=[FakeImage(ref, world) for ref in refs], library=DumpingLibrary())
    sizes, statuses = [], []
    for _ in range(3):
        scan_images(lua)
        sizes.append(len(request_rows()))
        statuses.append(scan_status())
    check(sizes == [8, 16, 20], "8 + 8 + 4 dumps in three callbacks", str(sizes))
    check([s["count"] for s in statuses] == [8, 8, 4], "the status counts what each callback captured",
          str(statuses))
    check([s.get("more") for s in statuses] == [1, 1, 0], "the status says when textures were left for the next tick",
          str(statuses))
    check(not any("[diag-img]" in line for line in logs), "while there is more, the diagnostics do not run")
    scan_images(lua)
    diag = [line for line in logs if "[diag-img]" in line]
    check(len(diag) == 1 and diag[0].count("\n") >= 20, "the diagnostics come out in a single log", f"{len(diag)} logs")

    reset_images()
    broken_logs: list[str] = []
    lua2, _lib2 = images_mod(broken_logs, images=[FakeImage(ref, world) for ref in refs])  # exports nothing
    scan_images(lua2)
    status = scan_status()
    check(status["count"] == 0 and status.get("more") == 1,
          "a dump that fails also counts toward the limit: the scan does not end with 0", str(status))
    check(not any("[diag-img]" in line for line in broken_logs),
          "with 0 captured but textures still in the queue, the diagnostics do not run")
    scan_images(lua2)
    scan_images(lua2)  # 8 + 8 + 4 attempts: the queue is done
    check(scan_status().get("more") == 0 and any("[diag-img]" in line for line in broken_logs),
          "only when the queue ends (0 captured, nothing more) do the diagnostics run")


def test_only_textures_we_imported_are_remapped() -> None:
    print("== 17. I19: only a texture the mod imported gets translated again ==")
    reset_images()
    world = FakeWorld()
    ref = "/Game/UI/A.A"
    write_images_cache({ref: {"png": "dst/a.png", "w": 64, "h": 64, "stamp": 1}}, version=1)
    saved = FakeImage(ref, world)
    other = FakeImage(ref, world)
    lua, lib = images_mod([], images=[saved, other])
    lua.execute("run_loops()")
    check(lib.imports == 1 and is_ours(saved.Brush.ResourceObject), "first application")

    thumb = FakeTexture("Texture2D /Engine/Transient.SaveThumb_9")  # the game's save thumbnail
    saved.Brush.ResourceObject = thumb
    write_images_cache({ref: {"png": "dst/a.png", "w": 64, "h": 64, "stamp": 2}}, version=2)
    lua.execute("run_loops()")
    check(saved.Brush.ResourceObject is thumb, "the game's thumbnail does not get the old translation",
          getattr(saved.Brush.ResourceObject, "name", ""))
    check(is_ours(other.Brush.ResourceObject) and other.Brush.ResourceObject is not thumb
          and lib.imports == 2, "the widget that showed ours gets the new version", f"imports={lib.imports}")


def write_combo_file(version: int, mapping: dict[str, str]) -> None:
    body = ", ".join(f'["{key}"] = "{value}"' for key, value in mapping.items())
    with open(os.path.join(images_dir(), "combo.lua"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(f"-- version {version}\nreturn {{ {body} }}\n")


class FakeTextCache:
    """Stands in for main.lua's combo_option_text: the text cache plus the pending queue."""

    def __init__(self) -> None:
        self.translations: dict[str, str] = {}
        self.requested: list[str] = []

    def __call__(self, text):
        if text in self.translations:
            return self.translations[text]
        self.requested.append(text)
        return None


def test_combo_options_are_text() -> None:
    print("== 17b. combo options are text: text cache, AI queue, no fixed list ==")
    reset_images()
    texts = FakeTextCache()
    screen = FakeCombo(["フルスクリーン", "ボーダーレスウィンドウ", "ウィンドウ"], "ボーダーレスウィンドウ")
    lua, _lib = images_mod([], combos=[screen], translate=texts)
    lua.execute("run_loops()")
    check(screen.options == ["フルスクリーン", "ボーダーレスウィンドウ", "ウィンドウ"],
          "no translation yet: the combo stays as it is (no fixed English list)", str(screen.options))
    check(set(texts.requested) == {"フルスクリーン", "ボーダーレスウィンドウ", "ウィンドウ"},
          "the options go to the AI queue like any text", str(texts.requested))

    texts.translations.update({"フルスクリーン": "Tela cheia", "ボーダーレスウィンドウ": "Janela sem borda",
                               "ウィンドウ": "Janela"})
    lua.execute("run_loops()")
    check(screen.options == ["Tela cheia", "Janela sem borda", "Janela"] and screen.selected == "Janela sem borda",
          "the translation arrived: options in the profile's language and the choice kept",
          f"{screen.options} / {screen.selected}")

    texts.translations["ボーダーレスウィンドウ"] = "Janela sem bordas"
    lua.execute("run_loops()")
    check(screen.options == ["Tela cheia", "Janela sem bordas", "Janela"] and screen.selected == "Janela sem bordas",
          "a translation fixed later (Texts tab) reaches the already translated combo",
          f"{screen.options} / {screen.selected}")

    # The game fills the combo again with its own options (menu reopened).
    screen.options = ["フルスクリーン", "ボーダーレスウィンドウ", "ウィンドウ"]
    screen.selected = "フルスクリーン"
    lua.execute("run_loops()")
    check(screen.options == ["Tela cheia", "Janela sem bordas", "Janela"] and screen.selected == "Tela cheia",
          "the game filled the combo again: translates again", f"{screen.options} / {screen.selected}")

    os.remove(os.path.join(images_dir(), "enabled"))
    quality = FakeCombo(["高", "中"], "高")
    texts.translations.update({"高": "Alta", "中": "Média"})
    lua.eval("function(c) table.insert(Combos, c) end")(quality)
    lua.execute("run_loops()")
    check(quality.options == ["Alta", "Média"], "with image translation off the combos still translate",
          str(quality.options))


def test_combo_open_or_with_twin_options() -> None:
    print("== 17c. an open drop-down list is left alone; two options with one translation stay two ==")
    reset_images()
    texts = FakeTextCache()
    texts.translations.update({"高": "High", "低": "Low"})
    combo = FakeCombo(["高", "低"], "低")
    combo.opened = True
    lua, _lib = images_mod([], combos=[combo], translate=texts)
    lua.execute("run_loops()")
    check(combo.opened and combo.options == ["高", "低"] and combo.refills == 0,
          "the list the player has open does not close under the pointer", f"{combo.options} open={combo.opened}")
    texts.translations["低"] = "Lower"  # fixed meanwhile: the pass after the list closes uses the new text
    combo.opened = False
    lua.execute("run_loops()")
    lua.execute("run_loops()")
    check(combo.options == ["High", "Lower"] and combo.selected == "Lower" and combo.refills == 1,
          "it is translated once it closes, only once", f"{combo.options} / {combo.selected} / {combo.refills}")
    texts.translations["低"] = "Low"
    combo.opened = True
    lua.execute("run_loops()")
    combo.opened = False
    lua.execute("run_loops()")
    check(combo.options == ["High", "Low"] and combo.selected == "Low",
          "a list already translated and open keeps the game's options behind it", f"{combo.options} / {combo.selected}")

    twins = FakeTextCache()
    twins.translations.update({"高": "High", "強": "High", "低": "Low"})
    effect = FakeCombo(["高", "強", "低", "低"], "強")
    lua2, _lib2 = images_mod([], combos=[effect], translate=twins)
    lua2.execute("run_loops()")
    lua2.execute("run_loops()")
    check(effect.selected_index == 1 and [text.strip() for text in effect.options] == ["High", "High", "Low", "Low"],
          "the second of two options with one translation stays selected", f"{effect.options} / {effect.selected_index}")
    check(effect.options[2] == effect.options[3] and effect.refills == 1,
          "options the game itself repeats stay equal, and nothing is filled again", f"{effect.options} / {effect.refills}")
    # "Low" and "low" are one option to the engine (FString compares with no regard to case)
    cased = FakeTextCache()
    cased.translations.update({"弱": "Low", "低": "low", "英語": "English"})
    quality = FakeCombo(["弱", "低", "英語", "English", "ENGLISH"], "低")
    lua3, _lib3 = images_mod([], combos=[quality], translate=cased)
    lua3.execute("run_loops()")
    check(quality.options[:2] == ["Low", "low "] and quality.selected_index == 1,
          "two translations that differ only in case are told apart too", f"{quality.options} / {quality.selected_index}")
    check(quality.options[2:] == ["English ", "English", "ENGLISH"],
          "the space goes on the translation, never on an option of the game", str(quality.options))


def test_profile_combos_reach_the_game() -> None:
    print("== 18. 5.6: a game's combos arrive through images/combo.lua, not hard-coded ==")
    reset_images()
    combo = FakeCombo(["オン", "ゲーム専用"], "ゲーム専用")
    lua, _lib = images_mod([], combos=[combo])
    lua.execute("run_loops()")
    check(combo.options == ["オン", "ゲーム専用"], "with no combo.lua and no text cache, nothing changes",
          str(combo.options))
    write_combo_file(1, {"ゲーム専用": "Game only"})
    texts = FakeTextCache()
    texts.translations.update({"オフ": "Off", "ゲーム専用": "Exclusive to the game"})
    other = FakeCombo(["オフ", "ゲーム専用"], "オフ")
    lua2, _lib2 = images_mod([], combos=[other], translate=texts)
    lua2.execute("run_loops()")
    check(other.options == ["Off", "Game only"], "the profile's combo_text wins over the text cache translation",
          str(other.options))
    write_combo_file(2, {"ゲーム専用": "Game exclusive"})
    again = FakeCombo(["ゲーム専用"], "ゲーム専用")
    lua2.eval("function(c) table.insert(Combos, c) end")(again)
    lua2.execute("run_loops()")
    check(again.options == ["Game exclusive"], "a new combo.lua (new version) is read without restarting the game",
          str(again.options))


class SizedTexture(FakeTexture):
    """Texture of a given size, with an address (the name cache keys on it)."""

    def __init__(self, name: str, w: int, h: int) -> None:
        super().__init__(name)
        self.w, self.h = w, h

    def Blueprint_GetSizeX(self) -> int:
        return self.w

    def Blueprint_GetSizeY(self) -> int:
        return self.h

    def GetAddress(self) -> int:
        return id(self)

    def SetForceMipLevelsToBeResident(self, *_args) -> None:
        self.mips = getattr(self, "mips", 0) + 1


def sized_image(ref: str, w: int, h: int, world: FakeWorld) -> FakeImage:
    image = FakeImage(ref, world)
    image.Brush = FakeBrush(SizedTexture(ref, w, h))
    return image


def fake_clock(lua, start: int = 1000) -> None:
    lua.execute(f"CLOCK = {start}; os.time = function() return CLOCK end")


def tick(lua, clock: int | None = None) -> None:
    lua.execute(("CLOCK = %d; " % clock if clock is not None else "") + "run_loops()")


def test_scan_is_a_session_in_the_mod() -> None:
    print("== 19. IM5: one scan.now is enough; the mod goes batch by batch without Python asking ==")
    reset_images()
    world = FakeWorld()
    refs = [f"/Game/UI/S{number:02d}.S{number:02d}" for number in range(20)]
    logs: list[str] = []
    lua, _lib = images_mod(logs, images=[FakeImage(ref, world) for ref in refs], library=DumpingLibrary())
    scan_images(lua)  # a single trigger
    sizes = [len(request_rows())]
    for _ in range(4):
        lua.execute("run_loops()")  # no new scan.now
        sizes.append(len(request_rows()))
    check(sizes[:3] == [8, 16, 20] and sizes[-1] == 20, "8 + 8 + 4 with no new request", str(sizes))
    check(scan_status().get("more") == 0, "the last batch says it is over", str(scan_status()))
    check(not lua.eval("M.stats().scanning"), "the session ended")
    check(any("finished (%d texture(s))" in line and line.endswith("scan 20") for line in logs),
          "the log gives the scan total", str(logs[-3:]))

    lua.execute("Binds[0x77]()")  # F8 in the game: a key press also starts a session
    check(not any("[img] manual scan failed" in line for line in logs), "the scan key works")


def test_scan_survives_a_broken_widget() -> None:
    print("== 20. IM6: a faulty widget in the scan does not bring the batch down; status always written ==")
    reset_images()
    world = FakeWorld()
    broken = FakeImage("/Game/UI/A.A", world)
    broken.Brush = BrokenBrush()
    good = FakeImage("/Game/UI/B.B", world)
    logs: list[str] = []
    lua, _lib = images_mod(logs, images=[broken, good], library=DumpingLibrary())
    scan_images(lua)
    rows = request_rows()
    check([row["ref"] for row in rows] == ["/Game/UI/B.B"], "the good widget is dumped", str(rows))
    status_path = os.path.join(images_dir(), "scan.status")
    check(os.path.isfile(status_path) and scan_status().get("count") == 1, "scan.status written",
          str(os.path.isfile(status_path)))


def test_mips_wait_follows_the_texture() -> None:
    print("== 21. IM9: the mips wait follows the texture size, and the request expires ==")
    reset_images()
    world = FakeWorld()
    big = sized_image("/Game/UI/Big.Big", 4096, 1024, world)
    logs: list[str] = []
    lua, _lib = images_mod(logs, images=[big], library=DumpingLibrary())
    fake_clock(lua)
    scan_images(lua, deep=True)  # limit 4096: it used to dump in the same tick, without mips
    check(not request_rows() and big.Brush.ResourceObject.mips == 1, "first tick only requests the mips",
          str(request_rows()))
    tick(lua, 1002)
    check(not request_rows(), "before 4 s it does not dump")
    tick(lua, 1005)
    rows = request_rows()
    check(len(rows) == 1 and rows[0]["mode"] == "deep", "after 4 s it dumps", str(rows))

    lua.execute("CLOCK = 1100")
    scan_images(lua, deep=True)  # request from 100 s ago: the mips are no longer guaranteed
    check(big.Brush.ResourceObject.mips == 2 and len(request_rows()) == 1,
          "old request is made again before the dump", f"mips={big.Brush.ResourceObject.mips}")
    tick(lua, 1105)
    check(len(request_rows()) == 2, "and the dump goes out after the new wait", str(len(request_rows())))


class Canvas:
    def __init__(self, rt) -> None:
        self.rt = rt

    def K2_DrawTexture(self, *_args) -> None:
        self.rt.drawn = True


class RenderTarget(FakeRenderTarget):
    drawn = False


class RenderLibrary(FakeLibrary):
    """Render targets: the widget context draws nothing (empty PNG of the same size); the world draws."""

    BLANK = 49_000

    def __init__(self) -> None:
        super().__init__()
        self.contexts: list[str] = []

    def CreateRenderTarget2D(self, *_args):
        return RenderTarget()

    def BeginDrawCanvasToRenderTarget(self, context, rt, canvas_out, _size_out, _context_out):
        canvas_out["Canvas"] = Canvas(rt)
        self.contexts.append(type(context).__name__)

    def EndDrawCanvasToRenderTarget(self, *_args):
        pass

    def ReleaseRenderTarget2D(self, _rt):
        pass

    def ExportRenderTarget(self, context, rt, folder, name):
        os.makedirs(folder, exist_ok=True)
        size = self.BLANK
        if rt.drawn and isinstance(context, FakeWorld):
            size = 60_000
        with open(os.path.join(folder, name), "wb") as fh:
            fh.write(b"\0" * size)


def test_empty_render_target_is_told() -> None:
    print("== 22. IM-L4: an empty render target (the size of a cleared-only one) tries the next context ==")
    reset_images()
    world = FakeWorld()
    first = sized_image("/Game/UI/Wide1.Wide1", 3000, 1200, world)
    second = sized_image("/Game/UI/Wide2.Wide2", 3000, 1200, world)
    logs: list[str] = []
    lib = RenderLibrary()
    lua, _lib = images_mod(logs, images=[first, second], library=lib)
    fake_clock(lua)
    scan_images(lua)  # mips requested
    tick(lua, 1005)
    rows = request_rows()
    check(len(rows) == 2 and all(row["png"].endswith(".png") for row in rows),
          "the widget's RT (empty, ~49 KB) does not count; the world's does", str(rows))
    check(lib.contexts[:2] == ["FakeImage", "FakeImage"] and lib.contexts[2] == "FakeWorld",
          "tried the widget (two blends) and then the world", str(lib.contexts))
    check(lib.contexts[3] == "FakeWorld", "the second texture starts with the context that worked",
          str(lib.contexts))


def test_dump_pixels_per_callback() -> None:
    print("== 23. IM16: render-target megapixel limit per callback; name cached by address ==")
    reset_images()
    world = FakeWorld()
    images = [sized_image(f"/Game/UI/H{n}.H{n}", 4096, 4096, world) for n in range(3)]
    lua, _lib = images_mod([], images=images, library=DumpingLibrary())
    fake_clock(lua)
    scan_images(lua, deep=True)  # mips of the three
    counts = []
    for step in range(3):
        tick(lua, 1005 + step)
        counts.append(scan_status()["count"])
    check(counts == [1, 1, 1], "one 4096x4096 texture per callback (16 MP)", str(counts))

    reset_images()
    ref = "/Game/UI/Name.Name"
    write_images_cache({ref: {"png": "dst/n.png", "w": 64, "h": 64, "stamp": 1}})
    image = sized_image(ref, 64, 64, world)
    original = image.Brush.ResourceObject
    lua2, _lib2 = images_mod([], images=[image])
    fake_clock(lua2)
    image.Brush.ResourceObject = original  # the game hands the original back on every tick
    for step in range(6):
        image.Brush.ResourceObject = original
        tick(lua2, 1000 + 10 * step)
    check(original.usages <= 2, "GetFullName of the same texture does not run on every tick",
          f"usages={original.usages}")


def test_old_trigger_is_ignored() -> None:
    print("== 24. IM21: an old trigger (game closed when it was written) is ignored ==")
    import time  # noqa: PLC0415

    reset_images()
    logs: list[str] = []
    lua, _lib = images_mod(logs, images=[FakeImage("/Game/UI/A.A", FakeWorld())], library=DumpingLibrary())
    with open(os.path.join(images_dir(), "deepscan.now"), "w", encoding="utf-8") as fh:
        fh.write(f"{int(time.time()) - 600}\n")
    lua.execute("run_loops()")
    check(not request_rows() and any("old trigger ignored" in line for line in logs),
          "deepscan.now from 10 min ago: nothing", str(logs[-2:]))
    check(not os.path.exists(os.path.join(images_dir(), "deepscan.now")), "and the trigger is removed from disk")
    with open(os.path.join(images_dir(), "scan.now"), "w", encoding="utf-8") as fh:
        fh.write(f"{int(time.time())}\n")
    lua.execute("run_loops()")
    check(len(request_rows()) == 1, "a trigger with the current time counts", str(request_rows()))


def test_failing_targets_are_given_up() -> None:
    print("== 25. IM22: a targets.txt entry that never dumps is given up ==")
    reset_images()
    assets = [f"/Game/UI/Off{n}.Off{n}" for n in range(9)]
    with open(os.path.join(images_dir(), "targets.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(assets) + "\n")
    logs: list[str] = []
    lua, _lib = images_mod(logs)  # no world: the dump fails
    for asset in assets:
        lua.eval("function(k, v) Targets[k] = v end")(asset, FakeTexture(asset))
    statuses = []
    for _ in range(4):
        scan_images(lua)
        statuses.append(scan_status())
        lua.execute("run_loops()")  # second batch, if any
        statuses.append(scan_status())
    tries = sum("no world context" in line for line in logs)
    check(tries == 27, "each target tries 3 times (one per scan)", f"attempts={tries}")
    check(statuses[-1]["more"] == 0 and statuses[-1]["count"] == 0, "the scan ends (more=0)", str(statuses[-2:]))
    check(sum("target given up" in line for line in logs) == 9, "and the log reports the give-up of each one")


def test_busy_is_let_go() -> None:
    print("== 26. IM23: a callback that never ran does not hold the loop forever ==")
    reset_images()
    combo = FakeCombo(["高"], "高")
    texts = FakeTextCache()
    texts.translations["高"] = "Alta"
    logs: list[str] = []
    lua, _lib = images_mod(logs, combos=[combo], translate=texts)
    fake_clock(lua)
    lua.execute("REAL_EGT = ExecuteInGameThread; ExecuteInGameThread = function(fn) end")
    tick(lua)  # the game lost the callback: busy stays true
    lua.execute("ExecuteInGameThread = REAL_EGT")
    tick(lua, 1010)
    check(combo.options == ["高"], "before 30 s the loop still waits", str(combo.options))
    tick(lua, 1031)
    check(combo.options == ["Alta"] and any("did not finish" in line for line in logs),
          "after 30 s it goes on and says so in the log", str(combo.options))


def test_tables_do_not_only_grow() -> None:
    print("== 27. IM-L8: the memo of a vanished widget is forgotten; a transient is not remembered ==")
    reset_images()
    world = FakeWorld()
    ref = "/Game/UI/Gone.Gone"
    write_images_cache({ref: {"png": "dst/g.png", "w": 64, "h": 64, "stamp": 1}})
    gone = FakeImage(ref, world)
    transient = FakeImage("Texture2D /Engine/Transient.Thumb_1", world)
    lua, _lib = images_mod([], images=[gone, transient], library=DumpingLibrary())
    fake_clock(lua)
    tick(lua)
    check(lua.eval("M.stats().applied") == 1, "the applied widget has a memo")
    lua.execute("table.remove(Imgs, 1)")  # the screen closed
    tick(lua, 1100)
    check(lua.eval("M.stats().applied") == 0, "the memo of the vanished widget goes away", str(lua.eval("M.stats().applied")))
    scan_images(lua)
    check(lua.eval("M.stats().dumped") == 0 and not request_rows(),
          "a transient texture neither becomes a request nor stays in memory")


def check(cond: bool, label: str, detail: str = "") -> None:
    if cond:
        print(f"  [PASS] {label}")
    else:
        print(f"  [FAIL] {label} {detail}")
        failures.append(label)


def test_the_mod_starts_no_program() -> None:
    """In a game a console window opens for each one. It takes the front while the game loads, and Unreal
    can then stay "inactive": every button lights up and none of them works (uetl/game_window.py)."""
    print("== 28. the mod starts no program ==")
    found = []
    for folder, _dirs, names in os.walk(os.path.join(ROOT, "ue4ss")):
        for name in names:
            if not name.endswith(".lua"):
                continue
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                for number, line in enumerate(fh, 1):
                    if re.search(r"\bos\s*\.\s*execute\b|\bio\s*\.\s*popen\b", line.split("--", 1)[0]):
                        found.append(f"{name}:{number}")
    check(not found, "no os.execute and no io.popen in its code", str(found))
    for on in (False, True):
        shutil.rmtree(images_dir(), ignore_errors=True)
        if on:  # as UETranslator leaves it when the images are turned on
            os.makedirs(images_dir())
            open(os.path.join(images_dir(), "enabled"), "w", encoding="utf-8").close()
        lua, _lib = images_mod([], images=[FakeImage("/Game/UI/Logo.Logo", FakeWorld())])
        lua.execute("run_loops()")
        started = list(lua.globals().Programs.values())
        check(not started, f"none when the game starts, images {'on' if on else 'off'}", str(started))


def runtime():
    try:
        from lupa import lua54  # type: ignore

        return lua54.LuaRuntime()
    except Exception:  # noqa: BLE001
        return LuaRuntime()


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    if os.path.isdir(TMP):
        shutil.rmtree(TMP)
    os.makedirs(os.path.join(MOD, "scripts"), exist_ok=True)

    print("== 1. main.lua syntax ==")
    lua = runtime()
    with open(MAIN_LUA, encoding="utf-8") as fh:
        src = fh.read()
    load = lua.eval("function(src) return load(src, 'main.lua') end")
    chunk, err = load(src), None
    if chunk is None:
        err = lua.eval("function() return _ERR end")  # not used, kept simple
    check(chunk is not None, "main.lua compiles", str(err or ""))
    check("RegisterHook" in src, "uses RegisterHook")
    check("Conv_StringToText" in src, "creates FText (no size limit)")
    check("pending.txt" in src, "writes pending.txt")
    check("cache.lua" in src, "reads cache.lua")

    print("== 1b. images.lua syntax ==")
    with open(IMAGES_LUA, encoding="utf-8") as fh:
        img_src = fh.read()
    img_chunk = lua.eval("function(src) return load(src, 'images.lua') end")(img_src)
    check(img_chunk is not None, "images.lua compiles")
    check("ImportFileAsTexture2D" in img_src, "imports the translated texture")
    check("SetBrushResourceObject" in img_src, "swaps the UImage brush")
    check("SetStyle" in img_src, "swaps the UButton style")
    check("ComboBoxString" in img_src, "translates ComboBoxString options")
    check("requests.txt" in img_src, "writes requests.txt")
    check("scan.now" in img_src, "accepts a scan trigger from the UI")
    check('"/enabled"' in img_src, "respects the UI on/off switch")
    check("IsVisible" in img_src and "visible_only" in img_src,
          "scans only visible widgets")
    check("max_scan_pixels_total" in img_src and "scan.status" in img_src,
          "limits the batch by pixels and reports progress")

    print("== 1c. the probes compile ==")
    probes_dir = os.path.join(ROOT, "tests", "probes")
    for name in sorted(os.listdir(probes_dir)):
        if not name.endswith(".lua"):
            continue
        with open(os.path.join(probes_dir, name), encoding="utf-8") as fh:
            source = fh.read()
        chunk = lua.eval("function(src) return load(src, 'probe.lua') end")(source)
        check(chunk is not None, f"{name} compiles")

    print("== 2. simulates the mod writing requests ==")
    textos = ["ゲームを開始する", "はい", "音量", "セーブデータを削除します。よろしいですか？"]
    with open(os.path.join(MOD, "pending.txt"), "w", encoding="utf-8", newline="\n") as fh:
        for t in textos:
            fh.write(base64.b64encode(t.encode("utf-8")).decode("ascii") + "\n")
    # incomplete line (the mod may be writing): must be ignored
    with open(os.path.join(MOD, "pending.txt"), "a", encoding="utf-8", newline="\n") as fh:
        fh.write(base64.b64encode("途中".encode("utf-8")).decode("ascii"))

    print("== 3. bridge --once --fake-ai ==")
    res = subprocess.run(
        [sys.executable, os.path.join(ROOT, "uetl.py"), "bridge",
         "--mod-dir", MOD, "--store", STORE, "--once", "--fake-ai"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    print(res.stdout.strip()[-1200:])
    if res.returncode != 0:
        print(res.stderr)
    check(res.returncode == 0, "bridge finished without error")

    cache_path = os.path.join(MOD, "cache.lua")
    check(os.path.exists(cache_path), "cache.lua created")
    cache_src = open(cache_path, encoding="utf-8").read()
    check(cache_src.startswith("-- version"), "cache.lua with a version line")

    print("== 4. cache.lua loads in Lua and has the translations ==")
    chunk = lua.eval("function(src) return load(src, 'cache.lua') end")(cache_src)
    check(chunk is not None, "cache.lua compiles")
    table = chunk()
    lua.globals().tbl = table
    count = lua.eval("function(t) local n = 0 for _ in pairs(t) do n = n + 1 end return n end")(table)
    check(count == len(textos), f"cache has {len(textos)} entries", f"has {count}")
    for t in textos:
        val = lua.eval("function(t, k) return t[k] end")(table, t)
        check(isinstance(val, str) and val.startswith("EN:"), f"translation present for {t!r}", str(val))

    print("== 5. store keeps the originals ==")
    data = json.load(open(STORE, encoding="utf-8"))
    sources = {e["source"] for e in data["entries"]}
    for t in textos:
        check(t in sources, f"{t!r} in translations.json")

    print("== 6. Lua escaping of dangerous strings ==")
    sys.path.insert(0, ROOT)
    from uetl.bridge import lua_quote

    tricky = 'he said "hi"\nline 2\\end'
    code = f"local s = {lua_quote(tricky)}\nreturn s"
    back = lua.eval("function(c) return load(c)() end")(code)
    check(back == tricky, "lua_quote preserves quotes/backslash/newline", repr(back))

    test_images_reapply_when_game_restores_original()
    test_images_apply_survives_an_error()
    test_button_style_goes_as_plain_tables()
    test_checkbox_and_slider_styles()
    test_probe_dump_does_not_write_a_request()
    test_end_is_called_when_begin_fails()
    test_dump_ids_are_stable()
    test_paths_are_relative_to_the_images_folder()
    test_setter_failure_is_not_success()
    test_import_failure_is_remembered()
    test_cache_reload_only_redoes_what_changed()
    test_scan_does_at_most_8_dumps_per_callback()
    test_only_textures_we_imported_are_remapped()
    test_combo_options_are_text()
    test_combo_open_or_with_twin_options()
    test_profile_combos_reach_the_game()
    test_scan_is_a_session_in_the_mod()
    test_scan_survives_a_broken_widget()
    test_mips_wait_follows_the_texture()
    test_empty_render_target_is_told()
    test_dump_pixels_per_callback()
    test_old_trigger_is_ignored()
    test_failing_targets_are_given_up()
    test_busy_is_let_go()
    test_tables_do_not_only_grow()
    test_the_mod_starts_no_program()

    print()
    if failures:
        print(f"FAILURES ({len(failures)}): " + ", ".join(failures))
        return 1
    import shutil as _sh  # remove temporaries
    _sh.rmtree(TMP, ignore_errors=True)
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
