'use strict';
// The notes panel: a list of notes and an editor (Tiptap, vendor/tiptap.js) that writes as you type, without
// markdown on screen. Every save names the revision it was made on; when another window (or the assistant) saved
// first, the server answers with its version and the two are merged here block by block, so neither loses text.
// Dictation: the microphone of this device, the house's own Whisper, the text put where the cursor is.
// Used by the workstation (app.js: notesPanel) and the phone (phone.js: notesList / notesEditor).

const NT = {
  focusSeen: null,   // the last «bring this note up» from the assistant that was seen
  editors: new Set(),  // editors open on this page: for the reload guard and the remote changes
  version: null,
};
// Something not yet saved, or the user is writing right now: the page must not reload under him.
window.notesBusy = () => [...NT.editors].some((e) => e.busy());

function ntWhen(ms) {
  const d = new Date(ms), now = new Date();
  if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  const opts = { day: 'numeric', month: 'short' };
  if (d.getFullYear() !== now.getFullYear()) opts.year = 'numeric';
  return d.toLocaleDateString('ru-RU', opts).replace('.', '');
}
async function ntPost(path, body) {  // -> {status, data}; status 0 when the house did not answer
  try {
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    let data = {}; try { data = await r.json(); } catch (e) { /* empty */ }
    return { status: r.status, data };
  } catch (e) { return { status: 0, data: {} }; }
}
function ntToast(text, action) {
  let box = document.querySelector('.nt-toast');
  if (!box) { box = el('div', { class: 'nt-toast', role: 'status' }); document.body.append(box); }
  box.replaceChildren(el('span', {}, text), ...(action ? [el('button', { type: 'button', onclick: () => { box.hidden = true; action.run(); } }, action.label)] : []));
  box.hidden = false;
  clearTimeout(box._t); box._t = setTimeout(() => { box.hidden = true; }, action ? 7000 : 3500);
}
const NT_ICONS = {
  undo: 'M9 14 4 9l5-5M4 9h11a5 5 0 0 1 0 10h-3', redo: 'm15 14 5-5-5-5M20 9H9a5 5 0 0 0 0 10h3',
  bold: 'M7 5h6a3.5 3.5 0 0 1 0 7H7zM7 12h7a3.5 3.5 0 0 1 0 7H7z', italic: 'M14 5h-4M14 19h-4M15 5 9 19',
  strike: 'M5 12h14M16 7a4 3 0 0 0-4-2c-2.5 0-4 1.2-4 3 0 1.4 1 2.3 3 3M8 17c.8 1.3 2.3 2 4 2 2.6 0 4-1.3 4-3 0-.8-.3-1.5-1-2',
  code: 'm9 8-4 4 4 4M15 8l4 4-4 4', bullets: 'M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01',
  numbers: 'M10 6h10M10 12h10M10 18h10M4 5h1v4M4 9h2M4 15h2l-2 3h2', tasks: 'm4 6 1.5 1.5L8 5M4 16l1.5 1.5L8 15M11 6h9M11 16h9',
  quote: 'M6 17c-1.5 0-2-1.2-2-3 0-3 1.5-6 5-7M15 17c-1.5 0-2-1.2-2-3 0-3 1.5-6 5-7', block: 'M4 5h16v14H4zM8 10l-2 2 2 2M12 14h4',
  link: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1',
  image: 'M4 5h16v14H4zM4 16l5-5 4 4 2-2 5 5M15 9h.01', table: 'M4 5h16v14H4zM4 10h16M4 15h16M10 5v14',
  mic: 'M12 4a3 3 0 0 1 3 3v5a3 3 0 0 1-6 0V7a3 3 0 0 1 3-3zM6 11a6 6 0 0 0 12 0M12 17v3', pin: 'M9 4h6l-1 6 4 3v1H6v-1l4-3zM12 14v6',
  more: 'M6 12h.01M12 12h.01M18 12h.01', plus: 'M12 5v14M5 12h14', search: 'm20 20-4-4M11 18a7 7 0 1 1 0-14 7 7 0 0 1 0 14z',
  back: 'm15 6-6 6 6 6', trash: 'M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12', edit: 'M4 20h4L19 9l-4-4L4 16zM13 7l4 4',
};
function ntIcon(name) {
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg'), path = document.createElementNS(ns, 'path');
  svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('aria-hidden', 'true');
  path.setAttribute('d', NT_ICONS[name]); svg.append(path);
  return svg;
}

// ---- three-way merge of two versions of a note, block by block -------------------------------------------------------
function ntPairs(a, b) {  // the longest common subsequence of two lists of strings, as [i, j] pairs
  let s = 0; while (s < a.length && s < b.length && a[s] === b[s]) s++;
  let e = 0; while (e < a.length - s && e < b.length - s && a[a.length - 1 - e] === b[b.length - 1 - e]) e++;
  const pairs = []; for (let i = 0; i < s; i++) pairs.push([i, i]);
  const A = a.slice(s, a.length - e), B = b.slice(s, b.length - e), n = A.length, m = B.length;
  if (n && m && n * m <= 4e6) {
    const w = m + 1, dp = new Uint32Array((n + 1) * w);
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
      dp[i * w + j] = A[i] === B[j] ? dp[(i + 1) * w + j + 1] + 1 : Math.max(dp[(i + 1) * w + j], dp[i * w + j + 1]);
    let i = 0, j = 0;
    while (i < n && j < m) {
      if (A[i] === B[j]) { pairs.push([s + i, s + j]); i++; j++; } else if (dp[(i + 1) * w + j] >= dp[i * w + j + 1]) i++; else j++;
    }
  }
  for (let k = 0; k < e; k++) pairs.push([a.length - e + k, b.length - e + k]);
  return pairs;
}
function ntMerge(base, mine, theirs) {  // lists of blocks (as strings) -> the merged list; when both changed one place, both are kept
  const toM = new Map(ntPairs(base, mine)), toT = new Map(ntPairs(base, theirs));
  const same = (x, y) => x.length === y.length && x.every((v, i) => v === y[i]);
  const out = [];
  let b0 = 0, m0 = 0, t0 = 0;
  for (let i = 0; i <= base.length; i++) {
    const end = i === base.length;
    if (!end && !(toM.has(i) && toT.has(i))) continue;
    const mi = end ? mine.length : toM.get(i), ti = end ? theirs.length : toT.get(i);
    const B = base.slice(b0, i), M = mine.slice(m0, mi), T = theirs.slice(t0, ti);
    if (same(M, B)) out.push(...T);
    else if (same(T, B) || same(M, T)) out.push(...M);
    else { out.push(...T); for (const x of M) if (!T.includes(x)) out.push(x); }
    if (!end) out.push(mine[mi]);
    b0 = i + 1; m0 = mi + 1; t0 = ti + 1;
  }
  return out;
}

// ---- dictation: this device's microphone, pieces cut at the pauses, the house's Whisper -------------------------------
const ntDictation = (() => {
  let ctx = null, stream = null, node = null, source = null, on = null, lease = 0;
  let piece = [], pre = [], quietMs = 0, voiced = false, floor = 0.004, queue = Promise.resolve();
  const FRAME = 4096;
  function to16k(parts, from) {
    const total = parts.reduce((n, p) => n + p.length, 0), all = new Float32Array(total);
    let at = 0; for (const p of parts) { all.set(p, at); at += p.length; }
    const step = from / 16000, out = new Int16Array(Math.floor(total / step));
    for (let i = 0; i < out.length; i++) {
      const a = Math.floor(i * step), b = Math.min(total, Math.max(a + 1, Math.floor((i + 1) * step)));
      let sum = 0; for (let j = a; j < b; j++) sum += all[j];
      out[i] = Math.max(-1, Math.min(1, sum / (b - a))) * 32767;
    }
    return out;
  }
  function send(parts) {
    const sound = to16k(parts, ctx.sampleRate), target = on;
    if (sound.length < 8000 || !target) return;  // half a second: a cough, not a phrase
    target.state('busy');
    queue = queue.then(async () => {  // one after another: the text comes in the order it was said
      try {
        const r = await fetch('/api/notes/dictate', { method: 'POST', headers: { 'Content-Type': 'application/octet-stream', 'X-Watson-Upload': '1' }, body: sound.buffer });
        const got = await r.json();
        if (got.ok && got.text) target.text(got.text); else if (!got.ok) target.error(got.error || 'Не распознал.');
      } catch (e) { target.error('Нет связи с Ватсоном: этот кусок не распознан.'); }
      if (on === target) target.state('on');
    });
  }
  function frame(f) {
    let sum = 0; for (let i = 0; i < f.length; i++) sum += f[i] * f[i];
    const rms = Math.sqrt(sum / f.length), ms = (f.length / ctx.sampleRate) * 1000;
    if (on) on.level(Math.min(1, rms * 12));
    const loud = rms > Math.max(0.01, floor * 3);
    if (!loud) floor = floor * 0.95 + rms * 0.05;
    if (!voiced) {
      pre.push(f); if (pre.length > 4) pre.shift();  // a third of a second before the first loud frame: the start of the word
      if (loud) { voiced = true; piece = pre.slice(); pre = []; quietMs = 0; }
      return;
    }
    piece.push(f);
    quietMs = loud ? 0 : quietMs + ms;
    const length = piece.length * ms;
    if ((quietMs > 900 && length > 1200) || length > 28000) { send(piece); piece = []; voiced = false; quietMs = 0; }
  }
  async function start(target) {
    if (on) stop();
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { target.error('Микрофон доступен только по https или на этой машине.'); return false; }
    try {
      if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
      if (ctx.state === 'suspended') await ctx.resume();
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (e) { target.error('Нет доступа к микрофону.'); return false; }
    source = ctx.createMediaStreamSource(stream);
    node = ctx.createScriptProcessor(FRAME, 1, 1);
    node.onaudioprocess = (e) => frame(new Float32Array(e.inputBuffer.getChannelData(0)));
    const mute = ctx.createGain(); mute.gain.value = 0;
    source.connect(node); node.connect(mute); mute.connect(ctx.destination);
    on = target; piece = []; pre = []; voiced = false; quietMs = 0;
    const tell = () => ntPost('/api/notes/dictating', { on: true });  // the house does not take this for a word to it
    tell(); lease = setInterval(tell, 4000);
    target.state('on');
    return true;
  }
  function stop() {
    if (!on) return;
    const target = on;
    if (voiced && piece.length) send(piece);
    on = null; piece = []; voiced = false;
    clearInterval(lease); ntPost('/api/notes/dictating', { on: false });
    if (stream) stream.getTracks().forEach((t) => t.stop());
    if (node) node.disconnect(); if (source) source.disconnect();
    stream = node = source = null;
    queue.then(() => { if (!on) target.state('off'); });
    target.level(0);
  }
  window.addEventListener('pagehide', stop);
  return { start, stop, get target() { return on; } };
})();

// ---- the list ---------------------------------------------------------------------------------------------------------
function notesList(opts) {
  // opts: {open(id), selected() -> id, phone}
  const search = el('input', { class: 'nt-search', type: 'search', placeholder: 'Поиск по заметкам', 'aria-label': 'Поиск по заметкам' });
  const add = el('button', { class: 'nt-new', type: 'button', title: 'Новая заметка', 'aria-label': 'Новая заметка' }, ntIcon('plus'));
  const rows = el('div', { class: 'nt-rows', role: 'list' });
  const more = el('button', { class: 'nt-more', type: 'button', hidden: '' }, 'Показать ещё');
  const node = el('div', { class: 'nt-list' }, el('div', { class: 'nt-listhead' }, el('label', { class: 'nt-find' }, ntIcon('search'), search), add), rows, more);
  let items = [], total = 0, seen = null, timer = 0, asked = 0, renaming = null, menuFor = null;
  const PAGE = 60;

  async function load(keep) {
    const ask = ++asked, count = keep ? Math.max(PAGE, items.length) : PAGE;
    try {
      const got = await (await fetch(`/api/notes?q=${encodeURIComponent(search.value.trim())}&limit=${count}`)).json();
      if (ask !== asked) return;
      items = got.items; total = got.total; draw();
    } catch (e) { if (!items.length) rows.replaceChildren(el('div', { class: 'nt-empty' }, 'Нет связи с Ватсоном.')); }
  }
  async function loadMore() {
    try {
      const got = await (await fetch(`/api/notes?q=${encodeURIComponent(search.value.trim())}&offset=${items.length}&limit=${PAGE}`)).json();
      items = items.concat(got.items.filter((x) => !items.some((y) => y.id === x.id))); total = got.total; draw();
    } catch (e) { /* the next change of the notes loads again */ }
  }
  function row(x) {
    const current = opts.selected && opts.selected() === x.id;
    const title = renaming === x.id
      ? el('input', { class: 'nt-rename', value: x.named ? x.title : '', placeholder: x.title, 'aria-label': 'Название заметки',
          onkeydown: (e) => { if (e.key === 'Enter') e.target.blur(); else if (e.key === 'Escape') { renaming = null; draw(); } },
          onblur: async (e) => { if (renaming !== x.id) return; renaming = null; await ntPost('/api/notes/rename', { id: x.id, title: e.target.value }); load(true); },
          onclick: (e) => e.stopPropagation() })
      : el('b', {}, x.title);
    const actions = el('div', { class: 'nt-acts' + (menuFor === x.id ? ' open' : '') },
      el('button', { type: 'button', title: x.pinned ? 'Открепить' : 'Закрепить', 'aria-label': x.pinned ? 'Открепить' : 'Закрепить', class: x.pinned ? 'on' : '',
        onclick: (e) => { e.stopPropagation(); menuFor = null; ntPost('/api/notes/pin', { id: x.id, pinned: !x.pinned }).then(() => load(true)); } }, ntIcon('pin')),
      el('button', { type: 'button', title: 'Переименовать', 'aria-label': 'Переименовать',
        onclick: (e) => { e.stopPropagation(); menuFor = null; renaming = x.id; draw(); const f = rows.querySelector('.nt-rename'); if (f) { f.focus(); f.select(); } } }, ntIcon('edit')),
      el('button', { type: 'button', title: 'Удалить', 'aria-label': 'Удалить', class: 'bad',
        onclick: async (e) => { e.stopPropagation(); menuFor = null; await remove(x); } }, ntIcon('trash')));
    const dots = el('button', { type: 'button', class: 'nt-dots', 'aria-label': 'Действия с заметкой',
      onclick: (e) => { e.stopPropagation(); menuFor = menuFor === x.id ? null : x.id; draw(); } }, ntIcon('more'));
    return el('div', { class: 'nt-row' + (current ? ' on' : ''), role: 'listitem', tabindex: '0', 'data-id': x.id,
      onclick: () => { if (renaming !== x.id) opts.open(x.id); },
      onkeydown: (e) => { if (e.key === 'Enter' && e.target === e.currentTarget) opts.open(x.id); } },
      el('div', { class: 'nt-rowtop' }, ...(x.pinned ? [el('i', { class: 'nt-pinned', title: 'Закреплена' }, ntIcon('pin'))] : []), title),
      el('div', { class: 'nt-rowsub' }, el('time', {}, ntWhen(x.updated)), el('span', {}, x.snippet || 'Пусто')),
      actions, dots);
  }
  async function remove(x) {
    const r = await ntPost('/api/notes/delete', { id: x.id });
    if (!r.data.ok) return ntToast('Не удалилось: нет связи с Ватсоном.');
    if (opts.removed) opts.removed(x.id);
    load(true);
    ntToast(`Заметка «${x.title}» удалена`, { label: 'Вернуть', run: async () => { await ntPost('/api/notes/restore', { id: x.id }); load(true); if (opts.open) opts.open(x.id); } });
  }
  function draw() {
    const pinned = items.filter((x) => x.pinned), rest = items.filter((x) => !x.pinned);
    const parts = [];
    if (pinned.length && rest.length) parts.push(el('div', { class: 'nt-group' }, 'Закреплённые'));
    parts.push(...pinned.map(row));
    if (pinned.length && rest.length) parts.push(el('div', { class: 'nt-group' }, 'Остальные'));
    parts.push(...rest.map(row));
    if (!items.length) parts.push(el('div', { class: 'nt-empty' }, search.value.trim()
      ? el('span', {}, 'Ничего не нашлось.') : el('span', {}, el('b', {}, 'Заметок пока нет'), el('br'), 'Нажми «+» или скажи Ватсону «запиши в заметку…».')));
    rows.replaceChildren(...parts);
    more.hidden = items.length >= total;
  }
  async function create() {
    const r = await ntPost('/api/notes/new', {});
    if (!r.data.ok) return ntToast('Заметка не создалась: нет связи с Ватсоном.');
    search.value = ''; await load(); opts.open(r.data.note.id, true);
  }
  search.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => load(), 180); });
  search.addEventListener('keydown', (e) => { if (e.key === 'Escape' && search.value) { search.value = ''; load(); } });
  add.addEventListener('click', create);
  more.addEventListener('click', loadMore);
  document.addEventListener('click', () => { if (menuFor) { menuFor = null; draw(); } });
  load();
  return { node, create, redraw: draw, reload: () => load(true),
    update(s) { const v = s.notebook && s.notebook.v; if (v !== seen) { const first = seen === null; seen = v; if (!first || items.length) load(true); } } };
}

// ---- the editor -------------------------------------------------------------------------------------------------------
function notesEditor(id, opts) {
  // opts: {phone, back(), focus: bool (put the cursor in), gone()}
  const T = window.Tiptap;
  const title = el('input', { class: 'nt-title', placeholder: 'Без названия', 'aria-label': 'Название заметки', maxlength: '200' });
  const status = el('span', { class: 'nt-status', 'aria-live': 'polite' });
  const pin = el('button', { class: 'nt-tool', type: 'button', title: 'Закрепить', 'aria-label': 'Закрепить' }, ntIcon('pin'));
  const back = el('button', { class: 'nt-back', type: 'button', 'aria-label': 'К списку заметок' }, ntIcon('back'));
  const bar = el('div', { class: 'nt-bar', role: 'toolbar', 'aria-label': 'Оформление' });
  const surface = el('div', { class: 'nt-surface' });
  const linkBox = el('div', { class: 'nt-linkbox', hidden: '' });
  const level = el('i', { class: 'nt-level' });
  const node = el('div', { class: 'nt-editor' + (opts.phone ? ' phone' : '') },
    el('div', { class: 'nt-head' }, ...(opts.back ? [back] : []), title, status, pin), bar, linkBox,
    el('div', { class: 'nt-scroll' }, surface));
  if (!T) {
    surface.replaceChildren(el('div', { class: 'nt-empty' }, 'Редактор не загрузился. Обнови страницу.'));
    return { node, update() {}, dispose() {}, busy: () => false, focus() {} };
  }
  let rev = 0, baseDoc = null, baseTitle = '', pinned = false, loaded = false, dirty = false, saving = false, edits = 0, timer = 0, firstEdit = 0;
  let lost = false, retry = 0, disposed = false, applying = false, seenV = null, offline = false, again = false;
  const draftKey = 'note-draft:' + id;

  const upload = async (file) => {
    status.textContent = 'Загружаю картинку…';
    try {
      const r = await fetch('/api/notes/image', { method: 'POST', headers: { 'Content-Type': 'application/octet-stream', 'X-Watson-Upload': '1' }, body: file });
      const got = await r.json();
      if (!got.ok) { ntToast(got.error || 'Картинка не загрузилась.'); return null; }
      return got.url;
    } catch (e) { ntToast('Картинка не загрузилась: нет связи с Ватсоном.'); return null; } finally { paintStatus(); }
  };
  const images = (list) => [...(list || [])].filter((f) => /^image\/(png|jpeg|gif|webp)$/.test(f.type));
  async function putImages(files, pos) {
    for (const f of files) {
      const src = await upload(f);
      if (!src || disposed) continue;
      const at = pos == null ? editor.state.selection.to : Math.min(pos, editor.state.doc.content.size);
      editor.chain().focus().insertContentAt(at, { type: 'image', attrs: { src, alt: f.name || '' } }).run();
      pos = null;
    }
  }
  const Keys = T.Extension.create({
    name: 'watsonKeys',
    addKeyboardShortcuts() {
      return {
        'Mod-k': () => { openLink(); return true; },
        'Mod-Shift-Space': () => { toggleDictation(); return true; },
        'Mod-s': () => { saveNow(); return true; },
      };
    },
  });
  const editor = new T.Editor({
    element: surface,
    extensions: [
      T.StarterKit.configure({ link: { openOnClick: false, autolink: true, defaultProtocol: 'https', HTMLAttributes: { rel: 'noopener noreferrer nofollow', target: '_blank' } },
        heading: { levels: [1, 2, 3] } }),
      T.TaskList, T.TaskItem.configure({ nested: true }),
      T.TableKit.configure({ table: { resizable: false } }),
      T.Image.configure({ allowBase64: false }),
      T.Placeholder.configure({ placeholder: opts.phone ? 'Пиши здесь…' : 'Пиши здесь. «# » — заголовок, «- » — список, «[] » — задача, «> » — цитата' }),
      Keys,
    ],
    content: '',
    editable: false,
    editorProps: {
      attributes: { class: 'nt-doc', spellcheck: 'true', 'aria-label': 'Текст заметки' },
      handlePaste: (view, event) => {
        const files = images(event.clipboardData && event.clipboardData.files);
        if (!files.length) return false;
        event.preventDefault(); putImages(files); return true;
      },
      handleDrop: (view, event, slice, moved) => {
        const files = images(event.dataTransfer && event.dataTransfer.files);
        if (moved || !files.length) return false;
        event.preventDefault();
        const at = view.posAtCoords({ left: event.clientX, top: event.clientY });
        putImages(files, at ? at.pos : null); return true;
      },
      handleClick: (view, pos, event) => {
        const a = event.target.closest && event.target.closest('a[href]');
        if (a && (event.ctrlKey || event.metaKey)) { window.open(a.href, '_blank', 'noopener'); return true; }
        return false;
      },
    },
    onUpdate: () => { if (!applying) edited(); },
    onSelectionUpdate: () => { paintBar(); paintLink(); },
    onTransaction: () => paintBar(),
  });

  // ---- the toolbar ----
  const tools = [];
  function tool(icon, label, run, active, keys) {
    const b = el('button', { class: 'nt-tool', type: 'button', title: label + (keys ? ` (${keys})` : ''), 'aria-label': label }, typeof icon === 'string' && NT_ICONS[icon] ? ntIcon(icon) : el('span', { class: 'nt-txt' }, icon));
    b.addEventListener('mousedown', (e) => e.preventDefault());  // the editor keeps its selection
    b.addEventListener('click', () => { run(); paintBar(); });
    tools.push({ b, active });
    return b;
  }
  const chain = () => editor.chain().focus();
  const mod = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘' : 'Ctrl+';
  const fileInput = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/gif,image/webp', multiple: '', hidden: '' });
  fileInput.addEventListener('change', () => { putImages(images(fileInput.files)); fileInput.value = ''; });
  const tableMenu = el('div', { class: 'nt-menu', hidden: '' });
  const tableItems = [
    ['Вставить таблицу 3×3', () => chain().insertTable({ rows: 3, cols: 3, withHeaderRow: true }).run(), () => true],
    ['Строка ниже', () => chain().addRowAfter().run(), () => editor.can().addRowAfter()],
    ['Столбец справа', () => chain().addColumnAfter().run(), () => editor.can().addColumnAfter()],
    ['Удалить строку', () => chain().deleteRow().run(), () => editor.can().deleteRow()],
    ['Удалить столбец', () => chain().deleteColumn().run(), () => editor.can().deleteColumn()],
    ['Удалить таблицу', () => chain().deleteTable().run(), () => editor.can().deleteTable()],
  ];
  function showTableMenu(anchor) {
    if (!tableMenu.hidden) { tableMenu.hidden = true; return; }
    tableMenu.replaceChildren(...tableItems.filter(([, , can]) => can()).map(([label, run]) => {
      const b = el('button', { type: 'button' }, label);
      b.addEventListener('mousedown', (e) => e.preventDefault());
      b.addEventListener('click', () => { tableMenu.hidden = true; run(); });
      return b;
    }));
    const r = anchor.getBoundingClientRect(), host = node.getBoundingClientRect();
    tableMenu.style.left = Math.max(4, Math.min(r.left - host.left, host.width - 200)) + 'px';
    tableMenu.style.top = (r.bottom - host.top + 4) + 'px';
    tableMenu.hidden = false;
  }
  const micButton = tool('mic', 'Диктовка', () => toggleDictation(), () => ntDictation.target === dictTarget, mod + 'Shift+Пробел');
  micButton.classList.add('nt-mic'); micButton.append(level);
  const tableButton = tool('table', 'Таблица', () => showTableMenu(tableButton), () => editor.isActive('table'));
  const sep = () => el('i', { class: 'nt-sep' });
  bar.append(
    micButton, sep(),
    tool('undo', 'Отменить', () => chain().undo().run(), null, mod + 'Z'),
    tool('redo', 'Повторить', () => chain().redo().run(), null, mod + 'Shift+Z'), sep(),
    tool('H1', 'Заголовок', () => chain().toggleHeading({ level: 1 }).run(), () => editor.isActive('heading', { level: 1 })),
    tool('H2', 'Подзаголовок', () => chain().toggleHeading({ level: 2 }).run(), () => editor.isActive('heading', { level: 2 })),
    tool('H3', 'Малый заголовок', () => chain().toggleHeading({ level: 3 }).run(), () => editor.isActive('heading', { level: 3 })), sep(),
    tool('bold', 'Жирный', () => chain().toggleBold().run(), () => editor.isActive('bold'), mod + 'B'),
    tool('italic', 'Курсив', () => chain().toggleItalic().run(), () => editor.isActive('italic'), mod + 'I'),
    tool('strike', 'Зачёркнутый', () => chain().toggleStrike().run(), () => editor.isActive('strike'), mod + 'Shift+S'),
    tool('code', 'Код в строке', () => chain().toggleCode().run(), () => editor.isActive('code'), mod + 'E'), sep(),
    tool('bullets', 'Маркированный список', () => chain().toggleBulletList().run(), () => editor.isActive('bulletList')),
    tool('numbers', 'Нумерованный список', () => chain().toggleOrderedList().run(), () => editor.isActive('orderedList')),
    tool('tasks', 'Чек-лист', () => chain().toggleTaskList().run(), () => editor.isActive('taskList')), sep(),
    tool('quote', 'Цитата', () => chain().toggleBlockquote().run(), () => editor.isActive('blockquote')),
    tool('block', 'Блок кода', () => chain().toggleCodeBlock().run(), () => editor.isActive('codeBlock')),
    tool('link', 'Ссылка', () => openLink(), () => editor.isActive('link'), mod + 'K'),
    tool('image', 'Картинка', () => fileInput.click()),
    tableButton, fileInput);
  node.append(tableMenu);
  document.addEventListener('mousedown', (e) => { if (!tableMenu.hidden && !tableMenu.contains(e.target) && !tableButton.contains(e.target)) tableMenu.hidden = true; });
  function paintBar() {
    for (const t of tools) if (t.active) t.b.classList.toggle('on', !!t.active());
  }

  // ---- links: Ctrl+K, or the cursor standing in one ----
  function openLink() {
    const href = editor.getAttributes('link').href || '';
    const input = el('input', { type: 'url', value: href, placeholder: 'https://…', 'aria-label': 'Адрес ссылки' });
    const apply = () => {
      const url = input.value.trim();
      if (!url) chain().extendMarkRange('link').unsetLink().run();
      else {
        const full = /^[a-z][a-z0-9+.-]*:/i.test(url) ? url : 'https://' + url;
        if (!/^(https?|mailto|tel):/i.test(full)) { ntToast('Такие ссылки не ставлю.'); return; }
        if (editor.state.selection.empty && !editor.isActive('link')) chain().insertContent({ type: 'text', text: url, marks: [{ type: 'link', attrs: { href: full } }] }).run();
        else chain().extendMarkRange('link').setLink({ href: full }).run();
      }
      linkBox.hidden = true;
    };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); apply(); } else if (e.key === 'Escape') { linkBox.hidden = true; editor.commands.focus(); } });
    linkBox.replaceChildren(input, el('button', { type: 'button', class: 'btn primary', onclick: apply }, 'Готово'),
      ...(href ? [el('button', { type: 'button', class: 'btn', onclick: () => { input.value = ''; apply(); } }, 'Убрать')] : []));
    linkBox.hidden = false;
    linkBox.dataset.mode = 'edit';
    input.focus(); input.select();
  }
  function paintLink() {
    if (!linkBox.hidden && linkBox.dataset.mode === 'edit') return;
    const href = editor.isActive('link') ? editor.getAttributes('link').href : '';
    if (!href) { linkBox.hidden = true; return; }
    const a = el('a', { href, target: '_blank', rel: 'noopener noreferrer' }, href);
    linkBox.replaceChildren(a, el('button', { type: 'button', class: 'btn', onclick: openLink }, 'Изменить'));
    linkBox.dataset.mode = 'view';
    linkBox.hidden = false;
  }

  // ---- dictation ----
  const dictTarget = {
    text(text) {
      if (disposed) return;
      const { state } = editor, from = state.selection.from;
      const before = state.doc.textBetween(Math.max(0, from - 1), from, '\n', ' ');
      const lead = before && !/\s/.test(before) ? ' ' : '';
      editor.chain().focus().insertContent({ type: 'text', text: lead + text }).run();
    },
    state(s) { micButton.dataset.dict = s; paintBar(); paintStatus(); },
    level(v) { level.style.setProperty('--lv', String(v)); },
    error(text) { ntToast(text); },
  };
  async function toggleDictation() {
    if (ntDictation.target === dictTarget) { ntDictation.stop(); return; }
    if (!editor.isEditable) return;
    editor.commands.focus();
    await ntDictation.start(dictTarget);
  }

  // ---- saving, conflicts, changes from elsewhere ----
  const blocks = (doc) => (doc.content || []).map((b) => JSON.stringify(b));
  const normal = (doc) => { try { return editor.schema.nodeFromJSON(doc).toJSON(); } catch (e) { return { type: 'doc', content: [{ type: 'paragraph' }] }; } };
  function paintStatus() {
    if (micButton.dataset.dict === 'on' || micButton.dataset.dict === 'busy') { status.textContent = micButton.dataset.dict === 'busy' ? 'Распознаю…' : 'Слушаю'; status.dataset.kind = 'dict'; return; }
    status.dataset.kind = offline ? 'bad' : '';
    status.textContent = lost ? 'Заметка удалена' : offline ? 'Нет связи — сохраню позже' : saving || dirty ? 'Сохраняю…' : loaded ? 'Сохранено' : 'Загружаю…';
  }
  function keepDraft() {
    try { localStorage.setItem(draftKey, JSON.stringify({ base: rev, baseDoc, baseTitle, doc: editor.getJSON(), title: title.value, at: Date.now() })); } catch (e) { /* full */ }
  }
  function dropDraft() { try { localStorage.removeItem(draftKey); } catch (e) { /* empty */ } }
  function edited() {
    if (!loaded || lost) return;
    edits++; dirty = true;
    if (!firstEdit) firstEdit = Date.now();
    keepDraft(); paintStatus();
    clearTimeout(timer);
    timer = setTimeout(saveNow, Date.now() - firstEdit > 4000 ? 0 : 700);
  }
  function setDoc(doc, keepCursor) {
    // The cursor stays in its own block: found again by what the block holds, not by a number that a block added
    // above would move.
    const { from, to } = editor.state.selection;
    let anchor = null;
    editor.state.doc.forEach((child, offset, index) => {
      if (!anchor && from <= offset + child.nodeSize) anchor = { json: JSON.stringify(child.toJSON()), inside: from - offset, index, span: to - from };
    });
    applying = true;
    editor.commands.setContent(doc, { emitUpdate: false });
    applying = false;
    if (!keepCursor) return;
    const size = editor.state.doc.content.size;
    let place = null, best = Infinity;
    if (anchor) editor.state.doc.forEach((child, offset, index) => {
      if (JSON.stringify(child.toJSON()) === anchor.json && Math.abs(index - anchor.index) < best) { best = Math.abs(index - anchor.index); place = offset + anchor.inside; }
    });
    const a = place == null ? Math.min(from, size) : Math.min(place, size), b = place == null ? Math.min(to, size) : Math.min(place + anchor.span, size);
    try { editor.commands.setTextSelection({ from: a, to: b }); } catch (e) { /* the old place is gone */ }
  }
  function merged(theirs) {  // mine (what is in the editor) and theirs (the server's), both made from baseDoc
    const out = ntMerge(blocks(normal(baseDoc)), blocks(editor.getJSON()), blocks(normal(theirs.doc)));
    const doc = { type: 'doc', content: out.map((s) => JSON.parse(s)) };
    if (!doc.content.length) doc.content.push({ type: 'paragraph' });
    const mineTitle = title.value.trim();
    return { doc, title: mineTitle !== baseTitle ? mineTitle : theirs.title || '' };
  }
  async function saveNow() {
    clearTimeout(timer);
    if (!dirty || saving || lost || disposed) return;
    saving = true; paintStatus();
    const sent = edits, doc = editor.getJSON(), sentTitle = title.value.trim();
    const r = await ntPost('/api/notes/save', { id, base: rev, doc, title: sentTitle });
    saving = false;
    if (disposed) return;
    if (r.status === 200 && r.data.ok) {
      offline = false; retry = 0;
      rev = r.data.note.rev; baseDoc = doc; baseTitle = sentTitle;
      if (edits === sent) { dirty = false; firstEdit = 0; dropDraft(); } else keepDraft();
    } else if (r.status === 409 && r.data.note) {
      offline = false;
      const theirs = r.data.note, both = merged(theirs);
      rev = theirs.rev; baseDoc = theirs.doc; baseTitle = theirs.title || '';
      setDoc(both.doc, true);
      if (document.activeElement !== title) title.value = both.title;
      dirty = true; edits++;
      keepDraft();
      timer = setTimeout(saveNow, 0);
    } else if (r.status === 400 && /удалили/.test(r.data.error || '')) {
      lost = true; editor.setEditable(false);
      ntToast('Эту заметку удалили в другом окне. Текст остался здесь, его можно скопировать.');
    } else {
      offline = true;
      timer = setTimeout(saveNow, Math.min(15000, 1000 * 2 ** retry++));
    }
    paintStatus();
    if (dirty && !saving && r.status === 200) timer = setTimeout(saveNow, 300);
  }
  async function refresh() {  // a note changed somewhere: if it is this one, take it, or merge into what is being written
    if (!loaded) { again = true; return; }  // the note may have been read just before the change: read it once more then
    if (saving || lost) return;
    if (dirty) { saveNow(); return; }
    let note;
    try { const r = await fetch(`/api/notes/${encodeURIComponent(id)}`); if (r.status === 404) { lost = true; editor.setEditable(false); paintStatus(); if (opts.gone) opts.gone(); return; } note = await r.json(); } catch (e) { return; }
    if (disposed || dirty || saving || note.rev === rev) return;
    rev = note.rev; baseDoc = note.doc; baseTitle = note.title || ''; pinned = !!note.pinned;
    setDoc(note.doc, true);
    if (document.activeElement !== title) title.value = note.title || '';
    pin.classList.toggle('on', pinned);
  }
  async function load() {
    let note;
    try {
      const r = await fetch(`/api/notes/${encodeURIComponent(id)}`);
      if (r.status === 404) { surface.replaceChildren(el('div', { class: 'nt-empty' }, 'Такой заметки нет: её удалили.')); lost = true; paintStatus(); if (opts.gone) opts.gone(); return; }
      note = await r.json();
    } catch (e) { status.textContent = 'Нет связи с Ватсоном'; setTimeout(() => { if (!disposed) load(); }, 3000); return; }
    if (disposed) return;
    rev = note.rev; baseDoc = note.doc; baseTitle = note.title || ''; pinned = !!note.pinned;
    title.value = note.title || '';
    pin.classList.toggle('on', pinned);
    setDoc(note.doc, false);
    editor.setEditable(true, false);
    loaded = true;
    let draft = null; try { draft = JSON.parse(localStorage.getItem(draftKey) || 'null'); } catch (e) { /* empty */ }
    if (draft && draft.doc && draft.baseDoc) {  // written here and not saved (the page closed offline): bring it back, merged
      if (draft.base === note.rev) { setDoc(draft.doc, false); title.value = draft.title || ''; }
      else {
        baseDoc = draft.baseDoc; baseTitle = draft.baseTitle || '';
        setDoc(draft.doc, false); title.value = draft.title || '';
        const both = merged(note);
        baseDoc = note.doc; baseTitle = note.title || '';
        setDoc(both.doc, false); title.value = both.title || '';
      }
      dirty = true; edits++; saveNow();
    }
    paintStatus(); paintBar();
    if (opts.focus) editor.commands.focus('end');
    if (again && !dirty) { again = false; refresh(); }
  }
  title.addEventListener('input', edited);
  title.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === 'ArrowDown') { e.preventDefault(); editor.commands.focus('start'); } });
  pin.addEventListener('click', async () => {
    const r = await ntPost('/api/notes/pin', { id, pinned: !pinned });
    if (r.data.ok) { pinned = !pinned; pin.classList.toggle('on', pinned); if (!dirty && r.data.note) rev = r.data.note.rev; else if (dirty) saveNow(); }
  });
  back.addEventListener('click', () => opts.back && opts.back());
  const flush = () => {  // the page goes away: what is not saved yet is sent on its way
    if (!dirty || lost) return;
    keepDraft();
    try { fetch('/api/notes/save', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id, base: rev, doc: editor.getJSON(), title: title.value.trim() }) }); } catch (e) { /* the draft stays */ }
  };
  window.addEventListener('pagehide', flush);
  document.addEventListener('visibilitychange', () => { if (document.hidden && dirty) saveNow(); });
  const self = {
    node,
    busy: () => dirty || saving || ntDictation.target === dictTarget || document.activeElement === title || editor.isFocused,
    focus: () => editor.commands.focus(),
    update(s) { const v = s.notebook && s.notebook.v; if (v !== seenV) { seenV = v; refresh(); } },
    dispose() {
      disposed = true;
      if (ntDictation.target === dictTarget) ntDictation.stop();
      if (dirty) { flush(); }
      clearTimeout(timer); window.removeEventListener('pagehide', flush);
      NT.editors.delete(self); editor.destroy();
    },
  };
  NT.editors.add(self);
  paintStatus();
  load();
  return self;
}

// ---- the panel of the workstation: the list on the left, the editor on the right --------------------------------------
let ntWanted = null;  // a note asked for (Ctrl+K, the assistant) before the panel was there to show it
function notesPanel() {
  let current = null, editor = null;
  try { current = localStorage.getItem('notes-open'); } catch (e) { /* empty */ }
  const side = el('div', { class: 'nt-side' });
  const main = el('div', { class: 'nt-main' });
  const grid = el('div', { class: 'nt-grid' }, side, main);
  const node = el('div', { class: 'pane nt' }, grid);
  const list = notesList({ open: (id, fresh) => select(id, true, fresh), selected: () => current, removed: (id) => { if (id === current) select(null); } });
  side.append(list.node);
  function select(id, focus, fresh) {
    if (editor && current === id) { grid.dataset.view = 'editor'; if (focus) editor.focus(); return; }
    if (editor) { editor.dispose(); editor = null; }
    current = id;
    try { if (id) localStorage.setItem('notes-open', id); else localStorage.removeItem('notes-open'); } catch (e) { /* empty */ }
    list.redraw();
    if (!id) { main.replaceChildren(el('div', { class: 'nt-blank' }, el('b', {}, 'Выбери заметку'), el('span', {}, 'или создай новую: «+» слева.'))); grid.dataset.view = 'list'; return; }
    editor = notesEditor(id, { focus: !!fresh || !!focus, back: () => { grid.dataset.view = 'list'; }, gone: () => {} });
    main.replaceChildren(editor.node);
    grid.dataset.view = 'editor';
  }
  select(ntWanted || current);
  ntWanted = null;
  const panel = {
    node, select,
    newNote: () => list.create(),
    update(s) {
      list.update(s);
      if (editor) editor.update(s);
      if (ntWanted) { const want = ntWanted; ntWanted = null; select(want, true); }
    },
    dispose() { if (editor) editor.dispose(); },
  };
  return panel;
}
// The assistant asked to bring a note up (notes_open): the workstation shows it in its panel.
function notesWatch(s, show) {
  const f = s.notebook && s.notebook.focus;
  if (NT.focusSeen === null) { NT.focusSeen = f ? f.at : 0; return; }
  if (f && f.at > NT.focusSeen) { NT.focusSeen = f.at; show(f.id); }
}
