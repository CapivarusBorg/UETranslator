// uetl — the Add game tab.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ------------------------------------------------------------- install a game
function setupDrop() {
  const drop = $('drop');
  ['dragenter', 'dragover'].forEach((ev) =>
    drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('hot'); }));
  ['dragleave', 'dragend'].forEach((ev) =>
    drop.addEventListener(ev, () => drop.classList.remove('hot')));
  drop.addEventListener('drop', async (e) => {
    e.preventDefault();
    drop.classList.remove('hot');
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    let path = file && (file.pywebviewFullPath || file.path);
    if (!path) {
      const raw = e.dataTransfer.getData('text/plain') || e.dataTransfer.getData('text/uri-list') || '';
      if (raw) {
        path = decodeURI(raw.split('\n')[0]).replace('file:///', '').replace(/\//g, '\\');
      }
    }
    if (!path) {
      if (window.pywebview) {
        // in the app the path comes from Python (the DOM drop event) right after
        expectDropPath();
      } else {
        // a browser never tells the path of a dropped file: let them choose it
        await pickPath('file');
      }
      return;
    }
    await detectPath(path);
  });
  // the backend calls this when it gets the real path of a file dropped on the window
  window.uetlDropPaths = async (paths) => {
    clearTimeout(STATE.dropTimer);
    STATE.dropTimer = null;
    const path = (paths || [])[0];
    if (!path) return;
    if (STATE.tab !== 'add') showTab('add');
    await detectPath(path);
  };
}

// Dropping a game anywhere in the window works like dropping it on the zone.
function setupWindowDrop() {
  const drop = $('drop');
  document.addEventListener('dragover', (e) => {
    if (!drop.contains(e.target)) e.preventDefault();
  });
  document.addEventListener('drop', (e) => {
    if (drop.contains(e.target)) return;
    e.preventDefault();
    drop.dispatchEvent(new DragEvent('drop', { dataTransfer: e.dataTransfer, bubbles: false, cancelable: true }));
  });
}

function expectDropPath() {
  clearTimeout(STATE.dropTimer);
  STATE.dropTimer = setTimeout(() => {
    STATE.dropTimer = null;
    toast(t('could not read the dropped path — use "Browse .exe" instead'), true);
  }, 2000);
}

// --dev in a plain browser has no window, so there is no file dialog.
function devPickHint() {
  toast(t('Choosing a file only works in the app window, not in the browser. Pick the game in the Open right now list, or start UETranslator without --dev.'), true);
}

async function pickPath(kind) {
  const r = await API.call('pick_path', kind);
  if (!r.ok) {
    if (errText(r)) toast(errText(r), true);
    return;
  }
  if (r.cancelled) return;
  if (r.supported === false) return devPickHint();
  if (r.path) await detectPath(r.path);
}

// Add game is a three-step wizard: pick the game, check what uetl found and
// choose the languages, then install. STATE.add keeps the detect() result.
const ADD_STEPS = ['pick', 'review', 'install'];

function showAddStep(step) {
  STATE.addStep = step;
  ADD_STEPS.forEach((name) => $('add-' + name).classList.toggle('hidden', name !== step));
  const at = ADD_STEPS.indexOf(step);
  document.querySelectorAll('#tab-add .steps li').forEach((li) => {
    const index = ADD_STEPS.indexOf(li.dataset.step);
    li.classList.toggle('done', index < at);
    li.classList.toggle('current', index === at);
    if (index === at) li.setAttribute('aria-current', 'step');
    else li.removeAttribute('aria-current');
  });
  if (step === 'pick') {
    refreshRunningGames();
    renderMyGames();
  }
}

// Start screen list: the games already added, with the two things people
// open uetl for — play one translated, or go to its overview.
function renderMyGames() {
  const games = STATE.games || [];
  $('my-games').classList.toggle('hidden', !games.length);
  $('my-games-list').innerHTML = games.map((g) => `
    <div class="running-item">
      <div class="grow">
        <strong>${esc(gameTitle(g))}</strong>
        <div class="hint my-game-meta">${pairFlagsHtml(g)}</div>
      </div>
      <button class="btn" data-slug="${esc(g.slug)}" onclick="pickGame(this.dataset.slug)">${esc(t('Overview'))}</button>
      <button class="btn primary" data-slug="${esc(g.slug)}" onclick="playFromStart(this.dataset.slug)">${esc(t('Play translated'))}</button>
    </div>`).join('');
}

async function playFromStart(slug) {
  if (slug !== STATE.current) await useGame(slug);
  await launchGame(slug);
  showTab('home');
}

// Called when the Add game tab opens: a finished install starts over, once its result was seen.
function enterAddTab() {
  if (STATE.addStep === 'install' && STATE.addResultUnseen) {
    // W11: it ended while another tab was open; show it now, start over the next time
    STATE.addResultUnseen = false;
    showAddStep('install');
  } else if (STATE.addStep === 'install' && !STATE.addBusy) {
    STATE.add = null;
    showAddStep('pick');
  } else {
    // The translator or the experimental languages (Tools) may have changed since the pair was shown.
    if (STATE.addStep === 'review' && STATE.add) renderAddLanguages();
    showAddStep(STATE.addStep || 'pick');
  }
}

async function detectPath(path) {
  const r = await API.call('detect', path);
  if (!r.ok) return toast(errText(r) || t('That is not a game UETranslator recognizes.'), true);
  STATE.detectedPath = path;
  STATE.add = r;
  STATE.addRisk = false;
  if (STATE.tab !== 'add') showTab('add');

  $('add-project').textContent = r.project || r.suggested_name;
  $('add-exe').textContent = r.exe;
  $('d-exe').textContent = r.exe;
  $('d-project').textContent = r.project;
  $('d-engine').textContent = r.engine || t('not detected');
  $('d-ue4ss').textContent = t(r.ue4ss ? 'installed' : 'not installed');
  $('d-mod').textContent = t(r.mod_installed ? 'installed' : 'not installed');
  // 4.2: the title is what the player keeps there (a new game starts with the project name)
  $('profile-name').value = r.suggested_title || r.known || r.suggested_name;

  STATE.addSource = Object.keys(STATE.sourceLanguages).includes(r.source_lang) ? r.source_lang : 'ja';
  // A game already in uetl keeps its saved language, even when the current translator cannot do
  // that pair or it is an experimental language that is off now: reinstalling must not change it.
  STATE.addSavedTarget = r.lang || '';
  STATE.addTarget = r.lang || '';
  STATE.addOfflineMove = null;
  renderAddLanguages();
  showAddStep('review');
}

// The pair of Add game is chosen in the same picker as the overview's (openAddLangPicker). Target
// choices depend on the source and on the translator: the offline one only has models for a few pairs.
function renderAddLanguages() {
  // The pair the offline translator moved the game to (pickTranslator) goes back to the one the
  // player had once another translator is chosen, unless the player changed it meanwhile.
  const move = STATE.addOfflineMove;
  if (move && !isOpusBackend()) {
    if (STATE.addSource === move.to.source && STATE.addTarget === move.to.target) {
      STATE.addSource = move.from.source;
      STATE.addTarget = move.from.target;
    }
    STATE.addOfflineMove = null;
  }
  const source = STATE.addSource || 'ja';
  const ui = uiLanguage();
  const targets = orderedCodes(targetsForSource(source, STATE.addSavedTarget));
  const pick = preferredTarget(targets, [STATE.addTarget, STATE.addSavedTarget]);
  STATE.addTarget = pick;
  $('add-pair').innerHTML = pick
    ? pairHtml({ source_lang: source, lang: pick }) + `<span class="pair-change">${esc(t('change'))}</span>`
    : esc(t('Choose a language to translate to.'));

  const notes = [];
  if (isOpusBackend()) {
    const pair = STATE.offlinePairs.find((item) => item.source === source && item.target === pick);
    if (!pair && pick) {
      notes.push(t('The offline translator cannot do this pair. Choose another translator below before you play.'));
    } else if (pair) {
      notes.push(pair.installed
        ? t('The offline model for this pair is already downloaded.')
        : tpl('The offline model for this pair is downloaded once ({size}).', { size: formatMb(pair.size_bytes) }));
    }
    if (!targets.includes(ui) && ui !== source) {
      notes.push(t('The offline translator only has a few languages. To get more, choose another translator below.'));
    }
  } else if (isExperimentalLanguage(pick)) {
    notes.push(t('This is an experimental language: only Google and the AI on your PC translate into it, and the game font may not have all of its letters.'));
  }
  $('add-lang-note').textContent = notes.join(' ');
  $('add-translator').textContent = addTranslatorText();
  renderAddAlerts();
}

// The translator the new game will use, in one line: the first-run default is Google, and the
// player should know before installing that the game text goes to Google.
function addTranslatorText() {
  if (isGoogleBackend()) return t('Google Translate. Works right away; the game text is sent to Google.');
  if (isOpusBackend()) return t('Offline translator. Private; it runs on this PC.');
  const model = $('api-model').value.trim();
  return model
    ? tpl('AI on your PC ({model}). Private; it runs on this PC.', { model: shortModelName(model) })
    : t('AI on your PC. No model chosen yet.');
}

function addAlert(kind, title, body, extra = '') {
  return `<div class="alert ${kind}">
    <div class="alert-title">${esc(title)}</div>
    ${body ? `<div class="alert-body">${esc(body)}</div>` : ''}
    ${extra}
  </div>`;
}

function renderAddAlerts() {
  const r = STATE.add;
  if (!r) return;
  const alerts = [];
  if (r.anticheat) {
    const box = `<label class="alert-check">
      <input type="checkbox" ${STATE.addRisk ? 'checked' : ''} onchange="STATE.addRisk = this.checked; renderAddAlerts()">
      <span>${esc(t('I understand. I only play this game offline, or I accept the risk.'))}</span>
    </label>`;
    alerts.push(addAlert('danger',
      tpl('This game uses {name}', { name: r.anticheat }),
      t('Anti-cheat systems can see mods. In online games this can get your account banned. Use UETranslator only in single-player games.'),
      box));
  }
  if (r.running) {
    const again = `<button class="btn small" onclick="detectPath(STATE.detectedPath)">${esc(t('Check again'))}</button>`;
    alerts.push(addAlert('warn', t('The game is open'), t('Close the game before you install. Then click "Check again".'), again));
  }
  if (r.known) {
    alerts.push(addAlert('info',
      tpl('This game is already in UETranslator as "{name}"', { name: r.title || r.known }),
      t('Installing again updates the mod. The translations you already have are kept.')));
  }
  if (r.launcher) {
    alerts.push(addAlert('info',
      t('You picked a launcher'),
      t('That is fine: UETranslator found the real game and puts the translation there.')));
  }
  $('add-alerts').innerHTML = alerts.join('');

  let why = '';
  if (r.running) why = t('Close the game first.');
  else if (r.anticheat && !STATE.addRisk) why = t('Confirm the anti-cheat warning first.');
  else if (!STATE.addTarget) why = t('Choose a language to translate to.');
  $('btn-install').disabled = !!why || !!STATE.addBusy;
  $('add-install-why').textContent = why;
}

// The result screen of an install. W16: it is kept as a function that writes the texts, so a new
// window language draws it again (STATE.addResult).
function showAddResult(draw) {
  STATE.addResult = draw;
  draw();
}

function renderAddResult(state, title, sub, actions) {
  $('add-result-icon').className = 'add-result-icon ' + state;
  $('add-result-icon').innerHTML = state === 'wait'
    ? '<span class="spinner" aria-hidden="true"></span>'
    : (CHECK_ICONS[state] || '');
  $('add-result-title').textContent = title;
  $('add-result-sub').textContent = sub;
  $('add-result-actions').innerHTML = actions;
}

async function doInstall() {
  if (!STATE.detectedPath || !STATE.add) return toast(t('Choose a game first.'), true);
  // Easy mode 7.6: in Simple the button is "Install and play"; the mode it was clicked in decides.
  const play = isSimpleMode();
  const name = $('profile-name').value.trim();
  const source = STATE.addSource;
  const target = STATE.addTarget;
  STATE.addBusy = true;
  STATE.installLog = null;
  $('install-log').textContent = '';
  $('add-log-wrap').open = false;
  $('add-log-wrap').classList.add('hidden');
  showAddStep('install');
  STATE.addResultUnseen = false;
  showAddResult(() => renderAddResult('wait', t('Installing the translation…'),
    t('The first time, UETranslator downloads the mod loader (UE4SS). This can take a minute.'), ''));
  let r;
  try {
    r = await API.call('install_game', STATE.detectedPath, name, source, target);
  } catch (err) {
    r = { ok: false, error: String(err) };
  } finally {
    STATE.addBusy = false;
  }
  STATE.installLog = r;
  $('add-log-wrap').classList.toggle('hidden', !renderInstallLog());
  // W11: an install that ends with another tab open says so, and its result waits in the tab
  const away = STATE.tab !== 'add';
  const shownName = name || (STATE.add && (STATE.add.suggested_title || STATE.add.known || STATE.add.suggested_name)) || '';
  if (!r.ok) {
    $('add-log-wrap').open = true;
    showAddResult(() => renderAddResult('bad', t('The installation did not finish'),
      t('Close the game, check your connection and try again. The installer output is below.'),
      `<button class="btn primary" onclick="doInstall()">${esc(t('Try again'))}</button>
       <button class="btn" onclick="showAddStep('review')">${esc(t('Back'))}</button>`));
    if (away) {
      STATE.addResultUnseen = true;
      toast(tpl('The installation of {name} did not finish. Open Add game to see the installer output.',
        { name: shownName }), true);
    }
    return;
  }
  STATE.addSlug = r.slug;
  STATE.home = null;
  await refreshGames();
  if (play) return installThenPlay(r.slug);
  showAddResult(() => renderAddResult('ok', tpl('{name} is ready', { name: r.title || r.slug }),
    t('Next: open the game with "Play translated" on the overview. Texts show up translated a few seconds after each screen opens.'),
    `<button class="btn primary huge" onclick="finishAdd()">${esc(t('Go to the overview'))}</button>
     <button class="btn" onclick="shortcutFor(STATE.addSlug)">${esc(t('Create "Play translated" shortcut'))}</button>`));
  if (away) {
    STATE.addResultUnseen = true;
    toast(tpl('{name} is ready', { name: r.title || r.slug }));
  }
}

// Easy mode 7.6: "Install and play" opens the game right after a good install and shows its
// Overview. When the Overview still marks something (an AI not set up yet, an offline model to
// download), it shows that instead of opening a game that would not be translated.
// The installer output of Add game, from the last answer (Fase 8: redrawn when the language changes).
function renderInstallLog() {
  const text = installLogText(STATE.installLog);
  if (STATE.installLog) $('install-log').textContent = text;
  return text;
}

async function installThenPlay(slug) {
  STATE.add = null;
  STATE.detectedPath = '';
  showAddStep('pick');
  if (slug !== STATE.current) await useGame(slug, true);
  showTab('home');
  let h = null;
  try {
    h = await API.call('home_state', slug);
  } catch (err) {
    h = null;
  }
  if (canPlayNow(h)) return launchGame(slug);
  toast(t('Translation installed in the game.'));
  return undefined;
}

function finishAdd() {
  STATE.add = null;
  STATE.detectedPath = '';
  showAddStep('pick');
  showTab('home');
}

async function doShortcut() { await shortcutFor(currentGame()); }

async function shortcutFor(slug) {
  if (!slug) return toast(t('no game selected'), true);
  // Fase 8: the shortcut is named in the window's language
  const r = await API.call('create_shortcut', slug, t('Play translated'), t('Play with automatic translation (UETranslator)'));
  if (!r.ok) return toast(errText(r), true);
  toast(tpl('Shortcut created: {path}', { path: r.path }));
}

// Unreal games open right now that have no profile yet: one click fills the
// form below, so nobody has to hunt for the executable of a running game.
async function refreshRunningGames() {
  let rows = [];
  try {
    const r = await API.call('list_processes');
    rows = r && r.ok ? (r.processes || []).filter((p) => !p.profile_slug) : [];
  } catch (err) {
    rows = [];
  }
  STATE.procRows = rows;
  $('running-games').classList.toggle('hidden', !rows.length);
  $('running-games-list').innerHTML = rows.map((p, i) => `
    <div class="running-item">
      <div class="grow">
        <strong>${esc(p.project || p.name)}</strong>
        <div class="hint">${esc(p.exe)}</div>
      </div>
      ${p.anticheat ? `<span class="badge bad">${esc(p.anticheat)}</span>` : ''}
      <button class="btn" onclick="detectPath(STATE.procRows[${i}].exe)">${esc(t('Use this game'))}</button>
    </div>`).join('');
}
