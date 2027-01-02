/* Which microphone the pages record with (the call and /stt-test): the choice and the echo cancellation switch, kept on
 * this device; opening it, with a fall back to the default one; and what kind of input is in use.
 * Device names and ids stay in the browser: the server's log gets listed words and numbers only.
 *
 * Chrome on Android lists no microphones: its entries are routes for sound and microphone together ("Speakerphone",
 * "Headset earpiece", "Bluetooth headset", ...). With echo cancellation on, the phone goes into call mode and all sound
 * follows the route; with it off it does not, which is why the switch is here (docs/operations.md). */
(function (root) {
  'use strict';

  var KEY = 'alcall.mic', ECHO_KEY = 'alcall.echo';
  var SLOW = 'A Bluetooth microphone is recognised much worse than the phone’s own.';
  var NAMES = { phone: 'the phone’s own microphone', bluetooth: 'a Bluetooth microphone', wired: 'a wired microphone' };

  function kindOf(label) {                          // of a device name: 'phone' | 'bluetooth' | 'wired' | 'other'
    var s = String(label || '');
    if (/bluetooth|airpods|\bbuds\b|hands-?free/i.test(s)) return 'bluetooth';
    if (/speakerphone|earpiece|built-?in|internal|iphone|ipad/i.test(s)) return 'phone';     // before "headset"
    if (/wired|usb|head(set|phone)|line.?in/i.test(s)) return 'wired';
    return 'other';
  }

  function stored(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
  function store(key, value) { try { localStorage.setItem(key, value); } catch (e) { /* private mode */ } }

  function prefs() {                                // -> {id: '' = the default one, label, echo}
    var out = { id: '', label: '', echo: stored(ECHO_KEY) !== '0' };
    try {
      var saved = JSON.parse(stored(KEY));
      if (saved && typeof saved.id === 'string') { out.id = saved.id; out.label = String(saved.label || ''); }
    } catch (e) { /* nothing chosen */ }
    return out;
  }

  // with the default microphone and the switch on, exactly what the pages asked for before there was a choice
  function constraints(echo, id) {
    var audio = { echoCancellation: echo, noiseSuppression: true, autoGainControl: true, channelCount: 1 };
    if (id) audio.deviceId = { exact: id };
    return { audio: audio };
  }

  async function list(md) {                         // the inputs that can be chosen; none before the permission
    var all = [];
    try { if (md && md.enumerateDevices) all = await md.enumerateDevices(); } catch (e) { /* none */ }
    return all.filter(function (d) {                // "default" and "communications" are aliases of another entry
      return d.kind === 'audioinput' && d.deviceId && d.deviceId !== 'default' && d.deviceId !== 'communications';
    }).map(function (d) { return { id: d.deviceId, label: d.label || '', kind: kindOf(d.label) }; });
  }

  function find(p, devices) {                       // the chosen one: by id, else by name (ids can be renewed)
    return devices.filter(function (d) { return d.id === p.id; })[0] ||
      devices.filter(function (d) { return !!p.label && d.label === p.label; })[0] || null;
  }

  var refused = function (e) { return !!e && (e.name === 'NotAllowedError' || e.name === 'SecurityError'); };

  /* -> {stream, id: the chosen device that was opened or '', missing: a device was chosen and could not be opened} */
  async function open(md, p) {
    var get = function (id) { return md.getUserMedia(constraints(p.echo, id)); };
    if (p.id) {
      try { return { stream: await get(p.id), id: p.id, missing: false }; } catch (e) { if (refused(e)) throw e; }
    }
    var stream = await get('');
    // a browser may give a device a new id; its name is listed for sure now that a microphone is open
    var same = p.id ? find(p, await list(md)) : null;
    if (same && same.id !== p.id) {
      stream.getTracks().forEach(function (t) { t.stop(); });           // closed first: see reopenMic in app.js
      try { return { stream: await get(same.id), id: same.id, missing: false }; } catch (e2) { if (refused(e2)) throw e2; }
      stream = await get('');
    }
    return { stream: stream, id: '', missing: !!p.id };
  }

  function routes(devices) {                        // Chrome on Android
    return devices.some(function (d) { return /^(speakerphone|headset earpiece)$/i.test(d.label); });
  }
  // what Chrome on Android takes for "default": wired, then USB, then Bluetooth, then the phone
  function defaultKind(devices) {
    if (!routes(devices)) return 'other';
    var has = function (kind) { return devices.some(function (d) { return d.kind === kind; }); };
    return has('wired') ? 'wired' : has('bluetooth') ? 'bluetooth' : 'phone';
  }
  function settingsOf(track) { return track && track.getSettings ? track.getSettings() : {}; }
  function inUse(track, devices) {                  // the kind of the input an open track records from
    var id = settingsOf(track).deviceId, label = (track && track.label) || '';
    var listed = devices.filter(function (d) { return d.id === id; })[0];
    if (listed) return listed.kind;
    if (label && !/^default$/i.test(label)) return kindOf(label);       // "Default - <name>" carries the name
    return defaultKind(devices);
  }

  function describe(track, devices) {               // for the log: the kind, and what the browser says about the track
    var s = settingsOf(track), out = { input: inUse(track, devices) };
    if (s.sampleRate) out.rate = Math.round(s.sampleRate);
    [['echo', 'echoCancellation'], ['noise', 'noiseSuppression'], ['gain', 'autoGainControl']].forEach(function (pair) {
      if (s[pair[1]] !== undefined) out[pair[0]] = s[pair[1]] ? 1 : 0;
    });
    return out;
  }

  /* one line for the server's log. `where`: 'call' | 'test'; `why`: 'open' | 'change' | 'lost' */
  function report(where, why, opened, devices) {
    var fields = Object.assign({ where: where, why: why, chosen: opened.id ? 1 : 0, missing: opened.missing ? 1 : 0 },
                               describe(opened.stream.getAudioTracks()[0], devices));
    fetch('/api/mic-report', { method: 'POST', credentials: 'same-origin', keepalive: true,
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fields) }).catch(function () { /* a log line only */ });
  }

  /* The controls of a page. `o`: md (navigator.mediaDevices), select, echo (checkbox), note, find (button),
   * changed() after the user changed something, devicesChanged() after a device came or went. */
  function panel(o) {
    var devices = [], track = null, problem = '';

    function option(value, text) {
      var e = document.createElement('option');
      e.value = value; e.textContent = text;
      o.select.appendChild(e);
    }
    function kind() {                               // of the open microphone, else of the one a call would open
      if (track) return inUse(track, devices);
      var p = prefs(), chosen = p.id && find(p, devices);
      return chosen ? chosen.kind : defaultKind(devices);
    }
    function render() {
      var p = prefs(), chosen = p.id ? find(p, devices) : null, named = devices.some(function (d) { return !!d.label; });
      while (o.select.firstChild) o.select.removeChild(o.select.firstChild);
      option('', 'Default (as before)');
      devices.forEach(function (d, i) { option(d.id, d.label || 'Microphone ' + (i + 1)); });
      if (p.id && !chosen) option(p.id, (p.label || 'Chosen microphone') + (named ? ' (not connected)' : ''));
      o.select.value = chosen ? chosen.id : p.id;
      o.echo.checked = p.echo;
      o.find.hidden = named;
      var using = track && NAMES[inUse(track, devices)];
      o.note.textContent = [
        problem,
        using ? 'In use: ' + using + '.' : '',
        p.id && !chosen && named ? 'The chosen one is not there, so the default one is used.' : '',
        kind() === 'bluetooth' ? SLOW : '',
        routes(devices) ? 'On Android an entry sets sound and microphone together. To listen in Bluetooth headphones and ' +
          'record with the phone, try Speakerphone with echo cancellation off.' : '',
        named ? '' : 'Names appear after a call, or tap Find microphones.'
      ].filter(Boolean).join(' ');
    }
    async function refresh() { devices = await list(o.md); render(); return devices; }
    function save() {
      var id = o.select.value, d = devices.filter(function (x) { return x.id === id; })[0];
      if (!id) store(KEY, '');
      else if (d) store(KEY, JSON.stringify({ id: d.id, label: d.label }));
      store(ECHO_KEY, o.echo.checked ? '1' : '0');
      problem = '';
      render();
      if (o.changed) o.changed();
    }

    o.select.onchange = save;
    o.echo.onchange = save;
    o.find.onclick = async function () {            // names are only listed once the microphone was allowed
      problem = '';
      try {
        var stream = await o.md.getUserMedia({ audio: { echoCancellation: false } });    // no call mode for a look
        await refresh();
        stream.getTracks().forEach(function (t) { t.stop(); });
      } catch (e) {
        problem = 'Microphone not available: ' + (refused(e) ? 'permission denied.' : e.message);
        render();
      }
    };
    if (o.md && o.md.addEventListener) {
      o.md.addEventListener('devicechange', function () {
        refresh().then(function () { if (o.devicesChanged) o.devicesChanged(); });
      });
    }
    render();
    refresh();

    return {
      refresh: refresh,
      use: function (t) { track = t || null; render(); },
      kind: kind,
      devices: function () { return devices; }
    };
  }

  var api = { kindOf: kindOf, prefs: prefs, constraints: constraints, list: list, open: open, inUse: inUse,
              describe: describe, report: report, panel: panel, SLOW: SLOW };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.TutorMic = api;
})(typeof window !== 'undefined' ? window : this);
