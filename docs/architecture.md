# Architecture

The diagram below is the **local setup** (one computer, OpenCode, Tailscale). The public server uses the same code with
the Claude API, Postgres and a Cloudflare Tunnel: see the [README](../README.md#architecture-the-public-deployment).

```
 Phone (Chrome, Android)                      This computer (Linux / WSL2)                       Cloud
 ┌──────────────────────┐   HTTPS (Tailscale)  ┌─────────────────────────────────────────┐
 │ web/ page            │  tailnet-only        │ tailscale serve  (Windows or Linux)     │
 │  mic -> VAD (JS)     │ ───────────────────► │      │ http://127.0.0.1:8765            │
 │  one utterance WebM  │                      │      ▼                                  │
 │  plays WAV chunks    │ ◄─────────────────── │ ai_tutor.server  (stdlib http.server)   │
 └──────────────────────┘   NDJSON stream      │   │ token check on EVERY route          │
                                               │   ├─► ai_tutor.stt   ffmpeg -> faster-whisper small.en (int8, CPU)
                                               │   │        text only │                  │
                                               │   ├─► ai_tutor.agent  `opencode run --agent ai-tutor-voice` ──► model provider
                                               │   │        reply text │   (READ-ONLY agent, one persisted session)   (Claude Sonnet)
                                               │   └─► ai_tutor.tts   Kokoro v1.0 (default) / Piper -> WAV per sentence
                                               └─────────────────────────────────────────┘
```

**Audio never leaves your devices.** Speech recognition and speech synthesis run on the phone, else on the computer.
What leaves them is only the *text* of
what you said (the transcript) and the tutor's reply text, sent by OpenCode to your model provider.
The phone <-> computer hop is encrypted by Tailscale/HTTPS and only reachable inside your tailnet.

## Two backends

`AI_TUTOR_AGENT` picks who writes the reply; everything around it (speech, streaming to the page, limits, sign-in) is shared.

* `opencode` (default): step 4 below, `agent.py`.
* `api` ([ADR 0005](adr/0005-claude-api-directly.md)): `api_agent.py` builds the request (system prompt = tutor instructions +
  mode; messages = the history it keeps in `state/conversations/` + `Learner: <transcript>`), checks the daily cap, and reads the
  stream of the Messages API in a thread. Finished sentences go on to step 5 as they arrive. When the page hangs up or
  interrupts, the request is closed. `claude_api.py` is the only module that knows the provider (model ids, prices, request
  parameters, errors); another provider would have to offer its `stream()` / `close()`. Prompt caching is automatic
  (`cache_control: ephemeral`, 5 minutes). Every request logs `api request ... status= input_tokens= output_tokens=
  cache_read_tokens= cache_write_tokens= searches= cost_usd= api_first_text_ms=`; a completed turn has the same numbers on its
  `turn` line.

## Saved conversations and notes (`api` backend + `AI_TUTOR_DATABASE_URL`)

[ADR 0006](adr/0006-conversations-and-notes-in-postgres.md). `db.py` holds the schema (numbered migrations, recorded in
`schema_migrations`) and all SQL: `users`, `conversations`, `messages`, `notes`, each row with the user id. `saved.py` sits
in front of the file history of `api_agent.py` and offers the same methods:

* **Reads** happen at server start and when a conversation is opened. A turn in a conversation that is in memory asks the
  database nothing; one that is not waits at most 1.5 s and otherwise goes on without the earlier messages.
* **Writes** happen after the reply in a background thread, one statement per turn (safe to repeat: the server chooses the
  message ids). Until then the turn is in `state/db-outbox.json`. A call that gets no answer for 10 s is cut: through a
  tunnel that stopped forwarding, no other timeout fires.
* The page sends `X-Conversation: <id> | new` with a turn, gets the id back in the `transcript` event, and a `store` object
  (`saving`, `reachable`, `pending`, ...) in that event, in `done` and from `GET /api/store`. `web/saved.js` (the list, the
  question, the "not saved" line) is loaded only when `GET /api/conversation` contains `store`, so the page also works with
  a server without it.
* **Notes** are read at start and about once a minute, and become the first block of the `system` prompt, together with the
  persona and with a cache breakpoint of its own; the mode text follows. Changing the mode does not invalidate the notes.

## One turn

1. The page listens with a small energy-based voice-activity detector (`web/vad.js`). A hidden page (screen off) gets
   its timers about once a second, so the detector is fed by the audio thread (`web/call-clock.js` as an AudioWorklet,
   the loudness every ~30 ms); the same file as a dedicated worker is the second clock and times the call's timeouts.
   Speech for ~120 ms starts a
   *segment*; **0.9 s of silence only closes the segment** (350 ms minimum voiced time, a segment is cut after 30 s). A pause never ends
   the turn: the turn ends with the **end phrase** (`AI_TUTOR_END_PHRASE`, default "that's over for now"), the **silence timeout**
   (`AI_TUTOR_END_TIMEOUT_MS`, default 10 s) or the **Send** button.
2. Every segment goes at once to `POST /api/segment` (WebM/Opus on Android Chrome, MP4/AAC on iOS Safari; ffmpeg decodes anything;
   2 MB, 90/min, 4 in flight) and is transcribed in the background on the one Whisper thread while you keep talking; the reply is
   JSON `{text, dropped, stt_ms, audio_s}`. Whisper's typical near-silence artefacts ("Thank you.", "you", "Bye.") are dropped when the segment was also
   short/quiet/not-speech (`segment_junk_reason`). `web/turn.js` (pure logic, tested with node) keeps the texts in segment order, matches
   the phrase at the **end** of the text (case/punctuation/spacing and small recognition errors tolerated; a phrase in the middle never matches), strips it,
   and decides when to send - never while a segment is still being transcribed or you are speaking again.
3. The accumulated text goes to `POST /api/text-turn` (JSON `{"text", "end", ...numbers for the log}`, max 4000 characters, control
   characters and newlines removed). The text becomes the user message and **nothing else**: agent, model, mode and voice come from the
   allowlisted headers / server config, and the generated agent's permissions are untouched. `POST /api/turn` (one audio upload, headers
   `X-Mode`, `X-Model`, `X-Effort`, `X-Voice`) still exists for scripts and tests: the server converts to 16 kHz mono, runs **faster-whisper `small.en`**
   (about 2-2.5 s per segment on 4 cores) and emits `transcript` / `state` events.
4. It spawns `opencode run --agent ai-tutor-voice --model <allowlisted>[#<effort>] --format json [-s <session>] "<prompt>"`. The effort (header
   `X-Effort`: `default|low|medium|high`, else HTTP 400; empty = `AI_TUTOR_EFFORT`) is an OpenCode model *variant*: `claude-agent/sonnet#low`. An explicit effort
   replaces a variant already in the configured id; `default` adds nothing. The prompt is
   the tutor instructions (`ai_tutor/prompts.py`), the mode text, and `Learner: <transcript>`. One OpenCode session is created
   on the first turn and reused (`state/voice-call-session.json`), so the tutor remembers the conversation. The page keeps the
   visible transcript itself; `GET /api/conversation` (and the `transcript` event of a turn) tell it which conversation the
   session still continues, so that it can say when older messages are no longer remembered
   ([storage](security.md#where-the-conversation-is-stored)).
5. Every `text` event of the agent is cleaned (`speech_text.spoken_summary`: no markdown/code/URLs/paths), numbers, dates,
   symbols are written out (`speech_text.prepare_for_speech`: "10:30" -> "ten thirty"), then split into sentences.
   The first chunk is capped at a clause boundary (~48 characters) so audio starts early.
6. Each sentence goes to **Kokoro** (or Piper) -> 16-bit WAV, sent immediately as an `audio` NDJSON line (base64). The browser
   decodes and plays the chunks gaplessly with WebAudio, then listens again.
7. One log line per turn with numbers only (`turn model=... effort=... mode=... stt_ms=... first_audio_ms=... end=phrase segments=3 phrase_edits=0 since_speech_end_ms=... speech_end_to_first_audio_ms=...`); never transcripts, replies, audio or the token. `end=` is `phrase`, `timeout`, `button` or `limit`; count them to see how well your phrase is recognised. Segments log `segment idx=.. audio_s=.. stt_ms=.. chars=.. dropped=..`.

By default (ADR 0001; `AI_TUTOR_DEVICE_STT=0` or missing files = server only) step "segment -> server" is only the
fallback. The page sets the model up by itself (`web/stt-client.js`): download into Cache Storage (`sw.js` leaves `/stt/`
alone), then a speed test, which never runs during a call or in a hidden page. A Web Lock keeps the setup to one tab; a marker in `localStorage` turns a page that
died with the model running into "stay on the server". The page has no switch to turn this off; the sign-in page announces
the download, and the private link waits for a tap there.

Once ready, the page decodes the segment to 16 kHz,
cuts the leading silence and runs Moonshine base in a Web Worker (`web/stt-client.js`, `web/stt-worker.js`), then sends the
text to `POST /api/segment-text`, which replies like `/api/segment`. A segment that goes to the server instead is logged with
`stt=fallback why=<code> hidden=0|1 voiced_ms=<n>` (codes: `server.STT_FALLBACK_REASONS`). Not ready, empty, error or
too slow -> the audio goes to `/api/segment` with `X-Stt-Fallback: 1`. One exception: if the model returns no usable text
and the segment holds under 0.7 s of voice (`DROP_MAX_VOICED_MS`), the page drops it like `dropped=empty` and only
reports the numbers to `/api/segment-text` (`stt=device why=no_text ... voiced_ms=<n>`). It does so only if the model has
returned text before, and at most twice in a row (a third empty result goes to the server), so a model that hears nothing
drops nothing. On the server, a `why=no_text` segment whose transcript is only filler sounds (`server.FILLER_SOUNDS`:
"hmm", "mm", "uh-huh" and the like) is dropped with `dropped=filler`. `voiced_ms` counts the frames above the VAD's stop
level after speech was declared: less than the time spoken. One segment runs at a time; the accumulator keeps the order,
so the end phrase works the same. The page learns about the feature from `<meta name="tutor-stt">` and `GET /api/stt`,
and loads the pinned files from
`/stt/<tag>/...` (the model and the WASM binary are kept in Cache Storage).

**The gate** (`web/gate.js`, ADR 0009). Recognition and synthesis each report a state; `gate.js` alone says what it
means: wait, a tap is needed, an error with a button, or this part is done by the device or by the server. The Call
button, the only way to a turn, works only when neither part is in the first three. An unknown state counts as an error.
`app.js` shows one box with the stage and the bytes, keeps the screen awake meanwhile, and after 3 minutes without any
change offers a reload. Nothing is downloaded during a call.

**Speech synthesis on the device** (ADR 0009, `web/device-voice.js`, `device_voice.py`; `AI_TUTOR_DEVICE_TTS=0` or
missing files = step 6 only). The page sets the model up by itself, after recognition: download into Cache Storage, then
load it into a worker, where it stays between calls. A turn sent with `X-Device-Voice: 1`, which the page does only when
the model and the chosen voice are loaded, gets `"voice": "device"` in its `transcript` event and `reply` events without
`audio`; the first piece of a long reply is cut at a punctuation mark (about 30 characters or the next one after). The
page synthesises one piece at a time, the next while the previous one plays, schedules them like server audio and does
not listen until the last one has played. A failed piece, and every later one of that reply, comes from
`POST /api/speak`. The page learns about the feature from `<meta name="tutor-tts">` and `GET /api/device-voice`, and
sends one `ev=call` line per call to `POST /api/device-voice-report`.

NDJSON event types: `state`, `transcript`, `reply` (`spoken` true/false), `audio`, `ping`, `empty`, `error`, `done` (timings).
Only the first ~800 characters of a reply are spoken; the rest stays text on the page. Replies that look Polish
(diacritics) are shown but not spoken (the English voice would garble them).

## Modules (`src/ai_tutor/`)

| Module | Job |
|---|---|
| `config.py` | all environment variables / `.env`, paths (no hard-coded locations) |
| `server.py` | HTTP server, auth (token -> cookie), limits, segment / segment-text / text-turn endpoints, hallucination guard, turn pipeline, `--check`, `--show-link`, `--rotate-token` |
| `stt.py` | ffmpeg conversion, faster-whisper (one long-lived inference thread; also returns `rms`, `no_speech_prob`, `avg_logprob`), model lookup |
| `device_stt.py` | allowlist and integrity check of the files for recognition in the browser |
| `device_voice.py` | speech synthesis on the device: the files, how the reply is cut for it, limits, the report line |
| `tts.py` | voice catalogue (`kokoro:*`, `piper:*`, `supertonic:*`), synthesis, fallbacks, sharing with a voice worker (`speak`); one synthesis at a time per machine, first come first served |
| `remote_tts.py` | client of the voice worker (deadline per sentence, circuit breaker) and the choice of machine for a sentence |
| `tts_worker.py` | `python -m ai_tutor.tts_worker`: Supertonic for an app on another machine; bearer secret, bounded queue, loopback by default |
| `telemetry.py` | numbers only: optional OpenTelemetry spans / metrics to JSONL or stderr; the usage record of every API request and its report (ADR 0008) |
| `speech_text.py` | markdown/URL/emoji stripping and number/abbreviation normalisation for speech |
| `prompts.py` | tutor persona, modes (chat / tutor / strict / interview), optional context-project text |
| `agent.py` | `opencode run` driver, model + effort allowlists, registry of running agent processes (aborted on a requested restart), session store, fallback to Sonnet on `provider.no-route`, fail-closed agent check |
| `agent_policy.py` | renders/installs the read-only OpenCode agent from `agents/ai-tutor-voice.md.template` |
| `api_agent.py` | the `api` backend: conversation history, daily cap, sentence chunks, cancel, the news question |
| `claude_api.py` | the only module that talks to the Claude API: model ids, prices, request, stream events, user messages for errors |
| `db.py` | Postgres: migrations and every SQL statement; `python -m ai_tutor.db` (migrate, status, notes, usage) |
| `saved.py` | saved conversations and notes: memory cache, outbox, background writer, consent, what to do when the database is away |

Frontend (`web/`): `index.html`, `app.js` (call lifecycle, recorder, playback), `chat-store.js` (the stored transcript), `saved.js` (saved conversations; only with a database), `vad.js` (VAD + NDJSON parser, unit-tested with node), `turn.js` (end-phrase matcher + segment accumulator, unit-tested with node: `tests/turn_logic_test.js`), `gate.js` (when a call may start, tested by `tests/device_voice_test.js`),
`style.css`, icons. No external dependencies; the server injects the tutor name and the "context project on/off" flag into `index.html`.

## Modes

| Mode | Behaviour |
|---|---|
| Chat | no corrections; mistakes are only recast silently |
| **Tutor** (default) | recasts naturally + at most one short "Quick tip" after a clear error; the follow-up question comes last |
| Strict | "Better: ..." with the corrected sentence (max two corrections), then asks you to say it again |
| Interview | friendly but realistic job-interview practice; one question per turn, feedback on content first. With a context project it reads your CV / prep files **if present**; without one it starts by asking for a one-minute pitch |

## Optional context project (`AI_TUTOR_CONTEXT_DIR`, default off)

A folder with your own material (CV, notes, a study diary ...). When set: the agent may **read** it (generated permission rules,
see [security.md](security.md)), the prompt tells it how to look (`ls -lt`, `git status/log`, the read tool), Interview mode is
grounded in it, and the page shows **What's new in my project?** (`POST /api/context-news`: a fixed server-side question, no audio).
The `opencode run` working directory becomes the *parent* of that folder (permission paths are relative to it). A stored session is
bound to its working directory, so changing the folder starts a fresh conversation automatically.

## Why `opencode run` per turn (and the background service)

OpenCode V2's `opencode run` talks to a shared background service (`opencode service`, started on demand). That keeps a turn cheap:
measured median ~1.4 s from spawn to the first text event with Sonnet. With `AI_TUTOR_OPENCODE_STANDALONE=1` each turn starts a
private server instead (~4 s to first text in the clean-clone run) - useful for tests and for machines where you do not want the
service.
