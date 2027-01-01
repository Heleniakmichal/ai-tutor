/* The speed test page (/tts-test): can this device synthesise Supertonic 3 fast enough? Not part of the call.
 * Each measurement is shown here and sent to the server log (numbers and short codes only). */
(function () {
  'use strict';

  var LOAD_TIMEOUT_MS = 600000, RUN_TIMEOUT_MS = 300000, DOWNLOAD_STALL_MS = 60000;
  var MEMORY_TIMEOUT_MS = 90000;        // Chromium answers at a garbage collection of its own choosing
  var $ = function (id) { return document.getElementById(id); };
  var info = null, worker = null, waiting = null, busy = false, stopped = false;

  var cacheName = function () { return 'ai-tutor-ttstest-' + info.tag; };
  var mb = function (bytes) { return Math.round(bytes / 1e6); };
  var say = function (text) { $('status').textContent = text; };

  function device() {
    var ua = navigator.userAgent, brands = (navigator.userAgentData && navigator.userAgentData.brands) || [];
    var os = /Android/.test(ua) ? 'android' : /iPhone|iPad|iPod/.test(ua) ? 'ios' : /Windows/.test(ua) ? 'windows'
      : /Mac OS/.test(ua) ? 'mac' : /Linux/.test(ua) ? 'linux' : 'other';
    var match = /Edg\/(\d+)/.exec(ua), browser = 'edge';
    if (!match) { match = /Firefox\/(\d+)/.exec(ua); browser = 'firefox'; }
    if (!match) { match = /Chrome\/(\d+)/.exec(ua); browser = navigator.brave ? 'brave' : 'chrome'; }
    if (!match) { match = /Version\/(\d+).*Safari/.exec(ua); browser = 'safari'; }
    var out = { os: os, browser: match ? browser : 'other', cores: navigator.hardwareConcurrency };
    if (match) out.major = +match[1];
    else if (brands.length) out.major = +brands[0].version;
    if (navigator.deviceMemory) out.mem_gb = Math.round(navigator.deviceMemory);
    return out;
  }

  function report(fields) {
    return fetch('/api/tts-test-result', {
      method: 'POST', credentials: 'same-origin', keepalive: true, headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(Object.assign(device(), fields))
    }).catch(function () { /* the numbers are on the page too */ });
  }

  // a marker that survives a tab the system closes (out of memory): reported on the next visit
  function mark(value) {
    try {
      if (value) localStorage.setItem('ttstest.busy', JSON.stringify(value)); else localStorage.removeItem('ttstest.busy');
    } catch (e) { /* private mode */ }
  }

  function dropWorker(code) {
    if (worker) { worker.terminate(); worker = null; }
    if (waiting) waiting.fail(code || 'stopped', code || 'stopped');
  }
  function spawn() {
    dropWorker();
    worker = new Worker('/tts-test-worker.js', { type: 'module' });
    worker.onmessage = function (e) {
      var d = e.data;
      if (!waiting || d.id !== waiting.id) return;
      if (d.type === 'progress') waiting.progress(d);
      else if (d.type === 'error') waiting.fail(d.code, d.message);
      else waiting.done(d);
    };
    worker.onerror = function (e) { if (waiting) waiting.fail('worker_crash', e.message || 'the worker crashed'); };
  }
  var nextId = 1;
  function ask(msg, timeoutMs, onProgress) {
    return new Promise(function (res, rej) {
      var timer = 0;
      var arm = function () {
        clearTimeout(timer);
        timer = setTimeout(function () { waiting.fail('timeout', 'took too long'); }, timeoutMs);
      };
      var end = function (fn, v) { clearTimeout(timer); waiting = null; fn(v); };
      msg.id = nextId++;
      waiting = {
        id: msg.id,
        done: function (v) { end(res, v); },
        fail: function (code, message) { var e = new Error(message); e.code = code; end(rej, e); },
        progress: function (p) { arm(); if (onProgress) onProgress(p); }
      };
      arm();
      worker.postMessage(msg);
    });
  }

  async function downloaded() {
    if (!await caches.has(cacheName())) return false;        // open() would create it again after "Delete"
    var cache = await caches.open(cacheName());
    for (var i = 0; i < info.files.length; i++) if (!await cache.match(info.files[i].url)) return false;
    return true;
  }
  async function refresh() {
    var have = info && await downloaded();
    $('download').disabled = busy || have;
    $('download').textContent = have ? 'Downloaded' : 'Download about ' + mb(info.total_bytes) + ' MB';
    $('delete').disabled = busy;
    $('stop').disabled = !busy;
    ['runBoth', 'runWasm', 'runGpu'].forEach(function (id) { $(id).disabled = busy || !have; });
  }
  async function exclusive(work) {
    if (busy) return;
    busy = true; stopped = false;
    var lock = null;
    await refresh();
    try { lock = navigator.wakeLock && await navigator.wakeLock.request('screen'); } catch (e) { /* optional */ }
    try { await work(); }
    finally {
      busy = false;
      dropWorker(); mark(null);
      if (lock) lock.release().catch(function () {});
      await refresh();
    }
  }

  async function download() {
    var estimate = navigator.storage && navigator.storage.estimate ? await navigator.storage.estimate() : null;
    if (estimate && estimate.quota - estimate.usage < info.total_bytes) {
      report({ ev: 'error', stage: 'download', code: 'storage' });
      return say('Not enough storage for this browser: ' + mb(estimate.quota - estimate.usage) + ' MB free.');
    }
    var t0 = performance.now();
    spawn();
    $('bar').max = info.total_bytes; $('bar').value = 0; $('bar').hidden = false;
    try {
      await ask({ type: 'download', files: info.files, cacheName: cacheName() }, DOWNLOAD_STALL_MS, function (p) {
        $('bar').value = p.loaded;
        say('Downloading: ' + mb(p.loaded) + ' of ' + mb(info.total_bytes) + ' MB. Keep this page open.');
      });
      var ms = Math.round(performance.now() - t0);
      report({ ev: 'download', download_ms: ms });
      say('Downloaded in ' + Math.round(ms / 1000) + ' s. Now run the test.');
    } catch (e) {
      report({ ev: 'error', stage: 'download', code: e.code || 'download' });
      say('The download stopped (' + (e.code || 'download') + '): ' + e.message + '. Files already complete are kept.');
    }
    $('bar').hidden = true;
  }

  function row(cells) {
    var tr = document.createElement('tr');
    cells.forEach(function (c) { var td = document.createElement('td'); td.textContent = c; tr.appendChild(td); });
    $('rows').appendChild(tr);
  }
  function player(backend, sentence, wav, seconds) {
    var box = document.createElement('div'), label = document.createElement('p'), audio = document.createElement('audio');
    label.textContent = backend + ', ' + sentence.chars + ' characters, ' + seconds.toFixed(2) + ' s: ' + sentence.text;
    audio.controls = true;
    audio.src = URL.createObjectURL(new Blob([wav], { type: 'audio/wav' }));
    box.append(label, audio);
    $('audio').appendChild(box);
  }
  async function memoryMb() {                         // Chromium only, may take a while; null = not readable
    if (!performance.measureUserAgentSpecificMemory) return null;
    try {
      var result = await Promise.race([performance.measureUserAgentSpecificMemory(),
                                       new Promise(function (res) { setTimeout(res, MEMORY_TIMEOUT_MS, null); })]);
      return result ? mb(result.bytes) : null;
    } catch (e) { return null; }
  }

  async function test(backend) {
    var stage = 'load', chars, threads = +$('threads').value || Math.min(4, Math.ceil((navigator.hardwareConcurrency || 2) / 2));
    try {
      spawn();
      mark({ backend: backend, stage: stage });
      report({ ev: 'start', backend: backend });
      say(backend + ': loading the model…');
      var loaded = await ask({ type: 'load', base: info.base, runtime: info.runtime[backend], backend: backend,
                               cacheName: cacheName(), threads: threads, voice: info.voice },
                             LOAD_TIMEOUT_MS, function (p) { say(backend + ': loading ' + p.what + '…'); });
      report({ ev: 'load', backend: backend, load_ms: loaded.load_ms, threads: loaded.threads });
      row([backend, 'load', '', (loaded.load_ms / 1000).toFixed(1) + ' s', loaded.threads + ' threads']);
      stage = 'synth';
      mark({ backend: backend, stage: stage });
      for (var i = 0; i < info.sentences.length; i++) {
        var sentence = info.sentences[i];
        chars = sentence.chars;
        for (var run = 1; run <= info.runs; run++) {
          say(backend + ': ' + chars + ' characters, run ' + run + ' of ' + info.runs + '…');
          var hidden = document.hidden;
          var r = await ask({ type: 'run', text: sentence.text, lang: info.lang, steps: info.steps, speed: info.speed },
                            RUN_TIMEOUT_MS);
          report({ ev: 'run', backend: backend, chars: chars, run: run, synth_ms: r.synth_ms, audio_s: r.audio_s,
                   threads: loaded.threads, hidden: hidden || document.hidden ? 1 : 0 });
          row([backend, chars + ' chars, run ' + run, r.audio_s.toFixed(2) + ' s audio', (r.synth_ms / 1000).toFixed(2) + ' s',
               (r.synth_ms / 1000 / r.audio_s).toFixed(2) + ' × audio']);
          if (run === info.runs) player(backend, sentence, r.wav, r.audio_s);
        }
      }
      say(backend + ': reading memory…');
      var used = await memoryMb();
      if (used !== null) report({ ev: 'memory', backend: backend, used_mb: used });
      row([backend, 'memory', '', used === null ? 'not readable' : used + ' MB', '']);
      report({ ev: 'done', backend: backend });
    } catch (e) {
      // a failing backend is a result
      var code = e.code || (stage === 'load' ? 'model_load' : 'synth');
      report({ ev: 'error', backend: backend, stage: stage, code: code, chars: chars });
      row([backend, stage + (chars ? ', ' + chars + ' chars' : ''), 'failed', code, e.message]);
    }
    dropWorker(); mark(null);
  }

  function run(backends) {
    return exclusive(async function () {
      $('audio').textContent = '';
      for (var i = 0; i < backends.length && !stopped; i++) await test(backends[i]);
      say(stopped ? 'Stopped.' : 'Finished. The numbers are in the server log. Listen to the audio below.');
    });
  }

  async function remove() {
    var names = await caches.keys();
    await Promise.all(names.filter(function (n) { return n.startsWith('ai-tutor-ttstest-'); })
      .map(function (n) { return caches.delete(n); }));
    // the call page uses these files too: it asks again before it downloads them, instead of fetching them unasked
    try { localStorage.removeItem('alcall.dvSeen'); } catch (e) { /* private mode */ }
    report({ ev: 'deleted' });
    say('The downloaded files are deleted from this device.');
    await refresh();
  }

  async function init() {
    if (!(window.Worker && window.WebAssembly && window.caches && window.TransformStream)) {
      return say('This browser cannot run the test.');
    }
    var r = await fetch('/api/tts-test', { credentials: 'same-origin' });
    var body = await r.json();
    if (!r.ok) return say('The test is not available: ' + (body.error || r.status));
    info = body;
    $('size').textContent = mb(info.total_bytes);
    $('licence').href = info.base + 'model/LICENSE';
    $('download').onclick = function () { exclusive(download); };
    $('runBoth').onclick = function () { run(['wasm', 'webgpu']); };
    $('runWasm').onclick = function () { run(['wasm']); };
    $('runGpu').onclick = function () { run(['webgpu']); };
    $('stop').onclick = function () { stopped = true; dropWorker('stopped'); };
    $('delete').onclick = remove;
    var left = null;
    try { left = JSON.parse(localStorage.getItem('ttstest.busy')); } catch (e) { /* nothing */ }
    mark(null);
    if (left) report({ ev: 'error', backend: left.backend, stage: left.stage, code: 'page_died' });
    await refresh();
    say(left ? 'Last time the page closed while ' + left.backend + ' was at "' + left.stage + '" (reported).' : 'Ready.');
  }

  window.addEventListener('pagehide', function () { mark(null); });   // closed normally: not a crash
  init().catch(function (e) { say('The test could not start: ' + e.message); });
})();
