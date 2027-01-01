# ADR 0001: Speech recognition runs on the user's device

- Status: Accepted (implemented)
- Date: 2026-12-29

## Context

The tutor is going from a single-user tool to a public web app. Server-side recognition competes for CPU with
speech synthesis on small machines, and every recording has to leave the user's device. Target: ten users at once,
at the lowest possible cost.

## Decision

- Run **Moonshine base** in the browser on the **CPU (WASM)**, on phones and desktops.
- Run a short **device test** before enabling it. A slow device uses server recognition instead.
- Send a clip to the server (`base.en`) when the on-device result is **empty**. Amended 2027-01-01: a clip with under
  0.7 s of voice and an empty result is dropped instead, by a device that has returned text before, at most twice in a
  row: a third empty result goes to the server. In production, two of 41 segments were such empty results; each took
  about 6 s on the server and produced 5 characters. A clip sent because of an empty result is dropped by the server
  when its transcript is only throat noises ("hmm", "mm"): in a test on the phone these were what still arrived.
- Trim leading silence before recognition.
- A device passes the test when it processes the 8 s test clip in at most 6 s. The result is remembered in the browser.
- The model download is a requirement of using the app, with no opt-out. The sign-in page says so. Only devices
  that are too weak use the server instead.
- Amended by [ADR 0009](0009-speech-synthesis-on-the-device.md): no conversation can be started until the model is
  downloaded and loaded. The server no longer listens meanwhile.

## Why

- Speed: 1.8 s per clip on a mid-range phone and 3.1 s on an old one. Whisper `base.en` took 5.7 s and 7.5 s.
- Privacy: when recognition runs on the device, the audio stays there.
- Cost: the server does no recognition work for capable devices.

## Measurements

Word errors out of 99, six sentences, one speaker. The two phones used different recordings.

| Model (CPU) | Download | Mid-range phone | Old phone |
|---|---|---|---|
| Moonshine base | 127 MB | 1.8 s, 5 errors | 3.1 s, 11 errors (7 from one empty result) |
| Whisper base.en | 80 MB | 5.7 s, 6 errors | 7.5 s, 2 errors |

The server (`small.en`) made 2 errors on each set.

## Alternatives

- **Whisper base.en on the device:** smaller download and better on the old phone, but too slow for conversation.
- **WebGPU:** slower than the CPU on both phones.
- **Server only:** consistent quality, but uses server CPU and uploads all audio.

## Consequences

- First use downloads about 143 MB (127 MB model plus the runtime).
- Accuracy can be lower than server recognition.
- Privacy is partial: the transcript still goes to the language model provider (Claude API), and fallback clips go
  to our server. Fallback audio must not be saved.
- On the old phone the system stopped responding after the benchmark (cause not confirmed).
- The server must send `COOP` and `COEP` headers for multi-threaded WASM.

## Not verified

iPhone, Safari, Firefox, Mac, battery use, more speakers. The empty result disappeared after trimming silence on
one clip only, so that cause is a lead and not proven.
