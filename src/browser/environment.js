async (op, args) => {
  if (op === 'storage') {
    const [area, action, key, value] = args;
    if (area !== 'local' && area !== 'session') throw Error('storage local|session [get [KEY] | set KEY VALUE | clear]');
    const store = area === 'local' ? localStorage : sessionStorage;
    if (args.length === 1 || (args.length === 2 && ['list', 'get'].includes(action))) {
      return Object.fromEntries(Object.keys(store).map(k => [k, store.getItem(k)]));
    }
    if (action === 'get' && args.length === 3) return store.getItem(key);
    if (action === 'set' && args.length === 4) store.setItem(key, value);
    else if (action === 'clear' && args.length === 2) store.clear();
    else if (args.length === 2 && !action.startsWith('-') && action !== 'set') return store.getItem(action);
    else throw Error('storage local|session [get [KEY] | set KEY VALUE | clear]');
    return 'OK';
  }

  if (op === 'pushstate') {
    if (args[0] === '--') args.shift();
    else if (args[0]?.startsWith('-')) throw Error('pushstate [--] URL');
    if (args.length !== 1 || !args[0].trim()) throw Error('pushstate [--] URL');
    const target = new URL(args[0], document.baseURI);
    if (!['http:', 'https:'].includes(target.protocol) || target.origin !== location.origin ||
        target.username || target.password) throw Error('pushstate requires a same-origin HTTP(S) URL');
    const router = window.next?.router;
    if (typeof router?.push === 'function') {
      const changed = await router.push(target.pathname + target.search + target.hash);
      if (changed === false) throw Error('router cancelled pushstate');
    } else {
      history.pushState(null, '', target.href);
      if (location.href !== target.href) throw Error('pushstate navigation was cancelled');
      window.dispatchEvent(new PopStateEvent('popstate', {state: history.state}));
      window.dispatchEvent(new Event('navigate'));
    }
    return location.href;
  }

  if (!['http:', 'https:'].includes(location.protocol)) throw Error('cookies require an HTTP(S) page');
  // The page sends document.cookie writes to WebKit's network process asynchronously.
  // Order a read on that connection before Dormer verifies from the UI process.
  async function syncCookie(name) {
    if (window.cookieStore) await cookieStore.get(name);
    else void document.cookie;
  }
  if (op === 'clearCookies') {
    for (const deletion of args) document.cookie = deletion;
    await syncCookie(args.at(-1).split('=', 1)[0]);
    return true;
  }

  // Use only the active document's cookie authority. WebKit can silently ignore a
  // write; the caller verifies it against Dormer's cookie store, not document.cookie.
  const [name, value, ...options] = args;
  if (name === '--curl') throw Error('WebKit does not support cookie imports');
  if (args.length < 2 || !/^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/.test(name) || name.startsWith('--') ||
      /[;\x00-\x1f\x7f]/.test(value) || value.trim() !== value) throw Error('invalid cookie name or value');
  const host = location.hostname;
  const seen = new Set();
  let path = '/', secure = false, domain, sameSite, expires;
  for (let i = 0; i < options.length; i++) {
    const flag = options[i];
    if (seen.has(flag)) throw Error(`duplicate cookie option: ${flag}`);
    seen.add(flag);
    if (flag === '--secure') { secure = true; continue; }
    if (!['--domain', '--path', '--same-site', '--expires'].includes(flag)) {
      throw Error(`unsupported WebKit cookie option: ${flag} (current host, no HttpOnly)`);
    }
    const data = options[++i];
    if (!data || data.startsWith('--')) throw Error(`missing value for ${flag}`);
    if (flag === '--domain') {
      domain = data.toLowerCase();
      if (domain.replace(/^\./, '') !== host) throw Error('cookie domain must match the current host');
    } else if (flag === '--path') {
      if (!data.startsWith('/') || /[;\x00-\x1f\x7f]/.test(data) || data.trim() !== data) throw Error('invalid cookie path');
      path = data;
    } else if (flag === '--same-site') {
      if (!/^(Strict|Lax|None)$/i.test(data)) throw Error('expected SameSite Strict, Lax or None');
      sameSite = data;
    } else {
      expires = new Date(Number(data) * 1000);
      if (!/^\d+$/.test(data) || !Number.isFinite(expires.getTime())) throw Error('expected Unix expiry in seconds');
    }
  }
  if (sameSite?.toLowerCase() === 'none' && !secure) throw Error('SameSite=None requires --secure');
  let cookie = `${name}=${value}; Path=${path}`;
  if (domain) cookie += `; Domain=${domain}`;
  if (secure) cookie += '; Secure';
  if (sameSite) cookie += `; SameSite=${sameSite}`;
  if (expires) cookie += `; Expires=${expires.toUTCString()}`;
  document.cookie = cookie;
  await syncCookie(name);
  return {name, value, host, path, secure, expired: !!expires && expires <= Date.now()};
}
