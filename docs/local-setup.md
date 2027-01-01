# Local setup: your own computer and your phone

The tutor on one computer (Linux, or Windows with WSL2), reached from an Android phone over Tailscale. This uses the
**default backend, OpenCode** with a Claude subscription. Without OpenCode, use the
[Claude API backend](configuration.md#the-claude-api-backend-ai_tutor_agentapi) and run `scripts/setup.sh --skip-agent`.
The public server is a different setup: see [operations](operations.md#the-public-server).

Next: [using the app](using-the-app.md) · [configuration](configuration.md) · [Tailscale](tailscale-serve.md) ·
[troubleshooting](troubleshooting.md)

## What you need (checklist)

### On the computer (Linux, or Windows with WSL2 Ubuntu - systemd enabled)

- [ ] **Python 3.10+** - developed on **3.10.12** (the public server and the voice worker run 3.12; other versions untested; the pins in `requirements.txt` were made with 3.10 on Linux x86_64)
- [ ] **[uv](https://docs.astral.sh/uv/)** (recommended; `curl -LsSf https://astral.sh/uv/install.sh | sh`) - *or* `python3 -m venv` + pip (on Ubuntu: `sudo apt install python3-venv`)
- [ ] **git**
- [ ] **OpenCode V2** (tested: **2.4.5**, `opencode --version`), logged in with a **Claude subscription** through the provider **`claude-agent`**
      (`opencode auth login` -> *Claude Agent*; check with `opencode auth list` and `opencode models | grep claude-agent`).
      Installed with npm: `npm install -g @opencode/cli` -> needs **Node.js** (v22 was used; install via [nvm](https://github.com/nvm-sh/nvm)). See https://opencode.ai/docs for other install methods.
      The program finds `opencode` itself, also when your shell has not loaded nvm - see [Where the program looks for `opencode`](configuration.md#where-the-program-looks-for-opencode).
- [ ] **Disk:** about **1.6 GB used** (measured: virtualenv 0.65 GB + models 0.97 GB: Whisper 0.46, Kokoro 0.34, Piper 0.06, in-browser recognition 0.14), keep **~3 GB free** while installing (download temp files, package cache). Optional extra Piper voices: +60..115 MB each.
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
- [ ] Android browsers usually silence the microphone once the screen is off: for the pocket or the table use the [**Lock screen**](using-the-app.md#screen-off-or-another-app-during-a-call) button instead of the power button

### Optional

- [ ] A systemd **user service** so the tutor is always on (`scripts/install-service.sh`)
- [ ] A **context project** folder (your CV / notes) that the tutor may read - off by default

## Setup (copy-paste)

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

> **Never use `tailscale funnel`.** It would publish the app on the public internet. Details: [security](security.md), [Tailscale](tailscale-serve.md).

```bash
# 7. the link for the phone (name from `tailscale status`, e.g. my-pc.tail1234.ts.net)
scripts/show-link.sh --base-url https://<machine>.<tailnet>.ts.net
#    or let the script ask the Tailscale CLI:  scripts/show-link.sh --auto
```

### First call from the phone

1. Send the link to the phone privately (note-to-self, password manager, `tailscale file cp`).
2. Open it **once** in **Chrome** with Tailscale connected. The token in the `#t=` part is never sent to a server: the page swaps
   it for a secure cookie (valid 90 days) and removes it from the address bar. Do this once per browser. The page first
   says that it will [download the speech recognition](configuration.md#speech-recognition-on-the-phone); tap **Continue**.
   If you set a password (step 4b), you can also just open `https://<machine>.<tailnet>.ts.net/` with no token and sign in
   with the password - easier on a new device. Both ways give the same session.
3. Tap **Call**, allow the microphone, and start talking. **Finish your turn by saying "that's over for now"** ([how turns end](using-the-app.md#how-to-end-your-turn-the-end-phrase)). The panel with the moving ribbons shows *Listening -> Hearing you -> Thinking -> speaking*; the ribbons follow your voice and the tutor's.
   If they stand still, your device asks for reduced motion (on Android: *Remove animations*): **Options** ->
   **Voice animation** turns them on anyway, or off for a still picture; the choice is remembered in that browser.
   Optional: Chrome menu -> **Add to Home screen**. **Hang up** ends the call; **Mute** pauses the microphone.

## Always-on notes

* **Linux:** `scripts/install-service.sh` + `sudo loginctl enable-linger $USER` keeps it running without a login.
* **WSL2:** the service runs while the WSL distro runs. WSL does **not** start with Windows and stops when idle. *Untested idea:* a
  Windows Task Scheduler task "At log on" running `wsl.exe -d Ubuntu --exec /bin/sh -c "sleep infinity"` keeps the distro (and its
  systemd user services) alive. Adjust the distro name; I could not test this.
