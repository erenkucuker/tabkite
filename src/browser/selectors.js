({ selector, op = 'count', arg }) => {
  // A query is one synchronous observation. No handles, markers, timers or
  // actions survive the call. Never report a partial result as a match/miss.
  const unsupported = reason => { throw new Unsupported(reason); };
  class Unsupported extends Error {}
  const normalize = text => text.replace(/[\u200b\u00ad]/g, '').trim().replace(/\s+/g, ' ');
  const attr = (el, key) => el.getAttribute(key) || '';
  const flag = (el, key) => attr(el, 'aria-' + key).toLowerCase() === 'true';
  const style = el => getComputedStyle(el);
  const has = (words, word) => (' ' + words + ' ').includes(' ' + word + ' ');

  function matcher(pattern, exact, kind = 'text') {
    if (pattern && typeof pattern.source === 'string') {
      const re = new RegExp(pattern.source, pattern.flags || '');
      return value => {
        re.lastIndex = 0;
        return re.test(kind === 'name' ? normalize(value) : value);
      };
    }
    if (typeof pattern !== 'string') throw new Error('Expected a string or {source, flags}');
    const prepare = value => {
      if (kind !== 'attribute') value = normalize(value);
      return exact ? value : kind === 'name' ? value.toUpperCase() : value.toLowerCase();
    };
    const expected = prepare(pattern);
    return exact ? value => prepare(value) === expected : value => prepare(value).includes(expected);
  }

  const textCache = new Map();
  const skipText = el => el.nodeName === 'SCRIPT' || el.nodeName === 'STYLE' || el.nodeName === 'NOSCRIPT' || document.head?.contains(el);
  function text(el) {
    const cached = textCache.get(el);
    if (cached !== undefined) return cached;
    let result = '';
    if (!skipText(el)) {
      if (el instanceof HTMLInputElement && has('button submit reset', el.type)) result = el.value;
      else for (let child = el.firstChild; child; child = child.nextSibling) {
        if (child.nodeType === 3) result += child.data;
        if (child.nodeType === 1) result += text(child);
      }
      if (el.shadowRoot) result += text(el.shadowRoot);
    }
    textCache.set(el, result);
    return result;
  }

  function references(el) {
    const reflected = el.ariaLabelledByElements;
    if (reflected) return reflected;
    if (!el.hasAttribute('aria-labelledby')) return [];
    const refs = new Set();
    for (const id of attr(el, 'aria-labelledby').split(/[ \t\n\f\r]+/)) {
      const ref = id && document.getElementById(id);
      if (ref) refs.add(ref);
    }
    return [...refs];
  }
  let customLabels;
  function labelled(el, match) {
    const refs = references(el);
    if (refs.length) return refs.some(ref => match(text(ref)));
    const label = attr(el, 'aria-label');
    if (label.trim()) return match(label);
    if (el.localName.includes('-')) {
      if (!customLabels) {
        customLabels = new Map();
        for (const label of document.querySelectorAll('label')) {
          const control = label.control;
          if (!control?.localName.includes('-')) continue;
          let labels = customLabels.get(control);
          if (!labels) customLabels.set(control, labels = []);
          labels.push(label);
        }
      }
      return customLabels.get(el)?.some(label => match(text(label))) ?? false;
    }
    return el.matches('input,textarea,button,select,meter,output,progress') && !!el.labels && Array.prototype.some.call(el.labels, item => match(text(item)));
  }

  let range;
  function visibleText(node) {
    range ??= document.createRange();
    range.selectNode(node);
    const rect = range.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }
  function displayed(el, css = style(el)) {
    if (css.visibility !== 'visible') return false;
    if (Element.prototype.checkVisibility.call(el)) return true;
    const select = el.localName === 'option' && el.closest('select');
    if (!select || (!select.multiple && select.size <= 1) || css.display === 'none') return false;
    for (let parent = el.parentElement; parent !== select; parent = parent.parentElement) {
      if (style(parent).display === 'none') return false;
    }
    return displayed(select);
  }
  function visible(el) {
    const css = style(el);
    if (css.display === 'contents') {
      for (const node of el.childNodes) {
        if (node.nodeType === 1 && visible(node) || node.nodeType === 3 && visibleText(node)) return true;
      }
      return false;
    }
    if (!displayed(el, css)) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }
  function ariaHidden(el) {
    if (el.matches('script,style,noscript,template')) return true;
    const css = style(el);
    if (css.display === 'contents' && el.localName !== 'slot') {
      for (const node of el.childNodes) {
        if (node.nodeType === 1 && !ariaHidden(node) || node.nodeType === 3 && visibleText(node)) return false;
      }
      return true;
    }
    if (el.matches('select option,slot')) {
      for (let parent = el; parent; parent = parent.parentElement) if (style(parent).display === 'none') return true;
    } else if (!displayed(el, css)) return true;
    return !!el.closest('[aria-hidden="true" i]');
  }

  const roles = 'alert alertdialog application article banner blockquote button caption cell checkbox code columnheader combobox complementary contentinfo definition deletion dialog directory document emphasis feed figure form generic grid gridcell group heading img insertion link list listbox listitem log main mark marquee math meter menu menubar menuitem menuitemcheckbox menuitemradio navigation none note option paragraph presentation progressbar radio radiogroup region row rowgroup rowheader scrollbar search searchbox separator slider spinbutton status strong subscript superscript switch tab table tablist tabpanel term textbox time timer toolbar tooltip tree treegrid treeitem';
  const implicit = {
    article: 'article', aside: 'complementary', blockquote: 'blockquote', button: 'button', caption: 'caption', code: 'code',
    datalist: 'listbox', dd: 'definition', del: 'deletion', details: 'group', dfn: 'term', dialog: 'dialog', dt: 'term',
    em: 'emphasis', fieldset: 'group', figure: 'figure', h1: 'heading', h2: 'heading', h3: 'heading', h4: 'heading',
    h5: 'heading', h6: 'heading', hr: 'separator', html: 'document', ins: 'insertion', li: 'listitem', main: 'main',
    mark: 'mark', math: 'math', menu: 'list', meter: 'meter', nav: 'navigation', ol: 'list', optgroup: 'group',
    option: 'option', output: 'status', p: 'paragraph', progress: 'progressbar', search: 'search', strong: 'strong',
    sub: 'subscript', sup: 'superscript', svg: 'img', table: 'table', tbody: 'rowgroup', textarea: 'textbox',
    tfoot: 'rowgroup', thead: 'rowgroup', time: 'time', tr: 'row', ul: 'list',
  };
  function explicit(el) {
    if (!el?.hasAttribute('role')) return '';
    for (const item of attr(el, 'role').toLowerCase().split(' ')) if (has(roles, item.trim())) return item.trim();
    return '';
  }
  function role(el, wanted) {
    const assigned = explicit(el);
    if (assigned && !has('none presentation', assigned)) return assigned;
    const tag = el.localName;
    let result = Object.hasOwn(implicit, tag) ? implicit[tag] : '';
    switch (tag) {
      case 'a': case 'area': result = el.hasAttribute('href') ? 'link' : ''; break;
      case 'input':
        if (el.type === 'hidden') result = '';
        else if (has('button image file reset submit', el.type)) result = 'button';
        else if (has('email search tel text url', el.type) && el.list) result = 'combobox';
        else result = ({ checkbox: 'checkbox', radio: 'radio', number: 'spinbutton', range: 'slider', search: 'searchbox' })[el.type] || 'textbox';
        break;
      case 'select': result = el.multiple || el.size > 1 ? 'listbox' : 'combobox'; break;
      case 'img':
        result = 'img';
        if (el.getAttribute('alt') === '' && !attr(el, 'title') && !el.hasAttribute('tabindex')) {
          if (el.getAttributeNames().some(key => key.startsWith('aria-'))) {
            if (!wanted || has('img presentation', wanted)) unsupported('decorative image with ARIA attributes');
          } else result = 'presentation';
        }
        break;
      case 'header': case 'footer':
        if (!el.closest('article:not([role]),aside:not([role]),main:not([role]),nav:not([role]),section:not([role]),[role=article],[role=complementary],[role=main],[role=navigation],[role=region]')) result = tag === 'header' ? 'banner' : 'contentinfo';
        break;
      case 'form': case 'section':
        if (el.matches('[aria-label],[aria-labelledby]')) result = tag === 'form' ? 'form' : 'region';
        break;
      case 'td': result = has('grid treegrid', explicit(el.closest('table'))) ? 'gridcell' : 'cell'; break;
      case 'th': {
        const scope = attr(el, 'scope');
        if (has('row rowgroup', scope)) result = 'rowheader';
        else if (has('col colgroup', scope)) result = 'columnheader';
        else if (!el.previousElementSibling && !el.nextElementSibling && el.parentElement?.localName === 'tr' && el.closest('table')?.rows.length <= 1) result = '';
        else result = [el.previousElementSibling, el.nextElementSibling].some(cell => cell?.localName === 'td' && (cell.textContent.trim() || cell.children.length)) ? 'rowheader' : 'columnheader';
        break;
      }
    }
    if ((!wanted || wanted === result || has('none presentation', wanted)) &&
        (assigned || (has('dd dt li tbody td tfoot th thead tr', tag) && el.closest('[role~="presentation" i],[role~="none" i]')))) unsupported('presentation role conflict');
    return result;
  }

  // Accessible names are not textContent: hidden descendants, labels, alt,
  // block boundaries and native form values all have different semantics.
  // Defer graphs requiring the complete accessibility algorithm to the host.
  const fromContent = 'button cell checkbox columnheader gridcell heading link menuitem menuitemcheckbox menuitemradio option radio row rowheader switch tab tooltip treeitem';
  function nameContent(el, includeHidden, control) {
    if (el.hasAttribute('aria-owns')) unsupported('ARIA ownership');
    for (const pseudo of [undefined, '::before', '::after']) {
      const content = getComputedStyle(el, pseudo).content;
      if (content && !['normal', 'none', '""'].includes(content)) unsupported('CSS generated name');
    }
    let value = '';
    for (const child of el.childNodes) {
      if (child.nodeType === 3) {
        if (includeHidden || el.localName !== 'details' || el.open) value += child.data;
        continue;
      }
      if (child.nodeType !== 1) continue;
      const space = style(child).display !== 'inline' || child.localName === 'br';
      let token = '';
      if (child !== control && (includeHidden || !ariaHidden(child))) {
        if (child.matches('script,style,template,noscript')) unsupported('hidden accessible text');
        if (child.matches('[aria-labelledby],[aria-owns],input,textarea,select,button,details,fieldset,table,figure,meter,output,progress,[contenteditable]')) unsupported('embedded accessible control');
        if (child.matches('[role]') && !has('none presentation generic', explicit(child))) unsupported('nested ARIA role');
        token = attr(child, 'aria-label');
        if (!token.trim()) {
          if (child.localName === 'img') token = attr(child, 'alt');
          else if (child.localName === 'svg') token = child.querySelector(':scope > title')?.textContent || '';
          else token = nameContent(child, includeHidden, control);
          if (!token) token = attr(child, 'title');
        }
      }
      value += space ? ' ' + token + ' ' : token;
    }
    return value;
  }
  function accessibleName(el, r, includeHidden) {
    if (has('caption code definition deletion emphasis generic insertion mark paragraph presentation strong subscript superscript term time', r)) return '';
    const refs = references(el);
    if (refs.length) {
      const tokens = refs.map(ref => {
        if (ref === el || ref.contains(el) || ref.matches('input,select,textarea,img,svg,[aria-labelledby]')) unsupported('complex accessible name reference');
        return attr(ref, 'aria-label').trim() || nameContent(ref, includeHidden || ariaHidden(ref));
      });
      if (!tokens.join(' ').trim()) unsupported('empty accessible name reference');
      return tokens.join(' ');
    }
    const label = attr(el, 'aria-label');
    if (label.trim()) return label;
    const title = attr(el, 'title');
    if (el.localName === 'input' && has('button reset submit', el.type)) return el.value.trim() || ({ submit: 'Submit', reset: 'Reset' })[el.type] || title;
    if (el.matches('input,textarea,button,select,meter,output,progress') && el.labels?.length) {
      return Array.from(el.labels, label => {
        if (label.hasAttribute('aria-labelledby')) unsupported('nested accessible label');
        return attr(label, 'aria-label').trim() || nameContent(label, includeHidden || ariaHidden(label), el);
      }).join(' ');
    }
    if (el.localName === 'input') {
      if (el.type === 'file') return 'Choose File';
      if (el.type === 'image') return attr(el, 'alt').trim() || title.trim() || 'Submit';
      return title || (has('text password number search tel email url', el.type) ? attr(el, 'placeholder') : '');
    }
    if (el.localName === 'textarea') return title || attr(el, 'placeholder');
    if (el.matches('select,output,progress,meter')) return title;
    if (el.matches('img,area')) return attr(el, 'alt').trim() || title;
    if (el.matches('option,optgroup') && attr(el, 'label').trim()) return attr(el, 'label');
    if (el.localName === 'svg') return el.querySelector(':scope > title')?.textContent || title;
    if (el.matches('table,fieldset,figure') || el.localName.includes('-')) unsupported('native text alternative');
    if (has(fromContent, r)) return nameContent(el, includeHidden).trim() || title;
    return title;
  }

  const checkedRoles = 'checkbox menuitemcheckbox option radio switch menuitemradio treeitem';
  const disabledRoles = 'application button gridcell group link menuitem scrollbar separator tab checkbox columnheader combobox grid listbox menu menubar menuitemcheckbox menuitemradio option radio radiogroup row rowheader searchbox slider spinbutton switch tablist textbox toolbar tree treegrid treeitem';
  function disabled(el) {
    if (el.matches('button,input,select,textarea,option,optgroup')) {
      if (el.hasAttribute('disabled') || el.matches('optgroup[disabled] option')) return true;
      const fieldset = el.closest('fieldset[disabled]');
      if (fieldset && !fieldset.querySelector(':scope > legend')?.contains(el)) return true;
    }
    const ancestor = el.closest('[aria-disabled="true" i],[aria-disabled="false" i]');
    return !!ancestor && flag(ancestor, 'disabled') && has(disabledRoles, role(el));
  }
  function checked(el, mixed) {
    if (el.localName === 'input') {
      if (mixed && el.indeterminate) return 'mixed';
      if (has('checkbox radio', el.type)) return el.checked;
    }
    if (!has(checkedRoles, role(el))) throw new Error('Not a checkbox or radio button');
    return mixed && attr(el, 'aria-checked').toLowerCase() === 'mixed' ? 'mixed' : flag(el, 'checked');
  }
  function roleFilter(step) {
    if (typeof step.role !== 'string' || !step.role || /\s/.test(step.role)) unsupported('invalid role');
    const r = step.role.toLowerCase();
    if ('includeHidden' in step && typeof step.includeHidden !== 'boolean') unsupported('includeHidden value');
    const restrictions = {
      level: 'heading listitem row treeitem', checked: checkedRoles, pressed: 'button', disabled: roles,
      selected: 'gridcell option row tab rowheader columnheader treeitem',
      expanded: 'application button checkbox combobox gridcell link listbox menuitem row rowheader tab treeitem columnheader menuitemcheckbox menuitemradio switch',
    };
    for (const key of Object.keys(step)) {
      if (['role', 'name', 'exact', 'includeHidden'].includes(key)) continue;
      if (!Object.hasOwn(restrictions, key) || !has(restrictions[key], r)) unsupported('role option ' + key);
      if (key === 'level' ? !Number.isInteger(step.level) || step.level < 1 : typeof step[key] !== 'boolean') unsupported('role option value');
    }
    const match = step.name === undefined ? null : matcher(step.name, step.exact, 'name');
    return el => {
      if (role(el, r) !== r || (!step.includeHidden && ariaHidden(el))) return false;
      if (step.disabled !== undefined && disabled(el) !== step.disabled) return false;
      if (step.level !== undefined && (/^h[1-6]$/.test(el.localName) ? Number(el.localName[1]) : Number(attr(el, 'aria-level'))) !== step.level) return false;
      if (step.checked !== undefined && checked(el, true) !== step.checked) return false;
      if (step.pressed !== undefined && (attr(el, 'aria-pressed').toLowerCase() === 'mixed' || flag(el, 'pressed') !== step.pressed)) return false;
      if (step.selected !== undefined && (el.localName === 'option' ? el.selected : flag(el, 'selected')) !== step.selected) return false;
      if (step.expanded !== undefined && (el.localName === 'details' ? el.open : el.hasAttribute('aria-expanded') ? flag(el, 'expanded') : undefined) !== step.expanded) return false;
      return !match || match(accessibleName(el, r, step.includeHidden));
    };
  }

  function select(root, steps, scopes) {
    if (typeof steps === 'string') steps = [{ css: steps }];
    if (!Array.isArray(steps) || !steps.length) throw new Error('Expected CSS or a nonempty selector chain');
    let nodes = scopes || [root];
    for (const step of steps) {
      if (!step || typeof step !== 'object') throw new Error('Expected a selector step');
      if (!('role' in step)) {
        const keys = Object.keys(step).filter(key => key !== 'exact');
        if (keys.length !== 1) throw new Error('Expected one selector per step');
        if ('exact' in step && !has('label text hasText hasNotText testId placeholder title altText', keys[0])) unsupported('exact selector option');
      }
      if ('exact' in step && typeof step.exact !== 'boolean') throw new Error('Expected boolean exact');
      if ('nth' in step) {
        if (!Number.isInteger(step.nth)) throw new Error('Expected an integer nth');
        const i = step.nth === -1 ? nodes.length - 1 : step.nth;
        nodes = nodes.slice(i, i + 1);
      } else if ('visible' in step) nodes = nodes.filter(node => visible(node) === step.visible);
      else if ('hasText' in step || 'hasNotText' in step) {
        const positive = 'hasText' in step;
        const match = matcher(positive ? step.hasText : step.hasNotText, step.exact);
        nodes = nodes.filter(node => match(text(node)) === positive);
      } else if ('has' in step || 'hasNot' in step) {
        const positive = 'has' in step;
        nodes = nodes.filter(node => !!select(node, positive ? step.has : step.hasNot).length === positive);
      } else if ('and' in step || 'or' in step) {
        const other = new Set(select(root, step.and ?? step.or));
        if ('and' in step) nodes = nodes.filter(node => other.has(node));
        else {
          for (const node of nodes) other.add(node);
          nodes = [...other].sort((a, b) => a === b ? 0 : a.compareDocumentPosition(b) & 4 ? -1 : 1);
        }
      } else {
        let css = '*', accept;
        if ('css' in step) css = step.css;
        else if ('role' in step) accept = roleFilter(step);
        else if ('label' in step) {
          const match = matcher(step.label, step.exact);
          accept = el => labelled(el, match);
        } else if ('text' in step) {
          const match = matcher(step.text, step.exact);
          // A substring absent from the aggregate text cannot occur in
          // descendants. Exact matches and regexes must search every child.
          const substring = !step.exact && typeof step.text === 'string';
          // The child test below also serves as that child's own match.
          // Do not normalize the same subtree again when visiting it.
          const matches = new Map();
          const matchesText = node => {
            let hit = matches.get(node);
            if (hit === undefined) matches.set(node, hit = match(text(node)));
            return hit;
          };
          let missed;
          accept = el => {
            if (missed?.contains(el) || skipText(el)) return false;
            if (!matchesText(el)) {
              if (substring) missed = el;
              return false;
            }
            for (let child = el.firstElementChild; child; child = child.nextElementSibling)
              if (matchesText(child)) return false;
            return !el.shadowRoot || !matchesText(el.shadowRoot);
          };
        } else if (!('chain' in step)) {
          const attrs = { testId: 'data-testid', placeholder: 'placeholder', title: 'title', altText: 'alt' };
          const key = Object.keys(attrs).find(key => key in step);
          if (!key) unsupported('selector step');
          const match = matcher(step[key], step.exact ?? key === 'testId', 'attribute');
          css = `[${attrs[key]}]`;
          accept = el => match(el.getAttribute(attrs[key]));
        }
        const result = new Set();
        for (const scope of nodes) {
          if ('text' in step && scope.nodeType === 1 && accept(scope)) result.add(scope);
          const candidates = 'chain' in step ? select(scope, step.chain) : scope.querySelectorAll(css);
          for (const node of candidates) if (!accept || accept(node)) result.add(node);
        }
        nodes = [...result];
      }
    }
    return nodes;
  }

  function target(el, follow = true) {
    if (!el.matches('input,textarea,select') && !el.isContentEditable) el = el.closest('button,[role=button],[role=checkbox],[role=radio]') || el;
    if (follow && !el.matches('a,input,textarea,button,select,option,optgroup,[role=link],[role=button],[role=checkbox],[role=radio]') && !el.isContentEditable) return el.closest('label')?.control || el;
    return el;
  }
  function state(el, key) {
    if (key === 'visible') return visible(el);
    if (key === 'hidden') return !visible(el);
    el = target(el);
    switch (key) {
      case 'disabled': return disabled(el);
      case 'enabled': return !disabled(el);
      case 'non-inert': return !el.closest('[inert]');
      case 'checked': return checked(el, false);
      case 'unchecked': return !checked(el, false);
      case 'indeterminate': return checked(el, true) === 'mixed';
      case 'editable':
        if (el.matches('input,textarea,select')) return !disabled(el) && !el.hasAttribute('readonly');
        if (has('checkbox combobox grid gridcell listbox radiogroup slider spinbutton textbox columnheader rowheader searchbox switch treegrid', role(el))) return !disabled(el) && !flag(el, 'readonly');
        if (el.isContentEditable) return !disabled(el);
        throw new Error('Expected an editable control');
      default: unsupported('state ' + key);
    }
  }
  function inputValue(el) {
    const input = target(el);
    if (!input.matches('input,textarea,select')) throw new Error('Not an input, textarea or select');
    return input.value;
  }
  function cssPath(node) {
    let path = '';
    for (let el = node; el; el = el.parentElement) {
      const id = el.id && '#' + CSS.escape(el.id);
      if (id && document.querySelectorAll(id).length === 1) return id + path;
      let index = 1;
      for (let prev = el.previousElementSibling; prev; prev = prev.previousElementSibling) ++index;
      path = CSS.escape(el.localName) + `:nth-child(${index})` + path;
      if (el.parentElement) path = ' > ' + path;
    }
    return path;
  }
  function action(el, { command, option }) {
    const pointer = has('click dblclick hover check uncheck', command);
    const node = has('fill select upload check uncheck', command) ? target(el) : el;
    if (!pointer && !has('fill select upload scrollintoview', command)) unsupported('action ' + command);
    if (has('check uncheck', command) && state(node, 'checked') === (command === 'check')) return { done: true };
    if (command === 'select') {
      if (node.localName !== 'select') throw new Error('Expected select');
      const item = Array.prototype.find.call(node.options, item => item.value === option);
      if (!item || disabled(item)) return { retry: 'enabled option' };
    }
    if (command === 'scrollintoview' && !node.getClientRects().length) return { retry: 'layout box' };
    if (pointer || command === 'fill' || command === 'select') {
      if (!visible(node)) return { retry: 'visible' };
      if (command !== 'hover') {
        if (!state(node, 'enabled')) return { retry: 'enabled' };
        if (command === 'fill' && !state(node, 'editable')) return { retry: 'editable' };
        if (!state(node, 'non-inert')) return { retry: 'non-inert' };
      }
    }
    const css = cssPath(node);
    if (!node.isConnected || document.querySelector(css) !== node) return { retry: 'element moved' };
    if (pointer) {
      const rect = node.getBoundingClientRect();
      const left = Math.max(0, rect.left), right = Math.min(innerWidth, rect.right);
      const top = Math.max(0, rect.top), bottom = Math.min(innerHeight, rect.bottom);
      if (left >= right || top >= bottom) return { scroll: css };
      const hit = document.elementFromPoint((left + right) / 2, (top + bottom) / 2);
      if (!hit || !node.contains(hit)) return { scroll: css, retry: 'pointer intercepted' };
    }
    if (!pointer && command !== 'scrollintoview') return { css };
    const stableTarget = target(node, false);
    const rect = [];
    for (const element of stableTarget === node ? [node] : [node, stableTarget]) {
      const { x, y, width, height } = element.getBoundingClientRect();
      rect.push(x, y, width, height);
    }
    return { css, rect };
  }

  function expectedText(expected) {
    if (expected.regexSource) {
      const flags = new Set(expected.regexFlags || '');
      if (expected.ignoreCase === true) flags.add('i');
      if (expected.ignoreCase === false) flags.delete('i');
      return matcher({ source: expected.regexSource, flags: [...flags].join('') });
    }
    const prepare = value => {
      if (expected.normalizeWhiteSpace) value = normalize(value);
      return expected.ignoreCase ? value.toLocaleLowerCase() : value;
    };
    const value = prepare(expected.string);
    return actual => expected.matchSubstring ? prepare(actual).includes(value) : prepare(actual) === value;
  }
  function expect(nodes, many) {
    const { expression: expr, expressionArg: key, isNot = false, expectedValue, expectedText: expected } = arg;
    const el = nodes[0];
    const result = (matches, value) => arg.omitMatchedValue && matches !== isNot ? { matches } : { matches, received: { value } };
    if (!el && !many) {
      const success = isNot ? ['to.be.visible', 'to.be.attached', 'to.be.in.viewport'].includes(expr) : ['to.be.hidden', 'to.be.detached'].includes(expr);
      return { matches: success ? !isNot : isNot, missing: !success };
    }
    const readText = node => arg.useInnerText ? node.innerText : text(node);
    if (expr === 'to.have.count') return result(nodes.length === arg.expectedNumber, nodes.length);
    if (expr === 'to.have.text.array' || expr === 'to.contain.text.array' || expr === 'to.have.values') {
      let values;
      if (expr === 'to.have.values') {
        const select = target(el);
        if (select.localName !== 'select' || !select.multiple) throw new Error('Not a select element with a multiple attribute');
        values = Array.from(select.selectedOptions, option => option.value);
      } else values = nodes.map(readText);
      if (expr !== 'to.contain.text.array')
        return result(values.length === expected.length && values.every((value, i) => expectedText(expected[i])(value)), values);
      let next = 0;
      for (const item of expected) {
        const match = expectedText(item);
        while (next < values.length && !match(values[next])) next++;
        if (next === values.length) return result(false, values);
        next++;
      }
      return result(true, values);
    }
    if (expr === 'to.contain.class' || expr === 'to.have.class.array' || expr === 'to.contain.class.array') {
      const partial = expr !== 'to.have.class.array';
      const matches = nodes.length === expected.length && nodes.every((node, i) => {
        if (!partial) return expectedText(expected[i])(node.classList.toString());
        if (expected[i].regexSource) throw new Error('Partial matching does not support regular expressions. Please provide a string value.');
        return expected[i].string.split(/\s+/).every(token => !token || node.classList.contains(token));
      });
      if (arg.omitMatchedValue && matches !== isNot) return { matches };
      return result(matches, many ? nodes.map(node => node.classList.toString()) : el.classList.toString());
    }
    if (expr.startsWith('to.be.')) {
      let key = expr.slice(6);
      if (key === 'checked') {
        if (expectedValue?.indeterminate && expectedValue.checked !== undefined) throw new Error('Cannot assert indeterminate and checked together');
        if (expectedValue?.indeterminate) key = 'indeterminate';
        else if (expectedValue?.checked === false) key = 'unchecked';
      }
      if (key === 'attached' || key === 'detached') return result(key === 'attached', 'attached');
      if (key === 'empty') {
        const empty = el.matches('input,textarea') ? !el.value : !el.textContent.trim();
        return result(empty, empty ? 'empty' : 'notEmpty');
      }
      if (key === 'focused') {
        const focused = el.getRootNode().activeElement === el && el.ownerDocument.hasFocus();
        return result(focused, focused ? 'focused' : 'inactive');
      }
      const matches = key === 'readonly' ? !state(el, 'editable') : state(el, key);
      const opposite = { hidden: 'visible', visible: 'hidden', checked: 'unchecked', unchecked: 'checked', enabled: 'disabled', disabled: 'enabled', editable: 'readonly', readonly: 'editable' };
      return result(matches, matches ? key : opposite[key] || false);
    }
    let value;
    switch (expr) {
      case 'to.have.attribute': return result(el.hasAttribute(key), el.hasAttribute(key) ? 'attribute present' : 'attribute not present');
      case 'to.have.attribute.value': value = el.getAttribute(key); break;
      case 'to.have.id': value = el.id; break;
      case 'to.have.title': value = document.title; break;
      case 'to.have.class': value = el.classList.toString(); break;
      case 'to.have.css': value = getComputedStyle(el, arg.pseudo ? '::' + arg.pseudo : undefined).getPropertyValue(key); break;
      case 'to.have.text': value = readText(el); break;
      case 'to.have.value': value = inputValue(el); break;
      case 'to.have.role': value = role(el); break;
      default: unsupported('assertion ' + expr);
    }
    return result(value !== null && expectedText(expected[0])(value), value);
  }

  try {
    // Query independent roots in Playwright order (light DOM first). Only
    // unscoped simple selectors can be evaluated separately in each root;
    // combinators, accessibility and actions need the injected engine.
    function independentRoots() {
      const [first, ...filters] = typeof selector === 'string' ? [{ css: selector }] : selector;
      if (!(first.text !== undefined || first.testId !== undefined || first.css && !/[\s,:>+~\\]/.test(first.css))) return false;
      if (filters.some(step => !('nth' in step || 'hasText' in step || 'hasNotText' in step))) return false;
      return op === 'expect'
        ? ['to.have.text', 'to.have.text.array', 'to.contain.text.array', 'to.have.count'].includes(arg.expression)
        : ['count', 'textContent', 'innerText', 'allTextContents', 'allInnerTexts', 'getAttribute'].includes(op);
    }
    let scopes;
    function collectRoots(tree) {
      for (let i = 0; i < tree.length; i++) {
        const shadow = tree[i].shadowRoot;
        if (!shadow) continue;
        if (!scopes) {
          if (!independentRoots()) unsupported('open shadow root');
          scopes = [document];
        }
        scopes.push(shadow);
        collectRoots(shadow.querySelectorAll('*'));
      }
    }
    collectRoots(document.getElementsByTagName('*'));
    const nodes = select(document, selector, scopes);
    if (op === 'count') return { value: nodes.length };
    if (op === 'allTextContents') return { value: nodes.map(el => el.textContent || '') };
    if (op === 'allInnerTexts') return { value: nodes.map(el => el.innerText) };
    const many = op === 'expect' && (arg.expression === 'to.have.count' || arg.expression.endsWith('.array'));
    if (!many && nodes.length > 1) throw new Error(`strict mode violation: ${JSON.stringify(selector)} resolved to ${nodes.length} elements`);
    if (op === 'expect') return expect(nodes, many);
    const el = nodes[0];
    if (op === 'visible') return { value: !!el && visible(el) };
    if (!el) return { retry: 'element not found' };
    switch (op) {
      case 'action': return action(el, arg);
      case 'state': return { value: state(el, arg) };
      case 'getAttribute': return { value: el.getAttribute(arg) };
      case 'innerText':
        if (!(el instanceof HTMLElement)) throw new Error('Node is not an HTMLElement');
        return { value: el.innerText };
      case 'innerHTML': case 'textContent': return { value: el[op] };
      case 'selectedValues': return { value: Array.from(el.selectedOptions, item => item.value) };
      case 'inputValue': return { value: inputValue(el) };
      case 'box': {
        if (!visible(el)) return { value: null };
        const { x, y, width, height } = el.getBoundingClientRect();
        return { value: { x, y, width, height } };
      }
      default: unsupported('operation ' + op);
    }
  } catch (error) {
    if (error instanceof Unsupported) return { unsupported: error.message };
    throw error;
  }
}
