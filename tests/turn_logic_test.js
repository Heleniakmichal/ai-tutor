// Node tests for web/turn.js (end phrase matcher + turn accumulator). Run by tests/test_server.py
// (class EndPhraseFrontendTests) or directly: node tests/turn_logic_test.js
const assert = require('assert');
const path = require('path');
const T = require(path.join(__dirname, '..', 'web', 'turn.js'));
const P = "that's over for now";
const m = (s, p) => T.matchEndPhrase(s, p === undefined ? P : p);
let n = 0;
const ok = (cond, msg) => { n++; assert(cond, msg); };

// ---- positive: exact + Whisper variants; the phrase is stripped, trailing punctuation too
const positives = [
  ["I went to the park yesterday. That's over for now.", 'I went to the park yesterday.'],
  ["I went to the park yesterday that is over for now", 'I went to the park yesterday'],
  ["I went to the park yesterday, thats over for now!", 'I went to the park yesterday'],
  ["I went to the park yesterday. That’s over for now", 'I went to the park yesterday.'],
  ["I like coffee. That's overfor now.", 'I like coffee.'],
  ["I like coffee. THAT'S OVER FOR NOW", 'I like coffee.'],
  ["I like coffee. That is a over for now.", 'I like coffee.'],
  ["I like coffee. That's over for no.", 'I like coffee.'],
  ["I like coffee. That's over, for now.", 'I like coffee.'],
  ["I like coffee. That's over for now...", 'I like coffee.'],
  ["I like coffee. That over for now.", 'I like coffee.'],
  ["I like coffee. That's all over for now.", 'I like coffee.'],
  ["I like coffee. That's over four now.", 'I like coffee.'],
  ["I like coffee, and tea. That's over for now. Thank you.", 'I like coffee, and tea.'],   // trailing filler
  ["I like coffee. That's over for now, okay?", 'I like coffee.'],
  ["I like coffee. That's over for now. Thanks. Bye.", 'I like coffee.'],                    // two fillers
  ["Yes. That's over for now", 'Yes.'],
  ["Do you like it? That's over for now.", 'Do you like it?'],                               // question mark is content
];
positives.forEach(([text, before]) => {
  const r = m(text);
  ok(r.matched, 'should match: ' + text + ' ' + JSON.stringify(r));
  ok(!r.empty, 'not empty: ' + text);
  assert.strictEqual(r.before, before, 'before for: ' + text + ' -> ' + JSON.stringify(r.before)); n++;
});

// phrase split across two segments joins with a space and still matches
ok(m("I think we should go that's over" + ' ' + 'for now').matched, 'joined across segments');

// ---- negative: phrase in the middle, other endings, near misses
const negatives = [
  "That's over for now is what he said to me yesterday",
  "I said that's over for now because I was tired",
  "I think that's over for now, but I am not sure about tomorrow",
  "That's all for now",
  "That's it for now",
  "That's over for today",
  "I went to the park yesterday and it was great",
  "That's over",
  "for now",
  "Thank you",
  "It is over for the moment, I think",
  "",
  "...",
];
negatives.forEach((text) => { const r = m(text); ok(!r.matched, 'should NOT match: ' + JSON.stringify(text) + ' ' + JSON.stringify(r)); });

// the phrase alone: matched but empty -> caller must not start a turn
['That\'s over for now.', "that's over for now", "Thats over for now. Thank you.", "Okay, that's over for now"].forEach((s) => {
  const r = m(s); ok(r.matched && r.empty, 'phrase alone is ignored: ' + s + ' ' + JSON.stringify(r));
});

// near-miss distance is reported for the logs (not matched but small)
ok(m('I like coffee. That is over for the day').edits <= 8, 'edits reported');
ok(m('I like coffee. That is over for the day').matched === false, 'for the day is not the phrase');

// custom phrase (configurable) and empty phrase
ok(m('I am tired. Over and out.', 'over and out').matched, 'custom phrase');
ok(m('I am tired. Over and out.', 'over and out').before === 'I am tired.', 'custom phrase stripped');
ok(!m('I am tired. That\'s over for now', 'over and out').matched, 'other phrase does not match custom one');
ok(!m('anything', '').matched, 'empty phrase never matches');
ok(!m('anything', '   ').matched, 'blank phrase never matches');
// a hundred random sentences never match
const words = 'the a go went park coffee tea like yesterday today tomorrow i you we over for now that is it all done finished fine okay'.split(' ');
let seed = 7; const rnd = () => (seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff;
let falsePos = 0;
for (let k = 0; k < 2000; k++) {
  const len = 3 + Math.floor(rnd() * 12), w = [];
  for (let q = 0; q < len; q++) w.push(words[Math.floor(rnd() * words.length)]);
  const s = w.join(' '); const r = m(s);
  // only sentences that genuinely end with (a near copy of) the phrase may match
  if (r.matched && !/(that'?s?|that is)\s+(a\s+|all\s+)?over\s+(for|four)\s+(now|no)(\s+(okay|ok|so|yeah|yes|right|please))*$/i.test(s) && !/that\s+over\s+for\s+now/.test(s)) { falsePos++; console.log('false positive:', s); }
}
ok(falsePos === 0, 'false positives on random word salad: ' + falsePos);

// ---- accumulator: ordering, pending, phrase, send button, timeout
function acc(o) { return T.createAccumulator(Object.assign({ phrase: P, timeoutMs: 10000 }, o || {})); }
let a = acc();
ok(a.check(0, false) === null, 'empty buffer: nothing');
let i0 = a.addSegment(1000), i1 = a.addSegment(5000);
ok(a.check(5100, false) === null, 'pending segments: wait');
a.resolve(i1, { text: "that's over for now.", sttMs: 1900 });                  // reply of segment 1 arrives FIRST
ok(a.check(7000, false) === null, 'out-of-order: still waiting for segment 0');
a.resolve(i0, { text: 'I want to tell you about my weekend', sttMs: 2100 });
let r = a.check(7100, false);
ok(r && r.action === 'phrase' && r.text === 'I want to tell you about my weekend', 'out-of-order replies are joined in order: ' + JSON.stringify(r));
ok(r.segments === 2 && r.sttMs.length === 2 && r.edits === 0, 'stats');

// a pause (segment boundary) never ends the turn; speaking blocks the decision
a = acc(); i0 = a.addSegment(0); a.resolve(i0, { text: 'Yesterday I went to', sttMs: 1800 }); a.noteVoice(900);
ok(a.check(2000, false) === null, '1 s pause does not send');
ok(a.check(3500, false) === null, '3 s pause does not send');
ok(a.check(9000, true) === null, 'still speaking: never decide');
i1 = a.addSegment(4000); a.resolve(i1, { text: 'the cinema with my friend. That is over for now', sttMs: 2000 }); a.noteVoice(4000);
r = a.check(4100, false);
ok(r.action === 'phrase' && r.text === 'Yesterday I went to the cinema with my friend.', 'one text for both parts: ' + JSON.stringify(r));
// phrase said, but the learner is already speaking the next segment: wait
a = acc(); i0 = a.addSegment(0); a.resolve(i0, { text: "Hello there. That's over for now." }); a.noteVoice(500);
ok(a.check(1500, true) === null, 'speaking again: wait');
ok(a.check(1600, false).action === 'phrase', 'then send');
// phrase alone -> ignored and cleared (no empty turn)
a = acc(); i0 = a.addSegment(0); a.resolve(i0, { text: "That's over for now." });
r = a.check(100, false); ok(r.action === 'ignore' && r.reason === 'phrase_alone' && !a.active(), 'phrase alone ignored');
// junk-only segments are dropped silently
a = acc(); i0 = a.addSegment(0); a.resolve(i0, { text: '', dropped: true });
ok(a.check(100, false) === null && !a.active(), 'dropped segment leaves nothing');
a = acc(); i0 = a.addSegment(0); a.fail(i0);
ok(a.check(100, false) === null && !a.active(), 'failed segment leaves nothing');

// timeout fallback
a = acc({ timeoutMs: 2500 }); i0 = a.addSegment(0); a.resolve(i0, { text: 'I would like to order a coffee and' }); a.noteVoice(1000);
ok(a.countdownMs(2000, false) === 1500, 'countdown ' + a.countdownMs(2000, false));
ok(a.countdownMs(2000, true) === null, 'no countdown while speaking');
ok(a.check(3400, false) === null, 'not yet');
r = a.check(3500, false);
ok(r && r.action === 'timeout' && r.text === 'I would like to order a coffee and' && r.sinceVoiceMs === 2500, 'timeout sends what is there: ' + JSON.stringify(r));
// timeout waits for a pending segment (its words may be the last)
a = acc({ timeoutMs: 2500 }); i0 = a.addSegment(0); a.noteVoice(100); i1 = a.addSegment(1000); a.resolve(i0, { text: 'first part' });
ok(a.check(9000, false) === null, 'pending segment blocks the timeout');
a.resolve(i1, { text: 'second part' }); r = a.check(9000, false);
ok(r.action === 'timeout' && r.text === 'first part second part', 'then timeout sends both');
// the timeout is counted from the last voice, so more speech postpones it
a = acc({ timeoutMs: 2500 }); i0 = a.addSegment(0); a.resolve(i0, { text: 'I am thinking' }); a.noteVoice(1000);
a.noteVoice(3000);
ok(a.check(5000, false) === null, 'voice at 3000 postpones the timeout');
ok(a.check(5500, false).action === 'timeout', 'timeout 2.5 s after the last voice');

// send button
a = acc(); i0 = a.addSegment(0); a.resolve(i0, { text: 'Please send this now' }); a.noteVoice(100);
ok(a.check(300, false) === null, 'no auto send');
a.requestSend('button'); r = a.check(300, false);
ok(r.action === 'button' && r.text === 'Please send this now', 'button sends immediately');
a = acc(); i0 = a.addSegment(0); a.noteVoice(100); a.requestSend('button');
ok(a.check(300, false) === null, 'button waits for the pending segment');
a.resolve(i0, { text: 'last words' }); ok(a.check(400, false).text === 'last words', 'button then sends the late segment too');
a = acc(); i0 = a.addSegment(0); a.noteVoice(100); a.requestSend('button'); a.resolve(i0, { text: '', dropped: true });
ok(a.check(400, false).action === 'ignore', 'button with only junk: nothing to send');
// button + phrase at the end: phrase is still stripped
a = acc(); i0 = a.addSegment(0); a.resolve(i0, { text: "Stuff to say. That's over for now" }); a.requestSend('button');
ok(a.check(10, false).text === 'Stuff to say.', 'phrase stripped on the button path as well');

// clear / reset
a = acc(); i0 = a.addSegment(0); a.resolve(i0, { text: 'discard me' }); a.requestSend('button'); a.reset();
ok(!a.active() && a.text() === '' && a.check(50000, false) === null, 'reset clears text and a pending Send');
ok(a.resolve(i0, { text: 'late reply' }) === false && a.text() === '', 'a reply for a cleared segment is ignored');
// hard cap on the text length
a = acc({ maxChars: 50 }); i0 = a.addSegment(0); a.resolve(i0, { text: 'x'.repeat(60) + ' words' });
ok(a.check(10, false).action === 'limit', 'text cap forces a send');
// reconfigure the phrase at runtime
a = acc(); a.configure({ phrase: 'over and out' }); i0 = a.addSegment(0); a.resolve(i0, { text: 'Hi there. Over and out.' });
ok(a.check(1, false).action === 'phrase', 'configured phrase');

console.log('turn logic ok (' + n + ' checks)');
