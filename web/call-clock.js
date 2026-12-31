/* The call's clock. The page's own timers slow down to about once a second (later once a minute) while it is hidden or the
 * screen is off, which starves the listening loop. app.js loads this file twice: as an AudioWorklet module, which reports
 * the loudness of the microphone every ~30 ms from the audio thread, and as a dedicated worker, whose timers keep their
 * pace. */
/* global registerProcessor, AudioWorkletProcessor, sampleRate */
(function () {
  'use strict';

  if (typeof registerProcessor === 'function') {
    registerProcessor('mic-level', class extends AudioWorkletProcessor {
      constructor() {
        super();
        this.sum = 0;
        this.samples = 0;
      }
      process(inputs) {
        const channel = inputs[0] && inputs[0][0];                  // missing = silence: time still passes
        if (channel) for (let i = 0; i < channel.length; i++) this.sum += channel[i] * channel[i];
        this.samples += channel ? channel.length : 128;
        if (this.samples >= sampleRate * 0.03) {
          this.port.postMessage({ rms: Math.sqrt(this.sum / this.samples), ms: (1000 * this.samples) / sampleRate });
          this.sum = 0;
          this.samples = 0;
        }
        return true;
      }
    });
    return;
  }

  // worker: {every: ms} -> {tick: true} again and again (0 stops); {after: ms, id} -> {id} once
  var ticking = 0;
  self.onmessage = function (e) {
    var m = e.data;
    if (m.every != null) {
      clearInterval(ticking);
      if (m.every) ticking = setInterval(function () { self.postMessage({ tick: true }); }, m.every);
    } else if (m.after != null) {
      setTimeout(function () { self.postMessage({ id: m.id }); }, m.after);
    }
  };
})();
