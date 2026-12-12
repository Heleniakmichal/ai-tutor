# ai-tutor

An **English-speaking voice tutor you call from your phone**. You open a private web page on an Android phone, tap **Call**, and
talk; the tutor answers by voice, corrects you gently, and remembers the conversation. Everything runs on your own computer:

* speech recognition: **faster-whisper** (`small.en`, CPU, no GPU),
* the tutor's brain: an **[OpenCode](https://opencode.ai) agent** (Claude Sonnet by default, read-only by permission policy),
* the tutor's voice: **Kokoro** (default, natural) or **Piper** (fast fallback),
* the phone reaches your computer through **Tailscale** (`tailscale serve`, HTTPS, your tailnet only).

Polish version / wersja polska: [README.pl.md](README.pl.md)

```
 ┌───────────────┐  HTTPS, tailnet only   ┌─────────────────────────────────────────────────────────────┐
 │ Phone         │   (tailscale serve)    │ Your computer (Linux / WSL2)                                │
 │ Chrome page   │ ─────────────────────► │ ai-tutor server  127.0.0.1:8765  (token on every request)   │
 │ mic + VAD     │                        │   1. Whisper STT   (local)   audio -> text                  │
 │               │                        │   2. OpenCode agent "ai-tutor-voice"  (text only) ──────────┼──► model provider
 │ plays reply   │ ◄───────────────────── │   3. Kokoro / Piper TTS (local)  text -> audio              │     (Claude Sonnet)
 └───────────────┘   audio, sentence by   └─────────────────────────────────────────────────────────────┘
                     sentence (NDJSON)
```

**Privacy in one sentence: your audio never leaves your machine.** Speech-to-text and text-to-speech are local; only the
*text* of what you said and the tutor's text reply are sent to the model provider through OpenCode. No analytics, no CDN assets.

More: [architecture](docs/architecture.md) · [security model](docs/security.md) · [Tailscale details](docs/tailscale-serve.md) ·
[troubleshooting](docs/troubleshooting.md) · [benchmark (Sonnet vs Haiku)](docs/benchmark.md) · [third-party licences](THIRD_PARTY_NOTICES.md)

---

## 1. What you need (checklist)

### On the computer (Linux, or Windows with WSL2 Ubuntu - systemd enabled)

- [ ] **Python 3.10+** - tested with **3.10.12** (other versions untested; the pins in `requirements.txt` were made with 3.10 on Linux x86_64)
- [ ] **[uv](https://docs.astral.sh/uv/)** (recommended; `curl -LsSf https://astral.sh/uv/install.sh | sh`) - *or* `python3 -m venv` + pip (on Ubuntu: `sudo apt install python3-venv`)
- [ ] **git**
- [ ] **OpenCode V2** (tested: **2.4.5**, `opencode --version`), logged in with a **Claude subscription** through the provider **`claude-agent`**
      (`opencode auth login` -> *Claude Agent*; check with `opencode auth list` and `opencode models | grep claude-agent`).
      Installed with npm: `npm install -g @opencode/cli` -> needs **Node.js** (v22 was used; install via [nvm](https://github.com/nvm-sh/nvm)). See https://opencode.ai/docs for other install methods.
- [ ] **Disk:** about **1.5 GB used** (measured: virtualenv 0.59 GB + models 0.86 GB: Whisper 0.46, Kokoro 0.34, Piper 0.06), keep **~3 GB free** while installing (download temp files, package cache). Optional extra Piper voices: +60..115 MB each.
- [ ] **CPU/RAM:** 4+ cores and 8+ GB RAM recommended. Measured on 4 vCPUs: ~**1.3-1.6 GB RSS** while idle (Whisper + Kokoro loaded), about **2.5 s of all-core CPU per spoken utterance** (speech recognition) plus ~0.4 s of CPU per second of tutor speech. **No GPU** needed.
- [ ] `ffmpeg` is **not** needed: it comes bundled with the `imageio-ffmpeg` Python package (no sudo). `espeak-ng` also comes bundled (`espeakng-loader`).
- [ ] Network for the one-time install (about 1 GB of downloads) and, later, for the model provider.

### On the Windows host (only if the computer is Windows + WSL2)

- [ ] **Tailscale for Windows**, logged in; in the Tailscale admin console enable **MagicDNS** and **HTTPS Certificates**
- [ ] WSL2 with systemd: `/etc/wsl.conf` -> `[boot]` `systemd=true`, then `wsl --shutdown` once
- [ ] `tailscale serve --bg 8765` run on the **Windows** side (step 6); turn off with `tailscale serve --https=443 off`
- [ ] WSL does **not** start by itself with Windows (see "Always-on" below)

### On the phone (Android; written for a Xiaomi **Redmi** with MIUI/HyperOS)

- [ ] **Tailscale** app, logged in to the **same tailnet** (mobile data is fine - no same-Wi-Fi requirement)
- [ ] **Chrome** (not Mi Browser)
- [ ] **Microphone permission** for Chrome (allow when asked; or Settings -> Apps -> Chrome -> Permissions)
- [ ] Battery: Settings -> Apps -> Manage apps -> **Chrome** and **Tailscale** -> Battery saver -> **No restrictions** (and allow Autostart for Tailscale)
- [ ] Optional: Chrome menu -> **Add to Home screen**
- [ ] **Keep the screen on during a call** - a locked screen ends the call

### Optional

- [ ] A systemd **user service** so the tutor is always on (`scripts/install-service.sh`)
- [ ] A **context project** folder (your CV / notes) that the tutor may read - off by default

---

## 2. Setup (copy-paste)

```bash
# 1. get the code
git clone <this repository> ai-tutor && cd ai-tutor

# 2. one command: virtualenv + pinned packages + models (checksum-verified) + read-only agent + checks
scripts/setup.sh
```

`scripts/setup.sh` is safe to re-run. It creates `.venv/`, installs `requirements.txt` (uv, or pip if there is no uv), downloads
Whisper `small.en`, Kokoro v1.0 and the Piper fallback voice into `models/` (SHA-256 checked; resumable), creates `.env`, installs the
OpenCode agent `ai-tutor-voice` into `~/.config/opencode/agents/`, and finishes with `python -m ai_tutor --check`.
Useful options: `--models-dir DIR`, `--from-models DIR` (reuse files you already have), `--with-voice piper:en_GB-alba-medium`,
`--context-dir DIR`, `--python 3.10`, `--help`. It never uses sudo.

```bash
# 3. first run (foreground, Ctrl+C stops it) - listens on 127.0.0.1:8765 only
.venv/bin/python -m ai_tutor
#    ... "models warm in ~3s" appears in the log when Whisper + Kokoro are loaded
```

```bash
# 4. (recommended) run it as a service instead: starts at login, restarts on failure
scripts/install-service.sh
journalctl --user -u ai-tutor -f          # logs: numbers only, never transcripts or the token
#    on a Linux server also: sudo loginctl enable-linger $USER
```

```bash
# 5. quick local test on the computer itself (any browser): print the private link and open it
scripts/show-link.sh                      # http://127.0.0.1:8765/#t=<token>   (the token is a secret)
```

```powershell
# 6. let the phone in - Windows PowerShell (or a Linux shell: the same commands without .exe)
tailscale serve --bg 8765                 # HTTPS inside your tailnet only
tailscale serve status                    # must say "(tailnet only)"
```

> **Never use `tailscale funnel`.** It would publish the app on the public internet. Details: [security](docs/security.md), [Tailscale](docs/tailscale-serve.md).

```bash
# 7. the link for the phone (name from `tailscale status`, e.g. my-pc.tail1234.ts.net)
scripts/show-link.sh --base-url https://<machine>.<tailnet>.ts.net
#    or let the script ask the Tailscale CLI:  scripts/show-link.sh --auto
```

### First call from the phone

1. Send the link to the phone privately (note-to-self, password manager, `tailscale file cp`).
2. Open it **once** in **Chrome** with Tailscale connected. The token in the `#t=` part is never sent to a server: the page swaps
   it for a secure cookie (valid 90 days) and removes it from the address bar. Do this once per browser.
3. Tap **Call**, allow the microphone, and start talking. **Finish your turn by saying "that's over for now"** (see below). The orb shows *Listening -> Hearing you -> Thinking -> speaking*.
   Optional: Chrome menu -> **Add to Home screen**. **Hang up** ends the call; **Mute** pauses the microphone.

### In the page

| Control | What it does |
|---|---|
| **Mode** | **Chat** (no corrections) · **Tutor** (default: recasts your mistake + at most one short tip) · **Strict** ("Better: ..." for every error) · **Interview** (job-interview practice; uses your CV/prep files if a context project is set, otherwise starts by asking for a short pitch) |
| **Model** | **Sonnet** (default) or **Haiku**. One OpenCode session serves both, so switching mid-conversation keeps the history. Sonnet stays the default: in the benchmark its first text came ~1.5 s earlier and the first audio ~0.9 s earlier (see [benchmark](docs/benchmark.md)) |
| **End phrase** | the phrase that sends your turn (see above); empty = the server's `AI_TUTOR_END_PHRASE` |
| **Send** / **Clear** | appear while something is waiting to be sent: send it now / throw it away |
| **Voice** | the installed Kokoro/Piper voices (default `kokoro:af_heart`); remembered per browser |
| **Speed** | server-side: `AI_TUTOR_SPEED` (default 0.95; 1.0 = model default) |
| **Let me interrupt the tutor** | speak over the tutor to stop it (use headphones; off by default; experimental) |
| **New conversation** | starts a fresh OpenCode session |
| **What's new in my project?** | only visible with a context project: the tutor looks at the folder and summarises recent changes |

### How to end your turn (the end phrase)

You may pause for a few seconds to find a word: **a pause does not end your turn.** You end it by saying a phrase,
by default **"that's over for now"**.

1. While you talk, the page cuts your speech into *segments* at short pauses (0.9 s) and transcribes each in the background
   (`POST /api/segment`). What was understood so far shows in a dashed bubble "You (not sent yet)".
2. When the text **ends with the phrase**, the phrase is removed and the whole text is sent as **one** turn
   (`POST /api/text-turn`). A phrase in the *middle* of a sentence ("I told him that's over for now because...") does **not** send anything.
3. **Never stuck:** after **10 s of silence** (safety timeout, counts down in the hint line) what you said is sent anyway; **Send**
   sends it now (it waits for the part still being recognised); **Clear** throws it away. Hanging up, Mute and "New conversation" also clear it.
4. The phrase alone (nothing before it) is ignored. Matching ignores case/punctuation and tolerates small recognition slips
   ("that is over for now", "that's over for no", up to two trailing words like "okay" / "thank you").

| Setting | Default | Where |
|---|---|---|
| `AI_TUTOR_END_PHRASE` (`AL_VOICE_END_PHRASE`) | `that's over for now` | `.env`; also the **End phrase** field in the page (per browser, empty = server value) |
| `AI_TUTOR_END_TIMEOUT_MS` (`AL_VOICE_END_TIMEOUT_MS`) | `10000` (allowed 1000-120000) | `.env` |

**Measure how well your phrase is recognised** (numbers only, never the text, are logged): `journalctl --user -u ai-tutor | grep 'turn model='`
(or the terminal where the server runs). Every turn ends with e.g. `end=phrase segments=3 phrase_edits=0 since_speech_end_ms=3045
speech_end_to_first_audio_ms=6537`. `end=phrase|timeout|button` says how the turn was ended; count `phrase` against the others after a few
days. A `timeout`/`button` turn with a small `phrase_edits` (about 8 or less) is probably a phrase that Whisper heard wrongly (the live bubble
shows what it heard). Tips: [troubleshooting](docs/troubleshooting.md#my-end-phrase-is-not-recognised).

### Always-on notes

* **Linux:** `scripts/install-service.sh` + `sudo loginctl enable-linger $USER` keeps it running without a login.
* **WSL2:** the service runs while the WSL distro runs. WSL does **not** start with Windows and stops when idle. *Untested idea:* a
  Windows Task Scheduler task "At log on" running `wsl.exe -d Ubuntu --exec /bin/sh -c "sleep infinity"` keeps the distro (and its
  systemd user services) alive. Adjust the distro name; I could not test this.

---

## 3. Configuration

Settings come from the environment or from `.env` in the repo (`scripts/setup.sh` creates it from [`.env.example`](.env.example);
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
| `AI_TUTOR_PUBLIC_HOST` | *(unset)* | **recommended behind `tailscale serve`**: the host name of the https link (`<machine>.<tailnet>.ts.net`). Other `Host` headers get **421** (also blunts DNS rebinding); the cookie is `Secure` whenever the host is not localhost. Unset = any host is served |
| `AI_TUTOR_AGENT` (`AL_VOICE_CALL_AGENT`) | `ai-tutor-voice` | agent name for `opencode run --agent`. **Anything else = you own the permissions** |
| `AI_TUTOR_AGENT_DIR` | `~/.config/opencode/agents` | where the agent file is installed |
| `AI_TUTOR_OPENCODE_BIN` | found on `PATH` | full path to `opencode` |
| `AI_TUTOR_OPENCODE_STANDALONE` | `0` | `1` = `opencode run --standalone` (private server per turn; slower, isolated) |
| `AI_TUTOR_OPENCODE_SERVICE` | `~/.local/state/opencode/service.json` | used only to abort a running turn when you hang up (best effort) |
| `AI_TUTOR_MODEL_SONNET` / `AI_TUTOR_MODEL_HAIKU` | `claude-agent/sonnet` / `claude-agent/haiku` | ids passed to `opencode run --model` (see `opencode models`) |
| `AI_TUTOR_NAME` | `Al` | the tutor's name (page title, introductions) |
| `AI_TUTOR_LEARNER_NAME` | `the learner` | how the tutor addresses you |
| `AI_TUTOR_LEARNER_LANGUAGE` | `Polish` | your native language (the tutor still answers in English only) |
| `AI_TUTOR_CONTEXT_DIR` | *(off)* | optional **read-only** context project, see below |
| `AI_TUTOR_TTS` (`AL_VOICE_CALL_TTS`) | `kokoro:af_heart` | default voice, `kokoro:<name>` or `piper:<name>` |
| `AI_TUTOR_FALLBACK_VOICE` (`AI_TUTOR_FALLBACK_TTS`) | `en_US-lessac-medium` | Piper voice used when the default is not installed (name or `piper:<name>`). The default is **research-use-only** licensed: for a fully permissive setup see [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES.md#fully-permissive-setup-no-research-only-voice) (`scripts/setup.sh --fallback-voice en_GB-alba-medium`) |
| `AI_TUTOR_END_PHRASE` (`AL_VOICE_END_PHRASE`) | `that's over for now` | the phrase you say to send your turn (max 80 characters) |
| `AI_TUTOR_END_TIMEOUT_MS` (`AL_VOICE_END_TIMEOUT_MS`) | `10000` | silence after which what you said is sent without the phrase (1000-120000) |
| `AI_TUTOR_SPEED` (`AL_VOICE_CALL_SPEED`) | `0.95` | speech speed, 0.7 .. 1.3 |
| `AI_TUTOR_KOKORO_MODEL` (`AL_VOICE_KOKORO_MODEL`) | `kokoro-v1.0.onnx` | Kokoro model file (fp32; int8 is slower on a typical CPU) |
| `AI_TUTOR_FIRST_CHUNK` (`AL_VOICE_CALL_FIRST_CHUNK`) | `48` | max characters of the first spoken chunk (low latency) |
| `AI_TUTOR_STT_MODEL` (`AL_VOICE_STT_MODEL`) | `small.en` | folder name under `<models>/whisper/` (`base.en` = ~1.3 s faster, less accurate; you must add it yourself) |
| `AI_TUTOR_THREADS` (`AL_VOICE_THREADS`) | `4` | CPU threads for Whisper and Kokoro |
| `AI_TUTOR_BEAM` (`AL_VOICE_BEAM`) | `5` | Whisper beam size |
| `AI_TUTOR_VENV`, `AI_TUTOR_PYTHON_VERSION` | `./.venv`, `3.10` | used by the `scripts/*.sh` helpers |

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
Details and attribution text: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Optional: a read-only context project

Set `AI_TUTOR_CONTEXT_DIR=/path/to/folder` in `.env` (a folder with your CV, interview notes, a study diary ... ; path without spaces) and run
`.venv/bin/python -m ai_tutor.agent_policy install` (or `scripts/setup.sh --context-dir /path/to/folder`). Then the tutor may **read** that folder
(never write), **Interview** mode uses your CV/prep files if they exist, and the page shows **What's new in my project?**. The permission
rules are generated from the path - read-only is enforced by OpenCode's permission policy, not only by the prompt ([security](docs/security.md)).
Without the variable there is no read permission at all and nothing of yours is ever shown to the model except what you say.

---

## 4. Troubleshooting (short)

Run `.venv/bin/python -m ai_tutor --check` first. Full table: [docs/troubleshooting.md](docs/troubleshooting.md).

* **No microphone prompt** -> you are not on the `https://...ts.net` link (plain `http://` has no microphone), or the site/Chrome microphone permission is blocked.
* **401 / login box** -> the token was rotated or the cookie expired: `scripts/show-link.sh --base-url https://...` and open the whole link again.
* **No reply** -> OpenCode is not logged in / provider `claude-agent` is missing / agent not installed: try `opencode run --model claude-agent/sonnet "hi"`, then `python -m ai_tutor --check`.
* **Slow first turn** -> models load on first use (the server pre-loads them at start); later turns need ~5 s to the first audio.
* **My end phrase is not recognised** -> look at the dashed bubble: it shows what Whisper heard. `small.en` may mishear a short phrase with your accent; choose a longer, clearer phrase (`AI_TUTOR_END_PHRASE=I have finished my turn now`), tap **Send**, or wait for the 10 s timeout. Details: [troubleshooting](docs/troubleshooting.md#my-end-phrase-is-not-recognised).
* **Words not recognised** -> the speech model is English-only (`small.en`); **Polish words are recognised poorly** (they come out as English-sounding guesses).
* **Call stops when the screen locks** -> keep the screen on; Chrome/Tailscale battery "No restrictions".

## 5. Security notes (short)

* Binds **127.0.0.1 only**; every route needs the **token** (URL fragment -> HttpOnly SameSite=Strict cookie); rate limits and size caps; model from an allowlist.
* Exposure only through **`tailscale serve`** (tailnet-only). **Never `tailscale funnel`.** Set `AI_TUTOR_PUBLIC_HOST=<machine>.<tailnet>.ts.net` so the server only answers to that name (and localhost).
* `requirements.txt` is **hash-pinned** and installed with `--require-hashes`; unusual packages (`httpx2`, `httpcore2`) are explained in [docs/security.md](docs/security.md#supply-chain).
* `scripts/show-link.sh --rotate-token` invalidates every link and cookie at once (a running server notices immediately).
* The agent is read-only by permission policy; no context project = nothing readable. The link contains the token - treat it like a password.
* Full model and hardening checklist: [docs/security.md](docs/security.md).

## 6. Tests

```bash
.venv/bin/python -m unittest discover -s tests            # ~146 tests, ~20 s; real-engine tests skip without models
.venv/bin/python -m unittest tests/test_server.py -v      # one file
# against a running server, real agent, one model turn (costs a turn on your subscription):
AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test .venv/bin/python -m ai_tutor &
AI_TUTOR_STATE_DIR=/tmp/tutor-test .venv/bin/python tests/e2e_voice_call.py "Yesterday I goed to the park." 8766
# headless Chromium with a fake microphone (needs: pip install playwright && playwright install chromium):
AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test python3 tests/e2e_browser.py    # smoke test: the turn ends by the silence timeout, so start that server with AI_TUTOR_END_TIMEOUT_MS=3000
# end-phrase scenarios in the real page (pause / midphrase / timeout / button / clear); start the server with AI_TUTOR_END_TIMEOUT_MS=4000 for 'timeout':
AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test python3 tests/e2e_browser_phrase.py pause
node tests/turn_logic_test.js                              # phrase matcher + segment accumulator (also run by the suite)
.venv/bin/python tests/bench_models.py --limit 3          # Sonnet vs Haiku smoke run
```
The unit tests run the real server with fake engines (auth, limits, streaming, abort on hang-up), real Whisper/ffmpeg/TTS with
WebM/Opus and MP4/AAC clips, the generated agent permission rules (allowed and denied commands/paths), prompts, config, the model
checksum downloader, and the end-phrase endpoints (`/api/segment`, `/api/text-turn`, hallucination guard), the browser JavaScript (VAD, parser, phrase matcher) under `node` when it is installed.

## 7. Known limitations (honest list)

* **The end phrase depends on Whisper hearing it.** Tested with synthetic speech in headless Chromium, not with a real accent or microphone. If it is often missed, use a longer phrase, **Send**, or the 10 s timeout (see "How to end your turn").
* **Not tested on a real phone by me.** What was exercised: headless Chromium with a fake microphone (login by fragment, call, VAD,
  upload, streaming, playback, mute, hang-up) and the server/agent end to end. The real Redmi/Xiaomi battery-menu wording, Mi Browser, MIUI/HyperOS background
  limits, Bluetooth headsets and real-room echo are **unverified**.
* **iOS / Safari is untested.** The code accepts MP4/AAC and has iOS workarounds (audio unlock, separate cookie jar for home-screen apps -> paste the link
  into the login box), but it was never run on an iPhone.
* **Barge-in ("Let me interrupt the tutor") is untested on real hardware** and without headphones the tutor can hear itself; the first ~0.3 s of the interrupting speech is lost.
* English only: Whisper `small.en` is English-only; Polish words are misrecognised; replies containing Polish diacritics are shown but not spoken.
* Turn based, not full duplex: it listens, then thinks, then speaks. First audio about 5 s after you stop talking (Sonnet, 4 CPU cores).
* Long tutor replies: only the first ~800 characters are spoken (the rest is text).
* Tested only with Python 3.10 on Linux x86_64 (WSL2 Ubuntu) and OpenCode 2.4.5; the pip fallback of `setup.sh` was exercised only up to `pip install -r requirements.txt` in a uv-made venv (the test machine has no `python3-venv`).
* The Windows Task Scheduler auto-start idea and WSL NAT-mode port forwarding are **untested**; `tailscale serve` was verified on Windows with WSL mirrored networking (Tailscale 1.84.2).
* The systemd unit was generated and syntax-read, but `systemctl --user enable --now` was not executed on the build machine (see [troubleshooting](docs/troubleshooting.md#a-note-on-systemd-analyze-on-wsl) for why).
* One conversation (one OpenCode session) at a time, one turn at a time, one user.
* The fallback Piper voice `en_US-lessac-medium` is **research-use-only** data - see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## 8. License

**MIT** - Copyright (c) 2026 Michał Heleniak. You may use, copy, modify, merge, publish, distribute, sublicense and sell this software, including
commercially, for free; it comes with **no warranty** (see [LICENSE](LICENSE)).

The software and models that ai-tutor *installs* (it does not bundle them) keep their own licences: faster-whisper, Whisper weights, onnxruntime,
kokoro-onnx (MIT), Kokoro weights (Apache-2.0), **piper-tts, phonemizer, espeak-ng and the bundled ffmpeg (GPL)**, and Piper voices (the default
`en_US-lessac-medium` is restricted to research use; `alba` is CC BY 4.0; `cori` is public domain). Read [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) before redistributing
an environment or using the project commercially.
