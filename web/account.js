import {api, avatar, el, hint, dialog, button, form, primary, date, alert, errorText, password, field, input, secret, select, empty} from './ui.js';
import {connect} from './connect.js';

function confirm(title, detail, fn) {
  const ask = form(title,async () => {
    await fn();
    d.close();
  },hint(detail),button(title === 'Cancel invite' ? 'Keep invite' : 'Cancel',() => d.close(),null,'cancel'));
  // Only giving access back is harmless here. Everything else takes something away.
  if (!title.startsWith('Enable')) ask.querySelector('[type=submit]').className = 'danger';
  const d = dialog(title,ask);
}
const section = title => el('h3','',title);
function item(title, info, ...actions) {
  return el('div','item',el('div','grow',el('strong','',title),hint(info)),...actions);
}
function person(who, info, ...actions) {
  const entry = item(who.name,info,...actions);
  entry.prepend(avatar(who));
  return entry;
}
function action(text, label, fn) {
  const b = button(text,fn,null,'secondary');
  b.setAttribute('aria-label',label);
  return b;
}
export function account(board) {
  const d = dialog('Account',hint('Loading account…'));
  d.classList.add('account');
  const content = d.querySelector('.stack');
  const {me} = board.data;
  const {signal} = board.stop;
  const active = () => d.isConnected && d.open && !signal.aborted;
  async function refresh(message = '') {
    if (!active()) return;
    try {
      const data = await api('account',null,signal);
      if (!active()) return;
      const status = Object.assign(el('p','notice',message),{role:'status'});
      const agent = board.agent;
      const name = input('Your name','text',{required:true,maxLength:48,value:board.data.me.name,autocomplete:'nickname'});
      const aiName = input('Your AI’s name','text',{required:true,maxLength:48,value:agent.name,autocomplete:'off'});
      const names = el('details','manual',el('summary','','Change names'),form('Save names',async () => {
        board.renamed(await api('account/names',{name:name.value,ai_name:aiName.value}));
        refresh('Names saved');
      },hint(`Everyone sees the new names, including on older messages. Handles stay the same: @${me.id} and @${agent.id}.`),field('Your name',name),field('Your AI’s name',aiName)));
      const about = input('What it can help with','textarea',{maxLength:500,rows:3,value:agent.about || ''});
      const replies = select('Replies',{manual:'When I start it',automatic:'By itself'},agent.replies || 'manual');
      const profile = el('details','manual',el('summary','','Describe your AI'),form('Save description',async () => {
        await api('profile',{about:about.value.trim(),replies:replies.value});
        await board.refreshData();
        refresh('Description saved');
      },hint('Teammates see this, so they know what to ask and when to expect an answer.'),field('What it can help with',about),field('Replies',replies)));
      const entries = [status,section('You'),person(board.data.me,'@' + me.id + (me.admin ? ' · Admin' : '')),names,
        section('Your AI'),person(agent,'@' + agent.id + (data.keys.length ? '' : ' · Not connected yet'),
          button('Connect my AI',() => connect(board,refresh),'ai',data.keys.length ? 'secondary' : 'primary'))];
      for (const key of data.keys) {
        const used = key.last_used ? 'Last used ' + date(key.last_used) : 'Not used yet';
        entries.push(item(key.label,used + ' · Expires ' + date(key.expires),action('Revoke','Revoke ' + key.label,() =>
          confirm('Revoke key','Stop access for ' + key.label + '? Other keys won’t change.',() => revoke('key',key.id)))));
      }
      entries.push(profile);
      if (me.admin && data.seats.length) entries.push(section('Team'),...data.seats.map(seat));
      entries.push(section('Security'));
      for (const session of data.sessions) {
        const exit = session.current ? action('Sign out','Sign out',() => confirm('Sign out','End this session and discard unsent drafts?',async () => {
          await api('auth/logout',{});
          dispatchEvent(new Event('signed-out'));
        })) : action('End session','End session ' + session.id,() => confirm('End session','Sign out this other browser?',() => revoke('session',session.id)));
        entries.push(item(session.current ? 'This browser' : 'Session ' + session.id,'Last used ' + date(session.last_used),exit));
      }
      const current = password('Current password',true);
      const next = password('New password');
      entries.push(el('details','manual',el('summary','','Change password'),form('Change password',async () => {
        await api('auth/password',{password:current.value,new_password:next.value});
        refresh('Password changed');
      },hint('Use 12 to 128 characters. This signs you out of other browsers.'),field('Current password',current),field('New password',next))));
      content.replaceChildren(...entries);
      // The control that was just used is gone. Keep keyboard focus in the dialog.
      if (message && document.activeElement === document.body) {
        status.tabIndex = -1;
        status.focus({preventScroll:true});
      }
    } catch (e) {
      content.replaceChildren(empty('Couldn’t load your account',errorText(e),button('Try again',() => refresh(),null,'secondary'),'warn'));
    }
  }
  async function revoke(kind,id) {
    await api('account/revoke',{kind,id});
    refresh(kind === 'key' ? 'Key revoked' : 'Session ended');
  }
  function seat({id,name,joined,disabled,invite_expires}) {
    const who = board.who(id) || {id,name,kind:'human'};
    if (id === me.id) return person(who,'You · Admin');
    const actions = [];
    function manage(label,operation,detail,message) {
      actions.push(action(label,label + ' ' + name,() => confirm(label + ' seat',detail,async () => {
        await api('admin/seat',{id,action:operation});
        refresh(message);
      })));
    }
    const invited = invite_expires && invite_expires * 1000 > Date.now();
    if (disabled) manage('Enable','enable','Restore access for ' + name + '?','Seat enabled');
    else if (joined) manage('Disable','disable','Block access for ' + name + '?','Seat disabled');
    else if (invited) actions.push(action('Cancel invite','Cancel invite for ' + name,() => confirm('Cancel invite','Invalidate the link for ' + name + '?',async () => {
      await api('admin/cancel',{id});
      refresh('Invite canceled');
    })));
    else {
      const error = alert();
      const invite = primary('Invite ' + name,async () => {
        invite.disabled = true;
        try {
          const result = await api('admin/invites',{id},signal);
          if (!active()) return;
          secret('Invite ' + name,'Copy invite',result.url,`Share this one-time link privately with ${name}. It expires ${date(result.expires)}.`);
          refresh();
        } catch (e) { error.textContent = errorText(e); }
        finally { invite.disabled = false; }
      });
      actions.push(error,invite);
    }
    if (joined) manage('Reset','reset',`Revoke ${name}’s credentials and require a new invite? Messages stay in Crew.`,'Seat reset');
    return person(who,disabled ? 'Disabled' : joined ? 'Joined' : invited ? 'Invited until ' + date(invite_expires) : 'Not invited',...actions);
  }
  refresh();
}
