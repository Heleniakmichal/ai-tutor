/* The pure part of the recognition comparison page (/stt-test): how word errors are counted, how a recording is cut as a
 * call would cut it, and the times. No DOM; also loads under node (tests/stt_test_score_test.js). */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TutorSttScore = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // ---------------------------------------------------------------- normalisation: applied to both sides alike
  var FILLERS = { um: 1, uh: 1, uhm: 1, umm: 1, uhh: 1, erm: 1, er: 1, hm: 1, hmm: 1, mm: 1, mhm: 1 };
  var SPELLINGS = {                  // one written form for spellings that sound the same
    ok: 'okay', alright: 'all right', gonna: 'going to', wanna: 'want to', cannot: 'can not',
    catalogue: 'catalog', catalogues: 'catalogs', optimise: 'optimize', optimised: 'optimized', analyse: 'analyze',
    analysed: 'analyzed', behaviour: 'behavior', colour: 'color', organisation: 'organization', realise: 'realize',
    '1st': 'first', '2nd': 'second', '3rd': 'third', '4th': 'fourth', '5th': 'fifth', '6th': 'sixth', '7th': 'seventh',
    '8th': 'eighth', '9th': 'ninth', '10th': 'tenth'
  };
  var UNITS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve',
               'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen'];
  var TENS = { twenty: 20, thirty: 30, forty: 40, fifty: 50, sixty: 60, seventy: 70, eighty: 80, ninety: 90 };
  var SCALES = { thousand: 1e3, million: 1e6, billion: 1e9 };

  function unit(w) { var i = UNITS.indexOf(w); return i < 0 ? null : i; }

  /* Reads one number written in words from tokens[i] on -> [value, next index], or null. "twenty twenty four" stays two
   * numbers (20, 24); the alignment then accepts it for "2024", which is the same digits. */
  function readNumber(t, i) {
    var total = 0, part = 0, j = i, last = '', w;        // last: what kind of word was read
    if (t[i] === 'a' && (t[i + 1] === 'hundred' || SCALES[t[i + 1]])) { part = 1; j = i + 1; last = 'unit'; }
    for (; j < t.length; j++) {
      w = t[j];
      if (unit(w) !== null) {
        var u = unit(w);
        if (last === 'unit' || (last === 'tens' && (u === 0 || u > 9))) break;
        part += u; last = 'unit';
      } else if (TENS.hasOwnProperty(w)) {
        if (last === 'unit' || last === 'tens') break;
        part += TENS[w]; last = 'tens';
      } else if (w === 'hundred' && (last === 'unit' || last === 'tens')) { part *= 100; last = 'hundred'; }
      else if (SCALES.hasOwnProperty(w) && last && last !== 'scale') { total += part * SCALES[w]; part = 0; last = 'scale'; }
      else if (w === 'and' && (last === 'hundred' || last === 'scale') && t[j + 1] !== undefined &&
               (unit(t[j + 1]) !== null || TENS.hasOwnProperty(t[j + 1]))) { continue; }
      else break;
    }
    return last ? [total + part, j] : null;
  }

  function numbers(tokens) {
    var out = [], i = 0, n, value, digits;
    while (i < tokens.length) {
      n = readNumber(tokens, i);
      if (!n) { out.push(tokens[i++]); continue; }
      value = String(n[0]); i = n[1];
      if (tokens[i] === 'point' && i + 1 < tokens.length && unit(tokens[i + 1]) !== null && unit(tokens[i + 1]) < 10) {
        digits = '';
        for (i++; i < tokens.length && unit(tokens[i]) !== null && unit(tokens[i]) < 10; i++) digits += unit(tokens[i]);
        value += '.' + digits;
      }
      out.push(value);
    }
    return out;
  }

  function normalise(text) {
    var s = String(text || '').normalize('NFKC').toLowerCase()
      .replace(/[\u2018\u2019\u02bc]/g, "'")
      .replace(/%/g, ' percent ').replace(/&/g, ' and ')
      .replace(/(\d),(?=\d{3}\b)/g, '$1')                   // 2,500
      .replace(/([a-z])\.(?=[a-z])/g, '$1')                 // next.js, p.w.a
      .replace(/\bnext dot js\b/g, 'nextjs')
      .replace(/\bcan't\b/g, 'can not').replace(/\bwon't\b/g, 'will not').replace(/n't\b/g, ' not')
      .replace(/\blet's\b/g, 'let us')
      .replace(/\b(it|that|there|what|he|she|where|who|here|how)'s\b/g, '$1 is')
      .replace(/'re\b/g, ' are').replace(/'ve\b/g, ' have').replace(/'ll\b/g, ' will').replace(/'m\b/g, ' am')
      .replace(/'d\b/g, ' would')
      .replace(/'/g, '')
      .replace(/[^a-z0-9. ]+/g, ' ')                        // punctuation, hyphens
      .replace(/\.(?!\d)/g, ' ').replace(/(^|[^0-9])\./g, '$1 ');     // a full stop, but not 3.5
    var tokens = [];
    s.split(/\s+/).forEach(function (w) {
      if (!w || FILLERS.hasOwnProperty(w)) return;
      (SPELLINGS.hasOwnProperty(w) ? SPELLINGS[w].split(' ') : [w]).forEach(function (x) { tokens.push(x); });
    });
    return numbers(tokens);
  }

  // ---------------------------------------------------------------- word errors
  var JOIN = 4;     // "P W A" for "PWA", "open telemetry" for "OpenTelemetry": the same letters, split differently = right

  /* The smallest number of substituted, missing and added words between two token lists. */
  function wordErrors(ref, hyp) {
    var d = [], i, j, k;
    for (i = 0; i <= ref.length; i++) {
      d.push(new Array(hyp.length + 1));
      for (j = 0; j <= hyp.length; j++) {
        if (!i || !j) { d[i][j] = i + j; continue; }
        var best = Math.min(d[i - 1][j - 1] + (ref[i - 1] === hyp[j - 1] ? 0 : 1), d[i - 1][j] + 1, d[i][j - 1] + 1);
        for (k = 2; k <= JOIN; k++) {
          if (k <= i && ref.slice(i - k, i).join('') === hyp[j - 1]) best = Math.min(best, d[i - k][j - 1]);
          if (k <= j && hyp.slice(j - k, j).join('') === ref[i - 1]) best = Math.min(best, d[i - 1][j - k]);
        }
        d[i][j] = best;
      }
    }
    return d[ref.length][hyp.length];
  }
  function score(reference, recognised) {
    var ref = normalise(reference);
    return { errors: wordErrors(ref, normalise(recognised)), words: ref.length };
  }

  /* What the page shows: 100 = no errors, never below 0 (added words can outnumber the words read). Rounded down, so
   * that one error is never shown as 100. */
  function percentRight(errors, words) {
    return words ? Math.max(0, Math.floor(100 * (words - errors) / words)) : null;
  }

  // ---------------------------------------------------------------- the recording, cut as the call cuts it
  var RATE = 16000, FRAME = 320;                            // 20 ms
  var PAUSE_MS = 900, MAX_SEGMENT_MS = 30000;               // app.js: SEGMENT_SILENCE_MS, MAX_SEGMENT_MS

  /* pcm: a whole take at 16 kHz. createVad: TutorVad.createVad. The call's voice detector runs over it, and a segment
   * ends after 900 ms of quiet, as in app.js (a take that stops sooner is continued with silence).
   * -> { audio: everything up to the last cut, segments: [{from, to}], speechEnd: last voiced sample } */
  function cutLikeTheCall(pcm, createVad) {
    var vad = createVad({ startMs: 120, endSilenceMs: PAUSE_MS, minVoicedMs: 350 });
    var segments = [], from = 0, at = 0, voiced = 0, lastVoiced = 0, hearing = 0, ev, i, sum;
    var frame = new Float32Array(FRAME);
    var limit = pcm.length + Math.round(RATE * (PAUSE_MS + 200) / 1000);
    while (at < pcm.length || (vad.inSpeech && at < limit)) {
      frame.fill(0);
      frame.set(pcm.subarray(Math.min(at, pcm.length), Math.min(at + FRAME, pcm.length)));
      for (sum = 0, i = 0; i < FRAME; i++) sum += frame[i] * frame[i];
      var rms = Math.sqrt(sum / FRAME);
      ev = vad.push(rms, 20);
      at += FRAME;
      if (vad.inSpeech && rms > vad.thresholds().stop) voiced = at;
      if (ev === 'speech_start') hearing = at;
      else if (ev === 'speech_end') { segments.push({ from: from, to: at }); from = at; lastVoiced = voiced; }
      else if (vad.inSpeech && (at - hearing) * 1000 / RATE > MAX_SEGMENT_MS) {
        segments.push({ from: from, to: at }); from = at; hearing = at; lastVoiced = voiced;
      }
    }
    if (!segments.length) {                 // too quiet or too short for the detector: the whole take, then the pause
      segments.push({ from: 0, to: pcm.length + Math.round(RATE * PAUSE_MS / 1000) });
      lastVoiced = pcm.length;
    }
    var end = segments[segments.length - 1].to, audio = new Float32Array(end);
    audio.set(pcm.subarray(0, Math.min(end, pcm.length)));
    return { audio: audio, segments: segments, speechEnd: lastVoiced };
  }

  /* For a model that gets one finished segment at a time: when is the last text there? Segment i can start when it is
   * cut and the one before it is done. cuts: seconds of audio at which each was cut; times: ms each took.
   * -> ms from the end of speech (seconds) to the last text */
  function queuedWaitMs(cuts, times, speechEndS) {
    var ready = 0;
    for (var i = 0; i < cuts.length; i++) ready = Math.max(cuts[i], ready) + times[i] / 1000;
    return Math.round((ready - speechEndS) * 1000);
  }

  function median(values) {
    var s = values.slice().sort(function (a, b) { return a - b; }), m = s.length >> 1;
    return !s.length ? null : s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
  }

  /* rows: the takes of one run -> the line of the results table */
  function summarise(rows) {
    var errors = 0, words = 0, proc = 0, audio = 0, waits = [];
    rows.forEach(function (r) {
      errors += r.errors; words += r.words; proc += r.proc_ms; audio += r.audio_s; waits.push(r.wait_ms);
    });
    return { takes: rows.length, errors: errors, words: words, wer: words ? errors / words : null,
             wait_median_ms: median(waits), wait_max_ms: waits.length ? Math.max.apply(null, waits) : null,
             load_ratio: audio ? proc / 1000 / audio : null };
  }

  return { normalise: normalise, wordErrors: wordErrors, score: score, percentRight: percentRight,
           cutLikeTheCall: cutLikeTheCall,
           queuedWaitMs: queuedWaitMs, median: median, summarise: summarise, RATE: RATE, PAUSE_MS: PAUSE_MS };
});
