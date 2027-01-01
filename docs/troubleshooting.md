# Troubleshooting

First step for almost everything: `.venv/bin/python -m ai_tutor --check` (models, voices, OpenCode binary, agent installed, context folder).
Logs: `journalctl --user -u ai-tutor -f` (service) or the terminal (foreground). Open the page and look at the grey notice line.
Start / restart / stop, health check, phone access on/off and what to do from the phone: [operations](operations.md).

| Symptom | Cause | Fix |
|---|---|---|
| Phone: "Microphone access needs a secure (https) page" / no microphone prompt | page opened over plain `http://` (a LAN IP) or the browser has blocked the site | use the `https://<machine>.<tailnet>.ts.net` link from `tailscale serve`; in Chrome: lock icon -> Site settings -> Microphone -> Allow; Android Settings -> Apps -> Chrome -> Permissions -> Microphone |
| Page shows a login box / "Wrong or expired link" / API says 401 | token rotated, cookie expired (90 days) or you opened the link without `#t=...` | run `scripts/show-link.sh --base-url https://...` and open the **whole** link again (once per browser) |
| Forgot the password | - | `scripts/set-password.sh` on the computer (or the token link instead) |
| "Too many attempts. Try again in M:SS" | password lockout after 5 wrong tries | wait, or sign in with the token link; the lockout doubles up to 15 min |
| "The server is busy" on sign-in | more than 2 password checks at once | try again in a moment; the token link is not affected |
| 429 "too many failed attempts" | 10 wrong tokens in a minute | wait a minute; a correct token always works |
| "Connected" but the tutor never answers / `agent returned no text` | OpenCode not logged in, provider `claude-agent` missing, or the model id is wrong | run `opencode run --model claude-agent/sonnet "hi"` in a terminal; log in (`opencode auth login`); check `opencode models`; set `AI_TUTOR_MODEL_SONNET` if your provider id differs |
| Stuck on **Thinking...** (past the 150 s turn limit, or every turn) | an agent run hangs (OpenCode / provider) | page: **Restart server**; computer: `systemctl --user restart ai-tutor` ([operations](operations.md)) |
| *Restart server* says "restart works only when the server runs as a systemd service" (409) | the server runs in a terminal, not as the service | Ctrl+C and start it again, or `scripts/install-service.sh` |
| `cannot bind 127.0.0.1:8765: ... Address already in use` / the service restarts every 5 s | another copy already owns the port (usually one started by hand next to the service) | `ss -ltnp \| grep 8765` shows the owner; stop the extra copy, then `systemctl --user restart ai-tutor` |
| Browser: **502 Bad Gateway** from `tailscale serve` | the server behind it is down | `systemctl --user status ai-tutor`, `systemctl --user start ai-tutor`, wait ~20 s |
| Call works but there is **no sound** | volume / silent mode, call not started by a tap, no voice installed, reply not English or over ~800 characters (text only) | check volume, hang up and tap **Call** again, `python -m ai_tutor --check` |
| Effort: *unknown effort (allowed: default, low, medium, high)* (HTTP 400) | a script sent `X-Effort: xhigh` / `max` / anything else | use one of the four values; the page only offers these |
| `warn AI_TUTOR_EFFORT=... is not allowed` in `--check` / at start | typo in `.env` | use `default`, `low`, `medium` or `high` (until fixed `default` applies) |
| "the read-only voice agent is not installed" | agent file missing in the OpenCode agents folder | `.venv/bin/python -m ai_tutor.agent_policy install` (then, if the tutor still cannot find it, restart the OpenCode background service: `opencode service restart`) |
| `opencode binary: not found on PATH or in the usual places` (`--check`, the page, or the service log) | `opencode` is not on this process's `PATH` and not in any folder the program knows. Classic: it was installed with npm under **nvm** (`~/.nvm/versions/node/<version>/bin/opencode`), which only shells that loaded nvm have on `PATH` (services, cron, IDEs, `ssh host cmd` do not) | the program already searches `~/.nvm/versions/node/*/bin` (newest first), `~/.local/bin`, volta, bun, fnm, ... - see the list printed after `Searched:`. Otherwise: in a shell where it works run `command -v opencode` and put that into `.env` as `AI_TUTOR_OPENCODE_BIN=/full/path/to/opencode` (prefer a stable symlink such as `ln -s "$(command -v opencode)" ~/.local/bin/opencode`: the nvm path contains the Node **version** and changes with every Node update) |
| `AI_TUTOR_OPENCODE_BIN points to a missing/non-executable file: ...` | the variable is set to a path that does not exist (e.g. an old nvm version folder after a Node update) or is not executable. It is deliberately not ignored | fix the path (or remove the line to let the program search); `chmod +x` if it exists |
| service: opencode starts from the terminal but the service says it cannot run it / `env: node: No such file or directory` | the systemd unit has a fixed `PATH` that lacks the folder of `opencode` and `node` (nvm!) | re-run `scripts/install-service.sh` (it adds the folder where it finds `opencode`, even if your shell has no nvm) and **again after every Node update**; `scripts/install-service.sh --dry-run` shows the unit's `PATH` |
| `AI_TUTOR_CONTEXT_DIR is not a usable path ('~Projects/cv'): '~Projects' means the home of a user called 'Projects' ...` (or the same for `AI_TUTOR_MODELS_DIR`, `AI_TUTOR_STATE_DIR`, `AI_TUTOR_AGENT_DIR`, `AI_TUTOR_OPENCODE_BIN` ...) | `~name/...` means the home of ANOTHER user; the program refuses to guess (and refuses to start rather than silently turn the read-only context project off) | write `~/Projects/cv`, `$HOME/Projects/cv` or the full path. A path that does not exist or is a file instead of a folder gets its own message. `--check` shows it as a `FAIL` row and still runs the other checks |
| `voice engines unavailable: ... not found under models/...` | models not downloaded | `scripts/setup.sh` or `python scripts/download_models.py` |
| First reply after start is slow (10-20 s) | models load on the first use; the server warms Whisper + Kokoro in the background at start | wait for `models warm` in the log; later turns take ~5 s to first audio |
| Each turn is slower than ~5 s to first audio | `AI_TUTOR_OPENCODE_STANDALONE=1` (private server per turn), a busy CPU, or Haiku (see [benchmark](benchmark.md)) | unset standalone; close other heavy programs; keep Sonnet |
| The turn is never sent / the tutor does not react to my end phrase | see [My end phrase is not recognised](#my-end-phrase-is-not-recognised) | **Send**, or wait for the silence timeout (10 s) |
| Words misrecognised, especially **Polish words** | the Whisper model is English-only (`small.en`, language forced to English) | speak English; Polish names/words will come out as English-sounding guesses (by design the tutor then answers in English and encourages you to retry). Better accuracy: a larger English model is slower; multilingual models are not wired up |
| `AI_TUTOR_STT_MODEL=base.en` says model not installed | only `small.en` is downloaded by default | put a faster-whisper `base.en` folder (with `model.bin`) in `models/whisper/base.en/` |
| Call ends when the phone screen turns off / the tab goes to background | Chrome suspends the microphone and the page; the page tries to keep the screen awake (Wake Lock) while a call is active | use the page's **Lock screen** button instead of the power button ([screen off](using-the-app.md#screen-off-or-another-app-during-a-call)); set Chrome and Tailscale battery usage to "No restrictions"; the `call visibility` log lines show what happened |
| Tutor hears itself / answers its own voice | speaker volume + mic on the same phone | use headphones; leave "Let me interrupt the tutor" off unless you wear them |
| `[W:onnxruntime ... GPU device discovery failed ... /sys/class/drm/card0/device/vendor]` in the log | onnxruntime probing for a GPU on WSL2/headless machines | harmless, ignore |
| `tailscale serve` works on the PC but the phone gets "can't reach" | phone not on the same tailnet, Tailscale off on the phone, MagicDNS/HTTPS certificates not enabled | open the Tailscale app on the phone (connected?), enable MagicDNS and HTTPS in the Tailscale admin console (DNS page) |
| WSL: link works only while the WSL terminal is open | WSL stopped (it stops when no process keeps it alive, and does not start with Windows) | see [always-on notes](local-setup.md#always-on-notes); a systemd user service keeps the app up while WSL runs |
| `python -m venv failed` in `setup.sh` | Ubuntu without `python3-venv` and without `uv` | `sudo apt install python3-venv` or install uv |
| `uv pip install` cannot find `piper-tts==1.8.0` or a wheel for your Python | the pins were made with Python 3.10 on Linux x86_64 | use Python 3.10 (`uv venv --python 3.10`), or relax the failing pin in a copy of `requirements.txt` |
| After changing `AI_TUTOR_CONTEXT_DIR` the tutor cannot read the folder | the agent file has the old rules | `.venv/bin/python -m ai_tutor.agent_policy install` (the page starts a fresh conversation automatically because the working folder changed) |
| `tests` fail on a machine without models | the real-engine tests need the downloaded models | they skip when models are missing; run `scripts/setup.sh` first for the full suite |

### My end phrase is not recognised

The turn ends when the recognised text **ends with** the end phrase (default "that's over for now"). Whisper `small.en` is a small model and may
mishear a short phrase, especially with an accent or background noise. Checklist:

1. Look at the dashed bubble "You (not sent yet)": it shows exactly what Whisper understood. If it keeps writing the same variant (e.g. "that's over four now"),
   the matcher already tolerates small slips (about 3 letters for the default phrase), but not everything.
2. **Choose a longer, clearer phrase**: more distinct syllables are matched more reliably than a short one, e.g.
   `AI_TUTOR_END_PHRASE=I have finished my turn now` in `.env` (restart the server), or type it in the **End phrase** field on the page (per browser).
   Avoid phrases you might say inside a sentence, and very short ones ("done", "over").
3. Say it as a separate, clear sentence after a short pause, at normal volume, not trailing off. The phrase must be the **last** thing you say; "that's over for now, I think" is
   still accepted (up to two filler words like "okay", "thank you"), more than that is not.
4. You are never stuck: tap **Send**, or wait for the safety timeout (`AI_TUTOR_END_TIMEOUT_MS`, default 10 s; the hint line counts down). **Clear** throws the text away.
5. Measure it: in the server log each turn ends with `end=phrase|timeout|button` and `phrase_edits=N` (edit distance of the best match of the phrase against the end of your
   text; 0 = exact). Count after a few days: many `end=timeout`/`end=button` turns with `phrase_edits` of about 8 or less are phrases that Whisper heard wrongly.
   `journalctl --user -u ai-tutor | grep 'turn model='`. Numbers only are logged, never your words.
6. A phrase in the middle of a sentence deliberately does not send ("I told him that's over for now because..."), and the phrase alone with nothing before it is ignored.

### A note on `systemd-analyze` on WSL

On the WSL2 machine used to build this repo, running `systemd-analyze --user verify <unit>` **replaced the user manager's private control
socket** (the machine has no `dbus-user-session`, so that socket is the only way `systemctl --user` talks to the manager). The
running services kept running, but `systemctl --user` printed "Failed to connect to bus" until the manager was re-executed. Do not
run it there unless `dbus-user-session` is installed (`sudo apt install dbus-user-session`, then restart WSL). `scripts/install-service.sh --dry-run`
prints the generated unit without touching anything.
