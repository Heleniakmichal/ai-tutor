/* Speech recognition on this device (docs/adr/0001): consent, one-time download, speed test, one segment at a time.
 * Loaded by app.js only when the server offers it. Whatever the device cannot do (not ready, slow, error, nothing
 * heard) is reported back as such, and app.js sends that segment's audio to the server as before.
 * The pure helpers at the top also load under node (unit tests). */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TutorStt = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var RATE = 16000;
  // The speed test: a fixed amount of work (this much audio, exactly this many tokens). Passing = not slower than
  // DEVICE_TEST_MAX_MS. Measured phones needed 1.8 s and 3.1 s per sentence; 5.7 s was too slow for conversation.
  var DEVICE_TEST_MAX_MS = 4000;
  var TEST_SECONDS = 8, TEST_TOKENS = 32;
  var MIN_JOB_TIMEOUT_MS = 8000;      // a segment may take max(this, its own length) before the server takes over
  var LOAD_TIMEOUT_MS = 90000, DOWNLOAD_STALL_MS = 60000;
  var MAX_QUEUE = 3;                  // segments waiting for the device; more go straight to the server
  var MAX_FAILURES = 2;               // consecutive errors / timeouts, then the server for the rest of this visit
  var SILENCE_RMS = 0.006, PREROLL = 4000;   // 250 ms kept before the first sound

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
  function testAudio() {             // the same quiet noise every time
    var out = new Float32Array(TEST_SECONDS * RATE), x = 12345, i;
    for (i = 0; i < out.length; i++) { x = (x * 1103515245 + 12345) % 2147483648; out[i] = (x / 2147483648 - 0.5) * 0.1; }
    return out;
  }

  // ---------------------------------------------------------------- browser part
  function create() {
    var $ = function (id) { return document.getElementById(id); };
    var el = { box: $('sttBox'), status: $('sttStatus'), offer: $('sttOffer'), offerText: $('sttOfferText'),
               yes: $('sttYes'), no: $('sttNo'), bar: $('sttBar'), change: $('sttChange') };
    var info = null, worker = null, waiting = {}, nextId = 1, session = 0;   // session: bumps when the worker is dropped
    var phase = 'starting', note = '', failures = 0, queue = Promise.resolve(), queued = 0;

    function get(key) { try { return JSON.parse(localStorage.getItem('alcall.' + key)); } catch (e) { return null; } }
    function put(key, v) {
      try {
        if (v == null) localStorage.removeItem('alcall.' + key); else localStorage.setItem('alcall.' + key, JSON.stringify(v));
      } catch (e) { /* private mode */ }
    }
    var mb = function (bytes) { return Math.round(bytes / 1e6); };
    var cacheName = function () { return 'ai-tutor-stt-' + info.tag; };

    var CHANGE = { ready: 'Use the server instead', declined: 'Use this device…', failed: 'Test this device again',
                   broken: 'Try this device again', error: 'Try again', downloading: 'Cancel' };
    function show(next, why) {
      phase = next; note = why || '';
      var where = phase === 'ready' ? 'on this device' : 'on the server';
      el.status.textContent = 'Speech recognition: ' + where + (note ? ' (' + note + ')' : '');
      el.box.classList.toggle('local', phase === 'ready');
      el.offer.hidden = phase !== 'offer';
      el.bar.hidden = phase !== 'downloading';
      el.change.hidden = !CHANGE[phase];
      el.change.textContent = CHANGE[phase] || '';
    }

    // ---------------------------------------------------------------- worker
    function dropWorker() {
      session++;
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
    async function start(test) {           // only after the user said yes
      spawn();
      var mine = session;
      try {
        if (!await downloaded()) {
          var total = info.files.reduce(function (a, f) { return a + f.size; }, 0);
          var code = info.total_bytes - total;     // the scripts, loaded separately by the browser
          el.bar.max = total; el.bar.value = 0;
          show('downloading', 'downloading for this device, ' + mb(info.total_bytes) + ' MB');
          await call({ type: 'download', files: info.files, cacheName: cacheName() }, DOWNLOAD_STALL_MS, function (p) {
            el.bar.value = p.loaded;
            el.status.textContent = 'Speech recognition: on the server (downloading for this device: ' +
              mb(p.loaded + code) + ' of ' + mb(info.total_bytes) + ' MB)';
          });
        }
      } catch (e) {
        if (mine !== session) return;
        dropWorker();
        show('error', 'the download failed: ' + e.message);
        return;
      }
      if (mine !== session) return;
      var stored = get('sttTest'), needTest = test || !stored || stored.tag !== info.tag;
      var hidden = document.hidden, watch = function () { hidden = hidden || document.hidden; };
      document.addEventListener('visibilitychange', watch);
      try {
        put('sttBusy', info.tag);        // still there on the next visit = the page died while the model was running
        show('loading', needTest ? 'testing this device…' : 'loading the model…');
        await call({ type: 'load', base: info.base, model: info.model, cacheName: cacheName() }, LOAD_TIMEOUT_MS);
        if (needTest) {
          var audio = testAudio();
          var r = await call({ type: 'run', audio: audio, maxTokens: TEST_TOKENS, minTokens: TEST_TOKENS },
                             DEVICE_TEST_MAX_MS * 4, null, [audio.buffer]);
          if (!testPassed(r.ms)) throw new Error('too slow: ' + (r.ms / 1000).toFixed(1) + ' s in the speed test');
          put('sttTest', { tag: info.tag, ok: true, ms: Math.round(r.ms) });
        }
        if (mine !== session) return;
        failures = 0;
        show('ready');
      } catch (e) {
        if (mine !== session) return;
        dropWorker();
        var why = e.message === 'timeout' ? 'this device was too slow' : e.message;
        if (hidden) { show('error', 'the test was interrupted: keep this page open'); return; }   // not the device's fault
        put('sttTest', { tag: info.tag, ok: false, why: why.slice(0, 200) });
        show('failed', why);
      } finally {
        document.removeEventListener('visibilitychange', watch);
        if (mine === session || !worker) put('sttBusy', null);
      }
    }
    async function init() {
      el.box.hidden = false;
      var supported = window.Worker && window.WebAssembly && window.caches && window.OfflineAudioContext && window.ReadableStream;
      if (!supported) return show('unsupported', 'this browser cannot run it');
      try {
        var r = await fetch('/api/stt', { credentials: 'same-origin' });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        info = await r.json();
      } catch (e) { return show('unsupported', 'on-device recognition is unavailable'); }
      el.offerText.textContent = 'Recognise your speech on this device? Your audio then stays here and only the text is sent ' +
        '(a part it cannot understand still goes to the server). The first use downloads about ' + mb(info.total_bytes) +
        ' MB (' + mb(info.model_bytes) + ' MB of it is the speech model): better on Wi-Fi. A short speed test follows.';
      var choice = get('sttChoice'), stored = get('sttTest');
      if (get('sttBusy') === info.tag) {
        put('sttBusy', null);
        stored = { tag: info.tag, ok: false, why: 'the page closed while the model was running' };
        put('sttTest', stored);
      }
      if (choice === 'no') return show('declined');
      if (choice !== 'yes') return show('offer');
      if (stored && stored.tag === info.tag && !stored.ok) return show('failed', stored.why);
      if (!await downloaded()) return show('offer');     // the browser dropped the files: ask again before downloading
      return start(false);
    }

    el.yes.onclick = function () { put('sttChoice', 'yes'); put('sttTest', null); start(true); };
    el.no.onclick = function () { put('sttChoice', 'no'); show('declined'); };
    el.change.onclick = async function () {
      if (phase === 'ready' || phase === 'downloading') { put('sttChoice', 'no'); dropWorker(); show('declined'); }
      else if (phase === 'declined') { if (await downloaded()) el.yes.onclick(); else show('offer'); }
      else el.yes.onclick();
    };
    window.addEventListener('pagehide', function () { put('sttBusy', null); });   // closed normally: not a crash

    // ---------------------------------------------------------------- segments
    async function decode(blob) {                      // any recorder format -> 16 kHz mono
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
    function last(where) {
      if (phase === 'ready') el.status.textContent = 'Speech recognition: on this device' +
        (where === 'fallback' ? ' (the last part was recognised on the server)' : '');
    }
    async function job(blob, isStale) {
      if (isStale()) return { location: 'stale' };
      if (phase !== 'ready') return { location: 'fallback' };
      var mine = session, pcm, speech;
      try { pcm = await decode(blob); speech = trimLeadingSilence(pcm); }
      catch (e) { console.warn('on-device recognition: cannot decode the recording', e); return { location: 'fallback' }; }
      if (!speech) return { location: 'fallback' };
      var audioS = pcm.length / RATE, rms = rmsOf(pcm), copy = speech.slice(), seconds = copy.length / RATE;
      try {
        var r = await call({ type: 'run', audio: copy, maxTokens: maxTokens(seconds) }, jobTimeoutMs(seconds), null, [copy.buffer]);
        failures = 0;
        console.log('on-device recognition:', Math.round(r.ms), 'ms for', seconds.toFixed(1), 's');   // never the text
        if (!usableText(r.text)) return { location: 'fallback' };
        return { location: 'device', text: r.text, ms: Math.round(r.ms), audioS: +audioS.toFixed(2), rms: +rms.toFixed(5) };
      } catch (e) {
        console.warn('on-device recognition failed:', e.message);
        if (mine === session && phase === 'ready') {
          if (++failures >= MAX_FAILURES) { dropWorker(); show('broken', 'this device was too slow or failed'); }
          else restart();
        }
        return { location: 'fallback' };
      }
    }
    function restart() {                 // a stuck or crashed worker: a fresh one, loaded from the cache
      var kept = failures;
      show('loading', 'restarting');     // at once: queued segments must not reach a worker that has no model yet
      start(false).then(function () { failures = kept; });
    }

    init().catch(function (e) { console.warn(e); show('unsupported', 'on-device recognition is unavailable'); });

    return {
      /* -> {location:'device', text, ms, audioS, rms} | {location:'fallback'|'server'|'stale'} */
      recognize: function (blob, isStale) {
        // after a failure on this device (broken, or the worker is restarting) the server is a fallback
        if (phase !== 'ready') return Promise.resolve({ location: phase === 'broken' || failures ? 'fallback' : 'server' });
        if (queued >= MAX_QUEUE) { last('fallback'); return Promise.resolve({ location: 'fallback' }); }
        queued++;
        var out = queue.then(function () { return job(blob, isStale); });
        queue = out.catch(function () {}).then(function () { queued--; });
        return out.then(function (r) { last(r.location); return r; },
                        function () { last('fallback'); return { location: 'fallback' }; });
      }
    };
  }

  return { create: create, trimLeadingSilence: trimLeadingSilence, usableText: usableText, maxTokens: maxTokens,
           jobTimeoutMs: jobTimeoutMs, testPassed: testPassed, DEVICE_TEST_MAX_MS: DEVICE_TEST_MAX_MS };
});
