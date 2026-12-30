/* AI tutor voice call - browser side. No external dependencies.
 * Flow: Call tap (user gesture: AudioContext unlock + mic permission) -> listen with a small
 * energy VAD -> cut your speech into SEGMENTS at short pauses and transcribe each in the background
 * (/api/segment) -> when the accumulated text ends with the end phrase ("that's over for now"), after a silence
 * timeout or on Send: ONE text turn (/api/text-turn) -> stream NDJSON reply (sentences, per-sentence WAV audio)
 * -> play gaplessly with WebAudio -> listen again. */
(function () {
  'use strict';

  // END-OF-UTTERANCE PHRASE mode: a pause of SEGMENT_SILENCE_MS only closes a SEGMENT (sent to /api/segment and
  // transcribed in the background while you keep talking). The turn goes to the agent when the accumulated text ends
  // with the end phrase, after the silence timeout, or with the Send button (see turn.js).
  var SEGMENT_SILENCE_MS = 900;     // pause that closes a segment (NOT the end of your turn)
  var MAX_SEGMENT_MS = 30000;       // cut a segment that never pauses (server limit is 60 s)
  var SEG_REQUEST_TIMEOUT_MS = 45000;
  var IDLE_RESTART_MS = 7000;       // while nobody speaks, restart the recorder (bounded pre-roll)
  var AFTER_PLAYBACK_MS = 250;      // let the tail of the tutor's voice fade before listening again
  var ACC_TICK_MS = 200;            // how often the hint / countdown / send decision is refreshed

  // Pass-through service worker (no caching), only so the browser offers a real "Install app".
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(function () {});

  var Vad = window.TutorVad, Turn = window.TutorTurn;
  var meta = function (n) { var m = document.querySelector('meta[name="' + n + '"]'); return m ? m.content : ''; };
  var TUTOR = meta('tutor-name') || 'Tutor';
  var HAS_CONTEXT = meta('tutor-context') === '1';   // optional read-only context project configured on the server
  var $ = function (id) { return document.getElementById(id); };
  var el = {
    orb: $('orb'), stateText: $('stateText'), log: $('log'), notice: $('notice'), timer: $('timer'),
    call: $('callBtn'), mute: $('muteBtn'), mode: $('mode'), model: $('model'), effort: $('effort'), restart: $('restartBtn'), voice: $('voice'), barge: $('barge'), reset: $('resetBtn'), news: $('newsBtn'),
    accBar: $('accBar'), accHint: $('accHint'), send: $('sendBtn'), clear: $('clearBtn'), phrase: $('phrase')
  };

  el.news.hidden = !HAS_CONTEXT;                    // the button only exists with a context project

  var st = {
    state: 'idle', muted: false, ctx: null, stream: null, analyser: null, buf: null, bytes: null,
    vadTimer: null, lastTick: 0, clockTimer: null, callStart: 0,
    rec: null, recChunks: [], recStart: 0, recMime: Vad.pickRecorderMime(window.MediaRecorder), hearStart: 0,
    turnId: 0, abort: null, streamDone: true, pending: 0, playChain: Promise.resolve(), nextTime: 0,
    sources: new Set(), alBubble: null, wake: null, turnModel: '', turnEffort: '', restarting: false,
    // phrase mode: one accumulator per turn; accGen invalidates replies of cleared / sent turns
    acc: Turn.createAccumulator({}), accGen: 0, segCtl: new Set(), segVoiced: 0, swapping: false,
    liveBubble: null, lastAccTick: 0, serverPhrase: Turn.DEFAULT_PHRASE, textTurn: false,
    turnInfo: null,
    outAnalyser: null, outBuf: null          // loudness of the tutor's voice (drives the curve; not the mic analyser)
  };
  var vadListen = Vad.createVad({ startMs: 120, endSilenceMs: SEGMENT_SILENCE_MS, minVoicedMs: 350 });
  var vadBarge = Vad.createVad({ startMs: 350, endSilenceMs: 800, minVoicedMs: 350, startMult: 3, startFloor: 0.05 });

  // On-device speech recognition (stt-client.js): loaded only when the server offers it, otherwise `stt` stays null and
  // every segment goes to the server as audio.
  var stt = null;
  if (meta('tutor-stt') === '1') {
    var sttScript = document.createElement('script');
    sttScript.src = '/stt-client.js';
    sttScript.onload = function () { stt = window.TutorStt.create(); };
    document.head.appendChild(sttScript);
  }

  // ---------------------------------------------------------------- settings
  function loadSetting(k) { try { return localStorage.getItem('alcall.' + k) === '1'; } catch (e) { return false; } }
  function saveSetting(k, v) { try { localStorage.setItem('alcall.' + k, v ? '1' : '0'); } catch (e) { /* private mode */ } }
  function loadStr(k, d) { try { return localStorage.getItem('alcall.' + k) || d; } catch (e) { return d; } }
  function saveStr(k, v) { try { localStorage.setItem('alcall.' + k, v); } catch (e) { /* private mode */ } }
  // modes: chat = no corrections, tutor (default) = recasts + one gentle tip, strict = correct everything,
  // interview = job-interview practice (grounded in the optional context project when one is configured)
  var savedMode = loadStr('mode', 'tutor');
  el.mode.value = ['chat', 'tutor', 'strict', 'interview'].indexOf(savedMode) >= 0 ? savedMode : 'tutor';
  el.mode.onchange = function () { saveStr('mode', el.mode.value); };
  // model: Sonnet (default) or Haiku, remembered per browser, sent with every turn as X-Model (the server checks it
  // against an allowlist). One OpenCode session serves both, so switching mid-conversation keeps the history.
  var MODELS = { sonnet: 'Sonnet', haiku: 'Haiku' };
  var savedModel = loadStr('model', 'sonnet');
  el.model.value = MODELS[savedModel] ? savedModel : 'sonnet';
  el.model.onchange = function () {
    saveStr('model', el.model.value);
    if (st.state !== 'idle') addMsg('sys', 'Model: ' + MODELS[el.model.value] + ' (from the next turn)');
  };
  // effort: reasoning depth = an OpenCode model variant (#low / #medium / #high). "default" adds nothing (the server's
  // AI_TUTOR_EFFORT, normally no variant). Remembered per browser, sent with every turn as X-Effort (server allowlist).
  var EFFORTS = { 'default': 'default', low: 'low', medium: 'medium', high: 'high' };
  var savedEffort = loadStr('effort', 'default');
  el.effort.value = EFFORTS[savedEffort] ? savedEffort : 'default';
  el.effort.onchange = function () {
    saveStr('effort', el.effort.value);
    if (st.state !== 'idle') addMsg('sys', 'Effort: ' + el.effort.value + ' (from the next turn)');
  };
  function effortTag(e) { return e && e !== 'default' && EFFORTS[e] ? ' · ' + e : ''; }   // " · low" (nothing for default)
  el.barge.checked = loadSetting('barge');
  el.barge.onchange = function () { saveSetting('barge', el.barge.checked); };
  el.voice.onchange = function () { saveStr('voice', el.voice.value); };
  // end phrase: server default (env AL_VOICE_END_PHRASE), optionally overridden per browser (empty field = server default)
  el.phrase.value = loadStr('phrase', '');
  function applyPhrase() { st.acc.configure({ phrase: el.phrase.value.trim() || st.serverPhrase }); }
  el.phrase.onchange = function () { saveStr('phrase', el.phrase.value.trim()); applyPhrase(); };
  el.phrase.oninput = applyPhrase;
  fetch('/api/voices', { credentials: 'same-origin' }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
    if (!d || !d.voices) return;
    if (d.end_phrase) { st.serverPhrase = d.end_phrase; el.phrase.placeholder = d.end_phrase; }
    if (d.end_timeout_ms) st.acc.configure({ timeoutMs: d.end_timeout_ms });
    applyPhrase();
    var want = loadStr('voice', ''), has = false;
    el.voice.innerHTML = '';
    d.voices.forEach(function (v) {
      var o = document.createElement('option');
      o.value = v.id; o.textContent = v.label + (v.id === d.default ? ' (default)' : '');
      el.voice.appendChild(o); if (v.id === want) has = true;
    });
    el.voice.value = has ? want : d.default;
  }).catch(function () { /* voice list is optional */ });

  // ---------------------------------------------------------------- voice curve (top bar)
  // A rainbow line. It moves only while the tutor speaks (height follows the real loudness of the played voice)
  // and while thinking (a small ripple travels along it); otherwise it eases to an almost flat line and the
  // animation loop stops. No loop either when the page is hidden or the user prefers reduced motion.
  function readOutRms() {
    var an = st.outAnalyser, buf = st.outBuf, sum = 0, i, v;
    if (!an) return 0;
    var isFloat = buf instanceof Float32Array;
    if (isFloat) an.getFloatTimeDomainData(buf); else an.getByteTimeDomainData(buf);
    for (i = 0; i < buf.length; i++) { v = isFloat ? buf[i] : (buf[i] - 128) / 128; sum += v * v; }
    return Math.sqrt(sum / buf.length);
  }
  function createCurve(canvas) {
    var g = canvas.getContext('2d');
    var REST = { idle: 0.05, muted: 0.03, listening: 0.1, hearing: 0.18, thinking: 0.05, speaking: 0.07 };
    var motion = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
    var state = 'idle', raf = 0, last = 0, time = 0, level = 0, amp = REST.idle, alpha = 0.35, w = 0, h = 0, dpr = 1;
    function targetAlpha() { return state === 'idle' || state === 'muted' ? 0.35 : state === 'speaking' ? 1 : 0.8; }
    function moving() { return state === 'speaking' || state === 'thinking'; }
    function draw() {
      if (!g || !w || !h) return;
      var still = motion.matches;
      var a = still ? (state === 'speaking' ? 0.55 : REST[state]) : amp;
      var half = h / 2 - 3, i, x, y, env, grad, hue = time * 18;          // one full colour cycle in 20 s
      var ripple = state === 'thinking' && !still ? (time / 1.8 % 1) * 1.4 - 0.2 : null;
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, w, h);
      grad = g.createLinearGradient(0, 0, w, 0);
      for (i = 0; i <= 6; i++) grad.addColorStop(i / 6, 'hsl(' + Math.round((hue + i * 55) % 360) + ',90%,64%)');
      g.beginPath();
      for (i = 0; i <= 96; i++) {
        x = i / 96;
        env = Math.sin(Math.PI * x);                                      // both ends stay on the middle line
        y = a * env * (0.62 * Math.sin(x * 8.2 - time * 2.6) + 0.28 * Math.sin(x * 17 + time * 1.9 + 1.7) +
                       0.14 * Math.sin(x * 26 - time * 3.3));
        if (ripple !== null) y += 0.4 * Math.exp(-Math.pow((x - ripple) / 0.09, 2)) * Math.sin((x - ripple) * 40);
        if (i) g.lineTo(x * (w - 4) + 2, h / 2 + half * y); else g.moveTo(2, h / 2 + half * y);
      }
      g.strokeStyle = grad; g.lineCap = 'round'; g.lineJoin = 'round';
      var al = still ? targetAlpha() : alpha;
      g.globalAlpha = al * 0.2; g.lineWidth = 6; g.stroke();             // soft glow
      g.globalAlpha = al; g.lineWidth = 2.25; g.stroke();
    }
    function stop() { if (raf) cancelAnimationFrame(raf); raf = 0; }
    function frame(now) {
      var dt = Math.max(0, Math.min(100, now - last)) / 1000; last = now;
      time += dt;
      var heard = state === 'speaking' ? Math.min(1, Math.max(0, readOutRms() - 0.008) / 0.17) : 0;
      level += (heard - level) * (1 - Math.exp(-dt / (heard > level ? 0.09 : 0.28)));   // quick rise, slow fall
      var want = REST[state] + (state === 'speaking' ? 0.93 * level : 0);
      amp += (want - amp) * (1 - Math.exp(-dt / 0.12));
      alpha += (targetAlpha() - alpha) * (1 - Math.exp(-dt / 0.15));
      var settled = !moving() && Math.abs(want - amp) < 0.005 && Math.abs(targetAlpha() - alpha) < 0.01;
      if (settled) { amp = want; alpha = targetAlpha(); }
      draw();
      raf = settled ? 0 : requestAnimationFrame(frame);
    }
    function refresh() {                        // after a change of state / visibility / motion preference
      if (state === 'idle' || motion.matches || document.hidden) {          // nothing may move: one static picture
        stop(); level = 0; amp = REST[state]; alpha = targetAlpha(); draw(); return;
      }
      if (!raf) { last = performance.now(); raf = requestAnimationFrame(frame); }
    }
    function resize() {
      dpr = window.devicePixelRatio || 1;
      w = canvas.clientWidth; h = canvas.clientHeight;
      var pw = Math.round(w * dpr), ph = Math.round(h * dpr);
      if (canvas.width !== pw || canvas.height !== ph) { canvas.width = pw; canvas.height = ph; }
      draw();
    }
    if (window.ResizeObserver) new ResizeObserver(resize).observe(canvas);
    window.addEventListener('resize', resize);  // also covers a devicePixelRatio change
    document.addEventListener('visibilitychange', refresh);
    if (motion.addEventListener) motion.addEventListener('change', refresh);
    resize();
    return { set: function (s) { state = s; refresh(); } };
  }
  var curve = createCurve($('wave'));

  // ---------------------------------------------------------------- UI
  var LABELS = { idle: 'Ready', listening: 'Listening…', hearing: 'Hearing you…', thinking: 'Thinking…', speaking: TUTOR + ' is speaking…' };
  function setState(s) {
    st.state = s;
    var shown = (st.muted && (s === 'listening' || s === 'hearing')) ? 'muted' : s;
    el.orb.className = 'orb ' + shown;
    curve.set(shown);
    var label = shown === 'muted' ? 'Muted' : LABELS[s];
    if (s === 'thinking') {                                  // which model (and effort) is answering
      var mdl = MODELS[st.turnModel || el.model.value] + effortTag(st.turnEffort || el.effort.value);
      label += ' (' + mdl + ')';
    }
    el.stateText.textContent = label;
  }
  function addMsg(kind, text, who) {
    var d = document.createElement('div');
    d.className = 'msg ' + kind;
    if (who) { var s = document.createElement('small'); s.textContent = who; d.appendChild(s); }
    var t = document.createElement('span'); t.className = 'txt'; t.textContent = text; d.appendChild(t);
    el.log.appendChild(d);
    el.log.scrollTop = el.log.scrollHeight;
    return d;
  }
  function appendAl(text) {
    if (!st.alBubble) st.alBubble = addMsg('al', text, TUTOR + (MODELS[st.turnModel] ? ' · ' + MODELS[st.turnModel] + effortTag(st.turnEffort) : ''));
    else { var t = st.alBubble.querySelector('.txt'); t.textContent += ' ' + text; el.log.scrollTop = el.log.scrollHeight; }
  }
  function notice(msg) { el.notice.textContent = msg; el.notice.hidden = !msg; }
  function fmt(ms) { var s = Math.floor(ms / 1000); return ('0' + Math.floor(s / 60)).slice(-2) + ':' + ('0' + (s % 60)).slice(-2); }

  // ---------------------------------------------------------------- audio out
  function unlockAudio(ctx) {            // must run synchronously inside the tap handler (iOS)
    try { if (ctx.resume) ctx.resume(); } catch (e) { /* ignore */ }
    try {
      var b = ctx.createBuffer(1, 1, 22050), s = ctx.createBufferSource();
      s.buffer = b; s.connect(ctx.destination); s.start(0);
    } catch (e) { /* ignore */ }
  }
  function b64ToBuf(b64) {
    var bin = atob(b64), n = bin.length, u = new Uint8Array(n);
    for (var i = 0; i < n; i++) u[i] = bin.charCodeAt(i);
    return u.buffer;
  }
  function decode(ab) {
    return new Promise(function (res, rej) {
      var p = st.ctx.decodeAudioData(ab, res, rej);   // callback form works on old iOS, promise form on new
      if (p && p.catch) p.catch(rej);
    });
  }
  function enqueueAudio(b64, id) {
    st.pending++;
    st.playChain = st.playChain.then(function () {
      if (id !== st.turnId || !st.ctx) return null;
      return decode(b64ToBuf(b64));
    }).then(function (buf) {
      if (!buf || id !== st.turnId || !st.ctx) return;
      var src = st.ctx.createBufferSource();
      src.buffer = buf; src.connect(st.outAnalyser || st.ctx.destination);
      var t = Math.max(st.ctx.currentTime + 0.03, st.nextTime);
      src.start(t); st.nextTime = t + buf.duration;
      st.sources.add(src);
      src.onended = function () { st.sources.delete(src); src.disconnect(); maybeFinishPlayback(id); };
    }).catch(function (e) { console.warn('audio decode/play failed', e); })
      .then(function () { st.pending--; maybeFinishPlayback(id); });
  }
  function stopPlayback() {
    st.sources.forEach(function (s) { s.onended = null; try { s.stop(); } catch (e) { /* already stopped */ } s.disconnect(); });
    st.sources.clear(); st.nextTime = 0; st.playChain = Promise.resolve();
  }
  function maybeFinishPlayback(id) {
    if (id !== st.turnId || !st.streamDone || st.pending > 0 || st.sources.size > 0) return;
    if (st.state !== 'thinking' && st.state !== 'speaking') return;
    setTimeout(function () {
      if (id === st.turnId && st.sources.size === 0 && (st.state === 'thinking' || st.state === 'speaking')) resumeListening();
    }, AFTER_PLAYBACK_MS);
  }

  // ---------------------------------------------------------------- recorder
  function startRecorder() {
    discardRecorder();
    var chunks = [];
    st.recChunks = chunks;
    try {
      st.rec = st.recMime ? new MediaRecorder(st.stream, { mimeType: st.recMime }) : new MediaRecorder(st.stream);
    } catch (e) {
      notice('This browser cannot record audio (' + e.name + ').'); hangUp(); return;
    }
    var r = st.rec;
    r.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
    r.start(250);
    st.recStart = performance.now();
  }
  function discardRecorder() {
    var r = st.rec; st.rec = null;
    if (r) { r.ondataavailable = null; r.onstop = null; try { if (r.state !== 'inactive') r.stop(); } catch (e) { /* ignore */ } }
    st.recChunks = [];
  }
  /* Close the CURRENT recorder and resolve with its audio (a complete, decodable file), then (unless the call
   * ended meanwhile) immediately start a fresh recorder so the next segment's first word is not lost. The gap
   * is a few tens of ms and lies inside the >= SEGMENT_SILENCE_MS pause that triggered the cut. */
  function cutRecorder(restart) {
    return new Promise(function (res) {
      var r = st.rec, chunks = st.recChunks;
      st.rec = null; st.recChunks = [];
      function again() { if (restart && st.stream && st.state !== 'idle') startRecorder(); }
      if (!r || r.state === 'inactive') { again(); res(null); return; }
      var done = false;
      function finish(blob) { if (done) return; done = true; clearTimeout(guard); again(); res(blob); }
      var guard = setTimeout(function () { finish(null); }, 2000);   // a recorder that never reports 'stop' must not block sending
      r.onstop = function () { finish(new Blob(chunks, { type: r.mimeType || st.recMime || 'audio/webm' })); };
      try { r.stop(); } catch (e) { finish(null); }
    });
  }

  // ---------------------------------------------------------------- listening loop
  function readRms() {
    var an = st.analyser, sum = 0, i, n;
    if (an.getFloatTimeDomainData) {
      an.getFloatTimeDomainData(st.buf); n = st.buf.length;
      for (i = 0; i < n; i++) sum += st.buf[i] * st.buf[i];
    } else {
      an.getByteTimeDomainData(st.bytes); n = st.bytes.length;
      for (i = 0; i < n; i++) { var v = (st.bytes[i] - 128) / 128; sum += v * v; }
    }
    return Math.sqrt(sum / n);
  }
  function tick() {
    var now = performance.now(), dt = Math.min(200, now - st.lastTick); st.lastTick = now;
    if (st.muted || !st.analyser) return;
    var rms = readRms(), ev;
    if (st.state === 'listening' || st.state === 'hearing') {
      ev = vadListen.push(rms, dt);
      if (vadListen.inSpeech && rms > vadListen.thresholds().stop) {   // voiced frame: feeds the silence timeout + segment stats
        st.acc.noteVoice(now); st.segVoiced += dt;
      }
      if (ev === 'speech_start') { st.hearStart = now; st.segVoiced = 0; setState('hearing'); }
      else if (ev === 'speech_end') {          // pause: closes a SEGMENT, never the turn
        setState('listening'); cutSegment();
      }
      else if (ev === 'speech_abort') { setState('listening'); }
      else if (st.state === 'hearing' && now - st.hearStart > MAX_SEGMENT_MS) {   // endless speech/noise: cut, keep hearing
        st.hearStart = now; cutSegment();
      }
      else if (st.state === 'listening' && !st.swapping && now - st.recStart > IDLE_RESTART_MS) { startRecorder(); }
      if (now - st.lastAccTick >= ACC_TICK_MS) { st.lastAccTick = now; accTick(now); }
    } else if (st.state === 'speaking' && el.barge.checked) {
      if (vadBarge.push(rms, dt) === 'speech_start') bargeIn();
    }
  }
  function resumeListening() {
    if (!st.stream) return;
    accDiscard();                         // every turn starts with an empty buffer
    setState('listening');
    vadListen.reset(); vadBarge.reset();
    startRecorder();
  }
  function bargeIn() {
    st.turnId++;
    if (st.abort) { try { st.abort.abort(); } catch (e) { /* ignore */ } }
    stopPlayback();
    accDiscard();
    startRecorder();
    vadListen.reset(); vadListen.forceSpeech();
    st.hearStart = performance.now(); st.segVoiced = 0;
    setState('hearing');
  }

  // ---------------------------------------------------------------- phrase mode: segments -> accumulated text -> one turn
  function accDiscard() {                 // Clear / hang-up / mute / new conversation / new turn: forget text, cancel uploads
    st.accGen++;
    st.segCtl.forEach(function (c) { try { c.abort(); } catch (e) { /* ignore */ } });
    st.segCtl.clear();
    st.acc.reset();
    st.segVoiced = 0;
    if (st.liveBubble) { st.liveBubble.remove(); st.liveBubble = null; }
    renderAcc();
  }
  function renderAcc() {                  // live bubble with what was understood so far + Send / Clear bar
    var a = st.acc, active = a.active() && !!st.stream && st.state !== 'idle';
    if (!active) {
      if (st.liveBubble && !a.active()) { st.liveBubble.remove(); st.liveBubble = null; }
      var hearingNow = !!st.stream && st.state === 'hearing';
      el.accBar.hidden = !hearingNow;
      el.send.disabled = !hearingNow; el.clear.disabled = !hearingNow;
      if (!hearingNow) el.accHint.textContent = '';
      return;
    }
    var parts = a.view().map(function (v) { return v.state === 'pending' ? '…' : v.state === 'failed' ? '[?]' : v.text; })
      .filter(function (s) { return s; });
    var txt = parts.join(' ') || '…';
    if (!st.liveBubble) { st.liveBubble = addMsg('me live', txt, 'You (not sent yet)'); }
    else if (st.liveBubble.querySelector('.txt').textContent !== txt) {
      st.liveBubble.querySelector('.txt').textContent = txt; el.log.scrollTop = el.log.scrollHeight;
    }
    el.accBar.hidden = false; el.send.disabled = false; el.clear.disabled = false;
  }
  function accTick(now) {                 // hint + countdown, then the send decision
    var a = st.acc, hearing = st.state === 'hearing';
    if (!st.stream || st.muted) return;
    renderAcc();
    if (a.active() || hearing) {
      var hint, left = a.countdownMs(now, hearing), p = a.phrase;
      if (hearing) hint = 'Listening… say “' + p + '” when you are done.';
      else if (a.pending() > 0) hint = 'Understanding what you said…';
      else if (left != null && left <= a.timeoutMs - 2500) hint = 'Say “' + p + '” to send · sending automatically in ' + Math.ceil(left / 1000) + ' s';
      else hint = 'Say “' + p + '” to send · or tap Send';
      el.accHint.textContent = hint;
    }
    evaluate(now);
  }
  function evaluate(now) {
    if (!st.stream || st.muted || st.swapping || (st.state !== 'listening' && st.state !== 'hearing')) return;
    // (while a segment is being closed its words are not registered yet: deciding now could drop them)
    var res = st.acc.check(now == null ? performance.now() : now, st.state === 'hearing');
    if (!res) return;
    if (res.action === 'ignore') {
      renderAcc();
      addMsg('sys', res.reason === 'phrase_alone' ? 'Say your sentence first, then “' + st.acc.phrase + '”.' : 'Nothing to send.');
      return;
    }
    sendAccumulated(res);
  }
  async function cutSegment() {           // close the current recorder -> one audio segment -> /api/segment
    if (st.swapping) return;
    var gen = st.accGen, voiced = st.segVoiced, id0 = st.turnId;
    st.segVoiced = 0; st.swapping = true;
    var blob = await cutRecorder(true);
    st.swapping = false;
    if (gen !== st.accGen || id0 !== st.turnId || !st.stream) return;
    if (!blob || blob.size < 1500) { evaluate(); return; }
    var idx = st.acc.addSegment(performance.now());
    if (stt) recognizeSegment(blob, idx, voiced, gen); else postSegment(blob, idx, voiced, gen);
    renderAcc();
  }
  async function recognizeSegment(blob, idx, voiced, gen) {     // on this device first; the server takes what it cannot do
    var res = await stt.recognize(blob, function () { return gen !== st.accGen; });
    if (gen === st.accGen) postSegment(blob, idx, voiced, gen, res);
  }
  async function postSegment(blob, idx, voiced, gen, local) {   // audio -> /api/segment, or a local transcript
    var ctl = new AbortController(), t0 = performance.now();
    st.segCtl.add(ctl);
    var timer = setTimeout(function () { try { ctl.abort(); } catch (e) { /* ignore */ } }, SEG_REQUEST_TIMEOUT_MS);
    try {
      var onDevice = !!local && local.location === 'device';
      var headers = { 'Content-Type': blob.type || 'audio/webm', 'X-Seg': String(idx), 'X-Seg-Voiced-Ms': String(Math.round(voiced)) };
      if (onDevice) headers['Content-Type'] = 'application/json';
      else if (local && local.location === 'fallback') headers['X-Stt-Fallback'] = '1';
      var r = await fetch(onDevice ? '/api/segment-text' : '/api/segment', {
        method: 'POST', credentials: 'same-origin', signal: ctl.signal, headers: headers,
        body: onDevice ? JSON.stringify({ text: local.text, stt_ms: local.ms, audio_s: local.audioS, rms: local.rms }) : blob
      });
      if (gen !== st.accGen) return;
      // the server no longer takes transcripts (restarted with the feature off): send the audio after all
      if (onDevice && !r.ok && r.status !== 401 && r.status !== 429) return postSegment(blob, idx, voiced, gen, { location: 'fallback' });
      if (r.status === 401) { notice('Signed out. Reload this page and sign in again (password or private link).'); hangUp(); return; }
      if (!r.ok) {
        var msg = 'Server said ' + r.status;
        try { msg = (await r.json()).error || msg; } catch (e) { /* not json */ }
        if (gen !== st.accGen) return;
        st.acc.fail(idx); notice('Could not understand a part of what you said (' + msg + '). Please repeat it.');
      } else {
        var d = await r.json();
        if (gen !== st.accGen) return;
        st.acc.resolve(idx, { text: d.text || '', dropped: !!d.dropped, sttMs: d.stt_ms });
        if (d.dropped) console.log('segment dropped:', d.dropped);
      }
    } catch (e) {
      if (gen !== st.accGen) return;        // cancelled by Clear / hang-up / send
      st.acc.fail(idx); notice('Could not understand a part of what you said (connection). Please repeat it.');
    } finally { clearTimeout(timer); st.segCtl.delete(ctl); }
    if (gen !== st.accGen) return;
    console.log('segment', idx, 'done in', Math.round(performance.now() - t0), 'ms');
    renderAcc(); evaluate();
  }
  function sendAccumulated(res) {         // ONE turn with the whole accumulated text (end phrase already stripped)
    var now = performance.now(), id = ++st.turnId;
    var text = res.text.slice(0, 4000);
    var payload = {
      text: text, end: res.action, segments: res.segments, dropped: res.dropped, seg_stt_ms: res.sttMs.slice(0, 100),
      phrase_edits: Math.min(99, res.edits), since_speech_end_ms: res.sinceVoiceMs == null ? 0 : res.sinceVoiceMs
    };
    var voiceEndAt = st.acc.lastVoicedAt == null ? now : st.acc.lastVoicedAt;
    if (st.liveBubble) {                  // the live bubble becomes the learner's message (without the end phrase)
      st.liveBubble.className = 'msg me'; st.liveBubble.querySelector('small').textContent = 'You';
      st.liveBubble.querySelector('.txt').textContent = text; st.liveBubble = null;
    } else addMsg('me', text, 'You');
    st.accGen++; st.segCtl.forEach(function (c) { try { c.abort(); } catch (e) { /* ignore */ } }); st.segCtl.clear();
    st.acc.reset(); st.segVoiced = 0;
    discardRecorder(); vadListen.reset(); vadBarge.reset();
    el.accBar.hidden = true; el.accHint.textContent = '';
    setState('thinking');
    st.turnInfo = { end: res.action, segments: res.segments, voiceEndAt: voiceEndAt, sentAt: now, edits: res.edits, firstAudioAt: null };
    postTurn('/api/text-turn', JSON.stringify(payload), 'application/json', id, true);
  }
  function doSend() {                     // Send button: whatever is understood so far, now (waits for segments in flight)
    if (!st.stream || st.muted) return;
    if (!st.acc.active() && st.state !== 'hearing') return;
    st.acc.requestSend('button');
    if (st.state === 'hearing') { vadListen.reset(); setState('listening'); cutSegment(); } else evaluate();
    el.accHint.textContent = 'Sending…';
  }
  function doClear() {                    // Clear button: throw the accumulated text away
    if (!st.stream) return;
    accDiscard();
    if (st.state === 'hearing') { vadListen.reset(); setState('listening'); }
    startRecorder();
    addMsg('sys', 'Cleared. Start again.');
  }

  // ---------------------------------------------------------------- server turn
  async function postTurn(url, body, ctype, id, isText) {
    st.abort = new AbortController();
    st.streamDone = false; st.alBubble = null; st.textTurn = !!isText;
    st.turnModel = el.model.value;
    st.turnEffort = el.effort.value;
    setState('thinking');                            // refresh the state line so it names the model + effort
    var parser = Vad.createLineParser();
    try {
      var r = await fetch(url, {
        method: 'POST', body: body, credentials: 'same-origin', signal: st.abort.signal,
        headers: { 'Content-Type': ctype, 'X-Mode': el.mode.value, 'X-Model': el.model.value, 'X-Effort': el.effort.value, 'X-Voice': el.voice.value || '',
                   'X-Practice': el.mode.value === 'chat' ? '0' : '1' }   // legacy header: an old server still honours corrections on/off
      });
      if (r.status === 401) { notice('Signed out. Reload this page and sign in again (password or private link).'); hangUp(); return; }
      if (!r.ok) {
        var msg = 'Server said ' + r.status;
        try { msg = (await r.json()).error || msg; } catch (e) { /* not json */ }
        notice(msg); st.streamDone = true; resumeListening(); return;
      }
      if (r.body && r.body.getReader) {
        var reader = r.body.getReader(), dec = new TextDecoder();
        for (;;) {
          var chunk = await reader.read();
          if (chunk.done) break;
          parser.feed(dec.decode(chunk.value, { stream: true })).forEach(function (ev) { onEvent(ev, id); });
        }
        parser.flush().forEach(function (ev) { onEvent(ev, id); });
      } else {
        parser.feed(await r.text()).concat(parser.flush()).forEach(function (ev) { onEvent(ev, id); });
      }
    } catch (e) {
      if (id !== st.turnId) return;                 // aborted by barge-in / hang-up
      notice('Connection problem: ' + e.message);
    }
    if (id !== st.turnId) return;
    st.streamDone = true;
    if (st.pending === 0 && st.sources.size === 0) {
      if (st.state === 'thinking' || st.state === 'speaking') resumeListening();
    } else maybeFinishPlayback(id);
  }
  function onEvent(ev, id) {
    if (id !== st.turnId) return;
    switch (ev.type) {
      case 'transcript':
        if (MODELS[ev.model]) st.turnModel = ev.model;
        if (ev.effort && EFFORTS[ev.effort]) st.turnEffort = ev.effort;   // what the server will really use
        if (st.state === 'thinking') setState('thinking');
        if (!st.textTurn) addMsg('me', ev.text, 'You');   // a phrase-mode turn already shows the live bubble
        break;
      case 'reply': appendAl(ev.text); break;
      case 'audio':
        if (st.state === 'thinking') setState('speaking');
        if (st.turnInfo && st.turnInfo.firstAudioAt == null) st.turnInfo.firstAudioAt = performance.now();
        enqueueAudio(ev.data, id); break;
      case 'error': notice(ev.message || 'Something went wrong.'); break;
      case 'done':
        if (ev.timings) {
          console.log('turn timings', ev.timings);
          var ti = st.turnInfo;                      // phrase mode: from your last word / from sending to the first sound
          if (ti && ti.firstAudioAt != null) {
            ti.lastWordToAudioMs = Math.round(ti.firstAudioAt - ti.voiceEndAt);
            ti.sendToAudioMs = Math.round(ti.firstAudioAt - ti.sentAt);
            console.log('phrase turn', JSON.stringify(ti));
            window.__lastTurn = ti;
          }
          var tm = ev.timings;                       // label the answer with the model that really produced it
          if (st.alBubble && tm.model) {
            var who = st.alBubble.querySelector('small');
            if (who) who.textContent = TUTOR + ' · ' + (MODELS[tm.model] || tm.model) + effortTag(tm.effort) +
              (tm.first_audio_s != null ? ' · first audio ' + tm.first_audio_s + ' s' : '');
          }
        }
        break;
      default: break;                               // state, ping, empty
    }
  }

  // "What's new in my project?": the server asks the tutor a fixed question (no audio); the tutor answers by voice
  function askContextNews() {
    if (!st.stream || (st.state !== 'listening' && st.state !== 'hearing')) return;
    var id = ++st.turnId;
    accDiscard(); st.turnInfo = null;
    discardRecorder(); vadListen.reset(); vadBarge.reset();
    setState('thinking');
    postTurn('/api/context-news', '{}', 'application/json', id);
  }

  // ---------------------------------------------------------------- call lifecycle
  async function startCall() {
    notice('');
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      notice('Microphone access needs a secure (https) page in a modern browser.'); return;
    }
    st.ctx = new AC();
    unlockAudio(st.ctx);                            // synchronously inside the tap, before any await
    try {
      st.stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }
      });
    } catch (e) {
      notice('Microphone not available: ' + (e.name === 'NotAllowedError' ? 'permission denied.' : e.message));
      try { st.ctx.close(); } catch (e2) { /* ignore */ }
      st.ctx = null; return;
    }
    var src = st.ctx.createMediaStreamSource(st.stream);
    st.analyser = st.ctx.createAnalyser(); st.analyser.fftSize = 1024;
    st.buf = new Float32Array(st.analyser.fftSize); st.bytes = new Uint8Array(st.analyser.fftSize);
    src.connect(st.analyser);
    st.outAnalyser = st.ctx.createAnalyser(); st.outAnalyser.fftSize = 1024;   // tutor voice -> speakers, measured on the way
    st.outBuf = st.outAnalyser.getFloatTimeDomainData ? new Float32Array(1024) : new Uint8Array(1024);
    st.outAnalyser.connect(st.ctx.destination);
    st.muted = false; st.turnId++;
    st.callStart = Date.now();
    st.clockTimer = setInterval(function () { el.timer.textContent = fmt(Date.now() - st.callStart); }, 500);
    st.lastTick = performance.now();
    st.vadTimer = setInterval(tick, 30);
    el.call.textContent = 'Hang up'; el.call.classList.add('active');
    el.mute.disabled = false; el.mute.textContent = 'Mute'; el.mute.classList.remove('on');
    el.news.disabled = false; el.news.title = '';
    addMsg('sys', 'Connected. Just start talking. Model: ' + MODELS[el.model.value] + effortTag(el.effort.value) + ' · mode: ' + el.mode.value);
    try { if (navigator.wakeLock) st.wake = await navigator.wakeLock.request('screen'); } catch (e) { /* optional */ }
    resumeListening();
  }
  function hangUp() {
    st.turnId++;
    accDiscard();                                   // forget accumulated text, cancel segment uploads in flight
    if (st.abort) { try { st.abort.abort(); } catch (e) { /* ignore */ } st.abort = null; }
    stopPlayback(); discardRecorder();
    if (st.outAnalyser) { st.outAnalyser.disconnect(); st.outAnalyser = null; }
    clearInterval(st.vadTimer); clearInterval(st.clockTimer);
    if (st.stream) st.stream.getTracks().forEach(function (t) { t.stop(); });
    if (st.ctx) { try { st.ctx.close(); } catch (e) { /* ignore */ } }
    if (st.wake) { try { st.wake.release(); } catch (e) { /* ignore */ } st.wake = null; }
    var secs = st.callStart ? fmt(Date.now() - st.callStart) : '';
    st.stream = null; st.ctx = null; st.analyser = null; st.muted = false; st.pending = 0; st.streamDone = true;
    setState('idle'); renderAcc();
    el.call.textContent = 'Call'; el.call.classList.remove('active');
    el.mute.disabled = true; el.mute.classList.remove('on'); el.mute.textContent = 'Mute';
    el.news.disabled = true; el.news.title = 'Start a call first';
    if (secs) addMsg('sys', 'Call ended · ' + secs);
    st.callStart = 0;
  }
  function toggleMute() {
    if (!st.stream) return;
    st.muted = !st.muted;
    st.stream.getAudioTracks().forEach(function (t) { t.enabled = !st.muted; });
    el.mute.textContent = st.muted ? 'Unmute' : 'Mute';
    el.mute.classList.toggle('on', st.muted);
    if (st.state === 'listening' || st.state === 'hearing') accDiscard();   // muting forgets what was accumulated
    if (st.muted && st.state === 'hearing') { vadListen.reset(); startRecorder(); setState('listening'); }
    if (!st.muted && st.state === 'listening') { vadListen.reset(); startRecorder(); }  // drop audio recorded while muted
    setState(st.state);
  }

  el.call.onclick = function () { if (st.state === 'idle') startCall(); else hangUp(); };
  el.mute.onclick = toggleMute;
  el.news.onclick = askContextNews;
  el.send.onclick = doSend;
  el.clear.onclick = doClear;
  el.reset.onclick = async function () {
    accDiscard();                                   // a new conversation never inherits half a sentence
    try {
      var r = await fetch('/api/reset', { method: 'POST', credentials: 'same-origin', body: '{}', headers: { 'Content-Type': 'application/json' } });
      if (r.status === 401) { notice('Signed out. Reload this page and sign in again (password or private link).'); return; }
      addMsg('sys', 'New conversation: ' + TUTOR + ' starts with a fresh session.');
    } catch (e) { notice('Could not reset: ' + e.message); }
  };
  // Restart server: POST /api/admin/restart (works only when the server runs as a systemd service; there is no stop
  // button on purpose: a stopped server cannot be started again from this page). Afterwards wait until /api/status
  // answers again and reload.
  var RESTART_POLL_MS = 1500, RESTART_GIVE_UP_MS = 120000, RESTART_MIN_WAIT_MS = 12000;
  el.restart.onclick = async function () {
    if (st.restarting) return;
    if (!window.confirm('Restart the server on the computer?\n\nIt is unavailable for about 20 seconds; a call in progress is ended.')) return;
    if (st.state !== 'idle') hangUp();              // hang up first: the call cannot survive the restart
    accDiscard();
    var r;
    try {
      r = await fetch('/api/admin/restart', { method: 'POST', credentials: 'same-origin', body: '', headers: { 'Content-Type': 'application/json' } });
    } catch (e) { notice('Could not reach the server: ' + e.message); return; }
    if (r.status === 401) { notice('Signed out. Reload this page and sign in again (password or private link).'); return; }
    if (r.status !== 202) {
      var msg = 'Server said ' + r.status;
      try { msg = (await r.json()).error || msg; } catch (e) { /* not json */ }
      notice(msg); return;
    }
    st.restarting = true; el.restart.disabled = true; el.call.disabled = true;
    notice('Restarting… (about 20 s)');
    var t0 = Date.now(), sawDown = false;
    (function poll() {
      var elapsed = Date.now() - t0;
      if (elapsed > RESTART_GIVE_UP_MS) {
        st.restarting = false; el.restart.disabled = false; el.call.disabled = false;
        notice('The server did not come back within 2 minutes. Check it on the computer (README: Operations).'); return;
      }
      fetch('/api/status', { credentials: 'same-origin', cache: 'no-store' }).then(function (s) {
        if (s.ok && (sawDown || elapsed > RESTART_MIN_WAIT_MS)) { location.reload(); return; }   // (the old process answers for the first moments)
        if (!s.ok) sawDown = true;                                      // 502 from the proxy while it is down, etc.
        setTimeout(poll, RESTART_POLL_MS);
      }, function () { sawDown = true; setTimeout(poll, RESTART_POLL_MS); });
    })();
  };
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState !== 'visible' || !st.ctx) return;
    if (st.ctx.state !== 'running') { try { st.ctx.resume(); } catch (e) { /* ignore */ } }
    if (st.stream && st.stream.getAudioTracks().every(function (t) { return t.readyState === 'ended'; })) {
      notice('The microphone stopped while the page was in the background. Hang up and call again.');
    }
    if (st.wake === null && st.stream && navigator.wakeLock) {
      navigator.wakeLock.request('screen').then(function (w) { st.wake = w; }, function () { /* optional */ });
    }
  });
  window.addEventListener('pagehide', function () { if (st.state !== 'idle') hangUp(); });
  setState('idle');
})();
