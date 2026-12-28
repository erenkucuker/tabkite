'use strict';

const fs = require('node:fs');
const req = require('node:module').createRequire(process.cwd() + '/package.json');
const json = JSON.stringify;
const slot = 'globalThis[Symbol.for("tabkite.evaluation")]';
const transport = 'globalThis[Symbol.for("tabkite.binding")]';
const inlineLimit = 100000; // Leave room for UTF-8 and both JSON quoting layers.

// Use the installed Playwright wire format on both ends. JSON alone loses
// undefined array entries, negative zero, dates and repeated object references.
let runtime;
function serializers() {
  if (runtime) return runtime;
  const bundle = fs.readFileSync(req.resolve('playwright-core/lib/coreBundle'), 'utf8');
  const start = bundle.indexOf('// packages/isomorphic/utilityScriptSerializers.ts\n');
  const end = bundle.indexOf('// packages/playwright-core/src/generated/utilityScriptSource.ts', start);
  if (start < 0 || end < 0) throw Error('UNSUPPORTED: installed Playwright serializer format');
  const source = `(() => {
    const __esm = definitions => Object.values(definitions)[0];
    ${bundle.slice(start, end)}
    init_utilityScriptSerializers();
    return { encode: value => serializeAsCallArgument(value, fallThrough => ({ fallThrough })), decode: parseEvaluationResultValue };
  })()`;
  runtime = { ...new Function('return ' + source)(), init: `${slot} ??= ${source};` };
  return runtime;
}

function script(input) {
  if (typeof input === 'string') return input;
  if (input.url) throw Error('UNSUPPORTED: remote script');
  if (input.path) return fs.readFileSync(input.path, 'utf8');
  if (typeof input.content !== 'string') throw Error('Expected script content or path');
  return input.content;
}

// Serialized into the page. Capture fetch before application scripts run, and
// never send credentials or follow a redirect when invoking a host callback.
function capture(fetch) {
  return async (url, payload) => {
    const response = await fetch(url, { method: 'POST', mode: 'same-origin', credentials: 'omit', redirect: 'error',
      headers: { 'content-type': 'application/json' }, body: JSON.stringify(payload) });
    if (!response.ok) throw Error(`Local binding failed (${response.status})`);
    return response.json();
  };
}

function expose(name, url, invoke, codec) {
  Object.defineProperty(window, name, { configurable: true, writable: true, value: async (...args) => {
    const result = await invoke(url, codec.encode(args));
    if ('error' in result) throw codec.decode(result.error);
    return codec.decode(result.value);
  } });
}

// Avoid duplicating large source text into the size-limited MCP command. Only
// the browser's own lease can fetch the payload; it is released after the call.
async function withText(page, text, expression) {
  if (text.length < inlineLimit) return page.js(expression(json(text)));
  const binding = page.proxy.bind(() => text);
  try {
    return await page.js(expression(`await ${transport}(${json(binding.url)}, null)`));
  } finally { binding.dispose(); }
}

function install(page) {
  page.proxy.preloads.push(`${transport} ??= (${capture})(window.fetch.bind(window));`);
  const names = new Set();
  let initialized = false;
  function codec() {
    const value = serializers();
    if (!initialized) {
      page.proxy.preloads.push(value.init);
      initialized = true;
    }
    return value;
  }
  function call(fn, arg) {
    if (typeof fn !== 'function') return script(fn);
    return `(${fn})(${slot}.decode(${json(codec().encode(arg))}))`;
  }
  page.addInitScript = async (fn, arg) => { page.init.push(call(fn, arg)); };
  page.evaluate = async (fn, arg) => {
    const { init, decode } = codec();
    const source = typeof fn === 'string' ? `(0,eval)(${json(fn)})` : call(fn, arg);
    if (source.length >= inlineLimit) {
      const result = await withText(page, source, text =>
        `${init}(async () => [${slot}.encode(await (0,eval)(${text}))])()`);
      return decode(result[0]);
    }
    // The current document may predate the first use of a serializer. Only
    // install on a miss, never repeat an evaluation that may have side effects.
    const expression = `(async () => [${slot}.encode(await (${source}))])()`;
    const result = await page.js(`${slot} ? ${expression} : null`) ?? await page.js(init + expression);
    return decode(result[0]);
  };
  page.exposeFunction = async (name, fn) => {
    if (names.has(name)) throw Error(`Function "${name}" has been already registered`);
    if (typeof fn !== 'function') throw Error('Expected a callback function');
    const { init, encode, decode } = codec();
    const binding = page.proxy.bind(async payload => {
      try { return { value: encode(await fn(...decode(payload))) }; }
      catch (error) { return { error: encode(error) }; }
    });
    const source = `(${expose})(${json(name)},${json(binding.url)},${transport},${slot});`;
    names.add(name);
    page.proxy.preloads.push(source);
    if (page.started) await page.js(init + source);
  };
  page.setContent = html => withText(page, page.proxy.inject(html), text => `(async () => {
    const html = ${text};
    document.open();
    window[Symbol.for('tabkite.lifecycle')]?.();
    document.write(html);
    document.close();
  })()`);
  page.addScriptTag = async options => {
    await withText(page, script(options), text => `(async () => {
      const script = document.createElement('script');
      script.nonce = document.querySelector('script[nonce]')?.nonce || '';
      script.type = ${json(options.type || 'text/javascript')};
      script.textContent = ${text};
      const loaded = script.type === 'module' && new Promise((resolve, reject) => {
        script.onload = () => resolve(); script.onerror = () => reject(Error('Module failed to load'));
      });
      document.head.appendChild(script);
      if (loaded) await loaded;
    })()`);
  };
}

module.exports = { install };
