({outline, filter}) => {
  const query = filter?.toLowerCase().trim();
  const matches = text => !query || text.toLowerCase().includes(query);
  // Keep Markdown line breaks and indentation, not terminal or bidi controls.
  const safe = text => text.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g, ' ');
  const hidden = el => {
    if (el.matches('script,style,template,noscript,input,[hidden],[aria-hidden="true" i]')) return true;
    const style = getComputedStyle(el);
    return style.display === 'none' || style.visibility !== 'visible';
  };
  const heading = el => {
    if (/^h[1-6]$/.test(el.localName)) return Number(el.localName[1]);
    if (el.getAttribute('role') === 'heading') {
      const level = Number(el.getAttribute('aria-level'));
      return Number.isInteger(level) && level >= 1 && level <= 6 ? level : 2;
    }
    return 0;
  };
  const title = el => el.innerText.replace(/\s+/g, ' ').trim();
  const body = document.body || document.documentElement;
  if (outline) {
    const lines = [];
    let any = false;
    for (const el of body.querySelectorAll('h1,h2,h3,h4,h5,h6,[role=heading]')) {
      if (!el.getClientRects().length || el.closest('[hidden],[aria-hidden="true" i]') || hidden(el)) continue;
      const name = title(el);
      if (!name) continue;
      any = true;
      if (matches(name)) lines.push('  '.repeat(heading(el) - 1) + '- ' + name);
    }
    if (!lines.length) return any ? 'No matching headings' : 'No headings found';
    return safe(`# Outline\n\nSource: ${location.href}\n\n${lines.join('\n')}`);
  }

  const sections = [];
  let blocks = [], line = '';
  function flush() {
    const text = line.trim();
    if (text) blocks.push(text);
    line = '';
  }
  function section(level, name) {
    flush();
    blocks = [];
    sections.push({level, name, blocks});
  }
  function visit(el) {
    if (hidden(el)) return;
    if (el.localName === 'details' && !el.open) {
      const summary = el.querySelector(':scope > summary');
      if (summary) visit(summary);
      return;
    }
    const level = heading(el);
    if (level) {
      const name = title(el);
      if (name) section(level, name);
      return;
    }
    if (el.localName === 'br') {
      line = line.trimEnd() + '\n';
      return;
    }
    if (el.localName === 'pre') {
      flush();
      blocks.push('```\n' + el.innerText.trimEnd() + '\n```');
      return;
    }
    const block = el.matches('address,article,aside,blockquote,div,dl,dt,dd,fieldset,figure,figcaption,footer,form,header,hr,li,main,nav,ol,p,section,table,tr,ul');
    if (block) flush();
    if (el.localName === 'li') line = '- ';
    for (const node of el.childNodes) {
      if (node.nodeType === Node.TEXT_NODE) line += node.data.replace(/\s+/g, ' ');
      else if (node.nodeType === Node.ELEMENT_NODE) visit(node);
    }
    if (el.matches('td,th')) line += '\t';
    if (block) flush();
  }
  section(0, '');
  visit(body);
  flush();
  // A matching heading owns its whole subtree; a body hit includes only
  // the section containing it. Emit each block once, in document order.
  const result = [];
  let subtree = 0;
  for (const {level, name, blocks} of sections) {
    if (level <= subtree) subtree = 0;
    if (query && !subtree && level && matches(name)) subtree = level;
    if (query && !subtree && !blocks.some(matches)) continue;
    if (level) result.push('#'.repeat(level) + ' ' + name);
    for (const block of blocks) result.push(block);
  }
  return query && !result.length ? 'No matching page sections' : safe(result.join('\n\n'));
}
