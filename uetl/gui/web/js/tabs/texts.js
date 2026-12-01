// uetl — the Texts tab: style, retranslating, translating the queue and the table of entries.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ------------------------------------------------------- style / retranslate
// The style guide is saved per game; the box always shows the current game's.
function showGameStyle(r) {
  STATE.styleGame = r.style_game || '';
  $('api-style').value = r.style || '';
  renderStyleGame();
}

// W16: the "Style of X" label, drawn again when the window language changes.
function renderStyleGame() {
  const label = $('style-game');
  if (label) {
    label.textContent = STATE.styleGame ? tpl('Style of "{name}"', { name: STATE.styleGame }) : '';
  }
}

async function reloadGameStyle() {
  const r = await API.call('get_settings', currentGame());
  if (r && r.ok) showGameStyle(r);
}

async function autofillStyle() {
  const btn = $('btn-style-auto');
  if (btn.disabled) return;
  // W19: a style already in the box (often written by hand) is replaced and saved: ask first
  const lines = $('api-style').value.split('\n').filter((line) => line.trim()).length;
  if (lines && !window.confirm(tpl(
    'Replace the style in the box ({n} lines) with one the AI writes from the collected texts? The current one is lost.',
    { n: lines },
  ))) return;
  const slug = currentGame();
  const label = btn.textContent;
  const started = Date.now();
  btn.disabled = true;
  btn.textContent = t('writing the style…');
  const tick = setInterval(() => {
    btn.textContent = `${t('writing the style…')} ${Math.round((Date.now() - started) / 1000)}s`;
  }, 1000);
  try {
    const r = await API.call('suggest_style', slug);
    if (!r.ok) return toast(errText(r) || t('could not write the style'), true);
    if (slug !== currentGame()) {
      // F2: the AI wrote it from another game's text; do not touch this game's style.
      return toast(tpl('the style was written for {name}; nothing was saved', { name: gameTitle(slug) }), true);
    }
    $('api-style').value = r.style;
    await saveSettings(true);
    toast(tpl('style written from {n} lines in {s}s', { n: r.samples, s: r.seconds }));
  } catch (err) {
    toast(tpl('could not write the style: {error}', { error: err }), true);
  } finally {
    clearInterval(tick);
    btn.disabled = false;
    btn.textContent = label;
  }
}

let restylePoll = null;
let restyleSeen = { done: -1, at: 0 };

// The two ways to translate everything again go off together: "Retranslate everything with AI" on the
// filter row (the wizard) and "Retranslate everything" in the ⋯ menu (the selected translator).
// Off while a translation runs, of this game or of another, and while the game has no text.
function setRetranslateOff(off) {
  $('btn-restyle').disabled = off;
  $('btn-retranslate-ai').disabled = off;
}

async function updateRestyleLabel() {
  const r = await API.call('progress', currentGame());
  stateRestyle(r);
}

function stateRestyle(r) {
  if (!r || !r.ok) return;
  const btn = $('btn-restyle');
  const bar = $('restyle-bar');
  const p = r.progress || {};
  // "Retranslate everything" takes every text: translated, waiting and failed.
  const total = (r.stats && r.stats.total) || 0;
  STATE.entryTotal = total;
  STATE.entryStats = r.stats || null;
  renderEntryCounts();
  const stopBtn = $('btn-restyle-stop');
  // W3: the job is global. Another game's job is said by name, without its numbers and without a
  // Stop (that Stop would stop the other game's work), and this game cannot start one meanwhile.
  if (p.running && p.slug && p.slug !== currentGame()) {
    $('restyle-msg').textContent = tpl('Translating {name}… this game can be translated when it finishes.',
      { name: gameTitle(p.slug) });
    bar.classList.remove('hidden');
    stopBtn.classList.add('hidden');
    setRetranslateOff(true);
    btn.textContent = t('Retranslating…');
    return;
  }
  stopBtn.classList.remove('hidden');
  if (p.running) {
    const done = p.done || 0;
    const total = p.total || 0;
    // A stalled counter is the only way to tell "slow" from "hung".
    if (done !== restyleSeen.done) restyleSeen = { done, at: Date.now() };
    const pct = total ? Math.round((done / total) * 100) : 0;
    const idle = restyleSeen.at ? Math.round((Date.now() - restyleSeen.at) / 1000) : 0;
    const body = total
      ? tpl('Translating: {done} of {total} ({pct}%)', { done, total, pct })
      : t('preparing the batch…');
    const stalled = idle >= 20 ? ` · ${idle}s` : '';
    $('restyle-msg').textContent = body + stalled;
    bar.classList.remove('hidden');
    setRetranslateOff(true);
    btn.textContent = t('Retranslating…');
    // F5: a translation that starts from anywhere has a working "Stop".
    if (!STATE.stopping) $('btn-restyle-stop').disabled = false;
    return;
  }
  STATE.stopping = false;
  restyleSeen = { done: -1, at: 0 };
  if (!restylePoll) bar.classList.add('hidden');
  setRetranslateOff(total === 0);
  $('btn-restyle-stop').disabled = false;
  btn.textContent = total
    ? tpl('Retranslate everything ({count})…', { count: formatCount(total) })
    : t('Nothing translated yet');
}

// Every translation that fills the bar starts the same way. No second one can be started from the
// Texts tab meanwhile; the progress read that follows the job turns the buttons back on.
function startRestyleBar() {
  STATE.stopping = false;
  setRetranslateOff(true);
  $('restyle-bar').classList.remove('hidden');
  $('btn-restyle-stop').disabled = false;
  $('restyle-msg').textContent = t('preparing the batch…');
}

async function retranslateAll() {
  const btn = $('btn-restyle');
  if (btn.disabled) return;
  const ok = window.confirm(tpl(
    'Translate all {count} texts again, including the waiting and the failed ones? This replaces the current translations, including the ones you fixed by hand.',
    { count: formatCount(STATE.entryTotal) },
  ));
  if (!ok) return;
  startRestyleBar();
  const slug = currentGame();
  const r = await API.call('translate_pending', slug, 0, true);
  if (!r.ok) {
    $('restyle-bar').classList.add('hidden');
    toast(errText(r) || t('Could not start.'), true);
    return updateRestyleLabel();
  }
  toast(t('Retranslating in the background. You can keep using the app.'));
  pollRestyle(slug);
}

async function stopTranslating() {
  const btn = $('btn-restyle-stop');
  btn.disabled = true;
  STATE.stopping = true;
  await API.call('translate_stop');
  $('restyle-msg').textContent = t('Stopping after the current batch…');
}

// W13: a failed read ({ok:false}) is not "finished": try again a few times before giving up.
const POLL_MISSES = 5;

function pollRestyle(slug = currentGame(), misses = 0) {
  clearTimeout(restylePoll);
  restylePoll = setTimeout(async () => {
    const r = await API.call('progress', slug);
    if (!r || !r.ok) {
      if (misses + 1 < POLL_MISSES) return pollRestyle(slug, misses + 1);
      restylePoll = null;
      $('restyle-bar').classList.add('hidden');
      updateRestyleLabel();
      return toast(errText(r) || t('Could not read the progress.'), true);
    }
    const p = r.progress || {};
    if (p.running) {
      if (slug === currentGame()) stateRestyle(r);
      return pollRestyle(slug);
    }
    restylePoll = null;
    $('restyle-bar').classList.add('hidden');
    // W3: always put the label back, also when the job was another game's (its bar is gone now)
    await updateRestyleLabel();
    if (slug !== currentGame()) return;  // another game's job: this tab has no result to tell
    if (STATE.tab === 'entries') loadEntries(true);
    if (p.error) return toast(p.error, true);
    if (p.stopped) return toast(tpl('Stopped. {count} texts were translated and kept.', { count: formatCount(p.done || 0) }));
    if (!p.done) return toast(t('Nothing to translate again.'));
    // W18: "Translate the queue now" translates for the first time; only "Retranslate everything" does it again
    return toast(p.label === 'translating'
      ? tpl('{count} texts translated.', { count: formatCount(p.done) })
      : tpl('{count} texts translated again.', { count: formatCount(p.done) }));
  }, 2000);
}

// -------------------------------------------------------------------- translate
// The overview's log, from the last status answer (Fase 8: a language change redraws it from here).
function renderStatusLog() {
  const log = STATE.statusLog;
  if (!log) return;
  const logEl = $('log');
  const atBottom = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 20;
  logEl.textContent = logBoxText(log.entries, log.lines);
  if (atBottom) logEl.scrollTop = logEl.scrollHeight;
}

// The overview's "Details" box: live log and video memory.
async function refreshStatus() {
  const r = await API.call('status', currentGame());
  if (!r.ok) return;
  STATE.statusLog = { entries: r.log_entries, lines: r.log };
  renderStatusLog();

  const vram = r.vram || {};
  const bar = $('vram-bar');
  if (vram.ok) {
    const usedPct = Math.round((vram.used / vram.total) * 100);
    bar.style.width = usedPct + '%';
    bar.className = 'bar-fill ' + (usedPct > 92 ? 'bad' : usedPct > 80 ? 'warn' : 'ok');
    $('vram-text').textContent = tpl('{used} MB used of {total} MB · {free} MB free', {
      used: vram.used, total: vram.total, free: vram.free,
    });
    $('vram-models').textContent = (vram.models || []).length
      ? `${t('loaded models:')} ` + vram.models.map((m) => `${m.name} (${m.vram_mb} MB)`).join(', ')
      : t('no model loaded in Ollama');
  } else {
    bar.style.width = '0%';
    $('vram-text').textContent = t('nvidia-smi unavailable');
    $('vram-models').textContent = '';
  }
}

async function startBridge(collectOnly) {
  const fitWarning = collectOnly ? '' : await confirmModelForPlay();
  if (fitWarning === null) return;
  const r = await API.call('bridge_start', currentGame(), collectOnly);
  if (!r.ok) return toast(errText(r), true);
  playToast(t(collectOnly ? 'Collecting texts; nothing is translated now.' : 'Live translation is on.'), fitWarning);
  refreshHome();
}

async function stopBridge() {
  const r = await API.call('bridge_stop');
  if (!r.ok) return toast(errText(r), true);
  toast(t('Live translation stopped. The game keeps running.'));
  refreshHome();
}

async function translatePending() {
  const slug = currentGame();
  const r = await API.call('translate_pending', slug, 0);
  if (!r.ok) return toast(errText(r), true);
  toast(t('Translating the queue in the background…'));
  refreshHome();
  // F6: follow the job here too, not only from "Retranslate everything".
  startRestyleBar();
  pollRestyle(slug);
}

async function exportCache() {
  const r = await API.call('export_cache', currentGame());
  if (!r.ok) return toast(errText(r), true);
  toast(tpl('cache exported: {n} translations', { n: r.ready }));
}

async function exportTranslations() {
  const slug = currentGame();
  if (!slug) return toast(t('select a game profile first'), true);
  const probe = await API.call('ask_save_path', `uetl-translations-${slug}.csv`);
  if (probe && probe.ok === false) {
    return toast(errText(probe) || t('could not open the save dialog'), true);
  }
  if (probe && probe.cancelled) return; // the player closed the save dialog
  const target = (probe && probe.path) || '';
  const r = await API.call('export_translations', slug, target || null);
  if (!r.ok) return toast(errText(r), true);
  if (r.path) {
    toast(tpl('CSV saved: {file} ({n} entries)', { file: r.filename, n: r.count }));
    return;
  }
  // dev mode in a plain browser: fall back to a normal download
  const blob = new Blob(['\ufeff', r.content], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = r.filename;
  link.style.display = 'none';
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  toast(tpl('CSV exported: {n} entries', { n: r.count }));
}

function chooseTranslationImport() {
  if (!currentGame()) return toast(t('select a game profile first'), true);
  const input = $('translation-file');
  input.value = '';
  input.click();
}

async function importTranslations(input) {
  const file = input.files && input.files[0];
  if (!file) return;
  try {
    const slug = currentGame();
    if (!slug) return toast(t('select a game profile first'), true);
    const content = await file.text();
    const confirmed = window.confirm(tpl(
      'Import "{file}" into profile "{name}"? Non-empty translations may replace existing ones. Empty translation cells are ignored. Rows are applied only when both the ID and original text match.',
      { file: file.name, name: gameTitle(slug) },
    ));
    if (!confirmed) return;
    const r = await API.call('import_translations', slug, content);
    if (!r.ok) return toast(errText(r), true);
    await refreshGames();
    await loadEntries(true);
    const skipped = [];
    if (r.unknown) skipped.push(tpl('{n} unknown ID', { n: r.unknown }));
    if (r.source_mismatch) skipped.push(tpl('{n} original mismatch', { n: r.source_mismatch }));
    if (r.duplicates) skipped.push(tpl('{n} duplicate', { n: r.duplicates }));
    if (r.invalid) skipped.push(tpl('{n} invalid', { n: r.invalid }));
    const summary = tpl('{updated} updated; {unchanged} unchanged; {empty} blank ignored',
      { updated: r.updated, unchanged: r.unchanged, empty: r.empty });
    toast(skipped.length
      ? tpl('CSV import: {summary}; skipped: {skipped}', { summary, skipped: skipped.join(', ') })
      : tpl('CSV import: {summary}', { summary }), skipped.length > 0);
  } catch (err) {
    toast(tpl('could not import CSV: {error}', { error: err }), true);
  } finally {
    input.value = '';
  }
}

// --------------------------------------------------------------------- entries
let loadTimer = null;
function debouncedLoad() {
  clearTimeout(loadTimer);
  loadTimer = setTimeout(() => loadEntries(true), 350);
}

function setEntriesFilter(filter, load = true) {
  $('f-filter').value = filter;
  document.querySelectorAll('#tab-entries .seg-btn').forEach((b) => {
    const on = b.dataset.filter === filter;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  if (load) loadEntries(true);
}

function renderEntryCounts() {
  const st = STATE.entryStats || {};
  const show = (id, n) => { const el = $(id); if (el) el.textContent = n === undefined ? '' : formatCount(n); };
  show('fc-all', st.total);
  show('fc-pending', st.pending);
  show('fc-translated', st.translated);
  show('fc-failed', st.failed);
}

const EMPTY_TEXTS = {
  all: 'No texts yet. Play the game with the translation on and every text it shows appears here.',
  pending: 'Nothing waiting. Every text collected so far has a translation.',
  translated: 'Nothing translated yet.',
  failed: 'No text failed. Good.',
};

let entriesSeq = 0;
let entriesInFlight = 0;

// W1: the rows typed and not saved yet. They are saved before the table is rebuilt.
function dirtyRows() {
  return [...document.querySelectorAll('#entries-body textarea.dirty')];
}

// Saves every row still marked dirty, quietly. False when one could not be saved: the caller keeps
// the table as it is, so what was typed stays on screen (the failure was already said).
async function saveDirtyRows() {
  let ok = true;
  for (const area of dirtyRows()) {
    if (!(await saveRow(area, true))) ok = false;
  }
  return ok;
}

async function loadEntries(reset = false) {
  // "Load more" clicked twice must not repeat a page; a new filter wins over an
  // answer still on the way (that answer is dropped by its own token).
  if (!reset && entriesInFlight > 0) return;
  // W1: a reset (tab, search, filter, a translation that ended) never throws away typed text
  if (reset && dirtyRows().length && !(await saveDirtyRows())) return;
  const seq = ++entriesSeq;
  entriesInFlight += 1;
  try {
    if (reset) updateRestyleLabel();
    if (reset) {
      STATE.entries.offset = 0;
      STATE.entries.cursor = null;
      $('entries-body').innerHTML = '';
    }
    STATE.entries.filter = $('f-filter').value;
    STATE.entries.query = $('f-query').value.trim();
    // W5: the next page starts after the last row shown (its place in the arrival order), not at an
    // offset: saving rows of the "Waiting" filter shrinks the list, and an offset then skipped rows.
    const r = await API.call('entries', currentGame(), STATE.entries.filter,
      STATE.entries.query, STATE.entries.offset, STATE.entries.limit, STATE.entries.cursor || null);
    if (seq !== entriesSeq) return;  // a newer request owns the table now
    if (!r.ok) return toast(errText(r), true);
    $('f-total').textContent = STATE.entries.query ? tpl('{count} found', { count: formatCount(r.total) }) : '';
    const empty = !r.total;
    $('entries-empty').classList.toggle('hidden', !empty);
    $('entries-empty').textContent = empty
      ? (STATE.entries.query ? t('No text matches this search.') : t(EMPTY_TEXTS[STATE.entries.filter] || EMPTY_TEXTS.all))
      : '';
    document.querySelector('#tab-entries table').classList.toggle('hidden', empty);
    $('entries-retry-btn').classList.toggle('hidden', STATE.entries.filter !== 'failed' || empty);
    const body = $('entries-body');
    const before = body.querySelectorAll('textarea.dst-input').length;
    // W1: focus leaving the row (not moving to its own buttons) saves what was typed, quietly.
    body.insertAdjacentHTML('beforeend', r.rows.map((row) => `<tr onfocusout="leaveRow(this, event)">
      <td class="src">${esc(row.source)}</td>
      <td><textarea class="input dst-input" rows="1" data-id="${esc(row.id)}"
                    title="${esc(t('Edit the translation, then press Enter or click Save'))}"
                    oninput="fitRow(this); this.classList.add('dirty')"
                    onkeydown="if(event.key==='Enter' && !event.shiftKey){event.preventDefault(); saveRow(this)}">${esc(row.target)}</textarea></td>
      <td><div class="row-actions">
        <button class="btn small" title="${esc(t('Translate this line again with the current model. Nothing is saved until you click Save.'))}"
                onclick="retranslate(this)">${esc(t('Translate again'))}</button>
        <button class="btn small" title="${esc(t('Save this translation and update the game cache'))}"
                onclick="saveRow(this.closest('tr').querySelector('textarea'))">${esc(t('Save'))}</button>
      </div></td>
    </tr>`).join(''));
    STATE.entries.offset += r.rows.length;
    if (r.cursor !== undefined) STATE.entries.cursor = r.cursor;
    const more = r.more !== undefined ? !!r.more : STATE.entries.offset < r.total;
    $('entries-more-btn').classList.toggle('hidden', !more);
    // W23: only the rows of this page are fitted; the ones already on screen keep their height
    const added = [...body.querySelectorAll('textarea.dst-input')].slice(before);
    requestAnimationFrame(() => added.forEach(fitRow));
  } finally {
    entriesInFlight -= 1;
  }
}

// W1: the row is saved when the focus leaves it; moving between its own box and buttons is not leaving.
function leaveRow(row, event) {
  const next = event && event.relatedTarget;
  if (next && row.contains(next)) return;
  const area = row.querySelector('textarea.dst-input');
  if (area && area.classList.contains('dirty')) saveRow(area, true);
}

// W23: a new search or filter of one game does not follow the player into another game.
function resetEntriesView() {
  $('f-query').value = '';
  STATE.entries.query = '';
  setEntriesFilter('all', false);
}

// The box on the right follows the height of the Japanese text on the left.
function fitRow(el) {
  if (!el) return;
  el.style.height = 'auto';
  const row = el.closest('tr');
  const src = row ? row.querySelector('td.src') : null;
  const srcHeight = src ? src.offsetHeight - 18 : 0;
  el.style.height = Math.max(el.scrollHeight, srcHeight, 34) + 'px';
}

function fitAllRows() {
  document.querySelectorAll('#entries-body textarea.dst-input').forEach(fitRow);
}

// W23: a window being dragged fires resize many times a second; the rows are fitted once it settles.
let resizeTimer = null;
window.addEventListener('resize', () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if (document.querySelector('#tab-entries').classList.contains('active')) fitAllRows();
  }, 150);
});

async function loadMore() { await loadEntries(false); }

// Texts the AI refused several times leave the queue; this puts them all back.
async function retryFailed() {
  const r = await API.call('retry_failed', currentGame());
  if (!r.ok) return toast(errText(r), true);
  toast(tpl('{n} text(s) back in the queue', { n: formatCount(r.count) }));
  loadEntries(true);
}

async function retranslate(btn) {
  const row = btn.closest('tr');
  const area = row.querySelector('textarea.dst-input');
  if (!area) return;
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = '...';
  try {
    const r = await API.call('translate_entry', currentGame(), area.dataset.id);
    if (!r.ok) return toast(errText(r), true);
    area.value = r.translation;
    area.classList.add('dirty');
    fitRow(area);
    toast(tpl('translated in {s}s — review it and click Save', { s: r.seconds }));
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

// Saves one row. ``quiet`` (W1, leaving the row or before a reload) says nothing unless it fails.
// Returns whether it was saved.
async function saveRow(input, quiet = false) {
  const sent = input.value;
  const r = await API.call('update_entry', currentGame(), input.dataset.id, sent);
  if (!r.ok) {
    toast(errText(r) || t('could not save'), true);
    return false;
  }
  // W25: text typed while the save was on the way is still not saved
  if (input.value === sent) input.classList.remove('dirty');
  if (!quiet) toast(t('saved'));
  return true;
}
