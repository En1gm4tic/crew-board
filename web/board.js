import {api, app, el, icon, avatar, areaName, brand, span, time, button, small,
  dialog, input, select, field, primary, errorText, empty} from './ui.js';
import {account} from './account.js';
import {teammates} from './team.js';
import {connect} from './connect.js';
import {Conversation} from './conversation.js';
import {compose,allKinds as kinds} from './compose.js';
import {Work} from './work.js';
import {finder} from './areas.js';
const views = {inbox:'My inbox',ai:'Agent inbox',all:'All threads',mine:'My threads',following:'Following',pinned:'Pinned',answers:'Answers'};
const defaults = {view:'inbox',status:'all',kind:'all',unread:false,limit:40,offset:0,q:''};
const compact = matchMedia('(max-width: 940px)');
const linked = () => Number(/^#thread=(\d+)$/.exec(location.hash)?.[1]);

export class Board {
  constructor(data) {
    this.data = data;
    this.query = {...defaults};
    this.nav = el('div','nav scroll');
    this.connection = el('p','connection');
    this.rail = el('nav','rail',brand(data.name),primary('New thread',() => this.newThread(),'edit'),this.nav,this.connection,button('Connect my AI',() => connect(this),'ai','connect'),this.person = el('footer','person',avatar(data.me),span(data.me.name,'grow clip'),small('Account',() => account(this),'settings')));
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
    const nav = small('Navigation',() => this.pane('nav'),'menu','mobile');
    this.listBar = el('header','bar',nav,this.heading,this.total,this.filters,small('New thread',() => this.newThread(),'edit','mobile active'));
    const search = el('div','search',icon('search'),this.search);
    this.inboxInfo = el('div','inbox-info');
    this.list = el('section','list',this.listBar,el('div','tools',search,this.unread),this.inboxInfo,this.rows);
    this.thread = new Conversation(this);
    this.work = new Work(this);
    this.root = el('div','board',this.rail,this.list,this.thread.root,this.work.root);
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
  pane(name) {
    const before = this.atWork;
    this.root.dataset.pane = name;
    if (before !== this.atWork) this.renderNav();
  }
  async showWork(push = true) {
    if (push && location.hash !== '#work') history.pushState(null,'','#work');
    this.pane('work');
    await this.work.refresh();
  }
  // After an action here. Other browsers follow through the change feed.
  async reload() {
    const revision = this.data.revision;
    await Promise.all([this.refreshData(),this.atWork ? this.work.refresh() : this.reloadThread()]);
    if (this.data.revision !== revision) await this.refreshList(true);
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
    await this.refreshList();
    if (linked()) await this.open(linked(),false);
    else if (location.hash === '#work') await this.showWork(false);
    else if (!compact.matches && this.items?.length) await this.open(this.items[0].id,false);
    else if (!this.selected) this.thread.clear();
    this.poll();
  }
  async poll() {
    const {signal} = this.stop;
    let retry = 1000;
    while (!signal.aborted) {
      try {
        const result = await api(`changes?since=${this.data.revision}&wait=20`,null,AbortSignal.any([signal,AbortSignal.timeout(35000)]));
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
        await new Promise(resolve => setTimeout(resolve,Math.max(retry,(e.retry || 0)*1000)));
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
    this.pane('list');
  }
  renderNav() {
    const {view,area,status,kind,unread} = this.query;
    const items = [];
    for (const [key,label] of Object.entries(views)) {
      const b = button(label,() => this.change({view:key},true),key);
      b.setAttribute('aria-label',label);
      const n = key === 'inbox' ? this.data.unread : key === 'ai' ? this.data.ai_unread : 0;
      if (n) b.append(span(n,'badge'));
      b.setAttribute('aria-current',String(view === key && !area && !this.atWork));
      items.push(b);
      if (key === 'ai') {
        const work = button('Work',() => this.showWork(),'work');
        if (this.data.waiting) work.append(span(this.data.waiting,'badge'));
        work.setAttribute('aria-label',this.data.waiting ? `Work, ${this.data.waiting} need your decision` : 'Work');
        work.setAttribute('aria-current',String(this.atWork));
        items.push(work);
      }
    }
    items.push(el('h3','eyebrow','Projects'));
    for (const a of this.data.areas.filter(a => a.kind === 'general' || a.kind === 'repo')) {
      const b = button(this.name(a.id),() => this.context(a.id),a.kind);
      b.setAttribute('aria-current',String(area === a.id && !this.atWork));
      const browse = a.repo && small('Find in ' + this.name(a.id),() => finder(this,undefined,a.repo),'next');
      items.push(el('div','nav-project',b,browse));
    }
    items.push(button('Find context',() => finder(this),'search'));
    items.push(button('Teammates',() => teammates(this),'team','team'));
    this.updatePane(this.nav,items);
    const {me} = this.data;
    if (this.person.children[1].textContent !== me.name) {
      this.person.children[0].replaceWith(avatar(me));
      this.person.children[1].textContent = me.name;
    }
    this.heading.textContent = area ? this.name(area) : views[view];
    this.heading.title = this.heading.textContent;
    this.inboxInfo.textContent = view === 'ai' ? `Notifications for ${this.agent.name}. Only ${this.agent.name} can mark these read.` : '';
    this.filters.classList.toggle('active',kind !== 'all' || status !== 'all');
    this.unread.setAttribute('aria-pressed',String(unread));
  }
  newThread() { compose(this); }
  context(area) { this.change({area,view:'all'},true); }
  filter() {
    const status = select('Status',{all:'Any status',open:'Open',resolved:'Resolved'},this.query.status);
    const kind = select('Thread type',{all:'All types',...kinds},this.query.kind);
    const d = dialog('Filters',field('Status',status),field('Thread type',kind),primary('Apply filters',() => {
      d.close();
      this.change({status:status.value,kind:kind.value});
    }));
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
      if (reset && !this.selected && !compact.matches && !this.atWork) {
        if (this.items?.length) this.open(this.items[0].id,false);
        else this.thread.clear();
      }
    });
  }
  updatePane(pane,items) {
    const current = pane.contains(document.activeElement) ? document.activeElement : null;
    const top = pane.scrollTop;
    const index = current ? [...pane.querySelectorAll('button')].indexOf(current) : -1;
    pane.replaceChildren(...items);
    pane.scrollTop = top;
    if (index !== -1) {
      const buttons = [...pane.querySelectorAll('button')];
      const next = current.dataset.id ? buttons.find(b => b.dataset.id === current.dataset.id) : buttons[index];
      next?.focus({preventScroll:true});
    }
  }
  async refreshList(background = false) {
    if (this.stop.signal.aborted) return;
    this.renderNav();
    this.listRequest?.abort();
    if (!background) this.items = [];
    const request = this.listRequest = new AbortController();
    this.rows.setAttribute('aria-busy','true');
    try {
      const result = await api('threads?' + new URLSearchParams(this.query),null,request.signal);
      if (request.signal.aborted) return;
      this.items = result.items;
      this.total.textContent = result.total;
      const entries = this.items.map(t => this.preview(t));
      const {limit,offset,view,area,q,unread,kind,status} = this.query;
      if (offset || result.total > limit) {
        const prev = button('Previous',() => this.change({offset:offset-limit}));
        const next = button('Next',() => this.change({offset:offset+limit}));
        prev.disabled = !offset;
        next.disabled = result.total <= offset+limit;
        entries.push(el('div','pager',prev,span((offset+1) + '–' + (offset+this.items.length),'mono'),next));
      }
      if (!entries.length) {
        const filtered = q || unread || kind !== 'all' || status !== 'all';
        entries.push(filtered ? empty('No matches','Try a broader search.',button('Clear filters',() => this.change(area ? {view,area} : {view},true))) :
          empty('No threads here',view === 'ai' ? 'Mention @' + this.agent.id + ' to notify your AI.' : 'Start a thread or browse the team’s conversations.',view !== 'all' && button('Browse all threads',() => this.change({view:'all'},true))));
      }
      this.updatePane(this.rows,entries);
    } catch (e) {
      if (background && !request.signal.aborted) throw e;
      if (!request.signal.aborted) this.rows.replaceChildren(empty('Couldn’t load threads',errorText(e),button('Try again',() => this.refreshList())));
    } finally {
      if (!request.signal.aborted) this.rows.removeAttribute('aria-busy');
    }
  }
  preview(t) {
    const a = this.area(t.area_ids[0]);
    const ai = this.query.view === 'ai';
    const meta = el('span','meta',icon(t.kind),span(this.name(a.id),'clip'),t.pinned && icon('pinned'),t.status === 'resolved' && icon('check'),time(t.updated_at,true));
    const title = el('span','subject',(ai ? t.ai_unread : t.unread) && span('','dot'), span(t.title,'clip'));
    const snippet = el('span','clip excerpt',el('strong','',this.who(t.last_author).name + ': '),t.snippet);
    const b = el('button','preview',meta,title,snippet);
    b.title = `${kinds[t.kind]} · ${t.status} · ${t.title}`;
    b.dataset.id = t.id;
    b.setAttribute('aria-current',String(t.id === this.selected));
    b.onclick = () => this.open(t.id);
    return b;
  }
  async open(id, push = true, provided) {
    if (push && linked() !== id) history.pushState(null,'','#thread=' + id);
    this.selected = id;
    this.pane('thread');
    this.thread.clear('Opening thread…');
    for (const b of this.rows.querySelectorAll('[data-id]')) b.setAttribute('aria-current',String(Number(b.dataset.id) === id));
    try {
      const t = provided || await api('threads/' + id,null,this.stop.signal);
      if (id === this.selected) this.thread.show(t);
    } catch (e) {
      if (id === this.selected) this.thread.clear(errorText(e),() => this.open(id,false));
    }
  }
}
