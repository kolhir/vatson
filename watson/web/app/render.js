'use strict';
// Renderers shared by every panel: small DOM helpers, markdown, code, tables, charts, what the assistant shows and
// a session's feed. Everything is built with textContent, never innerHTML: the text comes from other programs.
function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'class') node.className = v; else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const kid of kids) node.append(kid);
  return node;
}
async function post(path, body, needOk) {
  try {
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    return r.ok && (!needOk || (await r.json()).ok === true);
  } catch (e) { return false; }
}

const SERIES = ['#FFB454', '#7CC4FF', '#8FD6A4', '#C79BFF', '#FF8A80', '#6FE0D2'];
const FRAME_BASE = '<style>html{color-scheme:dark;background:#15171F;color:#ECEAF5;font:15px/1.45 system-ui,sans-serif}' +
  'body{margin:12px}a{color:#7CC4FF}</style>';
const num = (v) => (typeof v === 'number' ? v.toLocaleString('ru-RU', { maximumFractionDigits: 2 }) : String(v ?? ''));

function inline(text) {
  const out = document.createDocumentFragment();
  const re = /`([^`]+)`|\*\*([^*]+)\*\*|\*([^*\s][^*]*)\*|\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g;
  let at = 0, m;
  while ((m = re.exec(text))) {
    out.append(text.slice(at, m.index));
    if (m[1] !== undefined) out.append(el('code', {}, m[1]));
    else if (m[2] !== undefined) out.append(el('b', {}, m[2]));
    else if (m[3] !== undefined) out.append(el('i', {}, m[3]));
    else out.append(el('a', { href: m[5], target: '_blank', rel: 'noopener noreferrer' }, m[4]));
    at = re.lastIndex;
  }
  out.append(text.slice(at));
  return out;
}
function codeBlock(text, lang) {
  const pre = el('pre', { class: 'code' });
  if (lang === 'diff' || /^(diff --git|@@ |\+\+\+ |--- )/m.test(text)) {
    for (const line of text.split('\n')) {
      const kind = /^(\+\+\+|---|diff |index )/.test(line) ? 'meta' : line.startsWith('@@') ? 'hunk'
        : line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : '';
      pre.append(el('span', kind ? { class: kind } : {}, line + '\n'));
    }
  } else pre.textContent = text;
  return pre;
}
function tableNode(data) {
  const numeric = data.columns.map((_, i) => data.rows.length > 0 && data.rows.every((r) => typeof r[i] === 'number'));
  const head = el('tr', {}, ...data.columns.map((c, i) => el('th', numeric[i] ? { class: 'num' } : {}, c)));
  const body = data.rows.map((r) => el('tr', {}, ...data.columns.map((_, i) => {
    const cell = el('td', numeric[i] ? { class: 'num' } : {});
    cell.append(typeof r[i] === 'string' ? inline(r[i]) : num(r[i]));
    return cell;
  })));
  return el('div', { class: 'scroll' }, el('table', {}, el('thead', {}, head), el('tbody', {}, ...body)));
}
function svg(tag, attrs, ...kids) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, v);
  for (const kid of kids) node.append(kid);
  return node;
}
function chartNode(data) {
  const W = 640, H = 280, L = 52, R = 12, T = 12, B = 28, n = data.labels.length;
  const all = data.series.flatMap((s) => s.values);
  const lo = Math.min(0, ...all); let hi = Math.max(...all); if (hi <= lo) hi = lo + 1;
  const y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
  const bar = data.type === 'bar';
  const slot = (W - L - R) / (bar ? n : Math.max(1, n - 1));
  const x = (i) => L + (bar ? slot * (i + 0.5) : slot * i);
  const root = svg('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img' });
  for (let k = 0; k <= 4; k++) {
    const v = lo + (hi - lo) * k / 4;
    root.append(svg('line', { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: '#2A2D3E' }),
      svg('text', { x: L - 8, y: y(v) + 4, 'text-anchor': 'end' }, num(v)));
  }
  const step = Math.ceil(n / 8);
  data.labels.forEach((label, i) => { if (i % step === 0) root.append(svg('text', { x: x(i), y: H - 8, 'text-anchor': 'middle' }, label)); });
  data.series.forEach((s, k) => {
    const color = SERIES[k % SERIES.length];
    const tip = (i) => svg('title', {}, `${s.name ? s.name + ', ' : ''}${data.labels[i]}: ${num(s.values[i])}${data.unit ? ' ' + data.unit : ''}`);
    if (bar) {
      const w = slot * 0.72 / data.series.length;
      s.values.forEach((v, i) => root.append(svg('rect', { x: x(i) - slot * 0.36 + w * k, width: Math.max(1, w - 2),
        y: Math.min(y(v), y(0)), height: Math.max(1, Math.abs(y(v) - y(0))), rx: 3, fill: color }, tip(i))));
    } else {
      root.append(svg('polyline', { points: s.values.map((v, i) => `${x(i)},${y(v)}`).join(' '), fill: 'none', stroke: color,
        'stroke-width': 2.5, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
      s.values.forEach((v, i) => root.append(svg('circle', { cx: x(i), cy: y(v), r: n > 40 ? 6 : 4,
        fill: n > 40 ? 'transparent' : color }, tip(i))));
    }
  });
  const box = el('div', { class: 'chart' }, root);
  if (data.series.length > 1 || data.series[0].name || data.unit) {
    const legend = el('div', { class: 'legend' }, ...data.series.map((s, k) =>
      el('span', {}, el('i', { style: `background:${SERIES[k % SERIES.length]}` }), s.name || 'значение')));
    if (data.unit) legend.append(el('span', {}, 'единица: ' + data.unit));
    box.append(legend);
  }
  return box;
}
function md(text) {
  const box = el('div', { class: 'md' });
  const lines = text.replace(/\r/g, '').split('\n');
  const isList = (l) => /^\s*([-*•]|\d+[.)])\s+/.test(l);
  const cells = (l) => l.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim());
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    let m;
    if (!line.trim()) { i++; continue; }
    if ((m = /^\s*```(\w*)/.exec(line))) {
      const body = [];
      for (i++; i < lines.length && !/^\s*```/.test(lines[i]); i++) body.push(lines[i]);
      i++;
      box.append(codeBlock(body.join('\n'), m[1]));
    } else if ((m = /^(#{1,6})\s+(.*)/.exec(line))) {
      box.append(el(['h3', 'h4'][m[1].length - 1] || 'h5', {}, inline(m[2]))); i++;
    } else if (line.includes('|') && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1] || '')) {
      const columns = cells(line), rows = [];
      for (i += 2; i < lines.length && lines[i].includes('|'); i++) rows.push(cells(lines[i]));
      box.append(tableNode({ columns, rows }));
    } else if (isList(line)) {
      const list = el(/^\s*\d/.test(line) ? 'ol' : 'ul');
      for (; i < lines.length && (isList(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && list.lastChild)); i++) {
        if (isList(lines[i])) list.append(el('li', {}, inline(lines[i].replace(/^\s*([-*•]|\d+[.)])\s+/, ''))));
        else list.lastChild.append(' ', inline(lines[i].trim()));
      }
      box.append(list);
    } else if (line.startsWith('>')) {
      const body = [];
      for (; i < lines.length && lines[i].startsWith('>'); i++) body.push(lines[i].replace(/^>\s?/, ''));
      box.append(el('blockquote', {}, inline(body.join(' '))));
    } else {
      const body = [];
      for (; i < lines.length && lines[i].trim() && !isList(lines[i]) && !/^(#{1,6}\s|\s*```|>)/.test(lines[i]); i++) body.push(lines[i].trim());
      box.append(el('p', {}, inline(body.join(' '))));
    }
  }
  return box;
}
function sizeText(n) {
  if (!(n >= 0)) return '';
  if (n < 1024) return `${n} Б`;
  const kb = n / 1024; if (kb < 1024) return `${Math.round(kb)} КБ`;
  const mb = kb / 1024; return `${mb < 10 ? mb.toFixed(1).replace('.', ',') : Math.round(mb)} МБ`;
}
const fileExt = (name) => { const m = /\.([^.]{1,6})$/.exec(name || ''); return m ? m[1].toUpperCase() : 'ФАЙЛ'; };
// A file the assistant sends: what it is, how big, and two ways to have it: open here or save to the device.
function fileCard(name, size, href, image) {
  return el('div', { class: 'filecard' },
    image ? el('img', { class: 'thumb', src: href, alt: name, loading: 'lazy' }) : el('span', { class: 'ext' }, fileExt(name)),
    el('span', { class: 'meta' }, el('b', {}, name), el('small', {}, sizeText(size))),
    el('span', { class: 'acts' },
      el('a', { class: 'btn', href, target: '_blank', rel: 'noopener' }, 'Открыть'),
      el('a', { class: 'btn primary', href: href + (href.includes('?') ? '&' : '?') + 'download=1', download: name }, 'Скачать')));
}
function boardBody(t) {
  if (t.kind === 'text') return md(t.content);
  if (t.kind === 'code') return codeBlock(t.content, t.lang);
  if (t.kind === 'table') return tableNode(t.data);
  if (t.kind === 'chart') return chartNode(t.data);
  if (t.kind === 'image') return el('img', { src: `/api/board/${t.id}/file?v=${t.version}`, alt: t.title });
  if (t.kind === 'file') return fileCard(t.name, t.size, `/api/board/${encodeURIComponent(t.id)}/file?v=${t.version}`, t.image);
  if (t.kind === 'html') {  // the frame runs scripts but is not this page: it cannot reach the assistant's controls
    const frame = el('iframe', { sandbox: 'allow-scripts', title: t.title, style: `height:${t.height || 420}px` });
    frame.srcdoc = /<head[^>]*>/i.test(t.content) ? t.content.replace(/<head[^>]*>/i, (h) => h + FRAME_BASE) : FRAME_BASE + t.content;
    return frame;
  }
  return el('div', { class: 'empty' }, 'Такое показать пока не умею.');
}
function feedNodes(items) {
  const out = [];
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    if (it.role === 'tool') {
      const run = [];
      for (; i < items.length && items[i].role === 'tool'; i++) run.push(items[i]);
      i--;
      if (run.length < 3) out.push(...run.map((t) => el('div', { class: 'did' }, t.text)));
      else out.push(el('details', { class: 'did' }, el('summary', {}, `${run.length} действий, последнее: ${run[run.length - 1].text}`),
        ...run.map((t) => el('div', {}, t.text))));
    } else if (it.role === 'user') out.push(el('div', { class: 'asked' }, el('time', {}, it.at), el('div', {}, it.text)));
    else out.push(md(it.text));
  }
  return out;
}
function newSessionForm() {
  let chosen = null, timer = 0;
  const query = el('input', { type: 'text', placeholder: 'Проект: начни печатать имя', 'aria-label': 'Проект' });
  const found = el('div', { class: 'found' });
  const first = el('input', { type: 'text', placeholder: 'С чего начать (необязательно)', 'aria-label': 'Первое сообщение' });
  const note = el('div', { class: 'where', 'aria-live': 'polite' });
  const go = el('button', { class: 'btn primary', disabled: '' }, 'Начать сессию');
  const pick = (p) => { chosen = p; query.value = p.name; found.replaceChildren(); go.disabled = false; first.focus(); };
  const search = async () => {
    try {
      const rows = await (await fetch('/api/projects?q=' + encodeURIComponent(query.value))).json();
      found.replaceChildren(...(rows.length ? rows.map((p) => el('button', { onclick: () => pick(p) }, p.name))
        : [el('span', { class: 'empty' }, 'Такой папки не нашёл.')]));
    } catch (e) { found.replaceChildren(); }
  };
  query.addEventListener('input', () => { chosen = null; go.disabled = true; clearTimeout(timer); timer = setTimeout(search, 180); });
  query.addEventListener('focus', () => { if (!chosen) search(); });
  go.addEventListener('click', async () => {
    if (!chosen) return;
    const ok = await post('/api/session/new', { cwd: chosen.path, text: first.value.trim() }, true);
    note.textContent = ok ? `Открыл сессию в ${chosen.name}: её терминал на столе.`
                          : 'Не получилось открыть терминал.';
    if (ok) { chosen = null; query.value = ''; first.value = ''; go.disabled = true; }
  });
  first.addEventListener('keydown', (e) => { if (e.key === 'Enter') go.click(); });
  const form = el('div', { class: 'new' }, query, found, first, go, note);
  form.hidden = true;
  return form;
}


// ---- time and paths as people say them -----------------------------------------------------------------------
function ago(ms) {
  const s = Math.max(0, (Date.now() - ms) / 1000);
  if (s < 60) return 'только что';
  if (s < 3600) return Math.floor(s / 60) + ' мин';
  if (s < 86400) return Math.floor(s / 3600) + ' ч';
  return Math.floor(s / 86400) + ' д';
}
const agoFull = (ms) => { const a = ago(ms); return a === 'только что' ? a : a + ' назад'; };
function since(ms, prefix, full) {  // a label that keeps itself current (see the ticker below)
  return el('span', { 'data-since': String(ms), 'data-prefix': prefix || '', ...(full ? { 'data-full': '1' } : {}) }, (prefix || '') + (full ? agoFull : ago)(ms));
}
setInterval(() => document.querySelectorAll('[data-since]').forEach((n) => {
  n.textContent = n.dataset.prefix + (n.dataset.full ? agoFull : ago)(+n.dataset.since);
}), 20000);
const tilde = (path) => path.replace(/^\/home\/[^/]+/, '~');

// ---- a session's dossier: what it waits for, what it does, what was before, what runs, the notes ---------------
// Used beside a session's terminal on the workstation and as the session's page on the phone.
// -> { body, form, watch(row, rev), active(bool), dispose() }; body and form are placed by the caller.
function dossier() {
  const body = el('div', { class: 'dos-body' });
  const draft = el('textarea', { rows: '2', placeholder: 'Заметка по проекту', 'aria-label': 'Новая заметка по проекту' });
  let on = true, name = '', key = '', shown = '', loading = false, again = false;
  const call = async (path, payload) => { const ok = await post(path, payload, true); load(); return ok; };
  const addNote = async () => {
    const text = draft.value.trim();
    if (text && name && await call('/api/session/note', { name, text })) draft.value = '';
  };
  draft.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); addNote(); } });
  const form = el('div', { class: 'dos-note' }, draft, el('div', { class: 'row' },
    el('span', { class: 'where' }, matchMedia('(pointer: coarse)').matches ? '' : 'Ctrl+Enter — записать'), el('button', { class: 'btn', onclick: addNote }, 'Записать')));

  const sec = (title, kind, ...kids) => el('section', { class: 'dos-sec' + (kind ? ' ' + kind : '') }, el('h4', {}, title), ...kids.filter(Boolean));
  const link = (text, href) => el('a', { href, target: '_blank', rel: 'noopener noreferrer' }, text);
  const act = (text, run) => el('button', { class: 'link', onclick: run }, text);
  function portRow(p, proc, d) {
    const row = el('div', { class: 'dos-port' }, link('localhost:' + p.port, `http://localhost:${p.port}`), el('span', { class: 'where' }, proc));
    const away = p.open ? [['в сети', d.running.lan], ['Tailscale', d.running.tailscale]].filter((a) => a[1]) : [];
    if (away.length) row.append(el('div', { class: 'dos-away' }, ...away.map(([label, host]) => el('span', {}, label + ' ', link(`${host}:${p.port}`, `http://${host}:${p.port}`)))));
    else if (!p.open) row.append(el('div', { class: 'dos-away where' }, 'только с этой машины'));
    return row;
  }
  function draw(d) {
    const json = JSON.stringify(d);
    if (json === shown) return;
    shown = json;
    const working = d.status === 'working', waiting = d.status.startsWith('waiting'), sum = d.summary;
    const parts = [el('div', { class: 'dos-head' }, el('b', {}, d.title || d.name),
      el('div', { class: 'where' }, d.name + ', ' + tilde(d.cwd)),
      ...(d.git ? [el('div', { class: 'where' }, `Ветка ${d.git.branch}` + (d.git.dirty ? `, незакоммиченных файлов: ${d.git.dirty}` : ', всё закоммичено'))] : []))];
    if (waiting) parts.push(sec(d.status === 'waiting_permission' ? 'Ждёт твоего разрешения' : 'Ждёт твоего ответа', 'waits',
      d.waiting ? el('div', { class: 'dos-ask' }, md(d.waiting)) : el('div', { class: 'where' }, 'Что именно, не видно: посмотри в самой сессии.')));
    if (d.task || d.steps.length) parts.push(sec(working ? 'Сейчас делает' : 'Последнее, что делала', '',
      d.task && el('div', { class: 'dos-task' }, d.task),
      d.steps.length && el('div', { class: 'dos-steps' }, ...d.steps.map((st) => el('div', {}, el('time', {}, st.at), el('span', {}, st.text))))));
    const before = [];
    if (sum.text) before.push(md(sum.text));
    if (sum.state === 'making') before.push(el('div', { class: 'where' }, sum.text ? 'Обновляю сводку…' : 'Собираю сводку…'));
    else if (sum.state === 'error') before.push(el('div', { class: 'where bad' }, 'Сводка не получилась: ' + sum.error), act('Попробовать ещё раз', () => call('/api/session/summary', { name })));
    else if (sum.text) before.push(el('div', { class: 'dos-meta' }, since(sum.at, 'составлена ', true),
      sum.state === 'stale' && working ? el('span', {}, ', обновится, когда сессия остановится') : '', act('Обновить', () => call('/api/session/summary', { name }))));
    else if (working) before.push(el('div', { class: 'where' }, 'Сводка появится, когда сессия остановится.'), act('Собрать сейчас', () => call('/api/session/summary', { name })));
    else before.push(el('div', { class: 'where' }, 'Пересказывать пока нечего.'));
    parts.push(sec('Раньше', '', ...before));
    const run = d.running, live = [...run.ports.map((p) => portRow(p, p.proc, d)),
      ...run.containers.map((c) => (c.ports.length ? el('div', {}, ...c.ports.map((p) => portRow(p, 'контейнер ' + c.name, d)))
        : el('div', { class: 'dos-port' }, el('span', {}, c.name), el('span', { class: 'where' }, 'контейнер без открытых портов'))))];
    parts.push(sec('Запущено из её папки', '', ...(live.length ? live : [el('div', { class: 'where' }, 'Ничего: ни процессов с портами, ни контейнеров.')])));
    parts.push(sec('Заметки', '', ...(d.notes.length ? d.notes.map((n) => {
      const drop = el('button', { class: 'dos-drop', title: 'Удалить заметку', onclick: () => {
        if (drop.dataset.sure) return call('/api/session/note/delete', { id: n.id });
        drop.dataset.sure = '1'; drop.textContent = 'Удалить?';
        setTimeout(() => { delete drop.dataset.sure; drop.textContent = '×'; }, 3500);
      } }, '×');
      return el('div', { class: 'dos-n' }, el('div', { class: 'text' }, n.text),
        el('div', { class: 'dos-meta' }, (n.by === 'assistant' ? 'Ватсон, ' : 'ты, '), since(n.at, '', true), n.same ? '' : ', из прошлой сессии', drop));
    }) : [el('div', { class: 'where' }, 'Заметок по этому проекту нет. Запиши ниже или скажи: «Ватсон, запиши к сессии…».')])));
    const top = body.scrollTop;
    body.replaceChildren(...parts);
    body.scrollTop = top;
  }
  async function load() {
    if (!name || !on) return;
    if (loading) { again = true; return; }
    loading = true;
    const asked = name;
    try {
      const r = await fetch(`/api/session/${encodeURIComponent(asked)}/dossier`);
      if (r.ok && asked === name) draw(await r.json());
    } catch (e) { /* the next change or tick tries again */ } finally {
      loading = false;
      if (again) { again = false; load(); }
    }
  }
  const timer = setInterval(() => { if (body.offsetParent) load(); }, 15000);  // ports and containers come and go silently
  return { body, form, dispose() { clearInterval(timer); }, active(to) { on = to; if (on) load(); },
    watch(x, rev) {
      if ((x ? x.name : '') !== name) { name = x ? x.name : ''; key = ''; shown = ''; if (!name) body.replaceChildren(); }
      if (!x) return;
      const k = [x.status, x.updated_at, x.now, rev].join('|');
      if (k !== key) { key = k; load(); }
    } };
}
