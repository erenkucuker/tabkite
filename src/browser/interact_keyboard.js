({mode, text, modifiers = ''}) => {
  let el = document.activeElement;
  while (el?.shadowRoot?.activeElement || el?.contentDocument?.activeElement)
    el = el.shadowRoot?.activeElement || el.contentDocument.activeElement;
  if (!el) throw new Error('No focused element');
  const doc = el.ownerDocument;
  const editable = el.isContentEditable || (el.matches('input,textarea') && !el.readOnly && !el.disabled);
  if (mode !== 'press' && !editable) throw new Error('Expected focused editable target');
  const insert = value => {
    if (!doc.execCommand('insertText', false, value)) throw new Error('Cannot insert text at focus');
  };
  if (mode === 'inserttext') {
    insert(text);
    return true;
  }
  const shiftKey = modifiers.includes('Shift'), ctrlKey = modifiers.includes('Control');
  const metaKey = modifiers.includes('Command'), altKey = modifiers.includes('Option');
  function keypress(key) {
    const printable = [...key].length === 1;
    if (!printable && !/^(Backspace|Delete|Home|End|PageUp|PageDown|F(?:[1-9]|1[0-2]))$/.test(key))
      throw new Error('Unknown key');
    const code = /^[a-z]$/i.test(key) ? 'Key' + key.toUpperCase() : /^\d$/.test(key) ? 'Digit' + key :
      key === ' ' ? 'Space' : key === '\n' ? 'Enter' : key === '\t' ? 'Tab' : printable ? '' : key;
    if (shiftKey && /^[a-z]$/.test(key)) key = key.toUpperCase();
    if (key === '\n' || key === '\t') key = code;
    const event = type => el.dispatchEvent(new KeyboardEvent(type, {
      key, code, shiftKey, ctrlKey, metaKey, altKey, bubbles:true, cancelable:true, composed:true
    }));
    // Dormer has no responder mapping for printable keys. Honor handlers that
    // suppress typing; use WebKit's editor for the selection and input event.
    try {
      if (!event('keydown')) return;
      if (metaKey || ctrlKey) {
        if (key.toLowerCase() === 'a') doc.execCommand('selectAll');
      } else if (printable) {
        if (event('keypress') && editable && el.getRootNode().activeElement === el)
          insert(key === 'Enter' ? '\n' : key === 'Tab' ? '\t' : key);
      } else if (key === 'Backspace' || key === 'Delete') {
        if (editable) doc.execCommand(key === 'Backspace' ? 'delete' : 'forwardDelete');
      } else if (key === 'Home' || key === 'End') {
        if (editable && el.selectionStart != null) {
          const end = key === 'End' ? el.value.length : 0;
          if (!shiftKey) el.setSelectionRange(end, end);
          else if (end) el.setSelectionRange(el.selectionStart, end, 'forward');
          else el.setSelectionRange(0, el.selectionEnd, 'backward');
        } else if (el.isContentEditable) {
          doc.getSelection().modify(shiftKey ? 'extend' : 'move', key === 'Home' ? 'backward' : 'forward', 'lineboundary');
        } else doc.defaultView.scrollTo({top:key === 'Home' ? 0 : doc.scrollingElement.scrollHeight, behavior:'instant'});
      } else if (key === 'PageUp' || key === 'PageDown') {
        doc.defaultView.scrollBy({top:doc.defaultView.innerHeight * (key === 'PageUp' ? -1 : 1), behavior:'instant'});
      }
    } finally {
      event('keyup');
    }
  }
  if (mode === 'press') keypress(text);
  else for (const character of text.replace(/\r\n?/g, '\n')) keypress(character);
  return true;
}
