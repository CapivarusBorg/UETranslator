// uetl — the interface language: menu and the redraw when it changes.
// A classic script: it shares the global scope with the others, in the order of index.html.

function renderLangMenu() {
  const i18n = window.UETL_I18N;
  const menu = $('lang-menu');
  if (!i18n || !menu) return;
  const active = i18n.current();
  menu.innerHTML = i18n.LANGS.map((lang) => `
    <button class="lang-item${lang.code === active ? ' current' : ''}" data-code="${esc(lang.code)}"
            onclick="pickUiLanguage(this.dataset.code)">
      ${flagSvg(lang.flag)}
      <span>${esc(lang.native)}</span>
    </button>`).join('');
  const current = i18n.LANGS.find((lang) => lang.code === active) || i18n.LANGS[0];
  $('lang-btn-name').textContent = current.native;
  $('lang-btn-flag').innerHTML = flagSvg(current.flag);
  $('lang-btn').setAttribute('aria-expanded', menu.classList.contains('hidden') ? 'false' : 'true');
}

function toggleLangMenu() {
  const menu = $('lang-menu');
  if (!menu) return;
  renderLangMenu();
  menu.classList.toggle('hidden');
  $('lang-btn').setAttribute('aria-expanded', menu.classList.contains('hidden') ? 'false' : 'true');
}

async function pickUiLanguage(code) {
  $('lang-menu').classList.add('hidden');
  $('lang-btn').setAttribute('aria-expanded', 'false');
  if (window.UETL_I18N) window.UETL_I18N.set(code);
  renderLangMenu();
  const r = await API.call('set_settings', { ui_lang: code });
  if (r && r.ok === false) toast(errText(r), true);
}

document.addEventListener('uetl:language', () => {
  // Labels built in JavaScript are not part of the static HTML pass.
  renderLangMenu();
  renderBridgeBadge(STATE.bridgeMode, STATE.current);
  // Show the localized label right away; the API call below adds the count.
  if (typeof renderOllamaState === 'function') renderOllamaState();
  if (STATE.settingsLoaded) {
    renderTranslationBackend();
    renderSuggestedModels();
  }
  if (typeof renderGameSwitcher === 'function') renderGameSwitcher();
  if (typeof renderGameMenu === 'function') renderGameMenu();
  if (typeof renderMyGames === 'function') renderMyGames();
  if (typeof renderExperimentalSwitch === 'function') renderExperimentalSwitch();
  // The pair of Add game shows language names in the window's language.
  if (STATE.add && STATE.addStep === 'review' && typeof renderAddLanguages === 'function') renderAddLanguages();
  if (typeof renderHome === 'function' && STATE.home) renderHome(STATE.home);
  if (typeof updateRestyleLabel === 'function') updateRestyleLabel();
  if (typeof renderEntryCounts === 'function') renderEntryCounts();
  // Tables and cards built from the last answer have to be rebuilt in the new language (F16).
  if (STATE.opusStatus && typeof renderOpusModelStatus === 'function') renderOpusModelStatus(STATE.opusStatus);
  // W16: the rest of what is built from an answer, from the last one (no new read)
  if (typeof renderStyleGame === 'function') renderStyleGame();
  if (typeof renderInstalledCount === 'function') renderInstalledCount();
  if (typeof renderModelFit === 'function') renderModelFit();
  if (STATE.aiSetup && typeof renderAiSetup === 'function') renderAiSetup();
  if (STATE.help && typeof renderHelp === 'function') renderHelp();
  if (STATE.translatorPick && typeof renderTranslatorPick === 'function') renderTranslatorPick();
  // Fase 8: the log boxes, from the last answer
  if (typeof renderStatusLog === 'function') renderStatusLog();
  if (typeof renderInstallLog === 'function') renderInstallLog();
  if (typeof renderImagesLog === 'function') renderImagesLog();
  if (STATE.checks && typeof renderChecks === 'function') renderChecks(STATE.checks);
  if (STATE.ue4ss && typeof renderUe4ss === 'function') renderUe4ss(STATE.ue4ss);  // C22
  if (STATE.addResult && STATE.addStep === 'install') STATE.addResult();
  // The table is rebuilt from the backend; loadEntries saves a row typed and not saved yet before that.
  if (STATE.tab === 'entries') loadEntries(true);  // W1: it saves the rows typed and not saved first
  if (STATE.tab === 'images') refreshImagesState();
});
