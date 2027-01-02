# Configuration

[Claude API backend](#the-claude-api-backend-ai_tutor_agentapi) ·
[saved conversations and notes](#saved-conversations-and-notes-api-backend-with-postgres) ·
[speech recognition on the phone](#speech-recognition-on-the-phone) ·
[Supertonic, voice worker, telemetry, load test](#supertonic-voice-worker-telemetry-and-load-test) ·
[finding OpenCode](#where-the-program-looks-for-opencode) · [context project](#optional-a-read-only-context-project)

Settings come from the environment or from `.env` in the repo (`scripts/setup.sh` creates it from [`.env.example`](../.env.example);
real environment variables win). The old prototype names still work as fallbacks.

| Variable (legacy name) | Default | Meaning |
|---|---|---|
| `AI_TUTOR_HOME` | the repo folder | only needed if the package is installed elsewhere |
| `AI_TUTOR_ENV_FILE` | `<home>/.env` | alternative `.env` path |
| `AI_TUTOR_STATE_DIR` (`AL_VOICE_CALL_STATE`) | `<home>/state` | access token (chmod 600), session id |
| `AI_TUTOR_MODELS_DIR` (`AL_VOICE_MODELS`) | `<home>/models` | Whisper / Kokoro / Piper files |
| `AI_TUTOR_WEB_DIR` | `<home>/web` | the page |
| `AI_TUTOR_PORT` (`AL_VOICE_CALL_PORT`) | `8765` | server port (always bound to 127.0.0.1) |
| `AI_TUTOR_AGENT_TIMEOUT` (`AL_VOICE_CALL_AGENT_TIMEOUT`) | `150` | seconds before a turn is aborted |
| `AI_TUTOR_PUBLIC_MODE` | *(unset)* | `cloudflare` only on a server published through a Cloudflare Tunnel: stricter sign-in rules, needs `AI_TUTOR_PUBLIC_HOST` and the `api` backend ([security](security.md#public-mode-behind-a-cloudflare-tunnel)) |
| `AI_TUTOR_PUBLIC_HOST` | *(unset)* | **recommended behind `tailscale serve`**: the host name of the https link (`<machine>.<tailnet>.ts.net`). Other `Host` headers get **421** (also blunts DNS rebinding); the cookie is `Secure` whenever the host is not localhost. Unset = any host is served |
| `AI_TUTOR_AGENT` (`AL_VOICE_CALL_AGENT`) | `opencode` | the backend: `opencode`, or `api` for the [Claude API](#the-claude-api-backend-ai_tutor_agentapi). Any other value is an OpenCode agent name to use instead of `ai-tutor-voice` (**then you own the permissions**) |
| `AI_TUTOR_ANTHROPIC_API_KEY` | *(none)* | key of the `api` backend. Never logged, never sent to the browser, not passed to child processes |
| `AI_TUTOR_API_DAILY_TURNS` / `AI_TUTOR_API_DAILY_USD` | `200` / `0.50` | hard daily limits of the `api` backend (`0` = send nothing): the ceiling over all users, and the owner's limit |
| `AI_TUTOR_API_USER_DAILY_TURNS` / `AI_TUTOR_API_USER_DAILY_USD` | `30` / `0.10` | daily limit of each user other than the owner (there are none yet, see [security](security.md#users)) |
| `AI_TUTOR_TURNS_AT_ONCE` | `3` | turns of all users that may run together; one user has one |
| `AI_TUTOR_API_HISTORY_CHARS` | `24000` | how much of the conversation the `api` backend keeps and sends (2000..200000) |
| `AI_TUTOR_DATABASE_URL` | *(unset)* | `api` backend: `postgresql://user:password@host:port/database` for [saved conversations and notes](#saved-conversations-and-notes-api-backend-with-postgres). Treated like the API key (never logged, not passed to child processes) |
| `AI_TUTOR_NOTES_CHARS` | `8000` | how many characters of the saved notes go into the tutor's instructions (0..100000; `0` = none) |
| `AI_TUTOR_AGENT_DIR` | `~/.config/opencode/agents` | where the agent file is installed |
| `AI_TUTOR_OPENCODE_BIN` | *(searched, see below)* | full path to `opencode`. When set it is the **only** candidate: a wrong value is reported, not silently ignored |
| `AI_TUTOR_OPENCODE_STANDALONE` | `0` | `1` = `opencode run --standalone` (private server per turn; slower, isolated) |
| `AI_TUTOR_OPENCODE_SERVICE` | `~/.local/state/opencode/service.json` | used only to abort a running turn when you hang up (best effort) |
| `AI_TUTOR_MODEL_SONNET` / `AI_TUTOR_MODEL_HAIKU` | `claude-agent/sonnet` / `claude-agent/haiku` | ids passed to `opencode run --model` (see `opencode models`) |
| `AI_TUTOR_EFFORT` (`AL_VOICE_EFFORT`) | `default` | server-wide reasoning effort used when the page says *Default*: `default` (no variant), `low`, `medium` or `high`. Final model = id + `#<effort>`; an effort **replaces** a variant already written into `AI_TUTOR_MODEL_*` (e.g. `claude-agent/sonnet#max` + Low -> `claude-agent/sonnet#low`); with `default` the id is used as written. A typo falls back to `default` with a warning in `--check` |
| `AI_TUTOR_NAME` | `Al` | the tutor's name (page title, introductions) |
| `AI_TUTOR_LEARNER_NAME` | `the learner` | how the tutor addresses you |
| `AI_TUTOR_LEARNER_LANGUAGE` | `Polish` | your native language (the tutor still answers in English only) |
| `AI_TUTOR_CONTEXT_DIR` | *(off)* | optional **read-only** context project, see below |
| `AI_TUTOR_TTS` (`AL_VOICE_CALL_TTS`) | `kokoro:af_heart` | default voice, `kokoro:<name>` or `piper:<name>` |
| `AI_TUTOR_FALLBACK_VOICE` (`AI_TUTOR_FALLBACK_TTS`) | `en_US-lessac-medium` | Piper voice used when the default is not installed (name or `piper:<name>`). The default is **research-use-only** licensed: for a fully permissive setup see [THIRD_PARTY_NOTICES](../THIRD_PARTY_NOTICES.md#fully-permissive-setup-no-research-only-voice) (`scripts/setup.sh --fallback-voice en_GB-alba-medium`) |
| `AI_TUTOR_END_PHRASE` (`AL_VOICE_END_PHRASE`) | `that's over for now` | the phrase you say to send your turn (max 80 characters) |
| `AI_TUTOR_END_TIMEOUT_MS` (`AL_VOICE_END_TIMEOUT_MS`) | `10000` | silence after which what you said is sent without the phrase (1000-120000) |
| `AI_TUTOR_SPEED` (`AL_VOICE_CALL_SPEED`) | `0.95` | speech speed, 0.7 .. 1.3 |
| `AI_TUTOR_KOKORO_MODEL` (`AL_VOICE_KOKORO_MODEL`) | `kokoro-v1.0.onnx` | Kokoro model file (fp32; int8 is slower on a typical CPU) |
| `AI_TUTOR_FIRST_CHUNK` (`AL_VOICE_CALL_FIRST_CHUNK`) | `48` | max characters of the first spoken chunk (low latency) |
| `AI_TUTOR_STT_MODEL` (`AL_VOICE_STT_MODEL`) | `small.en` | folder name under `<models>/whisper/` (`base.en` = ~1.3 s faster, less accurate; you must add it yourself) |
| `AI_TUTOR_THREADS` (`AL_VOICE_THREADS`) | `4` | CPU threads for Whisper and Kokoro |
| `AI_TUTOR_BEAM` (`AL_VOICE_BEAM`) | `5` | Whisper beam size |
| `AI_TUTOR_VENV`, `AI_TUTOR_PYTHON_VERSION` | `./.venv`, `3.10` | used by the `scripts/*.sh` helpers |
| `AI_TUTOR_DEVICE_STT` | `1` | [speech recognition on the phone](#speech-recognition-on-the-phone); `0` = on the server only |
| `AI_TUTOR_DEVICE_TTS` | `1` | [speech synthesis on the phone](#speech-synthesis-on-the-phone); `0` = on the server only |
| `AI_TUTOR_SUPERTONIC_STEPS` | `8` | Supertonic synthesis steps on the server (fewer = faster, rougher); a phone has its own setting on the page |
| `AI_TUTOR_WORKER_URL` | *(unset)* | second machine for more Supertonic capacity: address of the voice worker, `https://host[:port]` or `http://host:port` |
| `AI_TUTOR_WORKER_SECRET` / `AI_TUTOR_WORKER_SECRET_FILE` | *(unset)* | shared secret (32+ characters) of the app and the worker |
| `AI_TUTOR_WORKER_TIMEOUT` / `AI_TUTOR_WORKER_COOLDOWN` | `8` / `30` | seconds per sentence before it is spoken locally / seconds a failed worker is left alone |
| `AI_TUTOR_WORKER_HOST` / `AI_TUTOR_WORKER_PORT` / `AI_TUTOR_WORKER_QUEUE` | `127.0.0.1` / `8766` / `4` | worker side: bind address, port, requests held at once (more get `503`) |
| `AI_TUTOR_TELEMETRY` / `AI_TUTOR_TELEMETRY_FILE` | `off` / `<state>/telemetry.jsonl` | `jsonl` or `console`: OpenTelemetry spans and metrics. The file also takes the `api` backend's [usage records](adr/0008-api-usage-records.md) when there is no database (also with `off`); report: `python -m ai_tutor.db usage` |

## The Claude API backend (`AI_TUTOR_AGENT=api`)

Instead of OpenCode, the server can call the Claude API itself ([ADR 0005](adr/0005-claude-api-directly.md)). The default
is still OpenCode.

```bash
# in .env (chmod 600)
AI_TUTOR_ANTHROPIC_API_KEY=...     # a key from the Claude Console; use prepaid credit without automatic top-up
AI_TUTOR_AGENT=api
```

Then `scripts/setup.sh` (or `uv pip install --require-hashes -r requirements.txt`, for the `anthropic` package), `python -m
ai_tutor --check`, and restart the server.

* **Models:** Haiku (`claude-haiku-5-5`, the default) or Sonnet (`claude-sonnet-5-6`). A browser where you once chose a model
  keeps that choice.
* **Effort:** Low / Medium / High are the API's `output_config.effort`; **Default** means Low here (or `AI_TUTOR_EFFORT`).
* **Memory** (without a database, or until you agree to saving): the server keeps the conversation in `state/conversations/` (mode 600). About the last 24,000 characters are sent
  with a turn (`AI_TUTOR_API_HISTORY_CHARS`); older turns are dropped, without a notice on the page. **New conversation** and
  **Sign out** delete the file.
* **Cost:** billed per token to your API key. Every request has a log line with token counts and an estimated cost. A hard daily
  cap stops sending: `AI_TUTOR_API_DAILY_TURNS` (200) and `AI_TUTOR_API_DAILY_USD` (0.50). Nothing is retried.
* **News:** the news button reads **What's in the news?**: one web search ($0.01 plus tokens), sent without your conversation,
  your name or your language. The links under the reply are what the search returned; the reply usually does not say which one it
  used. Web search has to be allowed for your organisation in the Claude Console.
* **Not available compared with OpenCode:** reading your context project (`AI_TUTOR_CONTEXT_DIR`): no questions about your
  notes, CV or projects, **What's new in my project?** is gone and Interview mode is not grounded in your material. Also no
  instructions from your OpenCode configuration, no `AI_TUTOR_MODEL_*` ids, no automatic fallback to another model, and the
  conversation cannot be opened in OpenCode.
* **Privacy:** Anthropic receives the text of each turn, the tutor instructions and the kept history. It deletes API inputs and
  outputs within 30 days, with exceptions (usage policy violations: up to 2 years; legal requirements). Anyone else who uses
  your instance should be told this.

## Saved conversations and notes (`api` backend with Postgres)

Optional ([ADR 0006](adr/0006-conversations-and-notes-in-postgres.md)). Several saved conversations, the same ones on every
device where you sign in, and your own notes for the tutor.

```bash
# in .env (chmod 600); the database and its role must exist, the role must be able to create tables
AI_TUTOR_DATABASE_URL=postgresql://USER:PASSWORD@127.0.0.1:PORT/DATABASE    # e.g. the local end of an SSH tunnel

.venv/bin/python -m ai_tutor.db migrate                        # create / update the tables (the server does it too)
.venv/bin/python -m ai_tutor.db status                         # schema version, row counts, time of a round trip
.venv/bin/python -m ai_tutor.db import-note notes.md [NAME]    # text or markdown; the same name replaces the note
.venv/bin/python -m ai_tutor.db notes                          # list; delete-note NAME removes one
```

Restart the server after changing `.env`. `python -m ai_tutor --check` says whether the database is reachable.

* **Nothing is saved before you agree.** The page asks once. **Not now** leaves everything as without a database. Under
  **Chats** you can turn saving on later, or off again (what is saved stays until you delete it). The conversation that is
  open when you accept becomes the first saved one.
* **The database is the record**, the browser only keeps a copy of the conversation on screen. **New conversation** and
  **Sign out** delete nothing that is saved.
* **Deleting** (one or all, under **Chats**) removes the rows at once. It does not remove notes. Database backups are
  expected to expire after 60 days (the page says so); a deleted conversation is completely gone after that. Set your backup
  retention accordingly.
* **Titles** are the first words you say; no extra model call.
* **If the database or the tunnel is down** the call still works. Messages wait in `state/db-outbox.json` (mode 600), are
  written when it is back, and the page says they are not saved yet. Listing, opening and deleting say they cannot be done.
  A conversation that is not in the server's memory continues without its earlier messages, and the page says that too.
* **Notes** are sent to Anthropic with every reply, in the order of their names, up to `AI_TUTOR_NOTES_CHARS` characters
  (the rest is cut). They are in use as soon as they are imported (within a minute), also if you did not agree to saving
  conversations.
* **Cost:** long conversations and notes make each reply send more. Only the last `AI_TUTOR_API_HISTORY_CHARS` characters
  of a conversation go into a request; the database keeps all of it.
* One server process per database: it answers from memory and is the only one that writes conversations.

## Speech recognition on the phone

Part of the app ([ADR 0001](adr/0001-on-device-speech-recognition.md)): the browser (phone or computer) downloads the
speech recognition once, about 143 MB, and runs it itself (Moonshine base on the CPU). Only the text is sent. Your computer
still needs Whisper for what a device cannot do. Users cannot turn it off; as the owner of the server you can, with
`AI_TUTOR_DEVICE_STT=0`.

`scripts/setup.sh` downloads the files. On an existing install:

```bash
.venv/bin/python scripts/download_models.py --with stt-browser     # once, ~143 MB, checksum-verified
# then restart the server; `python -m ai_tutor --check` shows whether it is on (without the files it is simply off)
```

The page must be HTTPS (as with `tailscale serve`; `http://127.0.0.1` also works on the computer itself).

1. The sign-in page says that the download will happen. With the private link you tap **Continue** once.
2. On the first visit the page downloads about 143 MB from your own server (127 MB speech model, the rest the runtime),
   **also on mobile data**, and then tests the device's speed. A box above the call button shows the progress.
3. **No call can be started** until this has ended ([what you see, and what to do](using-the-app.md#before-you-can-talk)).
4. The line under the call buttons then says **Speech recognition: on this device**, or **on the server** with the reason.
5. A device is too weak, and stays on the server, when it needs more than `DEVICE_TEST_MAX_MS` (6 s, `web/stt-client.js`)
   for the test, cannot run the model, or the page died while the model was running. The browser remembers this;
   **Test this device again** repeats the test.
6. The server also listens in a browser that cannot run or store the model, and in a call for a single part in which the
   device hears nothing, errors or takes too long. After two failures in a row the server takes over until you reload the
   page. A failed download is not a reason for the server: the page says so and offers **Try again**.
7. On a phone the recognition is limited to two CPU threads, so that it does not take the processor from the page (and on
   busy cores two are faster than four). A computer keeps the runtime's own choice.

Accuracy can be lower than the server's. Measured word errors and times are in the ADR.

## Speech synthesis on the phone

Part of the app ([ADR 0009](adr/0009-speech-synthesis-on-the-device.md)): the browser downloads Supertonic 3 once and
speaks the replies itself. No call can be started until it is ready; your computer speaks for a device that cannot. It is on as soon
as the server has the files; as the owner of the server you can turn it off with `AI_TUTOR_DEVICE_TTS=0`.

```bash
.venv/bin/python scripts/download_models.py --with supertonic-3 --with stt-browser   # once, ~500 MB, checksum-verified
# then restart the server; `python -m ai_tutor --check` shows whether it is on (without the files it is simply off)
```

To hear a Supertonic voice by default, and to have your computer speak it for a device that cannot, also install the
optional packages and set `AI_TUTOR_TTS` ([below](#supertonic-voice-worker-telemetry-and-load-test)). With a Kokoro or
Piper default your computer speaks every reply until someone picks a Supertonic voice on the page. Read the model's
licence first ([THIRD_PARTY_NOTICES](../THIRD_PARTY_NOTICES.md)): every device gets a copy.

1. The sign-in page gives the size and the licence of the download, when the default voice is a Supertonic one. After
   signing in the page downloads about 414 MB from your own server, **also on mobile data**. A browser that has not seen
   that notice shows size, licence and a **Continue** button on the call page first. Files from the
   [speed test page](operations.md#speech-synthesis-speed-test-tts-test) are reused.
2. **No call can be started** until the model and the chosen voice are loaded. Nothing is downloaded during a call.
3. Synthesis is set up after speech recognition. A device too weak for recognition uses the server for both.
4. The device goes back to the server's voice, and the browser remembers it, when the model does not fit or load, the
   page closed twice while the model was working (no good call between), or synthesis took more than twice the length of
   the audio for two whole replies in a row (the limits are in `web/device-voice.js`). If memory runs out, recognition
   stays on the device. **Try this device again** forgets the verdict; so does a new model version.
5. One tab at a time holds the model. It needs a browser that allows multi-threaded WASM.

Measured times are in the ADR: on the one phone measured, a reply started later than with the server voice.

## Supertonic, voice worker, telemetry and load test

All optional; apart from [speech synthesis on the phone](#speech-synthesis-on-the-phone), nothing here is on by default
([ADR 0003](adr/0003-single-voice-supertonic.md)).

```bash
# once: the optional packages (hash-pinned) and the Supertonic 3 model files (~400 MB, checksum-verified)
uv pip install --python .venv/bin/python --require-hashes -r requirements-optional.txt
.venv/bin/python scripts/download_models.py --with supertonic-3
# .env: AI_TUTOR_TTS=supertonic:F1   (on a small server also AI_TUTOR_THREADS = its number of CPUs)
```

* **Voice worker (more capacity, same voice):** a second machine that synthesises Supertonic. Install the same optional
  packages and model there, then:

  ```bash
  # both machines: the same secret, e.g. in a file only you can read
  (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.ai-tutor-worker-key)
  # worker machine (.env): AI_TUTOR_WORKER_SECRET_FILE=~/.ai-tutor-worker-key
  .venv/bin/python -m ai_tutor.tts_worker          # 127.0.0.1:8766
  # app machine (.env): AI_TUTOR_WORKER_URL=...  AI_TUTOR_WORKER_SECRET_FILE=~/.ai-tutor-worker-key
  ```
  The app uses **both machines at once**: each sentence goes to whichever is free (the quicker one if both are), two
  sentences of a reply are synthesised at a time and they are always played in order. When sentences have to wait, the
  first sentence of a reply goes before the others (under heavy load that trades longer pauses for an earlier start). The voice, steps and speed are
  the app's. If the worker is unreachable, slower than `AI_TUTOR_WORKER_TIMEOUT` or errors, the app speaks the
  sentence itself and does not ask the worker again for `AI_TUTOR_WORKER_COOLDOWN` seconds (then by one sentence). The
  listener is not told; the log and telemetry record why. `--check` reports whether the worker is reachable.

  For a public server with a worker at home, `scripts/deploy-worker.sh` (and once, as root on the worker,
  `scripts/worker-setup.sh`) sets up both sides with a reverse SSH tunnel
  ([operations](operations.md#voice-worker-a-second-machine-that-speaks-faster)).

  The worker listens on loopback only. To reach it from another machine either publish it inside your tailnet
  (`tailscale serve --bg --https=8766 8766` on the worker, never `funnel`) or set `AI_TUTOR_WORKER_HOST` to its private
  VPN address.
* **Telemetry:** `AI_TUTOR_TELEMETRY=jsonl` writes OpenTelemetry spans (`ai_tutor.turn`, `.segment`, `.stt`, `.agent`, `.tts`: engine,
  which machine, fallback and why, queue wait, duration, audio seconds) and metrics as one JSON object per line,
  readable with `jq`. `console` prints them on stderr. Nothing is sent anywhere and no text or audio is recorded. There
  is no OTLP exporter yet. The file is not rotated.
* **Load test** (no LLM calls, no web server), run with the same environment as the app:
  `python scripts/loadtest.py --every 60 --users 2,4,6,8` = each user asks for a ~250 character reply about once a
  minute; reports p50/p95 time to first audio, silence between sentences and what each machine synthesised, and the
  largest user count with p95 first audio within `--target` (3 s). Without `--every`, all users ask again at once
  (replies per minute). `--stt --stt-model base.en` also loads the server speech recognition.
  The web server still runs **one turn at a time**, so it measures what the speech engines could serve.

Voices you can pick (when installed): Kokoro `af_heart`, `af_bella`, `af_nicole`, `bf_emma`, `am_michael`, `am_fenrir`, `bm_george`; Piper
`en_US-lessac-medium`, `en_US-lessac-high`, `en_GB-cori-high`, `en_GB-alba-medium` (extra voices: `scripts/setup.sh --with-voice piper:en_GB-alba-medium`).

**Fallback voice and licence.** The default Piper fallback `en_US-lessac-medium` is trained on data licensed for *research use only*
(Blizzard 2013). Kokoro (Apache-2.0) is the normal voice, so most people never hear the fallback, but if you want a stack that is free
for everyone including commercial use, switch it with one setting (the default is unchanged until you do):

```bash
scripts/setup.sh --fallback-voice en_GB-alba-medium     # downloads alba INSTEAD of lessac (checksum-verified) and writes the line below to .env
# or by hand, in .env:  AI_TUTOR_FALLBACK_VOICE=en_GB-alba-medium    (CC BY 4.0, credit required)
#                       AI_TUTOR_FALLBACK_VOICE=en_GB-cori-high      (public domain, slower)
```
Details and attribution text: [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

## Where the program looks for `opencode`

In this order (`python -m ai_tutor --check` shows which one won: `opencode binary: found via nvm: <path>`):

1. `AI_TUTOR_OPENCODE_BIN` (full path). If it is set but wrong (missing / not executable) the check says so and **nothing else is tried**.
2. `PATH`
3. the usual install folders: `~/.opencode/bin`, `~/.local/bin`, `/usr/local/bin`, `/opt/homebrew/bin`, `~/.volta/bin`, `~/.bun/bin`,
   `~/.npm-global/bin`, `~/.local/share/pnpm` (`$PNPM_HOME`), asdf shims
4. nvm: `$NVM_BIN`, then `$NVM_DIR` (default `~/.nvm`) `/versions/node/*/bin`, **newest Node version first**
5. fnm: `~/.local/share/fnm` / `~/.fnm` (`$FNM_DIR`), default alias, then installed versions newest first

If nothing is found the check lists the places it searched and says: `not found on PATH or in the usual places - set
AI_TUTOR_OPENCODE_BIN=/full/path/to/opencode (find it with `command -v opencode` in a shell where it works)`.

**The nvm gotcha:** an npm-installed `opencode` lives in `~/.nvm/versions/node/<version>/bin/` and is on `PATH` only in shells that
loaded nvm (a plain terminal started by a service, cron, an IDE or `ssh host command` has no nvm). The folder name contains the Node
**version**, so after `nvm install` / a Node update the path changes. The search above picks the newest version that has
`opencode`; if you pin `AI_TUTOR_OPENCODE_BIN` use a stable symlink (`ln -s "$(command -v opencode)" ~/.local/bin/opencode`) instead of the
versioned path. The systemd service has a fixed `PATH` baked in by `scripts/install-service.sh` (it adds the folder where `opencode`
and `node` were found): **re-run it after a Node update.**

## Paths in `.env`

Write paths as full paths, `~/...` or `$HOME/...` (existing environment variables only). `~name/...` is **another user's home**
(`~Projects/cv` is a typo for `~/Projects/cv`): the program stops with one line such as
`AI_TUTOR_CONTEXT_DIR is not a usable path ('~Projects/cv'): '~Projects' means the home of a user called 'Projects', and there is no such user. Did you mean '~/Projects/cv'?`
(`python -m ai_tutor --check` shows it as a `FAIL` row and still runs the other checks). Nothing is guessed, and a bad
`AI_TUTOR_CONTEXT_DIR` never silently turns the read-only context project off.

## Optional: a read-only context project

Set `AI_TUTOR_CONTEXT_DIR=/path/to/folder` (or `~/path/to/folder`) in `.env` (a folder with your CV, interview notes, a study diary ... ; path without spaces) and run
`.venv/bin/python -m ai_tutor.agent_policy install` (or `scripts/setup.sh --context-dir /path/to/folder`). Then the tutor may **read** that folder
(never write), **Interview** mode uses your CV/prep files if they exist, and the page shows **What's new in my project?**. The permission
rules are generated from the path - read-only is enforced by OpenCode's permission policy, not only by the prompt ([security](security.md)).
Without the variable there is no read permission at all and nothing of yours is ever shown to the model except what you say.
