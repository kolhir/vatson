'use strict';
// The workstation shell: a status strip, a rail of sessions ordered by who needs the user, a stage of windows
// (tabs and splits) arranged by the server-side desk, and a command bar with the assistant's presence.
// The server pushes whole snapshots; this file turns each one into the screen.
const STATES = { IDLE: 'Жду имя', RECORDING: 'Слушаю', FOLLOW_UP: 'Слушаю без имени', THINKING: 'Думаю',
                 SPEAKING: 'Говорю', CONFIRMING: 'Жду твоего слова', OFFLINE: 'Нет связи' };
// Away from home the house's own ears are of no use here: what it does there is said as the phone says it.
const AWAY_STATES = { IDLE: 'На связи', RECORDING: 'Слушает дома', FOLLOW_UP: 'Слушает дома', OFFLINE: 'Нет связи с домом' };
const STATUS = { working: 'работает', done: 'закончила', waiting_answer: 'ждёт ответа', waiting_permission: 'ждёт разрешения' };
const FIXED = { home: 'Главная', talk: 'Разговор', log: 'Журнал', notes: 'Заметки' };
const WHO = { heard: 'ты', said: 'он', notice: '!' };
const $ = (id) => document.getElementById(id);
let snap = null;

const waits = (x) => x.status.startsWith('waiting');
const panelsOf = (node) => (!node ? [] : node.tabs ? node.tabs : node.children.flatMap(panelsOf));
const openPanel = (panel, near, side) => post('/api/desk/open', { panel, near, side });
const tell = (text) => (away ? Promise.resolve(talkHere(text)) : post('/api/say', { text }));
// A session is opened as a terminal with Claude Code in it: the real thing, where the user works himself. One that
// was started in a window of its own is moved here (closed there, continued here) once it has stopped; until then
// its window shows the conversation, and the terminal takes its place when the session stops.
const wanted = new Set();   // sessions the user asked to open while they were still busy
const moveSaid = {};        // session name -> {text, until}: what the last move answered
function refreshPanels() { if (snap) for (const p of mounted.values()) p.update(snap); }
async function adopt(name, force) {
  const say = (text, ms) => { moveSaid[name] = { text, until: Date.now() + ms }; refreshPanels(); setTimeout(refreshPanels, ms + 50); };
  say('Переношу в терминал…', 9000);
  try {
    const r = await fetch('/api/session/adopt', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, force: !!force }) });
    const got = await r.json();
    if (got.ok) delete moveSaid[name]; else say(got.error || 'Не получилось перенести.', 8000);
  } catch (e) { say('Нет связи с Ватсоном.', 5000); }
}
function openSession(x) {
  if (x.term) return openPanel('term:' + x.term);
  openPanel('session:' + x.name);
  if (!x.movable) return;
  if (x.status === 'done') adopt(x.name); else wanted.add(x.name);
}
async function newTerminal(body) {  // -> '' when it opened, or why it did not
  try {
    const r = await fetch('/api/term/new', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    const got = await r.json();
    return got.ok ? '' : got.error || 'Терминал не открылся.';
  } catch (e) { return 'Нет связи с Ватсоном.'; }
}
function panelTitle(id) {
  if (FIXED[id]) return FIXED[id];
  const at = id.indexOf(':'), kind = id.slice(0, at), name = id.slice(at + 1);
  if (kind === 'session') { const x = snap.sessions.find((s) => s.name === name); return x ? (x.title || x.name) : name; }
  if (kind === 'shown') { const t = snap.board.find((b) => b.id === name); return t ? t.title : name; }
  if (kind === 'term') {
    const inside = snap.sessions.find((x) => x.term === name);
    if (inside) return inside.title || inside.name;
    const t = (snap.terminals || []).find((x) => x.id === name); return t ? t.title : 'Терминал';
  }
  return name || id;
}
function byAttention(sessions) {  // who waits longest first, then who works, then the freshly finished
  const rank = (x) => (waits(x) ? 0 : x.status === 'working' ? 1 : 2);
  return [...sessions].sort((a, b) => rank(a) - rank(b) || (rank(a) === 0 ? a.updated_at - b.updated_at : b.updated_at - a.updated_at));
}
function replyBox(name) {
  const input = el('input', { type: 'text', placeholder: 'Что передать сессии', 'aria-label': `Что передать сессии ${name}`, 'data-draft': name });
  const go = async () => {
    const text = input.value.trim();
    if (text && await tell(`Передай сессии ${name} дословно: ${text}`)) input.value = '';
  };
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
  return el('div', { class: 'row' }, input, el('button', { class: 'btn', onclick: go }, 'Передать'));
}

// ---- panels: each is {node, update(snap), dispose()} -----------------------------------------------------
const mounted = new Map();

// The dossier beside a session's terminal or conversation: the frame (width, folding) around render.js's dossier().
// find(snap) -> the session's row, or nothing while no session lives in this window.
function withDossier(main, find) {
  main.classList.add('work-main');
  const inside = dossier();
  const aside = el('aside', { class: 'dossier', 'aria-label': 'Досье сессии' });
  const grip = el('div', { class: 'dos-grip', role: 'separator', 'aria-orientation': 'vertical', title: 'Потяни, чтобы изменить ширину досье' });
  const show = el('button', { class: 'dos-show', title: 'Показать досье сессии', onclick: () => setOpen(true) }, 'Досье');
  const node = el('div', { class: 'pane work' }, main, grip, aside, show);
  let open = localStorage.getItem('dossier') !== 'off', name = '';

  const setWidth = (w) => document.documentElement.style.setProperty('--dos-w', Math.round(w) + 'px');  // one width for every window
  setWidth(+localStorage.getItem('dossier-w') || 340);
  function setOpen(to) {
    open = to;
    localStorage.setItem('dossier', to ? 'on' : 'off');
    node.dataset.side = !name ? 'none' : open ? 'open' : 'closed';
    inside.active(open);
  }
  grip.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    grip.setPointerCapture(e.pointerId);
    const move = (m) => {
      const w = Math.max(240, Math.min(node.getBoundingClientRect().right - m.clientX, node.clientWidth - 280));
      setWidth(w); localStorage.setItem('dossier-w', String(Math.round(w)));
    };
    const stop = () => { grip.removeEventListener('pointermove', move); grip.removeEventListener('pointerup', stop); grip.removeEventListener('pointercancel', stop); };
    grip.addEventListener('pointermove', move); grip.addEventListener('pointerup', stop); grip.addEventListener('pointercancel', stop);
  });
  aside.append(el('button', { class: 'dos-hide', title: 'Свернуть досье', 'aria-label': 'Свернуть досье', onclick: () => setOpen(false) }, '⟩'), inside.body, inside.form);
  inside.active(open);
  const narrow = new ResizeObserver(() => node.classList.toggle('narrow', node.clientWidth > 0 && node.clientWidth < 640));
  narrow.observe(node);
  return { node, dispose() { inside.dispose(); narrow.disconnect(); }, update(s) {
    const x = find(s);
    name = x ? x.name : '';
    node.dataset.side = !name ? 'none' : open ? 'open' : 'closed';
    inside.watch(x, s.rev);
  } };
}

// The home panel (home.js): the assistant itself, the board of sessions and the blocks of the plan.
async function resumeSession(x) {
  const ok = await post('/api/session/new', { cwd: x.cwd, resume: x.id }, true);
  if (!ok) $('hint').textContent = 'Эту сессию отсюда не продолжить.';
}
function homePanel() {
  const home = hmHome({ open: openSession, resume: resumeSession, reply: replyBox, away: () => !!away,
    answer: (yes) => snap && snap.question && post('/api/answer', { yes, id: snap.question.id }) });
  const node = el('div', { class: 'pane hm-pane' }, home.node);
  return { node, dispose() { home.dispose(); }, update(s) { home.update(s); } };
}

// A request from the phone names its files on lines "📎 <path>": here they are links by name, not paths.
function withFiles(text) {
  const out = [];
  for (const line of text.split('\n')) {
    const m = /^📎 .*\/ui\/uploads\/(\d{4}-\d{2}-\d{2})\/([^/]+)$/.exec(line);
    if (m) out.push(' ', el('a', { class: 'sent-file', href: `/api/uploads/${m[1]}/${encodeURIComponent(m[2])}`, target: '_blank', rel: 'noopener' }, '📎 ' + m[2]));
    else out.push((out.length ? '\n' : '') + line);
  }
  return out;
}
function talkPanel() {
  const dialog = el('div', { class: 'dialog' });
  const node = el('div', { class: 'pane' }, dialog);
  let last = -1;
  return { node, dispose() {}, update(s) {
    const talk = s.entries.filter((e) => e.kind === 'heard' || e.kind === 'said' || e.kind === 'notice');
    const tail = talk.length ? talk[talk.length - 1].id : 0;
    if (tail === last) return;
    const atEnd = last === -1 || node.scrollHeight - node.scrollTop - node.clientHeight < 60;
    last = tail;
    // He speaks sentence by sentence; the phrases up to the user's next word are one answer, and the mark after the
    // last of them says the whole of it again, aloud at home.
    const again = (from, to) => {
      const text = talk.slice(from, to + 1).map((e) => e.text).join(' ').slice(0, 4000);
      const button = el('button', { class: 'again', type: 'button', title: 'Озвучить сообщение', 'aria-label': 'Озвучить сообщение', onclick: async () => {
        if (away) return sayHere(text, button);
        const ok = await post('/api/speak', { text }, true);
        button.classList.add(ok ? 'on' : 'bad');
        setTimeout(() => button.classList.remove('on', 'bad'), 1500);
      } });
      return button;
    };
    let from = 0;
    const rows = talk.map((e, i) => {
      if (e.kind !== 'said') return el('div', { class: 'by-' + e.kind }, el('span', { class: 'who' }, WHO[e.kind]), el('span', {}, ...withFiles(e.text)));
      if (i === 0 || talk[i - 1].kind !== 'said') from = i;
      const last = i === talk.length - 1 || talk[i + 1].kind !== 'said';
      return el('div', { class: 'by-said' }, el('span', { class: 'who' }, WHO.said), el('span', {}, e.text, ...(last ? [again(from, i)] : [])));
    });
    dialog.replaceChildren(...(talk.length ? rows
      : [el('div', { class: 'empty', style: 'display:block' }, 'Разговора ещё не было. Скажи «Ватсон» или напиши в строке внизу.')]));
    if (atEnd) node.scrollTop = node.scrollHeight;
  } };
}

function logPanel() {
  const log = el('div', { class: 'log' });
  const node = el('div', { class: 'pane' }, log);
  let last = -1;
  return { node, dispose() {}, update(s) {
    const rows = s.entries.filter((e) => e.kind !== 'heard' && e.kind !== 'said');
    const tail = rows.length ? rows[rows.length - 1].id : 0;
    if (tail === last) return;
    last = tail;
    log.replaceChildren(...(rows.length ? rows.slice().reverse().map((e) => el('div', { class: e.kind }, el('time', {}, e.at), el('span', {}, e.text)))
      : [el('div', { class: 'empty', style: 'display:block' }, 'Пока ничего: здесь появятся его действия, события сессий и причины вопросов.')]));
  } };
}

function sessionPanel(name) {
  const status = el('span');
  const where = el('span', { class: 'where' });
  const feed = el('div', { class: 'feed' }, el('div', { class: 'empty' }, 'Загружаю…'));
  const input = el('textarea', { rows: '2', placeholder: 'Что передать сессии', 'aria-label': `Что передать сессии ${name}` });
  let seen = '', known = '', pending = null, working = false, loading = false;
  const send = async () => {
    const text = input.value.trim();
    if (!text || !(await tell(`Передай сессии ${name} дословно: ${text}`))) return;
    input.value = '';
    pending = el('div', { class: 'did' }, 'Передаю через Ватсона…');
    feed.append(pending); feed.scrollTop = feed.scrollHeight;
  };
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } });
  const shell = el('button', { class: 'link', hidden: '', title: 'Открыть терминал в папке этой сессии', onclick: async () => {
    const x = snap && snap.sessions.find((s) => s.name === name);
    const why = x ? await newTerminal({ cwd: x.cwd, near: 'session:' + name, side: 'below' }) : '';
    if (why) shell.textContent = why;
  } }, 'Терминал в её папке');
  // a session started in a window of its own is continued in a terminal here: at once when it has stopped,
  // otherwise when it stops, or right now if the user insists (that cuts its current step short)
  let sure = false;
  const move = el('button', { class: 'link', hidden: '', onclick: () => {
    const x = snap && snap.sessions.find((s) => s.name === name);
    if (!x) return;
    if (x.term) return openPanel('term:' + x.term);
    if (x.status === 'done') return adopt(name);
    if (!sure) { sure = true; setTimeout(() => { sure = false; panel.update(snap); }, 5000); return panel.update(snap); }
    sure = false; wanted.delete(name);
    adopt(name, true);
  } });
  const said = el('div', { class: 'sess-said', hidden: '' });
  const main = el('div', { class: 'fill' }, el('div', { class: 'sess-head' }, status, where, move, shell), said, feed,
    el('div', { class: 'sess-foot' }, el('div', { class: 'row' }, input, el('button', { class: 'btn', onclick: send }, 'Передать')),
      el('div', { class: 'where' }, 'Уйдёт через Ватсона: он перешлёт дословно и скажет, когда сессия ответит. Enter — отправить, Shift+Enter — новая строка.')));
  const side = withDossier(main, (s) => s.sessions.find((y) => y.name === name));
  const panel = { node: side.node, dispose() { side.dispose(); }, busy: () => working || !!pending,
    async load() {
      if (loading) return;
      loading = true;
      try {
        const r = await fetch(`/api/session/${encodeURIComponent(name)}/feed`);
        if (!r.ok) throw new Error('feed');
        const data = await r.json();
        const key = data.items.length + ':' + (data.items.length ? data.items[data.items.length - 1].text.length : 0);
        if (key === seen) return;
        const atEnd = !seen || feed.scrollHeight - feed.scrollTop - feed.clientHeight < 60;
        seen = key; pending = null;
        feed.replaceChildren(...(data.items.length ? feedNodes(data.items) : [el('div', { class: 'empty' }, 'В этой сессии пока пусто.')]));
        if (atEnd) feed.scrollTop = feed.scrollHeight;
      } catch (e) {
        if (!seen) feed.replaceChildren(el('div', { class: 'empty' }, 'Не получилось прочитать сессию.'));
      } finally { loading = false; }
    },
    update(s) {
      side.update(s);
      const x = s.sessions.find((y) => y.name === name);
      if (!x) return;
      working = x.status === 'working';
      status.className = 'st-' + x.status;
      status.replaceChildren(STATUS[x.status] || x.status, ' · ', since(x.updated_at));
      shell.hidden = !s.terminals;
      if (wanted.has(name) && x.movable && x.status === 'done') { wanted.delete(name); adopt(name); }  // it has stopped: now it can move
      const told = moveSaid[name] && moveSaid[name].until > Date.now() ? moveSaid[name].text : '';
      move.hidden = !s.terminals || !(x.term || x.movable) || !!told;
      move.textContent = x.term ? 'Её терминал' : x.status === 'done' ? 'Открыть в терминале'
        : !sure ? 'Перенести сейчас' : x.status === 'working' ? 'Это оборвёт её текущий шаг. Перенести?' : 'Её вопрос закроется, она спросит заново. Перенести?';
      move.title = x.term ? 'Открыть терминал, в котором она работает' : 'Закрыть сессию в её окне и продолжить её в терминале на этом столе';
      const asks = x.status === 'waiting_permission';
      const why = told || (x.term ? (asks ? 'Ждёт разрешения: ответь в её терминале.' : '')
        : !s.terminals ? (asks ? 'Ждёт разрешения в своём окне: ответить на это отсюда нельзя.' : '')
        : !x.movable ? 'Эту сессию ведёт программа, терминала у неё нет: здесь её переписка.'
        : x.status === 'done' ? ''
        : x.status === 'working' ? (wanted.has(name) ? 'Она работает в своём окне. Терминал откроется здесь сам, как только она остановится.'
          : 'Она работает в своём окне: здесь её переписка. Терминал можно открыть, когда она остановится.')
        : 'Она ждёт тебя в своём окне: ответь там или перенеси её сюда.' + (wanted.has(name) ? ' Когда она закончит, терминал откроется здесь сам.' : ''));
      said.hidden = !why; said.textContent = why;
      where.textContent = x.name;
      const now = x.status + x.updated_at;
      if (now !== known) { known = now; panel.load(); }
    } };
  return panel;
}
setInterval(() => { for (const p of mounted.values()) if (p.busy && p.busy()) p.load(); }, 3000);

// A tile with a retelling written for the ear has a button that reads it aloud at home, after whatever is being said;
// pressed again, it stops. The house says which tile is read or waits (snap.reading), so every screen shows the same.
function readButton(id, speech) {
  const button = el('button', { class: 'btn read-tile', type: 'button', onclick: async () => {
    if (away) return sayHere(speech, button);
    button.disabled = true;
    if (!(await post(`/api/board/${encodeURIComponent(id)}/speak`, {}, true))) button.classList.add('bad');
    button.disabled = false;
  } });
  button.paint = (reading) => {
    if (away) {  // read here, not at home: what the house reads there is none of this screen's business
      const now = !!saying && saying.button === button;
      button.classList.toggle('on', now); button.classList.remove('bad');
      button.textContent = now ? 'Стоп' : 'Озвучить'; button.title = now ? 'Остановить чтение' : 'Прочитать вслух главное';
      button.setAttribute('aria-pressed', String(now));
      return;
    }
    const mine = !!reading && reading.id === id, now = mine && reading.now;
    button.classList.toggle('on', mine); button.classList.remove('bad');
    button.textContent = now ? 'Стоп' : mine ? 'Ждёт очереди · отменить' : 'Озвучить';
    button.title = now ? 'Остановить чтение' : mine ? 'Прочитаю, когда договорю' : 'Прочитать вслух главное';
    button.setAttribute('aria-pressed', String(mine));
  };
  return button;
}
function shownPanel(id) {
  const node = el('div', { class: 'pane' }, el('div', { class: 'empty' }, 'Загружаю…'));
  let seen = 0, button = null, reading = null;
  return { node, dispose() {}, paintRead() { if (button) button.paint(reading); }, update(s) {
    reading = s.reading;
    if (button) button.paint(reading);
    const tile = s.board.find((t) => t.id === id);
    if (!tile || tile.version === seen) return;
    seen = tile.version;
    fetch(`/api/board/${encodeURIComponent(id)}`).then((r) => (r.ok ? r.json() : Promise.reject(new Error('tile')))).then((full) => {
      if (full.version !== seen) return;
      button = full.speech ? readButton(id, full.speech) : null;
      if (button) button.paint(reading);
      node.classList.toggle('frame-host', full.kind === 'html');
      node.classList.toggle('has-bar', !!button);
      node.replaceChildren(...(button ? [el('div', { class: 'tile-bar' }, button)] : []), boardBody(full));
    }).catch(() => node.replaceChildren(el('div', { class: 'empty' }, 'Не получилось загрузить. Попроси показать ещё раз.')));
  } };
}

// A terminal lives in tmux on the machine; this is only a view of it, so closing the tab ends nothing.
const TERM_THEME = { background: '#0B0C12', foreground: '#DAD8E6', cursor: '#FFB454', cursorAccent: '#0B0C12', selectionBackground: 'rgba(124,196,255,.32)',
  black: '#1C1E29', red: '#FF8A80', green: '#8FD6A4', yellow: '#FFB454', blue: '#7CC4FF', magenta: '#C79BFF', cyan: '#6FE0D2', white: '#DAD8E6',
  brightBlack: '#6E7086', brightRed: '#FFA59C', brightGreen: '#A9E4BA', brightYellow: '#FFC987', brightBlue: '#A3D6FF', brightMagenta: '#D9B8FF', brightCyan: '#97EADF', brightWhite: '#FFFFFF' };
function termPanel(id) {
  const screen = el('div', { class: 'term-screen' });
  const note = el('div', { class: 'term-note', hidden: '' });
  const main = el('div', { class: 'term' }, screen, note);
  const side = withDossier(main, (s) => s.sessions.find((x) => x.term === id));  // a session lives here: its dossier beside it
  const node = side.node;
  if (!window.Terminal || !window.FitAddon) {
    main.replaceChildren(el('div', { class: 'empty', style: 'padding:14px 16px' }, 'Терминал не загрузился. Обнови страницу.'));
    return { node, update() {}, dispose() {} };
  }
  const term = new Terminal({ fontFamily: "'JetBrains Mono', ui-monospace, Menlo, Consolas, monospace", fontSize: 13, lineHeight: 1.15,
    cursorBlink: true, scrollback: 0, macOptionIsMeta: true, theme: TERM_THEME });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  const bytes = new TextEncoder();
  let ws = null, opened = false, gone = false, disposed = false, timer = 0, tries = 0, sent = '';
  const send = (data) => { if (ws && ws.readyState === 1) ws.send(data); };
  const size = (force) => {
    if (!opened || !screen.clientWidth || !screen.clientHeight) return;
    try { fit.fit(); } catch (e) { return; }
    const now = term.cols + 'x' + term.rows;
    if (now === sent && !force) return;
    sent = now;
    send(JSON.stringify({ resize: [term.cols, term.rows] }));
  };
  function connect() {
    if (disposed || gone) return;
    ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/term/${encodeURIComponent(id)}/ws`);
    ws.binaryType = 'arraybuffer';
    ws.onopen = () => { tries = 0; note.hidden = true; size(true); };
    ws.onmessage = (e) => term.write(typeof e.data === 'string' ? e.data : new Uint8Array(e.data));
    ws.onclose = (e) => {
      if (disposed) return;
      note.hidden = false;
      if (e.code === 4404) { gone = true; note.textContent = 'Терминал завершён.'; return; }
      note.textContent = 'Связь с терминалом пропала, подключаюсь снова…';
      timer = setTimeout(connect, Math.min(5000, 600 * ++tries));
    };
  }
  term.onData((text) => send(bytes.encode(text)));
  term.onBinary((text) => send(Uint8Array.from(text, (c) => c.charCodeAt(0))));
  term.attachCustomKeyEventHandler((e) => !(e.altKey && /^[1-9]$/.test(e.key)));  // Alt+digit stays the desk switch
  const watch = new ResizeObserver(() => {
    if (!screen.clientWidth || !screen.clientHeight) return;
    if (!opened) {
      opened = true;
      term.open(screen);
      connect();
      if (document.fonts) document.fonts.ready.then(() => size());  // cell size changes when the font arrives
    }
    size();
  });
  watch.observe(screen);
  return { node, update: side.update, focus: () => term.focus(),
    dispose() { disposed = true; clearTimeout(timer); watch.disconnect(); if (ws) ws.close(); term.dispose(); side.dispose(); } };
}

function makePanel(id) {
  const at = id.indexOf(':'), kind = at < 0 ? id : id.slice(0, at), name = id.slice(at + 1);
  if (kind === 'home') return homePanel();
  if (kind === 'talk') return talkPanel();
  if (kind === 'log') return logPanel();
  if (kind === 'notes') return notesPanel();
  if (kind === 'session') return sessionPanel(name);
  if (kind === 'shown') return shownPanel(name);
  if (kind === 'term') return termPanel(name);
  return { node: el('div', { class: 'pane' }, el('div', { class: 'empty' }, 'Такой панели пока нет.')), update() {}, dispose() {} };
}
function mount(id) {
  const panel = makePanel(id);
  mounted.set(id, panel);
  if (snap) panel.update(snap);
  return panel;
}
function unmount(id, panel) {
  panel.dispose();
  if (mounted.get(id) === panel) mounted.delete(id);
}

// ---- the stage as windows (dockview) ---------------------------------------------------------------------
// The server's desk is the truth about WHAT is open and roughly where; this host turns it into windows and
// hands back what the user rearranged by hand.
function dockHost(root) {
  root.classList.add('dockview-theme-abyss');
  let applying = false, quietUntil = 0, lastSent = '', lastDesk = '', activeDesk = null, timer = 0;
  const api = dockview.createDockview(root, {
    theme: dockview.themeAbyss,
    createComponent: (o) => {
      const panel = mount(o.id);
      return { element: panel.node, init() {}, dispose() { unmount(o.id, panel); } };
    },
  });
  const keepAlive = (id) => id.startsWith('shown:') || id.startsWith('term:');  // frames and terminals must not reload
  const options = (id) => ({ id, component: 'panel', title: panelTitle(id), renderer: keepAlive(id) ? 'always' : 'onlyWhenVisible' });
  const ours = () => Date.now() < quietUntil || applying;

  function fromDock() {
    const json = api.toJSON();
    if (!json.grid || !json.grid.root) return null;
    const walk = (node, dir) => {
      if (node.type === 'leaf') {
        const views = node.data.views || [];
        return views.length ? { tabs: views.slice(), active: node.data.activeView || views[0] } : null;
      }
      const kids = [], sizes = [];
      for (const child of node.data) {
        const got = walk(child, dir === 'row' ? 'col' : 'row');
        if (got) { kids.push(got); sizes.push(Math.max(1, child.size || 1)); }
      }
      if (!kids.length) return null;
      if (kids.length === 1) return kids[0];
      const total = sizes.reduce((a, b) => a + b, 0);
      return { split: dir, sizes: sizes.map((v) => Math.round(1000 * v / total) / 10), children: kids };
    };
    return walk(json.grid.root, json.grid.orientation === 'VERTICAL' ? 'col' : 'row');
  }
  function toDock(stage, width, height) {
    const top = stage.tabs ? { split: 'row', sizes: [100], children: [stage] } : stage;
    const panels = {};
    let group = 0;
    const walk = (node, w, h, along) => {
      if (node.tabs) {
        for (const id of node.tabs) { const o = options(id); panels[id] = { id, contentComponent: o.component, title: o.title, renderer: o.renderer }; }
        return { type: 'leaf', data: { views: node.tabs.slice(), activeView: node.active, id: String(++group) }, size: along };
      }
      const row = node.split === 'row';
      return { type: 'branch', size: along, data: node.children.map((child, i) => {
        const part = (row ? w : h) * node.sizes[i] / 100;
        return walk(child, row ? part : w, row ? h : part, part);
      }) };
    };
    const rootRow = top.split === 'row';
    return { grid: { root: walk(top, width, height, rootRow ? height : width), width, height, orientation: rootRow ? 'HORIZONTAL' : 'VERTICAL' },
             panels, activeGroup: '1' };
  }
  const shape = (node) => (!node ? '' : node.tabs ? `[${node.tabs.join(',')}]` : `${node.split}(${node.children.map(shape).join(' ')})`);

  function full(stage) {
    api.fromJSON(toDock(stage, Math.max(200, api.width), Math.max(200, api.height)));
  }
  function addNear(stage, id) {  // put a new panel where the desk says, relative to what is already on screen
    const have = (p) => !!api.getPanel(p);
    const find = (node, path) => {
      if (node.tabs) return node.tabs.includes(id) ? [...path, node] : null;
      for (const child of node.children) { const got = find(child, [...path, node]); if (got) return got; }
      return null;
    };
    const path = find(stage, []);
    const leaf = path[path.length - 1];
    const sibling = leaf.tabs.find((p) => p !== id && have(p));
    if (sibling) return api.addPanel({ ...options(id), position: { referencePanel: sibling, direction: 'within' } });
    for (let depth = path.length - 2; depth >= 0; depth--) {
      const parent = path[depth], at = parent.children.indexOf(path[depth + 1]);
      for (const [index, before] of [[at - 1, true], [at + 1, false]]) {
        const anchor = index >= 0 && index < parent.children.length ? panelsOf(parent.children[index]).find(have) : null;
        if (!anchor) continue;
        const direction = parent.split === 'row' ? (before ? 'right' : 'left') : (before ? 'below' : 'above');
        return api.addPanel({ ...options(id), position: { referencePanel: anchor, direction } });
      }
    }
    return api.addPanel(options(id));
  }
  function reconcile(stage) {
    const wanted = panelsOf(stage);
    for (const panel of [...api.panels]) if (!wanted.includes(panel.id)) panel.api.close();
    if (!api.panels.length) return full(stage);
    for (const id of wanted) if (!api.getPanel(id)) addNear(stage, id);
    if (shape(fromDock()) !== shape(stage)) return full(stage);  // something moved: rebuild to the desk's word
    const front = (node) => {
      if (!node.tabs) return node.children.forEach(front);
      const panel = api.getPanel(node.active);
      if (panel && panel.group.activePanel !== panel) panel.api.setActive();
    };
    front(stage);
  }
  function save() {
    if (ours()) return;
    const stage = fromDock();
    const key = JSON.stringify(stage);
    if (!stage || key === lastSent) return;
    lastSent = key;
    post('/api/desk/stage', { stage });
  }
  const later = () => { clearTimeout(timer); timer = setTimeout(save, 450); };
  api.onDidLayoutChange(later);
  api.onDidActivePanelChange(later);
  api.onDidRemovePanel((panel) => { if (!ours()) post('/api/desk/close', { panel: panel.id }); });
  root.addEventListener('dblclick', (e) => {  // double click on a tab: the window takes the whole stage, and back
    if (!e.target.closest('.dv-tab') || !api.activePanel) return;
    api.activePanel.api.isMaximized() ? api.activePanel.api.exitMaximized() : api.activePanel.api.maximize();
  });

  return {
    sync(desk) {
      const key = desk.active + JSON.stringify(desk.stage);
      if (key === lastDesk) return;
      const switched = desk.active !== activeDesk;
      lastDesk = key; activeDesk = desk.active;
      applying = true;
      try {
        if (switched) full(desk.stage); else reconcile(desk.stage);
      } catch (e) {
        console.error(e);
        try { full(desk.stage); } catch (again) { console.error(again); }
      } finally { applying = false; quietUntil = Date.now() + 700; }
    },
    titles() {
      for (const panel of api.panels) { const title = panelTitle(panel.id); if (panel.title !== title) panel.api.setTitle(title); }
    },
  };
}

// ---- the stage on a narrow screen: one panel at a time ------------------------------------------------------
function stackHost(root) {
  root.classList.add('stack');
  const tabs = el('div', { class: 'stack-tabs', role: 'tablist' });
  const body = el('div', { class: 'stack-body' });
  root.append(tabs, body);
  let current = null, shown = null, panel = null, ids = [];
  const show = () => {
    if (shown !== current) {
      if (panel) unmount(shown, panel);
      shown = current;
      panel = current ? mount(current) : null;
      body.replaceChildren(...(panel ? [panel.node] : []));
    }
    tabs.replaceChildren(...ids.map((id) => el('button', { role: 'tab', 'aria-selected': String(id === current), onclick: () => { current = id; show(); } }, panelTitle(id))));
  };
  return {
    sync(desk) {
      const next = panelsOf(desk.stage);
      const fresh = next.find((id) => !ids.includes(id));  // something new was opened: look at it
      ids = next;
      if (fresh && shown !== null) current = fresh;
      if (!ids.includes(current)) current = ids[0] || null;
      show();
    },
    titles() { [...tabs.children].forEach((b, i) => { const t = panelTitle(ids[i]); if (b.textContent !== t) b.textContent = t; }); },
  };
}

// ---- status strip -----------------------------------------------------------------------------------------
let deskMode = 'tabs', deskKey = '';
function renderDesks(desk) {
  const key = JSON.stringify(desk.list) + desk.active + deskMode;
  if (key === deskKey) return;
  deskKey = key;
  const nav = $('desks');
  const mode = (m) => { deskMode = m; renderDesks(snap.desk); };
  const field = (placeholder, value, done) => {
    const input = el('input', { type: 'text', placeholder, 'aria-label': placeholder, value: value || '' });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') mode('tabs');
      if (e.key === 'Enter' && input.value.trim()) { done(input.value.trim()); deskMode = 'tabs'; deskKey = ''; }
    });
    input.addEventListener('blur', () => { if (deskMode !== 'tabs') mode('tabs'); });
    queueMicrotask(() => { input.focus(); input.select(); });
    return input;
  };
  const nodes = [];
  desk.list.forEach((d, i) => {
    const active = d.name === desk.active;
    if (active && deskMode === 'rename') return nodes.push(field('Название стола', d.title, (title) => post('/api/desk/rename', { name: d.name, title })));
    nodes.push(el('button', { 'aria-current': String(active), title: active ? 'Нажми ещё раз: переименовать или убрать стол' : `Alt+${i + 1}`,
      onclick: () => (active ? mode(deskMode === 'menu' ? 'tabs' : 'menu') : post('/api/desk/switch', { name: d.name })) }, d.title));
    if (active && deskMode === 'menu') {
      nodes.push(el('button', { onclick: () => mode('rename') }, 'Переименовать'));
      if (desk.list.length > 1) nodes.push(el('button', { onclick: () => mode('sure') }, 'Убрать стол'));
    }
    if (active && deskMode === 'sure') {
      nodes.push(el('button', { class: 'sure', onclick: () => { deskMode = 'tabs'; post('/api/desk/remove', { name: d.name }); } }, 'Точно убрать'),
                 el('button', { onclick: () => mode('tabs') }, 'Оставить'));
    }
  });
  nodes.push(deskMode === 'new' ? field('Название нового стола', '', (title) => post('/api/desk/new', { title }))
    : el('button', { title: 'Новый стол', 'aria-label': 'Новый стол', onclick: () => mode('new') }, '+'));
  nav.replaceChildren(...nodes);
}
// the size of the assistant's own conversation: it is compacted by itself, this only shows that it happens
function memoryNote(m) {
  if (!m) return [];
  if (m.compacting) return [' · ', el('b', { title: 'Claude сжимает разговор Ватсона, ответ чуть задержится' }, 'сжимаю память…')];
  if (m.tokens == null) return [];
  return [' · ', el('span', { title: 'Размер разговора Ватсона. Сжимается сам, в паузах и у предела' }, `память ${Math.round(m.tokens / 1000)}k`)];
}
function renderStrip(s) {
  const state = $('state');
  state.lastChild.textContent = (away && AWAY_STATES[s.state]) || STATES[s.state] || s.state;
  const waiting = s.sessions.filter(waits).length, working = s.sessions.filter((x) => x.status === 'working').length;
  const counts = $('counts');
  counts.replaceChildren(...(waiting ? [el('b', {}, `ждут ${waiting}`), ' · '] : []), `работают ${working}`, ...memoryNote(s.memory));
  renderDesks(s.desk);
  const needs = waiting + (s.question ? 1 : 0);
  document.title = (needs ? `(${needs}) ` : '') + 'Ватсон';
}
function tick() { $('clock').textContent = new Date().toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' }); }
tick(); setInterval(tick, 10000);

// ---- session rail -----------------------------------------------------------------------------------------
const rail = (() => {
  const list = el('div', { class: 'list' });
  const form = newSessionForm();
  const toggle = el('button', { class: 'chip', 'aria-expanded': 'false', onclick: () => rail.newSession() }, 'Новая сессия');
  const fixed = Object.entries(FIXED).map(([id, title]) => [id, el('button', { onclick: () => openPanel(id) }, title)]);
  // terminals: a shell here, or ssh to a server
  const hostInput = el('input', { type: 'text', placeholder: 'user@server', list: 'sshHosts', 'aria-label': 'Сервер для ssh', autocomplete: 'off', spellcheck: 'false' });
  const hostList = el('datalist', { id: 'sshHosts' });
  const sshError = el('div', { class: 'form-error', hidden: '' });
  const fail = (why) => { sshError.textContent = why; sshError.hidden = !why; };
  const sshGo = async () => {
    const host = hostInput.value.trim();
    if (!host) return hostInput.focus();
    const why = await newTerminal({ host });
    fail(why);
    if (!why) { hostInput.value = ''; sshForm.hidden = true; sshToggle.setAttribute('aria-expanded', 'false'); }
  };
  hostInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') sshGo(); if (e.key === 'Escape') rail.ssh(false); });
  const sshForm = el('div', { class: 'ssh-form', hidden: '' }, el('div', { class: 'row' }, hostInput, hostList, el('button', { class: 'chip', onclick: sshGo }, 'Подключиться')), sshError);
  const shellNew = el('button', { title: 'Шелл на этой машине, в домашней папке', onclick: async () => { fail(await newTerminal({})); if (!sshError.hidden) sshForm.hidden = false; } }, 'Терминал');
  const sshToggle = el('button', { 'aria-expanded': 'false', title: 'Подключиться к серверу по ssh', onclick: () => rail.ssh() }, 'SSH');
  const termRow = el('div', { class: 'open-row always', hidden: '' }, shellNew, sshToggle);
  $('rail').append(list, el('div', { class: 'foot' }, el('div', { class: 'open-row' }, ...fixed.map(([, b]) => b)), termRow, sshForm, toggle, form));
  let key = '';
  return {
    async ssh(show) {
      sshForm.hidden = show === undefined ? !sshForm.hidden : !show;
      sshToggle.setAttribute('aria-expanded', String(!sshForm.hidden));
      if (sshForm.hidden) return;
      fail('');
      hostInput.focus();
      hostList.replaceChildren(...(await knownHosts()).map((h) => el('option', { value: h })));
    },
    newSession() {
      form.hidden = !form.hidden;
      toggle.setAttribute('aria-expanded', String(!form.hidden));
      if (!form.hidden) form.querySelector('input').focus();
    },
    render(s) {
      const open = new Set(panelsOf(s.desk.stage));
      for (const [id, button] of fixed) {
        button.classList.toggle('on', open.has(id));
        button.title = open.has(id) ? 'Уже на столе: нажми, чтобы показать' : 'Открыть на столе';
      }
      termRow.hidden = !s.terminals;
      const inUse = new Set(s.sessions.map((x) => x.term).filter(Boolean));
      const terms = (s.terminals || []).filter((t) => !inUse.has(t.id));  // a session's terminal is listed as the session
      const k = JSON.stringify([s.sessions.map((x) => [x.name, x.status, x.updated_at, x.title, x.now, x.term, open.has('session:' + x.name), open.has('term:' + x.term)]), terms.map((t) => [t.id, t.title, open.has('term:' + t.id)])]);
      if (k === key) return;
      key = k;
      const all = byAttention(s.sessions), nodes = [];
      const group = (title, rows, cls) => {
        if (!rows.length) return;
        nodes.push(el('div', { class: 'group' + (cls ? ' ' + cls : '') }, el('span', {}, title), el('span', {}, String(rows.length))));
        for (const x of rows) {
          nodes.push(el('button', { class: `srow st-${x.status}` + (waits(x) ? ' waits' : '') + (open.has('session:' + x.name) || (x.term && open.has('term:' + x.term)) ? ' open' : ''),
            title: `${x.name}, ${tilde(x.cwd)}` + (x.term ? '. Работает в терминале на этом экране' : ''), onclick: () => openSession(x) },
            el('span', { class: 'dot' }), el('span', { class: 'ttl' }, x.title || x.name), since(x.updated_at),
            el('span', { class: 'now' }, waits(x) ? (x.status === 'waiting_permission' ? (x.term ? 'Ждёт разрешения: нажми и ответь в её терминале' : 'Ждёт разрешения в своём окне') : x.now || 'Ждёт ответа')
              : x.now || (x.status === 'working' ? 'Работает' : tilde(x.cwd)))));
          nodes[nodes.length - 1].querySelector('[data-since]').className = 'since';
        }
      };
      group('Ждут тебя', all.filter(waits), 'waits');
      group('Работают', all.filter((x) => x.status === 'working'));
      group('Закончили', all.filter((x) => x.status === 'done'));
      if (!all.length) nodes.push(el('div', { class: 'empty', style: 'padding:12px 8px' }, 'Открытых сессий Claude Code нет.'));
      if (terms.length) nodes.push(el('div', { class: 'group' }, el('span', {}, 'Терминалы'), el('span', {}, String(terms.length))));
      for (const t of terms) {
        const kill = el('button', { class: 'kill', title: 'Завершить терминал и всё, что в нём запущено', 'aria-label': `Завершить терминал ${t.title}`, onclick: () => {
          if (kill.dataset.sure) return post('/api/term/kill', { id: t.id });
          kill.dataset.sure = '1'; kill.textContent = 'Завершить?';
          setTimeout(() => { delete kill.dataset.sure; kill.textContent = '×'; }, 3000);
        } }, '×');
        nodes.push(el('div', { class: 'trow' + (open.has('term:' + t.id) ? ' open' : '') },
          el('button', { class: 'main', title: t.host ? 'ssh ' + t.host : tilde(t.cwd), onclick: () => openPanel('term:' + t.id) },
            el('span', { class: 'prompt' }, t.host ? '⇄' : '›'), el('span', { class: 'ttl' }, t.title), el('span', { class: 'now' }, t.host ? 'ssh' : tilde(t.cwd))), kill));
      }
      list.replaceChildren(...nodes);
    },
  };
})();

// ---- command bar: presence, the last phrase or the question, typing ---------------------------------------
function renderBar(s) {
  const said = $('said'), answer = $('answer');
  document.documentElement.toggleAttribute('data-asks', !!s.question);
  said.classList.toggle('speaking', s.state === 'SPEAKING');
  if (s.question) {
    const queue = s.queue || [], where = s.question.remote ? ' (спрошено на телефоне)' : '';
    said.replaceChildren(s.question.text.replace(/\s*(Скажи «подтверждаю»( или «нет»)?\.|Можно\?)\s*$/, '') + where,
      ...(queue.length ? [el('span', { class: 'queue', title: queue.map((q) => q.text).join('\n') },
        `Ещё ждут ответа: ${queue.length} — ${queue.map((q) => q.text).join('; ')}`)] : []));
    $('yes').textContent = s.question.strict ? 'Подтверждаю' : 'Да';
    $('yes').disabled = $('no').disabled = s.state !== 'CONFIRMING';
  } else {
    const phrases = s.entries.filter((e) => e.kind === 'said').slice(-2).map((e) => e.text).join(' ');
    said.textContent = phrases || (away ? 'Нажми микрофон и говори — или напиши справа. Ответ прозвучит здесь.' : 'Скажи «Ватсон» — или напиши справа.');
  }
  answer.hidden = !s.question;
}
const kickVoice = (() => {
  const canvas = $('voice'), g = canvas.getContext('2d');
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  let t = 0, level = 0, running = false;
  function frame() {
    const state = snap ? snap.state : 'OFFLINE';
    const target = state === 'SPEAKING' ? 1 : ['RECORDING', 'FOLLOW_UP', 'CONFIRMING'].includes(state) ? 0.3 : 0;
    level = still.matches ? 0 : level + (target - level) * 0.09;
    t += 1;
    const w = canvas.width, h = canvas.height, mid = h / 2, pad = 16;
    const color = getComputedStyle(document.documentElement).getPropertyValue('--presence').trim() || '#747991';
    g.clearRect(0, 0, w, h);
    g.lineCap = 'round'; g.lineJoin = 'round';
    g.strokeStyle = color;
    g.globalAlpha = state === 'IDLE' || state === 'OFFLINE' ? 0.5 : 1;
    g.lineWidth = 2.5 + (still.matches ? target : level) * 2;
    g.beginPath();
    for (let x = pad; x <= w - pad; x += 4) {
      const u = (x - pad) / (w - 2 * pad), envelope = Math.pow(Math.sin(Math.PI * u), 1.4);
      const wave = Math.sin(u * 13 + t * 0.12) * 0.55 + Math.sin(u * 29 - t * 0.2) * 0.3 + Math.sin(u * 53 + t * 0.31) * 0.15;
      const y = mid + wave * envelope * level * h * 0.4;
      if (x === pad) g.moveTo(x, y); else g.lineTo(x, y);
    }
    g.stroke();
    const thinking = state === 'THINKING' && !still.matches;
    if (thinking) {  // a glint running along the line
      const x = pad + ((t * 6) % (w - 2 * pad)), glow = g.createLinearGradient(x - 60, 0, x + 60, 0);
      glow.addColorStop(0, 'transparent'); glow.addColorStop(0.5, '#FFFFFF'); glow.addColorStop(1, 'transparent');
      g.strokeStyle = glow; g.globalAlpha = 0.9; g.lineWidth = 3;
      g.beginPath(); g.moveTo(Math.max(pad, x - 60), mid); g.lineTo(Math.min(w - pad, x + 60), mid); g.stroke();
    }
    g.globalAlpha = 1;
    running = thinking || (!still.matches && (target > 0 || level > 0.004));
    if (running) requestAnimationFrame(frame);
  }
  return () => { if (!running) { running = true; requestAnimationFrame(frame); } };
})();
$('tell').addEventListener('keydown', async (e) => {
  const text = e.target.value.trim();
  if (e.key === 'Enter' && text && await tell(text)) e.target.value = '';
});
// A button answers the question it shows, never the one asked after it: the house checks the id.
$('yes').addEventListener('click', () => snap && snap.question && post('/api/answer', { yes: true, id: snap.question.id }));
$('no').addEventListener('click', () => snap && snap.question && post('/api/answer', { yes: false, id: snap.question.id }));
$('stop').addEventListener('click', () => {
  if (away) { hushHere(); away.voice.stop(); if (away.send({ stop: true })) return; }
  post('/api/stop', {});
});

// ---- away from home: this screen hears and speaks itself, over the phone's channel (link.js) -------------------
// A device paired from outside: the house is silent, everything asked here is answered here, aloud on this device.
let away = null, saying = null, sayingIds = 0;  // saying: {id, button, sent} — a text said again here
function talkHere(text) {  // a typed request: answered aloud here, as at home
  away.voice.unlock();
  return away.say(text, true);
}
function paintSaying() {
  document.querySelectorAll('.again').forEach((b) => b.classList.toggle('on', !!saying && saying.button === b));
  for (const panel of mounted.values()) if (panel.paintRead) panel.paintRead();
}
function hushHere() {  // whatever the house has not made into sound yet is not wanted any more
  if (!saying) return;
  away.send({ speak: '' });
  saying = null; paintSaying();
}
function sayHere(text, button) {
  if (saying && saying.button === button) { hushHere(); away.voice.stop(); return; }
  away.voice.unlock();
  if (!away.online()) return away.hint('Нет связи с домом: не озвучил.', 'bad');
  hushHere(); away.voice.stop();
  saying = { id: ++sayingIds, button, sent: false };
  away.send({ speak: text.slice(0, 4000), id: saying.id });
  paintSaying();
}
function sayingOver() { if (saying && saying.sent && !away.voice.speaking) { saying = null; paintSaying(); } }
async function goAway() {
  let where = null;
  try { where = await (await fetch('/api/where')).json(); } catch (e) { return; }
  if (!where || !where.away || away) return;
  away = watsonLink({
    hint: $('hint'), hintClass: 'talk-hint', mic: $('mic'), drop: $('drop'), wake: $('wake'), wakeText: $('wakeText'),
    houseState: () => (snap ? snap.state : null),
    onState(state) { if (state && snap && snap.state !== state) { snap.state = state; render(); } },
    onSpoken(id) { if (saying && saying.id === id) { saying.sent = true; sayingOver(); } },
    onFailed() { saying = null; paintSaying(); },
    onQuiet() { sayingOver(); },
    onPress() { hushHere(); },
  });
  document.documentElement.dataset.away = '';
  $('talk').hidden = false;
  $('tell').placeholder = 'Напиши Ватсону — ответ прозвучит здесь';
  away.channel();
  if (snap) render();
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && away) away.channel(); });

// ---- the phone: where to open the workstation from outside, the code that lets a device in, who is let in -------
(() => {
  const box = $('pairing'), body = $('pairBody');
  let ticking = 0;
  const close = () => { box.hidden = true; clearInterval(ticking); };
  async function draw(code) {
    let devices = [];
    try { devices = await (await fetch('/api/devices')).json(); } catch (e) { devices = []; }
    if (!Array.isArray(devices)) return body.replaceChildren(el('p', { class: 'where' }, 'Привязывать устройства можно только с домашнего экрана.'));
    const address = snap && snap.remote;
    const parts = [];
    if (!address) parts.push(el('p', {}, 'Адреса для входа снаружи пока нет. На этой машине нужен Tailscale и один раз команда ',
      el('code', {}, 'tailscale serve --bg ' + location.port), '. После этого перезапусти Ватсона.'));
    else parts.push(el('p', {}, 'Поставь Tailscale на телефон, войди в тот же аккаунт и открой в браузере:'), el('p', { class: 'pair-url' }, address),
      el('p', { class: 'where' }, 'Чтобы он стал приложением: в меню браузера выбери «На экран „Домой“» или «Установить».'));
    if (code) {
      const left = el('span', {}), until = Date.now() + code.seconds * 1000;
      const tick = () => { const s = Math.max(0, Math.round((until - Date.now()) / 1000)); left.textContent = s ? `Действует ещё ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : 'Код истёк.'; if (!s) clearInterval(ticking); };
      clearInterval(ticking); ticking = setInterval(tick, 1000); tick();
      parts.push(el('div', { class: 'pair-code', 'aria-label': 'Код для телефона' }, code.code.slice(0, 3) + ' ' + code.code.slice(3)), el('p', { class: 'where' }, left, '. Подходит одному устройству.'));
    } else parts.push(el('button', { class: 'btn primary', onclick: async () => {
      try { const got = await (await fetch('/api/devices/code', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })).json(); if (got.ok) draw(got); } catch (e) { /* stays as it was */ }
    } }, 'Показать код'));
    parts.push(el('h3', {}, 'Привязанные устройства'));
    parts.push(...(devices.length ? devices.map((d) => {
      const drop = el('button', { class: 'link', onclick: async () => {
        if (!drop.dataset.sure) { drop.dataset.sure = '1'; drop.textContent = 'Точно отвязать?'; return; }
        await post('/api/devices/forget', { id: d.id }); draw(code);
      } }, 'Отвязать');
      return el('div', { class: 'pair-dev' }, el('span', {}, d.label), el('span', { class: 'where' }, 'был ', since(d.seen * 1000, '', true)), drop);
    }) : [el('p', { class: 'where' }, 'Пока ни одного.')]));
    body.replaceChildren(...parts);
  }
  $('phone').addEventListener('click', () => { box.hidden = false; draw(null); });
  box.addEventListener('click', (e) => { if (e.target === box) close(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !box.hidden) close(); });
})();

// ---- notes: the panel is opened and told which note to show -------------------------------------------------------
function showNote(id) {
  const panel = mounted.get('notes');
  if (panel) panel.select(id, true); else ntWanted = id;
  openPanel('notes');
}
async function newNote() {
  const r = await ntPost('/api/notes/new', {});
  if (r.data.ok) showNote(r.data.note.id);
}

// ---- find and do: Ctrl+K ------------------------------------------------------------------------------------
let hostsCache = null;
async function knownHosts() {
  try { hostsCache = await (await fetch('/api/term/hosts')).json(); } catch (e) { hostsCache = hostsCache || []; }
  return hostsCache;
}
const palette = (() => {
  const box = $('palette'), input = $('paletteInput'), list = $('paletteList');
  let items = [], at = 0, noteHits = [], noteTimer = 0, noteAsk = 0;
  function findNotes() {  // the notes are searched on the server: there may be many
    clearTimeout(noteTimer);
    noteTimer = setTimeout(async () => {
      const ask = ++noteAsk;
      try {
        const got = await (await fetch(`/api/notes?q=${encodeURIComponent(input.value.trim())}&limit=${input.value.trim() ? 6 : 3}`)).json();
        if (ask === noteAsk && !box.hidden) { noteHits = got.items; draw(); }
      } catch (e) { /* the palette works without them */ }
    }, 120);
  }
  function commands() {
    const out = [];
    for (const x of byAttention(snap.sessions)) out.push({ label: x.title || x.name, hint: 'сессия · ' + (STATUS[x.status] || x.status), run: () => openSession(x) });
    for (const x of snap.sessions) if (x.term) out.push({ label: (x.title || x.name) + ': переписка', hint: 'лента сессии', run: () => openPanel('session:' + x.name) });
    for (const d of snap.desk.list) if (d.name !== snap.desk.active) out.push({ label: d.title, hint: 'стол', run: () => post('/api/desk/switch', { name: d.name }) });
    for (const [id, title] of Object.entries(FIXED)) out.push({ label: title, hint: 'панель', run: () => openPanel(id) });
    for (const t of snap.board) out.push({ label: t.title, hint: 'показано Ватсоном', run: () => openPanel('shown:' + t.id) });
    out.push({ label: 'Новая заметка', hint: 'заметки', run: () => newNote() });
    for (const n of noteHits) out.push({ label: n.title, hint: 'заметка' + (n.snippet ? ' · ' + n.snippet.slice(0, 60) : ''), run: () => showNote(n.id), found: true });
    out.push({ label: 'Новая сессия', hint: 'открыть проект в терминале', run: () => rail.newSession() });
    if (snap.terminals) {
      for (const t of snap.terminals) out.push({ label: t.title, hint: 'терминал' + (t.host ? ' · ssh' : ''), run: () => openPanel('term:' + t.id) });
      out.push({ label: 'Новый терминал', hint: 'шелл на этой машине', run: () => newTerminal({}) });
      for (const h of hostsCache || []) out.push({ label: 'SSH: ' + h, hint: 'подключиться к серверу', run: () => newTerminal({ host: h }) });
      out.push({ label: 'SSH к другому серверу', hint: 'ввести user@server', run: () => rail.ssh(true) });
    }
    out.push({ label: 'Стоп', hint: 'замолчать и бросить ответ', run: () => $('stop').click() });
    return out;
  }
  function draw() {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    items = snap ? commands().filter((c) => c.found || words.every((w) => (c.label + ' ' + c.hint).toLowerCase().includes(w))) : [];
    const text = input.value.trim();
    if (text) items.push({ label: `Сказать Ватсону: «${text}»`, hint: 'как голосом', run: () => tell(text) });
    at = Math.min(at, Math.max(0, items.length - 1));
    list.replaceChildren(...items.map((c, i) => el('button', { role: 'option', 'aria-selected': String(i === at), onclick: () => run(i) },
      el('span', {}, c.label), el('small', {}, c.hint))));
    const chosen = list.children[at];
    if (chosen) chosen.scrollIntoView({ block: 'nearest' });
  }
  function run(i) { const c = items[i]; close(); if (c) c.run(); }
  function open() { box.hidden = false; input.value = ''; at = 0; noteHits = []; draw(); findNotes(); input.focus(); if (snap && snap.terminals) knownHosts().then(() => { if (!box.hidden) draw(); }); }
  function close() { box.hidden = true; }
  input.addEventListener('input', () => { at = 0; draw(); findNotes(); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { at = Math.min(items.length - 1, at + 1); draw(); e.preventDefault(); }
    else if (e.key === 'ArrowUp') { at = Math.max(0, at - 1); draw(); e.preventDefault(); }
    else if (e.key === 'Enter') run(at);
    else if (e.key === 'Escape') close();
  });
  box.addEventListener('mousedown', (e) => { if (e.target === box) close(); });
  $('find').addEventListener('click', open);
  return { toggle: () => (box.hidden ? open() : close()) };
})();
document.addEventListener('keydown', (e) => {
  // in a terminal Ctrl+K belongs to the shell, in a note it makes a link
  const inTerminal = e.target.closest && (e.target.closest('.term') || e.target.closest('.nt-doc'));
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !inTerminal) { e.preventDefault(); palette.toggle(); }
  if (e.altKey && /^[1-9]$/.test(e.key) && snap && snap.desk.list[+e.key - 1]) { e.preventDefault(); post('/api/desk/switch', { name: snap.desk.list[+e.key - 1].name }); }
});

// ---- the loop --------------------------------------------------------------------------------------------
const narrow = matchMedia('(max-width: 860px)');
narrow.addEventListener('change', () => location.reload());  // the two stages are built differently
const host = narrow.matches || !window.dockview ? stackHost($('stage')) : dockHost($('stage'));
function render() {
  if (!snap) return;
  document.documentElement.dataset.state = snap.state;
  renderStrip(snap);
  rail.render(snap);
  renderBar(snap);
  host.sync(snap.desk);
  for (const panel of [...mounted.values()]) panel.update(snap);
  host.titles();
  notesWatch(snap, showNote);
  kickVoice();
}
// The page's files were edited while it was open: load them. Not in the middle of typing something that would be lost.
let loadedBuild = null;
function freshen(build) {
  if (!build) return;
  if (loadedBuild === null) { loadedBuild = build; return; }
  if (build === loadedBuild) return;
  const typing = [...document.querySelectorAll('input, textarea')].some((f) => f.value && !f.closest('.xterm') && !f.closest('.nt-editor') && f.type !== 'hidden');
  if (!typing && !window.notesBusy() && !(away && (away.holding || away.handsFree.on))) location.reload();
}
let stream = null, streamTries = 0;
function connect() {
  if (stream && stream.readyState !== EventSource.CLOSED) return;  // a retry and a return to the app may meet
  const source = stream = new EventSource('/api/events');
  source.onmessage = (e) => { snap = JSON.parse(e.data); render(); freshen(snap.build); };
  source.onopen = () => { streamTries = 0; };
  source.onerror = () => {
    if (snap) { snap.state = 'OFFLINE'; render(); }
    // Through the tunnel a house that is restarting answers 502, and on that the browser gives the stream up for
    // good instead of trying again: so try again by hand, until the house is back.
    if (source.readyState === EventSource.CLOSED) setTimeout(connect, Math.min(8000, 1000 * ++streamTries));
  };
}
fetch('/api/state').then((r) => r.json()).then((first) => { if (!snap) { snap = first; render(); } }).catch(() => {});
goAway();
// An event stream opened while the page is still loading keeps the browser's "loading" state forever.
if (document.readyState === 'complete') connect(); else window.addEventListener('load', () => setTimeout(connect, 0));
// Back to the app after the phone slept: the stream may have been given up meanwhile.
document.addEventListener('visibilitychange', () => { if (!document.hidden) connect(); });
