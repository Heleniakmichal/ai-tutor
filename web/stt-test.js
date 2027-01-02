/* The recognition comparison page (/stt-test): the owner reads fixed sentences, and the same recordings go through the
 * call's recognition (stt-worker.js, cut and trimmed as in a call) and the Moonshine Voice streaming models
 * (stt-test-worker.js). One model at a time. Recordings stay on this device (IndexedDB) unless the owner sends them to
 * their own server for a reference transcription (/api/stt-test-reference, not kept there). The server log gets numbers
 * and, for the owner, the text recognised in these sentences. Each microphone choice ("recorded with") has its own set of
 * recordings and results. Recordings and results belong to the account that made them: when another one is signed in on
 * this browser they are removed, as the call page does with its transcript. Not part of the call. */
(function () {
  'use strict';

  var LOAD_TIMEOUT_MS = 300000, RUN_TIMEOUT_MS = 180000, DOWNLOAD_STALL_MS = 60000;
  var MAX_TAKE_MS = 59000;           // the server refuses more than 60 s
  var SEND_TIMEOUT_MS = 110000, SEND_RETRY_MS = 5000, SEND_RETRIES = 12;
  var MODELS = ['base', 'tiny', 'small', 'medium'];
  var NAMES = { server: 'Server (reference)', base: 'Moonshine base (now)', tiny: 'Tiny Streaming',
                small: 'Small Streaming', medium: 'Medium Streaming' };
  var MICS = { bluetooth: 'Bluetooth headset', wired: 'wired headset', phone: 'phone microphone',
               split: 'phone microphone, headphones connected' };
  // the stored key of a recording: sentence number + the offset of its set ('' = made before there was a choice)
  var OFFSET = { '': 0, bluetooth: 100, wired: 200, phone: 300, split: 400 };
  var VOICE_LINE = 'That sounds good. Tell me more about it.';
  var $ = function (id) { return document.getElementById(id); };
  var Score = window.TutorSttScore, Stt = window.TutorStt, Vad = window.TutorVad, Mic = window.TutorMic;
  var micPanel = null;               // the microphone controls (mic.js), the choice the call uses too

  var info = null, sttInfo = null, voiceInfo = null;
  var account = '';                  // whose sign-in this page was opened with
  var mic = '';                      // the chosen set: what its recordings are made with
  var takes = {};                    // of the chosen set: sentence number -> {n, text, blob, mic, track}
  var results = {};                  // run key -> {model, voice, mic, rows: {n: ...}, load_ms, heap_mb, ..., failed}
  var sending = null, recordedTrack = {};
  var keyOf = function (model, voice, set) { return model + (voice ? '+voice' : '') + (set ? '|' + set : ''); };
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
    var body = JSON.stringify(Object.assign(device(), mic ? { mic: mic } : {}, fields, { account: account }));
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
  function stored() { return database('readonly', function (store) { return store.getAll(); }); }
  async function loadTakes() {
    var all = await stored();
    takes = {};
    (all || []).forEach(function (t) {
      var n = t.n % 100;
      if ((t.mic || '') === mic && info.sentences[n - 1] === t.text) takes[n] = Object.assign({}, t, { n: n });
    });
  }
  function storeTake(take) {
    return database('readwrite', function (store) {
      return store.put(Object.assign({}, take, { n: OFFSET[take.mic] + take.n }));
    });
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
      write('results', null); write('busy', null); write('mic', null);
    }
    write('account', account);
  }

  // ---------------------------------------------------------------- which set (what it was recorded with)
  // Recordings made before there was a choice get the first one chosen, after asking: they stay what they were.
  async function labelEarlier(set) {
    var all = await stored() || [];
    var early = all.filter(function (t) { return !t.mic; });
    if (!early.length) return true;
    if (!window.confirm('Were your ' + early.length + ' earlier recordings made with the ' + MICS[set] + '? OK labels them ' +
                        'so. To record a new set, first say what the earlier ones were made with.')) return false;
    await database('readwrite', function (store) {
      early.forEach(function (t) {
        store.delete(t.n);
        store.put(Object.assign({}, t, { n: OFFSET[set] + t.n, mic: set }));
      });
    });
    Object.keys(results).forEach(function (key) {
      var r = results[key];
      if (r.mic) return;
      delete results[key];
      r.mic = set;
      results[keyOf(r.model, r.voice, set)] = r;
    });
    write('results', results);
    return true;
  }
  function toFirstMissing() {
    current = 0;
    while (current < info.sentences.length - 1 && takes[current + 1]) current++;
  }
  async function chooseMic() {
    var set = $('mic').value;
    if (busy || recorder || !MICS[set] || !await labelEarlier(set)) { $('mic').value = mic; return; }
    mic = set; write('mic', mic);
    releaseMic();                             // the next recording opens the microphone that is there now
    await loadTakes();
    toFirstMissing();
    $('recStatus').textContent = '';
    say('Ready.');
    renderResults();
    await refresh();
  }

  // ---------------------------------------------------------------- recording (the call's microphone and settings)
  function trackSettings() {                  // what the browser says about the track; no device names
    var track = stream.getAudioTracks()[0], s = track && track.getSettings ? track.getSettings() : {};
    var out = {};
    if (s.sampleRate) out.rate = Math.round(s.sampleRate);
    [['echo', 'echoCancellation'], ['noise', 'noiseSuppression'], ['gain', 'autoGainControl']].forEach(function (pair) {
      if (s[pair[1]] !== undefined) out[pair[0]] = s[pair[1]] ? 1 : 0;
    });
    return out;
  }
  function releaseMic() {
    if (stream) stream.getTracks().forEach(function (t) { t.onended = null; t.stop(); });
    stream = null;
    if (micPanel) micPanel.use(null);
  }
  async function openMic() {
    var opened = await Mic.open(navigator.mediaDevices, Mic.prefs());
    stream = opened.stream;
    stream.getAudioTracks().forEach(function (t) { t.onended = micGone; });
    await micPanel.refresh();
    if (stream !== opened.stream) throw new Error('it stopped');
    micPanel.use(stream.getAudioTracks()[0]);
    Mic.report('test', 'open', opened, micPanel.devices());
    return opened.missing ? 'The chosen microphone is not available, using the default one. ' : '';
  }
  function micGone() {                        // the device went away: a recording under way is lost
    var lost = !!recorder;
    clearTimeout(takeTimer); recorder = null;
    releaseMic();
    $('recStatus').textContent = 'The microphone stopped.' + (lost ? ' Please record the sentence again.' : '');
    showSentence();
  }
  function micChanged() {                     // the next recording opens what is chosen now
    if (recorder) return;                     // (the one under way goes on with the microphone it started with)
    releaseMic();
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
    $('record').disabled = busy || !mic;
    $('mic').disabled = busy || !!recorder;
    $('micInput').disabled = $('micEcho').disabled = busy || !!recorder;
    $('prev').disabled = busy || !!recorder || current === 0;
    $('next').disabled = busy || !!recorder || current === info.sentences.length - 1;
  }
  async function toggleRecord() {
    if (recorder) return stopRecording();
    $('record').disabled = true;
    $('recStatus').textContent = 'Opening the microphone…';
    var note = '';
    try {
      if (!stream) note = await openMic();
      var mime = Vad.pickRecorderMime(window.MediaRecorder);
      recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    } catch (e) {
      releaseMic(); $('record').disabled = false;
      $('recStatus').textContent = 'Microphone not available: ' + (e.name === 'NotAllowedError' ? 'permission denied' : e.message);
      return;
    }
    chunks = [];
    recordedTrack = trackSettings();
    recorder.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
    recorder.start(250);
    takeTimer = setTimeout(stopRecording, MAX_TAKE_MS);
    $('recStatus').textContent = note + 'Recording: wait a moment, read the sentence, then press Stop.';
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
          var take = { n: n, text: info.sentences[n - 1], blob: blob, mic: mic, track: recordedTrack };
          await storeTake(take);
          var old = Object.keys(results).filter(function (key) { return results[key].mic === mic; });
          var cleared = old.length > 0;
          old.forEach(function (key) { delete results[key]; });
          takes[n] = take; write('results', results); renderResults();
          report(Object.assign({ ev: 'record', n: n, mime: r.mimeType || undefined }, recordedTrack));
          $('recStatus').textContent = 'Saved. Listen, record again, or go to the next one.' +
            (cleared ? ' Earlier results of this set were cleared: a recording changed.' : '');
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
    var voice = withVoice ? 1 : 0, stage = withVoice ? 'voice' : 'load';
    var result = results[keyOf(model, voice, mic)] = { model: model, voice: voice, mic: mic, rows: {} };
    var label = NAMES[model] + (withVoice ? ' + voice' : ''), n = null, voiceWorker = null;
    var keep = function () { write('results', results); renderResults(); };
    var mark = function () { write('busy', { model: model, voice: voice, mic: mic, stage: stage, n: n }); };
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

  // ---------------------------------------------------------------- the reference from the server
  var pause = function (ms) { return new Promise(function (res) { setTimeout(res, ms); }); };
  var failure = function (code, message) { return Object.assign(new Error(message || code), { code: code }); };
  async function transcribeOnServer(take) {             // -> {text, audio_s, stt_ms}
    for (var attempt = 0; ; attempt++) {
      var ctl = sending = new AbortController(), timer = setTimeout(function () { ctl.abort(); }, SEND_TIMEOUT_MS), r;
      try {
        r = await fetch('/api/stt-test-reference', {
          method: 'POST', credentials: 'same-origin', signal: ctl.signal, body: take.blob,
          headers: { 'Content-Type': take.blob.type || 'application/octet-stream', 'X-Take': String(take.n),
                     'X-Mic': mic, 'X-Account': account }
        });
        if (r.ok) return await r.json();
      } catch (e) {
        throw failure(ctl.signal.aborted ? 'timeout' : 'server', e.message);
      } finally {
        clearTimeout(timer);
      }
      if (r.status === 429 && attempt < SEND_RETRIES && !stopped) { await pause(SEND_RETRY_MS); continue; }
      if (r.status === 409) location.reload();                              // somebody else has signed in
      throw failure([401, 403, 409].indexOf(r.status) >= 0 ? 'signin' : r.status === 429 ? 'busy' : 'server',
                    'HTTP ' + r.status);
    }
  }
  function sendForReference() {
    return exclusive(async function () {
      if (!mic || !count() || !await samePerson()) return;
      var result = results[keyOf('server', 0, mic)] = { model: 'server', voice: 0, mic: mic, rows: {} };
      var numbers = Object.keys(takes).map(Number).sort(function (a, b) { return a - b; });
      report({ ev: 'start', model: 'server' });
      $('bar').max = numbers.length; $('bar').value = 0; $('bar').hidden = false;
      try {
        for (var i = 0; i < numbers.length && !stopped; i++) {
          var take = takes[numbers[i]];
          say('Server: recording ' + (i + 1) + ' of ' + numbers.length + '…');
          var r = await transcribeOnServer(take), s = Score.score(take.text, r.text);
          result.rows[take.n] = { n: take.n, text: r.text, errors: s.errors, words: s.words };
          report({ ev: 'take', model: 'server', n: take.n, errors: s.errors, words: s.words, proc_ms: r.stt_ms,
                   audio_s: r.audio_s, mime: take.blob.type || undefined, text: r.text });
          write('results', results); renderResults();
          $('bar').value = i + 1;
        }
        if (stopped) throw failure('stopped');
        report({ ev: 'done', model: 'server' });
        say('Finished. The server\'s result is in the table below and in its log; it kept no audio.');
      } catch (e) {
        var code = stopped ? 'stopped' : e.code || 'server';
        result.failed = { stage: 'send', code: code };
        report({ ev: 'error', model: 'server', stage: 'send', code: code });
        say(stopped ? 'Stopped.' : 'Sending stopped (' + code + '): ' + e.message);
      }
      $('bar').hidden = true;
      write('results', results); renderResults();
    });
  }

  // ---------------------------------------------------------------- the table
  var COLUMNS = ['', 'Words right (higher is better)', 'Wait after speech (median / longest)', 'Work ÷ audio', 'Load', 'Download', 'Memory'];
  function cell(tr, text, cls) {
    var td = document.createElement('td'); td.textContent = text; if (cls) td.className = cls;
    td.dataset.label = COLUMNS[tr.children.length];             // shown on a narrow screen, where a row is a block
    tr.appendChild(td);
  }
  function downloadOf(model) {
    if (model === 'server') return '';
    if (model === 'base') return sttInfo ? mb(sttInfo.total_bytes) + ' MB' : '';
    var m = info.models.filter(function (x) { return x.id === model; })[0];
    return mb(m.bytes + info.lib_bytes) + ' MB';
  }
  function renderResults() {
    var body = $('rows'), details = $('details'), open = {};
    Array.prototype.forEach.call(details.querySelectorAll('details'), function (d) { open[d.dataset.key] = d.open; });
    body.textContent = ''; details.textContent = '';
    var keys = [];
    ['server'].concat(MODELS).forEach(function (model) {
      [0, 1].forEach(function (voice) {
        Object.keys(OFFSET).forEach(function (set) { keys.push([model, keyOf(model, voice, set)]); });
      });
    });
    keys.forEach(function (pair) {
        var model = pair[0], key = pair[1], r = results[key];
        if (!r) return;
        var rows = Object.keys(r.rows).map(function (n) { return r.rows[n]; });
        var s = Score.summarise(rows);
        var name = NAMES[model] + (r.voice ? ' + voice' : '') + (r.mic ? ' · ' + MICS[r.mic] : '');
        var tr = document.createElement('tr');
        cell(tr, name);
        cell(tr, (s.words ? Score.percentRight(s.errors, s.words) + ' % right: ' + s.errors + (s.errors === 1 ? ' error' : ' errors') +
                  ' in ' + s.words + ' words, ' + s.takes + (s.takes === 1 ? ' sentence' : ' sentences') : '') +
                 (r.failed ? (s.words ? '; ' : '') + 'FAILED at ' + r.failed.stage + ': ' + r.failed.code : ''),
             r.failed ? 'wrong' : '');
        var timed = s.takes && model !== 'server';          // the server's times say nothing about the phone
        cell(tr, timed ? sec(s.wait_median_ms) + ' / ' + sec(s.wait_max_ms) : '');
        cell(tr, timed && s.load_ratio !== null ? s.load_ratio.toFixed(2) : '');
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
          facts.textContent = ' [' + row.errors + (row.errors === 1 ? ' error' : ' errors') +
            (model === 'server' ? '' : ', wait ' + sec(row.wait_ms)) +
            (model === 'server' || model === 'base' ? '' : ', settled ' + sec(row.settled_ms)) +
            (row.hidden ? ', page was hidden' : '') + ']';
          p.append(row.n + '. ' + (row.text || '(nothing)'), facts);
          box.appendChild(p);
        });
        details.appendChild(box);
    });
  }

  // ---------------------------------------------------------------- buttons
  async function refresh() {
    if (!info) return;
    var missing = await missingBytes();
    $('download').disabled = busy || !missing;
    $('download').textContent = missing ? 'Download about ' + mb(missing) + ' MB' : 'Downloaded';
    var have = !await cached(myCache(), info.files).then(function (m) { return m.length; });
    $('runAll').disabled = busy || !mic || !count() || !have || !sttInfo;
    $('send').disabled = busy || !!recorder || !mic || !count();
    Array.prototype.forEach.call(document.querySelectorAll('button[data-model]'), function (b) {
      var base = b.dataset.model === 'base';
      b.disabled = busy || !mic || !count() || (base ? !sttInfo : !have);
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
    if (!window.confirm('Delete all recordings (every set) and results from this device?')) return;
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
    mic = MICS[read('mic')] ? read('mic') : '';
    $('mic').value = mic;
    $('reference').hidden = !info.reference;
    await loadTakes();
    results = read('results') || {};
    var left = read('busy');
    if (left) {                                    // the browser closed the page while a model was at work
      write('busy', null);
      var key = keyOf(left.model, left.voice, left.mic);
      results[key] = results[key] || { model: left.model, voice: left.voice, mic: left.mic, rows: {} };
      results[key].failed = { stage: left.stage, code: 'page_died' };
      write('results', results);
      report({ ev: 'error', model: left.model, voice: left.voice, mic: left.mic, stage: left.stage,
               code: 'page_died', n: left.n || undefined });
    }
    toFirstMissing();
    micPanel = Mic.panel({ md: navigator.mediaDevices, select: $('micInput'), echo: $('micEcho'), note: $('micNote'),
                           find: $('micFind'), changed: micChanged, devicesChanged: micChanged });
    $('mic').onchange = chooseMic;
    $('send').onclick = sendForReference;
    $('record').onclick = toggleRecord;
    $('prev').onclick = function () { move(-1); };
    $('next').onclick = function () { move(1); };
    $('download').onclick = function () { exclusive(download); };
    $('runAll').onclick = function () { run(MODELS); };
    Array.prototype.forEach.call(document.querySelectorAll('button[data-model]'), function (b) {
      b.onclick = function () { run([b.dataset.model]); };
    });
    $('stop').onclick = function () { stopped = true; if (sending) sending.abort(); dropWorkers(); };
    $('deleteTakes').onclick = deleteTakes;
    $('deleteModels').onclick = deleteModels;
    renderResults();
    await refresh();
    say(left ? 'Last time the page closed while ' + NAMES[left.model] + ' was at "' + left.stage + '" (noted in the table).'
      : !sttInfo ? 'This server does not offer recognition on the device, so base cannot be compared.'
      : !mic && count() ? 'First choose above what your ' + count() + ' earlier recordings were made with.'
      : !mic ? 'Choose above what you record with.' : 'Ready.');
  }

  window.addEventListener('pagehide', function () { write('busy', null); releaseMic(); });   // closed normally: not a crash
  document.addEventListener('visibilitychange', function () { if (info && !document.hidden) samePerson(); });
  window.addEventListener('pageshow', function (e) { if (info && e.persisted) samePerson(); });
  init().catch(function (e) { say('The test could not start: ' + e.message); });
})();
