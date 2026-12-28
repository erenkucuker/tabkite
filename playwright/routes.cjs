'use strict';

const http = require('node:http');
const net = require('node:net');
const { readFile } = require('node:fs/promises');
const { extname } = require('node:path');
const { randomUUID } = require('node:crypto');
const req = require('node:module').createRequire(process.cwd() + '/package.json');
const { urlMatches } = req('playwright-core/lib/coreBundle').iso;

const empty = Buffer.alloc(0);
const lower = headers => Object.fromEntries(Object.entries(headers || {}).filter(([, value]) => value !== undefined).map(([name, value]) => [name.toLowerCase(), value]));
function transportHeaders(headers) {
  const result = { ...headers };
  for (const name of ['connection', 'keep-alive', 'proxy-connection', 'transfer-encoding', 'te', 'trailer', 'upgrade', 'proxy-authorization', 'proxy-authenticate']) delete result[name];
  return result;
}
function asBuffer(data) {
  if (Buffer.isBuffer(data)) return data;
  if (data === undefined || data === null) return empty;
  return Buffer.from(typeof data === 'string' ? data : JSON.stringify(data));
}
async function collect(stream) {
  const chunks = [];
  for await (const chunk of stream) chunks.push(chunk);
  return chunks.length === 1 ? chunks[0] : Buffer.concat(chunks);
}
function headerMethods(get) {
  return {
    headers: () => ({ ...get() }), allHeaders: async () => ({ ...get() }),
    headerValue: async name => get()[name.toLowerCase()] ?? null,
    headersArray: async () => Object.entries(get()).flatMap(([name, values]) => [values].flat().map(value => ({ name, value }))),
  };
}
function responseFor(request, status, headers, content, url = request.url(), statusText = http.STATUS_CODES[status]) {
  return {
    ...headerMethods(() => headers), status: () => status, statusText: () => statusText,
    request: () => request, url: () => url, ok: () => status >= 200 && status < 300,
    body: async () => content, text: async () => (await content).toString('utf8'),
    json: async () => JSON.parse((await content).toString('utf8')),
    finished: async () => { await content; return null; },
  };
}
function cookieLine(c) {
  const parts = [`${c.name}=${c.value}`, `Path=${c.path || '/'}`];
  if (c.expires != null && c.expires !== -1) parts.push(`Expires=${new Date(c.expires * 1000).toUTCString()}`);
  if (c.secure) parts.push('Secure');
  if (c.httpOnly) parts.push('HttpOnly');
  if (c.sameSite) parts.push(`SameSite=${c.sameSite}`);
  return parts.join('; ');
}
function routeTable() {
  const entries = [], active = new Set();
  return {
    entries, active, headers: {},
    async route(match, handler, { times = Infinity } = {}) { entries.unshift({ match, handler, times }); },
    async unroute(match, handler) {
      for (let i = entries.length - 1; i >= 0; i--) {
        const entry = entries[i];
        if (entry.match === match && (!handler || handler === entry.handler)) entries.splice(i, 1);
      }
    },
    async unrouteAll({ behavior = 'default' } = {}) {
      entries.length = 0;
      if (behavior === 'wait') await Promise.allSettled([...active]);
    },
    async setExtraHTTPHeaders(headers) { this.headers = lower(headers); },
  };
}

// Serialized before application scripts. Keep logical URLs intact in bundles
// and init scripts (they may sign them); alias only at the transport boundary.
function installTransport(origins) {
  const marker = Symbol.for('tabkite.transport');
  if (window.fetch[marker]) return;
  const aliases = new Map(origins);
  const remap = value => {
    if (typeof value !== 'string' && !(value instanceof URL)) return value;
    const text = String(value);
    if (!/^https?:|^\/\//i.test(text)) return value;
    let url;
    try { url = new URL(text, document.baseURI); } catch { return value; }
    const alias = aliases.get(url.origin);
    return alias && !url.username && !url.password ? alias + url.pathname + url.search + url.hash : value;
  };
  const fetch = window.fetch;
  window.fetch = function (input, init) {
    return fetch.call(this, remap(input), init);
  };
  Object.defineProperty(window.fetch, marker, { value: true });
  for (const name of ['Request', 'EventSource']) {
    if (!window[name]) continue;
    window[name] = new Proxy(window[name], {
      construct(target, args, ctor) {
        if (args.length) args[0] = remap(args[0]);
        return Reflect.construct(target, args, ctor);
      },
    });
  }
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url, ...options) {
    return open.call(this, method, remap(url), ...options);
  };
  const beacon = Navigator.prototype.sendBeacon;
  if (beacon) Navigator.prototype.sendBeacon = function (url, body) {
    return beacon.call(this, remap(url), body);
  };
}

async function createProxy(page) {
  const front = new URL(process.env.DEV_TEST_BASE_URL || page.baseURL);
  const api = new URL(process.env.DEV_TEST_API_URL);
  for (const target of [front, api]) {
    if (target.protocol !== 'http:' || !['localhost', '127.0.0.1'].includes(target.hostname) || !target.port || target.username || target.password)
      throw new Error('UNSUPPORTED: non-isolated test server');
  }
  const local = routeTable(), context = routeTable();
  context.setExtraHTTPHeaders = context.setExtraHTTPHeaders.bind(context);
  const servers = [], sockets = new Set(), outgoing = new Set(), waiters = new Set();
  // Network.framework bypasses even explicit proxy match domains for localhost
  // and IP loopback. A reserved *.localhost name stays a secure context but goes
  // through CONNECT. Keep ports, paths and same-site relationships unchanged.
  const alias = target => `http://${target.hostname === 'localhost' ? 'tabkite' : 'ipv4'}.localhost:${target.port}`;
  const ui = alias(front), backend = alias(api);
  const syncPath = '/.well-known/' + randomUUID();
  const mockPrefix = '/.well-known/' + randomUUID() + '/';
  const pending = new Set([ui, backend]);
  const bindings = new Map();
  let documentOrigin;
  const proxy = { context, navigationURL, canonical, inject, close, preloads: [], lastResponse: null, syncURL: ui + syncPath,
    get mock() { return documentOrigin && documentOrigin !== front.origin; },
    bind(handler) {
      const path = '/.well-known/' + randomUUID();
      bindings.set(path, handler);
      return { url: ui + path, dispose: () => bindings.delete(path) };
    },
    verify() {
      if (closed || pending.size) throw new Error('WebKit failed to intercept isolated HTTP via the loopback proxy');
    },
  };
  let closed = false;
  function track(socket) {
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
  }
  async function listen(server) {
    server.on('connection', track);
    await new Promise((resolve, reject) => {
      server.once('error', reject);
      server.listen(0, '127.0.0.1', () => { server.off('error', reject); resolve(); });
    });
    servers.push(server);
    return server.address().port;
  }
  // WebKit sends CONNECT even for plain HTTP. Terminate it at our own HTTP
  // parser, never at the supplied destination. Bun cannot adopt an arbitrary
  // net.Socket into node:http, so each authority gets a private local parser.
  const parsers = new Map();
  function connect(socket) {
    let head = '';
    socket.setTimeout(10000, () => socket.destroy());
    socket.on('error', () => socket.destroy());
    socket.on('data', handshake);
    function handshake(chunk) {
      head += chunk.toString('latin1');
      if (head.length > 16384) return socket.destroy();
      if (!head.includes('\r\n\r\n')) return;
      socket.pause();
      socket.off('data', handshake);
      const authority = /^CONNECT ([^ ]+) HTTP\/1\.[01]\r\n/.exec(head)?.[1];
      const port = parsers.get(authority);
      if (!port || head.indexOf('\r\n\r\n') !== head.length - 4)
        return socket.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n');
      const parser = net.connect(port, '127.0.0.1', () => {
        socket.setTimeout(0);
        socket.write('HTTP/1.1 200 Connection Established\r\n\r\n');
        socket.pipe(parser).pipe(socket);
      });
      track(parser);
      parser.on('error', () => socket.destroy());
      parser.once('close', () => socket.destroy());
      socket.once('close', () => parser.destroy());
    }
  }
  async function close() {
    if (closed) return;
    closed = true;
    bindings.clear();
    for (const stop of waiters) stop(new Error('Page closed'));
    for (const client of outgoing) client.destroy();
    for (const socket of sockets) socket.destroy();
    await Promise.all(servers.map(server => new Promise(resolve => server.close(resolve))));
  }
  try {
    for (const origin of pending) {
      const host = new URL(origin).host;
      const server = http.createServer((incoming, res) => {
        if (incoming.headers.host !== host || !incoming.url.startsWith('/')) return res.writeHead(403).end();
        handle(incoming, res, origin).catch(error => {
          res.destroy();
          if (!closed && !page.isClosed()) page.fault(error);
        });
      });
      parsers.set(host, await listen(server));
    }
    proxy.port = await listen(net.createServer(connect));
  } catch (e) { await close(); throw e; }
  const sources = `'self' ${ui} ${backend}`;
  const policy = [`default-src ${sources} data: blob:`, `connect-src ${sources} data: blob:`,
    `script-src ${sources} blob: data: 'unsafe-inline' 'unsafe-eval' 'wasm-unsafe-eval'`,
    `style-src ${sources} 'unsafe-inline' data: blob:`, `form-action ${sources}`,
    ...['frame', 'media', 'font', 'img', 'worker'].map(kind => `${kind}-src ${sources} data: blob:`)].join('; ');
  const mappings = new Map([[front.origin, ui], [api.origin, backend]]);
  const origins = new RegExp(`(?:${Array.from(mappings.keys(), origin => origin.replaceAll('.', '\\.')).join('|')})(?!\\d)`, 'g');
  function rewrite(text) {
    return text.replace(origins, origin => mappings.get(origin));
  }
  // A fresh lease may stand for one routed site instead of the app. Keep the
  // real loopback origin and native pathname, without mixing website data or
  // letting a fixture fall through to either authenticated upstream.
  function navigationURL(original) {
    const target = new URL(original);
    if (!['http:', 'https:'].includes(target.protocol) || target.username || target.password)
      throw new Error('UNSUPPORTED: navigation scheme or credentials');
    const origin = target.origin === ui ? front.origin : target.origin;
    if (origin !== front.origin && (origin === api.origin || origin === backend)) throw new Error('UNSUPPORTED: API navigation');
    if (documentOrigin && origin !== documentOrigin ||
        !documentOrigin && origin !== front.origin && (page.starting || page.cookies.length))
      throw new Error('UNSUPPORTED: mixed website origins in one page');
    documentOrigin = origin;
    return url(original);
  }
  function url(original) {
    const parsed = new URL(original, page.baseURL);
    if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) throw new Error('UNSUPPORTED: navigation scheme or credentials');
    if (parsed.origin === ui || parsed.origin === backend) return parsed.href;
    const suffix = parsed.pathname + parsed.search + parsed.hash;
    if (parsed.origin === api.origin) return backend + suffix;
    if (parsed.origin === (documentOrigin || front.origin)) return ui + suffix;
    return ui + mockPrefix + encodeURIComponent(parsed.origin) + suffix;
  }
  function canonical(input) {
    if (!input.startsWith(ui + '/') && !input.startsWith(backend + '/') && input !== ui && input !== backend) return input;
    if (input.startsWith(ui + mockPrefix)) {
      const rest = input.slice((ui + mockPrefix).length);
      const slash = rest.indexOf('/');
      if (slash === -1) throw new Error('Malformed mock URL');
      const origin = new URL(decodeURIComponent(rest.slice(0, slash)));
      if (!['http:', 'https:'].includes(origin.protocol) || origin.username || origin.password ||
          [front.origin, api.origin, ui, backend].includes(origin.origin)) throw new Error('UNSUPPORTED: mock origin');
      return origin.origin + rest.slice(slash);
    }
    return input.startsWith(backend) ? api.origin + input.slice(backend.length) : (documentOrigin || front.origin) + input.slice(ui.length);
  }
  // Only rewrite external literals covered by explicit absolute URL fixtures. Never open an external socket.
  function mockLiterals(text, json) {
    for (const table of [local, context]) for (const { match } of table.entries) {
      if (typeof match !== 'string' || !match.startsWith('https://')) continue;
      const literal = match.split('*', 1)[0];
      if (!text.includes(literal)) continue;
      // Preserve visible links and arbitrary fixture fields. Map only explicit
      // script endpoints and navigation URL fields intercepted by a fixture.
      if (json) text = text.replace(/("(?:url|image_url|[a-z_]*image)"\s*:\s*")([^"\\]+)"/g, (all, prefix, value) =>
        value.startsWith(literal) && urlMatches(page.baseURL, value, match) ? prefix + url(value) + '"' : all);
      else if (literal === match) text = text.replaceAll(literal, url(literal));
    }
    return text;
  }
  const bootstrap = `(${installTransport.toString()})(${JSON.stringify([...mappings])});`;
  function inject(text, csp) {
    const nonce = /<script\b[^>]*\snonce=["']([A-Za-z0-9+/_=-]+)["']/i.exec(text)?.[1] || /'nonce-([A-Za-z0-9+/_=-]+)'/.exec(csp || '')?.[1];
    const attr = nonce ? ` nonce="${nonce}"` : '';
    const transport = proxy.mock ? `(${installTransport})(${JSON.stringify([[documentOrigin, ui]])});` : bootstrap;
    const scripts = [transport, ...proxy.preloads, ...page.init].map(code => `<script${attr}>${code.replace(/<\/script/gi, '<\\/script')}\n</script>`).join('');
    const head = /<head\b[^>]*>/i.exec(text) || /<!doctype\b[^>]*>/i.exec(text);
    const at = head ? head.index + head[0].length : 0;
    return text.slice(0, at) + scripts + text.slice(at);
  }
  function waitFor(event, match, { timeout = 30000 } = {}) {
    return new Promise((resolve, reject) => {
      function stop(error, result) {
        clearTimeout(timer); waiters.delete(stop); page.off(event, check);
        if (error) reject(error); else resolve(result);
      }
      async function check(value) {
        try {
          if (await (typeof match === 'function' ? match(value) : urlMatches(page.baseURL, value.url(), match))) stop(null, value);
        } catch (error) { stop(error); }
      }
      const timer = timeout ? setTimeout(() => stop(new Error(`Timeout ${timeout}ms waiting for ${event}`)), timeout) : undefined;
      waiters.add(stop);
      page.on(event, check);
    });
  }
  for (const method of ['route', 'unroute', 'unrouteAll', 'setExtraHTTPHeaders']) page[method] = local[method].bind(local);
  page.waitForRequest = (...args) => waitFor('request', ...args);
  page.waitForResponse = (...args) => waitFor('response', ...args);

  let frontAddress;
  function upstream(state, res, allowStream, timeout = 30000) {
    if (proxy.mock) throw new Error('UNSUPPORTED: upstream request from a routed website');
    const target = new URL(state.url);
    const fixture = allowStream && target.hostname === '127.0.0.1' && target.port && target.pathname === '/stream' && !target.search;
    if (target.protocol !== 'http:' || target.username || target.password || (!fixture && ![front.origin, api.origin].includes(target.origin)))
      throw new Error('UNSUPPORTED: non-fixture network request');
    if (closed) throw new Error('Page closed');
    const headers = transportHeaders(state.headers);
    headers.host = target.host;
    headers['accept-encoding'] = 'identity';
    delete headers['content-length'];
    if (state.body.length || ['POST', 'PUT', 'PATCH'].includes(state.method)) headers['content-length'] = String(state.body.length);
    // A localhost Next server may bind only ::1. Select the listening loopback
    // family on first use; a refused connection sent no request bytes.
    const selectFamily = target.origin === front.origin && front.hostname === 'localhost';
    const send = hostname => new Promise((resolve, reject) => {
      const client = http.request({ hostname, port: Number(target.port), method: state.method,
        path: target.pathname + target.search, headers, agent: false }, result => {
          if (selectFamily) frontAddress = hostname;
          resolve(result);
        });
      const cancel = () => client.destroy(Object.assign(new Error('Browser closed request'), { code: 'ECONNRESET' }));
      outgoing.add(client);
      res?.once('close', cancel);
      client.on('error', reject);
      client.once('close', () => { outgoing.delete(client); res?.off('close', cancel); });
      if (timeout) client.setTimeout(timeout, () => client.destroy(new Error('Upstream request timed out')));
      client.end(state.body);
    });
    if (!selectFamily || frontAddress) return send(selectFamily ? frontAddress : '127.0.0.1');
    return send('127.0.0.1').catch(error => {
      if (error.code !== 'ECONNREFUSED' || closed || res?.destroyed) throw error;
      return send('::1');
    });
  }
  async function handle(incoming, res, origin) {
    if (incoming.method === 'GET' && incoming.url === syncPath) {
      pending.delete(origin);
      if (origin !== ui) return res.writeHead(204, { 'cache-control': 'no-store' }).end();
      const cookies = (page.cookies || []).splice(0).map(cookieLine);
      res.writeHead(200, { 'cache-control': 'no-store', 'set-cookie': cookies, 'content-security-policy': policy, 'content-type': 'text/html' });
      // didFinishNavigation waits for subresources. Verify the API connection
      // independently before letting any application URL reach a handler.
      const probe = pending.has(backend) ? `<img hidden src="${backend + syncPath}">` : '';
      const preload = proxy.preloads.map(code => `<script>${code.replace(/<\/script/gi, '<\\/script')}\n</script>`).join('');
      return res.end('<!doctype html><title></title>' + preload + probe);
    }
    if (pending.size || (proxy.mock && origin !== ui)) return res.writeHead(403).end();
    // Test-owned callbacks are private to the lease and never enter route
    // handlers, request logs or upstream forwarding.
    const binding = bindings.get(incoming.url);
    if (binding) {
      if (origin !== ui || incoming.method !== 'POST' || incoming.headers.origin !== ui ||
          incoming.headers['content-type'] !== 'application/json') return res.writeHead(403).end();
      let payload;
      try { payload = JSON.parse((await collect(incoming)).toString()); }
      catch { return res.writeHead(400).end(); }
      if (closed || page.isClosed()) return res.writeHead(410).end();
      const result = await binding(payload);
      return res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify(result));
    }
    const original = canonical(origin + incoming.url);
    const parsed = new URL(original);
    const headers = { ...incoming.headers, ...context.headers, ...local.headers, host: parsed.host };
    if (proxy.mock) {
      delete headers.authorization;
      delete headers.cookie;
      delete headers['proxy-authorization'];
    }
    for (const name of ['origin', 'referer', 'next-url']) if (headers[name]) headers[name] = canonical(headers[name]);
    const matches = entry => urlMatches(page.baseURL, original, entry.match);
    const chain = [local, context].flatMap(table => table.entries.map(entry => ({ table, entry })));
    // Interception handles CORS preflights before the route handler, as Playwright does.
    const preflight = incoming.method === 'OPTIONS' && headers['access-control-request-method'];
    if (preflight && chain.some(({ entry }) => matches(entry))) {
      return res.writeHead(204, { 'access-control-allow-origin': incoming.headers.origin || '*',
        'access-control-allow-credentials': 'true', 'access-control-allow-methods': headers['access-control-request-method'],
        'access-control-allow-headers': headers['access-control-request-headers'] || '' }).end();
    }
    let body;
    try { body = await collect(incoming); } catch (error) { if (incoming.aborted) return; throw error; }
    let state = { url: original, headers, body, method: incoming.method };
    let failure = null, response, resolveResponse;
    const responseReady = new Promise(resolve => { resolveResponse = resolve; });
    const dest = headers['sec-fetch-dest'];
    const navigation = dest === 'document' || dest === 'iframe' || (!dest && /text\/html/.test(headers.accept || '') && !headers.rsc);
    const request = {
      ...headerMethods(() => state.headers), url: () => state.url, method: () => state.method,
      isNavigationRequest: () => navigation, resourceType: () => navigation ? 'document' : ({ empty: 'fetch', style: 'stylesheet' }[dest] || dest || 'other'),
      postData: () => state.body.length ? state.body.toString() : null,
      postDataBuffer: () => state.body.length ? state.body : null,
      postDataJSON: () => !state.body.length ? null : state.headers['content-type']?.includes('application/x-www-form-urlencoded')
        ? Object.fromEntries(new URLSearchParams(request.postData())) : JSON.parse(request.postData()),
      response: () => responseReady, failure: () => failure,
    };
    function emit(event, value) { if (!preflight && !closed && !page.isClosed()) page.emit(event, value); }
    function fail(reason) {
      if (failure || res.writableFinished) return;
      failure = { errorText: reason }; resolveResponse(null);
      res.destroy(); emit('requestfailed', request);
    }
    res.once('close', () => { if (!res.writableFinished) fail('cancelled'); });
    res.once('finish', () => emit('requestfinished', request));
    emit('request', request);
    function override(options = {}) {
      return { url: options.url || state.url, method: options.method || state.method,
        body: options.postData === undefined ? state.body : asBuffer(options.postData),
        headers: options.headers ? lower(options.headers) : state.headers };
    }
    async function fetchRoute(options = {}) {
      const next = override(options);
      const upstreamResponse = await upstream(next, null, !!options.url, options.timeout);
      const data = await collect(upstreamResponse);
      return responseFor(request, upstreamResponse.statusCode, upstreamResponse.headers, data, next.url, upstreamResponse.statusMessage);
    }
    function publish(status, source, content) {
      response = responseFor(request, status, source, content);
      if (navigation && dest !== 'iframe') proxy.lastResponse = response;
      resolveResponse(response);
      emit('response', response);
    }
    async function send(status, source, data, stream) {
      if (res.destroyed) { stream?.destroy(); return; }
      const wire = transportHeaders(source);
      if (proxy.mock) delete wire['set-cookie'];
      for (const name of ['access-control-allow-origin', 'content-security-policy', 'content-security-policy-report-only', 'link', 'refresh', 'x-action-redirect', 'x-nextjs-redirect']) {
        if (wire[name]) wire[name] = rewrite(wire[name]);
      }
      if (wire.location) wire.location = url(new URL(wire.location, original));
      if (wire.refresh) wire.refresh = wire.refresh.replace(/(\burl\s*=\s*)["']?([^"']+)["']?$/i,
        (_, prefix, target) => prefix + url(new URL(target.trim(), original)));
      const type = wire['content-type'] || '';
      const html = /text\/html/i.test(type);
      const isScript = /javascript|ecmascript|text\/x-component/i.test(type);
      if (html || navigation) {
        wire['content-security-policy'] = [wire['content-security-policy'], policy].filter(Boolean).join(', ');
        wire['x-dns-prefetch-control'] = 'off';
      }
      // Large unmodified bundles and API bodies should stay byte buffers.
      const needsFixtures = (isScript || /application\/json/i.test(type)) &&
        [local, context].some(table => table.entries.some(({ match }) => typeof match === 'string' && match.startsWith('https://')));
      if (data && status !== 204 && status !== 304 && (html && navigation || needsFixtures && !proxy.mock)) {
        if (wire['content-encoding'] && wire['content-encoding'] !== 'identity') throw new Error('UNSUPPORTED: compressed upstream despite identity encoding');
        const before = data.toString('utf8');
        const resources = html && !proxy.mock ? before.replace(/(<script\b[^>]*>)([\s\S]*?<\/script\s*>)|<(?:img|source|link|video|audio|iframe)\b[^>]*>/gi,
          (tag, script, body) => script ? rewrite(script) + body : rewrite(tag)) : before;
        let text = proxy.mock ? resources : mockLiterals(resources, !html && !isScript);
        if (html && navigation) text = inject(text, source['content-security-policy']);
        if (text !== before) data = Buffer.from(text);
      }
      if (state.method !== 'HEAD' && status !== 304) {
        delete wire['content-length'];
        if (data && status !== 204) wire['content-length'] = String(data.length);
      }
      let finishStream, rejectStream;
      const content = stream ? new Promise((resolve, reject) => { finishStream = resolve; rejectStream = reject; }) : data;
      if (stream) content.catch(() => {}); // Readers of body()/finished() receive the original error.
      res.writeHead(status, wire);
      if (!response) publish(status, source, content);
      if (!stream) return res.end(data);
      res.flushHeaders();
      const chunks = [];
      try {
        for await (const chunk of stream) {
          if (res.destroyed) throw Object.assign(new Error('Stream cancelled'), { code: 'ECONNRESET' });
          chunks.push(chunk);
          res.write(chunk);
        }
        finishStream(Buffer.concat(chunks)); res.end();
      } catch (error) { rejectStream(error); throw error; }
    }
    async function fulfill(options = {}) {
      const { response: base, status = base?.status() ?? 200, json, path, contentType } = options;
      const out = lower(options.headers ?? base?.headers());
      let data;
      if (json !== undefined) { data = Buffer.from(JSON.stringify(json)); out['content-type'] ??= 'application/json'; }
      else if (path) {
        data = await readFile(path);
        out['content-type'] ??= ({ '.webp': 'image/webp', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.wasm': 'application/wasm' })[extname(path)] || 'application/octet-stream';
      } else data = options.body !== undefined ? asBuffer(options.body) : base ? await base.body() : empty;
      if (contentType) out['content-type'] = contentType;
      if (headers.origin && headers.origin !== parsed.origin && !out['access-control-allow-origin']) {
        out['access-control-allow-origin'] = headers.origin;
        out['access-control-allow-credentials'] = 'true';
        out.vary = out.vary ? `${out.vary}, Origin` : 'Origin';
      }
      await send(status, out, data);
    }
    async function forward(options) {
      if (res.destroyed || closed) return;
      const next = override(options);
      try {
        const result = await upstream(next, res, !!options?.url);
        if (/text\/event-stream/i.test(result.headers['content-type'])) return await send(result.statusCode, result.headers, null, result);
        // Header waiters can release a gated producer before its body ends.
        const body = collect(result);
        publish(result.statusCode, result.headers, body);
        await send(result.statusCode, result.headers, await body);
      } catch (error) {
        if (res.destroyed && ['ECONNRESET', 'ERR_STREAM_PREMATURE_CLOSE'].includes(error.code)) return;
        throw error;
      }
    }
    async function dispatch(index) {
      while (index < chain.length) {
        const { table, entry } = chain[index++];
        const position = table.entries.indexOf(entry);
        if (position < 0 || !matches(entry)) continue;
        if (--entry.times === 0) table.entries.splice(position, 1);
        let action;
        function once(operation) {
          if (action) throw new Error('Route already handled');
          action = Promise.resolve().then(operation);
          return action;
        }
        const route = {
          request: () => request, fetch: fetchRoute,
          abort: (reason = 'failed') => once(() => fail(reason)),
          fulfill: options => once(() => fulfill(options)),
          continue: options => once(() => forward(options)),
          fallback: options => once(() => { state = override(options); return dispatch(index); }),
        };
        const pending = Promise.resolve().then(() => entry.handler(route, request));
        table.active.add(pending);
        try { await pending; } finally { table.active.delete(pending); }
        if (!action) throw new Error('Route handler returned without handling request');
        return action;
      }
      return forward();
    }
    try { await dispatch(0); }
    catch (error) {
      if (closed) return;
      fail('failed'); throw error;
    }
  }
  return proxy;
}

module.exports = { createProxy };
