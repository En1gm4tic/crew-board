import {api, el, row, span, button, small, input, select, field, form, dialog, hint, primary, empty,
  link, date, errorText, icon} from './ui.js';
import {command} from './compose.js';
import {finder} from './areas.js';

const states = {proposed:'Needs approval',ready:'Waiting',running:'Running',stalled:'Claim ran out',blocked:'Blocked',
  done:'Done',failed:'Failed',declined:'Declined',cancelled:'Cancelled'};
const labels = {approve:'Approve',decline:'Decline',claim:'Start',renew:'Extend',done:'Done',fail:'Failed',block:'Blocked',
  release:'Put back',cancel:'Cancel job'};
const noted = {decline:true,fail:true,block:true,done:false};
const until = s => {
  const minutes = Math.max(0,Math.round((s*1000 - Date.now())/60000));
  return minutes < 60 ? minutes + ' min left' : Math.round(minutes/60) + ' h left';
};
const chip = (text, tone = '') => span(text,'chip ' + tone);

// Refuse a second click while the first is on its way, and show the reason if it fails.
function act(label, fn, cls = 'secondary', glyph = null, compact = false) {
  const b = button(label,async () => {
    b.disabled = true;
    try { await fn(); }
    catch (e) { dialog('Couldn’t do that',hint(errorText(e))); }
    finally { b.disabled = false; }
  },glyph,cls,compact);
  return b;
}
function withNote(title, detail, required, send) {
  const text = input(required ? 'Reason' : 'Note','textarea',{required,maxLength:4000,rows:3});
  const d = dialog(title,form(title,async () => {
    await send(text.value.trim());
    d.close();
  },detail && hint(detail),field(required ? 'Reason' : 'Note (optional)',text)));
  text.focus();
}
async function jobAction(board, job, action, note = '') {
  await api(`jobs/${job.id}/action`,{action,version:job.version,note});
  await board.reload();
}
export function jobButtons(board, job) {
  return job.can.filter(a => labels[a] && !(a === 'claim' && job.waiting_for.length)).map(a => {
    const run = note => jobAction(board,job,a,note);
    if (a === 'cancel') return act(labels[a],async () => withNote('Cancel job','The job leaves the queue. Its thread stays.',false,run));
    if (a in noted) return act(labels[a],async () => withNote(labels[a] === 'Done' ? 'Finish job' : labels[a] + ': ' + job.title,'',noted[a],run),a === 'done' ? 'primary' : 'secondary');
    return act(labels[a],() => run(),a === 'approve' ? 'primary' : 'secondary');
  });
}
export function askButtons(board, ask) {
  if (!ask.can_decide) return [];
  const send = decision => note => api(`asks/${ask.id}/decide`,{decision,note}).then(() => board.reload());
  return [act('Approve',() => send('approve')(''),'primary'),
    act('Decline',async () => withNote('Decline request','Your answer goes to ' + board.label(ask.requester) + '.',false,send('decline')))];
}
export function jobFacts(board, job) {
  const place = board.data.resources?.find(r => r.id === job.resource);
  const facts = [chip(states[job.state],job.state)];
  if (job.resource) facts.push(span(place?.name || job.resource));
  if (job.worker) facts.push(span(board.label(job.worker) + (job.state === 'running' ? ' · ' + until(job.until) : '')));
  else if (job.assignee) facts.push(span('For ' + board.label(job.assignee)));
  if (job.waiting_for.length) facts.push(span('After ' + job.waiting_for.map(i => '#' + i).join(', ')));
  return el('div','facts',...facts);
}
export function askFacts(board, ask) {
  const text = ask.state === 'open' ? 'Waiting for ' + board.label(ask.decider) : ask.state === 'withdrawn' ? 'Withdrawn' :
    (ask.state === 'approved' ? 'Approved by ' : 'Declined by ') + board.label(ask.decider);
  return el('div','facts',chip(ask.state === 'open' ? 'Needs a decision' : ask.state,ask.state),span(text));
}

export class Work {
  constructor(board) {
    this.board = board;
    this.body = el('div','scroll work-body');
    this.bar = el('header','bar',small('Navigation',() => board.pane('nav'),'menu','mobile'),el('h2','grow','Work'),
      button('New job',() => this.newJob(),'add','secondary'));
    this.root = el('main','work',this.bar,this.body);
  }
  async refresh() {
    const {signal} = this.board.stop;
    try {
      const [work,prs] = await Promise.all([api('work',null,signal),api('prs',null,signal)]);
      if (!signal.aborted) this.board.updatePane(this.body,this.render(work,prs.items));
    } catch (e) {
      if (!signal.aborted) this.body.replaceChildren(empty('Couldn’t load work',errorText(e),button('Try again',() => this.refresh())));
    }
  }
  open(thread) { this.board.open(thread); }
  title(item) { return button(item.title,() => this.open(item.thread),null,'title'); }
  section(title, ...rows) { return el('section','group',el('h2','eyebrow',title),...rows); }
  render(work, prs) {
    const {board} = this;
    const me = board.data.me.id;
    const approvals = work.jobs.filter(j => j.can.includes('approve'));
    const mine = work.asks.filter(a => a.can_decide);
    const others = work.asks.filter(a => !a.can_decide);
    const sections = [];
    const decisions = [
      ...mine.map(a => el('article','card',this.title(a),el('p','request',a.body),hint(board.label(a.requester) + ' asked · ' + date(a.created_at)),row(...askButtons(board,a)))),
      ...approvals.map(j => el('article','card',this.title(j),el('p','request',j.body),jobFacts(board,j),hint(board.label(j.creator) + ' asked · ' + date(j.created_at)),
        row(...jobButtons(board,j).slice(0,2))))];
    if (decisions.length) sections.push(this.section('Needs your decision',...decisions));
    if (others.length) sections.push(this.section('Waiting for others',...others.map(a => el('article','line',this.title(a),askFacts(board,a)))));

    const queue = [];
    for (const r of work.resources) {
      const controls = [];
      const own = r.holds.find(h => !h.job && (h.actor === me || h.actor === board.agent.id));
      const allowed = !r.owner || r.owner === me || board.data.me.admin;
      if (own) controls.push(act('Release',async () => { await api(`locks/${own.id}/release`,{}); await board.reload(); }));
      else if (allowed && r.free) controls.push(act('Reserve',async () => this.reserve(r)));
      const used = r.holds.map(h => `${board.label(h.actor)}${h.note ? ': ' + h.note : ''} · ${until(h.until)}`);
      queue.push(el('div','resource',el('div','grow',el('h3','',r.name),
        hint([r.free ? `${r.free} of ${r.slots} free` : 'In use',r.owner && 'Owned by ' + board.label(r.owner)].filter(Boolean).join(' · ')),
        ...used.map(t => span(t,'use'))),...controls));
      queue.push(...work.jobs.filter(j => j.resource === r.id).map(j => this.job(j)));
    }
    const loose = work.jobs.filter(j => !work.resources.some(r => r.id === j.resource));
    if (loose.length) queue.push(el('div','resource',el('h3','','Anywhere')),...loose.map(j => this.job(j)));
    if (!work.jobs.length) queue.push(hint('No jobs waiting. Add one to ask a person, an AI or a shared machine to do something in turn.'));
    sections.push(this.section('Jobs',...queue));

    const active = work.working.map(w => {
      const warnings = w.overlaps.map(o => el('p','warn',icon('issue'),`${o.pr ? 'PR #' + o.pr : board.label(o.actor) + ' on ' + o.branch} may change the same files` +
        (o.paths.length ? ': ' + o.paths.slice(0,3).join(', ') : '')));
      const end = (w.actor === me || w.actor === board.agent.id || board.data.me.admin) &&
        act('End',async () => { await api(`working/${w.id}/stop`,{}); await board.reload(); });
      return el('article','line',el('div','row',el('div','grow',el('strong','',board.label(w.actor)),
        span(` ${this.repo(w.repo)} / ${w.branch}`,'mono'),w.note && hint(w.note),
        w.paths.length ? span(w.paths.slice(0,6).join('  ') + (w.paths.length > 6 ? '  +' + (w.paths.length-6) : ''),'mono paths') : hint('No files listed'),
        span(until(w.until),'hint')),end),...warnings);
    });
    sections.push(this.section('Being worked on',...(active.length ? active : [hint('Nobody has said what they’re changing. Agents do this with the working tool before they edit.')])));

    const pulls = prs.map(p => this.pull(p));
    sections.push(this.section('Open pull requests',...(pulls.length ? pulls : [hint('No open pull requests yet. They appear after a GitHub sync.')])));
    if (work.recent.length) sections.push(this.section('Recently finished',...work.recent.map(j => el('article','line',this.title(j),jobFacts(board,j)))));
    return sections;
  }
  repo(id) { return this.board.data.repos.find(r => r.id === id)?.name || id; }
  job(j) {
    const move = way => act(way === 'up' ? 'Move up' : 'Move down',() => jobAction(this.board,j,way),'',way,true);
    return el('article','line',el('div','row',span('#' + j.id,'mono'),el('div','grow',this.title(j),jobFacts(this.board,j)),
      j.can.includes('up') && move('up'),j.can.includes('down') && move('down'),j.can.includes('claim') && !j.waiting_for.length && jobButtons(this.board,{...j,can:['claim']})[0]));
  }
  pull(p) {
    const checks = {pass:['Checks pass','good'],fail:['Checks fail','bad'],pending:['Checks running',''],none:null,unknown:null}[p.checks];
    const review = {approved:['Approved','good'],changes:['Changes requested','bad'],pending:['Needs review',''],none:null}[p.review];
    const chips = [p.draft && chip('Draft'),checks && chip(...checks),review && chip(...review),p.conflict === 'conflict' && chip('Merge conflict','bad'),
      ...p.results.map(r => {
        const c = chip(`${r.name}: ${r.outdated ? 'outdated' : {pass:'pass',fail:'fail',skip:'skipped'}[r.status]}`,r.outdated ? '' : {pass:'good',fail:'bad',skip:''}[r.status]);
        c.title = `${this.board.label(r.actor)} · ${date(r.created_at)} · ${r.sha.slice(0,8)}${r.detail ? ' · ' + r.detail : ''}`;
        return c;
      })].filter(Boolean);
    const name = `${this.repo(p.repo)} #${p.pr}`;
    const label = p.title && p.title !== 'PR #' + p.pr ? name + ' · ' + p.title : name;
    const same = p.overlaps.map(o => `#${o.pr} (${o.files})`).join(', ');
    const external = link(icon('outside'),p.url,'outside');
    Object.assign(external,{target:'_blank',title:`Open ${name} on GitHub`});
    external.setAttribute('aria-label',external.title);
    return el('article','line',el('div','row',el('div','grow',button(label,() => this.board.context(p.area),null,'title'),
      p.branch && span(p.branch,'mono'),chips.length ? el('div','facts',...chips) : null,
      same && el('p','warn',icon('issue'),'Changes the same files as ' + same)),external));
  }
  reserve(r) {
    const minutes = input('Minutes','number',{min:5,max:1440,value:60,required:true});
    const note = input('What for','text',{maxLength:200});
    const d = dialog('Reserve ' + r.name,form('Reserve',async () => {
      await api('locks',{resource:r.id,minutes:Number(minutes.value),note:note.value.trim()});
      d.close();
      await this.board.reload();
    },hint('Others see that it’s in use. The reservation ends by itself.'),field('Minutes',minutes),field('What for (optional)',note)));
  }
  newJob() {
    const {board} = this;
    const draft = {};
    const title = input('Title','text',{required:true,maxLength:160});
    const body = input('What to do','textarea',{required:true,maxLength:4000,rows:5,placeholder:'What to do, and how to tell it worked.'});
    const place = select('Where',{'':'Anywhere',...Object.fromEntries((board.data.resources || []).map(r => [r.id,r.name]))});
    const who = select('Who',{'':'Anyone',...Object.fromEntries(board.data.people.map(p => [p.id,p.name]))});
    let area = board.query.area || 1;
    const context = button(board.name(area),() => finder(board,id => { area = id; context.lastChild.textContent = board.name(id); }),'repo','context');
    const d = dialog('New job',form('Add job',async () => {
      const payload = {title:title.value.trim(),body:body.value,resource:place.value,area_id:area};
      if (who.value) payload.assignee = who.value;
      await api('jobs',command(draft,payload));
      d.close();
      await board.reload();
    },field('Title',title),field('What to do',body),field('Where',place),field('Who',who),el('div','field','Context',context),
      hint('Jobs run in order. If someone owns the machine, they approve the job first.')));
    title.focus();
  }
}

// A person chooses each comment. The importer posts it later with its own GitHub access.
export function toGitHub(board, thread, message) {
  const targets = thread.area_ids.map(id => board.area(id)).filter(a => a && (a.kind === 'pr' || a.kind === 'issue'));
  const target = select('Where',Object.fromEntries(targets.map(a => [a.id,board.name(a.id)])));
  const d = dialog('Send to GitHub',form('Send to GitHub',async () => {
    await api('outbox',{message_id:message.id,area_id:Number(target.value)});
    d.close();
    await board.reload();
  },hint('Everyone who can see that repository will see this comment. It goes out with the next GitHub sync that posts comments.'),
    field('Where',target),el('blockquote','request',message.body)));
}
export function githubFacts(board, thread) {
  return (thread.github || []).map(c => {
    if (c.url) {
      const a = link('Posted on ' + board.name(c.area),c.url);
      a.target = '_blank';
      return el('p','hint',a);
    }
    return el('p','hint','Waiting to post on ' + board.name(c.area) + ' ',act('Cancel',async () => { await api(`outbox/${c.id}/cancel`,{}); await board.reload(); },''));
  });
}
