// uetl — small helpers: $, esc, toast, t/tpl and the text of an Api answer.
// A classic script: it shares the global scope with the others, in the order of index.html.

// ------------------------------------------------------------------ helpers
const $ = (id) => document.getElementById(id);

function esc(text) {
  return String(text ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

let toastTimer = null;
function toast(message, isError = false) {
  const el = $('toast');
  el.textContent = message;
  el.className = 'toast show' + (isError ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, isError ? 7000 : 3200);
}

function currentGame() {
  return STATE.current;
}

// W25: the one place that ties an answer to the game it was asked for. ``ask(slug)`` makes the call;
// the answer comes back only while that game is still the current one, null after a switch (the
// tab then waits for the read of the new game instead of drawing the old one).
async function askForGame(ask) {
  const slug = currentGame();
  const r = await ask(slug);
  return slug === currentGame() ? r : null;
}

function languageLabel(code) {
  return STATE.languages[code] || STATE.experimentalLanguages[code] || STATE.sourceLanguages[code]
    || code || 'Unknown';
}

// Interface translation. Missing keys fall back to the English argument.
function t(text) {
  const i18n = window.UETL_I18N;
  return i18n ? i18n.translate(text) : text;
}

function uiLanguage() {
  const i18n = window.UETL_I18N;
  return i18n ? i18n.current() : 'en';
}

// Translation with {placeholders}: tpl('{done}/{total}', {done: 3, total: 8})
function tpl(text, vars) {
  return t(text).replace(/\{(\w+)\}/g, (match, key) => (key in vars ? vars[key] : match));
}

// What the Python side says (F9): an answer that carries a code ("msg.<code>" in i18n.js) is translated
// here; the English text it also carries is the fallback for a code this window does not know.
function msgText(code, params, fallback) {
  const i18n = window.UETL_I18N;
  const key = 'msg.' + code;
  if (code && i18n && i18n.has(key)) return tpl(key, params || {});
  return fallback || '';
}

// Fase 8: one line of a log box. A line with a code is shown in the window's language (its English
// when this window does not know the code yet); the time, when there is one, goes in front.
function logEntryText(entry) {
  if (!entry) return '';
  const body = entry.code ? msgText(entry.code, entry.params, entry.text) : (entry.text || '');
  const text = entry.code && entry.tag ? `${entry.tag} ${body}` : body;
  return entry.time ? `${entry.time} ${text}` : text;
}

// The text of a log box: its entries when the answer has them, else the plain lines of an older one.
function logBoxText(entries, lines) {
  if (Array.isArray(entries)) return entries.map(logEntryText).join('\n');
  if (Array.isArray(lines)) return lines.join('\n');
  return lines || '';
}

// The output of an install answer (Add game, the overview): its lines, else its error.
function installLogText(r) {
  if (!r) return '';
  if (Array.isArray(r.log_entries) && r.log_entries.length) return logBoxText(r.log_entries);
  return r.log || errText(r) || '';
}

function errText(r) {
  return r ? msgText(r.error_code, r.error_params, r.error) : '';
}

function warnText(r) {
  return r ? msgText(r.warning_code, r.warning_params, r.warning) : '';
}

const sleep = (ms) => new Promise((res) => setTimeout(res, ms));

// W21: a dialog keeps the keyboard inside it while open, and gives the focus back to where it was.
const modalReturn = {};

function openModal(id) {
  const el = $(id);
  if (!el.classList.contains('show')) modalReturn[id] = document.activeElement;
  el.classList.add('show');
  el.setAttribute('aria-hidden', 'false');
}

function closeModal(id) {
  const el = $(id);
  el.classList.remove('show');
  el.setAttribute('aria-hidden', 'true');
  const back = modalReturn[id];
  delete modalReturn[id];
  if (back && typeof back.focus === 'function') back.focus();
}

// A yes/no question in the app's own dialog (#ask-dialog): resolves true for Yes; No, the ✕, Escape
// and a click outside resolve false. The focus starts on No, so Enter alone never confirms.
let askResolve = null;

function askYesNo({ title, text, yes = t('Yes'), no = t('No'), danger = false }) {
  if (askResolve) askResolve(false);  // a question still open counts as No
  $('ask-title').textContent = title || '';
  $('ask-text').textContent = text || '';
  const yesBtn = $('ask-yes');
  yesBtn.textContent = yes;
  yesBtn.className = 'btn ' + (danger ? 'danger' : 'primary');
  $('ask-no').textContent = no;
  openModal('ask-dialog');
  $('ask-no').focus();
  return new Promise((resolve) => { askResolve = resolve; });
}

function answerAsk(answer) {
  const resolve = askResolve;
  askResolve = null;
  closeModal('ask-dialog');
  if (resolve) resolve(!!answer);
}

document.addEventListener('keydown', (event) => {
  if (askResolve && event.key === 'Escape') {
    event.preventDefault();
    answerAsk(false);
  }
});

function modalFocusables(modal) {
  return [...modal.querySelectorAll('button, [href], input, select, textarea, [tabindex]')]
    .filter((el) => !el.disabled && el.getAttribute('tabindex') !== '-1' && !el.closest('.hidden'));
}

document.addEventListener('keydown', (event) => {
  if (event.key !== 'Tab') return;
  const modal = document.querySelector('.modal.show');
  if (!modal) return;
  const items = modalFocusables(modal);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  const active = document.activeElement;
  if (!modal.contains(active)) {
    event.preventDefault();
    first.focus();
  } else if (event.shiftKey && active === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && active === last) {
    event.preventDefault();
    first.focus();
  }
});

// The one place that starts a repeating read (5.5). A read that is still on the way skips the next
// ticks (the polls used to pile up on a slow answer), and a poll tied to a tab runs only while that
// tab is open. Starting a name again replaces its timer; ``pollers`` lists the running ones.
const pollers = {};

function stopPoll(name) {
  const entry = pollers[name];
  if (!entry) return;
  clearInterval(entry.timer);
  delete pollers[name];
}

function startPoll(name, fn, ms, tab = null) {
  stopPoll(name);
  const entry = { busy: false, timer: null };
  entry.timer = setInterval(async () => {
    if (entry.busy || (tab && STATE.tab !== tab)) return;
    entry.busy = true;
    try {
      await fn();
    } catch (err) {
      /* a failed read stays silent: the next tick tries again */
    } finally {
      entry.busy = false;
    }
  }, ms);
  pollers[name] = entry;
}
