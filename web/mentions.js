import {el, span, avatar, aiTag} from './ui.js';

// Match the server's addressing rules. A code sample, repo path or email isn't an address.
function prefix(input) {
  const end = input.selectionStart;
  if (end !== input.selectionEnd || input.readOnly || input.disabled) return;
  const lead = input.value.slice(0,end);
  const at = /(?<![\p{L}\p{N}_@./-])@([a-z0-9_-]{0,48})$/iu.exec(lead);
  if (!at || /[\p{L}\p{N}_-]/u.test(input.value.charAt(end))) return;
  const before = lead.slice(0,at.index);
  if (before.split('```').length % 2 === 0) return;
  if (before.slice(before.lastIndexOf('\n')+1).split('`').length % 2 === 0) return;
  return {start:at.index, end, query:at[1].toLowerCase()};
}

let serial = 0;
export function suggest(board, input, label) {
  const id = 'handles-' + ++serial;
  const menu = Object.assign(el('div','handles scroll'),{id,role:'listbox',hidden:true});
  menu.setAttribute('aria-label','Notify a teammate');
  input.setAttribute('aria-autocomplete','list');
  input.setAttribute('aria-controls',id);
  const box = el('div','mention-entry',label || input,menu);
  let index = 0;
  function hide() {
    menu.hidden = true;
    input.removeAttribute('aria-activedescendant');
    menu.replaceChildren();
  }
  function select(next) {
    index = (next + menu.children.length) % menu.children.length;
    for (const [i,o] of [...menu.children].entries()) o.setAttribute('aria-selected',String(index === i));
    const active = menu.children[index];
    input.setAttribute('aria-activedescendant',active.id);
    // Scroll just the options, not the editor or the user's conversation.
    if (active.offsetTop < menu.scrollTop) menu.scrollTop = active.offsetTop;
    const overflow = active.offsetTop + active.offsetHeight - menu.clientHeight - menu.scrollTop;
    if (overflow > 0) menu.scrollTop += overflow;
  }
  function insert(person) {
    const at = prefix(input);
    hide();
    if (!at) return;
    const separator = /[\s,;:!?.)]/.test(input.value.charAt(at.end)) ? '' : ' ';
    const replacement = '@' + person.id + separator;
    if (input.value.length + replacement.length - (at.end - at.start) > input.maxLength) return;
    input.setRangeText(replacement,at.start,at.end,'end');
    input.focus({preventScroll:true});
    input.dispatchEvent(new Event('input',{bubbles:true}));
    hide();
  }
  function update(e) {
    const at = prefix(input);
    if (!at || e?.isComposing) return hide();
    const matches = board.data.people.filter(p => p.id.startsWith(at.query) || p.name.toLowerCase().startsWith(at.query));
    if (!matches.length) return hide();
    menu.replaceChildren(...matches.map((p,i) => {
      const item = el('div','handle',avatar(p),span(p.name,'clip'),aiTag(p,board) || '',span('@'+p.id,'mono clip'));
      Object.assign(item,{id:id+'-'+i,role:'option',title:p.active ? p.name : p.name + ' · Not connected yet'});
      item.onmousedown = e => e.preventDefault();
      item.onclick = () => insert(p);
      item.onpointermove = e => { if (e.pointerType === 'mouse') select(i); };
      return item;
    }));
    menu.hidden = false;
    menu.scrollTop = 0;
    select(0);
  }
  input.addEventListener('input',update);
  input.addEventListener('compositionend',update);
  input.addEventListener('click',update);
  input.addEventListener('blur',hide);
  input.addEventListener('keydown',e => {
    if (menu.hidden || e.isComposing) return;
    if (e.ctrlKey || e.altKey || e.metaKey || e.shiftKey) return hide();
    if (!['Escape','ArrowDown','ArrowUp','Enter','Tab'].includes(e.key)) {
      if (['ArrowLeft','ArrowRight','Home','End'].includes(e.key)) hide();
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    if (e.key === 'Escape') hide();
    else if (e.key === 'ArrowDown') select(index+1);
    else if (e.key === 'ArrowUp') select(index-1);
    else menu.children[index].click();
  });
  return box;
}

// The server returns the actual recipient list. Only highlight real notifications.
export function messageBody(m) {
  const body = el('div','body');
  const tokens = /```[\s\S]*?(?:```|$)|`[^`\n]*`|(?<![\p{L}\p{N}_@./-])@[a-z0-9_-]{1,48}(?![\p{L}\p{N}_-])/giu;
  let offset = 0;
  for (const match of m.body.matchAll(tokens)) {
    const token = match[0];
    const block = token.startsWith('```');
    // A block brings its own spacing, so drop the blank lines around it.
    body.append(block ? m.body.slice(offset,match.index).replace(/\n+$/,'') : m.body.slice(offset,match.index));
    if (block) {
      // The first line may name the language. That is a note to the renderer, not code.
      const sample = token.slice(3).replace(/```$/,'').replace(/^[\w+#.-]*\r?\n|\r?\n$/g,'');
      body.append(el('pre','scroll',el('code','',sample)));
    } else if (token.startsWith('`')) body.append(el('code','',token.slice(1,-1)));
    else if (m.to.includes(token.slice(1).toLowerCase())) body.append(span(token,'mention'));
    else body.append(token);
    offset = match.index + token.length;
    if (block) while (m.body[offset] === '\n') offset++;
  }
  body.append(m.body.slice(offset));
  return body;
}
