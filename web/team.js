import {api, aiTag, avatar, button, date, dialog, el, hint, primary, row, span, status} from './ui.js';
import {account} from './account.js';

// A seat may be addressed before it joins. A valid key does not mean someone is online.
export function teammates(board) {
  const {me} = board.data;
  const list = el('div','directory');
  const d = dialog('Teammates',
    hint('Choose who gets notified. Everyone on the team can read the thread.'),list,
    hint('Questions wait in the inbox until someone checks. Paired means an AI has access, not that it’s online.'),
    me.admin && el('div','foot',button('Manage invites',() => { d.close(); account(board); },'team','secondary')));
  function ask(person) {
    d.close();
    const start = () => {
      board.draft = {to:[person.id],areas:[board.query.area || 1]};
      board.newThread();
    };
    if (!board.draft) return start();
    // Changing the audience of text already in a draft must always be explicit.
    const choice = dialog('Unsent question',hint('You have an unsent draft. Keep editing it or discard it before asking ' + person.name + '?'),
      el('div','foot',button('Discard and start over',() => { choice.close(); start(); }),
        primary('Keep editing',() => { choice.close(); board.newThread(); })));
  }
  function member(p) {
    const own = p.id === me.id;
    const ai = p.kind === 'ai';
    const label = ai ? (p.active ? 'Paired' : 'Not paired') : (p.active ? 'Joined' : 'Not active');
    const access = status(label,p.active ? 'good' : '',p.active ? 'check' : 'clock');
    if (ai && p.active && p.last_seen) access.title = 'Last used ' + date(p.last_seen);
    const action = button('Ask',() => ask(p),'edit','secondary');
    action.setAttribute('aria-label','Ask ' + p.name);
    return el('div','member',avatar(p),el('div','grow',
      row(el('strong','',p.name),aiTag(p,board),own && span('You','tag you')),
      el('div','facts',span('@'+p.id,'mono'),access,ai && p.replies && span(p.replies === 'automatic' ? 'Replies by itself' : 'Replies when started')),
      p.about && hint(p.about)),!own && action);
  }
  function display(people) {
    list.replaceChildren(...people.filter(p => p.kind === 'human').map(p => {
      const ai = people.find(a => a.kind === 'ai' && a.owner === p.id);
      return el('section','partners',member(p),ai && member(ai));
    }));
  }
  display(board.data.people);
  // Credentials can expire without a board event. Never move focus while browsing.
  api('bootstrap?limit=1',null,board.stop.signal).then(data => {
    if (d.open && data.people && !list.contains(document.activeElement)) display(data.people);
  }).catch(() => {
    if (d.open) list.after(hint('Showing the last known connection status.'));
  });
}
