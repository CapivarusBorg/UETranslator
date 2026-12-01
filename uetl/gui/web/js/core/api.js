// uetl — interface. Works both inside pywebview and in the browser (dev mode).

// pywebview injects window.pywebview a moment after the page loads, and the
// packaged app may be served over http instead of file://, so the old
// protocol check let a few calls fall through to the dev-server fetch and
// parse the HTML of index.html as JSON. Wait for the bridge once, whatever
// the protocol, then remember the verdict.
let bridgeVerdict = null;
const missingBridgeMethods = new Set();

async function ensureBridge(name) {
  const ready = () => window.pywebview && window.pywebview.api
    && typeof window.pywebview.api[name] === 'function';
  if (ready()) {
    bridgeVerdict = 'ready';
    return 'ready';
  }
  if (bridgeVerdict === 'absent') return 'absent';
  if (missingBridgeMethods.has(name)) return 'missing';
  for (let i = 0; i < 60 && !ready(); i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  if (ready()) {
    bridgeVerdict = 'ready';
    return 'ready';
  }
  if (window.pywebview && window.pywebview.api) {
    missingBridgeMethods.add(name);
    return 'missing';
  }
  bridgeVerdict = 'absent';
  return 'absent';
}

// The dev server writes a per-run token into the page and refuses POSTs that do not send it back.
function devToken() {
  const meta = document.querySelector('meta[name="uetl-dev-token"]');
  return meta ? meta.content : '';
}

const API = {
  async call(name, ...args) {
    try {
      const state = await ensureBridge(name);
      if (state === 'ready') {
        return await window.pywebview.api[name](...args);
      }
      if (state === 'missing') {
        throw new Error(`this build of the app does not expose "${name}"`);
      }
      const res = await fetch('/api/' + name, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Uetl-Token': devToken() },
        body: JSON.stringify({ args }),
      });
      const body = await res.text();
      try {
        return JSON.parse(body);
      } catch (err) {
        throw new Error(`the development server did not answer /api/${name} with JSON`);
      }
    } catch (err) {
      // Central catch (F18): a failed call is an answer with ok:false, so the caller's
      // finally runs and a button is never left disabled by an exception.
      console.error(`[uetl] ${name}:`, err);
      return { ok: false, error: (err && err.message) || String(err) };
    }
  },
};
