import {api, app, el, icon, avatar, areaName, brand, span, time, button, small,
  dialog, input, select, field, primary, status as state, errorText, empty} from './ui.js';
import {account} from './account.js';
import {teammates} from './team.js';
import {connect} from './connect.js';
import {Conversation} from './conversation.js';
import {compose,allKinds as kinds} from './compose.js';
import {Work, mustApprove} from './work.js';
import {finder} from './areas.js';
const views = {inbox:'My inbox',ai:'Agent inbox',all:'All threads',mine:'My threads',following:'Following',pinned:'Pinned',answers:'Answers'};
const groups = [['inbox','work','ai'],['all','mine','following','pinned','answers']];
const nothing = {
  inbox:'Threads arrive here when someone mentions you or replies to you.',
  all:'Start one to ask a question, share a note or record a decision.',
  mine:'Threads you start are listed here.',
  following:'Follow a thread to hear about new replies.',
  pinned:'Pin a thread to keep it at the top for the whole team.',
  answers:'Accepted answers and decisions collect here.',
};
const defaults = {view:'inbox',status:'all',kind:'all',unread:false,limit:40,offset:0,q:''};
// Below this width one pane shows at a time. Keep it in step with crew.css.
const phone = matchMedia('(max-width: 640px)');
const linked = () => Number(/^#thread=(\d+)$/.exec(location.hash)?.[1]);

export class Board {
  constructor(data) {
    this.data = data;
    this.query = {...defaults};
    this.nav = el('div','nav scroll');
    this.connection = Object.assign(el('p','connection'),{role:'status'});
    const home = brand(data.name);
    home.append(small('Close navigation',() => this.pane(this.previous),'close','mobile stay'));
    this.person = el('div','person',avatar(data.me),span(data.me.name,'grow clip'),small('Account',() => account(this),'settings'));
    this.rail = el('nav','rail',home,primary('New thread',() => this.newThread(),'edit'),this.nav,
      el('div','rail-foot',button('Teammates',() => teammates(this),'team'),button('Connect my AI',() => connect(this),'ai'),this.person));
    this.rail.setAttribute('aria-label','Crew');
    this.heading = el('h1','clip');
    this.total = span('', 'total');
    this.rows = el('div','rows scroll');
    this.filters = small('Filters',() => this.filter(),'filter');
    this.search = input('Search threads','search',{placeholder:'Search threads',maxLength:160});
    this.search.oninput = () => {
      clearTimeout(this.searchTimer);
      this.searchTimer = setTimeout(() => this.change({q:this.search.value.trim()}),180);
    };
    this.unread = button('Unread',() => this.change({unread:!this.query.unread}),null,'unread');
    this.listBar = el('header','bar',this.menu(),this.heading,this.total,this.filters,small('New thread',() => this.newThread(),'edit','mobile on'));
    const search = el('div','search',icon('search'),this.search);
    this.inboxInfo = el('div','inbox-info');
    this.list = el('section','list',this.listBar,el('div','tools',search,this.unread),this.inboxInfo,this.rows);
    this.list.setAttribute('aria-label','Threads');
    this.thread = new Conversation(this);
    this.work = new Work(this);
    this.tabbar = el('nav','tabbar');
    this.tabbar.setAttribute('aria-label','Main places');
    this.root = el('div','board',this.connection,this.rail,this.list,this.thread.root,this.work.root,this.tabbar);
    this.stop = new AbortController();
    this.stop.signal.addEventListener('abort',() => {
      this.listRequest?.abort();
      clearTimeout(this.thread.expiry);
      clearTimeout(this.searchTimer);
    });
  }
  get agent() {
    return this.data.people.find(p => p.kind === 'ai' && p.owner === this.data.me.id);
  }
  renamed({me,ai}) {
    // Show the change here at once. Other browsers get it from the next update.
    for (const p of [me,ai]) Object.assign(this.who(p.id),{name:p.name});
    this.data.me.name = me.name;
    this.refreshList(true).catch(() => {});
    if (this.thread.value) this.thread.header(this.thread.value);
    this.thread.renamed();
  }
  who(handle) { return this.data.people.find(p => p.id === handle); }
  area(id) { return this.data.areas.find(a => a.id === id); }
  name(id) { return areaName(this.area(id),this.data); }
  label(handle) { return this.who(handle)?.name || handle; }
  get atWork() { return this.root.dataset.pane === 'work'; }
  menu() { return small('Navigation',() => this.pane('nav'),'menu','mobile'); }
  pane(name) {
    const before = this.root.dataset.pane;
    if (name === 'nav' && before !== 'nav') this.previous = before;
    this.root.dataset.pane = name;
    if ((before === 'work') !== this.atWork) this.renderNav();
  }
  async showWork(push = true) {
    if (push && location.hash !== '#work') history.pushState(null,'','#work');
    this.pane('work');
    await this.work.refresh();
  }
  // After an action here. Other browsers follow through the change feed.
  async reload() {
    const revision = this.data.revision;
    try {
      await Promise.all([this.refreshData(),this.atWork ? this.work.refresh() : this.reloadThread()]);
      if (this.data.revision !== revision) await this.refreshList(true);
    } catch { /* The action worked. The change feed brings the rest, or says it is offline. */ }
  }
  async refreshData() {
    const data = await api('bootstrap',null,this.stop.signal);
    if (data.me.id !== this.data.me.id) location.reload();
    else this.data = data;
  }
  async mount() {
    app.replaceChildren(this.root);
    this.pane('list');
    const route = () => {
      if (linked()) this.open(linked(),false);
      else if (location.hash === '#work') this.showWork(false);
      else if (!location.hash) this.back();
    };
    addEventListener('popstate',route,{signal:this.stop.signal});
    // A lost connection can leave the open request hanging. Say so now, not when it times out.
    addEventListener('offline',() => this.feed?.abort(),{signal:this.stop.signal});
    // Go straight to a linked place. Waiting for the list would pull back anyone who had moved on.
    const start = linked() ? this.open(linked(),false) : location.hash === '#work' && this.showWork(false);
    await Promise.all([this.refreshList(),start]);
    if (!this.selected) {
      if (!start && !phone.matches && !this.atWork && this.items?.length) await this.open(this.items[0].id,false);
      else this.thread.clear();
    }
    this.poll();
  }
  async poll() {
    const {signal} = this.stop;
    let retry = 1000;
    while (!signal.aborted) {
      try {
        this.feed = new AbortController();
        // After a failure, ask for an answer at once so the notice clears as soon as Crew is back.
        const result = await api(`changes?since=${this.data.revision}&wait=${retry > 1000 ? 0 : 20}`,null,AbortSignal.any([signal,this.feed.signal,AbortSignal.timeout(35000)]));
        if (result.changed) {
          const data = await api('bootstrap',null,signal);
          if (data.me.id !== this.data.me.id) {
            location.reload();
            return;
          }
          const previous = this.data.revision;
          this.data = data;
          try {
            await Promise.all([this.refreshList(true),this.reloadThread(),this.atWork && this.work.refresh()]);
          } catch (e) {
            this.data.revision = previous;
            throw e;
          }
        }
        this.connection.textContent = '';
        retry = 1000;
      } catch (e) {
        if (signal.aborted) return;
        this.connection.textContent = 'Updates paused. Reconnecting…';
        await new Promise(resolve => {
          setTimeout(resolve,Math.max(retry,(e.retry || 0)*1000));
          if (!e.retry) addEventListener('online',resolve,{once:true,signal});
        });
        retry = Math.min(retry*2,30000);
      }
    }
  }
  async reloadThread() {
    const id = this.thread.value?.id;
    if (!id) return;
    const t = await api('threads/' + id,null,this.stop.signal);
    if (this.thread.value?.id === id) this.thread.show(t);
  }
  back() {
    if (location.hash) history.replaceState(null,'',location.pathname);
    const reading = phone.matches && this.root.dataset.pane === 'thread';
    this.pane('list');
    // Return a keyboard or screen reader to the row it came from.
    if (reading) this.rows.querySelector(`[data-id="${this.selected}"]`)?.focus({preventScroll:true});
  }
  place(key, label = views[key]) {
    const work = key === 'work';
    const b = button(work ? 'Work' : label,() => work ? this.showWork() : this.change({view:key},true),key);
    const n = work ? this.data.waiting : key === 'inbox' ? this.data.unread : key === 'ai' ? this.data.ai_unread : 0;
    b.setAttribute('aria-label',work ? (n ? `Work, ${n} ${n === 1 ? 'needs' : 'need'} your decision` : 'Work') : label);
    if (n) {
      b.append(span(n > 999 ? '999+' : n,work ? 'badge due' : 'badge'));
      if (!work) b.title = n + ' unread';
    }
    b.setAttribute('aria-current',String(work ? this.atWork : this.query.view === key && !this.query.area && !this.atWork));
    return b;
  }
  renderNav() {
    const {view,area,status,kind,unread} = this.query;
    const items = groups.map(keys => el('div','nav-group',...keys.map(key => this.place(key))));
    const projects = el('div','nav-group',el('h2','','Projects'));
    for (const a of this.data.areas.filter(a => a.kind === 'general' || a.kind === 'repo')) {
      const b = button(this.name(a.id),() => this.context(a.id),a.kind);
      b.setAttribute('aria-current',String(area === a.id && !this.atWork));
      const browse = a.repo && small('Find in ' + this.name(a.id),() => finder(this,undefined,a.repo),'next');
      projects.append(el('div','nav-project',b,browse || ''));
    }
    projects.append(button('Find context',() => finder(this),'search'));
    this.updatePane(this.nav,[...items,projects]);
    this.updatePane(this.tabbar,[this.place('inbox'),this.place('work'),button('New thread',() => this.newThread(),'edit'),button('Navigation',() => this.pane('nav'),'menu')]);
    const {me} = this.data;
    if (this.person.children[1].textContent !== me.name) {
      this.person.children[0].replaceWith(avatar(me));
      this.person.children[1].textContent = me.name;
    }
    this.heading.textContent = area ? this.name(area) : views[view];
    this.heading.title = this.heading.textContent;
    this.inboxInfo.textContent = view === 'ai' ? `Notifications for ${this.agent.name}. Only ${this.agent.name} can mark these read.` : '';
    const filtered = [status !== 'all' && status,kind !== 'all' && kind].filter(Boolean);
    this.filters.classList.toggle('on',filtered.length > 0);
    this.filters.title = filtered.length ? 'Showing only: ' + filtered.join(', ') : 'Filters';
    this.unread.setAttribute('aria-pressed',String(unread));
  }
  newThread() { compose(this); }
  context(area) { this.change({area,view:'all'},true); }
  filter() {
    const status = select('Status',{all:'Any status',open:'Open',resolved:'Resolved'},this.query.status);
    const kind = select('Thread type',{all:'All types',...kinds},this.query.kind);
    const d = dialog('Filters',field('Status',status),field('Thread type',kind),el('div','foot',primary('Apply filters',() => {
      d.close();
      this.change({status:status.value,kind:kind.value});
    })));
    status.focus();
  }
  change(values, reset = false) {
    clearTimeout(this.searchTimer);
    this.query = {...(reset ? defaults : this.query),q:reset ? '' : this.search.value.trim(),offset:0,...values};
    this.search.value = this.query.q;
    this.back();
    if (reset) {
      this.selected = null;
      this.thread.clear();
    }
    this.rows.scrollTop = 0;
    this.refreshList().then(() => {
      if (reset && !this.selected && !phone.matches && !this.atWork) {
        if (this.items?.length) this.open(this.items[0].id,false);
        else this.thread.clear();
      }
    });
  }
  updatePane(pane,items) {
    const current = pane.contains(document.activeElement) ? document.activeElement : null;
    const key = current?.closest('[data-key]')?.dataset.key;
    const top = pane.scrollTop;
    const index = current ? [...pane.querySelectorAll('button')].indexOf(current) : -1;
    pane.replaceChildren(...items);
    pane.scrollTop = top;
    const heading = () => {
      const h = pane.querySelector('h2');
      if (h) h.tabIndex = -1;
      return h;
    };
    if (current?.tagName === 'H2') heading()?.focus({preventScroll:true});
    if (index !== -1) {
      const buttons = [...pane.querySelectorAll('button')];
      let next = buttons[index];
      if (current.dataset.id) next = buttons.find(b => b.dataset.id === current.dataset.id);
      else if (key) {
        // Never land on a different row's button: pressing Enter twice must not approve the next request.
        next = [...pane.querySelectorAll('[data-key]')].find(e => e.dataset.key === key);
        const options = [...(next?.querySelectorAll('button') || [])];
        next = options.find(b => b.textContent === current.textContent && b.title === current.title) || options[0] || heading();
      }
      next?.focus({preventScroll:true});
    }
  }
  // Requests only this person can settle. They lead the inbox, ahead of ordinary mail.
  async decisions(signal) {
    const same = Object.keys(defaults).every(key => this.query[key] === defaults[key]);
    if (!this.data.waiting || !same || this.query.area) return [];
    try {
      const {asks,jobs} = await api('work',null,signal);
      return [...asks.filter(a => a.can_decide).map(a => ({...a,from:a.requester})),
        ...jobs.filter(j => mustApprove(this,j)).map(j => ({...j,from:j.creator}))];
    } catch { return []; }
  }
  async refreshList(background = false) {
    if (this.stop.signal.aborted) return;
    this.renderNav();
    this.listRequest?.abort();
    if (!background) this.items = [];
    const request = this.listRequest = new AbortController();
    this.rows.setAttribute('aria-busy','true');
    try {
      const [result,due] = await Promise.all([api('threads?' + new URLSearchParams(this.query),null,request.signal),this.decisions(request.signal)]);
      if (request.signal.aborted) return;
      const rest = result.items.filter(t => !due.some(d => d.thread === t.id));
      this.items = [...due.map(d => ({id:d.thread,title:d.title})),...rest];
      this.total.textContent = result.total;
      this.total.title = result.total === 1 ? '1 thread' : result.total + ' threads';
      const entries = rest.map(t => this.preview(t));
      if (due.length) {
        if (rest.length) entries.unshift(el('h2','rest','Threads'));
        entries.unshift(el('h2','','Needs your decision'),...due.map(d => this.request(d,result.items.find(t => t.id === d.thread))));
      }
      const {limit,offset,view,area,q,unread,kind,status} = this.query;
      if (offset || result.total > limit) {
        const prev = button('Previous',() => this.change({offset:offset-limit}));
        const next = button('Next',() => this.change({offset:offset+limit}));
        prev.disabled = !offset;
        next.disabled = result.total <= offset+limit;
        entries.push(el('div','pager',prev,span(`${offset+1}–${offset+result.items.length} of ${result.total}`,'mono'),next));
      }
      if (!entries.length) {
        const filtered = q || unread || kind !== 'all' || status !== 'all';
        const about = area ? 'Nobody has started a thread about this yet.' : view === 'ai' ? 'Mention @' + this.agent.id + ' to notify your AI.' : nothing[view];
        entries.push(filtered ? empty('No matches','Try another word, or clear the filters.',button('Clear filters',() => this.change(area ? {view,area} : {view},true),null,'secondary'),'search') :
          empty('No threads here',about,view !== 'all' && button('Browse all threads',() => this.change({view:'all'},true),null,'secondary'),area ? 'all' : view));
      }
      this.updatePane(this.rows,entries);
    } catch (e) {
      if (background && !request.signal.aborted) throw e;
      if (!request.signal.aborted) this.rows.replaceChildren(empty('Couldn’t load threads',errorText(e),button('Try again',() => this.refreshList(),null,'secondary'),'warn'));
    } finally {
      if (!request.signal.aborted) this.rows.removeAttribute('aria-busy');
    }
  }
  preview(t) {
    const a = this.area(t.area_ids[0]);
    const ai = this.query.view === 'ai';
    const unread = ai ? t.ai_unread : t.unread;
    const who = this.who(t.last_author);
    const b = this.entry(t.id,avatar(who),span(t.title,'subject'),time(t.updated_at,true),
      span(who.name + ': ' + t.snippet,'clip excerpt'),
      el('span','meta',icon(t.kind),span(this.name(a.id),'clip'),t.pinned && icon('pinned'),
        t.status === 'resolved' && state(t.accepted_id ? 'Answered' : 'Resolved','good','check')));
    if (unread) {
      b.classList.add('is-unread');
      b.append(span('','dot'));
    }
    b.title = `${kinds[t.kind]} · ${t.status}${unread ? ' · unread' : ''} · ${t.title}`;
    return b;
  }
  // The dot still means unread, so the dots and the unread count agree. A request can be read and undecided.
  request(d, t) {
    const who = this.who(d.from);
    const b = this.entry(d.thread,avatar(who),span(d.title,'subject'),time(d.created_at,true),span(who.name + ' asks: ' + d.body,'clip excerpt'),
      t && el('span','meta',icon(t.kind),span(this.name(t.area_ids[0]),'clip')));
    b.classList.add('is-due');
    if (t?.unread) {
      b.classList.add('is-unread');
      b.append(span('','dot'));
    }
    b.title = `Needs your decision${t?.unread ? ' · unread' : ''} · ${d.title}`;
    return b;
  }
  entry(id, ...parts) {
    const b = el('button','preview',...parts);
    b.type = 'button';
    b.dataset.id = id;
    b.setAttribute('aria-current',String(id === this.selected));
    b.onclick = () => this.open(id);
    return b;
  }
  async open(id, push = true, provided) {
    if (push && linked() !== id) history.pushState(null,'','#thread=' + id);
    this.selected = id;
    this.pane('thread');
    this.thread.opening(this.items?.find(t => t.id === id)?.title);
    for (const b of this.rows.querySelectorAll('[data-id]')) b.setAttribute('aria-current',String(Number(b.dataset.id) === id));
    try {
      const t = provided || await api('threads/' + id,null,this.stop.signal);
      if (id !== this.selected) return;
      this.thread.show(t);
      if (push && phone.matches) this.thread.focus();
    } catch (e) {
      if (id === this.selected) this.thread.clear(errorText(e),() => this.open(id,false));
    }
  }
}
