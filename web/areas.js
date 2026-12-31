import {el, button, select, dialog, input, span, small, empty, hint, date, form, field, api} from './ui.js';

const groups = {all:'All',branch:'Branches',pr:'Pull requests',merge:'Merges',issue:'Issues'};
const refName = a => a.kind === 'pr' || a.kind === 'issue' ? '#' + a.ref : a.kind === 'merge' ? a.ref.slice(0,10) : a.ref;
const repoNames = board => Object.fromEntries(board.data.repos.map(r => [r.id,r.name]));

export function finder(board, choose = id => board.context(id), repo = '') {
  const names = repoNames(board);
  const source = select('Repository',{'':'All projects',...names},repo);
  const search = input('Search contexts','search',{placeholder:'Branch, PR, merge or title',spellcheck:false});
  const tabs = el('div','tabs');
  const trail = el('div','row');
  const results = el('div','results scroll');
  const details = hint('');
  let kind = 'all';
  let limit = 50;
  let parent = null;
  const add = button('New context',() => addArea(board,selectArea,source.value,kind,parent,search.value),'add','secondary');
  const d = dialog('Find context',el('div','finder-tools',source,search),tabs,trail,results,el('div','foot',details,add));
  d.classList.add('finder');
  const children = new Map();
  for (const a of board.data.areas) children.set(a.parent_id,(children.get(a.parent_id) || 0) + 1);
  function drill(a) {
    parent = a;
    source.value = a?.repo || '';
    kind = 'all';
    search.value = '';
    reset();
  }
  function reset() { limit = 50; results.scrollTop = 0; render(); }
  function render() {
    const term = search.value.trim().toLowerCase();
    const matches = board.data.areas.filter(a => {
      if (source.value && a.repo !== source.value) return false;
      if (parent && a.parent_id !== parent.id) return false;
      if (kind !== 'all' && kind !== a.kind) return false;
      return !term || [names[a.repo] || 'General',refName(a),a.ref,a.title,a.branch,a.pr && '#' + a.pr,a.state].join(' ').toLowerCase().includes(term);
    });
    for (const b of tabs.children) b.setAttribute('aria-pressed',String(b.value === kind));
    trail.hidden = !parent;
    trail.replaceChildren();
    if (parent) {
      const previous = board.area(parent.parent_id);
      trail.append(small('Parent context',() => drill(previous),'back'),button(board.name(parent.id),() => selectArea(parent),'repo','context'));
    }
    const rows = matches.slice(0,limit).map(a => {
      const root = a.kind === 'general' || a.kind === 'repo';
      const title = root ? board.name(a.id) : refName(a);
      const parts = [!root && names[a.repo],a.state,a.branch,a.pr && '#' + a.pr,a.title];
      const info = [...new Set(parts.filter(p => p && p !== title))].join(' · ');
      const label = el('span','grow',span(title,'clip'),span(info,'clip hint'));
      const b = button('',() => selectArea(a),a.kind,'choice');
      b.title = [a.ref,info].join(' ');
      b.append(label,a.unread ? span(a.unread + ' unread','tag') : '',span(a.count,'mono'));
      const drillDown = children.has(a.id) && small('Browse ' + title,() => drill(a),'next');
      return el('div','result',b,drillDown);
    });
    if (!matches.length) rows.push(empty('No matching contexts','Try another name or repository, or add a new context.',null,'search'));
    if (limit < matches.length) rows.push(button('Show more',() => { limit += 50; render(); },'down'));
    results.replaceChildren(...rows);
    const selected = board.data.repos.find(r => r.id === source.value);
    const label = selected?.source === 'cache' ? 'Cached refs' : selected?.source === 'github' ? 'GitHub' : 'Synced';
    const sync = selected ? (selected.last_sync ? ` · ${label} · ${date(selected.last_sync)}` : ' · Not synced yet') : '';
    details.textContent = matches.length + (matches.length === 1 ? ' context' : ' contexts') + ' · Counts show direct threads' + sync;
  }
  function selectArea(a) { d.close(); choose(a.id); }
  for (const [key,name] of Object.entries(groups)) {
    const tab = button(name,() => { kind = key; reset(); });
    tab.value = key;
    tabs.append(tab);
  }
  source.onchange = () => { parent = null; reset(); };
  search.oninput = reset;
  render();
  search.focus();
}

function addArea(board, choose, repo, kind, parent, term) {
  const names = repoNames(board);
  const source = select('Repository',names,repo || Object.keys(names)[0]);
  const defaultKind = parent?.kind === 'pr' ? 'merge' : parent?.kind === 'branch' ? 'pr' : 'branch';
  const type = select('Context type',{branch:'Branch',pr:'Pull request',merge:'Merge',issue:'Issue'},kind === 'all' ? defaultKind : kind);
  const ref = input('Reference','text',{required:true,spellcheck:false,value:term.trim()});
  const branch = input('Source branch','text',{spellcheck:false,value:parent?.kind === 'branch' ? parent.ref : parent?.branch || ''});
  const pr = input('PR number','number',{min:1,value:parent?.kind === 'pr' ? parent.ref : ''});
  const title = input('Context title','text',{maxLength:160});
  const base = input('Base branch','text',{spellcheck:false});
  const optional = el('div','stack');
  function render() {
    const label = {branch:'Branch name',pr:'PR number',merge:'Merge SHA',issue:'Issue number'}[type.value];
    ref.setAttribute('aria-label',label);
    ref.placeholder = {branch:'Full branch name',pr:'Number without #',merge:'40 lowercase hex characters',issue:'Number without #'}[type.value];
    ref.pattern = {branch:'.+',pr:'[1-9][0-9]*',merge:'[0-9a-f]{40}',issue:'[1-9][0-9]*'}[type.value];
    optional.replaceChildren(field(label,ref));
    if (type.value === 'pr' || type.value === 'merge') optional.append(field('Source branch (optional)',branch),field('Base branch (optional)',base));
    if (type.value === 'merge') optional.append(field('PR number (optional)',pr));
    optional.append(field('Title (optional)',title));
  }
  type.onchange = render;
  source.onchange = () => { branch.value = pr.value = ''; };
  render();
  const f = form('Add to Crew',async () => {
    const payload = {repo:source.value,kind:type.value,ref:ref.value.trim()};
    if (title.value.trim()) payload.title = title.value.trim();
    if (type.value === 'pr' || type.value === 'merge') {
      if (branch.value.trim()) payload.branch = branch.value.trim();
      if (base.value.trim()) payload.base = base.value.trim();
    }
    if (type.value === 'merge' && pr.value) payload.pr = Number(pr.value);
    const result = await api('areas',payload);
    if (!board.area(result.id)) board.data.areas.push(result);
    if (!d.open) return;
    d.close();
    choose(result);
  },hint('Link an existing Git reference to Crew. This doesn’t change the repository.'),field('Repository',source),field('Context type',type),optional);
  const d = dialog('New context',f);
  ref.focus();
}
