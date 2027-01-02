// Node test: speech synthesis on the device, and the gate (no call until speech is set up). The real app.js, gate.js,
// vad.js, turn.js and device-voice.js run together (in some scenarios the real stt-client.js too); only the browser is replaced (DOM, microphone, audio output, the model workers,
// cache, locks, server, clock). Synthesis itself is not run here.
// Run by tests/test_device_voice.py or directly: node tests/device_voice_test.js [directory with the page's files] [name]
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
  removeAttribute(k) { delete this[k]; }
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
  createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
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
  stop() {
    this.state = 'inactive';
    setImmediate(() => { if (this.ondataavailable) this.ondataavailable({ data: new Blob([new Uint8Array(4000)]) });
                         if (this.onstop) this.onstop(); });
  }
}
class OfflineAudioContext {             // what the recognition client decodes a segment with
  decodeAudioData(bytes, done) {
    const pcm = new Float32Array(32000).map((_, i) => 0.2 * Math.sin(i / 5));
    done({ numberOfChannels: 1, getChannelData: () => pcm });
  }
}

// ---- the model workers (synthesis; in one scenario recognition too)
let device;                             // what the fake device does: set by page()
const TAG = { device: 1000, server: 2000 };
class Worker {
  constructor(url) {
    if (url !== '/tts-test-worker.js' && url !== '/stt-worker.js') throw new Error('no clock worker here');
    this.stt = url === '/stt-worker.js';
    this.dead = false;
    if (!this.stt) device.workers.push(this);
  }
  postMessage(m) {
    const reply = (ms, data) => setTimeout(() => { if (!this.dead) this.onmessage({ data: Object.assign({ id: m.id }, data) }); }, ms);
    if (this.stt) {
      if (m.type === 'download') {
        device.sttDownloads++;
        if (device.sttDownloadError) return reply(1000, { type: 'error', message: device.sttDownloadError });
        reply(device.sttDownloadMs / 2, { type: 'progress', loaded: 70e6 });
        setTimeout(() => { if (!this.dead) m.files.forEach((f) => device.cache.add(f.url)); }, device.sttDownloadMs - 10);
        return reply(device.sttDownloadMs, { type: 'done' });
      }
      if (m.type === 'load' && device.sttLoad === 'hang') return;
      if (m.type !== 'run') return reply(100, { type: 'done' });
      const next = device.heard.shift() || { text: 'hello' };
      return reply(100, next.error ? { type: 'error', message: next.error } : { type: 'done', text: next.text, ms: 400 });
    }
    device.messages.push(m);
    if (m.type === 'load') {
      if (device.loadHang) return;
      reply(device.loadMs, device.loadError ? { type: 'error', code: device.loadError } : { type: 'done', load_ms: device.loadMs, threads: m.threads });
    } else if (m.type === 'style') {
      reply(device.styleMs, device.styleError ? { type: 'error', code: 'download' } : { type: 'done' });
    } else if (m.type === 'download') {
      if (device.downloadStall) return;
      if (device.downloadError) return reply(device.downloadMs / 2, { type: 'error', code: device.downloadError });
      const total = m.files.reduce((a, f) => a + f.size, 0);
      reply(device.downloadMs / 2, { type: 'progress', loaded: total / 2 });
      setTimeout(() => { if (!this.dead) m.files.forEach((f) => device.cache.add(f.url)); }, device.downloadMs - 10);
      reply(device.downloadMs, { type: 'done' });
    } else if (m.type === 'run') {
      const what = device.run(m, runs().length);
      if (what === 'hang') return;
      if (what !== 'ok') return reply(device.synthMs, { type: 'error', code: what });
      reply(device.synthMs, { type: 'done', synth_ms: device.synthMs, audio_s: device.audioS, wav: file(device.audioS, TAG.device + runs().length) });
    }
  }
  terminate() { this.dead = true; }
}

// ---- server
const BASE = '/tts-test/t/';
const INFO = {
  tag: 't', base: BASE, lang: 'en', speed: 0.95, runtime: { module: 'lib/a.mjs', mjs: 'lib/b.mjs', wasm: 'lib/c.wasm' },
  files: [{ url: BASE + 'lib/c.wasm', size: 15e6 }, { url: BASE + 'model/m.onnx', size: 398e6 }],
  voices: { F1: { url: BASE + 'model/voice_styles/F1.json', size: 3e5 }, M1: { url: BASE + 'model/voice_styles/M1.json?v=1', size: 3e5 } }
};
const VOICES = [{ id: 'supertonic:F1', label: 'Woman 1' }, { id: 'supertonic:M1', label: 'Man 1' }, { id: 'piper:alba', label: 'Alba' }];
let requests = [], streams = [];
const everyReport = [];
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
  const fail = device.fail[url];
  if (fail === 'network') throw new TypeError('Failed to fetch');
  if (fail === 'hang') return new Promise((res, rej) => { opts.signal.addEventListener('abort', () => rej(new Error('aborted'))); });
  if (fail) return { ok: false, status: fail, json: async () => ({}), text: async () => '' };
  if (url === '/api/voices') return json({ voices: VOICES, default: 'supertonic:F1', end_timeout_ms: 10000 });
  if (url === '/api/conversation') return { ok: false, status: 404 };
  if (url === '/api/device-voice') return json(INFO);
  if (url === '/api/stt') return json({ tag: 't', base: '/', model: 'm', files: [STT_FILE], total_bytes: STT_FILE.size });
  if (url === '/api/device-voice-report') everyReport.push(body);
  if (url === '/api/segment-text') return json({ text: body.text, dropped: body.text ? '' : 'empty', stt_ms: body.stt_ms });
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
let byId, window_, document_, listeners, stt_;
const $ = (id) => byId[id] || (byId[id] = new El(id));
const stored = {};
const ALL = () => INFO.files.concat(INFO.voices.F1).map((f) => f.url);
const STT_FILE = { url: '/stt/t/model.onnx', size: 143e6 };
/* o: stored (localStorage), cached (false = no voice files), sttCached (false = no recognition files), tts (false = the
 * server does not offer it), stt ('fake': the test sets the phases; 'real': stt-client.js), locked (another tab holds the
 * model), brokenScripts ({url: 'error' | 'hang'}), isolated (false), quota (bytes free), storage ('broken') + the device */
async function page(o = {}) {
  timers.clear(); sources = []; requests = []; streams = []; level = 0; recorders = 0; listeners = {}; stt_ = null;
  device = Object.assign({ loadMs: 500, synthMs: 2000, audioS: 1, styleMs: 200, downloadMs: 6000, loadError: '',
                           run: () => 'ok', workers: [], messages: [], scripts: [], heard: [], fail: {}, mics: 0, reloads: 0,
                           sttDownloads: 0, sttDownloadMs: 4000, wake: [] }, o);
  device.fail = Object.assign({}, o.fail);
  device.cache = new Set((o.cached === false ? [] : ALL()).concat(o.sttCached === false ? [] : STT_FILE.url));
  for (const key of Object.keys(stored)) delete stored[key];
  Object.assign(stored, o.stored);
  byId = {};
  const head = new El('head');
  head.appendChild = (script) => {
    device.scripts.push(script.src);
    setImmediate(() => {
      const broken = (o.brokenScripts || {})[script.src];
      if (broken === 'hang') return;
      if (broken === 'error') return script.onerror();
      if (script.src === '/device-voice.js') window_.TutorDeviceVoice = require(web('device-voice.js'));
      else if (script.src === '/stt-client.js' && o.stt === 'real') window_.TutorStt = require(web('stt-client.js'));
      else if (script.src === '/stt-client.js') {
        window_.TutorStt = { create: (options) => {
          let phase = 'starting';
          stt_ = { onPhase: (next) => { phase = next; options.onPhase(next); } };
          return { setInCall() {}, recognize: async () => ({ location: 'server' }),
                   part: () => ({ state: phase, why: 'why', loaded: 0, total: 0, act: () => {} }) };
        } };
      }
      script.onload();
    });
  };
  const on = (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); };
  document_ = {
    hidden: !!o.hidden, visibilityState: 'visible', head, documentElement: new El('html'), getElementById: $,
    createElement: (tag) => new El(tag), addEventListener: on,
    querySelector: (s) => (s === 'main' ? $('main') : /tutor-context/.test(s) ? { content: '1' }
      : /tutor-tts/.test(s) ? { content: o.tts === false ? '0' : '1' } : /tutor-stt/.test(s) ? { content: o.stt ? '1' : '0' } : null)
  };
  const localStorage = { getItem: (k) => (k in stored ? stored[k] : null), setItem: (k, v) => { stored[k] = String(v); },
                         removeItem: (k) => { delete stored[k]; } };
  const media = (() => {
    const track = { enabled: true, muted: false, readyState: 'live', stop() {} };
    return { getAudioTracks: () => [track], getTracks: () => [track] };
  })();
  const wakeLock = { async request() {
    const lock = { released: false, release() { lock.released = true; device.wake.push('off'); } };
    device.wake.push('on');
    return lock;
  } };
  const has = (url) => device.cache.has(url) || undefined;
  const caches = { has: async () => device.cache.size > 0,
                   open: async () => {
                     if (device.storage === 'broken') throw new Error('SecurityError');
                     if (device.storage === 'hang') return new Promise(() => {});
                     return { match: async (url) => has(url) };
                   } };
  const held = device.held = new Set(o.locked ? ['ai-tutor-voice'] : []);
  const locks = { async request(name, options, work) {
    if (held.has(name)) return work(null);
    held.add(name);
    try { return await work({}); } finally { held.delete(name); }
  } };
  window_ = { AudioContext, MediaRecorder, Worker, WebAssembly, TransformStream, OfflineAudioContext, ReadableStream, caches,
              crossOriginIsolated: o.isolated !== false, addEventListener: on, confirm: () => true,
              TutorVad: require(web('vad.js')), TutorTurn: require(web('turn.js')), TutorGate: require(web('gate.js')),
              TutorMic: require(web('mic.js')) };
  Object.assign(global, { window: window_, document: document_, localStorage, fetch, AudioContext, MediaRecorder, Worker,
                          OfflineAudioContext, caches, history: { state: null }, location: { reload: () => { device.reloads++; } },
                          requestAnimationFrame: () => 0, cancelAnimationFrame() {} });
  Object.defineProperty(global, 'navigator', { configurable: true,
    value: { userAgent: 'node', hardwareConcurrency: 8, locks, wakeLock,
             storage: { estimate: async () => ({ quota: device.quota === undefined ? 5e9 : device.quota, usage: 0 }) },
             mediaDevices: { getUserMedia: async () => { device.mics++; return media; } } } });
  delete require.cache[require.resolve(web('app.js'))];
  require(web('app.js'));
  await advance(1200);
}
console.warn = () => {};
const log = console.log;
console.log = () => {};

const sent = (url) => requests.filter((r) => r.url === url);
const reports = (ev) => sent('/api/device-voice-report').map((r) => r.body).filter((r) => !ev || r.ev === ev);
const chat = () => $('log').children.map((d) => d.querySelector('.txt').textContent);
const state = () => $('orb').className.replace('orb ', '');
const status = () => $('dvStatus').textContent;
const button = () => ($('dvButton').hidden ? '' : $('dvButton').textContent);
const played = () => sources.filter((s) => s.buffer.tag).map((s) => s.buffer.tag);
const messages = (type) => device.messages.filter((m) => m.type === type);
const runs = () => messages('run');
const turns = () => sent('/api/context-news');
const onDevice = () => turns()[turns().length - 1].headers['X-Device-Voice'] === '1';
const saved = (key) => JSON.parse(stored['alcall.' + key] || 'null');
async function call() { $('callBtn').onclick(); await advance(800); }
async function hangUp() { $('callBtn').onclick(); await advance(200); }
async function ask() { $('newsBtn').onclick(); await advance(20); return streams[streams.length - 1]; }
const transcript = (voice) => Object.assign({ type: 'transcript', text: 'news?', model: 'sonnet', effort: 'default' },
                                            voice ? { voice } : {});
const reply = (seq, text) => ({ type: 'reply', seq, text, spoken: true });
const audio = (seq) => ({ type: 'audio', seq, data: Buffer.from(file(1, 5)).toString('base64') });
const done = { type: 'done' };
/* one turn, answered as the server would: text only when asked for, else with its own audio */
async function turn(texts = ['One sentence here.'], wait = 8000) {
  const s = await ask();
  if (onDevice()) s.send(transcript('device'), ...texts.map((t, i) => reply(i, t)), done);
  else s.send(transcript(), reply(0, texts.join(' ')), audio(0), done);
  s.end();
  await advance(wait);
  assert.strictEqual(state(), 'listening');
}
const SEEN = { 'alcall.dvSeen': 't' };
const canTalk = () => !$('callBtn').disabled;
const gate = () => ($('gateBox').hidden ? '' : $('gateStage').textContent);
const gateButton = () => ($('gateBox').hidden || $('gateButton').hidden ? '' : $('gateButton').textContent);
async function tap(ms = 1000) { $('gateButton').onclick(); await advance(ms); }
/* the button does nothing while it is locked: no microphone, no call, no turn */
async function cannotTalk() {
  assert.strictEqual(canTalk(), false, 'the call button is off');
  assert($('gateBox').hidden === false, 'the page says why');
  assert(document_.documentElement.classList.contains('setting-up'));
  const sentTurns = () => requests.filter((r) => /text-turn|segment|context-news/.test(r.url)).length;
  const before = [device.mics, sentTurns()];
  await call();
  assert.deepStrictEqual([device.mics, sentTurns()], before);
  assert.strictEqual(state(), 'idle');
}
function unlocked() {
  assert.strictEqual(gate(), '');
  assert.strictEqual(canTalk(), true);
  assert(!document_.documentElement.classList.contains('setting-up'));
  assert.strictEqual($('stateText').textContent, 'Ready');
}
const record = (fields) => JSON.stringify(Object.assign({ tag: 't' }, fields));

const scenarios = {
  async 'a server that does not offer it: nothing is loaded, asked or sent'() {
    await page({ tts: false });
    await call();
    await turn();
    await hangUp();
    assert.deepStrictEqual(device.scripts, []);
    assert.deepStrictEqual(Object.keys(turns()[0].headers).sort(),
                           ['Content-Type', 'X-Effort', 'X-Mode', 'X-Model', 'X-Practice', 'X-Voice']);
    assert.deepStrictEqual(requests.map((r) => r.url).filter((u) => /speak|device-voice/.test(u)), []);
    assert.deepStrictEqual(played(), [5]);
    assert.strictEqual(device.workers.length, 0);
  },

  async 'by default, with the files already there: no tap, loaded with the page, spoken in order without listening'() {
    await page({ audioS: 1, synthMs: 2000 });       // nothing stored at all: files from the speed test page
    assert.strictEqual(status(), 'Voice: on this device');
    assert.strictEqual(button(), '');
    assert.strictEqual(messages('download').length, 0);
    const load = messages('load')[0];
    assert.deepStrictEqual([load.backend, load.threads, load.voice, load.styleUrl], ['wasm', 4, 'F1', INFO.voices.F1.url]);
    await call();
    const s = await ask();
    assert(onDevice());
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
    assert.strictEqual(state(), 'speaking');
    assert.strictEqual(recorders, before);
    level = 0;
    await advance(3000);
    assert.deepStrictEqual(played(), [1001, 1002]);
    assert.strictEqual(state(), 'listening');
    assert.deepStrictEqual(chat().slice(-1), ['Well, that is nice, and here is the rest of it.']);
    assert.strictEqual(sent('/api/speak').length, 0);
    const r = reports('reply')[0];
    assert.deepStrictEqual([r.steps, r.pieces, r.synth_ms, r.audio_ms, r.fallback, r.interrupted, r.cold],
                           [5, 2, [2000, 2000], [1000, 1000], 0, 0, 1]);
    assert(r.first_sound_ms >= 2000 && r.first_sound_ms < 2200, String(r.first_sound_ms));
    assert(r.gap_ms > 850 && r.gap_ms < 1000, String(r.gap_ms));
    assert.match(status(), /first sound after 2\.\d s/);
    await hangUp();
    assert.deepStrictEqual(reports('call'), [{ ev: 'call', path: 'device', device_replies: 1, server_replies: 0,
                                               mixed_replies: 0, steps: 5 }]);
    assert(!device.workers[0].dead, 'the model stays for the next call, like recognition');
  },

  async 'first visit after the sign-in notice: locked with one progress, then the call opens and the device speaks'() {
    await page({ cached: false, sttCached: false, stored: SEEN, stt: 'real', downloadMs: 9000 });
    assert.match(gate(), /^Downloading speech recognition · \d+ of 556 MB$/);
    assert.strictEqual($('gateTitle').textContent, 'Setting up speech on this device');
    assert.strictEqual($('gateHint').hidden, false);
    assert.strictEqual($('stateText').textContent, 'Setting up…');
    assert.strictEqual(gateButton(), '');
    await cannotTalk();
    assert.deepStrictEqual(device.wake, ['on'], 'the screen stays on');
    await advance(4000);
    assert.match(gate(), /^Testing this device · 143 of 556 MB$/);
    await cannotTalk();
    await advance(7000);
    assert.match(gate(), /^Downloading the tutor’s voice · \d+ of 556 MB$/);
    assert.strictEqual($('gateBar').max, 556.3e6);
    assert($('gateBar').value > 143e6);
    assert.strictEqual($('dvNote').hidden, false, 'size and licence stay visible');
    await cannotTalk();
    await advance(9000);
    unlocked();
    assert.deepStrictEqual(device.wake, ['on', 'off']);
    assert.deepStrictEqual(messages('download')[0].files.map((f) => f.url), ALL());
    assert.strictEqual(messages('rate').length, 0);
    await call();
    await turn();
    assert(onDevice(), 'the first reply is already on the device');
    await hangUp();
    assert.deepStrictEqual([reports('call')[0].path, reports('call')[0].why], ['device', undefined]);
    assert.strictEqual(sent('/api/speak').length, 0);
  },

  async 'a later visit: the models only load, and the call opens when both have'() {
    await page({ stored: { 'alcall.sttTest': record({ ok: true }) }, stt: 'real', loadMs: 5000 });
    assert.strictEqual(gate(), 'Loading the tutor’s voice…', 'no amount when nothing is downloaded');
    await cannotTalk();
    await advance(5000);
    unlocked();
    assert.strictEqual(messages('download').length, 0);
    assert.strictEqual(device.sttDownloads, 0);
  },
  async 'never announced on this device: size and licence first, nothing until Continue, no call before'() {
    await page({ cached: false });
    assert.strictEqual($('gateTitle').textContent, 'One download before you can talk');
    assert.strictEqual(gateButton(), 'Continue');
    assert.strictEqual($('dvNote').hidden, false);
    assert.strictEqual(String($('dvSize').textContent), '413');
    assert.strictEqual($('dvLicence').href, BASE + 'model/LICENSE');
    await cannotTalk();
    assert.strictEqual(device.messages.length, 0);
    assert.notStrictEqual(device.wake.slice(-1)[0], 'on', 'the screen may sleep while a tap is awaited');
    await tap(8000);
    unlocked();
    assert.strictEqual(status(), 'Voice: on this device');
    assert.strictEqual(stored['alcall.dvSeen'], 't');
  },
  async 'synthesis waits for recognition, and gives way while recognition is set up again'() {
    await page({ stt: 'fake' });
    assert.match(status(), /after speech recognition/);
    assert.strictEqual(device.workers.length, 0);
    for (const phase of ['loading', 'testing', 'waiting', 'error']) { stt_.onPhase(phase); await cannotTalk(); }
    await advance(500);
    assert.strictEqual(device.workers.length, 0);
    stt_.onPhase('ready'); await advance(1000);
    assert.strictEqual(status(), 'Voice: on this device');
    stt_.onPhase('loading'); await advance(100);
    assert(device.workers[0].dead, 'no second model beside a loading one');
    stt_.onPhase('ready'); await advance(1000);
    assert.strictEqual(messages('load').length, 2);

    device.synthMs = 3000;                                    // ... also in the middle of a reply
    await call();
    const s = await ask();
    s.send(transcript('device'), reply(0, 'First.'), reply(1, 'Second.'), done); s.end();
    await advance(500);
    stt_.onPhase('loading'); await advance(8000);
    assert.deepStrictEqual(played(), [2001, 2002]);           // the server finishes the reply
    assert.strictEqual(state(), 'listening');
    await hangUp();
    assert.deepStrictEqual([reports('call')[0].path, reports('call')[0].why], ['server', 'waiting']);
    assert.strictEqual(reports('error').length, 0, 'dropping the model on purpose is not a failure');
    assert.strictEqual(stored['alcall.dvOff'], undefined);
  },

  async 'a device too weak for recognition is not asked to synthesise, and downloads nothing'() {
    await page({ stt: 'fake', cached: false, stored: SEEN });
    stt_.onPhase('failed'); await advance(1000);
    assert.match(status(), /too weak/);
    assert.strictEqual(device.messages.length, 0);
    await call(); await turn(); await hangUp();
    assert.deepStrictEqual([reports('call')[0].path, reports('call')[0].why], ['server', 'weak']);
  },

  async 'recognition runs out of memory beside the voice: the voice goes, recognition stays on the device'() {
    await page({ stt: 'real', stored: { 'alcall.sttTest': record({ ok: true }) } });
    await advance(1000);
    assert.strictEqual($('sttStatus').textContent, 'Speech recognition: on this device');
    assert.strictEqual(status(), 'Voice: on this device');
    await call();
    device.heard.push({ error: 'RangeError: Out of memory' });
    level = 0.2; await advance(900); level = 0; await advance(2000);
    assert.match(status(), /on the server \(not enough memory\)/);
    assert.strictEqual($('sttStatus').textContent, 'Speech recognition: on this device');
    assert.strictEqual(saved('dvOff').why, 'memory');
    assert.strictEqual(saved('sttTest').ok, true);
    assert(device.workers.every((w) => w.dead));
    level = 0.2; await advance(900); level = 0; await advance(2000);
    assert.strictEqual(sent('/api/segment-text').length, 1, 'the next part is recognised here again');
    assert.strictEqual(sent('/api/segment').length, 1);       // only the part that failed went to the server
  },

  async 'the model does not fit: remembered, shown, and a way to try again'() {
    await page({ loadError: 'memory' });
    assert.match(status(), /on the server \(not enough memory\)/);
    assert.strictEqual(button(), 'Try this device again');
    assert.deepStrictEqual(reports().map((r) => [r.ev, r.stage, r.code]), [['error', 'load', 'memory'], ['off', undefined, 'memory']]);
    const kept = Object.assign({}, stored);
    await page({ stored: kept });
    assert.strictEqual(device.workers.length, 0, 'not loaded again on the next visit');
    await call(); await turn(); await hangUp();
    assert.deepStrictEqual([reports('call')[0].path, reports('call')[0].why], ['server', 'memory']);
    await $('dvButton').onclick(); await advance(1000);
    assert.strictEqual(status(), 'Voice: on this device');
    assert.strictEqual(stored['alcall.dvOff'], undefined);
  },

  async 'a load that fails for the network: locked with a button, not held against the device, no server voice'() {
    await page({ loadError: 'runtime' });
    assert.strictEqual(gate(), 'Speech synthesis: its program did not load.');
    assert.strictEqual($('gateTitle').textContent, 'You cannot talk yet');
    assert.strictEqual(gateButton(), 'Try again');
    await cannotTalk();
    assert.strictEqual(stored['alcall.dvOff'], undefined);
    device.loadError = '';
    await tap();
    unlocked();
    assert.strictEqual(status(), 'Voice: on this device');
  },

  async 'a download cut off: an error with a button, never the server; the retry finishes it'() {
    await page({ cached: false, stored: SEEN, downloadError: 'download' });
    assert.match(gate(), /Downloading the tutor’s voice/);
    await advance(5000);
    assert.strictEqual(gate(), 'Speech synthesis: the download failed.');
    assert.strictEqual(gateButton(), 'Try again');
    await cannotTalk();
    assert.strictEqual(stored['alcall.dvOff'], undefined);
    assert.deepStrictEqual(reports('error'), [{ ev: 'error', stage: 'download', code: 'download' }]);
    await tap(8000);                                          // still cut: the same again
    assert.strictEqual(gate(), 'Speech synthesis: the download failed.');
    device.downloadError = '';
    await tap(8000);
    unlocked();
  },

  async 'a download that stops moving times out; one broken with the phone put away starts again when looked at'() {
    await page({ cached: false, stored: SEEN, downloadStall: true });
    await advance(80000);
    assert.match(gate(), /Downloading/);
    await advance(15000);
    assert.strictEqual(gate(), 'Speech synthesis: the download failed.');

    await page({ cached: false, stored: SEEN, downloadError: 'download' });
    document_.hidden = true; listeners.visibilitychange.forEach((fn) => fn({}));
    await advance(5000);
    await cannotTalk();
    device.downloadError = '';
    document_.hidden = false; listeners.visibilitychange.forEach((fn) => fn({}));
    await advance(8000);
    unlocked();
  },

  async 'the recognition download is cut off, or its server cannot be reached: a button, never the server'() {
    await page({ stt: 'real', sttCached: false, sttDownloadError: 'the connection was cut off' });
    await advance(2000);
    assert.strictEqual(gate(), 'Speech recognition: the download failed.');
    assert.strictEqual(gateButton(), 'Try again');
    await cannotTalk();
    assert.strictEqual(device.workers.length, 0, 'the voice waits');
    device.sttDownloadError = '';
    await tap(13000);
    unlocked();
    assert.strictEqual(device.sttDownloads, 2);

    for (const [fail, why, label] of [['network', 'the server could not be reached', 'Try again'],
                                      [502, 'the server could not be reached', 'Try again'],
                                      ['hang', 'the server could not be reached', 'Try again'],
                                      [401, 'sign in again', 'Sign in again']]) {
      await page({ stt: 'real', fail: { '/api/stt': fail }, stored: { 'alcall.sttTest': record({ ok: true }) } });
      await advance(fail === 'hang' ? 22000 : 1000);
      assert.strictEqual(gate(), `Speech recognition: ${why}.`, String(fail));
      assert.strictEqual(gateButton(), label);
      await cannotTalk();
      delete device.fail['/api/stt'];
      await tap(2000);
      if (fail === 401) assert.strictEqual(device.reloads, 1); else unlocked();
    }
  },

  async 'the voice files cannot be asked for, or the voice list does not arrive: a button, never the server'() {
    for (const [fail, why, label] of [['network', 'the server could not be reached', 'Try again'],
                                      [500, 'the server could not be reached', 'Try again'],
                                      ['hang', 'the server could not be reached', 'Try again'],
                                      [401, 'sign in again', 'Sign in again']]) {
      await page({ fail: { '/api/device-voice': fail } });
      await advance(fail === 'hang' ? 22000 : 100);
      assert.strictEqual(gate(), `Speech synthesis: ${why}.`, String(fail));
      assert.strictEqual(gateButton(), label);
      await cannotTalk();
      delete device.fail['/api/device-voice'];
      await tap();
      if (fail === 401) assert.strictEqual(device.reloads, 1); else unlocked();
    }
    for (const fail of ['network', 503, 'hang']) {
      await page({ fail: { '/api/voices': fail } });
      await advance(fail === 'hang' ? 22000 : 100);
      assert.strictEqual(gate(), 'Speech synthesis: the list of voices did not arrive.', String(fail));
      await cannotTalk();
      delete device.fail['/api/voices'];
      await tap(2000);
      unlocked();
    }
  },

  async 'a program that does not arrive: a button to reload, not a server call'() {
    for (const [src, name] of [['/stt-client.js', 'recognition'], ['/device-voice.js', 'synthesis']]) {
      for (const broken of ['error', 'hang']) {
        await page({ stt: 'real', brokenScripts: { [src]: broken }, stored: { 'alcall.sttTest': record({ ok: true }) } });
        await advance(broken === 'hang' ? 31000 : 100);
        assert.strictEqual(gate(), `Speech ${name}: the app did not load completely.`, src + broken);
        assert.strictEqual(gateButton(), 'Reload');
        await cannotTalk();
        await tap(100);
        assert.strictEqual(device.reloads, 1);
      }
    }
  },

  async 'a device that cannot: the call opens at once and the server does that part'() {
    const cases = [
      [{ isolated: false }, /this browser cannot run it/],
      [{ fail: { '/api/device-voice': 404 } }, /this server does not offer it/],
      [{ cached: false, stored: SEEN, quota: 1e8 }, /not enough storage/],
      [{ storage: 'broken' }, /this server does not offer it|it could not run/],
      [{ stored: { 'alcall.dvOff': record({ why: 'slow' }) } }, /too slow for it/],
      [{ loadError: 'memory' }, /not enough memory/],
      [{ loadError: 'model_load' }, /could not be loaded/],
    ];
    for (const [options, why] of cases) {
      await page(options);
      await advance(1000);
      unlocked();
      assert.match(status(), why, JSON.stringify(options));
      await call();
      await turn();
      assert(!onDevice());
      assert.deepStrictEqual(played(), [5]);
    }
    await page({ stt: 'real', sttCached: false, sttDownloadError: 'Quota exceeded.' });
    await advance(3000);
    unlocked();
    assert.match($('sttStatus').textContent, /on the server \(not enough storage\)/);
    await page({ stt: 'real', fail: { '/api/stt': 404 } });
    await advance(1000);
    unlocked();
    await page({ stt: 'real', stored: { 'alcall.sttTest': record({ ok: false, why: 'this device was too slow' }) } });
    await advance(1000);
    unlocked();
    assert.match(status(), /too weak/);
    assert.strictEqual(device.messages.length, 0, 'and the voice is not downloaded or loaded');
  },

  async 'a load that hangs times out: the server, and the call opens'() {
    await page({ loadHang: true });
    await advance(80000);
    await cannotTalk();
    await advance(15000);
    unlocked();
    assert.match(status(), /on the server \(it was too slow\)/);
    assert.strictEqual(button(), 'Try this device again');
    await page({ stt: 'real', sttLoad: 'hang', stored: { 'alcall.sttTest': record({ ok: true }) } });
    await advance(80000);
    await cannotTalk();
    await advance(20000);
    unlocked();
    assert.match($('sttStatus').textContent, /on the server \(this device was too slow\)/);
  },

  async 'something that hangs with no limit of its own: after three minutes an error with a button'() {
    await page({ storage: 'hang' });
    await advance(170000);
    assert.strictEqual(gateButton(), '');
    await cannotTalk();
    await advance(20000);
    assert.strictEqual(gate(), 'The setup stopped moving.');
    assert.strictEqual(gateButton(), 'Reload');
    await tap(100);
    assert.strictEqual(device.reloads, 1);
  },

  async 'no download during a call: a voice chosen in it is fetched after it'() {
    await page({ cached: false, stored: Object.assign({ 'alcall.voice': 'piper:alba' }, SEEN) });
    unlocked();
    await call();
    $('voice').value = 'supertonic:F1'; $('voice').onchange(); await advance(5000);
    assert.strictEqual(messages('download').length, 0);
    assert.strictEqual(gate(), '', 'nothing over a running call');
    await turn();
    assert(!onDevice());
    $('callBtn').onclick(); await advance(100);
    assert.match(gate(), /Downloading the tutor’s voice/);
    await cannotTalk();
    await advance(8000);
    unlocked();
  },

  async 'a server voice chosen during the download opens the call, and the download stops for it'() {
    await page({ cached: false, stored: SEEN, downloadMs: 20000 });
    await cannotTalk();
    $('voice').value = 'piper:alba'; $('voice').onchange(); await advance(100);
    unlocked();
    const downloader = device.workers[0];
    await call();
    assert(downloader.dead, 'not beside a call');
    await advance(30000);
    assert.strictEqual(messages('download').length, 1);
    await hangUp();
    unlocked();
    $('voice').value = 'supertonic:F1'; $('voice').onchange(); await advance(100);
    await cannotTalk();
    await advance(22000);
    unlocked();
    assert.strictEqual(messages('download').length, 2);
    assert.strictEqual(reports('error').length, 0);
  },
  async 'a new model version forgets the old verdict'() {
    await page({ stored: { 'alcall.dvOff': JSON.stringify({ tag: 'older', why: 'slow' }) } });
    assert.strictEqual(status(), 'Voice: on this device');
  },

  async 'one page death is forgiven, a second is not; a good call clears the first'() {
    await page({ stored: { 'alcall.dvBusy': 'load' } });
    assert.strictEqual(status(), 'Voice: on this device', 'tried once more');
    assert.strictEqual(saved('dvCrashes').n, 1);
    assert.deepStrictEqual(reports('error'), [{ ev: 'error', stage: 'load', code: 'page_died' }]);
    await call(); await turn(); await hangUp();
    assert.strictEqual(stored['alcall.dvCrashes'], undefined);

    await page({ stored: { 'alcall.dvBusy': 'synth', 'alcall.dvCrashes': record({ n: 1 }) } });
    assert.match(status(), /the page closed while it was running/);
    assert.strictEqual(button(), 'Try this device again');
    assert.strictEqual(device.workers.length, 0);
    assert.strictEqual(saved('dvOff').why, 'page_died');
    assert(chat().some((t) => /closed again/.test(t)));
  },

  async 'only a working model leaves a marker: an idle or closed page counts nothing'() {
    await page({ loadMs: 5000 });
    assert.strictEqual(stored['alcall.dvBusy'], 'load');
    listeners.pagehide.forEach((fn) => fn({}));               // closed normally while loading
    assert.strictEqual(stored['alcall.dvBusy'], undefined);
    await page({ synthMs: 3000 });
    assert.strictEqual(stored['alcall.dvBusy'], undefined);   // loaded and idle
    await call();
    const s = await ask();
    s.send(transcript('device'), reply(0, 'One.'), done); s.end();
    await advance(100);
    assert.strictEqual(stored['alcall.dvBusy'], 'synth');
    await advance(5000);
    assert.strictEqual(stored['alcall.dvBusy'], undefined);
  },

  async 'a sentence fails: the server finishes the reply, the model restarts; twice in a row and the server stays'() {
    const bad = new Set([2]);
    await page({ synthMs: 300, run: (m, n) => (bad.has(n) ? 'synth' : 'ok') });
    await call();
    await turn(['First sentence.', 'Second sentence.', 'Third sentence.']);
    assert.deepStrictEqual(played(), [1001, 2001, 2002]);
    assert.deepStrictEqual(sent('/api/speak').map((r) => r.body.text), ['Second sentence.', 'Third sentence.']);
    assert(chat().some((t) => /while it restarts/.test(t)));
    assert.strictEqual(status().startsWith('Voice: on this device'), true);
    await turn();                                             // a good one: the count starts again
    assert(onDevice());
    assert.deepStrictEqual(reports('reply').map((r) => r.fallback), [1, 0]);
    bad.add(runs().length + 1);
    await turn();
    bad.add(runs().length + 1);
    await turn();
    assert.match(status(), /on the server \(it failed\)/);
    assert.strictEqual(button(), 'Try this device again');
    assert.strictEqual(stored['alcall.dvOff'], undefined, 'for this visit only');
    await turn();
    assert(!onDevice());
    await hangUp();
    const c = reports('call')[0];
    assert.deepStrictEqual([c.path, c.device_replies, c.server_replies, c.mixed_replies], ['mixed', 1, 3, 1]);
    assert.strictEqual(c.why, 'synth,loading');           // failed, and once asked while it was restarting
  },

  async 'a reply that fell back stays in the server voice, also when the model is ready again before its end'() {
    await page({ synthMs: 300, run: (m, n) => (n === 1 ? 'synth' : 'ok') });
    await call();
    const s = await ask();
    s.send(transcript('device'), reply(0, 'First sentence.'));
    await advance(3000);
    assert.strictEqual(status().startsWith('Voice: on this device'), true, 'the model has restarted');
    s.send(reply(1, 'Second sentence.'), done); s.end();
    await advance(5000);
    assert.deepStrictEqual(played(), [2001, 2002]);
    assert.strictEqual(runs().length, 1);
    await turn();
    assert(onDevice(), 'the following reply is on the device again');
    assert.deepStrictEqual(played().slice(-1), [1002]);
  },

  async 'out of memory while speaking: the server finishes the reply, and it is remembered'() {
    await page({ synthMs: 300, run: () => 'memory' });
    await call();
    await turn(['First sentence.', 'Second sentence.']);
    assert.deepStrictEqual(played(), [2001, 2002]);
    assert.strictEqual(saved('dvOff').why, 'memory');
    assert.strictEqual(button(), 'Try this device again');
    assert(device.workers.every((w) => w.dead));
  },

  async 'a failure while the page is hidden is not counted'() {
    await page({ synthMs: 300, run: (m, n) => (n === 1 ? 'memory' : 'ok') });
    await call();
    document_.hidden = true;
    await turn();
    assert.deepStrictEqual(played(), [2001]);
    assert.strictEqual(stored['alcall.dvOff'], undefined);
    document_.hidden = false; listeners.visibilitychange.forEach((fn) => fn({})); await advance(1000);
    await turn();
    assert(onDevice());
  },

  async 'synthesis hangs: the server voice takes over, the call is not stuck'() {
    await page({ run: () => 'hang' });
    await call();
    const s = await ask();
    s.send(transcript('device'), reply(0, 'A sentence that never comes.'), done); s.end();
    await advance(29000);
    assert.strictEqual(state(), 'thinking');
    await advance(3000);
    assert.deepStrictEqual(played(), [2001]);
    assert.strictEqual(state(), 'listening');
    assert.strictEqual(reports('error')[0].code, 'timeout');
  },

  async 'hopelessly slow: two slow replies in a row, not counting the first, move to the server for good'() {
    await page({ audioS: 4, synthMs: 12000 });                // three times the length of the audio
    await call();
    await turn(undefined, 20000);                             // the first after a load does not count
    await turn(undefined, 20000);
    assert(onDevice());
    assert.strictEqual(saved('dvSlow').n, 1);
    await turn(undefined, 20000);
    assert.match(status(), /too slow for it/);
    assert.strictEqual(saved('dvOff').why, 'slow');
    await turn(undefined, 20000);
    assert(!onDevice());
    await hangUp();
    assert.deepStrictEqual([reports('call')[0].path, reports('call')[0].why], ['mixed', 'slow']);
    assert.strictEqual(button(), 'Try this device again');
  },

  async 'a phone at 1.2 times the audio length never trips it, nor one slow reply now and then'() {
    await page({ audioS: 4, synthMs: 4800 });
    await call();
    for (let i = 0; i < 6; i++) await turn(undefined, 12000);
    for (const synthMs of [12000, 4800, 12000, 4800]) { device.synthMs = synthMs; await turn(undefined, 20000); }
    assert(onDevice());
    assert.strictEqual(stored['alcall.dvOff'], undefined);
  },

  async 'a voice that only the server has: no download; a Supertonic voice is heard on the device'() {
    await page({ cached: false, stored: Object.assign({ 'alcall.voice': 'piper:alba' }, SEEN) });
    unlocked();
    assert.match(status(), /the chosen voice is only there/);
    assert.strictEqual(device.messages.length, 0);
    assert.deepStrictEqual($('voice').children.map((o) => o.textContent),
                           ['Woman 1 (default)', 'Man 1', 'Alba · server only']);
    await call(); await turn(); await hangUp();
    assert.deepStrictEqual([reports('call')[0].path, reports('call')[0].why], ['server', 'voice']);
    $('voice').value = 'supertonic:M1'; $('voice').onchange(); await advance(8000);
    assert.strictEqual(status(), 'Voice: on this device');
    assert.strictEqual(messages('download')[0].files.slice(-1)[0].url, INFO.voices.M1.url);
    assert.strictEqual(messages('load')[0].voice, 'M1');
  },

  async 'another Supertonic voice loads its style only; the call waits for it'() {
    await page({ styleMs: 3000 });
    $('voice').value = 'supertonic:M1'; $('voice').onchange(); await advance(100);
    assert.strictEqual(gate(), 'Loading the chosen voice…');
    await cannotTalk();
    await advance(3000);
    unlocked();
    await call();
    await turn();
    assert(onDevice());
    assert.deepStrictEqual(messages('style').map((m) => m.url), [INFO.voices.M1.url]);
    assert.strictEqual(messages('load').length, 1);
  },
  async 'a voice style that does not arrive: a button, and another voice can be chosen'() {
    await page({ styleError: true });
    $('voice').value = 'supertonic:M1'; $('voice').onchange(); await advance(500);
    assert.strictEqual(gate(), 'Speech synthesis: the chosen voice did not download.');
    await cannotTalk();
    $('voice').value = 'supertonic:F1'; $('voice').onchange(); await advance(100);
    unlocked();
    $('voice').value = 'supertonic:M1'; $('voice').onchange(); await advance(100);
    await cannotTalk();
    device.styleError = false;
    await tap();
    unlocked();
    assert.strictEqual(status(), 'Voice: on this device');
  },

  async 'the steps can be changed between replies of one call'() {
    await page({ synthMs: 100 });
    await call();
    for (const steps of ['8', '3']) { $('dvSteps').value = steps; $('dvSteps').onchange(); await turn(); }
    assert.deepStrictEqual(runs().map((m) => m.steps), [8, 3]);
    assert.deepStrictEqual(reports('reply').map((r) => r.steps), [8, 3]);
    assert.strictEqual(stored['alcall.dvsteps'], '3');
    assert.strictEqual(messages('load').length, 1);
  },

  async 'a server that ignores the header is not spoken twice'() {
    await page({});
    await call();
    const s = await ask();
    s.send(transcript(), reply(0, 'Old server.'), audio(0), done); s.end();
    await advance(4000);
    assert.deepStrictEqual(played(), [5]);
    assert.strictEqual(runs().length, 0);
    assert.strictEqual(reports('reply').length, 0);
    assert.strictEqual(state(), 'listening');
  },

  async 'interrupt, mute, hang-up and new conversation'() {
    await page({ stored: { 'alcall.barge': '1' }, synthMs: 1000, audioS: 5 });
    await call();
    let s = await ask();
    s.send(transcript('device'), reply(0, 'The first one.'), reply(1, 'The second one.'), reply(2, 'The third one.'), done); s.end();
    await advance(1500);
    assert.strictEqual(state(), 'speaking');
    $('muteBtn').onclick(); await advance(100); $('muteBtn').onclick(); await advance(100);     // playback goes on
    assert.strictEqual(state(), 'speaking');
    level = 0.5; await advance(600); level = 0;               // barge-in
    assert.strictEqual(state(), 'hearing');
    assert(sources.every((x) => x.stopped || x.done));
    assert.deepStrictEqual(reports('reply').map((r) => [r.interrupted, r.pieces]), [[1, 2]]);
    await advance(8000);
    assert.strictEqual(played().length, 2);                   // nothing of that reply comes later
    assert.strictEqual(sent('/api/speak').length, 0);

    await page({ synthMs: 3000 });                            // hang up while a sentence is being made
    await call();
    s = await ask();
    s.send(transcript('device'), reply(0, 'Never heard.'), reply(1, 'Nor this.'), done); s.end();
    await advance(500);
    await hangUp(); await advance(10000);
    assert.strictEqual(played().length, 0);
    assert.strictEqual(runs().length, 1);
    assert.strictEqual(state(), 'idle');
    assert.strictEqual(stored['alcall.dvBusy'], undefined);
    await call(); await turn();
    assert.strictEqual(played().length, 1);

    await page({ synthMs: 1000, audioS: 4 });                 // new conversation while a reply is spoken
    await call();
    s = await ask();
    s.send(transcript('device'), reply(0, 'One.'), reply(1, 'Two.'), done); s.end();
    await advance(1500);
    $('resetBtn').onclick(); await advance(6000);
    assert.strictEqual(played().length, 1);
    assert.strictEqual(state(), 'listening');
    assert.strictEqual(reports('reply')[0].interrupted, 1);
  },

  async 'another tab holds the model: a button, and its marker is left alone'() {
    await page({ locked: true, stored: { 'alcall.dvBusy': 'synth' } });
    assert.strictEqual(gate(), 'Speech synthesis: the app is open in another tab.');
    assert.strictEqual(gateButton(), 'Try again');
    await cannotTalk();
    assert.strictEqual(device.workers.length, 0);
    assert.strictEqual(stored['alcall.dvBusy'], 'synth');
    assert.strictEqual(reports().length, 0);
    device.held.clear();                                      // the other tab is closed
    await tap();
    unlocked();
  },
  async 'a page opened in the background loads the model only when it is looked at'() {
    await page({ hidden: true });
    assert.strictEqual(device.workers.length, 0);
    document_.hidden = false; listeners.visibilitychange.forEach((fn) => fn({})); await advance(1000);
    assert.strictEqual(status(), 'Voice: on this device');
  },

  async 'the gate: every state of both parts is locked, device or server'() {
    const g = require(web('gate.js'));
    const R = { off: 'server', starting: 'busy', waiting: 'busy', downloading: 'busy', testing: 'busy', loading: 'busy',
                ready: 'device', unsupported: 'server', storage: 'server', failed: 'server', broken: 'server', error: 'error' };
    const S = { off: 'server', starting: 'busy', waiting: 'busy', later: 'busy', download: 'busy', load: 'busy', voice: 'busy',
                consent: 'consent', ready: 'device', unsupported: 'server', unavailable: 'server', server_voice: 'server',
                weak: 'server', failed: 'server', broken: 'server', storage: 'server', error: 'error' };
    assert.deepStrictEqual(g.RECOGNITION, R);
    assert.deepStrictEqual(g.SYNTHESIS, S);
    const open = (v) => v === 'device' || v === 'server';
    for (const [r, rv] of Object.entries(R)) {
      for (const [s, sv] of Object.entries(S)) {
        const d = g.decide({ state: r }, { state: s }), pair = r + ' + ' + s;
        assert.strictEqual(d.locked, !(open(rv) && open(sv)), pair);
        assert.deepStrictEqual([d.recognition, d.synthesis], [rv, sv], pair);
        assert.strictEqual(d.kind, ['error', 'consent', 'busy'].find((k) => rv === k || sv === k) || null, pair);
        if (d.kind === 'busy') assert(d.stage, pair + ': a wait says what it waits for');
      }
    }
    for (const odd of ['', 'new_state', 'constructor', undefined]) {          // never open by accident
      assert.strictEqual(g.decide({ state: odd }, { state: 'ready' }).kind, 'error', String(odd));
      assert.strictEqual(g.decide({ state: 'ready' }, { state: odd }).kind, 'error', String(odd));
    }
    // every state that synthesis can be in is one the gate knows
    const dv = require(web('device-voice.js'));
    const base = { started: true, recognition: 'ready', voice: 'F1', files: true, seen: false, hidden: false, inCall: false };
    for (const change of [{}, { loaded: true }, { files: false }, { files: false, seen: true }, { voice: null }, { voice: undefined },
                          { hidden: true }, { started: false }, { unsupported: true }, { unavailable: true }, { verdict: 'x' },
                          { broken: 'x' }, { error: 'x' }, { recognition: 'failed' }, { recognition: 'loading' }]) {
      const now = dv.decide(Object.assign({}, base, change));
      assert(now in S, now);
    }
    // bytes: only of what the device is going to do itself
    const d = g.decide({ state: 'downloading', loaded: 50, total: 100 }, { state: 'waiting', loaded: 0, total: 400 });
    assert.deepStrictEqual([d.loaded, d.total], [50, 500]);
    assert.deepStrictEqual(g.decide({ state: 'downloading', loaded: 5, total: 100 }, { state: 'server_voice', total: 400 }).total, 100);
  },

  async 'the decisions'() {
    const dv = require(web('device-voice.js'));
    const s = { started: true, recognition: 'ready', voice: 'F1', files: true, seen: false, hidden: false, inCall: false };
    const decide = (changes) => dv.decide(Object.assign({}, s, changes));
    assert.strictEqual(decide({}), 'load');                                     // the default: no choice to make
    assert.strictEqual(decide({ loaded: true }), 'ready');
    assert.strictEqual(decide({ files: false }), 'consent');
    assert.strictEqual(decide({ files: false, seen: true }), 'download');
    assert.strictEqual(decide({ files: false, seen: true, inCall: true }), 'later');
    assert.strictEqual(decide({ voice: null }), 'server_voice');
    assert.strictEqual(decide({ voice: undefined }), 'starting');
    assert.strictEqual(decide({ hidden: true }), 'later');
    assert.strictEqual(decide({ hidden: true, inCall: true }), 'load');
    for (const [k, v] of Object.entries({ unsupported: true, unavailable: true, verdict: 'slow', broken: 'synth', error: 'download' })) {
      assert.strictEqual(decide({ [k]: v, loaded: true }), { verdict: 'failed' }[k] || k);
    }
    for (const phase of ['starting', 'loading', 'downloading', 'waiting', 'testing', 'error']) assert.strictEqual(decide({ recognition: phase }), 'waiting');
    for (const phase of ['failed', 'broken']) assert.strictEqual(decide({ recognition: phase, loaded: true }), 'weak');
    for (const phase of ['ready', 'unsupported', 'storage', 'off']) assert.strictEqual(dv.recognitionGate(phase), 'go');

    assert.deepStrictEqual([dv.SLOW_RATIO, dv.SLOW_REPLIES, dv.MAX_CRASHES], [2, 2, 2]);
    assert.strictEqual(dv.slowStep(0, [9000], [4000]), 1);                      // 2.25 times
    assert.strictEqual(dv.slowStep(1, [8000], [4000]), 0);                      // 2.0 is not "slower than 2"
    assert.strictEqual(dv.slowStep(1, [4800], [4000]), 0);                      // the owner's phone: about 1.2
    assert.strictEqual(dv.slowStep(1, [9000], [2000]), 1);                      // too short to say anything
    assert.strictEqual(dv.slowStep(0, [9000, 3000], [2000, 4000]), 0);          // the whole reply, not one sentence
    assert.strictEqual(dv.synthTimeoutMs('short'), 30000);
    assert.strictEqual(dv.synthTimeoutMs('x'.repeat(200)), 60000);
    assert.deepStrictEqual([2, 5, 6, 8, 32].map(dv.threadsFor), [1, 3, 3, 4, 4]);
    assert.deepStrictEqual(['Yes.', 'Why?', 'Well,'].map(dv.tailSeconds), [0.22, 0.22, 0.08]);
  }
};

(async () => {
  const only = process.argv[3];
  let failed = 0, passed = 0;
  for (const [name, run] of Object.entries(scenarios)) {
    if (only && !name.startsWith(only)) continue;
    try { await run(); passed++; log('ok   ' + name); } catch (e) { failed++; log('FAIL ' + name + '\n' + e.stack); }
  }
  log('REPORTS ' + JSON.stringify(everyReport));
  if (!failed) log(`device voice page ok ${passed}`);
  process.exit(failed ? 1 : 0);
})();
