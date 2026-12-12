# Operations: start, restart, stop

How to keep the tutor's server running, from the computer and from the phone. The short version is in the README
(section *Operations: start, restart, stop*); this page has the details.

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
`systemctl --user is-active ai-tutor`. See "Always-on notes" in the README for the keep-alive idea.

## From the phone

### 1. The *Restart server* button in the page (recommended)

At the bottom of the page: **Restart server** -> confirm. The page hangs up an active call, asks the server to restart and shows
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
| `systemctl --user` says "Failed to connect to bus" | no systemd user session (WSL without `systemd=true`, or an `ssh` session without one) | see the README, "Windows host"; do not run `systemd-analyze --user` (see [troubleshooting](troubleshooting.md#a-note-on-systemd-analyze-on-wsl)) |

More: [troubleshooting](troubleshooting.md) · [Tailscale](tailscale-serve.md) · [security](security.md).
