// uetl — tabs and menus.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ---------------------------------------------------------------- navigation
function setupNav() {
  document.querySelectorAll('.nav').forEach((btn) => {
    btn.addEventListener('click', () => showTab(btn.dataset.tab));
  });
  // A click outside an open menu closes it; picking an item closes it too.
  document.addEventListener('click', (event) => {
    const inside = event.target.closest('.menu-wrap') || event.target.closest('.side-lang');
    if (!inside || event.target.closest('.menu-item')) closeMenus();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') closeMenus();
  });
}

function showTab(tab) {
  if (!document.getElementById('tab-' + tab)) return;
  document.querySelectorAll('.nav').forEach((b) => b.classList.toggle('active', b.dataset.tab === tab));
  document.querySelectorAll('.tab').forEach((s) => s.classList.toggle('active', s.id === 'tab-' + tab));
  closeMenus();
  onTab(tab);
}

function toggleMenu(id, button) {
  const menu = $(id);
  if (!menu) return;
  const opening = menu.classList.contains('hidden');
  closeMenus();
  if (!opening) return;
  if (id === 'game-menu') renderGameMenu();
  menu.classList.remove('hidden');
  if (button) button.setAttribute('aria-expanded', 'true');
}

function closeMenus() {
  document.querySelectorAll('.menu').forEach((menu) => menu.classList.add('hidden'));
  document.querySelectorAll('[aria-haspopup="menu"]').forEach((b) => b.setAttribute('aria-expanded', 'false'));
  // The language menu is not a .menu: it had its own open state and stayed on screen (F16).
  const lang = $('lang-menu');
  if (lang) lang.classList.add('hidden');
  const langBtn = $('lang-btn');
  if (langBtn) langBtn.setAttribute('aria-expanded', 'false');
}

function onTab(tab) {
  const previous = STATE.tab;
  STATE.tab = tab;
  if (previous === 'ai' && tab !== 'ai') saveSettings(true);
  if (tab === 'home') refreshHome();
  if (tab === 'add') enterAddTab();
  if (tab === 'ai') {
    refreshSettingsIfEmpty();
    if (isOpusBackend()) refreshOpusModelStatus();
    else refreshModels(true);
    updateRestyleLabel();
  }
  if (tab === 'images') refreshImagesState();
  if (tab === 'entries') loadEntries(true);
  if (tab === 'diag') {
    if (!currentGame()) {
      // D4: the tools of a game need a game; say it instead of listing errors.
      $('checks').innerHTML = `<li class="hint">${esc(t('Add a game first.'))}</li>`;
      $('tail').textContent = '';
      refreshSwitches();
    } else {
      runChecks();
      loadTail('mod');
    }
  }
}

// If reading the settings failed at boot, the tab is empty: try again.
function refreshSettingsIfEmpty() {
  if (!$('api-batch').value || !$('api-url').value) {
    loadSettings().catch((err) => toast(tpl('could not load the settings: {error}', { error: err }), true));
  }
}
