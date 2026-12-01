// uetl — the game switcher and the bridge badge of the sidebar.
// A classic script: it shares the global scope with the others, in the order of index.html.

function renderBridgeBadge(mode, current) {
  const wrap = $('current-game-bridge');
  const dot = $('current-game-dot');
  const label = $('current-game-mode');
  if (!wrap || !dot || !label) return;
  wrap.classList.toggle('hidden', !current);
  if (!current) return;
  if (mode === 'translating') {
    wrap.className = 'game-bridge on';
    dot.className = 'status-dot ok';
    label.textContent = t('translating');
  } else if (mode) {
    wrap.className = 'game-bridge collect';
    dot.className = 'status-dot wait';
    label.textContent = t('collecting');
  } else if (STATE.gameOpen) {
    wrap.className = 'game-bridge collect';
    dot.className = 'status-dot';
    label.textContent = t('game open');
  } else {
    wrap.className = 'game-bridge off';
    dot.className = 'status-dot';
    label.textContent = t('stopped');
  }
  wrap.title = STATE.gameOpen && !mode ? t('open, not translated') : label.textContent;
}

async function refreshBridgeBadge() {
  try {
    const r = await API.call('bridge_state');
    if (!r || !r.ok) return;
    STATE.bridgeMode = (r.active || {})[STATE.current] || '';
    renderBridgeBadge(STATE.bridgeMode, STATE.current);
  } catch (err) {
    /* the sidebar badge is informational; a failed poll must stay silent */
  }
}

function pollBridgeBadge() {
  startPoll('bridge-badge', refreshBridgeBadge, 3000);
}

// ---------------------------------------------------------------------- games
async function refreshGames() {
  const r = await API.call('list_games');
  if (!r.ok) return toast(errText(r) || t('could not load the game list'), true);
  STATE.games = r.games || [];
  STATE.languages = r.languages || {};
  STATE.sourceLanguages = r.source_languages || {};
  STATE.experimentalLanguages = r.experimental || {};
  STATE.experimentalOn = !!r.experimental_on;
  STATE.nativeNames = r.native_names || {};
  STATE.offlinePairs = r.offline_pairs || [];
  // Without a saved choice the API acts on the first profile; show that one.
  const known = STATE.games.some((g) => g.slug === r.current);
  STATE.current = known ? r.current : (STATE.games[0] ? STATE.games[0].slug : null);
  // The style box shows one game; after a switch/add/delete it belongs to another game.
  if (STATE.settingsLoaded && STATE.styleGame !== STATE.current) await reloadGameStyle();
  renderGameSwitcher();
  renderMyGames();
  renderExperimentalSwitch();
  renderBridgeBadge(STATE.bridgeMode, STATE.current);
  refreshBridgeBadge();
  if (STATE.settingsLoaded) renderTranslationBackend();
}

function pairFlagsHtml(game) {
  const source = game.source_lang || 'ja';
  const target = game.lang || 'en';
  return `<span class="pair-flags" title="${esc(nativeLabel(source))} → ${esc(nativeLabel(target))}">`
    + `${flagSvg(source)}<span aria-hidden="true">→</span>${flagSvg(target)}</span>`;
}

// Easy mode 4.2: the name the player gave a game ("Hollow Tale"), else its slug (a profile saved
// before titles). Takes a game row of list_games or a slug.
function gameTitle(game) {
  const row = typeof game === 'string' ? STATE.games.find((g) => g.slug === game) : game;
  if (row && row.title) return row.title;
  return (row && row.slug) || (typeof game === 'string' ? game : '') || '';
}

// Sidebar card: the game every "This game" section acts on.
function renderGameSwitcher() {
  const game = STATE.games.find((g) => g.slug === STATE.current);
  $('current-game-name').textContent = game ? gameTitle(game) : t('No game yet');
  $('current-game-pair').innerHTML = game ? pairFlagsHtml(game) : '';
  document.querySelectorAll('.nav[data-needs-game]').forEach((btn) => { btn.disabled = !game; });
}

function renderGameMenu() {
  const games = STATE.games.map((g) => {
    // F20: the row carries the state of the game; the menu shows the counts and says the rest in the tooltip.
    const counts = g.total ? ` · ${formatCount(g.translated)}/${formatCount(g.total)}` : '';
    const state = [];
    if (!g.installed) state.push(t('not installed'));
    else if (!g.ue4ss) state.push(t('The mod loader is missing'));
    else if (!g.mod_enabled) state.push(t('The translation mod is turned off'));
    if (g.pending) state.push(tpl('{n} waiting for translation', { n: formatCount(g.pending) }));
    const tip = [g.name || g.slug, g.engine ? `Unreal ${g.engine}` : '', ...state, g.store_error]
      .filter(Boolean).join(' · ');
    const isCurrent = !!g.current || g.slug === STATE.current;
    return `
    <button class="menu-item${isCurrent ? ' current' : ''}" role="menuitem"
            data-slug="${esc(g.slug)}" title="${esc(tip)}" onclick="pickGame(this.dataset.slug)">
      <span class="check">${isCurrent ? '✓' : ''}</span>
      <span class="menu-item-text">
        <span>${esc(gameTitle(g))}</span>
        <span class="menu-item-sub">${pairFlagsHtml(g)}${esc(counts)}</span>
      </span>
    </button>`;
  }).join('');
  // "Add game" goes first so a long list never hides it.
  $('game-menu').innerHTML = `<button class="menu-item" role="menuitem" onclick="showTab('add')">
         <span class="check">+</span><span>${esc(t('Add game'))}</span>
       </button>`
    + (games ? '<div class="menu-sep"></div>' : '')
    + games;
}

async function pickGame(slug) {
  if (slug && slug !== STATE.current) await useGame(slug);
  showTab('home');
}
