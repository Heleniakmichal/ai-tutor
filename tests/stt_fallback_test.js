// Node test for web/stt-client.js: what recognize() answers when the device cannot do a segment. The real client runs
// with stand-ins for the browser (worker, audio decoder, page). Run by tests/test_device_stt.py or directly:
// node tests/stt_fallback_test.js
const assert = require('assert');
const path = require('path');

// the client's waits (8 s for a job) pass 40 times faster
const realTimeout = setTimeout;
global.setTimeout = (fn, ms) => realTimeout(fn, ms / 40);

let mode = 'ok';                       // what the fake worker does with a segment: ok | empty | error | hang
global.Worker = class {
  postMessage(msg) {
    if (msg.type === 'rate') return;
    const reply = (data) => setImmediate(() => this.onmessage({ data: Object.assign({ id: msg.id }, data) }));
    if (msg.type !== 'run') return reply({ type: 'done' });
    if (mode === 'error') return reply({ type: 'error', message: 'boom' });
    if (mode !== 'hang') reply({ type: 'done', text: mode === 'empty' ? ' .' : 'hello there', ms: 5 });
  }
  terminate() {}
};
global.OfflineAudioContext = class {   // a "recording" is just its kind: speech | silent | bad
  decodeAudioData(kind, done, fail) {
    if (kind === 'bad') return fail(new Error('cannot decode'));
    const pcm = new Float32Array(16000).map((_, i) => (kind === 'silent' ? 0 : 0.2 * Math.sin(i / 5)));
    done({ numberOfChannels: 1, getChannelData: () => pcm });
  }
};
const elements = {}, listeners = {};
global.document = {
  hidden: false,
  getElementById: (id) => elements[id] || (elements[id] = { classList: { toggle() {} }, textContent: '' }),
  addEventListener: (name, fn) => { listeners[name] = fn; }
};
const stored = { 'alcall.sttTest': JSON.stringify({ tag: 't', ok: true }) };       // this device has passed the test
global.localStorage = { getItem: (k) => stored[k] || null, setItem: (k, v) => { stored[k] = v; },
                        removeItem: (k) => { delete stored[k]; } };
global.caches = { open: async () => ({ match: async () => true }) };
global.fetch = async () => ({ ok: true, json: async () => ({ tag: 't', base: '/', model: 'm', files: [], total_bytes: 1 }) });
Object.defineProperty(global, 'navigator', { value: { userAgent: 'node' }, configurable: true });
global.window = { Worker: global.Worker, WebAssembly, caches: global.caches, ReadableStream,
                  OfflineAudioContext: global.OfflineAudioContext, addEventListener() {} };
console.log = ((log) => (...a) => { if (String(a[0]).startsWith('stt ')) log(...a); })(console.log);
console.warn = () => {};

const stt = require(path.join(__dirname, '..', 'web', 'stt-client.js')).create();
const say = (kind = 'speech') => stt.recognize({ arrayBuffer: async () => kind }, () => false);
const ready = async () => {
  for (let i = 0; i < 500; i++) {
    if (/: on this device/.test(elements.sttStatus && elements.sttStatus.textContent)) return;
    await new Promise((res) => realTimeout(res, 5));
  }
  throw new Error('never ready: ' + elements.sttStatus.textContent);
};
const setHidden = (value) => { document.hidden = value; listeners.visibilitychange(); };
const fell = async (promise, why, hidden = false) =>
  assert.deepStrictEqual(await promise, { location: 'fallback', why, hidden });

(async () => {
  assert.deepStrictEqual(await say(), { location: 'server' });      // still starting: not a fallback
  await ready();
  assert.strictEqual((await say()).location, 'device');
  await fell(say('bad'), 'decode');
  await fell(say('silent'), 'no_speech');
  mode = 'empty';
  await fell(say(), 'no_text');

  mode = 'error';
  await fell(say(), 'worker');
  await fell(say(), 'not_ready');             // the worker is being restarted
  await ready(); mode = 'ok';
  assert.strictEqual((await say()).location, 'device');

  setHidden(true); mode = 'hang';             // screen off
  await fell(say(), 'timeout', true);
  await fell(say(), 'hidden_slow', true);
  setHidden(false); mode = 'ok';
  assert.strictEqual((await say()).location, 'device');

  mode = 'hang';
  const waiting = [say(), say(), say()];
  await fell(say(), 'queue_full');
  await fell(waiting[0], 'timeout');
  await fell(waiting[1], 'not_ready');        // it was queued behind the one that timed out
  await fell(waiting[2], 'not_ready');
  await ready();
  await fell(say(), 'timeout');               // the second failure in a row
  await fell(say(), 'broken');
  console.log('stt fallback ok');
  process.exit(0);
})().catch((e) => { process.stderr.write(String(e && e.stack || e) + '\n'); process.exit(1); });
