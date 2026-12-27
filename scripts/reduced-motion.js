// Injected at document start only for --reduced-motion. WKWebView has no public
// per-view motion setting. Keep native MediaQueryLists for compound queries so
// changes to viewport, color scheme, etc. still deliver their normal events.
(() => {
  const feature = /\(\s*prefers-reduced-motion\s*(?::\s*(reduce|no-preference)\s*)?\)/gi;
  const reduce = query => query.replace(feature, (_, value) =>
    value?.toLowerCase() === 'no-preference' ? '(width < 0px)' : '(min-width: 0px)');
  const match = window.matchMedia.bind(window);
  window.matchMedia = query => match(typeof query === 'string' ? reduce(query) : query);

  function media(list) {
    if (!list?.length) return;
    const query = list.mediaText;
    const next = reduce(query);
    if (next !== query) list.mediaText = next;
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
    if (event.target instanceof HTMLLinkElement) apply(event.target.sheet);
  }, true);
  new MutationObserver(records => {
    for (const { target, addedNodes } of records) {
      if (target instanceof HTMLStyleElement) apply(target.sheet);
      else for (const node of addedNodes) {
        if (node instanceof HTMLStyleElement) apply(node.sheet);
      }
    }
  }).observe(document, { childList: true, subtree: true });
})();
