(request) => {
  const key = Symbol.for('tabkite.page.v1');
  const hex = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  const safe = text => text.replace(/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g, ' ');
  const clean = text => safe(text || '').replace(/\s+/g, ' ').trim();
  const state = window[key];
  const roles = {__proto__:null, a:'link', button:'button', textarea:'textbox',select:'select', summary:'summary'};
  const types = {checkbox:'checkbox',radio:'radio',range:'slider',submit:'button',button:'button',reset:'button'};
  const stale = {error:'Stale reference; snapshot again'};

  function parent(el) {
    return el.assignedSlot || el.parentElement || el.parentNode?.host;
  }
  // A detached iframe's old document can still contain connected nodes. Follow
  // only current documents all the way to this tab, including across slots.
  function available(el) {
    while (el) {
      if (el.matches('[inert],[aria-hidden="true" i]')) return false;
      const up = parent(el);
      if (up) {
        if (up.localName === 'details' && !up.open && up.querySelector(':scope > summary') !== el)
          return false;
        el = up;
        continue;
      }
      const doc = el.ownerDocument;
      if (doc === document) return true;
      el = doc.defaultView?.frameElement;
      if (el?.contentDocument !== doc || !el.isConnected || !el.getClientRects().length ||
          getComputedStyle(el).visibility !== 'visible') return false;
    }
    return false;
  }
  function disabled(el) {
    if (el.matches(':disabled')) return true;
    for (; el; el = parent(el) || el.ownerDocument.defaultView?.frameElement)
      if (el.getAttribute('aria-disabled') === 'true') return true;
    return false;
  }
  // Test the point Dormer will dispatch to, not just the iframe/host's center.
  function hitTarget(el) {
    el.scrollIntoView({block:'nearest', inline:'nearest', behavior:'instant'});
    const r = el.getBoundingClientRect();
    let x = r.x + r.width/2, y = r.y + r.height/2;
    const path = [el];
    for (let doc = el.ownerDocument; doc !== document;) {
      const frame = doc.defaultView.frameElement;
      const box = frame.getBoundingClientRect();
      x += box.x + frame.clientLeft;
      y += box.y + frame.clientTop;
      path.push(frame);
      doc = frame.ownerDocument;
    }
    while (path.length) {
      const target = path.pop(), doc = target.ownerDocument;
      let hit = doc.elementFromPoint(x,y);
      while (hit?.shadowRoot && hit !== target) {
        const inner = hit.shadowRoot.elementFromPoint(x,y);
        if (inner === hit) break;
        hit = inner;
      }
      while (hit && hit !== target) hit = parent(hit);
      if (!hit) return false;
      if (path.length) {
        // Map the actual top-level point back into frame CSS pixels. A padded
        // or transformed frame may put a different element under that point.
        const view = doc.defaultView, style = getComputedStyle(target);
        const p = view.webkitConvertPointFromPageToNode(target,
          new view.WebKitPoint(x + view.scrollX, y + view.scrollY));
        x = p.x - target.clientLeft - parseFloat(style.paddingLeft);
        y = p.y - target.clientTop - parseFloat(style.paddingTop);
      }
    }
    return true;
  }
  function check(entry, el) {
    if (!el?.isConnected || el.getRootNode() !== (entry.scope ? entry.scope.deref() : document) ||
        !el.getClientRects().length || !available(el) || getComputedStyle(el).visibility !== 'visible' ||
        describe(el, wrapsTree(el)) !== entry.label) return stale;
    if (!request.elementOnly) {
      if (disabled(el)) return {error:'Disabled target'};
      if ((request.click || entry.scope) && !hitTarget(el))
        return {error:'Target obscured or outside viewport'};
    }
  }
  if (request.op === 'release') {
    const marked = state?.marked;
    if (!marked || marked.token !== request.token) return stale;
    state.marked = null;
    const {el, token} = marked;
    const name = 'data-tabkite-' + token;
    if (!marked.nested) { el.removeAttribute(name); return true; }
    function restore(node) {
      node.removeAttribute(name);
      if (node.getAttribute('aria-label') === token) {
        if (marked.label === null) node.removeAttribute('aria-label');
        else node.setAttribute('aria-label', marked.label);
      }
      if (marked.by !== null && !node.hasAttribute('aria-labelledby'))
        node.setAttribute('aria-labelledby', marked.by);
    }
    const present = el.hasAttribute(name);
    const labeled = el.getAttribute('aria-label') === token;
    restore(el);
    const entry = state.targets.get(request.id);
    // A re-render can copy the temporary attributes. Clean those copies,
    // but never dispatch to them, even if they have the same accessible name.
    if (!el.isConnected) {
      const scope = entry?.scope.deref();
      if (scope) for (const copy of scope.querySelectorAll(`[${name}]`)) restore(copy);
      return stale;
    }
    if (!present || !labeled || entry?.node.deref() !== el) return stale;
    return check(entry, el) || true;
  }
  if (request.op === 'target') {
    const entry = state?.targets.get(request.id);
    const el = entry?.node.deref();
    const error = check(entry, el);
    if (error) return error;
    const token = hex();
    const marked = state.marked = {token, el};
    el.setAttribute('data-tabkite-' + token, '');
    if (!entry.scope || request.elementOnly) return token;
    // Dormer CSS locators are document-local. Its accessibility snapshot
    // binds aria-ref locators to exact nested nodes. Restore names and check
    // the same node again on release *before* dispatching that locator.
    marked.nested = true;
    marked.label = el.getAttribute('aria-label');
    marked.by = el.getAttribute('aria-labelledby');
    if (marked.by !== null) el.removeAttribute('aria-labelledby');
    el.setAttribute('aria-label', token);
    return {nested:token};
  }
  function nestedRoot(el) {
    return el.shadowRoot || (el.localName === 'iframe' && el.contentDocument);
  }
  function query(scope) {
    const match = scope.querySelector(request.selector);
    if (match) return match;
    for (const el of scope.querySelectorAll('*')) {
      const nested = nestedRoot(el);
      if (nested) {
        const found = query(nested);
        if (found) return found;
      }
    }
  }
  const root = request.selector ? query(document) : document.body;
  if (!root || (request.selector && !available(root))) return {error:'No matching content'};
  if (request.op === 'text') return (root.innerText ?? root.textContent).split('\n').map(safe).join('\n').trim();

  const page = state ?? (window[key] = {id:hex(), ids:new WeakMap()});
  const targets = new Map();
  let next = request.next;
  const rows = [];
  const controls = 'a[href],button,input,textarea,select,summary,[contenteditable=true],[onclick],[tabindex]:not([tabindex="-1"]),[role=link],[role=button],[role=switch],[role=checkbox],[role=radio],[role=tab],[role=menuitem],[role=combobox],[role=textbox],[role=slider]';
  function children(el) {
    if (el.localName === 'details' && !el.open) {
      const summary = el.querySelector(':scope > summary');
      return summary ? [summary] : [];
    }
    if (el.shadowRoot) return el.shadowRoot.childNodes;
    if (el.localName === 'slot') {
      const nodes = el.assignedNodes();
      if (nodes.length) return nodes;
    }
    return el.childNodes;
  }
  function caption(el) {
    if (!el || el.localName === 'input') return '';
    if (!el.shadowRoot && (el.getRootNode().nodeType !== Node.DOCUMENT_FRAGMENT_NODE ||
        (el.localName !== 'slot' && !el.querySelector('slot')))) return el.innerText;
    let text = '';
    for (const node of children(el)) {
      if (node.nodeType === Node.TEXT_NODE) text += node.data;
      else if (node.nodeType === Node.ELEMENT_NODE && !node.matches('style,script,[hidden]'))
        text += caption(node);
    }
    return text;
  }
  // Controls normally consume their descendants as a label. A focusable
  // wrapper around a component must not swallow its nested browsing tree.
  function wrapsTree(el) {
    if (el.shadowRoot) return true;
    if (!el.childElementCount || el.localName === 'select') return false;
    const walker = el.ownerDocument.createTreeWalker(el, NodeFilter.SHOW_ELEMENT);
    for (let node = walker.nextNode(); node; node = walker.nextNode())
      if (nestedRoot(node)) return true;
    return false;
  }
  function describe(el, wraps) {
    // A role occupies one token in both flat and packed references. Never let
    // an ARIA override turn an editable value into a button caption.
    const inputRole = el.localName === 'input' ? types[el.type] || 'textbox' : null;
    const explicit = el.getAttribute('role')?.match(/^\s*([a-z][a-z0-9-]*)(?:\s|$)/i);
    const role = explicit?.[1].toLowerCase() || inputRole || roles[el.localName] || 'control';
    const ids = el.getAttribute('aria-labelledby');
    const label = ids && ids.split(/\s+/).map(id=>caption(el.getRootNode().getElementById(id))).join(' ').trim();
    const name = clean(label || el.getAttribute('aria-label') || caption(el.labels?.[0]) ||
      ((!wraps || role !== 'control') && el.localName !== 'select' && !el.isContentEditable && caption(el)) ||
      (inputRole === 'button' && role === 'button' && el.value) || el.placeholder || el.title ||
      el.querySelector('img[alt]')?.alt || el.name || el.id);
    return role + (name ? ' ' + name : '');
  }
  function flags(el, ariaDisabled) {
    let value = ariaDisabled || el.matches(':disabled') ? ' [disabled]' : '';
    if (el.checked || el.getAttribute('aria-checked') === 'true') value += ' [checked]';
    if (el.getAttribute('aria-selected') === 'true') value += ' [selected]';
    if (el.hasAttribute('aria-expanded')) value += el.getAttribute('aria-expanded') === 'true' ? ' [expanded]' : ' [collapsed]';
    if (el.localName === 'select') value += ' ' + Array.from(el.options, opt =>
      (opt.selected ? '*' : '') + clean(opt.value) + (opt.value !== opt.label ? ':'+clean(opt.label) : '')).join('|');
    else if (el.localName === 'textarea' || el.localName === 'input' && !types[el.type]) {
      if (el.value) value += el.type === 'password' ? ' [filled]' : ' = '+clean(el.value);
    }
    return value;
  }
  // Pack only rows already emitted by the normal visibility, depth and target walk.
  // Each record stays on one line so the existing line delta can patch it in place.
  const cells = request.interactive ? null : new WeakMap();
  function field(value) {
    return !value || /[,"\\{}\[\]]/.test(value) ? JSON.stringify(value) : value;
  }
  function pack(kind, start, headers, records) {
    const header = `${kind}[${records.length}]{${headers.map(field).join(',')}}:`;
    // Compare serialized lengths without joining or copying the original snapshot.
    let saving = -header.length - 1;
    for (let i = start; i < rows.length; i++) saving += rows[i].length + 1;
    for (let i = 0; i < records.length; i++) {
      records[i] = '  ' + records[i].map(field).join(',');
      saving -= records[i].length + 1;
    }
    if (saving <= 0) return;
    rows.length = start;
    rows.push(header);
    for (const record of records) rows.push(record);
  }
  const action = /^@e\d+ (button|link)(?: |$)/;
  function table(el) {
    const grid = el.rows;
    if (!grid || grid.length < 3) return;
    const width = grid[0].cells.length;
    if (width < 2) return;
    const start = cells.get(grid[0].cells[0]);
    if (start === undefined) return;
    const headers = [], records = [];
    let pos = start;
    for (const tr of grid) {
      if (tr.cells.length !== width) return;
      const record = [];
      for (const cell of tr.cells) {
        if (cell.colSpan !== 1 || cell.rowSpan !== 1 || cells.get(cell) !== pos) return;
        const line = rows[pos++];
        if (tr === grid[0]) {
          if (cell.localName !== 'th' || !line.startsWith(': ') || line.startsWith(': @e')) return;
          headers.push(line.slice(2));
        } else {
          if (cell.localName !== 'td') return;
          if (line.startsWith(': @e')) return;
          if (line.startsWith(': ')) record.push(line.slice(2));
          else if (action.test(line)) record.push(line);
          else return;
        }
      }
      if (record.length) records.push(record);
    }
    if (pos === rows.length && new Set(headers).size === width)
      pack('rows',start,headers,records);
  }
  function cards(starts) {
    const width = starts[1] - starts[0];
    if (width < 2) return;
    const headers = [], records = [];
    let hasAction = false;
    for (let i = 0; i < starts.length; i++) {
      const start = starts[i];
      if ((starts[i+1] ?? rows.length) - start !== width) return;
      const record = [];
      for (let j = 0; j < width; j++) {
        const line = rows[start+j];
        let key, value;
        if (line.startsWith(': ')) {
          value = line.slice(2);
          const pair = /^([\p{L}][\p{L} \d_-]{0,30}): (.+)$/u.exec(value);
          if (pair) [,key,value] = pair;
          else key = `text${j+1}`;
          if (value.startsWith('@e')) return;
        } else if (action.test(line)) {
          key = `action${j+1}`;
          value = line;
          hasAction = true;
        } else return;
        if (!i) headers.push(key);
        else if (headers[j] !== key) return;
        record.push(value);
      }
      records.push(record);
    }
    if (hasAction && new Set(headers).size === width)
      pack('cards',starts[0],headers,records);
  }
  function visit(el,depth,ariaDisabled) {
    if (el.matches('script,style,template,noscript,input[type=hidden i],[aria-hidden="true" i],[inert]')) return;
    const css = getComputedStyle(el);
    if (css.display === 'none' || css.visibility !== 'visible') return;
    ariaDisabled ||= el.getAttribute('aria-disabled') === 'true';
    if (el.localName === 'iframe') {
      const doc = el.contentDocument;
      if (doc?.body && el.clientWidth && el.clientHeight && (request.depth == null || depth < request.depth))
        visit(modalIn(doc) || doc.body, depth+1, ariaDisabled);
      return;
    }
    if (el.matches(controls) && el.getClientRects().length) {
      let id = page.ids.get(el);
      if (id === undefined) { id = ++next; page.ids.set(el,id); }
      const wraps = wrapsTree(el);
      const label = describe(el, wraps), scope = el.getRootNode();
      targets.set(id,{node:new WeakRef(el),scope:scope === document ? null : new WeakRef(scope),label});
      rows.push(`@e${id} ${label}${flags(el,ariaDisabled)}`);
      if (!wraps) return;
    }
    const start = rows.length;
    const container = el.shadowRoot || el;
    const first = cells && container.childElementCount >= 3 ? container.firstElementChild : null;
    let starts = first?.matches('article,li,[role=listitem],div[class]') ? [] : null;
    const modal = el.shadowRoot && modalIn(el.shadowRoot);
    for (const node of modal ? [modal] : children(el)) {
      if (node.nodeType === Node.ELEMENT_NODE) {
        if (request.depth != null && depth >= request.depth) continue;
        const before = rows.length;
        visit(node,depth+1,ariaDisabled);
        if (starts && rows.length !== before) {
          if (node.localName !== first.localName) starts = null;
          else starts.push(before);
        }
      } else if (!request.interactive && node.nodeType === Node.TEXT_NODE) {
        const text = clean(node.data);
        if (text) {
          starts = null;
          rows.push(': '+text);
        }
      }
    }
    if (cells) {
      if (starts && starts.length >= 3) cards(starts);
      if (el.localName === 'table') table(el);
      if ((el.localName === 'td' || el.localName === 'th') && rows.length === start+1)
        cells.set(el,start);
    }
  }
  function modalIn(scope) {
    const modal = scope.querySelector('dialog:modal,[aria-modal=true]:not([hidden])');
    return modal?.getClientRects().length ? modal : null;
  }
  const modal = modalIn(document);
  let modalToken = null;
  if (modal) {
    page.modals ??= new WeakMap();
    modalToken = page.modals.get(modal);
    if (!modalToken) { modalToken = hex(); page.modals.set(modal,modalToken); }
  }
  const start = (!request.selector && modal) || root;
  visit(start,0,disabled(start));
  page.targets = targets;
  return {document:JSON.stringify([page.id,location.href,modalToken]), next, text:rows.join('\n')};
}
