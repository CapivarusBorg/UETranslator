"""Tests of the frontend (block 8 of PLANO_MELHORIAS: W1-W25), under ``node``.

The i18n keys (W12, W17) live in ``test_gui.py`` (``check_frontend_i18n``, Q4).

Each case runs the real functions of ``uetl/gui/web`` (all the scripts of ``index.html``, in the order
of the page) with a fake DOM and a fake API: ``tests/web_harness.js``. Without ``node`` installed the
JavaScript cases are skipped (the static checks run all the same).

``UETL_WEB_DIR`` points the harness at another copy of the ``web`` folder (to prove that a test fails
with the old code).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.environ.get("UETL_WEB_DIR") or os.path.join(ROOT, "uetl", "gui", "web")
TMP = os.path.join(ROOT, "tests", "_tmp_web")
HARNESS = os.path.join(ROOT, "tests", "web_harness.js")
NODE = shutil.which("node")

failures: list[str] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}{'' if cond else '  ' + detail}")
    if not cond:
        failures.append(label)


class Answer(dict):
    """The ``out`` of a node case: a value left undefined in JS is missing from the JSON; it reads as None."""

    def __missing__(self, key):
        return None


def js(name: str, body: str) -> dict | None:
    """Run ``body`` (an async function body with ``page`` and ``out``) under node; returns ``out``."""
    if not NODE:
        print(f"  [SKIP] node is not installed: {name} was not run")
        return None
    os.makedirs(TMP, exist_ok=True)
    script = (
        f"const h = require({json.dumps(HARNESS)});\n"
        "(async () => {\n"
        "  const page = h.load();\n"
        "  const out = {};\n"
        f"{body}\n"
        "  process.stdout.write('\\n' + JSON.stringify(out) + '\\n');\n"
        "  process.exit(0);\n"
        "})().catch((err) => { process.stdout.write('\\n' + JSON.stringify({ __error: String(err && err.stack || err) }) + '\\n'); process.exit(0); });\n"
    )
    path = os.path.join(TMP, name + ".js")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(script)
    env = dict(os.environ)
    if WEB:
        env["UETL_WEB_DIR"] = WEB
    try:
        proc = subprocess.run([NODE, path], capture_output=True, text=True, encoding="utf-8", timeout=30, env=env)
    except subprocess.TimeoutExpired:
        check(False, f"{name} runs under node", "did not finish in 30 s (a promise that never settles)")
        return None
    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check(False, f"{name} runs under node", (proc.stderr or proc.stdout)[-600:])
        return None
    if "__error" in out:
        check(False, f"{name} runs under node", out["__error"][:600])
        return None
    # a value left undefined in JS is missing from the JSON: it reads as None
    return Answer(out)


def read(*parts: str) -> str:
    with open(os.path.join(WEB, *parts), encoding="utf-8") as fh:
        return fh.read()


def all_js() -> str:
    index = read("index.html")
    return "\n".join(read(*src.split("/")) for src in re.findall(r'<script src="(js/[^"]+)"></script>', index))


# A game state of home_state, enough for renderHome.
HOME = """
const home = (extra = {}) => Object.assign({
  ok: true, slug: 'mygame', source_lang: 'ja', lang: 'en', exe: 'C:/g/MyGame.exe', game_running: false, starting: false,
  install: { exe_found: true, mod: true, ue4ss: true, mod_enabled: true, mod_status: 'current' },
  translator: { backend: 'google', ready: true, model: '' }, bridge: { mode: '', external: false },
  stats: { total: 100, translated: 30, pending: 70, failed: 0 }, progress: {}, images: { enabled: false },
}, extra);
"""


# ------------------------------------------------------------------------------------------- W1
def check_w1_rows_are_saved() -> None:
    print("== W1. what was typed in the Texts table does not disappear ==")
    out = js("w1", """
  page.run("STATE.current = 'mygame'; STATE.tab = 'entries';");
  const area = page.get('#row1 textarea');
  area.value = 'typed'; area.dataset.id = 'id1'; area.classList.add('dirty');
  page.lists['#entries-body textarea.dirty'] = [area];
  page.api.on('update_entry', (slug, id, text) => { page.lists['#entries-body textarea.dirty'] = []; return { ok: true }; });
  page.api.on('entries', () => ({ ok: true, total: 0, rows: [], more: false, cursor: null }));
  page.api.on('progress', () => ({ ok: true, progress: {}, stats: {} }));
  await page.ctx.loadEntries(true);
  out.order = page.calls.map((c) => c[0]).filter((n) => n !== 'progress');
  out.savedText = (page.calls.find((c) => c[0] === 'update_entry') || [])[3];
  out.toasts = page.toasts.map((t) => t.message);

  // a save that fails: the table is not rebuilt, the text stays
  page.calls.length = 0; page.toasts.length = 0;
  area.classList.add('dirty');
  page.lists['#entries-body textarea.dirty'] = [area];
  page.api.on('update_entry', () => ({ ok: false, error: 'disk full' }));
  page.el('entries-body').innerHTML = '<tr>kept</tr>';
  await page.ctx.loadEntries(true);
  out.failedCalls = page.calls.map((c) => c[0]);
  out.failedBody = page.el('entries-body').innerHTML;
  out.failedToast = page.toasts.map((t) => t.message);

  // leaving the row: to its own buttons it is not leaving; out of it, a quiet save
  page.calls.length = 0; page.toasts.length = 0;
  page.api.on('update_entry', () => ({ ok: true }));
  const row = page.get('#row1');
  const inside = page.get('#row1 button');
  row.contains = (el) => el === inside || el === area;
  page.elements['#row1 textarea.dst-input'] = area;
  area.classList.add('dirty');
  page.ctx.leaveRow(row, { relatedTarget: inside });
  await page.flush();
  out.insideCalls = page.calls.length;
  page.ctx.leaveRow(row, { relatedTarget: page.get('#elsewhere') });
  await page.flush(); await page.flush();
  out.outsideCalls = page.calls.map((c) => c[0]);
  out.outsideToasts = page.toasts.length;
  out.stillDirty = area.classList.contains('dirty');

  // switching games saves the table of the game being left first
  page.calls.length = 0;
  area.classList.add('dirty');
  page.lists['#entries-body textarea.dirty'] = [area];
  page.api.on('update_entry', () => { page.lists['#entries-body textarea.dirty'] = []; return { ok: true }; });
  page.api.on('use_game', () => ({ ok: true }));
  page.api.on('list_games', () => ({ ok: true, games: [{ slug: 'other' }], current: 'other' }));
  page.api.on('get_settings', () => ({ ok: true }));
  page.api.on('home_state', () => ({ ok: true, slug: 'other' }));
  await page.ctx.useGame('other', true);
  out.switchOrder = page.calls.map((c) => c[0]).slice(0, 2);
""")
    if out is None:
        return
    check(out["order"][:2] == ["update_entry", "entries"] and out["savedText"] == "typed",
          "a reset saves the typed row before reading the table again", str(out["order"]))
    check(out["toasts"] == [], "that save is quiet (no 'saved' toast)", str(out["toasts"]))
    check(out["failedCalls"] == ["update_entry"] and out["failedBody"] == "<tr>kept</tr>"
          and out["failedToast"] == ["disk full"], "a save that fails keeps the table and says why", str(out))
    check(out["insideCalls"] == 0, "moving to the row's own buttons is not leaving the row", str(out))
    check(out["outsideCalls"] == ["update_entry"] and out["outsideToasts"] == 0 and not out["stillDirty"],
          "leaving the row saves it, quietly", str(out))
    check(out["switchOrder"] == ["update_entry", "use_game"], "switching games saves the typed row first",
          str(out["switchOrder"]))


# ------------------------------------------------------------------------------------------- W2
def check_w2_model_known_after_download() -> None:
    print("== W2. after downloading through the wizard, the Overview knows the model is there ==")
    out = js("w2", HOME + """
  page.run("STATE.current = 'mygame'; STATE.installedModels = new Set();");
  page.run("STATE.rt = { slug: 'mygame', step: 'model', tier: 'light', tiers: [{ id: 'light', model: 'm:1', installed: true }], pulling: true, pullTimer: null };");
  page.api.on('ollama_pull_state', () => ({ ok: true, running: false, status: 'success', model: 'm:1' }));
  page.api.on('list_models', () => ({ ok: true, count: 1, models: [{ name: 'm:1', size_gb: 1 }] }));
  page.api.on('model_tiers', () => ({ ok: true, tiers: [{ id: 'light', model: 'm:1', installed: true }], server_ok: true }));
  page.ctx.rtPollPull();
  await page.wait(1100); await page.flush(); await page.flush();
  const check = page.ctx.translatorCheck(home({ translator: { backend: 'ollama', ready: true, model: 'm:1' } }));
  out.state = check.state;
  out.title = check.title;
""")
    if out is not None:
        check(out["state"] == "ok", "the overview says the translator is ready (not 'is not downloaded yet')", str(out))


# ------------------------------------------------------------------------------------- W3 / W18
def check_w3_other_game_progress() -> None:
    print("== W3/W18. another game's progress and the end of the job ==")
    out = js("w3", HOME + """
  page.run("STATE.current = 'b';");
  page.ctx.stateRestyle({ ok: true, progress: { running: true, slug: 'a', done: 3, total: 10 }, stats: { total: 5 } });
  out.msg = page.el('restyle-msg').textContent;
  out.stopHidden = page.el('btn-restyle-stop').classList.contains('hidden');
  out.btnDisabled = page.el('btn-restyle').disabled;
  out.barShown = !page.el('restyle-bar').classList.contains('hidden');
  // the job of A ends while B is shown: the label comes back
  page.api.on('progress', () => ({ ok: true, progress: { running: false, slug: 'a', done: 10, total: 10 }, stats: { total: 5 } }));
  page.ctx.pollRestyle('a');
  await page.wait(2100); await page.flush(); await page.flush();
  out.after = page.el('btn-restyle').textContent;
  out.stopBack = !page.el('btn-restyle-stop').classList.contains('hidden');
  // "Translate the queue now" ended: translated, not "again"
  page.toasts.length = 0;
  page.run("STATE.current = 'a';");
  page.api.on('progress', () => ({ ok: true, progress: { running: false, slug: 'a', done: 7, total: 7, label: 'translating' }, stats: { total: 5 } }));
  page.ctx.pollRestyle('a');
  await page.wait(2100); await page.flush(); await page.flush();
  out.queueToast = page.toasts.map((t) => t.message);
  // the overview card: stopped / error are not "done"
  page.ctx.renderHome(home({ progress: { running: false, done: 30, total: 100, stopped: true } }));
  out.stopped = page.el('tx-progress-label').textContent;
  page.ctx.renderHome(home({ progress: { running: false, done: 30, total: 100, error: 'the server went away' } }));
  out.error = page.el('tx-progress-label').textContent;
  out.errorTip = page.el('tx-progress-label').title;
  page.ctx.renderHome(home({ progress: { running: false, done: 100, total: 100 } }));
  out.done = page.el('tx-progress-label').textContent;
""")
    if out is None:
        return
    check("Translating a" in out["msg"] and "3" not in out["msg"], "another game's job is said by name, without its numbers",
          out["msg"])
    check(out["stopHidden"] and out["btnDisabled"] and out["barShown"], "without Stop, and this game cannot start one",
          str(out))
    check(out["after"].startswith("Retranslate everything") and out["stopBack"],
          "when that job ends the label comes back", str(out))
    check(out["queueToast"] == ["7 texts translated."], "the queue says 'translated', not 'translated again'",
          str(out["queueToast"]))
    check(out["stopped"].endswith("— stopped") and out["error"].endswith("— error")
          and out["errorTip"] == "the server went away" and out["done"].endswith("— done"),
          "the overview card says stopped / error (with the error in the tooltip) / done", str(out))


# ------------------------------------------------------------------------------------------- W4
def check_w4_toast_above_modal() -> None:
    print("== W4. the toast stays in front of the modal ==")
    css = read("style.css")
    toast = re.search(r"^\.toast \{[^}]*z-index:\s*(\d+)", css, re.M | re.S)
    modal = re.search(r"^\.modal \{[^}]*z-index:\s*(\d+)", css, re.M | re.S)
    check(bool(toast and modal) and int(toast.group(1)) > int(modal.group(1)),
          ".toast has a higher z-index than .modal", f"{toast and toast.group(1)} {modal and modal.group(1)}")


# ------------------------------------------------------------------------------------------- W5
def check_w5_cursor() -> None:
    print("== W5. 'Load more' continues after the last row shown ==")
    out = js("w5", """
  page.run("STATE.current = 'mygame';");
  page.el('f-filter').value = 'pending';
  const pages = [
    { ok: true, total: 4, rows: [{ id: 'a', source: 's', target: '' }, { id: 'b', source: 's', target: '' }], cursor: ['t', 1, 'b'], more: true },
    { ok: true, total: 2, rows: [{ id: 'c', source: 's', target: '' }, { id: 'd', source: 's', target: '' }], cursor: ['t', 3, 'd'], more: false },
  ];
  page.api.on('entries', () => pages.shift());
  page.api.on('progress', () => ({ ok: true, progress: {}, stats: {} }));
  await page.ctx.loadEntries(true);
  await page.ctx.loadEntries(false);
  const calls = page.calls.filter((c) => c[0] === 'entries');
  out.firstCursor = calls[0][6];
  out.secondCursor = calls[1][6];
  out.moreHidden = page.el('entries-more-btn').classList.contains('hidden');
""")
    if out is None:
        return
    check(out["firstCursor"] is None and out["secondCursor"] == ["t", 1, "b"],
          "the next page asks for the rows after the last one shown", str(out))
    check(out["moreHidden"] is True, "'Load more' goes away when the backend says there is no more", str(out))


# ------------------------------------------------------------------------------------- W6 / W22
def check_w6_settings_saved() -> None:
    print("== W6/W22. settings saved as you type; a number out of range ==")
    out = js("w6", """
  page.run("STATE.current = 'mygame'; STATE.settingsLoaded = true; STATE.styleGame = 'mygame';");
  page.run("STATE.settingRanges = { batch: { low: 1, high: 64, integer: true }, temperature: { low: 0, high: 2, integer: false }, num_ctx: { low: 512, high: 131072, integer: true }, num_predict: { low: 1, high: 32768, integer: true } };");
  page.el('api-backend').value = 'google';
  page.el('api-batch').value = '4';
  page.el('api-style').value = 'dark fantasy';
  page.api.on('set_settings', (data) => ({ ok: true }));
  page.api.on('ollama_status', () => ({ ok: true, running: false }));
  page.ctx.scheduleSettingsSave();
  out.before = page.calls.filter((c) => c[0] === 'set_settings').length;
  await page.wait(900); await page.flush();
  out.after = page.calls.filter((c) => c[0] === 'set_settings').length;
  // a quiet save that fails is said in the tab and stays
  page.api.on('set_settings', () => ({ ok: false, error: 'locked' }));
  await page.ctx.saveSettings(true);
  out.msg = page.el('settings-msg').textContent;
  await page.wait(2700);
  out.msgLater = page.el('settings-msg').textContent;
  // the switch of game waits when the box could not be saved
  page.calls.length = 0;
  await page.ctx.useGame('other', true);
  out.switchCalls = page.calls.map((c) => c[0]);
  // W22: a number out of range is not sent
  page.calls.length = 0;
  page.api.on('set_settings', () => ({ ok: true }));
  for (const bad of ['1e9', '2.5', '-3']) {
    page.el('api-batch').value = bad;
    await page.ctx.saveSettings(true);
  }
  page.el('api-batch').value = '4';
  page.el('api-temp').value = '5';
  await page.ctx.saveSettings(true);
  out.rangeCalls = page.calls.filter((c) => c[0] === 'set_settings').length;
  out.rangeMsg = page.el('settings-msg').textContent;
  page.el('api-temp').value = '0';
  await page.ctx.saveSettings(true);
  out.okCalls = page.calls.filter((c) => c[0] === 'set_settings').length;
  page.ctx.applySettingRanges();
  out.batchMax = page.el('api-batch').getAttribute('max');
  page.ctx.setupSettingsAutosave();
  out.listen = ['api-style', 'api-glossary', 'api-temp', 'api-url'].map((id) => (page.el(id).listeners.change || []).length);
  out.urlInput = (page.el('api-url').listeners.input || []).length;
""")
    if out is None:
        return
    check(out["before"] == 0 and out["after"] == 1, "typing saves a moment later, once", str(out))
    check(out["msg"] == "locked" and out["msgLater"] == "locked", "a quiet save that fails stays in the tab", str(out))
    check(out["switchCalls"] == ["set_settings"], "and the game is not switched over it", str(out["switchCalls"]))
    check(out["rangeCalls"] == 0 and "temperature" in out["rangeMsg"], "numbers out of range are not sent, and said",
          str(out))
    check(out["okCalls"] == 1 and out["batchMax"] == "64", "a number in range is sent; the boxes get the limits",
          str(out))
    check(out["listen"] == [1, 1, 1, 1] and out["urlInput"] == 0,
          "the boxes save as they change; the server address once it is typed out", str(out))


# ------------------------------------------------------------------------------------------- W7
def check_w7_wizard_saves_at_the_end() -> None:
    print("== W7. the wizard only switches the translator when the user confirms ==")
    out = js("w7", """
  page.run("STATE.current = 'mygame';");
  page.run("STATE.rt = { slug: 'mygame', step: 'model', tier: 'full', tiers: [{ id: 'full', model: 'heavy:1', installed: true, label: 'H' }], busy: false, serverOk: true };");
  page.api.on('get_settings', () => ({ ok: true, style: '' }));
  page.api.on('progress', () => ({ ok: true, progress: {}, stats: {} }));
  page.api.on('suggest_style', (slug, n, model) => ({ ok: true, style: 'written by ' + model }));
  await page.ctx.rtNext();          // model -> style
  out.afterModel = page.calls.filter((c) => c[0] === 'set_settings').length;
  await page.ctx.rtAutoStyle();
  out.styleModel = (page.calls.find((c) => c[0] === 'suggest_style') || [])[3];
  await page.ctx.rtNext();          // style -> run
  out.afterStyle = page.calls.filter((c) => c[0] === 'set_settings').length;
  page.ctx.closeRetranslateWizard();
  out.afterClose = page.calls.filter((c) => c[0] === 'set_settings').length;
  // the run saves the model, then the style, then translates
  page.calls.length = 0;
  page.run("STATE.rt = { slug: 'mygame', step: 'run', tier: 'full', tiers: [{ id: 'full', model: 'heavy:1', installed: true, label: 'H' }], busy: false, serverOk: true };");
  page.el('rt-style-text').value = 'my style';
  page.api.on('set_settings', () => ({ ok: true }));
  page.api.on('list_models', () => ({ ok: true, count: 0, models: [] }));
  page.api.on('ollama_status', () => ({ ok: true, running: true }));
  page.api.on('translate_pending', () => ({ ok: true }));
  await page.ctx.rtRun();
  const names = page.calls.map((c) => c[0]);
  out.runModel = page.calls.find((c) => c[0] === 'set_settings')[1];
  out.styleBeforeRun = names.lastIndexOf('set_settings') < names.indexOf('translate_pending');
""")
    if out is None:
        return
    check(out["afterModel"] == 0 and out["afterStyle"] == 0 and out["afterClose"] == 0,
          "going through the steps and closing saves nothing", str(out))
    check(out["styleModel"] == "heavy:1", "the style is written by the model picked in the wizard", str(out))
    check(out["runModel"] == {"backend": "ollama", "model": "heavy:1"} and out["styleBeforeRun"],
          "the last step saves the model and the style, then translates", str(out))


# ------------------------------------------------------------------------------------------- W8
def check_w8_home_not_rewritten() -> None:
    print("== W8. the Overview is not redrawn without a change ==")
    out = js("w8", HOME + """
  page.run("STATE.current = 'mygame';");
  page.ctx.renderHome(home());
  const ids = ['home-checks', 'home-actions', 'home-pair', 'home-img-sub'];
  const first = ids.map((id) => page.el(id).writes.innerHTML);
  page.ctx.renderHome(home());
  out.same = ids.map((id) => page.el(id).writes.innerHTML - first[ids.indexOf(id)]);
  page.ctx.renderHome(home({ game_running: true }));
  out.changed = page.el('home-actions').writes.innerHTML - first[1];
""")
    if out is None:
        return
    check(out["same"] == [0, 0, 0, 0], "a second identical draw writes nothing", str(out["same"]))
    check(out["changed"] == 1, "a change writes the block that changed", str(out))


# ------------------------------------------------------------------------------------------- W9
def check_w9_enter_on_cancel() -> None:
    print("== W9. Enter on 'Cancel' does not apply ==")
    out = js("w9", """
  page.run("STATE.picker = { slug: 'mygame', source: 'ja', target: 'en', initialSource: 'ja', initialTarget: 'pt-BR' };");
  page.el('picker-apply').disabled = false;
  let applied = 0;
  page.run("applyLangPicker = function () { __applied(); };");
  page.ctx.__applied = () => { applied += 1; };
  const cancel = page.get('#cancel');
  cancel.parents = { button: cancel };
  const keydown = page.document.listeners.keydown;
  page.ctx.setupLangPicker();
  const handlers = page.document.listeners.keydown;
  for (const fn of handlers) fn({ key: 'Enter', target: cancel, preventDefault() {} });
  out.onButton = applied;
  for (const fn of handlers) fn({ key: 'Enter', target: page.document.body, preventDefault() {} });
  out.elsewhere = applied;
  // the chosen tile keeps the focus
  page.run("STATE.sourceLanguages = { ja: 'Japanese', en: 'English' }; STATE.languages = { en: 'English', ja: 'Japanese' };");
  const tile = page.get('#picker-target .tile[data-code="en"]');
  page.ctx.pickLanguage('target', 'en');
  out.focused = page.document.activeElement === tile;
""")
    if out is None:
        return
    check(out["onButton"] == 0, "Enter on a button is that button's", str(out))
    check(out["elsewhere"] >= 1, "Enter elsewhere still applies", str(out))
    check(out["focused"] is True, "the tile just chosen keeps the focus", str(out))


# ------------------------------------------------------------------------------------------ W10
def check_w10_switch_during_read() -> None:
    print("== W10. switching games during an Overview read ==")
    out = js("w10", HOME + """
  page.run("STATE.current = 'a';");
  let release;
  page.api.on('home_state', (slug) => slug === 'a'
    ? new Promise((resolve) => { release = () => resolve(home({ slug: 'a' })); })
    : home({ slug: 'b' }));
  const first = page.ctx.refreshHome();
  page.run("STATE.current = 'b';");
  page.ctx.renderHomeLoading('b');
  out.loading = page.el('home-name').textContent + '|' + page.el('home-checks').innerHTML;
  page.ctx.refreshHome();           // asked while the read of A is on the way
  release();
  await first; await page.flush(); await page.flush();
  out.name = page.el('home-name').textContent;
  out.reads = page.calls.filter((c) => c[0] === 'home_state').map((c) => c[1]);
""")
    if out is None:
        return
    check(out["loading"] == "b|", "the switch clears the overview of the game before", str(out))
    check(out["reads"] == ["a", "b"] and out["name"] == "b", "the read asked meanwhile runs after, for the new game",
          str(out))


# ------------------------------------------------------------------------------------------ W11
def check_w11_install_result_kept() -> None:
    print("== W11. the install result is not lost when leaving the tab ==")
    out = js("w11", """
  page.run("STATE.detectedPath = 'C:/g/Game.exe'; STATE.add = { suggested_name: 'game' }; STATE.tab = 'home'; STATE.addTarget = 'en';");
  page.el('profile-name').value = 'game';
  page.api.on('install_game', () => ({ ok: false, error: 'no network', log: 'download failed' }));
  await page.ctx.doInstall();
  out.toast = page.toasts.map((t) => t.message);
  page.run("STATE.tab = 'add';");
  page.ctx.enterAddTab();
  out.step = page.run('STATE.addStep');
  out.title = page.el('add-result-title').textContent;
  page.ctx.enterAddTab();           // the second visit starts over
  out.second = page.run('STATE.addStep');
""")
    if out is None:
        return
    check(any("did not finish" in t and "game" in t for t in out["toast"]), "the failure is said in a toast",
          str(out["toast"]))
    check(out["step"] == "install" and out["title"] == "The installation did not finish",
          "the Add game tab still shows the result the first time", str(out))
    check(out["second"] == "pick", "and starts over after it was seen", str(out))


# ------------------------------------------------------------------------------------------ W13
def check_w13_failed_reads() -> None:
    print("== W13. a read that fails is not 'finished' ==")
    out = js("w13", """
  page.run("STATE.current = 'mygame';");
  let progressCalls = 0;
  page.api.on('progress', () => { progressCalls += 1; return progressCalls <= 2 ? { ok: false, error: 'busy' } : { ok: true, progress: { running: false, done: 4, label: 'translating' }, stats: {} }; });
  page.run("POLL_WAIT = 0;");
  page.ctx.pollRestyle('mygame');
  await page.wait(2100 * 3 + 200); await page.flush();
  out.restyle = page.toasts.map((t) => t.message);
  page.toasts.length = 0;
  let pulls = 0;
  page.api.on('ollama_pull_state', () => { pulls += 1; return pulls === 1 ? { ok: false, error: 'x' } : { ok: true, running: true, completed: 5, total: 10 }; });
  page.run("STATE.modelPull = { model: 'm:1', completed: 0, total: 0 };");
  page.ctx.pollModelPull('m:1');
  await page.wait(2300);
  out.pulls = pulls;
  out.stillFollowing = page.run('!!STATE.modelPull');
  out.pullToasts = page.toasts.map((t) => t.message);
""")
    if out is None:
        return
    check(out["restyle"] == ["4 texts translated."], "a failed progress read is retried, not taken as the end",
          str(out["restyle"]))
    check(out["pulls"] >= 2 and out["stillFollowing"] and out["pullToasts"] == [],
          "a failed download read is retried, and the download is still followed", str(out))


# ------------------------------------------------------------------------------------------ W14
def check_w14_status_poller() -> None:
    print("== W14. the 'status' poller returns the promise ==")
    boot = read("js", "boot.js")
    found = re.search(r"startPoll\('status', \(\) => (.*?), 2000\);", boot, re.S)
    check(bool(found) and found.group(1).lstrip().startswith("Promise.all("),
          "the status poller returns Promise.all of its reads", found.group(1)[:80] if found else "")


# ------------------------------------------------------------------------------------------ W15
def check_w15_scan_per_game() -> None:
    print("== W15. scan notice per game ==")
    out = js("w15", """
  page.run("STATE.current = 'a';");
  page.ctx.showImagesScan({ state: 'scanning', seq: 3, total: 0 });
  page.ctx.showImagesScan({ state: 'done', seq: 3, total: 2 });
  out.a = page.toasts.length;
  page.run("STATE.current = 'b';");
  page.ctx.showImagesScan({ state: 'done', seq: 5, total: 1 });   // an old scan of b, first seen now
  out.bOld = page.toasts.length;
  page.ctx.showImagesScan({ state: 'scanning', seq: 6, total: 0 });
  page.ctx.showImagesScan({ state: 'done', seq: 6, total: 1 });
  out.bNew = page.toasts.length;
  page.run("STATE.current = 'a';");
  page.ctx.showImagesScan({ state: 'done', seq: 3, total: 2 });   // back to a: already said
  out.aAgain = page.toasts.length;
""")
    if out is None:
        return
    check(out == {"a": 1, "bOld": 1, "bNew": 2, "aAgain": 2},
          "each game says its own scan once; an old scan seen for the first time is not repeated", str(out))


# ------------------------------------------------------------------------------------------ W16
def check_w16_language_redraw() -> None:
    print("== W16. switching the language redraws what came from an answer ==")
    out = js("w16", """
  page.run("STATE.current = 'mygame'; STATE.styleGame = 'mygame'; STATE.installedCount = 3;");
  page.ctx.renderStyleGame();
  page.ctx.renderInstalledCount();
  page.run("STATE.checks = { ok: true, items: [{ ok: true, label: 'Mods folder', label_code: 'check_mods_folder' }] };");
  page.ctx.renderChecks(page.run('STATE.checks'));
  out.before = [page.el('style-game').textContent, page.el('installed-count').textContent, page.el('checks').innerHTML.includes('Mods folder')];
  page.run("window.UETL_I18N.set('pt-BR');");
  out.after = [page.el('style-game').textContent, page.el('installed-count').textContent, page.el('checks').innerHTML.includes('pasta Mods')];
  page.run("STATE.opusStatus = null;");
""")
    if out is None:
        return
    check(out["before"][0] != out["after"][0] and out["before"][1] != out["after"][1] and out["after"][2],
          "the style label, the model count and the check list change language", str(out))


# ------------------------------------------------------------------------------------------ W19
def check_w19_confirmations() -> None:
    print("== W19. confirm before losing work ==")
    out = js("w19", """
  page.run("STATE.current = 'mygame'; STATE.imageTextures = 12;");
  page.el('api-style').value = 'line one\\nline two\\n';
  page.confirmAnswer = false;
  page.api.on('suggest_style', () => ({ ok: true, style: 'new' }));
  page.api.on('images_retranslate', () => ({ ok: true }));
  await page.ctx.autofillStyle();
  await page.ctx.retranslateImages();
  out.confirms = page.confirms.slice();
  out.calls = page.calls.map((c) => c[0]);
  out.style = page.el('api-style').value;
  page.el('api-style').value = '';
  page.confirms.length = 0;
  page.api.on('set_settings', () => ({ ok: true }));
  page.run("STATE.settingsLoaded = false;");
  await page.ctx.autofillStyle();
  out.emptyConfirms = page.confirms.length;
""")
    if out is None:
        return
    check(len(out["confirms"]) == 2 and "(2 lines)" in out["confirms"][0] and "12" in out["confirms"][1],
          "both ask, with the count", str(out["confirms"]))
    check(out["calls"] == [] and out["style"].startswith("line one"), "a 'no' changes nothing", str(out))
    check(out["emptyConfirms"] == 0, "an empty style box is filled without asking", str(out))


# ------------------------------------------------------------------------------------------ W20
def check_w20_long_operations() -> None:
    print("== W20. downloads and install on the Overview ==")
    out = js("w20", HOME + """
  page.run("STATE.current = 'mygame'; STATE.games = [{ slug: 'mygame', exe: 'C:/g/MyGame.exe' }];");
  page.api.on('ollama_pull', () => ({ ok: true }));
  page.api.on('ollama_pull_state', () => ({ ok: true, running: true, completed: 512 * 1048576, total: 2048 * 1048576 }));
  await page.ctx.downloadModel('m:1');
  await page.ctx.downloadModel('m:1');
  out.pulls = page.calls.filter((c) => c[0] === 'ollama_pull').length;
  await page.wait(1100);
  out.bar = page.el('model-pull-bar').style.width;
  out.barMsg = page.el('model-pull-msg').textContent;
  out.barShown = !page.el('model-pull').classList.contains('hidden');
  // install from the overview: one at a time, "Installing…", the output when it fails
  let release;
  page.api.on('install_game', () => new Promise((resolve) => { release = resolve; }));
  page.api.on('list_games', () => ({ ok: true, games: [{ slug: 'mygame', exe: 'C:/g/MyGame.exe' }], current: 'mygame' }));
  page.api.on('home_state', () => home());
  page.run("STATE.home = null;");
  page.ctx.renderHome(home());
  page.run("STATE.home = " + JSON.stringify({}) + ";");
  page.run("STATE.home = null;");
  const first = page.ctx.installCurrent();
  page.ctx.installCurrent();
  out.installs = page.calls.filter((c) => c[0] === 'install_game').length;
  out.wait = page.ctx.installCheck(home()).title;
  release({ ok: false, error: 'the game is open', log: 'line 1\\nline 2' });
  await first; await page.flush();
  page.ctx.renderHome(home());
  out.logShown = !page.el('home-install-log').classList.contains('hidden');
  out.log = page.el('home-install-log-text').textContent;
""")
    if out is None:
        return
    check(out["pulls"] == 1, "a second click does not start a second download", str(out))
    check(out["barShown"] and out["bar"] == "25%" and "512 MB of 2.0 GB (25%)" in out["barMsg"],
          "the download has a bar with the sizes", str(out))
    check(out["installs"] == 1 and out["wait"] == "Installing…", "one install at a time, and the overview says so",
          str(out))
    check(out["logShown"] and out["log"] == "line 1\nline 2", "a failed install shows the installer output", str(out))


# ------------------------------------------------------------------------------------------ W21
def check_w21_accessibility() -> None:
    print("== W21. accessibility ==")
    index = read("index.html")
    check('id="toast" class="toast" role="status"' in index, "#toast is a status region")
    labels = re.findall(r'<[^>]*aria-label="([^"]+)"[^>]*>', index)
    tags = re.findall(r'<[^>]*aria-label="[^"]+"[^>]*>', index)
    check(tags and all("data-i18n-aria=" in tag for tag in tags), "every aria-label has a data-i18n-aria",
          str([t[:60] for t in tags if "data-i18n-aria=" not in t]))
    closes = re.findall(r"<button[^>]*>✕</button>", index, re.S)
    check(closes and all("aria-label=" in b for b in closes), "the ✕ buttons have a name", str(len(closes)))
    icons = re.findall(r'<button class="btn icon-btn"[^>]*>', index, re.S)
    check(icons and all("aria-label=" in b for b in icons), "the ⋯ buttons have a name", str(len(icons)))
    tabs = re.findall(r'<button[^>]*role="tab"[^>]*>', index, re.S)
    check(tabs and all("aria-selected=" in b for b in tabs), "every role=tab has aria-selected", str(len(tabs)))
    out = js("w21", """
  const el = page.get('#labelled');
  el.dataset.i18nAria = 'Steps';
  page.lists['[data-i18n-aria]'] = [el];
  page.run("window.UETL_I18N.set('pt-BR');");
  out.label = el.getAttribute('aria-label');
  const back = page.get('#opener');
  back.focus();
  page.ctx.openModal('lang-picker');
  page.get('#inside').focus();
  page.ctx.closeModal('lang-picker');
  out.focusBack = page.document.activeElement === back;
""")
    if out is not None:
        check(out["label"] == "Etapas", "data-i18n-aria is translated", str(out))
        check(out["focusBack"] is True, "closing a dialog gives the focus back", str(out))
    check(len(labels) >= 7, "the labels were found", str(len(labels)))


# ------------------------------------------------------------------------------------------ W23
def check_w23_rows_and_search() -> None:
    print("== W23. only the new rows are fitted; the search does not carry over to another game ==")
    out = js("w23", """
  page.run("STATE.current = 'mygame';");
  const rows = [page.get('#r1'), page.get('#r2'), page.get('#r3')];
  page.lists['#entries-body textarea.dst-input'] = rows;
  page.el('entries-body').insertAdjacentHTML = () => { rows.push(page.get('#r4'), page.get('#r5')); };
  page.api.on('entries', () => ({ ok: true, total: 5, rows: [{ id: 'd' }, { id: 'e' }], more: false, cursor: ['t', 5, 'e'] }));
  let fitted = [];
  page.run("fitRow = function (el) { __fit(el); };");
  page.ctx.__fit = (el) => fitted.push(el.key);
  await page.ctx.loadEntries(false);
  await page.wait(5);
  out.fitted = fitted;
  page.el('f-query').value = 'sword';
  page.el('f-filter').value = 'failed';
  page.ctx.resetEntriesView();
  out.query = page.el('f-query').value;
  out.filter = page.el('f-filter').value;
""")
    if out is None:
        return
    check(out["fitted"] == ["#r4", "#r5"], "'Load more' fits only the new rows", str(out["fitted"]))
    check(out["query"] == "" and out["filter"] == "all", "the search and the filter start over for another game",
          str(out))
    texts = read("js", "tabs", "texts.js")
    check("resizeTimer = setTimeout" in texts, "the resize waits for the window to settle")


# ------------------------------------------------------------------------------------------ W24
def check_w24_no_esc_in_onclick() -> None:
    print("== W24. no esc() inside onclick ==")
    source = all_js()
    bad = re.findall(r"""on\w+="[^"]*'\$\{esc\(""", source)
    check(not bad, "no onclick=\"f('${esc(x)}')\" (the HTML undoes &#39; before the JavaScript runs)", str(bad[:4]))


# ------------------------------------------------------------------------------------------ W25
def check_w25_answers_of_the_game() -> None:
    print("== W25. the answer is checked against the game; dirty after typing during the save ==")
    out = js("w25", """
  page.run("STATE.current = 'a';");
  let release;
  page.api.on('images_state', () => new Promise((resolve) => { release = resolve; }));
  const pending = page.ctx.refreshImagesState();
  page.run("STATE.current = 'b';");
  release({ ok: false, error: 'state of a' });
  await pending;
  out.status = page.el('images-status').textContent;
  // a text typed while its save was on the way stays dirty
  const area = page.get('#area');
  area.value = 'first'; area.dataset.id = 'x'; area.classList.add('dirty');
  page.api.on('update_entry', () => { area.value = 'first and more'; return { ok: true }; });
  await page.ctx.saveRow(area);
  out.dirty = area.classList.contains('dirty');
""")
    if out is None:
        return
    check(out["status"] == "", "an answer for the game before is not drawn", str(out))
    check(out["dirty"] is True, "text typed during the save is still marked as not saved", str(out))
    source = all_js()
    check(not re.search(r"API\.call\([^;]*\)\.catch\(", source), "no dead .catch() on API.call (it never rejects)")
    state = read("js", "core", "state.js")
    for field in ("rt:", "entryStats:", "suggestedTiers:", "tierFit:", "installedModels:"):
        check(field in state, f"STATE declares {field[:-1]}")


def check_t13_prune_shows_the_list_first() -> None:
    print("== T1.3. cleaning the typing pieces: the list before deleting ==")
    out = js("t13", """
  page.run("STATE.current = 'mygame';");
  const pieces = [
    { id: 'a1', source: 'ゆ', final: 'ゆっくり' },
    { id: 'a2', source: 'ゆっ<b>', final: 'ゆっくり' },
  ];
  page.api.on('prune_preview', () => ({ ok: true, count: 2, total: 9, pieces }));
  page.api.on('prune_apply', (slug, ids) => ({ ok: true, removed: ids.length, backup: 'C:/p/translations.json.bak-1', cache_exported: true }));
  await page.ctx.findTypingPieces();
  out.open = page.el('prune-dialog').classList.contains('show');
  out.list = page.el('prune-list').innerHTML;
  out.sub = page.el('prune-sub').textContent;
  out.afterPreview = page.calls.map((c) => c[0]);
  page.ctx.closePruneDialog();
  out.closed = !page.el('prune-dialog').classList.contains('show');
  out.afterCancel = page.calls.map((c) => c[0]);
  await page.ctx.findTypingPieces();
  await page.ctx.applyPrune();
  const applied = page.calls.find((c) => c[0] === 'prune_apply');
  out.applied = applied ? applied.slice(1) : null;
  out.toast = page.toasts.map((x) => x.message).join(' | ');
  out.closedAfter = !page.el('prune-dialog').classList.contains('show');
  page.toasts.length = 0;
  page.calls.length = 0;
  page.api.on('prune_preview', () => ({ ok: true, count: 0, total: 9, pieces: [] }));
  await page.ctx.findTypingPieces();
  out.emptyOpen = page.el('prune-dialog').classList.contains('show');
  out.emptyToast = page.toasts.map((x) => x.message).join(' | ');
""")
    if out is None:
        return
    check(out["open"] is True and "ゆっくり" in out["list"] and "ゆっ&lt;b&gt;" in out["list"],
          "the list opens with each piece and its full text (escaped)", str(out["list"])[:200])
    check("2" in out["sub"] and "9" in out["sub"], "it says how many of how many", out["sub"])
    check("prune_apply" not in out["afterPreview"] and "prune_apply" not in out["afterCancel"] and out["closed"],
          "nothing is removed until the player confirms; Cancel closes", str(out))
    check(out["applied"] == ["mygame", ["a1", "a2"]], "Remove sends exactly the ids shown", str(out["applied"]))
    check(out["closedAfter"] and "2" in out["toast"] and "translations.json.bak-1" in out["toast"],
          "then it closes and says how many and where the copy is", out["toast"])
    check(out["emptyOpen"] is False and out["emptyToast"], "no pieces: a message, no empty dialog", str(out))


def check_c22_ue4ss_card() -> None:
    print("== C22. UE4SS card on the Tools tab ==")
    out = js("c22", """
  page.run("STATE.current = 'mygame';");
  const base = { origin: 'unknown', version: '1a2b3c4d', pinned: 'v4.0.0', same: false, layout: 'v4', backup: '', backup_version: '' };
  page.ctx.renderUe4ss(base);
  out.game = page.el('ue4ss-game').textContent;
  out.pinned = page.el('ue4ss-pinned').textContent;
  out.warning = page.el('ue4ss-warning').textContent;
  out.warnShown = !page.el('ue4ss-warning').classList.contains('hidden');
  out.replaceShown = !page.el('ue4ss-replace').classList.contains('hidden');
  out.restoreShown = !page.el('ue4ss-restore').classList.contains('hidden');
  page.ctx.renderUe4ss(Object.assign({}, base, { origin: 'uetl', version: 'v4.0.0', same: true, backup: 'uetl-backup-ue4ss-1', backup_version: '1a2b3c4d' }));
  out.ownWarn = !page.el('ue4ss-warning').classList.contains('hidden');
  out.ownReplace = !page.el('ue4ss-replace').classList.contains('hidden');
  out.ownRestore = !page.el('ue4ss-restore').classList.contains('hidden');
  out.ownGame = page.el('ue4ss-game').textContent;
  page.ctx.renderUe4ss(Object.assign({}, base, { layout: 'old' }));
  out.oldReplace = !page.el('ue4ss-replace').classList.contains('hidden');
  out.oldWarning = page.el('ue4ss-warning').textContent;
  page.ctx.renderUe4ss(Object.assign({}, base, { version: '30afe5ff', same: true }));
  out.sameReplace = !page.el('ue4ss-replace').classList.contains('hidden');
  page.ctx.renderUe4ss(Object.assign({}, base, { origin: 'missing', version: '' }));
  out.missing = page.el('ue4ss-game').textContent;

  page.run("STATE.ue4ss = " + JSON.stringify(base) + ";");
  page.confirmAnswer = false;
  await page.ctx.replaceUe4ss();
  out.noCalls = page.calls.filter((c) => c[0] === 'ue4ss_replace').length;
  out.confirm = page.confirms.slice();
  page.confirmAnswer = true;
  page.api.on('ue4ss_replace', () => ({ ok: true, log: '', ue4ss: Object.assign({}, base, { origin: 'uetl', version: 'v4.0.0', same: true, backup: 'uetl-backup-ue4ss-1', backup_version: '1a2b3c4d' }) }));
  page.api.on('check_install', () => ({ ok: true, items: [] }));
  await page.ctx.replaceUe4ss();
  out.replaced = page.calls.filter((c) => c[0] === 'ue4ss_replace').map((c) => c[1]);
  out.toast = page.toasts.map((x) => x.message).join(' | ');
  out.afterRestore = !page.el('ue4ss-restore').classList.contains('hidden');
  page.toasts.length = 0;
  page.api.on('ue4ss_restore', () => ({ ok: false, error: 'close the game before changing its UE4SS', error_code: 'ue4ss_close_game' }));
  await page.ctx.restoreUe4ss();
  out.restoreError = page.toasts.map((x) => [x.message, x.error]);
""")
    if out is None:
        return
    check("1a2b3c4d" in out["game"] and out["pinned"] == "v4.0.0", "both versions are shown", str(out))
    check(out["warnShown"] and "1a2b3c4d" in out["warning"] and "v4.0.0" in out["warning"] and out["replaceShown"]
          and not out["restoreShown"], "not uetl's, another version: the warning with both versions and the button",
          str(out))
    check(not out["ownWarn"] and not out["ownReplace"] and out["ownRestore"] and "v4.0.0" in out["ownGame"],
          "uetl's own: no warning, no swap; the restore button while a backup exists", str(out))
    check(not out["oldReplace"] and out["oldWarning"], "before v4: said, and no swap button", str(out))
    check(not out["sameReplace"], "someone else's install of the same build: nothing to swap", str(out))
    check(out["missing"] != "" and "1a2b3c4d" not in out["missing"], "no UE4SS: said so", str(out))
    check(out["noCalls"] == 0 and len(out["confirm"]) == 1 and "1a2b3c4d" in out["confirm"][0],
          "the swap asks first (with the versions); a 'no' does nothing", str(out))
    check(out["replaced"] == ["mygame"] and out["toast"] and out["afterRestore"],
          "then swaps, says so, and the restore button appears", str(out))
    check(out["restoreError"] and out["restoreError"][-1][1] is True, "a refused restore is an error toast", str(out))


def check_e1_add_shows_the_translator() -> None:
    print("== E1. Add game, step 2: which translator the game will use, and a way to change it ==")
    out = js("e1_add_translator", """
  page.run("STATE.addSource = 'ja'; STATE.addSavedTarget = 'en';");
  const line = (backend, model) => {
    page.el('api-backend').value = backend;
    page.el('api-model').value = model || '';
    page.ctx.renderAddLanguages();
    return page.el('add-translator').textContent;
  };
  out.google = line('google');
  out.opus = line('opus_mt');
  out.ai = line('ollama', 'hf.co/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive:Q4_K_M');
  out.noModel = line('ollama', '');
  page.run("window.UETL_I18N.set('pt-BR');");
  out.googlePt = line('google');
  page.run("STATE.uiMode = 'advanced';");  // Simple opens a smaller choice instead (E15)
  page.ctx.openTranslatorChoice();
  out.tab = page.run('STATE.tab');
""")
    if out is None:
        return
    check("sent to Google" in (out["google"] or ""), "Google: says the text is sent to Google", str(out))
    check("Offline translator" in (out["opus"] or ""), "offline translator named", str(out))
    check("Gemma-4-E4B-Uncensored-HauhauCS-Aggressive:Q4_K_M" in (out["ai"] or "")
          and "hf.co/" not in (out["ai"] or ""), "AI: the short model name", str(out))
    check("No model chosen yet" in (out["noModel"] or ""), "AI without a model: says so", str(out))
    check("enviado ao Google" in (out["googlePt"] or ""), "the line follows the window language", str(out))
    check(out["tab"] == "ai", "Advanced: change opens the Translator tab", str(out))
    index = read("index.html")
    button = re.search(r'<button id="add-translator-btn"[^>]*>(.*?)</button>', index, re.S)
    check(button is not None and 'class="pair-btn big translator-btn" onclick="openTranslatorChoice()"' in button.group(0)
          and '<span id="add-translator"></span>' in button.group(1) and 'class="pair-change" data-i18n="change"' in button.group(1),
          "the translator line is a big button like the languages one (not a small link)", "index.html")


# The answers of the AI setup (easy mode phase 2): four tiers, and Ollama with one tier model, the
# same model under its ":latest" name and one model of the user's own.
AI_SETUP = """
const TIERS = [
  { id: 'extra_light', name: 'Extra light', model: 'el:1', label: 'EL', vram_gb: 2, download_gb: 2.5, fit: 'fits', installed: true },
  { id: 'light', name: 'Light', model: 'li:1', label: 'LI', vram_gb: 3.3, download_gb: 3.4, fit: 'try', installed: false },
  { id: 'medium', name: 'Medium', model: 'me:1', label: 'ME', vram_gb: 6, download_gb: 5, fit: 'closed_only', installed: false },
  { id: 'full', name: 'Heavy', model: 'fu:1', label: 'FU', vram_gb: 10, download_gb: 9, fit: 'no', installed: false },
];
const MODELS = [
  { name: 'el:1', tier: 'extra_light', fit: 'fits', size_gb: 2.3 },
  { name: 'el:1:latest', tier: '', fit: 'fits', size_gb: 2.3 },
  { name: 'qwen3:8b', tier: '', fit: 'closed_only', size_gb: 5 },
];
const tiersAnswer = (extra = {}) => Object.assign({ ok: true, tiers: TIERS, vram_mb: 8192, recommended: 'extra_light',
  recommended_closed: 'light', current_model: '', backend: 'google', server_ok: true }, extra);
const aiFakes = (vram) => {
  page.api.on('ollama_status', () => ({ ok: true, running: true, installed: true, version: '0.12' }));
  page.api.on('model_tiers', () => tiersAnswer(vram === undefined ? {} : { vram_mb: vram, recommended: '' }));
  page.api.on('list_models', () => ({ ok: true, count: MODELS.length, models: MODELS }));
  page.api.on('ollama_pull_state', () => ({ ok: true, running: false }));
};
const result = (extra = {}) => Object.assign({ ok: true, model: 'el:1', sample: 'はい', translation: 'Yes', seconds: 0.4,
  load_seconds: 3.1, processor: 'gpu', gpu_percent: 100, verdict: 'good' }, extra);
"""


def check_e2_ai_setup_step() -> None:
    print("== E2. AI setup: the step is the first one not done ==")
    out = js("e2_ai_setup_step", """
  const step = (status, state) => page.ctx.aiSetupStep(status, state);
  const has = { models: [{ name: 'el:1' }] };
  out.steps = [
    step({ running: false, installed: false }, {}),
    step({ running: false, installed: true }, {}),
    step({ running: true, installed: false }, {}),
    step({ running: true, installed: true }, { step: 'model' }),
    step({ running: true, installed: true }, Object.assign({ step: 'test', model: 'el:1:latest' }, has)),
    step({ running: true, installed: true }, Object.assign({ step: 'test', model: 'li:1' }, has)),
    step({ running: false, installed: true }, Object.assign({ step: 'test', model: 'el:1' }, has)),
    step({ running: false, installed: true }, Object.assign({ step: 'test', model: 'el:1', testing: true }, has)),
    step(null, null),
  ];
""")
    if out is None:
        return
    check(out["steps"] == ["install", "start", "model", "model", "test", "model", "start", "test", "install"],
          "install / start / model / test, in order; test only with the model installed (one failed reading does not end it)",
          str(out))


def check_e3_ai_setup_walks_by_itself() -> None:
    print("== E3. AI setup: each step marks itself done; nothing is saved until the last button ==")
    out = js("e3_ai_setup_walk", AI_SETUP + """
  aiFakes();
  let status = { ok: true, running: false, installed: false };
  page.api.on('ollama_status', () => status);
  page.api.on('open_url', () => ({ ok: true }));
  page.api.on('ollama_start', () => ({ ok: true, starting: true, pid: 5 }));
  await page.ctx.openAiSetup('home');
  out.first = page.run('STATE.aiSetup.step');
  out.installShown = !page.el('ai-install').classList.contains('hidden');
  await page.ctx.aiSetupOpenDownload();
  out.opened = (page.calls.find((c) => c[0] === 'open_url') || [])[1];
  status = { ok: true, running: false, installed: true };
  await page.ctx.aiSetupTick();
  out.second = page.run('STATE.aiSetup.step');
  out.startMsg = page.el('ai-start-msg').textContent;
  status = { ok: true, running: true, installed: true, version: '0.12' };
  await page.wait(1600);
  await page.ctx.aiSetupTick();
  out.third = page.run('STATE.aiSetup.step');
  out.starts = page.calls.filter((c) => c[0] === 'ollama_start').length;
  out.selected = page.run('STATE.aiSetup.model');
  out.tiers = page.el('ai-tiers').innerHTML;
  out.own = page.el('ai-own-list').innerHTML;
  out.ownTitle = page.el('ai-own-title').textContent;
  out.ownOpen = page.el('ai-own').open;
  out.nextOff = page.el('ai-next').disabled;
  page.ctx.aiSetupPick('li:1');
  out.nextOffLight = page.el('ai-next').disabled;
  out.noteLight = page.el('ai-note').innerHTML;
  out.testOffLight = page.el('ai-alt').classList.contains('hidden');
  page.ctx.aiSetupPick('el:1');
  page.api.on('ai_setup_test', (model, slug) => result({ model }));
  out.testLabel = page.el('ai-alt').textContent;
  page.ctx.aiSetupAlt();
  await page.flush(); await page.flush();
  out.fourth = page.run('STATE.aiSetup.step');
  out.testArgs = (page.calls.find((c) => c[0] === 'ai_setup_test') || []).slice(1);
  out.result = page.el('ai-test-result').innerHTML;
  out.nextText = page.el('ai-next').textContent;
  out.altHidden = page.el('ai-alt').classList.contains('hidden');
  out.savedBefore = page.calls.filter((c) => c[0] === 'set_settings').length;
  page.api.on('set_settings', () => ({ ok: true }));
  page.api.on('get_settings', () => ({ ok: true, backend: 'ollama', model: 'el:1' }));
  await page.ctx.aiSetupUse();
  out.saved = page.calls.filter((c) => c[0] === 'set_settings').map((c) => c[1]);
  out.closed = page.run('STATE.aiSetup === null');
  out.toast = (page.toasts[page.toasts.length - 1] || {}).message;
""")
    if out is None:
        return
    check(out["first"] == "install" and out["installShown"] and out["opened"] == "https://ollama.com/download",
          "Ollama missing: the install step, and its button opens the download page", str(out))
    check(out["second"] == "start" and "Starting Ollama" in (out["startMsg"] or ""),
          "installed: the step moves to start by itself and says it is starting", str(out))
    check(out["third"] == "model" and out["starts"] == 1, "running: the model step; Ollama was started once", str(out))
    check(out["selected"] == "el:1" and "recommended for your card" in (out["tiers"] or ""),
          "nothing chosen before: the first tier comes selected", str(out))
    check("qwen3:8b" in (out["own"] or "") and "el:1" not in (out["own"] or "")
          and out["ownTitle"] == "Already in your Ollama (1)" and out["ownOpen"] is True,
          "'Already in your Ollama' lists only models that are not a tier (open with a few)", str(out))
    check(out["nextOff"] is False and out["nextOffLight"] is True and "Download Light (3.4 GB)" in (out["noteLight"] or ""),
          "the main button needs an installed model; a tier not downloaded offers its download", str(out))
    check(out["testOffLight"] is True and out["testLabel"] == "Test this model" and out["fourth"] == "test"
          and out["testArgs"] and out["testArgs"][0] == "el:1",
          "Test this model (only for an installed one) runs the test with the chosen model", str(out))
    check("Ran on the video card" in (out["result"] or "") and "0.4 s per line" in (out["result"] or "")
          and "Fast enough" in (out["result"] or ""), "the result: where it ran, seconds per line, verdict", str(out))
    check(out["nextText"] == "Use the AI to translate" and out["altHidden"] is True,
          "good: one button, Use the AI to translate", str(out))
    check(out["savedBefore"] == 0, "nothing saved before the last button", str(out))
    check(out["saved"] == [{"backend": "ollama", "model": "el:1"}] and out["closed"],
          "Use the AI to translate saves the AI and the model, then closes", str(out))


def check_e4_ai_setup_close_and_verdicts() -> None:
    print("== E4. AI setup: closing saves nothing; slow and too slow; no card read ==")
    out = js("e4_ai_setup_verdicts", AI_SETUP + """
  aiFakes();
  page.el('api-backend').value = 'google';
  page.api.on('set_settings', () => ({ ok: true }));
  await page.ctx.openAiSetup('ai');
  page.ctx.closeAiSetup();
  out.closeSaves = page.calls.filter((c) => c[0] === 'set_settings').length;
  out.closed = page.run('STATE.aiSetup === null');
  const atTest = async (answer) => {
    await page.ctx.openAiSetup('ai');
    page.api.on('ai_setup_test', () => answer);
    page.ctx.aiSetupAlt();
    await page.flush(); await page.flush();
    return { next: page.el('ai-next').textContent, alt: page.el('ai-alt').textContent,
      altHidden: page.el('ai-alt').classList.contains('hidden'), html: page.el('ai-test-result').innerHTML };
  };
  out.slow = await atTest(result({ seconds: 3.2, verdict: 'slow', processor: 'mixed', gpu_percent: 60 }));
  page.ctx.closeAiSetup();
  out.tooSlow = await atTest(result({ seconds: 7, verdict: 'too_slow', processor: 'gpu' }));
  page.ctx.aiSetupNext();  // the main button keeps Google
  out.keepSaves = page.calls.filter((c) => c[0] === 'set_settings').length;
  out.keepClosed = page.run('STATE.aiSetup === null');
  out.cpu = await atTest(result({ seconds: 0.8, verdict: 'good', processor: 'cpu', gpu_percent: 0 }));
  page.ctx.aiSetupAlt();  // "Use the AI anyway"
  await page.flush(); await page.flush();
  out.anywaySaves = page.calls.filter((c) => c[0] === 'set_settings').map((c) => c[1]);
  page.ctx.closeAiSetup();

  // no card read: the big warning, no tier selected, the list hidden until "Try the AI anyway"
  aiFakes(0);
  await page.ctx.openAiSetup('ai');
  out.noCard = {
    alert: !page.el('ai-no-card').classList.contains('hidden'),
    listHidden: page.el('ai-choices').classList.contains('hidden'),
    keep: page.el('ai-no-card-keep').textContent,
    selected: page.run('STATE.aiSetup.model'),
    recommended: page.el('ai-tiers').innerHTML.includes('recommended for your card'),
    nextHidden: page.el('ai-next').classList.contains('hidden'),
  };
  page.ctx.aiSetupTryAnyway();
  out.noCardAfter = { listHidden: page.el('ai-choices').classList.contains('hidden'),
    selected: page.run('STATE.aiSetup.model'), nextHidden: page.el('ai-next').classList.contains('hidden') };
  page.run("window.UETL_I18N.set('pt-BR');");  // it sends uetl:language
  out.ptTitle = page.el('ai-own-title').textContent;
  out.ptKeep = page.el('ai-no-card-keep').textContent;
""")
    if out is None:
        return
    check(out["closeSaves"] == 0 and out["closed"], "closing the setup saves nothing", str(out))
    slow = out["slow"] or {}
    check(slow.get("next") == "Use the AI to translate" and slow.get("alt") == "Keep Google Translate"
          and not slow.get("altHidden") and "few seconds" in slow.get("html", "")
          and "Ran partly on the video card (60%)" in slow.get("html", "")
          and "processor is shared" in slow.get("html", ""),
          "slow: Use the AI first, Keep Google second; partly on the card, with the shared-processor note", str(slow))
    too = out["tooSlow"] or {}
    check(too.get("next") == "Keep Google Translate" and too.get("alt") == "Use the AI anyway"
          and "Too slow for playing" in too.get("html", ""), "too slow: Keep Google first, Use the AI anyway second", str(too))
    check(out["keepSaves"] == 0 and out["keepClosed"], "Keep Google Translate closes and saves nothing", str(out))
    cpu = out["cpu"] or {}
    check("Too slow for playing" in cpu.get("html", "") and "Ran on the processor" in cpu.get("html", ""),
          "on the processor: the danger box even with a good time", str(cpu))
    check(out["anywaySaves"] == [{"backend": "ollama", "model": "el:1"}], "Use the AI anyway saves the AI", str(out))
    nc = out["noCard"] or {}
    check(nc.get("alert") and nc.get("listHidden") and nc.get("keep") == "Keep Google Translate"
          and nc.get("selected") == "" and not nc.get("recommended") and nc.get("nextHidden"),
          "no card read: big warning, list hidden, nothing selected or recommended", str(nc))
    after = out["noCardAfter"] or {}
    check(after.get("listHidden") is False and after.get("selected") == "" and after.get("nextHidden") is False,
          "Try the AI anyway shows the list, still with nothing selected", str(after))
    check(out["ptTitle"] == "Já no seu Ollama (1)" and out["ptKeep"] == "Continuar com o Google Tradutor",
          "the setup is drawn again in the window language", str(out))


def check_e23_the_model_test_is_a_choice() -> None:
    print("== E23. AI setup: testing the model is a choice; the last button never waits for it ==")
    out = js("e23_ai_setup_no_forced_test", AI_SETUP + """
  aiFakes();
  page.el('api-backend').value = 'google';
  page.api.on('set_settings', () => ({ ok: true }));
  page.api.on('get_settings', () => ({ ok: true, backend: 'google', model: '' }));
  const calls = (name) => page.calls.filter((c) => c[0] === name).map((c) => c[1]);
  const foot = () => ['ai-back', 'ai-alt', 'ai-next'].map((id) => {
    const b = page.el(id);
    return b.classList.contains('hidden') ? '' : (b.textContent || id) + (b.disabled ? ' (off)' : '');
  });
  const settle = async () => { await page.flush(); await page.flush(); await page.flush(); };
  // a test that answers only when told to
  const pending = [];
  page.api.on('ai_setup_test', (model) => new Promise((resolve) => pending.push((extra) => resolve(result(Object.assign({ model }, extra))))));

  // 1. an installed model: the last button is there at once and saves; no test ran
  await page.ctx.openAiSetup('home');
  out.model = foot();
  page.ctx.aiSetupNext();
  await settle();
  out.direct = { saved: calls('set_settings'), tests: calls('ai_setup_test').length, closed: page.run('STATE.aiSetup === null') };

  // 2. a model to download: the last button turns on when it is there, still with no test
  page.calls.length = 0;
  await page.ctx.openAiSetup('home');
  page.ctx.aiSetupPick('li:1');
  out.missing = foot();
  page.api.on('ollama_pull', () => ({ ok: true }));
  page.api.on('ollama_pull_state', () => ({ ok: true, running: true, model: 'li:1', completed: 1, total: 2 }));
  await page.ctx.aiSetupPull();
  await page.ctx.aiSetupTick();
  out.downloading = foot();
  page.api.on('ollama_pull_state', () => ({ ok: true, running: false, status: 'done' }));
  page.api.on('list_models', () => ({ ok: true, count: 4, models: MODELS.concat([{ name: 'li:1', tier: 'light', fit: 'try', size_gb: 3.1 }]) }));
  await page.ctx.aiSetupTick();
  out.downloaded = foot();
  out.downloadedModel = page.run('STATE.aiSetup.model');
  out.downloadTests = calls('ai_setup_test').length;

  // 3. while a test runs, the last button and Back work
  page.ctx.aiSetupAlt();
  await settle();
  out.testing = foot();
  page.ctx.aiSetupNext();
  await settle();
  out.during = { saved: calls('set_settings'), closed: page.run('STATE.aiSetup === null') };
  pending.shift()({ verdict: 'too_slow' });  // its answer comes when the window is gone
  await settle();
  out.lateAfterClose = page.run('STATE.aiSetup === null');

  // 4. Back leaves the test; its late answer is not shown as the one of the next test
  page.calls.length = 0;
  await page.ctx.openAiSetup('home');
  page.ctx.aiSetupPick('qwen3:8b');
  page.ctx.aiSetupAlt();
  await settle();
  page.ctx.aiSetupBack();
  await settle();
  out.back = [page.run('STATE.aiSetup.step'), foot()];
  page.ctx.aiSetupPick('el:1');
  page.ctx.aiSetupAlt();
  await settle();
  pending.shift()({ verdict: 'too_slow' });  // qwen3:8b, left behind
  await settle();
  out.stale = [page.run('STATE.aiSetup.test'), page.run('STATE.aiSetup.testing')];
  pending.shift()({});  // el:1
  await settle();
  out.fresh = [page.run('STATE.aiSetup.test.model'), foot()];
  page.ctx.closeAiSetup();

  // 5. a test that fails does not close the door
  page.calls.length = 0;
  page.api.on('ai_setup_test', () => ({ ok: false, error: 'boom' }));
  await page.ctx.openAiSetup('home');
  page.ctx.aiSetupPick('el:1');
  page.ctx.aiSetupAlt();
  await settle();
  out.failed = [foot(), page.el('ai-test-result').innerHTML.includes('boom')];
  page.ctx.aiSetupAlt();
  await settle();
  out.failedSaved = calls('set_settings');
""")
    if out is None:
        return
    save = [{"backend": "ollama", "model": "el:1"}]
    check(out["model"] == ["", "Test this model", "Use the AI to translate"],
          "the model step ends the setup: the last button is there, the test is beside it", str(out["model"]))
    check(out["direct"] == {"saved": save, "tests": 0, "closed": True},
          "the last button saves and closes with no test", str(out["direct"]))
    check(out["missing"] == ["", "", "Use the AI to translate (off)"] and out["downloading"] == out["missing"],
          "a model that is not here yet: the last button waits for the download", str([out["missing"], out["downloading"]]))
    check(out["downloaded"] == ["", "Test this model", "Use the AI to translate"] and out["downloadedModel"] == "li:1"
          and out["downloadTests"] == 0, "...and turns on when it ends, with no test", str(out))
    check(out["testing"] == ["ai-back", "", "Use the AI to translate"], "while a test runs, Back and the last button work",
          str(out["testing"]))
    check(out["during"] == {"saved": [{"backend": "ollama", "model": "li:1"}], "closed": True} and out["lateAfterClose"],
          "the last button saves in the middle of a test, whose answer is then ignored", str(out["during"]))
    check(out["back"] == ["model", ["", "Test this model", "Use the AI to translate"]], "Back leaves a test without waiting",
          str(out["back"]))
    check(out["stale"] == [None, True] and out["fresh"][0] == "el:1", "the answer of a test left behind is not shown",
          str([out["stale"], out["fresh"]]))
    check(out["failed"] == [["ai-back", "Use the AI anyway", "Keep Google Translate"], True] and out["failedSaved"] == save,
          "a test that fails: its error, and the AI can still be used", str([out["failed"], out["failedSaved"]]))
    steps = re.search(r'<ol class="steps rt-steps ai-steps".*?</ol>', read("index.html"), re.S)
    check(steps is not None and re.findall(r'data-step="(\w+)"', steps.group(0)) == ["install", "start", "model"],
          "the steps on the screen end at the model", steps.group(0) if steps else "")


def check_e24_ai_setup_reads_an_empty_list_again() -> None:
    print("== E24. AI setup: just after Ollama opens its list can come back empty; it is read again ==")
    out = js("e24_ai_setup_empty_list", AI_SETUP + """
  aiFakes();
  let ready = false;
  page.api.on('model_tiers', () => tiersAnswer({ current_model: 'qwen3:8b', tiers: TIERS.map((tier) => Object.assign({}, tier, { installed: ready && tier.installed })) }));
  page.api.on('list_models', () => (ready ? { ok: true, count: MODELS.length, models: MODELS } : { ok: true, count: 0, models: [] }));
  const reads = () => page.calls.filter((c) => c[0] === 'list_models').length;
  await page.ctx.openAiSetup('home');
  out.first = [page.run('STATE.aiSetup.model'), page.el('ai-next').disabled];
  ready = true;
  await page.ctx.aiSetupTick();
  out.second = [page.run('STATE.aiSetup.model'), page.el('ai-next').disabled];
  const settled = reads();
  await page.ctx.aiSetupTick();
  out.quiet = reads() - settled;
  page.ctx.closeAiSetup();

  // an Ollama with no model at all: a few more readings, and a choice of the user stays
  ready = false;
  page.calls.length = 0;
  await page.ctx.openAiSetup('home');
  page.ctx.aiSetupPick('li:1');
  for (let i = 0; i < 9; i += 1) await page.ctx.aiSetupTick();
  out.empty = [reads(), page.run('STATE.aiSetup.model')];
""")
    if out is None:
        return
    check(out["first"] == ["qwen3:8b", True] and out["second"] == ["qwen3:8b", False],
          "the chosen model stays selected, and can be used once it shows up", str(out))
    check(out["quiet"] == 0, "with models in the list it is not read at every poll", str(out))
    check(out["empty"] == [6, "li:1"], "with none it stops after a few readings, and the picked model stays", str(out))


def check_e25_ai_setup_never_holds_the_player() -> None:
    print("== E25. AI setup: no dead end, and what is saved is what the screen says ==")
    out = js("e25_ai_setup_no_dead_end", AI_SETUP + """
  aiFakes();
  let up = true;
  let starts = 0;
  page.api.on('ollama_status', () => ({ ok: true, running: up, installed: true, version: '0.12' }));
  page.api.on('ollama_start', () => { starts += 1; up = true; return { ok: true, already: true }; });
  page.el('api-backend').value = 'google';
  page.api.on('set_settings', () => ({ ok: true }));
  page.api.on('get_settings', () => ({ ok: true, backend: 'google', model: '' }));
  page.api.on('ai_setup_test_stop', () => ({ ok: true }));
  const calls = (name) => page.calls.filter((c) => c[0] === name).map((c) => c.slice(1));
  const step = () => page.run('STATE.aiSetup && STATE.aiSetup.step');
  const picked = () => page.run('STATE.aiSetup.model');
  const settle = async () => { for (let i = 0; i < 5; i += 1) await page.flush(); };
  const nextOff = () => page.el('ai-next').disabled || page.el('ai-next').classList.contains('hidden');

  // 1. a click on another model while the last button is saving
  let saved;
  page.api.on('set_settings', () => new Promise((resolve) => { saved = () => resolve({ ok: true }); }));
  await page.ctx.openAiSetup('home');
  page.ctx.aiSetupNext();
  await settle();
  page.ctx.aiSetupPick('qwen3:8b');
  page.document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
  out.whileSaving = [picked(), step()];
  saved();
  await settle();
  out.saved = [calls('set_settings')[0][0].model, page.toasts[page.toasts.length - 1].message, step()];
  page.api.on('set_settings', () => ({ ok: true }));

  // 2. another model is downloading: one that is here can be picked and used at once
  page.calls.length = 0;
  page.api.on('ollama_pull_state', () => ({ ok: true, running: true, model: 'li:1', completed: 1, total: 2 }));
  await page.ctx.openAiSetup('home');
  out.keepsInstalled = [picked(), nextOff()];
  page.ctx.aiSetupPick('li:1');
  out.downloading = nextOff();
  page.ctx.aiSetupPick('qwen3:8b');
  out.other = [picked(), nextOff()];
  page.ctx.aiSetupNext();
  await settle();
  out.used = calls('set_settings').map((c) => c[0].model);

  // 3. opened again with nothing installed: the model on its way is the one selected
  page.api.on('list_models', () => ({ ok: true, count: 0, models: [] }));
  page.api.on('model_tiers', () => tiersAnswer({ tiers: TIERS.map((tier) => Object.assign({}, tier, { installed: false })) }));
  await page.ctx.openAiSetup('home');
  out.onItsWay = [picked(), nextOff()];
  page.ctx.closeAiSetup();
  aiFakes();
  page.api.on('ollama_status', () => ({ ok: true, running: up, installed: true, version: '0.12' }));

  // 4. a test that is left says so to the app, by its id; one failed reading does not end it
  page.calls.length = 0;
  page.api.on('ai_setup_test', () => new Promise(() => {}));
  await page.ctx.openAiSetup('home');
  page.ctx.aiSetupAlt();
  await settle();
  up = false;
  await page.ctx.aiSetupTick();
  out.oneReading = step();
  up = true;
  page.ctx.aiSetupBack();
  await settle();
  page.ctx.aiSetupAlt();
  await settle();
  page.ctx.closeAiSetup();
  out.testIds = calls('ai_setup_test').map((c) => c[2]);
  out.stopIds = calls('ai_setup_test_stop').map((c) => c[0]);

  // 5. Ollama started here once and then closed: the error with "Try again", not a wait for ever
  up = false;
  starts = 0;
  await page.ctx.openAiSetup('home');
  await settle();
  out.started = [step(), starts];
  up = false;
  await page.ctx.aiSetupTick();
  await page.ctx.aiSetupTick();
  out.gone = [step(), starts, page.el('ai-start-error').classList.contains('hidden'), page.el('ai-start-error-text').textContent,
    page.el('ai-start-msg').textContent];
  page.ctx.aiSetupStartAgain();
  await settle();
  out.back = [step(), starts];

  // 6. a reading that changes nothing writes nothing (the focus and a click would be lost)
  page.ctx.aiSetupPick('li:1');
  const writes = () => ['ai-tiers', 'ai-own-list', 'ai-note'].map((id) => page.el(id).writes.innerHTML);
  const before = writes();
  await page.ctx.aiSetupTick();
  await page.ctx.aiSetupTick();
  out.rewritten = writes().map((n, i) => n - before[i]);
  out.note = page.el('ai-note').innerHTML.includes('aiSetupPull()');
  const held = page.document.createElement('button');
  const again = page.document.createElement('button');
  held.dataset.model = again.dataset.model = 'el:1';
  page.el('ai-tiers').contains = (el) => el === held;
  page.lists['#ai-tiers [data-model]'] = [again];
  held.focus();
  page.ctx.aiSetupPick('el:1');  // the list is written again: the keyboard stays on the same model
  out.focus = page.document.activeElement === again;

  // 7. Escape closes it, unless the key was for something on top
  page.document.dispatchEvent({ type: 'keydown', key: 'Escape', defaultPrevented: true, preventDefault() {} });
  out.escapeOther = step();
  page.document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
  out.escape = step();
""")
    if out is None:
        return
    check(out["whileSaving"] == ["el:1", "model"] and out["saved"][0] == "el:1" and "(el:1)" in out["saved"][1]
          and out["saved"][2] is None, "while it saves, the list and Escape wait: the message names the saved model",
          str([out["whileSaving"], out["saved"]]))
    check(out["keepsInstalled"] == ["el:1", False] and out["downloading"] is True and out["other"] == ["qwen3:8b", False]
          and out["used"] == ["qwen3:8b"], "the download of another model does not hold the ones already here",
          str([out[k] for k in ("keepsInstalled", "downloading", "other", "used")]))
    check(out["onItsWay"] == ["li:1", True], "opened again during a download: that model is the selected one", str(out["onItsWay"]))
    check(out["oneReading"] == "test", "one failed reading of Ollama does not end a test", str(out["oneReading"]))
    check(len(out["testIds"]) == 2 and len(set(out["testIds"])) == 2 and out["stopIds"] == out["testIds"],
          "Back and the X tell the app which test was left", str([out["testIds"], out["stopIds"]]))
    check(out["started"] == ["model", 1] and out["gone"][:3] == ["start", 1, False] and out["gone"][3] and out["gone"][4] == "",
          "Ollama closed later on: the error and Try again, and it is not opened again by itself", str([out["started"], out["gone"]]))
    check(out["back"] == ["model", 2], "Try again starts it", str(out["back"]))
    check(out["rewritten"] == [0, 0, 0] and out["note"], "a reading that changes nothing writes nothing", str(out["rewritten"]))
    check(out["focus"] is True, "picking with the keyboard keeps the focus on the model")
    check(out["escapeOther"] == "model" and out["escape"] is None, "Escape closes the setup",
          str([out["escapeOther"], out["escape"]]))


def check_e5_translator_tab_no_card() -> None:
    print("== E5. Translator tab: no card read says so in the fit box (easy mode 2.9) ==")
    out = js("e5_no_card", """
  page.el('api-backend').value = 'ollama';
  page.run("STATE.tierFit = { recommended: '', fit: {}, vramMb: 0 }; STATE.modelFit = { ok: true, level: 'unknown', model: 'm' };");
  page.ctx.renderModelFit();
  out.text = page.el('model-fit').textContent;
  out.cls = page.el('model-fit').className;
  page.el('api-backend').value = 'google';
  page.ctx.renderModelFit();
  out.googleCls = page.el('model-fit').className;
  page.el('api-backend').value = 'ollama';
  page.run("STATE.tierFit.vramMb = 8192;");
  page.ctx.renderModelFit();
  out.cardCls = page.el('model-fit').className;
  // 2.5: "Start Ollama" with no Ollama installed opens the setup (it used to be a confirm and a toast)
  page.run('STATE.ollama.installed = false; STATE.ollama.running = false;');
  await page.ctx.startOllama();
  out.setupStep = page.run('STATE.aiSetup && STATE.aiSetup.step');
  out.confirms = page.confirms.length;
  page.ctx.closeAiSetup();
""")
    if out is None:
        return
    check(out["setupStep"] == "install" and out["confirms"] == 0,
          "Start Ollama with no Ollama opens the setup at its install step, no confirm", str(out))
    check("could not recognize your video card" in (out["text"] or "") and "bad" in (out["cls"] or ""),
          "AI with no card read: the red line", str(out))
    check("hidden" in (out["googleCls"] or "") and "hidden" in (out["cardCls"] or ""),
          "Google, or a card read with a model that fits: no line", str(out))


def check_e6_home_offers_the_ai() -> None:
    print("== E6. Overview: with Google or the offline translator ready, a quiet offer of the AI (easy mode 3.1) ==")
    out = js("e6_home_ai_offer", HOME + """
  page.run("STATE.current = 'mygame';");
  const offer = (extra) => { page.ctx.renderHome(home(extra)); return page.el('home-ai-offer').innerHTML; };
  out.google = offer({});
  out.opus = offer({ translator: { backend: 'opus_mt', ready: true, model: '' } });
  out.ai = offer({ translator: { backend: 'ollama', ready: true, model: 'm:1' } });
  out.live = offer({ game_running: true, bridge: { mode: 'translating', external: false } });
  out.notReady = offer({ translator: { backend: 'opus_mt', ready: false, problem: 'opus_missing', size_bytes: 1 } });
  out.noGame = (page.ctx.renderHome({ ok: true }), page.el('home-ai-offer').innerHTML);
""")
    if out is None:
        return
    check("Want more natural, private translations?" in (out["google"] or "") and "openAiSetup('home')" in (out["google"] or ""),
          "Google ready: the offer opens the AI setup", str(out))
    check("openAiSetup('home')" in (out["opus"] or ""), "offline translator ready: the offer too", str(out))
    check(out["ai"] == "" and out["live"] == "" and out["notReady"] == "" and out["noGame"] == "",
          "no offer with the AI, while translating, with a translator not ready, or with no game", str(out))


def check_e7_ai_card_waits_for_a_ready_ai() -> None:
    print("== E7. Translator tab: the AI card opens the setup unless the AI is ready (easy mode 3.2) ==")
    out = js("e7_ai_card", AI_SETUP + """
  aiFakes();
  page.run('STATE.settingsLoaded = true;');  // as after loadSettings: a quiet save goes through
  page.api.on('set_settings', () => ({ ok: true }));
  page.api.on('ollama_status', () => ({ ok: true, running: false, installed: true }));
  page.el('api-backend').value = 'google';
  page.el('api-url').value = 'http://127.0.0.1:11434/api/generate';
  page.el('api-model').value = 'el:1';
  await page.ctx.pickBackend('ollama');
  out.offBackend = page.el('api-backend').value;
  out.offSaves = page.calls.filter((c) => c[0] === 'set_settings').length;
  out.offSetup = page.run('STATE.aiSetup && STATE.aiSetup.from');
  page.ctx.closeAiSetup();
  page.api.on('ollama_status', () => ({ ok: true, running: true, installed: true }));
  page.el('api-model').value = 'not-there:1';
  await page.ctx.pickBackend('ollama');
  out.missingBackend = page.el('api-backend').value;
  out.missingSaves = page.calls.filter((c) => c[0] === 'set_settings').length;
  page.ctx.closeAiSetup();
  page.el('api-model').value = '';
  await page.ctx.pickBackend('ollama');
  out.emptyBackend = page.el('api-backend').value;
  page.ctx.closeAiSetup();
  page.el('api-model').value = 'el:1:latest';
  await page.ctx.pickBackend('ollama');
  out.readyBackend = page.el('api-backend').value;
  out.readySaves = page.calls.filter((c) => c[0] === 'set_settings').length;
  out.readySetup = page.run('STATE.aiSetup === null');
  // an OpenAI-compatible server has no Ollama to ask
  page.el('api-backend').value = 'google';
  page.api.on('ollama_status', () => ({ ok: true, running: false, installed: false }));
  page.el('api-url').value = 'http://127.0.0.1:1234/v1';
  page.el('api-model').value = 'whatever';
  await page.ctx.pickBackend('ollama');
  out.v1Backend = page.el('api-backend').value;
  out.v1Setup = page.run('STATE.aiSetup === null');
""")
    if out is None:
        return
    check(out["offBackend"] == "google" and out["offSaves"] == 0 and out["offSetup"] == "ai",
          "Ollama off: the setup opens, the translator stays Google and nothing is saved", str(out))
    check(out["missingBackend"] == "google" and out["missingSaves"] == 0 and out["emptyBackend"] == "google",
          "model not in Ollama, or no model: the translator stays as it was", str(out))
    check(out["readyBackend"] == "ollama" and out["readySaves"] == 1 and out["readySetup"],
          "Ollama running with the model: switches as before, no setup", str(out))
    check(out["v1Backend"] == "ollama" and out["v1Setup"], "an OpenAI-compatible server (/v1) switches as before", str(out))


def check_e8_home_ai_not_ready() -> None:
    print("== E8. Overview: an AI not ready offers the setup and Google for now (easy mode 3.3) ==")
    out = js("e8_home_ai_not_ready", HOME + """
  page.run("STATE.current = 'mygame'; STATE.installedModels = new Set(['other:1']);");
  const item = (translator) => page.ctx.translatorCheck(home({ translator }));
  const fns = (check) => (check.actions || []).map((a) => a.fn);
  out.off = fns(item({ backend: 'ollama', ready: false, problem: 'ollama_off', ollama_installed: true }));
  out.missing = fns(item({ backend: 'ollama', ready: false, problem: 'ollama_off', ollama_installed: false }));
  out.noModel = fns(item({ backend: 'ollama', ready: false, problem: 'no_model' }));
  out.notDownloaded = fns(item({ backend: 'ollama', ready: true, model: 'm:1' }));
  out.html = page.ctx.checkHtml(item({ backend: 'ollama', ready: false, problem: 'no_model' }));
  out.single = page.ctx.checkHtml({ state: 'ok', title: 'x', action: { label: 'Go', fn: 'go()' } });
  page.api.on('set_settings', () => ({ ok: true }));
  page.api.on('get_settings', () => ({ ok: true, backend: 'google' }));
  page.api.on('home_state', () => home());
  page.confirmAnswer = false;
  await page.ctx.useGoogleNow();
  out.declined = page.calls.filter((c) => c[0] === 'set_settings').length;
  page.confirmAnswer = true;
  await page.ctx.useGoogleNow();
  out.saved = page.calls.filter((c) => c[0] === 'set_settings').map((c) => c[1]);
  out.question = page.confirms[0];
""")
    if out is None:
        return
    both = ["openAiSetup('home')", "useGoogleNow()"]
    check(out["off"] == both and out["missing"] == both and out["noModel"] == both and out["notDownloaded"] == both,
          "Ollama off or missing, no model, model not downloaded: Set up and Use Google for now", str(out))
    check((out["html"] or "").count("<button") == 2 and "Use Google for now" in (out["html"] or "")
          and (out["single"] or "").count("<button") == 1, "checkHtml draws a list of actions and still one action", str(out))
    check(out["declined"] == 0 and out["saved"] == [{"backend": "google"}] and "sent to Google" in (out["question"] or ""),
          "Use Google for now asks first, then saves Google", str(out))


def check_e9_setup_keeps_the_saved_model() -> None:
    print("== E9. AI setup from 'not downloaded yet': the model of the settings comes selected, with its download ==")
    out = js("e9_setup_saved_model", AI_SETUP + """
  aiFakes();
  page.api.on('model_tiers', () => tiersAnswer({ current_model: 'mine:7b', backend: 'ollama' }));
  await page.ctx.openAiSetup('home');
  out.ai = page.run('STATE.aiSetup.model');
  out.note = page.el('ai-note').innerHTML;
  page.ctx.closeAiSetup();
  page.api.on('model_tiers', () => tiersAnswer({ current_model: 'mine:7b', backend: 'google' }));
  await page.ctx.openAiSetup('home');
  out.google = page.run('STATE.aiSetup.model');
  page.ctx.closeAiSetup();
  // the first time: Extra light, installed or not, even when the card takes a bigger one
  const missing = TIERS.map((tier) => Object.assign({}, tier, { installed: false }));
  page.api.on('model_tiers', () => tiersAnswer({ recommended: 'full', tiers: missing }));
  page.api.on('list_models', () => ({ ok: true, count: 1, models: [MODELS[2]] }));
  await page.ctx.openAiSetup('home');
  out.fresh = page.run('STATE.aiSetup.model');
  const row = (model) => page.el('ai-tiers').innerHTML.split('<button').find((b) => b.includes(`data-model="${model}"`)) || '';
  out.marks = [row('el:1'), row('fu:1')].map((h) => [h.includes('aria-pressed="true"'), h.includes('recommended for your card')]);
  page.ctx.closeAiSetup();
""")
    if out is None:
        return
    check(out["ai"] == "mine:7b" and "Download mine:7b" in (out["note"] or ""),
          "AI saved with a model not downloaded: it comes selected, with its download", str(out))
    check(out["google"] == "mine:7b", "Google in use: the model chosen before still comes selected", str(out))
    check(out["fresh"] == "el:1" and out["marks"] == [[True, False], [False, True]],
          "the first time: Extra light comes selected; the recommended one is only marked", str(out))


def check_e10_opens_on_the_overview() -> None:
    print("== E10. the window opens on the Overview once there is a game (easy mode 4.1) ==")
    out = js("e10_boot_tab", """
  out.tabs = [page.ctx.bootTab(false, ''), page.ctx.bootTab(true, ''), page.ctx.bootTab(false, 'open-game'), page.ctx.bootTab(true, 'g')];
""")
    if out is None:
        return
    check(out["tabs"] == ["add", "home", "home", "home"], "no game: Add game; a game (or one open): the Overview", str(out))


def check_e11_title_and_small_fixes() -> None:
    print("== E11. the title of the game on screen; Game closed is a hint; disabled buttons say why (4.2-4.5) ==")
    out = js("e11_title", HOME + """
  page.run("STATE.current = 'mygame'; STATE.games = [{ slug: 'mygame', title: 'My Game', exe: 'C:/g/MyGame.exe', source_lang: 'ja', lang: 'en' }, { slug: 'old', title: '', source_lang: 'ja', lang: 'en' }];");
  page.ctx.renderHome(home({ title: 'My Game' }));
  out.name = page.el('home-name').textContent;
  out.checks = page.el('home-checks').innerHTML;
  out.actions = page.el('home-actions').innerHTML;
  page.ctx.renderHome(home({ title: '' }));
  out.oldName = page.el('home-name').textContent;
  page.ctx.renderHome(home({ title: 'My Game', install: { exe_found: true, mod: false } }));
  out.blocked = page.el('home-actions').innerHTML;
  out.blockedChecks = page.el('home-checks').innerHTML;
  page.ctx.renderGameSwitcher();
  out.switcher = page.el('current-game-name').textContent;
  page.ctx.renderMyGames();
  out.myGames = page.el('my-games-list').innerHTML;
  out.titles = [page.ctx.gameTitle('mygame'), page.ctx.gameTitle('old'), page.ctx.gameTitle('gone')];
  const scan = (images, running) => { page.ctx.renderHome(home({ images, game_running: running })); return [page.el('home-scan').disabled, page.el('home-scan').title]; };
  out.scanOff = scan({ enabled: false }, false);
  out.scanClosed = scan({ enabled: true }, false);
  out.scanOn = scan({ enabled: true }, true);
  page.api.on('install_game', () => ({ ok: true, slug: 'mygame' }));
  page.api.on('list_games', () => ({ ok: true, games: [], current: 'mygame' }));
  await page.ctx.installCurrent();
  out.reinstall = (page.calls.find((c) => c[0] === 'install_game') || []).slice(1);
""")
    if out is None:
        return
    check(out["name"] == "My Game" and out["oldName"] == "mygame", "the Overview shows the title, else the slug", str(out))
    check("Game closed" not in (out["checks"] or "") and "Opened the game another way?" in (out["actions"] or ""),
          "Game closed is not a check: its hint sits by the play button", str(out))
    check('title="Fix what is marked above first."' in (out["blocked"] or "") and " disabled" in (out["blocked"] or "")
          and "Opened the game another way?" not in (out["blocked"] or ""),
          "a disabled play button says why in its tooltip", str(out["blocked"]))
    check(out["switcher"] == "My Game" and "My Game" in (out["myGames"] or "")
          and out["titles"] == ["My Game", "old", "gone"], "the sidebar and the game list show the title", str(out))
    check(out["scanOff"] == [True, "Turn on image translation first."] and out["scanClosed"] == [True, "Open the game first."]
          and out["scanOn"][0] is False, "the disabled scan button says why", str(out))
    check(out["reinstall"] == ["C:/g/MyGame.exe", "My Game"], "Reinstall in the Overview sends the title, so it is kept",
          str(out))
    texts = read("js", "tabs", "texts.js")
    check("t('Translate again')" in texts and "t('Translate'))" not in texts,
          "the button of a row in Texts is Translate again", "texts.js")


def check_e12_delete_asks_yes_or_no() -> None:
    print("== E12. deleting a game asks Yes / No in the app's dialog (no name to type) ==")
    out = js("e12_delete_dialog", """
  page.run("STATE.current = 'mygame'; STATE.games = [{ slug: 'mygame', title: 'My Game' }];");
  page.api.on('delete_game_profile', () => ({ ok: true }));
  page.api.on('list_games', () => ({ ok: true, games: [], current: '' }));
  const deletes = () => page.calls.filter((c) => c[0] === 'delete_game_profile').map((c) => c.slice(1));
  let pending = page.ctx.deleteGameProfile('mygame');
  await page.flush();
  out.shown = page.el('ask-dialog').classList.contains('show');
  out.title = page.el('ask-title').textContent;
  out.yes = page.el('ask-yes').textContent;
  out.yesClass = page.el('ask-yes').className;
  out.focusNo = page.document.activeElement === page.el('ask-no');
  out.prompts = page.prompts.length;
  page.ctx.answerAsk(false);
  await pending;
  out.afterNo = deletes();
  out.closed = !page.el('ask-dialog').classList.contains('show');
  pending = page.ctx.deleteGameProfile('mygame');
  await page.flush();
  page.document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
  await pending;
  out.afterEscape = deletes();
  pending = page.ctx.deleteGameProfile('mygame');
  await page.flush();
  page.ctx.answerAsk(true);
  await pending;
  out.afterYes = deletes();
""")
    if out is None:
        return
    check(out["shown"] and out["title"] == "Delete My Game?" and out["yes"] == "Yes, delete"
          and "danger" in (out["yesClass"] or "") and out["focusNo"] and out["prompts"] == 0,
          "the dialog names the game, Yes is the red button, the focus starts on No, nothing to type", str(out))
    check(out["afterNo"] == [] and out["closed"] and out["afterEscape"] == [],
          "No (and the ✕, which answers the same) or Escape deletes nothing", str(out))
    check(out["afterYes"] == [["mygame", "mygame"]], "Yes deletes, sending the slug as the backend's confirmation", str(out))


def check_e13_translator_tab_suggestions_first() -> None:
    print("== E13. Translator tab: one button per recommended model; the other models apart (easy mode 5) ==")
    out = js("e13_suggestions", """
  page.run(`STATE.suggestedTiers = [
    { id: 'extra_light', name: 'Extra light', model: 'el:1', label: 'EL', vram_gb: 2, size_gb: 2.5 },
    { id: 'light', name: 'Light', model: 'li:1', label: 'LI', vram_gb: 3.3, size_gb: 3.4 },
    { id: 'medium', name: 'Medium', model: 'me:1', label: 'ME', vram_gb: 6, size_gb: 5 },
  ]; STATE.settingsLoaded = true;`);
  page.api.on('set_settings', () => ({ ok: true }));
  page.api.on('ollama_status', () => ({ ok: true, running: true }));
  page.api.on('model_fit', () => ({ ok: true, level: 'fits' }));
  page.api.on('list_models', () => ({ ok: true, count: 3, models: [{ name: 'el:1', size_gb: 2.3 }, { name: 'li:1:latest', size_gb: 3 }, { name: 'qwen3:8b', size_gb: 5 }] }));
  page.el('api-backend').value = 'ollama';
  page.el('api-model').value = 'el:1';
  await page.ctx.refreshModels(true);
  const rows = () => page.el('suggested').innerHTML.split('class="suggest-row"').slice(1);
  out.rows = rows();
  out.installed = page.el('installed').innerHTML;
  out.count = page.el('installed-count').textContent;
  out.wrapHidden = page.el('installed-wrap').classList.contains('hidden');
  out.wrapOpen = page.el('installed-wrap').open;
  page.ctx.pickModel('li:1:latest');
  out.picked = page.el('api-model').value;
  out.confirms = page.confirms.length;
  out.rowsAfter = rows();
  page.el('api-model').value = 'qwen3:8b';
  await page.ctx.refreshModels(true);
  out.openForOther = page.el('installed-wrap').open;
  page.api.on('list_models', () => ({ ok: true, count: 1, models: [{ name: 'el:1', size_gb: 2.3 }] }));
  await page.ctx.refreshModels(true);
  out.onlyTiersHidden = page.el('installed-wrap').classList.contains('hidden');
  page.api.on('ollama_pull', () => ({ ok: true }));
  page.api.on('ollama_pull_state', () => ({ ok: true, running: true, completed: 1, total: 10 }));
  await page.ctx.downloadModel('me:1');
  out.duringPull = rows()[2];
""")
    if out is None:
        return
    rows = out["rows"] or []
    check(len(rows) == 3 and "in use" in rows[0] and 'data-use="li:1"' in rows[1]
          and 'data-download="me:1"' in rows[2] and "Download and use (5 GB)" in rows[2],
          "in use / Use / Download and use, one main button per row", str(rows))
    check("data-model" not in "".join(rows), "the model name of a row is not a second button", str(rows))
    check("qwen3:8b" in (out["installed"] or "") and "el:1" not in (out["installed"] or "")
          and "li:1" not in (out["installed"] or "") and out["count"] == "Other models in your Ollama (1)",
          "the other list has only the models that are not a tier", str(out))
    check(out["wrapHidden"] is False and out["wrapOpen"] is False and out["openForOther"] is True,
          "the other list is closed with a tier in use and opens for another model", str(out))
    check(out["picked"] == "li:1:latest" and out["confirms"] == 0 and "in use" in (out["rowsAfter"] or ["", ""])[1],
          "Use sets the model with no question, and its row says in use", str(out))
    check(out["onlyTiersHidden"] is True, "only tier models installed: no 'other models' list", str(out))
    check(" disabled" in (out["duringPull"] or ""), "a download in progress disables the other downloads", str(out))


def check_e14_something_wrong() -> None:
    print("== E14. Something wrong?: help by symptom, with the switches and buttons that exist (easy mode 6) ==")
    out = js("e14_help", HOME + """
  page.run("STATE.current = 'mygame'; STATE.games = [{ slug: 'mygame', title: 'My Game' }];");
  let state = home({ translate_combos: true, font_fallback: false, images: { enabled: true, textures: 0 },
                     stats: { total: 10, translated: 5, pending: 3, failed: 2 } });
  page.api.on('home_state', () => state);
  page.api.on('set_translate_combos', (slug, on) => ({ ok: true, translate_combos: on }));
  page.api.on('set_font_fallback', (slug, on) => ({ ok: true, font_fallback: on }));
  page.api.on('toggle', (what, s) => ({ ok: true, active: s === 'on' }));
  page.api.on('retry_failed', () => ({ ok: true, count: 2 }));
  page.api.on('translate_pending', () => ({ ok: true }));
  page.api.on('entries', () => ({ ok: true, total: 0, rows: [], more: false, cursor: null }));
  page.api.on('model_fit', () => ({ ok: true, level: 'no', model: 'big:1', need_gb: 12, total_gb: 8 }));
  const calls = (name) => page.calls.filter((c) => c[0] === name).map((c) => c.slice(1));
  const body = () => page.el('help-body').innerHTML;
  await page.ctx.openHelp();
  out.shown = page.el('help-dialog').classList.contains('show');
  out.list = body();
  out.backHidden = page.el('help-back').classList.contains('hidden');
  state = home({ translate_combos: true, font_fallback: false, images: { enabled: true, textures: 4 },
                 stats: { total: 10, translated: 5, pending: 3, failed: 2 } });
  await page.ctx.refreshHelpState();
  out.listImages = body();

  await page.ctx.helpPick('letters');
  out.letters = [body().includes('id="help-fontfix"'), page.el('help-fontfix').checked];
  await page.ctx.setFontFallback(true);
  out.fontCalls = calls('set_font_fallback');
  out.fontBoxes = [page.el('help-fontfix').checked, page.el('fix-fontfix').checked];

  await page.ctx.helpPick('menu');
  out.menu = page.el('help-combos').checked;
  await page.ctx.setTranslateCombos(false);
  out.comboCalls = calls('set_translate_combos');
  out.comboBoxes = [page.el('help-combos').checked, page.el('fix-combos').checked];

  await page.ctx.helpPick('clicks');
  out.clicks = body();
  await page.ctx.helpPick('crash');
  out.crash = body();
  await page.ctx.helpToggle('mod', 'off');
  state = home({ install: { exe_found: true, mod: true, ue4ss: true, mod_enabled: false, mod_status: 'current' } });
  await page.ctx.helpToggle('ue4ss', 'off');
  await page.ctx.helpAllOn();
  out.toggles = calls('toggle');

  state = home({ stats: { total: 10, translated: 5, pending: 3, failed: 2 } });
  await page.ctx.refreshHelpState();
  await page.ctx.helpPick('untranslated');
  out.untranslated = body();
  await page.ctx.helpRetryFailed();
  out.retry = calls('retry_failed');
  await page.ctx.helpTranslateQueue();
  out.queue = calls('translate_pending');
  out.closedByQueue = !page.el('help-dialog').classList.contains('show');

  state = home({ translator: { backend: 'ollama', ready: true, model: 'big:1' } });
  await page.ctx.openHelp('slow');
  out.slow = body();
  out.fitCalls = calls('model_fit');
  state = home({ translator: { backend: 'google', ready: true, model: '' } });
  await page.ctx.openHelp('slow');
  out.slowGoogle = body();
  page.ctx.helpOpenLogs();
  out.logsTab = page.run('STATE.tab') === 'diag';
  out.logsClosed = !page.el('help-dialog').classList.contains('show');

  state = home({ install: { exe_found: true, mod: false, ue4ss: true, mod_enabled: false, mod_status: 'missing' } });
  await page.ctx.openHelp('nothing');
  out.nothingBad = body();
  state = home();
  await page.ctx.openHelp('nothing');
  out.nothingOk = body();
  page.ctx.helpBack();
  out.backToList = body().includes('data-topic="nothing"');
  page.document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
  out.escClosed = !page.el('help-dialog').classList.contains('show') && page.run('STATE.help') === null;
""")
    if out is None:
        return
    check(out["shown"] and out["backHidden"] and 'data-topic="nothing"' in (out["list"] or "")
          and 'data-topic="crash"' in out["list"], "the dialog opens on the list of symptoms", str(out.get("list"))[:300])
    check('data-topic="images"' not in (out["list"] or "") and 'data-topic="images"' in (out["listImages"] or ""),
          "the broken screen item shows only when the game has translated images", "")
    check(out["letters"] == [True, False] and out["fontCalls"] == [["mygame", True]] and out["fontBoxes"] == [True, True],
          "missing letters: the engine font switch, which saves and moves the Tools switch too", str(out))
    check(out["menu"] is True and out["comboCalls"] == [["mygame", False]] and out["comboBoxes"] == [False, False],
          "a broken menu: the drop-down switch shows the profile and turns off", str(out))
    check('data-topic="clicks"' in (out["list"] or "") and "Alt+Tab" in (out["clicks"] or "")
          and "helpToggle('mod', 'off')" in out["clicks"], "dead buttons: leave the game and come back, then the translation off",
          str(out.get("clicks")))
    check("Close the game before you change these." in (out["crash"] or "")
          and out["toggles"] == [["mod", "off", "mygame"], ["ue4ss", "off", "mygame"], ["ue4ss", "on", "mygame"], ["mod", "on", "mygame"]],
          "crashes: translation off, then the mod loader, then everything back on", str(out["toggles"]))
    check("2 texts failed" in (out["untranslated"] or "") and "Translate the queue now" in out["untranslated"]
          and out["retry"] == [["mygame"]] and out["queue"] == [["mygame", 0]] and out["closedByQueue"],
          "texts in the original language: try the failed again, translate the queue", str(out))
    check("needs about 12 GB" in (out["slow"] or "") and "Pick a lighter model" in out["slow"]
          and "Use Google for now" in out["slow"] and out["fitCalls"] == [["big:1"]],
          "slow with the AI: the card warning of the model, a lighter model or Google", str(out.get("slow")))
    check("Open the logs" in (out["slowGoogle"] or "") and "Pick a lighter model" not in out["slowGoogle"]
          and out["logsTab"] and out["logsClosed"], "slow with another translator: the logs (Tools tab)", str(out))
    check("The translation is not installed in this game" in (out["nothingBad"] or "") and "installCurrent()" in out["nothingBad"]
          and "Text drawn inside pictures" in (out["nothingOk"] or "") and "Open the logs" in out["nothingOk"],
          "nothing translated: the Overview item and its button, or the hint and the logs", str(out))
    check(out["backToList"] and out["escClosed"], "Back shows the list; Escape closes", str(out))

    tools = js("e14_tools_switches", HOME + """
  page.run("STATE.current = 'mygame';");
  page.api.on('home_state', () => home({ translate_combos: false, font_fallback: true }));
  await page.ctx.refreshSwitches();
  out.boxes = [page.el('fix-combos').checked, page.el('fix-fontfix').checked];
""")
    if tools is not None:
        check(tools["boxes"] == [False, True], "the Tools tab switches come from home_state", str(tools))
    images = js("e14_images", HOME + """
  page.run("STATE.current = 'mygame';");
  page.api.on('home_state', () => home({ images: { enabled: true, textures: 4 } }));
  page.api.on('images_state', () => ({ ok: true, enabled: true, mod_installed: true, textures: 4, requests: 0,
                                        scan_key: 'F8', scan_keys: ['F8'], log: [] }));
  page.api.on('images_clear', () => ({ ok: true, removed: 4 }));
  page.confirmAnswer = true;
  await page.ctx.openHelp('images');
  out.body = page.el('help-body').innerHTML;
  await page.ctx.helpClearImages();
  out.clears = page.calls.filter((c) => c[0] === 'images_clear').map((c) => c.slice(1));
  out.asked = page.confirms.length;
""")
    if images is not None:
        check("Delete translated images" in (images["body"] or "") and images["clears"] == [["mygame"]]
              and images["asked"] == 1, "a broken screen: delete the translated images, asked first", str(images))
    html = read("index.html")
    check('id="images-combos"' not in html and 'id="images-fontfix"' not in html
          and html.index('id="fix-combos"') > html.index('id="tab-diag"'),
          "the two switches left the Images tab for Tools", "index.html")


# The settings and a game, for the Simple / Advanced cases (easy mode 7).
MODE = """
let backend = 'ollama';
const settings = (extra = {}) => Object.assign({ ok: true, backend, url: 'http://127.0.0.1:11434/api/generate', model: '',
  batch: 4, num_ctx: 4096, num_predict: 1024, temperature: 0.2, keep_alive: '2m', split_lines: 'auto', glossary: {},
  ranges: {}, suggested_tiers: [], style: '', style_game: 'mygame', ui_lang: 'en', ui_mode: 'simple', ui_mode_saved: true }, extra);
page.api.on('set_settings', (data) => { if (data.backend) backend = data.backend; return { ok: true, unload_state: 'unchanged', warning: '' }; });
page.api.on('get_settings', () => settings());
page.run("STATE.current = 'mygame'; STATE.games = [{ slug: 'mygame', title: 'My Game', exe: 'C:/g/MyGame.exe', source_lang: 'ja', lang: 'en' }]; STATE.nativeNames = { ja: '日本語', en: 'English' };");
['mode-notice', 'translator-pick'].forEach((id) => page.el(id).classList.add('hidden'));
const modeSaves = () => page.calls.filter((c) => c[0] === 'set_settings' && 'ui_mode' in c[1]).map((c) => c[1].ui_mode);
const backendSaves = () => page.calls.filter((c) => c[0] === 'set_settings' && 'backend' in c[1]).map((c) => c[1].backend);
const callsOf = (name) => page.calls.filter((c) => c[0] === name).map((c) => c.slice(1));
"""


def check_e15_simple_and_advanced() -> None:
    print("== E15. Simple / Advanced: the mode comes from the settings, is saved, and hides (easy mode 7) ==")
    out = js("e15_mode", HOME + MODE + """
  page.api.on('get_settings', () => settings({ ui_mode: 'advanced' }));
  await page.ctx.loadSettings();
  out.loaded = [page.document.body.dataset.mode, page.el('mode-advanced').getAttribute('aria-pressed'),
    page.el('mode-simple').getAttribute('aria-pressed'), page.el('mode-advanced').classList.contains('active')];
  page.api.on('get_settings', () => settings({ ui_mode: 'simple' }));
  await page.ctx.loadSettings();  // a later read (after any save) does not undo what the window shows
  out.reloaded = page.run('STATE.uiMode');

  // Simple with a tab it hides open: back to the Overview; the choice is saved at once
  page.api.on('home_state', () => home());
  page.run("STATE.tab = 'entries';");
  page.calls.length = 0;
  out.savedSimple = await page.ctx.setUiMode('simple');
  out.toSimple = [page.document.body.dataset.mode, page.run('STATE.tab'), modeSaves()];
  page.run("STATE.tab = 'home';");
  page.calls.length = 0;
  await page.ctx.setUiMode('advanced');
  out.toAdvanced = [page.document.body.dataset.mode, page.run('STATE.tab'), modeSaves()];

  // goAdvanced: from Simple it turns Advanced on (saved, said) and opens the tab; in Advanced only the tab
  await page.ctx.setUiMode('simple');
  page.calls.length = 0; page.toasts.length = 0;
  await page.ctx.goAdvanced('diag');
  out.goAdvanced = [page.run('STATE.uiMode'), page.run('STATE.tab'), modeSaves(),
    page.toasts.some((t) => t.message === 'Advanced mode is on: every option is visible now.')];
  page.calls.length = 0; page.toasts.length = 0;
  await page.ctx.goAdvanced('images');
  out.goAgain = [page.run('STATE.tab'), modeSaves(), page.toasts.some((t) => t.message.startsWith('Advanced mode is on'))];
  // a save that fails says so (the screen stays in the mode that was picked)
  page.api.on('set_settings', () => ({ ok: false, error: 'disk full' }));
  page.toasts.length = 0;
  out.failed = [await page.ctx.setUiMode('simple'), page.run('STATE.uiMode'), page.toasts.map((t) => t.message)];
""")
    if out is not None:
        check(out["loaded"] == ["advanced", "true", "false", True], "the mode comes from get_settings and the switch shows it",
              str(out["loaded"]))
        check(out["reloaded"] == "advanced", "a later get_settings does not undo the mode on screen", str(out))
        check(out["savedSimple"] is True and out["toSimple"] == ["simple", "home", ["simple"]],
              "switching to Simple saves it and leaves a hidden tab for the Overview", str(out["toSimple"]))
        check(out["toAdvanced"] == ["advanced", "home", ["advanced"]], "switching to Advanced saves it", str(out["toAdvanced"]))
        check(out["goAdvanced"] == ["advanced", "diag", ["advanced"], True],
              "goAdvanced from Simple: Advanced on, saved, said, and the tab opens", str(out["goAdvanced"]))
        check(out["goAgain"] == ["images", [], False], "goAdvanced in Advanced only opens the tab (no save, no toast)",
              str(out["goAgain"]))
        check(out["failed"][0] is False and out["failed"][1] == "simple" and "disk full" in out["failed"][2],
              "a mode that could not be saved says why", str(out["failed"]))

    out = js("e15_notice", MODE + """
  // a config from before the modes, with a game: the notice once, and the mode is saved
  page.run("STATE.uiMode = 'simple'; STATE.uiModeSaved = false;");
  await page.ctx.announceSimpleMode();
  out.shown = !page.el('mode-notice').classList.contains('hidden');
  out.saves = modeSaves();
  await page.ctx.announceSimpleMode();
  out.savesAgain = modeSaves();
  page.ctx.hideModeNotice();
  out.hidden = page.el('mode-notice').classList.contains('hidden');
  // no game: saved all the same (so adding one later says nothing), no notice
  page.calls.length = 0;
  page.run("STATE.games = []; STATE.uiModeSaved = false;");
  await page.ctx.announceSimpleMode();
  out.noGame = [page.el('mode-notice').classList.contains('hidden'), modeSaves()];
  // a config that has the key (or a new one): nothing at all
  page.calls.length = 0;
  page.run("STATE.games = [{ slug: 'g' }]; STATE.uiModeSaved = true;");
  await page.ctx.announceSimpleMode();
  out.saved = [page.el('mode-notice').classList.contains('hidden'), modeSaves()];
  // the switch hides the notice (it pointed at it)
  page.el('mode-notice').classList.remove('hidden');
  await page.ctx.setUiMode('advanced');
  out.switchHides = page.el('mode-notice').classList.contains('hidden');
  // loadSettings keeps what get_settings said about the key
  page.run("STATE.uiMode = null;");
  page.api.on('get_settings', () => settings({ ui_mode_saved: false }));
  await page.ctx.loadSettings();
  out.loadedSaved = page.run('STATE.uiModeSaved');
""")
    if out is not None:
        check(out["shown"] and out["saves"] == ["simple"] and out["savesAgain"] == ["simple"] and out["hidden"],
              "a config from before the modes with a game: the notice once, Simple saved once, Got it hides it", str(out))
        check(out["noGame"] == [True, ["simple"]], "without a game: no notice, but Simple is saved", str(out["noGame"]))
        check(out["saved"] == [True, []], "a config that has the key: no notice and no save", str(out["saved"]))
        check(out["switchHides"] and out["loadedSaved"] is False, "the switch hides the notice; loadSettings reads ui_mode_saved",
              str(out))
    boot = read("js", "boot.js")
    check(re.search(r"step\('the settings', loadSettings\);\s*(//[^\n]*\n\s*)*announceSimpleMode\(\)", boot) is not None,
          "the window announces Simple once, after the game list and the settings", "boot.js")

    index = read("index.html")
    sidebar = index[index.index('<aside class="sidebar">'):index.index("</aside>")]
    navs = re.findall(r'<(?:button|div) class="(nav[^"]*)"(?:[^>]*?data-tab="(\w+)")?[^>]*>', sidebar)
    hidden = sorted(tab for cls, tab in navs if " adv" in cls and tab)
    shown = sorted(tab for cls, tab in navs if " adv" not in cls and tab)
    check(hidden == ["ai", "diag", "entries", "images"] and shown == ["add", "home"],
          "Simple keeps Add game and Overview; Texts, Images, Translator and Tools are Advanced", str((hidden, shown)))
    check(sidebar.count('class="nav-sec adv"') == 2 and 'class="nav simple-only" id="nav-help" onclick="openHelp()"' in sidebar,
          "the section titles are Advanced; Something wrong? is in the sidebar of Simple only", "index.html")
    check(index.index('class="side-mode"') < index.index('class="side-lang"') and 'onclick="setUiMode(\'simple\')"' in index
          and 'onclick="setUiMode(\'advanced\')"' in index
          and 'title="Simple shows only what you need to play. Advanced shows every option."' in index,
          "the Simple | Advanced switch is above the language button, with its tooltip", "index.html")
    home_tab = index[index.index('<section id="tab-home"'):index.index('<section id="tab-add"')]
    check('class="btn adv" onclick="showTab(\'entries\')" data-i18n="Review texts"' in home_tab
          and '<section class="card home-card adv">' in home_tab and 'class="card home-details adv" id="home-details"' in home_tab,
          "Overview: Review texts, the Images card and the details are Advanced", "index.html")
    check('<button class="btn adv" onclick="startBridge(true)"' in read("js", "tabs", "home.js"),
          "Overview: Only collect texts is Advanced", "home.js")
    add_tab = index[index.index('<section id="tab-add"'):index.index('<section id="tab-ai"')]
    check('<div class="add-field adv">\n            <label class="add-label" for="profile-name"' in add_tab.replace("\r\n", "\n")
          and '<details class="add-tech adv">\n            <summary data-i18n="Technical details">' in add_tab.replace("\r\n", "\n"),
          "Add game: Name in UETranslator and Technical details are Advanced", "index.html")
    css = read("style.css")
    check('body[data-mode="simple"] .adv { display: none !important; }' in css
          and 'body:not([data-mode="simple"]) .simple-only { display: none !important; }' in css
          and '<body data-mode="simple">' in index, "the CSS hides by the mode, and the page starts in Simple", "style.css")


def check_e16_translator_choice() -> None:
    print("== E16. the choice of translator: the Translator tab in Advanced, three big buttons in Simple (7.5) ==")
    out = js("e16_choice", HOME + MODE + """
  page.api.on('home_state', () => home());
  page.api.on('opus_download_model', () => ({ ok: true, already: false }));
  page.api.on('opus_model_status', () => ({ ok: true, installed: false, status: 'downloading' }));
  page.run("STATE.uiMode = 'advanced'; STATE.tab = 'home';");
  page.ctx.openTranslatorChoice();
  out.advanced = [page.run('STATE.tab'), page.el('translator-pick').classList.contains('show')];

  page.run("STATE.uiMode = 'simple'; STATE.tab = 'home'; STATE.offlinePairs = [{ source: 'ja', target: 'en', installed: false, size_bytes: 314572800 }];");
  page.el('api-backend').value = 'ollama';
  page.ctx.openTranslatorChoice();
  out.simple = [page.run('STATE.tab'), page.el('translator-pick').classList.contains('show')];
  out.body = page.el('tp-body').innerHTML;
  out.sub = page.el('tp-sub').textContent;
  page.run("window.UETL_I18N.set('pt-BR');");  // the open dialog is drawn again in the new language
  out.bodyPt = page.el('tp-body').innerHTML;
  page.run("window.UETL_I18N.set('en');");
  page.run("STATE.offlinePairs = [{ source: 'ja', target: 'ko', installed: true, size_bytes: 1 }];");
  page.ctx.renderTranslatorPick();
  out.noPair = page.el('tp-body').innerHTML;

  // Google: saved, the settings read again (the hidden form saves itself), closed
  page.calls.length = 0;
  await page.ctx.pickTranslator('google');
  out.google = [backendSaves(), page.el('api-backend').value, page.el('translator-pick').classList.contains('show'),
    page.run('STATE.translatorPick'), callsOf('get_settings').length > 0];

  // the offline translator of the current game, not downloaded: saved and downloaded right there
  page.run("STATE.offlinePairs = [{ source: 'ja', target: 'en', installed: false, size_bytes: 314572800 }];");
  page.ctx.openTranslatorChoice();
  page.calls.length = 0;
  await page.ctx.pickTranslator('opus_mt');
  out.offline = [backendSaves(), callsOf('opus_download_model')];
  // the one in use again: nothing saved
  page.ctx.openTranslatorChoice();
  page.calls.length = 0;
  await page.ctx.pickTranslator('opus_mt');
  out.same = [backendSaves(), page.el('translator-pick').classList.contains('show')];

  // the AI: closes and opens its setup, which is the one that saves
  page.run("window.__aiFrom = []; openAiSetup = (from) => { window.__aiFrom.push(from); };");
  page.ctx.openTranslatorChoice();
  page.calls.length = 0;
  await page.ctx.pickTranslator('ollama');
  out.ai = [backendSaves(), page.run('window.__aiFrom.slice()'), page.el('translator-pick').classList.contains('show')];

  // Add game, step 2: the pair of the game being added (not in uetl yet); only the backend is saved
  backend = 'google';
  await page.ctx.loadSettings();
  page.run("STATE.tab = 'add'; STATE.addStep = 'review'; STATE.add = { suggested_name: 'newgame' }; STATE.addSource = 'ja'; STATE.addTarget = 'en'; STATE.addSavedTarget = ''; STATE.current = null; STATE.games = [];");
  page.ctx.openTranslatorChoice();
  out.addBody = page.el('tp-body').innerHTML;
  page.calls.length = 0;
  await page.ctx.pickTranslator('opus_mt');
  out.add = [backendSaves(), callsOf('opus_download_model'), page.el('add-translator').textContent];
  page.ctx.openTranslatorChoice();
  await page.ctx.pickTranslator('ollama');
  out.addAi = page.run('window.__aiFrom');
  // the last button of the AI setup, opened from step 2: the Translator line there names the AI
  page.run("STATE.aiSetup = { step: 'test', model: 'el:1', test: { ok: true }, busy: false, from: 'add' };");
  page.api.on('list_models', () => ({ ok: true, count: 1, models: [{ name: 'el:1', size_gb: 2 }] }));
  page.api.on('get_settings', () => settings({ model: backend === 'ollama' ? 'el:1' : '' }));
  await page.ctx.aiSetupUse();
  out.addAfterAi = [backendSaves(), page.el('add-translator').textContent];

  // the Overview: Change and Change translator open the choice
  page.run("STATE.current = 'mygame'; STATE.games = [{ slug: 'mygame', source_lang: 'ja', lang: 'en' }];");
  out.change = [page.ctx.translatorCheck(home()).action.fn,
    page.ctx.translatorCheck(home({ translator: { backend: 'opus_mt', ready: false, problem: 'opus_unsupported' } })).action.fn];
""")
    if out is None:
        return
    check(out["advanced"] == ["ai", False], "Advanced: the Translator tab, no dialog", str(out["advanced"]))
    check(out["simple"] == ["home", True], "Simple: the dialog, on the same tab", str(out["simple"]))
    body = out["body"] or ""
    check(all(f'data-backend="{b}"' in body for b in ("google", "opus_mt", "ollama"))
          and "Works right away. The game text is sent to Google." in body
          and "Best quality and private. Needs a good video card." in body
          and "Private; it runs on this PC." in body and "300 MB" in body,
          "three options, each saying what it means; the offline one with the size of its download", body[:400])
    check('class="tp-option selected"\n      data-backend="ollama"' in body.replace("\r\n", "\n") and "in use" in body,
          "the translator in use is marked", body[:400])
    check(out["sub"] == "日本語 → English", "the dialog names the pair", str(out["sub"]))
    check("Funciona na hora. O texto do jogo é enviado ao Google." in (out["bodyPt"] or ""),
          "the open dialog follows a change of the window language", str(out["bodyPt"])[:300])
    check('data-backend="opus_mt"' not in (out["noPair"] or "") and 'data-backend="google"' in (out["noPair"] or ""),
          "no offline model for the pair: no offline option", str(out["noPair"])[:300])
    check(out["google"] == [["google"], "google", False, None, True],
          "Google: saved, the settings read again, the dialog closed", str(out["google"]))
    check(out["offline"] == [["opus_mt"], [["mygame"]]], "offline for the current game: saved and downloaded there",
          str(out["offline"]))
    check(out["same"] == [[], False], "picking the translator in use saves nothing and closes", str(out["same"]))
    check(out["ai"] == [[], ["home"], False], "the AI: no save here, its setup opens (it saves at its last button)",
          str(out["ai"]))
    check('data-backend="opus_mt"' in (out["addBody"] or ""), "Add game: the pair of the game being added has the offline option",
          str(out["addBody"])[:300])
    check(out["add"][0] == ["opus_mt"] and out["add"][1] == [] and "Offline translator" in (out["add"][2] or ""),
          "Add game: only the backend is saved (the model downloads after the install); the translator line follows",
          str(out["add"]))
    check(out["addAi"] == ["home", "add"], "Add game: the AI setup opens from Add game", str(out["addAi"]))
    check((out["addAfterAi"] or [[]])[0][-1:] == ["ollama"] and "AI on your PC (el:1)" in (out["addAfterAi"][1] or ""),
          "Add game: after the AI setup saves, the Translator line of step 2 names the AI", str(out["addAfterAi"]))
    check(out["change"] == ["openTranslatorChoice()", "openTranslatorChoice()"],
          "the Overview's Change and Change translator open the choice", str(out["change"]))


def check_e17_install_and_play() -> None:
    print("== E17. Simple: Install and play opens the game after a good install (7.6) ==")
    out = js("e17_install_play", HOME + MODE + """
  const start = (mode) => {
    page.run(`STATE.uiMode = '${mode}'; STATE.detectedPath = 'C:/g/Game.exe'; STATE.add = { suggested_name: 'game' };
      STATE.tab = 'add'; STATE.addStep = 'review'; STATE.addSource = 'ja'; STATE.addTarget = 'en'; STATE.current = 'game';`);
    page.el('profile-name').value = 'Game';
    page.calls.length = 0;
  };
  page.api.on('list_games', () => ({ ok: true, games: [{ slug: 'game', title: 'Game', source_lang: 'ja', lang: 'en' }], current: 'game' }));
  page.api.on('launch_game', () => ({ ok: true }));
  page.api.on('install_game', () => ({ ok: true, slug: 'game', title: 'Game', log: 'done' }));
  let state = home({ slug: 'game' });
  page.api.on('home_state', () => state);

  start('simple');
  await page.ctx.doInstall();
  out.play = [callsOf('launch_game'), page.run('STATE.tab'), page.run('STATE.addStep'), page.run('STATE.add')];

  // the Overview still marks something (the AI not set up yet): no game opened, the Overview says what
  state = home({ slug: 'game', translator: { backend: 'ollama', ready: false, problem: 'ollama_off', ollama_installed: true } });
  start('simple');
  page.toasts.length = 0;
  await page.ctx.doInstall();
  out.notReady = [callsOf('launch_game'), page.run('STATE.tab'), page.toasts.map((t) => t.message)];

  // a failed install: no game opened, the same error screen as in Advanced
  state = home({ slug: 'game' });
  page.api.on('install_game', () => ({ ok: false, error: 'no network', log: 'download failed' }));
  start('simple');
  await page.ctx.doInstall();
  out.failSimple = [callsOf('launch_game'), page.el('add-result-title').textContent, page.run('STATE.addStep')];
  start('advanced');
  await page.ctx.doInstall();
  out.failAdvanced = [page.el('add-result-title').textContent, page.run('STATE.addStep')];

  // Advanced: the result screen, as before; no game opened
  page.api.on('install_game', () => ({ ok: true, slug: 'game', title: 'Game', log: 'done' }));
  start('advanced');
  await page.ctx.doInstall();
  out.advanced = [callsOf('launch_game'), page.el('add-result-title').textContent, page.run('STATE.tab')];

  // the mode the button was clicked in decides, not the mode when the install ends
  let release;
  page.api.on('install_game', () => new Promise((resolve) => { release = () => resolve({ ok: true, slug: 'game', title: 'Game', log: '' }); }));
  start('simple');
  const pending = page.ctx.doInstall();
  await page.flush();
  page.run("STATE.uiMode = 'advanced';");
  release();
  await pending;
  out.clickedMode = callsOf('launch_game').length;
""")
    if out is None:
        return
    check(out["play"] == [[["game"]], "home", "pick", None],
          "Simple, a good install: launch_game once, on the Overview, Add game starts over", str(out["play"]))
    check(out["notReady"][0] == [] and out["notReady"][1] == "home" and "Translation installed in the game." in out["notReady"][2],
          "Simple, a translator that is not ready: no game opened, the Overview shows what is missing", str(out["notReady"]))
    check(out["failSimple"] == [[], "The installation did not finish", "install"]
          and out["failAdvanced"] == ["The installation did not finish", "install"],
          "a failed install opens nothing and shows the same error screen in both modes", str(out))
    check(out["advanced"] == [[], "Game is ready", "add"], "Advanced: the result screen, no game opened", str(out["advanced"]))
    check(out["clickedMode"] == 1, "the mode of the click decides (a switch during the install does not)", str(out))
    index = read("index.html")
    check('<span class="adv" data-i18n="Install the translation">Install the translation</span><span class="simple-only" data-i18n="Install and play">Install and play</span>' in index,
          "the install button says Install and play in Simple (a span per mode, so a new language keeps it)", "index.html")


# ------------------------------------------------------------------------------------------ E18
def check_e18_logs_in_the_window_language() -> None:
    print("== E18. the log boxes in the window's language (Fase 8) ==")
    out = js("e18", HOME + """
  const entries = [
    { time: '10:00:01', code: 'log_bridge_stopped', params: {}, text: 'bridge stopped', tag: '' },
    { time: '', code: 'log_bridge_translated', params: { count: 12, seconds: '3.4' }, text: '[bridge] +12 translated in 3.4s', tag: '' },
    { time: '10:00:02', code: 'log_code_of_a_newer_uetl', params: {}, text: 'English of a newer uetl', tag: '' },
    { time: '10:00:03', code: '', params: {}, text: 'Traceback (most recent call last):', tag: '' },
  ];
  page.run("window.UETL_I18N.set('pt-BR');");
  page.run("STATE.current = 'mygame';");
  page.api.on('status', () => ({ ok: true, log: ['10:00:01 bridge stopped'], log_entries: entries, vram: {}, stats: {}, progress: {} }));
  await page.ctx.refreshStatus();
  out.overviewPt = page.el('log').textContent.split('\\n');
  page.run("window.UETL_I18N.set('en');");  // no new read: drawn again from the last answer
  out.overviewEn = page.el('log').textContent.split('\\n');
  out.statusReads = page.calls.filter((c) => c[0] === 'status').length;
  page.api.on('status', () => ({ ok: true, log: ['10:00:00 a line of an older uetl'], vram: {}, stats: {}, progress: {} }));
  await page.ctx.refreshStatus();
  out.older = page.el('log').textContent;

  // the installer output of Add game
  page.run("window.UETL_I18N.set('pt-BR');");
  page.run("STATE.detectedPath = 'C:/g/Game.exe'; STATE.add = { suggested_name: 'game' }; STATE.tab = 'add'; STATE.addTarget = 'en'; STATE.uiMode = 'advanced';");
  page.el('profile-name').value = 'game';
  page.api.on('install_game', () => ({ ok: false, error: 'no network', log: 'bridge stopped',
                                       log_entries: [{ time: '', code: 'log_bridge_stopped', params: {}, text: 'bridge stopped', tag: '' }] }));
  await page.ctx.doInstall();
  out.installPt = [page.el('install-log').textContent, page.el('add-log-wrap').classList.contains('hidden')];
  page.run("window.UETL_I18N.set('en');");
  out.installEn = page.el('install-log').textContent;

  // the overview's output of a failed reinstall
  page.run("window.UETL_I18N.set('pt-BR');");
  page.run("STATE.games = [{ slug: 'mygame', exe: 'C:/g/MyGame.exe' }];");
  page.api.on('list_games', () => ({ ok: true, games: [{ slug: 'mygame', exe: 'C:/g/MyGame.exe' }], current: 'mygame' }));
  page.api.on('home_state', () => home());
  await page.ctx.installCurrent();
  page.run('STATE').home = home();  // what refreshHome keeps
  page.ctx.renderHome(page.run('STATE.home'));
  out.homePt = page.el('home-install-log-text').textContent;
  page.run("window.UETL_I18N.set('en');");
  out.homeEn = page.el('home-install-log-text').textContent;

  // the Images tab
  page.run("window.UETL_I18N.set('pt-BR');");
  page.api.on('images_state', () => ({ ok: true, enabled: true, mod_installed: true, textures: 0, requests: 0,
                                        scan_key: 'F8', scan_keys: ['F8'], log: ['bridge stopped'],
                                        log_entries: [{ time: '', code: 'log_bridge_stopped', params: {}, text: 'bridge stopped', tag: '' }] }));
  await page.ctx.refreshImagesState();
  out.imagesPt = page.el('images-log').textContent;
  page.run("window.UETL_I18N.set('en');");
  out.imagesEn = page.el('images-log').textContent;
""")
    if out is None:
        return
    check(out["overviewPt"] == ["10:00:01 ponte parada", "[bridge] +12 traduzidos em 3.4 s",
                                "10:00:02 English of a newer uetl", "10:00:03 Traceback (most recent call last):"],
          "Overview log in pt-BR: coded lines translated with their time and params; an unknown code and plain text in English",
          str(out["overviewPt"]))
    check(out["overviewEn"][:2] == ["10:00:01 bridge stopped", "[bridge] +12 translated in 3.4s"] and out["statusReads"] == 1,
          "switching to English redraws the Overview log from the last answer, without a new read", str(out))
    check(out["older"] == "10:00:00 a line of an older uetl", "an answer without log_entries shows its plain lines",
          str(out["older"]))
    check(out["installPt"] == ["ponte parada", False] and out["installEn"] == "bridge stopped",
          "the installer output of Add game follows the window's language", str([out["installPt"], out["installEn"]]))
    check(out["homePt"] == "ponte parada" and out["homeEn"] == "bridge stopped",
          "the output of a failed install in the Overview follows the window's language", str([out["homePt"], out["homeEn"]]))
    check(out["imagesPt"] == "ponte parada" and out["imagesEn"] == "bridge stopped",
          "the log of the Images tab follows the window's language", str([out["imagesPt"], out["imagesEn"]]))


def check_e19_shortcut_in_the_window_language() -> None:
    print("== E19. the shortcut is named in the window's language (Fase 8.5) ==")
    out = js("e19", HOME + """
  page.api.on('create_shortcut', () => ({ ok: true, path: 'C:/g/x.lnk' }));
  page.run("window.UETL_I18N.set('pt-BR');");
  await page.ctx.shortcutFor('mygame');
  page.run("window.UETL_I18N.set('en');");
  await page.ctx.shortcutFor('mygame');
  out.calls = page.calls.filter((c) => c[0] === 'create_shortcut');
  out.descriptions = ['en', 'zh-CN', 'ko', 'es', 'pt-BR', 'fr', 'de', 'it', 'ru'].map((lang) => {
    page.run(`window.UETL_I18N.set('${lang}');`);
    return page.run("t('Play with automatic translation (UETranslator)')");
  });
""")
    if out is None:
        return
    check(out["calls"] == [["create_shortcut", "mygame", "Jogar traduzido", "Jogar com tradução automática (UETranslator)"],
                           ["create_shortcut", "mygame", "Play translated", "Play with automatic translation (UETranslator)"]],
          "the shortcut button sends the name and the comment in the window's language", str(out["calls"]))
    check(len(set(out["descriptions"])) == 9 and all("UETranslator" in text for text in out["descriptions"]),
          "the comment is translated in the nine languages and always names the app (how its shortcuts are found again)",
          str(out["descriptions"]))
    # The shortcut goes in the game's folder (next to its launcher): no button promises the desktop
    button = "t('Create \"Play translated\" shortcut')"
    check(button in read("js", "tabs", "add.js") and 'data-i18n="Create &quot;Play translated&quot; shortcut"' in read("index.html")
          and '"Create a desktop shortcut"' not in read("i18n.js"),
          "Add game and the Overview menu name the shortcut the same way, without the desktop", button)


# A text that sends the player to a tab Simple hides (Texts, Images, Translator, Tools).
HIDDEN_TAB = re.compile(r"\b(?:in|the|on) (?:Texts|Images|Translator|Tools)\b|\b(?:Texts|Images|Translator|Tools) tab\b")
# The texts allowed to name one, and why the player still gets there.
HIDDEN_TAB_ALLOWED = {
    # the help answer has the button below beside it (checked in E20)
    "Texts show up a few seconds after each screen opens. Text drawn inside pictures needs the Images tab.",
    "Open the Images tab",
    # the Images card of the Overview, which Simple hides
    "Off. Turn it on in Images to translate text drawn inside pictures.",
    # the picker lists the experimental languages only while they are on
    "msg.lang_experimental_off",
}


def i18n_english() -> dict:
    """Each row of i18n.js: its key and its English text."""
    rows = {}
    for line in read("i18n.js").splitlines():
        if re.match(r'\s*"(?:[^"\\]|\\.)*"\s*:\s*\[', line):
            rows.update({key: texts[0] for key, texts in json.loads("{" + line.strip().rstrip(",") + "}").items()})
    return rows


def check_e20_no_hidden_tab_without_a_way() -> None:
    print("== E20. in Simple, a text that names a hidden tab has the way there beside it (Fase 9) ==")
    out = js("e20", HOME + MODE + """
  page.api.on('home_state', () => home());
  page.run("STATE.uiMode = 'simple'; STATE.tab = 'home';");
  const body = () => page.el('help-body').innerHTML;
  // Something wrong? with nothing to fix: the Images tab has its button
  await page.ctx.openHelp('nothing');
  out.nothing = body();
  page.calls.length = 0;
  await page.ctx.helpOpenImages();
  out.images = [page.run('STATE.uiMode'), page.run('STATE.tab'), modeSaves(), page.el('help-dialog').classList.contains('show')];
  await page.ctx.setUiMode('simple');
  page.api.on('home_state', () => home({ stats: { total: 10, translated: 10, pending: 0, failed: 0 } }));
  await page.ctx.openHelp('untranslated');  // nothing failed or waiting: the same hint
  out.untranslated = body();
  page.ctx.closeHelp();

  // Add game with the offline translator: the notes point at the translator button below them
  page.el('api-backend').value = 'opus_mt';
  page.run(`STATE.languages = { en: 'English', ja: 'Japanese', ko: 'Korean', fr: 'French' };
    STATE.add = { suggested_name: 'game' }; STATE.tab = 'add'; STATE.addStep = 'review'; STATE.addSource = 'ja';
    STATE.offlinePairs = [{ source: 'ja', target: 'en', installed: false, size_bytes: 1 }];
    STATE.addSavedTarget = 'ko'; STATE.addTarget = 'ko';`);
  page.ctx.renderAddLanguages();
  out.noPair = page.el('add-lang-note').textContent;
  page.run(`STATE.offlinePairs = [{ source: 'ja', target: 'ko', installed: false, size_bytes: 1 }];
    STATE.addSavedTarget = ''; STATE.addTarget = 'ko';`);
  page.ctx.renderAddLanguages();
  out.fewLanguages = page.el('add-lang-note').textContent;

  // the language picker of the offline translator: its note has the button to the choice of translator
  page.ctx.openAddLangPicker();
  out.pickerNote = page.el('picker-target').innerHTML;
  page.ctx.pickerChangeTranslator();
  out.pickerSwitch = [page.el('lang-picker').classList.contains('show'), page.el('translator-pick').classList.contains('show')];
  page.ctx.closeTranslatorPick();

  // the game is not switched when the settings were not saved: the toast says why
  page.el('api-backend').value = 'google';
  page.run("STATE.settingsLoaded = true; STATE.styleGame = 'mygame'; STATE.tab = 'home';");
  page.api.on('set_settings', () => ({ ok: false, error: 'locked' }));
  page.toasts.length = 0;
  await page.ctx.useGame('other', true);
  out.switchToast = page.toasts.map((t) => t.message);
  page.run("STATE.settingRanges = { temperature: { low: 0, high: 2, integer: false } };");
  page.el('api-temp').value = '5';
  page.toasts.length = 0;
  await page.ctx.useGame('other', true);
  out.rangeToast = page.toasts.map((t) => t.message);
""")
    if out is not None:
        check("Text drawn inside pictures needs the Images tab." in (out["nothing"] or "")
              and "helpOpenImages()" in out["nothing"] and "Open the logs" in out["nothing"]
              and "helpOpenImages()" in (out["untranslated"] or ""),
              "Something wrong?: the hint that names the Images tab has its button", str(out.get("nothing"))[:300])
        check(out["images"] == ["advanced", "images", ["advanced"], False],
              "the button turns Advanced on, opens Images and closes the help", str(out["images"]))
        check(out["noPair"] == "The offline translator cannot do this pair. Choose another translator below before you play."
              and out["fewLanguages"].endswith("The offline translator only has a few languages. To get more, choose another translator below."),
              "Add game: the offline notes point at the translator button below them", str([out["noPair"], out["fewLanguages"]]))
        check("change the translator to Google or the AI on your PC" in (out["pickerNote"] or "")
              and "pickerChangeTranslator()" in out["pickerNote"] and out["pickerSwitch"] == [False, True],
              "the offline picker note opens the choice of translator", str([out["pickerNote"][-400:], out["pickerSwitch"]]))
        check(out["switchToast"] == ["The settings could not be saved, so the game was not switched: locked"]
              and len(out["rangeToast"]) == 1 and "temperature" in out["rangeToast"][0]
              and out["rangeToast"][0].startswith("The settings could not be saved, so the game was not switched: "),
              "a game that was not switched: the toast says why, not a tab", str([out["switchToast"], out["rangeToast"]]))
    named = {key for key, english in i18n_english().items() if HIDDEN_TAB.search(english)}
    check(named == HIDDEN_TAB_ALLOWED, "no other text sends the player to a tab Simple hides",
          str(sorted(named ^ HIDDEN_TAB_ALLOWED)))


def check_e21_offline_choice_moves_the_pair() -> None:
    print("== E21. the offline option says it has few languages; a game being added moves to a pair it can do ==")
    out = js("e21_offline_move", HOME + MODE + """
  const PAIRS = [['ja', 'en', 314572800], ['zh-CN', 'en', 1], ['ko', 'en', 1], ['en', 'zh-CN', 1], ['en', 'ja', 1]]
    .map(([source, target, size]) => ({ source, target, installed: false, size_bytes: size }));
  page.run(`STATE.uiMode = 'simple'; STATE.offlinePairs = ${JSON.stringify(PAIRS)};
    STATE.languages = { en: 'English', ja: 'Japanese', 'pt-BR': 'Brazilian Portuguese', ko: 'Korean', 'zh-CN': 'Simplified Chinese' };
    STATE.sourceLanguages = { ja: 'Japanese', 'zh-CN': 'Simplified Chinese', ko: 'Korean', en: 'English' };`);
  const useBackend = async (name) => { backend = name; await page.ctx.loadSettings(); };
  const adding = (source, target, saved = '') => {
    page.run(`STATE.tab = 'add'; STATE.addStep = 'review'; STATE.add = { suggested_name: 'newgame' }; STATE.addOfflineMove = null;
      STATE.addSource = '${source}'; STATE.addTarget = '${target}'; STATE.addSavedTarget = '${saved}';`);
    page.ctx.renderAddLanguages();
  };
  const pair = () => [page.run('STATE.addSource'), page.run('STATE.addTarget')];
  // the names come from the engine's own table (Intl), so the expected texts are built with it
  const L = (code) => page.ctx.localLanguageName(code);
  out.few = `Only a few languages: ${L('ja')}, ${L('zh-CN')}, ${L('ko')} → ${L('en')}; ${L('en')} → ${L('ja')}, ${L('zh-CN')}.`;
  out.toJaEn = `Choosing it changes this game to ${L('ja')} → ${L('en')}.`;
  await useBackend('google');

  // the current game, with a pair it has: the warning, and no move
  page.run("STATE.tab = 'home';");
  page.ctx.openTranslatorChoice();
  out.home = page.el('tp-body').innerHTML;
  page.ctx.closeTranslatorPick();

  // Add game, Japanese → Portuguese: the option is there and names the pair it moves to
  adding('ja', 'pt-BR');
  out.before = pair();
  page.ctx.openTranslatorChoice();
  out.addBody = page.el('tp-body').innerHTML;
  page.calls.length = 0;
  await page.ctx.pickTranslator('opus_mt');
  out.moved = [backendSaves(), ...pair(), callsOf('opus_download_model').length, page.el('add-pair').innerHTML];
  // another translator: the pair the player had comes back
  page.ctx.openTranslatorChoice();
  await page.ctx.pickTranslator('google');
  out.back = pair();

  // English goes to the window language when there is a model for it, else to Japanese; a source
  // without any model becomes Japanese → English
  const moveFor = async (source, target, ui) => {
    await useBackend('google');
    page.run(`window.UETL_I18N.set('${ui}');`);
    adding(source, target);
    page.ctx.openTranslatorChoice();
    await page.ctx.pickTranslator('opus_mt');
    page.run("window.UETL_I18N.set('en');");
    return pair();
  };
  out.enPt = await moveFor('en', 'pt-BR', 'pt-BR');
  out.enZh = await moveFor('en', 'pt-BR', 'zh-CN');
  out.ko = await moveFor('ko', 'pt-BR', 'en');
  out.noSource = await moveFor('es', 'pt-BR', 'en');
  out.has = await moveFor('en', 'zh-CN', 'pt-BR');

  // a game already in uetl, its saved language kept on the list, the offline translator in use:
  // nothing is saved, the pair moves
  await useBackend('opus_mt');
  adding('ja', 'pt-BR', 'pt-BR');
  out.keptBefore = pair();
  page.ctx.openTranslatorChoice();
  out.keptBody = page.el('tp-body').innerHTML;
  page.calls.length = 0;
  await page.ctx.pickTranslator('opus_mt');
  out.kept = [backendSaves(), ...pair()];

  // a pair the player chose after the move stays when another translator is chosen
  await useBackend('google');
  adding('ja', 'pt-BR');
  page.ctx.openTranslatorChoice();
  await page.ctx.pickTranslator('opus_mt');
  page.run("STATE.picker = { add: true, source: 'ko', target: 'en', initialSource: 'ja', initialTarget: 'en' };");
  await page.ctx.applyLangPicker();
  page.ctx.openTranslatorChoice();
  await page.ctx.pickTranslator('google');
  out.manual = pair();

  // the AI, saved by the last button of its setup: the pair comes back too
  await useBackend('google');
  adding('ja', 'pt-BR');
  page.ctx.openTranslatorChoice();
  await page.ctx.pickTranslator('opus_mt');
  out.aiMoved = pair();
  page.run("STATE.aiSetup = { step: 'test', model: 'el:1', test: { ok: true }, busy: false, from: 'add' };");
  page.api.on('list_models', () => ({ ok: true, count: 1, models: [{ name: 'el:1', size_gb: 2 }] }));
  page.api.on('get_settings', () => settings({ model: backend === 'ollama' ? 'el:1' : '' }));
  await page.ctx.aiSetupUse();
  out.aiBack = [backend, ...pair()];

  // no offline pair at all: no offline option, not even in Add game
  page.run('STATE.offlinePairs = [];');
  adding('ja', 'pt-BR');
  page.ctx.openTranslatorChoice();
  out.none = page.el('tp-body').innerHTML;
""")
    if out is None:
        return
    few, to_ja_en = out["few"] or "?", out["toJaEn"] or "?"
    home = out["home"] or ""
    check('class="tp-warn"' in home and few in home and "Choosing it changes" not in home and "Japanese" in few,
          "the offline option always says how few languages it has", str([few, home[:900]]))
    body = out["addBody"] or ""
    check(out["before"] == ["ja", "pt-BR"] and 'data-backend="opus_mt"' in body
          and few + " " + to_ja_en in body and "300 MB" in body,
          "Add game, a pair it cannot do: the option is there and names the pair it moves to, with that model's size",
          str([out["before"], body[:900]]))
    check(out["moved"][:4] == [["opus_mt"], "ja", "en", 0] and "English" in (out["moved"][4] or ""),
          "picking it saves it and moves the pair of the game being added (no download before the install)",
          str(out["moved"]))
    check(out["back"] == ["ja", "pt-BR"], "another translator brings back the pair the player had", str(out["back"]))
    check(out["enPt"] == ["en", "ja"] and out["enZh"] == ["en", "zh-CN"] and out["ko"] == ["ko", "en"]
          and out["noSource"] == ["ja", "en"] and out["has"] == ["en", "zh-CN"],
          "English → the window language if it has a model, else Japanese; Korean → English; no model → Japanese → English; "
          "a pair it can do stays", str([out["enPt"], out["enZh"], out["ko"], out["noSource"], out["has"]]))
    check(out["keptBefore"] == ["ja", "pt-BR"] and to_ja_en in (out["keptBody"] or "")
          and out["kept"] == [[], "ja", "en"],
          "a game already in uetl with a pair it cannot do: picking the translator in use moves the pair, saves nothing",
          str([out["keptBefore"], out["kept"]]))
    check(out["manual"] == ["ko", "en"], "a pair the player chose after the move stays with another translator",
          str(out["manual"]))
    check(out["aiMoved"] == ["ja", "en"] and out["aiBack"] == ["ollama", "ja", "pt-BR"],
          "the AI, saved at the end of its setup, also brings the pair back", str([out["aiMoved"], out["aiBack"]]))
    check('data-backend="opus_mt"' not in (out["none"] or "") and 'data-backend="google"' in (out["none"] or ""),
          "no offline pair at all: no offline option", str(out["none"])[:300])


def check_e22_retranslate_with_ai_button() -> None:
    print("== E22. Texts: 'Retranslate everything with AI' is a button beside the filters; off while a translation runs ==")
    index = read("index.html").replace("\r\n", "\n")
    texts = index[index.index('<section id="tab-entries"'):index.index('<section id="tab-diag"')]
    # The harness makes up any element asked by id, so the ids and the place are read from the page itself.
    bar = texts.find('<div class="entries-bar">')
    seg = texts.index('<div class="seg" role="tablist"', max(bar, 0))
    seg_end = texts.index("</div>", seg) + len("</div>")  # the filters have no <div> inside
    button = texts.find('<button id="btn-retranslate-ai"', seg_end)
    check(0 < bar < seg and button > 0 and texts[seg_end:button].strip() == ""
          and texts.index("</div>", button) < texts.index('id="f-query"'),
          "the button is on the filter row: right after the filters, out of their tablist, above the search",
          texts[seg_end:seg_end + 200])
    tag = texts[button:texts.index(">", button) + 1] if button > 0 else ""
    inner = texts[button + len(tag):texts.index("</button>", button)] if button > 0 else ""
    tip = ("Translates every text of this game again with an AI on your PC, for a better translation. "
           "No translation changes until you confirm.")
    check('class="btn primary entries-ai"' in tag and 'onclick="openRetranslateWizard()"' in tag
          and f'title="{tip}"' in tag and f'data-i18n-title="{tip}"' in tag,
          "it is a primary button that opens the wizard, with a tooltip", tag)
    check(' data-i18n="' not in tag and '<svg class="icon"' in inner
          and '<span data-i18n="Retranslate everything with AI">Retranslate everything with AI</span>' in inner,
          "the text is in a span of its own, so a change of language keeps the icon", inner)
    menu = texts[texts.index('id="entries-more"'):texts.index('id="translation-file"')]
    check("openRetranslateWizard" not in menu and index.count('onclick="openRetranslateWizard()"') == 1
          and '<button id="btn-restyle" class="menu-item danger" role="menuitem" onclick="retranslateAll()"' in menu,
          "the ⋯ menu has no second way into the wizard; Retranslate everything stays there", menu[-700:])
    check('id="rt-title" data-i18n="Retranslate everything with AI"' in index,
          "the wizard has the name of the button that opens it", "index.html")
    css = read("style.css")
    check(re.search(r"^\.entries-bar \{[^}]*flex-wrap: wrap", css, re.M) is not None
          and re.search(r"^\.entries-ai \{[^}]*margin-left: auto", css, re.M) is not None
          and ".entries-bar .seg { margin-bottom: 0; }" in css,
          "the row wraps in a narrow window and the button keeps to the right", "style.css")

    out = js("e22_retranslate_ai", HOME + """
  page.run("STATE.current = 'mygame'; STATE.games = [{ slug: 'mygame', title: 'My Game' }];");
  const tiers = [{ id: 'full', model: 'heavy:1', installed: true, label: 'H' }];
  page.api.on('home_state', () => home());
  page.api.on('model_tiers', () => ({ ok: true, tiers, server_ok: true }));
  page.api.on('ollama_pull_state', () => ({ ok: true, running: false }));
  const ai = page.el('btn-retranslate-ai');
  const plain = page.el('btn-restyle');
  const answer = (progress, total = 5) => ({ ok: true, progress, stats: { total, translated: total, pending: 0, failed: 0 } });
  const off = () => [ai.disabled, plain.disabled];
  const wizard = () => [page.el('rt-wizard').classList.contains('show'), !!page.run('STATE.rt')];
  const barShown = () => !page.el('restyle-bar').classList.contains('hidden');
  page.el('restyle-bar').classList.add('hidden');

  // nothing running, the game has texts: on, and it opens the wizard at its first step
  page.ctx.stateRestyle(answer({}));
  out.idle = off();
  await page.ctx.openRetranslateWizard();
  out.opened = [...wizard(), page.run('STATE.rt && STATE.rt.step'), page.el('rt-sub').textContent];
  page.ctx.closeRetranslateWizard();

  // a translation of this game runs: off, and a call that gets there all the same opens nothing
  page.ctx.stateRestyle(answer({ running: true, slug: 'mygame', done: 3, total: 10 }));
  out.running = [...off(), barShown()];
  page.calls.length = 0;
  await page.ctx.openRetranslateWizard();
  out.runningOpen = [...wizard(), page.calls.length];
  page.ctx.stateRestyle(answer({ running: false, slug: 'mygame', done: 10, total: 10 }));
  out.ended = off();

  // another game's translation: off too; a game with no text: off
  page.ctx.stateRestyle(answer({ running: true, slug: 'other', done: 1, total: 2 }));
  out.other = off();
  page.ctx.stateRestyle(answer({}));
  page.ctx.stateRestyle(answer({}, 0));
  out.empty = off();

  // the last step of the wizard starts the job: off at once, before the first read of the progress
  page.ctx.stateRestyle(answer({}));
  page.run(`STATE.rt = { slug: 'mygame', step: 'run', tier: 'full', tiers: ${JSON.stringify(tiers)}, busy: false, serverOk: true };`);
  page.api.on('set_settings', () => ({ ok: true }));
  page.api.on('get_settings', () => ({ ok: true, style: '' }));
  page.api.on('list_models', () => ({ ok: true, count: 0, models: [] }));
  page.api.on('ollama_status', () => ({ ok: true, running: true }));
  page.api.on('entries', () => ({ ok: true, total: 0, rows: [], more: false, cursor: null }));
  page.api.on('progress', () => new Promise(() => {}));  // no answer yet
  page.api.on('translate_pending', () => ({ ok: true }));
  await page.ctx.rtRun();
  out.started = [...off(), barShown(), ...wizard()];

  // Retranslate everything of the menu: the same; a start that is refused turns both back on
  page.ctx.stateRestyle(answer({}));
  page.el('restyle-bar').classList.add('hidden');
  page.api.on('progress', () => answer({}));
  let refuse;
  page.api.on('translate_pending', () => new Promise((resolve) => { refuse = () => resolve({ ok: false, error: 'busy' }); }));
  const run = page.ctx.retranslateAll();
  await page.flush();
  out.menuStarted = [...off(), barShown()];
  refuse();
  await run;
  await page.flush();
  out.menuRefused = [...off(), barShown()];

  // the state never writes the text of the button (that would take its icon away)
  out.writes = ai.writes.textContent + ai.writes.innerHTML;
  page.run("window.UETL_I18N.set('pt-BR');");
  out.pt = page.ctx.t('Retranslate everything with AI');
""")
    if out is None:
        return
    check(out["idle"] == [False, False], "with texts and nothing running, both retranslate buttons are on", str(out["idle"]))
    check(out["opened"] == [True, True, "model", "Game: My Game"], "the button opens the wizard at its first step",
          str(out["opened"]))
    check(out["running"] == [True, True, True], "while a translation of this game runs, both are off", str(out["running"]))
    check(out["runningOpen"] == [False, False, 0], "and the wizard does not open over a running translation",
          str(out["runningOpen"]))
    check(out["ended"] == [False, False], "when it ends they come back", str(out["ended"]))
    check(out["other"] == [True, True] and out["empty"] == [True, True],
          "off too during another game's translation, and for a game with no text", str([out["other"], out["empty"]]))
    check(out["started"] == [True, True, True, False, False],
          "the wizard's last step turns them off at once, before the first read of the progress", str(out["started"]))
    check(out["menuStarted"] == [True, True, True] and out["menuRefused"] == [False, False, False],
          "Retranslate everything of the menu does the same; a refused start turns them back on",
          str([out["menuStarted"], out["menuRefused"]]))
    check(out["writes"] == 0 and out["pt"] == "Retraduzir tudo com IA",
          "the button keeps its own text (and icon); in Portuguese it reads Retraduzir tudo com IA", str(out))


def main() -> int:
    check_e1_add_shows_the_translator()
    check_e2_ai_setup_step()
    check_e3_ai_setup_walks_by_itself()
    check_e4_ai_setup_close_and_verdicts()
    check_e5_translator_tab_no_card()
    check_e6_home_offers_the_ai()
    check_e7_ai_card_waits_for_a_ready_ai()
    check_e8_home_ai_not_ready()
    check_e9_setup_keeps_the_saved_model()
    check_e10_opens_on_the_overview()
    check_e11_title_and_small_fixes()
    check_e12_delete_asks_yes_or_no()
    check_e13_translator_tab_suggestions_first()
    check_e14_something_wrong()
    check_e15_simple_and_advanced()
    check_e16_translator_choice()
    check_e17_install_and_play()
    check_e18_logs_in_the_window_language()
    check_e19_shortcut_in_the_window_language()
    check_e20_no_hidden_tab_without_a_way()
    check_e21_offline_choice_moves_the_pair()
    check_e22_retranslate_with_ai_button()
    check_e23_the_model_test_is_a_choice()
    check_e24_ai_setup_reads_an_empty_list_again()
    check_e25_ai_setup_never_holds_the_player()
    check_w1_rows_are_saved()
    check_w2_model_known_after_download()
    check_w3_other_game_progress()
    check_w4_toast_above_modal()
    check_w5_cursor()
    check_w6_settings_saved()
    check_w7_wizard_saves_at_the_end()
    check_w8_home_not_rewritten()
    check_w9_enter_on_cancel()
    check_w10_switch_during_read()
    check_w11_install_result_kept()
    check_w13_failed_reads()
    check_w14_status_poller()
    check_w15_scan_per_game()
    check_w16_language_redraw()
    check_w19_confirmations()
    check_w20_long_operations()
    check_w21_accessibility()
    check_w23_rows_and_search()
    check_w24_no_esc_in_onclick()
    check_w25_answers_of_the_game()
    check_t13_prune_shows_the_list_first()
    check_c22_ue4ss_card()
    print()
    if failures:
        print(f"FAILED {len(failures)}:")
        for label in failures:
            print(f"  - {label}")
        return 1
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
