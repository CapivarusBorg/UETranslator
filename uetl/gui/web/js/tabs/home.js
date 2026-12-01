// uetl — the overview (home) tab.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ------------------------------------------------------------------ overview
// The overview answers "can I play translated now, and if not, what is
// missing?" from one home_state call: installation, translator and game state.
const BACKEND_NAMES = {
  google: 'Google Translate',
  opus_mt: 'Offline translator',
  ollama: 'AI on your PC',
};

const CHECK_ICONS = {
  ok: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12l5 5 9-10"/></svg>',
  bad: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>',
  warn: '<span class="home-check-dot"></span>',
  wait: '<span class="home-check-dot pulse"></span>',
  idle: '',
};

const PLAY_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 4l13 8-13 8z"/></svg>';

let homeBusy = false;
let homeAgain = false;
async function refreshHome() {
  // W10: a read asked while another is on the way runs right after it (a game switch in the
  // middle of a read used to be skipped, and the overview stayed on the game before)
  if (homeBusy) {
    homeAgain = true;
    return;
  }
  homeBusy = true;
  homeAgain = false;
  const slug = currentGame();
  try {
    const r = await API.call('home_state', slug);
    // F13: the answer of the game that asked; a switch while it was loading drops it.
    if (slug !== currentGame() || (r && r.slug && r.slug !== currentGame())) return;
    if (!r || !r.ok) {
      if (r && errText(r)) $('home-status-sub').textContent = errText(r);
      return;
    }
    STATE.home = r;
    renderHome(r);
  } catch (err) {
    /* polled every few seconds: a failed read must stay silent */
  } finally {
    homeBusy = false;
    if (homeAgain) {
      homeAgain = false;
      refreshHome();
    }
  }
}

// W10: right after a game switch, before its first read: its name, and nothing of the game before.
function renderHomeLoading(slug) {
  homeHtml = {};
  $('home-name').textContent = gameTitle(slug);
  $('home-pair').classList.add('hidden');
  $('home-status-title').textContent = t('loading...');
  $('home-status-sub').textContent = '';
  $('home-checks').innerHTML = '';
  $('home-ai-offer').innerHTML = '';
  $('home-actions').innerHTML = '';
  $('home-live-dot').classList.add('hidden');
}

// W8: the overview is drawn every 3 s; a block is written only when its HTML changed, so the focus
// (a keyboard on "Play translated") and a click in the middle of a redraw are not lost.
let homeHtml = {};
function setHtml(id, html) {
  if (homeHtml[id] === html) return;
  homeHtml[id] = html;
  $(id).innerHTML = html;
}

function formatCount(value) {
  return Number(value || 0).toLocaleString(uiLanguage());
}

function pairLabel(h) {
  return `${nativeLabel(h.source_lang)} → ${nativeLabel(h.lang)}`;
}

// An item takes one ``action`` or a list of ``actions`` ({label, fn}); the first one is the main button.
function checkHtml(item) {
  const list = item.actions || (item.action ? [item.action] : []);
  const buttons = list.map((action, n) =>
    `<button class="btn${n ? ' ghost' : ''}" onclick="${action.fn}">${esc(action.label)}</button>`).join('');
  const action = list.length > 1 ? `<span class="home-check-actions">${buttons}</span>` : buttons;
  return `<li class="home-check ${item.state}">
    <span class="home-check-icon">${CHECK_ICONS[item.state] || ''}</span>
    <div class="home-check-text">
      <div class="home-check-title">${esc(item.title)}</div>
      ${item.sub ? `<div class="home-check-sub">${esc(item.sub)}</div>` : ''}
    </div>
    ${action}
  </li>`;
}

// The AI was chosen but is not ready: set it up step by step, or translate with Google meanwhile.
function aiNotReadyActions() {
  return [
    { label: t('Set up'), fn: "openAiSetup('home')" },
    { label: t('Use Google for now'), fn: 'useGoogleNow()' },
  ];
}

function installCheck(h) {
  const inst = h.install;
  // W20: an install started from the overview says so until it ends
  if (STATE.homeInstall && STATE.homeInstall.running && STATE.homeInstall.slug === h.slug) {
    return {
      state: 'wait',
      title: t('Installing…'),
      sub: t('The first time, UETranslator downloads the mod loader (UE4SS). This can take a minute.'),
    };
  }
  if (!inst.exe_found) {
    return {
      state: 'bad',
      title: t('The game executable was not found'),
      sub: h.exe || '',
      action: { label: t('Find the game'), fn: "showTab('add')" },
    };
  }
  if (!inst.mod) {
    return {
      state: 'bad',
      title: t('The translation is not installed in this game'),
      sub: t('UETranslator puts a small mod inside the game. Close the game before installing.'),
      action: { label: t('Install'), fn: 'installCurrent()' },
    };
  }
  if (!inst.ue4ss) {
    return inst.ue4ss_off
      ? {
        state: 'bad',
        title: t('The mod loader is turned off'),
        sub: t('The game opens without mods, so nothing gets translated.'),
        action: { label: t('Turn on'), fn: "homeToggle('ue4ss')" },
      }
      : {
        state: 'bad',
        title: t('The mod loader is missing'),
        sub: t('Reinstall to put it back.'),
        action: { label: t('Reinstall'), fn: 'installCurrent()' },
      };
  }
  if (!inst.mod_enabled) {
    return {
      state: 'bad',
      title: t('The translation mod is turned off'),
      sub: t('The mod loader runs, but the UETranslator mod is disabled.'),
      action: { label: t('Turn on'), fn: "homeToggle('mod')" },
    };
  }
  // C1: the game runs a copy of the mod; after uetl is updated that copy can be the old one.
  if (inst.mod_status === 'outdated') {
    return h.game_running
      ? {
        state: 'warn',
        title: t('A new version of the translation mod is ready'),
        sub: t('The game is running the old one. The new version takes effect after you restart the game.'),
      }
      : {
        state: 'ok',
        title: t('Translation installed in the game'),
        sub: t('The mod in the game is from an older UETranslator. It is updated when you play through UETranslator.'),
        action: { label: t('Update now'), fn: 'installCurrent()' },
      };
  }
  if (inst.mod_status === 'edited') {
    return {
      state: 'ok',
      title: t('Translation installed in the game'),
      sub: tpl('Mod files edited by hand ({files}) are not updated by UETranslator. Reinstall overwrites them.',
        { files: (inst.mod_edited || []).join(', ') }),
    };
  }
  return {
    state: 'ok',
    title: t('Translation installed in the game'),
    sub: t('The mod loader and the UETranslator mod are in place.'),
  };
}

function translatorCheck(h) {
  const tr = h.translator;
  const name = t(BACKEND_NAMES[tr.backend] || tr.backend);
  const pair = pairLabel(h);
  // 7.5: the Translator tab in Advanced, a small choice of three in Simple
  const changeTranslator = { label: t('Change translator'), fn: 'openTranslatorChoice()' };
  // F7: "ready" also needs the chosen model to be in Ollama (the setup offers its download).
  if (tr.ready && tr.backend === 'ollama' && STATE.installedModels
      && !STATE.installedModels.has(modelKey(tr.model))) {
    return {
      state: 'bad',
      title: tpl('{model} is not downloaded yet', { model: shortModelName(tr.model) }),
      sub: t('The AI on your PC is set to this model, but it is not in Ollama yet.'),
      actions: aiNotReadyActions(),
    };
  }
  if (tr.ready) {
    const detail = tr.backend === 'ollama'
      ? tpl('Ollama running · model {model}', { model: tr.model })
      : tr.backend === 'opus_mt'
        ? tpl('Model for {pair} installed', { pair })
        : t('Online. Nothing to install, but the text goes to Google.');
    return {
      state: 'ok',
      title: t('Translator ready'),
      sub: `${name} · ${detail}`,
      action: { label: t('Change'), fn: 'openTranslatorChoice()' },
    };
  }
  switch (tr.problem) {
    case 'opus_unsupported':
      return {
        state: 'bad',
        title: tpl('The offline translator cannot translate {pair}', { pair }),
        sub: t('Choose another translator, or change the languages of this game.'),
        action: changeTranslator,
      };
    case 'opus_missing':
      return {
        state: 'bad',
        title: t('The offline model is not downloaded yet'),
        sub: tpl('{pair} · about {size}, downloaded only once', { pair, size: formatMb(tr.size_bytes) }),
        action: { label: t('Download'), fn: 'homeDownloadOpus()' },
      };
    case 'opus_downloading':
      return {
        state: 'wait',
        title: tpl('Downloading the offline model… {pct}%', { pct: Math.round(tr.progress || 0) }),
        sub: pair,
      };
    case 'no_model':
      return {
        state: 'bad',
        title: t('Choose an AI model'),
        sub: t('Ollama is running, but no model is selected.'),
        actions: aiNotReadyActions(),
      };
    default:
      if (STATE.ollama.busy) {
        return { state: 'wait', title: t('Starting Ollama…'), sub: '' };
      }
      // Both: the setup starts Ollama, or walks through installing it.
      return tr.ollama_installed
        ? {
          state: 'bad',
          title: t('The translator is off'),
          sub: t('You chose the AI on your PC (Ollama), but it is not answering.'),
          actions: aiNotReadyActions(),
        }
        : {
          state: 'bad',
          title: t('Ollama is not answering'),
          sub: t('Install Ollama from ollama.com, check the server address, or choose another translator.'),
          actions: aiNotReadyActions(),
        };
  }
}

function gameCheck(h, mode) {
  if (mode === 'translating') {
    return {
      state: 'ok',
      title: t('Game open, translating'),
      sub: h.bridge.external ? t('Started by the UETranslator shortcut; it stops when the game closes.') : '',
    };
  }
  if (mode) {
    return {
      state: 'warn',
      title: t('Game open, only collecting texts'),
      sub: t('Nothing is translated now. Translate the queue later, with the game closed.'),
    };
  }
  if (h.game_running) {
    return {
      state: 'warn',
      title: t('Game open, translation off'),
      sub: t('Texts translated before still show; new ones stay in the original language.'),
    };
  }
  if (h.starting) return { state: 'wait', title: t('Starting the game…'), sub: '' };
  if (h.other_bridge) {
    return {
      state: 'warn',
      title: tpl('Live translation is on for {name}', { name: gameTitle(h.other_bridge) }),
      sub: t('Only one game can be translated at a time.'),
      action: { label: t('Stop it'), fn: 'stopBridge()' },
    };
  }
  return {
    state: 'idle',
    title: t('Game closed'),
    sub: t('Opened the game another way? UETranslator notices it and offers the translation here.'),
  };
}

// Easy mode 7.6: what the play button of the Overview needs, from one home_state answer (the
// game closed and not starting, no other game translating, and nothing marked to fix).
function canPlayNow(h) {
  if (!h || !h.ok || !h.slug || (h.bridge && h.bridge.mode) || h.game_running || h.starting || h.other_bridge) return false;
  return [installCheck(h), translatorCheck(h)].every((c) => c.state === 'ok' || c.state === 'warn');
}

function renderHome(h) {
  if (!h || !h.slug) {
    $('home-name').textContent = t('No game yet');
    $('home-pair').classList.add('hidden');
    $('home-status-title').textContent = t('Add a game to start');
    $('home-status-sub').textContent = '';
    setHtml('home-checks', '');
    setHtml('home-ai-offer', '');
    setHtml('home-actions', `<button class="btn primary huge" onclick="showTab('add')">${esc(t('Add game'))}</button>`);
    $('home-live-dot').classList.add('hidden');
    $('home-more-wrap').classList.add('hidden');
    $('home-cards').classList.add('hidden');
    return;
  }
  $('home-more-wrap').classList.remove('hidden');
  $('home-cards').classList.remove('hidden');
  const mode = h.bridge.mode;
  const live = mode === 'translating';
  STATE.gameOpen = !!h.game_running;
  STATE.bridgeMode = mode;
  renderBridgeBadge(mode, h.slug);

  $('home-name').textContent = h.title || h.slug;
  $('home-pair').classList.remove('hidden');
  setHtml('home-pair', pairHtml(h) + `<span class="pair-change">${esc(t('change'))}</span>`);

  const install = installCheck(h);
  const translator = translatorCheck(h);
  const game = gameCheck(h, mode);
  // A warning (the mod updates after a restart) does not stop anyone from playing.
  const blockers = [install, translator].filter((c) => c.state !== 'ok' && c.state !== 'warn').length;
  // 4.3: "Game closed" is not something to fix; its hint goes next to the play button instead.
  setHtml('home-checks', [install, translator, game].filter((c) => c.state !== 'idle').map(checkHtml).join(''));
  setHtml('home-ai-offer', homeAiOfferHtml(h, translator, mode));
  renderHomeInstallLog(h.slug);

  let title;
  let sub = '';
  if (live) {
    title = t('Translating now');
    sub = t('Play normally. Each new text is translated and goes back into the game in seconds.');
  } else if (mode) {
    title = t('Collecting texts');
  } else if (h.game_running) {
    title = tpl('{name} is open', { name: h.title || h.slug });
    sub = t('The game was opened outside UETranslator and is not being translated yet.');
  } else if (h.starting) {
    title = t('Starting the game…');
    sub = t('The translation turns on by itself when the game opens.');
  } else if (blockers) {
    title = t('Almost ready');
    sub = blockers === 1
      ? t('One thing is missing before you can play translated.')
      : tpl('{n} things are missing before you can play translated.', { n: blockers });
  } else {
    title = t('Ready to play');
    sub = t('Everything is set. Texts show up translated a few seconds after each screen opens.');
  }
  $('home-status-title').textContent = title;
  $('home-status-sub').textContent = sub;
  const dot = $('home-live-dot');
  dot.className = `status-dot big pulse ${live ? 'ok' : 'wait'}${mode ? '' : ' hidden'}`;

  const fixFirst = `<span class="hint">${esc(t('Fix what is marked above first.'))}</span>`;
  // 4.4: a disabled play button says why in its tooltip too
  const why = blockers ? t('Fix what is marked above first.')
    : h.other_bridge ? t('Only one game can be translated at a time.') : '';
  const whyAttr = why ? ` disabled title="${esc(why)}"` : '';
  let actions = '';
  if (mode) {
    actions = h.bridge.external
      ? ''
      : `<button class="btn" onclick="stopBridge()">${esc(t('Stop the translation'))}</button>
         <span class="hint">${esc(t('The game keeps running.'))}</span>`;
  } else if (h.game_running) {
    const canCollect = (install.state === 'ok' || install.state === 'warn') && !h.other_bridge;
    actions = `<button class="btn primary huge" onclick="startBridge(false)"${whyAttr}>${esc(t('Translate now'))}</button>
      <button class="btn adv" onclick="startBridge(true)"${canCollect ? '' : ' disabled'}
              title="${esc(t('Collect new texts without using the translator; translate them later in one go.'))}">${esc(t('Only collect texts'))}</button>
      ${blockers ? fixFirst : ''}`;
  } else if (!h.starting) {
    const idle = game.state === 'idle' && !blockers ? `<span class="hint">${esc(game.sub)}</span>` : '';
    actions = `<button class="btn primary huge" onclick="launchGame(currentGame())"${whyAttr}>${PLAY_ICON}${esc(t('Play translated'))}</button>
      ${blockers ? fixFirst : idle}`;
  }
  setHtml('home-actions', actions);

  // Texts card
  const st = h.stats || {};
  $('home-done').textContent = formatCount(st.translated);
  const parts = [];
  if (st.pending) parts.push(tpl('{n} waiting for translation', { n: formatCount(st.pending) }));
  if (st.failed) parts.push(tpl('{n} failed', { n: formatCount(st.failed) }));
  $('home-text-sub').textContent = parts.length
    ? parts.join(' · ')
    : (st.total ? t('Everything translated.') : t('Nothing collected yet. Texts show up here as you play.'));
  const p = (h.progress && (!h.progress.slug || h.progress.slug === h.slug)) ? h.progress : {};
  $('home-translate-pending').classList.toggle(
    'hidden', !st.pending || live || !h.translator.ready || !!p.running,
  );
  const total = p.total || 0;
  $('home-tx').classList.toggle('hidden', !p.running && !total);
  const txLabel = $('tx-progress-label');
  txLabel.title = '';
  if (total) {
    const pct = Math.round(((p.done || 0) / total) * 100);
    $('tx-progress').style.width = pct + '%';
    // W18: a job that stopped or failed does not say "done"; the error is in the tooltip
    let end = '';
    if (!p.running) {
      end = ' — ' + t(p.error ? 'error' : p.stopped ? 'stopped' : 'done');
      if (p.error) txLabel.title = p.error;
    }
    txLabel.textContent = `${p.done || 0}/${total} (${pct}%)${end}`;
  } else {
    $('tx-progress').style.width = '0%';
    $('tx-progress-label').textContent = p.running ? t('Preparing…') : '';
  }

  // Images card
  const img = h.images || {};
  const pill = $('home-img-pill');
  pill.textContent = t(img.enabled ? 'on' : 'off');
  pill.className = 'pill ' + (img.enabled ? 'on' : 'off');
  $('home-img-count').textContent = formatCount(img.textures);
  setHtml('home-img-sub', !img.enabled
    ? esc(t('Off. Turn it on in Images to translate text drawn inside pictures.'))
    : h.game_running
      ? esc(t('In the game: {f8} scans the screen · {f9} reapplies'))
        .replace('{f8}', `<b>${esc(KEY_LABELS[img.scan_key] || img.scan_key || 'F8')}</b>`).replace('{f9}', '<b>F9</b>')
      : esc(t('Open the game on a screen with text in pictures, then scan it.')));
  const scan = $('home-scan');
  scan.disabled = !(img.enabled && h.game_running);
  // 4.4: a disabled button says why
  scan.title = !img.enabled ? t('Turn on image translation first.')
    : !h.game_running ? t('Open the game first.')
      : t('Ask the running game to dump the textures on screen, then OCR and translate them');
}

// W20: the output of an install from the overview that failed, under the checks of that game.
function renderHomeInstallLog(slug) {
  const box = $('home-install-log');
  const install = STATE.homeInstall;
  const failed = install && !install.running && install.slug === slug
    ? (install.answer ? installLogText(install.answer) : install.log || '') : '';
  box.classList.toggle('hidden', !failed);
  if ($('home-install-log-text').textContent !== failed) $('home-install-log-text').textContent = failed;
}

async function homeToggle(what) {
  const r = await API.call('toggle', what, 'on', currentGame());
  if (!r.ok) return toast(errText(r), true);
  await refreshGames();
  refreshHome();
}

async function homeDownloadOpus() {
  await downloadOpusModel();
  refreshHome();
}

// The AI was chosen but is not ready: translate with Google meanwhile (asked first: the text leaves the PC).
async function useGoogleNow() {
  if (!window.confirm(t('Translate with Google for now? The game text is sent to Google.'))) return;
  const r = await API.call('set_settings', { backend: 'google' });
  if (!r || !r.ok) return toast(errText(r) || t('could not save'), true);
  await loadSettings();
  await refreshHome();
  return undefined;
}

// Easy mode 3.1: with Google or the offline translator ready, a quiet offer of the AI on this PC.
function homeAiOfferHtml(h, translator, mode) {
  const tr = h.translator || {};
  if (mode || translator.state !== 'ok' || (tr.backend !== 'google' && tr.backend !== 'opus_mt')) return '';
  return `<span class="hint">${esc(t('Want more natural, private translations?'))}</span>
    <button type="button" class="btn small ghost" onclick="openAiSetup('home')">${esc(t('Use the AI on your PC'))}</button>`;
}
