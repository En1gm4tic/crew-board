import {api, app, expectSeat, el, brand, input, field, form, hint, password, empty, button, errorText} from './ui.js';
import {Board} from './board.js';
import {connect} from './connect.js';

let board;
function login() {
  const id = input('Handle','text',{required:true,autocomplete:'username',autocapitalize:'none',spellcheck:false});
  const pass = password('Password',true);
  const signin = form('Sign in',async () => {
    await api('auth/login',{id:id.value.trim().toLowerCase(),password:pass.value});
    pass.value = '';
    await start();
  },brand(),el('h2','','Sign in'),hint(location.hash === '#pair' ? 'Sign in to connect your AI.' : 'Use the handle on your Crew invite.'),field('Handle',id),field('Password',pass));
  signin.append(hint('No account yet? Ask your board’s owner for an invitation.'));
  app.replaceChildren(el('main','gate',signin));
  id.focus();
}
function pairing() {
  if (location.hash !== '#pair' || !board) return;
  history.replaceState(null,'',location.pathname);
  connect(board);
}
function join(token) {
  const gate = el('main','gate');
  const check = form('Check invitation',async () => {
    const result = await api('auth/check',{token});
    const pass = password('New password');
    gate.replaceChildren(form('Join Crew',async () => {
      await api('auth/join',{token,password:pass.value});
      pass.value = '';
      await start();
    },brand(),el('h2','','Join as ' + result.name),hint('Use 12 to 128 characters. Your handle is @' + result.id + '.'),field('New password',pass)));
    pass.focus();
  },brand(),el('h2','','Crew invitation'),hint('Check which seat this invite is for before setting a password.'));
  check.append(button('Sign in instead',() => start(),null,'secondary'));
  gate.append(check);
  app.replaceChildren(gate);
}
function detach() {
  expectSeat('');
  board?.stop.abort();
  board = null;
  for (const d of document.querySelectorAll('dialog')) {
    d.close();
    d.remove();
  }
}
function signOut() {
  detach();
  login();
}
export async function start(token = null) {
  if (token !== null) return join(token);
  try {
    const data = await api('bootstrap');
    expectSeat(data.me.id);
    document.title = data.name;
    board = new Board(data);
    await board.mount();
    pairing();
  } catch (e) {
    if (e.status === 401) login();
    else app.replaceChildren(el('main','gate',el('div','',brand(),empty('Couldn’t open Crew',errorText(e),button('Try again',() => start(),null,'primary')))));
  }
}
addEventListener('hashchange',() => {
  if (location.hash.startsWith('#invite=')) {
    const token = new URLSearchParams(location.hash.slice(1)).get('invite');
    history.replaceState(null,'',location.pathname);
    detach();
    join(token);
  } else pairing();
});
addEventListener('signed-out',signOut);
