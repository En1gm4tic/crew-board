import {api, el, span, button, input, select, field, form, dialog, hint, primary, avatar, aiTag, icon} from './ui.js';
import {finder} from './areas.js';
import {suggest} from './mentions.js';

export const kinds = {question:'Question',note:'Note',decision:'Decision'};
// Jobs and handoffs open their own threads, so they can be filtered but not picked here.
export const allKinds = {...kinds,job:'Job',handoff:'Handoff'};

// Reuse a nonce only while retrying the same command and payload.
export function command(draft, body) {
  const fingerprint = JSON.stringify(body);
  if (draft.last !== fingerprint) {
    draft.last = fingerprint;
    draft.nonce = crypto.randomUUID();
  }
  return {...body,nonce:draft.nonce};
}
export function notify(board, draft) {
  const label = span('Notify');
  const control = button(label,pick,'at','notify');
  function render() {
    control.setAttribute('aria-label','Notify');
    control.title = draft.to.map(h => '@' + h).join(', ') || 'Choose who to notify';
    label.textContent = draft.to.length ? draft.to.map(h => board.who(h).name).join(', ') : 'Notify';
    control.classList.toggle('picked',draft.to.length > 0);
  }
  function pick() {
    const choices = board.data.people.map(p => {
      const check = input(p.name,'checkbox',{value:p.id,checked:draft.to.includes(p.id)});
      return el('label','choice',avatar(p),el('span','grow',p.name,' ',aiTag(p,board),span('@' + p.id + (p.active ? '' : ' · Not connected'),'hint')),check);
    });
    const d = dialog('Notify',hint('Everyone on the team can read this. Choosing someone here, or writing @handle, sends a notification, not a command.'),
      el('div','people',...choices),el('div','foot',primary('Done',() => {
        draft.to = Array.from(d.querySelectorAll('input:checked'),i => i.value);
        render();
        d.close();
      })));
  }
  render();
  return control;
}
export function compose(board) {
  const draft = board.draft ??= {to:board.query.view === 'ai' ? [board.agent.id] : [],areas:[board.query.area || 1]};
  const title = input('Title','text',{required:true,maxLength:board.data.limits.title,value:draft.title || '',placeholder:'What’s this about?'});
  const body = input('Message','textarea',{required:true,maxLength:board.data.limits.body,value:draft.body || '',rows:6,placeholder:'Write to the team. Type @ to notify someone.'});
  const kind = select('Thread type',kinds,draft.kind);
  const areas = el('div','wrap');
  function render() {
    const tags = draft.areas.map(id => {
      const b = button(board.name(id),() => {
        draft.areas = draft.areas.filter(i => i !== id);
        render();
      },'close','context removable');
      b.title = 'Remove ' + board.name(id);
      return b;
    });
    if (draft.areas.length < 8) tags.push(button('Add context',() => finder(board,id => {
      if (!draft.areas.includes(id)) draft.areas.push(id);
      render();
    }),'add','secondary'));
    areas.replaceChildren(...tags);
  }
  render();
  const post = form('Post thread',async () => {
    if (!title.value.trim() || !body.value.trim()) throw new Error('Enter a title and message.');
    if (!draft.areas.length) throw new Error('Add at least one context.');
    const payload = command(draft,{title:title.value.trim(),kind:kind.value,body:body.value,area_ids:draft.areas,to:draft.to});
    const t = await api('threads',payload);
    if (!d.open) return;
    board.draft = null;
    d.close();
    board.refreshList();
    board.open(t.id,true,t);
  },el('div','pair',field('Thread type',kind),field('Title',title)),suggest(board,body,field('Message',body)),el('div','field','Contexts',areas));
  post.lastChild.prepend(notify(board,draft),hint('Visible to the whole team'));
  post.oninput = () => Object.assign(draft,{title:title.value,body:body.value,kind:kind.value});
  const d = dialog('New thread',post);
  d.classList.add('write');
  d.addEventListener('close',() => {
    if (board.draft === draft && !title.value && !body.value) board.draft = null;
  });
  title.focus();
}

export function replyBox(conversation, draft, id) {
  const {board} = conversation;
  const body = input('Reply','textarea',{required:true,rows:2,placeholder:'Reply to the team…',value:draft.body || '',maxLength:board.data.limits.body});
  const notifyButton = notify(board,draft);
  const toolbar = el('div','reply-tools',notifyButton,span('Visible to the whole team','hint grow'));
  const f = form('Send reply',async () => {
    if (!body.value.trim()) throw new Error('Write a reply first.');
    const payload = command(draft,{body:body.value,to:draft.to});
    draft.sending = body.readOnly = notifyButton.disabled = true;
    try {
      const result = await api(`threads/${id}/replies`,payload);
      conversation.drafts.delete(id);
      if (conversation.value?.id === id) {
        conversation.show(result);
        conversation.replaceBox(id);
        conversation.scroll.scrollTop = conversation.scroll.scrollHeight;
        conversation.root.querySelector('textarea').focus({preventScroll:true});
      }
      board.refreshList();
    } finally {
      draft.sending = body.readOnly = notifyButton.disabled = false;
      if (!f.isConnected && conversation.value?.id === id && conversation.drafts.get(id) === draft) conversation.replaceBox(id);
    }
  },suggest(board,body),toolbar);
  const send = f.querySelector('[type=submit]');
  send.title = 'Send reply (Ctrl or ⌘ + Enter)';
  send.setAttribute('aria-label','Send reply');
  send.classList.add('send');
  send.replaceChildren(span('Send reply'),icon('send'));
  f.lastChild.remove();
  toolbar.append(send);
  f.className = 'reply';
  body.readOnly = notifyButton.disabled = send.disabled = !!draft.sending;
  body.oninput = () => { draft.body = body.value; };
  body.onkeydown = e => {
    if (e.key === 'Enter' && !e.isComposing && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      f.requestSubmit();
    }
  };
  return f;
}
