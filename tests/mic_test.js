// Node test: the choice of microphone (web/mic.js) and what the call does with it. The real app.js, mic.js, vad.js,
// turn.js and gate.js run together; only the browser is replaced (DOM, microphones, audio, recorder, server, clock).
// Run by tests/test_mic.py or directly: node tests/mic_test.js
const assert = require('assert');
const path = require('path');
const web = (name) => path.join(__dirname, '..', 'web', name);
const settle = async () => { for (let i = 0; i < 30; i++) await new Promise((res) => setImmediate(res)); };

// ---- clock: nothing moves unless advance() says so
let now = 10000, timerId = 0;
const timers = new Map();
global.setTimeout = (fn, ms) => { timers.set(++timerId, { at: now + (ms || 0), fn }); return timerId; };
global.setInterval = (fn, ms) => { timers.set(++timerId, { at: now + ms, fn, every: ms }); return timerId; };
global.clearTimeout = global.clearInterval = (id) => { timers.delete(id); };
Object.defineProperty(global, 'performance', { value: { now: () => now }, configurable: true });
async function advance(ms) {
  await settle();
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
  getContext(kind) {                    // no WebGL; a 2D canvas that accepts every call
    if (kind !== '2d') return null;
    const any = () => new Proxy(function () {}, { get: (t, k) => (k === Symbol.toPrimitive ? () => 0 : any()), apply: () => any(), set: () => true });
    return any();
  }
}

// ---- the microphones, as Chrome on Android lists them: names that must never leave the page
const PHONE = { deviceId: 'id-speaker-7f3a', label: 'Speakerphone' };
const EARPIECE = { deviceId: 'id-earpiece-1c9e', label: 'Headset earpiece' };
const HEADSET = { deviceId: 'id-bluetooth-5b2d', label: 'Bluetooth headset' };
const mics = {
  list: [PHONE, EARPIECE, HEADSET], named: false, events: [], asked: [], tracks: [], listeners: [], fail: null, wait: null,
  async enumerateDevices() {
    const inputs = [{ deviceId: 'default', label: 'Default' }, ...mics.list]
      .map((d) => ({ kind: 'audioinput', deviceId: mics.named ? d.deviceId : '', label: mics.named ? d.label : '' }));
    return inputs.concat({ kind: 'audiooutput', deviceId: 'out', label: 'Speaker' });
  },
  async getUserMedia(c) {
    mics.asked.push(c.audio);
    const want = c.audio.deviceId ? c.audio.deviceId.exact : 'default';
    mics.events.push('ask ' + want);
    if (mics.wait) await mics.wait;
    if (mics.fail) throw Object.assign(new Error('no'), { name: mics.fail });
    const device = want === 'default' ? { deviceId: 'default', label: 'Default' } : mics.list.find((d) => d.deviceId === want);
    if (!device) throw Object.assign(new Error('not there'), { name: 'OverconstrainedError' });
    mics.named = true;
    const track = { label: device.label, deviceId: device.deviceId, enabled: true, muted: false, readyState: 'live',
                    stop() { this.readyState = 'ended'; mics.events.push('stop ' + this.deviceId); },
                    getSettings: () => ({ deviceId: device.deviceId, sampleRate: 48000, echoCancellation: c.audio.echoCancellation,
                                          noiseSuppression: true, autoGainControl: true }) };
    mics.tracks.push(track);
    return { getAudioTracks: () => [track], getTracks: () => [track] };
  },
  addEventListener(type, fn) { if (type === 'devicechange') mics.listeners.push(fn); },
  async change(list) { mics.list = list; mics.listeners.forEach((fn) => fn()); await advance(100); },
  live: () => mics.tracks.filter((t) => t.readyState === 'live')
};

// ---- audio, recorder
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
let recording = null;                   // the recorder that is running
class MediaRecorder {
  static isTypeSupported() { return true; }
  constructor(stream) { this.stream = stream; this.state = 'inactive'; this.mimeType = 'audio/webm'; }
  start() {
    assert.strictEqual(this.stream.getAudioTracks()[0].readyState, 'live', 'a recorder started on a stopped microphone');
    this.state = 'recording'; recording = this;
  }
  stop() {
    this.state = 'inactive';
    setImmediate(() => { if (this.ondataavailable) this.ondataavailable({ data: new Blob([new Uint8Array(4000)]) });
                         if (this.onstop) this.onstop(); });
  }
}

// ---- server
let requests = [];
async function fetch(url, opts = {}) {
  const json = (d) => ({ ok: true, status: 200, json: async () => d, text: async () => '', arrayBuffer: async () => new ArrayBuffer(8) });
  requests.push({ url, body: typeof opts.body === 'string' && opts.body ? JSON.parse(opts.body) : null });
  if (url === '/api/voices') return json({ voices: [], end_timeout_ms: 60000 });
  if (url === '/api/conversation') return { ok: false, status: 404 };
  if (url === '/api/segment') return json({ text: 'hello', stt_ms: 400 });
  return json({});
}

// ---- the page
const byId = {};
const $ = (id) => byId[id] || (byId[id] = new El(id));
const document = {
  hidden: false, visibilityState: 'visible', head: new El('head'), documentElement: new El('html'), getElementById: $,
  createElement: (tag) => new El(tag), addEventListener() {},
  querySelector: (s) => (s === 'main' ? $('main') : null)
};
const stored = {};
const localStorage = { getItem: (k) => (k in stored ? stored[k] : null), setItem: (k, v) => { stored[k] = String(v); },
                       removeItem: (k) => { delete stored[k]; } };
const window = { AudioContext, MediaRecorder, addEventListener() {}, confirm: () => true,
                 TutorVad: require(web('vad.js')), TutorTurn: require(web('turn.js')), TutorGate: require(web('gate.js')),
                 TutorMic: require(web('mic.js')) };
Object.assign(global, { window, document, localStorage, fetch, AudioContext, MediaRecorder, history: { state: null },
                        location: {}, requestAnimationFrame: () => 0, cancelAnimationFrame() {} });
Object.defineProperty(global, 'navigator', { value: { userAgent: 'node', mediaDevices: mics }, configurable: true });
const Mic = window.TutorMic;
const log = console.log;
console.log = console.warn = () => {};

// ---- what the test does and sees
const chat = () => $('log').children.map((d) => d.querySelector('.txt').textContent);
const said = (text) => chat().filter((t) => t.includes(text)).length;
const reports = () => requests.filter((r) => r.url === '/api/mic-report').map((r) => r.body);
const segments = () => requests.filter((r) => r.url === '/api/segment').length;
const fresh = () => { requests = []; mics.events = []; mics.asked = []; $('log').children = []; };
async function call() { $('callBtn').onclick(); await advance(200); }
async function hangUp() { $('callBtn').onclick(); await advance(200); }
async function choose(device, echo) {
  $('micInput').value = device ? device.deviceId : ''; $('micEcho').checked = echo !== false;
  $('micInput').onchange(); await advance(200);
}
async function speak(ms) { level = 0.2; await advance(ms); level = 0; await advance(1200); }
const OLD = { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 };

async function unit() {
  assert.deepStrictEqual(Mic.constraints(true, '').audio, OLD, 'the default is what the pages asked for before');
  const kinds = { Speakerphone: 'phone', 'Headset earpiece': 'phone', 'Built-in Microphone': 'phone', 'iPhone Microphone': 'phone',
                  'Bluetooth headset': 'bluetooth', 'AirPods Pro': 'bluetooth', 'Default - Headset (Hands-Free)': 'bluetooth',
                  'Wired headset': 'wired', 'USB audio': 'wired', 'Fake Audio Input 1': 'other', '': 'other' };
  for (const [label, kind] of Object.entries(kinds)) assert.strictEqual(Mic.kindOf(label), kind, label);
  assert.deepStrictEqual(Mic.prefs(), { id: '', label: '', echo: true });
  stored['alcall.mic'] = 'not json';
  assert.deepStrictEqual(Mic.prefs(), { id: '', label: '', echo: true });
  delete stored['alcall.mic'];

  // open: the chosen one; one with a new id is found by its name; a missing one falls back and says so; a refused
  // permission is not asked for again
  mics.named = true;
  let opened = await Mic.open(mics, { id: PHONE.deviceId, label: PHONE.label, echo: false });
  assert.deepStrictEqual([opened.id, opened.missing], [PHONE.deviceId, false]);
  assert.strictEqual(mics.asked.at(-1).echoCancellation, false);
  opened = await Mic.open(mics, { id: 'an-old-id', label: PHONE.label, echo: true });
  assert.deepStrictEqual([opened.id, opened.missing], [PHONE.deviceId, false]);
  opened = await Mic.open(mics, { id: 'gone', label: 'USB audio', echo: true });
  assert.deepStrictEqual([opened.id, opened.missing], ['', true]);
  assert.strictEqual(mics.asked.at(-1).deviceId, undefined);
  // a new id while names are still hidden (the first opening of a page): found once a microphone is open
  mics.named = false; mics.tracks = [];
  opened = await Mic.open(mics, { id: 'an-old-id', label: PHONE.label, echo: true });
  assert.deepStrictEqual([opened.id, opened.missing], [PHONE.deviceId, false]);
  assert.deepStrictEqual(mics.live().map((x) => x.deviceId), [PHONE.deviceId], 'the default one is closed again');
  mics.asked = []; mics.fail = 'NotAllowedError';
  await assert.rejects(Mic.open(mics, { id: PHONE.deviceId, label: PHONE.label, echo: true }), { name: 'NotAllowedError' });
  assert.strictEqual(mics.asked.length, 1);
  mics.fail = null;

  // "default" on Android: wired, then USB, then Bluetooth, then the phone
  const listed = async (list) => { mics.list = list; return Mic.list(mics); };
  const dflt = { label: 'Default', getSettings: () => ({ deviceId: 'default' }) };
  assert.strictEqual(Mic.inUse(dflt, await listed([PHONE, EARPIECE, HEADSET])), 'bluetooth');
  assert.strictEqual(Mic.inUse(dflt, await listed([PHONE, EARPIECE])), 'phone');
  assert.strictEqual(Mic.inUse(dflt, await listed([PHONE, HEADSET, { deviceId: 'w', label: 'Wired headset' }])), 'wired');
  assert.strictEqual(Mic.inUse({ label: 'Default - Internal Microphone', getSettings: () => ({}) }, []), 'phone');
  mics.list = [PHONE, EARPIECE, HEADSET]; mics.named = false; mics.tracks = []; mics.events = []; mics.asked = [];
}

async function page() {
  $('micEcho').checked = true;
  require(web('app.js'));
  await advance(200);
  assert.deepStrictEqual($('micInput').children.map((o) => o.value), [''], 'no names before the permission');
  assert.strictEqual($('micFind').hidden, false);

  // ---- as it was: nothing chosen
  await call();
  assert.deepStrictEqual(mics.asked, [OLD]);
  assert.deepStrictEqual(reports(), [{ where: 'call', why: 'open', chosen: 0, missing: 0, input: 'bluetooth', rate: 48000,
                                       echo: 1, noise: 1, gain: 1 }]);
  assert.strictEqual(said('Bluetooth microphone is recognised much worse'), 1);
  assert.match($('micNote').textContent, /In use: a Bluetooth microphone\. A Bluetooth microphone is recognised much worse/);
  assert.match($('micNote').textContent, /Speakerphone with echo cancellation off/);
  assert.deepStrictEqual($('micInput').children.map((o) => o.textContent),
    ['Default (as before)', 'Speakerphone', 'Headset earpiece', 'Bluetooth headset']);
  assert.strictEqual($('micFind').hidden, true);

  // ---- chosen during a call: the old one is closed first, and the next segment comes from the new one
  await speak(1500);
  assert.strictEqual(segments(), 1);
  fresh();
  await choose(PHONE, false);
  assert.deepStrictEqual(mics.events, ['stop default', 'ask ' + PHONE.deviceId]);
  assert.deepStrictEqual(mics.asked, [{ ...OLD, echoCancellation: false, deviceId: { exact: PHONE.deviceId } }]);
  assert.strictEqual(mics.live().length, 1);
  assert.strictEqual(recording.stream.getAudioTracks()[0], mics.live()[0]);
  assert.deepStrictEqual(reports(), [{ where: 'call', why: 'change', chosen: 1, missing: 0, input: 'phone', rate: 48000,
                                       echo: 0, noise: 1, gain: 1 }]);
  assert.strictEqual(said('recognised much worse'), 0);
  assert.doesNotMatch($('micNote').textContent, /much worse/);
  await speak(1500);
  assert.strictEqual(segments(), 1);
  assert.strictEqual($('stateText').textContent, 'Listening…');

  // ---- changed while speaking: what was said so far is still sent
  fresh();
  level = 0.2; await advance(1000);
  assert.strictEqual($('stateText').textContent, 'Hearing you…');
  await choose(EARPIECE, false);
  level = 0; await advance(1200);
  assert.strictEqual(segments(), 1);
  assert.strictEqual(mics.live()[0].deviceId, EARPIECE.deviceId);

  // ---- remembered for the next call; muted stays muted through a change
  await hangUp();
  assert.strictEqual(mics.live().length, 0);
  fresh();
  await call();
  assert.deepStrictEqual(mics.asked.map((a) => a.deviceId), [{ exact: EARPIECE.deviceId }]);
  $('muteBtn').onclick(); await advance(100);
  await choose(HEADSET, true);
  assert.strictEqual(mics.live()[0].enabled, false);
  assert.strictEqual(said('recognised much worse'), 1);
  $('muteBtn').onclick(); await advance(100);
  assert.strictEqual(mics.live()[0].enabled, true);

  // ---- the chosen one disappears: the default one, once, and it says so
  fresh();
  mics.live()[0].readyState = 'ended';
  const gone = mics.tracks.at(-1);
  gone.onended();
  await mics.change([PHONE, EARPIECE]);
  await advance(500);
  assert.deepStrictEqual(mics.asked.filter((a) => !a.deviceId).length, 1);
  assert.strictEqual(mics.live().length, 1);
  assert.strictEqual(mics.live()[0].deviceId, 'default');
  assert.strictEqual(said('The chosen microphone is not available. Using the default one.'), 1);
  assert.strictEqual(reports().at(-1).missing, 1);
  assert.strictEqual(reports().at(-1).input, 'phone');
  assert.match($('micNote').textContent, /The chosen one is not there/);
  assert.strictEqual($('micInput').children.at(-1).textContent, 'Bluetooth headset (not connected)');
  await speak(1500);
  assert.strictEqual(segments(), 1, 'the call goes on');
  await hangUp();

  // ---- only the list says it is gone (the track stays): the same
  mics.list = [PHONE, EARPIECE, HEADSET];
  fresh();
  await call();
  assert.strictEqual(mics.live()[0].deviceId, HEADSET.deviceId);
  await mics.change([PHONE, EARPIECE]);
  assert.strictEqual(mics.live()[0].deviceId, 'default');
  assert.strictEqual(mics.live().length, 1);
  assert.strictEqual(said('The chosen microphone is not available'), 1);

  // ---- the default one's track ends: opened again; a browser that cannot says so, and records nothing
  await choose(null, true);
  fresh();
  mics.live()[0].readyState = 'ended'; mics.tracks.at(-1).onended(); await advance(300);
  assert.strictEqual(mics.live().length, 1);
  assert.strictEqual(said('The microphone stopped and was opened again.'), 1);
  assert.strictEqual(reports().at(-1).why, 'lost');
  mics.fail = 'NotFoundError';
  mics.live()[0].readyState = 'ended'; mics.tracks.at(-1).onended(); await advance(300);
  assert.strictEqual($('notice').textContent, 'The microphone stopped. Hang up and call again.');
  await advance(20000);                                   // the idle restart of the recorder must stay quiet
  mics.fail = null;
  await hangUp();

  // ---- hung up while a change is still opening: nothing stays open
  await call();
  let release;
  mics.wait = new Promise((res) => { release = res; });
  await choose(PHONE, false);
  await hangUp();
  mics.wait = null; release(); await advance(300);
  assert.strictEqual(mics.live().length, 0);
  assert.strictEqual($('callBtn').textContent, 'Call');
  await call();
  assert.strictEqual(mics.live().length, 1);
  assert.strictEqual($('stateText').textContent, 'Listening…');
  await hangUp();

  // ---- no device name or id ever went to the server
  const everything = JSON.stringify(allReports);
  assert(allReports.length >= 8);
  for (const secret of ['Speakerphone', 'earpiece', 'headset', 'id-']) assert(!everything.includes(secret), secret);
}

const allReports = [];

(async () => {
  await unit();
  const realFetch = global.fetch;
  global.fetch = async (url, opts) => { if (url === '/api/mic-report') allReports.push(JSON.parse(opts.body)); return realFetch(url, opts); };
  await page();
  log('REPORTS ' + JSON.stringify(allReports));
  log('microphone choice ok');
})().catch((e) => { process.stderr.write(e.stack + '\n'); process.exit(1); });
