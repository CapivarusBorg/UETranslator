// uetl — Simple / Advanced (easy mode, phase 7): one interface, two levels of view.
// Simple hides what a player does not need (the CSS rule body[data-mode="simple"] .adv); Advanced
// shows everything there is. Nothing is drawn twice: the mode only hides. The choice is saved at
// once (set_settings ui_mode) and kept for the next openings.
// A classic script: it shares the global scope with the others, in the order of index.html.

// The tabs only the Advanced mode shows (their sidebar buttons carry .adv).
const ADVANCED_TABS = ['entries', 'images', 'ai', 'diag'];

// Until get_settings answers, the window is in Simple (everyone starts there).
function isSimpleMode() {
  return STATE.uiMode !== 'advanced';
}

// Draws the mode: the body attribute the CSS reads and the switch of the sidebar. A tab Simple
// hides that is open goes back to the Overview (or to Add game, with no game yet).
function applyUiMode(mode) {
  STATE.uiMode = mode === 'advanced' ? 'advanced' : 'simple';
  document.body.dataset.mode = STATE.uiMode;
  ['simple', 'advanced'].forEach((name) => {
    const button = $('mode-' + name);
    button.classList.toggle('active', name === STATE.uiMode);
    button.setAttribute('aria-pressed', name === STATE.uiMode ? 'true' : 'false');
  });
  if (STATE.uiMode === 'simple' && ADVANCED_TABS.includes(STATE.tab)) showTab(currentGame() ? 'home' : 'add');
}

// The mode of the saved settings, read once (the first get_settings answer). After that the window
// is the one that changes it, and saves it right away.
function loadUiMode(r) {
  if (STATE.uiMode) return;
  STATE.uiModeSaved = r.ui_mode_saved !== false;
  applyUiMode(r.ui_mode);
}

// The switch of the sidebar: draws the mode now and saves it. True when it was saved.
async function setUiMode(mode) {
  if (mode !== 'simple' && mode !== 'advanced') return false;
  applyUiMode(mode);
  hideModeNotice();  // it pointed at this switch
  const r = await API.call('set_settings', { ui_mode: mode });
  if (!r || !r.ok) {
    toast(errText(r) || t('could not save'), true);
    return false;
  }
  STATE.uiModeSaved = true;
  return true;
}

// Easy mode 7.4: a Simple screen that leads to a tab Simple hides turns the Advanced mode on first
// (saved, and said in a toast). In Advanced it just opens the tab.
async function goAdvanced(tab) {
  if (!isSimpleMode()) return showTab(tab);
  const saved = setUiMode('advanced');  // the mode is drawn before the tab opens
  showTab(tab);
  if (await saved) toast(t('Advanced mode is on: every option is visible now.'));
  return undefined;
}

// Easy mode 7.1b: a config from before the modes (no ui_mode) opens in Simple, and whoever already
// has a game is told once where the other tabs went. The mode is saved right away, with or without
// a game, so this happens once per config.
async function announceSimpleMode() {
  if (STATE.uiModeSaved !== false) return;
  STATE.uiModeSaved = true;
  if (STATE.games.length) $('mode-notice').classList.remove('hidden');
  try {
    await API.call('set_settings', { ui_mode: STATE.uiMode || 'simple' });
  } catch (err) {
    /* not saved: the next opening says it again */
  }
}

function hideModeNotice() {
  $('mode-notice').classList.add('hidden');
}

// ------------------------------------------------------- the choice of translator
// Easy mode 7.5: where the player changes the translator. Advanced: the Translator tab. Simple: a
// small choice of three, each with what it means.
function openTranslatorChoice() {
  if (!isSimpleMode()) return showTab('ai');
  STATE.translatorPick = { busy: false };
  openModal('translator-pick');
  renderTranslatorPick();
  return undefined;
}

function closeTranslatorPick() {
  if (!STATE.translatorPick) return;
  STATE.translatorPick = null;
  closeModal('translator-pick');
}

// The pair the choice is about: the game being added (Add game, step 2: it is not in uetl yet) or
// the current game.
function translatorPickPair() {
  if (STATE.tab === 'add' && STATE.addStep === 'review' && STATE.add) {
    return { source: STATE.addSource || 'ja', target: STATE.addTarget || '', adding: true };
  }
  const game = STATE.games.find((g) => g.slug === currentGame());
  return game ? { source: game.source_lang || 'ja', target: game.lang || 'en', adding: false } : null;
}

function translatorPickOffline(pair) {
  return pair ? STATE.offlinePairs.find((item) => item.source === pair.source && item.target === pair.target) : null;
}

// The pair a game being added moves to with the offline translator, which has models for a few
// pairs only. A pair it can do stays. Otherwise the source stays when it has a model and the target
// is the first of the window language, English and PICKER_ORDER that it has (Japanese, Chinese and
// Korean go to English; English goes to the window language, else to Japanese). A source without
// any model becomes Japanese → English. Null when there is no offline pair at all.
function offlinePairFor(source, target) {
  const pairs = STATE.offlinePairs;
  if (pairs.some((item) => item.source === source && item.target === target)) return { source, target };
  const from = pairs.some((item) => item.source === source) ? source : 'ja';
  const targets = orderedCodes(pairs.filter((item) => item.source === from).map((item) => item.target));
  if (targets.length) return { source: from, target: preferredTarget(targets, []) };
  return pairs.length ? { source: pairs[0].source, target: pairs[0].target } : null;
}

// What the offline option of the choice is about: the pair it would translate and that pair's
// model. A game being added moves to a pair it can do (offlinePairFor); the current game keeps
// its saved pair, so the option is there only when that pair has a model.
function translatorPickOfflineTarget(pair) {
  if (!pair) return null;
  const to = pair.adding ? offlinePairFor(pair.source, pair.target) : pair;
  const model = to ? translatorPickOffline(to) : null;
  if (!model) return null;
  return { to, model, moves: to.source !== pair.source || to.target !== pair.target };
}

// "Japanese, Chinese, Korean → English; English → Japanese, Chinese": the pairs of the offline
// translator, the sources with the same targets together.
function offlinePairsText() {
  const targetsOf = {};
  STATE.offlinePairs.forEach((item) => { (targetsOf[item.source] = targetsOf[item.source] || []).push(item.target); });
  const groups = new Map();
  orderedCodes(Object.keys(targetsOf)).forEach((source) => {
    const key = orderedCodes(targetsOf[source]).join(' ');
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(source);
  });
  const names = (codes) => codes.map(localLanguageName).join(', ');
  return [...groups].map(([key, sources]) => `${names(sources)} → ${names(key.split(' '))}`).join('; ');
}

function renderTranslatorPick() {
  const pick = STATE.translatorPick;
  if (!pick) return;
  const pair = translatorPickPair();
  const offline = translatorPickOfflineTarget(pair);
  const backend = $('api-backend').value;
  const option = (id, text, warn = '') => `<button type="button" class="tp-option${backend === id ? ' selected' : ''}"
      data-backend="${id}" onclick="pickTranslator(this.dataset.backend)"${pick.busy ? ' disabled' : ''}>
      <span class="tp-name">${esc(t(BACKEND_NAMES[id]))}${backend === id ? ` <span class="pill on">${esc(t('in use'))}</span>` : ''}</span>
      ${warn ? `<span class="tp-warn">${esc(warn)}</span>` : ''}
      <span class="tp-text">${esc(text)}</span>
    </button>`;
  const options = [option('google', t('Works right away. The game text is sent to Google.'))];
  // It always says how few languages it has, and the pair a game being added moves to; the size
  // is the one of the model of the pair it would translate.
  if (offline) {
    const warn = [tpl('Only a few languages: {pairs}.', { pairs: offlinePairsText() })];
    if (offline.moves) {
      warn.push(tpl('Choosing it changes this game to {offline}.', {
        offline: `${localLanguageName(offline.to.source)} → ${localLanguageName(offline.to.target)}`,
      }));
    }
    options.push(option('opus_mt', `${t('Private; it runs on this PC.')} ${offline.model.installed
      ? t('The offline model for this pair is already downloaded.')
      : tpl('The offline model for this pair is downloaded once ({size}).', { size: formatMb(offline.model.size_bytes) })}`,
    warn.join(' ')));
  }
  options.push(option('ollama', t('Best quality and private. Needs a good video card.')));
  $('tp-sub').textContent = pair && pair.target ? `${nativeLabel(pair.source)} → ${nativeLabel(pair.target)}` : '';
  $('tp-body').innerHTML = options.join('');
}

// Google and the offline translator are saved here; the AI is set by the last button of its own
// setup (nothing changes before it). The offline model of the current game downloads right here;
// for a game being added, after it is installed (its Overview offers it). A game being added moves
// to a pair the offline translator can do; another translator later brings its pair back
// (renderAddLanguages).
async function pickTranslator(backend) {
  const pick = STATE.translatorPick;
  if (!pick || pick.busy) return undefined;
  const pair = translatorPickPair();
  if (backend === 'ollama') {
    closeTranslatorPick();
    return openAiSetup(pair && pair.adding ? 'add' : 'home');
  }
  if (backend !== 'google' && backend !== 'opus_mt') return undefined;
  const offline = backend === 'opus_mt' ? translatorPickOfflineTarget(pair) : null;
  if (backend === 'opus_mt' && !offline) return undefined;
  if ($('api-backend').value !== backend) {
    pick.busy = true;
    renderTranslatorPick();
    let r;
    try {
      r = await API.call('set_settings', { backend });
    } finally {
      pick.busy = false;
    }
    if (!r || !r.ok) {
      renderTranslatorPick();
      return toast(errText(r) || t('could not save'), true);
    }
    // The form of the Translator tab saves itself: it has to hold the new translator first.
    await loadSettings();
  }
  closeTranslatorPick();
  if (pair && pair.adding) {
    if (offline && offline.moves) {
      STATE.addOfflineMove = { from: { source: pair.source, target: pair.target }, to: offline.to };
      STATE.addSource = offline.to.source;
      STATE.addTarget = offline.to.target;
      toast(`${nativeLabel(offline.to.source)} → ${nativeLabel(offline.to.target)}`);
    }
    renderAddLanguages();
    return undefined;
  }
  if (offline && !offline.model.installed) await downloadOpusModel();
  return refreshHome();
}

function setupTranslatorPick() {
  document.addEventListener('keydown', (event) => {
    if (STATE.translatorPick && event.key === 'Escape' && !askResolve) {
      event.preventDefault();
      closeTranslatorPick();
    }
  });
}
