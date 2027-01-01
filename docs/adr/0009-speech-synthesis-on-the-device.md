# ADR 0009: Speech synthesis runs on the user's device, the server voice is the fallback

- Status: Proposed
- Date: 2027-01-01
- Amends: ADR 0003 and ADR 0004 (the engine stays Supertonic 3; the VPS and the worker now speak only what a device
  cannot), ADR 0001 (the server no longer listens while the device is being set up)

## Context

Speech is synthesised on one small VPS and a second machine at home (ADR 0004), and the target of ten users at once is
not met. Recognition already runs on the user's device (ADR 0001). A speed test page (`/tts-test`) and then an opt-in
option on the call page showed that a phone can synthesise Supertonic 3 in the browser. The owner tried the option on
their phone, judged 5 synthesis steps "perfect" and decided that the device speaks by default.

## Decision

- The browser runs **Supertonic 3 on the CPU (WASM, several threads)**, **5 steps** by default (3 and 8 stay selectable).
- It is part of the app, with **no opt-out**, like recognition. The server voice is the fallback.
- **Wait, then talk:** no conversation can be started until recognition **and** synthesis are downloaded and loaded.
  The server does not answer meanwhile. One box shows the stage and the megabytes; history and saved conversations stay
  readable, and the screen is kept awake where the browser allows it.
- **The server stands in only where the device cannot:** too weak for recognition, synthesis does not fit or load, no
  room to store it, a browser that cannot run it, remembered as too slow, a voice that only the server has, or switched
  off on the server.
- **Never locked for ever:** every step has a time limit, and ends in the device, the server, or an error with a button.
  A network failure is such an error, not a quiet switch to the server.
- **A failure during a call** still finishes in the server voice.
- **Download** (about 414 MB on top of recognition's 143 MB; no WebGPU files) once, into Cache Storage, and never during
  a call. The sign-in page announces size and licence, and the download starts after signing in. A
  browser that was signed in before sees size, licence and one *Continue* button on the call page. As for recognition,
  nothing tells Wi-Fi from mobile data: the size is shown, and the text says "better on Wi-Fi".
- **Recognition first.** Synthesis is set up only when recognition is. A device too weak for recognition does not get it.
  If memory runs out with both loaded, synthesis goes to the server and **recognition stays on the device**, so the
  user's audio does not leave the phone for a problem that moving synthesis solves.
- **Remembered per browser and model version**, with a button to try again: the model does not fit or does not load, the
  page died twice with the model working and no good call between, or synthesis took more than **twice the length of the
  audio** over two whole replies in a row. The first reply after a load, replies made in a hidden page and replies under
  3 s of audio do not count.
- **Voices:** the chosen Supertonic voice is the one the device speaks (its style file is fetched when first needed).
  Kokoro and Piper voices exist only on the server: the server speaks them, and the selector says so.

## Why

The owner's reasoning: the user waits longer on the first visit; in exchange, many people can use the app at the same
time at a low infrastructure cost. The download time is an accepted trade-off. How many people at once has not been
measured, and the model API is still paid for each user.

> **Owner to write:** why now.

## Measurements

The owner's phone (Redmi, Brave, WASM with 3 threads), in real calls. **A small sample: one phone, one person, a handful
of replies.** "First sound" is counted from the moment the turn is sent.

| Synthesis | First sound | Silence between pieces | Replies |
|---|---|---|---|
| Device, 3 steps | 2.9 s | | 1 |
| Device, 5 steps | 4.3 to 6.6 s | 0 to 0.6 s | 4 |
| Device, 8 steps | 7.0 s | 1.9 s | 1 |
| Server voice (measured earlier) | about 2.1 s | | |

Synthesis on this phone takes about 1.1 to 1.2 times the length of the audio.

## Alternatives

- **The server answers while the models download** (the first version of this ADR): a new user can talk at once and the
  download never blocks anyone, at the price of server synthesis and recognition on every first visit, and of audio
  leaving the device until it is ready.
- **Keep it an opt-in experiment:** nobody downloads 414 MB unasked and there is less to go wrong, but the server keeps
  doing nearly all synthesis.
- **Server voice first, the device only after the user agrees:** consent is explicit for every user and mobile data is
  safer, at the price of a question on first use and of fewer devices speaking for themselves.
- **Device only, no fallback:** no server synthesis to run or pay for, but weak devices and unsupported browsers would
  have no voice.

## Consequences

- On the measured phone a reply **starts later** than with the server voice (4.3 to 6.6 s against about 2.1 s).
- **A new user cannot talk until about 557 MB have arrived** and loaded. How long that takes depends on the connection;
  it was not measured on a phone.
- A later visit cannot talk until both models have loaded (a few seconds).
- Server and worker synthesise much less: only for devices that cannot, for server-only voices and after a failure in a
  call. The effect on capacity is not measured.
- One tab at a time holds the voice model: a second tab cannot start a call until the first is closed.
- The text of a reply the device speaks is not sent to the worker at home.
- Both models are in memory during a call.
- Each user gets a copy of the model, so the OpenRAIL-M use restrictions apply to them
  ([THIRD_PARTY_NOTICES](../../THIRD_PARTY_NOTICES.md)).
- One log line per call says which voice it used and why the server spoke, so the share of devices can be counted
  ([operations](../operations.md#speech-synthesis-on-the-device)).
- A page that dies while recognition runs, with both models loaded, is not counted against synthesis. Swiping the app
  away at the moment the voice is loading or synthesising is counted (hence two deaths, not one).

## Not verified

iPhone, Safari, Firefox and any second phone; memory use on a phone with 4 GB or less; battery use and heat over a long
call; the download over mobile data; whether the slow-device and page-death limits are right for real devices.
