# ai-tutor

An **English-speaking voice tutor you call from your phone**. You open a private web page on an Android phone, tap **Call**, and
talk; the tutor answers by voice, corrects you gently, and remembers the conversation. Everything runs on your own computer:

* speech recognition: **Moonshine base** in the phone's browser; **faster-whisper** (`small.en`, CPU, no GPU) on your computer when the phone is too weak,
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
*text* of what you said and the tutor's text reply are sent to the model provider through OpenCode. The chat you see is
kept in your browser ([reload](#reload-and-starting-over)); the conversation itself is in OpenCode's history on your computer
(with the [Claude API backend](#the-claude-api-backend-ai_tutor_agentapi) the text goes to Anthropic directly and the history
is a private file of the server, or, [if you set it up and agree](#saved-conversations-and-notes-api-backend-with-postgres),
rows in your Postgres database). (Exception you have to
switch on: with a [second machine as voice worker](#supertonic-voice-worker-telemetry-and-load-test) the reply text also goes to it.)
A capable phone [recognises your speech itself](#speech-recognition-on-the-phone) (the default), so your audio mostly does not even leave it.
The tutor's voice is machine-generated. No analytics, no CDN assets.

More: [architecture](docs/architecture.md) · [security model](docs/security.md) · [Tailscale details](docs/tailscale-serve.md) ·
[operations: start / restart / stop](#operations-start-restart-stop) · [troubleshooting](docs/troubleshooting.md) · [benchmark (Sonnet vs Haiku)](docs/benchmark.md) · [third-party licences](THIRD_PARTY_NOTICES.md)

---

## 1. What you need (checklist)

### On the computer (Linux, or Windows with WSL2 Ubuntu - systemd enabled)

- [ ] **Python 3.10+** - tested with **3.10.12** (other versions untested; the pins in `requirements.txt` were made with 3.10 on Linux x86_64)
- [ ] **[uv](https://docs.astral.sh/uv/)** (recommended; `curl -LsSf https://astral.sh/uv/install.sh | sh`) - *or* `python3 -m venv` + pip (on Ubuntu: `sudo apt install python3-venv`)
- [ ] **git**
- [ ] **OpenCode V2** (tested: **2.4.5**, `opencode --version`), logged in with a **Claude subscription** through the provider **`claude-agent`**
      (`opencode auth login` -> *Claude Agent*; check with `opencode auth list` and `opencode models | grep claude-agent`).
      Installed with npm: `npm install -g @opencode/cli` -> needs **Node.js** (v22 was used; install via [nvm](https://github.com/nvm-sh/nvm)). See https://opencode.ai/docs for other install methods.
      The program finds `opencode` itself, also when your shell has not loaded nvm - see [Where the program looks for `opencode`](#where-the-program-looks-for-opencode).
- [ ] **Disk:** about **1.6 GB used** (measured: virtualenv 0.59 GB + models 1.0 GB: Whisper 0.46, Kokoro 0.34, Piper 0.06, in-browser recognition 0.14), keep **~3 GB free** while installing (download temp files, package cache). Optional extra Piper voices: +60..115 MB each.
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
- [ ] Android browsers usually silence the microphone once the screen is off: for the pocket or the table use the [**Lock screen**](#screen-off-or-another-app-during-a-call) button instead of the power button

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
Whisper `small.en`, Kokoro v1.0, the Piper fallback voice and the in-browser recognition files into `models/` (SHA-256 checked; resumable), creates `.env`, installs the
OpenCode agent `ai-tutor-voice` into `~/.config/opencode/agents/`, and finishes with `python -m ai_tutor --check`.
Useful options: `--models-dir DIR`, `--from-models DIR` (reuse files you already have), `--with-voice piper:en_GB-alba-medium`,
`--context-dir DIR`, `--public-host NAME`, `--python 3.10`, `--help`. It never uses sudo.

`AI_TUTOR_PUBLIC_HOST` (the name you open on the phone, e.g. `my-pc.tail1234.ts.net`) is filled in automatically from
`tailscale status --json`; pass `--public-host` if the CLI is not available where you run setup. With it set, only that name
and localhost are served (any other `Host` header gets **421**). A leftover `<machine>.<tailnet>.ts.net` placeholder is removed
by setup, and `--check` warns if a value is not a plain host name.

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
# 4b. (recommended) a password you can type on the phone - the private link keeps working as a fallback
scripts/set-password.sh                   # asked twice, nothing echoed; 12+ characters, a 3-4 word passphrase is best
#    change it later: run it again (signs every browser out)   remove it: scripts/set-password.sh --clear
#    the password is stored only as a salted scrypt hash in state/ (chmod 600), never in .env and never printed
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
   it for a secure cookie (valid 90 days) and removes it from the address bar. Do this once per browser. The page first
   says that it will [download the speech recognition](#speech-recognition-on-the-phone); tap **Continue**.
   If you set a password (step 4b), you can also just open `https://<machine>.<tailnet>.ts.net/` with no token and sign in
   with the password - easier on a new device. Both ways give the same session.
3. Tap **Call**, allow the microphone, and start talking. **Finish your turn by saying "that's over for now"** (see below). The panel with the moving ribbons shows *Listening -> Hearing you -> Thinking -> speaking*; the ribbons follow your voice and the tutor's.
   If they stand still, your device asks for reduced motion (on Android: *Remove animations*): **Options** ->
   **Voice animation** turns them on anyway, or off for a still picture; the choice is remembered in that browser.
   Optional: Chrome menu -> **Add to Home screen**. **Hang up** ends the call; **Mute** pauses the microphone.

### In the page

On a phone, the call buttons stay at the bottom and the settings are under **Options** (closed until you tap it). On a wide
screen (about 900 px and up, or a phone held sideways) the conversation is on the left and the controls are in a sidebar.

| Control | What it does |
|---|---|
| **Mode** | **Chat** (no corrections) · **Tutor** (default: recasts your mistake + at most one short tip) · **Strict** ("Better: ..." for every error) · **Interview** (job-interview practice; uses your CV/prep files if a context project is set, otherwise starts by asking for a short pitch) |
| **Model** | **Sonnet** (default) or **Haiku**. One OpenCode session serves both, so switching mid-conversation keeps the history. Sonnet stays the default: in the benchmark its first text came ~1.5 s earlier and the first audio ~0.9 s earlier (see [benchmark](docs/benchmark.md)) |
| **Effort** | reasoning effort of the model: **Default** (no variant) · **Low** · **Medium** · **High**; remembered per browser, shown in the answer label (*Al · Sonnet · low*) and in the state line. Lower effort usually shortens the time to the first text; try it and see what suits you (no measured numbers yet). Technically it is an OpenCode model *variant*: `--model claude-agent/sonnet#low` ([docs](https://opencode.ai/docs/models/), *Variants*). `xhigh` / `max` are intentionally not offered |
| **End phrase** | the phrase that sends your turn (see above); empty = the server's `AI_TUTOR_END_PHRASE` |
| **Restart server** | restarts the server on the computer (confirm dialog; about 20 s; systemd service only). See [Operations](#operations-start-restart-stop) |
| **Send** / **Clear** | appear while something is waiting to be sent: send it now / throw it away |
| **Voice** | the installed Kokoro/Piper voices (default `kokoro:af_heart`); remembered per browser |
| **Speed** | server-side: `AI_TUTOR_SPEED` (default 0.95; 1.0 = model default) |
| **Let me interrupt the tutor** | speak over the tutor to stop it (use headphones; off by default; experimental) |
| **New conversation** | asks first, then removes the messages from the page and starts a fresh OpenCode session ([reload](#reload-and-starting-over)). With [saved conversations](#saved-conversations-and-notes-api-backend-with-postgres) it asks nothing: the previous one is kept |
| **Chats** (top of the page) | only with a database: the saved conversations (open, continue, delete, delete all, new) |
| **Sign out** | asks first, then signs this browser out, removes the stored messages and ends the conversation for the tutor |
| **What's new in my project?** | only visible with a context project: the tutor looks at the folder and summarises recent changes |

### Reload and starting over

A reload, or closing and reopening the installed app, keeps the conversation: the messages come back and the tutor still
remembers them. Nothing is sent or spoken again.

* The **messages** are stored only in that browser (`localStorage`, the newest 200, about 100,000 characters). They are not
  encrypted: whoever can use the unlocked phone can read them. Without storage (blocked, full) the app works as before and
  a reload starts with an empty page.
* The tutor's **memory** is the OpenCode session on the computer. It goes on across reloads and server restarts. When it
  cannot (the session was deleted from OpenCode, the context folder changed, **New conversation** on another device), the
  page says in the chat that the messages above are no longer remembered.
* **New conversation** and **Sign out** remove the messages. So does the sign-in page (the sign-in expired, the password
  was changed or the token rotated). Another tailnet user signing in on the same browser does not get them, nor the
  tutor's memory of them. Two people who share one password on one browser can only be told apart by **Sign out**.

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

### Screen off or another app during a call

Android browsers silence a web page's microphone once the screen is off (an experimental browser flag can change that).
The page keeps the screen on by itself during a call, so instead of the power button use:

* **Lock screen** (a button shown during a call): the page turns pure black (an AMOLED panel then draws little), goes
  fullscreen where the browser allows it and ignores all touches, keys and the back button. The call goes on. To unlock,
  press and hold the small circle in the middle for 1.5 s (touch the screen to see it). The end of the call removes the
  cover by itself. It locks the page, not the phone: Home, the notification shade and the power button still work.

If you press the power button or switch apps anyway:

* The listening loop runs from the audio thread, not from page timers (which a hidden page gets about once a second), so
  pauses, the end phrase, the silence timeout and the spoken replies are meant to work as with the screen on.
* On Android the call also shows as a media notification. **Pause there hangs up**, and so does the play/pause button of a
  headset.
* **No guarantee.** Android, the battery saver (MIUI is strict) or the browser can still stop the page or silence the
  microphone. When the page is hidden and the microphone gives nothing but digital silence (or is muted by the system) for
  5 s while the page is listening, it says so aloud, once each time the page is hidden: "I can't hear you with the screen
  off. Please unlock your phone." (`web/mic-warning.mp3`, made with the project's own TTS).
* To see what your phone does, the server logs lines about a hidden call:
  `journalctl --user -u ai-tutor | grep 'call visibility'`. One when it is hidden (`ev=hidden`), one every 15 s (`ev=beat`,
  about those 15 s), one if the system mutes the microphone (`ev=mute`), one when the spoken warning is played (`ev=warn`), and one on the way back or at hang-up
  (`ev=visible` / `ev=end`, about the whole time). Numbers only, never words or audio:
  * `rms_max`, `rms_mean`: how loud the microphone was (the page notices speech above about 0.02); `zero_pct`: share of
    steps with pure digital silence; `near_pct`: share below 0.001, zeros included.
  * `muted` / `mutes`: the system's mute on the microphone now / times it was switched on; `mic`, `ctx`: the worst state of
    the microphone / audio engine.
  * `voiced_ms` out of `listen_ms`: speech found while the page was listening; `segs`: parts of speech sent; `rec_bytes`:
    size of what the recorder produced.
  * `ticks` (about 30 per second is healthy), `gap_ms` (longest stall), `audio_clock=1` (the loop ran from the audio thread).

### Always-on notes

* **Linux:** `scripts/install-service.sh` + `sudo loginctl enable-linger $USER` keeps it running without a login.
* **WSL2:** the service runs while the WSL distro runs. WSL does **not** start with Windows and stops when idle. *Untested idea:* a
  Windows Task Scheduler task "At log on" running `wsl.exe -d Ubuntu --exec /bin/sh -c "sleep infinity"` keeps the distro (and its
  systemd user services) alive. Adjust the distro name; I could not test this.

---

## Operations: start, restart, stop

The service installed by `scripts/install-service.sh` is the systemd **user** unit **`ai-tutor.service`** (`--name` changes it), listening on
`127.0.0.1:8765` (`AI_TUTOR_PORT`). Below, replace `ai-tutor` / `8765` if you chose other values. Details: [docs/operations.md](docs/operations.md).

### From the computer

```bash
systemctl --user status ai-tutor        # running? (also: systemctl --user is-active ai-tutor)
systemctl --user restart ai-tutor       # restart (after editing .env or updating the code)
systemctl --user stop ai-tutor          # stop
systemctl --user start ai-tutor         # start
systemctl --user enable ai-tutor        # start automatically at login (install-service.sh does this)
systemctl --user disable ai-tutor       # do not start at login (add --now to stop it as well)
```

* **Not installed as a service?** It runs in a terminal (`.venv/bin/python -m ai_tutor`): **Ctrl+C** stops it, run the command again to start. (The page's Restart button then answers 409.)
* **Logs:** `journalctl --user -u ai-tutor -f` (service) or the terminal (foreground). There is no log file in `state/` (it holds the token and the session id). Numbers only, never transcripts or the token.
* **Health check:** `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/` -> **`401` means alive** (it wants the token); `000` = nothing listens.
* **Fresh link for the phone:** `scripts/show-link.sh --base-url https://<machine>.<tailnet>.ts.net` (or `--auto`). `scripts/show-link.sh --rotate-token` invalidates **every** old link and cookie; no restart needed.
* **Phone access off / on** (network level, on the machine where Tailscale runs; with WSL2 that is Windows): `tailscale serve --https=443 off` / `tailscale serve --bg 8765`. The server keeps running; `tailscale serve status` shows what is published.
* **After a restart wait about 20 s:** Whisper and Kokoro load first (the port answers sooner, the first turn is slow until then).
* **Windows + WSL2:** after a Windows reboot WSL is **not** running and so neither is the service: open the Ubuntu terminal (or `wsl -d <distro>`) and keep it alive; see "Always-on notes".

### From the phone

1. **The page's Restart button (recommended):** **Options** -> **Restart server** -> confirm. It hangs up an active call, shows *Restarting... (about 20 s)* and reloads when the server answers. It works only when the server runs as a systemd service (otherwise HTTP 409 with a message).
   There is **no Stop button on purpose**: a stopped server cannot be started again from the page it serves.
2. **From the OpenCode mobile app:** open a session of an agent that has **shell access on that computer** and send a plain message; the agent runs the `systemctl --user` commands above and reports back.

   | English | Polish |
   |---|---|
   | *Restart the ai-tutor voice server* | *Zrestartuj serwer głosowy ai-tutor* |
   | *Show the status of the ai-tutor voice server* | *Pokaż status serwera głosowego ai-tutor* |
   | *Start the ai-tutor voice server* | *Uruchom serwer głosowy ai-tutor* |
   | *Stop the ai-tutor voice server* | *Zatrzymaj serwer głosowy ai-tutor* |

   **Stopping from the phone makes the call page unavailable** until you ask the agent (or the computer) to start it again: prefer **Restart**.
   This needs an agent that is **allowed to run those commands**; the tutor's own read-only agent (`ai-tutor-voice`) deliberately is not, and must not be.
3. **Emergency:** switch **Tailscale off on the phone** (VPN toggle in the app). Lost phone: also `scripts/show-link.sh --rotate-token`.

### Quick fixes

| Symptom | Cause -> fix |
|---|---|
| Login box / **401** page | token rotated or cookie expired -> `scripts/show-link.sh --base-url https://...`, open the whole link once |
| Stuck on **Thinking...** | agent run hangs -> **Restart server** (or `systemctl --user restart ai-tutor`); a turn is aborted by itself after 150 s |
| **No sound** | phone volume / silent mode; start the call with a tap; check `python -m ai_tutor --check` for installed voices; replies that are not English or longer than ~800 characters are text only |
| **502 / Bad Gateway** from `tailscale serve` | the server is down -> `systemctl --user start ai-tutor`, wait ~20 s |
| `Address already in use` / the service restarts every 5 s | **another copy runs on the same port** (usually one started by hand next to the service) -> `ss -ltnp \| grep 8765`, stop the extra copy, then `systemctl --user restart ai-tutor` |
| Nothing works after a Windows reboot | WSL is not running -> start the distro (see above) |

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
| `AI_TUTOR_AGENT` (`AL_VOICE_CALL_AGENT`) | `opencode` | the backend: `opencode`, or `api` for the [Claude API](#the-claude-api-backend-ai_tutor_agentapi). Any other value is an OpenCode agent name to use instead of `ai-tutor-voice` (**then you own the permissions**) |
| `AI_TUTOR_ANTHROPIC_API_KEY` | *(none)* | key of the `api` backend. Never logged, never sent to the browser, not passed to child processes |
| `AI_TUTOR_API_DAILY_TURNS` / `AI_TUTOR_API_DAILY_USD` | `200` / `0.50` | hard daily limits of the `api` backend (`0` = send nothing) |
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
| `AI_TUTOR_DEVICE_STT` | `1` | [speech recognition on the phone](#speech-recognition-on-the-phone); `0` = on the server only |
| `AI_TUTOR_SUPERTONIC_STEPS` | `8` | Supertonic synthesis steps (fewer = faster, rougher) |
| `AI_TUTOR_WORKER_URL` | *(unset)* | second machine for more Supertonic capacity: address of the voice worker, `https://host[:port]` or `http://host:port` |
| `AI_TUTOR_WORKER_SECRET` / `AI_TUTOR_WORKER_SECRET_FILE` | *(unset)* | shared secret (32+ characters) of the app and the worker |
| `AI_TUTOR_WORKER_TIMEOUT` / `AI_TUTOR_WORKER_COOLDOWN` | `8` / `30` | seconds per sentence before it is spoken locally / seconds a failed worker is left alone |
| `AI_TUTOR_WORKER_HOST` / `AI_TUTOR_WORKER_PORT` / `AI_TUTOR_WORKER_QUEUE` | `127.0.0.1` / `8766` / `4` | worker side: bind address, port, requests held at once (more get `503`) |
| `AI_TUTOR_TELEMETRY` / `AI_TUTOR_TELEMETRY_FILE` | `off` / `<state>/telemetry.jsonl` | `jsonl` or `console`: OpenTelemetry spans and metrics. The file also takes the `api` backend's [usage records](docs/adr/0008-api-usage-records.md) when there is no database (also with `off`); report: `python -m ai_tutor.db usage` |

### The Claude API backend (`AI_TUTOR_AGENT=api`)

Instead of OpenCode, the server can call the Claude API itself ([ADR 0005](docs/adr/0005-claude-api-directly.md)). The default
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

### Saved conversations and notes (`api` backend with Postgres)

Optional ([ADR 0006](docs/adr/0006-conversations-and-notes-in-postgres.md)). Several saved conversations, the same ones on every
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

### Speech recognition on the phone

Part of the app ([ADR 0001](docs/adr/0001-on-device-speech-recognition.md)): the browser (phone or computer) downloads the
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
   **also on mobile data**, and then tests the device's speed. The line under the call buttons shows the progress. You can
   call straight away: the server recognises your speech until the device is ready.
3. So that a call is not disturbed, the download slows down while one is running, and the speed test waits until you hang up.
4. The line then says **Speech recognition: on this device**, or **on the server** with the reason.
5. A device is too weak, and stays on the server, when it needs more than `DEVICE_TEST_MAX_MS` (6 s, `web/stt-client.js`)
   for the test, cannot run the model, or the page died while the model was running. The browser remembers this;
   **Test this device again** repeats the test.
6. The server also listens while the device is not ready yet, after a failed download (tried again on the next visit), in a
   browser that cannot run the model, and for a single part in which the device hears nothing, errors or takes too long.
   After two failures in a row the server takes over until you reload the page.
7. On a phone the recognition is limited to two CPU threads, so that it does not take the processor from the page (and on
   busy cores two are faster than four). A computer keeps the runtime's own choice.

Accuracy can be lower than the server's. Measured word errors and times are in the ADR.

### Supertonic, voice worker, telemetry and load test

All optional; nothing here is on by default ([ADR 0003](docs/adr/0003-single-voice-supertonic.md)).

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
  ([operations](docs/operations.md#voice-worker-a-second-machine-that-speaks-faster)).

  The worker listens on loopback only. To reach it from another machine either publish it inside your tailnet
  (`tailscale serve --bg --https=8766 8766` on the worker, never `funnel`) or set `AI_TUTOR_WORKER_HOST` to its private
  VPN address.
* **Telemetry:** `AI_TUTOR_TELEMETRY=jsonl` writes OpenTelemetry spans (`ai_tutor.turn`, `.stt`, `.agent`, `.tts`: engine,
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
Details and attribution text: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

### Where the program looks for `opencode`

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

### Paths in `.env`

Write paths as full paths, `~/...` or `$HOME/...` (existing environment variables only). `~name/...` is **another user's home**
(`~Projects/cv` is a typo for `~/Projects/cv`): the program stops with one line such as
`AI_TUTOR_CONTEXT_DIR is not a usable path ('~Projects/cv'): '~Projects' means the home of a user called 'Projects', and there is no such user. Did you mean '~/Projects/cv'?`
(`python -m ai_tutor --check` shows it as a `FAIL` row and still runs the other checks). Nothing is guessed, and a bad
`AI_TUTOR_CONTEXT_DIR` never silently turns the read-only context project off.

### Optional: a read-only context project

Set `AI_TUTOR_CONTEXT_DIR=/path/to/folder` (or `~/path/to/folder`) in `.env` (a folder with your CV, interview notes, a study diary ... ; path without spaces) and run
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
* **Call stops when the screen locks** -> use the **Lock screen** button instead of the power button; also set the browser's and Tailscale's battery to "No restrictions". The `call visibility` log lines show what happened ([Screen off](#screen-off-or-another-app-during-a-call)).
* **Hangs on "Thinking..." / 502 / nothing answers** -> see [Operations](#operations-start-restart-stop) (Restart button, `systemctl --user restart ai-tutor`).

## 5. Security notes (short)

* Binds **127.0.0.1 only**; every route needs the **token** (URL fragment -> HttpOnly SameSite=Lax cookie); rate limits and size caps; model from an allowlist.
* Exposure only through **`tailscale serve`** (tailnet-only). **Never `tailscale funnel`.** Set `AI_TUTOR_PUBLIC_HOST=<machine>.<tailnet>.ts.net` so the server only answers to that name (and localhost).
* `requirements.txt` is **hash-pinned** and installed with `--require-hashes`; unusual packages (`httpx2`, `httpcore2`) are explained in [docs/security.md](docs/security.md#supply-chain).
* `scripts/show-link.sh --rotate-token` invalidates every link and cookie at once (a running server notices immediately).
* The agent is read-only by permission policy; no context project = nothing readable. The link contains the token - treat it like a password.
* **Password sign-in (optional):** `scripts/set-password.sh` stores only a salted **scrypt** hash (`state/voice-call-password`, chmod 600);
  no plaintext anywhere, nothing in `.env`. Wrong guesses are throttled with a growing lockout (5 in a row -> 30 s, doubling up to 15 min)
  and at most 2 hash checks run at once; a valid **token link** still signs in during a password lockout, so you cannot be locked out of your
  own app. Changing or clearing the password signs every browser out. A human passphrase is weaker than the 43-character token, so the
  protection is: tailnet-only exposure + a long passphrase + the throttle. Never combine a short password with `tailscale funnel`.
* Full model and hardening checklist: [docs/security.md](docs/security.md).

## 6. Tests

```bash
.venv/bin/python -m unittest discover -s tests            # ~470 tests, ~50 s; real-engine tests skip without models / optional packages
# the database layer against a THROWAWAY Postgres (every test drops its tables; the database name must end in _test):
docker run -d --name tutor-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=tutor_test -p 127.0.0.1:55432:5432 postgres:17
TUTOR_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/tutor_test .venv/bin/python -m unittest discover -s tests -p test_db_postgres.py
docker rm -f tutor-test-pg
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
  limits, the "Lock screen" button and the spoken warning, Bluetooth headsets and real-room echo are **unverified**.
* **iOS / Safari is untested.** The code accepts MP4/AAC and has iOS workarounds (audio unlock, separate cookie jar for home-screen apps -> paste the link
  into the login box), but it was never run on an iPhone.
* **Barge-in ("Let me interrupt the tutor") is untested on real hardware** and without headphones the tutor can hear itself; the first ~0.3 s of the interrupting speech is lost.
* English only: Whisper `small.en` is English-only; Polish words are misrecognised; replies containing Polish diacritics are shown but not spoken.
* Turn based, not full duplex: it listens, then thinks, then speaks. First audio about 5 s after you stop talking (Sonnet, 4 CPU cores).
* Long tutor replies: only the first ~800 characters are spoken (the rest is text).
* Tested only with Python 3.10 on Linux x86_64 (WSL2 Ubuntu) and OpenCode 2.4.5; the pip fallback of `setup.sh` was exercised only up to `pip install -r requirements.txt` in a uv-made venv (the test machine has no `python3-venv`).
* The Windows Task Scheduler auto-start idea and WSL NAT-mode port forwarding are **untested**; `tailscale serve` was verified on Windows with WSL mirrored networking (Tailscale 1.84.2).
* The systemd unit was generated and syntax-read, but `systemctl --user enable --now` was not executed on the build machine (see [troubleshooting](docs/troubleshooting.md#a-note-on-systemd-analyze-on-wsl) for why).
* One turn at a time, one user. Several conversations only with a database (`api` backend); two devices do not update each other live: a device shows the other's messages when you come back to the page.
* The fallback Piper voice `en_US-lessac-medium` is **research-use-only** data - see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## 8. License

**MIT** - Copyright (c) 2026 Michał Heleniak. You may use, copy, modify, merge, publish, distribute, sublicense and sell this software, including
commercially, for free; it comes with **no warranty** (see [LICENSE](LICENSE)).

The software and models that ai-tutor *installs* (it does not bundle them) keep their own licences: faster-whisper, Whisper weights, onnxruntime,
kokoro-onnx (MIT), Kokoro weights (Apache-2.0), **piper-tts, phonemizer, espeak-ng and the bundled ffmpeg (GPL)**, and Piper voices (the default
`en_US-lessac-medium` is restricted to research use; `alba` is CC BY 4.0; `cori` is public domain). Read [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) before redistributing
an environment or using the project commercially.
