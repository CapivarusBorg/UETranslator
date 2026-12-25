// uetl — "AI on your PC", step by step: install Ollama, start it, pick a model.
// A classic script: it shares the global scope with the others, in the order of index.html.
//
// Each step marks itself done when the app sees it is (a poll reads ollama_status every 2 s), and
// nothing is saved until the last button (as in the retranslate wizard, W7): closing at any moment
// changes nothing. Testing the picked model is a choice, never a condition: it takes a while, so the
// last button works before it, during it and after it. Its verdict on the PC comes from a measure
// (ai_setup_test: where the model ran and how many seconds per line), not from a guess by the brand
// of the card.
const AI_STEPS = ['install', 'start', 'model', 'test'];

// The step to show: the first one not done. ``status`` is an ollama_status answer; ``state`` is
// STATE.aiSetup, whose step is 'test' only after "Test this model" (with an installed model).
function aiSetupStep(status, state) {
  if (state && state.step === 'test' && state.testing) return 'test';  // it says by itself if Ollama is gone
  const st = status || {};
  if (!st.running && !st.installed) return 'install';
  if (!st.running) return 'start';
  if (state && state.step === 'test' && state.model && aiSetupIsInstalled(state, state.model)) return 'test';
  return 'model';
}

function aiSetupIsInstalled(state, model) {
  const key = modelKey(model);
  return !!key && (state.models || []).some((m) => modelKey(m.name) === key);
}

async function openAiSetup(from = '') {
  if (STATE.aiSetup) {  // already open (e.g. startOllama found no Ollama from inside it)
    await aiSetupTick();
    return;
  }
  closeMenus();
  STATE.aiSetup = {
    step: '', model: '', pulling: null, test: null, testRun: 0, warned: false, from,
    status: null, tiers: [], models: [], vramMb: null, recommended: '', chosen: false, emptyReads: 0,
    startTried: false, startAt: 0, startError: '', testing: false, busy: false, ownOpenSet: false,
  };
  openModal('ai-setup');
  renderAiSetup();
  await aiSetupTick();
  if (STATE.aiSetup) startPoll('ai-setup', aiSetupTick, 2000);
}

function closeAiSetup() {
  const s = STATE.aiSetup;
  if (s) aiSetupLeaveTest(s);
  stopPoll('ai-setup');
  STATE.aiSetup = null;
  closeModal('ai-setup');
  if (s && s.pulling) toast(t('The download continues in the background.'));
}

// One reading of the poll: where Ollama is, and the step that follows from it.
async function aiSetupTick() {
  const s = STATE.aiSetup;
  if (!s) return;
  const status = await API.call('ollama_status', $('api-url').value.trim());
  if (STATE.aiSetup !== s) return;
  if (status && status.ok) {
    s.status = status;
    STATE.ollama.installed = status.installed !== false || !!status.running;
  }
  if (s.pulling) await aiSetupPollPull(s);
  if (STATE.aiSetup !== s) return;
  const step = aiSetupStep(s.status, s);
  // Ollama was started once and is gone (closed, updated, a start that failed elsewhere): say so, with
  // "Try again". Starting it again by itself would bring back what the player just closed.
  if (step === 'start' && s.startTried && !STATE.ollama.busy && !s.startError) s.startError = t('The server is not answering');
  if (step !== s.step) return aiSetupShow(step);
  // Just after Ollama opens, its list can still come back empty (see startOllama): read it again.
  if (step === 'model' && s.tiers.length && !s.models.length && !s.pulling && s.emptyReads < 5) {
    s.emptyReads += 1;
    return aiSetupLoadModels();
  }
  renderAiSetup();
  return undefined;
}

// Enter a step: draw it and start what that step does by itself (once). Starting Ollama and the
// test are not awaited: they take long, and the poll keeps drawing (the seconds) meanwhile.
async function aiSetupShow(step) {
  const s = STATE.aiSetup;
  if (!s) return;
  s.step = step;
  if (step !== 'test') aiSetupLeaveTest(s);
  renderAiSetup();
  if (step === 'start') aiSetupStart();
  else if (step === 'model') await aiSetupLoadModels();
  else if (step === 'test' && !s.test && !s.testing) aiSetupRunTest();
}

// ------------------------------------------------------------------ install
async function aiSetupOpenDownload() {
  const r = await API.call('open_url', 'https://ollama.com/download');
  if (!r || !r.ok) toast(t('Open https://ollama.com/download in your browser.'), true);
}

// -------------------------------------------------------------------- start
// startOllama waits up to 90 s and never starts a second instance; it is called once per entry.
async function aiSetupStart() {
  const s = STATE.aiSetup;
  if (!s || s.startTried) return;
  s.startTried = true;
  s.startAt = Date.now();
  s.startError = '';
  renderAiSetup();
  const otherStart = STATE.ollama.busy;  // already starting from the Translator tab: just wait for it
  STATE.ollama.running = false;  // the poll just read it off; an older reading must not skip the start
  STATE.ollama.installed = true;
  await startOllama();
  if (STATE.aiSetup !== s) return;
  if (!STATE.ollama.running && !otherStart && !STATE.ollama.busy) {
    s.startError = STATE.ollama.error || t('could not start ollama');
  }
  await aiSetupTick();
}

function aiSetupStartAgain() {
  const s = STATE.aiSetup;
  if (!s) return;
  s.startTried = false;
  aiSetupStart();
}

// -------------------------------------------------------------------- model
async function aiSetupLoadModels() {
  const s = STATE.aiSetup;
  if (!s) return;
  const [tiers, listing] = await Promise.all([API.call('model_tiers'), API.call('list_models', $('api-url').value.trim())]);
  if (STATE.aiSetup !== s) return;
  if (!tiers || !tiers.ok) toast(errText(tiers) || t('could not list the models'), true);
  s.tiers = (tiers && tiers.ok && tiers.tiers) || [];
  s.models = (listing && listing.ok && listing.models) || [];
  s.vramMb = tiers && tiers.ok ? Number(tiers.vram_mb || 0) : null;
  s.recommended = (tiers && tiers.ok && tiers.recommended) || '';
  if (!s.chosen) {  // from an empty list the choice is not final: the next reading may have the models
    s.chosen = s.models.length > 0;
    s.model = aiSetupFirstChoice(s, (tiers && tiers.current_model) || '');
  }
  // F12: a download that started before (here, in the Translator tab or in a wizard closed since)
  if (!s.pulling) {
    const pull = await API.call('ollama_pull_state');
    if (STATE.aiSetup === s && pull && pull.ok && pull.running) {
      s.pulling = { model: pull.model, completed: pull.completed || 0, total: pull.total || 0 };
      if (!aiSetupIsInstalled(s, s.model)) {  // with nothing to use yet, it is the one to use when it arrives
        s.model = pull.model;
        s.chosen = true;
      }
    }
  }
  renderAiSetup();
}

// What comes selected: the model already chosen (the one of the settings, downloaded or not); the first
// time, the first tier (Extra light), not the recommended one, which is only marked. Nothing when the
// card could not be read (variant A of phase 0).
function aiSetupFirstChoice(s, current) {
  if (!s.vramMb) return '';
  return current || (s.tiers.length ? s.tiers[0].model : '');
}

function aiSetupPick(model) {
  const s = STATE.aiSetup;
  if (!s || s.busy) return;
  s.model = model;
  s.chosen = true;
  renderAiSetup();
}

function aiSetupTryAnyway() {
  const s = STATE.aiSetup;
  if (!s) return;
  s.warned = true;
  renderAiSetup();
}

// The models of Ollama that are not one of the four tiers of the catalog.
function aiSetupOwnModels(s) {
  const tierKeys = new Set((s.tiers || []).map((tier) => modelKey(tier.model)));
  return (s.models || []).filter((m) => !m.tier && !tierKeys.has(modelKey(m.name)));
}

async function aiSetupPull() {
  const s = STATE.aiSetup;
  if (!s || s.busy || s.pulling || !s.model) return;
  if (STATE.modelPull) {
    return toast(tpl('Downloading {model}… You can keep using the app.', { model: shortModelName(STATE.modelPull.model) }));
  }
  const r = await API.call('ollama_pull', s.model);
  if (STATE.aiSetup !== s) return undefined;
  if (!r || !r.ok) return toast(errText(r) || t('could not start the download'), true);
  s.chosen = true;
  s.pulling = { model: s.model, completed: 0, total: 0 };
  renderAiSetup();
  return undefined;
}

// The download is read by the poll of the wizard (one reading every 2 s).
async function aiSetupPollPull(s) {
  const r = await API.call('ollama_pull_state');
  if (STATE.aiSetup !== s || !r || !r.ok) return;  // F18: a failed read is not "finished"
  if (r.running) {
    s.pulling = { model: r.model || s.pulling.model, completed: r.completed || 0, total: r.total || 0 };
    return;
  }
  s.pulling = null;
  if (r.status === 'error') toast(errText(r) || t('The download failed.'), true);
  else toast(t('Model downloaded.'));
  await refreshModels(true);  // W2: the Overview and the Translator tab know the model is there
  if (STATE.aiSetup === s && s.step === 'model') await aiSetupLoadModels();
}

// --------------------------------------------------------------------- test
async function aiSetupRunTest() {
  const s = STATE.aiSetup;
  if (!s || s.testing) return;
  const run = s.testRun;
  s.testId = `${Date.now()}-${run}`;
  s.testing = true;
  s.test = null;
  renderAiSetup();
  let r;
  try {
    r = await API.call('ai_setup_test', s.model, currentGame(), s.testId);
  } catch (err) {
    r = { ok: false, error: String(err) };
  }
  if (STATE.aiSetup !== s || s.testRun !== run) return;
  s.testing = false;
  s.test = r || { ok: false };
  renderAiSetup();
}

// The test is left without waiting for it (Back, the last button, the ✕): its answer is ignored, and
// the app stops it at its next line, so it does not take the video card from the model picked instead.
function aiSetupLeaveTest(s) {
  if (s.testing) API.call('ai_setup_test_stop', s.testId);
  s.testing = false;
  s.testRun += 1;
}

function aiSetupTooSlow(test) {
  return !!test && (!test.ok || test.verdict === 'too_slow' || test.processor === 'cpu');
}

// "Keep" leaves the translator as it is; the label names it.
function aiSetupKeepLabel() {
  if (isGoogleBackend()) return t('Keep Google Translate');
  if (isOpusBackend()) return t('Keep the offline translator');
  return t('Close');
}

// The only place of the wizard that saves.
async function aiSetupUse() {
  const s = STATE.aiSetup;
  if (!s || s.busy || !s.model) return;
  const model = s.model;
  s.busy = true;
  renderAiSetup();
  try {
    const r = await API.call('set_settings', { backend: 'ollama', model });
    if (!r || !r.ok) return toast(errText(r) || t('could not save the model'), true);
    await loadSettings();
    // Opened from Add game, step 2 (the Simple choice of translator keeps that tab open): its
    // Translator line now names the AI. loadSettings redraws it too, but only as a side effect of
    // setting the window language again (the uetl:language event); this does not count on that.
    if (STATE.add && STATE.addStep === 'review') renderAddLanguages();
    await refreshModels(true);
    await refreshHome();
    if (STATE.aiSetup === s) closeAiSetup();  // not one opened again meanwhile
    toast(tpl('The AI on your PC now translates your games ({model}).', { model: shortModelName(model) }));
  } finally {
    s.busy = false;
    if (STATE.aiSetup === s) renderAiSetup();
  }
  return undefined;
}

// ------------------------------------------------------------------ buttons
function aiSetupBack() {
  const s = STATE.aiSetup;
  if (!s || s.step !== 'test' || s.busy) return;
  s.test = null;
  aiSetupShow('model');
}

// The picked model can be used: it is in Ollama. Its test is not asked for, and neither is the end of
// the download of another one (the one being downloaded is not in the list yet).
function aiSetupReady(s) {
  return !!s.model && aiSetupIsInstalled(s, s.model);
}

function aiSetupNext() {
  const s = STATE.aiSetup;
  if (!s || s.busy || !aiSetupReady(s)) return undefined;
  if (s.step === 'test' && aiSetupTooSlow(s.test)) return closeAiSetup();
  return aiSetupUse();
}

// The secondary button: the test, on the model step; after it, the other choice of the verdict.
function aiSetupAlt() {
  const s = STATE.aiSetup;
  if (!s || s.busy) return undefined;
  if (s.step === 'model') {
    if (!aiSetupReady(s)) return undefined;
    s.test = null;
    return aiSetupShow('test');
  }
  if (!s.test) return undefined;
  return aiSetupTooSlow(s.test) ? aiSetupUse() : closeAiSetup();
}

document.addEventListener('keydown', (event) => {
  const s = STATE.aiSetup;
  if (event.key !== 'Escape' || !s || s.busy || askResolve || STATE.help || event.defaultPrevented) return;
  event.preventDefault();
  closeAiSetup();
});

// ------------------------------------------------------------------- drawing
// The poll draws every 2 s. As in the Overview (W8), a block is written only when its HTML changed, so
// the focus and a click in the middle of a reading are not lost. When it did change (another model was
// picked), the focus goes back to the button of the same model.
const aiSetupHtml = {};

function aiSetupWrite(id, html) {
  if (aiSetupHtml[id] === html) return;
  aiSetupHtml[id] = html;
  const box = $(id);
  const held = document.activeElement;
  const model = held && held.dataset && held.dataset.model && box.contains(held) ? held.dataset.model : '';
  box.innerHTML = html;
  const again = model && [...box.querySelectorAll('[data-model]')].find((button) => button.dataset.model === model);
  if (again) again.focus();
}

// Everything from STATE.aiSetup, so a change of the window language draws it again (lang.js).
function renderAiSetup() {
  const s = STATE.aiSetup;
  if (!s) return;
  const at = Math.min(AI_STEPS.indexOf(s.step), 2);  // the test belongs to the model step
  AI_STEPS.forEach((name) => $('ai-' + name).classList.toggle('hidden', name !== s.step));
  document.querySelectorAll('#ai-setup .ai-steps li').forEach((li) => {
    const index = AI_STEPS.indexOf(li.dataset.step);
    li.classList.toggle('done', at >= 0 && index < at);
    li.classList.toggle('current', index === at);
  });
  if (s.step !== 'model') aiSetupWrite('ai-note', '');
  if (s.step === 'start') renderAiSetupStart(s);
  if (s.step === 'model') renderAiSetupModel(s);
  if (s.step === 'test') renderAiSetupTest(s);
  renderAiSetupFoot(s);
}

function renderAiSetupStart(s) {
  const seconds = s.startAt ? Math.round((Date.now() - s.startAt) / 1000) : 0;
  $('ai-start-msg').textContent = s.startError ? '' : tpl('Starting Ollama… {n}s', { n: seconds });
  $('ai-start-error').classList.toggle('hidden', !s.startError);
  $('ai-start-error-text').textContent = s.startError;
}

function renderAiSetupModel(s) {
  const noCard = s.vramMb === 0;
  $('ai-vram').textContent = s.vramMb ? tpl('Your video card has {gb} GB of VRAM.', { gb: (s.vramMb / 1024).toFixed(1) }) : '';
  $('ai-no-card').classList.toggle('hidden', !noCard);
  $('ai-no-card-keep').textContent = aiSetupKeepLabel();
  $('ai-choices').classList.toggle('hidden', noCard && !s.warned);
  const recommended = noCard ? '' : s.recommended;
  aiSetupWrite('ai-tiers', s.tiers.map((tier) => {
    const status = tier.installed || aiSetupIsInstalled(s, tier.model)
      ? `<span class="badge ok">${esc(t('installed'))}</span>`
      : `<span class="badge">${esc(tpl('download {gb} GB', { gb: tier.download_gb }))}</span>`;
    const best = tier.id === recommended ? ` · ${esc(t('recommended for your card'))}` : '';
    const selected = modelKey(tier.model) === modelKey(s.model);
    return `<button type="button" class="rt-tier${selected ? ' selected' : ''}" data-model="${esc(tier.model)}" aria-pressed="${selected}" onclick="aiSetupPick(this.dataset.model)">
      <span class="rt-tier-name">${esc(t(TIER_NAMES[tier.id] || tier.name))}</span>
      <span class="rt-tier-model">${esc(tier.label)}</span>
      <span class="rt-tier-facts">${esc(tierFacts(tier))}${best}</span>
      ${status}
    </button>`;
  }).join(''));
  const own = aiSetupOwnModels(s);
  const box = $('ai-own');
  box.classList.toggle('hidden', !own.length);
  if (!s.ownOpenSet && own.length) {
    box.open = own.length <= 6;  // open with a few, closed with many; then it stays as the user left it
    s.ownOpenSet = true;
  }
  $('ai-own-title').textContent = tpl('Already in your Ollama ({n})', { n: own.length });
  aiSetupWrite('ai-own-list', own.map((m) => {
    const selected = modelKey(m.name) === modelKey(s.model);
    const facts = [`${m.size_gb} GB`, fitStateLabel(m.fit)].filter(Boolean).join(' · ');
    return `<button type="button" class="rt-tier${selected ? ' selected' : ''}" data-model="${esc(m.name)}" aria-pressed="${selected}" onclick="aiSetupPick(this.dataset.model)">
      <span class="rt-tier-name">${esc(shortModelName(m.name))}</span>
      <span class="rt-tier-facts">${esc(facts)}</span>
    </button>`;
  }).join(''));
  let note = '';
  const pull = s.pulling;
  $('ai-pull').classList.toggle('hidden', !pull);
  if (pull) {
    const pct = pull.total ? Math.round((pull.completed / pull.total) * 100) : 0;
    $('ai-pull-bar').style.width = pct + '%';
    $('ai-pull-msg').textContent = pull.total
      ? tpl('Downloading {model}: {done} of {total} ({pct}%)', { model: shortModelName(pull.model), done: formatMb(pull.completed), total: formatMb(pull.total), pct })
      : tpl('Downloading {model}… You can keep using the app.', { model: shortModelName(pull.model) });
    note = esc(t('Downloading… you can keep this window open.'));
  } else if (s.model && !aiSetupIsInstalled(s, s.model) && !(noCard && !s.warned)) {
    const tier = s.tiers.find((item) => modelKey(item.model) === modelKey(s.model));
    const label = tier
      ? tpl('Download {name} ({gb} GB)', { name: t(TIER_NAMES[tier.id] || tier.name), gb: tier.download_gb })
      : tpl('Download {name}', { name: shortModelName(s.model) });
    note = `<button type="button" class="btn small primary" onclick="aiSetupPull()">${esc(label)}</button>`;
  }
  aiSetupWrite('ai-note', note);
}

function renderAiSetupTest(s) {
  const test = s.test;
  $('ai-test-wait').classList.toggle('hidden', !s.testing);
  const box = $('ai-test-result');
  box.classList.toggle('hidden', !test);
  if (!test) return;
  if (!test.ok) {
    aiSetupWrite('ai-test-result', `<div class="alert danger"><div class="alert-body">${esc(errText(test) || t('error'))}</div></div>
      <div class="row"><button type="button" class="btn" onclick="aiSetupRunTest()">${esc(t('Test again'))}</button></div>`);
    return;
  }
  const where = { gpu: t('Ran on the video card'), cpu: t('Ran on the processor'),
    mixed: tpl('Ran partly on the video card ({pct}%)', { pct: test.gpu_percent }) }[test.processor] || '';
  const shared = test.processor === 'cpu' || test.processor === 'mixed'
    ? `<p class="hint">${esc(t('Measured with the game closed. With the game open, the processor is shared and the translation gets slower.'))}</p>` : '';
  let verdict;
  if (aiSetupTooSlow(test)) {
    verdict = `<div class="alert danger" role="alert"><div class="alert-body">${esc(t('Too slow for playing on this PC. Keep Google Translate while you play; you can still use the AI later to retranslate everything with the game closed.'))}</div></div>`;
  } else if (test.verdict === 'slow') {
    verdict = `<div class="alert warn"><div class="alert-body">${esc(t('It works, but new texts will take a few seconds to appear.'))}</div></div>`;
  } else {
    verdict = `<div class="alert info"><div class="alert-body">${esc(t('Fast enough to translate while you play.'))}</div></div>`;
  }
  aiSetupWrite('ai-test-result', `<dl class="kv rt-summary">
      <dt>${esc(shortModelName(test.model))}</dt><dd>${esc(test.sample)} → ${esc(test.translation)}</dd>
    </dl>
    ${where ? `<p>${esc(where)}</p>` : ''}
    <p><strong>${esc(tpl('{s} s per line', { s: test.seconds }))}</strong> <span class="hint">${esc(tpl('{s} s to load the model', { s: test.load_seconds }))}</span></p>
    ${shared}
    ${verdict}
    <div class="row"><button type="button" class="btn small" onclick="aiSetupRunTest()">${esc(t('Test again'))}</button></div>`);
}

function renderAiSetupFoot(s) {
  const back = $('ai-back');
  const alt = $('ai-alt');
  const next = $('ai-next');
  const ready = aiSetupReady(s);
  const listHidden = s.vramMb === 0 && !s.warned;
  back.classList.toggle('hidden', s.step !== 'test');
  back.disabled = s.busy;
  next.classList.toggle('hidden', !(s.step === 'model' && !listHidden) && s.step !== 'test');
  next.disabled = s.busy || !ready;
  next.textContent = t('Use the AI to translate');
  alt.classList.add('hidden');
  alt.disabled = s.busy;
  if (s.step === 'model') {
    alt.textContent = t('Test this model');
    alt.classList.toggle('hidden', !ready || listHidden);
    return;
  }
  if (s.step !== 'test' || !s.test) return;  // while it measures, the main button already works
  if (aiSetupTooSlow(s.test)) {
    next.textContent = aiSetupKeepLabel();
    alt.textContent = t('Use the AI anyway');
    alt.classList.remove('hidden');
  } else if (s.test.verdict === 'slow') {
    alt.textContent = aiSetupKeepLabel();
    alt.classList.remove('hidden');
  }
}
