'use strict';

const req = require('node:module').createRequire(process.cwd() + '/package.json');
const fs = require('node:fs');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const { iso } = req('playwright-core/lib/coreBundle');
const json = JSON.stringify;
const slot = 'globalThis[Symbol.for("tabkite.playwright.1.66")]';
const methods = ['Role', 'Text', 'Label', 'TestId', 'Title', 'Placeholder', 'AltText'];
const unsupported = feature => { throw new Error('UNSUPPORTED: ' + feature); };

// Only load the installed version's pure locator builders, matcher and injected source.
// Do not instantiate a Playwright browser, transport or synthetic DOM.
let runtime;
function playwright() {
  if (runtime) return runtime;
  const bundle = fs.readFileSync(req.resolve('playwright-core/lib/coreBundle'), 'utf8');
  function section(text, from, until) {
    const start = text.indexOf(from);
    const end = text.indexOf(until, start + from.length);
    if (start < 0 || end < 0) unsupported('installed Playwright bundle format');
    return text.slice(start, end);
  }
  const builders = section(bundle, 'function getByAttributeTextSelector(', 'var init_locatorUtils =');
  const selectors = new Function('escapeForTextSelector', 'escapeForAttributeSelector',
    builders + `\nreturn {${methods.map(name => `${name}:getBy${name}Selector`).join(',')}};`)(iso.escapeForTextSelector, iso.escapeForAttributeSelector);
  let source, textMatcher, initialize;
  function injectedSource() {
    if (!source) {
      const literal = section(bundle, '    source5 = ', ';\n').trim().slice('source5 = '.length);
      source = new Function('return ' + literal)();
    }
    return source;
  }
  runtime = {
    selectors,
    get TextMatcher() {
      if (!textMatcher) {
        const matcher = section(injectedSource(), 'var ExpectedTextMatcher = class', 'function deepEquals(');
        textMatcher = new Function('normalizeWhiteSpace', matcher + '\nreturn ExpectedTextMatcher;')(iso.normalizeWhiteSpace);
      }
      return textMatcher;
    },
    get initialize() {
      const options = { isUnderTest: false, sdkLanguage: 'javascript', frameSeq: 1, testIdAttributeName: 'data-testid', stableRafCount: 1, browserName: 'webkit', shouldPrependErrorPrefix: false, isUtilityWorld: false, customEngines: [] };
      return initialize ??= `(() => { if (${slot}) return; const module = {};\n${injectedSource()}\nconst injected = new (module.exports.InjectedScript())(globalThis, ${json(options)}); ${slot} = (${inDocument}).bind(null, injected); })()`;
    },
  };
  return runtime;
}

// Translate the installed parser's AST rather than splitting on ">>" (which
// can also appear in quoted strings and regular expressions). Unsupported
// engines, captures and extended CSS are left entirely to Playwright.
function nativeSteps(parsed, scoped = false) {
  if (parsed.capture !== undefined) return null;
  const steps = [];
  const pattern = value => value instanceof RegExp ? { source: value.source, flags: value.flags } : value;
  for (const { name, source, body } of parsed.parts) {
    if (name === 'css') {
      if (body.some(group => group.simples.some(part => part.selector.functions.length))) {
        if (body.length !== 1 || body[0].simples.length !== 1) return null;
        const { css, functions } = body[0].simples[0].selector;
        steps.push({ css: css || '*' });
        for (const fn of functions) {
          if (fn.name === 'visible' && !fn.args.length) steps.push({ visible: true });
          else if (fn.name === 'has-text' && fn.args.length === 1 && typeof fn.args[0] === 'string' && iso.normalizeWhiteSpace(fn.args[0])) steps.push({ hasText: fn.args[0] });
          else return null;
        }
      } else {
        // Element.querySelectorAll can otherwise match ancestors outside the scope.
        const css = (scoped || steps.length) && body.some(group => group.simples.length > 1)
          ? body.map(group => ':scope ' + group.simples.map(({ selector, combinator }) => selector.css + ' ' + combinator).join(' ')).join(',')
          : source;
        steps.push({ css });
      }
    } else if (name === 'nth' && /^-?\d+$/.test(body)) {
      steps.push({ nth: Number(body) });
    } else if (name === 'visible' && ['true', 'false'].includes(body)) {
      steps.push({ visible: body === 'true' });
    } else if (['internal:role', 'internal:testid', 'internal:attr'].includes(name)) {
      const parsedAttr = iso.parseAttributeSelector(body, true);
      const role = name === 'internal:role';
      const step = role ? { role: parsedAttr.name } : {};
      if (!role && (parsedAttr.name || parsedAttr.attributes.length !== 1)) return null;
      for (const attr of parsedAttr.attributes) {
        if (attr.op !== '=') return null;
        const key = role
          ? ({ 'include-hidden': 'includeHidden' })[attr.name] || attr.name
          : ({ 'data-testid': 'testId', alt: 'altText', placeholder: 'placeholder', title: 'title' })[attr.name];
        if (!key || key in step) return null;
        if (role && !['name', 'level', 'checked', 'pressed', 'selected', 'expanded', 'disabled', 'includeHidden'].includes(key)) return null;
        step[key] = key === 'level' ? Number(attr.value) : pattern(attr.value);
        if (key === 'name' || !role) step.exact = attr.caseSensitive;
      }
      steps.push(step);
    } else if (['internal:text', 'internal:label', 'internal:has-text', 'internal:has-not-text'].includes(name)) {
      const key = { 'internal:text': 'text', 'internal:label': 'label', 'internal:has-text': 'hasText', 'internal:has-not-text': 'hasNotText' }[name];
      if (body.startsWith('/') && body.lastIndexOf('/') > 0) {
        const end = body.lastIndexOf('/');
        steps.push({ [key]: { source: body.slice(1, end), flags: body.slice(end + 1) } });
      } else if (body.startsWith('"') && /"[is]$/.test(body)) {
        steps.push({ [key]: JSON.parse(body.slice(0, -1)), exact: body.endsWith('s') });
      } else return null;
    } else if (['internal:has', 'internal:has-not', 'internal:chain', 'internal:and', 'internal:or'].includes(name)) {
      const inner = nativeSteps(body.parsed, scoped || !['internal:and', 'internal:or'].includes(name));
      if (!inner) return null;
      steps.push({ [name === 'internal:has-not' ? 'hasNot' : name.slice(9)]: inner });
    } else return null;
  }
  return steps;
}

// Runs inside the current document. No attributes, DOM markers or event synthesis.
async function inDocument(injected, frames, selector, op, arg, callback) {
  let root = document;
  let frameVisible = true;
  for (const frame of frames) {
    const host = injected.querySelector(injected.parseSelector(frame), root, true);
    if (!host) {
      if (op === 'visible') return { value: false };
      if (op === 'expect' && (arg.expression === 'to.have.count' || arg.expression.endsWith('.array'))) {
        const { matches, received } = injected.expectArray([], arg);
        return { matches, received: { value: received } };
      }
      if (op === 'expect' && ['to.be.hidden', 'to.be.detached'].includes(arg.expression)) return { matches: true };
      if (op === 'expect' && ['to.be.visible', 'to.be.attached', 'to.be.in.viewport'].includes(arg.expression)) return { matches: false };
      return { retry: 'waiting for iframe' };
    }
    frameVisible = injected.elementState(host, 'visible', frameVisible).matches;
    if (!host.contentDocument) throw new Error('UNSUPPORTED: inaccessible iframe');
    root = host.contentDocument;
  }
  const parsed = injected.parseSelector(selector);
  const elements = injected.querySelectorAll(parsed, root);
  const el = elements[0];
  const many = ['all', 'count', 'allTextContents', 'allInnerTexts'].includes(op) || (op === 'expect' && (arg.expression === 'to.have.count' || arg.expression.endsWith('.array')));
  if (!many && elements.length > 1) throw injected.strictModeViolationError(parsed, elements);
  if (op === 'expect') {
    if (!el && !many) {
      const positive = arg.expression === 'to.be.hidden' || arg.expression === 'to.be.detached';
      const negative = ['to.be.visible', 'to.be.attached', 'to.be.in.viewport'].includes(arg.expression);
      const success = arg.isNot ? negative : positive;
      return { matches: success ? !arg.isNot : arg.isNot, missing: !success };
    }
    if (arg.expression === 'to.be.in.viewport') {
      // IntersectionObserver delivery may be suspended. Never hold the MCP
      // evaluation open waiting for a frame, or turn no observation into zero.
      const observations = injected.viewportObservations ??= new WeakMap();
      let entries = observations.get(el);
      if (!entries) observations.set(el, entries = new Map());
      let entry = entries.get(arg.request);
      if (!entry) {
        entry = {};
        entries.set(arg.request, entry);
        const observer = new IntersectionObserver(([sample]) => {
          entry.ratio = sample.intersectionRatio;
          observer.disconnect();
        });
        observer.observe(el);
      }
      if (entry.ratio === undefined) return { retry: 'viewport observation' };
      entries.delete(arg.request);
      return { matches: entry.ratio > 0 && entry.ratio > (arg.expectedNumber ?? 0) - 1e-9, received: { value: `viewport ratio ${entry.ratio}` } };
    }
    // Run the installed matchers directly: building a full accessibility
    // snapshot for every transient text or visibility miss can stall polling.
    const result = many ? injected.expectArray(elements, arg) : await injected.expectSingleElement(el, arg, frameVisible);
    return result.matches !== arg.isNot ? { matches: result.matches } : { matches: result.matches, received: { value: result.received } };
  }
  if (op === 'all') return { value: await callback(elements, arg) };
  if (op === 'count') return { value: elements.length };
  if (op === 'allTextContents') return { value: elements.map(item => item.textContent || '') };
  if (op === 'allInnerTexts') return { value: elements.map(item => item.innerText) };
  if (op === 'visible') return { value: !!el && injected.elementState(el, 'visible', frameVisible).matches };
  if (!el) return { retry: 'element not found' };
  if (op === 'focus' || op === 'blur') {
    const result = op === 'focus' ? injected.focusNode(el, arg) : injected.blurNode(el);
    if (result === 'error:notconnected') return { retry: 'element detached' };
    if (op === 'focus' && !injected._activelyFocused(el).isFocused) return { retry: 'keyboard focus' };
    return {};
  }
  if (op === 'scroll') {
    el.scrollIntoView({ block: arg, inline: 'nearest', behavior: 'instant' });
    return {};
  }
  if (op === 'evaluate') return { value: await callback(el, arg) };
  if (op === 'getAttribute') return { value: el.getAttribute(arg) };
  if (op === 'innerText' && !(el instanceof root.defaultView.HTMLElement)) throw new Error('Node is not an HTMLElement');
  if (['textContent', 'innerText', 'innerHTML'].includes(op)) return { value: el[op] };
  if (op === 'selectedValues') return { value: Array.from(el.selectedOptions, item => item.value) };
  if (op === 'state') return { value: injected.elementState(el, arg, frameVisible).matches };
  if (op === 'box') {
    if (!injected.elementState(el, 'visible', frameVisible).matches) return { value: null };
    const { x, y, width, height } = el.getBoundingClientRect();
    return { value: { x, y, width, height } };
  }
  if (op === 'inputValue') {
    const input = injected.retarget(el, 'follow-label');
    if (!input.matches('input, textarea, select')) throw new Error('Not an input, textarea or select');
    return { value: input.value };
  }
  if (op !== 'action') throw new Error('UNSUPPORTED: locator operation ' + op);
  const { command, states, pointer, option, position } = arg;
  const direct = root === document && el.getRootNode() === document;
  const mouse = arg.mouse || (!direct && ['click', 'dblclick', 'hover'].includes(command));
  if (!direct && !mouse && command !== 'scrollintoview') throw new Error('UNSUPPORTED: native action outside main document');
  const node = ['fill', 'select', 'upload', 'check', 'uncheck'].includes(command) ? injected.retarget(el, 'follow-label') : el;
  if (!node) return { retry: 'element detached' };
  if (command === 'check' || command === 'uncheck') {
    if (injected.elementState(node, 'checked', true).matches === (command === 'check')) return { done: true };
  }
  if (command === 'select') {
    if (node.localName !== 'select') throw new Error('Expected select');
    const item = Array.prototype.find.call(node.options, item => item.value === option);
    if (!item || !injected.elementState(item, 'enabled', frameVisible).matches) return { retry: 'enabled option' };
  }
  if (command === 'scrollintoview' && !node.getClientRects().length) return { retry: 'layout box' };
  for (const state of states) {
    if (state !== 'stable' && !injected.elementState(node, state, frameVisible).matches) return { retry: state };
  }
  if (!node.isConnected) return { retry: 'element detached' };
  // Prefer unique IDs. Otherwise include each ancestor and sibling position, so
  // document.querySelector resolves exactly the node selected by Playwright.
  let css = '';
  for (let part = direct ? node : null; part; part = part.parentElement) {
    const id = part.id && '#' + CSS.escape(part.id);
    if (id && document.querySelectorAll(id).length === 1) {
      css = id + css;
      break;
    }
    let n = 1;
    for (let prev = part.previousElementSibling; prev; prev = prev.previousElementSibling) ++n;
    css = CSS.escape(part.localName) + `:nth-child(${n})` + css;
    if (part.parentElement) css = ' > ' + css;
  }
  if (direct && document.querySelector(css) !== node) return { retry: 'element moved' };
  let point;
  if (pointer) {
    const rect = node.getBoundingClientRect();
    const view = root.defaultView;
    const left = Math.max(0, rect.left), right = Math.min(view.innerWidth, rect.right);
    const top = Math.max(0, rect.top), bottom = Math.min(view.innerHeight, rect.bottom);
    if (left >= right || top >= bottom) return { scroll: true };
    let x = position ? rect.left + node.clientLeft + position.x : (left + right) / 2;
    let y = position ? rect.top + node.clientTop + position.y : (top + bottom) / 2;
    // Check every embedding frame as well as the target before sending a
    // native pointer. A clipped or covered frame cannot receive this click.
    for (let target = node; ; ) {
      if (injected.expectHitTarget({ x, y }, target) !== 'done') return { scroll: true, retry: 'pointer intercepted' };
      if (target.ownerDocument === document) break;
      target = target.ownerDocument.defaultView.frameElement;
      const bounds = target.getBoundingClientRect();
      const style = getComputedStyle(target);
      if (style.transform !== 'none') throw new Error('UNSUPPORTED: transformed iframe');
      x += bounds.left + target.clientLeft + parseFloat(style.paddingLeft);
      y += bounds.top + target.clientTop + parseFloat(style.paddingTop);
    }
    if (mouse) point = { x, y };
  }
  if (!states.includes('stable')) return { css };
  const stableTarget = injected.retarget(node, 'no-follow-label');
  const rect = [];
  for (const element of stableTarget === node ? [node] : [node, stableTarget]) {
    const { x, y, width, height } = element.getBoundingClientRect();
    rect.push(x, y, width, height);
  }
  if (!point) return { css, rect };
  rect.push(point.x, point.y);
  return { css, rect, point };
}

function deadline(options = {}) {
  // Playwright Test's outer timeout remains authoritative even for timeout: 0.
  return performance.now() + (options.timeout || 60000);
}
async function pause(page, until, signal, attempt) {
  if (page.isClosed()) throw new Error('Page closed');
  signal?.throwIfAborted();
  const remaining = until - performance.now();
  if (remaining <= 0) return false;
  await delay(Math.min(remaining, [20, 50, 100, 100, 250][Math.min(attempt, 4)]), undefined, { signal });
  return performance.now() < until;
}
function timeoutError(reason) {
  const error = new Error('Timed out waiting for ' + reason);
  error.name = 'TimeoutError';
  return error;
}

// Keep only operation names and fixed categories in timeout diagnostics.
// A pending query may outlive the command that started a concurrent wait.
function retryCategory(result) {
  if (result.missing) return 'missing';
  switch (result.retry) {
    case 'element not found': case 'waiting for iframe': return 'missing';
    case 'element detached': case 'element moved': return 'detached';
    case 'pointer intercepted': return 'obscured';
    case 'enabled': case 'enabled option': return 'disabled';
    case 'visible': case 'layout box': return 'hidden';
    case 'editable': return 'readonly';
    case 'non-inert': return 'inert';
    case 'keyboard focus': return 'focus';
    case 'document navigated': return 'navigation';
    case 'viewport observation': return 'viewport';
    default: return result.scroll ? 'scroll' : 'mismatch';
  }
}

async function* polling(page, op, options) {
  const until = deadline(options);
  const wait = { op, retry: 'query' };
  const pending = page._locatorWaits ??= new Set();
  pending.add(wait);
  page.lastLocator = wait;
  let attempt = 0;
  try {
    do {
      options.signal?.throwIfAborted();
      yield wait;
    } while (await pause(page, until, options.signal, attempt++));
  } finally {
    pending.delete(wait);
    if (page.lastLocator === wait) page.lastLocator = pending.size ? pending.values().next().value : undefined;
  }
}

let viewportRequest = 0;

class Scope {
  constructor(page, frames = []) { this._page = page; this._frames = frames; }
  locator(selector, options) { return new Locator(this, selector, options); }
  frameLocator(selector) { return this.locator(selector).contentFrame(); }
  async waitForURL(match, options = {}) {
    const until = deadline(options);
    let attempt = 0;
    do {
      const url = this._page.proxy.canonical(await this._page.js('location.href'));
      if (iso.urlMatches(this._page.baseURL, url, match)) return;
    } while (await pause(this._page, until, options.signal, attempt++));
    throw timeoutError('URL');
  }
  _expect(expression, options) { return this.locator(expression === 'to.match.aria' ? 'body' : ':root')._expect(expression, options); }
}
for (const name of methods) {
  Scope.prototype['getBy' + name] = function (value, options) {
    const builder = playwright().selectors[name];
    return this.locator(name === 'TestId' ? builder('data-testid', value) : builder(value, options));
  };
}

class Locator extends Scope {
  constructor(frame, selector, options = {}) {
    super(frame._page, frame._frames);
    this._frame = frame;
    this._apiName = 'Locator';
    this._selector = selector;
    for (const [key, engine] of [['hasText', 'has-text'], ['hasNotText', 'has-not-text'], ['has', 'has'], ['hasNot', 'has-not']]) {
      if (options[key]) this._selector += ` >> internal:${engine}=` + (key.endsWith('Text') ? iso.escapeForTextSelector(options[key], false) : this._inner(options[key]));
    }
    if (options.visible !== undefined) this._selector += ` >> visible=${!!options.visible}`;
  }
  page() { return this._page; }
  toString() { return iso.asLocatorDescription('javascript', this._selector); }
  [Symbol.for('nodejs.util.inspect.custom')]() { return this.toString(); }
  _inner(other) {
    if (other._frame !== this._frame) throw new Error('Locators must belong to the same frame');
    return json(other._selector);
  }
  locator(next, options) {
    const selector = typeof next === 'string' ? next : 'internal:chain=' + this._inner(next);
    return new Locator(this._frame, `${this._selector} >> ${selector}`, options);
  }
  contentFrame() { return new Scope(this._page, [...this._frames, this._selector]); }
  filter(options) { return new Locator(this._frame, this._selector, options); }
  and(other) { return this.locator('internal:and=' + this._inner(other)); }
  or(other) { return this.locator('internal:or=' + this._inner(other)); }
  nth(index) { return this.locator('nth=' + index); }
  first() { return this.nth(0); }
  last() { return this.nth(-1); }
  visible() { return this.filter({ visible: true }); }
  async _query(op, arg, callback) {
    const page = this._page;
    if (!this._frames.length && !callback && !['focus', 'blur', 'scroll'].includes(op) && !(op === 'action' && arg.mouse) &&
        !(op === 'expect' && ['to.match.aria', 'to.be.in.viewport', 'to.have.property', 'to.have.accessible.name',
          'to.have.accessible.description', 'to.have.accessible.error.message'].includes(arg.expression))) {
      if (this._steps === undefined) this._steps = nativeSteps(iso.parseSelector(this._selector));
      if (this._steps) {
        const request = json({ selector: this._steps, op, arg });
        const result = JSON.parse(await page.cmd('query', request));
        if (!result.unsupported) return result;
        // The injected engine also handles light DOM after navigation. Do
        // not repeat a rejected native scan on every poll of this locator.
        this._steps = null;
      }
    }
    const expr = `(${slot} ? ${slot}(${json(this._frames)},${json(this._selector)},${json(op)},${json(arg)},${callback ? '(' + callback.toString() + ')' : 'undefined'}) : null)`;
    const result = await page.js(expr);
    if (result !== null) return result;
    await page.js(playwright().initialize);
    return (await page.js(expr)) ?? { retry: 'document navigated' };
  }
  async _read(op, arg, callback, options = {}) {
    for await (const wait of polling(this._page, op, options)) {
      const result = await this._query(op, arg, callback);
      if (!result.retry) return result.value;
      wait.retry = retryCategory(result);
    }
    throw timeoutError('locator ' + op);
  }
  async _expect(expression, options = {}) {
    const { timeout, signal, title, ...params } = options;
    params.expression = expression;
    params.isNot = !!options.isNot;
    params.omitMatchedValue = true;
    if (expression === 'to.be.in.viewport') params.request = ++viewportRequest;
    if (expression === 'to.match.aria') params.expectedValue = iso.parseAriaSnapshotUnsafe(req('playwright-core/lib/utilsBundle').yaml, params.expectedValue);
    const urlMatcher = expression === 'to.have.url' && new (playwright().TextMatcher)(params.expectedText[0]);
    let result;
    for await (const wait of polling(this._page, expression, options)) {
      if (urlMatcher) {
        const value = this._page.proxy.canonical(await this._page.js('location.href'));
        result = { matches: urlMatcher.matches(value), received: { value } };
      } else {
        result = await this._query('expect', params);
      }
      if (result.matches === !params.isNot) return { matches: result.matches };
      wait.retry = retryCategory(result);
    }
    return { matches: params.isNot, timedOut: true, received: result.received, errorMessage: result.missing ? 'Error: element(s) not found' : undefined };
  }
  async waitFor(options = {}) {
    const state = options.state || 'visible';
    if (!['visible', 'hidden', 'attached', 'detached'].includes(state)) unsupported('waitFor state');
    const result = await this._expect('to.be.' + state, { timeout: options.timeout, signal: options.signal });
    if (!result.matches) throw timeoutError(state);
  }
  evaluate(fn, arg, options) { return this._read('evaluate', arg, fn, options); }
  evaluateAll(fn, arg) { return this._read('all', arg, fn); }
  count() { return this._read('count'); }
  async all() { return Array.from({ length: await this.count() }, (_, index) => this.nth(index)); }
  allTextContents() { return this._read('allTextContents'); }
  allInnerTexts() { return this._read('allInnerTexts'); }
  innerText(options) { return this._read('innerText', undefined, undefined, options); }
  innerHTML(options) { return this._read('innerHTML', undefined, undefined, options); }
  textContent(options) { return this._read('textContent', undefined, undefined, options); }
  getAttribute(name, options) { return this._read('getAttribute', name, undefined, options); }
  inputValue(options) { return this._read('inputValue', undefined, undefined, options); }
  boundingBox(options) {
    if (this._frames.length) unsupported('iframe bounding box');
    return this._read('box', undefined, undefined, options);
  }
  isVisible() { return this._read('visible'); }
  async isHidden() { return !await this.isVisible(); }
  isChecked(options) { return this._read('state', 'checked', undefined, options); }
  isEnabled(options) { return this._read('state', 'enabled', undefined, options); }
  isDisabled(options) { return this._read('state', 'disabled', undefined, options); }
  isEditable(options) { return this._read('state', 'editable', undefined, options); }

  async _act(command, args, options = {}) {
    const pointer = ['click', 'dblclick', 'hover', 'check', 'uncheck'].includes(command);
    const mouse = command === 'hover' || !!(options.modifiers?.length || options.position || options.delay ||
      options.button && options.button !== 'left' || options.clickCount && options.clickCount !== 1);
    if (mouse && !['click', 'dblclick', 'hover'].includes(command)) unsupported(command + ' with modified pointer or timing');
    let states = [];
    if (pointer) states = command === 'hover' ? ['visible', 'stable'] : ['visible', 'enabled', 'stable', 'non-inert'];
    if (command === 'scrollintoview') states = ['stable'];
    if (command === 'fill') states = ['visible', 'enabled', 'editable', 'non-inert'];
    if (command === 'select') states = ['visible', 'enabled', 'non-inert'];
    if (options.force) unsupported(command + ' force');
    let result, scrolled, sample;
    for await (const wait of polling(this._page, command, options)) {
      result = await this._query('action', { command, states, pointer, mouse, position: options.position, option: command === 'select' ? args[0] : undefined });
      if (result.done) return;
      // Sample the resolved target across separate browser turns. Node's
      // monotonic deadline and timers work even with a paused page clock.
      if (states.includes('stable')) {
        const previous = sample;
        sample = result.rect ? result : undefined;
        if (sample && (previous?.css !== sample.css || sample.rect.length !== previous.rect.length || !sample.rect.every((v, i) => v === previous.rect[i]))) {
          result = { retry: 'stable' };
          wait.retry = 'unstable';
          continue;
        }
      }
      if (result.css !== undefined) {
        if (options.trial) return;
        options.signal?.throwIfAborted();
        if (command === 'scrollintoview') {
          result = await this._query('scroll', 'nearest');
          if (result.retry) {
            wait.retry = retryCategory(result);
            continue;
          }
        } else if (result.point) {
          const { x, y } = result.point;
          const { modifiers, button, clickCount, delay } = options;
          if (command === 'hover') await this._page.mouse.move(x, y, { modifiers });
          else await this._page.mouse[command](x, y, { modifiers, button, clickCount, delay });
        } else {
          try {
            await this._page.cmd(command, result.css, ...args);
          } catch (error) {
            // Only retry failures from the pre-dispatch target check. A
            // failed post-click assertion must never replay a user action.
            if (!['click', 'dblclick'].includes(command) ||
                !/^Tabkite (?:click|dblclick): Error: (?:Missing target|Disabled target|Hidden target|Target obscured or outside viewport)$/.test(error.message)) throw error;
            wait.retry = error.message.endsWith('Missing target') ? 'missing' : error.message.endsWith('Disabled target') ? 'disabled' :
              error.message.endsWith('Hidden target') ? 'hidden' : 'obscured';
            result = { retry: error.message };
            sample = undefined;
            continue;
          }
        }
        return;
      }
      wait.retry = retryCategory(result);
      if (result.scroll && result.scroll !== scrolled) {
        await this._query('scroll', 'center');
        scrolled = result.scroll;
      } else if (!result.scroll) scrolled = undefined;
    }
    throw timeoutError(`${command}: ${result.retry || 'outside viewport'}`);
  }
  click(options) { return this._act('click', [], options); }
  dblclick(options) { return this._act('dblclick', [], options); }
  check(options) { return this._act('check', [], options); }
  uncheck(options) { return this._act('uncheck', [], options); }
  setChecked(checked, options) { return checked ? this.check(options) : this.uncheck(options); }
  hover(options) { return this._act('hover', [], options); }
  scrollIntoViewIfNeeded(options) { return this._act('scrollintoview', [], options); }
  focus(options) { return this._read('focus', false, undefined, options); }
  blur(options) { return this._read('blur', false, undefined, options); }
  fill(value, options) { return this._act('fill', [value], options); }
  clear(options) { return this.fill('', options); }
  async press(key, options = {}) {
    if (options.delay) unsupported('press delay');
    await this._read('focus', true, undefined, options);
    await this._page.cmd('press', key);
  }
  async pressSequentially(text, options = {}) {
    const until = deadline(options);
    await this._read('focus', true, undefined, options);
    for (const char of text) {
      options.signal?.throwIfAborted();
      if (performance.now() >= until) throw timeoutError('pressSequentially');
      await this._page.cmd('press', char);
      if (options.delay) await delay(options.delay, undefined, { signal: options.signal });
    }
  }
  async selectOption(value, options) {
    if (typeof value !== 'string') unsupported('non-string selectOption');
    await this._act('select', [value], options);
    return this._read('selectedValues');
  }
  async setInputFiles(input, options) {
    const files = Array.isArray(input) ? input : [input];
    if (files.length > 32) unsupported('more than 32 files');
    const root = this._page.uploadRoot;
    if (!root || !path.isAbsolute(root)) unsupported('unapproved upload root');
    const { randomUUID } = require('node:crypto');
    const { pipeline } = require('node:stream/promises');
    const { O_RDONLY, O_NOFOLLOW, O_NONBLOCK } = fs.constants;
    const limit = 32 * 1024 * 1024;
    const manifest = [];
    try {
      for (const file of files) {
        const name = typeof file === 'string' ? path.basename(file) : file.name;
        if (!name || name === '.' || name === '..' || path.basename(name) !== name || name.includes('\0')) unsupported('invalid upload name');
        // Dormer only opens direct children of its approved directory. Keep
        // the original display name separate so even duplicate names work.
        const source = randomUUID();
        const target = path.join(root, source);
        manifest.push({ source, name });
        if (typeof file !== 'string') {
          if (!Buffer.isBuffer(file.buffer) || file.buffer.length > limit) unsupported('invalid upload payload or file over 32 MiB');
          await fs.promises.writeFile(target, file.buffer, { flag: 'wx', mode: 0o600 });
          continue;
        }
        const info = req('@playwright/test').test.info();
        // Resolve both sides of the /var -> /private/var alias. Never follow
        // a final symlink, even when copying a fixture or test output.
        const dir = await fs.promises.realpath(path.dirname(file));
        const allowed = await Promise.all([root, info.project.testDir, info.outputDir].map(async base => {
          const canonical = await fs.promises.realpath(base).catch(error => {
            if (error.code !== 'ENOENT') throw error;
          });
          return canonical && (dir === canonical || dir.startsWith(canonical + path.sep));
        }));
        if (!allowed.some(Boolean)) unsupported('upload outside test root');
        const handle = await fs.promises.open(path.join(dir, name), O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
        try {
          const stat = await handle.stat();
          if (!stat.isFile() || stat.size > limit) unsupported('expected regular upload file up to 32 MiB');
          await pipeline(handle.createReadStream({ autoClose: false, end: limit }),
            fs.createWriteStream(target, { flags: 'wx', mode: 0o600 }));
        } finally {
          await handle.close();
        }
      }
      await this._act('upload', ['files', json(manifest)], options);
    } finally {
      await Promise.all(manifest.map(({ source }) => fs.promises.rm(path.join(root, source), { force: true })));
    }
  }
  tap() { unsupported('touch input'); }
  async screenshot(options = {}) {
    const until = deadline(options);
    await this.waitFor({ ...options, state: 'visible' });
    return this._page.screenshot(options, async () => {
      let previous, attempt = 0;
      do {
        const { value } = await this._query('evaluate', undefined, el => {
          if (!el.getClientRects().length) return;
          el.scrollIntoView({ behavior: 'instant', block: 'nearest', inline: 'nearest' });
          let { x, y, width, height } = el.getBoundingClientRect();
          if (!width || !height) return;
          for (let view = el.ownerDocument.defaultView; view !== window; view = view.parent) {
            const frame = view.frameElement, box = frame.getBoundingClientRect();
            x += box.left + frame.clientLeft;
            y += box.top + frame.clientTop;
          }
          const fullPage = x < 0 || y < 0 || x + width > innerWidth || y + height > innerHeight;
          if (fullPage) { x += scrollX; y += scrollY; }
          return { fullPage, clip: { x, y, width, height } };
        });
        if (value && previous && previous.fullPage === value.fullPage &&
            Object.keys(value.clip).every(key => value.clip[key] === previous.clip[key])) return value;
        previous = value;
      } while (await pause(this._page, until, options.signal, attempt++));
      throw timeoutError('visible, stable screenshot target');
    });
  }
  dispatchEvent() { unsupported('synthetic events'); }
}

function install(page) {
  const frame = new Scope(page);
  page._apiName = 'Page';
  page.mainFrame = () => frame;
  for (const method of ['locator', 'frameLocator', ...methods.map(name => 'getBy' + name)]) page[method] = frame[method].bind(frame);
  if (!page.waitForURL) page.waitForURL = frame.waitForURL.bind(frame);
  if (!page.click) page.click = (selector, options) => frame.locator(selector).click(options);
}

module.exports = { install };
