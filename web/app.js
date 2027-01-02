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
  var TICK_MS = 30;                 // the listening loop
  var CLOCK_URL = '/call-clock.js';

  // Pass-through service worker (no caching), only so the browser offers a real "Install app".
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(function () {});

  var Vad = window.TutorVad, Turn = window.TutorTurn, Mic = window.TutorMic;
  var meta = function (n) { var m = document.querySelector('meta[name="' + n + '"]'); return m ? m.content : ''; };
  var TUTOR = meta('tutor-name') || 'Tutor';
  var HAS_CONTEXT = meta('tutor-context') === '1';   // optional read-only context project configured on the server
  var $ = function (id) { return document.getElementById(id); };
  var el = {
    orb: $('orb'), opts: $('opts'), stateText: $('stateText'), log: $('log'), notice: $('notice'), timer: $('timer'),
    call: $('callBtn'), mute: $('muteBtn'), mode: $('mode'), model: $('model'), effort: $('effort'), restart: $('restartBtn'), voice: $('voice'), barge: $('barge'), reset: $('resetBtn'), news: $('newsBtn'),
    accBar: $('accBar'), accHint: $('accHint'), send: $('sendBtn'), clear: $('clearBtn'), phrase: $('phrase'), anim: $('anim'),
    dvSteps: $('dvSteps'), logout: $('logoutBtn'),
    micInput: $('micInput'), micEcho: $('micEcho'), micNote: $('micNote'), micFind: $('micFind'),
    gate: $('gateBox'), gateTitle: $('gateTitle'), gateStage: $('gateStage'), gateBar: $('gateBar'), gateButton: $('gateButton'),
    gateHint: $('gateHint')
  };

  el.news.hidden = !HAS_CONTEXT;                    // the button only exists with a context project

  var st = {
    state: 'idle', muted: false, ctx: null, stream: null, analyser: null, buf: null, bytes: null,
    vadTimer: null, lastTick: 0, lastFrame: 0, micSrc: null, micNode: null, clockTimer: null, callStart: 0,
    hidden: null,                            // during a call with the page hidden: what happened meanwhile (numbers)
    warnBuf: null, warning: null, wakeAsked: false,     // the spoken "I can't hear you" (ready / playing)
    rec: null, recChunks: [], recStart: 0, recMime: Vad.pickRecorderMime(window.MediaRecorder), hearStart: 0,
    turnId: 0, abort: null, streamDone: true, pending: 0, playChain: Promise.resolve(), nextTime: 0,
    sources: new Set(), alBubble: null, meBubble: null, wake: null, turnModel: '', turnEffort: '', restarting: false,
    // phrase mode: one accumulator per turn; accGen invalidates replies of cleared / sent turns
    acc: Turn.createAccumulator({}), accGen: 0, segCtl: new Set(), segVoiced: 0, swapping: false,
    liveBubble: null, lastAccTick: 0, serverPhrase: Turn.DEFAULT_PHRASE, textTurn: false,
    turnInfo: null, voice: null,             // voice: a reply that this device speaks (device-voice.js), else null
    outAnalyser: null, outBuf: null,         // loudness of the tutor's voice (drives the ribbons; not the mic analyser)
    // the microphone (mic.js): the chosen device that is open ('' = default), its kind, and a reopening under way
    micId: '', micKind: '', reopening: false, reopenAgain: '', micLosses: 0
  };
  var vadListen = Vad.createVad({ startMs: 120, endSilenceMs: SEGMENT_SILENCE_MS, minVoicedMs: 350 });
  var vadBarge = Vad.createVad({ startMs: 350, endSilenceMs: 800, minVoicedMs: 350, startMult: 3, startFloor: 0.05 });

  // On-device speech recognition (stt-client.js): loaded only when the server offers it, otherwise `stt` stays null and
  // every segment goes to the server as audio. It is told about calls, so that its setup stays out of their way.
  var stt = null, inCall = false;
  var dv = null;                                        // speech synthesis on this device (device-voice.js), below
  function setInCall(value) {
    inCall = value;
    if (stt && stt.setInCall) stt.setInCall(value);
    if (dv) dv.setInCall(value);
    updateGate();
  }
  var HAS_STT = meta('tutor-stt') === '1';
  var sttPhase = HAS_STT ? 'starting' : 'off';           // synthesis is set up after recognition
  var lost = {};                                         // which of the two programs did not arrive
  function onSttPhase(phase) { sttPhase = phase; if (dv) dv.setRecognition(phase); updateGate(); }
  var SCRIPT_TIMEOUT_MS = 30000;
  function loadPart(name, src, create) {                 // a program that does not arrive or start: shown, with a button
    var script = document.createElement('script'), over = false;
    var fail = function () { if (over) return; over = true; lost[name] = true; if (name === 'recognition') sttPhase = 'error'; updateGate(); };
    var timer = setTimeout(fail, SCRIPT_TIMEOUT_MS);
    script.src = src;
    script.onload = function () {
      if (over) return;
      clearTimeout(timer);
      try { create(); over = true; } catch (e) { console.warn(e); fail(); }
      updateGate();
    };
    script.onerror = fail;
    document.head.appendChild(script);
  }
  if (HAS_STT) {
    loadPart('recognition', '/stt-client.js', function () {
      stt = window.TutorStt.create({ inCall: inCall, onPhase: onSttPhase, changed: updateGate,
                                     makeRoom: function () { return !!dv && dv.makeRoom(); } });
    });
  }
  // On-device speech synthesis (docs/adr/0009), offered by the server like recognition: the server then answers with text
  // only and this device speaks it. Where the device cannot, the server speaks, as it always did.
  var HAS_DEVICE_VOICE = meta('tutor-tts') === '1', voicesKnown = false, voicesFailed = false;
  function deviceVoiceName() {          // 'F1' ... ; null = the chosen voice is only on the server; undefined = not known yet
    var id = el.voice.value || '';
    if (!voicesKnown) return undefined;
    return id.indexOf('supertonic:') === 0 ? id.slice('supertonic:'.length) : null;
  }
  function voiceChosen() { if (dv) dv.setVoice(deviceVoiceName()); updateGate(); }
  if (HAS_DEVICE_VOICE) {
    loadPart('synthesis', '/device-voice.js', function () {
      dv = window.TutorDeviceVoice.create({ after: after, cancel: cancel, report: reportVoice, inCall: inCall, changed: updateGate,
        say: function (message) { addMsg('sys', message); }, voice: deviceVoiceName(), recognition: sttPhase });
    });
  }

  // ---------------------------------------------------------------- the gate: no call before speech is set up
  // Until recognition and synthesis are each ready on this device, or certain to be done by the server, there is no call:
  // one box says what is going on (gate.js decides, this shows it). History and saved conversations stay as they are.
  var STUCK_MS = 180000;                // nothing moved for this long: an error with a button instead of waiting for ever
  var gate = { locked: true, kind: 'busy' }, gateReady = false, setupWake = null, wakeAsking = false;
  var stuck = false, stuckSeen = '', stuckTimer = 0;
  function reload() { location.reload(); }
  function recognitionPart() {
    if (!HAS_STT) return { state: 'off' };
    if (lost.recognition) return { state: 'error', why: 'the app did not load completely', button: 'Reload', act: reload };
    return stt ? stt.part() : { state: 'starting' };
  }
  function synthesisPart() {
    if (!HAS_DEVICE_VOICE) return { state: 'off' };
    if (lost.synthesis) return { state: 'error', why: 'the app did not load completely', button: 'Reload', act: reload };
    var part = dv ? dv.part() : { state: 'starting' };
    if (voicesFailed && part.state === 'starting') {
      return { state: 'error', why: 'the list of voices did not arrive', button: 'Try again', act: loadVoices };
    }
    return part;
  }
  function wantAwake(want) {            // the screen stays on while the models arrive and load
    if (!want) {
      if (setupWake) { try { setupWake.release(); } catch (e) { /* ignore */ } setupWake = null; }
      return;
    }
    if (!navigator.wakeLock || document.hidden || wakeAsking || (setupWake && !setupWake.released)) return;
    wakeAsking = true;
    navigator.wakeLock.request('screen').then(function (w) {
      wakeAsking = false;
      if (gate.locked && gate.kind === 'busy' && !inCall) setupWake = w; else w.release();
    }, function () { wakeAsking = false; /* optional */ });
  }
  function watchStuck(signature) {
    if (signature === stuckSeen) return;
    stuckSeen = signature; stuck = false;
    clearTimeout(stuckTimer);
    if (!signature) return;
    var arm = function () {
      stuckTimer = setTimeout(function () {
        if (document.hidden) return arm();              // nothing is expected to move while the page is away
        stuck = true; updateGate();
      }, STUCK_MS);
    };
    arm();
  }
  function updateGate() {
    if (!gateReady) return;
    var recognition = recognitionPart(), synthesis = synthesisPart();
    gate = window.TutorGate.decide(recognition, synthesis);
    var locked = gate.locked && !inCall;
    watchStuck(locked && gate.kind === 'busy' ? [recognition.state, synthesis.state, gate.loaded].join(' ') : '');
    var kind = stuck && gate.kind === 'busy' ? 'error' : gate.kind;
    var part = gate.by === 'synthesis' ? synthesis : recognition;
    el.call.disabled = !!st.restarting || locked;
    el.call.title = locked ? 'You can talk when the setup has finished' : '';
    el.gate.hidden = !locked;
    document.documentElement.classList.toggle('setting-up', locked);   // hides the two status lines under the box
    wantAwake(locked && kind === 'busy');
    if (st.state === 'idle') el.stateText.textContent = !locked ? LABELS.idle : kind === 'busy' ? 'Setting up…' : 'Not ready yet';
    if (!locked) return;
    var mb = function (bytes) { return Math.round(bytes / 1e6); };
    var counting = kind === 'busy' && gate.total > 0 && gate.loaded < gate.total;
    el.gate.classList.toggle('problem', kind === 'error');
    el.gateTitle.textContent = kind === 'error' ? 'You cannot talk yet' : kind === 'consent' ? 'One download before you can talk'
      : 'Setting up speech on this device';
    el.gateStage.textContent = stuck && gate.kind === 'busy' ? 'The setup stopped moving.'
      : kind === 'error' ? 'Speech ' + (gate.by === 'synthesis' ? 'synthesis' : 'recognition') + ': ' + (part.why || 'something went wrong') + '.'
        : kind === 'consent' ? 'The tutor\u2019s voice, downloaded once.'
          : gate.stage + (counting ? ' · ' + mb(gate.loaded) + ' of ' + mb(gate.total) + ' MB' : '…');
    el.gateHint.hidden = kind !== 'busy';
    el.gateBar.hidden = kind !== 'busy';
    if (counting) { el.gateBar.max = gate.total; el.gateBar.value = gate.loaded; }
    else if (el.gateBar.removeAttribute) el.gateBar.removeAttribute('value');       // busy, no amount to show
    el.gateButton.hidden = kind === 'busy';
    el.gateButton.textContent = stuck && gate.kind === 'busy' ? 'Reload' : kind === 'consent' ? 'Continue' : part.button || 'Try again';
    el.gateButton.onclick = stuck && gate.kind === 'busy' ? reload : part.act || reload;
  }
  document.addEventListener('visibilitychange', updateGate);     // the system releases the wake lock with the page hidden

  // ---------------------------------------------------------------- the call's clock
  // A hidden page (other app, screen off) gets its timers about once a second, later once a minute. So the listening loop
  // is driven by the audio thread (call-clock.js as an AudioWorklet), with a dedicated worker as the second clock and for
  // the call's timeouts. The page's own timers remain only for a browser (or an older server) without them.
  var clockWorker = null, timers = {}, timerSeq = 0;
  function startClockWorker() {
    stopClockWorker();
    try {
      clockWorker = new Worker(CLOCK_URL);
      clockWorker.onmessage = function (e) { if (e.data.tick) poll(); else fire(e.data.id); };
      clockWorker.onerror = function () { stopClockWorker(); };
      clockWorker.postMessage({ every: TICK_MS });
    } catch (e) { clockWorker = null; }
  }
  function stopClockWorker() { if (clockWorker) clockWorker.terminate(); clockWorker = null; }
  function after(ms, fn) {          // setTimeout that keeps its time in a hidden page -> id for cancel()
    var id = ++timerSeq;
    timers[id] = { fn: fn, page: setTimeout(function () { fire(id); }, ms) };   // whichever comes first
    if (clockWorker) clockWorker.postMessage({ after: ms, id: id });
    return id;
  }
  function fire(id) { var t = timers[id]; if (t) { cancel(id); t.fn(); } }
  function cancel(id) { if (timers[id]) { clearTimeout(timers[id].page); delete timers[id]; } }
  function startAudioClock(ctx, src) {
    if (!ctx.audioWorklet || !window.AudioWorkletNode) return;
    ctx.audioWorklet.addModule(CLOCK_URL).then(function () {
      if (st.ctx !== ctx) return;                                   // hung up meanwhile
      var node = new AudioWorkletNode(ctx, 'mic-level'), silent = ctx.createGain();
      silent.gain.value = 0;                                        // connected only so that the node keeps running
      st.micSrc.connect(node); node.connect(silent); silent.connect(ctx.destination);     // the microphone of now
      node.port.onmessage = function (e) {
        if (st.ctx !== ctx) return;
        st.lastFrame = performance.now();
        tick(e.data.rms, e.data.ms, true);
      };
      st.micNode = node;
    }).catch(function (e) { console.warn('no audio clock:', e.message); });
  }
  function resumeAudio() {
    if (!st.ctx || st.ctx.state === 'running' || st.ctx.state === 'closed') return;
    try { var p = st.ctx.resume(); if (p && p.catch) p.catch(function () {}); } catch (e) { /* ignore */ }
  }

  // ---------------------------------------------------------------- Android: the call as playing media
  // A playing media element gives the call a notification (pause there = hang up), and the system is less eager to stop a
  // page that plays. WebAudio alone does neither. What it plays is silence.
  var keeper = null;
  function silentWav() {                                            // 10 s (under 5 s there is no notification)
    var n = 80000, bytes = new Uint8Array(44 + n), v = new DataView(bytes.buffer);
    [[0, 'RIFF'], [8, 'WAVEfmt '], [36, 'data']].forEach(function (p) {
      for (var i = 0; i < p[1].length; i++) bytes[p[0] + i] = p[1].charCodeAt(i);
    });
    v.setUint32(4, 36 + n, true); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, 8000, true); v.setUint32(28, 8000, true); v.setUint16(32, 1, true); v.setUint16(34, 8, true);
    v.setUint32(40, n, true);
    bytes.fill(128, 44);                                            // 8 bit: 128 = silence
    return new Blob([bytes], { type: 'audio/wav' });
  }
  function playKeeper() {
    if (!keeper) return;
    var p = keeper.play(); if (p && p.catch) p.catch(function () { /* an older server's policy blocks it */ });
  }
  function startNotification() {
    if (!/Android/.test(navigator.userAgent)) return;
    stopNotification();
    keeper = new Audio(URL.createObjectURL(silentWav()));
    keeper.loop = true;
    playKeeper();
    var ms = navigator.mediaSession;
    if (!ms) return;
    try {
      ms.metadata = new MediaMetadata({ title: 'Call with ' + TUTOR, artist: 'Pause to hang up',
        artwork: [{ src: '/icon-192.png', sizes: '192x192', type: 'image/png' }] });
      ms.playbackState = 'playing';
    } catch (e) { /* optional */ }
    ['pause', 'stop', 'hangup'].forEach(function (a) { try { ms.setActionHandler(a, hangUp); } catch (e) { /* not known here */ } });
  }
  function stopNotification() {
    if (!keeper) return;
    keeper.pause(); URL.revokeObjectURL(keeper.src); keeper.removeAttribute('src'); keeper.load(); keeper = null;
    var ms = navigator.mediaSession;
    if (!ms) return;
    ['pause', 'stop', 'hangup'].forEach(function (a) { try { ms.setActionHandler(a, null); } catch (e) { /* ignore */ } });
    try { ms.metadata = null; ms.playbackState = 'none'; } catch (e) { /* optional */ }
  }

  // ---------------------------------------------------------------- what happened while hidden (server log lines)
  // Numbers about what reached the page from the microphone, so that a real phone can tell where the signal gets lost.
  // Counted twice: `win` since the last line (a line every BEAT_MS while hidden, also useful if the page dies), `total`
  // since the page was hidden (the line on the way back or at hang-up).
  var BEAT_MS = 15000;
  var NEAR_ZERO_RMS = 0.001;        // -60 dBFS; a real microphone in a quiet room is usually above this
  function emptyStats() {
    return { ticks: 0, gap: 0, segs: 0, frames: 0, sum: 0, peak: 0, zero: 0, near: 0, voiced: 0, listen: 0, mutes: 0,
             bytes: 0, ctx: '', mic: '' };
  }
  function hiddenEach(fn) { if (st.hidden) { fn(st.hidden.win); fn(st.hidden.total); } }
  function hiddenAdd(key, n) { hiddenEach(function (s) { s[key] += n; }); }
  function micState() {
    var t = st.stream && st.stream.getAudioTracks()[0];
    return !t || t.readyState === 'ended' ? 'ended' : t.muted ? 'muted' : 'live';
  }
  function noteStates() {           // remember trouble that may be over by the time the next line is written
    var ctx = st.ctx && st.ctx.state !== 'running' ? st.ctx.state : '', mic = micState() !== 'live' ? micState() : '';
    hiddenEach(function (s) { s.ctx = ctx || s.ctx; s.mic = mic || s.mic; });
  }
  function noteMute() {             // the system took the microphone away from the track
    noteStates();
    hiddenEach(function (s) { s.mutes++; s.mic = 'muted'; });
    if (st.hidden && !st.hidden.muteSent) { st.hidden.muteSent = true; reportVisibility('mute'); }   // once per window
  }
  /* one step of the loop while hidden; `heard`: rms is a measurement of the microphone, not a stand-in */
  function countHidden(rms, gap, heard) {
    hiddenEach(function (s) {
      s.ticks++; s.gap = Math.max(s.gap, gap);
      if (!heard) return;
      s.frames++; s.sum += rms; s.peak = Math.max(s.peak, rms);
      if (rms === 0) s.zero++;
      if (rms < NEAR_ZERO_RMS) s.near++;            // exact zeros included
    });
    var now = performance.now();
    if (now - st.hidden.beatAt < BEAT_MS) return;
    reportVisibility('beat');
    st.hidden.win = emptyStats(); st.hidden.beatAt = now; st.hidden.muteSent = false;
    noteStates();
  }
  /* ev: 'hidden' | 'beat' | 'mute' | 'warn' (the window so far) | 'visible' | 'end' (hung up while hidden): the whole time */
  function reportVisibility(ev) {
    var h = st.hidden, now = performance.now();
    if (!h) return;
    var whole = ev === 'visible' || ev === 'end', s = whole ? h.total : h.win;
    var track = st.stream && st.stream.getAudioTracks()[0];
    var percent = function (n) { return s.frames ? Math.floor(100 * n / s.frames) : 0; };
    var body = {
      ev: ev, hidden: ev === 'visible' ? 0 : 1, ended: ev === 'end' ? 1 : 0,
      hidden_s: Math.round((now - h.since) / 1000), span_s: Math.round((now - (whole ? h.since : h.beatAt)) / 1000),
      ticks: s.ticks, gap_ms: ev === 'hidden' ? 0 : Math.round(Math.max(s.gap, now - st.lastTick)), segs: s.segs,
      ctx: s.ctx || (st.ctx ? st.ctx.state : 'closed'), mic: s.mic || micState(), muted: track && track.muted ? 1 : 0,
      mutes: s.mutes, frames: s.frames, rms_max: +s.peak.toFixed(5), rms_mean: +(s.frames ? s.sum / s.frames : 0).toFixed(5),
      zero_pct: percent(s.zero), near_pct: percent(s.near), listen_ms: Math.round(s.listen), voiced_ms: Math.round(s.voiced),
      rec_bytes: s.bytes, audio_clock: st.lastFrame && now - st.lastFrame < 2000 ? 1 : 0
    };
    fetch('/api/call-visibility', { method: 'POST', credentials: 'same-origin', keepalive: true,
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).catch(function () { /* a log line only */ });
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
  // model: Sonnet or Haiku (the server says which is the default), remembered per browser, sent with every turn as X-Model (the server checks it
  // against an allowlist). One OpenCode session serves both, so switching mid-conversation keeps the history.
  var MODELS = { sonnet: 'Sonnet', haiku: 'Haiku' };
  var savedModel = loadStr('model', '');              // none chosen yet: the option the server marked as selected
  if (MODELS[savedModel]) el.model.value = savedModel;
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
  el.voice.onchange = function () { saveStr('voice', el.voice.value); voiceChosen(); };
  // how many synthesis steps this device takes per sentence (the server's voice has its own setting)
  var VOICE_STEPS = ['8', '5', '3'];
  el.dvSteps.value = VOICE_STEPS.indexOf(loadStr('dvsteps', '5')) >= 0 ? loadStr('dvsteps', '5') : '5';
  el.dvSteps.onchange = function () { saveStr('dvsteps', el.dvSteps.value); };
  if (!HAS_DEVICE_VOICE && el.dvSteps.parentNode) el.dvSteps.parentNode.hidden = true;   // nothing for it to change
  function reportVoice(fields) {        // numbers and short codes, for the server's log
    fetch('/api/device-voice-report', { method: 'POST', credentials: 'same-origin', keepalive: true,
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fields) }).catch(function () { /* a log line only */ });
  }
  // which voice each call used, and why the server's: one line per call in the server's log
  var callStats = null;
  function newCallStats() { return { device: 0, server: 0, mixed: 0, why: [] }; }
  function noteWhy(code) { if (callStats && code && callStats.why.indexOf(code) < 0) callStats.why.push(code); }
  function reportCall() {
    var c = callStats;
    if (!c || !HAS_DEVICE_VOICE) return;
    if (!c.device && !c.server && !c.mixed) noteWhy(dv ? dv.why() : 'loading');     // no reply: what it would have been
    callStats = null;
    var report = { ev: 'call', path: c.mixed || (c.device && c.server) ? 'mixed' : c.device ? 'device' : c.server ? 'server' : 'none',
                   device_replies: c.device, server_replies: c.server, mixed_replies: c.mixed, steps: +el.dvSteps.value };
    if (c.why.length) report.why = c.why.join(',');
    reportVoice(report);
    if (dv) dv.callEnded(c.device + c.mixed > 0);
  }
  window.addEventListener('pagehide', reportCall);
  // end phrase: server default (env AL_VOICE_END_PHRASE), optionally overridden per browser (empty field = server default)
  el.phrase.value = loadStr('phrase', '');
  function applyPhrase() { st.acc.configure({ phrase: el.phrase.value.trim() || st.serverPhrase }); }
  el.phrase.onchange = function () { saveStr('phrase', el.phrase.value.trim()); applyPhrase(); };
  el.phrase.oninput = applyPhrase;
  var VOICES_TIMEOUT_MS = 20000;
  function loadVoices() {
    voicesFailed = false;
    updateGate();
    var ctl = new AbortController(), timer = setTimeout(function () { ctl.abort(); }, VOICES_TIMEOUT_MS);
    return fetch('/api/voices', { credentials: 'same-origin', signal: ctl.signal }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (d) {
      if (!d || !d.voices) throw new Error('no voices');
      if (d.end_phrase) { st.serverPhrase = d.end_phrase; el.phrase.placeholder = d.end_phrase; }
      if (d.end_timeout_ms) st.acc.configure({ timeoutMs: d.end_timeout_ms });
      applyPhrase();
      var want = loadStr('voice', ''), has = false;
      el.voice.innerHTML = '';
      d.voices.forEach(function (v) {
        var o = document.createElement('option');
        o.value = v.id;
        o.textContent = v.label + (v.id === d.default ? ' (default)' : '') +
          (HAS_DEVICE_VOICE && v.id.indexOf('supertonic:') !== 0 ? ' · server only' : '');
        el.voice.appendChild(o); if (v.id === want) has = true;
      });
      el.voice.value = has ? want : d.default;
      voicesKnown = true;
    }).catch(function () { voicesFailed = true; })     // optional for the page, not for speaking on this device
      .then(function () { clearTimeout(timer); voiceChosen(); });
  }
  loadVoices();

  // ---------------------------------------------------------------- voice ribbons (the hero picture)
  // Translucent ribbons whose height follows the loudness of the microphone while you talk and of the played voice
  // while the tutor speaks. Drawn by the GPU (WebGL): the page only sets a few numbers per frame, so speech recognition
  // on the same phone does not make it stutter. Without hardware WebGL a simpler 2D-canvas painter takes over.
  // Motion is time based with a steady frame rhythm (never tied to the audio level). No loop at all when idle / muted
  // (after easing out), when the page is hidden or when the animation is switched off ("Voice animation" in Options):
  // then it is one fixed shape and the state only changes its brightness. The radial grid behind is a second canvas,
  // drawn only when the size changes.
  function readOutRms() {
    var an = st.outAnalyser, buf = st.outBuf, sum = 0, i, v;
    if (!an) return 0;
    var isFloat = buf instanceof Float32Array;
    if (isFloat) an.getFloatTimeDomainData(buf); else an.getByteTimeDomainData(buf);
    for (i = 0; i < buf.length; i++) { v = isFloat ? buf[i] : (buf[i] - 128) / 128; sum += v * v; }
    return Math.sqrt(sum / buf.length);
  }
  // colour from -> to, waves across the width, drift speed (sign = direction), phase, twist, height, centre
  // mostly blues, with violet and pink as the accent
  var RIBBONS = [
    { a: [34, 190, 245], b: [37, 110, 246], f: 11.5, s: 1.3, p: 0.3, tw: 1.3, k: 1.0, c: 0.46 },
    { a: [37, 90, 255], b: [59, 84, 235], f: 9.0, s: -0.9, p: 2.2, tw: 1.7, k: 0.92, c: 0.55 },
    { a: [79, 90, 246], b: [160, 120, 230], f: 13.5, s: 1.0, p: 4.1, tw: 1.2, k: 0.84, c: 0.5 },
    { a: [40, 140, 255], b: [29, 78, 216], f: 15.5, s: -1.5, p: 1.1, tw: 1.0, k: 0.66, c: 0.42 },
    { a: [120, 200, 255], b: [120, 150, 255], f: 7.5, s: 0.7, p: 5.3, tw: 0.9, k: 0.55, c: 0.6 }
  ];

  // Each ribbon is one triangle strip: the vertex shader places its two outlines, the fragment shader paints the sheet,
  // the two edge lines and their glow from the distance to the outlines.
  var VERTEX = [
    'precision highp float;',
    'attribute vec2 p;',                  // across the width 0..1, upper (-1) or lower (1) side of the strip
    'uniform vec2 size; uniform float time, amp, head, height, centre; uniform vec4 wave;',   // wave: f, s, phase, twist
    'varying vec3 v; varying vec2 steep;',
    'vec2 outline(float x) {',
    '  float d = (x - centre - 0.09 * sin(time * 0.37 + wave.z)) / 0.29;',
    '  float swell = (x - head) / 0.1;',
    '  float env = exp(-d * d) * sqrt(max(0.0, sin(3.14159265 * x))) * (amp + 0.45 * exp(-swell * swell));',
    '  float u = 0.68 * sin(x * wave.x - time * wave.y * 2.0 + wave.z) + 0.32 * sin(x * wave.x * 1.83 + time * wave.y * 1.3 + wave.z * 2.3);',
    '  float w = 0.68 * sin(x * wave.x - time * wave.y * 2.0 + wave.z + wave.w) + 0.32 * sin(x * wave.x * 1.52 + time * wave.y + wave.z);',
    '  return vec2(size.y * 0.5 - height * env * u - 1.0, size.y * 0.5 - height * env * w * 0.55 + 1.0);',
    '}',
    'void main() {',
    '  vec2 a = outline(p.x), slope = (outline(p.x + 0.006) - a) / (0.006 * size.x);',
    '  steep = sqrt(1.0 + slope * slope);',
    '  float room = 14.0 * max(steep.x, steep.y);',
    '  float y = p.y < 0.0 ? min(a.x, a.y) - room : max(a.x, a.y) + room;',
    '  v = vec3(p.x, y - a.x, y - a.y);',
    '  gl_Position = vec4(p.x * 2.0 - 1.0, 1.0 - 2.0 * y / size.y, 0.0, 1.0);',
    '}'].join('\n');
  var FRAGMENT = [
    'precision mediump float;',
    'uniform vec3 from, to; uniform float alpha;',
    'varying vec3 v; varying vec2 steep;',
    'void main() {',
    '  float up = abs(v.y) / steep.x, low = abs(v.z) / steep.y, thick = abs(v.y - v.z);',
    '  float sheet = step(sign(v.y) * sign(v.z), 0.0) * (0.26 + 0.34 * exp(-min(up, low) / (0.22 * thick + 2.0)));',
    '  float line = 0.60 * (1.0 - smoothstep(0.25, 1.35, up)) + 0.32 * (1.0 - smoothstep(0.25, 1.35, low));',
    '  float glow = 0.17 * exp(-up / 4.5) + 0.06 * exp(-low / 3.5);',
    '  float fade = 0.07 + 0.93 * smoothstep(0.0, 0.28, v.x) * (1.0 - smoothstep(0.72, 1.0, v.x));',
    '  float a = min(1.0, alpha * fade * (sheet + line + glow));',
    '  gl_FragColor = vec4(mix(from, to, 0.5 + 0.5 * cos(v.x * 12.5664)) * a, a);',
    '}'].join('\n');

  /* -> painter, or null without hardware WebGL. `redraw` is called after a lost context has come back. */
  function glPainter(canvas, redraw) {
    var gl = null, STEPS = 160, U = {}, size = [1, 1];
    try {
      gl = canvas.getContext('webgl', { antialias: false, depth: false, stencil: false, powerPreference: 'low-power',
                                        failIfMajorPerformanceCaveat: true });    // software WebGL is slower than 2D
      var gpu = gl && gl.getExtension('WEBGL_debug_renderer_info');   // some browsers do not call software "a caveat"
      if (gpu && /swiftshader|llvmpipe|software/i.test(gl.getParameter(gpu.UNMASKED_RENDERER_WEBGL))) gl = null;
    } catch (e) { /* no WebGL */ }
    if (!gl) return null;
    function shader(type, src) { var s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); return s; }
    function build() {
      var prog = gl.createProgram(), data = [], i;
      gl.attachShader(prog, shader(gl.VERTEX_SHADER, VERTEX));
      gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, FRAGMENT));
      gl.bindAttribLocation(prog, 0, 'p');
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return false;
      gl.useProgram(prog);
      ['size', 'time', 'amp', 'head', 'height', 'centre', 'wave', 'from', 'to', 'alpha'].forEach(function (n) { U[n] = gl.getUniformLocation(prog, n); });
      for (i = 0; i <= STEPS; i++) data.push(i / STEPS, -1, i / STEPS, 1);
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);      // overlapping ribbons light each other up
      return true;
    }
    if (!build()) return null;
    var usable = true;
    canvas.addEventListener('webglcontextlost', function (e) { e.preventDefault(); usable = false; });
    canvas.addEventListener('webglcontextrestored', function () { usable = build(); redraw(); });
    return {
      interval: 1000 / 60,
      resize: function (w, h) { size = [w, h]; },
      draw: function (time, amps, alpha, head) {
        if (!usable) return;
        gl.viewport(0, 0, canvas.width, canvas.height);
        gl.clear(gl.COLOR_BUFFER_BIT);
        gl.uniform2f(U.size, size[0], size[1]); gl.uniform1f(U.time, time); gl.uniform1f(U.alpha, alpha); gl.uniform1f(U.head, head);
        RIBBONS.forEach(function (r, i) {
          gl.uniform4f(U.wave, r.f, r.s, r.p, r.tw);
          gl.uniform1f(U.height, size[1] * 0.56 * r.k); gl.uniform1f(U.centre, r.c); gl.uniform1f(U.amp, amps[i]);
          gl.uniform3f(U.from, r.a[0] / 255, r.a[1] / 255, r.a[2] / 255);
          gl.uniform3f(U.to, r.b[0] / 255, r.b[1] / 255, r.b[2] / 255);
          gl.drawArrays(gl.TRIANGLE_STRIP, 0, (STEPS + 1) * 2);
        });
      }
    };
  }

  /* The fallback: the same ribbons as filled paths on a 2D canvas, at half the frame rate. */
  function flatPainter(canvas) {
    var g = canvas.getContext('2d'), w = 0, h = 0, fills = [];
    function ribbon(r, i, time, a, al, head) {
      var N = 80, top = [], bot = [], j, x, env, d, swell, u, v, half = h * 0.56 * r.k;
      for (j = 0; j <= N; j++) {
        x = j / N; d = (x - r.c - 0.09 * Math.sin(time * 0.37 + r.p)) / 0.29; swell = (x - head) / 0.1;
        env = Math.exp(-d * d) * Math.sqrt(Math.max(0, Math.sin(Math.PI * x))) * (a + 0.45 * Math.exp(-swell * swell));
        u = 0.68 * Math.sin(x * r.f - time * r.s * 2 + r.p) + 0.32 * Math.sin(x * r.f * 1.83 + time * r.s * 1.3 + r.p * 2.3);
        v = 0.68 * Math.sin(x * r.f - time * r.s * 2 + r.p + r.tw) + 0.32 * Math.sin(x * r.f * 1.52 + time * r.s + r.p);
        top.push(x * w, h / 2 - half * env * u - 1);
        bot.push(x * w, h / 2 - half * env * v * 0.55 + 1);
      }
      g.beginPath();
      g.moveTo(top[0], top[1]);
      for (j = 2; j < top.length; j += 2) g.lineTo(top[j], top[j + 1]);
      for (j = bot.length - 2; j >= 0; j -= 2) g.lineTo(bot[j], bot[j + 1]);
      g.closePath();
      g.globalAlpha = al; g.fillStyle = fills[i]; g.fill();
      g.strokeStyle = fills[i]; g.lineWidth = 1.3; g.stroke();
    }
    return {
      interval: 1000 / 30,
      resize: function (width, height) {
        w = width; h = height;
        fills = RIBBONS.map(function (r) {
          var grad = g.createLinearGradient(0, 0, w, 0), a = 'rgba(' + r.a.join() + ',', b = 'rgba(' + r.b.join() + ',';
          grad.addColorStop(0, b + '0.05)'); grad.addColorStop(0.25, a + '0.55)'); grad.addColorStop(0.5, b + '0.45)');
          grad.addColorStop(0.75, a + '0.55)'); grad.addColorStop(1, b + '0.05)');
          return grad;
        });
      },
      draw: function (time, amps, alpha, head) {
        if (!g || !w) return;
        g.setTransform(canvas.width / w, 0, 0, canvas.height / h, 0, 0);
        g.globalCompositeOperation = 'source-over';
        g.clearRect(0, 0, w, h);
        g.globalCompositeOperation = 'lighter';
        g.lineJoin = 'round';
        RIBBONS.forEach(function (r, i) { ribbon(r, i, time, amps[i], alpha, head); });
        g.globalAlpha = 1;
      }
    };
  }

  function createRibbons(canvas, gridCanvas) {
    var gg = gridCanvas.getContext('2d');
    var MAX_PIXELS = 900000;                        // backing store limit for big / dense screens
    // listening and hearing look alike on purpose: the switch at every pause must not make the picture jump
    var REST = { idle: 0.3, muted: 0.08, listening: 0.24, hearing: 0.24, thinking: 0.24, speaking: 0.24 };
    var ALPHA = { idle: 0.6, muted: 0.25, listening: 0.95, hearing: 0.95, thinking: 0.8, speaking: 1 };
    var STILL_TIME = 2, STILL_AMP = 0.36;           // the one shape shown while the animation is off
    var moving = false;                             // set by the "Voice animation" switch
    var state = 'idle', raf = 0, last = 0, time = 2, level = 0, slow = 0, amp = REST.idle, alpha = ALPHA.idle;
    var w = 0, h = 0, maxScale = 2, scale = 1, amps = [];
    var covered = false;                            // under the black screen: nothing is drawn at all
    var tick = 0, ticks = 0, period = 1000 / 60, gaps = [], seen = 0, late = 0;      // the display's frame rhythm
    var painter = glPainter(canvas, function () { draw(); });
    if (!painter) {
      if (!canvas.getContext('2d')) {                // taken by a WebGL context that did not work: a fresh canvas
        var fresh = canvas.cloneNode(false); canvas.parentNode.replaceChild(fresh, canvas); canvas = fresh;
      }
      painter = flatPainter(canvas);
    }
    function live() { return state !== 'idle' && state !== 'muted'; }
    function draw() {
      if (!w || !h) return;
      var head = state === 'thinking' && moving ? (time / 1.8 % 1) * 1.4 - 0.2 : -9;  // travelling swell
      // every second ribbon lags behind, so the picture moves like cloth rather than like one meter
      for (var i = 0; i < RIBBONS.length; i++) amps[i] = !moving ? STILL_AMP : amp + (i % 2 ? (slow - level) * 0.4 : 0);
      painter.draw(moving ? time : STILL_TIME, amps, moving ? alpha : ALPHA[state], head);
    }
    function drawGrid() {
      var gw = gridCanvas.clientWidth, gh = gridCanvas.clientHeight;     // may be taller than the ribbons' canvas
      if (!gg || !gw || !gh) return;
      gridCanvas.width = Math.round(gw * scale); gridCanvas.height = Math.round(gh * scale);
      var cx = gw / 2, cy = gh / 2, max = Math.sqrt(cx * cx + cy * cy), r, i, t;
      gg.setTransform(scale, 0, 0, scale, 0, 0);
      gg.strokeStyle = 'rgba(125,170,230,0.09)'; gg.lineWidth = 1;
      gg.beginPath();
      for (r = 26; r < max; r += 26) { gg.moveTo(cx + r, cy); gg.arc(cx, cy, r, 0, Math.PI * 2); }
      for (i = 0; i < 24; i++) {
        t = i * Math.PI / 12;
        gg.moveTo(cx + 26 * Math.cos(t), cy + 26 * Math.sin(t)); gg.lineTo(cx + max * Math.cos(t), cy + max * Math.sin(t));
      }
      gg.stroke();
    }
    function stop() { if (raf) cancelAnimationFrame(raf); raf = 0; }
    function frame(now) {
      raf = requestAnimationFrame(frame);
      var gap = now - tick; tick = now;
      if (gap > 4 && gap < 200) {
        // the display's frame time (60, 90, 120 Hz): a low quartile of the last gaps, so one odd gap changes nothing
        gaps.push(gap);
        if (gaps.length === 30) { gaps.sort(function (x, y) { return x - y; }); period = gaps[7]; gaps = []; }
        seen++; if (gap > 45) late++;
        if (seen === 120) {                           // a device that keeps missing frames gets fewer pixels
          if (late > 30 && maxScale > 1) { maxScale = 1; resize(); }
          seen = late = 0;
        }
      }
      // draw every n-th display frame: always a whole number, so the rhythm is even
      if (++ticks < Math.max(1, Math.floor(painter.interval / period + 0.25))) return;
      ticks = 0;
      // after a stall the picture moves on by two frames at most, it does not jump by the whole gap
      var dt = Math.max(0, Math.min(64, now - last, 2 * Math.max(painter.interval, period))) / 1000; last = now;
      var rms = state === 'speaking' ? readOutRms() : (state === 'listening' || state === 'hearing') && st.analyser ? readRms() : 0;
      var heard = Math.pow(Math.min(1, Math.max(0, rms - 0.008) / 0.16), 0.7);
      level += (heard - level) * (1 - Math.exp(-dt / (heard > level ? 0.13 : 0.45)));     // quick rise, slow fall
      slow += (level - slow) * (1 - Math.exp(-dt / 0.5));
      time += dt * (live() ? 0.75 + 0.3 * slow : 0.3);    // the waves keep their pace; the voice changes their height
      var want = REST[state] + 0.75 * level;
      amp += (want - amp) * (1 - Math.exp(-dt / 0.1));
      alpha += (ALPHA[state] - alpha) * (1 - Math.exp(-dt / 0.15));
      if (!live() && Math.abs(want - amp) < 0.005 && Math.abs(ALPHA[state] - alpha) < 0.01) {
        amp = want; alpha = ALPHA[state]; slow = level; stop();
      }
      draw();
    }
    function refresh() {                        // after a change of state / visibility / the animation switch
      if (covered) { stop(); return; }
      if (!moving || document.hidden) {                 // nothing may move: one static picture
        stop(); level = slow = 0; amp = REST[state]; alpha = ALPHA[state]; draw(); return;
      }
      if (!raf) { last = performance.now(); tick = 0; ticks = 0; raf = requestAnimationFrame(frame); }
    }
    function resize() {
      w = canvas.clientWidth; h = canvas.clientHeight;
      if (!w || !h) return;
      scale = Math.min(window.devicePixelRatio || 1, maxScale, Math.sqrt(MAX_PIXELS / (w * h)));
      var pw = Math.round(w * scale), ph = Math.round(h * scale);
      if (canvas.width !== pw || canvas.height !== ph) { canvas.width = pw; canvas.height = ph; }
      painter.resize(w, h);
      drawGrid(); draw();
    }
    if (window.ResizeObserver) new ResizeObserver(resize).observe(canvas);
    window.addEventListener('resize', resize);  // also covers a devicePixelRatio change
    document.addEventListener('visibilitychange', refresh);
    resize();
    return { set: function (s) { state = s; refresh(); }, animate: function (on) { moving = on; refresh(); },
             cover: function (on) { covered = on; refresh(); } };
  }
  var ribbons = createRibbons($('wave'), $('grid'));

  // "Voice animation": on unless the user switches it off in this browser (also when the system asks for reduced motion)
  var animChoice = loadStr('anim', '');             // '' = not chosen, '1' = on, '0' = off
  function applyAnimation() {
    var on = animChoice !== '0';
    el.anim.checked = on;
    el.orb.dataset.motion = on ? 'on' : 'off';
    ribbons.animate(on);
  }
  el.anim.onchange = function () { animChoice = el.anim.checked ? '1' : '0'; saveStr('anim', animChoice); applyAnimation(); };
  applyAnimation();

  // ---------------------------------------------------------------- layout
  // Wide screens show the options open in the sidebar; on a phone they are an accordion, closed until asked for.
  var wide = window.matchMedia ? window.matchMedia('(min-width: 900px)') : null;
  function layoutOptions() { el.opts.open = !!wide && wide.matches; }
  layoutOptions();
  if (wide && wide.addEventListener) wide.addEventListener('change', layoutOptions);
  // when the conversation box changes height (accordion, Send bar, rotation) keep its newest line in view
  var logAtEnd = true;
  el.log.addEventListener('scroll', function () { logAtEnd = el.log.scrollHeight - el.log.scrollTop - el.log.clientHeight < 40; }, { passive: true });
  if (window.ResizeObserver) new ResizeObserver(function () { if (logAtEnd) el.log.scrollTop = el.log.scrollHeight; }).observe(el.log);

  // ---------------------------------------------------------------- UI
  var LABELS = { idle: 'Ready', listening: 'Listening…', hearing: 'Hearing you…', thinking: 'Thinking…', speaking: TUTOR + ' is speaking…' };
  function setState(s) {
    st.state = s;
    var shown = (st.muted && (s === 'listening' || s === 'hearing')) ? 'muted' : s;
    el.orb.className = 'orb ' + shown;
    ribbons.set(shown);
    var label = shown === 'muted' ? 'Muted' : LABELS[s];
    if (s === 'thinking') {                                  // which model (and effort) is answering
      var mdl = MODELS[st.turnModel || el.model.value] + effortTag(st.turnEffort || el.effort.value);
      label += ' (' + mdl + ')';
    }
    el.stateText.textContent = label;
    if (s === 'idle') updateGate();
  }
  function msgEl(kind, text, who) {          // always text, never HTML
    var d = document.createElement('div');
    d.className = 'msg ' + kind;
    if (who) { var s = document.createElement('small'); s.textContent = who; d.appendChild(s); }
    var t = document.createElement('span'); t.className = 'txt'; t.textContent = text; d.appendChild(t);
    return d;
  }
  function addMsg(kind, text, who) {
    var d = msgEl(kind, text, who);
    el.log.appendChild(d);
    el.log.scrollTop = el.log.scrollHeight;
    saveChat();
    return d;
  }
  function appendAl(text) {
    if (!st.alBubble) st.alBubble = addMsg('al', text, TUTOR + (MODELS[st.turnModel] ? ' · ' + MODELS[st.turnModel] + effortTag(st.turnEffort) : ''));
    else { var t = st.alBubble.querySelector('.txt'); t.textContent += ' ' + text; el.log.scrollTop = el.log.scrollHeight; }
    st.alBubble.dataset.pending = '1';                                       // until the reply is complete
    saveChat();
  }
  function notice(msg) { el.notice.textContent = msg; el.notice.hidden = !msg; }
  function fmt(ms) { var s = Math.floor(ms / 1000); return ('0' + Math.floor(s / 60)).slice(-2) + ':' + ('0' + (s % 60)).slice(-2); }

  // ---------------------------------------------------------------- the conversation survives a reload
  // The messages are stored on this device (chat-store.js); what the tutor remembers is the session on the computer. The
  // server says which conversation it still continues, so a restored transcript never pretends: what the tutor no longer
  // knows gets a line saying so. Nothing is shown before the server has said whose sign-in this is. With an older server
  // (no /api/conversation) nothing is stored or restored.
  var CHAT_RETRY_MS = [3000, 10000, 30000];
  var chats = window.TutorChat ? window.TutorChat.createStore(function () { return window.localStorage; }) : null;
  var chat = { ready: false, off: !chats, id: '', user: '', server: '', asking: false, tries: 0, saved: false,
               account: '' };               // the person this page has shown something of
  var shelf = null, shelfLoading = false, shelfStore = null;     // saved conversations: saved.js (a server with a database)
  var SAVED_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;     // any other id: a temporary conversation
  function kindOf(d) {                      // what of the chat box is conversation ('' = notes, the unsent bubble)
    var c = d.classList;
    return c.contains('gap') ? 'gap' : c.contains('al') ? 'al' : c.contains('me') && !c.contains('live') ? 'me' : '';
  }
  function saveChat() {
    if (!chat.ready) return;
    var entries = [];
    Array.prototype.forEach.call(el.log.children, function (d) {
      var k = kindOf(d);
      if (!k) return;
      var small = d.querySelector('small'), label = small ? small.textContent : '';
      if (d.dataset.pending) label += k === 'me' ? ' · may not have arrived' : ' · interrupted';
      entries.push({ k: k, t: d.querySelector('.txt').textContent, w: label });
    });
    if (!entries.length) return;            // (removing is only ever explicit: wipeChat)
    if (!chat.id) chat.id = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
    chats.save({ id: chat.id, user: chat.user, server: chat.server, entries: entries });
  }
  function markForgotten(before) {          // a line above `before` (else at the end): the tutor does not know what precedes
    var n = before ? before.previousElementSibling : el.log.lastElementChild;
    while (n && !kindOf(n)) n = n.previousElementSibling;
    if (!n || kindOf(n) === 'gap') return;
    el.log.insertBefore(msgEl('sys gap', TUTOR + ' no longer remembers the messages above. A new conversation starts here.'), before || null);
  }
  function followConversation(server, before) {     // what the tutor remembers is now conversation `server` ('' = nothing)
    if (!chat.ready) return;
    if (chat.saved) {                                 // the screen shows ONE saved conversation
      if (!server) return;
      if (chat.server && !SAVED_ID.test(chat.server)) markForgotten(before);      // a temporary one from before
      else if (chat.server && server !== chat.server) {                           // gone (deleted on another device)
        while (el.log.firstChild && el.log.firstChild !== before) el.log.removeChild(el.log.firstChild);
        el.log.insertBefore(msgEl('sys', 'That conversation is gone. This is a new one.'), el.log.firstChild);
        st.alBubble = null;
      }
      chat.server = server;
      if (shelf) shelf.opened(server);
    } else {
      if (chat.server && server !== chat.server) markForgotten(before);
      chat.server = server;
    }
    saveChat();
  }
  function restoreChat(info) {              // only shows text: nothing is sent or played again
    var saved = chats.load();
    if (saved && saved.user !== info.user) { chats.clear(); saved = null; }     // another sign-in's: never shown
    chat.saved = !!(info.store && info.store.saving);       // then this is only a copy: saved.js fetches the record
    chat.user = info.user; chat.server = chat.saved ? (saved ? saved.server : '') : info.conversation; chat.ready = true;
    if (saved && saved.entries.length) {
      var first = el.log.firstChild;        // whatever was added meanwhile stays below
      saved.entries.forEach(function (e) { el.log.insertBefore(msgEl(e.k === 'gap' ? 'sys gap' : e.k, e.t, e.w), first); });
      chat.id = saved.id;
      if (!chat.saved && (!info.conversation || info.conversation !== saved.server)) markForgotten(first);
      el.log.scrollTop = el.log.scrollHeight;
    }
    saveChat();
  }
  function wipeScreen() {
    while (el.log.firstChild) el.log.removeChild(el.log.firstChild);
    st.alBubble = st.meBubble = st.liveBubble = null;
    chat.id = ''; chat.server = '';
  }
  function wipeChat() { if (chats) chats.clear(); wipeScreen(); }
  function busy() { return st.state === 'thinking' || st.state === 'speaking'; }
  function stopTurn() {                     // the turn that is running (or being spoken) belongs to what is being left
    accDiscard();                           // half a sentence is never carried over
    if (!busy()) return;
    closeVoiceTurn(true);
    st.turnId++;
    if (st.abort) { try { st.abort.abort(); } catch (e) { /* ignore */ } }
    stopPlayback(); resumeListening();
  }
  function showSaved(id, messages) {        // a conversation as the server has it
    var entries = messages.map(function (m) {
      var mine = m.role === 'user';
      var label = mine ? 'You' : TUTOR + (MODELS[m.model] ? ' · ' + MODELS[m.model] : '');
      if (m.interrupted) label += ' · interrupted';
      if (!m.saved) label += ' · not saved yet';
      return { k: mine ? 'me' : 'al', t: m.links ? m.text + ' ' + m.links : m.text, w: label };
    });
    var shown = Array.prototype.filter.call(el.log.children, function (d) { return kindOf(d) === 'me' || kindOf(d) === 'al'; });
    var same = chat.server === id && shown.length === entries.length && entries.every(function (e, i) {
      return kindOf(shown[i]) === e.k && shown[i].querySelector('.txt').textContent === e.t;
    });
    chat.server = id;
    if (same) { saveChat(); return; }
    var live = st.liveBubble;
    wipeScreen(); if (chats) chats.clear();
    chat.server = id;
    entries.forEach(function (e) { el.log.appendChild(msgEl(e.k, e.t, e.w)); });
    if (live) { el.log.appendChild(live); st.liveBubble = live; }
    el.log.scrollTop = el.log.scrollHeight;
    saveChat();
  }
  var shelfHooks = {
    tutor: TUTOR, busy: busy, stopTurn: stopTurn, show: showSaved,
    inCall: function () { return !!st.stream; },
    turn: function () { return st.turnId; },
    current: function () { return chat.saved && SAVED_ID.test(chat.server) ? chat.server : ''; },
    temporary: function () { return !!chat.server && !SAVED_ID.test(chat.server); },
    saving: function (on) { chat.saved = !!on; },
    empty: function (text) { wipeChat(); if (text) addMsg('sys', text); },
    note: function (text) { addMsg('sys', text); },
    newConversation: function () { startNew(); },
    signedOut: function () { signedOut(); }
  };
  function syncShelf(store) {               // only a server with a database says anything about saving
    shelfStore = store;
    if (shelf) { shelf.sync(store); return; }
    if (shelfLoading) return;
    shelfLoading = true;
    var script = document.createElement('script');
    script.src = '/saved.js';
    script.onload = function () { shelf = window.TutorShelf.create(shelfHooks); shelf.sync(shelfStore); };
    script.onerror = function () { shelfLoading = false; script.remove(); };
    document.head.appendChild(script);
  }
  function signedOut() {
    if (st.state !== 'idle') hangUp();
    wipeChat(); chat.ready = false;
    if (shelf) shelf.signedOut();           // the list of conversations goes too
    notice('Signed out. Reload this page and sign in again (password or private link).');
  }
  function syncChat() {                     // at start, and whenever the page comes back
    if (chat.off || chat.asking) return;
    chat.asking = true;
    fetch('/api/conversation', { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
      if (r.status === 401) { signedOut(); return null; }
      if (r.status === 404) { chat.off = true; return null; }               // a server from before this feature
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (info) {
      if (!info) return;
      // another person signed in on this browser: nothing of the previous one stays, on disk or in this page
      var removed = chats.claim(info.account);
      if (removed || (chat.account && info.account !== chat.account)) { location.reload(); return; }
      chat.account = info.account || '';
      chat.tries = 0; el.logout.hidden = false;
      if (chat.ready && info.user !== chat.user) { wipeScreen(); chat.ready = false; }  // signed in anew elsewhere
      if (!chat.ready) restoreChat(info);
      else if (!busy() && !(info.store && info.store.saving)) {             // (a turn says it itself)
        chat.saved = false; followConversation(info.conversation);
      }
      if (info.store) syncShelf(info.store);
    }).catch(function (e) {
      console.warn('conversation not restored yet:', e.message);
      if (!chat.ready && chat.tries < CHAT_RETRY_MS.length) setTimeout(syncChat, CHAT_RETRY_MS[chat.tries++]);
    }).then(function () { chat.asking = false; });
  }
  if (chats) {
    window.addEventListener('storage', function (e) {       // started over or signed out in another tab
      if ((e.key === window.TutorChat.KEY || e.key === null) && e.newValue === null) {
        if (!chat.saved) wipeScreen();                     // saved: the server knows what happened
        syncChat();                                        // and whose sign-in this is now
      }
      if (e.key === window.TutorChat.ACCOUNT_KEY) syncChat();      // somebody else signed in, in another tab
    });
    window.addEventListener('online', syncChat);
    window.addEventListener('pageshow', function (e) { if (e.persisted) syncChat(); });
  }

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
  function enqueueAudio(b64, id) { enqueueSound(function () { return b64ToBuf(b64); }, id); }
  /* `bytes()` -> an audio file; `pause`: seconds of quiet after it; `starting(at, previousEnd)` when it is scheduled */
  function enqueueSound(bytes, id, pause, starting) {
    st.pending++;
    st.playChain = st.playChain.then(function () {
      if (id !== st.turnId || !st.ctx) return null;
      return decode(bytes());
    }).then(function (buf) {
      if (!buf || id !== st.turnId || !st.ctx) return;
      var src = st.ctx.createBufferSource();
      src.buffer = buf; src.connect(st.outAnalyser || st.ctx.destination);
      var t = Math.max(st.ctx.currentTime + 0.03, st.nextTime);
      if (starting) starting(t, st.nextTime);
      src.start(t); st.nextTime = t + buf.duration + (pause || 0);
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
    if (id !== st.turnId || !st.streamDone || st.pending > 0 || st.sources.size > 0 || voiceLeft(id)) return;
    if (st.state !== 'thinking' && st.state !== 'speaking') return;
    after(AFTER_PLAYBACK_MS, function () {
      if (id === st.turnId && st.sources.size === 0 && (st.state === 'thinking' || st.state === 'speaking')) resumeListening();
    });
  }

  // ---------------------------------------------------------------- a reply spoken on this device
  // The server sends sentences without audio. Each one is synthesised in turn (the next while the previous one plays) and
  // scheduled like server audio. `left` counts the sentences not yet scheduled: the page does not listen while any is.
  var SPEAK_TIMEOUT_MS = 30000;
  function voiceLeft(id) { return !!st.voice && st.voice.id === id && st.voice.left > 0; }
  function newVoiceTurn(id, signal) {
    return { id: id, signal: signal, steps: +el.dvSteps.value, sentAt: performance.now(), confirmed: false,
             chain: Promise.resolve(), left: 0, asked: 0, pieces: 0, synthMs: [], audioMs: [], why: [],
             firstSoundMs: null, gapMs: 0, fallback: 0, hidden: 0 };
  }
  function speakPiece(turn, text) {
    var stale = function () { return turn.id !== st.turnId; };
    turn.left++;
    turn.asked++;
    turn.chain = turn.chain.then(async function () {
      if (stale()) return;
      var made = null, bytes = null, why = '';
      if (!turn.fallback && dv.usable()) {     // a reply that fell back stays in the server voice to its end
        try { made = await dv.synth(text, turn.steps, stale); }
        catch (e) { why = e.code; console.warn('device voice:', e.message); }
      }
      if (stale()) return;
      if (made) bytes = made.wav;
      else {                                                                          // never a silent reply
        turn.fallback = 1; turn.why.push(why || dv.why());
        bytes = await serverSpeak(text, turn.signal);
      }
      if (!bytes || stale()) return;
      if (document.hidden) turn.hidden = 1;
      enqueueSound(function () { return bytes; }, turn.id, made ? window.TutorDeviceVoice.tailSeconds(text) : 0,
                   function (at, previousEnd) {
        var wait = 1000 * (at - st.ctx.currentTime);
        if (turn.firstSoundMs == null) turn.firstSoundMs = Math.round(performance.now() - turn.sentAt + wait);
        else turn.gapMs += Math.max(0, 1000 * (at - previousEnd));
        turn.pieces++;
        if (made) { turn.synthMs.push(made.synthMs); turn.audioMs.push(made.audioMs); }
        if (st.state === 'thinking') setState('speaking');
      });
    }).catch(function (e) { console.warn('device voice:', e.message); })
      .then(function () { turn.left--; maybeFinishPlayback(turn.id); });
  }
  async function serverSpeak(text, signal) {      // one sentence in the server's voice -> WAV bytes, or null
    var ctl = new AbortController(), stop = function () { ctl.abort(); };
    if (signal.aborted) return null;
    signal.addEventListener('abort', stop);
    var timer = after(SPEAK_TIMEOUT_MS, stop);
    try {
      var r = await fetch('/api/speak', { method: 'POST', credentials: 'same-origin', signal: ctl.signal,
        headers: { 'Content-Type': 'application/json', 'X-Voice': el.voice.value || '' }, body: JSON.stringify({ text: text }) });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return await r.arrayBuffer();
    } catch (e) {
      if (!signal.aborted) notice('A part of the reply could not be spoken. It is on the screen.');
      return null;
    } finally { cancel(timer); signal.removeEventListener('abort', stop); }
  }
  function closeVoiceTurn(interrupted) {          // the reply is over, played or not: one line for the server's log
    var turn = st.voice;
    st.voice = null;
    if (!turn || !turn.confirmed || !turn.asked) return;
    if (callStats) {
      callStats[!turn.fallback ? 'device' : turn.synthMs.length ? 'mixed' : 'server']++;
      turn.why.forEach(noteWhy);
    }
    var cold = dv.judge({ synthMs: turn.synthMs, audioMs: turn.audioMs, hidden: turn.hidden });   // the slow-device rule
    var report = { ev: 'reply', steps: turn.steps, pieces: turn.pieces, gap_ms: Math.round(turn.gapMs), synth_ms: turn.synthMs,
                   audio_ms: turn.audioMs, threads: dv.threads(), cold: cold ? 1 : 0, fallback: turn.fallback,
                   interrupted: interrupted ? 1 : 0, hidden: turn.hidden };
    if (turn.firstSoundMs != null) {
      report.first_sound_ms = turn.firstSoundMs;
      dv.note('last reply: first sound after ' + (turn.firstSoundMs / 1000).toFixed(1) + ' s, ' +
              (turn.gapMs / 1000).toFixed(1) + ' s of silence between pieces');
    }
    reportVoice(report);
  }

  // ---------------------------------------------------------------- recorder
  function startRecorder() {
    if (st.reopening || micState() === 'ended') return;     // no microphone to record from (it is being opened again)
    discardRecorder();
    var chunks = [];
    st.recChunks = chunks;
    try {
      st.rec = st.recMime ? new MediaRecorder(st.stream, { mimeType: st.recMime }) : new MediaRecorder(st.stream);
    } catch (e) {
      notice('This browser cannot record audio (' + e.name + ').'); hangUp(); return;
    }
    var r = st.rec;
    r.ondataavailable = function (e) { if (e.data && e.data.size) { chunks.push(e.data); hiddenAdd('bytes', e.data.size); } };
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
      function finish(blob) { if (done) return; done = true; cancel(guard); again(); res(blob); }
      var guard = after(2000, function () { finish(null); });   // a recorder that never reports 'stop' must not block sending
      r.onstop = function () { finish(new Blob(chunks, { type: r.mimeType || st.recMime || 'audio/webm' })); };
      try { r.stop(); } catch (e) { finish(null); }
    });
  }

  // ---------------------------------------------------------------- "Black screen": a locked, pure black cover
  // Android browsers silence the microphone once the screen is off. So for the pocket or the table the screen stays on but
  // shows pure black (an AMOLED panel then draws very little) and takes no input; the call goes on. Only holding the small
  // circle in the middle opens it. It can never outlive the call (hangUp).
  var HOLD_MS = 1500, HINT_MS = 2500;
  var page = document.querySelector('main'), cover = $('blackout'), holdDot = $('blackHold'), blackBtn = $('blackBtn');
  var themeMeta = document.querySelector('meta[name="theme-color"]'), themeColor = themeMeta && themeMeta.content;
  var blk = { on: false, pointers: new Set(), holding: null, holdTimer: 0, hintTimer: 0, fullscreen: false,
              swallowUntil: 0, leaving: false };

  function keepAwake() {                // the screen wake lock of a call (the system drops it whenever the page is hidden)
    if (!navigator.wakeLock || !st.stream || document.hidden || st.wakeAsked || (st.wake && !st.wake.released)) return;
    st.wakeAsked = true;
    navigator.wakeLock.request('screen').then(function (w) {
      st.wakeAsked = false;
      if (st.stream) st.wake = w; else w.release();
    }, function () { st.wakeAsked = false; /* optional */ });
  }
  function enterFullscreen() {          // not everywhere (iPhone) and may be refused: the cover works without it
    var root = document.documentElement;
    if (document.fullscreenElement || !root.requestFullscreen) return;
    try {
      var p = root.requestFullscreen({ navigationUI: 'hide' });
      if (p && p.then) p.then(function () { blk.fullscreen = true; if (!blk.on) leaveFullscreen(); }, function () {});
    } catch (e) { /* refused */ }
  }
  function leaveFullscreen() {
    if (blk.fullscreen && document.fullscreenElement) document.exitFullscreen().catch(function () {});
    blk.fullscreen = false;
  }
  // Back button / gesture: two extra history entries are pushed by the tap that locks (entries made without a tap may be
  // skipped by the browser), and going back from them is answered by going forward again. Unlocking takes both away.
  function depth() { return (history.state && history.state.blackout) || 0; }
  function unwind() { if (depth()) history.go(-depth()); }
  window.addEventListener('popstate', function () { if (blk.on && depth() < 2) history.go(2 - depth()); });
  window.addEventListener('pageshow', function () { if (!blk.on) unwind(); });        // reloaded while locked

  function showHint() {
    cover.classList.add('shown');
    clearTimeout(blk.hintTimer);
    blk.hintTimer = setTimeout(function () { if (blk.holding === null) cover.classList.remove('shown'); }, HINT_MS);
  }
  function lock() {
    if (blk.on || !st.stream || !cover) return;
    blk.on = true;
    if (!depth()) { history.pushState({ blackout: 1 }, ''); history.pushState({ blackout: 2 }, ''); }
    cover.hidden = false;
    page.inert = true;                                      // nothing underneath can be focused or activated
    cover.focus({ preventScroll: true });
    document.documentElement.classList.add('covered');
    if (themeMeta) themeMeta.content = '#000000';
    ribbons.cover(true);
    enterFullscreen(); keepAwake(); showHint();
  }
  function unlock() {
    if (!blk.on) return;
    blk.on = false;
    endHold(); clearTimeout(blk.hintTimer); blk.pointers.clear();
    cover.classList.remove('shown'); cover.hidden = true;
    page.inert = false;
    document.documentElement.classList.remove('covered');
    if (themeMeta) themeMeta.content = themeColor;
    ribbons.cover(false);
    leaveFullscreen();
    if (!blk.leaving) unwind();                             // (not while the page itself is being left)
  }
  function onDot(e, slack) {
    var r = holdDot.getBoundingClientRect();
    return Math.hypot(e.clientX - (r.left + r.width / 2), e.clientY - (r.top + r.height / 2)) <= (r.width / 2) * slack;
  }
  function endHold() {
    clearTimeout(blk.holdTimer); blk.holding = null;
    if (cover) cover.classList.remove('holding');
  }
  function startHold(e) {
    blk.holding = e.pointerId;
    cover.classList.add('holding');
    blk.holdTimer = setTimeout(function () {
      blk.swallowUntil = performance.now() + 600;           // the lifting finger must not press what appears under it
      unlock();
    }, HOLD_MS);
  }
  if (cover) {
    cover.addEventListener('pointerdown', function (e) {
      e.preventDefault();
      if (e.isPrimary) blk.pointers.clear();                // the browser's word that no other finger is down
      blk.pointers.add(e.pointerId);
      showHint(); keepAwake();
      // one finger only, on the circle: a second finger (a pocket) cancels
      if (blk.pointers.size > 1) endHold();
      else if (e.button === 0 && onDot(e, 1.15)) startHold(e);
    });
    cover.addEventListener('pointermove', function (e) { if (e.pointerId === blk.holding && !onDot(e, 1.35)) endHold(); });
    ['pointerup', 'pointercancel'].forEach(function (type) {
      cover.addEventListener(type, function (e) {
        blk.pointers.delete(e.pointerId);
        if (e.pointerId === blk.holding) endHold();
        // the back gesture or Esc can end fullscreen (the cover stays): a touch brings it back
        if (type === 'pointerup' && blk.on) enterFullscreen();
      });
    });
    ['touchstart', 'touchmove', 'touchend', 'wheel', 'contextmenu', 'dblclick'].forEach(function (type) {
      cover.addEventListener(type, function (e) { e.preventDefault(); e.stopPropagation(); }, { passive: false });
    });
    ['keydown', 'keypress', 'keyup', 'gesturestart', 'gesturechange'].forEach(function (type) {
      window.addEventListener(type, function (e) { if (blk.on) { e.preventDefault(); e.stopImmediatePropagation(); } }, true);
    });
    window.addEventListener('click', function (e) {
      if (blk.on || performance.now() < blk.swallowUntil) { e.preventDefault(); e.stopImmediatePropagation(); }
    }, true);
    if (blackBtn) blackBtn.onclick = lock;
  }

  // ---------------------------------------------------------------- the system silenced the microphone: say so
  // With the screen off the user sees nothing, so the page says it: a ready-made recording (web/mic-warning.mp3, the
  // project's own TTS, Supertonic F1), loaded at the start of the call and played once per time the page is hidden.
  var WARNING_URL = '/mic-warning.mp3';
  var MIC_DEAD_MS = 5000;           // this much digital silence (all zeros, or the track muted) while listening
  function loadWarning(ctx) {
    st.warnBuf = null;
    fetch(WARNING_URL, { credentials: 'same-origin' })
      .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.arrayBuffer(); })
      .then(function (bytes) { if (st.ctx !== ctx) return; return decode(bytes).then(function (buf) { if (st.ctx === ctx) st.warnBuf = buf; }); })
      .catch(function (e) { console.warn('no spoken warning:', e.message); });
  }
  function watchMic(rms, dt, heard) {
    var track = st.stream.getAudioTracks()[0];
    var dead = (!!track && track.muted) || (heard && rms === 0);        // room noise is never exactly zero
    var listening = (st.state === 'listening' || st.state === 'hearing') && !st.warning && !!st.warnBuf;
    if (st.hidden.deadMic.push(dead, listening, dt)) { playWarning(); reportVisibility('warn'); }
  }
  // While it plays, the loop neither listens nor records: the warning is never taken for the user's speech.
  function playWarning() {
    var src = st.ctx.createBufferSource(), done = false;
    function over() {
      if (done) return;
      done = true;
      after(AFTER_PLAYBACK_MS, function () {
        if (st.warning !== src) return;
        st.warning = null;
        if (st.stream && (st.state === 'listening' || st.state === 'hearing')) { vadListen.reset(); startRecorder(); }
      });
    }
    st.warning = src;
    discardRecorder(); vadListen.reset(); setState('listening');
    src.buffer = st.warnBuf;
    src.connect(st.outAnalyser || st.ctx.destination);
    src.onended = over;
    after(st.warnBuf.duration * 1000 + 1000, over);        // should 'ended' never come
    resumeAudio();
    src.start();
  }
  function stopWarning() {
    var src = st.warning; st.warning = null;
    if (src) { src.onended = null; try { src.stop(); } catch (e) { /* done */ } }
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
  function poll() {                 // second clock: only while the audio thread is quiet (not there, or the context stopped)
    if (!st.stream || !st.analyser) return;
    var now = performance.now();
    if (now - st.lastFrame < 200 || now - st.lastTick < TICK_MS - 5) return;    // worker and page timer both call this
    var running = st.ctx.state === 'running';
    if (!running) resumeAudio();
    tick(running ? readRms() : 0, Math.min(200, now - st.lastTick), running);
  }
  function tick(rms, dt, heard) {   // one step of the listening loop: `rms` of the last `dt` ms of the microphone
    var now = performance.now(), ev;
    if (st.hidden) countHidden(rms, now - st.lastTick, heard && !st.muted);
    st.lastTick = now;
    if (st.muted || !st.stream || st.reopening) return;
    if (st.hidden) watchMic(rms, dt, heard);
    if (st.warning) return;         // the warning is playing: what the microphone picks up now is not the user
    if (st.state === 'listening' || st.state === 'hearing') {
      hiddenAdd('listen', dt);
      ev = vadListen.push(rms, dt);
      if (vadListen.inSpeech && rms > vadListen.thresholds().stop) {   // voiced frame: feeds the silence timeout + segment stats
        st.acc.noteVoice(now); st.segVoiced += dt; hiddenAdd('voiced', dt);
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
    closeVoiceTurn(false);
    if (!st.stream) return;
    accDiscard();                         // every turn starts with an empty buffer
    setState('listening');
    vadListen.reset(); vadBarge.reset();
    startRecorder();
  }
  function bargeIn() {
    closeVoiceTurn(true);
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
    hiddenAdd('segs', 1);
    if (stt) recognizeSegment(blob, idx, voiced, gen); else postSegment(blob, idx, voiced, gen);
    renderAcc();
  }
  async function recognizeSegment(blob, idx, voiced, gen) {     // on this device first; the server takes what it cannot do
    var res = await stt.recognize(blob, function () { return gen !== st.accGen; }, voiced);
    if (gen !== st.accGen) return;
    if (res.location === 'drop') dropSegment(idx, voiced, res); else postSegment(blob, idx, voiced, gen, res);
  }
  // Short, and the device made nothing of it (stt-client.js): the same as a segment the server answers with
  // dropped=empty, but the audio stays here. The server only gets the numbers, for its log; nothing waits for that.
  function dropSegment(idx, voiced, local) {
    st.acc.resolve(idx, { text: '', dropped: true, sttMs: local.ms });
    console.log('segment dropped: no_text');
    fetch('/api/segment-text', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-Seg': String(idx), 'X-Seg-Voiced-Ms': String(Math.round(voiced)),
                 'X-Stt-Why': 'no_text', 'X-Stt-Hidden': local.hidden ? '1' : '0' },
      body: JSON.stringify({ text: '', stt_ms: local.ms, audio_s: local.audioS, rms: local.rms })
    }).catch(function () { /* a log line only */ });
    renderAcc(); evaluate();
  }
  async function postSegment(blob, idx, voiced, gen, local) {   // audio -> /api/segment, or a local transcript
    var ctl = new AbortController(), t0 = performance.now();
    st.segCtl.add(ctl);
    var timer = after(SEG_REQUEST_TIMEOUT_MS, function () { try { ctl.abort(); } catch (e) { /* ignore */ } });
    try {
      var onDevice = !!local && local.location === 'device';
      var headers = { 'Content-Type': blob.type || 'audio/webm', 'X-Seg': String(idx), 'X-Seg-Voiced-Ms': String(Math.round(voiced)) };
      if (onDevice) headers['Content-Type'] = 'application/json';
      else if (local && local.location === 'fallback') {
        headers['X-Stt-Fallback'] = '1';
        headers['X-Stt-Why'] = local.why;            // a fixed code and a flag, for the server's log
        headers['X-Stt-Hidden'] = local.hidden ? '1' : '0';
      }
      var r = await fetch(onDevice ? '/api/segment-text' : '/api/segment', {
        method: 'POST', credentials: 'same-origin', signal: ctl.signal, headers: headers,
        body: onDevice ? JSON.stringify({ text: local.text, stt_ms: local.ms, audio_s: local.audioS, rms: local.rms }) : blob
      });
      if (gen !== st.accGen) return;
      // the server no longer takes transcripts (restarted with the feature off): send the audio after all
      if (onDevice && !r.ok && r.status !== 401 && r.status !== 429) return postSegment(blob, idx, voiced, gen, { location: 'fallback', why: 'text_rejected', hidden: document.hidden });
      if (r.status === 401) { signedOut(); return; }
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
    } finally { cancel(timer); st.segCtl.delete(ctl); }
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
      st.liveBubble.querySelector('.txt').textContent = text; st.meBubble = st.liveBubble; st.liveBubble = null;
    } else st.meBubble = addMsg('me', text, 'You');
    st.meBubble.dataset.pending = '1'; saveChat();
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
    var headers = { 'Content-Type': ctype, 'X-Mode': el.mode.value, 'X-Model': el.model.value, 'X-Effort': el.effort.value, 'X-Voice': el.voice.value || '',
                    'X-Practice': el.mode.value === 'chat' ? '0' : '1' };   // legacy header: an old server still honours corrections on/off
    if (chat.saved && shelf) headers['X-Conversation'] = shelf.header();
    st.voice = null;
    st.replied = false;
    st.serverWhy = !HAS_DEVICE_VOICE ? '' : dv ? dv.why() : 'loading';
    if (dv && dv.usable()) {                // the model is ready: from this reply on, this device speaks
      headers['X-Device-Voice'] = '1';
      st.voice = newVoiceTurn(id, st.abort.signal);
    }
    try {
      var r = await fetch(url, { method: 'POST', body: body, credentials: 'same-origin', signal: st.abort.signal, headers: headers });
      if (r.status === 401) { signedOut(); return; }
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
    if (st.pending === 0 && st.sources.size === 0 && !voiceLeft(id)) {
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
        if (ev.conversation) followConversation(ev.conversation, st.textTurn ? st.meBubble : null);
        if (ev.store && shelf) shelf.turn(ev.store, ev.memory);
        if (!st.textTurn) addMsg('me', ev.text, 'You');   // a phrase-mode turn already shows the live bubble
        // an older server ignores the header and sends audio: then nothing is spoken here
        if (st.voice && ev.voice === 'device') st.voice.confirmed = true;
        break;
      case 'reply':
        if (st.textTurn && st.meBubble) delete st.meBubble.dataset.pending;
        appendAl(ev.text);
        if (!st.replied && callStats && !(st.voice && st.voice.confirmed)) {        // a reply in the server's voice
          callStats.server++;
          noteWhy(st.serverWhy || 'unavailable');
        }
        st.replied = true;
        if (ev.spoken && st.voice && st.voice.id === id && st.voice.confirmed) speakPiece(st.voice, ev.text);
        break;
      case 'audio':
        if (st.state === 'thinking') setState('speaking');
        if (st.turnInfo && st.turnInfo.firstAudioAt == null) st.turnInfo.firstAudioAt = performance.now();
        enqueueAudio(ev.data, id); break;
      case 'error':
        notice(ev.message || 'Something went wrong.');
        if (ev.chat && ev.message) addMsg('sys', ev.message);      // e.g. no credit, daily limit: also in the chat
        break;
      case 'done':
        if (st.alBubble) delete st.alBubble.dataset.pending;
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
        saveChat();
        if (ev.store && shelf) shelf.turn(ev.store);
        break;
      default: break;                               // state, ping, empty
    }
  }

  // "What's new in my project?": the server asks the tutor a fixed question (no audio); the tutor answers by voice
  function askContextNews() {
    if (!st.stream || (st.state !== 'listening' && st.state !== 'hearing')) return;
    var id = ++st.turnId;
    accDiscard(); st.turnInfo = null; st.meBubble = null;
    discardRecorder(); vadListen.reset(); vadBarge.reset();
    setState('thinking');
    postTurn('/api/context-news', '{}', 'application/json', id);
  }

  // ---------------------------------------------------------------- the microphone (the choice: mic.js)
  var micPanel = Mic.panel({ md: navigator.mediaDevices, select: el.micInput, echo: el.micEcho, note: el.micNote,
    find: el.micFind, changed: function () { reopenMic('change'); }, devicesChanged: devicesChanged });
  var MIC_RETRIES = 3;                  // a microphone that keeps stopping is not opened for ever

  function attachMic(opened) {
    st.stream = opened.stream; st.micId = opened.id;
    st.micSrc = st.ctx.createMediaStreamSource(st.stream);
    st.micSrc.connect(st.analyser);
    if (st.micNode) st.micSrc.connect(st.micNode);
    st.stream.getAudioTracks().forEach(function (t) {
      t.enabled = !st.muted;
      t.onmute = noteMute;
      t.onended = micEnded;
    });
  }
  function detachMic() {
    st.stream.getTracks().forEach(function (t) { t.onmute = t.onended = null; t.stop(); });
    st.micSrc.disconnect();
    micPanel.use(null);
  }
  function micStopped() {               // never leave that behind a black screen
    if (blk.on) unlock();
    notice('The microphone stopped. Hang up and call again.');
  }
  function micEnded() {                 // the device went away, or the system closed it
    noteStates();
    if (++st.micLosses > MIC_RETRIES) micStopped(); else reopenMic('lost');
  }
  function warnKind(kind) {             // once, each time a Bluetooth microphone comes into use
    if (kind === 'bluetooth' && st.micKind !== kind) addMsg('sys', Mic.SLOW + ' To change it: Options, Microphone.');
    st.micKind = kind;
  }
  /* `why`: 'open' (the call starts), 'change' (chosen in Options), 'lost' (the one in use went away) */
  async function micOpened(opened, why) {
    await micPanel.refresh();                                   // names are listed once the microphone was allowed
    if (st.stream !== opened.stream) return;                    // hung up or changed again meanwhile
    var track = st.stream.getAudioTracks()[0];
    micPanel.use(track);
    Mic.report('call', why, opened, micPanel.devices());
    if (opened.missing) addMsg('sys', 'The chosen microphone is not available. Using the default one.');
    else if (why === 'lost') addMsg('sys', 'The microphone stopped and was opened again.');
    warnKind(micPanel.kind());
  }
  function devicesChanged() {
    if (!st.stream || st.reopening) return;
    var devices = micPanel.devices();
    if (st.micId && devices.length && !devices.some(function (d) { return d.id === st.micId; })) { reopenMic('lost'); return; }
    micPanel.use(st.stream.getAudioTracks()[0]);
    warnKind(micPanel.kind());
  }
  // The old track is stopped before the new one is asked for: a browser changes how it records (and on Android where
  // sound goes) only when no microphone is open.
  async function reopenMic(why) {
    if (!st.stream) return;                                     // no call: the next one opens what is chosen
    if (st.reopening) { st.reopenAgain = why; return; }
    var ctx = st.ctx, opened = null;
    st.reopening = true; st.reopenAgain = '';
    if (st.state === 'hearing') { vadListen.reset(); setState('listening'); await cutSegment(); }    // keep what was said
    if (st.ctx !== ctx) return;                                 // hung up meanwhile
    discardRecorder(); vadListen.reset(); vadBarge.reset();
    detachMic();
    try { opened = await Mic.open(navigator.mediaDevices, Mic.prefs()); } catch (e) { console.warn('microphone:', e.message); }
    if (st.ctx !== ctx) { if (opened) opened.stream.getTracks().forEach(function (t) { t.stop(); }); return; }
    st.reopening = false;
    if (!opened) { noteStates(); micStopped(); return; }
    attachMic(opened);
    if (st.state === 'listening' && !st.warning) startRecorder();
    micOpened(opened, why);
    if (st.reopenAgain === 'change') reopenMic('change');
  }

  // ---------------------------------------------------------------- call lifecycle
  async function startCall() {
    notice('');
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      notice('Microphone access needs a secure (https) page in a modern browser.'); return;
    }
    setInCall(true);
    callStats = newCallStats();
    st.ctx = new AC();
    unlockAudio(st.ctx);                            // synchronously inside the tap, before any await
    startNotification();
    var opened;
    try {
      opened = await Mic.open(navigator.mediaDevices, Mic.prefs());
    } catch (e) {
      notice('Microphone not available: ' + (e.name === 'NotAllowedError' ? 'permission denied.' : e.message));
      try { st.ctx.close(); } catch (e2) { /* ignore */ }
      st.ctx = null; callStats = null; setInCall(false); stopNotification(); return;
    }
    st.analyser = st.ctx.createAnalyser(); st.analyser.fftSize = 1024;
    st.buf = new Float32Array(st.analyser.fftSize); st.bytes = new Uint8Array(st.analyser.fftSize);
    st.muted = false; st.micKind = ''; st.micLosses = 0; st.reopening = false; st.reopenAgain = '';
    attachMic(opened);
    st.outAnalyser = st.ctx.createAnalyser(); st.outAnalyser.fftSize = 1024;   // tutor voice -> speakers, measured on the way
    st.outBuf = st.outAnalyser.getFloatTimeDomainData ? new Float32Array(1024) : new Uint8Array(1024);
    st.outAnalyser.connect(st.ctx.destination);
    st.turnId++;
    st.callStart = Date.now();
    st.clockTimer = setInterval(function () { el.timer.textContent = fmt(Date.now() - st.callStart); }, 500);
    st.lastTick = performance.now(); st.lastFrame = 0;
    startClockWorker();
    st.vadTimer = setInterval(poll, TICK_MS);
    startAudioClock(st.ctx, st.micSrc);
    st.ctx.onstatechange = function () { noteStates(); resumeAudio(); };
    loadWarning(st.ctx);
    if (!chat.ready) syncChat();
    if (blackBtn) blackBtn.hidden = false;
    el.call.textContent = 'Hang up'; el.call.classList.add('active');
    el.mute.disabled = false; el.mute.textContent = 'Mute'; el.mute.classList.remove('on');
    el.news.disabled = false; el.news.title = '';
    addMsg('sys', 'Connected. Just start talking. Model: ' + MODELS[el.model.value] + effortTag(el.effort.value) + ' · mode: ' + el.mode.value);
    keepAwake();
    resumeListening();
    micOpened(opened, 'open');
  }
  function hangUp() {
    st.turnId++;
    accDiscard();                                   // forget accumulated text, cancel segment uploads in flight
    closeVoiceTurn(true);
    reportCall();
    reportVisibility('end'); st.hidden = null;      // only when hung up while hidden (notification, lost session)
    unlock(); stopWarning(); st.warnBuf = null;     // the black screen never outlives the call
    if (blackBtn) blackBtn.hidden = true;
    if (st.abort) { try { st.abort.abort(); } catch (e) { /* ignore */ } st.abort = null; }
    stopPlayback(); discardRecorder();
    if (st.outAnalyser) { st.outAnalyser.disconnect(); st.outAnalyser = null; }
    clearInterval(st.vadTimer); clearInterval(st.clockTimer);
    stopClockWorker(); stopNotification();
    if (st.micNode) { st.micNode.port.onmessage = null; st.micNode.disconnect(); }
    st.micNode = null; st.micSrc = null;
    if (st.ctx) st.ctx.onstatechange = null;
    if (st.stream) st.stream.getTracks().forEach(function (t) { t.stop(); });
    if (st.ctx) { try { st.ctx.close(); } catch (e) { /* ignore */ } }
    if (st.wake) { try { st.wake.release(); } catch (e) { /* ignore */ } st.wake = null; }
    var secs = st.callStart ? fmt(Date.now() - st.callStart) : '';
    st.stream = null; st.ctx = null; st.analyser = null; st.muted = false; st.pending = 0; st.streamDone = true;
    st.reopening = false; st.reopenAgain = ''; micPanel.use(null);
    setState('idle'); renderAcc();
    setInCall(false);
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

  el.call.onclick = function () {               // the one way into a conversation, and so into sending a turn
    if (st.state !== 'idle') hangUp(); else if (!gate.locked) startCall();
  };
  el.mute.onclick = toggleMute;
  el.news.onclick = askContextNews;
  el.send.onclick = doSend;
  el.clear.onclick = doClear;
  el.reset.onclick = function () {
    // without saving, a new conversation removes this one: ask first
    if (!chat.saved && !window.confirm('Start a new conversation?\n\nThe messages here are removed and ' + TUTOR + ' forgets them.')) return;
    startNew();
  };
  async function startNew() {                       // start over: the tutor forgets, the messages leave the screen
    accDiscard();                                   // a new conversation never inherits half a sentence
    stopTurn();
    try {
      var r = await fetch('/api/reset', { method: 'POST', credentials: 'same-origin', body: '{}', headers: { 'Content-Type': 'application/json' } });
      if (r.status === 401) { signedOut(); return; }
      if (!r.ok) throw new Error('server said ' + r.status);
      wipeChat();
      if (chat.saved && shelf) shelf.started();
      addMsg('sys', 'New conversation: ' + TUTOR + ' starts with a fresh session.' +
        (chat.saved ? ' The previous one is under “Chats”.' : ''));
    } catch (e) { notice('Could not reset: ' + e.message); }
  }
  el.logout.onclick = async function () {
    if (!window.confirm('Sign out on this device?\n\n' + (chat.saved ? 'Saved conversations stay in the database.'
      : 'The saved conversation is removed and ' + TUTOR + ' forgets it.'))) return;
    if (st.state !== 'idle') hangUp();
    var r;
    try {
      r = await fetch('/api/logout', { method: 'POST', credentials: 'same-origin', body: '{}', headers: { 'Content-Type': 'application/json' } });
    } catch (e) { notice('Could not sign out: ' + e.message); return; }
    if (!r.ok && r.status !== 401) { notice('Could not sign out: server said ' + r.status); return; }
    wipeChat(); chat.ready = false;
    location.reload();                              // -> the sign-in page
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
    if (r.status === 401) { signedOut(); return; }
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
        st.restarting = false; el.restart.disabled = false; updateGate();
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
    if (document.visibilityState === 'visible') syncChat();
    if (st.stream && document.visibilityState === 'hidden') {
      var since = performance.now();
      st.hidden = { since: since, beatAt: since, muteSent: false, win: emptyStats(), total: emptyStats(),
                    deadMic: Vad.createDeadMicWatch(MIC_DEAD_MS) };
      noteStates(); reportVisibility('hidden'); resumeAudio();
      endHold();                                    // a half-done hold never completes with the screen off
    }
    if (document.visibilityState !== 'visible' || !st.ctx) return;
    noteStates(); reportVisibility('visible'); st.hidden = null;
    resumeAudio();
    if (keeper && keeper.paused) playKeeper();      // another player took over for a while
    if (st.stream && !st.reopening && st.stream.getAudioTracks().every(function (t) { return t.readyState === 'ended'; })) {
      notice('The microphone stopped while the page was in the background. Hang up and call again.');
    }
    keepAwake();    // the system releases the lock whenever the page is hidden, so take it again
  });
  window.addEventListener('pagehide', function () {
    blk.leaving = true;                             // unlocking here must not move through the history
    if (st.state !== 'idle') hangUp();
    blk.leaving = false;
  });
  gateReady = true;
  setState('idle');
  syncChat();
})();
