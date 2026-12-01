// Loads the scripts of index.html in order, in one context like the browser does: no load error, no name
// declared twice. Run by tests/test_gui.py (check_frontend_structure): node tests/web_load.js <uetl/gui/web>
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const web = process.argv[2];
const index = fs.readFileSync(path.join(web, 'index.html'), 'utf8');
const sources = [...index.matchAll(/<script src="([^"]+)"><\/script>/g)].map((m) => m[1]);

const element = () => new Proxy(function () {}, {
  get: (_t, prop) => {
    if (prop === Symbol.toPrimitive) return () => '';
    if (prop === 'classList') return { add() {}, remove() {}, toggle() {}, contains: () => false };
    if (prop === 'style' || prop === 'dataset') return {};
    if (prop === 'querySelectorAll') return () => [];
    if (prop === 'querySelector' || prop === 'closest' || prop === 'getElementById') return () => element();
    if (prop === 'children' || prop === 'options') return [];
    return typeof prop === 'string' ? (prop === 'value' || prop === 'textContent' || prop === 'innerHTML' ? '' : element()) : undefined;
  },
  set: () => true,
  apply: () => element(),
});

const listeners = {};
const sandbox = {
  console, setTimeout, clearTimeout, setInterval: () => 0, clearInterval: () => {}, requestAnimationFrame: () => {},
  fetch: async () => ({ text: async () => '{}', ok: true }), URL, Blob: function () {}, FileReader: function () {},
  navigator: { language: 'en-US', clipboard: {} }, location: { search: '', hash: '' }, localStorage: { getItem: () => null, setItem() {} },
  CustomEvent: function (type, init) { this.type = type; this.detail = (init || {}).detail; },
  document: {
    documentElement: element(), body: element(), head: element(), getElementById: () => element(),
    querySelector: () => element(), querySelectorAll: () => [], createElement: () => element(),
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); }, dispatchEvent() {},
    activeElement: null,
  },
};
sandbox.window = sandbox;
sandbox.self = sandbox;
const context = vm.createContext(sandbox);
sandbox.addEventListener = (type, fn) => { (listeners['window:' + type] = listeners['window:' + type] || []).push(fn); };

const failures = [];
for (const source of sources) {
  const file = path.join(web, ...source.split('/'));
  try {
    new vm.Script(fs.readFileSync(file, 'utf8'), { filename: source }).runInContext(context);
  } catch (err) {
    failures.push(`${source}: ${err && err.message}`);
  }
}

// module-level identifiers declared twice
const seen = {};
const dup = [];
for (const source of sources) {
  if (!source.startsWith('js/')) continue;
  const text = fs.readFileSync(path.join(web, ...source.split('/')), 'utf8');
  for (const m of text.matchAll(/^(?:async\s+)?function\s+(\w+)|^(?:const|let|var)\s+(\w+)/gm)) {
    const name = m[1] || m[2];
    if (seen[name] && seen[name] !== source) dup.push(`${name}: ${seen[name]} and ${source}`);
    seen[name] = seen[name] || source;
  }
}
process.stdout.write(JSON.stringify({ scripts: sources.length, failures, dup, names: Object.keys(seen).length,
  pywebviewready: (listeners['window:pywebviewready'] || []).length }) + '\n');
