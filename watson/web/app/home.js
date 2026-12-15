'use strict';
// The home panel, kept open all day: the assistant itself (a living orb that listens, thinks and speaks, the last
// exchange, the tool in use), the board of Claude sessions (what each was started for, its steps, what it does now,
// whether it waits for the user, how it ended), and the blocks of the agreed plan: who waits, metrics, tasks.
// Everything follows the snapshots the house pushes; the orb also follows the voice itself (/api/pulse).
// Shared by the workstation (app.js) and the phone (phone.js): no names of theirs are used here.

const HM_STATE = { IDLE: 'Скажи «Ватсон»', RECORDING: 'Слушаю', FOLLOW_UP: 'Слушаю, можно без имени', THINKING: 'Думаю',
                   SPEAKING: 'Говорю', CONFIRMING: 'Жду твоего слова', OFFLINE: 'Нет связи с домом' };
const HM_FRESH_MS = 30 * 60 * 1000;  // a finished session stays on the board this long, then goes to the archive
const HM_STALE_MS = 24 * 3600 * 1000;  // an open window untouched this long is worth closing
const hmWaits = (x) => x.status === 'waiting_answer' || x.status === 'waiting_permission' || (x.pending && x.status === 'done');
const hmPlain = (text) => String(text || '').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\*\*|__|`/g, '')
  .replace(/^\s{0,3}(#{1,6}|>|[-*+])\s+/gm, '').replace(/\s+/g, ' ').trim();
const hmCut = (text, n) => (text.length > n ? text.slice(0, n).replace(/\s+\S*$/, '') + '…' : text);
const hmUnasked = (text) => String(text || '').replace(/\s*(Скажи «подтверждаю»( или «нет»)?\.|Можно\?)\s*$/, '');  // the button says it
const hmBase = (path) => String(path || '').split('/').filter(Boolean).pop() || '';
function hmClock(ms) {
  if (!ms) return '';
  const d = new Date(ms), now = new Date();
  const hm = d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  if (d.toDateString() === now.toDateString()) return hm;
  const yesterday = new Date(now - 86400000).toDateString() === d.toDateString();
  return (yesterday ? 'вчера ' : d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }) + ' ') + hm;
}

// A tool line as the session or the assistant wrote it ("Read: /a/b.py", "mcp__screen__show plan") -> plain words.
const HM_TOOLS = [
  [/^Bash$/, 'Команда'], [/^Read$/, 'Читает'], [/^(Edit|MultiEdit|NotebookEdit)$/, 'Правит'], [/^Write$/, 'Пишет'],
  [/^(Grep|Glob)$/, 'Ищет'], [/^WebSearch$/, 'Ищет в сети'], [/^WebFetch$/, 'Открывает страницу'], [/^(Agent|Task)$/, 'Помощник'],
  [/^SendMessage$/, 'Пишет сессии'], [/^ToolSearch$/, 'Подбирает инструмент'], [/^Skill$/, 'Берёт навык'], [/^Monitor$/, 'Следит'],
  [/^mcp__screen__show$/, 'Показывает на экране'], [/^mcp__screen__/, 'Пульт'], [/^mcp__telegram__/, 'Telegram'],
  [/^mcp__playwright__/, 'Браузер'], [/^mcp__google-sheets__/, 'Таблицы'], [/^mcp__linear[^_]*__/, 'Linear'],
];
function hmTool(text) {
  const m = /^([\w.-]+?)(?::\s*|\s+|$)([\s\S]*)$/.exec(String(text || '').trim());
  if (!m) return { what: '', detail: String(text || '') };
  const name = m[1], hit = HM_TOOLS.find(([re]) => re.test(name));
  let detail = m[2].trim();
  if (/^(Read|Edit|MultiEdit|Write|NotebookEdit)$/.test(name)) detail = hmBase(detail);
  else detail = detail.replace(/\/home\/[^/\s]+/g, '~');
  return { what: hit ? hit[1] : name.replace(/^mcp__[^_]+__/, ''), detail };
}
function hmStep(text) {
  if (/^Спрашивает:/.test(text)) return text;
  const t = hmTool(text);
  if (!t.what) return text;
  if (t.what === 'Команда') return t.detail || 'Команда';
  return t.detail ? `${t.what}: ${t.detail}` : t.what;
}
function hmSwap(old, fresh) {  // put a rebuilt piece in place of the old one without losing what is being typed into it
  const drafts = {}; let focused = null;
  old.querySelectorAll('[data-draft]').forEach((i) => { drafts[i.dataset.draft] = i.value; if (i === document.activeElement) focused = i.dataset.draft; });
  if (old.parentNode) old.replaceWith(fresh);
  fresh.querySelectorAll('[data-draft]').forEach((i) => { if (drafts[i.dataset.draft]) i.value = drafts[i.dataset.draft]; if (i.dataset.draft === focused) i.focus(); });
}

// ---- the voice as it sounds: the microphone while listening, the envelope of each sentence said ---------------------
const hmPulse = (() => {
  let source = null, users = 0, mic = 0, micAt = -1e9, speech = null, tries = 0;
  function open() {
    if (source || !users) return;
    source = new EventSource('/api/pulse');
    source.onopen = () => { tries = 0; };
    source.onmessage = (e) => {
      let d; try { d = JSON.parse(e.data); } catch (err) { return; }
      if (typeof d.mic === 'number') { mic = d.mic; micAt = performance.now(); }
      else if (Array.isArray(d.voice)) speech = { values: d.voice, step: (d.step || 0.05) * 1000, start: performance.now() + 70 };  // the player's latency
    };
    source.onerror = () => {
      if (source.readyState !== EventSource.CLOSED) return;
      source = null; setTimeout(open, Math.min(8000, 1000 * ++tries));
    };
  }
  return {
    use() { users++; open(); },
    drop() { if (--users <= 0 && source) { source.close(); source = null; users = 0; } },
    mic(now) { return now - micAt < 400 ? mic : 0; },
    voice(now) {  // null: no sentence is sounding by what the house said
      if (!speech) return null;
      const at = (now - speech.start) / speech.step, i = Math.floor(at);
      if (i < 0) return 0.05;
      if (i >= speech.values.length) return null;
      const a = speech.values[i], b = speech.values[i + 1] ?? 0;
      return a + (b - a) * (at - i);
    },
  };
})();

// ---- the orb -----------------------------------------------------------------------------------------------------
// A glassy sphere of light. Each state has a motion of its own, so it reads from across the room without the words:
//   resting: blue, breathes slowly;  listening: green, grows, rings go out with the voice heard;
//   thinking: indigo, the light inside swirls and a comet runs round it;  speaking: amber, it swells with each
//   syllable and rings go out with the voice;  asking: amber, a slow ring calls;  no link: grey and still.
// Every quantity glides to its state's value at a rate per second (not per frame), so changes are always smooth.
const HM_LOOKS = {
  IDLE: { core: [150, 206, 255], deep: [44, 66, 128], size: 1, glow: 0.35, swirl: 0.25, wob: 0.012, breathe: 0.03, arc: 0, ring: 0 },
  RECORDING: { core: [170, 240, 196], deep: [26, 120, 96], size: 1.1, glow: 0.7, swirl: 0.5, wob: 0.02, breathe: 0.015, arc: 0, ring: 1.5 },
  FOLLOW_UP: { core: [170, 240, 196], deep: [26, 120, 96], size: 1.05, glow: 0.55, swirl: 0.4, wob: 0.016, breathe: 0.025, arc: 0, ring: 2.4 },
  THINKING: { core: [168, 178, 255], deep: [72, 58, 196], size: 0.94, glow: 0.6, swirl: 1.7, wob: 0.018, breathe: 0.012, arc: 1, ring: 0 },
  SPEAKING: { core: [255, 210, 140], deep: [214, 104, 36], size: 1.06, glow: 0.75, swirl: 0.7, wob: 0.022, breathe: 0, arc: 0, ring: 0 },
  CONFIRMING: { core: [255, 196, 110], deep: [196, 96, 30], size: 1.02, glow: 0.65, swirl: 0.35, wob: 0.015, breathe: 0.04, arc: 0, ring: 1.6 },
  OFFLINE: { core: [128, 132, 148], deep: [48, 50, 64], size: 0.92, glow: 0.12, swirl: 0.05, wob: 0.006, breathe: 0, arc: 0, ring: 0 },
};
function hmOrb() {
  const canvas = el('canvas', { class: 'hm-orb', 'aria-hidden': 'true' });
  const g = canvas.getContext('2d');
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  const look = (s) => HM_LOOKS[s] || HM_LOOKS.IDLE;
  const cur = JSON.parse(JSON.stringify(HM_LOOKS.OFFLINE));
  let state = 'OFFLINE', level = 0, t = 0, swirl = 0, wob = 0, spin = 0, raf = 0, last = 0, seen = true, dpr = 1;
  let rings = [], ringAt = 0, peakAt = 0, prevLevel = 0;
  const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${Math.max(0, Math.min(1, a))})`;
  const mix = (a, b, k) => [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k];
  const size = new ResizeObserver(() => {
    dpr = Math.min(2, window.devicePixelRatio || 1);
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (w && h) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); draw(performance.now()); }
  });
  size.observe(canvas);
  const sight = new IntersectionObserver((e) => { seen = e[0].isIntersecting; kick(); });
  sight.observe(canvas);

  function sound(now) {  // 0..1: the voice heard while listening, the voice said while speaking
    if (state === 'RECORDING' || state === 'FOLLOW_UP') return hmPulse.mic(now);
    if (state === 'SPEAKING') {
      const v = hmPulse.voice(now);  // no envelope from the house: a calm syllable rhythm instead
      return v === null ? 0.28 + 0.32 * Math.abs(Math.sin(t * 6.1) * Math.sin(t * 1.9 + 1)) : v;
    }
    return 0;
  }
  function contour(cx, cy, R, amp) {
    const n = 96;
    g.beginPath();
    for (let i = 0; i <= n; i++) {
      const a = (i / n) * Math.PI * 2;
      const wave = 0.55 * Math.sin(2 * a + wob) + 0.35 * Math.sin(3 * a - wob * 1.3 + 1.7) + 0.2 * Math.sin(5 * a + wob * 1.9 + 0.4);
      const r = R * (1 + amp * wave);
      const x = cx + Math.cos(a) * r, y = cy + Math.sin(a) * r;
      if (i) g.lineTo(x, y); else g.moveTo(x, y);
    }
    g.closePath();
  }
  function draw(now) {
    const w = canvas.width, h = canvas.height;
    if (!w || !h) return;
    const cx = w / 2, cy = h / 2, side = Math.min(w, h);
    const R = side * 0.25 * cur.size * (1 + cur.breathe * Math.sin(t * 1.25)) * (1 + 0.1 * level);
    g.clearRect(0, 0, w, h);
    // the light it casts around
    const glowR = Math.min(R * (1.75 + 0.25 * level), side * 0.5);
    const halo = g.createRadialGradient(cx, cy, R * 0.7, cx, cy, glowR);
    halo.addColorStop(0, rgba(cur.deep, 0.18 + 0.32 * cur.glow + 0.25 * level));
    halo.addColorStop(0.5, rgba(cur.deep, (0.08 + 0.14 * cur.glow) * (1 + level)));
    halo.addColorStop(1, rgba(cur.deep, 0));
    g.fillStyle = halo; g.fillRect(0, 0, w, h);
    // rings going out
    for (const r of rings) {
      const p = (now - r.at) / r.life, e = 1 - Math.pow(1 - p, 3);  // eases out: fast from the surface, slow far away
      g.strokeStyle = rgba(cur.core, (1 - p) * (1 - p) * 0.55 * r.power);
      g.lineWidth = (0.8 + 1.8 * (1 - p)) * dpr;
      const from = R * 1.03, to = Math.max(from, side * 0.47);  // they travel the room there is and fade before the edge
      g.beginPath(); g.arc(cx, cy, from + (to - from) * e, 0, Math.PI * 2); g.stroke();
    }
    // the body: a sphere, lit from the upper left
    const amp = cur.wob + level * 0.022;  // a sphere first: the voice swells it, it barely changes its shape
    contour(cx, cy, R, amp);
    const body = g.createRadialGradient(cx - R * 0.32, cy - R * 0.38, R * 0.08, cx, cy, R * 1.05);
    body.addColorStop(0, rgba(mix(cur.core, [255, 255, 255], 0.18), 1));
    body.addColorStop(0.5, rgba(mix(cur.core, cur.deep, 0.5), 1));
    body.addColorStop(1, rgba(mix(cur.deep, [12, 13, 20], 0.35), 1));
    g.fillStyle = body; g.fill();
    // the light inside: three soft clouds turning, faster as it thinks
    g.save(); contour(cx, cy, R, amp); g.clip();
    g.globalCompositeOperation = 'lighter';
    for (let k = 0; k < 3; k++) {
      const a = swirl * (1 + k * 0.37) + k * 2.1, d = R * (0.28 + 0.12 * Math.sin(swirl * 0.6 + k));
      const x = cx + Math.cos(a) * d, y = cy + Math.sin(a) * d * 0.8;
      const cloud = g.createRadialGradient(x, y, 0, x, y, R * (0.62 + 0.1 * k));
      cloud.addColorStop(0, rgba(k === 1 ? cur.deep : cur.core, 0.12 + 0.2 * level + 0.06 * cur.glow));
      cloud.addColorStop(1, rgba(cur.core, 0));
      g.fillStyle = cloud; g.fillRect(cx - R * 1.2, cy - R * 1.2, R * 2.4, R * 2.4);
    }
    g.restore();
    // the rim and the shine of glass
    contour(cx, cy, R, amp);
    g.strokeStyle = rgba(mix(cur.core, [255, 255, 255], 0.3), 0.22 + 0.25 * level); g.lineWidth = 1.2 * dpr; g.stroke();
    const shine = g.createRadialGradient(cx - R * 0.36, cy - R * 0.44, 0, cx - R * 0.36, cy - R * 0.44, R * 0.5);
    shine.addColorStop(0, 'rgba(255,255,255,.24)'); shine.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = shine; g.beginPath(); g.arc(cx - R * 0.36, cy - R * 0.44, R * 0.5, 0, Math.PI * 2); g.fill();
    // thinking: a comet running round, its tail fading
    if (cur.arc > 0.01) {
      const orbit = R * 1.24, n = 28, tail = Math.PI * 1.15;
      g.lineCap = 'round';
      for (let i = 0; i < n; i++) {
        const a0 = spin - tail * (1 - i / n), a1 = spin - tail * (1 - (i + 1) / n);
        g.strokeStyle = rgba(mix(cur.core, [255, 255, 255], 0.2), cur.arc * Math.pow(i / n, 1.6) * 0.95);
        g.lineWidth = (0.8 + 2.2 * (i / n)) * dpr;
        g.beginPath(); g.arc(cx, cy, orbit, a0, a1); g.stroke();
      }
      g.fillStyle = rgba([255, 255, 255], cur.arc * 0.9);
      g.beginPath(); g.arc(cx + Math.cos(spin) * orbit, cy + Math.sin(spin) * orbit, 2.4 * dpr, 0, Math.PI * 2); g.fill();
    }
  }
  function settle(dt) {  // everything glides to the state's look; colour a little slower than motion
    const k = look(state), fast = 1 - Math.exp(-dt * 5), slow = 1 - Math.exp(-dt * 3);
    for (const key of ['size', 'glow', 'swirl', 'wob', 'breathe', 'arc']) cur[key] += (k[key] - cur[key]) * fast;
    for (const key of ['core', 'deep']) for (let i = 0; i < 3; i++) cur[key][i] += (k[key][i] - cur[key][i]) * slow;
  }
  function frame(now) {
    raf = 0;
    if (!seen || document.hidden) return;
    const dt = Math.min(0.05, (now - (last || now)) / 1000); last = now;
    if (still.matches) { settle(1); level = 0; rings = []; draw(now); return; }
    t += dt;
    settle(dt);
    swirl += dt * cur.swirl; wob += dt * (0.5 + cur.swirl * 0.6); spin += dt * 3.4;
    const want = sound(now);
    level += (want - level) * (1 - Math.exp(-dt * (want > level ? 22 : 7)));
    const k = look(state);
    // rings: with each peak of the voice, and slowly by themselves while it listens or asks
    if (level > 0.32 && level > prevLevel && now - peakAt > 220 && (state === 'RECORDING' || state === 'FOLLOW_UP' || state === 'SPEAKING')) {
      rings.push({ at: now, life: 1500, power: Math.min(1, 0.4 + level) }); peakAt = now;
    }
    prevLevel = level;
    if (k.ring && now - ringAt > k.ring * 1000) { rings.push({ at: now, life: 2200, power: 0.55 }); ringAt = now; }
    rings = rings.filter((r) => now - r.at < r.life);
    draw(now);
    raf = requestAnimationFrame(frame);
  }
  function kick() { if (!raf) { last = 0; raf = requestAnimationFrame(frame); } }
  document.addEventListener('visibilitychange', kick);
  still.addEventListener('change', kick);
  kick();
  return {
    node: canvas,
    set(next) {
      if (next === state) return;
      state = next;
      ringAt = performance.now() - 1e6;  // the first ring of the new state at once
      kick();
    },
    dispose() {
      cancelAnimationFrame(raf); raf = 0; size.disconnect(); sight.disconnect();
      document.removeEventListener('visibilitychange', kick); still.removeEventListener('change', kick);
    },
  };
}

// ---- the assistant: orb, state, the last exchange, the tool in use, the question asked -----------------------------
function hmPresence(opts) {
  const orb = hmOrb();
  const stateText = el('span', { class: 'hm-state-text' }), timer = el('span', { class: 'hm-timer' });
  const state = el('div', { class: 'hm-state' }, el('i'), stateText, timer);
  const heard = el('p', { class: 'hm-heard' });
  const reply = el('div', { class: 'hm-reply', 'aria-live': 'polite' });
  const toolWhat = el('b'), toolDetail = el('span');
  const tool = el('div', { class: 'hm-tool', hidden: '' }, el('i', { 'aria-hidden': 'true' }), toolWhat, toolDetail);
    const askText = el('p', { class: 'hm-ask-text' }), askMore = el('p', { class: 'hm-ask-more' });
  const yes = el('button', { class: 'btn primary', type: 'button', onclick: () => opts.answer(true) }, 'Подтверждаю');
  const no = el('button', { class: 'btn', type: 'button', onclick: () => opts.answer(false) }, 'Нет');
  const ask = el('div', { class: 'hm-ask', hidden: '' }, askText, askMore, el('div', { class: 'row' }, yes, no));
  const node = el('section', { class: 'hm-hero', 'aria-label': 'Ватсон' }, el('div', { class: 'hm-orb-wrap' }, orb.node),
    el('div', { class: 'hm-words' }, state, heard, reply, tool, ask));
  hmPulse.use();
  let stateAt = Date.now(), lastState = '', ticker = 0, keys = {};
  const changed = (name, value) => { if (keys[name] === value) return false; keys[name] = value; return true; };
  const tick = () => {
    const s = Math.round((Date.now() - stateAt) / 1000);
    timer.textContent = lastState === 'THINKING' && s >= 3 ? (s < 60 ? `${s} с` : `${Math.floor(s / 60)} мин ${s % 60} с`) : '';
  };
  ticker = setInterval(tick, 1000);
  return {
    node,
    dispose() { orb.dispose(); clearInterval(ticker); hmPulse.drop(); },
    update(s) {
      const st = s.state || 'OFFLINE';
      if (st !== lastState) { lastState = st; stateAt = Date.now(); node.dataset.state = st; orb.set(st); }
      stateText.textContent = (opts.away && opts.away() && st === 'IDLE') ? 'На связи' : HM_STATE[st] || st;
      tick();
      const entries = s.entries || [];
      let lastHeard = -1;
      for (let i = entries.length - 1; i >= 0; i--) if (entries[i].kind === 'heard') { lastHeard = i; break; }
      const after = entries.slice(lastHeard + 1);
      const heardText = lastHeard >= 0 ? entries[lastHeard].text : '';
      const said = after.filter((e) => e.kind === 'said').map((e) => e.text).join(' ');
      if (changed('heard', heardText)) { heard.textContent = heardText ? `«${hmCut(heardText.replace(/\n📎[^\n]*/g, ''), 220)}»` : ''; heard.hidden = !heardText; }
      const listening = st === 'RECORDING' || st === 'FOLLOW_UP';
      const replyText = said || (listening ? '' : st === 'THINKING' && heardText ? '' : lastHeard < 0
        ? (opts.away && opts.away() ? 'Нажми микрофон и говори или напиши внизу.' : 'Позови по имени или напиши в строке внизу.') : '');
      if (changed('reply', replyText + '|' + listening)) {
        reply.textContent = replyText || (listening ? 'Говори, я слушаю.' : '');
        reply.classList.toggle('quiet', !said || listening);  // while it listens the old answer steps back
        reply.scrollTop = reply.scrollHeight;
        reply.classList.toggle('overflowing', reply.scrollHeight > reply.clientHeight + 2);
      }
      const tools = after.filter((e) => e.kind === 'tool');
      const busy = st === 'THINKING' || st === 'SPEAKING';
      const lastTool = busy && tools.length ? tools[tools.length - 1].text : '';
      if (changed('tool', lastTool)) {
        const tt = hmTool(lastTool);
        toolWhat.textContent = tt.what; toolDetail.textContent = hmCut(tt.detail, 120);
        tool.hidden = !lastTool;
      }
      const q = s.question, queue = s.queue || [];
      if (changed('ask', JSON.stringify([q && q.id, q && q.text, queue.length, st]))) {
        ask.hidden = !q;
        node.classList.toggle('asks', !!q);
        if (q) {
          askText.textContent = hmUnasked(q.text) + (q.remote ? ' (спрошено на телефоне)' : '');
          askMore.textContent = queue.length ? `Ещё ждут ответа: ${queue.length}` : '';
          yes.textContent = q.strict ? 'Подтверждаю' : 'Да';
          yes.disabled = no.disabled = st !== 'CONFIRMING';
        }
      }
    },
  };
}

// ---- the board of sessions ---------------------------------------------------------------------------------------
// opts: open(row) — show the session; resume(row) — continue a closed one (none: it cannot be here);
// reply(name) — a box to pass the session an answer (none: there is no such box here).
function hmSessions(opts) {
  const live = el('div', { class: 'hm-cards' });
  const empty = el('div', { class: 'hm-empty', hidden: '' }, el('b', {}, 'Сессий сейчас нет'),
    el('span', {}, opts.emptyHint || 'Открой новую в списке слева или скажи «Ватсон, открой сессию в проекте…»'));
  const oldCards = el('div', { class: 'hm-cards' });
  const archiveCount = el('span');
  const archive = el('details', { class: 'hm-archive', hidden: '' }, el('summary', {}, 'Архив ', archiveCount), oldCards);
  const node = el('section', { class: 'hm-sessions', 'aria-label': 'Сессии' }, live, empty, archive);
  const cards = new Map();  // id -> {key, node}
  let lastSnap = null;
  const timer = setInterval(() => { if (lastSnap) update(lastSnap); }, 60000);  // the fresh grow old

  function badge(x) {
    const label = { working: 'работает', waiting_answer: 'ждёт тебя', waiting_permission: 'ждёт разрешения', done: 'готово', closed: 'закрыта' }[hmWaits(x) && x.status === 'done' ? 'waiting_answer' : x.status] || x.status;
    const parts = [el('i', { 'aria-hidden': 'true' }), label];
    if (x.status === 'working' || hmWaits(x)) parts.push(' ', since(x.updated_at));
    if (x.agents > 0) parts.push(el('em', {}, `${x.agents} ${x.agents === 1 ? 'помощник' : x.agents < 5 ? 'помощника' : 'помощников'}`));
    return el('span', { class: 'hm-badge' }, ...parts);
  }
  function card(x) {
    const title = x.title || x.name, steps = x.steps || [];
    const head = el('header', {}, badge(x), el('span', { class: 'hm-proj', title: tilde(x.cwd || '') }, hmBase(x.cwd)));
    const parts = [head, el('h4', {}, title)];
    if (x.title && x.title !== x.name) parts.push(el('div', { class: 'hm-sub' }, x.name));
    const goal = hmPlain(x.goal);
    if (goal) parts.push(el('p', { class: 'hm-goal', title: goal }, hmCut(goal, 240)));
    if (steps.length) {
      parts.push(el('ol', { class: 'hm-steps' + (x.plan ? ' plan' : '') }, ...steps.map((st) =>
        el('li', { class: 's-' + st.state }, el('span', {}, x.plan ? st.text : hmStep(st.text))))));
    }
    const nowText = x.fresh && x.status === 'working' ? '' : hmPlain(x.now);
    const nowShown = steps.some((st) => st.state === 'now' && x.now && x.now.includes(st.text.slice(0, 40)));
    if (x.status === 'working' && nowText && !nowShown && x.plan) parts.push(el('p', { class: 'hm-now' }, el('b', {}, 'Сейчас '), hmCut(hmStep(nowText), 160)));
    if (x.status === 'working' && !steps.length) parts.push(el('p', { class: 'hm-now' }, el('b', {}, 'Сейчас '), nowText ? hmCut(hmStep(nowText), 160) : 'берётся за задачу'));
    if (hmWaits(x)) {
      const question = hmPlain(x.reply || x.now);
      const box = el('div', { class: 'hm-q' }, el('p', {}, hmCut(question, 420) || 'Ждёт ответа.'));
      if (x.status === 'waiting_permission') box.append(el('small', {}, x.term ? 'Разрешение даётся в её терминале.' : 'Разрешение даётся в её окне на компьютере.'));
      else if (opts.reply) box.append(opts.reply(x.name));
      parts.push(box);
    }
    if ((x.status === 'done' && !hmWaits(x)) || x.status === 'closed') {
      const result = hmPlain(x.reply);
      parts.push(el('p', { class: 'hm-result' }, el('b', {}, 'Итог '), result ? hmCut(result, 300) : 'ответа не видно'));
    }
    const when = x.status === 'done' ? `закончила в ${hmClock(x.updated_at)}` : x.status === 'closed' ? `закрыта в ${hmClock(x.ended_at)}`
      : x.started_at ? `начата в ${hmClock(x.started_at)}` : '';
    const act = x.status === 'closed' ? (opts.resume ? el('button', { class: 'link', type: 'button', onclick: () => opts.resume(x) }, 'Продолжить') : null)
      : el('button', { class: 'link', type: 'button', onclick: () => opts.open(x) }, hmWaits(x) ? 'Открыть и ответить' : 'Открыть');
    parts.push(el('footer', {}, el('span', {}, when), ...(act ? [act] : [])));
    const node = el('article', { class: 'hm-card hm-st-' + x.status, tabindex: '0', 'aria-label': `${title}: ${badge(x).textContent}` }, ...parts);
    node.addEventListener('click', (e) => {
      if (e.target.closest('input, textarea, button, a, select')) return;
      if (x.status !== 'closed') opts.open(x);
    });
    node.addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target === node && x.status !== 'closed') opts.open(x); });
    return node;
  }
  function place(box, nodes) {  // moved only when the order changed: moving restarts what pulses inside
    const now = [...box.children];
    if (now.length === nodes.length && now.every((n, i) => n === nodes[i])) return;
    box.replaceChildren(...nodes);
  }
  function update(s) {
    lastSnap = s;
    const now = Date.now(), all = s.sessions || [];
    const rankWait = all.filter(hmWaits).sort((a, b) => a.updated_at - b.updated_at);
    const working = all.filter((x) => x.status === 'working').sort((a, b) => b.updated_at - a.updated_at);
    const done = all.filter((x) => x.status === 'done' && !hmWaits(x)).sort((a, b) => b.updated_at - a.updated_at);
    const fresh = done.filter((x) => now - x.updated_at < HM_FRESH_MS), old = done.filter((x) => now - x.updated_at >= HM_FRESH_MS);
    const ended = (s.ended || []).slice().sort((a, b) => b.ended_at - a.ended_at);
    const front = [...rankWait, ...working, ...fresh], back = [...old, ...ended];
    const wanted = new Set();
    const nodeOf = (x) => {
      const id = (x.status === 'closed' ? 'c:' : 'l:') + (x.id || x.name);
      wanted.add(id);
      const key = JSON.stringify([x.status, x.pending, x.updated_at, x.title, x.name, x.goal, x.steps, x.now, x.fresh, x.reply, x.agents, x.term, x.ended_at, x.started_at]);
      const known = cards.get(id);
      if (known && known.key === key) return known.node;
      const fresh = card(x);
      if (known) hmSwap(known.node, fresh);  // the same card, changed: what is typed into it survives
      cards.set(id, { key, node: fresh });
      return fresh;
    };
    const frontNodes = front.map(nodeOf), backNodes = back.map(nodeOf);
    for (const id of [...cards.keys()]) if (!wanted.has(id)) cards.delete(id);
    place(live, frontNodes);
    place(oldCards, backNodes);
    empty.hidden = front.length > 0;
    empty.querySelector('b').textContent = back.length ? 'Сейчас никто не работает' : 'Сессий сейчас нет';
    archive.hidden = !back.length;
    archiveCount.textContent = String(back.length);
  }
  return { node, update, dispose() { clearInterval(timer); } };
}

// ---- the blocks of the plan: who waits, metrics, tasks -------------------------------------------------------------
// A block the assistant fills itself lives in a tile with a fixed id (home-metrics, home-tasks); until there is one,
// the block says what will be there and how to get it.
function hmTileBlock(pick, title, hint) {  // pick(snap) -> the tile of the block, or none
  const body = el('div', { class: 'hm-block-body' });
  const node = el('section', { class: 'hm-block', 'aria-label': title }, el('h3', {}, title), body);
  let seen = -1;
  const fallback = () => body.replaceChildren(...hint());
  return {
    node,
    update(s, derived) {
      const tile = pick(s);
      if (!tile) { seen = -1; if (derived) body.replaceChildren(...derived); else fallback(); return; }
      if (tile.id + tile.version === seen) return;
      seen = tile.id + tile.version;
      fetch(`/api/board/${encodeURIComponent(tile.id)}`).then((r) => (r.ok ? r.json() : Promise.reject(new Error('tile')))).then((full) => {
        if (full.id + full.version !== seen) return;
        node.classList.toggle('framed', full.kind === 'html');
        body.replaceChildren(boardBody(full));
      }).catch(() => { seen = -1; });
    },
  };
}
function hmSide(opts) {
  const waitsBody = el('div', { class: 'hm-block-body' });
  const waits = el('section', { class: 'hm-block hm-waiting', 'aria-label': 'Ждут тебя' }, el('h3', {}, 'Ждут тебя'), waitsBody);
  const metrics = hmTileBlock((s) => (s.board || []).find((t) => t.id === 'home-metrics'), 'Сводка', () => [
    el('p', { class: 'hm-soon' }, 'Здесь будут главные цифры, которые ты попросишь собирать: продажи, регистрации, ошибки, что угодно.'),
    el('p', { class: 'hm-hint' }, 'Скажи, например: «Ватсон, выведи на главную сводку по моему проекту».')]);
  // the tasks of this desk's project (home-tasks shown with its project), or of all on the main desk
  const tasks = hmTileBlock((s) => (s.board || []).find((t) => t.id.startsWith('home-tasks') && (t.project || '') === (s.deskProject || '')),
    'Задачи', () => []);
  metrics.node.classList.add('hm-metrics'); tasks.node.classList.add('hm-tasks');
  let waitKey = '';
  function row(main, sub, act) {
    return el('div', { class: 'hm-item' }, el('div', {}, el('b', {}, main), sub ? el('small', {}, sub) : ''), act || '');
  }
  return {
    waits: waits, metrics: metrics.node, tasks: tasks.node,
    update(s) {
      const sessions = s.sessions || [], q = s.question, queue = s.queue || [];
      const waiting = sessions.filter(hmWaits).sort((a, b) => a.updated_at - b.updated_at);
      const key = JSON.stringify([q && q.id, q && q.text, queue.map((x) => x.id), waiting.map((x) => [x.name, x.status, x.updated_at, x.title]), s.state]);
      if (key !== waitKey) {
        waitKey = key;
        const items = [];
        if (q) items.push(row('Вопрос Ватсона', hmCut(hmUnasked(q.text), 140), el('span', { class: 'hm-pill' }, 'ответь голосом или кнопкой')));
        for (const x of queue) items.push(row('Вопрос в очереди', hmCut(hmUnasked(x.text), 140)));
        for (const x of waiting) {
          const open = el('button', { class: 'link', type: 'button', onclick: () => opts.open(x) }, 'Открыть');
          items.push(row(x.title || x.name, [x.status === 'waiting_permission' ? 'просит разрешения, ' : 'ждёт ответа, ', since(x.updated_at, '', true)], open));
        }
        waitsBody.replaceChildren(...(items.length ? items : [el('p', { class: 'hm-calm' }, 'Никто не ждёт.')]));
        waits.classList.toggle('on', items.length > 0);
      }
      metrics.node.hidden = !!s.deskProject;  // on the main desk only
      metrics.update(s);
      const now = Date.now(), derived = [];
      for (const x of waiting) derived.push(row('Ответить: ' + (x.title || x.name), hmBase(x.cwd), el('button', { class: 'link', type: 'button', onclick: () => opts.open(x) }, 'Ответить')));
      for (const x of sessions.filter((y) => y.status === 'done' && now - y.updated_at > HM_STALE_MS)) {
        derived.push(row('Закрыть окно: ' + (x.title || x.name), 'висит без дела ' + ago(x.updated_at), el('button', { class: 'link', type: 'button', onclick: () => opts.open(x) }, 'Открыть')));
      }
      if (!derived.length) derived.push(el('p', { class: 'hm-calm' }, 'Взять сейчас нечего.'),
        el('p', { class: 'hm-hint' }, 'Задачи из Linear и даты из памяти проектов Ватсон кладёт сюда сам: скажи «собери задачи на главную».'));
      tasks.update(s, derived);
    },
  };
}

// ---- the whole panel -----------------------------------------------------------------------------------------------
function hmHome(opts) {
  const presence = hmPresence(opts);
  const sessions = hmSessions(opts);
  const side = hmSide(opts);
  const title = el('h2', { class: 'hm-title' }, 'Сессии');
  const emptyB = sessions.node.querySelector('.hm-empty span');
  const allHint = emptyB ? emptyB.textContent : '';
  const counts = el('span', { class: 'hm-counts' });
  const board = el('div', { class: 'hm-board' }, el('div', { class: 'hm-board-head' }, title, counts), sessions.node);
  const grid = el('div', { class: 'hm' }, presence.node, side.waits, board, side.metrics, side.tasks);
  return {
    node: grid,
    dispose() { presence.dispose(); sessions.dispose(); },
    update(snap) {
      // A project's desk shows that project only; the main desk (no project) shows everything.
      const desk = (snap.desk && snap.desk.list || []).find((d) => d.name === snap.desk.active);
      const project = (!opts.everything && desk && desk.project) || '';  // the phone: every project at once
      const mine = (x) => !project || x.project === project;
      const s = { ...snap, deskProject: project, sessions: (snap.sessions || []).filter(mine), ended: (snap.ended || []).filter(mine) };
      title.textContent = project ? `Сессии: ${project}` : 'Все сессии';
      if (emptyB) emptyB.textContent = project ? `Сессии этого проекта появятся здесь сами. Открой новую в списке слева или скажи «Ватсон, открой сессию в ${project}».` : allHint;
      presence.update(snap);
      sessions.update(s);
      side.update(s);
      const all = s.sessions || [], working = all.filter((x) => x.status === 'working').length, waiting = all.filter(hmWaits).length;
      counts.textContent = [working ? `работают ${working}` : '', waiting ? `ждут ${waiting}` : ''].filter(Boolean).join(', ');
    },
  };
}
