import {icon} from './icons.js';
export {icon};

// Only create elements from local templates. User text is always a text node.
export function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children.filter(x => x != null && x !== false));
  return node;
}
export const row = (...parts) => el('div', 'row', ...parts);
export const span = (text, cls = '') => el('span', cls, text);
export function button(label, fn, glyph, cls = '', compact = false) {
  const b = el('button', cls, glyph && icon(glyph), !compact && label);
  b.type = 'button';
  if (compact) {
    b.setAttribute('aria-label', label);
    b.title = label;
    b.classList.add('compact');
  }
  b.onclick = fn;
  return b;
}
export const small = (label, fn, glyph, cls) => button(label, fn, glyph, cls, true);
// Never colour alone: every status has a shape and a word.
export const status = (text, tone, glyph) => el('span', 'status ' + tone, glyph && icon(glyph), text);
export const brand = (name = 'Crew') => el('div', 'brand', Object.assign(el('img'), {alt:'',src:'./mark.svg'}), span(name, 'clip'));
export const date = s => new Date(s * 1000).toLocaleString([], {dateStyle:'medium', timeStyle:'short'});
export function time(s, relative = false) {
  const d = new Date(s * 1000);
  const minutes = Math.floor((Date.now()/1000 - s)/60);
  const short = minutes < 1 ? 'now' : minutes < 60 ? minutes + 'm' : Math.floor(minutes/60) + 'h';
  const clock = d.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const day = d.toLocaleDateString([], {month:'short', day:'numeric'});
  const text = relative ? (minutes < 1440 ? short : day) : (d.toDateString() === new Date().toDateString() ? clock : day + ' · ' + clock);
  return Object.assign(el('time', '', text), {dateTime:d.toISOString(), title:date(s)});
}
export function ago(s) {
  const minutes = Math.floor((Date.now()/1000 - s)/60);
  const text = minutes < 1 ? 'just now' : minutes < 60 ? minutes + ' min ago' : minutes < 1440 ? Math.floor(minutes/60) + ' h ago' : new Date(s*1000).toLocaleDateString([], {month:'short',day:'numeric'});
  return Object.assign(time(s), {textContent:text});
}
// People are round. AIs have a cut corner and a face, so the two differ without colour.
export function avatar(person) {
  const initials = person.name.replace(/[^A-Z]/g, '');
  const ai = person.kind === 'ai';
  // A stable tint per person, whoever is on the team.
  const tone = [...person.id].reduce((n, c) => (n*31 + c.charCodeAt(0)) >>> 0, 7) % 4;
  return el('span', 'avatar ' + (ai ? 'bot' : 'tone-' + tone), ai ? icon('ai') : (initials.length > 1 ? initials : person.name.slice(0,2).toUpperCase()));
}
// Say whose AI it is, unless its name already does.
export function aiTag(person, board) {
  if (person.kind !== 'ai') return null;
  const owner = board.who(person.owner)?.name;
  return span(!owner || person.name.startsWith(owner) ? 'AI' : owner + '’s AI', 'tag');
}
export function areaName(a, data) {
  if (!a.repo) return 'General';
  const repo = data.repos.find(r => r.id === a.repo).name;
  if (a.kind === 'repo') return repo;
  const ref = a.kind === 'pr' || a.kind === 'issue' ? '#' + a.ref : a.kind === 'merge' ? a.ref.slice(0,8) : a.ref;
  return repo + ' / ' + ref;
}
export const app = document.querySelector('#app');
let seat = '';
export function expectSeat(id) { seat = id || ''; }
export async function api(path, body, signal) {
  signal = signal ? AbortSignal.any([signal,AbortSignal.timeout(40000)]) : AbortSignal.timeout(40000);
  const opts = {credentials:'same-origin',mode:'same-origin',cache:'no-store',redirect:'error',signal};
  // With no-referrer, Gecko sends Origin: null on same-origin-mode POSTs.
  // Use standard fetch mode for writes. The URL stays relative, CSP restricts
  // connections to self, redirects fail, and cookies stay on this origin.
  if (body) Object.assign(opts, {mode:'cors',method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  // Cookies are shared by browser tabs. Pin actions to the seat this tab is showing.
  const expected = !['auth/login','auth/join','auth/check'].includes(path) && seat;
  if (expected) (opts.headers ??= {})['X-Crew-Seat'] = expected;
  const res = await fetch('./api/' + path, opts);
  const result = await res.json().catch(() => null);
  if (res.status === 401 && expected && expected === seat) dispatchEvent(new Event('signed-out'));
  if (!res.ok || !result) {
    throw Object.assign(new Error(result?.detail || 'Crew didn’t return a response. Try again.'), {status:res.status, retry:Number(res.headers.get('Retry-After'))});
  }
  return result;
}

export function input(label, type = 'text', options = {}) {
  const field = el(type === 'textarea' ? type : 'input');
  if (type !== 'textarea') field.type = type;
  field.setAttribute('aria-label',label);
  return Object.assign(field,options);
}
export function select(label, items, value) {
  const field = el('select');
  field.setAttribute('aria-label',label);
  for (const [id,name] of Object.entries(items)) field.add(new Option(name,id));
  if (value != null) field.value = value;
  return field;
}
export const field = (label, control) => el('label','field',label,control);
export const primary = (label,fn,glyph) => button(label,fn,glyph,'primary');
export function dialog(title, ...children) {
  const d = el('dialog');
  d.setAttribute('aria-label',title);
  const close = small('Close',() => d.close(),'close');
  d.append(el('header','bar',el('h2','',title),close),el('div','stack scroll',...children));
  d.addEventListener('close',() => d.remove());
  document.body.append(d);
  d.showModal();
  return d;
}
export function errorText(e) {
  if (e.retry) return e.message + ' Try again in ' + e.retry + ' seconds.';
  return e instanceof TypeError ? 'Couldn’t reach Crew. Check your connection and try again.' : e.message;
}
export function empty(title,detail,action,glyph) {
  return el('div','empty',glyph && icon(glyph),el('h3','',title),detail && el('p','',detail),action);
}

export const hint = text => el('p','hint',text);
export const alert = () => Object.assign(el('p','error'),{role:'alert'});
export function form(label, fn, ...fields) {
  const submit = primary(label);
  submit.type = 'submit';
  const error = alert();
  const cancel = fields.filter(x => x?.classList?.contains('cancel'));
  const foot = el('div','foot',...cancel,submit);
  const f = el('form','stack',...fields.filter(x => !cancel.includes(x)),error,foot);
  f.method = 'post';
  f.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled) return;
    error.textContent = '';
    // A write must not lose an edit made after submission, or dismiss a
    // one-time key before its response arrives. Keep other panes operable.
    const modal = f.closest('dialog');
    const controls = modal ? modal.querySelectorAll(':enabled') : [submit];
    const blockClose = e => e.preventDefault();
    modal?.addEventListener('cancel',blockClose);
    for (const control of controls) control.disabled = true;
    try { await fn(); }
    catch (e) { error.textContent = errorText(e); }
    finally {
      modal?.removeEventListener('cancel',blockClose);
      for (const control of controls) control.disabled = false;
    }
  };
  return f;
}
export function link(label, href, cls='') {
  const a = el('a',cls,label);
  a.href = href;
  a.rel = 'noopener noreferrer';
  return a;
}
export function password(label, current = false) {
  const control = input(label,'password',{required:true,minLength:12,maxLength:128,autocomplete:current ? 'current-password' : 'new-password'});
  return control;
}

export function secret(title, label, text, detail) {
  const value = input(title,'textarea',{value:text,readOnly:true,spellcheck:false,rows:text.length > 300 ? 10 : 3});
  const status = Object.assign(el('p','hint'),{role:'status'});
  const copy = primary(label,async () => {
    try {
      await navigator.clipboard.writeText(text);
      status.textContent = 'Copied';
    } catch {
      value.select();
      status.textContent = 'Copy the selected text.';
    }
  });
  const d = dialog(title,hint(detail),value,status,el('div','foot',button('Done',() => d.close()),copy));
  d.addEventListener('close',() => { value.value = ''; });
}
