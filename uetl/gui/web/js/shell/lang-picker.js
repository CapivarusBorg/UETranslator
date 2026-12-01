// uetl — the choice of source and target language of a game.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ----------------------------------------------------------- language picker
// The regular languages first; the experimental ones follow in the order of the backend's table.
const PICKER_ORDER = ['ja', 'zh-CN', 'ko', 'en', 'es', 'pt-BR', 'fr', 'de', 'it', 'ru'];

function flagSvg(code) {
  if (!document.getElementById('f-' + code)) return '';
  return `<svg class="flag" viewBox="0 0 60 40" aria-hidden="true"><use href="#f-${esc(code)}"></use></svg>`;
}

function nativeLabel(code) {
  return STATE.nativeNames[code] || languageLabel(code);
}

// Intl names zh-CN "Chinese (China)"; the script subtags give "Simplified/Traditional Chinese".
const DISPLAY_CODES = { 'zh-CN': 'zh-Hans', 'zh-TW': 'zh-Hant' };

// The language's name in the window's language ("japonês" in Portuguese), from the browser's own
// table; the English name when the engine does not know it.
function localLanguageName(code) {
  try {
    const ui = uiLanguage();
    const name = new Intl.DisplayNames([ui, 'en'], { type: 'language' }).of(DISPLAY_CODES[code] || code);
    if (name && name !== code) return name.charAt(0).toLocaleUpperCase(ui) + name.slice(1);
  } catch (err) {
    /* an engine without Intl.DisplayNames: the English name below */
  }
  return languageLabel(code);
}

function isExperimentalLanguage(code) {
  return code in STATE.experimentalLanguages && !(code in STATE.languages);
}

function orderedCodes(codes) {
  const extra = Object.keys(STATE.experimentalLanguages);
  const rank = (code) => {
    const index = PICKER_ORDER.indexOf(code);
    if (index >= 0) return index;
    const later = extra.indexOf(code);
    return PICKER_ORDER.length + (later < 0 ? extra.length : later);
  };
  return [...codes].sort(
    (a, b) => rank(a) - rank(b) || languageLabel(a).localeCompare(languageLabel(b)),
  );
}

function pairHtml(game) {
  const source = game.source_lang || 'ja';
  const target = game.lang || 'en';
  return `${flagSvg(source)} <span>${esc(nativeLabel(source))}</span>
          <span class="pair-arrow">→</span>
          ${flagSvg(target)} <span>${esc(nativeLabel(target))}</span>`;
}

function formatMb(bytes) {
  const mb = Math.round((bytes || 0) / 1048576);
  return mb >= 1000 ? `${(mb / 1024).toFixed(1)} GB` : `${mb} MB`;
}

// With the offline backend only pairs that have a model are offered; Google and the AI on your PC
// translate into every language, the experimental ones too while they are on (Tools). `keep` is the
// language a game already has: it stays on the list even when this translator cannot do it or the
// experimental languages are off, so opening the picker never changes it by itself.
function targetsForSource(source, keep = '') {
  let codes;
  if (isOpusBackend()) {
    codes = STATE.offlinePairs.filter((pair) => pair.source === source).map((pair) => pair.target);
  } else {
    codes = Object.keys(STATE.languages);
    if (STATE.experimentalOn) codes = codes.concat(Object.keys(STATE.experimentalLanguages));
  }
  if (keep && !codes.includes(keep)) codes.push(keep);
  return codes.filter((code) => code !== source);
}

function pairNote(source, target) {
  if (!isOpusBackend()) return '';
  const pair = STATE.offlinePairs.find((item) => item.source === source && item.target === target);
  if (!pair) return t('no offline model');
  return pair.installed ? 'installed' : formatMb(pair.size_bytes);
}

function tileHtml(code, selected, column, note) {
  const native = nativeLabel(code);
  const local = localLanguageName(code);
  const sub = local !== native ? local : '';
  const noteText = note === 'installed' ? t('installed') : note;
  return `<button class="tile${selected ? ' selected' : ''}" data-code="${esc(code)}" data-column="${esc(column)}"
                  onclick="pickLanguage(this.dataset.column, this.dataset.code)"
                  title="${esc([local, noteText].filter(Boolean).join(' · '))}">
    ${flagSvg(code)}
    <span class="tile-text">
      <span class="tile-native">${esc(native)}</span>
      ${sub ? `<span class="tile-en">${esc(sub)}</span>` : ''}
      ${noteText ? `<span class="tile-note">${esc(noteText)}</span>` : ''}
    </span>
  </button>`;
}

// The same picker serves the overview (Apply saves the game's pair) and Add game (Apply fills the
// form; the pair is saved by the install). `keep` is the target the game already has.
function showLangPicker(picker, name) {
  STATE.picker = { ...picker, initialSource: picker.source, initialTarget: picker.target };
  $('picker-sub').textContent = tpl('Game "{name}": choose what the game text is written in and what it becomes.', { name });
  renderLangPicker();
  openModal('lang-picker');
  const selected = document.querySelector('#picker-source .tile.selected');
  if (selected) selected.focus();
}

function openLangPicker(slug) {
  const game = STATE.games.find((item) => item.slug === slug);
  if (!game) return toast(t('that profile is no longer listed'), true);
  const target = game.lang || 'en';
  showLangPicker({ slug, source: game.source_lang || 'ja', target, keep: target }, slug);
}

function openAddLangPicker() {
  const r = STATE.add;
  if (!r) return;
  const name = $('profile-name').value.trim() || r.known || r.suggested_name || r.project;
  showLangPicker({ add: true, source: STATE.addSource, target: STATE.addTarget, keep: STATE.addSavedTarget }, name);
}

function closeLangPicker() {
  STATE.picker = null;
  closeModal('lang-picker');
}

// The offline note of the picker: the choice of translator (Simple) or the Translator tab (Advanced).
function pickerChangeTranslator() {
  closeLangPicker();
  return openTranslatorChoice();
}

function pickLanguage(column, code) {
  if (!STATE.picker) return;
  STATE.picker[column] = code;
  renderLangPicker();
  // W9: the tiles were drawn again; the keyboard stays on the one just chosen
  const tile = document.querySelector(`#picker-${column} .tile[data-code="${code}"]`);
  if (tile) tile.focus();
}

// The target a list falls back to when the chosen one is not on it (it became the source).
function preferredTarget(targets, wanted) {
  return [...wanted, uiLanguage(), 'en'].find((code) => code && targets.includes(code)) || targets[0] || '';
}

function renderLangPicker() {
  const picker = STATE.picker;
  if (!picker) return;

  const targets = orderedCodes(targetsForSource(picker.source, picker.keep));
  if (!targets.includes(picker.target)) picker.target = preferredTarget(targets, [picker.initialTarget]);

  $('picker-source').innerHTML = orderedCodes(Object.keys(STATE.sourceLanguages))
    .map((code) => tileHtml(code, picker.source === code, 'source', ''))
    .join('');

  // The experimental languages go in a group of their own, under the regular ones.
  const tile = (code) => tileHtml(code, picker.target === code, 'target', pairNote(picker.source, code));
  const regular = targets.filter((code) => !isExperimentalLanguage(code));
  const experimental = targets.filter(isExperimentalLanguage);
  $('picker-target').innerHTML = targets.length
    ? regular.map(tile).join('')
      + (experimental.length
        ? `<div class="tiles-group">${esc(t('Experimental: only Google and the AI on your PC'))}</div>`
          + experimental.map(tile).join('')
        : '')
    : `<div class="tiles-empty">${esc(t('No language is available for this source.'))}</div>`;
  // Many languages: the target column gets the room.
  $('lang-picker').querySelector('.modal-card').classList.toggle('wide', targets.length > 12);

  const known = Object.keys(STATE.languages);
  const offlineLimited = isOpusBackend() && targets.length < known.length - 1;
  if (offlineLimited) {
    $('picker-target').insertAdjacentHTML(
      'beforeend',
      `<div class="tiles-empty lead">${esc(tpl('Offline models available for {lang}: {count}. To translate into any language, change the translator to Google or the AI on your PC (Ollama).', { lang: nativeLabel(picker.source), count: targets.length }))}
        <button type="button" class="btn small" onclick="pickerChangeTranslator()">${esc(t('Change translator'))}</button></div>`,
    );
  }

  const changed = picker.source !== picker.initialSource || picker.target !== picker.initialTarget;
  $('picker-apply').disabled = !changed || !targets.length;
  $('picker-note').textContent = isOpusBackend()
    ? t('Offline models are downloaded per language pair.')
    : '';
}

async function applyLangPicker() {
  const picker = STATE.picker;
  if (!picker) return;
  const { slug, source, target, initialSource, initialTarget } = picker;
  if (picker.add) {
    STATE.addSource = source;
    STATE.addTarget = target;
    STATE.addOfflineMove = null;  // the player's own pair: no going back to the one before the offline translator
    closeLangPicker();
    renderAddLanguages();
    return;
  }
  const apply = $('picker-apply');
  apply.disabled = true;
  try {
    if (source !== initialSource) {
      const r = await API.call('set_game_source_language', slug, source);
      if (!r.ok) return toast(errText(r), true);
    }
    if (target !== initialTarget) {
      const r = await API.call('set_game_language', slug, target);
      if (!r.ok) return toast(errText(r), true);
    }
    closeLangPicker();
    await refreshGames();
    if (STATE.tab === 'ai' && isOpusBackend()) await refreshOpusModelStatus();
    toast(`${nativeLabel(source)} → ${nativeLabel(target)}`);
  } catch (err) {
    toast(tpl('could not save the language pair: {error}', { error: err }), true);
  } finally {
    apply.disabled = false;
  }
}

function setupRetranslateWizard() {
  const modal = $('rt-wizard');
  if (!modal) return;
  modal.addEventListener('click', (event) => {
    if (event.target === modal && !(STATE.rt && STATE.rt.busy)) closeRetranslateWizard();
  });
  document.addEventListener('keydown', (event) => {
    if (STATE.rt && event.key === 'Escape' && !STATE.rt.busy) closeRetranslateWizard();
  });
}

function setupLangPicker() {
  const modal = $('lang-picker');
  if (!modal) return;
  modal.addEventListener('click', (event) => {
    if (event.target === modal) closeLangPicker();
  });
  document.addEventListener('keydown', (event) => {
    if (!STATE.picker) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      closeLangPicker();
    } else if (event.key === 'Enter' && !$('picker-apply').disabled
               // W9: Enter on a button (Cancel, a tile) is that button's, not "Apply"
               && !(event.target && event.target.closest && event.target.closest('button'))) {
      event.preventDefault();
      applyLangPicker();
    }
  });
}

async function useGame(slug, quiet = false) {
  // The style box holds the current game's style: save it before switching. W6: if that fails, the
  // switch waits (the box would be filled with the other game's style and what was typed lost).
  if (STATE.settingsLoaded && !(await saveSettings(true, true))) {
    // Fase 9: the reason, not the Translator tab (Simple hides it)
    return toast(tpl('The settings could not be saved, so the game was not switched: {error}', { error: STATE.settingsError }), true);
  }
  // W1: the Texts table belongs to the game being left; what was typed there is saved first
  if (dirtyRows().length && !(await saveDirtyRows())) return undefined;
  const r = await API.call('use_game', slug);
  if (!r.ok) return toast(errText(r), true);
  STATE.home = null;
  STATE.gameOpen = false;
  // W10: the overview of the game being left must not stay on screen while the new one loads
  renderHomeLoading(slug);
  resetEntriesView();
  await refreshGames();
  refreshHome();
  if (STATE.tab === 'ai' && isOpusBackend()) await refreshOpusModelStatus();
  await reloadGameStyle();
  if (!quiet) toast(tpl('Current game: {name}', { name: gameTitle(slug) }));
}

async function launchGame(slug) {
  // A second click while this one is still working (the model check, the call) does nothing; the
  // backend refuses it too ("the game is already opening") for the seconds the game takes to open.
  if (launchGame.busy) return;
  launchGame.busy = true;
  try {
    const fitWarning = await confirmModelForPlay();
    if (fitWarning === null) return;
    const r = await API.call('launch_game', slug);
    if (!r.ok) return toast(errText(r) || t('could not start the game'), true);
    await refreshGames();
    refreshHome();
    if (warnText(r)) return toast([warnText(r), fitWarning].filter(Boolean).join(' '), true);
    playToast(t('Starting the game with the translation on…'), fitWarning);
  } catch (err) {
    toast(tpl('could not start the game: {error}', { error: err }), true);
  } finally {
    launchGame.busy = false;
  }
}

// Installs (or repairs) the mod of the current game, from its overview.
// W20: one install at a time; the overview shows "Installing…" while it runs and the installer
// output when it fails.
async function installCurrent() {
  const game = STATE.games.find((g) => g.slug === currentGame());
  if (!game || (STATE.homeInstall && STATE.homeInstall.running)) return;
  STATE.homeInstall = { slug: game.slug, running: true, log: '' };
  if (STATE.home) renderHome(STATE.home);
  toast(t('Installing… close the game if it is open.'));
  let r;
  try {
    r = await API.call('install_game', game.exe, gameTitle(game));  // 4.2: the title is kept
  } finally {
    STATE.homeInstall = r && r.ok
      ? null
      : { slug: game.slug, running: false, answer: r || null };  // its output is drawn from the answer (Fase 8)
  }
  await refreshGames();
  if (STATE.home) renderHome(STATE.home);
  refreshHome();
  if (!r.ok) {
    const box = $('home-install-log');
    if (box) box.open = true;
    return toast(errText(r) || t('installation failed'), true);
  }
  toast(t('Translation installed in the game.'));
}

async function afterProfileChange() {
  await refreshGames();
  STATE.home = null;
  if (!STATE.games.length) showTab('add');
  else refreshHome();
}

async function removeGameMod(slug) {
  if (!slug) return;
  if (!window.confirm(tpl('Remove the translation from "{name}"? Your translations are kept, the translated images are copied to the "images_backup" folder inside the profile folder, and you can install it again later. Close the game first.', { name: gameTitle(slug) }))) return;
  const r = await API.call('remove_game_mod', slug, true);
  if (!r.ok) return toast(errText(r) || t('could not remove the mod'), true);
  await afterProfileChange();
  if (!r.removed) toast(t('The translation was not installed in this game.'));
  else if (r.images_backup) toast(tpl('Translation removed from the game; your translations were kept, and the translated images were copied to {path}.', { path: r.images_backup }));
  else toast(t('Translation removed from the game; your translations were kept.'));
}

async function deleteGameProfile(slug) {
  if (!slug) return;
  const yes = await askYesNo({
    title: tpl('Delete {name}?', { name: gameTitle(slug) }),
    text: t('The game leaves UETranslator with its translations and its mod. UE4SS and other mods are kept. This cannot be undone.'),
    yes: t('Yes, delete'),
    danger: true,
  });
  if (!yes) return;
  // The backend still asks for the slug as confirmation, so a stray call deletes nothing.
  const r = await API.call('delete_game_profile', slug, slug);
  if (!r.ok) return toast(errText(r) || t('could not delete the profile'), true);
  await afterProfileChange();
  // AP20: each warning has a code; the English text is the fallback
  const warnings = (r.warning_items || []).map((w) => msgText(w.code, w.params, w.text)).join('; ');
  toast(warnings ? `${t('Game deleted.')} ${warnings}` : t('Game deleted.'));
}
