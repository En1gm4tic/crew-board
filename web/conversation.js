import {api, el, row, span, avatar, icon, time, small, empty, button, dialog,
  primary, hint, errorText, link, status, aiTag} from './ui.js';
import {messageBody} from './mentions.js';
import {replyBox, allKinds as kinds} from './compose.js';
import {askButtons, askFacts, githubFacts, jobButtons, jobFacts, mustApprove, toGitHub} from './work.js';

const canManage = (board, actor) => board.data.me.admin || board.who(actor)?.owner === board.data.me.id || actor === board.data.me.id;

export class Conversation {
  constructor(board) {
    this.board = board;
    this.back = small('Back to threads',() => board.back(),'back','phone');
    this.bar = el('header','bar');
    this.intro = el('div','intro');
    this.messages = el('div','messages');
    this.scroll = el('div','reading scroll',this.intro,this.messages);
    this.drafts = new Map();
    this.box = el('div','box');
    this.notice = Object.assign(el('p','feedback'),{role:'status'});
    this.pending = null;
    this.newReplies = button('',() => this.jump(this.pending),'next','incoming');
    this.newReplies.hidden = true;
    this.scroll.addEventListener('scroll',() => {
      if (this.pending !== null && this.atEnd()) this.dismiss();
    },{passive:true});
    const updates = Object.assign(el('div','updates',this.newReplies),{role:'status'});
    this.root = el('main','conversation',this.bar,this.notice,this.scroll,updates,this.box);
    this.root.setAttribute('aria-label','Conversation');
  }
  // Confirmations fade away. Anything the reader must act on stays.
  say(text, brief = false) {
    clearTimeout(this.quiet);
    this.notice.textContent = text;
    if (brief) this.quiet = setTimeout(() => { this.notice.textContent = ''; },4000);
  }
  focus() { this.intro.querySelector('h2')?.focus({preventScroll:true}); }
  atEnd() {
    return this.scroll.scrollHeight - this.scroll.clientHeight - this.scroll.scrollTop < 16;
  }
  dismiss() {
    this.pending = null;
    this.newReplies.hidden = true;
  }
  jump(index) {
    const article = this.messages.children[index];
    if (!article) return;
    if (this.pending !== null && index >= this.pending) this.dismiss();
    article.tabIndex = -1;
    article.focus({preventScroll:true});
    article.scrollIntoView({block:'start',inline:'nearest'});
    // Navigation alone never sends a read receipt.
  }
  clear(text, retry) {
    clearTimeout(this.expiry);
    this.value = null;
    this.dismiss();
    this.box.replaceChildren();
    this.bar.replaceChildren(this.back);
    this.say('');
    if (text) this.intro.replaceChildren(empty('Couldn’t open this thread',text,button('Try again',retry,null,'secondary'),'warn'));
    else if (!this.board.items?.length) {
      const {area,view} = this.board.query;
      const label = area ? 'Start the discussion' : view === 'ai' ? this.board.agent.name : 'Team conversations';
      const blank = empty(label,'Start a thread to ask a question, share a note or record a decision. Everyone on the team can read it.',
        button('Start a thread',() => this.board.newThread(),'edit','secondary'),'all');
      blank.classList.add('blank');
      this.intro.replaceChildren(blank);
    } else this.intro.replaceChildren(empty('Choose a thread','Open a conversation from the list.',null,'all'));
    this.messages.replaceChildren();
  }
  // The list already knows the title, so show it while the messages load.
  opening(title) {
    this.clear();
    this.intro.replaceChildren(title ? el('h2','',title) : '',Object.assign(el('p','hint later','Opening thread…'),{role:'status'}));
  }
  replaceBox(id) {
    if (!this.drafts.has(id)) this.drafts.set(id,{to:[]});
    this.box.replaceChildren(replyBox(this,this.drafts.get(id),id));
  }
  renamed() {
    if (!this.value) return;
    // Message text never changes. Only refresh the names around it.
    for (const [i,m] of this.value.messages.entries()) {
      const article = this.messages.children[i];
      const who = this.board.who(m.author);
      const byline = article?.querySelector('.byline');
      if (!byline) continue;
      if (byline.textContent !== who.name) {
        byline.textContent = who.name;
        article.firstElementChild.replaceWith(avatar(who));
      }
      article.querySelector('.tag')?.replaceWith(aiTag(who,this.board));
      const notified = article.querySelector('.notified');
      if (notified) notified.firstChild.data = this.notified(m);
    }
    this.receipts(this.value);
  }
  notified(m) {
    return 'Notified ' + m.to.filter(h => h !== m.author).map(h => this.board.who(h)?.name || h).join(', ');
  }
  receipts(t) {
    for (const [i,m] of t.messages.entries()) {
      const receipt = this.messages.children[i]?.querySelector('.delivery');
      if (!receipt) continue;
      const detail = m.to.filter(h => h !== m.author && this.board.who(h)?.kind === 'ai').map(h => {
        const name = this.board.who(h).name;
        return m.ai_acknowledged?.includes(h) ? name + ' marked read' : 'In ' + name + '’s inbox';
      }).join(' · ');
      if (receipt.textContent !== detail) receipt.textContent = detail;
    }
  }
  show(t) {
    const same = this.value?.id === t.id;
    if (same && this.value.version > t.version) return;
    const position = this.scroll.scrollTop;
    const bottom = this.atEnd();
    this.value = t;
    this.header(t);
    // Messages are immutable. Append only, keeping text selection and the draft intact.
    if (!same) {
      this.messages.replaceChildren();
      this.replaceBox(t.id);
    }
    const before = this.messages.children.length;
    this.messages.append(...t.messages.slice(before).map(m => this.message(m)));
    for (const [i,m] of t.messages.entries()) {
      if (!i) continue;
      const article = this.messages.children[i];
      const slot = article.querySelector('.answer');
      article.classList.toggle('is-answer',m.id === t.accepted_id);
      if (m.id === t.accepted_id) slot.replaceChildren(el('span','accepted',icon('check'),'Accepted answer'));
      else if (canManage(this.board,t.author) && !t.accepted_id) {
        if (!slot.querySelector('button')) {
          const accept = button('Accept',() => this.accept(m),'check');
          accept.setAttribute('aria-label','Accept reply');
          accept.title = 'Accept reply as the answer';
          slot.replaceChildren(accept);
        }
      } else slot.replaceChildren();
    }
    if (same) this.renamed();
    else this.receipts(t);
    const appended = same && this.messages.children.length > before;
    // Never drag someone away from the text they’re reading. Offer a shortcut
    // to the first arrival rather than skipping over intermediate replies.
    if (appended && t.last_author !== this.board.data.me.id && !(bottom && position > 0) && !this.atEnd()) {
      this.pending ??= before;
      const count = this.messages.children.length - this.pending;
      this.newReplies.lastChild.textContent = count + (count === 1 ? ' new reply' : ' new replies');
      this.newReplies.hidden = false;
    }
    this.scroll.scrollTop = same ? (bottom && appended && position > 0 ? this.scroll.scrollHeight : position) : 0;
  }
  header(t) {
    const {board} = this;
    const follow = t.following ? 'Unfollow' : 'Follow';
    const pin = t.pinned ? 'Unpin' : 'Pin';
    const open = t.status === 'open';
    const buttons = [this.back,el('div','about',icon(t.kind),span(kinds[t.kind],'kind'),
      status(open ? 'Open' : t.accepted_id ? 'Answered' : 'Resolved',open ? '' : 'good',!open && 'check'),span('#' + t.id,'mono')),span('','grow')];
    if (t.unread && board.query.view !== 'ai') buttons.push(button('Mark read',() => this.read(t),'check','mark'));
    buttons.push(small(follow,() => this.act(t,follow.toLowerCase()),'following','extra' + (t.following ? ' on' : '')),
      small(pin,() => this.act(t,pin.toLowerCase()),'pinned','extra' + (t.pinned ? ' on' : '')),
      small('Copy link',() => this.copy(t),'link','extra'),small('Thread actions',() => this.actions(t),'more'));
    const focused = this.bar.contains(document.activeElement) && document.activeElement.title;
    this.bar.replaceChildren(...buttons);
    if (focused) buttons.find(b => b.title === focused)?.focus({preventScroll:true});
    clearTimeout(this.expiry);
    const contexts = el('div','wrap contexts');
    const paths = t.area_ids.map(id => {
      const path = [];
      for (let a = board.area(id); a && path.length < 4; a = a.parent_id && board.area(a.parent_id)) path.unshift(a);
      return path;
    });
    for (const path of paths) {
      const leaf = path.at(-1);
      if (!leaf || paths.some(other => other.slice(0,-1).includes(leaf))) continue;
      const context = el('div','breadcrumbs');
      context.setAttribute('role','group');
      context.setAttribute('aria-label','Thread context');
      for (const [i,a] of path.entries()) {
        const label = a.kind === 'branch' ? a.ref : a.kind === 'pr' ? 'PR #' + a.ref : a.kind === 'issue' ? 'Issue #' + a.ref : a.kind === 'merge' ? a.ref.slice(0,8) : board.name(a.id);
        const b = button(span(label,'clip'),() => board.context(a.id),a.kind,'jump '+a.kind);
        b.title = [a.title,a.state,a.ref].filter(Boolean).join(' · ') || label;
        context.append(el('span','crumb '+a.kind+(a === leaf ? ' current' : ''),i ? icon('next') : null,b));
      }
      if (leaf.url?.startsWith('https://github.com/')) {
        const external = link(icon('outside'),leaf.url,'outside');
        external.target = '_blank';
        external.title = 'Open ' + board.name(leaf.id) + ' on GitHub';
        external.setAttribute('aria-label',external.title);
        context.lastElementChild.append(external);
      }
      contexts.append(context);
    }
    const title = el('h2','',t.title);
    title.tabIndex = -1;
    const summary = [contexts,title];
    const remaining = t.claim_until * 1000 - Date.now();
    if (t.claimed_by && remaining > 0) {
      summary.push(hint(`Claimed by ${board.who(t.claimed_by).name} until ${time(t.claim_until).textContent}`));
      this.expiry = setTimeout(() => {
        if (this.value === t && !board.stop.signal.aborted) this.header(t);
      },remaining+50);
    }
    if (t.ask) summary.push(el('div','decide' + (t.ask.can_decide ? ' due' : ''),askFacts(board,t.ask),row(...askButtons(board,t.ask))));
    if (t.job) summary.push(el('div','decide' + (mustApprove(board,t.job) ? ' due' : ''),jobFacts(board,t.job),row(...jobButtons(board,t.job))));
    summary.push(...githubFacts(board,t));
    if (t.status === 'resolved') summary.push(hint('This thread is resolved. A reply won’t reopen it.'));
    const shortcuts = [];
    const answer = t.messages.findIndex(m => m.id === t.accepted_id);
    if (answer > 0) shortcuts.push(button('Jump to answer',() => this.jump(answer),'check','skip secondary'));
    if (t.messages.length > 4) {
      const notified = t.unread && board.query.view !== 'ai';
      const unread = notified ? t.messages.findIndex(m => m.id > (t.seen_through || t.delivered_id-1)) : -1;
      const last = t.messages.length - 1;
      if (unread > 0 && unread !== answer) shortcuts.push(button('Jump to unread',() => this.jump(unread),'inbox','skip secondary'));
      else if (last !== answer) shortcuts.push(button('Latest reply',() => this.jump(last),'down','skip secondary'));
    }
    if (shortcuts.length) summary.push(el('div','wrap shortcuts',...shortcuts));
    const reading = this.intro.contains(document.activeElement);
    this.intro.replaceChildren(...summary);
    if (reading) this.focus();
  }
  async copy(t) {
    const url = location.origin + location.pathname + '#thread=' + t.id;
    try {
      await navigator.clipboard.writeText(url);
      this.say('Link copied',true);
    } catch { this.say(url); }
  }
  async read(t) {
    try {
      await api(`threads/${t.id}/read`,{through:t.last_message_id});
      if (this.value === t) {
        this.value = {...t,unread:false};
        this.header(this.value);
      }
      await this.board.refreshList();
    } catch (e) { this.say(errorText(e)); }
  }
  actions(t) {
    const entries = [];
    const add = (label,action,glyph) => entries.push(button(label,() => {
      d.close();
      this.act(t,action);
    },glyph));
    add(t.following ? 'Unfollow' : 'Follow',t.following ? 'unfollow' : 'follow','following');
    add(t.pinned ? 'Unpin' : 'Pin',t.pinned ? 'unpin' : 'pin','pinned');
    entries.push(button('Copy link',() => { d.close(); this.copy(t); },'link'));
    const answer = t.messages.find(m => m.id === t.accepted_id) || (t.kind === 'decision' && t.messages[0]);
    if (answer && t.area_ids.some(id => ['pr','issue'].includes(this.board.area(id)?.kind))) {
      entries.push(button('Send to GitHub',() => { d.close(); toGitHub(this.board,t,answer); },'outside'));
    }
    const claimed = t.claimed_by && t.claim_until * 1000 > Date.now();
    if (t.status === 'open' && (!claimed || t.claimed_by === this.board.data.me.id)) add(claimed ? 'Renew claim' : 'Claim','claim','mine');
    if (claimed && canManage(this.board,t.claimed_by)) add('Release claim','release','close');
    if (canManage(this.board,t.author)) {
      const open = t.status === 'open';
      add(open ? 'Resolve' : 'Reopen',open ? 'resolve' : 'reopen','check');
    }
    const d = dialog('Thread actions',el('div','actions',...entries),hint('Claiming tells others you’re preparing an answer. It expires by itself.'));
    d.classList.add('menu');
  }
  accept(m) {
    const t = this.value;
    const d = dialog('Accept reply',hint(`Mark ${this.board.who(m.author).name}’s reply as the answer and resolve this thread?`),
      el('div','foot',button('Cancel',() => d.close()),primary('Accept and resolve',() => { d.close(); this.act(t,'accept',m.id); })));
  }
  async act(t,action,message_id) {
    this.say('');
    try {
      const result = await api(`threads/${t.id}/action`,{action,version:t.version,message_id});
      if (this.value?.id === t.id) this.show(result);
      await this.board.refreshList();
    } catch (e) {
      if (this.value?.id !== t.id) return;
      if (e.status === 409) {
        try {
          await this.board.reloadThread();
          this.say('Thread changed. Review the latest version and try again.');
          return;
        } catch (refreshError) { e = refreshError; }
      }
      this.say(errorText(e));
    }
  }
  message(m) {
    const who = this.board.who(m.author);
    const byline = row(Object.assign(el('strong','byline',who.name),{title:'@' + who.id}),aiTag(who,this.board),time(m.created_at),span('','answer'));
    const body = messageBody(m);
    const content = el('div','content',byline,body);
    const recipients = m.to.filter(h => h !== m.author);
    if (recipients.length) {
      const status = span(this.notified(m),'notified');
      if (recipients.some(h => this.board.who(h)?.kind === 'ai')) {
        const receipt = span('','delivery');
        receipt.title = 'Only the addressed AI can mark its own notification read. It may still need to answer.';
        status.append(receipt);
      }
      content.append(status);
    }
    return el('article','',avatar(who),content);
  }
}
