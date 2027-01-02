// Moonshine Voice streaming recognition for the comparison page /stt-test (stt-test.js). Downloads the library and the
// models into Cache Storage, loads one model and transcribes a recording fed at the speed it was spoken. Ending the
// worker (and with it the library's threads) frees the memory. The library: @moonshine-ai/moonshine-wasm (MIT).
const PREFIX = 'ai-tutor-stttest-';
const RATE = 16000, CHUNK = 1600;          // 100 ms
let module = null, transcriber = null;

const fail = (code, message) => Object.assign(new Error(message || code), { code });
const sleep = (ms) => new Promise((res) => setTimeout(res, ms));

async function download(id, files, cacheName) {
  for (const name of await caches.keys()) {                        // files of an older version
    if (name.startsWith(PREFIX) && name !== cacheName) await caches.delete(name);
  }
  const cache = await caches.open(cacheName);
  let loaded = 0, lastPost = 0;
  const report = (force) => {
    if (!force && performance.now() - lastPost < 250) return;
    lastPost = performance.now();
    self.postMessage({ id, type: 'progress', loaded });
  };
  for (const file of files) {
    if (await cache.match(file.url)) { loaded += file.size; report(true); continue; }
    // "manual": an expired sign-in in front of the server answers with a redirect to another site
    const res = await fetch(file.url, { credentials: 'same-origin', cache: 'no-store', redirect: 'manual' });
    if (res.type === 'opaqueredirect' || res.status === 401 || res.status === 403) throw fail('signin', 'sign in again');
    if (!res.ok) throw fail('download', `HTTP ${res.status}`);
    let got = 0;
    const counted = res.body.pipeThrough(new TransformStream({
      transform(chunk, out) {
        got += chunk.byteLength; loaded += chunk.byteLength; report(false); out.enqueue(chunk);
      },
    }));
    await cache.put(file.url, new Response(counted, { headers: { 'Content-Length': String(file.size) } }));
    if (got !== file.size) { await cache.delete(file.url); throw fail('download', 'the connection was cut off'); }
    report(true);
  }
}

async function load({ base, model, arch, files, cacheName }) {
  const t0 = performance.now();
  const cache = await caches.open(cacheName);
  const cached = async (name) => {
    const res = await cache.match(base + name);
    if (!res) throw fail('storage', 'a downloaded file is missing: download again');
    return res.arrayBuffer();
  };
  const wasmBinary = await cached('lib/moonshine.wasm');
  const factory = (await import(base + 'lib/moonshine.mjs')).default;
  const { loadMoonshineModule } = await import(base + 'lib/module.js');
  const { Transcriber } = await import(base + 'lib/transcriber.js');
  module = await loadMoonshineModule({ factory: (args) => factory(Object.assign(args, { wasmBinary })) });
  const bytes = {};
  for (const name of files) bytes[name] = new Uint8Array(await cached(`${model}/${name}`));
  transcriber = await Transcriber.load({ files: bytes, modelArch: arch, module });
  return { load_ms: Math.round(performance.now() - t0) };
}

const textOf = (transcript) => transcript.lines.map((l) => l.text.trim()).filter(Boolean).join(' ');
const heapMb = () => Math.round(module.HEAPU8.buffer.byteLength / 1e6);

/* The recording arrives as a microphone would deliver it: a piece is handed over no sooner than it was spoken. While the
 * model works, pieces pile up and are handed over together. The end: the caller has already added the pause after which
 * a call takes the speech as finished; then the stream is stopped, which gives the final text.
 * speechEnd: the last voiced sample. Times are measured from the moment that sample was "spoken". */
async function run(audio, speechEnd) {
  const stream = transcriber.createStream();
  let proc = 0, fed = 0, text = '', settled = 0;
  const timed = (work) => { const t = performance.now(); const out = work(); proc += performance.now() - t; return out; };
  const seen = (transcript) => {
    const now = textOf(transcript);
    if (now !== text) { text = now; settled = performance.now(); }
  };
  try {
    timed(() => stream.start());
    const t0 = performance.now();
    while (fed < audio.length) {
      const next = Math.min(fed + CHUNK, audio.length);
      const wait = t0 + next * 1000 / RATE - performance.now();
      if (wait > 0) await sleep(wait);
      const due = Math.min(audio.length, Math.floor((performance.now() - t0) * RATE / 1000));
      do {
        const end = Math.min(fed + CHUNK, audio.length);
        timed(() => stream.addAudio(audio.subarray(fed, end), RATE));
        fed = end;
      } while (fed + CHUNK <= due);
      seen(timed(() => stream.transcribe()));
    }
    const behind = performance.now() - (t0 + audio.length * 1000 / RATE);
    timed(() => stream.stop());                // runs the final pass; its result is read back without a second one
    seen(timed(() => stream.transcribe()));
    const done = performance.now(), ended = t0 + speechEnd * 1000 / RATE;
    return { text, wait_ms: Math.round(done - ended), settled_ms: Math.max(0, Math.round((settled || done) - ended)),
             proc_ms: Math.round(proc), behind_ms: Math.max(0, Math.round(behind)), heap_mb: heapMb() };
  } finally {
    stream.close();
  }
}

self.onmessage = async ({ data: m }) => {
  try {
    if (m.type === 'download') {
      await download(m.id, m.files, m.cacheName);
      self.postMessage({ id: m.id, type: 'done' });
    } else if (m.type === 'load') {
      self.postMessage({ id: m.id, type: 'done', ...await load(m), threads: self.crossOriginIsolated });
    } else if (m.type === 'warm') {                 // one pass that is not timed, as the call's model gets one on load
      transcriber.transcribe(m.audio, { sampleRate: RATE });
      self.postMessage({ id: m.id, type: 'done' });
    } else if (m.type === 'run') {
      self.postMessage({ id: m.id, type: 'done', ...await run(m.audio, m.speechEnd) });
    }
  } catch (e) {
    const text = String((e && e.message) || e);
    const code = e && typeof e.code === 'string' && e.code ? e.code
      : /quota/i.test(`${e && e.name} ${text}`) ? 'storage' : /memory|alloc|OOM/i.test(text) ? 'memory'
        : { download: 'download', load: 'model_load' }[m.type] || 'recognise';
    self.postMessage({ id: m.id, type: 'error', code, message: text.slice(0, 300) });
  }
};
