/* Speech synthesis on this device (docs/adr/0009): Supertonic 3 in the browser speaks the replies. Part of the app, like
 * on-device recognition (stt-client.js): loaded when the server offers it, sets itself up, and the server voice speaks
 * whenever the device cannot: not set up yet, too weak, out of memory, too slow, or the chosen voice is only on the
 * server. The files and the worker are those of the speed test (/tts-test), so nothing is downloaded twice.
 * This file owns the files, the model and the verdict about the device; app.js owns the reply and its playback.
 * The pure helpers at the top also load under node (unit tests). */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TutorDeviceVoice = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var LOAD_TIMEOUT_MS = 90000, DOWNLOAD_STALL_MS = 90000, STYLE_TIMEOUT_MS = 30000;
  var CALL_DOWNLOAD_BPS = 250000;     // download speed while a call is running, so that the call keeps the line
  var MAX_FAILURES = 2;               // failed sentences in a row, then the server for the rest of this visit
  var MAX_CRASHES = 2;                // page deaths with the model working and no good call between them
  // A device is hopelessly slow when synthesis takes more than SLOW_RATIO times the length of the audio, over a whole
  // reply, SLOW_REPLIES times in a row. A phone that is meant to stay on the device measured about 1.1-1.2.
  var SLOW_RATIO = 2, SLOW_REPLIES = 2;
  var MIN_JUDGED_AUDIO_MS = 3000;     // a very short reply is mostly fixed overhead and says little
  var LOCK = 'ai-tutor-voice';        // one tab at a time holds the model

  // one piece: a phone measured about 100 ms per character at 8 steps, so this is three times that
  function synthTimeoutMs(text) { return Math.max(30000, text.length * 300); }
  // the speed test's "automatic"
  function threadsFor(cores) { return Math.min(4, Math.ceil((cores || 2) / 2)); }
  // the pause after a piece, as the server voice has it (tts._tail_silence), in seconds
  function tailSeconds(text) { return /[.!?]\s*$/.test(text) ? 0.22 : 0.08; }

  // synthesis waits for recognition to be set up, and a device too weak for that is not asked to do this too
  function recognitionGate(phase) {
    if (phase === 'failed' || phase === 'broken') return 'weak';
    return phase === 'ready' || phase === 'unsupported' || phase === 'error' || phase === 'off' ? 'go' : 'wait';
  }
  /* What to do now. s: {unsupported, unavailable, started, verdict (remembered), broken (this visit), error,
   * recognition (stt-client's phase), loaded, voice (name | null = only on the server | undefined = not known yet),
   * files (true | false), seen (the size and licence were shown), hidden, inCall}. Only 'ready' speaks on the device. */
  function decide(s) {
    if (s.unsupported) return 'unsupported';
    if (s.unavailable) return 'unavailable';
    if (!s.started) return 'starting';
    if (s.verdict) return 'failed';
    if (s.broken) return 'broken';
    if (s.error) return 'error';
    var gate = recognitionGate(s.recognition);
    if (gate !== 'go') return gate === 'weak' ? 'weak' : 'waiting';
    if (s.loaded) return 'ready';
    if (s.voice === undefined) return 'starting';
    if (s.voice === null) return 'server_voice';
    if (!s.files) return s.seen ? 'download' : 'consent';
    return s.hidden && !s.inCall ? 'later' : 'load';
  }
  /* The count of slow replies in a row, after one more reply. synthMs / audioMs: one number per sentence. */
  function slowStep(count, synthMs, audioMs) {
    var sum = function (a) { return a.reduce(function (x, y) { return x + y; }, 0); };
    var audio = sum(audioMs);
    if (audio < MIN_JUDGED_AUDIO_MS) return count;
    return sum(synthMs) > SLOW_RATIO * audio ? count + 1 : 0;
  }

  var WHY = {
    memory: 'not enough memory', model_load: 'the model could not be loaded', timeout: 'it was too slow',
    slow: 'this device is too slow for it', worker_crash: 'it crashed', synth: 'it failed',
    page_died: 'the page closed while it was running', storage: 'not enough storage', signin: 'sign in again',
    download: 'the download failed', runtime: 'its program did not load', other_tab: 'another tab is using it'
  };
  var because = function (code) { return WHY[code] || 'it could not run'; };
  var mb = function (bytes) { return Math.round(bytes / 1e6); };

  /* options: after / cancel (the call's timers), report(fields), say(message in the chat), inCall, voice (see decide),
   * recognition (stt-client's phase, or 'off') */
  function create(options) {
    var $ = function (id) { return document.getElementById(id); };
    var el = { box: $('dvBox'), status: $('dvStatus'), button: $('dvButton'), bar: $('dvBar'), note: $('dvNote'),
               licence: $('dvLicence'), size: $('dvSize') };
    var info = null, unsupported = false, unavailable = false, started = false;
    var inCall = !!options.inCall, voice = options.voice, recognition = options.recognition;
    var files = false, verdict = null, broken = null, error = null, errorWhileHidden = false, failures = 0;
    var model = null, loaded = false, loading = false, style = null, styling = null, badStyle = null, cold = true;
    var session = 0, queue = Promise.resolve(), threads = 0, last = '';       // session: bumps when the model is dropped
    var downloader = null, downloaded = 0, downloadBytes = 0, release = null, marked = false;

    // ---------------------------------------------------------------- what is remembered in the browser
    function read(key) { try { return localStorage.getItem('alcall.' + key); } catch (e) { return null; } }
    function write(key, value) {
      try {
        if (value == null) localStorage.removeItem('alcall.' + key); else localStorage.setItem('alcall.' + key, value);
      } catch (e) { /* private mode */ }
    }
    // records about this model version only: a new one is tried afresh
    function get(key) {
      try { var v = JSON.parse(read(key)); return v && v.tag === info.tag ? v : null; } catch (e) { return null; }
    }
    function put(key, fields) { write(key, fields && JSON.stringify(Object.assign({ tag: info.tag }, fields))); }
    function remember(why) {
      verdict = why;
      put('dvOff', { why: why });
      options.report({ ev: 'off', code: why });
    }
    // the marker: still there on the next visit (and no tab holds the lock) = the page died while the model was working
    function mark(stage) { marked = true; write('dvBusy', stage); }
    function unmark() { if (marked) { marked = false; write('dvBusy', null); } }
    function claim() {                                            // -> false when another tab holds the model
      if (release || !navigator.locks) return Promise.resolve(true);
      return new Promise(function (answer) {
        navigator.locks.request(LOCK, { ifAvailable: true }, function (lock) {
          if (!lock) { answer(false); return; }
          return new Promise(function (res) { release = res; answer(true); });
        }).catch(function () { answer(true); });
      });
    }
    function free() { if (release) release(); release = null; }

    // ---------------------------------------------------------------- a worker, one request at a time
    function spawn() {
      var worker = new Worker('/tts-test-worker.js', { type: 'module' }), waiting = null, nextId = 1;
      worker.onmessage = function (e) {
        var d = e.data;
        if (!waiting || d.id !== waiting.id) return;
        if (d.type === 'progress') waiting.progress(d);
        else if (d.type === 'error') waiting.fail(d.code, d.message);
        else waiting.done(d);
      };
      worker.onerror = function (e) { if (waiting) waiting.fail('worker_crash', e.message); };
      return {
        post: function (msg) { worker.postMessage(msg); },
        ask: function (msg, timeoutMs, onProgress) {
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
        },
        stop: function () { worker.terminate(); if (waiting) waiting.fail('stopped'); }
      };
    }

    // ---------------------------------------------------------------- the decision, and what follows from it
    var cacheName = function () { return 'ai-tutor-ttstest-' + info.tag; };
    function chosen() { return voice && info && !info.voices[voice] ? null : voice; }      // a voice the server cannot give
    function state() {
      return decide({ unsupported: unsupported, unavailable: unavailable, started: started, verdict: verdict,
        broken: broken, error: error, recognition: recognition, loaded: loaded, voice: chosen(), files: files,
        seen: !!info && read('dvSeen') === info.tag, hidden: !!document.hidden, inCall: inCall });
    }
    function advance() {
      var next = state();
      if (next !== 'ready' && next !== 'load' && (loaded || loading)) unload();     // its memory is given back
      if (next === 'download' && !downloader) download();
      else if (next === 'load' && !loading) load();
      else if (next === 'ready') useVoice();
      render();
    }
    function render() {
      var now = downloader ? 'download' : state();
      var server = function (why) { return 'Voice: on the server (' + why + ')'; };
      var onDevice = now === 'ready' && !!chosen() && style === voice;
      var text = {
        starting: server('setting up…'), unsupported: server('this browser cannot run it'),
        unavailable: server('this server does not offer it'), failed: server(because(verdict)),
        broken: server(because(broken)), error: server(because(error)),
        waiting: server('waiting until speech recognition is set up'), weak: server('this device is too weak to run it'),
        server_voice: server('the chosen voice is only there'), later: server('loading it on this device…'),
        load: server('loading it on this device…'),
        consent: 'Voice: on the server for now. This device can speak the replies itself after a one-time download.',
        download: server('downloading it once, ' + mb(downloaded) + ' of ' + mb(downloadBytes) + ' MB' +
                         (inCall ? ', slowly during the call' : '') + '; then this device speaks'),
        ready: chosen() === null ? server('the chosen voice is only there')
          : !onDevice ? server(badStyle === voice ? 'the chosen voice did not download' : 'loading the chosen voice…')
            : 'Voice: on this device' + (last ? ' · ' + last : '')
      }[now];
      var button = { consent: 'Continue', failed: 'Try this device again', broken: 'Try this device again',
                     error: 'Try again' }[now];
      el.box.hidden = false;
      el.box.classList.toggle('local', onDevice);
      el.status.textContent = text;
      el.button.hidden = !button;
      el.button.textContent = button || '';
      el.bar.hidden = now !== 'download';
      el.note.hidden = now !== 'consent' && now !== 'download';
      if (info) {
        el.size.textContent = mb(totalBytes());
        el.licence.href = info.base + 'model/LICENSE';
      }
    }

    // ---------------------------------------------------------------- files
    function wanted() {                       // the big files and the style of the chosen voice
      return info.files.concat(voice && info.voices[voice] ? [info.voices[voice]] : []);
    }
    function totalBytes() { return wanted().reduce(function (a, f) { return a + f.size; }, 0); }
    async function cachedBytes(list) {
      if (!await caches.has(cacheName())) return 0;
      var cache = await caches.open(cacheName()), sum = 0;
      for (var i = 0; i < list.length; i++) if (await cache.match(list[i].url)) sum += list[i].size;
      return sum;
    }
    async function cached() {                 // a missing voice style alone is fetched when the model loads
      return await cachedBytes(info.files) === info.files.reduce(function (a, f) { return a + f.size; }, 0);
    }
    function pace() { if (downloader) downloader.post({ type: 'rate', bytesPerSecond: inCall ? CALL_DOWNLOAD_BPS : 0 }); }
    async function download() {
      var list = wanted(), t0 = performance.now();
      downloader = spawn();
      downloadBytes = totalBytes(); downloaded = 0;
      el.bar.max = downloadBytes; el.bar.value = 0;
      try {
        var estimate = navigator.storage && navigator.storage.estimate ? await navigator.storage.estimate() : null;
        if (estimate && estimate.quota - estimate.usage < downloadBytes - await cachedBytes(list)) {
          var full = new Error('not enough storage'); full.code = 'storage'; throw full;
        }
        pace();
        await downloader.ask({ type: 'download', files: list, cacheName: cacheName() }, DOWNLOAD_STALL_MS, function (p) {
          downloaded = p.loaded; el.bar.value = p.loaded; render();
        });
        files = true;
        options.report({ ev: 'download', download_ms: Math.round(performance.now() - t0) });
      } catch (e) {
        error = e.code === 'storage' || e.code === 'signin' ? e.code : 'download';   // tried again on the next visit
        options.report({ ev: 'error', stage: 'download', code: error });
      }
      downloader.stop(); downloader = null;
      advance();
    }

    // ---------------------------------------------------------------- the model
    function unload() {
      session++;
      loaded = loading = false; style = styling = null;
      if (model) { var old = model; model = null; old.stop(); }
      queue = Promise.resolve();
      unmark();
    }
    function fellBack(code, restarting) {
      options.say('The voice on this device stopped (' + because(code) + '). ' +
        (restarting ? 'The server voice speaks while it restarts.' : 'The server voice is used instead.'));
    }
    async function load() {
      loading = true;
      var mine = session, name = voice;
      try {
        mark('load');
        model = spawn();
        var r = await model.ask({ type: 'load', base: info.base, runtime: info.runtime, backend: 'wasm',
          cacheName: cacheName(), threads: threadsFor(navigator.hardwareConcurrency), voice: name,
          styleUrl: info.voices[name].url }, LOAD_TIMEOUT_MS, function () {});
        if (mine !== session) return;
        unmark();
        loading = false; loaded = true; style = name; cold = true; threads = r.threads;
        options.report({ ev: 'load', load_ms: r.load_ms, threads: threads });
      } catch (e) {
        if (mine !== session) return;
        var code = e.code || 'model_load';
        unload();
        options.report({ ev: 'error', stage: 'load', code: code, hidden: document.hidden ? 1 : 0 });
        // not the device's fault (a file, the network, the sign-in), or a hidden page, which says nothing about it
        if (document.hidden || code === 'storage' || code === 'download' || code === 'signin' || code === 'runtime') {
          error = code; errorWhileHidden = !!document.hidden;
          if (code === 'storage' && !await cached()) { files = false; error = null; }     // a file is gone: fetched again
        } else { remember(code); fellBack(code); }
      }
      advance();
    }
    function useVoice() {                     // another Supertonic voice: only its style is loaded
      if (!voice || voice === style || styling === voice || badStyle === voice || !info.voices[voice]) return;
      var mine = session, name = voice;
      styling = name;
      queue = queue.then(async function () {
        if (mine !== session) return;
        try {
          await model.ask({ type: 'style', url: info.voices[name].url, cacheName: cacheName() }, STYLE_TIMEOUT_MS);
          if (mine !== session) return;
          style = name;
        } catch (e) {
          if (mine !== session) return;
          badStyle = name;
          options.report({ ev: 'error', stage: 'download', code: 'download' });
        }
        styling = null;
        advance();
      });
    }
    /* -> {wav: ArrayBuffer, synthMs, audioMs}, or null when `stale()` says the piece is no longer wanted.
     * Rejects when this device cannot (then, or already before): the caller takes the server voice. */
    function synth(text, steps, stale) {
      var mine = session;
      var out = queue.then(async function () {
        if (stale()) return null;
        if (mine !== session || !loaded) throw new Error('not ready');
        try {
          mark('synth');
          var r = await model.ask({ type: 'run', text: text, lang: info.lang, steps: steps, speed: info.speed },
                                  synthTimeoutMs(text));
          unmark();
          failures = 0;
          return { wav: r.wav, synthMs: r.synth_ms, audioMs: Math.round(1000 * r.audio_s) };
        } catch (e) {
          if (mine !== session) throw new Error('the model was dropped');     // on purpose: no failure of its own
          var code = e.code || 'synth';
          options.report({ ev: 'error', stage: 'synth', code: code, hidden: document.hidden ? 1 : 0 });
          unload();
          if (document.hidden) { error = code; errorWhileHidden = true; }    // the server until the page is looked at
          else {
            if (code === 'memory') remember(code);
            else if (++failures >= MAX_FAILURES) broken = code;
            fellBack(code, !verdict && !broken);
          }
          advance();
          throw e;
        }
      });
      queue = out.catch(function () {}).then(function () {});
      return out;
    }

    // ---------------------------------------------------------------- start, retry
    async function init() {
      render();
      unsupported = !(window.Worker && window.WebAssembly && window.caches && window.TransformStream &&
                      window.crossOriginIsolated);                          // without threads it is far too slow
      if (unsupported) return render();
      try {
        var r = await fetch('/api/device-voice', { credentials: 'same-origin' });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        info = await r.json();
      } catch (e) { unavailable = true; return render(); }
      if (!await claim()) error = 'other_tab';
      else {
        var died = read('dvBusy');
        if (died) {
          write('dvBusy', null);
          var crashes = ((get('dvCrashes') || {}).n || 0) + 1;
          put('dvCrashes', { n: crashes });
          options.report({ ev: 'error', stage: died === 'load' ? 'load' : 'synth', code: 'page_died' });
          if (crashes >= MAX_CRASHES) {
            remember('page_died');
            options.say('The page closed again while the voice was running on this device, so the server voice is used.');
          } else options.say('The page closed while the voice was running on this device. Trying it once more.');
        }
      }
      var off = get('dvOff');
      if (off) verdict = off.why;
      files = await cached();
      started = true;
      advance();
    }
    el.button.onclick = async function () {
      if (state() === 'consent') { write('dvSeen', info.tag); return advance(); }
      verdict = broken = error = badStyle = null; failures = 0;
      put('dvOff', null); put('dvCrashes', null); put('dvSlow', null);
      if (!await claim()) error = 'other_tab';
      files = await cached();
      advance();
    };
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) return;
      if (errorWhileHidden) { errorWhileHidden = false; error = null; }
      advance();
    });
    window.addEventListener('pagehide', function () { unmark(); free(); });     // closed normally: not a crash

    var start = init().catch(function (e) { console.warn(e); unavailable = true; render(); });

    return {
      started: start,
      setInCall: function (value) {
        inCall = !!value;
        pace();
        if (!started) return;
        if (!inCall || loaded || loading || downloader) return advance();
        cached().then(function (have) { files = have; advance(); });     // the speed test page can delete them
      },
      setVoice: function (name) { voice = name; badStyle = null; if (started) advance(); },
      setRecognition: function (phase) { recognition = phase; if (started) advance(); },
      // a turn sent now may be answered with text only: this device will speak it
      usable: function () { return loaded && !!voice && style === voice && !styling && state() === 'ready'; },
      why: function () {                      // why the server speaks: a listed code for its log, '' = it does not
        var now = state();
        if (chosen() === null) return 'voice';
        if (downloader) return 'downloading';
        if (now === 'ready') return style === voice && !styling ? '' : badStyle === voice ? 'download' : 'loading';
        return { starting: 'loading', failed: verdict, broken: broken, error: error, server_voice: 'voice',
                 download: 'downloading', load: 'loading', later: 'loading' }[now] || now;
      },
      threads: function () { return threads; },
      synth: synth,
      /* one finished reply: {synthMs, audioMs: one per sentence this device made, hidden}
       * -> true when it was the first after a load, which is slower than the device and does not count */
      judge: function (reply) {
        if (!reply.synthMs.length) return false;
        if (cold) { cold = false; return true; }
        if (reply.hidden) return false;
        var slow = slowStep((get('dvSlow') || {}).n || 0, reply.synthMs, reply.audioMs);
        put('dvSlow', { n: slow });
        if (slow >= SLOW_REPLIES) { remember('slow'); fellBack('slow'); advance(); }
        return false;
      },
      // a call ended normally with this device speaking: an earlier page death was not its fault
      callEnded: function (spoke) { if (spoke && info) put('dvCrashes', null); },
      /* recognition ran out of memory: the voice goes, recognition stays. -> false when no model is held */
      makeRoom: function () {
        if (!loaded && !loading) return false;
        remember('memory'); fellBack('memory'); advance();
        return true;
      },
      note: function (text) { last = text; if (started) render(); }
    };
  }

  return { create: create, decide: decide, recognitionGate: recognitionGate, slowStep: slowStep,
           synthTimeoutMs: synthTimeoutMs, threadsFor: threadsFor, tailSeconds: tailSeconds,
           SLOW_RATIO: SLOW_RATIO, SLOW_REPLIES: SLOW_REPLIES, MAX_CRASHES: MAX_CRASHES };
});
