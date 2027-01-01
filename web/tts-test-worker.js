// Speed test worker (tts-test.js): downloads the files into Cache Storage, loads Supertonic 3 on one backend and
// synthesises. The page starts a new worker for each backend and ends it afterwards, which frees the memory.
import { synthesize, styleFromJson, writeWav } from './tts-test-pipeline.js';

let ort = null, sessions = null, cfgs = null, indexer = null, style = null;

const fail = (code, message) => Object.assign(new Error(message || code), { code });
const outOfMemory = (e) => /memory|alloc|OOM/i.test(String((e && e.message) || e));

async function download(id, files, cacheName) {
  for (const name of await caches.keys()) {                        // files of an older version
    if (name.startsWith('ai-tutor-ttstest-') && name !== cacheName) await caches.delete(name);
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
      transform(chunk, out) { got += chunk.byteLength; loaded += chunk.byteLength; report(false); out.enqueue(chunk); },
    }));
    await cache.put(file.url, new Response(counted, { headers: { 'Content-Length': String(file.size) } }));
    if (got !== file.size) { await cache.delete(file.url); throw fail('download', 'the connection was cut off'); }
    report(true);
  }
}

async function load(id, { base, runtime, backend, cacheName, threads, voice }) {
  if (backend === 'webgpu') {
    if (!self.navigator.gpu) throw fail('no_webgpu', 'this browser offers no WebGPU');
    if (!await navigator.gpu.requestAdapter()) throw fail('no_adapter', 'WebGPU has no adapter here');
  }
  const t0 = performance.now();
  const cache = await caches.open(cacheName);
  const cached = async (name) => {
    const res = await cache.match(base + name);
    if (!res) throw fail('storage', 'a downloaded file is missing: download again');
    return res;
  };
  ort = await import(base + runtime.module);
  ort.env.wasm.wasmPaths = { mjs: base + runtime.mjs, wasm: base + runtime.wasm };
  ort.env.wasm.wasmBinary = await (await cached(runtime.wasm)).arrayBuffer();
  ort.env.wasm.numThreads = self.crossOriginIsolated ? threads : 1;
  const names = { dp: 'duration_predictor', textEnc: 'text_encoder', vectorEst: 'vector_estimator', vocoder: 'vocoder' };
  sessions = {};
  for (const [key, name] of Object.entries(names)) {
    self.postMessage({ id, type: 'progress', what: name });
    const bytes = new Uint8Array(await (await cached(`model/onnx/${name}.onnx`)).arrayBuffer());
    sessions[key] = await ort.InferenceSession.create(bytes, { executionProviders: [backend], graphOptimizationLevel: 'all' });
  }
  cfgs = await (await cached('model/onnx/tts.json')).json();
  indexer = await (await cached('model/onnx/unicode_indexer.json')).json();
  style = styleFromJson(ort, await (await cached(`model/voice_styles/${voice}.json`)).json());
  return { load_ms: Math.round(performance.now() - t0), threads: ort.env.wasm.numThreads };
}

self.onmessage = async ({ data: m }) => {
  try {
    if (m.type === 'download') {
      await download(m.id, m.files, m.cacheName);
      self.postMessage({ id: m.id, type: 'done' });
    } else if (m.type === 'load') {
      self.postMessage({ id: m.id, type: 'done', ...await load(m.id, m) });
    } else if (m.type === 'run') {
      const t0 = performance.now();
      const out = await synthesize(ort, sessions, cfgs, indexer, style, m.text, m.lang, m.steps, m.speed);
      const synth_ms = Math.round(performance.now() - t0);
      const wav = writeWav(out.wav, out.sampleRate);
      self.postMessage({ id: m.id, type: 'done', synth_ms, audio_s: out.seconds, wav }, [wav]);
    }
  } catch (e) {
    const stage = { download: 'download', load: 'model_load', run: 'synth' }[m.type];
    const code = e.code && typeof e.code === 'string' ? e.code
      : /quota/i.test(`${e.name} ${e.message}`) ? 'storage'
        : outOfMemory(e) ? 'memory' : ort || m.type !== 'load' ? stage : 'runtime';
    self.postMessage({ id: m.id, type: 'error', code, message: String((e && e.message) || e).slice(0, 300) });
  }
};
