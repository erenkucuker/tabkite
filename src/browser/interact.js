({op, selector, marked, data}) => {
  // with_element retains the exact marked node even across a shadow or frame
  // boundary. Never substitute a host or another node carrying a copied marker.
  const el = marked ? window[Symbol.for('tabkite.page.v1')]?.marked?.el : document.querySelector(selector);
  if (marked && (!el?.isConnected || !el.matches(selector))) throw new Error('Stale reference; snapshot again');
  if (!el) throw new Error('Missing target');
  if (el.matches(':disabled')) throw new Error('Disabled target');
  for (let node = el; node; node = node.assignedSlot || node.parentElement ||
      node.parentNode?.host || node.ownerDocument.defaultView?.frameElement) {
    if (node.matches('[inert],[aria-disabled="true" i]')) throw new Error('Disabled target');
  }
  if (!el.getClientRects().length || el.ownerDocument.defaultView.getComputedStyle(el).visibility !== 'visible')
    throw new Error('Hidden target');

  switch (op) {
    case 'hit': {
      el.scrollIntoView({block:'nearest', inline:'nearest', behavior:'instant'});
      const r = el.getBoundingClientRect();
      const hit = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2);
      if (!hit || !el.contains(hit)) throw new Error('Target obscured or outside viewport');
      break;
    }
    case 'scrollintoview':
      el.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'});
      break;
    case 'focus':
      el.focus();
      if (el.getRootNode().activeElement !== el) throw new Error('Target did not take focus');
      break;
    case 'highlight':
      el.style.setProperty('outline', '3px solid #ff3366', 'important');
      el.style.setProperty('outline-offset', '2px', 'important');
      break;
    case 'check':
    case 'uncheck': {
      const native = el.matches('input[type=checkbox], input[type=radio]');
      if (!native && !el.matches('[role=checkbox], [role=switch], [role=radio]'))
        throw new Error('Expected checkbox or radio');
      const checked = native ? el.checked : el.getAttribute('aria-checked') === 'true';
      if (op === 'uncheck' && checked && el.matches('input[type=radio], [role=radio]'))
        throw new Error('Cannot uncheck a radio button');
      return checked;
    }
    case 'select': {
      if (el.localName !== 'select') throw new Error('Expected select');
      if (!el.multiple && data.values.length > 1) throw new Error('Not a multiple select');
      const normalize = s => s.replace(/\s+/g, ' ').trim();
      const selected = new Set();
      for (const value of data.values) {
        const label = normalize(value);
        let match;
        for (const option of el.options) {
          if (data.by === 'label' ? normalize(option.label) !== label : option.value !== value) continue;
          if (match && option.value !== match.value) throw new Error('Ambiguous option label');
          match ??= option;
        }
        if (!match || match.matches(':disabled')) throw new Error('Missing or disabled option');
        selected.add(match);
      }
      // Dormer selects one option by value. Multi-select needs one atomic change
      // after validating all requested options, not a series of replacements.
      if (data.values.length === 1) return selected.values().next().value.value;
      for (const option of el.options) option.selected = selected.has(option);
      for (const type of ['input', 'change']) el.dispatchEvent(new Event(type, {bubbles:true}));
      break;
    }
  }
  return true;
}
