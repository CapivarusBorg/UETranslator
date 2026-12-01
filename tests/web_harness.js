// A node harness for the web interface (block 8 of PLANO_MELHORIAS): every classic script of
// index.html, in the page order, runs in one vm context with a small fake DOM and a fake API.
// The functions under test are the real ones; only the browser around them is fake.
//
//   const h = require('./web_harness.js');
//   const page = h.load();                      // page.ctx is the window
//   page.api.on('home_state', (slug) => ({ ok: true, ... }));
//   await page.ctx.refreshHome();
//   page.el('home-name').textContent
//
// Elements are made on first use, by id (getElementById / querySelector('#id')) or by selector.
// querySelectorAll answers what a test put in page.lists[selector] (default: none).
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const WEB = process.env.UETL_WEB_DIR || path.join(__dirname, '..', 'uetl', 'gui', 'web');

class ClassList {
  constructor() { this.set = new Set(); }
  add(...names) { names.forEach((n) => this.set.add(n)); }
  remove(...names) { names.forEach((n) => this.set.delete(n)); }
  toggle(name, force) {
    const on = force === undefined ? !this.set.has(name) : !!force;
    if (on) this.set.add(name); else this.set.delete(name);
    return on;
  }
  contains(name) { return this.set.has(name); }
}

let serial = 0;
class FakeElement {
  constructor(key, page) {
    this.key = key;
    this.id = key.startsWith('#') ? key.slice(1) : '';
    this._page = page;
    this._inner = '';
    this._text = '';
    this.writes = { innerHTML: 0, textContent: 0 };
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.open = false;
    this.title = '';
    this.placeholder = '';
    this.href = '';
    this.style = {};
    this.dataset = {};
    this.classList = new ClassList();
    this.attributes = {};
    this.listeners = {};
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
    this.offsetHeight = 0;
    this.options = [];
    this.files = null;
    this.serial = ++serial;
  }
  get innerHTML() { return this._inner; }
  set innerHTML(value) { this._inner = String(value); this.writes.innerHTML += 1; }
  get textContent() { return this._text; }
  set textContent(value) { this._text = String(value); this.writes.textContent += 1; }
  get className() { return [...this.classList.set].join(' '); }
  set className(value) { this.classList = new ClassList(); String(value).split(/\s+/).filter(Boolean).forEach((c) => this.classList.add(c)); }
  insertAdjacentHTML(_where, html) { this._inner += html; this.writes.innerHTML += 1; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  removeAttribute(name) { delete this.attributes[name]; }
  hasAttribute(name) { return name in this.attributes; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  dispatch(type, event = {}) { (this.listeners[type] || []).forEach((fn) => fn({ target: this, preventDefault() {}, ...event })); }
  focus() { this._page.document.activeElement = this; }
  blur() { if (this._page.document.activeElement === this) this._page.document.activeElement = this._page.document.body; }
  click() { this.clicked = (this.clicked || 0) + 1; }
  remove() {}
  appendChild(child) { (this.children = this.children || []).push(child); return child; }
  contains(other) { return other === this; }
  closest(selector) { return (this.parents && this.parents[selector]) || null; }
  querySelector(selector) { return this._page.child(this, selector); }
  querySelectorAll(selector) { return this._page.lists[`${this.key} ${selector}`] || []; }
}

function load(options = {}) {
  const page = {
    elements: {},
    lists: {},
    toasts: [],
    confirms: [],
    confirmAnswer: true,
    prompts: [],
    promptAnswer: null,
    calls: [],
  };
  page.el = (id) => page.get('#' + id);
  page.get = (key) => {
    if (!page.elements[key]) page.elements[key] = new FakeElement(key, page);
    return page.elements[key];
  };
  page.child = (parent, selector) => page.get(`${parent.key} ${selector}`);
  const body = new FakeElement('body', page);
  const docListeners = {};
  page.document = {
    body,
    activeElement: body,
    documentElement: new FakeElement('html', page),
    getElementById: (id) => page.el(id),
    querySelector: (selector) => (/^#[\w-]+$/.test(selector) ? page.get(selector) : (page.lists[selector] || [])[0] || (selector.startsWith('meta') ? null : page.get(selector))),
    querySelectorAll: (selector) => page.lists[selector] || [],
    createElement: (tag) => new FakeElement('new:' + tag + ':' + (++serial), page),
    addEventListener: (type, fn) => { (docListeners[type] = docListeners[type] || []).push(fn); },
    dispatchEvent: (event) => { (docListeners[event.type] || []).forEach((fn) => fn(event)); return true; },
    listeners: docListeners,
  };
  // The fake API: page.api.on(name, fn) answers a call; an unknown call answers {ok: false}.
  const handlers = {};
  page.api = {
    on(name, fn) { handlers[name] = fn; },
    off(name) { delete handlers[name]; },
  };
  const winListeners = {};
  const ctx = {
    console,
    setTimeout, clearTimeout, setInterval, clearInterval,
    Promise, Intl, URL, Blob, JSON, Math, Date, Number, String, Object, Array, Set, Map, Error, RegExp,
    document: page.document,
    navigator: { language: 'en' },
    requestAnimationFrame: (fn) => setTimeout(fn, 0),
    CustomEvent: class { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } },
    confirm: (text) => { page.confirms.push(text); return page.confirmAnswer; },
    prompt: (text) => { page.prompts.push(text); return page.promptAnswer; },
    addEventListener: (type, fn) => { (winListeners[type] = winListeners[type] || []).push(fn); },
    dispatchEvent: (event) => { (winListeners[event.type] || []).forEach((fn) => fn(event)); return true; },
  };
  ctx.window = ctx;
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  const index = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8');
  const scripts = [...index.matchAll(/<script src="([^"]+)"><\/script>/g)].map((m) => m[1]);
  for (const src of scripts) {
    const file = path.join(WEB, ...src.split('/'));
    vm.runInContext(fs.readFileSync(file, 'utf8'), ctx, { filename: src });
  }
  // The real API object stays; its call goes to the handlers (and is recorded).
  vm.runInContext('this.__api = API;', ctx);
  ctx.__api.call = async (name, ...args) => {
    page.calls.push([name, ...args]);
    const fn = handlers[name];
    if (!fn) return { ok: false, error: `no fake for ${name}` };
    return fn(...args);
  };
  // toast keeps working on the fake #toast; tests read page.toasts.
  const realToast = vm.runInContext('toast', ctx);
  vm.runInContext('this.__setToast = (fn) => { toast = fn; };', ctx);
  page.ctx = ctx;
  page.run = (code) => vm.runInContext(code, ctx);
  page.wrapToast = () => {
    page.run('var __toastReal = toast;');
    ctx.__recordToast = (message, isError) => { page.toasts.push({ message: String(message), error: !!isError }); };
    page.run('toast = function (message, isError = false) { __recordToast(message, isError); return __toastReal(message, isError); };');
  };
  page.realToast = realToast;
  page.flush = () => new Promise((resolve) => setTimeout(resolve, 0));
  page.wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  if (options.toasts !== false) page.wrapToast();
  return page;
}

module.exports = { load, FakeElement };
