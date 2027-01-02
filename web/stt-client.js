/* Speech recognition on this device (docs/adr/0001): part of the app. One-time download and speed test start by themselves,
 * then one segment at a time. Loaded by app.js only when the server offers it. No call starts until the setup has ended
 * (gate.js): ready, or a state in which the server listens, or an error with a button. Whatever the device cannot do in a
 * call (weak, slow, error, nothing heard) is reported back as such, and app.js sends that segment's audio to the server.
 * The pure helpers at the top also load under node (unit tests). */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TutorStt = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var RATE = 16000;
  // The speed test: a fixed amount of work (this much audio, exactly this many tokens). Passing = not slower than
  // DEVICE_TEST_MAX_MS. The test covers 8 s of speech, so at 6 s a device still keeps up with a speaker (an old phone measured 4.5 s).
  var DEVICE_TEST_MAX_MS = 6000;
  var TEST_SECONDS = 8, TEST_TOKENS = 32;
  var MIN_JOB_TIMEOUT_MS = 8000;      // a segment may take max(this, its own length) before the server takes over
  var LOAD_TIMEOUT_MS = 90000, DOWNLOAD_STALL_MS = 60000, INFO_TIMEOUT_MS = 20000;
  var MAX_QUEUE = 3;                  // segments waiting for the device; more go straight to the server
  var MAX_FAILURES = 2;               // consecutive errors / timeouts, then the server for the rest of this visit
  // A segment the model makes nothing of is dropped, not sent to the server, when it holds less voice than this. The
  // number is app.js's count for the segment: the audio frames above the VAD's "stop" level after it declared speech, so
  // it is less than the time spoken (the first 120 ms or more and the gaps between words are not in it). On synthetic
  // speech sentences counted 960-1440, above the limit; phrases of three or four words 630-870, so some fall under it.
  var DROP_MAX_VOICED_MS = 700;
  var MAX_DROPS_IN_A_ROW = 2;
  var SILENCE_RMS = 0.006, PREROLL = 4000;   // 250 ms kept before the first sound
  // Caution, because an old test phone froze while a model was loading:
  var TEST_DELAY_MS = 5000;           // quiet time before a speed test: the page settles, the crash marker reaches disk
  var LOCK = 'ai-tutor-stt';          // one tab at a time loads the model

  /* -> the audio from shortly before the first sound on, or null when there is no sound at all */
  function trimLeadingSilence(pcm) {
    var frame = 320, rms = [], peak = 0, i, j, sum, run = 0;
    for (i = 0; i + frame <= pcm.length; i += frame) {
      for (sum = 0, j = i; j < i + frame; j++) sum += pcm[j] * pcm[j];
      rms.push(Math.sqrt(sum / frame));
      if (rms[rms.length - 1] > peak) peak = rms[rms.length - 1];
    }
    if (peak < SILENCE_RMS) return null;
    var threshold = Math.max(SILENCE_RMS, Math.min(0.02, peak * 0.1));
    for (i = 0; i < rms.length; i++) {
      run = rms[i] >= threshold ? run + 1 : 0;
      if (run === 3) return pcm.subarray(Math.max(0, (i - 2) * frame - PREROLL));      // 60 ms: not a single click
    }
    return pcm;
  }
  function rmsOf(pcm) {
    var sum = 0, i;
    for (i = 0; i < pcm.length; i++) sum += pcm[i] * pcm[i];
    return pcm.length ? Math.sqrt(sum / pcm.length) : 0;
  }
  function usableText(s) { return /[A-Za-z0-9].*[A-Za-z0-9]/.test(s || ''); }
  // the library's own Moonshine limit rounds the length down and can cut a short sentence off
  function maxTokens(seconds) { return Math.max(8, Math.ceil(seconds * 6.5)); }
  function jobTimeoutMs(seconds) { return Math.max(MIN_JOB_TIMEOUT_MS, Math.round(seconds * 1000)); }
  function testPassed(ms) { return ms <= DEVICE_TEST_MAX_MS; }
  // WASM threads wait for each other by spinning. On a phone (a few fast cores, the rest slow) four of them take every
  // core from the page and, when the cores are busy, are slower than two. 0 = the runtime's own choice.
  function threadsFor(userAgent, coarsePointer) { return coarsePointer || /Android|iPhone|iPad|iPod|Mobi/.test(userAgent || '') ? 2 : 0; }
  // an error that says nothing about the device: not remembered, tried again on the next visit
  function notTheDevice(message) {
    return /failed to fetch|dynamically imported module|importing a module|networkerror|load failed|HTTP \d|file is missing/i.test(message);
  }
  function testAudio() {             // the same quiet noise every time
    var out = new Float32Array(TEST_SECONDS * RATE), x = 12345, i;
    for (i = 0; i < out.length; i++) { x = (x * 1103515245 + 12345) % 2147483648; out[i] = (x / 2147483648 - 0.5) * 0.1; }
    return out;
  }

  // a recording in any recorder format -> 16 kHz mono (browser only; /stt-test feeds its recordings through this too)
  async function decodeRecording(blob) {
    var ctx = new OfflineAudioContext(1, 1, RATE), bytes = await blob.arrayBuffer();
    var buf = await new Promise(function (res, rej) {
      var p = ctx.decodeAudioData(bytes, res, rej);
      if (p && p.catch) p.catch(rej);
    });
    var out = new Float32Array(buf.getChannelData(0)), c, i, other;
    for (c = 1; c < buf.numberOfChannels; c++) {
      other = buf.getChannelData(c);
      for (i = 0; i < out.length; i++) out[i] += other[i];
    }
    if (buf.numberOfChannels > 1) for (i = 0; i < out.length; i++) out[i] /= buf.numberOfChannels;
    return out;
  }

  // ---------------------------------------------------------------- browser part
  /* options.inCall: a call is already running; app.js reports later changes with setInCall().
   * options.onPhase(phase) is told every change and options.changed() every step of the progress (see part()).
   * For synthesis on the device (device-voice.js), which must never cost recognition its place: options.makeRoom() frees
   * the voice model after a memory failure (-> false: none was held). */
  function create(options) {
    var $ = function (id) { return document.getElementById(id); };
    var el = { box: $('sttBox'), status: $('sttStatus'), bar: $('sttBar'), change: $('sttChange') };
    var info = null, worker = null, waiting = {}, nextId = 1, session = 0;   // session: bumps when the worker is dropped
    var phase = 'starting', failures = 0, queue = Promise.resolve(), queued = 0;
    // The safety net for that rule: how many empty results may still be dropped. Text from the model sets it, every empty
    // result takes one (dropped or not), so a third empty result in a row always goes to the server, and a model that has
    // never returned text drops nothing.
    var dropsLeft = 0;
    var inCall = !!(options && options.inCall), testing = null, waiters = [];  // testing: set while a speed test runs
    var release = null, marked = false;                                        // this tab's lock and crash marker
    // a part failed while the page was hidden (a phone slows it down then): the server until the page is looked at again
    var hiddenSlow = false;
    var reason = '', loadedBytes = 0, signedOut = false, retryOnShow = false;
    var changed = function () { if (options && options.changed) options.changed(); };

    function get(key) { try { return JSON.parse(localStorage.getItem('alcall.' + key)); } catch (e) { return null; } }
    function put(key, v) {
      try {
        if (v == null) localStorage.removeItem('alcall.' + key); else localStorage.setItem('alcall.' + key, JSON.stringify(v));
      } catch (e) { /* private mode */ }
    }
    var mb = function (bytes) { return Math.round(bytes / 1e6); };
    var cacheName = function () { return 'ai-tutor-stt-' + info.tag; };

    // there is no way to turn it off; a button only appears to try again
    var RETRY = { failed: 'Test this device again', broken: 'Try this device again', error: 'Try again', storage: 'Try again' };
    var SETUP = { downloading: 1, waiting: 1, testing: 1 };
    function show(next, why) {
      phase = next; reason = why || '';
      if (next === 'error') retryOnShow = !!document.hidden;         // the phone was put away: again when looked at
      var where = phase === 'ready' ? 'on this device' : SETUP[phase] ? 'setting up' : phase === 'error' ? 'not ready'
        : 'on the server';
      el.status.textContent = phase === 'loading' ? 'Speech recognition loading…'
        : 'Speech recognition: ' + where + (why ? ' (' + why + ')' : '');
      el.box.classList.toggle('local', phase === 'ready');
      el.bar.hidden = phase !== 'downloading';
      el.change.hidden = !RETRY[phase];
      el.change.textContent = RETRY[phase] || '';
      if (options && options.onPhase) options.onPhase(next);
    }
    function failed(why) { put('sttTest', { tag: info.tag, ok: false, why: why }); show('failed', why); }

    // ---------------------------------------------------------------- waiting, one tab at a time, crash marker
    function blocked() { return inCall || document.hidden; }
    function idle() { return new Promise(function (res) { if (blocked()) waiters.push(res); else res(); }); }
    function wake() { if (!blocked()) waiters.splice(0).forEach(function (res) { res(); }); }
    function claim() {                  // -> false when another tab is working on the model
      if (release || !navigator.locks) return Promise.resolve(true);
      return new Promise(function (answer) {
        navigator.locks.request(LOCK, { ifAvailable: true }, function (lock) {
          if (!lock) { answer(false); return; }
          return new Promise(function (res) { release = res; answer(true); });
        }).catch(function () { answer(true); });
      });
    }
    function free() { if (release) release(); release = null; }
    // the marker: still there on the next visit (and no tab holds the lock) = the page died while the model was running
    function mark() { marked = true; put('sttBusy', info.tag); }
    function unmark() { if (marked) { marked = false; put('sttBusy', null); } }

    // ---------------------------------------------------------------- worker
    function dropWorker() {
      session++;
      dropsLeft = 0;                  // the next model has to show again that it hears
      if (worker) { worker.terminate(); worker = null; }
      Object.keys(waiting).forEach(function (id) { waiting[id].fail(new Error('stopped')); });
    }
    function spawn() {
      dropWorker();
      worker = new Worker('/stt-worker.js', { type: 'module' });
      worker.onmessage = function (e) {
        var w = waiting[e.data.id];
        if (!w) return;
        if (e.data.type === 'progress') w.progress(e.data);
        else if (e.data.type === 'error') w.fail(new Error(e.data.message));
        else w.done(e.data);
      };
      worker.onerror = function () {
        Object.keys(waiting).forEach(function (id) { waiting[id].fail(new Error('the recognition worker crashed')); });
      };
    }
    function call(msg, timeoutMs, onProgress, transfer) {
      return new Promise(function (res, rej) {
        var id = nextId++, timer = 0;
        function arm() { clearTimeout(timer); timer = setTimeout(function () { finish(rej, new Error('timeout')); }, timeoutMs); }
        function finish(fn, v) { clearTimeout(timer); delete waiting[id]; fn(v); }
        waiting[id] = {
          done: function (v) { finish(res, v); }, fail: function (e) { finish(rej, e); },
          progress: function (p) { arm(); if (onProgress) onProgress(p); }
        };
        arm();
        msg.id = id;
        worker.postMessage(msg, transfer || []);
      });
    }

    // ---------------------------------------------------------------- download, load, speed test
    async function downloaded() {
      var cache = await caches.open(cacheName());
      for (var i = 0; i < info.files.length; i++) if (!await cache.match(info.files[i].url)) return false;
      return true;
    }
    async function start(forceTest) {
      spawn();
      var mine = session, fresh = false;
      var alone = await claim();           // one tab downloads and loads; the lock is held until the setup is over
      if (mine !== session) return;
      if (!alone) { dropWorker(); return show('error', 'another tab is setting this up'); }
      var have;
      try { have = await downloaded(); }
      catch (e) { if (mine !== session) return; dropWorker(); free(); return show('storage', 'this browser cannot store it'); }
      if (have) loadedBytes = info.total_bytes;
      // nothing is downloaded during a call (the files can be gone when the model is restarted in one)
      while (!have && inCall) {
        show('waiting', 'the files are downloaded after the call');
        await idle();
        if (mine !== session) return;
      }
      try {
        if (!have) {
          var total = info.files.reduce(function (a, f) { return a + f.size; }, 0);
          var code = info.total_bytes - total;     // the scripts, loaded separately by the browser
          var progress = function (loaded) {
            el.bar.value = loaded;
            loadedBytes = loaded + code;
            el.status.textContent = 'Speech recognition: setting up (downloading it once, ' + mb(loadedBytes) + ' of ' +
              mb(info.total_bytes) + ' MB)';
            changed();
          };
          if (mine !== session) return;
          el.bar.max = total; el.bar.value = 0;
          show('downloading');
          progress(0);
          await call({ type: 'download', files: info.files, cacheName: cacheName() }, DOWNLOAD_STALL_MS,
                     function (p) { progress(p.loaded); });
          fresh = true;
          loadedBytes = info.total_bytes;
        }
      } catch (e) {
        if (mine !== session) return;
        dropWorker(); free();
        // no room: this device cannot, and the server listens. Anything else is tried again.
        if (/quota/i.test(e.name + ' ' + e.message)) return show('storage', 'not enough storage');
        signedOut = /HTTP 40[13]/.test(e.message);
        console.warn('on-device recognition: the download failed:', e.message);
        return show('error', signedOut ? 'sign in again' : 'the download failed');
      }
      if (mine !== session) return;
      var stored = get('sttTest'), needTest = forceTest || !stored || stored.tag !== info.tag || !stored.ok;
      // A speed test (and the first load after a download) never starts during a call or in a hidden page.
      while ((needTest || fresh) && blocked()) {
        show('waiting', 'downloaded, ' + mb(info.total_bytes) + ' MB; this device is ' +
          (needTest ? 'tested' : 'set up') + ' after the call');
        await idle();
        if (mine !== session) return;
      }
      try {
        mark();
        if (needTest) {
          testing = { force: forceTest };
          show('testing', 'testing this device…');
          await new Promise(function (res) { setTimeout(res, TEST_DELAY_MS); });
          if (mine !== session) return;
        } else show('loading');
        var coarse = !!window.matchMedia && window.matchMedia('(pointer: coarse)').matches;
        await call({ type: 'load', base: info.base, model: info.model, cacheName: cacheName(),
                     threads: threadsFor(navigator.userAgent, coarse) }, LOAD_TIMEOUT_MS);
        if (needTest) {
          var audio = testAudio();
          var r = await call({ type: 'run', audio: audio, maxTokens: TEST_TOKENS, minTokens: TEST_TOKENS },
                             DEVICE_TEST_MAX_MS * 4, null, [audio.buffer]);
          if (mine !== session) return;
          if (!testPassed(r.ms)) { dropWorker(); return failed('too slow: ' + (r.ms / 1000).toFixed(1) + ' s in the speed test'); }
          put('sttTest', { tag: info.tag, ok: true, ms: Math.round(r.ms) });
        }
        if (mine !== session) return;
        failures = 0;
        show('ready');
      } catch (e) {
        if (mine !== session) return;
        dropWorker();
        console.warn('on-device recognition: the model did not start:', e.message);
        if (notTheDevice(e.message)) show('error', 'could not load the model');
        else failed(e.message === 'timeout' ? 'this device was too slow' : 'the model could not run on this device');
      } finally {
        if (mine === session || !worker) { testing = null; unmark(); free(); }
      }
    }
    // A call or a hidden page would slow the speed test (and a loaded old phone may freeze): stop it, redo it later.
    function interrupt() {
      if (!testing) return;
      var force = testing.force;
      testing = null;
      dropWorker(); unmark();            // the lock stays: the new start() needs it at once
      show('waiting', 'this device is tested after the call');
      start(force);
    }
    async function init() {
      el.box.hidden = false;
      var supported = window.Worker && window.WebAssembly && window.caches && window.OfflineAudioContext && window.ReadableStream;
      if (!supported) return show('unsupported', 'this browser cannot run it');
      var ctl = new AbortController(), timer = setTimeout(function () { ctl.abort(); }, INFO_TIMEOUT_MS);
      try {
        var r = await fetch('/api/stt', { credentials: 'same-origin', signal: ctl.signal });
        if (r.status === 404) return show('unsupported', 'this server does not offer it');
        signedOut = r.status === 401 || r.status === 403;
        if (!r.ok) throw new Error('HTTP ' + r.status);
        info = await r.json();
      } catch (e) {            // the network, not the device: never a quiet switch to the server
        return show('error', signedOut ? 'sign in again' : 'the server could not be reached');
      } finally { clearTimeout(timer); }
      put('sttChoice', null);           // earlier versions could be turned off; that choice no longer counts
      if (!await claim()) return show('error', 'another tab is setting this up');
      var crashed = get('sttBusy') === info.tag;
      if (crashed) put('sttTest', { tag: info.tag, ok: false, why: 'the page closed while the model was running' });
      put('sttBusy', null);
      var stored = get('sttTest');
      if (stored && stored.tag !== info.tag) stored = null;
      if (stored && !stored.ok) { free(); return show('failed', stored.why); }
      return start(false);
    }

    function retry() {
      if (signedOut) return location.reload();                       // -> the sign-in page
      if (!info) { show('starting'); return begin(); }
      var again = phase === 'failed' || phase === 'broken';    // after a download or load error a passed test still counts
      if (again) put('sttTest', null);
      start(again);
    }
    el.change.onclick = retry;
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) return interrupt();
      hiddenSlow = false; wake();
      if (retryOnShow && phase === 'error') { retryOnShow = false; retry(); }
    });
    window.addEventListener('pagehide', function () { unmark(); free(); });   // closed normally: not a crash

    // ---------------------------------------------------------------- segments
    // why the server takes a segment: a short fixed code for its log (server.STT_FALLBACK_REASONS), never any text
    function fallback(why) { return { location: 'fallback', why: why, hidden: !!document.hidden }; }
    function notReady() { return fallback(phase === 'broken' ? 'broken' : 'not_ready'); }
    function last(where) {
      if (phase === 'ready') el.status.textContent = 'Speech recognition: on this device' +
        (where === 'fallback' ? ' (the last part was recognised on the server)' : '');
    }
    async function job(blob, isStale, voicedMs) {
      if (isStale()) return { location: 'stale' };
      if (phase !== 'ready') return notReady();
      if (hiddenSlow && document.hidden) return fallback('hidden_slow');
      var mine = session, pcm, speech;
      try { pcm = await decodeRecording(blob); speech = trimLeadingSilence(pcm); }
      catch (e) { console.warn('on-device recognition: cannot decode the recording', e); return fallback('decode'); }
      if (!speech) return fallback('no_speech');
      var audioS = pcm.length / RATE, rms = rmsOf(pcm), copy = speech.slice(), seconds = copy.length / RATE;
      try {
        var r = await call({ type: 'run', audio: copy, maxTokens: maxTokens(seconds) }, jobTimeoutMs(seconds), null, [copy.buffer]);
        failures = 0;
        console.log('on-device recognition:', Math.round(r.ms), 'ms for', seconds.toFixed(1), 's');   // never the text
        var nums = { ms: Math.round(r.ms), audioS: +audioS.toFixed(2), rms: +rms.toFixed(5) };
        if (!usableText(r.text)) {
          var drop = dropsLeft > 0 && voicedMs < DROP_MAX_VOICED_MS;
          if (dropsLeft > 0) dropsLeft--;
          return drop ? Object.assign({ location: 'drop', hidden: !!document.hidden }, nums) : fallback('no_text');
        }
        dropsLeft = MAX_DROPS_IN_A_ROW;
        return Object.assign({ location: 'device', text: r.text }, nums);
      } catch (e) {
        console.warn('on-device recognition failed:', e.message);
        // slow because the screen is off says nothing about the device: not counted, and no model reload in the background
        if (document.hidden) hiddenSlow = true;
        else if (mine === session && phase === 'ready') {
          // out of memory with the voice model beside it: the voice moves to the server and recognition starts afresh
          if (/memory|alloc|OOM|crashed/i.test(e.message) && options && options.makeRoom && options.makeRoom()) {
            failures = 0;
            restart();
          } else if (++failures >= MAX_FAILURES) { dropWorker(); show('broken', 'this device was too slow or failed'); }
          else restart();
        }
        return fallback(e.message === 'timeout' ? 'timeout' : 'worker');
      }
    }
    function restart() {                 // a stuck or crashed worker: a fresh one, loaded from the cache
      var kept = failures;
      show('loading', 'restarting');     // at once: queued segments must not reach a worker that has no model yet
      start(false).then(function () { failures = kept; });
    }

    function begin() {                 // anything unforeseen in the browser: this device cannot
      return init().catch(function (e) { console.warn(e); show('unsupported', 'on-device recognition is unavailable'); });
    }
    begin();

    return {
      setInCall: function (value) {
        inCall = !!value;
        if (inCall) interrupt(); else wake();
      },
      /* for the gate and its progress line: state = the phase; bytes only once the file list is known */
      part: function () {
        return { state: phase, why: reason, loaded: loadedBytes, total: info ? info.total_bytes : 0,
                 button: signedOut ? 'Sign in again' : 'Try again', act: retry };
      },
      /* voicedMs: how much voice the page heard in the segment.
       * -> {location:'device', text, ms, audioS, rms} | {location:'drop', ms, audioS, rms, hidden} (nothing to send)
       *    | {location:'fallback', why, hidden} | {location:'server'|'stale'} */
      recognize: function (blob, isStale, voicedMs) {
        // after a failure on this device (broken, or the worker is restarting) the server is a fallback
        if (phase !== 'ready') return Promise.resolve(phase === 'broken' || failures ? notReady() : { location: 'server' });
        if (queued >= MAX_QUEUE) { last('fallback'); return Promise.resolve(fallback('queue_full')); }
        queued++;
        var out = queue.then(function () { return job(blob, isStale, voicedMs); });
        queue = out.catch(function () {}).then(function () { queued--; });
        return out.then(function (r) { last(r.location); return r; },
                        function () { last('fallback'); return fallback('worker'); });
      }
    };
  }

  return { create: create, trimLeadingSilence: trimLeadingSilence, usableText: usableText, maxTokens: maxTokens,
           jobTimeoutMs: jobTimeoutMs, testPassed: testPassed, DEVICE_TEST_MAX_MS: DEVICE_TEST_MAX_MS,
           DROP_MAX_VOICED_MS: DROP_MAX_VOICED_MS,
           notTheDevice: notTheDevice, threadsFor: threadsFor, decodeRecording: decodeRecording };
});
