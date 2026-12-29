// One worker = one model. The page terminates the worker afterwards, which is the only reliable way to give
// WASM / GPU memory back (a WASM heap never shrinks).
const LIB = 'https://cdn.jsdelivr.net/npm/@huggingface/transformers@4.4.0';

const now = () => performance.now();
const secs = (from) => (now() - from) / 1000;
const errText = (e) => String((e && (e.stack ? `${e.name}: ${e.message}` : e.message)) || e).slice(0, 600);

self.onmessage = async ({ data }) => {
  const { model, device, dtype, clips } = data;
  let stage = 'library import';
  try {
    const { pipeline, env } = await import(LIB);

    // Fetch the ONNX Runtime WASM files first, so that their download is not billed to the first model.
    stage = 'runtime download';
    const t0 = now();
    let runtimeBytes = 0;
    const paths = env.backends.onnx.wasm.wasmPaths;
    const cache = await caches.open(env.cacheKey);
    for (const url of [paths?.mjs, paths?.wasm]) {
      if (!url || await cache.match(url)) continue;
      const res = await fetch(url);
      if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
      const buf = await res.arrayBuffer();
      runtimeBytes += buf.byteLength;
      await cache.put(url, new Response(buf, { headers: res.headers })).catch(() => {});
    }
    self.postMessage({ type: 'runtime', seconds: secs(t0), bytes: runtimeBytes });

    // Which of this model's files are already on the phone?
    const cached = (await cache.keys()).map((r) => r.url.split('?')[0]).filter((u) => u.includes(`/${model}/resolve/`));

    stage = 'model load';
    const files = {};
    let lastPost = 0;
    let filesS = 0;
    const t1 = now();
    const transcriber = await pipeline('automatic-speech-recognition', model, {
      device,
      dtype,
      progress_callback: (p) => {
        if (p.status === 'done') filesS = secs(t1);
        if (p.status !== 'progress') return;
        files[p.file] = { loaded: p.loaded, total: p.total };
        if (now() - lastPost < 250) return;
        lastPost = now();
        const all = Object.values(files);
        self.postMessage({
          type: 'progress',
          loaded: all.reduce((a, f) => a + f.loaded, 0),
          total: all.reduce((a, f) => a + f.total, 0),
        });
      },
    });
    const loadS = secs(t1);
    let totalBytes = 0;
    let networkBytes = 0;
    for (const [name, f] of Object.entries(files)) {
      totalBytes += f.total;
      if (!cached.some((u) => u.endsWith(`/${name}`))) networkBytes += f.total;
    }

    // First inference compiles WebGPU shaders / allocates WASM memory: time it separately.
    stage = 'warm-up';
    const isMoonshine = model.includes('moonshine');
    const t2 = now();
    await transcriber(new Float32Array(16000), { max_new_tokens: 4 });
    self.postMessage({
      type: 'loaded', loadS, filesS, warmupS: secs(t2), totalBytes, networkBytes,
      threads: device === 'wasm' ? env.backends.onnx.wasm.numThreads : null,
    });

    stage = 'transcription';
    for (const clip of clips) {
      self.postMessage({ type: 'clipStart', n: clip.n });
      const seconds = clip.audio.length / 16000;
      // The library's Moonshine default is floor(seconds) * 6 tokens, which can cut a short sentence off.
      const opts = isMoonshine ? { max_new_tokens: Math.max(8, Math.ceil(seconds * 6.5)) } : {};
      const t = now();
      try {
        const out = await transcriber(clip.audio, opts);
        self.postMessage({ type: 'clip', n: clip.n, timeS: secs(t), text: (out.text || '').trim() });
      } catch (e) {
        self.postMessage({ type: 'clip', n: clip.n, timeS: secs(t), error: errText(e) });
      }
    }
    await transcriber.dispose().catch(() => {});
    self.postMessage({ type: 'done' });
  } catch (e) {
    self.postMessage({ type: 'error', message: `${stage}: ${errText(e)}` });
  }
};
