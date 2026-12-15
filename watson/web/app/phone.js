'use strict';
// The phone: the home screen first (the assistant as a living orb, the board of sessions, who waits), as on the
// workstation; the conversation, the screen and the notes a tab away.
// The house is far: every request made here is answered here (text, and voice when asked by voice), not at home.
const STATES = { IDLE: 'На связи', RECORDING: 'Слушает дома', FOLLOW_UP: 'Слушает дома', THINKING: 'Думает',
                 SPEAKING: 'Отвечает', CONFIRMING: 'Ждёт твоего слова', OFFLINE: 'Нет связи с домом' };
const STATUS = { working: 'работает', done: 'закончила', waiting_answer: 'ждёт ответа', waiting_permission: 'ждёт разрешения' };
const $ = (id) => document.getElementById(id);
const waits = (x) => x.status.startsWith('waiting');
const plain = (text) => String(text || '').replace(/\*\*|__|`/g, '').replace(/^#+\s*/gm, '').replace(/\s+/g, ' ').trim();  // one line of a list is not the place for markup
let snap = null, view = { kind: 'home' }, shown = null;  // shown: what is mounted in <main> now

// ---- the channel to the house, the voice, the button and hands-free: shared with the full screen (link.js) ------
const link = watsonLink({
  hint: $('hint'), hintClass: 'p-hint', mic: $('mic'), drop: $('drop'), wake: $('wake'), wakeText: $('wakeText'),
  houseState: () => (snap ? snap.state : null),
  files: () => attach.take(),
  onState(state) { if (snap) { snap.state = state || 'OFFLINE'; render(); } if (state) pumpRead(); },
  onSpoken(id) { if (again && id === again.id) { again.sent = true; againOver(); } },
  onFailed() { setAgain(null); },
  onQuiet() { againOver(); pumpRead(); },
  onPress() { hush(); },
  onAsked() { if (view.kind !== 'home') go({ kind: 'talk' }); },  // on the home screen the orb shows the answer
});
const { voice, handsFree, online, hint, say } = link;
const channel = () => link.channel();
const mic = $('mic');

// ---- say an answer again: the button under it ---------------------------------------------------------------------
// The house makes the sound once more and sends it down this channel; nothing is asked and nothing new is written.
let again = null, againIds = 0;  // again: {key: the id of the answer's first phrase, id, sent: all its sound has come}
function paintAgain(button) {
  const on = !!again && String(again.key) === button.dataset.key;
  button.classList.toggle('on', on);
  button.setAttribute('aria-label', on ? 'Остановить озвучку' : 'Озвучить сообщение');
  button.setAttribute('aria-pressed', String(on));
}
function setAgain(next) {
  again = next; document.querySelectorAll('.p-again').forEach(paintAgain); document.querySelectorAll('.p-read').forEach(paintRead);
  pumpRead();
}
function againOver() { if (again && again.sent && !voice.speaking) setAgain(null); }  // the last of it has sounded
function hush() {  // whatever the house has not made into sound yet is not wanted any more
  if (!again) return;
  link.send({ speak: '' });
  setAgain(null);
}
function sayAgain(key, text) {
  if (again && again.key === key) { hush(); voice.stop(); return; }
  voice.unlock();
  if (!online()) return hint('Нет связи с домом: не озвучил.', 'bad');
  voice.stop();
  const id = ++againIds;
  link.send({ speak: text.slice(0, 4000), id });
  hint('');
  setAgain({ key, id, sent: false });
}

// ---- read a tile aloud: the button on a tile that has a retelling written for the ear ----------------------------
// Sounds on this phone, the same way as an answer said again; but it never cuts the assistant short: while he thinks
// or speaks, or this phone still plays something, the tile waits its turn. Pressed again, it is not read.
let readWaiting = null;  // {key, text}: a tile to read as soon as everyone is quiet
const houseBusy = () => !!snap && ['THINKING', 'SPEAKING', 'CONFIRMING'].includes(snap.state);
function paintRead(button) {
  const key = button.dataset.key, now = !!again && again.key === key, waits = !!readWaiting && readWaiting.key === key;
  button.classList.toggle('on', now || waits);
  button.textContent = now ? 'Стоп' : waits ? 'Ждёт очереди' : 'Озвучить';
  button.setAttribute('aria-label', now ? 'Остановить чтение' : waits ? 'Отменить чтение' : 'Прочитать вслух');
  button.setAttribute('aria-pressed', String(now || waits));
}
function paintReads() { document.querySelectorAll('.p-read').forEach(paintRead); }
function pumpRead() {
  if (!readWaiting || again || houseBusy() || voice.speaking || !online()) return;
  const { key, text } = readWaiting;
  readWaiting = null;
  const id = ++againIds;
  link.send({ speak: text.slice(0, 4000), id });
  setAgain({ key, id, sent: false });
}
function readTile(id, text) {
  const key = 'tile:' + id;
  if (readWaiting && readWaiting.key === key) { readWaiting = null; paintReads(); return; }
  if (again && again.key === key) { hush(); voice.stop(); return; }
  voice.unlock();
  if (!online()) return hint('Нет связи с домом: не озвучил.', 'bad');
  hint('');
  readWaiting = { key, text };
  paintReads();
  pumpRead();
}
function readButton(id, text) {
  const button = el('button', { class: 'p-read', type: 'button', 'data-key': 'tile:' + id, onclick: () => readTile(id, text) });
  paintRead(button);
  return button;
}
function againButton(key, text) {
  const button = el('button', { class: 'p-again', type: 'button', 'data-key': String(key), onclick: () => sayAgain(key, text) });
  paintAgain(button);
  return button;
}

// ---- files attached to the next request: a photo, a screenshot, a document --------------------------------------
// Each goes up to the house as soon as it is picked; the request then names the files the house already holds.
const MAX_FILE = 25 * 1024 * 1024;
const attach = (() => {
  const tray = $('tray'), pick = $('pick');
  let items = [];  // {key, name, size, image, local: preview url, path, state: 'up' | 'ok' | 'bad', done: 0..1, xhr}
  let keys = 0;
  function draw() {
    tray.hidden = !items.length;
    tray.replaceChildren(...items.map((it) => {
      const drop = el('button', { class: 'x', type: 'button', 'aria-label': `Убрать ${it.name}`, onclick: () => remove(it) });
      const look = it.image && (it.local || it.remote) ? el('img', { src: it.local || it.remote, alt: '' }) : el('span', { class: 'ext' }, fileExt(it.name));
      const bar = el('i', { class: 'bar', style: `transform:scaleX(${it.state === 'up' ? it.done : 1})` });
      return el('div', { class: `p-chip ${it.state}`, title: it.name }, look,
        el('span', { class: 'name' }, it.state === 'bad' ? 'Не загрузился' : it.name), bar, drop);
    }));
    grow();
  }
  function remove(it) {
    if (it.xhr) it.xhr.abort();
    if (it.local) URL.revokeObjectURL(it.local);
    items = items.filter((x) => x !== it); draw();
  }
  function up(file) {
    // HEIC (an iPhone photo) is not drawn by most browsers: it shows as a file until the house sends back its JPEG
    const image = /^image\/(png|jpe?g|gif|webp)$/.test(file.type) || /\.(png|jpe?g|gif|webp)$/i.test(file.name);
    const it = { key: ++keys, name: file.name || 'файл', size: file.size, image, local: image ? URL.createObjectURL(file) : '', state: 'up', done: 0 };
    if (file.size > MAX_FILE) { hint(`«${it.name}» больше 25 МБ: такой не отправить.`, 'bad'); if (it.local) URL.revokeObjectURL(it.local); return; }
    if (items.length >= 10) { hint('Не больше десяти файлов за раз.', 'bad'); if (it.local) URL.revokeObjectURL(it.local); return; }
    items.push(it);
    const xhr = it.xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/phone/upload?name=' + encodeURIComponent(it.name));
    xhr.setRequestHeader('X-Watson-Upload', '1');
    xhr.setRequestHeader('Content-Type', file.type || 'application/octet-stream');
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) { it.done = e.loaded / e.total; const b = tray.querySelector(`.p-chip:nth-child(${items.indexOf(it) + 1}) .bar`); if (b) b.style.transform = `scaleX(${it.done})`; } };
    xhr.onload = () => {
      it.xhr = null;
      let got = {}; try { got = JSON.parse(xhr.responseText); } catch (e) { /* not ours */ }
      if (xhr.status === 401) return location.replace('/login');
      if (got.ok) { it.state = 'ok'; it.path = got.path; if (got.image && !it.local) { it.image = true; it.remote = got.url; } } else { it.state = 'bad'; hint(got.error || 'Файл не загрузился.', 'bad'); }
      draw();
    };
    xhr.onerror = () => { it.xhr = null; it.state = 'bad'; hint('Нет связи с домом: файл не загрузился.', 'bad'); draw(); };
    xhr.send(file);
  }
  function add(files) { for (const f of files) up(f); draw(); }
  $('attach').addEventListener('click', () => { pick.value = ''; pick.click(); });
  pick.addEventListener('change', () => add([...pick.files]));
  return {
    add,
    get busy() { return items.some((it) => it.state === 'up'); },
    get ready() { return items.some((it) => it.state === 'ok'); },
    take() {  // -> the paths of the files that are up, and the tray empties
      const paths = items.filter((it) => it.state === 'ok').map((it) => it.path);
      if (paths.length) { for (const it of items) { if (it.xhr) it.xhr.abort(); if (it.local) URL.revokeObjectURL(it.local); } items = []; draw(); }
      return paths;
    },
  };
})();

// ---- typing ------------------------------------------------------------------------------------------------------
const tell = $('tell'), send = $('send');
const voiced = () => localStorage.getItem('phone-voice') === 'on';
function grow() {
  tell.style.height = 'auto'; tell.style.height = Math.min(120, tell.scrollHeight) + 'px';
  send.hidden = !tell.value.trim() && !attach.ready; mic.hidden = !send.hidden;
}
tell.addEventListener('input', grow);
tell.addEventListener('paste', (e) => {  // a screenshot from the clipboard is an attachment, not text
  const files = [...(e.clipboardData ? e.clipboardData.files : [])];
  if (files.length) { e.preventDefault(); attach.add(files); }
});
function sendTyped() {
  const text = tell.value.trim();
  if (attach.busy) return hint('Файлы ещё загружаются: отправлю, когда дойдут. Нажми ещё раз через секунду.');
  if (!text && !attach.ready) return;
  voice.unlock();
  if (say(text, voiced(), attach.take())) { tell.value = ''; grow(); hint(''); if (view.kind !== 'home') go({ kind: 'talk' }); }
}
send.addEventListener('click', sendTyped);
tell.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !matchMedia('(pointer: coarse)').matches) { e.preventDefault(); sendTyped(); } });
$('stop').addEventListener('click', () => { hush(); voice.stop(); if (!link.send({ stop: true })) post('/api/stop', {}); });
$('yes').addEventListener('click', () => reply(snap && snap.question && snap.question.id, true));
$('no').addEventListener('click', () => reply(snap && snap.question && snap.question.id, false));
// The answer to one question: never to the one asked after it, which the house checks by the id.
async function reply(id, yes) {
  if (!id) return;
  try {
    const r = await fetch('/api/answer', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id, yes }) });
    const got = await r.json().catch(() => ({}));
    if (got.gone) hint('Этот вопрос уже закрыт.', 'bad');
    else if (!got.ok) hint('Дом не принял ответ: попробуй ещё раз.', 'bad');
  } catch (e) { hint('Нет связи с домом: ответ не ушёл.', 'bad'); }
}

// ---- the menu ------------------------------------------------------------------------------------------------------
const sheet = $('sheet');
function drawMenu() {
  $('soundToggle').textContent = voiced() ? 'Озвучивать ответы на текст: да' : 'Озвучивать ответы на текст: нет';
  $('pushToggle').textContent = pushSub ? 'Уведомления: да' : 'Уведомления: нет';
}
$('menu').addEventListener('click', (e) => { e.stopPropagation(); sheet.hidden = !sheet.hidden; $('menu').setAttribute('aria-expanded', String(!sheet.hidden)); drawMenu(); });
document.addEventListener('click', (e) => { if (!sheet.hidden && !sheet.contains(e.target)) sheet.hidden = true; });
$('soundToggle').addEventListener('click', () => { localStorage.setItem('phone-voice', voiced() ? 'off' : 'on'); voice.unlock(); drawMenu(); });
// ---- notifications: the house tells this phone what it would miss while the app is closed -------------------------
// Whether they are on is what the browser says (is there a subscription), not what was once written down here.
const pushOk = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window && window.isSecureContext;
let pushReg = null, pushSub = null, pushBusy = false;
async function pushKey() {  // the house's own key, as the bytes the browser wants
  const r = await fetch('/api/push/key');
  if (!r.ok) throw new Error('no key');
  return Uint8Array.from(atob((await r.json()).key.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
}
function sameKey(sub, key) {  // a subscription made for another key (the house lost its own) is of no use
  const had = sub.options && sub.options.applicationServerKey ? new Uint8Array(sub.options.applicationServerKey) : null;
  return !!had && had.length === key.length && had.every((b, i) => b === key[i]);
}
async function pushTell(sub, hello) {  // -> {ok, kept: the house holds the subscription, error: why not, in words}
  try {
    const r = await fetch('/api/push/subscribe', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(hello ? { ...sub.toJSON(), hello: true } : sub.toJSON()) });
    const got = await r.json().catch(() => ({}));
    return { ok: got.ok === true, kept: r.ok, error: got.error || 'Дом не принял подписку на уведомления.' };
  } catch (e) { return { ok: false, kept: false, error: 'Нет связи с домом: уведомления не включились.' }; }
}
async function pushOn() {
  if (!pushOk) return hint('Уведомления доступны только в установленном приложении по защищённому адресу (https).', 'bad');
  const may = await Notification.requestPermission();  // the first thing after the tap: some browsers ask only then
  if (may !== 'granted') {
    return hint(may === 'denied' ? 'Уведомления запрещены: разреши их этому сайту в настройках браузера и нажми ещё раз.'
      : 'Без разрешения уведомления не включить. Нажми ещё раз и разреши.', 'bad');
  }
  hint('Включаю уведомления…');
  try {
    pushReg = pushReg || await navigator.serviceWorker.register('/sw.js');
    await navigator.serviceWorker.ready;
    const key = await pushKey();
    let sub = await pushReg.pushManager.getSubscription();
    if (sub && !sameKey(sub, key)) { await sub.unsubscribe(); sub = null; }
    sub = sub || await pushReg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
    const told = await pushTell(sub, true);
    if (told.kept) pushSub = sub; else await sub.unsubscribe();
    hint(told.ok ? 'Уведомления включены: пробное уже отправлено.' : told.error, told.ok ? '' : 'bad');
  } catch (err) {
    hint(err && err.name === 'NotAllowedError' ? 'Уведомления запрещены: разреши их этому сайту в настройках браузера и нажми ещё раз.'
      : 'Уведомления не включились: браузер не смог подписаться. Проверь интернет на телефоне и попробуй ещё раз.', 'bad');
  }
}
async function pushOff() {
  const sub = pushSub;
  pushSub = null;
  await post('/api/push/unsubscribe', { endpoint: sub.endpoint });
  try { await sub.unsubscribe(); } catch (e) { /* the browser has dropped it already */ }
  hint('Уведомления выключены.');
}
$('pushToggle').addEventListener('click', async () => {
  if (pushBusy) return;
  pushBusy = true;
  try { await (pushSub ? pushOff() : pushOn()); } finally { pushBusy = false; drawMenu(); }
});
async function pushStart() {  // on every start: what the browser holds is sent again, the house may have forgotten it
  if (!pushOk) return;
  try {
    pushReg = await navigator.serviceWorker.register('/sw.js');
    let sub = await pushReg.pushManager.getSubscription();
    if (sub) {
      const key = await pushKey();
      if (!sameKey(sub, key)) {
        await sub.unsubscribe();
        sub = Notification.permission === 'granted' ? await pushReg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }) : null;
      }
    }
    pushSub = sub;
    drawMenu();
    if (sub) pushTell(sub, false);
  } catch (e) { /* no notifications this time; the button in the menu says why when asked */ }
  offerPush();
}

// ---- offering notifications: right after the phone is paired, and until they are on or the offer is put away -------
// On an iPhone a page gets notifications only as an app added to the home screen, and only over https; in Safari
// itself there is nothing to switch on, so the offer says how to get there instead.
const IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const INSTALLED = matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
const PAIRED = new URLSearchParams(location.search).has('paired');
if (PAIRED) history.replaceState(history.state, '', location.pathname + location.hash);
function offerPush() {
  const box = $('pushAsk'), say = (text, button) => { $('pushAskText').textContent = text; $('pushAskGo').hidden = !button; box.hidden = false; };
  box.hidden = true;
  let put = false; try { put = localStorage.getItem('phone-push-offer') === 'no'; } catch (e) { /* private mode */ }
  if (pushSub || (put && !PAIRED)) return;
  if (!window.isSecureContext) return say('Уведомления работают только по https-адресу. Открой Ватсона по адресу tailscale serve.', false);
  if (IOS && !INSTALLED) return say('Чтобы на iPhone приходили уведомления: «Поделиться» → «На экран Домой», затем открой Ватсона оттуда.', false);
  if (!pushOk || Notification.permission !== 'default') return;  // not here, or refused: the menu says why when asked
  say('Включи уведомления: ответ и остановки сессий придут, даже когда экран погашен.', true);
}
$('pushAskGo').addEventListener('click', async () => { $('pushAsk').hidden = true; if (!pushBusy) { pushBusy = true; try { await pushOn(); } finally { pushBusy = false; drawMenu(); offerPush(); } } });
$('pushAskNo').addEventListener('click', () => { $('pushAsk').hidden = true; try { localStorage.setItem('phone-push-offer', 'no'); } catch (e) { /* fine */ } });

// A tap on a notification opens the app right at what it is about: #ask=<id> the question with its buttons,
// #said=<entry> that answer in the conversation, #session=<name> the session's window, #news what happened meanwhile.
// It comes as the address (the app was closed) or as a word from the app's worker (the app was open already).
function openFrom(url) {
  const hash = (/#.*/.exec(url || '') || [''])[0];
  if (location.hash) history.replaceState(history.state, '', location.pathname);  // the address is not a way back here
  let m;
  if ((m = /^#session=([^&]+)/.exec(hash))) return go({ kind: 'session', name: decodeURIComponent(m[1]) });
  if ((m = /^#ask=(\d+)/.exec(hash))) return go({ kind: 'ask', id: Number(m[1]) });
  if ((m = /^#said=(\d+)/.exec(hash))) return go({ kind: 'talk', at: Number(m[1]) });
  if (hash === '#news') return go({ kind: 'news' });
  return go({ kind: 'home' });
}
if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('message', (e) => { if (e.data && e.data.open) openFrom(e.data.open); });
window.addEventListener('hashchange', () => { if (location.hash.length > 1) openFrom(location.hash); });
let sure = false;
$('signout').addEventListener('click', async () => {
  if (!sure) { sure = true; $('signout').textContent = 'Точно отвязать? Нажми ещё раз'; setTimeout(() => { sure = false; $('signout').textContent = 'Отвязать это устройство'; }, 4000); return; }
  await post('/api/signout', {}); location.replace('/login');
});

// ---- pictures full screen -----------------------------------------------------------------------------------------
function look(src, name) {
  $('viewerImg').src = src; $('viewerImg').alt = name || '';
  const save = $('viewerSave');
  save.href = src + (src.includes('?') ? '&' : '?') + 'download=1'; save.setAttribute('download', name || '');
  $('viewer').hidden = false;
}
function unlook() { $('viewer').hidden = true; $('viewerImg').removeAttribute('src'); }
$('viewerClose').addEventListener('click', unlook);
$('viewer').addEventListener('click', (e) => { if (e.target === $('viewer') || e.target === $('viewerImg')) unlook(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !$('viewer').hidden) unlook(); });

// Code in the feed gets a button to copy it: on a phone selecting a long block by finger is a torment.
function copyable(node) {
  for (const pre of node.querySelectorAll('pre.code')) {
    if (pre.parentElement && pre.parentElement.classList.contains('p-code')) continue;
    const button = el('button', { class: 'p-copy', type: 'button', 'aria-label': 'Скопировать' }, 'Копировать');
    button.addEventListener('click', async () => {
      try { await navigator.clipboard.writeText(pre.textContent); button.textContent = 'Скопировано'; }
      catch (e) { button.textContent = 'Не вышло'; }
      setTimeout(() => { button.textContent = 'Копировать'; }, 1500);
    });
    const box = el('div', { class: 'p-code' });
    pre.replaceWith(box); box.append(pre, button);
  }
  for (const img of node.querySelectorAll('img:not(.p-plain)')) {
    if (img.closest('a')) continue;
    img.addEventListener('click', () => look(img.src, img.alt));
  }
  return node;
}

// What the assistant put on the screen, as a card: fetched once per version, kept while it does not change.
const tiles = new Map();  // id -> {version, node}
function tileCard(id) {
  const t = snap && snap.board.find((x) => x.id === id);
  if (!t) return null;
  const had = tiles.get(id);
  if (had && had.version === t.version) return had.node;
  const body = el('div', { class: 'p-tile-body' }, el('div', { class: 'p-tile-wait' }, 'Загружаю…'));
  const head = el('header', {}, el('b', {}, t.title), el('small', {}, KIND_NAMES[t.kind] || ''));
  const node = el('section', { class: `p-tile k-${t.kind}` }, head, body);
  tiles.set(id, { version: t.version, node });
  fetch(`/api/board/${encodeURIComponent(id)}`).then((r) => (r.ok ? r.json() : null)).then((full) => {
    if (!full) { body.replaceChildren(el('div', { class: 'p-tile-wait' }, 'Уже убрано с экрана.')); return; }
    if (full.speech) head.append(readButton(id, full.speech));
    body.replaceChildren(copyable(el('div', {}, boardBody(full))));
  }).catch(() => body.replaceChildren(el('div', { class: 'p-tile-wait' }, 'Нет связи с домом: не загрузилось.')));
  return node;
}
const KIND_NAMES = { text: 'текст', code: 'код', table: 'таблица', chart: 'график', image: 'картинка', html: 'страница', file: 'файл' };

// The files under a request: "📎 <path>" lines, the files sent from this phone, kept at home under ui/uploads.
const MARK = '📎 ';
function sentFile(path) {
  const m = /\/ui\/uploads\/(\d{4}-\d{2}-\d{2})\/([^/]+)$/.exec(path);
  if (!m) return null;
  const name = m[2];
  return { name, url: `/api/uploads/${m[1]}/${encodeURIComponent(name)}`, image: /\.(png|jpe?g|gif|webp)$/i.test(name) };
}
function heardNode(text) {
  const lines = text.split('\n'), words = lines.filter((l) => !l.startsWith(MARK)).join('\n').trim();
  const files = lines.filter((l) => l.startsWith(MARK)).map((l) => sentFile(l.slice(MARK.length).trim())).filter(Boolean);
  const box = el('div', { class: 'p-heard' + (files.length && !words ? ' only-files' : '') });
  if (files.length) {
    box.append(el('div', { class: 'p-sent' }, ...files.map((f) => (f.image
      ? el('img', { src: f.url, alt: f.name, loading: 'lazy', onclick: () => look(f.url, f.name) })
      : el('a', { class: 'p-sentfile', href: f.url, target: '_blank', rel: 'noopener' }, el('span', { class: 'ext' }, fileExt(f.name)), el('span', {}, f.name))))));
  }
  if (words) box.append(el('div', { class: 'p-words' }, words));
  return box;
}

// ---- views: each is {node, update(snap), dispose()} ------------------------------------------------------------------
function talkView(at) {
  const node = el('div', { class: 'p-talk' });
  let last = '', target = at || 0;  // target: the entry a notification led here; brought into view once it is drawn
  return { node, title: 'Разговор', dispose() {}, update(s) {
    const tail = (s.entries.length ? s.entries[s.entries.length - 1].id : 0) + ':' + s.board.map((t) => t.id + t.version).join(',');
    if (tail === last) return;
    const main = $('main'), atEnd = last === '' || main.scrollHeight - main.scrollTop - main.clientHeight < 80;
    last = tail;
    const rows = s.entries.filter((e) => e.kind !== 'tool' && e.kind !== 'ask');
    const parts = [];
    let answer = null;  // the phrases of the answer being drawn: he speaks sentence by sentence, one bubble and one button for them all
    const close = () => {
      if (!answer) return;
      const said = md(answer.map((e) => e.text).join(' ')); said.classList.add('p-said');
      const box = copyable(said);
      box.dataset.from = answer[0].id; box.dataset.to = answer[answer.length - 1].id;
      parts.push(box);
      parts.push(againButton(answer[0].id, answer.map((e) => e.text).join(' ')));
      answer = null;
    };
    const shownAt = new Map();  // a tile shown twice is drawn where it was shown last
    rows.forEach((e, i) => { if (e.kind === 'shown' && e.tile) shownAt.set(e.tile, i); });
    rows.forEach((e, i) => {
      if (e.kind === 'said') { (answer = answer || []).push(e); return; }
      if (e.kind === 'shown') {
        if (shownAt.get(e.tile) !== i) return;
        const card = tileCard(e.tile);
        if (card) { close(); parts.push(card); }  // a tile shown in the middle of the answer: it goes after the words said before it
        return;
      }
      close();
      parts.push(e.kind === 'heard' ? heardNode(e.text) : el('div', { class: 'p-note ' + e.kind }, e.text));
    });
    close();
    node.replaceChildren(...(rows.length ? parts
      : [el('div', { class: 'p-empty' }, el('b', {}, 'Ватсон на связи'),
        el('span', {}, 'Нажми жёлтую кнопку, скажи и нажми ещё раз. Или напиши. Скрепкой — прикрепить фото, скриншот или файл. Ответ придёт сюда, дома он промолчит.'))]));
    const aim = target && [...node.children].find((n) => n.dataset.from && Number(n.dataset.from) <= target && target <= Number(n.dataset.to));
    if (aim) {
      target = 0;
      aim.classList.add('p-aim');
      requestAnimationFrame(() => aim.scrollIntoView({ block: 'center' }));
      setTimeout(() => aim.classList.remove('p-aim'), 2400);
    } else if (target && s.entries.length && s.entries[0].id > target) {
      target = 0;  // gone from the kept conversation: the end of it is the nearest
      main.scrollTop = main.scrollHeight;
    } else if (atEnd || target) main.scrollTop = main.scrollHeight;
  } };
}

// ---- a question with its buttons: where a notification of a question leads ---------------------------------------
const ENDED = { yes: 'Подтверждено', no: 'Отказано', timeout: 'Не дождался ответа', dropped: 'Вопрос снят' };
const hhmm = (sec) => new Date(sec * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
function queueList(queue) {
  if (!queue || !queue.length) return el('div', { hidden: '' });
  return el('div', { class: 'p-queue' }, el('h3', {}, `Ещё ждут ответа: ${queue.length}`),
    ...queue.map((q) => el('div', { class: 'p-queue-q' }, q.text)));
}
function askView(id) {
  const node = el('div', { class: 'p-askview' });
  let key = '';
  return { node, title: 'Подтверждение', dispose() {}, update(s) {
    const q = s.question && s.question.id === id ? s.question : null;
    const ended = (s.asked || []).find((x) => x.id === id);
    const k = JSON.stringify([q, ended && ended.how, s.state, s.question && s.question.id, s.queue]);
    if (k === key) return;
    key = k;
    if (q) {
      const ready = s.state === 'CONFIRMING';
      const yes = el('button', { class: 'btn primary', onclick: () => reply(id, true) }, q.strict ? 'Подтверждаю' : 'Да');
      const no = el('button', { class: 'btn', onclick: () => reply(id, false) }, 'Нет');
      yes.disabled = no.disabled = !ready;
      node.replaceChildren(el('section', { class: 'p-askcard' }, el('h2', {}, 'Ватсон ждёт подтверждения'),
        el('div', { class: 'q' }, q.text),
        el('div', { class: 'row' }, yes, no),
        el('div', { class: 'until' }, q.until ? `Ждёт до ${hhmm(q.until)}. Без ответа ничего не сделает и напишет об этом.` : 'Дома его слышно: можно ответить и голосом.')),
      queueList(s.queue));
      return;
    }
    const next = s.question ? el('button', { class: 'btn primary', onclick: () => go({ kind: 'ask', id: s.question.id }) }, 'Следующий вопрос')
      : el('button', { class: 'btn', onclick: () => go({ kind: 'talk' }) }, 'К разговору');
    node.replaceChildren(el('section', { class: 'p-askcard over' }, el('h2', {}, ended ? ENDED[ended.how] || 'Вопрос закрыт' : 'Этот вопрос уже закрыт'),
      el('div', { class: 'q' }, ended ? ended.text : 'Ответ на него больше не нужен.'),
      ...(ended && (ended.how === 'timeout' || ended.how === 'dropped') ? [el('div', { class: 'until' }, 'Ватсон этого не сделал. Если нужно — попроси снова.')] : []),
      el('div', { class: 'row' }, next)),
    queueList(s.queue));
  } };
}

// ---- what happened while the user was away: where the notification of the news leads ------------------------------
function newsView() {
  const node = el('div', { class: 'p-list' });
  let items = [], key = '';
  return { node, title: 'Пока тебя не было', dispose() {}, update(s) {
    const fresh = (s.news || []).filter((n) => !items.some((m) => m.key === n.key && m.seq === n.seq));
    items = [...items.filter((m) => !fresh.some((n) => n.key === m.key)), ...fresh];  // kept here after the house forgets them
    if (fresh.length) link.send({ news_seen: Math.max(...items.map((n) => n.seq)) });
    const k = items.map((n) => n.key + n.seq).join(',');
    if (k === key) return;
    key = k;
    const rows = items.slice().reverse().map((n) => {
      const x = n.session && s.sessions.find((y) => y.name === n.session);
      return el('button', { class: 'p-row' + (x ? ` st-${x.status}` + (waits(x) ? ' waits' : '') : ''), onclick: () => (n.session ? go({ kind: 'session', name: n.session }) : go({ kind: 'talk' })) },
        el('span', { class: 'dot' }), el('span', { class: 'ttl' }, x ? x.title || x.name : n.session || 'Ватсон'), el('span', { class: 'when' }, since(n.at * 1000)),
        el('span', { class: 'now' }, plain(n.text)));
    });
    node.replaceChildren(...(rows.length ? rows : [el('div', { class: 'p-empty', style: 'margin-top:30dvh' }, el('b', {}, 'Нового нет'),
      el('span', {}, 'Всё, что случилось, пока тебя не было, уже просмотрено.'))]));
  } };
}

function boardView() {
  const node = el('div', { class: 'p-board' });
  let key = '';
  return { node, title: 'Экран', dispose() {}, update(s) {
    const k = s.board.map((t) => t.id + ':' + t.version).join(',');
    if (k === key) return;
    key = k;
    const cards = s.board.map((t) => tileCard(t.id)).filter(Boolean);
    node.replaceChildren(...(cards.length ? cards : [el('div', { class: 'p-empty', style: 'margin-top:30dvh' }, el('b', {}, 'Экран пуст'),
      el('span', {}, 'Здесь будет то, что Ватсон показывает: таблицы, код, графики, картинки, файлы.'))]));
  } };
}

// The home screen: the home panel of the workstation (home.js) in one column — every project at once, whatever desk
// is in front at home; a question is answered on the orb's card, the whole conversation is a tap away.
function homeView() {
  const home = hmHome({
    everything: true, away: () => true,
    open: (x) => go({ kind: 'session', name: x.name }),
    answer: (yes) => { if (snap && snap.question) reply(snap.question.id, yes); },
    emptyHint: 'Попроси Ватсона открыть сессию в нужном проекте — она появится здесь.',
  });
  const words = home.node.querySelector('.hm-words');
  if (words) words.append(el('button', { class: 'link hm-to-talk', type: 'button', onclick: () => go({ kind: 'talk' }) }, 'Весь разговор'));
  const node = el('div', { class: 'hm-pane hm-on-phone' }, home.node);
  return { node, title: 'Ватсон', dispose() { home.dispose(); }, update(s) { home.update(s); } };
}

function sessionView(name) {
  const inside = dossier();
  const acts = el('div', { class: 'p-acts' });
  const feed = el('div', { class: 'feed' });
  const folded = el('details', { class: 'p-feed' }, el('summary', {}, 'Переписка сессии'), feed);
  const reply = el('textarea', { rows: '1', placeholder: 'Что передать сессии', 'aria-label': 'Что передать сессии' });
  const pass = () => {
    const text = reply.value.trim();
    if (text && say(`Передай сессии ${name} дословно: ${text}`, false)) { reply.value = ''; go({ kind: 'talk' }); }
  };
  const node = el('div', { class: 'p-sess' }, el('div', { class: 'dossier' }, inside.body), acts,
    el('div', { class: 'p-reply' }, reply, el('button', { class: 'btn', onclick: pass }, 'Передать')), inside.form, folded);
  let seen = '', key = '', actsKey = '';
  async function loadFeed() {
    if (!folded.open) return;
    try {
      const r = await fetch(`/api/session/${encodeURIComponent(name)}/feed`);
      if (!r.ok) return;
      const data = await r.json(), k = data.items.length + ':' + (data.items.length ? data.items[data.items.length - 1].text.length : 0);
      if (k === seen) return;
      seen = k;
      feed.replaceChildren(...(data.items.length ? feedNodes(data.items.slice(-40)) : [el('div', { class: 'empty' }, 'В этой сессии пока пусто.')]));
    } catch (e) { /* the next change tries again */ }
  }
  folded.addEventListener('toggle', loadFeed);
  return { node, title: name, dispose() { inside.dispose(); }, update(s) {
    const x = s.sessions.find((y) => y.name === name);
    if (!x) { node.replaceChildren(el('div', { class: 'p-empty', style: 'margin-top:30dvh' }, el('b', {}, 'Этой сессии больше нет'), el('span', {}, 'Она закрыта на домашней машине.'))); return; }
    $('title').textContent = x.title || x.name;
    inside.watch(x, s.rev);
    const ak = [x.term, x.status].join('|');
    if (ak !== actsKey) {
      actsKey = ak;
      const asks = x.status === 'waiting_permission' || x.status === 'waiting_answer';
      const open = x.term ? [el('button', { class: 'btn' + (asks ? ' primary' : ''), onclick: () => go({ kind: 'term', id: x.term, name }) },
        asks ? 'Ответить в её терминале' : 'Открыть её терминал')] : [];
      const lead = asks ? [el('div', { class: 'p-need' }, el('b', {}, x.status === 'waiting_permission' ? 'Сессия ждёт твоего разрешения' : 'Сессия ждёт твоего ответа'),
        el('span', {}, plain(x.now || x.reply || '')),
        el('small', {}, x.term ? 'Открой её терминал и ответь там: внизу есть кнопки 1, 2, 3, y, n.'
          : 'Ответить можно только в её окне на компьютере: отсюда до неё не дотянуться.'))] : [];
      acts.replaceChildren(...lead, ...open);
      acts.classList.toggle('lead', asks);
      if (asks) node.prepend(acts); else inside.body.parentNode.after(acts);
      acts.hidden = !lead.length && !open.length;
    }
    const k = x.status + x.updated_at;
    if (k !== key) { key = k; loadFeed(); }
  } };
}

const TERM_THEME = { background: '#0B0C12', foreground: '#DAD8E6', cursor: '#FFB454', cursorAccent: '#0B0C12', selectionBackground: 'rgba(124,196,255,.32)' };
const KEYS = [['Esc', '\x1b'], ['Tab', '\t'], ['Ctrl+C', '\x03'], ['↑', '\x1b[A'], ['↓', '\x1b[B'], ['←', '\x1b[D'], ['→', '\x1b[C'], ['Enter', '\r'], ['1', '1'], ['2', '2'], ['3', '3'], ['y', 'y'], ['n', 'n']];
function termView(id, name) {
  const screen = el('div', { class: 'term-screen' }), note = el('div', { class: 'term-note', hidden: '' });
  const box = el('div', { class: 'p-term' }, screen, note);
  const bytes = new TextEncoder();
  let sock = null, gone = false, disposed = false, timer = 0, tries = 0;
  const push = (data) => { if (sock && sock.readyState === 1) sock.send(data); };
  const keys = el('div', { class: 'p-keys' }, ...KEYS.map(([label, code]) => el('button', { onclick: () => { push(bytes.encode(code)); term.focus(); } }, label)));
  const node = el('div', { style: 'display:contents' }, box, keys);
  const term = new Terminal({ fontFamily: "'JetBrains Mono', ui-monospace, Menlo, monospace", fontSize: 12, lineHeight: 1.15, cursorBlink: true, scrollback: 0, theme: TERM_THEME });
  const fit = new FitAddon.FitAddon(); term.loadAddon(fit);
  const size = () => { try { fit.fit(); } catch (e) { return; } push(JSON.stringify({ resize: [term.cols, term.rows] })); };
  function connect() {
    if (disposed || gone) return;
    sock = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/term/${encodeURIComponent(id)}/ws`);
    sock.binaryType = 'arraybuffer';
    sock.onopen = () => { tries = 0; note.hidden = true; size(); };
    sock.onmessage = (e) => term.write(typeof e.data === 'string' ? e.data : new Uint8Array(e.data));
    sock.onclose = (e) => {
      if (disposed) return;
      note.hidden = false;
      if (e.code === 4404) { gone = true; note.textContent = 'Терминал завершён.'; return; }
      note.textContent = 'Связь пропала, подключаюсь снова…';
      timer = setTimeout(connect, Math.min(5000, 600 * ++tries));
    };
  }
  term.onData((text) => push(bytes.encode(text)));
  const watch = new ResizeObserver(() => { if (screen.clientWidth && screen.clientHeight) { if (!term.element) { term.open(screen); connect(); } size(); } });
  watch.observe(screen);
  return { node, title: name, term: true, update(s) { const x = s.sessions.find((y) => y.name === name); if (x) $('title').textContent = x.title || x.name; },
    dispose() { disposed = true; clearTimeout(timer); watch.disconnect(); if (sock) sock.close(); term.dispose(); } };
}

// The notes: the list, and a note opened from it as a view of its own (the back button returns to the list).
function notesListView() {
  const list = notesList({ phone: true, open: (id) => go({ kind: 'note', id }), selected: () => null });
  return { node: list.node, title: 'Заметки', dispose() {}, update(s) { list.update(s); } };
}
function noteView(id) {
  const editor = notesEditor(id, { phone: true, gone: () => {} });
  return { node: editor.node, title: 'Заметка', note: true, dispose() { editor.dispose(); }, update(s) { editor.update(s); } };
}

// ---- which view is on ---------------------------------------------------------------------------------------------
function make(v) {
  return v.kind === 'board' ? boardView() : v.kind === 'session' ? sessionView(v.name)
    : v.kind === 'term' ? termView(v.id, v.name) : v.kind === 'notes' ? notesListView() : v.kind === 'note' ? noteView(v.id) : v.kind === 'ask' ? askView(v.id)
    : v.kind === 'news' ? newsView() : v.kind === 'talk' ? talkView(v.at) : homeView();  // 'sessions' of an older page: the home screen has them
}
function go(next, fromHistory) {
  if (JSON.stringify(next) === JSON.stringify(view) && shown) return;
  view = next;
  if (!fromHistory) history.pushState(view, '');
  mountView();
}
function mountView() {
  if (shown) shown.dispose();
  shown = make(view);
  const main = $('main'), deep = !['home', 'sessions', 'talk', 'board', 'notes'].includes(view.kind);
  main.classList.toggle('term-on', !!shown.term);
  main.classList.toggle('note-on', !!shown.note);
  document.body.classList.toggle('in-term', !!shown.term);
  document.body.classList.toggle('in-note', !!shown.note);
  main.replaceChildren(shown.node);
  main.scrollTop = 0;
  $('back').hidden = !deep;
  $('title').textContent = shown.title;
  $('tabHome').setAttribute('aria-selected', String(['home', 'sessions', 'session', 'term', 'news'].includes(view.kind)));
  $('tabTalk').setAttribute('aria-selected', String(view.kind === 'talk'));
  $('tabBoard').setAttribute('aria-selected', String(view.kind === 'board'));
  $('tabNotes').setAttribute('aria-selected', String(['notes', 'note'].includes(view.kind)));
  if (snap) render();  // the bar below depends on the view too
}
window.addEventListener('popstate', (e) => { view = e.state || { kind: 'home' }; mountView(); });
$('back').addEventListener('click', () => history.back());
$('tabTalk').addEventListener('click', () => go({ kind: 'talk' }));
$('tabHome').addEventListener('click', () => go({ kind: 'home' }));
$('tabNotes').addEventListener('click', () => go({ kind: 'notes' }));
$('tabBoard').addEventListener('click', () => { boardSeen = boardMark(); go({ kind: 'board' }); });
let boardSeen = null;  // the tiles there were when the screen tab was last looked at
const boardMark = () => (snap ? snap.board.map((t) => t.id + ':' + t.version).join(',') : '');

function render() {
  if (!snap) return;
  document.documentElement.dataset.state = snap.state;
  $('state').lastElementChild.textContent = STATES[snap.state] || snap.state;
  const waiting = snap.sessions.filter(waits).length, badge = $('badge');
  badge.hidden = !waiting; badge.textContent = String(waiting);
  if (boardSeen === null || view.kind === 'board') boardSeen = boardMark();
  const fresh = snap.board.filter((t) => !boardSeen.split(',').includes(t.id + ':' + t.version)).length;
  $('boardBadge').hidden = !fresh; $('boardBadge').textContent = String(fresh);
  const q = snap.question;
  $('ask').hidden = !q || view.kind === 'ask' || view.kind === 'home';  // the orb's card asks it there
  if (q) {
    const more = (snap.queue || []).length;
    $('askMore').hidden = !more; $('askMore').textContent = more ? `Ещё ждут ответа: ${more}` : '';
    $('askText').textContent = q.text.replace(/\s*(Скажи «подтверждаю»( или «нет»)?\.|Можно\?)\s*$/, '');
    $('yes').textContent = q.strict ? 'Подтверждаю' : 'Да';
    $('yes').disabled = $('no').disabled = snap.state !== 'CONFIRMING';
  }
  const busy = !['IDLE', 'OFFLINE'].includes(snap.state) || voice.speaking;  // whatever it is doing, it can be stopped
  $('stop').hidden = !busy || !!tell.value.trim();
  if (snap.state === 'THINKING' && $('hint').textContent === 'Распознаю…') hint('');
  if (shown) shown.update(snap);
}
let loadedBuild = null;
let stream = null, streamTries = 0;
function connect() {
  if (stream && stream.readyState !== EventSource.CLOSED) return;  // a retry and a return to the app may meet
  const source = stream = new EventSource('/api/events');
  source.onmessage = (e) => {
    snap = JSON.parse(e.data);
    if (link.state && online()) snap.state = link.state;  // the channel's state is the fresher one: the stream may lag behind
    render();
    if (snap.build && loadedBuild === null) loadedBuild = snap.build;
    else if (snap.build && snap.build !== loadedBuild && !tell.value && !link.holding && !handsFree.on && !window.notesBusy()) location.reload();
  };
  source.onopen = () => { streamTries = 0; };
  source.onerror = () => {
    if (snap && !online()) { snap.state = 'OFFLINE'; render(); }
    // Through the tunnel a house that is restarting answers 502, and on that the browser gives the stream up for
    // good instead of trying again: so try again by hand, until the house is back.
    if (source.readyState === EventSource.CLOSED) setTimeout(connect, Math.min(8000, 1000 * ++streamTries));
  };
}
// ---- the on-screen keyboard: the page is as tall as what is left above it, the composer stays on top of it ----------
// Android (interactive-widget=resizes-content) shrinks the page itself; iOS only covers it, so the height is taken
// from the visual viewport, and the tabs give their room while the keyboard is up.
if (window.visualViewport) {
  const vv = window.visualViewport;
  const tall = {};  // the tallest the page has been at each width: turned sideways is another phone
  const fit = () => {
    const w = Math.round(vv.width);
    tall[w] = Math.max(tall[w] || 0, vv.height);
    const kb = tall[w] - vv.height > 120;
    document.documentElement.style.setProperty('--app-h', vv.height + 'px');
    document.body.classList.toggle('kb', kb);
    if (kb && window.scrollY) window.scrollTo(0, 0);  // iOS pushes the whole page up: the page itself is already short
    const main = $('main');
    if (kb && view.kind === 'talk' && document.activeElement === tell) main.scrollTop = main.scrollHeight;
  };
  vv.addEventListener('resize', fit); vv.addEventListener('scroll', fit);
  window.addEventListener('orientationchange', () => setTimeout(fit, 300));
  fit();
}
history.replaceState(view, '');
mountView(); grow(); channel(); pushStart();
if (location.hash.length > 1) openFrom(location.hash);
if (!pushOk) offerPush();  // pushStart does it where notifications exist
fetch('/api/state').then((r) => (r.status === 401 ? location.replace('/login') : r.json())).then((first) => { if (first && !snap) { snap = first; render(); } }).catch(() => {});
if (document.readyState === 'complete') connect(); else window.addEventListener('load', () => setTimeout(connect, 0));
// Back to the app after the phone slept: the stream may have been given up meanwhile.
document.addEventListener('visibilitychange', () => { if (!document.hidden) { connect(); channel(); } });
