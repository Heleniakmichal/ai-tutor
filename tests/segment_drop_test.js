// Node test: what the page does with a segment the device makes nothing of. The real app.js, vad.js, turn.js and
// stt-client.js run together; only the browser is replaced (DOM, microphone, recorder, model worker, server, clock).
// Run by tests/test_device_stt.py or directly: node tests/segment_drop_test.js
const assert = require('assert');
const path = require('path');
const web = (name) => path.join(__dirname, '..', 'web', name);
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise((res) => setImmediate(res)); };

// ---- clock: nothing moves unless advance() says so
let now = 10000, timerId = 0;
const timers = new Map();
global.setTimeout = (fn, ms) => { timers.set(++timerId, { at: now + (ms || 0), fn }); return timerId; };
global.setInterval = (fn, ms) => { timers.set(++timerId, { at: now + ms, fn, every: ms }); return timerId; };
global.clearTimeout = global.clearInterval = (id) => { timers.delete(id); };
Object.defineProperty(global, 'performance', { value: { now: () => now }, configurable: true });
async function advance(ms) {
  for (const end = now + ms; now < end;) {
    now += 10;
    for (const [id, t] of [...timers]) {
      if (!timers.has(id) || t.at > now) continue;
      if (t.every) t.at += t.every; else timers.delete(id);
      t.fn();
    }
    await settle();
  }
}

// ---- DOM
class El {
  constructor(tag) {
    Object.assign(this, { tag, children: [], parentNode: null, className: '', dataset: {}, style: {}, textContent: '',
                          value: '', hidden: false });
    const words = () => this.className.split(' ').filter(Boolean);
    this.classList = {
      contains: (c) => words().includes(c),
      add: (c) => { if (!words().includes(c)) this.className = words().concat(c).join(' '); },
      remove: (c) => { this.className = words().filter((w) => w !== c).join(' '); },
      toggle: (c, on) => { (on === undefined ? !words().includes(c) : on) ? this.classList.add(c) : this.classList.remove(c); }
    };
  }
  appendChild(c) { c.parentNode = this; this.children.push(c); return c; }
  insertBefore(c, before) {
    c.parentNode = this;
    const at = this.children.indexOf(before);
    this.children.splice(at < 0 ? this.children.length : at, 0, c);
    return c;
  }
  removeChild(c) { this.children = this.children.filter((x) => x !== c); return c; }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  replaceChild() {}
  cloneNode() { return new El(this.tag); }
  get firstChild() { return this.children[0] || null; }
  get lastElementChild() { return this.children[this.children.length - 1] || null; }
  querySelector(s) {
    return this.children.find((c) => (s[0] === '.' ? c.classList.contains(s.slice(1)) : c.tag === s)) || null;
  }
  addEventListener() {}
  focus() {}
  getContext(kind) {                    // no WebGL; a 2D canvas that accepts every call
    if (kind !== '2d') return null;
    const any = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => 0 : any()), apply: () => any(), set: () => true });
    return any();
  }
}

// ---- microphone, audio, recorder, model worker
let level = 0;                          // loudness of the fake microphone
class AudioContext {
  constructor() { this.state = 'running'; this.currentTime = 0; this.destination = {}; }
  createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
  createAnalyser() { return { connect() {}, disconnect() {}, getFloatTimeDomainData: (buf) => buf.fill(level) }; }
  createBuffer() { return {}; }
  createBufferSource() { return { connect() {}, start() {}, stop() {}, disconnect() {} }; }
  decodeAudioData() { return Promise.resolve({ duration: 1 }); }
  resume() { return Promise.resolve(); }
  close() {}
}
class MediaRecorder {
  static isTypeSupported() { return true; }
  constructor() { this.state = 'inactive'; this.mimeType = 'audio/webm'; }
  start() { this.state = 'recording'; }
  stop() {
    this.state = 'inactive';
    setImmediate(() => { if (this.ondataavailable) this.ondataavailable({ data: new Blob([new Uint8Array(4000)]) });
                         if (this.onstop) this.onstop(); });
  }
}
const heard = [];                       // what the model returns for the next segments ('' = nothing)
class Worker {
  constructor(url) { if (!/stt-worker/.test(url)) throw new Error('no clock worker here'); }
  postMessage(msg) {
    if (msg.type === 'rate') return;
    const data = msg.type === 'run' ? { type: 'done', text: heard.shift(), ms: 400 } : { type: 'done' };
    setImmediate(() => this.onmessage({ data: Object.assign({ id: msg.id }, data) }));
  }
  terminate() {}
}
class OfflineAudioContext {
  decodeAudioData(bytes, done) {
    const pcm = new Float32Array(32000).map((_, i) => 0.2 * Math.sin(i / 5));
    done({ numberOfChannels: 1, getChannelData: () => pcm });
  }
}

// ---- server
let requests = [], serverText = [], reportFails = false;
async function fetch(url, opts = {}) {
  const json = (d) => ({ ok: true, status: 200, json: async () => d, text: async () => '', arrayBuffer: async () => new ArrayBuffer(8) });
  const headers = opts.headers || {};
  const body = typeof opts.body === 'string' && opts.body ? JSON.parse(opts.body) : null;
  requests.push({ url, headers, body, at: now });
  if (url === '/api/voices') return json({ voices: [], end_timeout_ms: 10000 });
  if (url === '/api/stt') return json({ tag: 't', base: '/', model: 'm', files: [], total_bytes: 1 });
  if (url === '/api/conversation') return { ok: false, status: 404 };
  if (url === '/api/segment-text') {
    if (reportFails && !body.text) throw new Error('offline');
    return json({ text: body.text, dropped: body.text ? '' : 'empty', stt_ms: body.stt_ms });
  }
  if (url === '/api/segment') {
    const text = serverText.shift();
    return json({ text, dropped: text ? '' : 'empty', stt_ms: 400 });
  }
  return json({});
}

// ---- the page
const byId = {};
const $ = (id) => byId[id] || (byId[id] = new El(id));
const head = new El('head');
head.appendChild = (script) => {                        // the page loads stt-client.js this way
  if (script.src === '/stt-client.js') setImmediate(() => { window.TutorStt = require(web('stt-client.js')); script.onload(); });
};
const document = {
  hidden: false, visibilityState: 'visible', head, documentElement: new El('html'), getElementById: $,
  createElement: (tag) => new El(tag), addEventListener() {},
  querySelector: (s) => (s === 'main' ? $('main') : /tutor-stt/.test(s) ? { content: '1' } : null)
};
const stored = { 'alcall.sttTest': JSON.stringify({ tag: 't', ok: true }) };
const localStorage = { getItem: (k) => stored[k] || null, setItem: (k, v) => { stored[k] = v; }, removeItem: (k) => { delete stored[k]; } };
const stream = (() => {
  const track = { enabled: true, muted: false, readyState: 'live', stop() {} };
  return { getAudioTracks: () => [track], getTracks: () => [track] };
})();
const window = { AudioContext, MediaRecorder, Worker, WebAssembly, OfflineAudioContext, ReadableStream,
                 caches: { open: async () => ({ match: async () => true }) }, addEventListener() {}, confirm: () => true,
                 TutorVad: require(web('vad.js')), TutorTurn: require(web('turn.js')), TutorGate: require(web('gate.js')),
                 TutorMic: require(web('mic.js')) };
Object.assign(global, { window, document, localStorage, fetch, AudioContext, MediaRecorder, Worker, OfflineAudioContext,
                        caches: window.caches, history: { state: null }, location: {},
                        requestAnimationFrame: () => 0, cancelAnimationFrame() {} });     // the picture is never drawn
Object.defineProperty(global, 'navigator', { value: { userAgent: 'node', mediaDevices: { getUserMedia: async () => stream } },
                                             configurable: true });
console.log = ((log) => (...a) => { if (String(a[0]).startsWith('segment drop page')) log(...a); })(console.log);
console.warn = () => {};

// ---- what the test does and sees
async function speak(ms, text) {        // one segment: talk for `ms`, then pause long enough to close it
  if (text !== undefined) heard.push(text);
  level = 0.2; await advance(ms);
  level = 0; await advance(1200);
}
const sent = (url) => requests.filter((r) => r.url === url);
const chat = () => $('log').children.map((d) => `${d.className}: ${d.querySelector('.txt').textContent}`);
const turns = () => sent('/api/text-turn').map((r) => r.body);
const drops = () => sent('/api/segment-text').filter((r) => !r.body.text);
async function call() { $('callBtn').onclick(); await settle(); await advance(100); }
async function newCall() {              // a fresh call with an empty screen and log of requests
  $('callBtn').onclick(); await settle();
  $('log').children = []; await call(); requests = [];
}
const strip = (t) => ({ text: t.text, end: t.end, segments: t.segments, dropped: t.dropped });

(async () => {
  $('model').value = 'haiku';
  require(web('app.js'));
  await advance(200);
  await call();

  // A model that returns nothing for everything: every short phrase still reaches the server, nothing is lost
  requests = [];
  for (const text of ['yes I do', 'very much', 'last summer']) { serverText.push(text); await speak(600, ''); }
  assert.strictEqual(sent('/api/segment').length, 3);
  assert.strictEqual(drops().length, 0);
  serverText.push("that's over for now"); await speak(600, '');
  assert.deepStrictEqual(turns().map(strip), [{ text: 'yes I do very much last summer', end: 'phrase', segments: 4, dropped: 0 }]);
  await advance(1000);

  // A short noise in the middle of a turn, dropped on the device and (for comparison) answered dropped=empty by the
  // server: the page does the same with both
  const seen = {};
  for (const how of ['device', 'server']) {
    await newCall();
    reportFails = how === 'device';                     // the log report is lost: nobody may notice
    await speak(3000, 'I went to the park');
    if (how === 'server') serverText.push('');
    await speak(how === 'device' ? 600 : 2500, '');
    const screen = { chat: chat(), hint: $('accHint').textContent };
    assert.strictEqual(sent('/api/segment').length, how === 'server' ? 1 : 0, how);
    assert.strictEqual(drops().length, how === 'device' ? 1 : 0, how);
    if (how === 'device') {
      const r = drops()[0], voiced = +r.headers['X-Seg-Voiced-Ms'];
      // what the number measures: less than the 600 ms of sound (the onset is not counted)
      assert.ok(voiced >= 350 && voiced <= 500, `voiced ${voiced}`);
      assert.deepStrictEqual([r.headers['X-Seg'] !== undefined, r.headers['X-Stt-Why'], r.headers['X-Stt-Hidden'], r.body.text],
                             [true, 'no_text', '0', '']);
    }
    await speak(1500, "that's over for now");
    assert.strictEqual($('notice').textContent, '', how);
    seen[how] = { screen, turn: turns().map(strip), chatAfter: chat() };
    await advance(1000);
  }
  assert.deepStrictEqual(seen.device, seen.server);
  assert.deepStrictEqual(seen.device.turn, [{ text: 'I went to the park', end: 'phrase', segments: 2, dropped: 1 }]);
  reportFails = false;

  // The silence timeout: it runs from the last sound, the dropped one included, and the dropped segment is counted
  await newCall();
  await speak(3000, 'I like reading');
  await speak(600, '');
  const quietSince = now - 1200;
  await advance(8000);
  assert.strictEqual(turns().length, 0);
  await advance(2000);
  assert.deepStrictEqual(turns().map(strip), [{ text: 'I like reading', end: 'timeout', segments: 1, dropped: 1 }]);
  const waited = sent('/api/text-turn')[0].at - quietSince;
  assert.ok(waited >= 9800 && waited <= 10500, `waited ${waited}`);
  await advance(1000);

  // Only a dropped segment: no turn, nothing left on the screen
  await newCall();
  await speak(3000, "hello there that's over for now");
  await advance(1000);
  const before = chat();
  await speak(600, '');
  await advance(12000);
  assert.deepStrictEqual(chat(), before);
  assert.strictEqual(turns().length, 1);
  assert.strictEqual(drops().length, 1);

  // A model that stops returning anything after it has worked: two short phrases are dropped, the next ones are not
  await newCall();
  await speak(3000, 'first of all');
  await speak(600, '');
  await speak(600, '');
  assert.strictEqual(drops().length, 2);
  assert.strictEqual(sent('/api/segment').length, 0);
  for (const text of ['we stayed', 'two nights']) { serverText.push(text); await speak(600, ''); }
  assert.strictEqual(drops().length, 2);
  assert.strictEqual(sent('/api/segment').length, 2);

  // A long sentence the device makes nothing of still goes to the server, with its voiced time
  await newCall();
  await speak(3000, 'and then');
  serverText.push('we went home'); await speak(3000, '');
  assert.strictEqual(drops().length, 0);
  const long = sent('/api/segment')[0].headers;
  assert.strictEqual(long['X-Stt-Why'], 'no_text');
  assert.ok(+long['X-Seg-Voiced-Ms'] >= 2700 && +long['X-Seg-Voiced-Ms'] <= 3000, long['X-Seg-Voiced-Ms']);

  console.log('segment drop page ok');
  process.exit(0);
})().catch((e) => { process.stderr.write(String(e && e.stack || e) + '\n'); process.exit(1); });
