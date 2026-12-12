/* End-of-utterance PHRASE logic for the voice call. Pure logic (no DOM / audio / network) so it can be
 * unit-tested under node. Works as a browser global (window.TutorTurn) and as a CommonJS module.
 *
 *  - matchEndPhrase(text, phrase): does the accumulated transcript END with the end phrase? Tolerant to
 *    case, punctuation, "that's" / "that is" / "thats", spacing slips ("overfor now") and small ASR errors
 *    (fuzzy, at most ~20 % of the phrase's letters), plus up to two trailing filler words ("thanks", "ok").
 *    A phrase in the MIDDLE of the text never matches.
 *  - createAccumulator(): keeps the ordered segment transcripts of ONE turn and decides, from the clock
 *    and the state, when the turn must be sent: by phrase, by silence timeout, or by the Send button. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.TutorTurn = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var DEFAULT_PHRASE = "that's over for now";
  var FILLER_RE = /(?:^|[\s,.!?;:…-])(?:thank you|thanks|okay|ok|please|bye|goodbye|yes|yeah|alright|right|so|um|uh|hmm)[\s.,!?;:…-]*$/i;
  var CONTRACT = 'that|it|he|she|there|what|here|who';

  function hasContent(s) { return /[A-Za-z0-9]{2}/.test(s || ''); }

  /* lowercase letters/digits only (apostrophes, spaces, punctuation dropped) + index map into the original */
  function squash(s) {
    var str = '', map = [], i, c;
    for (i = 0; i < s.length; i++) {
      c = s.charAt(i).toLowerCase();
      if (c.length === 1 && /[a-z0-9]/.test(c)) { str += c; map.push(i); }
    }
    return { str: str, map: map };
  }

  /* "that's over for now" -> squashed variants ["thatsoverfornow", "thatisoverfornow"] */
  function phraseVariants(phrase) {
    var p = String(phrase || '').toLowerCase().replace(/[’‘`]/g, "'");
    var a = p.replace(new RegExp('\\b(' + CONTRACT + ")'s\\b", 'g'), '$1 is');   // expanded
    var b = p.replace(new RegExp('\\b(' + CONTRACT + ') is\\b', 'g'), '$1s');    // contracted (apostrophe dropped by squash)
    var out = [], seen = {};
    [p, a, b].forEach(function (v) {
      var q = squash(v).str;
      if (q && !seen[q]) { seen[q] = 1; out.push(q); }
    });
    return out;
  }

  /* Best alignment of `target` against a SUFFIX of `s` (free start in s, must end at the end of s).
   * Returns {cost, start} with start = index into s where the aligned part begins. */
  function alignTail(target, s) {
    var m = target.length, n = s.length;
    var w = Math.min(n, m + Math.ceil(m * 0.3) + 2);   // only the tail can matter
    var off = n - w, i, j;
    var prevC = [], prevS = [], curC, curS;
    for (j = 0; j <= w; j++) { prevC[j] = 0; prevS[j] = j; }
    for (i = 1; i <= m; i++) {
      curC = [i]; curS = [0];
      for (j = 1; j <= w; j++) {
        var sub = prevC[j - 1] + (target.charAt(i - 1) === s.charAt(off + j - 1) ? 0 : 1);
        var up = prevC[j] + 1, left = curC[j - 1] + 1;
        if (sub <= up && sub <= left) { curC[j] = sub; curS[j] = prevS[j - 1]; }
        else if (up <= left) { curC[j] = up; curS[j] = prevS[j]; }
        else { curC[j] = left; curS[j] = curS[j - 1]; }
      }
      prevC = curC; prevS = curS;
    }
    return { cost: prevC[w], start: off + prevS[w] };
  }

  function maxEditsFor(len) { return Math.min(3, Math.floor(len * 0.2)); }

  function matchOnce(text, variants, maxEdits) {
    var sq = squash(text), best = null;
    if (!sq.str) return { cost: 99 };
    variants.forEach(function (t) {
      var a = alignTail(t, sq.str);
      var limit = maxEdits == null ? maxEditsFor(t.length) : maxEdits;
      if (!best || a.cost < best.cost) best = { cost: a.cost, start: a.start, limit: limit };
    });
    if (best.cost > best.limit) return { cost: best.cost };
    var idx = sq.map[Math.min(best.start, sq.map.length - 1)];
    while (idx > 0 && /[A-Za-z0-9'’]/.test(text.charAt(idx - 1))) idx--;   // never cut inside a word
    return { cost: best.cost, idx: idx };
  }

  function cleanBefore(s) { return s.replace(/[\s,;:\-–—…]+$/, '').replace(/^\s+/, ''); }

  /* -> { matched, edits, before, empty, filler }
   *   matched: text ends with the phrase (fuzzy). before: the text in front of it, trailing separators cut.
   *   empty: matched but nothing but the phrase was said (caller must not start a turn).
   *   edits: best edit distance found over the tail (also when not matched: useful to spot near misses). */
  function matchEndPhrase(text, phrase, opts) {
    var variants = phraseVariants(phrase == null ? DEFAULT_PHRASE : phrase);
    var maxEdits = opts && opts.maxEdits != null ? opts.maxEdits : null;
    var t = String(text || ''), best = 99;
    if (!variants.length) return { matched: false, edits: 99, before: null, empty: false, filler: 0 };
    for (var filler = 0; filler <= 2; filler++) {
      var r = matchOnce(t, variants, maxEdits);
      if (r.cost < best) best = r.cost;
      if (r.idx != null) {
        var before = cleanBefore(t.slice(0, r.idx));
        var rest = before.toLowerCase().replace(/\b(?:okay|ok|so|um|uh|er|ah|hmm|well|alright)\b/g, ' ');
        return { matched: true, edits: r.cost, before: before, empty: !hasContent(rest), filler: filler };   // "Okay, <phrase>" = phrase alone
      }
      var m = FILLER_RE.exec(t);
      if (!m) break;
      t = t.slice(0, m.index);          // drop the filler word and the separator in front of it
      if (!t.trim()) break;
    }
    return { matched: false, edits: best, before: null, empty: false, filler: 0 };
  }

  /* One turn's ordered segments. All time values are ms from one monotonic clock chosen by the caller. */
  function createAccumulator(opts) {
    var o = Object.assign({ phrase: DEFAULT_PHRASE, timeoutMs: 10000, maxChars: 3500 }, opts || {});
    var segs = [], nextIdx = 0, sendReq = null, lastVoicedAt = null;

    function pending() { return segs.filter(function (s) { return s.state === 'pending'; }).length; }
    function text() {
      return segs.filter(function (s) { return s.state === 'done' && s.text; })
        .map(function (s) { return s.text.trim(); }).join(' ').replace(/\s+/g, ' ').trim();
    }
    function find(i) { for (var k = 0; k < segs.length; k++) if (segs[k].i === i) return segs[k]; return null; }
    function reset() { segs = []; sendReq = null; lastVoicedAt = null; }
    function stats() {
      return {
        segments: segs.filter(function (s) { return s.state === 'done'; }).length,
        dropped: segs.filter(function (s) { return s.state === 'dropped'; }).length,
        failed: segs.filter(function (s) { return s.state === 'failed'; }).length,
        sttMs: segs.filter(function (s) { return s.state === 'done' || s.state === 'dropped'; })
          .map(function (s) { return s.sttMs; }).filter(function (v) { return typeof v === 'number'; })
      };
    }

    return {
      configure: function (c) {
        if (c.phrase != null && String(c.phrase).trim()) o.phrase = String(c.phrase).trim();
        if (c.timeoutMs != null && c.timeoutMs > 0) o.timeoutMs = c.timeoutMs;
        if (c.maxChars != null && c.maxChars > 0) o.maxChars = c.maxChars;
      },
      get phrase() { return o.phrase; },
      get timeoutMs() { return o.timeoutMs; },
      noteVoice: function (now) { lastVoicedAt = now; },
      get lastVoicedAt() { return lastVoicedAt; },
      /* a finished audio segment was handed to the server (reply still pending) -> its index */
      addSegment: function (now) {
        var s = { i: nextIdx++, state: 'pending', text: '', sttMs: null };
        segs.push(s);
        if (lastVoicedAt == null) lastVoicedAt = now;
        return s.i;
      },
      resolve: function (i, r) {
        var s = find(i); if (!s || s.state !== 'pending') return false;
        r = r || {};
        s.sttMs = typeof r.sttMs === 'number' ? r.sttMs : null;
        if (r.dropped || !hasContent(r.text)) s.state = 'dropped';
        else { s.state = 'done'; s.text = String(r.text).trim(); }
        return true;
      },
      fail: function (i) { var s = find(i); if (!s || s.state !== 'pending') return false; s.state = 'failed'; return true; },
      pending: pending,
      text: text,
      count: function () { return segs.length; },
      /* texts in order for the live bubble: [{text, state}] */
      view: function () { return segs.map(function (s) { return { text: s.text, state: s.state }; }); },
      hasContent: function () { return hasContent(text()); },
      active: function () { return segs.length > 0; },
      requestSend: function (kind) { sendReq = kind || 'button'; },
      get sendRequested() { return sendReq; },
      stats: stats,
      reset: reset,
      /* ms until the silence timeout fires (null when there is nothing to send or the learner is talking) */
      countdownMs: function (now, hearing) {
        if (hearing || !hasContent(text()) || lastVoicedAt == null) return null;
        return Math.max(0, o.timeoutMs - (now - lastVoicedAt));
      },
      /* Decide what to do NOW. Returns null (keep waiting) or
       *   { action: 'phrase'|'button'|'timeout'|'limit', text, edits, ...stats }  -> send `text` as ONE turn
       *   { action: 'ignore', reason }                                           -> nothing to send, buffer cleared
       * Never decides while a segment is still being transcribed (its words might be the last ones) or while
       * the learner is talking, so a turn is never sent with a missing tail. */
      check: function (now, hearing) {
        if (!segs.length) { sendReq = null; return null; }
        if (hearing || pending() > 0) return null;
        var txt = text(), m = matchEndPhrase(txt, o.phrase), st = stats(), out;
        if (m.matched) {
          if (m.empty) { reset(); return { action: 'ignore', reason: 'phrase_alone' }; }
          out = { action: 'phrase', text: m.before, edits: m.edits };
        } else if (!hasContent(txt)) {
          var asked = sendReq; reset();                                               // only junk/failed segments
          return asked ? { action: 'ignore', reason: 'nothing' } : null;
        } else if (sendReq) {
          out = { action: sendReq, text: txt, edits: m.edits };
        } else if (txt.length >= o.maxChars) {
          out = { action: 'limit', text: txt, edits: m.edits };
        } else if (lastVoicedAt != null && now - lastVoicedAt >= o.timeoutMs) {
          out = { action: 'timeout', text: txt, edits: m.edits };
        } else return null;
        out.segments = st.segments; out.dropped = st.dropped; out.failed = st.failed; out.sttMs = st.sttMs;
        out.sinceVoiceMs = lastVoicedAt == null ? null : Math.max(0, Math.round(now - lastVoicedAt));
        return out;
      }
    };
  }

  return { matchEndPhrase: matchEndPhrase, createAccumulator: createAccumulator, DEFAULT_PHRASE: DEFAULT_PHRASE, hasContent: hasContent };
});
