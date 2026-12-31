import {api, el, row, span, button, input, select, field, form, dialog, hint, empty,
  link, date, ago, status, avatar, errorText, icon} from './ui.js';
import {command} from './compose.js';
import {finder} from './areas.js';

const states = {proposed:['Waiting for approval','','decision'],ready:['Waiting','','clock'],running:['Running','live','play'],stalled:['Claim ran out','bad','clock'],
  blocked:['Blocked','bad','warn'],done:['Done','good','check'],failed:['Failed','bad','close'],declined:['Declined','','close'],cancelled:['Cancelled','','close']};
const labels = {approve:'Approve',decline:'Decline',claim:'Start',renew:'Extend',done:'Done',fail:'Failed',block:'Blocked',
  release:'Put back',cancel:'Cancel job'};
const noted = ['decline','fail','block'];
const until = s => {
  const minutes = Math.max(0,Math.round((s*1000 - Date.now())/60000));
  return minutes < 60 ? minutes + ' min left' : Math.round(minutes/60) + ' h left';
};
const free = r => !r.free ? 'In use' : r.slots === 1 ? 'Free' : `${r.free} of ${r.slots} free`;

// Name a row, so focus can return to it after the page updates.
function keyed(key, tag, cls, ...parts) {
  const node = el(tag,cls,...parts);
  node.dataset.key = key;
  return node;
}

// Refuse a second click while the first is on its way, and show the reason if it fails.
// The button stays focusable, so a keyboard keeps its place when the page updates.
function act(label, fn, cls = 'secondary', glyph = null, compact = false) {
  const b = button(label,async () => {
    if (b.hasAttribute('aria-disabled')) return;
    b.setAttribute('aria-disabled','true');
    try { await fn(); }
    catch (e) { dialog('Couldn’t do that',hint(errorText(e))); }
    finally { b.removeAttribute('aria-disabled'); }
  },glyph,cls,compact);
  return b;
}
function withNote(board, title, detail, required, send) {
  const text = input(required ? 'Reason' : 'Note','textarea',{required,maxLength:4000,rows:3});
  const d = dialog(title,form(title,async () => {
    await send(text.value.trim());
    // Close first, so focus is back on the page before the page changes.
    d.close();
    await board.reload();
  },detail && hint(detail),field(required ? 'Reason' : 'Note (optional)',text)));
  text.focus();
}
const jobAction = (job, action, note = '') => api(`jobs/${job.id}/action`,{action,version:job.version,note});
// What each note is for. The button repeats the heading, never the job's title.
const asks = {
  decline:(board,job) => ['Decline job',`“${job.title}” leaves the queue. ${board.label(job.creator)} sees your reason.`],
  fail:(board,job) => ['Mark as failed',`“${job.title}” ends here. Say what went wrong.`],
  block:(board,job) => ['Mark as blocked',`“${job.title}” stays in the queue. Say what it needs.`],
  done:(board,job) => ['Finish job',`“${job.title}” is done.`],
  cancel:(board,job) => ['Cancel job',`“${job.title}” leaves the queue. Its thread stays.`],
};
export function jobButtons(board, job) {
  return job.can.filter(a => labels[a] && !(a === 'claim' && job.waiting_for.length)).map(a => {
    if (a in asks) return act(labels[a],async () => withNote(board,...asks[a](board,job),noted.includes(a),note => jobAction(job,a,note)),a === 'done' ? 'primary' : 'secondary');
    return act(labels[a],() => jobAction(job,a).then(() => board.reload()),a === 'approve' ? 'primary' : 'secondary');
  });
}
export function askButtons(board, ask) {
  if (!ask.can_decide) return [];
  const send = decision => note => api(`asks/${ask.id}/decide`,{decision,note});
  return [act('Approve',() => send('approve')('').then(() => board.reload()),'primary'),
    act('Decline',async () => withNote(board,'Decline request','Your answer goes to ' + board.label(ask.requester) + '.',false,send('decline')))];
}
const resource = (board, job) => board.data.resources?.find(r => r.id === job.resource);
const jobPlace = (board, job) => job.resource && (resource(board,job)?.name || job.resource);
// The team owner can approve for anyone, but only the resource's own person is being asked.
export const mustApprove = (board, job) => job.can.includes('approve') && resource(board,job)?.owner === board.data.me.id;
export function jobFacts(board, job, place = true) {
  const due = mustApprove(board,job);
  const [word,...look] = states[job.state];
  const owner = job.state === 'proposed' && resource(board,job)?.owner;
  // In the queue, a job this person must approve is the same item as the request above it.
  const facts = [due && place ? el('strong','','Needs your decision') :
    status(due ? 'Waiting for your decision above' : owner ? `Waiting for ${board.label(owner)} to approve` : word,...look)];
  if (place && job.resource) facts.push(span(jobPlace(board,job)));
  if (job.worker) facts.push(span(board.label(job.worker) + (job.state === 'running' ? ' · ' + until(job.until) : '')));
  else if (job.assignee) facts.push(span('For ' + board.label(job.assignee)));
  if (job.waiting_for.length) facts.push(span('After ' + job.waiting_for.map(i => '#' + i).join(', ')));
  return el('div','facts',...facts);
}
export function askFacts(board, ask) {
  const text = ask.state === 'open' ? 'Waiting for ' + board.label(ask.decider) : ask.state === 'withdrawn' ? 'Withdrawn' :
    (ask.state === 'approved' ? 'Approved by ' : 'Declined by ') + board.label(ask.decider);
  const glyph = {open:'clock',approved:'check'}[ask.state] || 'close';
  return el('div','facts',ask.can_decide ? el('strong','','Needs your decision') : status(text,ask.state === 'approved' ? 'good' : '',glyph));
}

export class Work {
  constructor(board) {
    this.board = board;
    this.body = el('div','scroll work-body');
    this.bar = el('header','bar',board.menu(),el('h1','grow','Work'),button('New job',() => this.newJob(),'add','secondary'));
    this.root = el('main','work',this.bar,this.body);
    this.root.setAttribute('aria-label','Work');
  }
  async refresh() {
    const {signal} = this.board.stop;
    if (!this.body.children.length) this.body.replaceChildren(Object.assign(el('p','group hint later','Loading work…'),{role:'status'}));
    try {
      const [work,prs] = await Promise.all([api('work',null,signal),api('prs',null,signal)]);
      if (!signal.aborted) this.board.updatePane(this.body,this.render(work,prs.items));
    } catch (e) {
      if (!signal.aborted) this.body.replaceChildren(empty('Couldn’t load work',errorText(e),button('Try again',() => this.refresh(),null,'secondary'),'warn'));
    }
  }
  open(thread) { this.board.open(thread); }
  title(item) { return button(item.title,() => this.open(item.thread),null,'title'); }
  section(title, count, ...rows) { return el('section','group',el('h2','',title,count ? ' ' : null,count ? span(count,'total') : null),...rows); }
  // One request, who made it and the two answers. The person who asked comes first.
  card(item, from, facts, buttons) {
    const {board} = this;
    return keyed('thread-' + item.thread,'article','card',avatar(board.who(from)),
      el('div','grow',this.title(item),el('div','facts',el('span','',board.label(from) + ' asked ',ago(item.created_at)),facts),el('p','request',item.body)),
      row(...buttons));
  }
  render(work, prs) {
    const {board} = this;
    const me = board.data.me.id;
    const approvals = work.jobs.filter(j => mustApprove(board,j));
    const covering = work.jobs.filter(j => j.can.includes('approve') && !approvals.includes(j));
    const mine = work.asks.filter(a => a.can_decide);
    const others = work.asks.filter(a => !a.can_decide);
    const decisions = [
      ...mine.map(a => this.card(a,a.requester,null,askButtons(board,a))),
      ...approvals.map(j => this.card(j,j.creator,j.resource && span('Job for ' + jobPlace(board,j)),jobButtons(board,j).slice(0,2)))];
    const sections = [this.section('Needs your decision',decisions.length,...(decisions.length ? decisions : [hint('Nothing is waiting for you.')]))];
    if (others.length + covering.length) sections.push(this.section('Waiting for others',others.length + covering.length,
      ...others.map(a => el('article','line',avatar(board.who(a.requester)),el('div','grow',this.title(a),askFacts(board,a)))),
      ...covering.map(j => keyed('thread-' + j.thread,'article','line',avatar(board.who(j.creator)),el('div','grow',this.title(j),jobFacts(board,j)),row(...jobButtons(board,j).slice(0,2))))));

    const queue = [];
    for (const r of work.resources) {
      const controls = [];
      const own = r.holds.find(h => !h.job && (h.actor === me || h.actor === board.agent.id));
      const allowed = !r.owner || r.owner === me || board.data.me.admin;
      if (own) controls.push(act('Release',async () => { await api(`locks/${own.id}/release`,{}); await board.reload(); }));
      else if (allowed && r.free) controls.push(act('Reserve',async () => this.reserve(r)));
      for (const b of controls) b.title = own ? `End ${board.label(own.actor)}’s reservation of ${r.name}` : 'Reserve ' + r.name;
      const used = r.holds.filter(h => !h.job).map(h => `${board.label(h.actor)}${h.note ? ': ' + h.note : ''} · ${until(h.until)}`);
      const jobs = work.jobs.filter(j => j.resource === r.id);
      queue.push(keyed('resource-' + r.id,'div','resource',el('div','grow',el('h3','',r.name),
        hint([free(r),r.owner && 'Owned by ' + board.label(r.owner)].filter(Boolean).join(' · ')),
        ...used.map(t => hint(t))),...controls));
      queue.push(...this.queue(jobs));
    }
    const loose = work.jobs.filter(j => !work.resources.some(r => r.id === j.resource));
    if (loose.length) queue.push(work.resources.length ? el('div','resource',el('h3','','Anywhere')) : null,...this.queue(loose));
    if (!work.jobs.length) queue.push(hint('No jobs waiting. Add one to ask a person, an AI or a shared machine to do something in turn.'));
    sections.push(this.section('Jobs',work.jobs.length,...queue.filter(Boolean)));

    const active = work.working.map(w => {
      const warnings = w.overlaps.map(o => el('p','warn',icon('warn'),`${o.pr ? 'PR #' + o.pr : board.label(o.actor) + ' on ' + o.branch} may change the same files` +
        (o.paths.length ? ': ' + o.paths.slice(0,3).join(', ') : '')));
      const end = (w.actor === me || w.actor === board.agent.id || board.data.me.admin) &&
        act('End',async () => { await api(`working/${w.id}/stop`,{}); await board.reload(); });
      if (end) end.title = `End ${board.label(w.actor)}’s work on ${w.branch}`;
      return keyed('working-' + w.id,'article','line',avatar(board.who(w.actor)),el('div','grow',
        el('div','facts',el('strong','',board.label(w.actor)),span(`${this.repo(w.repo)} / ${w.branch}`,'mono'),span(until(w.until))),
        w.note && hint(w.note),
        w.paths.length ? span(w.paths.slice(0,6).join('  ') + (w.paths.length > 6 ? '  +' + (w.paths.length-6) : ''),'mono') : hint('No files listed'),
        ...warnings),end);
    });
    sections.push(this.section('Being worked on',active.length,...(active.length ? active : [hint('Nobody has said what they’re changing. Agents do this with the working tool before they edit.')])));

    const pulls = prs.map(p => this.pull(p));
    sections.push(this.section('Open pull requests',pulls.length,...(pulls.length ? pulls : [hint('No open pull requests yet. They appear after a GitHub sync.')])));
    if (work.recent.length) sections.push(this.section('Recently finished',0,...work.recent.map(j => el('article','line',span('#' + j.id,'mono'),el('div','grow',this.title(j),jobFacts(board,j)),ago(j.updated_at)))));
    return sections;
  }
  repo(id) { return this.board.data.repos.find(r => r.id === id)?.name || id; }
  // Only offer a move that changes the order. A blocked job is out of line until someone frees it.
  queue(jobs) {
    const line = jobs.filter(j => j.state !== 'blocked');
    return jobs.map(j => this.job(j,j !== line[0],j !== line.at(-1)));
  }
  job(j, up, down) {
    const move = way => {
      const b = act(way === 'up' ? 'Move up' : 'Move down',() => jobAction(j,way).then(() => this.board.reload()),'',way,true);
      b.title = `${b.title}: ${j.title}`;
      return b;
    };
    // Its place in the queue is already the heading above it.
    return keyed('job-' + j.id,'article','line job',span('#' + j.id,'mono'),el('div','grow',this.title(j),jobFacts(this.board,j,false)),
      row(up && j.can.includes('up') && move('up'),down && j.can.includes('down') && move('down'),
        j.can.includes('claim') && !j.waiting_for.length && jobButtons(this.board,{...j,can:['claim']})[0]));
  }
  pull(p) {
    const checks = {pass:['Checks pass','good','check'],fail:['Checks fail','bad','close'],pending:['Checks running','live','play']}[p.checks];
    const review = {approved:['Approved','good','check'],changes:['Changes requested','bad','close'],pending:['Needs review','','clock']}[p.review];
    const facts = [p.draft && status('Draft','','note'),checks && status(...checks),review && status(...review),p.conflict === 'conflict' && status('Merge conflict','bad','merge'),
      ...p.results.map(r => {
        const [word,tone,glyph] = r.outdated ? ['outdated','','clock'] : {pass:['pass','good','check'],fail:['fail','bad','close'],skip:['skipped','','next']}[r.status];
        const c = status(`${r.name}: ${word}`,tone,glyph);
        c.title = `${this.board.label(r.actor)} · ${date(r.created_at)} · ${r.sha.slice(0,8)}${r.detail ? ' · ' + r.detail : ''}`;
        return c;
      })].filter(Boolean);
    const name = `${this.repo(p.repo)} #${p.pr}`;
    const label = p.title && p.title !== 'PR #' + p.pr ? name + ' · ' + p.title : name;
    const same = p.overlaps.map(o => `#${o.pr} (${o.files})`).join(', ');
    const external = link(icon('outside'),p.url,'outside');
    Object.assign(external,{target:'_blank',title:`Open ${name} on GitHub`});
    external.setAttribute('aria-label',external.title);
    return el('article','line pull',el('div','grow',button(label,() => this.board.context(p.area),null,'title'),el('div','facts',p.branch && span(p.branch,'mono'))),
      el('div','facts',...facts),external,same && el('p','warn',icon('warn'),'Changes the same files as ' + same));
  }
  reserve(r) {
    const minutes = input('Minutes','number',{min:5,max:1440,value:60,required:true});
    const note = input('What for','text',{maxLength:200});
    const d = dialog('Reserve ' + r.name,form('Reserve',async () => {
      await api('locks',{resource:r.id,minutes:Number(minutes.value),note:note.value.trim()});
      d.close();
      await this.board.reload();
    },hint('Others see that it’s in use. The reservation ends by itself.'),field('Minutes',minutes),field('What for (optional)',note)));
    minutes.focus();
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
    },field('Title',title),field('What to do',body),el('div','pair even',field('Where',place),field('Who',who)),el('div','field','Context',row(context)),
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
    return el('p','hint','Waiting to post on ' + board.name(c.area) + ' ',act('Cancel',async () => { await api(`outbox/${c.id}/cancel`,{}); await board.reload(); },'secondary'));
  });
}
