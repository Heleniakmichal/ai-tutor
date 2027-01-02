# Operations: start, restart, stop

How to keep the tutor's server running, from the computer and from the phone. The first part is about the
[local setup](local-setup.md); [the public server](#the-public-server) has its own section.

Names used below (change them if you installed differently):

| What | Default |
|---|---|
| systemd **user** unit | `ai-tutor.service` (written by `scripts/install-service.sh`; `--name NAME` changes it) |
| port | `8765` (`AI_TUTOR_PORT`, `--port`); the server always listens on `127.0.0.1` only |
| repo | the folder you cloned; run the scripts from there |

## From the computer

```bash
systemctl --user status ai-tutor          # running? since when? last log lines
systemctl --user is-active ai-tutor       # one word: active / inactive / failed
systemctl --user restart ai-tutor         # restart (after editing .env or updating the code)
systemctl --user stop ai-tutor            # stop; nothing listens on the port until you start it again
systemctl --user start ai-tutor           # start
systemctl --user enable ai-tutor          # start automatically at login (install-service.sh already did this)
systemctl --user disable ai-tutor         # do not start at login (a running copy keeps running; add --now to stop it too)
```

**Not installed as a service?** Then the server runs in a terminal: `.venv/bin/python -m ai_tutor`. **Ctrl+C** stops it; to restart,
press Ctrl+C and run the command again. The page's *Restart server* button does not work in that case (HTTP 409, see below).
`scripts/install-service.sh` installs the service (`--dry-run` shows the unit first, `--uninstall` removes it).

### Logs

```bash
journalctl --user -u ai-tutor -f                    # follow
journalctl --user -u ai-tutor -n 100 --no-pager     # the last 100 lines
journalctl --user -u ai-tutor --since "30 min ago" | grep 'turn model='    # one numbers-only line per turn
```

In a foreground run the log is the terminal. There is **no log file** in the state folder (`state/` holds the access token and the
session id only). The log never contains the token, transcripts, replies or audio.

### Is it alive? (health check)

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/
```

| Output | Meaning |
|---|---|
| `401` | alive: the server answered and wants the token (this is the normal answer without credentials) |
| `000` (or "connection refused") | nothing listens on that port: the server is stopped, still starting or crashed. `systemctl --user status ai-tutor` |
| anything else | something other than this server may own the port: `ss -ltnp \| grep 8765` |

After a start or restart the port answers within a few seconds, but Whisper and Kokoro take about **20 s** to load; the first turn
before that is slow.

### A fresh link for the phone

```bash
scripts/show-link.sh --base-url https://<machine>.<tailnet>.ts.net     # prints the link with the token: treat it like a password
scripts/show-link.sh --auto                                            # asks the Tailscale CLI for the machine name
scripts/show-link.sh --rotate-token                                    # new token: EVERY old link and cookie stops working at once
```

`--rotate-token` does not need a restart: the running server notices the new token file immediately. Open the new link once on
each phone/browser you use.

### Phone access off / on (network level)

The server itself is always loopback-only; the phone reaches it through `tailscale serve`. To cut the phone off without touching the server, run
on the machine where Tailscale runs (with WSL2 that is **Windows**, in PowerShell, `tailscale.exe`):

```bash
tailscale serve --https=443 off           # phone access off (the server keeps running locally)
tailscale serve --bg 8765                 # phone access on again (use your port)
tailscale serve status                     # what is published; must say "(tailnet only)"
```

Never `tailscale funnel` (public internet).

### After a Windows reboot (WSL2)

WSL does not start with Windows. The systemd user service starts when the WSL distro starts, so: open the Ubuntu terminal (or run
`wsl -d <distro>` in PowerShell) and keep WSL alive, wait about 20 s, then check
`systemctl --user is-active ai-tutor`. See [always-on notes](local-setup.md#always-on-notes) for the keep-alive idea.

## From the phone

### 1. The *Restart server* button in the page (recommended)

**Options** -> **Restart server** -> confirm. The page hangs up an active call, asks the server to restart and shows
*Restarting... (about 20 s)*; when `/api/status` answers again it reloads itself.

What happens on the server (`POST /api/admin/restart`):

* same rules as every other POST: valid token/cookie required, same-origin only, no body, at most 3 requests a minute;
* it works **only when the process was started by systemd** (the environment variable `INVOCATION_ID` is set, which systemd does for services). Anywhere
  else the answer is **409** with a message, and nothing happens;
* the answer is `202 {"ok": true}`; about 0.5 s later, once the reply has been sent, the server refuses new turns, aborts running agent
  commands and exits cleanly (exit code 0). The unit has `Restart=always`, so systemd starts it again after `RestartSec` (5 s);
* a copy started by hand from a shell *inside another service* (an agent's shell, for example) inherits that service's `INVOCATION_ID`, passes the check, and would simply exit
  without coming back. Use the button only on the service you installed.

**There is deliberately no Stop button/endpoint.** A stopped server cannot be started again from the phone page, because the page is the server.
Restart covers "it hangs" without that trap.

### 2. From the OpenCode mobile app (stop / start / status too)

Open a session of an **agent that can run shell commands on that computer** and send a plain message. The agent runs the `systemctl --user` commands and reports back:

| English | Polish |
|---|---|
| Restart the ai-tutor voice server | Zrestartuj serwer głosowy ai-tutor |
| Show the status of the ai-tutor voice server | Pokaż status serwera głosowego ai-tutor |
| Start the ai-tutor voice server | Uruchom serwer głosowy ai-tutor |
| Stop the ai-tutor voice server | Zatrzymaj serwer głosowy ai-tutor |
| Check that http://127.0.0.1:8765/ answers (401 means alive) and show the last 20 log lines of ai-tutor | Sprawdź, czy http://127.0.0.1:8765/ odpowiada (401 = działa) i pokaż ostatnie 20 linii logu ai-tutor |

* **Stopping from the phone makes the call page unavailable** until you ask the agent (or the computer) to start it again. Prefer **Restart**.
* This needs an agent that is **allowed to run those commands**. The tutor's own read-only agent (`ai-tutor-voice`) deliberately cannot, and must not be
  given that permission: it is exposed to whatever is said in the call. Use a separate agent of yours.
* `systemctl --user` works only for the user that owns the service; the agent must run as that user.

### 3. Emergency: switch Tailscale off on the phone

If you lose the phone, or just want the page out of reach right now: turn Tailscale off on the phone (VPN toggle in the Tailscale app).
The page is then unreachable from it. For a lost phone also rotate the token on the computer (`scripts/show-link.sh --rotate-token`) and, if you want
to be thorough, remove the device in the Tailscale admin console.

### Forgot the password / locked out

```bash
scripts/set-password.sh            # set a new one (in a terminal on the computer; signs every browser out)
scripts/set-password.sh --clear    # remove the password entirely: token link only
```
You do **not** need the old password to replace it - which is exactly why changing it should be rare and deliberate. A password
lockout (5 wrong tries -> 30 s, then doubling to 15 min) never blocks the **token link**, so sign in with the link meanwhile.

## The public server

For a server that people reach from the internet ([ADR 0007](adr/0007-public-access-through-cloudflare-tunnel.md),
[security](security.md#public-mode-behind-a-cloudflare-tunnel)). Everything below that names a phone, Tailscale or
`systemctl --user` is about the private setup. `<ssh-host>` is how you reach the server as root, `<domain>` its public name.

### Deploy, check, roll back

```bash
scripts/deploy-vps.sh <ssh-host> <domain>      # from the computer with the repository
scripts/deploy-vps.sh <ssh-host> --status
scripts/deploy-vps.sh <ssh-host> --rollback    # to the release before the last deploy; again = back
```

A deploy uploads the working tree (uncommitted changes too; the release name then ends in `-dirty`), installs the
hash-pinned requirements and the speech models, runs `--check` as the service user and only then switches. If the new
release does not answer, the previous one is started again. The settings and secrets in `/etc/ai-tutor/env` and the
state in `/var/lib/ai-tutor` are written only when missing, and a rollback does not change them. The server needs the
database already running on its own `127.0.0.1:5432`.

Separating users (AT-016) needs no data step in either direction: the owner's files and rows stay where they were and
there is no schema change. The new `users/` folder in the state directory is ignored by an older release, and the count in
`api-usage.json`, which both read, stays complete.

On the server:

```bash
journalctl -u ai-tutor -f
systemctl restart ai-tutor                     # after editing /etc/ai-tutor/env
cd /opt/ai-tutor/current && runuser -u ai-tutor -- env AI_TUTOR_ENV_FILE=/etc/ai-tutor/env PYTHONPATH=src \
  venv/bin/python -m ai_tutor --set-password   # or --rotate-token, --clear-password, --check
```

(`--show-link --base-url https://<domain>` prints the private link the same way. It contains the token.)

### Speech synthesis speed test (`/tts-test`)

Sign in, open `/tts-test` on the phone, press *Download* (about 440 MB, use Wi-Fi), then *Test WASM and WebGPU* and keep
the page in front. Each measurement is a log line starting `tts test` (`journalctl -u ai-tutor | grep 'tts test'` on the
public server). `ev=run` has `synth_ms` and `audio_s`; `ev=error` has a short `code` (`page_died` = the browser closed the
page, often for lack of memory). *Delete the downloaded files* frees the phone again, of the call's copy too: both use the
same files. The page needs the file sets `supertonic-3`, `stt-browser` and `tts-test` (`scripts/deploy-vps.sh` fetches
them); calls need only the first two.

### Speech recognition comparison (`/stt-test`)

Which recognition suits this phone and this voice? Sign in, open `/stt-test`, choose what you record with, record
the 20 sentences (they stay on the phone unless sent for a reference, below), press *Download* (about 535 MB of streaming models, plus the call's own files if the browser lacks them; use
Wi-Fi), then *Run all four* and keep the page in front. Run it a second time with *with the tutor's voice model loaded
too* ticked: a call needs both to fit. A run feeds the streaming models at the speed of speech, so each takes as long as
the recordings. The table is on the page; the server log has the same numbers in lines starting `stt test`
(`journalctl -u ai-tutor | grep 'stt test'` on the public server): `ev=take` has `model`, `voice`, `n` (sentence),
`errors`, `words`, `wait_ms`, `settled_ms`, `proc_ms`, `audio_s` and the recognised `text`; `ev=error` has `stage` and
`code` (`page_died` = the browser closed the page, often for lack of memory). The page needs the file sets `stt-browser`
and `stt-test` (`scripts/deploy-vps.sh` fetches both), and for the voice option what the calls' voice needs.

What it does not show: the sentences are read, not spontaneous; one speaker in one room; all models run once on the same
recordings, so a few words of difference are noise; the streaming models are cut by this page's pause rule, not driven
from a live microphone; their thread count is the library's own (base is capped at two threads on a phone, as in a call).

**Recorded with** (Bluetooth headset, wired headset, phone microphone, phone microphone with the headphones connected =
`split`) is chosen before recording; each choice keeps its own set of recordings and results, and is on every log line
(`mic=`). It only names the set: which input records is the page's **Microphone** and **Echo cancellation**, the same
choice as in the call. A `ev=record` line says what the browser reports
for the microphone track (`rate`, `echo`, `noise`, `gain`) and the recorder's type (`mime`); no device names. **Words
right** on the page is 100 minus the errors per 100 words; the log keeps `errors` and `words`.

**Reference from the server** (owner): the button sends the chosen set to this server, where the recognition a call uses
there (`AI_TUTOR_STT_MODEL`) transcribes each recording; `model=server` lines and a table row. Server right and the
phone's models wrong: the recordings are fine. Both wrong: look at the recordings.

### Which microphone records on a phone

Every opening of the microphone, in a call (`where=call`) or on `/stt-test` (`where=test`), is one log line starting
`mic `, with listed words and numbers only, never a device's name or id: `why` (`open`, `change` = chosen in Options,
`lost` = the one in use went away), `input` (`phone`, `bluetooth`, `wired`, `other`), `chosen` (the chosen one was
opened), `missing` (it was not there), and the track's `rate`, `echo`, `noise`, `gain`.

`input` is what was **asked for**, read from the names the browser lists, not a measurement of which microphone Android
used; `rate` does not tell a Bluetooth microphone apart either. To find out on a phone, with the headphones connected:

1. In a call, choose *Speakerphone* and switch echo cancellation off. Listen where the tutor's voice comes from.
2. Tap lightly beside the phone's microphone, then beside the headset's: the ribbons move for the one that records.
3. On `/stt-test`, record the 20 sentences as **phone microphone, headphones connected**, send them for the reference and
   compare with the earlier sets: close to the phone microphone's result means the phone recorded.

Why these two controls (read from the sources, not measured): on Android, Chrome offers routes, not microphones, and a
route sets Android's *communication device*. With echo cancellation on, Chrome puts the phone in
`MODE_IN_COMMUNICATION`, where Android routes media like a call, so sound is expected to leave Bluetooth headphones when
a phone route is chosen. With it off the mode stays normal and the microphone is opened with the generic preset: media is
expected to stay on the headphones (A2DP) and the phone's microphone to record. The default route asks for the Bluetooth
headset even then. Android's handling of such a request differs between versions and makers, and an LE Audio headset may
be preferred for recording regardless. Sources: Chromium `media/audio/android/audio_manager_android.cc`,
`aaudio_stream_wrapper.cc`, `CommunicationDeviceSelector*.java`; Android `AudioDeviceBroker.java` and the audio
policy's `Engine.cpp`.

### Speech synthesis on the device

On by default ([configuration](configuration.md#speech-synthesis-on-the-phone),
[ADR 0009](adr/0009-speech-synthesis-on-the-device.md)); `AI_TUTOR_DEVICE_TTS=0` turns it off. Log lines start
`device voice`, and hold only numbers and listed words:

| Line | Meaning |
|---|---|
| `ev=call` | one call, sent at hang-up or when the page is closed: `path` = who spoke (`device`, `server`, `mixed`, `none` = no reply), `why` the server did (comma-separated codes), `device_replies`, `server_replies`, `mixed_replies` (started on the device, finished by the server), `steps` |
| `ev=off` | the browser will remember that this device uses the server, with the `code` |
| `ev=reply` | one reply spoken by the device: `steps`, `first_sound_ms` (turn sent → first sound), `synth_ms` and `audio_ms` per piece, `gap_ms` (total silence between pieces beyond the voice's own pauses), `threads`, `cold=1` (the first after a load), `fallback=1` (part or all in the server voice), `interrupted`, `hidden` |
| `ev=load`, `ev=download` | `load_ms` with `threads`, or `download_ms` |
| `ev=error` | `stage` and `code` (`page_died` = the browser closed the page while the model was working) |

| `why` / `code` | The server spoke because |
|---|---|
| `downloading`, `loading`, `waiting` | not ready in a running call: the model was restarting, or the voice was changed in it |
| `consent` | a Supertonic voice was chosen in a call on a browser that has not agreed to the download yet |
| `voice` | the chosen voice is only on the server |
| `weak`, `memory`, `model_load`, `slow`, `page_died` | the device cannot: too weak for recognition, not enough memory, the model did not load, more than twice the audio length, the page closed twice |
| `synth`, `worker_crash`, `timeout` | synthesis failed |
| `download`, `storage`, `signin`, `runtime` | the files did not arrive or did not start |
| `unsupported`, `unavailable`, `other_tab` | the browser cannot run it, the server did not give the file list, another tab holds the model |

How many calls used which, on the public server:

```bash
journalctl -u ai-tutor --since -7d | grep -o 'device voice ev=call path=[a-z]*\( why=[a-z_,?-]*\)\?' | sort | uniq -c
```

A call can go uncounted: the line is lost when the browser kills the page. A device that is still being set up makes no
call, so it has no `ev=call` line; its failures show as `ev=error` (synthesis only: recognition logs none).

### Usage, cost and latency

On the server, as root (`--days` counts today too; default 30; days are UTC):

```bash
cd /opt/ai-tutor/current && runuser -u ai-tutor -- env AI_TUTOR_ENV_FILE=/etc/ai-tutor/env PYTHONPATH=src \
  venv/bin/python -m ai_tutor.db usage --days 7
```

It only reads. Per day and model: requests, those not `ok`, tokens, searches, cost, cost per request, cache hit share and
p50 / p95 time to first text ([ADR 0008](adr/0008-api-usage-records.md)). Records the database did not take are in
`telemetry.jsonl` in the state folder and are included.

The database has one writer in mind: run one tutor server against it at a time, or one can show stale conversations.

### Voice worker (a second machine that speaks faster)

A machine at home synthesises the voice for the public server ([ADR 0004](adr/0004-second-machine-for-voice-capacity.md),
[security](security.md#voice-worker-a-second-machine-off-by-default)). It connects out to the server with a reverse SSH
tunnel; nothing on the server can reach the home network. When it is off, the server speaks everything itself.

Installing or updating takes two steps, from the computer with the repository, after `deploy-vps.sh`:

```bash
scripts/deploy-worker.sh <worker-host> <ssh-host>                     # 1. server side; code put on the worker
ssh -t <worker-host> 'sudo ai-tutor-worker-setup/setup.sh <checksum>' # 2. the owner of that machine; step 1 prints it
scripts/deploy-worker.sh <worker-host> <ssh-host> --status
scripts/deploy-worker.sh <worker-host> <ssh-host> --off               # the server stops using it
```

**Every update of the worker's code needs step 2 again**, with the machine owner's sudo password: the code there belongs
to root, and nobody has passwordless root. Step 1 says when the installed code differs from the repository; the old
worker keeps serving until step 2. Step 1 alone restarts `ai-tutor` on the server only when the worker settings or the
secret changed. `deploy-vps.sh` keeps those settings.

`setup.sh` ([source](../scripts/worker-setup.sh)) creates the account `ai-tutor-worker`, installs two system services
and checks the result (`SELF-CHECK: OK`). The new services replace the running ones only once they work; if they do not,
the previous ones are started again. Running it twice is harmless. To check the file before running it:
`ssh <worker-host> 'sha256sum ai-tutor-worker-setup/setup.sh'` against `sha256sum scripts/worker-setup.sh`.

On the worker machine:

```bash
systemctl status ai-tutor-tts-worker ai-tutor-tts-tunnel
journalctl -u ai-tutor-tts-worker -f          # one line per sentence: numbers only
journalctl -u ai-tutor-tts-tunnel -n 30
```

| What happens | What the server does |
|---|---|
| Worker machine off, or both services stopped | the connection is refused at once; everything is spoken on the server |
| Only the worker service stopped | the same: the tunnel closes the connection at once |
| Worker machine loses the network or power | the server holds the tunnel port until its sshd notices (`ClientAliveInterval` x `ClientAliveCountMax`, about 90 to 150 s). A sentence sent there in that time waits `AI_TUTOR_WORKER_TIMEOUT` (6 s) first, at most once per 30 s |
| Back again | the tunnel reconnects by itself (retry every 10 s); the server tries the worker again within 30 s |

On the server, `journalctl -u ai-tutor | grep '\[voice\]'` shows "remote voice worker unavailable (...)" and "is back".
A turn that had to do without the worker has `voice_fallback=<reason>` in its log line.

**Stopping the services too**, after `--off`: `ssh -t <worker-host> 'sudo ai-tutor-worker-setup/setup.sh --off'`.
Switching on again is steps 1 and 2.

**Removing all of it:** first both `--off` commands. Then on the server
`userdel aivoicetunnel && rm -rf /var/lib/aivoicetunnel /etc/ai-tutor/worker-secret`, and as root on the worker machine:

```bash
rm /etc/systemd/system/ai-tutor-tts-{worker,tunnel}.service && systemctl daemon-reload
userdel ai-tutor-worker
rm -rf /etc/ai-tutor-worker /opt/ai-tutor-worker /var/lib/ai-tutor-worker
```

Before rolling the app back to a release older than 2026-12-31 (`deploy-vps.sh --rollback`), switch the worker off:
older releases cannot read the worker's answers on the server's Python 3.12, so they would wait for it and then speak
the sentence themselves.

### Install cloudflared (once, on the server, as root)

Create the tunnel in the Cloudflare dashboard first and keep its **token** (the long string in the install command shown
there; do not run that command, it puts the token on a command line).

```bash
mkdir -p --mode=0755 /usr/share/keyrings
curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' \
  > /etc/apt/sources.list.d/cloudflared.list
apt-get update && apt-get install cloudflared

useradd --system --no-create-home --shell /usr/sbin/nologin cloudflared
install -d -m 750 -o root -g cloudflared /etc/cloudflared
# paste the token at the prompt (not shown, not in the shell history, not on a command line)
( umask 077; read -rsp 'Tunnel token: ' t && printf '%s' "$t" > /etc/cloudflared/token ); echo
chown cloudflared:cloudflared /etc/cloudflared/token

install -m 644 /opt/ai-tutor/current/systemd/cloudflared-tunnel.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now cloudflared-tunnel
journalctl -u cloudflared-tunnel -n 30         # "Registered tunnel connection"
```

In the dashboard, the tunnel's route: hostname `<domain>`, service `http://127.0.0.1:8765`. Leave "HTTP Host Header"
empty (the server answers only to `<domain>`). For the zone: turn **Always Use HTTPS** on, turn Rocket Loader and Web
Analytics off (the page's security policy blocks what they inject), add no "cache everything" rule, and add a rate
limiting rule for the path `/auth/exchange`.

To take the site off the internet at once: `systemctl stop cloudflared-tunnel`.

## Troubleshooting (operations)

| Symptom | Likely cause | What to do |
|---|---|---|
| The page shows a login box / 401 | token rotated or cookie expired | `scripts/show-link.sh --base-url https://...` and open the **whole** link once |
| Stuck on *Thinking...* for a minute or more | the agent run hangs (OpenCode, provider) | tap **Restart server** (or `systemctl --user restart ai-tutor`); a turn is aborted by itself after `AI_TUTOR_AGENT_TIMEOUT` (150 s) |
| No sound | phone muted or media volume 0; the call was not started with a tap (browsers block audio otherwise); Bluetooth headset connected to nothing; the reply was not English or longer than ~800 characters (shown as text only); no voice installed | check volume, hang up and tap **Call** again; `python -m ai_tutor --check` lists the installed voices |
| Browser shows **502 / Bad Gateway** (from `tailscale serve`) | `tailscale serve` is up but the server is down | `systemctl --user status ai-tutor`, then `systemctl --user start ai-tutor`; wait ~20 s |
| Phone: "can't reach" / timeout | Tailscale off on the phone, or `tailscale serve` was turned off | Tailscale app on; `tailscale serve status` on the computer; `tailscale serve --bg 8765` |
| Nothing works after a Windows reboot | WSL is not running | start the WSL distro (see above) |
| `cannot bind 127.0.0.1:8765: Address already in use`, or the service restarts every 5 s | **another copy is already on that port** (the usual cause: a copy started by hand in a terminal while the service runs, or two services) | `ss -ltnp \| grep 8765` shows the owner. Stop the extra copy (Ctrl+C in its terminal, or `systemctl --user stop <other-unit>`), then `systemctl --user restart ai-tutor` |
| *Restart server* answers "restart works only when the server runs as a systemd service" (409) | the server runs in a terminal | Ctrl+C and start it again, or install the service: `scripts/install-service.sh` |
| `systemctl --user` says "Failed to connect to bus" | no systemd user session (WSL without `systemd=true`, or an `ssh` session without one) | see [local setup](local-setup.md#on-the-windows-host-only-if-the-computer-is-windows--wsl2); do not run `systemd-analyze --user` (see [troubleshooting](troubleshooting.md#a-note-on-systemd-analyze-on-wsl)) |

More: [troubleshooting](troubleshooting.md) · [Tailscale](tailscale-serve.md) · [security](security.md).
