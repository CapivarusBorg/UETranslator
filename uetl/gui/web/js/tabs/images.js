// uetl — the Images tab.
// A classic script: it shares the global scope with the others, in the order of index.html.

// -------------------------------------------------------------------- images
function renderImageModelOptions() {
  const list = $('images-model-options');
  if (!list) return;
  const current = ($('images-model')?.value || '').trim();
  const seen = new Set();
  list.innerHTML = '';
  const add = (value, label) => {
    if (!value || seen.has(value)) return;
    seen.add(value);
    const option = document.createElement('option');
    option.value = value;
    option.label = label;
    list.appendChild(option);
  };
  if (STATE.imageTextModel) add(STATE.imageTextModel, tpl('text: {model}', { model: STATE.imageTextModel }));
  (STATE.imageModels || []).forEach((model) => {
    add(model.name, `${model.name}${model.size_gb ? ` · ${model.size_gb} GB` : ''}`);
  });
  if (current) add(current, current);
}

async function refreshImageModels(force = false) {
  const backend = $('images-backend').value;
  if (backend !== 'ollama') {
    renderImageModelOptions();
    return;
  }
  const key = $('api-url').value.trim();
  if (!force && STATE.imageModelsKey === key) {
    renderImageModelOptions();
    return;
  }
  if (STATE.imageModelsLoading) return;
  STATE.imageModelsLoading = true;
  try {
    const r = await API.call('list_models', key);
    STATE.imageModels = r.ok ? (r.models || []) : [];
    STATE.imageModelsKey = key;
    renderImageModelOptions();
  } catch (err) {
    STATE.imageModels = [];
    STATE.imageModelsKey = key;
    renderImageModelOptions();
  } finally {
    STATE.imageModelsLoading = false;
  }
}

// The in-game key that scans images (F8 by default), chosen per game.
const KEY_LABELS = { PageUp: 'Page Up', PageDown: 'Page Down', ScrollLock: 'Scroll Lock' };

function renderImageKey(current, keys) {
  const select = $('images-scan-key');
  if (!select || !keys) return;
  if (select.options.length !== keys.length) {
    select.innerHTML = keys.map((k) => `<option value="${esc(k)}">${esc(KEY_LABELS[k] || k)}</option>`).join('');
  }
  if (document.activeElement !== select) select.value = current || 'F8';
}

async function setImageKey(key) {
  const r = await API.call('set_image_key', currentGame(), key);
  if (!r.ok) return toast(errText(r), true);
  toast(tpl('In the game, {key} now scans the screen.', { key: KEY_LABELS[key] || key }));
  if (STATE.home && STATE.home.images) STATE.home.images.scan_key = key;
}

async function refreshImagesState() {
  const r = await askForGame((slug) => API.call('images_state', slug));
  if (!r) return;  // W25: the player switched games meanwhile
  if (!r.ok) {
    $('images-status').textContent = errText(r) || t('could not read image state');
    return;
  }
  renderImageKey(r.scan_key, r.scan_keys);
  const toggle = $('images-toggle');
  toggle.checked = !!r.enabled;
  toggle.disabled = !r.mod_installed;

  const pill = $('images-pill');
  pill.textContent = t(r.enabled ? 'on' : 'off');
  pill.className = 'pill ' + (r.enabled ? 'on' : 'off');

  const parts = [t(r.enabled ? 'enabled' : 'disabled')];
  if (!r.mod_installed) parts.push(t('install the mod first'));
  if (r.running) parts.push(t(r.retranslating ? 're-translating' : 'worker running'));
  parts.push(`${r.textures} ${t('textures')}`);
  parts.push(`${r.requests} ${t('requests')}`);
  if (r.has_cache) parts.push(`${t('cache')} v${r.cache_version}`);
  parts.push(`${t('image model:')} ${r.backend}/${r.model || t('default')}`);
  $('images-status').textContent = parts.join(' · ');

  const backendEl = $('images-backend');
  if (document.activeElement !== backendEl) backendEl.value = r.image_backend || 'text';
  const modelEl = $('images-model');
  const textUsesOllama = (r.text_backend || '') === 'ollama';
  if (document.activeElement !== modelEl) {
    // F15: an empty image model means "same as text"; the placeholder says so and
    // the text model is not written into the profile.
    modelEl.value = r.image_model || '';
  }
  STATE.imageTextModel = textUsesOllama ? (r.text_model || '') : '';
  modelEl.placeholder = r.text_model
    ? `${t('same as text:')} ${r.text_model}`
    : t('Ollama model (optional)');
  modelEl.disabled = (r.image_backend || 'text') !== 'ollama';
  renderImageModelOptions();
  if (modelEl.disabled) {
    STATE.imageModels = [];
    STATE.imageModelsKey = null;
  } else if (!STATE.imageModelsLoading && STATE.imageModelsKey !== $('api-url').value.trim()) {
    refreshImageModels();
  }

  const modelLines = (r.models || []).map(
    (m) => `${m.installed ? '✓' : '✕'} ${m.filename} (${m.size_mb} MB)`,
  );
  let modelText = modelLines.join(' · ');
  if (r.ocr_deps === 'missing') modelText += (modelText ? ' · ' : '') + t('install requirements-images.txt');
  $('images-models').textContent = r.ocr_supported === false
    ? t('OCR for this source language is not supported yet')
    : modelText;

  const dl = r.download || {};
  const progress = $('images-progress');
  const label = $('images-progress-label');
  if (dl.status === 'downloading') {
    progress.style.width = `${dl.progress || 0}%`;
    progress.className = 'bar-fill warn';
    label.textContent = `${t('downloading models:')} ${dl.file || ''} ${dl.progress || 0}%`;
  } else if (dl.status === 'installed') {
    progress.style.width = '100%';
    progress.className = 'bar-fill ok';
    label.textContent = t('OCR models ready');
  } else if (dl.status === 'error') {
    progress.style.width = '100%';
    progress.className = 'bar-fill bad';
    label.textContent = dl.error || t('model download failed');
  } else {
    progress.style.width = r.models_ready ? '100%' : '0%';
    progress.className = 'bar-fill ' + (r.models_ready ? 'ok' : '');
    label.textContent = r.ocr_supported === false
      ? t('OCR for this source language is not supported yet')
      : r.models_ready
        ? t('OCR models ready')
        : `${t('OCR models missing:')} ${r.models_total_mb} MB`;
  }

  $('img-step-1').classList.toggle('done', !!r.enabled);
  $('img-step-1-sub').textContent = r.mod_installed
    ? t(r.enabled ? 'On. After turning it off, restart the game to get the original pictures back.' : 'Off.')
    : t('Install the translation in the game first (Overview).');
  $('img-step-2').classList.toggle('done', !!r.models_ready);
  $('images-download').classList.toggle('hidden', !!r.models_ready);
  $('img-step-3').classList.toggle('muted', !r.enabled || !r.models_ready);
  $('images-scan').disabled = !r.enabled || !!r.retranslating;
  $('images-deep-scan').disabled = !r.enabled || !!r.retranslating;
  showImagesScan(r.scan);
  $('images-apply').disabled = !r.enabled;
  $('images-retranslate').disabled = !r.enabled || !!r.retranslating;
  // Works with image translation off too: the files are still in the game folder.
  STATE.imageTextures = r.textures || 0;
  $('images-clear').disabled = (!r.textures && !r.requests) || !!r.retranslating;
  $('images-download').disabled = !r.mod_installed || dl.status === 'downloading' || r.ocr_supported === false;

  STATE.imagesLog = { entries: r.log_entries, lines: r.log };
  renderImagesLog();
}

// The log of the Images tab, from the last answer (Fase 8: redrawn when the language changes).
function renderImagesLog() {
  const log = STATE.imagesLog;
  if (!log) return;
  const logEl = $('images-log');
  const atBottom = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 20;
  logEl.textContent = logBoxText(log.entries, log.lines);
  if (atBottom) logEl.scrollTop = logEl.scrollHeight;
}

async function setImagesEnabled(enabled) {
  const r = await API.call('images_enable', enabled, currentGame());
  if (!r.ok) {
    $('images-toggle').checked = !enabled;
    return toast(errText(r), true);
  }
  toast(t(enabled ? 'image translation enabled' : 'image translation disabled'));
  if (!enabled) toast(t('restart the game to restore the original textures'), true);
  refreshImagesState();
}

async function scanImages() {
  const r = await API.call('images_scan', currentGame());
  if (!r.ok) return toast(errText(r), true);
  toast(t('scan requested; keep the game open on the screen you want'));
  watchImagesScan(r.scan);
}

/* Scan progress.  The mod answers each scan batch in images/scan.status; the
   API turns that into scan.state.  While a scan runs the tab polls, and when
   it ends it says how it ended: textures found, nothing new, or no answer. */

function scanStateText(scan) {
  const n = String(scan.total || 0);
  const deep = !!scan.deep;
  switch (scan.state) {
    case 'waiting':
      return t(deep ? 'Deep scan: waiting for the game…' : 'Scan: waiting for the game…');
    case 'scanning':
      return t('Scanning… {n} texture(s) so far').replace('{n}', n);
    case 'done':
      return scan.total
        ? t('Scan finished: {n} texture(s) captured; translating them now.').replace('{n}', n)
        : t('Scan finished: nothing new on this screen.');
    case 'timeout':
      return t('The game did not answer the scan. Is it open with image translation on?');
    default:
      return '';
  }
}

function showImagesScan(scan) {
  const el = $('images-scan-state');
  if (!el || !scan) return;
  const text = scanStateText(scan);
  el.hidden = !text;
  el.textContent = text;
  const finished = scan.state === 'done' || scan.state === 'timeout';
  // W15: the scan numbers are per game. The first time a game is seen, a scan that had already
  // ended is only noted; one that is still running is announced when it ends.
  const slug = currentGame();
  const shown = STATE.imagesScanShown;
  if (!(slug in shown)) shown[slug] = finished ? scan.seq : 0;
  if (finished && scan.seq && scan.seq !== shown[slug]) {
    shown[slug] = scan.seq;
    toast(text, scan.state === 'timeout');
  }
  if (finished || scan.state === 'idle') {
    stopPoll('images-scan');
  }
}

function watchImagesScan(scan) {
  showImagesScan(scan);
  startPoll('images-scan', refreshImagesState, 1500);
}

async function deepScanImages() {
  const r = await API.call('images_deep_scan', currentGame());
  if (!r.ok) return toast(errText(r), true);
  toast(t('deep scan requested; keep the game on the screen with the missing text'));
  watchImagesScan(r.scan);
}

async function applyImages() {
  const r = await API.call('images_apply', currentGame());
  if (!r.ok) return toast(errText(r), true);
  toast(t('images apply requested'));
  refreshImagesState();
}

async function downloadImagesModels() {
  const r = await API.call('images_download_models', currentGame());
  if (!r.ok) return toast(errText(r), true);
  toast(t('downloading image models...'));
  refreshImagesState();
}

async function setImagesBackend() {
  const backend = $('images-backend').value;
  const model = $('images-model').value.trim();
  const r = await API.call('images_set_backend', backend, model, currentGame());
  if (!r.ok) return toast(errText(r), true);
  toast(tpl('image model saved: {model} — use Re-translate images to apply',
    { model: `${backend}${model ? '/' + model : ''}` }));
  if (backend === 'ollama') refreshImageModels(true);
  refreshImagesState();
}

async function retranslateImages() {
  // W19: every translated image is made again: ask first, with how many
  if (STATE.imageTextures && !window.confirm(tpl(
    'Translate all {count} translated images of this game again? It can take a while, and the current translations are replaced.',
    { count: formatCount(STATE.imageTextures) },
  ))) return;
  const r = await API.call('images_retranslate', currentGame());
  if (!r.ok) return toast(errText(r), true);
  toast(t('re-translating images in the background...'));
  refreshImagesState();
}

// For a translated picture that breaks a screen, or a screen the player wants in the original:
// everything goes, and after a restart only the screens scanned again are translated.
async function clearImages() {
  const btn = $('images-clear');
  if (btn.disabled) return;
  const ok = window.confirm(tpl(
    'Delete all {count} translated images of this game? The game shows the original pictures after you restart it; then scan only the screens you want translated again.',
    { count: formatCount(STATE.imageTextures) },
  ));
  if (!ok) return;
  btn.disabled = true;
  try {
    const r = await API.call('images_clear', currentGame());
    if (!r.ok) return toast(errText(r), true);
    toast(tpl('{count} translated images deleted. Restart the game to see the original pictures.',
      { count: formatCount(r.removed || 0) }));
  } finally {
    refreshImagesState();
  }
}
