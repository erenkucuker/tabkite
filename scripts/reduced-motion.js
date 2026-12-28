// The CLI sets a fixed preference. The Playwright bridge can change it without
// recreating the web view or discarding a live page's state.
(preference => {
  const feature = /\(\s*prefers-reduced-motion\s*(?::\s*(reduce|no-preference)\s*)?\)/gi;
  const rewrite = query => preference === null ? query : query.replace(feature, (_, value) =>
    (value || 'reduce').toLowerCase() === preference ? '(min-width: 0px)' : '(width < 0px)');
  const match = window.matchMedia.bind(window);
  const mutable = !!window.webkit.messageHandlers.tabkiteLifecycle;
  const originals = new WeakMap(), queries = new Set();
  window.matchMedia = query => {
    if (typeof query !== 'string' || !/prefers-reduced-motion/i.test(query)) return match(query);
    let current = match(rewrite(query));
    if (!mutable) return current;
    // A stable event target delegates compound queries to native WebKit.
    const list = match('all');
    const notify = () => list.dispatchEvent(new MediaQueryListEvent('change', { media: query, matches: current.matches }));
    function update() {
      const was = current.matches;
      current.removeEventListener('change', notify);
      current = match(rewrite(query));
      current.addEventListener('change', notify);
      if (was !== current.matches) notify();
    }
    Object.defineProperties(list, {
      matches: { get: () => current.matches },
      media: { value: query },
      [Symbol.for('tabkite.updateMotion')]: { value: update },
    });
    current.addEventListener('change', notify);
    queries.add(new WeakRef(list));
    return list;
  };

  function media(list) {
    if (!list?.length) return;
    const query = originals.get(list) ?? list.mediaText;
    const next = rewrite(query);
    if (next !== list.mediaText) {
      if (mutable) originals.set(list, query);
      list.mediaText = next;
    }
  }

  function apply(sheet) {
    if (!sheet) return;
    media(sheet.media);
    let rules;
    try {
      rules = sheet.cssRules;
    } catch (error) {
      // Cross-origin sheets without CORS are deliberately opaque to the page.
      if (error.name === 'SecurityError') return;
      throw error;
    }
    for (const rule of rules) {
      if (rule instanceof CSSImportRule) apply(rule.styleSheet);
      else if (rule instanceof CSSMediaRule || rule instanceof CSSGroupingRule) apply(rule);
    }
  }

  // A linked sheet becomes readable only after load. Inline styles can also
  // arrive later (e.g. CSS-in-JS during client-side navigation).
  document.addEventListener('load', event => {
    if (preference !== null && event.target instanceof HTMLLinkElement) apply(event.target.sheet);
  }, true);
  const observer = new MutationObserver(records => {
    for (const { target, addedNodes } of records) {
      if (target instanceof HTMLStyleElement) apply(target.sheet);
      else for (const node of addedNodes) {
        if (node instanceof HTMLStyleElement) apply(node.sheet);
      }
    }
  });
  // Native motion is the default. Avoid walking every CSS rule and observing
  // every DOM mutation until a test explicitly emulates a preference.
  function observe() {
    if (preference === null) observer.disconnect();
    else observer.observe(document, { childList: true, subtree: true });
  }
  observe();
  if (mutable) Object.defineProperty(window, Symbol.for('tabkite.motion'), {
    value: next => {
      if (preference === next) return;
      preference = next;
      observe();
      for (const sheet of document.styleSheets) apply(sheet);
      for (const ref of queries) {
        const list = ref.deref();
        if (list) list[Symbol.for('tabkite.updateMotion')]();
        else queries.delete(ref);
      }
    },
  });
})
