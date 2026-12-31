// Scrub one-time links before requesting styles, fonts or application modules.
(() => {
  const invite = location.hash.startsWith('#invite=');
  const token = invite ? new URLSearchParams(location.hash.slice(1)).get('invite') : null;
  if (invite) history.replaceState(null, '', location.pathname);
  document.addEventListener('DOMContentLoaded', () => import('./main.js').then(m => m.start(token)), {once:true});
})();
