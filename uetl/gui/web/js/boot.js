// uetl — the start of the page: init and the timers.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ------------------------------------------------------------------------ boot
// The tab the window opens on (easy mode 4.1): the Overview of the current game once there is one
// (or of the game that is open: the "Play translated" shortcut opens the window too); with no game
// yet, Add game.
function bootTab(hasGames, openSlug) {
  return hasGames || openSlug ? 'home' : 'add';
}

async function init() {
  setupNav();
  setupDrop();
  setupWindowDrop();
  setupLangPicker();
  setupRetranslateWizard();
  setupHelp();
  setupTranslatorPick();
  setupSettingsAutosave();
  // one step with a problem must not leave the whole UI empty
  const step = async (what, fn) => {
    try {
      await fn();
    } catch (err) {
      console.error('[uetl] ' + what + ':', err);
      toast(tpl('could not load {what}: {error}', { what: t(what), error: err }), true);
    }
  };
  await step('the game list', refreshGames);
  await step('the settings', loadSettings);
  // 7.1b: after both (it needs the game list and ui_mode_saved), once per config
  announceSimpleMode();
  await step('the translation backend', async () => {
    if (isOpusBackend()) return refreshOpusModelStatus();
    if (isGoogleBackend()) return undefined;
    await refreshOllamaState();
    return refreshModels(true);
  });
  let openSlug = '';
  try {
    // D3: whichever profile has its game open becomes the current one.
    const running = await API.call('list_processes');
    openSlug = (running && running.ok ? running.processes || [] : [])
      .map((p) => p.profile_slug)
      .find(Boolean) || '';
    if (openSlug && openSlug !== STATE.current) await useGame(openSlug, true);
  } catch (err) {
    openSlug = '';
  }
  const start = bootTab(STATE.games.length > 0, openSlug);
  if (start === 'home') await step('the overview', refreshHome);
  showTab(start);
  pollBridgeBadge();
  // The repeating reads, all started here (and by startPoll). home_state also asks the Ollama server and
  // the process list: every 3 s is enough. F11: it runs on every tab, so the wizard and the sidebar badge
  // see a game that opened meanwhile.
  // W14: the poller returns its reads, so startPoll's "one read at a time" holds for it too
  startPoll('status', () => Promise.all([
    STATE.tab === 'home' && $('home-details').open ? refreshStatus() : null,
    STATE.tab === 'images' ? refreshImagesState() : null,
  ]), 2000);
  startPoll('home', refreshHome, 3000);
  startPoll('ollama', () => {
    if (!isOpusBackend() && !isGoogleBackend()) return refreshOllamaState();
    return undefined;
  }, 20000);
}

let booted = false;
function bootOnce() {
  if (booted) return;
  booted = true;
  init().catch((err) => toast(tpl('failed to start: {error}', { error: err }), true));
}

window.addEventListener('pywebviewready', bootOnce);
window.addEventListener('unhandledrejection', (event) => {
  // Last resort (F18): say what broke and free the controls that may be mid-flight.
  const reason = event.reason;
  const message = (reason && reason.message) || String(reason || '');
  console.error('[uetl] unhandled error:', reason);
  toast(message || t('Something went wrong.'), true);
  launchGame.busy = false;
  if (STATE.rt) {
    STATE.rt.busy = false;
    rtUpdateNext();
  }
  refreshHome();
  if (STATE.settingsLoaded) updateRestyleLabel().catch(() => {});
});
window.addEventListener('DOMContentLoaded', () => {
  if (window.pywebview) setTimeout(bootOnce, 250);
  else bootOnce();
});
