"""Runs main.lua in a simulated UE4SS (real Lua via lupa) to prove the logic:

  SetText hook with Japanese -> pending.txt -> bridge -> cache.lua -> hook returns English
  sweep (FindAllOf) -> applies the translation to text set in the editor

It does not replace an in-game test, but it exercises exactly the same Lua code
and the same bridge file protocol.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import types
import subprocess
import sys

from lupa import LuaRuntime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, "tests", "_tmp_lua")
MOD = os.path.join(TMP, "Mods", "uetl_translator")
STORE = os.path.join(TMP, "translations.json")
MAIN_LUA = os.path.join(ROOT, "ue4ss", "uetl_translator", "scripts", "main.lua")

JP = "ゲームを開始する"
JP_DESIGN = "設定"
failures: list[str] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}{'' if cond else '  ' + detail}")
    if not cond:
        failures.append(label)


# ------------------------------------------------------- fake UE objects

class FText:
    def __init__(self, s=""):
        self.s = s

    def ToString(self):
        return self.s

    def type(self):
        return "FText"

    def __repr__(self):
        return f"FText({self.s!r})"


class Param:
    """Simulates RemoteUnrealParam (the hook's Context and arguments)."""

    def __init__(self, inner):
        self.inner = inner

    def get(self):
        return self.inner

    def set(self, value):
        self.inner = value

    def type(self):
        return "RemoteUnrealParam"


class Widget:
    def __init__(self, name="FakeTextBlock", text=""):
        self.name = name
        self.text = FText(text)
        self.set_calls = 0

    def IsValid(self):
        return True

    def GetFullName(self):
        return f"TextBlock /Game/Test.{self.name}"

    def GetPropertyValue(self, prop):
        return Param(self.text) if prop == "Text" else None

    def SetPropertyValue(self, prop, value):
        if prop == "Text":
            self.text = value

    def SetText(self, ft):
        self.set_calls += 1
        self.text = ft


class Kismet:
    def IsValid(self):
        return True

    def Conv_StringToText(self, s):
        return Param(FText(s))

    def Conv_TextToString(self, ft):
        ft = ft.inner if isinstance(ft, Param) else ft
        return Param(FText(ft.s if isinstance(ft, FText) else str(ft)))


STUBS = """
Hooks = {}
World = { TextBlock = {}, RichTextBlock = {} }
Functions = {}  -- "class path:function" -> the function object, under the class that declares it
function StaticFindObject(path)
  if Functions[path] then return Functions[path] end
  if path == "/Script/Engine.Default__KismetTextLibrary" then return KismetObj end
  if path == "/Engine/EngineFonts/Roboto.Roboto" then return FontObj end
  return nil
end
HookRegs = {}
-- /Script/...: 2nd argument = pre, 3rd = post. Another path (Blueprint): the 2nd is the post,
-- the 3rd does nothing.
function RegisterHook(path, a, b)
  HookRegs[path] = (HookRegs[path] or 0) + 1
  if path:sub(1, 8) == "/Script/" then Hooks[path] = { pre = a, post = b } else Hooks[path] = { post = a } end
end
function FindAllOf(cls) return World[cls] or {} end
DelayFns = {}
function ExecuteWithDelay(_ms, fn) table.insert(DelayFns, fn); fn() end
function run_delayed() for _, fn in ipairs(DelayFns) do fn() end end
Loops = {}
function LoopAsync(_ms, fn) table.insert(Loops, fn) end
function run_loops() for _, fn in ipairs(Loops) do fn() end end
GameThreadCalls = 0
function ExecuteInGameThread(fn) GameThreadCalls = GameThreadCalls + 1; fn() end
KeyBinds = {}
function RegisterKeyBind(code, fn) KeyBinds[code] = fn end
function add_widget(cls, w) table.insert(World[cls], w) end
-- Calls the hook of the world's only combo, with a ctx built here in Lua (ctx:get() returns
-- the combo).
function call_combo_hook(name, kind, a, b)
  local combo = World.ComboBoxString[1]
  local ctx = { get = function() return combo end }
  return Hooks['/Script/UMG.ComboBoxString:' .. name][kind](ctx, a, b)
end
"""


def run_mod(messages: list[str], widgets: list[Widget] | None = None, settle_ms: int | None = 0,
            patch: dict[str, str] | None = None, before_boot=None):
    """Loads the mod in a fresh Lua; `widgets` enter the world before boot.

    `settle_ms` replaces the mod's CONFIG.settle_ms (the typing animation wait, M1):
    0 (the default here) requests each text immediately, as the older sections expect; None
    uses the file's value. The wait has its own section (26). `patch` replaces pieces of the
    source (a constant, so the test fits in a few laps); `before_boot(lua)` runs before the mod.
    """
    lua = LuaRuntime()
    lua.execute(STUBS)
    lua.globals().KismetObj = Kismet()
    lua.globals().print = lambda *a: messages.append(" ".join(str(x) for x in a))
    for w in widgets or []:
        lua.globals().add_widget("TextBlock", w)
    with open(MAIN_LUA, encoding="utf-8") as fh:
        src = fh.read()
    if settle_ms is not None:
        assert "  settle_ms = 300," in src, "CONFIG.settle_ms changed: adjust run_mod"
        src = src.replace("  settle_ms = 300,", f"  settle_ms = {int(settle_ms)},", 1)
    for old, new in (patch or {}).items():
        assert src.count(old) == 1, f"snippet to replace not found (or repeated): {old!r}"
        src = src.replace(old, new)
    if before_boot:
        before_boot(lua)
    chunkname = "@" + os.path.join(MOD, "scripts", "main.lua")
    chunk = lua.eval("function(src, name) return load(src, name) end")(src, chunkname)
    assert chunk is not None, "main.lua did not compile"
    chunk()
    return lua


def fire(lua, widget: Widget, text: str) -> None:
    """Reproduces the real flow: pre-hook -> the engine's original SetText -> post-hook."""
    lua.globals()._w = Param(widget)
    lua.globals()._t = Param(FText(text))
    lua.execute("Hooks['/Script/UMG.TextBlock:SetText'].pre(_w, _t)")
    widget.text = FText(text)  # the original UTextBlock::SetText
    lua.execute("Hooks['/Script/UMG.TextBlock:SetText'].post(_w, _t)")


def bridge_once() -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, os.path.join(ROOT, "uetl.py"), "bridge",
         "--mod-dir", MOD, "--store", STORE, "--once", "--fake-ai"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    if os.path.isdir(TMP):
        shutil.rmtree(TMP)
    os.makedirs(os.path.join(MOD, "scripts"), exist_ok=True)
    shutil.copy2(MAIN_LUA, os.path.join(MOD, "scripts", "main.lua"))

    print("== 1. mod loads, finds its own folder and installs hooks ==")
    msgs: list[str] = []
    lua = run_mod(msgs)
    joined = "\n".join(msgs)
    check(os.path.normpath(MOD) in joined.replace("/", os.sep), "MOD_DIR correct", joined[:250])
    check("12/12 hooks installed" in joined, "12 hooks installed", joined[-300:])
    check("CommonTextBlock" not in joined, "no CommonTextBlock:SetText hook (the class has no SetText UFUNCTION)",
          joined[-300:])
    check("[diag" in joined, "self-diagnostic ran", joined[-300:])
    check(os.path.exists(os.path.join(MOD, "uetl.log")), "uetl.log created")

    print("== 2. SetText hook with Japanese generates pending.txt ==")
    w = Widget()
    fire(lua, w, JP)
    pending = os.path.join(MOD, "pending.txt")
    check(os.path.exists(pending), "pending.txt created")
    lines = [x for x in open(pending, encoding="utf-8").read().splitlines() if x.strip()] if os.path.exists(pending) else []
    decoded = [base64.b64decode(x).decode("utf-8") for x in lines]
    check(JP in decoded, "Japanese text queued", str(decoded))
    check(w.text.s == JP, "no translation yet: still Japanese", w.text.s)

    print("== 3. bridge translates and generates cache.lua ==")
    res = bridge_once()
    check(res.returncode == 0, "bridge ok", res.stdout[-200:] + res.stderr[-200:])
    check(os.path.exists(os.path.join(MOD, "cache.lua")), "cache.lua created")

    print("== 4. with the cache, the hook swaps to English ==")
    msgs2: list[str] = []
    lua2 = run_mod(msgs2)
    check("cache reloaded" in "\n".join(msgs2), "cache read at boot", "\n".join(msgs2)[:300])
    w2 = Widget()
    fire(lua2, w2, JP)
    check(w2.text.s.startswith("EN:"), "SetText received the English", w2.text.s)

    print("== 5. the sweep picks up text set in the editor ==")
    design = Widget("DesignTime", JP_DESIGN)
    run_mod([], [design])
    bridge_once()
    design2 = Widget("DesignTime", JP_DESIGN)
    run_mod([], [design2])
    check(design2.text.s.startswith("EN:"), "designer text translated", design2.text.s)

    print("== 6. text without Japanese is ignored ==")
    w3 = Widget()
    fire(lua2, w3, "Start Game")
    check(w3.text.s == "Start Game" and w3.set_calls == 0, "leaves already-English text alone", str(w3.set_calls))

    print("== 7. original preserved in translations.json ==")
    if os.path.exists(STORE):
        data = json.load(open(STORE, encoding="utf-8"))
        srcs = {e["source"] for e in data["entries"]}
        check(JP in srcs, "Japanese stored in the JSON", str(sorted(srcs)[:5]))
    else:
        check(False, "translations.json exists")

    print("== 8. two widgets with the same text: BOTH are translated ==")
    a = Widget("A", JP)
    b = Widget("B", JP)
    run_mod([], [a, b])
    check(a.text.s.startswith("EN:") and b.text.s.startswith("EN:"),
          "both translated", f"A={a.text.s!r} B={b.text.s!r}")

    print("== 9. extra space / zero-width does not prevent the translation ==")
    c = Widget("C", "  " + JP + "  ")
    run_mod([], [c])
    check(c.text.s.startswith("EN:"), "matched through the normalized form", c.text.s)

    print("== 9b. the memo mark uses the widget address, not tostring (N18) ==")

    class Twin(Widget):
        made = 0

        def __init__(self, name, text):
            super().__init__(name, text)
            Twin.made += 1
            self.address = 0x7000 + Twin.made

        def GetAddress(self):
            return self.address

        def __str__(self):  # tostring() in the game may not tell two widgets apart
            return "UObject"

    twin1, twin2 = Twin("T1", JP), Twin("T2", JP)
    run_mod([], [twin1, twin2])
    check(twin1.text.s.startswith("EN:") and twin2.text.s.startswith("EN:"),
          "two widgets with the same tostring are translated", f"T1={twin1.text.s!r} T2={twin2.text.s!r}")

    print("== 9c. a sweep error is logged once per class (N18) ==")

    class Broken(Widget):
        def IsValid(self):
            raise RuntimeError("boom")

    msgs_err: list[str] = []
    lua_err = run_mod(msgs_err, [Broken("X", JP)])
    lua_err.execute("run_loops()")
    lua_err.execute("run_loops()")
    err_lines = [m for m in msgs_err if "sweep" in m and "TextBlock" in m and "boom" in m]
    check(len(err_lines) == 1, "the first error of the class appears only once (3 sweeps)", "\n".join(err_lines) or "\n".join(msgs_err)[-300:])

    sys.path.insert(0, ROOT)
    from uetl import bridge as bridge_mod  # noqa: PLC0415

    def pending_texts() -> list[str]:
        if not os.path.exists(pending):
            return []
        with open(pending, encoding="utf-8") as fh:
            return [base64.b64decode(x).decode("utf-8") for x in fh.read().splitlines() if x.strip()]

    def write_cache(pairs: dict[str, str]) -> None:
        body = "".join(f"  [{bridge_mod.lua_quote(k)}] = {bridge_mod.lua_quote(v)},\n" for k, v in pairs.items())
        path = os.path.join(MOD, "cache.lua")
        version = bridge_mod.next_version(path)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(f"-- version {version}\nreturn {{\n{body}}}\n")

    print("== 10. pending.txt is zeroed at game boot ==")
    with open(pending, "w", encoding="utf-8") as fh:
        fh.write(base64.b64encode("old session".encode()).decode() + "\n")
    run_mod([])
    check(pending_texts() == [], "lines from the previous session removed", str(pending_texts()))

    print("== 10b. ja game: a lone ideogram in a widget counts (M4.2) ==")
    lua_one = run_mod([])
    fire(lua_one, Widget("ONE"), "戻")
    fire(lua_one, Widget("LATIN"), "x")
    check(pending_texts() == ["戻"], "one-kanji label queued, as in OCR and combos",
          str(pending_texts()))

    print("== 11. settings.lua = ko: collects Korean, ignores Japanese ==")
    bridge_mod.write_settings(MOD, "ko")
    msgs_ko: list[str] = []
    lua_ko = run_mod(msgs_ko)
    check("source language: ko" in "\n".join(msgs_ko), "mod read the language from settings.lua",
          "\n".join(msgs_ko)[-300:])
    fire(lua_ko, Widget("KO"), "게임 시작")
    fire(lua_ko, Widget("JA"), "テスト")
    texts = pending_texts()
    check("게임 시작" in texts, "Korean text queued", str(texts))
    check("テスト" not in texts, "Japanese ignored in a Korean game", str(texts))

    print("== 12. settings.lua = zh-CN: a lone ideogram already counts ==")
    bridge_mod.write_settings(MOD, "zh-CN")
    lua_zh = run_mod([])
    fire(lua_zh, Widget("ZH"), "开")
    check("开" in pending_texts(), "lone ideogram queued", str(pending_texts()))

    print("== 13. zh -> ja: the translation (with ideograms) does not become a new request ==")
    write_cache({"开始": "開始する"})
    lua_zh2 = run_mod([])
    out = Widget("ZHJA")
    fire(lua_zh2, out, "开始")
    check(out.text.s == "開始する", "translation applied", out.text.s)
    calls = out.set_calls
    fire(lua_zh2, out, "開始する")  # the game rewrites the widget with its own translation
    check("開始する" not in pending_texts(), "translation was not queued", str(pending_texts()))
    check(out.set_calls == calls and out.text.s == "開始する",
          "translation was not retranslated", f"{out.text.s!r} calls={out.set_calls - calls}")

    print("== 14. switching the language with the game open takes effect without a restart ==")
    bridge_mod.write_settings(MOD, "ja")
    lua_live = run_mod([])
    fire(lua_live, Widget("L1"), "실시간")
    check("실시간" not in pending_texts(), "ja: Korean ignored", str(pending_texts()))
    bridge_mod.write_settings(MOD, "ko")
    lua_live.globals().run_loops()
    fire(lua_live, Widget("L2"), "실시간")
    check("실시간" in pending_texts(), "ko after the loop: Korean queued", str(pending_texts()))

    print("== 15. text sweeps do NOT go to the game thread ==")
    # sweep() calls SetText, which the mod itself intercepts; through the game thread
    # queue this re-entered the Lua inside the UE4SS tick and crashed the game
    # twice. The text sweeps stay on LoopAsync.
    g = lua_live.globals()
    before = g.GameThreadCalls
    g.run_loops()
    check(g.GameThreadCalls - before == 0, "text loops run on LoopAsync",
          f"calls={g.GameThreadCalls - before}")

    print("== 16. image scan key: F8 by default, changes with the game open ==")
    shutil.copy(os.path.join(os.path.dirname(MAIN_LUA), "images.lua"), os.path.join(MOD, "scripts", "images.lua"))
    bridge_mod.write_settings(MOD, "ja", "F8")
    msgs_key: list[str] = []
    lua_key = run_mod(msgs_key)
    gk = lua_key.globals()
    binds = {int(k): v for k, v in dict(gk.KeyBinds).items()}
    check(0x77 in binds and 0x78 in binds, "F8 (scan) and F9 (reapply) registered", str(sorted(binds)))
    bridge_mod.write_settings(MOD, "ja", "F10")
    gk.run_loops()
    binds = {int(k): v for k, v in dict(gk.KeyBinds).items()}
    check(0x79 in binds, "F10 registered after changing it in uetl", str(sorted(binds)))
    msgs_key.clear()
    binds[0x77]()
    check("manual scan" not in "\n".join(msgs_key), "old F8 no longer scans", "\n".join(msgs_key)[-200:])
    binds[0x79]()
    check("manual scan F10" in "\n".join(msgs_key), "F10 scans", "\n".join(msgs_key)[-300:])

    print("== 17. combo options go through the text cache, with images turned off ==")

    class Combo:
        def __init__(self, options, selected):
            self.options, self.selected = list(options), selected

        def IsValid(self):
            return True

        def GetFullName(self):
            return "ComboBoxString /Engine/Transient.Menu.Combo_Quality"

        def GetAddress(self):
            return 0x9001

        def GetOptionCount(self):
            return len(self.options)

        def GetSelectedOption(self):
            return self.selected

        def GetOptionAtIndex(self, index):
            return self.options[int(index)]

        def ClearOptions(self):
            self.options = []

        def AddOption(self, option):
            self.options.append(option)

        def SetSelectedOption(self, option):
            self.selected = option

    enabled_flag = os.path.join(MOD, "images", "enabled")
    if os.path.exists(enabled_flag):
        os.remove(enabled_flag)
    bridge_mod.write_settings(MOD, "ja", "F8")
    write_cache({})
    combo = Combo(["高", "フルスクリーン", "30"], "高")
    lua_combo = run_mod([])
    gc = lua_combo.globals()
    gc.World.ComboBoxString = lua_combo.table(combo)
    gc.run_loops()
    queued = pending_texts()
    check("高" in queued and "フルスクリーン" in queued, "the options (even a lone kanji) go to pending.txt",
          str(queued))
    check("30" not in queued, "an option without Japanese does not become a request", str(queued))
    check(combo.options == ["高", "フルスクリーン", "30"], "with no translation in the cache the combo stays the same",
          str(combo.options))
    write_cache({"高": "Alta", "フルスクリーン": "Tela cheia"})
    gc.run_loops()
    check(combo.options == ["Alta", "Tela cheia", "30"] and combo.selected == "Alta",
          "translation from cache.lua (the profile's language) reaches the combo", f"{combo.options} / {combo.selected}")
    os.remove(os.path.join(MOD, "scripts", "images.lua"))

    def write_raw_cache(body: str) -> None:
        path = os.path.join(MOD, "cache.lua")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(f"-- version {bridge_mod.next_version(path)}\nreturn {{\n{body}}}\n")

    def fire_hook(lua, path: str, widget, text: str, setter: str = "SetText") -> None:
        """pre-hook -> the original method (setter) -> post-hook, for any hook."""
        g = lua.globals()
        g._w, g._t, g._p = Param(widget), Param(FText(text)), path
        lua.execute("Hooks[_p].pre(_w, _t)")
        getattr(widget, setter)(FText(text))
        lua.execute("Hooks[_p].post(_w, _t)")

    print("== 18. a changing number: a single template, the values put in by the mod (B3) ==")
    bridge_mod.write_settings(MOD, "ja")
    write_cache({})
    lua_num = run_mod([])
    gold = Widget("Gold")
    for value in ("1,280", "1,281", "99"):
        fire(lua_num, gold, f"所持金：{value} G")
    queued = pending_texts()
    check(queued.count("所持金：{0} G") == 1 and not any("1,28" in q for q in queued),
          "only the template goes to pending.txt, once", str(queued))
    write_cache({"所持金：{0} G": "Gold: {0} G"})
    lua_num.globals().run_loops()
    fire(lua_num, gold, "所持金：１２ G")
    check(gold.text.s == "Gold: 12 G", "current value in the translated template (full-width becomes ASCII)", gold.text.s)
    hp = Widget("HP", "HP 5/30 残り")
    lua_num.globals().add_widget("TextBlock", hp)
    lua_num.globals().run_loops()
    check("HP {0}/{1} 残り" in pending_texts(), "the sweep also requests the template", str(pending_texts()))
    write_raw_cache('  ["{0}月{1}日"] = false,\n')
    lua_num.globals().run_loops()
    fire(lua_num, Widget("Date"), "12月25日")
    check("12月25日" in pending_texts(), "template refused by the bridge: requests the text with the numbers", str(pending_texts()))

    print("== 19. a translated template does not become a request (zh -> ja) ==")
    bridge_mod.write_settings(MOD, "zh-CN")
    write_cache({"金币：{0}": "所持金：{0}"})
    lua_tpl = run_mod([])
    coin = Widget("Coin")
    fire(lua_tpl, coin, "金币：7")
    check(coin.text.s == "所持金：7", "template applied", coin.text.s)
    fire(lua_tpl, coin, "所持金：8")
    check("所持金：{0}" not in pending_texts() and "所持金：8" not in pending_texts(),
          "a text that matches a translated template is not requested", str(pending_texts()))

    print("== 20. a sentence in another language that only quotes a source term is not source (B5) ==")
    bridge_mod.write_settings(MOD, "ja")
    write_cache({})
    lua_lang = run_mod([])
    caption = 'Both buttons use the same source word ("Open"/「開く」); the game compares the label.'
    fire(lua_lang, Widget("Caption"), caption)
    fire(lua_lang, Widget("Mixed"), "Press A ボタン")
    check(caption not in pending_texts(), "English caption with 「開く」 ignored", str(pending_texts()))
    check("Press A ボタン" in pending_texts(), "Japanese with a little English is still source", str(pending_texts()))

    print("== 21. editable box: the player's text stays, the hint is translated (B2) ==")

    class Editable(Widget):
        def __init__(self, name, text="", hint="", read_only=False, ro_prop="IsReadOnly"):
            super().__init__(name, text)
            self.hint = FText(hint)
            self.read_only = read_only
            self.ro_prop = ro_prop  # UE 5.6: IsReadOnly (single line) / bIsReadOnly (multi-line)

        def GetPropertyValue(self, prop):
            if prop == "HintText":
                return Param(self.hint)
            if prop == self.ro_prop:
                return self.read_only
            return super().GetPropertyValue(prop)

        def SetHintText(self, ft):
            self.hint = ft.inner if isinstance(ft, Param) else ft

    write_cache({"名前を入力": "Enter a name", "ログ": "Log"})
    lua_edit = run_mod([])
    box = Editable("Name")
    fire_hook(lua_edit, "/Script/UMG.EditableTextBox:SetText", box, "花子")
    check(box.text.s == "花子" and "花子" not in pending_texts(), "typed name is neither collected nor swapped",
          f"{box.text.s!r} {pending_texts()}")
    fire_hook(lua_edit, "/Script/UMG.EditableTextBox:SetHintText", box, "名前を入力", "SetHintText")
    hint = box.hint.inner if isinstance(box.hint, Param) else box.hint
    check(hint.s == "Enter a name", "SetHintText translated by the hook", hint.s)
    log_box = Editable("Log", read_only=True)
    fire_hook(lua_edit, "/Script/UMG.MultiLineEditableTextBox:SetText", log_box, "ログ")
    check(log_box.text.s == "Log", "a read-only box is UI text: translated", log_box.text.s)
    # the multi-line boxes name the property bIsReadOnly (UE 5.6 headers): same rule
    log_multi = Editable("LogMulti", read_only=True, ro_prop="bIsReadOnly")
    fire_hook(lua_edit, "/Script/UMG.MultiLineEditableTextBox:SetText", log_multi, "ログ")
    check(log_multi.text.s == "Log", "read-only multi-line box (bIsReadOnly): translated", log_multi.text.s)
    typed_multi = Editable("TypedMulti", read_only=False, ro_prop="bIsReadOnly")
    fire_hook(lua_edit, "/Script/UMG.MultiLineEditableTextBox:SetText", typed_multi, "ログ")
    check(typed_multi.text.s == "ログ", "editable multi-line box (bIsReadOnly): untouched", typed_multi.text.s)
    swept = Editable("Swept", text="太郎", hint="名前を入力")
    lua_edit.globals().World.EditableTextBox = lua_edit.table(swept)
    lua_edit.globals().run_loops()
    hint = swept.hint.inner if isinstance(swept.hint, Param) else swept.hint
    check(hint.s == "Enter a name" and swept.text.s == "太郎", "sweep: hint translated, player's text untouched",
          f"hint={hint.s!r} text={swept.text.s!r}")

    print("== 22. binding text (TextDelegate): hook on the binding function, no SetText (A1) ==")

    class FName:
        def __init__(self, s):
            self.s = s

        def ToString(self):
            return self.s

    class UClass:
        def __init__(self, full, parent=None):
            self.full = full
            self.parent = parent

        def IsValid(self):
            return self.full is not None

        def GetFullName(self):
            if self.full is None:
                native_calls_on_null.append(1)
            return self.full

        def GetSuperStruct(self):
            return UClass(self.parent)

    native_calls_on_null = []  # in the real game, GetClass() on a null Object crashes UE4SS (read at 0x10)

    class UObj:
        def __init__(self, cls_full, parent=None):
            self.cls = UClass(cls_full, parent) if cls_full else None

        def IsValid(self):
            return self.cls is not None

        def GetClass(self):
            if self.cls is None:
                native_calls_on_null.append(1)
                raise RuntimeError("access violation (simulated)")
            return self.cls

    class Delegate:
        def __init__(self, cls_full, fn, parent=None):
            self.Object = UObj(cls_full, parent)
            self.FunctionName = FName(fn)

    class BoundBlock(Widget):
        def __init__(self, name, delegate=None):
            super().__init__(name, "")
            self.delegate = delegate

        def GetPropertyValue(self, prop):
            if prop == "TextDelegate":
                return self.delegate
            return super().GetPropertyValue(prop)

    bridge_mod.write_settings(MOD, "ja")
    write_cache({})
    lua_bind = run_mod([])
    native = BoundBlock("Hp", Delegate("Class /Script/Game.MyWidget", "GetHp"))
    bp = BoundBlock("Bp", Delegate("WidgetBlueprintGeneratedClass /Game/UI/WBP_X.WBP_X_C", "Get_Text_0"))
    plain = BoundBlock("Plain", Delegate(None, "None"))        # TextBlock without a binding: empty delegate
    half = BoundBlock("Half", Delegate(None, "SomeFunction"))   # name without an object
    for blk in (native, bp, plain, half):
        lua_bind.globals().add_widget("TextBlock", blk)
    lua_bind.globals().run_loops()
    lua_bind.globals().run_loops()
    hooks = lua_bind.globals().Hooks
    regs = lua_bind.globals().HookRegs
    check(hooks["/Script/Game.MyWidget:GetHp"] is not None and regs["/Script/Game.MyWidget:GetHp"] == 1,
          "the binding's native function gets a hook, only once")
    check(hooks["/Game/UI/WBP_X.WBP_X_C:Get_Text_0"] is not None and regs["/Game/UI/WBP_X.WBP_X_C:Get_Text_0"] == 1,
          "Blueprint function: the blueprint path without the class type, post-only hook")
    check(native.set_calls == 0 and bp.set_calls == 0, "no SetText on the widget with a binding (it would freeze the binding)")
    # the editor can leave a text in the property of a widget with a binding: SetText would undo the binding
    price = BoundBlock("Price", Delegate("Class /Script/Game.MyWidget", "GetPrice"))
    label = BoundBlock("Label", Delegate(None, "None"))
    for blk in (price, label):
        blk.text = FText("価格")
        lua_bind.globals().add_widget("TextBlock", blk)
    write_cache({"価格": "Price"})
    for _ in range(3):
        lua_bind.globals().run_loops()
    check(price.set_calls == 0 and price.text.s == "価格", "a leftover text in a widget with a binding is not written",
          f"calls={price.set_calls} text={price.text.s!r}")
    check(label.set_calls == 1 and label.text.s == "Price", "the same text in a widget with no binding is translated",
          f"calls={label.set_calls} text={label.text.s!r}")
    left = BoundBlock("Left", Delegate("Class /Script/Game.MyWidget", "GetPrice"))
    left.text = FText("余り")
    lua_bind.globals().add_widget("TextBlock", left)
    lua_bind.globals().run_loops()
    check("余り" not in pending_texts(), "...and this widget does not ask for its translation", str(pending_texts()))
    # C++ binds a function of its own class, and the object is of the Blueprint class made from it
    lua_bind.globals().Functions["/Script/Game.HudBase:GetHpText"] = Widget("GetHpText")
    lua_bind.globals().add_widget("TextBlock", BoundBlock("Inherited", Delegate(
        "WidgetBlueprintGeneratedClass /Game/UI/WBP_Hud.WBP_Hud_C", "GetHpText", "Class /Script/Game.HudBase")))
    lua_bind.globals().run_loops()
    check(regs["/Script/Game.HudBase:GetHpText"] == 1 and regs["/Game/UI/WBP_Hud.WBP_Hud_C:GetHpText"] is None,
          "a function from a parent class is hooked under the class that has it", str(list(regs.keys())[-3:]))

    class BoundBox(Editable):
        def __init__(self, name, read_only):
            super().__init__(name, text="価格", hint="価格", read_only=read_only)
            self.hint_calls = 0

        def GetPropertyValue(self, prop):
            if prop in ("TextDelegate", "HintTextDelegate"):
                return Delegate("Class /Script/Game.MyBox", f"{prop}Of{self.name}")
            return super().GetPropertyValue(prop)

        def SetHintText(self, ft):
            self.hint_calls += 1

    shown_value, typed = BoundBox("Shown", True), BoundBox("Typed", False)
    lua_bind.globals().World.EditableTextBox = lua_bind.table(shown_value, typed)
    lua_bind.globals().run_loops()
    check([shown_value.set_calls, shown_value.hint_calls, typed.set_calls, typed.hint_calls] == [0, 0, 0, 0],
          "text boxes: a binding of the text or of the hint is not undone either",
          str([shown_value.set_calls, shown_value.hint_calls, typed.set_calls, typed.hint_calls]))
    check(all(regs[f"/Script/Game.MyBox:{name}"] == 1
              for name in ("TextDelegateOfShown", "HintTextDelegateOfShown", "HintTextDelegateOfTyped")),
          "...and their functions are hooked, so they are translated")
    check(regs["/Script/Game.MyBox:TextDelegateOfTyped"] is None, "what the player types in a bound box stays the player's")
    check(not native_calls_on_null, "never calls GetClass() on a null Object (it crashed the game)")
    check(not any("SomeFunction" in str(k) or ":None" in str(k) for k in regs.keys()),
          "no binding (empty delegate or no object) gets no hook")

    def bound_value(path: str, text: str):
        g = lua_bind.globals()
        g._p, g._c, g._r = path, Param(native), Param(FText(text))
        return lua_bind.eval("Hooks[_p].post(_c, _r)")

    check(bound_value("/Script/Game.MyWidget:GetHp", "残りHP：87") is None, "no translation: the game's return stays")
    check("残りHP：{0}" in pending_texts(), "the binding text goes to the queue as a template", str(pending_texts()))
    write_cache({"残りHP：{0}": "HP left: {0}"})
    lua_bind.globals().run_loops()
    res = bound_value("/Script/Game.MyWidget:GetHp", "残りHP：87")
    check(res is not None and res.s == "HP left: 87", "with a translation: returns the translated FText with the current value",
          repr(res))
    res = bound_value("/Script/Game.MyWidget:GetHp", "残りHP：86")
    check(res is not None and res.s == "HP left: 86", "the value changes, the translation follows", repr(res))
    check(bound_value("/Script/Game.MyWidget:GetHp", "HP 87") is None, "a text that is not source passes straight through")

    print("== 23. whoever READS the text (GetText) gets the original, only where the mod wrote (A3/B5) ==")

    class AddrWidget(Widget):
        def GetAddress(self):
            return id(self)

    bridge_mod.write_settings(MOD, "ja")
    write_cache({"開く": "Open"})
    lua_rd = run_mod([])
    label = AddrWidget("OpenLabel", "開く")
    lua_rd.globals().add_widget("TextBlock", label)
    lua_rd.globals().run_loops()
    check(label.text.s == "Open", "the sweep wrote the translation to the widget", label.text.s)
    get_text = "/Script/UMG.TextBlock:GetText"

    def read_text(widget, shown: str):
        g = lua_rd.globals()
        g._c, g._r = Param(widget), Param(FText(shown))
        return lua_rd.eval(f"Hooks['{get_text}'].post(_c, _r)")

    res = read_text(label, "Open")
    check(res is not None and res.s == "開く", "the game's GetText gets the original, the screen stays in English",
          repr(res))
    check(read_text(label, "Closed") is None, "text the game set afterwards (not what the mod wrote) passes through")
    check(read_text(AddrWidget("Other", ""), "Open") is None, "a widget the mod did not write to passes through")
    check(lua_rd.globals().HookRegs[get_text] == 1, "one read hook per class")
    via = AddrWidget("Via", "")
    fire(lua_rd, via, "開く")  # the game's own SetText: the post-hook writes the translation
    res = read_text(via, "Open")
    check(via.text.s == "Open" and res is not None and res.s == "開く", "the SetText hook path also remembers the original")

    print("== 24. combo: the game reads the original, the mod sees the real one, per-profile switch (A3/B5) ==")
    shutil.copy(os.path.join(os.path.dirname(MAIN_LUA), "images.lua"), os.path.join(MOD, "scripts", "images.lua"))

    class HookedCombo(Combo):
        """Every call goes through the mod's hooks, as in the engine (the mod itself included)."""
        lua = None
        clears = 0
        opened = False

        def IsOpen(self):
            return self.opened

        def _hook(self, name, kind, first, second=None):
            # The ctx is born in Lua: the simulator (lupa) returns the wrong object from Param.get()
            # when the hook runs inside a call that Lua itself made to Python.
            return self.lua.globals().call_combo_hook(name, kind, first, second)

        def GetSelectedOption(self):
            ret = super().GetSelectedOption()
            res = self._hook("GetSelectedOption", "post", Param(ret))
            return res if res is not None else ret

        def GetOptionAtIndex(self, index):
            ret = super().GetOptionAtIndex(index)
            res = self._hook("GetOptionAtIndex", "post", Param(ret), index)
            return res if res is not None else ret

        def ClearOptions(self):
            self.clears += 1
            super().ClearOptions()

        def SetSelectedOption(self, option):
            p = Param(option)
            self._hook("SetSelectedOption", "pre", p)
            super().SetSelectedOption(p.inner)

        def FindOptionIndex(self, option):
            p = Param(option)
            self._hook("FindOptionIndex", "pre", p)
            return self.options.index(p.inner) if p.inner in self.options else -1

    if os.path.exists(enabled_flag):
        os.remove(enabled_flag)
    bridge_mod.write_settings(MOD, "ja", "F8", True)
    write_cache({"高": "High", "フルスクリーン": "Fullscreen"})
    hc = HookedCombo(["高", "フルスクリーン", "30"], "フルスクリーン")
    lua_hc = run_mod([])
    hc.lua = lua_hc
    lua_hc.globals().World.ComboBoxString = lua_hc.table(hc)
    for _ in range(4):
        lua_hc.globals().run_loops()
    check(hc.options == ["High", "Fullscreen", "30"] and hc.selected == "Fullscreen",
          "the combo shows the translation", f"{hc.options} / {hc.selected}")
    check(hc.clears == 1, "the mod reads the real value (later sweeps do not rebuild the list)", f"clears={hc.clears}")
    check(hc.GetSelectedOption() == "フルスクリーン", "the game reads the selected one and gets the original", hc.GetSelectedOption())
    check(hc.GetOptionAtIndex(0) == "高" and hc.GetOptionAtIndex(2) == "30",
          "the game reads the option by index and gets the original (and the one without a translation passes through)")
    check(hc.FindOptionIndex("フルスクリーン") == 1, "the game looks for the original and finds the displayed option")
    hc.SetSelectedOption("高")
    check(hc.selected == "High", "the game picks the original and the combo gets the displayed option", hc.selected)
    p_shown = Param("High")
    hc._hook("SetSelectedOption", "pre", p_shown)
    check(p_shown.inner == "High", "text that is already the displayed one is not swapped")

    bridge_mod.write_settings(MOD, "ja", "F8", False)
    lua_hc.globals().run_loops()
    check(hc.options == ["高", "フルスクリーン", "30"] and hc.selected == "高",
          "turning the switch off restores the original options and selection", f"{hc.options} / {hc.selected}")
    check(hc.GetSelectedOption() == "高" and hc.FindOptionIndex("フルスクリーン") == 1,
          "off: no translation and no active hooks")
    clears_off = hc.clears
    lua_hc.globals().run_loops()
    check(hc.clears == clears_off, "off and restored: the mod no longer touches the combo")
    bridge_mod.write_settings(MOD, "ja", "F8", True)
    lua_hc.globals().run_loops()
    check(hc.options == ["High", "Fullscreen", "30"], "turning it back on translates again", str(hc.options))
    hc.opened = True  # the player looks at the list while the switch is turned off
    bridge_mod.write_settings(MOD, "ja", "F8", False)
    for _ in range(3):
        lua_hc.globals().run_loops()
    check(hc.options == ["High", "Fullscreen", "30"] and hc.GetSelectedOption() == "高",
          "turned off with the list open: it waits, and the game still reads its own option",
          f"{hc.options} / {hc.GetSelectedOption()}")
    hc.opened = False
    lua_hc.globals().run_loops()
    check(hc.options == ["高", "フルスクリーン", "30"] and hc.selected == "高",
          "...and gets its original options back once it closes", f"{hc.options} / {hc.selected}")
    os.remove(os.path.join(MOD, "scripts", "images.lua"))

    print("== 25. fallback font: letters that Roboto covers (B7, optional) ==")

    class FontWidget(Widget):
        def __init__(self, name, text, face):
            super().__init__(name, text)
            self.Font = types.SimpleNamespace(FontObject=face)
            self.font_calls = 0

        def SetFont(self, font):
            self.font_calls += 1

    class Face:
        def __init__(self, name):
            self.name = name

        def IsValid(self):
            return True

        def GetFullName(self):
            return f"Font {self.name}"

    roboto = Face("/Engine/EngineFonts/Roboto.Roboto")
    subset = Face("/Game/Fonts/F_Subset.F_Subset")

    def run_font(translation: str, fallback: bool | None):
        bridge_mod.write_settings(MOD, "ja", "F8", True, fallback)
        write_cache({"設定画面": translation})
        wf = FontWidget("FontSample", "設定画面", subset)
        lf = run_mod([], [wf])
        lf.globals().FontObj = roboto
        fire(lf, wf, "設定画面")
        return wf

    wf = run_font("Configurações", True)
    check(wf.text.s == "Configurações" and wf.Font.FontObject is roboto and wf.font_calls == 1,
          "on: a Latin accent swaps the widget's font to Roboto", f"{wf.text.s} {wf.Font.FontObject.name} {wf.font_calls}")
    wf = run_font("Configurações", False)
    check(wf.Font.FontObject is subset and wf.font_calls == 0, "off: the font does not change")
    wf = run_font("Settings", True)
    check(wf.Font.FontObject is subset and wf.font_calls == 0, "ASCII-only text: the font does not change")
    wf = run_font("設定", True)
    check(wf.Font.FontObject is subset and wf.font_calls == 0, "CJK: Roboto does not cover it, the font does not change")
    wf = run_font("Настройки", True)
    check(wf.Font.FontObject is roboto, "Cyrillic: Roboto covers it and the font swaps")
    wf = FontWidget("Already", "設定画面", roboto)
    bridge_mod.write_settings(MOD, "ja", "F8", True, True)
    write_cache({"設定画面": "Configurações"})
    lf = run_mod([], [wf])
    lf.globals().FontObj = roboto
    fire(lf, wf, "設定画面")
    check(wf.font_calls == 0, "already on Roboto: nothing to swap")
    bridge_mod.write_settings(MOD, "ja", "F8", True, False)

    print("== 26. typing animation: only the text that stopped changing is requested (M1) ==")
    bridge_mod.write_settings(MOD, "ja")
    write_cache({})
    LAPS = 3  # settle_ms 300 / settle_tick_ms 100: each run_loops() is one lap

    def fresh(**kw):
        lua = run_mod([], settle_ms=None, **kw)
        return lua, lua.globals().run_loops

    def laps(run, n=LAPS):
        for _ in range(n):
            run()

    # (a) 12 steps of a sentence, one per SetText: a single request, the whole sentence
    lua_t, run = fresh()
    dialog = Widget("Dialog")
    full = "ゆっくり休んでいってね"
    for n in range(1, len(full) + 1):
        fire(lua_t, dialog, full[:n])
    check(pending_texts() == [], "nothing is requested during the animation", str(pending_texts()))
    laps(run)
    check(pending_texts() == [full], "(a) the steps become one request: the whole sentence", str(pending_texts()))

    # (b) the same text every lap (the game rewrites it every frame): requested after settle_ms
    lua_t, run = fresh()
    same = Widget("Same")
    for lap in range(LAPS):
        fire(lua_t, same, "毎フレーム同じ")
        check(pending_texts() == [], f"(b) lap {lap}: still waiting", str(pending_texts()))
        run()
    check(pending_texts() == ["毎フレーム同じ"], "(b) the repeated text is requested after the wait", str(pending_texts()))

    # (c) a counter that changes every lap: one request, the template
    lua_t, run = fresh()
    counter = Widget("Counter")
    for value in range(LAPS + 2):
        fire(lua_t, counter, f"所持金：{1230 + value}G")
        run()
    check(pending_texts() == ["所持金：{0}G"], "(c) counter: a single request, the {0} template", str(pending_texts()))

    # (d) two whole texts swapped in less than settle_ms: both are requested
    lua_t, run = fresh()
    swap = Widget("Swap")
    fire(lua_t, swap, "はじめから")
    run()
    fire(lua_t, swap, "つづきから")
    laps(run)
    check(sorted(pending_texts()) == sorted(["はじめから", "つづきから"]), "(d) quick swap: both requests",
          str(pending_texts()))

    # (e) steps padded with full-width spaces: one request
    lua_t, run = fresh()
    padded = Widget("Padded")
    line = "まだまだ"
    for n in range(1, len(line) + 1):
        fire(lua_t, padded, line[:n] + "　" * (len(line) - n))
    laps(run)
    check(pending_texts() == [line], "(e) trailing full-width spaces: one request", str(pending_texts()))

    # (f) markup that closes the tag: <b>あ</>, <b>あい</>...
    lua_t, run = fresh()
    rich = Widget("Rich")
    word = "あいうえ"
    for n in range(1, len(word) + 1):
        fire(lua_t, rich, f"<b>{word[:n]}</>")
    laps(run)
    check(pending_texts() == [f"<b>{word}</>"], "(f) markup: one request, the whole text", str(pending_texts()))

    # (g) settle_ms = 0: every step is requested, as before
    lua_t = run_mod([], settle_ms=0)
    off = Widget("Off")
    for n in range(1, 5):
        fire(lua_t, off, full[:n])
    check(pending_texts() == [full[:n] for n in range(1, 5)], "(g) settle_ms = 0: one request per step",
          str(pending_texts()))

    # (h) a text with a translation is swapped immediately; the wait only applies to requesting
    write_cache({"休憩しよう": "Let's rest"})
    lua_t, run = fresh()
    known = Widget("Known")
    fire(lua_t, known, "休憩し")
    fire(lua_t, known, "休憩しよう")
    check(known.text.s == "Let's rest", "(h) a text that already has a translation: swapped immediately", known.text.s)
    laps(run)
    check(pending_texts() == [], "(h) and the fragment before it is not requested", str(pending_texts()))
    write_cache({})

    # two widgets typing together: each has its own candidate
    lua_t, run = fresh()
    left, right = Widget("Left"), Widget("Right")
    for n in range(1, 4):
        fire(lua_t, left, "ひだりがわ"[:n + 2])
        fire(lua_t, right, "みぎがわだよ"[:n + 3])
    laps(run)
    check(sorted(pending_texts()) == sorted(["ひだりがわ", "みぎがわだよ"]), "two widgets: one request each",
          str(pending_texts()))

    # M1.4: the sweep captured one step; when it is time to request, the mod re-reads the widget
    swept = Widget("SweptDialog", "こん")
    lua_t, run = fresh(widgets=[swept])  # the boot already sweeps: "こん" becomes a candidate
    lua_t.globals().World.TextBlock = lua_t.table()  # only the re-read sees the widget now
    swept.text = FText("こんにちは")  # the game followed the animation without going through SetText
    laps(run, LAPS * 2)
    check(pending_texts() == ["こんにちは"], "(M1.4) the sweep re-reads the widget and requests the new text, not the step",
          str(pending_texts()))

    # binding (TextDelegate) with typing: a single request
    lua_t, run = fresh()
    line_block = BoundBlock("Line", Delegate("Class /Script/Game.Dialog", "GetLine"))
    lua_t.globals().add_widget("TextBlock", line_block)
    run()  # the sweep finds the binding and registers the hook
    g = lua_t.globals()
    for n in range(1, len(full) + 1):
        g._c, g._r = Param(line_block), Param(FText(full[:n]))
        lua_t.execute("Hooks['/Script/Game.Dialog:GetLine'].post(_c, _r)")
    check(pending_texts() == [], "binding: nothing requested during the animation", str(pending_texts()))
    laps(run)
    check(pending_texts() == [full], "binding: the steps become one request", str(pending_texts()))

    print("== 27. sweep: a widget with an error does not stop the class; a corrected translation reaches the screen (M2, M3, M12) ==")
    write_cache({"設定": "Settings"})
    bad = Broken("Bad", "設定")
    good = Widget("Good", "設定")
    lua_m2 = run_mod([], [bad, good])
    for _ in range(2):
        lua_m2.globals().run_loops()
    check(good.text.s == "Settings", "(M2) the widget after the one that errors is translated", good.text.s)

    write_cache({"設定": "Setings", "所持金：{0} G": "Gold: {0} G"})
    menu = AddrWidget("Menu", "設定")
    gold_label = AddrWidget("GoldLabel", "所持金：5 G")
    lua_m3 = run_mod([], [menu, gold_label])
    check(menu.text.s == "Setings" and gold_label.text.s == "Gold: 5 G", "cache v1 applied",
          f"{menu.text.s} / {gold_label.text.s}")
    write_cache({"設定": "Settings", "所持金：{0} G": "Money: {0} G"})
    lua_m3.globals().run_loops()
    check(menu.text.s == "Settings", "(M3) the fix reaches the widget that already showed the old translation", menu.text.s)
    check(gold_label.text.s == "Money: 5 G", "(M3) also in a number template", gold_label.text.s)
    get_text3 = "/Script/UMG.TextBlock:GetText"
    g3 = lua_m3.globals()
    g3._c, g3._r = Param(menu), Param(FText("Settings"))
    res = lua_m3.eval(f"Hooks['{get_text3}'].post(_c, _r)")
    check(res is not None and res.s == "設定", "(M3) whoever reads gets the original of the new translation", repr(res))
    calls = menu.set_calls
    lua_m3.globals().run_loops()
    check(menu.set_calls == calls, "(M3) with no change in the cache, it does not rewrite every lap", str(menu.set_calls - calls))

    # M12: the game wrote some other text to the widget; the record of the original no longer applies
    door = AddrWidget("Door")
    fire(lua_m3, door, "設定")
    fire(lua_m3, door, "Exit")  # the game's own text, which is not source
    g3._c, g3._r = Param(door), Param(FText("Settings"))
    res = lua_m3.eval(f"Hooks['{get_text3}'].post(_c, _r)")
    check(res is None, "(M12) after the game writes other text, the old 'original' is not returned", repr(res))

    print("== 28. cost and cleanup: SetText memo, caps, diag, failing pending, rotating log (M5.1-M10) ==")
    # M6: the memo does not hold on to a "no translation" once the translation arrives
    write_cache({})
    lua_m6 = run_mod([])
    memo_w = Widget("Memo")
    fire(lua_m6, memo_w, "まだ訳してない")
    write_cache({"まだ訳してない": "Not yet"})
    lua_m6.globals().run_loops()
    fire(lua_m6, memo_w, "まだ訳してない")
    check(memo_w.text.s == "Not yet", "(M6) a new cache empties the memo: the text starts being swapped", memo_w.text.s)

    # M8: applied has a cap; the diag shows the size of the tables and the cost of the sweep
    write_cache({"所持金：{0} G": "Gold: {0} G"})
    msgs_m8: list[str] = []
    counter_w = Widget("Counter8", "所持金：0 G")
    lua_m8 = run_mod(msgs_m8, [counter_w], patch={"local TABLE_MAX = 5000": "local TABLE_MAX = 3"})
    for value in range(1, 10):
        counter_w.text = FText(f"所持金：{value} G")
        lua_m8.globals().run_loops()
    check(counter_w.text.s == "Gold: 9 G", "the counter stays translated", counter_w.text.s)
    msgs_m8.clear()
    lua_m8.globals().run_delayed()  # the [diag] again, after the laps
    tables = [m for m in msgs_m8 if "tables applied=" in m]
    perf_line = [m for m in msgs_m8 if "sweep last_ms=" in m]
    check(bool(tables) and bool(perf_line), "(M8/M5.1) the diag shows the tables and the cost of the sweep",
          "\n".join(msgs_m8)[-400:])
    found = re.search(r"applied=(\d+)", tables[0]) if tables else None
    check(found is not None and int(found.group(1)) <= 3, "(M8) applied does not go over the cap (one value per entry)",
          tables[0] if tables else "")

    # M9: a pending.txt that does not open does not mark the text as requested

    def flaky_open(lua):
        lua.execute("""
          local real_open = io.open
          FailPending = 2
          io.open = function(path, mode)
            if tostring(path):find("pending.txt", 1, true) and FailPending > 0 then
              FailPending = FailPending - 1
              return nil, "simulated"
            end
            return real_open(path, mode)
          end
        """)

    write_cache({})
    lua_m9 = run_mod([], before_boot=flaky_open)
    retry_w = Widget("Retry")
    fire(lua_m9, retry_w, "あとでもう一度")  # the open fails (the boot one already failed)
    fire(lua_m9, retry_w, "あとでもう一度")  # opens: the text goes through
    check("あとでもう一度" in pending_texts(), "(M9) it failed to open: the text is requested the next time",
          str(pending_texts()))

    # M10: a log over 1 MB becomes uetl.log.1 at boot
    log_path = os.path.join(MOD, "uetl.log")
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write("x" * (1024 * 1024 + 10))
    run_mod([])
    rotated = os.path.join(MOD, "uetl.log.1")
    check(os.path.exists(rotated) and os.path.getsize(log_path) < 100_000,
          "(M10) a big log becomes uetl.log.1 and the new one starts small",
          f"{os.path.exists(rotated)} {os.path.getsize(log_path)}")
    run_mod([])
    check(os.path.getsize(rotated) > 1024 * 1024, "a small log is not rotated again")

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
