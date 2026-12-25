// uetl — "Something wrong?" (easy mode, phase 6): help by symptom, in the player's language.
// Each answer uses the switches and buttons that already exist elsewhere (Tools, Images, Texts,
// the AI setup). A classic script: it shares the global scope with the others, in the order of
// index.html.

// ``show(h)`` hides a symptom that cannot happen in this game (h is the home_state answer).
const HELP_TOPICS = [
  { id: 'nothing', label: 'Nothing is translated' },
  { id: 'letters', label: 'Accented letters are missing (ç, õ, é)' },
  { id: 'menu', label: 'A menu or an option stopped working' },
  { id: 'clicks', label: 'The buttons do not react to clicks' },
  { id: 'images', label: 'A screen looks broken after translating pictures',
    show: (h) => Number((h.images || {}).textures || 0) > 0 },
  { id: 'crash', label: 'The game crashes or does not open' },
  { id: 'untranslated', label: 'Some texts stay in the original language' },
  { id: 'slow', label: 'The game stutters or the translation is slow' },
];

function helpHome() {
  const h = STATE.home;
  return h && h.ok && h.slug === currentGame() ? h : null;
}

function helpTopics(h) {
  return HELP_TOPICS.filter((topic) => !topic.show || (h && topic.show(h)));
}

async function openHelp(topic = '') {
  if (!currentGame()) return toast(t('Add a game first.'));
  STATE.help = { topic, fit: null };
  openModal('help-dialog');
  renderHelp();
  await refreshHelpState();
  if (topic === 'slow') await loadHelpFit();
  return undefined;
}

function closeHelp() {
  if (!STATE.help) return;
  STATE.help = null;
  closeModal('help-dialog');
}

function helpBack() {
  if (!STATE.help) return;
  STATE.help.topic = '';
  renderHelp();
}

async function helpPick(topic) {
  if (!STATE.help) return;
  STATE.help.topic = topic;
  renderHelp();
  if (topic === 'slow') await loadHelpFit();
}

// The answers read the game as it is now (installation, switches, counts).
async function refreshHelpState() {
  const r = await askForGame((slug) => API.call('home_state', slug));
  if (!r || !r.ok || !r.slug) return;
  STATE.home = r;
  setFixes({ combos: r.translate_combos !== false, fontfix: r.font_fallback === true });
  if (STATE.help) renderHelp();
}

// "Slow": with the AI, does its model fit the card? (the same text as the Translator tab)
async function loadHelpFit() {
  const h = helpHome();
  const tr = (h && h.translator) || {};
  if (!STATE.help || tr.backend !== 'ollama' || !tr.model) return;
  const fit = await API.call('model_fit', tr.model);
  if (!STATE.help) return;
  STATE.help.fit = fit && fit.ok ? fit : null;
  renderHelp();
}

function helpSwitchHtml(id, title, hint, fn) {
  return `<div class="switch-row">
    <div class="grow">
      <div class="switch-title">${esc(t(title))}</div>
      <div class="hint">${esc(t(hint))}</div>
    </div>
    <label class="switch" title="${esc(t(title))}">
      <input type="checkbox" id="${id}" onchange="${fn}(this.checked)" />
      <span class="switch-track" aria-hidden="true"></span>
    </label>
  </div>`;
}

function helpButton(label, fn, primary = false, disabled = false) {
  return `<button type="button" class="btn${primary ? ' primary' : ''}" onclick="${fn}"${disabled ? ' disabled' : ''}>${esc(label)}</button>`;
}

function helpLogsButton() {
  return helpButton(t('Open the logs'), 'helpOpenLogs()');
}

function helpImagesButton() {
  return helpButton(t('Open the Images tab'), 'helpOpenImages()');
}

function helpAnswerHtml(topic, h) {
  const tr = (h && h.translator) || {};
  const st = (h && h.stats) || {};
  const ins = (h && h.install) || {};
  switch (topic) {
    case 'nothing': {
      if (!h) return `<p class="hint">${esc(t('loading...'))}</p>`;
      // What the Overview marks: the same item, with the same button
      const marks = [installCheck(h), translatorCheck(h)].filter((c) => c.state === 'bad' || c.state === 'wait');
      if (marks.length) return `<ul class="home-checks help-checks">${marks.map(checkHtml).join('')}</ul>`;
      return `<p>${esc(t('Texts show up a few seconds after each screen opens. Text drawn inside pictures needs the Images tab.'))}</p>
        <div class="help-actions">${helpImagesButton()} ${helpLogsButton()}</div>`;
    }
    case 'letters':
      return helpSwitchHtml('help-fontfix', 'Use the engine font when letters go missing',
        "Turn this on if accented letters disappear from the translated text (for example, ç and õ in Portuguese). Text with Latin, Greek or Cyrillic letters then uses the engine's Roboto font, which changes how it looks. It applies to text written after you turn it on, even with the game open.",
        'setFontFallback');
    case 'menu':
      return helpSwitchHtml('help-combos', 'Translate drop-down list options',
        'Turn this off if a menu stops working after the translation (for example, a graphics option that does nothing). The options then stay in the original language. It changes even with the game open.',
        'setTranslateCombos');
    case 'clicks': {
      const modOn = !!ins.mod_enabled;
      return `<ol class="help-steps">
          <li><p>${esc(t('With the game open, go to another window and come back (Alt+Tab). If the buttons work after that, another window had taken the front while the game was opening. "Play translated", here or in the shortcut, avoids that.'))}</p></li>
          <li><p>${esc(t('Still nothing? Close the game, turn the translation off and open the game again. If it works now, the translation is the cause.'))}</p>
            ${helpButton(t('Turn the translation off'), "helpToggle('mod', 'off')", true, !modOn)}</li>
        </ol>
        <div class="help-actions">${helpButton(t('Turn everything back on'), 'helpAllOn()', false, modOn && !!ins.ue4ss)}</div>`;
    }
    case 'images':
      return `<p>${esc(t('A translated picture can hide or spoil something on a screen. Deleting the translated pictures brings back the original ones after the game restarts.'))}</p>
        <div class="help-actions">${helpButton(t('Delete translated images'), 'helpClearImages()', false)}</div>`;
    case 'crash': {
      const modOn = !!ins.mod_enabled;
      const loaderOn = !!ins.ue4ss;
      return `<p class="alert warn">${esc(t('Close the game before you change these.'))}</p>
        <ol class="help-steps">
          <li><p>${esc(t('Turn the translation off, then open the game again. If it works now, the translation is the cause.'))}</p>
            ${helpButton(t('Turn the translation off'), "helpToggle('mod', 'off')", true, !modOn)}</li>
          <li><p>${esc(t('Still crashing? Turn the mod loader off too. If the game works then, another mod is the cause; if it still crashes, the game itself is.'))}</p>
            ${helpButton(t('Turn the mod loader off'), "helpToggle('ue4ss', 'off')", false, !loaderOn)}</li>
        </ol>
        <div class="help-actions">${helpButton(t('Turn everything back on'), 'helpAllOn()', false, modOn && loaderOn)}</div>`;
    }
    case 'untranslated': {
      const parts = [];
      if (st.failed) {
        parts.push(`<p>${esc(tpl('{n} texts failed', { n: formatCount(st.failed) }))}</p>
          <div class="help-actions">${helpButton(t('Try again'), 'helpRetryFailed()', true)}</div>`);
      }
      const live = h && h.bridge && h.bridge.mode === 'translating';
      if (st.pending && !live && tr.ready) {
        parts.push(`<p>${esc(tpl('{n} waiting for translation', { n: formatCount(st.pending) }))}</p>
          <div class="help-actions">${helpButton(t('Translate the queue now'), 'helpTranslateQueue()', !st.failed)}</div>`);
      }
      return parts.length ? parts.join('')
        : `<p>${esc(t('Texts show up a few seconds after each screen opens. Text drawn inside pictures needs the Images tab.'))}</p>
          <div class="help-actions">${helpImagesButton()}</div>`;
    }
    case 'slow':
      if (tr.backend === 'ollama') {
        const fit = STATE.help && STATE.help.fit;
        const text = (fit && modelFitText(fit))
          || t('The AI shares the video card with the game. A lighter model leaves more of it to the game.');
        return `<p>${esc(text)}</p>
          <div class="help-actions">${helpButton(t('Pick a lighter model'), "helpRun(() => openAiSetup('home'))", true)}
            ${helpButton(t('Use Google for now'), 'helpRun(useGoogleNow)')}</div>`;
      }
      return `<p>${esc(t('This translator does not use the video card. The logs show what takes time.'))}</p>
        <div class="help-actions">${helpLogsButton()}</div>`;
    default:
      return '';
  }
}

function renderHelp() {
  const help = STATE.help;
  if (!help) return;
  const h = helpHome();
  const topic = HELP_TOPICS.find((item) => item.id === help.topic);
  $('help-back').classList.toggle('hidden', !topic);
  $('help-title').textContent = topic ? t(topic.label) : t('Something wrong?');
  $('help-body').innerHTML = topic
    ? helpAnswerHtml(topic.id, h)
    : `<p class="hint">${esc(t('Pick what you see. Each answer has the switch or the button that fixes it.'))}</p>
      <div class="help-topics">${helpTopics(h).map((item) =>
        `<button type="button" class="help-topic" data-topic="${esc(item.id)}" onclick="helpPick(this.dataset.topic)">${esc(t(item.label))}</button>`).join('')}</div>`;
  setFixes({});  // the switches just drawn show the profile
}

// A button that leads to another screen closes the help first.
async function helpRun(fn) {
  closeHelp();
  return fn();
}

// The logs are in Tools, which Simple hides: goAdvanced turns Advanced on first (7.4).
function helpOpenLogs() {
  closeHelp();
  goAdvanced('diag');
}

// Images is hidden in Simple too (Fase 9: the hint that names it has this button).
function helpOpenImages() {
  closeHelp();
  return goAdvanced('images');
}

async function helpToggle(what, state) {
  const r = await API.call('toggle', what, state, currentGame());
  const name = what === 'ue4ss' ? t('Mod loader (UE4SS)') : t('Translation mod');
  toast(r.ok ? `${name}: ${t(r.active ? 'on' : 'off')}` : errText(r), !r.ok);
  await refreshHelpState();
  refreshHome();
  return r;
}

async function helpAllOn() {
  const r = await helpToggle('ue4ss', 'on');
  if (r && r.ok) await helpToggle('mod', 'on');
}

async function helpClearImages() {
  await refreshImagesState();  // the count and the button state of the Images tab
  await clearImages();
  await refreshHelpState();
  refreshHome();
}

async function helpRetryFailed() {
  await retryFailed();
  await refreshHelpState();
  refreshHome();
}

async function helpTranslateQueue() {
  closeHelp();
  await translatePending();
}

function setupHelp() {
  const body = $('help-body');
  if (!body) return;
  // A button of an Overview item (Install, Set up, Download...) leads elsewhere: the help closes.
  body.addEventListener('click', (event) => {
    if (event.target && event.target.closest && event.target.closest('.home-check button')) closeHelp();
  });
}

document.addEventListener('keydown', (event) => {
  if (STATE.help && event.key === 'Escape' && !askResolve) {
    event.preventDefault();
    closeHelp();
  }
});
