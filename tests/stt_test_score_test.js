'use strict';
// Node checks of web/stt-test-score.js: how word errors are counted on /stt-test, how a take is cut as a call would cut
// it, and the times. Run by tests/test_stt_test.py.
const assert = require('assert');
const path = require('path');
const S = require(path.join(__dirname, '..', 'web', 'stt-test-score.js'));
const Vad = require(path.join(__dirname, '..', 'web', 'vad.js'));

const errors = (ref, hyp) => S.score(ref, hyp).errors;
const same = (ref, hyp) => assert.strictEqual(errors(ref, hyp), 0,
  `${ref} | ${hyp} -> ${S.normalise(ref).join(' ')} | ${S.normalise(hyp).join(' ')}`);

// ---- what is not an error
same('Yes, I think so.', 'yes i think so');
same('Well... let me think.', 'Well, um, let me, uh, think');
same('So, um, what I did was... I measured it.', 'So what I did was I measured it');
same('more than ten years', 'more than 10 years');
same('more than 10 years', 'more than ten years');
same('two hundred and five users', '205 users');
same('a hundred requests', '100 requests');
same('2,500 products', 'two thousand five hundred products');
same('in twenty twenty four', 'in 2024');
same('it takes 3.5 seconds', 'it takes three point five seconds');
same('twenty-five percent', '25%');
same('the second step', 'the 2nd step');
same("I don't know, it's fine.", 'I do not know it is fine');
same("we won't, we can't", 'we will not we cannot');
same("let's do it", 'let us do it');
same("I'm sure we've seen it", 'I am sure we have seen it');
same("the user's phone", 'the users phone');
same('I am okay, all right?', "I'm ok alright");
same('the product catalogue', 'the product catalog');
same('We use OpenTelemetry to trace.', 'We use open telemetry to trace');
same('open telemetry', 'OpenTelemetry');
same('into a PWA, so', 'into a P W A so');
same('into a PWA', 'into a P.W.A.');
same('moved it to Next.js.', 'moved it to next JS');
same('moved it to Next.js.', 'moved it to Nextjs');
same('moved it to Next.js.', 'moved it to next dot js');
same('a web developer', 'a webdeveloper');
same('as an AI architect', 'as an A.I. architect');

// ---- what is
assert.strictEqual(errors('Yes, I think so.', ''), 4);
assert.strictEqual(errors('Yes, I think so.', 'Yes I thing so'), 1);
assert.strictEqual(errors('Yes, I think so.', 'Yes I so'), 1);
assert.strictEqual(errors('Yes, I think so.', 'Yes I really think so'), 1);
assert.strictEqual(errors('moved to Next.js.', 'moved to next judges'), 2);
assert.strictEqual(errors('ten years', 'two years'), 1);
assert.strictEqual(errors('No, not really.', 'Now not really'), 1);
assert.strictEqual(errors('I can go', "I can't go"), 1);
assert.deepStrictEqual(S.score('Latency matters.', 'Latency matter.'), { errors: 1, words: 2 });
assert.strictEqual(S.wordErrors([], ['a', 'b']), 2);
assert.deepStrictEqual(S.normalise('One, two and three.'), ['1', '2', 'and', '3']);
assert.deepStrictEqual(S.normalise('a five year plan'), ['a', '5', 'year', 'plan']);
assert.deepStrictEqual(S.normalise('one hundred and twenty one'), ['121']);
assert.deepStrictEqual(S.normalise('um, uh, erm'), []);

// ---- a take, cut as a call cuts it
const RATE = S.RATE;
function take(parts) {                       // [[seconds, loud], ...]
  const out = [];
  for (const [seconds, loud] of parts) {
    for (let i = 0; i < Math.round(seconds * RATE); i++) out.push((i % 2 ? 1 : -1) * (loud ? 0.1 : 0.001));
  }
  return Float32Array.from(out);
}
const near = (a, b, what) => assert.ok(Math.abs(a - b) <= 0.06 * RATE, `${what}: ${a / RATE} s, expected ${b / RATE} s`);

let cut = S.cutLikeTheCall(take([[0.5, false], [2, true], [2, false]]), Vad.createVad);
assert.strictEqual(cut.segments.length, 1);
near(cut.speechEnd, 2.5 * RATE, 'end of speech');
near(cut.audio.length, 3.4 * RATE, 'cut 900 ms after it');
assert.strictEqual(cut.segments[0].to, cut.audio.length);

// stopped right after the last word: the pause is added as silence
cut = S.cutLikeTheCall(take([[0.5, false], [2, true]]), Vad.createVad);
near(cut.speechEnd, 2.5 * RATE, 'end of speech');
near(cut.audio.length, 3.4 * RATE, 'padded pause');
assert.strictEqual(cut.audio[cut.audio.length - 1], 0);

// a hesitation longer than the call's pause makes two segments, a shorter one does not
cut = S.cutLikeTheCall(take([[0.3, false], [1, true], [1.5, false], [1, true], [1.2, false]]), Vad.createVad);
assert.strictEqual(cut.segments.length, 2);
assert.strictEqual(cut.segments[1].from, cut.segments[0].to);
near(cut.speechEnd, 3.8 * RATE, 'end of the second part');
cut = S.cutLikeTheCall(take([[0.3, false], [1, true], [0.6, false], [1, true], [1.2, false]]), Vad.createVad);
assert.strictEqual(cut.segments.length, 1);

// nothing the detector takes for speech: the whole take, then the pause
cut = S.cutLikeTheCall(take([[1, false]]), Vad.createVad);
assert.strictEqual(cut.segments.length, 1);
near(cut.audio.length, 1.9 * RATE, 'whole take');

// ---- times and the summary
assert.strictEqual(S.queuedWaitMs([3.4], [500], 2.5), 1400);
// the first part is still being recognised when the second is cut
assert.strictEqual(S.queuedWaitMs([2, 3], [1500, 200], 2.1), 1600);
assert.strictEqual(S.median([]), null);
assert.strictEqual(S.median([3, 1, 2]), 2);
assert.strictEqual(S.median([4, 1, 2, 3]), 2.5);
assert.deepStrictEqual(
  S.summarise([{ errors: 1, words: 4, proc_ms: 500, audio_s: 2, wait_ms: 1000 },
               { errors: 0, words: 6, proc_ms: 500, audio_s: 3, wait_ms: 2000 }]),
  { takes: 2, errors: 1, words: 10, wer: 0.1, wait_median_ms: 1500, wait_max_ms: 2000, load_ratio: 0.2 });
assert.strictEqual(S.summarise([]).wer, null);

// ---- what the page shows: words right, higher is better
assert.strictEqual(S.percentRight(0, 264), 100);
assert.strictEqual(S.percentRight(1, 264), 99);                 // one error is never shown as 100
assert.strictEqual(S.percentRight(248, 264), 6);                // "94 % errors"
assert.strictEqual(S.percentRight(9, 4), 0);                    // more added words than words read
assert.strictEqual(S.percentRight(0, 0), null);

console.log('stt test scoring: ok');
