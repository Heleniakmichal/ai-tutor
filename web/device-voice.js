/* Speech synthesis on this device (docs/adr/0009): Supertonic 3 in the browser speaks the replies. Part of the app, like
 * on-device recognition (stt-client.js): loaded when the server offers it and sets itself up; no call starts before that
 * has ended (gate.js). The server voice speaks only where the device cannot: too weak, out of memory, too slow, no room,
 * or the chosen voice is only on the server. A network failure is an error with a button, not a reason for the server.
 * The files and the worker are those of the speed test (/tts-test), so nothing is downloaded twice.
 * This file owns the files, the model and the verdict about the device; app.js owns the reply and its playback.
 * The pure helpers at the top also load under node (unit tests). */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TutorDeviceVoice = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var LOAD_TIMEOUT_MS = 90000, DOWNLOAD_STALL_MS = 90000, STYLE_TIMEOUT_MS = 30000, INFO_TIMEOUT_MS = 20000;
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
    return phase === 'ready' || phase === 'unsupported' || phase === 'storage' || phase === 'off' ? 'go' : 'wait';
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
    if (!s.files) return !s.seen ? 'consent' : s.inCall ? 'later' : 'download';       // never a download during a call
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
    download: 'the download failed', runtime: 'its program did not load', other_tab: 'the app is open in another tab',
    unreachable: 'the server could not be reached'
  };
  var because = function (code) { return WHY[code] || 'it could not run'; };
  var mb = function (bytes) { return Math.round(bytes / 1e6); };

  /* options: after / cancel (the call's timers), report(fields), say(message in the chat), changed() after every change
   * (see part()), inCall, voice (see decide), recognition (stt-client's phase, or 'off') */
  function create(options) {
    var $ = function (id) { return document.getElementById(id); };
    var el = { box: $('dvBox'), status: $('dvStatus'), button: $('dvButton'), bar: $('dvBar'), note: $('dvNote'),
               licence: $('dvLicence'), size: $('dvSize') };
    var info = null, unsupported = false, unavailable = false, started = false;
    var inCall = !!options.inCall, voice = options.voice, recognition = options.recognition;
    var files = false, verdict = null, broken = null, error = null, errorWhileHidden = false, failures = 0;
    var model = null, loaded = false, loading = false, style = null, styling = null, badStyle = null, cold = true;
    var session = 0, queue = Promise.resolve(), threads = 0, last = '';       // session: bumps when the model is dropped
    var downloader = null, downloaded = 0, downloadBytes = 0, release = null, marked = false, refetched = false;
    var changed = function () { if (options.changed) options.changed(); };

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
      var setup = function (what) { return 'Voice: setting up (' + what + ')'; };
      var text = {
        starting: setup('starting…'), unsupported: server('this browser cannot run it'),
        unavailable: server('this server does not offer it'), failed: server(because(verdict)),
        broken: server(because(broken)),
        error: error === 'storage' ? server(because(error)) : 'Voice: not ready (' + because(error) + ')',
        waiting: setup('after speech recognition'), weak: server('this device is too weak to run it'),
        server_voice: server('the chosen voice is only there'), later: setup('when this page is in front'),
        load: setup('loading it on this device…'),
        consent: 'Voice: one download is needed before this device can speak.',
        download: setup('downloading it once, ' + mb(downloaded) + ' of ' + mb(downloadBytes) + ' MB'),
        ready: chosen() === null ? server('the chosen voice is only there')
          : onDevice ? 'Voice: on this device' + (last ? ' · ' + last : '')
            : badStyle === voice ? 'Voice: not ready (the chosen voice did not download)' : setup('loading the chosen voice…')
      }[now];
      var button = { consent: 'Continue', failed: 'Try this device again', broken: 'Try this device again',
                     error: 'Try again', ready: chosen() && badStyle === voice ? 'Try again' : '' }[now];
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
      changed();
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
    async function download() {
      var list = wanted(), t0 = performance.now(), mine = spawn();
      downloader = mine;
      downloadBytes = totalBytes();
      el.bar.max = downloadBytes; el.bar.value = downloaded;
      try {
        var estimate = navigator.storage && navigator.storage.estimate ? await navigator.storage.estimate() : null;
        downloaded = await cachedBytes(list);
        if (estimate && estimate.quota - estimate.usage < downloadBytes - downloaded) {
          var full = new Error('not enough storage'); full.code = 'storage'; throw full;
        }
        if (downloader !== mine) return;
        await mine.ask({ type: 'download', files: list, cacheName: cacheName() }, DOWNLOAD_STALL_MS, function (p) {
          downloaded = p.loaded; el.bar.value = p.loaded; render();
        });
        files = true; downloaded = downloadBytes;
        options.report({ ev: 'download', download_ms: Math.round(performance.now() - t0) });
      } catch (e) {
        if (downloader !== mine) return;                        // stopped for a call: continued after it
        error = e.code === 'storage' || e.code === 'signin' ? e.code : 'download';
        errorWhileHidden = error === 'download' && !!document.hidden;   // the phone was put away: again when looked at
        options.report({ ev: 'error', stage: 'download', code: error });
      }
      if (downloader !== mine) return;
      mine.stop(); downloader = null;
      advance();
    }
    function stopDownload() {
      if (!downloader) return;
      var old = downloader;
      downloader = null;
      old.stop();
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
          if (code === 'storage' && !refetched && !await cached()) {       // a file is gone: fetched again, once
            refetched = true; files = false; error = null;
          }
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
      var ctl = new AbortController(), timer = setTimeout(function () { ctl.abort(); }, INFO_TIMEOUT_MS), status = 0;
      try {
        var r = await fetch('/api/device-voice', { credentials: 'same-origin', signal: ctl.signal });
        status = r.status;
        if (status === 404) { unavailable = true; return render(); }        // switched off on the server
        if (!r.ok) throw new Error('HTTP ' + status);
        info = await r.json();
      } catch (e) {                            // the network, not the device: never a quiet switch to the server
        error = status === 401 || status === 403 ? 'signin' : 'unreachable';
        started = true;
        return render();
      } finally { clearTimeout(timer); }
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
      downloaded = await cachedBytes(wanted());
      started = true;
      advance();
    }
    function cannot(e) {                       // anything unforeseen in the browser: this device cannot
      console.warn(e); unavailable = true; render();
    }
    async function retry() {
      var now = state();
      if (now === 'consent') { write('dvSeen', info.tag); return advance(); }
      if (error === 'signin') return location.reload();                     // -> the sign-in page
      if (!info) { error = null; started = false; return init().catch(cannot); }
      if (now === 'failed' || now === 'broken') {
        verdict = broken = null;
        put('dvOff', null); put('dvCrashes', null); put('dvSlow', null);
      }
      error = badStyle = null; failures = 0;
      if (!await claim()) error = 'other_tab';
      files = await cached();
      advance();
    }
    el.button.onclick = retry;
    /* for the gate: what this device is doing about synthesis (gate.SYNTHESIS lists the states) */
    function part() {
      var now = state(), s = now, why = '';
      if (now === 'error') {
        why = because(error);
        s = error === 'storage' ? 'storage' : errorWhileHidden ? 'later' : 'error';
      } else if (now === 'ready') {
        if (chosen() === null) s = 'server_voice';
        else if (style !== voice || styling) {
          s = badStyle === voice ? 'error' : 'voice';
          why = badStyle === voice ? 'the chosen voice did not download' : '';
        }
      }
      return { state: s, why: why, loaded: downloaded, total: info && chosen() !== null ? totalBytes() : 0,
               button: error === 'signin' ? 'Sign in again' : 'Try again', act: retry };
    }
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) return;
      if (errorWhileHidden) { errorWhileHidden = false; error = null; }
      advance();
    });
    window.addEventListener('pagehide', function () { unmark(); free(); });     // closed normally: not a crash

    var start = init().catch(cannot);

    return {
      started: start,
      part: part,
      setInCall: function (value) {
        inCall = !!value;
        if (inCall) stopDownload();
        if (!started || !info) return;
        if (!inCall || loaded || loading) return advance();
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
