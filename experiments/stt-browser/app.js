'use strict';

const SENTENCES = [
  'The AI tutor needs an API key.',
  'Are there any free models?',
  'Is it a PWA or a cloud app?',
  'I want the AI tutor to work as a progressive web app, so I can open it on my phone and keep talking without installing anything from the store.',
  'Before we publish the page, we should check the Core Web Vitals, because a slow site on a mobile network is annoying to use.',
  'If the cloud service asks for an API key, I would rather pick one of the free models and run speech recognition directly in the browser.',
];

// dtypes follow the current Transformers.js examples (realtime-whisper-webgpu / moonshine-web):
// WebGPU: fp32 encoder + q4 decoder. WASM: q8, except Moonshine whose encoder stays fp32.
// `mb` = size of the two ONNX files on the Hugging Face hub (estimate shown before running).
// Order: smallest first, so that a crash on the big one does not lose the others.
const MODELS = [
  {
    id: 'onnx-community/moonshine-base-ONNX',
    webgpu: { dtype: { encoder_model: 'fp32', decoder_model_merged: 'q4' }, mb: 154 },
    wasm: { dtype: { encoder_model: 'fp32', decoder_model_merged: 'q8' }, mb: 123 },
  },
  {
    id: 'onnx-community/whisper-base.en',
    webgpu: { dtype: { encoder_model: 'fp32', decoder_model_merged: 'q4' }, mb: 206 },
    wasm: { dtype: { encoder_model: 'q8', decoder_model_merged: 'q8' }, mb: 77 },
  },
  {
    id: 'onnx-community/whisper-small.en',
    webgpu: { dtype: { encoder_model: 'fp32', decoder_model_merged: 'q4' }, mb: 586 },
    wasm: { dtype: { encoder_model: 'q8', decoder_model_merged: 'q8' }, mb: 249 },
  },
];

const MAX_CLIP_S = 30;
const TARGET_PEAK = 0.9;
const MAX_GAIN = 40; // so that near-silence is not blown up into loud noise
const $ = (id) => document.getElementById(id);
const short = (id) => id.split('/')[1];
const mb = (bytes) => Math.round(bytes / 1e5) / 10;
const fix = (x, d = 1) => (typeof x === 'number' && isFinite(x) ? x.toFixed(d) : '-');
const el = (tag, text, cls) => {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
};

// ------------------------------------------------------------------ word error rate (same rules as score_server.py)

function words(s) {
  return s.toLowerCase().replace(/[-\u2013\u2014/]/g, ' ').replace(/[^a-z0-9 ]/g, '').split(/ +/).filter(Boolean);
}

function wordErrors(ref, hyp) {
  let row = Array.from({ length: hyp.length + 1 }, (_, j) => j);
  for (let i = 1; i <= ref.length; i++) {
    const next = [i];
    for (let j = 1; j <= hyp.length; j++) {
      next[j] = Math.min(row[j] + 1, next[j - 1] + 1, row[j - 1] + (ref[i - 1] === hyp[j - 1] ? 0 : 1));
    }
    row = next;
  }
  return row[hyp.length];
}

// ------------------------------------------------------------------ persistence (survives a tab crash)

const db = new Promise((resolve, reject) => {
  const rq = indexedDB.open('stt-bench', 1);
  rq.onupgradeneeded = () => rq.result.createObjectStore('kv');
  rq.onsuccess = () => resolve(rq.result);
  rq.onerror = () => reject(rq.error);
});

async function kv(mode, fn) {
  const tx = (await db).transaction('kv', mode);
  const rq = fn(tx.objectStore('kv'));
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve(rq.result);
    tx.onerror = tx.onabort = () => reject(tx.error);
  });
}
const load = (key) => kv('readonly', (s) => s.get(key)).catch(() => undefined);
const save = (key, value) => kv('readwrite', (s) => s.put(value, key)).catch((e) => console.warn('save failed', e));

// ------------------------------------------------------------------ state

let clips = new Array(SENTENCES.length).fill(null); // {pcm: Int16Array 16 kHz, seconds, peak}
let run = null;          // results of the current / last benchmark
let index = 0;           // sentence on screen
let recorder = null;
let busy = false;        // benchmark running
let gpu = null;          // adapter description or null
let skipCurrent = null;  // set while a model is running

// ------------------------------------------------------------------ device info

async function deviceInfo() {
  let note = 'navigator.gpu is missing';
  if (navigator.gpu) {
    try {
      const a = await navigator.gpu.requestAdapter();
      if (a) {
        const i = a.info || {};
        gpu = {
          vendor: i.vendor || '', architecture: i.architecture || '', description: i.description || '',
          shaderF16: a.features.has('shader-f16'), maxBufferMB: Math.round(a.limits.maxBufferSize / 1e6),
        };
        note = 'available';
      } else note = 'requestAdapter() returned null';
    } catch (e) { note = `requestAdapter() failed: ${e.message}`; }
  }
  const info = {
    'User agent': navigator.userAgent,
    'WebGPU adapter': gpu ? `yes (${[gpu.vendor, gpu.architecture, gpu.description].filter(Boolean).join(' ') || 'no name'}, shader-f16: ${gpu.shaderF16}, max buffer ${gpu.maxBufferMB} MB)` : `no - ${note}`,
    'CPU threads (hardwareConcurrency)': navigator.hardwareConcurrency || 'unknown',
    'deviceMemory (GB, capped by Chrome)': navigator.deviceMemory || 'unknown',
    'Cross-origin isolated (WASM threads)': self.crossOriginIsolated ? 'yes' : 'NO - WASM will run single-threaded',
    'Secure context': window.isSecureContext ? 'yes' : 'NO - microphone and cache will not work',
  };
  const dl = $('deviceInfo');
  dl.textContent = '';
  for (const [k, v] of Object.entries(info)) dl.append(el('dt', k), el('dd', String(v)));
  return info;
}

const chosenDevice = () => (gpu && !$('forceWasm').checked ? 'webgpu' : 'wasm');

function renderModels() {
  const dev = chosenDevice();
  const off = new Set([...document.querySelectorAll('#modelList input:not(:checked)')].map((c) => c.value));
  $('modelList').textContent = '';
  for (const m of MODELS) {
    const label = el('label');
    const box = el('input');
    box.type = 'checkbox';
    box.value = m.id;
    box.checked = !off.has(m.id);
    box.disabled = busy;
    label.append(box, `${short(m.id)} - about ${m[dev].mb} MB (${dev})`);
    $('modelList').append(label);
  }
}

// ------------------------------------------------------------------ recording

function renderRecorder(message) {
  const clip = clips[index];
  const done = clips.filter(Boolean).length;
  $('recCount').textContent = `(sentence ${index + 1}/${SENTENCES.length}, recorded ${done})`;
  $('sentence').textContent = SENTENCES[index];
  $('recBtn').textContent = recorder ? 'Stop' : clip ? 'Record again' : 'Record';
  $('recBtn').classList.toggle('rec', !!recorder);
  $('recBtn').disabled = busy;
  $('prevBtn').disabled = busy || !!recorder || index === 0;
  $('nextBtn').disabled = busy || !!recorder || index === SENTENCES.length - 1;
  $('resetBtn').disabled = busy || !!recorder;
  $('runBtn').disabled = busy || !!recorder || done < SENTENCES.length;
  const player = $('player');
  if (player.src) URL.revokeObjectURL(player.src);
  player.hidden = !clip || !!recorder;
  if (clip) player.src = URL.createObjectURL(wavBlob(clip.pcm));
  else player.removeAttribute('src');
  if (message !== undefined) $('recStatus').textContent = message;
  else if (!recorder) {
    $('recStatus').textContent = clip
      ? `${fix(clip.seconds)} s recorded${clip.peak < 0.02 ? ' - VERY QUIET, please record again' : ''}`
      : 'Tap Record, wait for "Recording", read the sentence, tap Stop.';
  }
}

function wavBlob(pcm) {
  const head = new DataView(new ArrayBuffer(44));
  const tag = (at, s) => [...s].forEach((c, i) => head.setUint8(at + i, c.charCodeAt(0)));
  tag(0, 'RIFF'); head.setUint32(4, 36 + pcm.length * 2, true); tag(8, 'WAVE'); tag(12, 'fmt ');
  head.setUint32(16, 16, true); head.setUint16(20, 1, true); head.setUint16(22, 1, true);
  head.setUint32(24, 16000, true); head.setUint32(28, 32000, true); head.setUint16(32, 2, true); head.setUint16(34, 16, true);
  tag(36, 'data'); head.setUint32(40, pcm.length * 2, true);
  return new Blob([head, pcm], { type: 'audio/wav' }); // Int16Array is little-endian on every phone
}

// Peak normalisation. Applied only to the copy given to the model: the stored and uploaded audio stay raw.
function gainFor(pcm) {
  let peak = 0;
  for (const v of pcm) peak = Math.max(peak, Math.abs(v));
  return peak ? Math.min(MAX_GAIN, (TARGET_PEAK * 32768) / peak) : 1;
}

async function to16k(blob) {
  const ctx = new AudioContext();
  try {
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
    const off = new OfflineAudioContext(1, Math.ceil(Math.min(decoded.duration, MAX_CLIP_S) * 16000), 16000);
    const src = off.createBufferSource();
    src.buffer = decoded;
    src.connect(off.destination);
    src.start();
    const samples = (await off.startRendering()).getChannelData(0);
    let peak = 0;
    const pcm = Int16Array.from(samples, (v) => {
      peak = Math.max(peak, Math.abs(v));
      return Math.max(-32768, Math.min(32767, Math.round(v * 32768)));
    });
    return { pcm, seconds: pcm.length / 16000, peak };
  } finally {
    ctx.close();
  }
}

async function toggleRecording() {
  if (recorder) { if (recorder.state === 'recording') recorder.stop(); return; }
  $('recBtn').disabled = true;
  let stream;
  try {
    // same constraints as the ai-tutor web app
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
  } catch (e) {
    renderRecorder(`Microphone not available: ${e.message}`);
    return;
  }
  const at = index;
  const chunks = [];
  const rec = new MediaRecorder(stream);
  let timer = 0;
  rec.ondataavailable = (e) => chunks.push(e.data);
  rec.onstart = () => {
    timer = setTimeout(() => rec.state === 'recording' && rec.stop(), MAX_CLIP_S * 1000);
    recorder = rec;
    renderRecorder('Recording... read the sentence, then tap Stop.');
  };
  rec.onstop = async () => {
    clearTimeout(timer);
    stream.getTracks().forEach((t) => t.stop());
    $('recBtn').disabled = true;
    let message;
    try {
      const clip = await to16k(new Blob(chunks, { type: rec.mimeType }));
      if (clip.seconds < 0.5) message = 'Too short, record again.';
      else {
        clips[at] = clip;
        await save('clips', clips);
        run = null; // old results belong to old recordings
        await save('run', null);
        renderResults();
      }
    } catch (e) {
      message = `Could not decode the recording: ${e.message}`;
    }
    recorder = null;
    renderRecorder(message);
  };
  rec.start();
}

// ------------------------------------------------------------------ upload

async function post(url, body, type) {
  const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': type, 'X-Bench': '1' }, body });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function upload() {
  try {
    if (!run.serverRun) run.serverRun = (await post('api/run', '{}', 'application/json')).run;
    if ($('sendAudio').checked) {
      for (let i = 0; i < clips.length; i++) {
        if (run.sentClips.includes(i + 1)) continue;
        await post(`api/run/${run.serverRun}/clip/${i + 1}`, wavBlob(clips[i].pcm), 'audio/wav');
        run.sentClips.push(i + 1);
      }
    }
    run.audioSent = run.sentClips.length === clips.length;
    await post(`api/run/${run.serverRun}/results`, JSON.stringify(run, null, 1), 'application/json');
    $('uploadStatus').textContent = `Saved on your computer: results/${run.serverRun}/ (${run.sentClips.length} recordings sent)`;
  } catch (e) {
    // the folder was deleted on the computer: start a new one next time
    if (e.message === 'HTTP 404') Object.assign(run, { serverRun: null, sentClips: [] });
    $('uploadStatus').textContent = `Could not send to your computer: ${e.message}. Use "Download results".`;
  }
  await save('run', run);
}

// ------------------------------------------------------------------ benchmark

function runModel(result, spec) {
  return new Promise((resolve) => {
    const worker = new Worker('worker.js', { type: 'module' });
    const finish = (status, error) => {
      worker.terminate();
      skipCurrent = null;
      result.status = status;
      if (error) result.error = error;
      resolve();
    };
    skipCurrent = () => finish('skipped', 'skipped by the user');
    worker.onerror = (e) => finish('failed', `worker crashed: ${e.message || 'no details (out of memory or blocked script)'}`);
    worker.onmessageerror = () => finish('failed', 'worker sent an unreadable message');
    const name = short(result.id);
    worker.onmessage = async ({ data: m }) => {
      if (m.type === 'runtime') {
        if (m.bytes) run.runtime = { downloadedMB: mb(m.bytes), seconds: m.seconds };
        $('runStatus').textContent = `${name}: loading...`;
      } else if (m.type === 'progress') {
        $('bar').value = m.total ? (100 * m.loaded) / m.total : 0;
        $('runStatus').textContent = `${name}: loading ${mb(m.loaded)} / ${mb(m.total)} MB`;
      } else if (m.type === 'loaded') {
        Object.assign(result, {
          loadS: m.loadS, filesS: m.filesS, warmupS: m.warmupS, threads: m.threads,
          modelMB: mb(m.totalBytes), downloadedMB: mb(m.networkBytes),
        });
        renderResults();
      } else if (m.type === 'clipStart') {
        $('runStatus').textContent = `${name}: transcribing clip ${m.n}/${clips.length}...`;
        $('bar').value = (100 * (m.n - 1)) / clips.length;
      } else if (m.type === 'clip') {
        const ref = words(SENTENCES[m.n - 1]);
        const errors = m.error ? null : wordErrors(ref, words(m.text));
        result.clips.push({
          n: m.n, seconds: clips[m.n - 1].seconds, gain: run.clips[m.n - 1].gain ?? 1, timeS: m.timeS, text: m.text, error: m.error,
          errors, refWords: ref.length, wer: errors === null ? null : errors / ref.length,
        });
        await save('run', run);
        renderResults();
      } else if (m.type === 'done') {
        const bad = result.clips.filter((c) => c.error).length;
        finish(bad ? 'failed' : 'ok', bad ? `${bad} clip(s) failed` : undefined);
      } else if (m.type === 'error') {
        finish('failed', m.message);
      }
    };
    const audio = clips.map((c, i) => {
      const gain = run.clips[i].gain ?? 1; // a run saved before this option existed has no gain
      return { n: i + 1, audio: Float32Array.from(c.pcm, (v) => (v * gain) / 32768) };
    });
    worker.postMessage({ model: result.id, device: result.device, dtype: spec.dtype, clips: audio }, audio.map((a) => a.audio.buffer));
  });
}

function setBusy(on) {
  busy = on;
  $('skipBtn').hidden = !on;
  $('bar').hidden = !on;
  for (const id of ['forceWasm', 'normalise', 'sendAudio', 'clearCacheBtn']) $(id).disabled = on;
  renderModels();
  renderRecorder();
}

async function benchmark(resume) {
  if (busy) return;
  const info = await deviceInfo();
  if (!resume) {
    const device = chosenDevice();
    const picked = [...document.querySelectorAll('#modelList input:checked')].map((c) => c.value);
    if (!picked.length) { $('runStatus').textContent = 'Choose at least one model.'; return; }
    const normalise = $('normalise').checked;
    run = {
      startedAt: new Date().toISOString(), device: info, gpu, chosenDevice: device, forcedWasm: $('forceWasm').checked,
      sentences: SENTENCES, normalise,
      clips: clips.map((c, i) => ({ n: i + 1, seconds: c.seconds, peak: c.peak, gain: normalise ? gainFor(c.pcm) : 1 })),
      models: picked.map((id) => ({ id, device, dtype: MODELS.find((m) => m.id === id)[device].dtype, status: 'pending', clips: [] })),
      sentClips: [], serverRun: null, finished: false,
    };
  }
  setBusy(true);
  let lock = null;
  try { lock = await navigator.wakeLock?.request('screen'); } catch { /* not fatal */ }
  await upload(); // before any model: if the tab dies, the audio is already on the computer
  for (const result of run.models.filter((r) => r.status === 'pending')) {
    result.status = 'running';
    result.pageWasHidden = document.hidden;
    await save('run', run);
    renderResults();
    const hidden = () => { if (document.hidden) result.pageWasHidden = true; };
    document.addEventListener('visibilitychange', hidden);
    const spec = MODELS.find((m) => m.id === result.id)[result.device];
    await runModel(result, spec);
    document.removeEventListener('visibilitychange', hidden);
    renderResults();
    await upload();
  }
  run.finished = true;
  await upload();
  lock?.release().catch(() => {});
  setBusy(false);
  $('runStatus').textContent = 'Finished.';
}

// ------------------------------------------------------------------ results

function totals(r) {
  const ok = r.clips.filter((c) => !c.error);
  const sum = (k) => ok.reduce((a, c) => a + c[k], 0);
  return {
    n: ok.length,
    wer: ok.length ? sum('errors') / sum('refWords') : NaN,
    avgS: ok.length ? sum('timeS') / ok.length : NaN,
    speed: ok.length ? sum('seconds') / sum('timeS') : NaN,
  };
}

const dtypeText = (d) => `encoder ${d.encoder_model}, decoder ${d.decoder_model_merged}`;

function renderResults() {
  $('resultsSection').hidden = !run;
  const box = $('results');
  box.textContent = '';
  const table = $('summary');
  table.textContent = '';
  if (!run) return;
  if (run.runtime) box.append(el('p', `ONNX runtime download (once): ${fix(run.runtime.downloadedMB)} MB unpacked in ${fix(run.runtime.seconds)} s, not included below.`));
  box.append(el('p', `Volume normalisation: ${run.normalise ? 'ON (gain shown per clip)' : 'OFF'}.`));
  const head = el('tr');
  for (const h of ['Model', 'Device', 'MB (downloaded)', 'Load s', 'Avg s/clip', 'x real time', 'WER %', 'Status']) head.append(el('th', h));
  table.append(head);
  for (const r of run.models) {
    const t = totals(r);
    const div = el('div', undefined, 'model');
    div.append(el('b', `${short(r.id)} - ${r.status}`));
    div.append(el('div', `${r.device}, ${dtypeText(r.dtype)}${r.threads ? `, ${r.threads} thread(s)` : ''}`));
    if (r.modelMB !== undefined) {
      div.append(el('div', `Model ${fix(r.modelMB)} MB, downloaded now ${fix(r.downloadedMB)} MB${r.downloadedMB ? '' : ' (from cache)'}; load ${fix(r.loadS)} s (files ready after ${fix(r.filesS)} s); warm-up ${fix(r.warmupS, 2)} s`));
    }
    if (r.error) div.append(el('div', r.error, 'error'));
    if (r.pageWasHidden) div.append(el('div', 'The page was in the background during this run: timings are unreliable.', 'error'));
    for (const c of r.clips) {
      const line = el('div', undefined, 'clip');
      line.append(el('div', `#${c.n}: ${fix(c.timeS, 2)} s for ${fix(c.seconds)} s of audio${run.normalise ? `, gain x${fix(c.gain)}` : ''}${c.error ? '' : `, WER ${fix(100 * c.wer, 0)} %`}`));
      line.append(c.error ? el('div', c.error, 'error') : el('div', `"${c.text}"`));
      div.append(line);
    }
    box.append(div);
    const tr = el('tr');
    for (const v of [
      short(r.id), r.device,
      r.modelMB === undefined ? '-' : `${fix(r.modelMB, 0)} (${fix(r.downloadedMB, 0)})`,
      fix(r.loadS), fix(t.avgS, 2), fix(t.speed), fix(100 * t.wer),
      t.n === clips.length ? r.status : `${r.status} (${t.n}/${clips.length} clips)`,
    ]) tr.append(el('td', v));
    table.append(tr);
  }
}

// ------------------------------------------------------------------ start

async function start() {
  const saved = await load('clips');
  if (Array.isArray(saved) && saved.length === SENTENCES.length) clips = saved;
  run = (await load('run')) || null;
  const first = clips.findIndex((c) => !c);
  index = first < 0 ? 0 : first;

  $('recBtn').onclick = toggleRecording;
  $('prevBtn').onclick = () => { index--; renderRecorder(); };
  $('nextBtn').onclick = () => { index++; renderRecorder(); };
  $('forceWasm').onchange = renderModels;
  $('runBtn').onclick = () => benchmark(false);
  $('skipBtn').onclick = () => skipCurrent && skipCurrent();
  $('clearCacheBtn').onclick = async () => {
    await caches.delete('transformers-cache');
    $('runStatus').textContent = 'Downloaded models deleted.';
  };
  $('resetBtn').onclick = async () => {
    if (!confirm('Delete all recordings and results on this phone?')) return;
    clips = new Array(SENTENCES.length).fill(null);
    run = null;
    index = 0;
    await save('clips', clips);
    await save('run', null);
    $('uploadStatus').textContent = '';
    renderResults();
    renderRecorder();
  };
  $('saveBtn').onclick = () => {
    const a = el('a');
    a.href = URL.createObjectURL(new Blob([JSON.stringify(run, null, 1)], { type: 'application/json' }));
    a.download = 'stt-browser-results.json';
    a.click();
  };

  await deviceInfo();
  renderModels();
  renderRecorder();

  // A model still marked "running" means the page died under it (Android kills the tab when memory runs out).
  const died = run && !run.finished && run.models.find((r) => r.status === 'running');
  if (died) {
    died.status = 'failed';
    died.error = 'the page was closed, reloaded or crashed (probably out of memory) while this model was running';
    await save('run', run);
  }
  renderResults();
  if (run && !run.finished && run.models.some((r) => r.status === 'pending')) {
    const b = el('button', 'Continue with the remaining models', 'wide');
    b.onclick = () => { b.remove(); benchmark(true); };
    $('runBtn').before(b);
    $('runBtn').addEventListener('click', () => b.remove(), { once: true });
  }
  if (died) {
    $('runStatus').textContent = `${short(died.id)}: ${died.error}`;
    if (!run.models.some((r) => r.status === 'pending')) { run.finished = true; await upload(); }
  }
  document.body.dataset.ready = '1';
}

start();
