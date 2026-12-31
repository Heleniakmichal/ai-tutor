// Speech recognition worker: Moonshine base on the CPU (WASM). All files come from this server, the big ones through
// Cache Storage. Started and stopped by stt-client.js; messages carry an id that the reply repeats.
const WASM = 'lib/ort-wasm-simd-threaded';
let transcriber = null;
let bytesPerSecond = 0;                                            // download limit; 0 = none

async function download(id, files, cacheName) {
  for (const name of await caches.keys()) {                        // files of an older version
    if (name.startsWith('ai-tutor-stt-') && name !== cacheName) await caches.delete(name);
  }
  const cache = await caches.open(cacheName);
  let loaded = 0;
  let lastPost = 0;
  const report = (force) => {
    if (!force && performance.now() - lastPost < 250) return;
    lastPost = performance.now();
    self.postMessage({ id, type: 'progress', loaded });
  };
  for (const file of files) {
    if (await cache.match(file.url)) { loaded += file.size; report(true); continue; }
    const res = await fetch(file.url, { credentials: 'same-origin', cache: 'no-store' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    let got = 0;
    const counted = res.body.pipeThrough(new TransformStream({
      async transform(chunk, out) {
        got += chunk.byteLength; loaded += chunk.byteLength; report(false); out.enqueue(chunk);
        // waiting here slows the network read too (backpressure)
        if (bytesPerSecond) await new Promise((done) => setTimeout(done, (1000 * chunk.byteLength) / bytesPerSecond));
      },
    }));
    await cache.put(file.url, new Response(counted, { headers: { 'Content-Length': String(file.size) } }));
    if (got !== file.size) { await cache.delete(file.url); throw new Error('the connection was cut off'); }
    report(true);
  }
}

async function load(base, model, cacheName, threads) {
  const { pipeline, env } = await import(`${base}lib/transformers.web.min.js`);
  const cache = await caches.open(cacheName);
  Object.assign(env, {
    allowRemoteModels: false,
    allowLocalModels: true,
    localModelPath: `${base}models/`,
    useBrowserCache: false,
    useCustomCache: true,
    customCache: { match: (key) => cache.match(key), put: async () => {} },
    useWasmCache: false,
  });
  const binary = await cache.match(`${base}${WASM}.wasm`);
  if (!binary) throw new Error('a downloaded file is missing');
  env.backends.onnx.wasm.wasmPaths = { mjs: `${base}${WASM}.mjs`, wasm: `${base}${WASM}.wasm` };
  env.backends.onnx.wasm.wasmBinary = await binary.arrayBuffer();
  // a cap, never more than the runtime would take by itself (half of the cores)
  if (threads) env.backends.onnx.wasm.numThreads = Math.min(threads, Math.ceil((navigator.hardwareConcurrency || 2) / 2));
  transcriber = await pipeline('automatic-speech-recognition', model, {
    device: 'wasm',
    dtype: { encoder_model: 'fp32', decoder_model_merged: 'q8' },
  });
  await transcriber(new Float32Array(16000), { max_new_tokens: 4 });   // warm-up
}

self.onmessage = async ({ data: m }) => {
  try {
    if (m.type === 'rate') {
      bytesPerSecond = m.bytesPerSecond;
    } else if (m.type === 'download') {
      await download(m.id, m.files, m.cacheName);
      self.postMessage({ id: m.id, type: 'done' });
    } else if (m.type === 'load') {
      await load(m.base, m.model, m.cacheName, m.threads);
      self.postMessage({ id: m.id, type: 'done', threads: self.crossOriginIsolated });
    } else if (m.type === 'run') {
      const t0 = performance.now();
      const options = { max_new_tokens: m.maxTokens };
      if (m.minTokens) options.min_new_tokens = m.minTokens;
      const out = await transcriber(m.audio, options);
      self.postMessage({ id: m.id, type: 'done', text: (out.text || '').trim(), ms: performance.now() - t0 });
    }
  } catch (e) {
    self.postMessage({ id: m.id, type: 'error', message: String((e && e.message) || e).slice(0, 300) });
  }
};
