// uetl — the Ollama part of the Translator tab.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ---------------------------------------------------------------- ollama
function renderOllamaState() {
  const st = STATE.ollama;
  const btn = $('btn-ollama');
  const stopBtn = $('btn-ollama-stop');
  const dot = $('ollama-dot');
  const label = $('ollama-label');
  const version = st.version && st.version !== '?' ? st.version : '';
  $('ollama-version').textContent = version ? `Ollama v${version}` : 'Ollama';
  if (st.running) {
    btn.classList.add('hidden');
    btn.disabled = true;
    stopBtn.classList.remove('hidden');
    stopBtn.disabled = !!st.busy;
    // F10: the stop button said "Shutting down…" for good after a stop/start.
    stopBtn.textContent = t('Shutdown Ollama');
    dot.className = 'status-dot ok';
    label.className = 'ollama-state on';
    label.textContent = t('Running');
    label.title = tpl('The AI server is answering on {url}',
      { url: $('api-url').value.trim() || t('the configured URL') });
  } else {
    stopBtn.classList.add('hidden');
    btn.classList.remove('hidden');
    btn.disabled = !!st.busy;
    btn.className = 'btn small';
    btn.textContent = st.busy ? t('Starting…') : (st.installed ? t('Start Ollama') : t('Download Ollama'));
    dot.className = 'status-dot bad';
    label.className = 'ollama-state';
    label.textContent = st.installed ? t('Ollama offline') : t('Not installed');
    label.title = st.error || t('The server is not answering');
  }
}

async function stopOllama() {
  const st = STATE.ollama;
  if (st.busy || !st.running) return;
  st.busy = true;
  const btn = $('btn-ollama-stop');
  btn.disabled = true;
  btn.textContent = t('Shutting down…');
  $('ollama-dot').className = 'status-dot wait';
  $('ollama-label').className = 'ollama-state';
  $('ollama-label').textContent = t('stopping…');
  try {
    const r = await API.call('ollama_stop', $('api-url').value.trim());
    if (!r.ok) {
      toast(errText(r) || t('could not stop ollama'), true);
    } else if (r.external) {
      // It was running before the app: only its models were unloaded, and it keeps running.
      toast(t('Models unloaded. Ollama keeps running because UETranslator did not start it.'));
    } else {
      const parts = [];
      if (r.unloaded && r.unloaded.length) {
        parts.push(tpl('{n} model(s) unloaded', { n: r.unloaded.length }));
      }
      if (r.stopped && r.stopped.length) {
        parts.push(tpl('{n} process(es) closed', { n: r.stopped.length }));
      }
      toast(parts.length ? tpl('ollama stopped — {parts}', { parts: parts.join(', ') }) : t('ollama stopped'));
    }
    if (!r.external) {
      st.running = false;
      st.version = '';
    }
  } catch (err) {
    toast(tpl('could not stop ollama: {error}', { error: err }), true);
  } finally {
    st.busy = false;
    await refreshModels(true).catch(() => {});
    await refreshOllamaState();
  }
}

async function refreshOllamaState() {
  if (STATE.ollama.busy) return STATE.ollama;
  const r = await API.call('ollama_status', $('api-url').value.trim());
  if (r && r.ok) {
    STATE.ollama.running = !!r.running;
    STATE.ollama.installed = r.installed !== false;
    STATE.ollama.error = errText(r) || '';
    STATE.ollama.exited = !!r.exited;
    if (r.version) STATE.ollama.version = r.version;
  } else if (r) {
    STATE.ollama.running = false;
    STATE.ollama.error = errText(r) || '';
  }
  renderOllamaState();
  return STATE.ollama;
}

async function openOllamaDownload() {
  const r = await API.call('open_url', 'https://ollama.com/download');
  if (!r || !r.ok) return toast(t('Open https://ollama.com/download in your browser.'), true);
  toast(t('Install Ollama with the default options, then come back and click "Start Ollama".'));
}

async function startOllama() {
  const st = STATE.ollama;
  if (st.busy || st.running) return;
  // Ollama missing: the AI setup explains what it is, opens the download page and notices the install.
  if (!st.installed) return openAiSetup('ai');
  st.busy = true;
  let started = false;
  $('btn-ollama').disabled = true;
  $('btn-ollama').textContent = t('Starting…');
  $('ollama-dot').className = 'status-dot wait';
  $('ollama-label').className = 'ollama-state';
  $('ollama-label').textContent = t('starting ollama…');
  try {
    const r = await API.call('ollama_start', $('api-url').value.trim());
    if (!r.ok) {
      st.error = errText(r) || t('could not start ollama');
      st.installed = r.installed !== false;
      if (!st.installed) {
        openAiSetup('ai');
        return;
      }
      toast(st.error, true);
      return;
    }
    if (r.already) {
      st.running = true;
      toast(t('ollama was already running'));
      return;
    }
    started = true;
    await waitForOllama();
  } catch (err) {
    st.error = String(err);
    toast(tpl('could not start ollama: {error}', { error: err }), true);
  } finally {
    st.busy = false;
    if (st.running) {
      let m = await refreshModels(true);
      if (started && m && m.ok && !m.count) {
        // the server just came up: sometimes /api/tags still comes back empty
        await sleep(1500);
        m = await refreshModels(true);
      }
      await refreshOllamaState();
      if (started) {
        toast(m && m.count ? tpl('ollama ready · {n} model(s)', { n: m.count }) : t('ollama ready'));
      }
    } else {
      renderOllamaState();
    }
  }
}

// Ollama takes a few seconds to open the port; keep asking until it answers.
async function waitForOllama(seconds = 90) {
  const btn = $('btn-ollama');
  const label = $('ollama-label');
  const box = $('installed');
  const started = Date.now();
  let exitedAt = 0;
  label.title = tpl('Waiting for the server to answer on {url}',
    { url: $('api-url').value.trim() || t('the configured URL') });
  while (Date.now() - started < seconds * 1000) {
    const elapsed = Math.round((Date.now() - started) / 1000);
    btn.textContent = tpl('Starting… {n}s', { n: elapsed });
    label.textContent = tpl('starting ollama… {n}s', { n: elapsed });
    box.innerHTML = `<span class="hint" style="margin:0">${esc(tpl('waiting for the server to answer… {n}s', { n: elapsed }))}</span>`;
    STATE.installedCount = null;
    renderInstalledCount();
    const r = await API.call('ollama_status', $('api-url').value.trim());
    if (r && r.running) {
      STATE.ollama.running = true;
      STATE.ollama.error = '';
      if (r.version) STATE.ollama.version = r.version;
      renderOllamaState();
      return true;
    }
    // "ollama app.exe" exits right away when an instance already exists: give the server a few
    // more seconds to respond before giving up.
    if (r && r.exited) {
      if (!exitedAt) exitedAt = Date.now();
      if (Date.now() - exitedAt > 10000) {
        STATE.ollama.error = t('ollama exited right after starting');
        box.innerHTML =
          `<span class="badge bad">${esc(t('exited'))}</span> <span class="hint" style="margin:0">` +
          `${esc(t('check the Ollama logs, or start it with ollama serve in a terminal'))}</span>`;
        toast(t('ollama exited right after starting — check the Ollama logs'), true);
        renderOllamaState();
        return false;
      }
    }
    await sleep(1200);
  }
  box.innerHTML =
    `<span class="badge bad">${esc(t('offline'))}</span> <span class="hint" style="margin:0">` +
    `${esc(t('the server did not answer — check the Server URL, or run ollama serve manually'))}</span>`;
  toast(t('ollama did not answer in time — check the Server URL'), true);
  renderOllamaState();
  return false;
}

async function testConnection() {
  const url = $('api-url').value.trim();
  $('conn-info').textContent = t('testing...');
  const r = await API.call('test_connection', url);
  if (!r.ok) {
    $('conn-info').innerHTML =
      `<span class="badge bad">${esc(t('failed'))}</span> ` +
      `${esc(t('could not reach the server — check that Ollama is running, press Start Ollama above and try again'))} ` +
      `<span class="muted">(${esc(errText(r))})</span>`;
    STATE.ollama.running = false;
    STATE.ollama.error = errText(r) || '';
    renderOllamaState();
    toast(t('connection failed — is Ollama running?'), true);
    return;
  }
  const loaded = (r.loaded || []).map((m) => `${m.name} (${Math.round((m.vram || 0) / 1048576)} MB)`).join(', ');
  $('conn-info').innerHTML =
    `<span class="badge ok">${esc(t('online'))}</span> ` +
    esc(tpl('version {version} · {n} models', { version: r.version, n: (r.models || []).length })) +
    (loaded ? ` · ${esc(tpl('loaded: {models}', { models: loaded }))}` : '');
  await refreshOllamaState();
  await refreshModels(true);
  toast(t('connection ok'));
}

function shortModelName(name) {
  const parts = String(name || '').split('/');
  return parts.length > 1 ? parts[parts.length - 1] : parts[0];
}

async function refreshModels(silent = false) {
  const box = $('installed');
  const url = $('api-url').value.trim();
  if (!silent) box.innerHTML = `<span class="hint">${esc(t('loading...'))}</span>`;
  const r = await API.call('list_models', url);
  if (!r.ok) {
    if (!STATE.ollama.busy) {
      box.innerHTML =
        `<span class="badge bad">${esc(t('failed'))}</span> <span class="hint" style="margin:0">` +
        `${esc(t('could not read the model list — check that Ollama is running, press Start Ollama above and try again'))} ` +
        `<span class="muted">(${esc(errText(r))})</span></span>`;
    }
    STATE.installedCount = null;
    renderInstalledCount();
    if (!STATE.ollama.busy) $('installed-wrap').classList.remove('hidden');  // the reason is in the list box
    STATE.ollama.running = false;
    STATE.ollama.error = errText(r) || '';
    renderOllamaState();
    if (!silent) toast(t('could not read the model list — is Ollama running?'), true);
    return r;
  }
  STATE.ollama.running = true;
  STATE.ollama.error = '';
  renderOllamaState();
  $('model-list').innerHTML = r.models.map((m) => `<option value="${esc(m.name)}"></option>`).join('');
  STATE.installedModels = new Set(r.models.map((m) => modelKey(m.name)));
  renderSuggestedModels();
  // Easy mode 5.1: the four tiers have their own rows above; this list has the other models.
  const others = otherInstalledModels(r.models);
  STATE.installedCount = others.length;
  renderInstalledCount();
  $('installed-wrap').classList.toggle('hidden', !others.length);
  openInstalledIfNeeded();
  box.innerHTML = others.length
    ? others.map((m) => {
        const meta = [m.params, m.quant].filter(Boolean).join(' ');
        const tip = `${m.name}${meta ? ' · ' + meta : ''} · ${m.size_gb} GB` +
          (m.loaded ? ` · ${t('loaded in VRAM')}` : '');
        return `<button type="button" class="chip${m.loaded ? ' loaded' : ''}" data-model="${esc(m.name)}"
                        aria-pressed="false" title="${esc(tip)}">${esc(shortModelName(m.name))}` +
               (meta ? `<span class="muted">${esc(meta)}</span>` : '') +
               `<span class="muted">${m.size_gb} GB</span>` +
               (m.loaded ? '<span class="dot">●</span>' : '') +
               '</button>';
      }).join('')
    : `<span class="hint">${esc(t('no models installed — pull one with ollama pull <model>'))}</span>`;
  box.querySelectorAll('button[data-model]').forEach((button) => {
    button.addEventListener('click', () => pickModel(button.dataset.model));
  });
  updateInstalledModelSelection();
  return r;
}

// W16: "Other models in your Ollama ({n})", drawn again when the window language changes.
function renderInstalledCount() {
  $('installed-count').textContent = STATE.installedCount === null || STATE.installedCount === undefined
    ? t('Other models in your Ollama') : tpl('Other models in your Ollama ({n})', { n: STATE.installedCount });
}

function modelKey(name) {
  const normalized = String(name || '').trim().toLowerCase();
  return normalized.endsWith(':latest') ? normalized.slice(0, -7) : normalized;
}

function updateInstalledModelSelection() {
  const selected = modelKey($('api-model').value);
  document.querySelectorAll('#installed button[data-model]').forEach((button) => {
    const isSelected = !!selected && modelKey(button.dataset.model) === selected;
    button.classList.toggle('selected', isSelected);
    button.setAttribute('aria-pressed', String(isSelected));
  });
}

// An installed model (a "Use" button or a chip of the other models). Easy mode 5.2: a model that is
// not downloaded has its own "Download and use" button, so there is nothing to ask here.
function pickModel(name) {
  $('api-model').value = name;
  updateInstalledModelSelection();
  toast(tpl('model set to {model}', { model: shortModelName(name) }));
  renderSuggestedModels();  // the row of the model in use says so
  saveSettings(true);
  refreshModelFit();
}

let modelPullTimer = null;

async function downloadModel(name) {
  if (!name) return;
  // W20: one download at a time, and the buttons say so (a second click used to answer "already downloading")
  if (STATE.modelPull) {
    return toast(tpl('Downloading {model}… You can keep using the app.', { model: shortModelName(STATE.modelPull.model) }));
  }
  STATE.modelPull = { model: name, completed: 0, total: 0, status: '' };
  renderModelPull();
  renderSuggestedModels();
  const r = await API.call('ollama_pull', name);
  if (!r.ok) {
    STATE.modelPull = null;
    renderModelPull();
    renderSuggestedModels();
    return toast(errText(r) || t('could not start the download'), true);
  }
  toast(tpl('Downloading {model}… You can keep using the app.', { model: shortModelName(name) }));
  pollModelPull(name);
}

// W20: the bar of a model download outside the wizard (Translator tab).
function renderModelPull() {
  const box = $('model-pull');
  if (!box) return;
  const pull = STATE.modelPull;
  box.classList.toggle('hidden', !pull);
  if (!pull) return;
  const pct = pull.total ? Math.round((pull.completed / pull.total) * 100) : 0;
  $('model-pull-bar').style.width = pct + '%';
  $('model-pull-msg').textContent = pull.total
    ? tpl('Downloading {model}: {done} of {total} ({pct}%)', {
      model: shortModelName(pull.model), done: formatMb(pull.completed), total: formatMb(pull.total), pct,
    })
    : tpl('Downloading {model}… You can keep using the app.', { model: shortModelName(pull.model) });
}

function pollModelPull(name, misses = 0) {
  clearTimeout(modelPullTimer);
  modelPullTimer = setTimeout(async () => {
    const r = await API.call('ollama_pull_state');
    // W13: a failed read ({ok:false}) is not "finished"; after a few, the download is given up on here
    if (!r || !r.ok) {
      if (misses + 1 < POLL_MISSES) return pollModelPull(name, misses + 1);
      STATE.modelPull = null;
      renderModelPull();
      renderSuggestedModels();
      return toast(errText(r) || t('Could not read the progress.'), true);
    }
    if (r.running) {
      STATE.modelPull = { model: name, completed: r.completed || 0, total: r.total || 0, status: r.status || '' };
      renderModelPull();
      return pollModelPull(name);
    }
    STATE.modelPull = null;
    renderModelPull();
    if (r.status === 'error') {
      toast(errText(r) || t('The download failed.'), true);
    } else {
      toast(t('Model downloaded.'));
      $('api-model').value = r.model || name;
      await saveSettings(true, true);
    }
    await refreshModels(true);
    refreshModelFit();
    refreshHome();
  }, 1000);
}

// Does the chosen model fit the video card, alone and together with a game?
// Four states: fits (no text), try, closed_only and no.
function modelFitText(fit) {
  const vars = { model: shortModelName(fit.model || ''), need: fit.need_gb, total: fit.total_gb };
  if (fit.level === 'no') {
    return tpl('{model} needs about {need} GB of video memory and your card has {total} GB. Part of it will run on the processor and translate very slowly. Pick a lighter model.', vars);
  }
  if (fit.level === 'closed_only') {
    return tpl('{model} needs about {need} GB of the {total} GB of your card: it does not fit together with a game. Use it to retranslate everything with the game closed; to translate while playing, pick a lighter model or Opus-MT.', vars);
  }
  if (fit.level === 'try') {
    return tpl('{model} needs about {need} GB of the {total} GB of your card. You can try it while playing, but the game or the translation may get slow.', vars);
  }
  return '';
}

async function refreshModelFit() {
  const box = $('model-fit');
  if (!box) return;
  const fit = await API.call('model_fit', $('api-model').value.trim());
  STATE.modelFit = fit && fit.ok ? fit : null;
  renderModelFit();
}

// W16: the video-memory warning, drawn again when the window language changes.
function renderModelFit() {
  const box = $('model-fit');
  if (!box) return;
  const fit = STATE.modelFit;
  // Easy mode 2.9: no card read (vram_mb 0 in model_tiers) says so instead of an empty box.
  const noCard = !isGoogleBackend() && !isOpusBackend() && !!STATE.tierFit && STATE.tierFit.vramMb === 0;
  const text = noCard
    ? t('UETranslator could not recognize your video card: the AI will probably run on the processor, which is usually much slower.')
    : (fit ? modelFitText(fit) : '');
  box.textContent = text;
  box.className = 'model-fit' + (text ? (noCard || fit.level === 'no' ? ' bad' : ' warn') : ' hidden');
}

// Before playing with a model that does not fit next to the game, ask. Returns null when the
// player says no; otherwise the warning to show with the play toast ('' when there is none).
// A model that is only worth a try never blocks the play. The warning is returned, not toasted
// here: the play toast that follows would replace it at once, so the caller shows both.
async function confirmModelForPlay() {
  const fit = await API.call('model_fit');
  if (!fit || !fit.ok) return '';
  if (fit.level === 'try') return modelFitText(fit);
  if (fit.level !== 'no' && fit.level !== 'closed_only') return '';
  const vars = { model: shortModelName(fit.model || ''), need: fit.need_gb, total: fit.total_gb };
  const play = window.confirm(fit.level === 'no'
    ? tpl('{model} needs about {need} GB of video memory, but your card has {total} GB. The translation will be very slow and the game may stutter. Play with it anyway?', vars)
    : tpl('{model} is heavy for playing: it needs about {need} GB of the {total} GB of your card, and the game needs video memory too. The game may stutter or the translation may get slow. A lighter model (or Opus-MT) is better while playing. Play with it anyway?', vars));
  return play ? '' : null;
}

// The toast of a play action, with the fit warning after it so it is read together.
function playToast(message, warning) {
  toast(warning ? message + ' ' + warning : message, !!warning);
}
