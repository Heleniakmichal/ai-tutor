/* Voice on this device (experimental): Supertonic 3 in the browser speaks the reply. Loaded by app.js only when the
 * option is on. The model files, the cache and the worker are those of the speed test (/tts-test), so nothing is
 * downloaded twice. This file owns the files and the worker; app.js owns the reply and its playback. Whatever goes wrong
 * here ends in state "failed" and app.js takes the server voice for the rest of the call. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TutorDeviceVoice = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var LOAD_TIMEOUT_MS = 90000, DOWNLOAD_STALL_MS = 90000;
  // one piece: a phone measured about 100 ms per character at 8 steps, so this is three times that
  function synthTimeoutMs(text) { return Math.max(30000, text.length * 300); }
  // the speed test's "automatic"
  function threadsFor(cores) { return Math.min(4, Math.ceil((cores || 2) / 2)); }
  // the pause after a piece, as the server voice has it (tts._tail_silence), in seconds
  function tailSeconds(text) { return /[.!?]\s*$/.test(text) ? 0.22 : 0.08; }

  var WHY = {
    memory: 'not enough memory', timeout: 'it was too slow', worker_crash: 'it crashed', storage: 'a file is missing',
    signin: 'sign in again', unavailable: 'this server does not offer it'
  };
  var because = function (code) { return WHY[code] || 'it could not run'; };

  /* options: after / cancel (the call's timers), report(fields), failed(message), crashed() = switch the option off */
  function create(options) {
    var $ = function (id) { return document.getElementById(id); };
    var el = { box: $('dvBox'), status: $('dvStatus'), get: $('dvGet'), bar: $('dvBar'), note: $('dvNote'),
               licence: $('dvLicence'), size: $('dvSize') };
    var on = false, inCall = false, info = null, worker = null, waiting = null, nextId = 1, session = 0;
    var state = 'off', queue = Promise.resolve(), threads = 0, last = '';

    var cacheName = function () { return 'ai-tutor-ttstest-' + info.tag; };
    var mb = function (bytes) { return Math.round(bytes / 1e6); };
    function mark(stage) { try { localStorage.setItem('alcall.dvBusy', stage); } catch (e) { /* private mode */ } }
    function unmark() { try { localStorage.removeItem('alcall.dvBusy'); } catch (e) { /* private mode */ } }

    function show(next, text) {
      state = next;
      var shown = {
        off: '', checking: 'Voice: looking for its files…', unavailable: 'Voice: on the server (' + because('unavailable') + ')',
        missing: 'Voice: on the server (this device has not downloaded its voice yet)', downloading: '',
        idle: 'Voice: on this device from the next call', loading: 'Voice: loading it on this device…',
        ready: 'Voice: on this device' + (last ? ' · ' + last : ''), failed: ''
      }[next];
      el.box.hidden = next === 'off';
      el.box.classList.toggle('local', next === 'ready');
      el.status.textContent = text || shown;
      el.get.hidden = el.note.hidden = next !== 'missing';
      el.bar.hidden = next !== 'downloading';
    }

    // ---------------------------------------------------------------- worker
    function drop() {
      session++;
      if (worker) { worker.terminate(); worker = null; }
      if (waiting) waiting.fail('stopped');
      queue = Promise.resolve();
      unmark();
    }
    function spawn() {
      worker = new Worker('/tts-test-worker.js', { type: 'module' });
      worker.onmessage = function (e) {
        var d = e.data;
        if (!waiting || d.id !== waiting.id) return;
        if (d.type === 'progress') waiting.progress(d);
        else if (d.type === 'error') waiting.fail(d.code, d.message);
        else waiting.done(d);
      };
      worker.onerror = function (e) { if (waiting) waiting.fail('worker_crash', e.message); };
    }
    function ask(msg, timeoutMs, onProgress) {         // one request at a time (the queue sees to that)
      return new Promise(function (res, rej) {
        var timer = 0;
        var arm = function () {
          options.cancel(timer);
          timer = options.after(timeoutMs, function () { if (waiting) waiting.fail('timeout'); });
        };
        var end = function (fn, v) { options.cancel(timer); waiting = null; fn(v); };
        msg.id = nextId++;
        waiting = {
          id: msg.id,
          done: function (v) { end(res, v); },
          fail: function (code, message) { var e = new Error(message || code); e.code = code; end(rej, e); },
          progress: function (p) { arm(); if (onProgress) onProgress(p); }
        };
        arm();
        worker.postMessage(msg);
      });
    }

    function fail(stage, code) {
      drop();
      options.report({ ev: 'error', stage: stage, code: code });
      var message = 'The voice on this device stopped (' + because(code) + '). The server voice is used for the rest of this call.';
      show('failed', 'Voice: on the server (' + because(code) + ')');
      options.failed(message);
    }

    // ---------------------------------------------------------------- files
    async function cached() {
      if (!await caches.has(cacheName())) return false;
      var cache = await caches.open(cacheName());
      for (var i = 0; i < info.files.length; i++) if (!await cache.match(info.files[i].url)) return false;
      return true;
    }
    async function check() {
      var mine = session;
      show('checking');
      try {
        var r = await fetch('/api/tts-test', { credentials: 'same-origin' });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        var body = await r.json();
        if (mine !== session) return;
        info = body;
        var have = await cached();
        if (mine !== session) return;
        if (!have) {
          el.size.textContent = mb(info.total_bytes);
          el.licence.href = info.base + 'model/LICENSE';
          el.get.textContent = 'Download about ' + mb(info.total_bytes) + ' MB';
          return show('missing');
        }
        show('idle');
        if (inCall) load();
      } catch (e) {
        if (mine === session) show('unavailable');
      }
    }
    async function download() {
      if (state !== 'missing') return;
      var mine = session, t0 = performance.now();
      show('downloading', 'Voice: downloading…');
      try {
        var estimate = navigator.storage && navigator.storage.estimate ? await navigator.storage.estimate() : null;
        if (estimate && estimate.quota - estimate.usage < info.total_bytes) {
          var full = new Error('not enough storage'); full.code = 'storage'; throw full;
        }
        if (mine !== session) return;
        spawn();
        el.bar.max = info.total_bytes; el.bar.value = 0;
        await ask({ type: 'download', files: info.files, cacheName: cacheName() }, DOWNLOAD_STALL_MS, function (p) {
          el.bar.value = p.loaded;
          el.status.textContent = 'Voice: downloading it once, ' + mb(p.loaded) + ' of ' + mb(info.total_bytes) +
            ' MB (the server voice speaks meanwhile)';
        });
        if (mine !== session) return;
        worker.terminate(); worker = null;
        options.report({ ev: 'download', download_ms: Math.round(performance.now() - t0) });
        show('idle');
        if (inCall) load();
      } catch (e) {
        if (mine !== session) return;
        drop();
        options.report({ ev: 'error', stage: 'download', code: e.code || 'download' });
        show('missing', 'Voice: the download stopped (' + (e.code === 'storage' ? 'not enough storage' : because(e.code)) + ')');
      }
    }

    // ---------------------------------------------------------------- load, synthesise
    function load() {
      var mine = session;
      show('loading');
      queue = queue.then(async function () {
        if (mine !== session) return;
        try {
          mark('load');
          spawn();
          threads = window.crossOriginIsolated ? threadsFor(navigator.hardwareConcurrency) : 1;
          var r = await ask({ type: 'load', base: info.base, runtime: info.runtime.wasm, backend: 'wasm',
                              cacheName: cacheName(), threads: threads, voice: info.voice }, LOAD_TIMEOUT_MS,
                            function () {});
          if (mine !== session) return;
          unmark();
          threads = r.threads;
          options.report({ ev: 'load', load_ms: r.load_ms, threads: threads });
          show('ready');
        } catch (e) {
          if (mine === session) fail('load', e.code || 'model_load');
        }
      });
    }
    /* -> {wav: ArrayBuffer, synthMs, audioMs}, or null when `stale()` says the piece is no longer wanted.
     * Rejects when this device cannot (then, or already before, state "failed"). */
    function synth(text, steps, stale) {
      var mine = session;
      var out = queue.then(async function () {
        if (stale()) return null;
        if (mine !== session || state !== 'ready') throw new Error('not ready');
        try {
          mark('synth');
          var r = await ask({ type: 'run', text: text, lang: info.lang, steps: steps, speed: info.speed },
                            synthTimeoutMs(text));
          unmark();
          return { wav: r.wav, synthMs: r.synth_ms, audioMs: Math.round(1000 * r.audio_s) };
        } catch (e) {
          if (mine === session) fail('synth', e.code || 'synth');
          throw e;
        }
      });
      queue = out.catch(function () {}).then(function () {});
      return out;
    }

    el.get.onclick = download;
    window.addEventListener('pagehide', unmark);          // closed normally: not a crash
    // the marker is still there: the page died while the model was running (most likely out of memory)
    var died = null;
    try { died = localStorage.getItem('alcall.dvBusy'); } catch (e) { /* private mode */ }
    if (died) {
      unmark();
      options.report({ ev: 'error', stage: died === 'load' ? 'load' : 'synth', code: 'page_died' });
      options.crashed();
    }

    return {
      setOn: function (value) {
        if (value === on) return;
        on = value;
        drop();
        if (on) check(); else show('off');
      },
      setInCall: function (value) {
        if (value === inCall) return;
        inCall = value;
        if (!on) return;
        if (inCall) {
          // look again every call: the files may have been deleted on the speed test page, and a failure is forgotten
          if (state === 'idle' || state === 'failed' || state === 'unavailable' || state === 'missing') check();
        } else if (state === 'loading' || state === 'ready' || state === 'failed') {
          drop();                                          // the model's memory is freed between calls
          show('idle');
        }
      },
      // a turn sent now may be answered with text only: this device will speak it
      usable: function () { return on && (state === 'loading' || state === 'ready'); },
      ready: function () { return state === 'ready'; },
      threads: function () { return threads; },
      synth: synth,
      note: function (text) { last = text; if (state === 'ready') show('ready'); }
    };
  }

  return { create: create, synthTimeoutMs: synthTimeoutMs, threadsFor: threadsFor, tailSeconds: tailSeconds };
});
