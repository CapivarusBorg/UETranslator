// uetl — the retranslate wizard of the Texts tab.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ---------------------------------------------------------- retranslate wizard
// For players who want a better translation than the one made while playing:
// pick a model on this PC (often a bigger one, with the game closed), let the
// AI write the style of this game from the collected text, then translate
// everything again with both.
const RT_STEPS = ['model', 'style', 'run'];

async function openRetranslateWizard() {
  // Its button is off while a translation runs (setRetranslateOff): no second one on top of it.
  if ($('btn-retranslate-ai').disabled) return;
  const slug = currentGame();
  if (!slug) return toast(t('Add a game first.'), true);
  closeMenus();
  STATE.rt = { slug, step: 'model', tier: '', tiers: [], busy: false, pullTimer: null, recommended: '' };
  $('rt-sub').textContent = tpl('Game: {name}', { name: gameTitle(slug) });
  openModal('rt-wizard');
  rtShowStep('model');
  // F11: the wizard says "the game is open" from a fresh reading, not from the last visit to the overview.
  await refreshHome();
  await rtLoadTiers();
}

function closeRetranslateWizard() {
  if (STATE.rt) clearTimeout(STATE.rt.pullTimer);
  STATE.rt = null;
  closeModal('rt-wizard');
}

function rtShowStep(step) {
  const rt = STATE.rt;
  if (!rt) return;
  rt.step = step;
  RT_STEPS.forEach((name) => $('rt-' + name).classList.toggle('hidden', name !== step));
  const at = RT_STEPS.indexOf(step);
  document.querySelectorAll('#rt-wizard .rt-steps li').forEach((li) => {
    const index = RT_STEPS.indexOf(li.dataset.step);
    li.classList.toggle('done', index < at);
    li.classList.toggle('current', index === at);
  });
  $('rt-back').classList.toggle('hidden', at === 0);
  $('rt-next').textContent = step === 'run' ? t('Retranslate everything') : t('Next');
  $('rt-note').textContent = '';
  rtUpdateNext();
}

function rtSelectedTier() {
  const rt = STATE.rt;
  return rt ? rt.tiers.find((tier) => tier.id === rt.tier) : null;
}

function rtUpdateNext() {
  const rt = STATE.rt;
  if (!rt) return;
  let ready = !rt.busy;
  if (rt.step === 'model') {
    const tier = rtSelectedTier();
    ready = ready && !!tier && tier.installed && rt.serverOk;
  }
  $('rt-next').disabled = !ready;
}

async function rtLoadTiers() {
  const rt = STATE.rt;
  const r = await API.call('model_tiers');
  if (!STATE.rt || STATE.rt !== rt) return;
  if (!r.ok) return toast(errText(r) || t('could not list the models'), true);
  rt.tiers = r.tiers || [];
  rt.serverOk = !!r.server_ok;
  rt.recommended = r.recommended_closed || '';
  if (!rt.tier) {
    const current = rt.tiers.find((tier) => tier.model === r.current_model && r.backend === 'ollama');
    rt.tier = current ? current.id : (r.recommended_closed || 'extra_light');
  }
  $('rt-ollama-off').classList.toggle('hidden', rt.serverOk);
  $('rt-game-open').classList.toggle('hidden', !(STATE.home && STATE.home.game_running));
  $('rt-vram').textContent = r.vram_mb
    ? tpl('Your video card has {gb} GB of VRAM.', { gb: (r.vram_mb / 1024).toFixed(1) })
    : '';
  rtRenderTiers(rt.recommended);
  rtUpdateNext();
  // F12: a download that started before the wizard was closed is still running.
  if (!rt.pulling) {
    const pull = await API.call('ollama_pull_state');
    const tier = rtSelectedTier();
    if (STATE.rt === rt && pull && pull.ok && pull.running && tier && pull.model === tier.model) {
      rt.pulling = true;
      $('rt-pull').classList.remove('hidden');
      $('rt-note').textContent = t('Downloading… you can keep this window open.');
      rtPollPull();
    }
  }
}

function rtRenderTiers(recommended) {
  const rt = STATE.rt;
  $('rt-tiers').innerHTML = rt.tiers.map((tier) => {
    const status = tier.installed
      ? `<span class="badge ok">${esc(t('installed'))}</span>`
      : `<span class="badge">${esc(tpl('download {gb} GB', { gb: tier.download_gb }))}</span>`;
    const best = tier.id === recommended ? ` · ${esc(t('recommended for your card'))}` : '';
    return `<button class="rt-tier${tier.id === rt.tier ? ' selected' : ''}" data-tier="${esc(tier.id)}" onclick="rtPickTier(this.dataset.tier)">
      <span class="rt-tier-name">${esc(t(TIER_NAMES[tier.id] || tier.name))}</span>
      <span class="rt-tier-model">${esc(tier.label)}</span>
      <span class="rt-tier-facts">${esc(tierFacts(tier))}${best}</span>
      ${status}
    </button>`;
  }).join('');
  const tier = rtSelectedTier();
  const pulling = rt.pulling;
  if (tier && !tier.installed && rt.serverOk && !pulling) {
    $('rt-note').innerHTML = `<button class="btn small primary" onclick="rtPull()">${esc(tpl('Download {name} ({gb} GB)', { name: t(TIER_NAMES[tier.id] || tier.name), gb: tier.download_gb }))}</button>`;
  } else if (!pulling) {
    $('rt-note').textContent = '';
  }
}

function rtPickTier(id) {
  const rt = STATE.rt;
  if (!rt || rt.pulling) return;
  rt.tier = id;
  // F12: keep marking the tier that "fits your card" after choosing another one.
  rtRenderTiers(rt.recommended);
  rtUpdateNext();
}

async function rtStartOllama() {
  await startOllama();
  if (STATE.rt) await rtLoadTiers();
}

async function rtPull() {
  const rt = STATE.rt;
  const tier = rtSelectedTier();
  if (!rt || !tier) return;
  const r = await API.call('ollama_pull', tier.model);
  if (!r.ok) return toast(errText(r) || t('could not start the download'), true);
  rt.pulling = true;
  $('rt-pull').classList.remove('hidden');
  $('rt-note').textContent = t('Downloading… you can keep this window open.');
  rtPollPull();
}

function rtPollPull() {
  const rt = STATE.rt;
  if (!rt) return;
  clearTimeout(rt.pullTimer);
  rt.pullTimer = setTimeout(async () => {
    const r = await API.call('ollama_pull_state');
    if (!STATE.rt || STATE.rt !== rt) return;
    // A failed read is {ok:false} (F18), not "finished": try again instead of calling it a success.
    if (!r || !r.ok) return rtPollPull();
    const pct = r.total ? Math.round((r.completed / r.total) * 100) : 0;
    $('rt-pull-bar').style.width = pct + '%';
    $('rt-pull-msg').textContent = r.total
      ? `${formatMb(r.completed)} / ${formatMb(r.total)} (${pct}%)`
      : (r.status || '');
    if (r.running) return rtPollPull();
    rt.pulling = false;
    $('rt-pull').classList.add('hidden');
    if (r.status === 'error') {
      $('rt-note').textContent = '';
      toast(errText(r) || t('The download failed.'), true);
    } else {
      toast(t('Model downloaded.'));
    }
    // W2: the list of models that are in Ollama, which the overview reads ("is not downloaded yet")
    await refreshModels(true);
    if (STATE.rt === rt) await rtLoadTiers();
  }, 1000);
}

async function rtBack() {
  const rt = STATE.rt;
  if (!rt || rt.busy) return;
  const at = RT_STEPS.indexOf(rt.step);
  if (at > 0) rtShowStep(RT_STEPS[at - 1]);
  if (rt.step === 'model') rtLoadTiers();
}

async function rtNext() {
  const rt = STATE.rt;
  if (!rt || rt.busy) return;
  if (rt.step === 'model') {
    const tier = rtSelectedTier();
    if (!tier) return;
    rt.busy = true;
    rtUpdateNext();
    try {
      // W7: nothing is saved yet; the model becomes the translator only in the last step (rtRun),
      // so closing the wizard really changes nothing.
      const s = await API.call('get_settings', rt.slug);
      if (STATE.rt !== rt) return undefined;
      $('rt-style-text').value = (s && s.ok && s.style) || '';
      rtShowStep('style');
    } finally {
      rt.busy = false;
      rtUpdateNext();
    }
    return;
  }
  if (rt.step === 'style') {
    rt.busy = true;
    rtUpdateNext();
    try {
      await rtLoadSummary();  // W7: the style is saved with the model, in rtRun
      rtShowStep('run');
    } finally {
      rt.busy = false;
      rtUpdateNext();
    }
    return;
  }
  if (rt.step === 'run') await rtRun();
}

async function rtAutoStyle() {
  const rt = STATE.rt;
  if (!rt || rt.busy) return;
  const btn = $('rt-style-auto');
  rt.busy = true;
  rtUpdateNext();
  btn.disabled = true;
  const started = Date.now();
  btn.textContent = t('writing the style…');
  const timer = setInterval(() => {
    btn.textContent = `${t('writing the style…')} ${Math.round((Date.now() - started) / 1000)}s`;
  }, 1000);
  try {
    // W7: written by the model picked in the wizard, which is not saved yet
    const tier = rtSelectedTier();
    const r = await API.call('suggest_style', rt.slug, 48, tier ? tier.model : null);
    if (!r.ok) return toast(errText(r) || t('could not write the style'), true);
    if (STATE.rt === rt) $('rt-style-text').value = r.style;
  } catch (err) {
    toast(tpl('could not write the style: {error}', { error: err }), true);
  } finally {
    clearInterval(timer);
    btn.disabled = false;
    btn.textContent = t('Write it from the collected texts');
    if (STATE.rt === rt) {
      rt.busy = false;
      rtUpdateNext();
    }
  }
}

async function rtLoadSummary() {
  const rt = STATE.rt;
  const r = await API.call('progress', rt.slug);
  const stats = (r && r.stats) || {};
  const tier = rtSelectedTier();
  $('rt-sum-model').textContent = tier ? `${t(TIER_NAMES[tier.id] || tier.name)} — ${tier.label}` : '—';
  $('rt-sum-translated').textContent = formatCount(stats.translated || 0);
  $('rt-sum-pending').textContent = formatCount(stats.pending || 0);
  $('rt-sum-failed').textContent = formatCount(stats.failed || 0);
}

async function rtRun() {
  const rt = STATE.rt;
  const ok = window.confirm(t('Translate everything again now? Translations you fixed by hand are replaced too.'));
  if (!ok) return;
  const tier = rtSelectedTier();
  if (!tier) return;
  rt.busy = true;
  rtUpdateNext();
  try {
    // W7: only now the choices of the wizard are saved. The model becomes the translator of every
    // game (Translator tab); the style belongs to this game.
    const model = await API.call('set_settings', { backend: 'ollama', model: tier.model });
    if (!model.ok) return toast(errText(model) || t('could not save the model'), true);
    const style = await API.call('set_settings', { style: $('rt-style-text').value.trim(), slug: rt.slug });
    if (!style.ok) return toast(errText(style) || t('could not save the style'), true);
    await loadSettings();
    renderTranslationBackend();
    await refreshModels(true);  // W2: the overview knows the model is there
    await reloadGameStyle();
  } finally {
    if (STATE.rt === rt) {
      rt.busy = false;
      rtUpdateNext();
    }
  }
  // Everything: the translated texts, the waiting ones and the failed ones.
  const r = await API.call('translate_pending', rt.slug, 0, true);
  if (!r.ok) return toast(errText(r) || t('Could not start.'), true);
  closeRetranslateWizard();
  showTab('entries');
  startRestyleBar();
  toast(t('Retranslating in the background. You can keep using the app.'));
  pollRestyle(rt.slug);
}

async function testPhrase() {
  const text = $('phrase-in').value.trim();
  if (!text) return;
  $('phrase-out').textContent = t('translating...');
  const r = await API.call('test_phrase', text, currentGame());
  $('phrase-out').innerHTML = r.ok
    ? `${esc(r.translation)} <span class="hint">(${esc(r.seconds)}s · ${esc(r.lang)})</span>`
    : `<span class="badge bad">${esc(t('error'))}</span> ${esc(errText(r))}`;
}
