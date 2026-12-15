'use strict';
// The way to talk to the house from outside it, shared by the phone (/m) and the full screen opened away from home:
// the channel (/api/phone/ws), the voice both ways, the button held to speak and hands-free listening for the name.
// Whatever is asked over it is answered here, not at home.
//
// watsonLink(opts) -> link. opts (all optional but the elements):
//   hint: the element where it says what goes on; hintClass: its base class
//   mic, drop: the button held to speak and the one that throws a recording away
//   wake, wakeText: the hands-free switch and its label
//   houseState(): the house's state now ('THINKING'...), files(): the paths attached to the next spoken request
//   onState(state | null): the channel told the state (null: the channel is down)
//   onSpoken(id): all the sound of a text said again has come; onFailed(): a text said again will not be
//   onQuiet(): the last sound here has ended; onPress(): the button was pressed; onAsked(): a request has gone up
function watsonLink(opts) {
  const noop = () => {};
  const on = { houseState: () => null, files: () => [], onState: noop, onSpoken: noop, onFailed: noop, onQuiet: noop, onPress: noop, onAsked: noop, ...opts };

  function hint(text, kind) {
    const h = on.hint; if (!h) return;
    h.textContent = text || ''; h.className = (on.hintClass || '') + (kind ? ' ' + kind : '');
  }

  // ---- the channel to the house: typed and spoken requests go up, the voice comes down ---------------------------
  // The state comes down this channel too, with a ping every 10 s: 25 s of silence means the connection died
  // (the device slept, the network changed) though the browser still calls it open, so it is made anew.
  let ws = null, wsTries = 0, wsTimer = 0, heardAt = 0, waiting = [], wsState = null, started = false;
  const DEAD_MS = 25000;
  function channel() {
    started = true;
    if (ws && ws.readyState <= 1 && Date.now() - heardAt < DEAD_MS) return;  // alive, or already connecting
    if (ws) { const old = ws; ws = null; old.onclose = null; try { old.close(); } catch (e) { /* gone already */ } }
    clearTimeout(wsTimer);
    const sock = ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/phone/ws`);
    sock.binaryType = 'arraybuffer';
    heardAt = Date.now();
    let rate = 24000;
    sock.onopen = () => {
      wsTries = 0; heardAt = Date.now(); seen();
      for (const item of waiting.splice(0)) sock.send(item);  // what was sent while the channel was down
      if (on.hint && on.hint.textContent === 'Переподключаюсь…') hint('');
    };
    sock.onmessage = (e) => {
      heardAt = Date.now();
      if (typeof e.data !== 'string') return voice.play(new Int16Array(e.data), rate);
      const told = JSON.parse(e.data);
      if (told.state) { wsState = told.state; on.onState(told.state); }
      else if (told.ping) { /* only proves the line is alive */ }
      else if (told.audio) rate = told.audio;
      else if ('wake' in told) handsFree.answered(told.wake, told.rest);
      else if ('heard' in told) { hint(told.heard ? '' : 'Не разобрал. Скажи ещё раз, чуть громче.', told.heard ? '' : 'bad'); handsFree.heard(told.heard); }
      else if ('spoken' in told) on.onSpoken(told.spoken);
      else if (told.error) { hint(told.error, 'bad'); on.onFailed(); }
    };
    sock.onclose = (e) => {
      if (sock !== ws) return;
      on.onFailed(); handsFree.dropped();
      if (e.code === 1008) return location.replace('/login');
      wsState = null;
      on.onState(null);
      wsTimer = setTimeout(channel, Math.min(5000, 500 * ++wsTries));
    };
  }
  const online = () => ws && ws.readyState === 1 && Date.now() - heardAt < DEAD_MS;
  setInterval(() => { if (started && !document.hidden && !online()) channel(); }, 3000);
  // Send now, or as soon as the channel is back; refused only if it does not come back in 10 s.
  function upload(item) {
    if (online()) { ws.send(item); return true; }
    waiting.push(item); channel(); hint('Переподключаюсь…');
    setTimeout(() => { if (waiting.includes(item)) { waiting = waiting.filter((x) => x !== item); hint('Нет связи с домом: не отправил.', 'bad'); } }, 10000);
    return true;
  }
  function send(obj) {  // a word that is of no use later: now or never
    if (!online()) return false;
    ws.send(JSON.stringify(obj)); return true;
  }
  // The house sends a notification only to a device whose app is not on its screen: tell it which this one is.
  function seen() { send({ visible: !document.hidden }); }
  function say(text, withVoice, files) {
    return upload(JSON.stringify(files && files.length ? { say: text, voice: !!withVoice, files } : { say: text, voice: !!withVoice }));
  }
  function saySound(sound) {  // a spoken request: the files attached go just before its sound
    const files = on.files();
    if (files.length) upload(JSON.stringify({ files }));
    upload(sound.buffer);
  }

  // ---- voice: the microphone and the speaker -----------------------------------------------------------------------
  const voice = (() => {
    let ctx = null, stream = null, node = null, source = null, chunks = null, playAt = 0, playing = [], ear = null;
    const unlock = () => {  // an audio context starts only from a touch
      if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
      if (ctx.state === 'suspended') ctx.resume();
      return ctx;
    };
    async function open() {
      if (stream) return true;
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      source = ctx.createMediaStreamSource(stream);
      node = ctx.createScriptProcessor(4096, 1, 1);
      node.onaudioprocess = (e) => {
        const frame = new Float32Array(e.inputBuffer.getChannelData(0));
        if (chunks) chunks.push(frame);
        else if (ear) ear(frame);  // listening for the name: only while no recording is being made by hand
      };
      const mute = ctx.createGain(); mute.gain.value = 0;  // the node runs only when it leads somewhere
      source.connect(node); node.connect(mute); mute.connect(ctx.destination);
      return true;
    }
    function close() {
      if (stream) stream.getTracks().forEach((t) => t.stop());
      if (node) node.disconnect(); if (source) source.disconnect();
      stream = node = source = null;
    }
    function to16k(parts, from) {  // average the samples that fall into each output sample: enough of a filter for speech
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
    return {
      unlock, open, to16k,
      get rate() { return ctx ? ctx.sampleRate : 48000; },
      set ear(fn) { ear = fn; },
      get micOpen() { return !!stream; },
      beep() {  // the name was heard: a short rising tone, then the request is recorded
        if (!ctx) return;
        const o = ctx.createOscillator(), g = ctx.createGain(), t = ctx.currentTime;
        o.frequency.setValueAtTime(660, t); o.frequency.linearRampToValueAtTime(990, t + 0.12);
        g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.25, t + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + 0.2);
        o.connect(g); g.connect(ctx.destination); o.start(t); o.stop(t + 0.22);
      },
      async start() { unlock(); this.stop(); await open(); chunks = []; },
      finish() {  // -> the recording as int16 at 16 kHz, or null when nothing was being recorded
        const got = chunks; chunks = null;
        return got ? to16k(got, ctx.sampleRate) : null;
      },
      cancel() { chunks = null; },
      release: close,
      play(samples, rate) {
        if (!ctx) return;  // nothing was ever touched: no sound allowed yet, the text is on the screen
        const buffer = ctx.createBuffer(1, samples.length, rate), data = buffer.getChannelData(0);
        for (let i = 0; i < samples.length; i++) data[i] = samples[i] / 32768;
        const src = ctx.createBufferSource(); src.buffer = buffer; src.connect(ctx.destination);
        playAt = Math.max(playAt, ctx.currentTime + 0.05);
        src.start(playAt); playAt += buffer.duration + 0.12;
        playing.push(src); src.onended = () => { playing = playing.filter((p) => p !== src); if (!playing.length) on.onQuiet(); };
      },
      stop() { for (const p of playing) { try { p.stop(); } catch (e) { /* already over */ } } playing = []; playAt = 0; },
      get speaking() { return playing.length > 0; },
    };
  })();

  // ---- the button: tap it and it listens until the next tap; hold it and it listens while held -------------------
  // Pull it up while holding and the finger may go. The tap is the plain way: a long press belongs to the phone
  // itself on some of them (search, selection), and nothing here may depend on it.
  const mic = on.mic;
  let holding = false, heldAt = 0, heldY = 0, locked = false, limit = 0;
  const LOCK_PX = 40, TAP_MS = 400, MAX_MS = 80000;  // the house takes 90 s at most
  const SAYS = { held: 'Говори. Отпусти, чтобы отправить.', locked: 'Слушаю. Нажми кнопку ещё раз, чтобы отправить.' };
  const noMic = () => !navigator.mediaDevices || !window.isSecureContext;
  const refused = (err) => hint(err && err.name === 'NotAllowedError' ? 'Нет доступа к микрофону: разреши его этому сайту в настройках браузера.' : 'Микрофон не открылся.', 'bad');
  async function press(y) {
    if (locked) return finish(false);  // listening by itself: a tap sends
    if (holding) return;
    if (noMic()) return hint('Микрофон доступен только по защищённому адресу (https).', 'bad');
    holding = true; heldAt = Date.now(); heldY = y;
    on.onPress();
    mic.classList.add('held');
    try {
      await voice.start();
      if (!holding) { voice.cancel(); return hint('Микрофон разрешён. Нажми кнопку и говори.'); }  // the permission dialog ate the press
      hint(locked ? SAYS.locked : SAYS.held, 'live');
      clearTimeout(limit); limit = setTimeout(() => finish(false), MAX_MS);
      if (navigator.vibrate) navigator.vibrate(12);
    } catch (err) {
      holding = false; locked = false; mic.classList.remove('held', 'locked'); document.body.classList.remove('rec');
      refused(err);
    }
  }
  function lock() {
    locked = true;
    mic.classList.add('locked'); document.body.classList.add('rec');
    hint(SAYS.locked, 'live');
  }
  function move(y) { if (holding && !locked && heldY - y > LOCK_PX) { lock(); if (navigator.vibrate) navigator.vibrate([10, 40, 10]); } }
  function letGo() {
    if (!holding || locked) return;  // locked: the finger may go, it keeps listening
    if (Date.now() - heldAt < TAP_MS) return lock();  // a tap, not a hold: listen until the next tap
    finish(false);
  }
  function finish(cancelled) {
    if (!holding) return;
    holding = false; locked = false; clearTimeout(limit);
    mic.classList.remove('held', 'locked'); document.body.classList.remove('rec');
    const sound = voice.finish();
    if (!sound) return;
    if (cancelled) return hint('');
    if (sound.length < 4000) return hint('Слишком коротко: ничего не отправил.');
    saySound(sound);
    if (online()) hint('Распознаю…');
    on.onAsked();
  }
  if (mic) {
    // A finger: touch events, taken away from the browser entirely (no long-press menu, selection or search, no scrolling).
    const quiet = { passive: false };
    mic.addEventListener('touchstart', (e) => { e.preventDefault(); press(e.changedTouches[0].clientY); }, quiet);
    mic.addEventListener('touchmove', (e) => { e.preventDefault(); move(e.changedTouches[0].clientY); }, quiet);
    mic.addEventListener('touchend', (e) => { e.preventDefault(); letGo(); }, quiet);
    mic.addEventListener('touchcancel', () => { if (holding && !locked) lock(); });  // the phone took the gesture: keep what is being said
    // A mouse or a pen.
    mic.addEventListener('pointerdown', (e) => { if (e.pointerType === 'touch') return; e.preventDefault(); try { mic.setPointerCapture(e.pointerId); } catch (err) { /* fine */ } press(e.clientY); });
    mic.addEventListener('pointermove', (e) => { if (e.pointerType !== 'touch') move(e.clientY); });
    mic.addEventListener('pointerup', (e) => { if (e.pointerType !== 'touch') letGo(); });
    for (const kind of ['contextmenu', 'selectstart', 'dragstart']) mic.addEventListener(kind, (e) => e.preventDefault());
  }
  if (on.drop) on.drop.addEventListener('click', () => finish(true));
  document.addEventListener('visibilitychange', () => {
    if (!started) return;
    if (document.hidden) { finish(true); voice.cancel(); voice.release(); }
    seen();
  });

  // ---- hands-free: it listens by itself and takes a phrase that starts with the name -----------------------------
  // Every phrase the microphone catches (a simple loudness gate, no words here) goes to the house marked {"wake": n};
  // the house hears it with its own ear and answers whether it was called. The name with a request: the request is
  // taken there and then. The name alone: a beep, and the next phrase is the request, sent as if the button had been
  // pressed. A browser listens only while the page is open and on the screen: so the screen is kept on.
  const handsFree = (() => {
    const bar = on.wake, label = on.wakeText;
    const SAY = { off: 'Без рук', name: 'Слушаю имя', heard: 'Услышал — говорите', check: 'Слушаю имя', paused: 'Пауза: Ватсон занят' };
    const FLOOR0 = 0.006, MIN_THR = 0.012, PRE_S = 0.35, TAIL_S = 0.8, NAME_MAX_S = 14, ASK_MAX_S = 60, ASK_WAIT_S = 7, ECHO_S = 0.8;
    let live = false, phase = 'off', marks = 0, pending = 0, pendingAt = 0, held = null, wakeLock = null;  // held: a phrase caught while the house was still hearing the one before
    let floor = FLOOR0, pre = [], phrase = null, loud = 0, voiced = 0, quiet = 0, spokeAt = 0, waitTimer = 0;
    const secs = (frames) => frames.reduce((n, f) => n + f.length, 0) / voice.rate;
    function busy() {  // he is talking (here or at home), or thinking about a request: not a time to listen
      if (voice.speaking) { spokeAt = Date.now(); return true; }
      if (Date.now() - spokeAt < ECHO_S * 1000) return true;  // the tail of his voice in the room
      return holding || document.hidden || ['SPEAKING', 'THINKING', 'CONFIRMING'].includes(on.houseState());
    }
    function paint() {
      if (!bar) return;
      const shown = !live ? 'off' : phase === 'heard' ? 'heard' : busy() ? 'paused' : 'name';
      bar.setAttribute('aria-pressed', String(live));
      bar.dataset.phase = shown;
      if (label) label.textContent = SAY[shown];
    }
    function reset() { phrase = null; loud = voiced = quiet = 0; pre = []; }
    function toName() { phase = 'name'; held = null; clearTimeout(waitTimer); reset(); paint(); }
    function frame(f) {
      if (!live) return;
      if (busy()) { reset(); paint(); return; }
      let sum = 0; for (let i = 0; i < f.length; i++) sum += f[i] * f[i];
      const rms = Math.sqrt(sum / f.length), thr = Math.max(MIN_THR, floor * 3), dur = f.length / voice.rate;
      if (!phrase) {
        floor = rms > floor ? floor * 0.97 + rms * 0.03 : floor * 0.8 + rms * 0.2;  // the room's own noise, slow to rise
        pre.push(f); while (secs(pre) > PRE_S) pre.shift();
        loud = rms > thr ? loud + 1 : 0;
        if (loud >= 2) { phrase = pre; pre = []; voiced = 2 * dur; quiet = 0; clearTimeout(waitTimer); if (phase === 'heard' && bar) bar.dataset.phase = 'heard'; }
        return;
      }
      phrase.push(f);
      if (rms > thr * 0.6) { quiet = 0; voiced += dur; } else quiet += dur;
      const long = secs(phrase), max = phase === 'heard' ? ASK_MAX_S : NAME_MAX_S;
      if (quiet >= TAIL_S || long >= max) {
        const got = phrase, spoke = voiced; reset();  // reset() clears voiced: judge the phrase by what it was
        if (spoke >= 0.3) sendPhrase(got);
      }
    }
    function sendPhrase(frames) {
      if (!online()) return;
      if (pending) { held = frames; return; }  // said right after the name: kept until the house says what the name was
      const sound = voice.to16k(frames, voice.rate);
      if (phase === 'heard') {  // the request after the name: a turn, the same as from the button
        saySound(sound);
        phase = 'asked'; pending = -1; pendingAt = Date.now(); hint('Распознаю…'); on.onAsked(); paint();
        return;
      }
      pending = ++marks; pendingAt = Date.now();
      ws.send(JSON.stringify({ wake: pending }));
      ws.send(sound.buffer);
    }
    function called() {  // the name alone: the request comes next
      phase = 'heard'; paint();
      if (navigator.vibrate) navigator.vibrate(15);
      if (held) { const next = held; held = null; reset(); return sendPhrase(next); }  // it was already said: no beep, no wait
      reset();
      voice.beep(); spokeAt = Date.now() - ECHO_S * 1000 + 300;  // not the beep itself
      clearTimeout(waitTimer);
      waitTimer = setTimeout(() => { if (phase === 'heard' && !phrase) { hint('Не дождался просьбы. Скажи «Ватсон» ещё раз.'); toName(); } }, ASK_WAIT_S * 1000);
    }
    async function keepScreen() {
      if (!live || wakeLock || document.hidden || !('wakeLock' in navigator)) return;
      try { wakeLock = await navigator.wakeLock.request('screen'); wakeLock.addEventListener('release', () => { wakeLock = null; }); } catch (e) { /* low battery, or not allowed: it listens until the screen goes off */ }
    }
    async function ears() {  // the microphone, opened again after the page came back
      try { voice.unlock(); await voice.open(); voice.ear = frame; return true; } catch (err) { refused(err); return false; }
    }
    async function start() {
      if (noMic()) return hint('Микрофон доступен только по защищённому адресу (https).', 'bad');
      live = true; paint();
      if (!(await ears())) { stop(); return; }
      toName(); keepScreen();
      hint('Скажи «Ватсон» и просьбу. Работает, пока страница открыта и на экране.');
    }
    function stop() {
      live = false; phase = 'off'; pending = 0; clearTimeout(waitTimer); reset(); voice.ear = null;
      if (wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; }
      if (!holding) voice.release();
      paint();
    }
    if (bar) bar.addEventListener('click', () => (live ? stop() : start()));
    document.addEventListener('visibilitychange', async () => {
      if (!live) return;
      if (document.hidden) { pending = 0; reset(); if (phase === 'heard' || phase === 'asked') phase = 'name'; paint(); return; }
      if (await ears()) { toName(); keepScreen(); }
    });
    setInterval(() => {
      if (!live) return;
      if (pending && Date.now() - pendingAt > 30000) { pending = 0; toName(); }  // no answer from the house: listen again
      paint();
    }, 500);  // "paused" ends by itself when he falls silent
    paint();
    return {
      get on() { return live; },
      answered(mark, rest) {  // the house about an overheard phrase: null: not called; '': the name alone; else taken
        if (!live || mark !== pending) return;
        pending = 0;
        if (rest === '') return called();
        if (rest) { toName(); on.onAsked(); return; }
        if (held) { const next = held; held = null; sendPhrase(next); }  // not called: the phrase after it may be
      },
      heard() { if (live && phase === 'asked') { pending = 0; toName(); } },  // the request after the name has been heard
      dropped() { if (live) { pending = 0; toName(); } },  // the channel broke: whatever was being waited for is lost
    };
  })();

  return {
    channel, online, upload, send, seen, say, saySound, hint, voice, handsFree,
    get holding() { return holding; },
    get state() { return wsState; },  // what the channel last told: fresher than the event stream
  };
}
