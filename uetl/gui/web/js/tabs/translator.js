// uetl — the Translator tab: backend cards and settings.
// A classic script: it shares the global scope with the others, in the order of index.html.

function isOpusBackend() {
  return $('api-backend').value === 'opus_mt';
}

function isGoogleBackend() {
  return $('api-backend').value === 'google';
}

function googleEndpointLabel() {
  return t('Endpoint: {host}{path} — no key, no account.')
    .replace('{host}', 'translate.googleapis.com')
    .replace('{path}', '/translate_a/single');
}

function renderTranslationBackend() {
  const offline = isOpusBackend();
  const web = isGoogleBackend();
  const local = !offline && !web; // Ollama / OpenAI-compatible
  const game = STATE.games.find((item) => item.slug === STATE.current);
  $('ollama-bar').style.display = local ? '' : 'none';
  $('online-settings').style.display = local ? '' : 'none';
  $('opus-settings').style.display = offline ? '' : 'none';
  $('google-settings').style.display = web ? '' : 'none';
  $('vram-card').style.display = local ? '' : 'none';
  $('google-model-path').textContent = web ? googleEndpointLabel() : '';
  renderBackendCards(game);
}

// The three cards stand for the hidden #api-backend select. Each one says
// whether it can translate the current game's pair.
function renderBackendCards(game) {
  const value = $('api-backend').value;
  document.querySelectorAll('.backend-card').forEach((card) => {
    const on = card.dataset.backend === value;
    card.classList.toggle('selected', on);
    card.querySelector('input').checked = on;
  });
  const set = (id, state, text) => {
    const el = $(id);
    el.className = 'backend-card-pair ' + state;
    el.textContent = text;
  };
  if (!game) {
    ['bc-google', 'bc-opus_mt', 'bc-ollama'].forEach((id) => set(id, '', ''));
    return;
  }
  const source = game.source_lang || 'ja';
  const target = game.lang || 'en';
  const pair = `${nativeLabel(source)} → ${nativeLabel(target)}`;
  const vars = { game: gameTitle(game), pair };
  set('bc-google', 'ok', tpl('{game}: {pair} works', vars));
  const offline = STATE.offlinePairs.find((item) => item.source === source && item.target === target);
  if (!offline) set('bc-opus_mt', 'bad', tpl('{game}: no model for {pair}', vars));
  else if (offline.installed) set('bc-opus_mt', 'ok', tpl('{game}: {pair} works', vars));
  else set('bc-opus_mt', 'ok', tpl('{game}: {pair} works after a {size} download', { ...vars, size: formatMb(offline.size_bytes) }));
  set('bc-ollama', 'warn', tpl('{game}: {pair} depends on the model you pick', vars));
}

function pickBackend(value) {
  const select = $('api-backend');
  const game = STATE.games.find((g) => g.slug === STATE.current);
  if (select.value === value) return renderBackendCards(game);
  if (value === 'ollama') {
    // Easy mode 3.2: the card goes back to the translator in use until the AI is known to be ready
    // (saving 'ollama' with no model, or with Ollama off, is what left the Overview "Almost ready").
    renderBackendCards(game);
    return pickAiBackend();
  }
  select.value = value;
  return selectBackend();
}

// The AI card: switch at once when Ollama answers and the model of the settings is in it; otherwise
// the setup walks through what is missing, and the translator stays as it was.
async function pickAiBackend() {
  if (await aiBackendReady()) {
    $('api-backend').value = 'ollama';
    return selectBackend();
  }
  return openAiSetup('ai');
}

async function aiBackendReady() {
  // An OpenAI-compatible server (…/v1) has no Ollama to ask: it is switched to as before.
  if (/\/v1(\/|$)/.test($('api-url').value.trim())) return true;
  const model = $('api-model').value.trim();
  if (!model) return false;
  const status = await refreshOllamaState();
  if (!status || !status.running) return false;
  const listing = await refreshModels(true);
  return !!(listing && listing.ok && (listing.models || []).some((m) => modelKey(m.name) === modelKey(model)));
}

// ------------------------------------------------------------------------- AI
async function loadSettings() {
  const r = await API.call('get_settings', currentGame());
  if (!r.ok) return toast(errText(r), true);
  $('api-backend').value = r.backend || 'ollama';
  $('api-url').value = r.url || '';
  $('api-model').value = r.model || '';
  $('api-batch').value = r.batch ?? 4;
  $('api-ctx').value = r.num_ctx ?? 4096;
  $('api-predict').value = r.num_predict ?? 1024;
  $('api-temp').value = r.temperature ?? 0.2;
  $('api-keep').value = r.keep_alive || '2m';
  $('api-split').value = r.split_lines || 'auto';
  showGameStyle(r);
  $('api-glossary').value = Object.entries(r.glossary || {}).map(([k, v]) => `${k}=${v}`).join('\n');
  STATE.settingRanges = r.ranges || {};
  applySettingRanges();
  if (r.ui_lang && window.UETL_I18N) {
    window.UETL_I18N.set(r.ui_lang);
    renderLangMenu();
  }
  loadUiMode(r);  // easy mode 7: read once, then the window keeps it
  STATE.suggestedTiers = r.suggested_tiers || [];
  renderSuggestedModels();
  loadTierFit();
  refreshModelFit();
  renderTranslationBackend();
  STATE.settingsLoaded = true;
}

// How heavy each recommended tier is, shown before its VRAM use.

// How a model sits on the player's video card (the "fit" of a model_tiers tier and the
// "level" of model_fit): the short label shown next to what the model uses.
const FIT_LABELS = {
  fits: 'fits while playing',
  try: 'can try while playing, may be slow',
  closed_only: 'only with the game closed',
  no: 'does not fit',
};

function fitStateLabel(level) {
  return FIT_LABELS[level] ? t(FIT_LABELS[level]) : '';
}

// "uses ~3.3 GB · can try while playing, may be slow"; just the size when the card cannot be read.
function tierFacts(tier) {
  const state = fitStateLabel(tier.fit);
  return tpl('uses ~{vram} GB', { vram: tier.vram_gb }) + (state ? ` · ${state}` : '');
}

// What the player's card says about each suggestion, and which one to recommend.
async function loadTierFit() {
  const r = await API.call('model_tiers');
  if (!r || !r.ok) return;
  STATE.tierFit = {
    recommended: r.recommended || '',
    fit: Object.fromEntries((r.tiers || []).map((tier) => [tier.id, tier.fit])),
    vramMb: Number(r.vram_mb || 0),  // 0: no card could be read (renderModelFit says so)
  };
  renderSuggestedModels();
  renderModelFit();
}

function renderSuggestedModels() {
  const box = $('suggested');
  if (!box) return;
  const installed = STATE.installedModels || null;
  const card = STATE.tierFit || { recommended: '', fit: {} };
  const inUse = modelKey($('api-model').value);
  box.innerHTML = (STATE.suggestedTiers || []).map((tier) => {
    const meta = [tier.params, tier.quant].filter(Boolean).join(' ');
    const isInstalled = !!installed && installed.has(modelKey(tier.model));
    // Easy mode 5.2: one main button per row. A download sets the model at its end (pollModelPull).
    let action = '';
    if (installed && isInstalled && modelKey(tier.model) === inUse) {
      action = `<span class="badge ok">${esc(t('in use'))}</span>`;
    } else if (installed && isInstalled) {
      action = `<button type="button" class="btn small primary" data-use="${esc(tier.model)}">${esc(t('Use'))}</button>`;
    } else if (installed) {
      action = `<button type="button" class="btn small" data-download="${esc(tier.model)}"${STATE.modelPull ? ' disabled' : ''}` +
        ` title="${esc(t('Download this model into Ollama'))}">` +
        `${esc(tpl('Download and use ({gb} GB)', { gb: tier.size_gb }))}</button>`;
    }
    const best = tier.id === card.recommended
      ? `<span class="badge ok">${esc(t('recommended for your card'))}</span>`
      : '';
    const tip = `${tier.label} · ${tier.model}${meta ? ' · ' + meta : ''} · ${tier.size_gb} GB · ` +
      tierFacts({ ...tier, fit: card.fit[tier.id] });
    return `<div class="suggest-row">
      <span class="suggest-weight w-${esc(tier.id)}">${esc(t(TIER_NAMES[tier.id] || tier.name))}</span>
      <span class="suggest-vram">${esc(tpl('{gb} GB VRAM', { gb: tier.vram_gb }))}</span>
      <span class="suggest-model" title="${esc(tip)}">${esc(shortModelName(tier.model))}` +
        (meta ? `<span class="muted">${esc(meta)}</span>` : '') +
        `<span class="muted">${tier.size_gb} GB</span></span>
      ${best}
      ${action}
    </div>`;
  }).join('');
  box.querySelectorAll('button[data-use]').forEach((button) => {
    button.addEventListener('click', () => pickModel(button.dataset.use));
  });
  box.querySelectorAll('button[data-download]').forEach((button) => {
    button.addEventListener('click', () => downloadModel(button.dataset.download));
  });
}

// Easy mode 5.1: the models of Ollama that are not one of the four tiers ("Other models in your Ollama").
function otherInstalledModels(models) {
  const tierKeys = new Set((STATE.suggestedTiers || []).map((tier) => modelKey(tier.model)));
  return (models || []).filter((m) => !tierKeys.has(modelKey(m.name)));
}

// The list of the other models opens by itself when the model in use is not one of the four tiers.
function openInstalledIfNeeded() {
  const model = modelKey($('api-model').value);
  const tierKeys = new Set((STATE.suggestedTiers || []).map((tier) => modelKey(tier.model)));
  $('installed-wrap').open = !!model && !tierKeys.has(model);
}

function parseGlossary(text) {
  const out = {};
  text.split('\n').forEach((line) => {
    const idx = line.indexOf('=');
    if (idx > 0) {
      const key = line.slice(0, idx).trim();
      const value = line.slice(idx + 1).trim();
      if (key && value) out[key] = value;
    }
  });
  return out;
}

// W22: the number boxes and the key of the range table (C14) they are checked against.
const NUMBER_FIELDS = { 'api-batch': 'batch', 'api-ctx': 'num_ctx', 'api-predict': 'num_predict', 'api-temp': 'temperature' };

function applySettingRanges() {
  Object.entries(NUMBER_FIELDS).forEach(([id, key]) => {
    const range = (STATE.settingRanges || {})[key];
    const el = $(id);
    if (!range || !el) return;
    el.setAttribute('min', String(range.low));
    el.setAttribute('max', String(range.high));
  });
}

// The first number box outside its range, as the message set_settings would give ('' when all fit).
// An empty box is fine: it keeps the default.
function settingRangeError() {
  for (const [id, key] of Object.entries(NUMBER_FIELDS)) {
    const range = (STATE.settingRanges || {})[key];
    const text = String($(id).value ?? '').trim();
    if (!range || text === '') continue;
    const value = Number(text);
    if (!Number.isFinite(value) || value < range.low || value > range.high
        || (range.integer && !Number.isInteger(value))) {
      return msgText('setting_out_of_range', { key, low: range.low, high: range.high },
        `${key} must be a number between ${range.low} and ${range.high}`);
    }
  }
  return '';
}

// W6: the settings are saved a moment after typing stops, not only when leaving the tab.
let settingsSaveTimer = null;
function scheduleSettingsSave() {
  clearTimeout(settingsSaveTimer);
  settingsSaveTimer = setTimeout(() => {
    settingsSaveTimer = null;
    saveSettings(true);
  }, 800);
}

function setupSettingsAutosave() {
  ['api-style', 'api-glossary', 'api-batch', 'api-ctx', 'api-predict', 'api-temp', 'api-keep'].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.addEventListener('input', scheduleSettingsSave);
    el.addEventListener('change', scheduleSettingsSave);
  });
  // the server address is saved once it is typed out (change), not on every letter
  const url = $('api-url');
  if (url) url.addEventListener('change', scheduleSettingsSave);
}

// An empty box keeps the default.
function numberOr(raw, fallback) {
  const text = String(raw ?? '').trim();
  return text === '' ? fallback : Number(text);
}

// Empty box keeps the default; 0 is a real value ("literal and repeatable").
function temperatureValue(raw) {
  const text = String(raw ?? '').trim();
  if (text === '') return 0.2;
  const value = Number(text);
  return Number.isFinite(value) ? value : 0.2;
}

async function saveSettings(quiet = false, allowMissingModel = false) {
  if (quiet && !STATE.settingsLoaded) return false;
  clearTimeout(settingsSaveTimer);  // this save covers the one that was waiting
  settingsSaveTimer = null;
  STATE.settingsError = '';  // why the last save failed (the game switch says it)
  const rangeError = settingRangeError();
  if (rangeError) {
    STATE.settingsError = rangeError;
    // W22: a number out of range is said here, and nothing is sent
    showSettingsMsg(rangeError, true);
    if (!quiet) toast(rangeError, true);
    return false;
  }
  const data = {
    backend: $('api-backend').value || 'ollama',
    url: $('api-url').value.trim() || 'http://127.0.0.1:11434/api/generate',
    model: $('api-model').value.trim(),
    batch: numberOr($('api-batch').value, 4),
    num_ctx: numberOr($('api-ctx').value, 4096),
    num_predict: numberOr($('api-predict').value, 1024),
    temperature: temperatureValue($('api-temp').value),
    keep_alive: $('api-keep').value.trim() || '2m',
    split_lines: $('api-split').value || 'auto',
    glossary: parseGlossary($('api-glossary').value),
  };
  // The style belongs to one game. Save it only while the box shows the current
  // game: a stale box (after switching/adding/deleting) must not write into it.
  if (!STATE.styleGame || STATE.styleGame === currentGame()) {
    data.style = $('api-style').value;
    data.slug = STATE.styleGame || currentGame();
  }
  if (!data.model && data.backend === 'ollama' && !allowMissingModel) {
    // F14: the model may not be picked yet; the style and the glossary still
    // belong to the game and are saved without it.
    const partial = { glossary: data.glossary };
    if (data.style !== undefined) {
      partial.style = data.style;
      partial.slug = data.slug;
    }
    const saved = await API.call('set_settings', partial);
    if (saved.ok) {
      showSettingsMsg(quiet ? t('saved automatically') : t('saved'));
      if (!quiet) toast(t('style and glossary saved; pick a model to translate'), true);
    } else {
      // W6: a quiet save that failed is said where the settings are, and stays there
      STATE.settingsError = errText(saved);
      showSettingsMsg(errText(saved), true);
      if (!quiet) toast(errText(saved), true);
    }
    return !!saved.ok;
  }
  const r = await API.call('set_settings', data);
  if (r.ok) {
    showSettingsMsg(warnText(r)
      ? tpl('saved; {warning}', { warning: warnText(r) })
      : (quiet ? t('saved automatically') : t('saved')));
    if (warnText(r)) toast(warnText(r), true);
    else if (!quiet) toast(t('settings saved'));
    if (r.unload_state === 'unloaded' && !isOpusBackend()) await refreshModels(true);
  } else {
    STATE.settingsError = errText(r);
    showSettingsMsg(errText(r), true);  // W6
    if (!quiet) toast(errText(r), true);
  }
  if (r.ok && !isOpusBackend()) await refreshOllamaState();
  return !!r.ok;
}

async function selectBackend() {
  renderTranslationBackend();
  try {
    const saved = await saveSettings(true, true);
    if (!saved) return toast(t('could not save the selected backend'), true);
    if (isOpusBackend()) await refreshOpusModelStatus();
    else if (!isGoogleBackend()) await refreshModels(true);
    await updateRestyleLabel();
  } catch (err) {
    toast(tpl('could not select the translation backend: {error}', { error: err }), true);
  }
}

// ``sticky`` (an error) stays until the next save; "saved" goes away by itself.
function showSettingsMsg(text, sticky = false) {
  const el = $('settings-msg');
  el.textContent = text;
  el.classList.toggle('bad', !!(sticky && text));
  clearTimeout(STATE.settingsTimer);
  if (text && !sticky) STATE.settingsTimer = setTimeout(() => { el.textContent = ''; }, 2600);
}
