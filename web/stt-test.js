/* The recognition comparison page (/stt-test): the owner reads fixed sentences, and the same recordings go through the
 * call's recognition (stt-worker.js, cut and trimmed as in a call) and the Moonshine Voice streaming models
 * (stt-test-worker.js). One model at a time. Recordings stay on this device (IndexedDB); the server log gets numbers and,
 * for the owner, the text recognised in these sentences. Recordings and results belong to the account that made them: when
 * another one is signed in on this browser they are removed, as the call page does with its transcript. Not part of the
 * call. */
(function () {
  'use strict';

  var LOAD_TIMEOUT_MS = 300000, RUN_TIMEOUT_MS = 180000, DOWNLOAD_STALL_MS = 60000;
  var MAX_TAKE_MS = 60000;
  var MODELS = ['base', 'tiny', 'small', 'medium'];
  var NAMES = { base: 'Moonshine base (now)', tiny: 'Tiny Streaming', small: 'Small Streaming', medium: 'Medium Streaming' };
  var VOICE_LINE = 'That sounds good. Tell me more about it.';
  var $ = function (id) { return document.getElementById(id); };
  var Score = window.TutorSttScore, Stt = window.TutorStt, Vad = window.TutorVad;

  var info = null, sttInfo = null, voiceInfo = null;
  var account = '';                  // whose sign-in this page was opened with
  var takes = {};                    // sentence number -> {n, text, blob}
  var results = {};                  // run key -> {model, voice, rows: {n: ...}, load_ms, heap_mb, voice_heap_mb, failed}
  var current = 0, busy = false, stopped = false, workers = [], player = null;
  var stream = null, recorder = null, chunks = [], takeTimer = 0;

  var mb = function (bytes) { return Math.round(bytes / 1e6); };
  var say = function (text) { $('status').textContent = text; };
  var sec = function (ms) { return ms === null || ms === undefined ? '' : (ms / 1000).toFixed(1) + ' s'; };
  var myCache = function () { return 'ai-tutor-stttest-' + info.tag; };
  var sttCache = function () { return 'ai-tutor-stt-' + sttInfo.tag; };            // the call's
  var voiceCache = function () { return 'ai-tutor-ttstest-' + voiceInfo.tag; };    // the call's
  var coarse = function () { return !!window.matchMedia && window.matchMedia('(pointer: coarse)').matches; };

  // ---------------------------------------------------------------- the log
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
  var sent = Promise.resolve();                    // one after the other, so that the log keeps their order
  function report(fields) {
    var body = JSON.stringify(Object.assign(device(), fields, { account: account }));
    sent = sent.then(function () {
      return fetch('/api/stt-test-result', {
        method: 'POST', credentials: 'same-origin', keepalive: true, headers: { 'Content-Type': 'application/json' },
        body: body
      }).then(function (r) { if (r.status === 409) location.reload(); });    // somebody else has signed in
    }).catch(function () { /* the numbers are on the page too */ });
  }

  // ---------------------------------------------------------------- kept on this device
  function read(key) { try { return JSON.parse(localStorage.getItem('stttest.' + key)); } catch (e) { return null; } }
  function write(key, value) {
    try {
      if (value) localStorage.setItem('stttest.' + key, JSON.stringify(value)); else localStorage.removeItem('stttest.' + key);
    } catch (e) { /* private mode */ }
  }
  function database(mode, work) {             // one transaction on the store of the recordings
    return new Promise(function (res, rej) {
      var open = indexedDB.open('ai-tutor-stttest', 1);
      open.onupgradeneeded = function () { open.result.createObjectStore('takes', { keyPath: 'n' }); };
      open.onerror = function () { rej(open.error); };
      open.onsuccess = function () {
        var db = open.result, tx = db.transaction('takes', mode), req = work(tx.objectStore('takes'));
        tx.oncomplete = function () { db.close(); res(req && req.result); };
        tx.onabort = tx.onerror = function () { db.close(); rej(tx.error || new Error('storage failed')); };
      };
    });
  }
  async function loadTakes() {
    var all = await database('readonly', function (store) { return store.getAll(); });
    takes = {};
    (all || []).forEach(function (t) { if (info.sentences[t.n - 1] === t.text) takes[t.n] = t; });
  }
  var count = function () { return Object.keys(takes).length; };

  // ---------------------------------------------------------------- whose data
  // Somebody else signed in (another tab, or while this page was away): -> false, and the page starts again, which
  // removes what is not theirs. A server that cannot be asked changes nothing.
  async function samePerson() {
    var now = await getJson('/api/stt-test');
    if (!now || now.account === account) return true;
    dropWorkers(); releaseMic(); location.reload();
    return false;
  }
  // before anything stored is read or shown: what another account left here goes (without a name it is the owner's)
  async function claimStorage() {
    if ((read('account') || 'owner') !== account) {
      await database('readwrite', function (store) { return store.clear(); });
      write('results', null); write('busy', null);
    }
    write('account', account);
  }

  // ---------------------------------------------------------------- recording (the call's microphone settings)
  function releaseMic() {
    if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
    stream = null;
  }
  function showSentence() {
    var n = current + 1, take = takes[n];
    $('counter').textContent = 'Sentence ' + n + ' of ' + info.sentences.length + ' (' + count() + ' recorded)';
    $('sentence').textContent = info.sentences[current];
    if (player) { URL.revokeObjectURL(player); player = null; }
    $('take').hidden = !take;
    if (take) { player = URL.createObjectURL(take.blob); $('take').src = player; }
    else $('take').removeAttribute('src');
    $('record').textContent = recorder ? 'Stop' : take ? 'Record again' : 'Record';
    $('record').classList.toggle('recording', !!recorder);
    $('record').disabled = busy;
    $('prev').disabled = busy || !!recorder || current === 0;
    $('next').disabled = busy || !!recorder || current === info.sentences.length - 1;
  }
  async function toggleRecord() {
    if (recorder) return stopRecording();
    $('record').disabled = true;
    $('recStatus').textContent = 'Opening the microphone…';
    try {
      if (!stream) {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }
        });
      }
      var mime = Vad.pickRecorderMime(window.MediaRecorder);
      recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    } catch (e) {
      releaseMic(); $('record').disabled = false;
      $('recStatus').textContent = 'Microphone not available: ' + (e.name === 'NotAllowedError' ? 'permission denied' : e.message);
      return;
    }
    chunks = [];
    recorder.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
    recorder.start(250);
    takeTimer = setTimeout(stopRecording, MAX_TAKE_MS);
    $('recStatus').textContent = 'Recording: wait a moment, read the sentence, then press Stop.';
    showSentence();
  }
  function stopRecording() {
    var r = recorder, n = current + 1;
    if (!r) return;
    clearTimeout(takeTimer);
    r.onstop = async function () {
      recorder = null;
      var blob = new Blob(chunks, { type: r.mimeType || 'audio/webm' });
      try {
        var pcm = await Stt.decodeRecording(blob);
        if (!await samePerson()) return;
        if (!Stt.trimLeadingSilence(pcm)) {
          $('recStatus').textContent = 'There is no sound in that recording. Please record it again.';
        } else {
          var take = { n: n, text: info.sentences[n - 1], blob: blob };
          await database('readwrite', function (store) { return store.put(take); });
          var cleared = Object.keys(results).length > 0;
          takes[n] = take; results = {}; write('results', null); renderResults();
          $('recStatus').textContent = 'Saved. Listen, record again, or go to the next one.' +
            (cleared ? ' Earlier results were cleared: a recording changed.' : '');
        }
      } catch (e) {
        $('recStatus').textContent = 'The recording could not be saved: ' + e.message;
      }
      showSentence(); await refresh();
    };
    r.stop();
  }
  function move(step) {
    current = Math.max(0, Math.min(info.sentences.length - 1, current + step));
    $('recStatus').textContent = '';
    showSentence();
  }

  // ---------------------------------------------------------------- workers: one request at a time each
  function spawn(url) {
    var worker = new Worker(url, { type: 'module' }), waiting = null, nextId = 1;
    var handle = {
      ask: function (msg, timeoutMs, onProgress, transfer) {
        return new Promise(function (res, rej) {
          var timer = 0;
          var arm = function () { clearTimeout(timer); timer = setTimeout(function () { handle.fail('timeout', 'took too long'); }, timeoutMs); };
          var end = function (fn, v) { clearTimeout(timer); waiting = null; fn(v); };
          msg.id = nextId++;
          waiting = {
            id: msg.id,
            done: function (v) { end(res, v); },
            fail: function (code, message) { var e = new Error(message || code); e.code = code; end(rej, e); },
            progress: function (p) { arm(); if (onProgress) onProgress(p); }
          };
          arm();
          worker.postMessage(msg, transfer || []);
        });
      },
      fail: function (code, message) { if (waiting) waiting.fail(code, message); },
      stop: function () { worker.terminate(); handle.fail('stopped'); }
    };
    worker.onmessage = function (e) {
      var d = e.data;
      if (!waiting || d.id !== waiting.id) return;
      if (d.type === 'progress') waiting.progress(d);
      else if (d.type === 'error') waiting.fail(d.code, d.message);
      else waiting.done(d);
    };
    worker.onerror = function (e) { handle.fail('worker_crash', e.message || 'the worker crashed'); };
    workers.push(handle);
    return handle;
  }
  function dropWorkers() { workers.splice(0).forEach(function (w) { w.stop(); }); }
  function codeOf(e, fallback) {             // the call's worker (stt-worker.js) reports a message only
    var text = String(e && e.message);
    if (e && e.code) return e.code;
    if (/quota/i.test(text)) return 'storage';
    if (/memory|alloc|OOM/i.test(text)) return 'memory';
    return /HTTP 40[13]/.test(text) ? 'signin' : fallback;
  }

  // ---------------------------------------------------------------- downloads
  async function cached(cacheName, files) {
    if (!await caches.has(cacheName)) return files.slice();             // -> what is missing
    var cache = await caches.open(cacheName), missing = [];
    for (var i = 0; i < files.length; i++) if (!await cache.match(files[i].url)) missing.push(files[i]);
    return missing;
  }
  function voiceFiles() {
    return voiceInfo ? voiceInfo.files.concat([voiceInfo.voices.F1]) : [];
  }
  function groups() {                  // what has to be on the device, and who downloads it
    var list = [{ worker: '/stt-test-worker.js', cache: myCache(), files: info.files }];
    if (sttInfo) list.push({ worker: '/stt-worker.js', cache: sttCache(), files: sttInfo.files });
    if (voiceInfo) list.push({ worker: '/tts-test-worker.js', cache: voiceCache(), files: voiceFiles() });
    return list;
  }
  var total = function (files) { return files.reduce(function (a, f) { return a + f.size; }, 0); };
  async function missingBytes() {
    var list = groups(), bytes = 0;
    for (var i = 0; i < list.length; i++) bytes += total(await cached(list[i].cache, list[i].files));
    return bytes;
  }
  async function fetchGroup(group, done, all) {
    var missing = await cached(group.cache, group.files);
    if (!missing.length) return 0;
    var w = spawn(group.worker), have = total(group.files) - total(missing);
    await w.ask({ type: 'download', files: group.files, cacheName: group.cache }, DOWNLOAD_STALL_MS, function (p) {
      var now = done + Math.max(0, p.loaded - have);
      $('bar').value = now;
      say('Downloading: ' + mb(now) + ' of ' + mb(all) + ' MB. Keep this page open.');
    });
    w.stop();
    return total(missing);
  }
  async function download() {
    var all = await missingBytes(), done = 0, t0 = performance.now(), list = groups();
    var estimate = navigator.storage && navigator.storage.estimate ? await navigator.storage.estimate() : null;
    if (estimate && estimate.quota - estimate.usage < all) {
      report({ ev: 'error', stage: 'download', code: 'storage' });
      return say('Not enough storage for this browser: ' + mb(estimate.quota - estimate.usage) + ' MB free.');
    }
    $('bar').max = all; $('bar').value = 0; $('bar').hidden = false;
    try {
      for (var i = 0; i < list.length && !stopped; i++) done += await fetchGroup(list[i], done, all);
      var ms = Math.round(performance.now() - t0);
      report({ ev: 'download', download_ms: ms });
      say('Downloaded in ' + Math.round(ms / 1000) + ' s. Now run a model.');
    } catch (e) {
      var code = codeOf(e, 'download');
      report({ ev: 'error', stage: 'download', code: code });
      say('The download stopped (' + code + '): ' + e.message + '. Files already complete are kept.');
    }
    $('bar').hidden = true;
  }

  // ---------------------------------------------------------------- one run
  async function heapOf(w) {                          // the worker's WebAssembly memory (stt-test-heap.js)
    return (await w.ask({ type: 'heap' }, RUN_TIMEOUT_MS)).heap_mb;
  }
  async function startVoice() {                       // as the call loads it (device-voice.js), and one sentence spoken
    var w = spawn('/stt-test-voice-worker.js');
    await w.ask({ type: 'download', files: voiceFiles(), cacheName: voiceCache() }, DOWNLOAD_STALL_MS);
    await w.ask({ type: 'load', base: voiceInfo.base, runtime: voiceInfo.runtime, backend: 'wasm', cacheName: voiceCache(),
                  threads: Math.min(4, Math.ceil((navigator.hardwareConcurrency || 2) / 2)), voice: 'F1',
                  styleUrl: voiceInfo.voices.F1.url }, LOAD_TIMEOUT_MS);
    await speak(w);
    return w;
  }
  function speak(w) {
    return w.ask({ type: 'run', text: VOICE_LINE, lang: voiceInfo.lang, steps: 5, speed: voiceInfo.speed }, RUN_TIMEOUT_MS);
  }

  async function startModel(model) {
    var t0 = performance.now(), w;
    if (model === 'base') {
      w = spawn('/stt-test-base-worker.js');
      await w.ask({ type: 'download', files: sttInfo.files, cacheName: sttCache() }, DOWNLOAD_STALL_MS);
      t0 = performance.now();
      await w.ask({ type: 'load', base: sttInfo.base, model: sttInfo.model, cacheName: sttCache(),
                    threads: Stt.threadsFor(navigator.userAgent, coarse()) }, LOAD_TIMEOUT_MS);
      return { worker: w, load_ms: Math.round(performance.now() - t0) };
    }
    w = spawn('/stt-test-worker.js');
    await w.ask({ type: 'download', files: info.files, cacheName: myCache() }, DOWNLOAD_STALL_MS);
    var m = info.models.filter(function (x) { return x.id === model; })[0];
    var loaded = await w.ask({ type: 'load', base: info.base, model: model, arch: m.arch, files: info.model_files,
                               cacheName: myCache() }, LOAD_TIMEOUT_MS);
    var first = await Stt.decodeRecording(takes[Object.keys(takes)[0]].blob);
    await w.ask({ type: 'warm', audio: first.slice(0, 3 * Score.RATE) }, RUN_TIMEOUT_MS);
    return { worker: w, load_ms: loaded.load_ms };
  }

  // the call's path: every segment trimmed and decoded on its own (stt-client.js), while the next one is being spoken
  async function runBase(w, cut) {
    var texts = [], times = [], cuts = [];
    for (var i = 0; i < cut.segments.length; i++) {
      var s = cut.segments[i], pcm = cut.audio.subarray(s.from, s.to), t0 = performance.now();
      var speech = Stt.trimLeadingSilence(pcm);
      if (speech) {
        var copy = speech.slice();
        var r = await w.ask({ type: 'run', audio: copy, maxTokens: Stt.maxTokens(copy.length / Score.RATE) },
                            RUN_TIMEOUT_MS, null, [copy.buffer]);
        if (Stt.usableText(r.text)) texts.push(r.text);
      }
      times.push(performance.now() - t0);
      cuts.push(s.to / Score.RATE);
    }
    var wait = Score.queuedWaitMs(cuts, times, cut.speechEnd / Score.RATE);
    return { text: texts.join(' '), wait_ms: wait, settled_ms: wait, behind_ms: 0,
             proc_ms: Math.round(times.reduce(function (a, b) { return a + b; }, 0)) };
  }

  async function runTake(model, w, take) {
    var t0 = performance.now();
    var pcm = await Stt.decodeRecording(take.blob), decodeMs = performance.now() - t0;
    var cut = Score.cutLikeTheCall(pcm, Vad.createVad);
    var audioS = cut.audio.length / Score.RATE, segments = cut.segments.length;
    var r = model === 'base' ? await runBase(w, cut)
      : await w.ask({ type: 'run', audio: cut.audio, speechEnd: cut.speechEnd }, RUN_TIMEOUT_MS + audioS * 1000);
    var s = Score.score(take.text, r.text);
    return { n: take.n, text: r.text, errors: s.errors, words: s.words, wait_ms: Math.round(r.wait_ms + decodeMs),
             settled_ms: Math.round(r.settled_ms + decodeMs), proc_ms: r.proc_ms, behind_ms: r.behind_ms,
             audio_s: +audioS.toFixed(2), segments: segments, heap_mb: r.heap_mb };
  }

  async function runModel(model, withVoice) {
    var key = model + (withVoice ? '+voice' : ''), voice = withVoice ? 1 : 0, stage = withVoice ? 'voice' : 'load';
    var result = results[key] = { model: model, voice: voice, rows: {} };
    var label = NAMES[model] + (withVoice ? ' + voice' : ''), n = null, voiceWorker = null;
    var keep = function () { write('results', results); renderResults(); };
    var mark = function () { write('busy', { model: model, voice: voice, stage: stage, n: n }); };
    keep();
    try {
      mark();
      report({ ev: 'start', model: model, voice: voice });
      if (withVoice) {
        say(label + ': loading the voice model…');
        voiceWorker = await startVoice();
        stage = 'load'; mark();
      }
      say(label + ': loading…');
      var started = await startModel(model);
      result.load_ms = started.load_ms;
      report({ ev: 'load', model: model, voice: voice, load_ms: started.load_ms });
      keep();
      stage = 'run';
      var numbers = Object.keys(takes).map(Number).sort(function (a, b) { return a - b; });
      for (var i = 0; i < numbers.length && !stopped; i++) {
        n = numbers[i]; mark();
        say(label + ': recording ' + (i + 1) + ' of ' + numbers.length + '…');
        var hidden = document.hidden;
        var row = await runTake(model, started.worker, takes[n]);
        row.hidden = hidden || document.hidden ? 1 : 0;
        result.rows[n] = row;
        if (row.heap_mb) result.heap_mb = Math.max(result.heap_mb || 0, row.heap_mb);
        report({ ev: 'take', model: model, voice: voice, n: n, errors: row.errors, words: row.words, wait_ms: row.wait_ms,
                 settled_ms: row.settled_ms, proc_ms: row.proc_ms, behind_ms: row.behind_ms, audio_s: row.audio_s,
                 segments: row.segments, hidden: row.hidden, text: row.text });
        keep();
      }
      if (stopped) throw Object.assign(new Error('stopped'), { code: 'stopped' });
      n = null;
      if (voiceWorker) {                                   // still there beside the recognition model?
        stage = 'voice'; mark();
        await speak(voiceWorker);
        result.voice_heap_mb = await heapOf(voiceWorker);
      }
      if (model === 'base') result.heap_mb = await heapOf(started.worker);
      report({ ev: 'memory', model: model, voice: voice, heap_mb: result.heap_mb, voice_heap_mb: result.voice_heap_mb });
      report({ ev: 'done', model: model, voice: voice });
    } catch (e) {
      // a model that does not fit or fails is a result; the next one still runs
      var code = stopped ? 'stopped' : codeOf(e, { voice: 'synth', load: 'model_load', run: 'recognise' }[stage]);
      result.failed = { stage: stage, code: code };
      report({ ev: 'error', model: model, voice: voice, stage: stage, code: code,
               n: n === null ? undefined : n });
      console.warn(label + ':', e.message);
    }
    dropWorkers(); write('busy', null); keep();
  }

  // ---------------------------------------------------------------- the table
  var COLUMNS = ['', 'Word errors', 'Wait after speech (median / longest)', 'Work ÷ audio', 'Load', 'Download', 'Memory'];
  function cell(tr, text, cls) {
    var td = document.createElement('td'); td.textContent = text; if (cls) td.className = cls;
    td.dataset.label = COLUMNS[tr.children.length];             // shown on a narrow screen, where a row is a block
    tr.appendChild(td);
  }
  function downloadOf(model) {
    if (model === 'base') return sttInfo ? mb(sttInfo.total_bytes) + ' MB' : '';
    var m = info.models.filter(function (x) { return x.id === model; })[0];
    return mb(m.bytes + info.lib_bytes) + ' MB';
  }
  function renderResults() {
    var body = $('rows'), details = $('details'), open = {};
    Array.prototype.forEach.call(details.querySelectorAll('details'), function (d) { open[d.dataset.key] = d.open; });
    body.textContent = ''; details.textContent = '';
    MODELS.forEach(function (model) {
      [model, model + '+voice'].forEach(function (key) {
        var r = results[key];
        if (!r) return;
        var rows = Object.keys(r.rows).map(function (n) { return r.rows[n]; });
        var s = Score.summarise(rows), name = NAMES[model] + (r.voice ? ' + voice' : '');
        var tr = document.createElement('tr');
        cell(tr, name);
        cell(tr, (s.words ? s.errors + ' of ' + s.words + ' (' + (100 * s.wer).toFixed(1) + ' %), ' + s.takes + (s.takes === 1 ? ' sentence' : ' sentences') : '') +
                 (r.failed ? (s.words ? '; ' : '') + 'FAILED at ' + r.failed.stage + ': ' + r.failed.code : ''),
             r.failed ? 'wrong' : '');
        cell(tr, s.takes ? sec(s.wait_median_ms) + ' / ' + sec(s.wait_max_ms) : '');
        cell(tr, s.load_ratio === null ? '' : s.load_ratio.toFixed(2));
        cell(tr, sec(r.load_ms));
        cell(tr, downloadOf(model));
        cell(tr, [r.heap_mb ? r.heap_mb + ' MB' : '', r.voice_heap_mb ? 'voice ' + r.voice_heap_mb + ' MB' : '']
          .filter(Boolean).join(' + '));
        body.appendChild(tr);
        if (!rows.length) return;
        var box = document.createElement('details'), summary = document.createElement('summary');
        box.dataset.key = key; box.open = !!open[key];
        summary.textContent = name + ': what it heard';
        box.appendChild(summary);
        rows.sort(function (a, b) { return a.n - b.n; }).forEach(function (row) {
          var p = document.createElement('p'), facts = document.createElement('span');
          facts.className = row.errors ? 'wrong' : 'note';
          facts.textContent = ' [' + row.errors + ' errors, wait ' + sec(row.wait_ms) +
            (model === 'base' ? '' : ', settled ' + sec(row.settled_ms)) + (row.hidden ? ', page was hidden' : '') + ']';
          p.append(row.n + '. ' + (row.text || '(nothing)'), facts);
          box.appendChild(p);
        });
        details.appendChild(box);
      });
    });
  }

  // ---------------------------------------------------------------- buttons
  async function refresh() {
    if (!info) return;
    var missing = await missingBytes();
    $('download').disabled = busy || !missing;
    $('download').textContent = missing ? 'Download about ' + mb(missing) + ' MB' : 'Downloaded';
    var have = !await cached(myCache(), info.files).then(function (m) { return m.length; });
    $('runAll').disabled = busy || !count() || !have || !sttInfo;
    Array.prototype.forEach.call(document.querySelectorAll('button[data-model]'), function (b) {
      var base = b.dataset.model === 'base';
      b.disabled = busy || !count() || (base ? !sttInfo : !have);
    });
    $('voice').disabled = busy || !voiceInfo;
    $('stop').disabled = !busy;
    $('deleteTakes').disabled = busy;
    $('deleteModels').disabled = busy;
    showSentence();
  }
  async function exclusive(work) {
    if (busy || recorder) return;
    busy = true; stopped = false;
    releaseMic();
    var lock = null;
    await refresh();
    try { lock = navigator.wakeLock && await navigator.wakeLock.request('screen'); } catch (e) { /* optional */ }
    try { await work(); }
    finally {
      busy = false;
      dropWorkers(); write('busy', null);
      if (lock) lock.release().catch(function () {});
      await refresh();
    }
  }
  function run(models) {
    var withVoice = $('voice').checked && !!voiceInfo;
    return exclusive(async function () {
      if (!await samePerson()) return;
      for (var i = 0; i < models.length && !stopped; i++) await runModel(models[i], withVoice);
      say(stopped ? 'Stopped.' : 'Finished. The numbers are in the table below and in the server log.');
    });
  }

  async function deleteTakes() {
    if (!window.confirm('Delete all recordings and results from this device?')) return;
    await database('readwrite', function (store) { return store.clear(); });
    takes = {}; results = {}; write('results', null); current = 0;
    renderResults();
    $('recStatus').textContent = 'The recordings are deleted.';
    await refresh();
  }
  async function deleteModels() {
    var names = await caches.keys();
    await Promise.all(names.filter(function (n) { return n.startsWith('ai-tutor-stttest-'); })
      .map(function (n) { return caches.delete(n); }));
    report({ ev: 'deleted' });
    say('The streaming models are deleted from this device.');
    await refresh();
  }

  async function getJson(url) {                     // null = this server does not offer it
    try {
      var r = await fetch(url, { credentials: 'same-origin' });
      return r.ok ? await r.json() : null;
    } catch (e) { return null; }
  }

  async function init() {
    if (!(window.Worker && window.WebAssembly && window.caches && window.TransformStream && window.indexedDB &&
          window.MediaRecorder && window.OfflineAudioContext && navigator.mediaDevices)) {
      return say('This browser cannot run the test.');
    }
    if (!window.crossOriginIsolated) return say('The test needs a cross-origin isolated page (threads); this one is not.');
    var r = await fetch('/api/stt-test', { credentials: 'same-origin' });
    var body = await r.json();
    if (!r.ok) return say('The test is not available: ' + (body.error || r.status));
    info = body;
    account = info.account;
    await claimStorage();
    if (account !== 'owner') $('logNote').textContent = 'The recordings stay on this device. The server\'s log gets numbers only.';
    sttInfo = Stt ? await getJson('/api/stt') : null;
    voiceInfo = await getJson('/api/device-voice');
    $('size').textContent = mb(total(info.files));
    await loadTakes();
    results = read('results') || {};
    var left = read('busy');
    if (left) {                                    // the browser closed the page while a model was at work
      write('busy', null);
      var key = left.model + (left.voice ? '+voice' : '');
      results[key] = results[key] || { model: left.model, voice: left.voice, rows: {} };
      results[key].failed = { stage: left.stage, code: 'page_died' };
      write('results', results);
      report({ ev: 'error', model: left.model, voice: left.voice, stage: left.stage,
               code: 'page_died', n: left.n || undefined });
    }
    while (current < info.sentences.length - 1 && takes[current + 1]) current++;
    $('record').onclick = toggleRecord;
    $('prev').onclick = function () { move(-1); };
    $('next').onclick = function () { move(1); };
    $('download').onclick = function () { exclusive(download); };
    $('runAll').onclick = function () { run(MODELS); };
    Array.prototype.forEach.call(document.querySelectorAll('button[data-model]'), function (b) {
      b.onclick = function () { run([b.dataset.model]); };
    });
    $('stop').onclick = function () { stopped = true; dropWorkers(); };
    $('deleteTakes').onclick = deleteTakes;
    $('deleteModels').onclick = deleteModels;
    renderResults();
    await refresh();
    say(left ? 'Last time the page closed while ' + NAMES[left.model] + ' was at "' + left.stage + '" (noted in the table).'
      : !sttInfo ? 'This server does not offer recognition on the device, so base cannot be compared.' : 'Ready.');
  }

  window.addEventListener('pagehide', function () { write('busy', null); releaseMic(); });   // closed normally: not a crash
  document.addEventListener('visibilitychange', function () { if (info && !document.hidden) samePerson(); });
  window.addEventListener('pageshow', function (e) { if (info && e.persisted) samePerson(); });
  init().catch(function (e) { say('The test could not start: ' + e.message); });
})();
