# Troubleshooting

First step for almost everything: `.venv/bin/python -m ai_tutor --check` (models, voices, OpenCode binary, agent installed, context folder).
Logs: `journalctl --user -u ai-tutor -f` (service) or the terminal (foreground). Open the page and look at the grey notice line.

| Symptom | Cause | Fix |
|---|---|---|
| Phone: "Microphone access needs a secure (https) page" / no microphone prompt | page opened over plain `http://` (a LAN IP) or the browser has blocked the site | use the `https://<machine>.<tailnet>.ts.net` link from `tailscale serve`; in Chrome: lock icon -> Site settings -> Microphone -> Allow; Android Settings -> Apps -> Chrome -> Permissions -> Microphone |
| Page shows a login box / "Wrong or expired link" / API says 401 | token rotated, cookie expired (90 days) or you opened the link without `#t=...` | run `scripts/show-link.sh --base-url https://...` and open the **whole** link again (once per browser) |
| 429 "too many failed attempts" | 10 wrong tokens in a minute | wait a minute; a correct token always works |
| "Connected" but the tutor never answers / `agent returned no text` | OpenCode not logged in, provider `claude-agent` missing, or the model id is wrong | run `opencode run --model claude-agent/sonnet "hi"` in a terminal; log in (`opencode auth login`); check `opencode models`; set `AI_TUTOR_MODEL_SONNET` if your provider id differs |
| "the read-only voice agent is not installed" | agent file missing in the OpenCode agents folder | `.venv/bin/python -m ai_tutor.agent_policy install` (then, if the tutor still cannot find it, restart the OpenCode background service: `opencode service restart`) |
| "opencode binary not found" (service only) | the systemd unit's `PATH` lacks the folder of `opencode` / `node` (nvm!) | re-run `scripts/install-service.sh` (it records the current `PATH`), or set `AI_TUTOR_OPENCODE_BIN=/full/path` in `.env` |
| `voice engines unavailable: ... not found under models/...` | models not downloaded | `scripts/setup.sh` or `python scripts/download_models.py` |
| First reply after start is slow (10-20 s) | models load on the first use; the server warms Whisper + Kokoro in the background at start | wait for `models warm` in the log; later turns take ~5 s to first audio |
| Each turn is slower than ~5 s to first audio | `AI_TUTOR_OPENCODE_STANDALONE=1` (private server per turn), a busy CPU, or Haiku (see [benchmark](benchmark.md)) | unset standalone; close other heavy programs; keep Sonnet |
| The turn is never sent / the tutor does not react to my end phrase | see [My end phrase is not recognised](#my-end-phrase-is-not-recognised) | **Send**, or wait for the silence timeout (10 s) |
| Words misrecognised, especially **Polish words** | the Whisper model is English-only (`small.en`, language forced to English) | speak English; Polish names/words will come out as English-sounding guesses (by design the tutor then answers in English and encourages you to retry). Better accuracy: a larger English model is slower; multilingual models are not wired up |
| `AI_TUTOR_STT_MODEL=base.en` says model not installed | only `small.en` is downloaded by default | put a faster-whisper `base.en` folder (with `model.bin`) in `models/whisper/base.en/` |
| Call ends when the phone screen turns off / the tab goes to background | Chrome suspends the microphone and the page; the page tries to keep the screen awake (Wake Lock) while a call is active | keep the screen on during the call; set Chrome and Tailscale battery usage to "No restrictions"; put the call in a Chrome tab you do not leave |
| Tutor hears itself / answers its own voice | speaker volume + mic on the same phone | use headphones; leave "Let me interrupt the tutor" off unless you wear them |
| `[W:onnxruntime ... GPU device discovery failed ... /sys/class/drm/card0/device/vendor]` in the log | onnxruntime probing for a GPU on WSL2/headless machines | harmless, ignore |
| `tailscale serve` works on the PC but the phone gets "can't reach" | phone not on the same tailnet, Tailscale off on the phone, MagicDNS/HTTPS certificates not enabled | open the Tailscale app on the phone (connected?), enable MagicDNS and HTTPS in the Tailscale admin console (DNS page) |
| WSL: link works only while the WSL terminal is open | WSL stopped (it stops when no process keeps it alive, and does not start with Windows) | see README "Always-on"; a systemd user service keeps the app up while WSL runs |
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
