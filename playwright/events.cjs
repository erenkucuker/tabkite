'use strict';

const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

const network = ['request', 'response', 'requestfinished', 'requestfailed'];
const lifecycle = ['console', 'pageerror', 'load', 'domcontentloaded'];
const unsupported = feature => { throw new Error('UNSUPPORTED: ' + feature); };

function waitForEvent(target, event, options = {}) {
  const { predicate, timeout = 30000 } = typeof options === 'function' ? { predicate: options } : options;
  return new Promise((resolve, reject) => {
    const timer = timeout ? setTimeout(() => finish(new Error(`Timeout ${timeout}ms waiting for ${event}`)), timeout) : undefined;
    function finish(error, result) {
      clearTimeout(timer);
      target.off(event, accept);
      target.off('close', closed);
      if (error) reject(error); else resolve(result);
    }
    function closed() { finish(new Error(`Target closed while waiting for ${event}`)); }
    async function accept(value) {
      try { if (!predicate || await predicate(value)) finish(null, value); }
      catch (error) { finish(error); }
    }
    target.on(event, accept);
    if (event !== 'close') target.once('close', closed);
  });
}

function observeNetwork(page) {
  const pending = new Set(), waiters = new Set();
  let changed = performance.now();
  function update(request, start) {
    if (start) pending.add(request); else pending.delete(request);
    changed = performance.now();
    for (const wake of waiters) wake();
  }
  for (const name of network) page.on(name, value => {
    if (name !== 'response') update(value, name === 'request');
    page.ctx.emit(name, value);
  });
  // Use transport completion rather than fetch resolution (headers), and
  // monotonic host time so a paused page clock cannot freeze this deadline.
  return timeout => new Promise((resolve, reject) => {
    const deadline = timeout ? setTimeout(() => finish(new Error('Timeout waiting for networkidle')), timeout) : undefined;
    let timer;
    function finish(error) {
      clearTimeout(timer);
      clearTimeout(deadline);
      waiters.delete(wake);
      page.off('close', closed);
      if (error) reject(error); else resolve();
    }
    function closed() { finish(new Error('Page closed')); }
    function wake() {
      clearTimeout(timer);
      if (pending.size) return;
      const remaining = 500 - (performance.now() - changed);
      if (remaining <= 0) finish(); else timer = setTimeout(wake, remaining);
    }
    waiters.add(wake);
    page.once('close', closed);
    wake();
  });
}

function installEvents(page) {
  const context = page.ctx, errors = [], messages = [];
  const milestones = { domcontentloaded: 0, load: 0 };
  let timer;
  function remember(history, item) {
    if (history.length === 200) history.shift();
    history.push(item);
  }
  function dispatch({ type, data }) {
    if (type === 'pageerror') {
      const error = new Error(data.message);
      error.name = data.name;
      if (data.stack) error.stack = `${error.name}: ${error.message}\n${data.stack}`;
      remember(errors, error);
      page.emit(type, error);
      context.emit('weberror', { error: () => error, page: () => page });
    } else if (type === 'console') {
      const message = {
        type: () => data.level === 'warn' ? 'warning' : data.level,
        text: () => data.text, page: () => page,
        location: () => ({ url: page.proxy.canonical(data.url), lineNumber: 0, columnNumber: 0 }),
      };
      remember(messages, message);
      page.emit(type, message);
      context.emit(type, message);
    } else if (type === 'load' || type === 'domcontentloaded') {
      milestones[type]++;
      if (data.url !== page.proxy.syncURL) page.current = page.proxy.canonical(data.url);
      page.emit(type, page);
    } else if (type === 'process.terminated') page.fault(new Error('Web content process terminated'));
  }
  function subscribed() {
    return lifecycle.some(event => page.listenerCount(event)) || context.listenerCount('weberror') || context.listenerCount('console');
  }
  page.hasEventListeners = subscribed;
  function schedule() {
    if (timer || !page.started || page.closed || !subscribed()) return;
    timer = setTimeout(() => page.flushEvents().catch(error => { if (!page.closed) page.fault(error); }), 200);
    timer.unref();
  }
  // A command is a barrier: never reuse a drain issued before that command.
  // Between commands only subscribed pages need a background wakeup.
  page.flushEvents = async () => {
    clearTimeout(timer);
    timer = undefined;
    if (!page.started || page.closed) return;
    const entries = JSON.parse(await page.session.send('events'));
    for (const event of entries) dispatch(event);
    schedule();
  };
  for (const target of [page, context]) target.on('newListener', event => {
    if (lifecycle.includes(event) || event === 'weberror') queueMicrotask(schedule);
  });
  page.once('close', () => { clearTimeout(timer); context.emit('close', context); });
  page.pageErrors = async () => { await page.flushEvents(); return errors.slice(); };
  page.consoleMessages = async () => { await page.flushEvents(); return messages.slice(); };
  page.clearPageErrors = async () => { await page.flushEvents(); errors.length = 0; };
  page.clearConsoleMessages = async () => { await page.flushEvents(); messages.length = 0; };
  page.waitForEvent = (event, options) => {
    if (![...network, ...lifecycle, 'close'].includes(event)) unsupported('event ' + event);
    return waitForEvent(page, event, options);
  };
  context.waitForEvent = (event, options) => {
    if (event === 'page' && context.used) unsupported('additional pages in a shared WebKit context');
    if (![...network, 'page', 'close', 'console', 'weberror'].includes(event)) unsupported('context event ' + event);
    return waitForEvent(context, event, options);
  };
  const idle = observeNetwork(page);
  page.waitForLoadState = async (state = 'load', { timeout = 30000 } = {}) => {
    if (!['load', 'domcontentloaded', 'networkidle'].includes(state)) throw new Error('Unknown load state: ' + state);
    const start = performance.now();
    const remaining = () => {
      if (!timeout) return 0;
      const left = timeout - (performance.now() - start);
      if (left <= 0) throw new Error(`Timeout waiting for ${state}`);
      return left;
    };
    const milestone = state === 'networkidle' ? 'load' : state;
    const before = milestones[milestone];
    const ready = await page.js('document.readyState');
    // Events can arrive with the readyState command's drain, before resolving it.
    if (milestones[milestone] === before && (ready === 'loading' || (ready !== 'complete' && milestone === 'load')))
      await page.waitForEvent(milestone, { timeout: remaining() });
    if (state === 'networkidle') {
      await idle(remaining());
      await page.flushEvents();
    }
  };
}

// This function is serialized into the page. Explicit locale arguments always
// win, including options passed by application code to Intl constructors.
function setLocale(locale) {
  Object.defineProperties(navigator, {
    language: { configurable: true, get: () => locale },
    languages: { configurable: true, get: () => Object.freeze([locale]) },
  });
  for (const key of ['Collator', 'DateTimeFormat', 'DisplayNames', 'ListFormat', 'NumberFormat', 'PluralRules', 'RelativeTimeFormat', 'Segmenter']) {
    const ctor = Intl[key];
    if (!ctor) continue;
    Intl[key] = new Proxy(ctor, {
      construct(target, args, newTarget) {
        if (args[0] === undefined) args[0] = locale;
        return Reflect.construct(target, args, newTarget);
      },
      apply(target, self, args) {
        if (args[0] === undefined) args[0] = locale;
        return Reflect.apply(target, self, args);
      },
    });
  }
  for (const [proto, key] of [[Date.prototype, 'toLocaleString'], [Date.prototype, 'toLocaleDateString'],
    [Date.prototype, 'toLocaleTimeString'], [Number.prototype, 'toLocaleString'], [BigInt.prototype, 'toLocaleString']]) {
    const original = proto[key];
    proto[key] = function(locales = locale, options) { return original.call(this, locales, options); };
  }
}

function installEmulation(page) {
  const options = page.ctx._options;
  const locale = options.locale && Intl.getCanonicalLocales(options.locale)[0];
  const script = locale && `(${setLocale})(${JSON.stringify(locale)})`;
  if (script) {
    page.init.push(script);
    const table = page.proxy.context;
    const setHeaders = table.setExtraHTTPHeaders;
    table.headers['accept-language'] = locale;
    table.setExtraHTTPHeaders = headers => setHeaders({ 'accept-language': locale, ...headers });
  }
  let motionScript;
  function motion(preference) {
    const source = `window[Symbol.for('tabkite.motion')](${JSON.stringify(preference)})`;
    if (motionScript) page.init[page.init.indexOf(motionScript)] = source;
    else page.init.push(source);
    motionScript = source;
    page.reduce = preference === 'reduce';
  }
  if (options.reducedMotion === 'no-preference') motion('no-preference');
  page.installEnvironment = async () => {
    if (script) await page.session.send('eval', script);
    if (motionScript) await page.session.send('eval', motionScript);
    if (options.timezoneId) {
      const expected = new Intl.DateTimeFormat('en', { timeZone: options.timezoneId }).resolvedOptions().timeZone;
      const result = await page.session.send('eval', 'Intl.DateTimeFormat().resolvedOptions().timeZone');
      const actual = new Intl.DateTimeFormat('en', { timeZone: JSON.parse(result) }).resolvedOptions().timeZone;
      if (expected !== actual) unsupported(`WebKit time zone ${expected} (got ${actual})`);
    }
  };
  page.emulateMedia = async ({ reducedMotion, ...other }) => {
    if (Object.keys(other).length || !['reduce', 'no-preference', null].includes(reducedMotion)) unsupported('emulateMedia');
    motion(reducedMotion);
    if (page.starting) await page.js(motionScript);
  };
}

// Snapshot preparation runs in the page. Finish finite animations as Playwright
// does, but restart infinite effects after the capture even on transport errors.
async function prepareCapture({ key, disable, hide }) {
  const resume = [];
  window[Symbol.for(key)] = () => {
    delete window[Symbol.for(key)];
    for (const restore of resume) restore();
  };
  const active = document.activeElement;
  if (hide && (active?.isContentEditable || active instanceof HTMLInputElement || active instanceof HTMLTextAreaElement)) {
    const style = active.style, hadStyle = active.hasAttribute('style');
    const value = style.getPropertyValue('caret-color'), priority = style.getPropertyPriority('caret-color');
    style.setProperty('caret-color', 'transparent', 'important');
    resume.push(() => {
      style.setProperty('caret-color', value, priority);
      if (!hadStyle && !style.length) active.removeAttribute('style');
    });
  }
  await document.fonts.ready;
  if (disable) for (const animation of document.getAnimations()) {
    if (animation.playState !== 'running') continue;
    if (Number.isFinite(animation.effect?.getComputedTiming().endTime)) {
      if (animation.playbackRate) animation.finish();
    } else {
      animation.cancel();
      resume.push(() => animation.play());
    }
  }
}

async function screenshot(options = {}, measure) {
  const { path: output, animations = 'allow', type = 'png', caret = 'hide', scale = 'device' } = options;
  if (type !== 'png' || scale !== 'device' || options.mask?.length || options.omitBackground || options.style ||
      !['allow', 'disabled'].includes(animations) || !['hide', 'initial'].includes(caret)) unsupported('screenshot options');
  const key = `tabkite.capture.${randomUUID()}`;
  let file;
  try {
    await this.evaluate(prepareCapture, { key, disable: animations === 'disabled', hide: caret === 'hide' });
    // Font loading and finishing animations can both move an element.
    const { fullPage, clip } = measure ? await measure() : options;
    const args = [];
    if (fullPage) args.push('--full-page');
    if (clip) args.push('--clip', clip.x, clip.y, clip.width, clip.height);
    file = path.join(this.uploadRoot, `${key}.png`);
    await this.cmd('screenshot', ...args, '--', file);
    const bytes = await fs.readFile(file);
    if (output) {
      await fs.mkdir(path.dirname(output), { recursive: true });
      await fs.writeFile(output, bytes);
    }
    return bytes;
  } finally {
    try { if (!this.closed) await this.js(`window[Symbol.for(${JSON.stringify(key)})]?.()`); }
    finally { if (file) await fs.rm(file, { force: true }); }
  }
}

function install(page) {
  installEvents(page);
  installEmulation(page);
  page.screenshot = screenshot;
}

module.exports = { install };
