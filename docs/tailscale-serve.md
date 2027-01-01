# Reaching the tutor from your phone: Tailscale

The phone needs **HTTPS** (browsers only allow the microphone on secure pages) and a private path to your computer. `tailscale serve`
gives both: it publishes the local port as `https://<machine>.<tailnet>.ts.net` **inside your tailnet only**, with a real certificate.

> **Never run `tailscale funnel` for this app** - Funnel publishes the port on the public internet. See [security.md](security.md).

## One-time admin-console settings

In https://login.tailscale.com/admin/dns : enable **MagicDNS** and **HTTPS Certificates**. Without them `tailscale serve` refuses
to publish HTTPS.

## A. Windows host + app in WSL2 (what the author uses)

The app listens on `127.0.0.1:8765` inside WSL2. Tailscale runs on **Windows** (logged in to your tailnet). In PowerShell:

```powershell
tailscale serve --bg 8765          # https://<machine>.<tailnet>.ts.net  ->  http://127.0.0.1:8765
tailscale serve status             # must end with "(tailnet only)"
tailscale serve --https=443 off    # turn it off again
```

Then put the name you open on the phone into `.env` and restart the server:

```
AI_TUTOR_PUBLIC_HOST=<machine>.<tailnet>.ts.net
```

`tailscale serve` forwards the original `Host` header, so the app can tell your name from anything else: requests for another
`Host` (a DNS-rebinding page, a stray proxy) get **421**, and the login cookie is `Secure` whenever the host is not localhost.
Without the variable the app serves any `Host` (the previous behaviour).

Why this reaches WSL: Windows' `127.0.0.1:8765` must lead to the WSL process.
* With `networkingMode=mirrored` in `C:\Users\<you>\.wslconfig` (`[wsl2]`; used and tested here with Tailscale 1.84.2) Windows and WSL
  share the loopback, so it works directly.
* With the default NAT mode, WSL2 forwards ports that a WSL process opens on loopback to Windows' `localhost` automatically
  (`localhostForwarding`, on by default; this follows Microsoft's documentation and was **not** tested here). If your setup
  differs, test from Windows with `curl http://127.0.0.1:8765/` (expect a 401 JSON: that means the app answered).

Alternative (not tested here): install Tailscale *inside* WSL2 and run `tailscale serve --bg 8765` there.

## B. Native Linux

```bash
sudo tailscale up                  # once
tailscale serve --bg 8765
tailscale serve status
tailscale serve --https=443 off
```

## Then, on the computer

```bash
scripts/show-link.sh --base-url https://<machine>.<tailnet>.ts.net     # prints the link with the token (a secret!)
scripts/show-link.sh --auto                                            # asks the Tailscale CLI for the machine name (best effort)
```

Send the link to the phone through a private channel (a note-to-self app, `tailscale file cp`, a password manager). Open it once in
Chrome; the token is exchanged for a cookie and removed from the address bar. After that open `https://<machine>.<tailnet>.ts.net` normally,
or use Chrome's menu -> **Add to Home screen**.

## Phone checklist (Android; Xiaomi/Redmi MIUI / HyperOS wording may differ between versions)

* Tailscale app installed and **logged in to the same tailnet**; the VPN toggle on. Mobile data works (no same-Wi-Fi needed).
* **Chrome**, not Mi Browser (Mi Browser's WebRTC/microphone handling and background rules differ and were not tested).
* Microphone permission for Chrome (and for the site: lock icon -> Permissions).
* Settings -> Apps -> Manage apps -> **Chrome** and **Tailscale** -> Battery saver / "Battery usage" -> **No restrictions**; also allow
  "Autostart" for Tailscale on MIUI/HyperOS so the VPN is not killed in the background.
* Android usually silences the microphone once the screen is off: use the page's **Lock screen** button instead of the
  power button ([screen off](using-the-app.md#screen-off-or-another-app-during-a-call)).
* Optional: Add to Home screen for a full-screen "app" icon (on Android the Chrome shortcut should share Chrome's cookies - not tested here; if it shows the login box, paste the whole link into it).
