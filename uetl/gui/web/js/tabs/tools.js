// uetl — the Tools (diagnostics) tab.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ---------------------------------------------------------------- diagnostics
async function runChecks() {
  refreshSwitches();
  const r = await askForGame((slug) => API.call('check_install', slug));
  if (!r) return;  // W25
  STATE.checks = r;
  renderChecks(r);
  STATE.ue4ss = r.ok ? r.ue4ss || null : null;
  renderUe4ss(STATE.ue4ss);
}

// W16: drawn again from the last answer when the window language changes.
function renderChecks(r) {
  const list = $('checks');
  if (!r.ok) { list.innerHTML = `<li class="bad">${esc(errText(r))}</li>`; return; }
  list.innerHTML = r.items.map((item) => `<li>
    <span class="dot ${item.ok ? 'ok' : 'bad'}">${item.ok ? '✓' : '✕'}</span>
    <span>${esc(msgText(item.label_code, item.label_params, item.label))}</span>
    <span class="detail">${esc(msgText(item.detail_code, item.detail_params, item.detail || ''))}</span>
  </li>`).join('');
}

async function toggle(what, state) {
  const r = await API.call('toggle', what, state, currentGame());
  const name = what === 'ue4ss' ? t('Mod loader (UE4SS)') : t('Translation mod');
  toast(r.ok ? `${name}: ${t(r.active ? 'on' : 'off')}` : errText(r), !r.ok);
  runChecks();
}

// The two switches show the files on disk: dwmapi.dll and mods.txt.
async function refreshSwitches() {
  const r = await askForGame((slug) => API.call('home_state', slug));
  if (!r) return;  // W25
  const ins = r.ok && r.install;
  const ue = $('sw-ue4ss');
  const mod = $('sw-mod');
  ue.checked = !!(ins && ins.ue4ss);
  ue.disabled = !(ins && (ins.ue4ss || ins.ue4ss_off));
  mod.checked = !!(ins && ins.mod_enabled);
  mod.disabled = !(ins && ins.mod);
  if (r.ok) setFixes({ combos: r.translate_combos !== false, fontfix: r.font_fallback === true });
}

// ------------------------------------------------------------- game text fixes
// Easy mode 6.2: the two switches of the game text live here (Tools) and in "Something wrong?"
// (help.js). STATE.fixes keeps what the profile says; every box that shows a fix follows it.
const FIX_BOXES = { combos: ['fix-combos', 'help-combos'], fontfix: ['fix-fontfix', 'help-fontfix'] };

function setFixes(values) {
  STATE.fixes = { ...(STATE.fixes || {}), ...values };
  Object.entries(FIX_BOXES).forEach(([key, ids]) => {
    if (!(key in STATE.fixes)) return;
    ids.forEach((id) => {
      const box = $(id);
      if (box && document.activeElement !== box) box.checked = !!STATE.fixes[key];
    });
  });
}

async function setTranslateCombos(on) {
  const r = await API.call('set_translate_combos', currentGame(), on);
  if (!r.ok) {
    setFixes({ combos: !on });
    FIX_BOXES.combos.forEach((id) => { if ($(id)) $(id).checked = !on; });
    return toast(errText(r), true);
  }
  setFixes({ combos: on });
  FIX_BOXES.combos.forEach((id) => { if ($(id)) $(id).checked = on; });
  toast(t(on ? 'Drop-down list options will be translated.' : 'Drop-down list options stay in the original language.'));
}

async function setFontFallback(on) {
  const r = await API.call('set_font_fallback', currentGame(), on);
  if (!r.ok) {
    setFixes({ fontfix: !on });
    FIX_BOXES.fontfix.forEach((id) => { if ($(id)) $(id).checked = !on; });
    return toast(errText(r), true);
  }
  setFixes({ fontfix: on });
  FIX_BOXES.fontfix.forEach((id) => { if ($(id)) $(id).checked = on; });
  toast(t(on ? 'Text with missing letters will use the engine font.' : 'Text keeps the game font.'));
}

// ------------------------------------------------------ experimental languages
// The switch adds the experimental languages to the pickers of every game (only as the language to
// translate into). A game that already uses one keeps it when the switch goes off.
function renderExperimentalSwitch() {
  const box = $('sw-experimental');
  if (!box) return;
  box.checked = !!STATE.experimentalOn;
  // In the window's language: native names in right-to-left scripts would scramble the list.
  const names = orderedCodes(Object.keys(STATE.experimentalLanguages)).map(localLanguageName);
  $('experimental-hint').textContent = names.length
    ? `${tpl('Adds {count} languages to translate into: {list}.', { count: names.length, list: names.join(', ') })} ${t('Only Google and the AI on your PC (Ollama) translate into them; the offline translator cannot. They are not tested: the game font may not have all of their letters.')}`
    : '';
}

async function setExperimentalLanguages(on) {
  const box = $('sw-experimental');
  box.disabled = true;
  try {
    const r = await API.call('set_settings', { experimental_languages: !!on });
    if (!r.ok) {
      box.checked = !on;
      return toast(errText(r), true);
    }
    await refreshGames();
    toast(`${t('Experimental languages')}: ${t(on ? 'on' : 'off')}`);
  } catch (err) {
    box.checked = !on;
    toast(String(err), true);
  } finally {
    box.disabled = false;
  }
}

async function loadTail(which) {
  document.querySelectorAll('#tab-diag .seg-btn').forEach((b) => {
    const on = b.dataset.log === which;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');  // W21
  });
  const r = await askForGame((slug) => API.call('tail', slug, which, 80));
  if (!r) return;  // W25
  $('tail').textContent = r.ok ? r.lines.join('\n') : (errText(r) || '');
}

// ------------------------------------------------------ typing animation pieces
// T1.3: the list first; only what the player saw is removed (prune_apply gets those ids).
async function findTypingPieces() {
  const r = await askForGame((slug) => API.call('prune_preview', slug));
  if (!r) return;  // W25
  if (!r.ok) return toast(errText(r), true);
  if (!r.count) return toast(t('No typing pieces in the texts of this game.'));
  STATE.prune = { slug: currentGame(), ids: r.pieces.map((p) => p.id) };
  $('prune-sub').textContent = tpl('{count} of {total} texts are steps of a typing animation. They are removed; the full text stays.',
    { count: r.count, total: r.total });
  $('prune-list').innerHTML = r.pieces.map((p) => `<tr><td>${esc(p.source)}</td><td>${esc(p.final)}</td></tr>`).join('');
  $('prune-apply').textContent = tpl('Remove {count} pieces', { count: r.count });
  openModal('prune-dialog');
}

function closePruneDialog() {
  STATE.prune = null;
  closeModal('prune-dialog');
}

async function applyPrune() {
  const chosen = STATE.prune;
  if (!chosen) return;
  const button = $('prune-apply');
  button.disabled = true;
  try {
    const r = await API.call('prune_apply', chosen.slug, chosen.ids);
    if (!r.ok) return toast(errText(r), true);
    closePruneDialog();
    toast(tpl('{count} pieces removed. Copy of the texts: {file}', { count: r.removed, file: r.backup || '—' }));
  } finally {
    button.disabled = false;
  }
}

// ------------------------------------------------------------- UE4SS version (C22)
// The UE4SS in the game, the one UETranslator uses, and who installed it. A UE4SS uetl did not install is
// never swapped on its own: the card says why it matters and offers the swap (with a backup).
function renderUe4ss(info) {
  const warning = $('ue4ss-warning');
  const replace = $('ue4ss-replace');
  const restore = $('ue4ss-restore');
  const restoreNote = $('ue4ss-restore-note');
  [warning, replace, restore, restoreNote].forEach((el) => el.classList.add('hidden'));
  if (!info) {
    $('ue4ss-game').textContent = '—';
    $('ue4ss-pinned').textContent = '—';
    return;
  }
  const version = info.version || t('unknown version');
  const origin = {
    uetl: '{version}, installed by UETranslator',
    changed: '{version}, installed by UETranslator and changed since',
    unknown: '{version}, not installed by UETranslator',
  }[info.origin];
  $('ue4ss-game').textContent = origin ? tpl(origin, { version }) : t('not installed');
  $('ue4ss-pinned').textContent = info.pinned || '—';
  const foreign = info.origin === 'unknown' || info.origin === 'changed';
  if (foreign && info.layout === 'old') {
    warning.textContent = msgText('ue4ss_old_layout', {}, 'this UE4SS is from before version 4');
    warning.classList.remove('hidden');
  } else if (foreign && !info.same) {
    warning.textContent = tpl("This UE4SS was not installed by UETranslator, and its version ({game}) is not the one UETranslator uses ({uetl}). Another mod of this game may have installed it. Different versions can conflict: a mod made for one may not work with the other. UETranslator does not replace it on its own. If the translation does not work, install UETranslator's version: the current files are copied to a backup folder first, and you can put them back.",
      { game: version, uetl: info.pinned });
    warning.classList.remove('hidden');
    replace.classList.remove('hidden');
  }
  if (info.backup) {
    restoreNote.textContent = tpl('The UE4SS this game had before ({version}) is kept in {folder}.',
      { version: info.backup_version || t('unknown version'), folder: info.backup });
    restoreNote.classList.remove('hidden');
    restore.classList.remove('hidden');
  }
}

async function replaceUe4ss() {
  const info = STATE.ue4ss;
  if (!info) return;
  if (!window.confirm(tpl("Replace UE4SS {game} with {uetl} in this game? The current files are copied to a backup folder first. Close the game before.",
    { game: info.version || t('unknown version'), uetl: info.pinned }))) return;
  const button = $('ue4ss-replace');
  button.disabled = true;
  try {
    const r = await API.call('ue4ss_replace', currentGame());
    if (r.ue4ss) { STATE.ue4ss = r.ue4ss; renderUe4ss(r.ue4ss); }
    if (!r.ok) return toast(errText(r), true);
    toast(tpl('UE4SS {uetl} installed. The old files are in {folder}.',
      { uetl: info.pinned, folder: (r.ue4ss && r.ue4ss.backup) || '—' }));
    runChecks();
  } finally {
    button.disabled = false;
  }
}

async function restoreUe4ss() {
  const info = STATE.ue4ss;
  if (!info) return;
  if (!window.confirm(tpl('Put back the UE4SS this game had before ({version})? The version UETranslator installed is removed; the translation mod stays.',
    { version: info.backup_version || t('unknown version') }))) return;
  const button = $('ue4ss-restore');
  button.disabled = true;
  try {
    const r = await API.call('ue4ss_restore', currentGame());
    if (r.ue4ss) { STATE.ue4ss = r.ue4ss; renderUe4ss(r.ue4ss); }
    if (!r.ok) return toast(errText(r), true);
    toast(t('The old UE4SS is back.'));
    runChecks();
  } finally {
    button.disabled = false;
  }
}
