import {api, el, hint, dialog, button, form, primary, date, alert, errorText, password, field, input, secret, select} from './ui.js';
import {connect} from './connect.js';

function confirm(title, detail, fn) {
  const d = dialog(title,form(title,async () => {
    await fn();
    d.close();
  },hint(detail),button('Cancel',() => d.close())));
}
const section = title => el('h3','eyebrow',title);
function item(title, info, ...actions) {
  return el('div','item',el('div','grow',el('strong','device',title),hint(info)),...actions);
}
function action(text, label, fn) {
  const b = button(text,fn,null,'secondary');
  b.setAttribute('aria-label',label);
  return b;
}
export function account(board) {
  const d = dialog('Account',hint('Loading account…'));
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
      const entries = [status,section('Agent access'),item(agent.name,'@' + agent.id,primary('Connect my AI',() => connect(board,refresh),'ai'))];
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
      for (const key of data.keys) {
        const used = key.last_used ? 'Last used ' + date(key.last_used) : 'Not used yet';
        entries.push(item(key.label,used + ' · Expires ' + date(key.expires),action('Revoke','Revoke ' + key.label,() =>
          confirm('Revoke key','Stop access for ' + key.label + '? Other keys won’t change.',() => revoke('key',key.id)))));
      }
      if (me.admin && data.seats.length) entries.push(section('Team seats'),...data.seats.map(seat));
      entries.push(section('Names and description'),names,profile,section('Sessions'));
      for (const session of data.sessions) {
        const exit = session.current ? button('Sign out',() => confirm('Sign out','End this session and discard unsent drafts?',async () => {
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
    } catch (e) {
      content.replaceChildren(hint(errorText(e)),button('Try again',() => refresh()));
    }
  }
  async function revoke(kind,id) {
    await api('account/revoke',{kind,id});
    refresh(kind === 'key' ? 'Key revoked' : 'Session ended');
  }
  function seat({id,name,joined,disabled,invite_expires}) {
    if (id === me.id) return item(name,'You · Admin');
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
    return item(name,disabled ? 'Disabled' : joined ? 'Joined' : invited ? 'Invited until ' + date(invite_expires) : 'Not invited',...actions);
  }
  refresh();
}
