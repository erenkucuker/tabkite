({kind, value, name, exact, index, text}) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const content = el => el.innerText ?? el.textContent;
  const matches = (s, query) => s != null && (exact ? clean(s) === query : clean(s).includes(query));
  const roles = {
    article:'article', aside:'complementary', button:'button', datalist:'listbox',
    details:'group', dialog:'dialog', fieldset:'group', figure:'figure', footer:'contentinfo',
    form:'form', header:'banner', hr:'separator', li:'listitem', main:'main', math:'math',
    menu:'list', meter:'meter', nav:'navigation', ol:'list', optgroup:'group', option:'option',
    output:'status', p:'paragraph', progress:'progressbar', search:'search', summary:'button',
    table:'table', tbody:'rowgroup', td:'cell', textarea:'textbox', tfoot:'rowgroup',
    thead:'rowgroup', tr:'row', ul:'list'
  };
  const inputRoles = {
    button:'button', checkbox:'checkbox', image:'button', number:'spinbutton', radio:'radio',
    range:'slider', reset:'button', search:'searchbox', submit:'button', text:'textbox',
    tel:'textbox', url:'textbox', email:'textbox'
  };
  function role(el) {
    const explicit = clean(el.getAttribute('role'));
    if (explicit) return explicit.split(' ')[0].toLowerCase();
    const tag = el.localName;
    if (/^h[1-6]$/.test(tag)) return 'heading';
    if (tag === 'a' || tag === 'area') return el.hasAttribute('href') ? 'link' : null;
    if (tag === 'img') return el.getAttribute('alt') === '' && !el.ariaLabel ? 'presentation' : 'img';
    if (tag === 'select') return el.multiple || el.size > 1 ? 'listbox' : 'combobox';
    if (tag === 'input') return el.list ? 'combobox' : inputRoles[el.type];
    if (tag === 'th') return el.scope === 'row' ? 'rowheader' : 'columnheader';
    if (tag === 'section' && (el.ariaLabel || el.hasAttribute('aria-labelledby'))) return 'region';
    return Object.hasOwn(roles, tag) ? roles[tag] : null;
  }
  function label(el) {
    const ids = clean(el.getAttribute('aria-labelledby'));
    if (ids) {
      const labels = ids.split(' ').map(id => el.getRootNode().getElementById(id));
      const result = clean(labels.map(n => n && (n.ariaLabel || content(n))).join(' '));
      if (result) return result;
    }
    return clean(el.ariaLabel) || (el.labels && clean(Array.from(el.labels, content).join(' ')));
  }
  function accessibleName(el) {
    const named = label(el);
    if (named) return named;
    if (el.matches('img,area,input[type=image]')) return clean(el.alt || el.title);
    if (el.matches('input[type=button],input[type=reset],input[type=submit]')) {
      return clean(el.value || (el.type === 'submit' ? 'Submit' : el.type === 'reset' ? 'Reset' : ''));
    }
    if (!el.matches('input,textarea,select')) {
      const body = clean(content(el)) || clean(el.querySelector('img[alt]')?.alt);
      if (body) return body;
    }
    return clean(el.title || el.placeholder);
  }
  function semantic() {
    if (kind === 'testid') return document.querySelector(`[data-testid="${CSS.escape(value)}"]`);
    const attr = {placeholder:'placeholder', alt:'alt', title:'title'}[kind];
    if (attr) {
      for (const el of document.querySelectorAll(`[${attr}]`)) {
        if (matches(el.getAttribute(attr), clean(value))) return el;
      }
      return null;
    }
    if (kind === 'label') {
      for (const el of document.querySelectorAll('input,textarea,select,button,meter,output,progress,[aria-label],[aria-labelledby]')) {
        if (matches(label(el), clean(value))) return el;
      }
      return null;
    }
    if (kind === 'text') {
      const query = clean(value);
      // Match the smallest containing node, not an ancestor such as <main>.
      let match = null;
      for (const el of document.body.querySelectorAll('*')) {
        if (match && !match.contains(el)) break;
        if (!el.matches('script,style,template,noscript') && matches(content(el), query)) match = el;
      }
      return match;
    }
    const wanted = value.toLowerCase();
    const query = name == null ? null : clean(name);
    for (const el of document.querySelectorAll('*')) {
      if (role(el) !== wanted || el.closest('[inert],[aria-hidden="true" i]') ||
          !el.checkVisibility({checkVisibilityCSS:true})) continue;
      if (query === null) return el;
      const candidate = accessibleName(el);
      if (exact ? candidate === query : candidate.toLowerCase().includes(query.toLowerCase())) return el;
    }
    return null;
  }
  const target = index === null ? semantic() : Array.prototype.at.call(document.querySelectorAll(value), index);
  if (!target) throw Error(`No element found by ${kind}: ${value}`);
  if (text) return content(target);
  const token = Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  target.setAttribute('data-tabkite-find-' + token, '');
  return token;
}
