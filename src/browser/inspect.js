({kind, selector, arg, nested}) => {
  // Ordinary CSS is scoped to the active document. Only a unique snapshot
  // marker may refer to a node in an open shadow tree or same-origin frame.
  function locate(root) {
    const match = root.querySelector(selector);
    if (match || !nested) return match;
    for (const el of root.querySelectorAll('*')) {
      const child = el.shadowRoot || (el.localName === 'iframe' && el.contentDocument);
      if (child) {
        const target = locate(child);
        if (target) return target;
      }
    }
    return null;
  }
  function visible(el) {
    for (; el; el = el.ownerDocument.defaultView.frameElement) {
      if (!el.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) return false;
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height) return false;
    }
    return true;
  }
  if (kind === 'count' && !nested) return document.querySelectorAll(selector).length;
  const el = locate(document);
  if (kind === 'count') return Number(!!el);
  if (kind === 'wait') {
    if (arg === 'attached') return !!el;
    if (arg === 'detached') return !el;
    return (!!el && visible(el)) === (arg === 'visible');
  }
  if (!el) throw Error('Element not found: ' + selector);
  switch (kind) {
    case 'text': return el.innerText ?? el.textContent;
    case 'html': return el.innerHTML;
    case 'value': return String(el.value ?? '');
    case 'attr': return el.getAttribute(arg) ?? '';
    case 'visible': return visible(el);
    case 'enabled': return !el.matches(':disabled') && !el.closest('[aria-disabled="true" i],[inert]');
    case 'checked': return el.checked === true || el.getAttribute('aria-checked') === 'true';
    case 'box': {
      const {x, y, width, height} = el.getBoundingClientRect();
      return `x:      ${x}\ny:      ${y}\nwidth:  ${width}\nheight: ${height}`;
    }
    case 'styles': {
      const style = el.ownerDocument.defaultView.getComputedStyle(el);
      return Array.from(style).sort().map(name => `${name}: ${style.getPropertyValue(name)}`).join('\n');
    }
  }
}
