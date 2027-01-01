/* Whether a conversation may start (docs/adr/0009): only when each of the two speech parts is either ready on this device
 * or certain to be done by the server. The parts report a state; this file alone says what a state means for the user.
 * Pure, loaded before app.js; also loads under node (tests). */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TutorGate = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // busy: wait · consent: a tap is needed · error: a problem and a button · device / server: the call may start
  var RECOGNITION = {                   // stt-client.js, its phases; 'off': the server does not offer it
    off: 'server', starting: 'busy', waiting: 'busy', downloading: 'busy', testing: 'busy', loading: 'busy',
    ready: 'device', unsupported: 'server', storage: 'server', failed: 'server', broken: 'server', error: 'error'
  };
  var SYNTHESIS = {                     // device-voice.js part(); 'off': the server does not offer it
    off: 'server', starting: 'busy', waiting: 'busy', later: 'busy', download: 'busy', load: 'busy', voice: 'busy',
    consent: 'consent', ready: 'device', unsupported: 'server', unavailable: 'server', server_voice: 'server',
    weak: 'server', failed: 'server', broken: 'server', storage: 'server', error: 'error'
  };
  var STAGE = {
    recognition: { starting: 'Starting', waiting: 'Waiting until this page is in front',
                   downloading: 'Downloading speech recognition', testing: 'Testing this device',
                   loading: 'Loading speech recognition' },
    synthesis: { starting: 'Starting', waiting: 'Starting', later: 'Waiting until this page is in front',
                 download: 'Downloading the tutor\u2019s voice', load: 'Loading the tutor\u2019s voice',
                 voice: 'Loading the chosen voice' }
  };
  var meaning = function (table, state) { return Object.prototype.hasOwnProperty.call(table, state) ? table[state] : 'error'; };

  /* recognition, synthesis: {state, loaded, total (bytes, when known)}
   * -> {locked, kind: 'error'|'consent'|'busy'|null, by: 'recognition'|'synthesis'|null,
   *     recognition, synthesis: what each means, stage: what is being done, loaded, total} */
  function decide(recognition, synthesis) {
    var out = { recognition: meaning(RECOGNITION, recognition.state), synthesis: meaning(SYNTHESIS, synthesis.state),
                locked: false, kind: null, by: null, stage: '', loaded: 0, total: 0 };
    ['error', 'consent', 'busy'].some(function (kind) {          // a problem first, then a tap, then the wait
      var by = out.recognition === kind ? 'recognition' : out.synthesis === kind ? 'synthesis' : null;
      if (by) { out.locked = true; out.kind = kind; out.by = by; }
      return !!by;
    });
    if (out.kind === 'busy') out.stage = STAGE[out.by][out.by === 'recognition' ? recognition.state : synthesis.state];
    [[recognition, out.recognition], [synthesis, out.synthesis]].forEach(function (p) {
      if (p[1] !== 'server' && p[0].total) { out.loaded += Math.min(p[0].loaded || 0, p[0].total); out.total += p[0].total; }
    });
    return out;
  }

  return { decide: decide, RECOGNITION: RECOGNITION, SYNTHESIS: SYNTHESIS };
});
