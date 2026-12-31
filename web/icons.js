// A single stroke grid, drawn at 20 units. No icon fonts or external sprites.
const paths = {
  inbox: 'M2 11l3-7h10l3 7v5H2z M2 11h5l1 2h4l1-2h5',
  ai: 'M5 5h10l2 2v9H3V7z M10 5V2M1 9v4m18-4v4M7 9v3m6-3v3',
  all: 'M2 3h13v10H7l-4 3v-3H2z M18 7v10h-1v2l-3-2H9',
  team: 'M5 8a2.5 2.5 0 1 0 0-5 2.5 2.5 0 1 0 0 5M1 16v-1q0-4 4-4t4 4v1z M14 8a2.5 2.5 0 1 0 0-5 2.5 2.5 0 1 0 0 5M12 11.5q6-2 6 4.5h-6',
  mine: 'M7 6a3 3 0 1 0 6 0 3 3 0 1 0-6 0M3 17a7 5 0 0 1 14 0z',
  following: 'M3 14h14l-2-3V8a5 5 0 0 0-10 0v3z M8 17q2 2 4 0M10 2v1',
  pinned: 'M10 2l8 8-3 1-3 3v3l-9-9h3l3-3z M7 13l-5 5',
  general:'M8 3L5 17m10-14-3 14M3 7h15M2 13h15',
  repo:'M4 16V5q0-2 2-2h10v10H6a2 2 0 1 0 0 4h10v-4 M8 3v5l2-1 2 1V3',
  branch:'M5 3v10m0 4a2 2 0 1 0 0-4 2 2 0 1 0 0 4M15 7a2 2 0 1 0 0-4 2 2 0 1 0 0 4M15 7q0 5-5 5t-4 2',
  pr:'M5 7a2 2 0 1 0 0-4 2 2 0 1 0 0 4M5 7v6m0 4a2 2 0 1 0 0-4 2 2 0 1 0 0 4M15 17a2 2 0 1 0 0-4 2 2 0 1 0 0 4M15 13V8q0-3-3-3h-2l2-2m-2 2 2 2',
  merge:'M5 7a2 2 0 1 0 0-4 2 2 0 1 0 0 4M5 7v6m0 4a2 2 0 1 0 0-4 2 2 0 1 0 0 4M15 17a2 2 0 1 0 0-4 2 2 0 1 0 0 4M5 7q0 4 5 4t5 2',
  question:'M10 18a8 8 0 1 0 0-16 8 8 0 1 0 0 16M7.5 8a2.5 2.5 0 1 1 4 2Q10 11 10 12m0 2v.3',
  note:'M4 2h12v11l-5 5H4z M11 18v-5h5M7 6h6M7 9h5',
  decision:'M10 1l9 9-9 9-9-9z M7 10l2 2 4-4',
  issue:'M10 18a8 8 0 1 0 0-16 8 8 0 1 0 0 16M10 8.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 1 0 0-3',
  job:'M3 4h3v3H3zM3 12h3v3H3z M9 5.5h8M9 13.5h8',
  handoff:'M2 7h12l-3-3m3 3-3 3M18 14H6l3-3m-3 3 3 3',
  work:'M2 6h16v11H2z M7 6V3h6v3M2 11h16',
  answers:'M4 2h12v16l-6-4-6 4z',
  warn:'M10 3l8 14H2z M10 8.5v3.5m0 2.3v.2', clock:'M10 18a8 8 0 1 0 0-16 8 8 0 1 0 0 16M10 5.5V10l3 2', play:'M6 4l10 6-10 6z',
  up:'M10 16V4M5 9l5-5 5 5', down:'M10 4v12M5 11l5 5 5-5',
  check:'M3 10l5 5L17 5', close:'M5 5l10 10M5 15L15 5',
  add:'M10 3v14M3 10h14', edit:'M16 11v6H3V4h6M7 13l1-4 8-8 3 3-8 8z',
  search:'M8 14a6 6 0 1 0 0-12 6 6 0 1 0 0 12m5-1 5 5',
  next:'M8 5l5 5-5 5', back:'M9 4l-6 6 6 6M3 10h14',
  settings:'M8.6 3h2.8l.4 2.1 1.5.9 2-.8 1.4 2.4-1.6 1.4v1.9l1.6 1.4-1.4 2.4-2-.8-1.5.9-.4 2.1H8.6l-.4-2.1-1.5-.9-2 .8-1.4-2.4 1.6-1.4V9L3.3 7.6l1.4-2.4 2 .8 1.5-.9z M10 12.2a2.2 2.2 0 1 0 0-4.4 2.2 2.2 0 1 0 0 4.4',
  link:'M8 7l3-3a4 4 0 0 1 6 6l-3 3M6 7l-3 3a4 4 0 0 0 6 6l3-3M7 13l6-6',
  outside:'M6 14L16 4H7m9 0v9', menu:'M2 5h16M2 10h16M2 15h16',
  filter:'M2 6h3m4 0h9M2 14h9m4 0h3M5 4h4v4H5zm6 8h4v4h-4z',
  more:'M4 10v.5m6-.5v.5m6-.5v.5', send:'M3 10l7-7 7 7M10 3v14',
  at:'M13 10a3 3 0 1 0-6 0 3 3 0 1 0 6 0V7v5q0 3 3 1c4-5-1-11-6-11a8 8 0 1 0 3 15',
};

export function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 20 20');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', paths[name]);
  if (name === 'more') path.setAttribute('stroke-width', '3');
  svg.append(path);
  return svg;
}
