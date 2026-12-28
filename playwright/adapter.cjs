'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { EventEmitter } = require('node:events');
const { setTimeout: delay } = require('node:timers/promises');
const req = require('node:module').createRequire(process.cwd() + '/package.json');
const pw = req('@playwright/test');
const { Pool, clock } = require('./session.cjs');
const { createProxy } = require('./routes.cjs');
const locators = require('./locators.cjs');
const events = require('./events.cjs');

function unsupported(feature) { throw Error('UNSUPPORTED: ' + feature); }
const navigates = new Set(['click', 'press', 'check', 'uncheck', 'dblclick', 'back', 'forward', 'reload', 'open', 'mouse']);
const supportedEvents = new Set(['request', 'response', 'requestfinished', 'requestfailed', 'close', 'error',
  'pageerror', 'console', 'load', 'domcontentloaded', 'newListener', 'removeListener']);

class Page extends EventEmitter {
  constructor(ctx) {
    super();
    this.ctx = ctx;
    this.baseURL = ctx._options.baseURL;
    this.request = ctx.request;
    this.viewport = ctx._options.viewport || { width: 1280, height: 720 };
    this.reduce = ctx._options.reducedMotion === 'reduce';
    this.current = 'about:blank';
    this.cookies = [];
    this.init = [];
    this.clock = clock(this);
    this.closed = false;
    this.keyboard = {
      press: key => this.cmd('press', key), type: text => this.cmd('keyboard', 'type', text),
      insertText: () => unsupported('insertText'),
    };
    require('./input.cjs').install(this);
  }

  async setup() {
    this.proxy = await createProxy(this);
    require('./evaluation.cjs').install(this);
    locators.install(this);
    events.install(this);
  }

  on(event, listener) {
    if (!supportedEvents.has(event)) unsupported('event ' + event);
    return super.on(event, listener);
  }
  fault(error) { this.failure ??= error instanceof Error ? error : new Error(String(error)); }
  isClosed() { return this.closed; }
  url() { return this.current; }
  context() { return this.ctx; }

  async start() {
    const target = new URL(this.proxy.syncURL);
    if (!['tabkite.localhost', 'ipv4.localhost'].includes(target.hostname)) throw Error('Nonlocal test origin');
    this.uploadRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'tabkite-upload-'));
    const scale = this.ctx._options.deviceScaleFactor ?? 1;
    this.session = this.ctx.pool.acquire(this.reduce, this.ctx._options.timezoneId, scale);
    await this.session.send('open', target.href, '--upload-root', this.uploadRoot, '--http-proxy-port', this.proxy.port);
    await this.proxy.verify();
    await this.session.send('events');
    if (scale !== 1 && Number(await this.session.send('eval', 'devicePixelRatio')) !== scale)
      unsupported('device scale factor ' + scale);
    await this.installEnvironment();
    const { width, height } = this.viewport;
    if (width !== 1280 || height !== 720) await this.session.send('set', 'viewport', width, height);
    this.started = true;
    this.testInfo = pw.test.info();
    const annotations = this.testInfo.annotations;
    annotations.push({ type: 'tabkite', description: 'webkit' });
    if (this.session.reused) annotations.push({ type: 'tabkite-reused', description: 'worker' });
  }

  async cmd(...args) {
    if (this.failure) throw this.failure;
    if (this.closed) throw Error('Page closed');
    await (this.starting ??= this.start());
    this.lastCommand = args[0];
    const result = await this.session.send(...args);
    const navigation = navigates.has(args[0]) && (args[0] !== 'mouse' || args[1] === 'up');
    if (navigation) this.current = this.proxy.canonical(await this.session.send('get', 'url'));
    if (args[0] !== 'query' || this.hasEventListeners()) await this.flushEvents();
    if (this.failure) throw this.failure;
    return result;
  }
  async js(src) {
    const text = await this.cmd('eval', src);
    return text === 'undefined' ? undefined : JSON.parse(text);
  }
  async setViewportSize(size) {
    this.viewport = size;
    if (this.starting) await this.cmd('set', 'viewport', size.width, size.height);
  }
  viewportSize() { return this.viewport; }

  async sync() {
    if (this.proxy.mock) return;
    // Only import new test credentials. Replaying the same Set-Cookie on every
    // navigation would undo session changes made in the browser itself.
    const { cookies } = await this.request.storageState();
    const pending = cookies.filter(c => ['localhost', '127.0.0.1'].includes(c.domain.replace(/^\./, '')));
    const state = JSON.stringify(pending);
    if (this.lastCookies !== state) {
      this.cookies.push(...pending);
      this.lastCookies = state;
    }
    this.cookies.push(...this.ctx.added.splice(0));
    if (this.started && this.cookies.length) {
      const status = await this.js(`fetch(${JSON.stringify(this.proxy.syncURL)}, {credentials:'include',cache:'no-store'}).then(r=>r.status)`);
      if (status !== 200 || this.cookies.length) throw Error('WebKit cookie sync failed');
    }
  }
  async navigate(args, options = {}) {
    this.proxy.lastResponse = null;
    await this.cmd(...args);
    if (options.waitUntil === 'networkidle') await this.waitForLoadState('networkidle', options);
    return this.proxy.lastResponse;
  }
  async goto(url, options = {}) {
    if (options.referer) unsupported('navigation referer');
    const dest = new URL(this.proxy.navigationURL(new URL(url, this.baseURL).href));
    if (dest.origin !== new URL(this.proxy.syncURL).origin) unsupported('navigation outside isolated frontend');
    await this.sync();
    return this.navigate(['open', dest.href], options);
  }
  async reload(options) {
    await this.sync();
    return this.navigate(['reload'], options);
  }
  goBack(options) { return this.navigate(['back'], options); }
  goForward(options) { return this.navigate(['forward'], options); }
  title() { return this.cmd('get', 'title'); }
  async waitForTimeout(n) { await delay(n); if (this.started) await this.flushEvents(); }
  async waitForFunction(fn, arg, options = {}) {
    const end = Date.now() + (options.timeout || 60000);
    do {
      const value = await this.evaluate(fn, arg);
      if (value) return { jsonValue: async () => value };
      await delay(80);
    } while (Date.now() < end);
    throw Error('waitForFunction timed out');
  }
  async close() {
    if (this.closed) return;
    this.closed = true;
    const info = this.testInfo;
    if (info?.status === 'timedOut') {
      const locator = this.lastLocator;
      info.annotations.push({ type: 'tabkite-timeout',
        description: locator ? `${locator.op}: ${locator.retry}` : `last command: ${this.lastCommand || 'open'}` });
    }
    try {
      await this.session?.release(this.started && !this.failure);
    } finally {
      await this.proxy?.close();
      if (this.uploadRoot) fs.rmSync(this.uploadRoot, { recursive: true, force: true });
      this.emit('close');
    }
    if (this.failure) throw this.failure;
  }
}

class Context extends EventEmitter {
  constructor(request, options, pool) {
    super();
    this.request = request;
    this._options = { baseURL: process.env.DEV_TEST_BASE_URL, ...options };
    this.added = [];
    this.pool = pool;
  }
  async setup() {
    const o = this._options;
    if (o.permissions?.length || o.isMobile || o.hasTouch) unsupported('browser context emulation');
    this.page = new Page(this);
    await this.page.setup();
    return this;
  }
  async newPage() {
    if (this.used) unsupported('shared browser context across pages');
    this.used = true;
    this.emit('page', this.page);
    return this.page;
  }
  pages() { return this.used && !this.page.isClosed() ? [this.page] : []; }
  async addCookies(cookies) {
    this.added.push(...cookies);
    if (this.page.started) await this.page.sync();
  }
  async cookies() {
    if (this.page.started) return JSON.parse(await this.page.cmd('cookies', 'get'));
    return [...(await this.request.storageState()).cookies, ...this.added];
  }
  route(...args) { return this.page.proxy.context.route(...args); }
  unroute(...args) { return this.page.proxy.context.unroute(...args); }
  unrouteAll(...args) { return this.page.proxy.context.unrouteAll(...args); }
  setExtraHTTPHeaders(headers) { return this.page.proxy.context.setExtraHTTPHeaders(headers); }
  addInitScript(...args) { return this.page.addInitScript(...args); }
  grantPermissions() { unsupported('browser permissions'); }
  newCDPSession() { unsupported('CDP'); }
  async close() { await this.page?.close(); }
}

exports.test = pw.test.extend({
  tabkitePool: [async ({}, use) => {
    const pool = new Pool();
    try { await use(pool); } finally { await pool.close(); }
  }, { scope: 'worker' }],
  browser: [async ({ playwright, tabkitePool }, use) => {
    const contexts = new Set();
    async function newContext(options = {}) {
      const request = await playwright.request.newContext({ baseURL: process.env.DEV_TEST_BASE_URL });
      const ctx = new Context(request, options, tabkitePool);
      contexts.add(ctx);
      const close = ctx.close.bind(ctx);
      ctx.close = async () => {
        if (contexts.delete(ctx)) try { await close(); } finally { await request.dispose(); }
      };
      return ctx.setup();
    }
    const closeContexts = () => Promise.all([...contexts].map(ctx => ctx.close()));
    try { await use({ newContext, newPage: async options => (await newContext(options)).newPage(), closeContexts }); }
    finally { await closeContexts(); }
  }, { scope: 'worker' }],
  // Playwright's browser fixture is worker-scoped. Release contexts created
  // by the test itself before the worker can lease its next WebKit session.
  tabkiteCleanup: [async ({ browser }, use) => {
    try { await use(); } finally { await browser.closeContexts(); }
  }, { auto: true }],
  context: async ({ request, _combinedContextOptions, tabkitePool }, use) => {
    const ctx = new Context(request, _combinedContextOptions, tabkitePool);
    try { await ctx.setup(); await use(ctx); } finally { await ctx.close(); }
  },
  page: async ({ context }, use) => { await use(await context.newPage()); },
});
exports.expect = pw.expect;
exports.chromium = {
  launchPersistentContext: () => unsupported('Chromium extensions'),
  launch: () => unsupported('Chromium launch'),
};
