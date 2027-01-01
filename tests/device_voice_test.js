// Node test: "Voice on this device". The real app.js, vad.js, turn.js and device-voice.js run together; only the browser
// is replaced (DOM, microphone, audio output, speech worker, cache, server, clock). Synthesis itself is not run here.
// Run by tests/test_device_voice.py or directly: node tests/device_voice_test.js [directory with the page's files]
const assert = require('assert');
const path = require('path');
const WEB = path.resolve(process.argv[2] || path.join(__dirname, '..', 'web'));
const web = (name) => path.join(WEB, name);
const settle = async () => { for (let i = 0; i < 30; i++) await new Promise((res) => setImmediate(res)); };

// ---- clock: nothing moves unless advance() says so; audio "plays" by it
let now = 10000, timerId = 0;
const timers = new Map();
let sources = [];
global.setTimeout = (fn, ms) => { timers.set(++timerId, { at: now + (ms || 0), fn }); return timerId; };
global.setInterval = (fn, ms) => { timers.set(++timerId, { at: now + ms, fn, every: ms }); return timerId; };
global.clearTimeout = global.clearInterval = (id) => { timers.delete(id); };
Object.defineProperty(global, 'performance', { value: { now: () => now }, configurable: true });
async function advance(ms) {
  await settle();
  for (const end = now + ms; now < end;) {
    now += 10;
    let fired = false;
    for (const [id, t] of [...timers]) {
      if (!timers.has(id) || t.at > now) continue;
      if (t.every) t.at += t.every; else timers.delete(id);
      t.fn(); fired = fired || !t.every;
    }
    for (const s of sources) {
      if (!s.done && !s.stopped && s.at + s.buffer.duration <= now / 1000) { s.done = true; fired = true; if (s.onended) s.onended(); }
    }
    if (fired || now % 250 < 10) await settle();
  }
}

// ---- DOM
class El {
  constructor(tag) {
    Object.assign(this, { tag, children: [], parentNode: null, className: '', dataset: {}, style: {}, textContent: '',
                          value: '', hidden: false, checked: false });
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
  getContext(kind) {
    if (kind !== '2d') return null;
    const any = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => 0 : any()), apply: () => any(), set: () => true });
    return any();
  }
}

// ---- audio: a "file" is two numbers, its length in seconds and a tag that says what it is
const file = (seconds, tag) => new Float64Array([seconds, tag]).buffer;
let level = 0;                          // loudness of the fake microphone
class AudioContext {
  constructor() { this.state = 'running'; this.destination = {}; }
  get currentTime() { return now / 1000; }
  createMediaStreamSource() { return { connect() {} }; }
  createAnalyser() { return { connect() {}, disconnect() {}, getFloatTimeDomainData: (buf) => buf.fill(level) }; }
  createBuffer() { return {}; }
  createBufferSource() {
    const s = { buffer: null, onended: null, at: 0, connect() {}, disconnect() {}, stop() { s.stopped = true; },
                start(t) { s.at = t || 0; if (s.buffer && s.buffer.duration) sources.push(s); } };
    return s;
  }
  decodeAudioData(ab, done) { const v = new Float64Array(ab); done({ duration: v[0] || 0, tag: v[1] }); }
  resume() { return Promise.resolve(); }
  close() {}
}
let recorders = 0;
class MediaRecorder {
  static isTypeSupported() { return true; }
  constructor() { this.state = 'inactive'; this.mimeType = 'audio/webm'; }
  start() { this.state = 'recording'; recorders++; }
  stop() { this.state = 'inactive'; setImmediate(() => { if (this.onstop) this.onstop(); }); }
}

// ---- the speech worker
let device;                             // what the fake device does: set by page()
const TAG = { device: 1000, server: 2000 };
class Worker {
  constructor(url) {
    if (url !== '/tts-test-worker.js') throw new Error('no clock worker here');
    this.dead = false; device.workers.push(this);
  }
  postMessage(m) {
    device.messages.push(m);
    const reply = (ms, data) => setTimeout(() => { if (!this.dead) this.onmessage({ data: Object.assign({ id: m.id }, data) }); }, ms);
    if (m.type === 'load') {
      reply(device.loadMs, device.loadError ? { type: 'error', code: device.loadError } : { type: 'done', load_ms: device.loadMs, threads: m.threads });
    } else if (m.type === 'download') {
      setTimeout(() => { device.cached = true; }, 100); reply(200, { type: 'done' });
    } else if (m.type === 'run') {
      const n = device.messages.filter((x) => x.type === 'run').length;
      const what = device.run(m, n);
      if (what === 'hang') return;
      if (what === 'error') return reply(device.synthMs, { type: 'error', code: 'memory' });
      reply(device.synthMs, { type: 'done', synth_ms: device.synthMs, audio_s: device.audioS, wav: file(device.audioS, TAG.device + n) });
    }
  }
  terminate() { this.dead = true; }
}

// ---- server
let requests = [], streams = [];
function stream(signal) {
  const queue = [], enc = new TextEncoder();
  let wake = null, closed = false;
  const push = (item) => { queue.push(item); if (wake) { wake(); wake = null; } };
  signal.addEventListener('abort', () => { closed = 'aborted'; push(null); });
  return {
    body: { getReader: () => ({ async read() {
      while (!queue.length) await new Promise((res) => { wake = res; });
      const item = queue.shift();
      if (closed === 'aborted') throw new Error('aborted');
      return item === null ? { done: true } : { done: false, value: enc.encode(item) };
    } }) },
    send(...events) { events.forEach((e) => push(JSON.stringify(e) + '\n')); },
    end() { push(null); }
  };
}
async function fetch(url, opts = {}) {
  const json = (d) => ({ ok: true, status: 200, json: async () => d, text: async () => '', arrayBuffer: async () => file(0, 0) });
  const body = typeof opts.body === 'string' && opts.body ? JSON.parse(opts.body) : null;
  requests.push({ url, headers: opts.headers || {}, body });
  if (url === '/api/voices') return json({ voices: [], end_timeout_ms: 10000 });
  if (url === '/api/conversation') return { ok: false, status: 404 };
  if (url === '/api/tts-test') {
    return json({ tag: 't', base: '/tts-test/t/', files: [{ url: '/tts-test/t/model/x', size: 10 }], total_bytes: 442e6,
                  runtime: { wasm: { module: 'lib/a' } }, voice: 'F1', lang: 'en', steps: 8, speed: 0.95 });
  }
  if (url === '/api/context-news' || url === '/api/text-turn') {
    const s = stream(opts.signal); streams.push(s);
    return { ok: true, status: 200, body: s.body };
  }
  if (url === '/api/speak') {
    const tag = TAG.server + requests.filter((r) => r.url === url).length;
    return { ok: true, status: 200, arrayBuffer: async () => file(1, tag) };
  }
  return json({});
}

// ---- the page
let byId, window_;
const $ = (id) => byId[id] || (byId[id] = new El(id));
const stored = {};
async function page(settings, options = {}) {
  timers.clear(); sources = []; requests = []; streams = []; level = 0;
  device = Object.assign({ cached: true, loadMs: 500, synthMs: 2000, audioS: 1, loadError: '', run: () => 'ok', workers: [],
                           messages: [], scripts: [] }, options);
  for (const key of Object.keys(stored)) delete stored[key];
  Object.assign(stored, settings);
  byId = {};
  const head = new El('head');
  head.appendChild = (script) => {
    device.scripts.push(script.src);
    if (script.src === '/device-voice.js') {
      setImmediate(() => { window_.TutorDeviceVoice = require(web('device-voice.js')); script.onload(); });
    }
  };
  const document = {
    hidden: false, visibilityState: 'visible', head, documentElement: new El('html'), getElementById: $,
    createElement: (tag) => new El(tag), addEventListener() {},
    querySelector: (s) => (s === 'main' ? $('main') : /tutor-context/.test(s) ? { content: '1' } : null)
  };
  const localStorage = { getItem: (k) => (k in stored ? stored[k] : null), setItem: (k, v) => { stored[k] = String(v); },
                         removeItem: (k) => { delete stored[k]; } };
  const media = (() => {
    const track = { enabled: true, muted: false, readyState: 'live', stop() {} };
    return { getAudioTracks: () => [track], getTracks: () => [track] };
  })();
  const caches = { has: async () => device.cached, open: async () => ({ match: async () => (device.cached ? {} : undefined) }) };
  window_ = { AudioContext, MediaRecorder, addEventListener() {}, confirm: () => true,
              TutorVad: require(web('vad.js')), TutorTurn: require(web('turn.js')), crossOriginIsolated: true };
  Object.assign(global, { window: window_, document, localStorage, fetch, AudioContext, MediaRecorder, Worker, caches,
                          history: { state: null }, location: {}, requestAnimationFrame: () => 0, cancelAnimationFrame() {} });
  Object.defineProperty(global, 'navigator', { configurable: true,
    value: { userAgent: 'node', hardwareConcurrency: 8, mediaDevices: { getUserMedia: async () => media } } });
  delete require.cache[require.resolve(web('app.js'))];
  require(web('app.js'));
  await advance(100);
}
console.warn = () => {};
const log = console.log;
console.log = () => {};

const ON = { 'alcall.dv': '1' };
const sent = (url) => requests.filter((r) => r.url === url);
const reports = () => sent('/api/device-voice-report').map((r) => r.body);
const replies = () => reports().filter((r) => r.ev === 'reply');
const chat = () => $('log').children.map((d) => d.querySelector('.txt').textContent);
const state = () => $('orb').className.replace('orb ', '');
const played = () => sources.filter((s) => s.buffer.tag).map((s) => s.buffer.tag);
const runs = () => device.messages.filter((m) => m.type === 'run');
async function call() { $('callBtn').onclick(); await advance(800); }
async function ask() { $('newsBtn').onclick(); await advance(20); return streams[streams.length - 1]; }
const transcript = (voice) => Object.assign({ type: 'transcript', text: 'news?', model: 'sonnet', effort: 'default' },
                                            voice ? { voice } : {});
const reply = (seq, text) => ({ type: 'reply', seq, text, spoken: true });
const done = { type: 'done' };
function answer(s, texts) { s.send(transcript('device'), ...texts.map((t, i) => reply(i, t)), done); s.end(); }

const scenarios = {
  async 'switched off: nothing is loaded, asked or sent that was not before'() {
    await page({});
    await call();
    const s = await ask();
    s.send(transcript(), reply(0, 'Hello there.'), { type: 'audio', seq: 0, data: Buffer.from(file(1, 5)).toString('base64') }, done);
    s.end();
    await advance(3000);
    assert.deepStrictEqual(device.scripts.filter((x) => x !== '/stt-client.js'), []);
    assert.deepStrictEqual(Object.keys(sent('/api/context-news')[0].headers).sort(),
                           ['Content-Type', 'X-Effort', 'X-Mode', 'X-Model', 'X-Practice', 'X-Voice']);
    assert.deepStrictEqual(requests.map((r) => r.url).filter((u) => /tts-test|speak|device-voice/.test(u)), []);
    assert.deepStrictEqual(played(), [5]);
    assert.strictEqual(device.workers.length, 0);
    assert.strictEqual(state(), 'listening');
  },

  async 'the reply is spoken here, in order, and the page does not listen in between'() {
    await page(ON, { synthMs: 2000, audioS: 1 });
    await call();
    assert.strictEqual($('dvStatus').textContent, 'Voice: on this device');
    const load = device.messages[0];
    assert.deepStrictEqual([load.type, load.backend, load.threads], ['load', 'wasm', 4]);
    const s = await ask();
    assert.strictEqual(sent('/api/context-news')[0].headers['X-Device-Voice'], '1');
    const before = recorders;
    s.send(transcript('device'), reply(0, 'Well, that is nice,'), reply(1, 'and here is the rest of it.'));
    await advance(100);
    assert.strictEqual(state(), 'thinking');
    assert.strictEqual(runs().length, 1);                     // one at a time
    assert.strictEqual(runs()[0].steps, 5);                   // the default
    await advance(2000);
    assert.strictEqual(state(), 'speaking');
    assert.strictEqual(runs().length, 2);                     // the next is made while the first plays
    s.send(done); s.end();
    level = 0.2;                                              // the tutor's voice in the microphone, all along
    await advance(1500);                                      // between the pieces: nothing plays, the second is not ready
    assert.strictEqual(played().length, 1);
    assert.strictEqual(state(), 'speaking');
    assert.strictEqual(recorders, before);
    level = 0;
    await advance(3000);
    assert.deepStrictEqual(played(), [1001, 1002]);
    assert.strictEqual(state(), 'listening');
    assert.strictEqual(sent('/api/segment').length, 0);
    assert.deepStrictEqual(chat().slice(-1), ['Well, that is nice, and here is the rest of it.']);
    assert.strictEqual(sent('/api/speak').length, 0);
    const r = replies();
    assert.strictEqual(r.length, 1);
    assert.deepStrictEqual([r[0].steps, r[0].pieces, r[0].synth_ms, r[0].audio_ms, r[0].fallback, r[0].interrupted, r[0].cold],
                           [5, 2, [2000, 2000], [1000, 1000], 0, 0, 0]);
    assert(r[0].first_sound_ms >= 2000 && r[0].first_sound_ms < 2200, String(r[0].first_sound_ms));
    // the second piece was ready 2000 ms after the first; the first had played for 1000 ms and had 80 ms of pause
    assert(r[0].gap_ms > 850 && r[0].gap_ms < 1000, String(r[0].gap_ms));
    assert.match($('dvStatus').textContent, /first sound after 2\.\d s/);
    for (const v of Object.values(r[0])) assert(typeof v !== 'string' || v === 'reply');   // numbers only
  },

  async 'the steps can be changed between replies of one call'() {
    await page(ON, { synthMs: 100 });
    await call();
    for (const steps of ['8', '3']) {
      $('dvSteps').value = steps; $('dvSteps').onchange();
      answer(await ask(), ['One sentence here.']);
      await advance(2000);
    }
    assert.deepStrictEqual(runs().map((m) => m.steps), [8, 3]);
    assert.deepStrictEqual(replies().map((r) => r.steps), [8, 3]);
    assert.strictEqual(stored['alcall.dvsteps'], '3');
    assert.strictEqual(device.messages.filter((m) => m.type === 'load').length, 1);
  },

  async 'a server that ignores the header is not spoken twice'() {
    await page(ON);
    await call();
    const s = await ask();
    s.send(transcript(), reply(0, 'Old server.'), { type: 'audio', seq: 0, data: Buffer.from(file(1, 5)).toString('base64') }, done);
    s.end();
    await advance(4000);
    assert.deepStrictEqual(played(), [5]);
    assert.strictEqual(runs().length, 0);
    assert.strictEqual(replies().length, 0);
    assert.strictEqual(state(), 'listening');
  },

  async 'synthesis fails: the rest of the reply and of the call is in the server voice'() {
    await page(ON, { synthMs: 300, run: (m, n) => (n === 2 ? 'error' : 'ok') });
    await call();
    answer(await ask(), ['First sentence.', 'Second sentence.', 'Third sentence.']);
    await advance(6000);
    assert.deepStrictEqual(played(), [1001, 2001, 2002]);
    assert.deepStrictEqual(sent('/api/speak').map((r) => r.body.text), ['Second sentence.', 'Third sentence.']);
    assert.strictEqual(state(), 'listening');
    assert(chat().some((t) => /server voice is used for the rest of this call/.test(t)));
    assert.match($('dvStatus').textContent, /on the server \(not enough memory\)/);
    assert.deepStrictEqual([replies()[0].fallback, replies()[0].pieces], [1, 3]);
    assert.deepStrictEqual(reports().filter((r) => r.ev === 'error'), [{ ev: 'error', stage: 'synth', code: 'memory' }]);
    assert(device.workers.every((w) => w.dead));
    await ask();
    assert.strictEqual(sent('/api/context-news')[1].headers['X-Device-Voice'], undefined);
    // the next call tries again
    $('callBtn').onclick(); await advance(100); await call();
    await ask();
    assert.strictEqual(sent('/api/context-news')[2].headers['X-Device-Voice'], '1');
  },

  async 'synthesis hangs: the server voice takes over, the call is not stuck'() {
    await page(ON, { run: () => 'hang' });
    await call();
    answer(await ask(), ['A sentence that never comes.']);
    await advance(29000);
    assert.strictEqual(state(), 'thinking');
    await advance(3000);
    assert.deepStrictEqual(played(), [2001]);
    assert.strictEqual(state(), 'listening');
    assert.strictEqual(reports().filter((r) => r.ev === 'error')[0].code, 'timeout');
  },

  async 'the model cannot load: the server voice, shown'() {
    await page(ON, { loadError: 'memory' });
    await call();
    assert.match($('dvStatus').textContent, /on the server \(not enough memory\)/);
    await ask();
    assert.strictEqual(sent('/api/context-news')[0].headers['X-Device-Voice'], undefined);
  },

  async 'the model fails to load after the turn was sent as text only: still spoken'() {
    await page(ON, { loadMs: 5000, loadError: 'model_load' });
    await call();
    answer(await ask(), ['Said before the model was ready.']);
    assert.strictEqual(sent('/api/context-news')[0].headers['X-Device-Voice'], '1');
    await advance(8000);
    assert.deepStrictEqual(played(), [2001]);
    assert.strictEqual(state(), 'listening');
    assert.strictEqual(replies()[0].cold, 1);
  },

  async 'interrupt, hang-up and mute'() {
    await page(Object.assign({ 'alcall.barge': '1' }, ON), { synthMs: 1000, audioS: 5 });
    await call();
    answer(await ask(), ['The first one.', 'The second one.', 'The third one.']);
    await advance(1500);
    assert.strictEqual(state(), 'speaking');
    $('muteBtn').onclick(); await advance(100); $('muteBtn').onclick(); await advance(100);     // playback goes on
    assert.strictEqual(state(), 'speaking');
    level = 0.5; await advance(600); level = 0;                 // barge-in
    assert.strictEqual(state(), 'hearing');
    assert(sources.every((s) => s.stopped || s.done));
    assert.deepStrictEqual(replies().map((r) => [r.interrupted, r.pieces]), [[1, 2]]);
    await advance(8000);
    assert.strictEqual(played().length, 2);                   // nothing of that reply comes later
    assert.strictEqual(sent('/api/speak').length, 0);

    // hang-up while a sentence is being made; the next call's first reply does not wait for or play the old one
    await page(ON, { synthMs: 3000 });
    await call();
    answer(await ask(), ['Never heard.', 'Nor this.']);
    await advance(500);
    $('callBtn').onclick(); await advance(10000);
    assert.strictEqual(played().length, 0);
    assert.strictEqual(runs().length, 1);
    assert(device.workers.every((w) => w.dead), 'the model is freed at hang-up');
    assert.deepStrictEqual(replies().map((r) => [r.interrupted, r.pieces]), [[1, 0]]);
    assert.strictEqual(state(), 'idle');
    assert.strictEqual(stored['alcall.dvBusy'], undefined);
    await call();
    answer(await ask(), ['Heard.']);
    await advance(6000);
    assert.strictEqual(played().length, 1);
    assert.strictEqual(state(), 'listening');
  },

  async 'new conversation while a reply is being spoken'() {
    await page(ON, { synthMs: 1000, audioS: 4 });
    await call();
    answer(await ask(), ['One.', 'Two.']);
    await advance(1500);
    $('resetBtn').onclick(); await advance(6000);
    assert.strictEqual(played().length, 1);
    assert.strictEqual(state(), 'listening');
    assert.strictEqual(replies()[0].interrupted, 1);
  },

  async 'files missing: said, offered, downloaded, then used'() {
    await page(ON, { cached: false });
    await call();
    assert.strictEqual($('dvGet').hidden, false);
    assert.strictEqual($('dvGet').textContent, 'Download about 442 MB');
    assert.strictEqual($('dvNote').hidden, false);
    assert.strictEqual(device.workers.length, 0);             // nothing is downloaded without a tap
    await ask();
    assert.strictEqual(sent('/api/context-news')[0].headers['X-Device-Voice'], undefined);
    streams[0].end(); await advance(500);
    $('dvGet').onclick(); await advance(2000);
    assert.strictEqual($('dvStatus').textContent, 'Voice: on this device');
    assert.strictEqual($('dvGet').hidden, true);
    assert.deepStrictEqual(device.messages.map((m) => m.type), ['download', 'load']);
    await ask();
    assert.strictEqual(sent('/api/context-news')[1].headers['X-Device-Voice'], '1');
    // deleted on the speed test page: the next call says so instead of failing
    $('callBtn').onclick(); await advance(100); device.cached = false; await call();
    assert.strictEqual($('dvGet').hidden, false);
  },

  async 'switched on during a call, and off again'() {
    await page({});
    await call();
    assert.strictEqual($('dvBox').hidden, false);             // (the fake page starts with every element shown)
    $('dvOn').checked = true; $('dvOn').onchange(); await advance(1500);
    assert.strictEqual($('dvStatus').textContent, 'Voice: on this device');
    $('dvOn').checked = false; $('dvOn').onchange(); await advance(100);
    assert.strictEqual($('dvBox').hidden, true);
    assert(device.workers.every((w) => w.dead));
    await ask();
    assert.strictEqual(sent('/api/context-news')[0].headers['X-Device-Voice'], undefined);
  },

  async 'the page died while the model ran: switched off, and said'() {
    await page(Object.assign({ 'alcall.dvBusy': 'synth' }, ON));
    assert.strictEqual($('dvOn').checked, false);
    assert.strictEqual(stored['alcall.dv'], '0');
    assert.deepStrictEqual(reports(), [{ ev: 'error', stage: 'synth', code: 'page_died' }]);
    assert(chat().some((t) => /switched off/.test(t)));
    await call();
    assert.strictEqual(device.workers.length, 0);
  },

  async 'the timeouts and pauses'() {
    const dv = require(web('device-voice.js'));
    assert.strictEqual(dv.synthTimeoutMs('short'), 30000);
    assert.strictEqual(dv.synthTimeoutMs('x'.repeat(200)), 60000);
    assert.deepStrictEqual([2, 5, 6, 8, 32].map(dv.threadsFor), [1, 3, 3, 4, 4]);
    assert.deepStrictEqual(['Yes.', 'Why?', 'Well,'].map(dv.tailSeconds), [0.22, 0.22, 0.08]);
  }
};

(async () => {
  const only = process.argv[3];
  let failed = 0;
  for (const [name, run] of Object.entries(scenarios)) {
    if (only && !name.startsWith(only)) continue;
    try { await run(); log('ok   ' + name); } catch (e) { failed++; log('FAIL ' + name + '\n' + e.stack); }
  }
  process.exit(failed ? 1 : 0);
})();
