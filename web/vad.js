/* Energy-based voice-activity detector + NDJSON line splitter.
 * Pure logic (no DOM / audio APIs) so it can be unit-tested under node.
 * Works as a browser global (window.TutorVad) and as a CommonJS module. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TutorVad = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  /* push(rms, dtMs) -> null | 'speech_start' | 'speech_end' | 'speech_abort'
   *  - speech_start: rms stayed above the start threshold for startMs
   *  - speech_end:   endSilenceMs of quiet after speech with >= minVoicedMs voiced time
   *  - speech_abort: speech ended but was too short (click / cough / noise)
   * The noise floor adapts only while nobody is speaking. */
  function createVad(opts) {
    var o = Object.assign({
      startMs: 120, endSilenceMs: 800, minVoicedMs: 350,
      startMult: 4, stopMult: 2.2, startFloor: 0.02, stopFloor: 0.012, initNoise: 0.006
    }, opts || {});
    var s = { noise: o.initNoise, inSpeech: false, above: 0, below: 0, voiced: 0 };

    function startThr() { return Math.max(o.startFloor, s.noise * o.startMult); }
    function stopThr() { return Math.max(o.stopFloor, s.noise * o.stopMult); }

    return {
      push: function (rms, dt) {
        if (!s.inSpeech) {
          if (rms > startThr()) {
            s.above += dt;
          } else {
            s.above = 0;
            s.noise = s.noise * 0.97 + Math.min(rms, s.noise * 3 + 0.002) * 0.03;
          }
          if (s.above >= o.startMs) {
            s.inSpeech = true; s.voiced = s.above; s.below = 0; s.above = 0;
            return 'speech_start';
          }
          return null;
        }
        if (rms > stopThr()) { s.voiced += dt; s.below = 0; } else { s.below += dt; }
        if (s.below >= o.endSilenceMs) {
          var long = s.voiced >= o.minVoicedMs;
          s.inSpeech = false; s.above = 0; s.below = 0; s.voiced = 0;
          return long ? 'speech_end' : 'speech_abort';
        }
        return null;
      },
      /* Treat the user as already speaking (barge-in handover). */
      forceSpeech: function () { s.inSpeech = true; s.above = 0; s.below = 0; s.voiced = o.startMs; },
      reset: function () { s.inSpeech = false; s.above = 0; s.below = 0; s.voiced = 0; },
      get inSpeech() { return s.inSpeech; },
      get noise() { return s.noise; },
      thresholds: function () { return { start: startThr(), stop: stopThr() }; }
    };
  }

  /* Has the system silenced the microphone (not: is the room quiet)? push(dead, listening, dtMs) -> true ONCE, after `ms`
   * of unbroken digital silence while the page is supposed to be listening. A new watch = a new chance. */
  function createDeadMicWatch(ms) {
    var run = 0, fired = false;
    return {
      push: function (dead, listening, dt) {
        run = dead && listening ? run + dt : 0;
        if (fired || run < ms) return false;
        fired = true;
        return true;
      }
    };
  }

  /* Incremental NDJSON parser: feed(textChunk) -> array of parsed objects. */
  function createLineParser() {
    var buf = '';
    return {
      feed: function (chunk) {
        buf += chunk;
        var out = [], i;
        while ((i = buf.indexOf('\n')) >= 0) {
          var line = buf.slice(0, i).trim();
          buf = buf.slice(i + 1);
          if (!line) continue;
          try { out.push(JSON.parse(line)); } catch (e) { /* ignore a corrupt line */ }
        }
        return out;
      },
      flush: function () {
        var line = buf.trim(); buf = '';
        if (!line) return [];
        try { return [JSON.parse(line)]; } catch (e) { return []; }
      }
    };
  }

  /* Pick the best MediaRecorder container this browser can produce.
   * Android/Chrome/Firefox: webm+opus; iOS Safari: mp4 (AAC). The server accepts any via ffmpeg. */
  function pickRecorderMime(MR) {
    var prefs = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm', 'audio/ogg;codecs=opus'];
    if (!MR || typeof MR.isTypeSupported !== 'function') return '';
    for (var i = 0; i < prefs.length; i++) if (MR.isTypeSupported(prefs[i])) return prefs[i];
    return '';
  }

  return { createVad: createVad, createDeadMicWatch: createDeadMicWatch, createLineParser: createLineParser,
           pickRecorderMime: pickRecorderMime };
});
