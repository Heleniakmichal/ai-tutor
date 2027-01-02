# Security model

ai-tutor puts an **agent that can read files on your computer** behind a web page you open from a phone. The design assumes
the network path is hostile and keeps the agent as weak as possible.

Two setups exist. The sections below describe the **private** one (default), reached over Tailscale.
[Public mode](#public-mode-behind-a-cloudflare-tunnel) says what differs on a server that anybody can reach.

## Network exposure

* The server binds **127.0.0.1 only**. There is no option to change that. Nothing is reachable from your LAN or the internet.
* Remote access goes through **`tailscale serve`**, which publishes the local port as HTTPS **inside your tailnet only**
  (every device on the tailnet that can reach your machine; nobody else).
* **Never use `tailscale funnel`** for this app. Funnel publishes a port on the *public internet*. The token would then be the only
  barrier between the world and an agent on your machine. Check with `tailscale funnel status` / `tailscale serve status`: the
  output must say **"(tailnet only)"**, never "(Funnel on)".
* Because proxies and tunnels make every request look like it comes from `127.0.0.1` with an arbitrary `Host` header, the server
  never treats "local" as trusted.
* **`AI_TUTOR_PUBLIC_HOST=<machine>.<tailnet>.ts.net`** (recommended): the one name `tailscale serve` publishes. With it set, a request
  whose `Host` is neither that name nor `localhost` / `127.0.0.1` / `[::1]` is refused with **421 before any authentication**
  (this also stops a DNS-rebinding page from reaching the login), and the cookie gets `Secure` whenever the host is not localhost.
  Unset = any `Host` is served and `Secure` is added for every non-localhost `Host` (the previous behaviour). A value that is not a
  plain DNS name is ignored with a warning at start-up (`--check` shows it).

## Authentication

* A 256-bit random token is generated on the first start into `state/voice-call-token` (chmod 600). It is never logged and
  never put in a query string.
* The private link carries it in the URL **fragment**: `https://<machine>.<tailnet>.ts.net/#t=<token>`. Browsers never send
  fragments to servers. The page exchanges it once (`POST /auth/exchange`) for an **HttpOnly, SameSite=Lax, Secure (on https)**
  cookie valid for 90 days, and removes the fragment from the address bar. The cookie holds an HMAC of the token, not the token.
  `Lax`, not `Strict`: an app opened from the home screen or a link must send the cookie on that first page load;
  cross-site POSTs still do not carry it, and every POST also has a same-origin check.
* **Every** route and method needs the cookie (or `Authorization: Bearer`); otherwise 401. The only unauthenticated endpoint is
  `/auth/exchange`, which itself needs the token.
* Failed attempts are throttled (then 429) but a valid token always works, so nobody can lock you out. Behind `tailscale serve`
  every tailnet peer connects from `127.0.0.1`, so the source address says nothing. The limit is therefore bucketed by a **hint**:
  the `Tailscale-User-Login` header (set by `tailscale serve`), else the first `X-Forwarded-For` address: **10 failures per minute per
  hint**, and a **global ceiling of 60 per minute over all hints**. The hint is **never authentication** and never logged: a client can send
  any value, which only buys it more guesses up to the global ceiling (256-bit token: irrelevant in practice); at most 256 buckets are kept.
  Limitation: without those headers (direct localhost use) all clients share one bucket.
* POSTs from another origin are refused (403).
* **Rotating the token:** `scripts/show-link.sh --rotate-token` (or `python -m ai_tutor --rotate-token`) writes a new token. A
  running server notices immediately: the old link and every old cookie stop working (401); open the new link once on each device.
  Do this if the link was shared by accident, a phone was lost, or you saw `tailscale funnel` enabled.
* Treat the private link like a password: it contains the token. Do not paste it into chats or tickets.

### Password sign-in (optional, alongside the token)

`scripts/set-password.sh` (or `python -m ai_tutor --set-password`) lets the owner pick a passphrase for the phone instead of pasting
the 43-character token. The token link keeps working; both give the same cookie.

* **Storage:** only a salted hash in `state/voice-call-password` (chmod 600, atomic write):
  `scrypt$v=1$n=32768,r=8,p=1$<16-byte salt>$<32-byte hash>` (stdlib `hashlib.scrypt`, N=2^15, r=8, p=1 -> 32 MiB, ~0.1 s here).
  Parameters are read from the file with hard caps (MAX_N/MAX_R/MAX_P), so a corrupt or hostile file cannot make the server allocate
  gigabytes. **Never in `.env` and never in the environment:** environment and dotenv files leak into `ps`, `docker inspect`, backups and
  commits far more easily than a 0600 state file.
* **Policy:** 12-256 characters, NFKC-normalised (so a phone keyboard's composed/decomposed forms still match), case-sensitive, at least
  5 distinct characters, no simple sequences, a small blocklist plus "weak word + digits". Messages never echo the password.
* **Comparison:** constant time (`hmac.compare_digest`); the KDF runs even for a wrong, empty or over-long attempt, so timing does not
  reveal how close the guess was.
* **Throttle (stricter than the token's):** a KDF slot first (at most 2 concurrent, else 429 `busy`, nothing charged), then a growing
  lockout per hint bucket: 5 failures in a row -> 30 s, doubling up to 15 min; and a global ceiling of 15 consecutive failures over all hints
  (hints are spoofable, so the global one is the real limit); a bucket idle for an hour starts from zero. A locked-out client
  never reaches the KDF. A **valid token always signs in**, including during a password lockout (256-bit random: brute force is hopeless),
  so the owner cannot be locked out; the lockout still protects the password.
* **Sessions:** the cookie is `HMAC(token, label + epoch)`; `state/voice-call-cookie-epoch` is rewritten by `--set-password` and
  `--clear-password`, so a password change signs out every browser. `--rotate-token` also signs everyone out (as before) but does not
  touch the password. A running server picks changes up by file mtime, no restart needed.
* **Residual risk, stated plainly:** a human passphrase is far weaker than the token, so the real defences are tailnet-only exposure,
  the 12+ character passphrase and the throttle. Do not use this app with `tailscale funnel` while a password is enabled; treat a
  leaked password like a leaked token (`scripts/set-password.sh` again, or `--clear-password` + rotate the token).

## Public mode (behind a Cloudflare Tunnel)

`AI_TUTOR_PUBLIC_MODE=cloudflare` ([ADR 0007](adr/0007-public-access-through-cloudflare-tunnel.md)). The server still binds
127.0.0.1; cloudflared connects from there. The server refuses to start in this mode without `AI_TUTOR_PUBLIC_HOST`, with an
unknown value, or with any backend but `api` (no agent that can read files is ever public).

**Cloudflare ends TLS and can read all of it**: password, cookies, text and audio.

| Topic | Rule |
|---|---|
| Client address | `CF-Connecting-IP`, only from a loopback peer and only in this mode; IPv6 counts by /64. `Tailscale-User-Login` and `X-Forwarded-For` are ignored |
| Open to anyone | the sign-in page (`GET /`) and `POST /auth/exchange`. Everything else is 401; `/api/login` and `/api/auth-info` are not served |
| Password lockout | per address: 5 failures -> 30 s, doubling to 15 min. Over all unknown browsers: from the 30th failure on, the same ladder |
| Owner not locked out | a browser that has signed in gets a second cookie (`__Host-vc_device`, 1 year, gives **no access**). With it, only that browser's own failures count, so strangers' guesses cannot lock it. A new browser during an attack: use the private link |
| Bad tokens / cookies | 10 per minute per address; **no** ceiling over all addresses (it protected nothing and let anyone block everybody). The sign-in page is always shown |
| Plain http | a request that Cloudflare marks `X-Forwarded-Proto: http` is redirected (GET) or refused |
| Cookies | `__Host-` prefix, `Secure`, `HttpOnly`; `SameSite=Lax` (device cookie: `Strict`). Not interchangeable with the private setup's cookie |
| CSRF | a POST needs an `https` `Origin` equal to the `Host`, unless it carries an `Authorization` header |
| Headers | HSTS (this host only), `Cross-Origin-Resource-Policy`, `X-Robots-Tag: noindex`, `Cache-Control: no-transform` |
| Connections | one request each (cloudflared shares connections between visitors: left-over bytes are never parsed as another request); 64 at once; 15 s for the headers, 5 s for a sign-in body (16 of those at once, 4 per address), 120 s for an upload |
| Admin | restart from the page is refused (409) and its button hidden; there is no stop endpoint |
| Spending | the daily limits of the `api` backend (200 replies, $0.50 by default) are what a leaked password can spend per day |
| Process | own user without a shell, read-only system, memory limit, and public mode set in the unit so that editing the settings file cannot switch it off (`systemd/ai-tutor-vps.service`) |

What remains, stated plainly:

* **One password protects one account.** Whoever has it reads all saved conversations, can ask for the notes, delete
  everything and spend the daily limit. There is no second factor. Use a long passphrase that is used nowhere else, or
  put Cloudflare Access in front.
* **Sessions cannot be revoked one by one.** The cookie is the same for every browser and lasts 90 days; Sign out removes it
  from that browser only. A stolen one stays valid until the password is changed or the token rotated.
* A flood of requests can still slow or block the service (four addresses sending slow sign-ins keep new sign-ins out);
  add a Cloudflare rate limiting rule for `/auth/exchange`.
* Anyone who can run a program on the server can reach the loopback port and send any `CF-Connecting-IP`.

## Users

Every signed-in request belongs to one user ([users.py](../src/ai_tutor/users.py)). Today that is always the **owner**:
the token and the password sign in as the owner and there is no way to make a second account. The code below the sign-in
is already separate per user, as step 1 of the open demo, and `tests/test_users.py` holds two users against each other on
every route.

| Per user | Shared by all |
|---|---|
| history, saved conversations, notes, consent, unwritten messages | the Claude API key and the database connections |
| today's count, turn lock (one turn), audio segments in flight, per-minute limits | the daily ceiling, turns running at once (`AI_TUTOR_TURNS_AT_ONCE`), 8 segments in flight, 3 times each per-minute limit |
| what the tutor calls them; what the browser keeps of them | the tutor's name, the learner's native language, speech recognition and synthesis, usage records (no user id) |

* The owner's files stay in the state folder itself and their rows keep the handle `owner`. Another user's files are in
  `<state>/users/<name>/` (700), their rows have their own user id.
* The owner's daily limit is the ceiling over all. Every other user has a smaller one
  (`AI_TUTOR_API_USER_DAILY_TURNS` / `_USD`), so one of them cannot use up the day; several together still can.
* Only the owner can restart the server. A second user needs the `api` backend: the OpenCode agent reads files.
* The browser: the server says whose account it is; what another one left there (transcript, open conversation, end
  phrase) is removed and an open page reloads. Settings of the device (voice, mode, downloads) stay.

## Where the conversation is stored

| Place | What | How it goes away |
|---|---|---|
| The browser's `localStorage` (`alcall.chat`) | the visible messages (newest 200, about 100,000 characters), a version, a conversation id, a tag of the sign-in, the server's conversation id. Not encrypted | **New conversation**, **Sign out**, the sign-in page, a different sign-in |
| `state/voice-call-session.json` (chmod 600) | OpenCode session id and folder, a random conversation id, a tag of the credential and, behind `tailscale serve`, of the tailnet login. No text, no login name | **New conversation**, **Sign out** |
| `state/conversations/<id>.json` (dir 700, files 600; `api` backend only) | **the text** of the last turns (up to `AI_TUTOR_API_HISTORY_CHARS`), the conversation id, a tag of the credential and of the tailnet login. Not encrypted | **New conversation**, **Sign out**, a different sign-in |
| `state/api-usage.json` (chmod 600; `api` backend only) | today's date, number of turns, estimated cost of all users together | overwritten the next day |
| `state/users/<name>/api-usage.json` (chmod 600; `api` backend only) | the same for one user, the owner included | overwritten the next day |
| `state/users/<name>/` (dir 700; users other than the owner) | their `conversations/`, `db-*.json` and `voice-call-session.json`, as the files above | as above |
| Postgres table `api_usage`, or `state/telemetry.jsonl` (chmod 600) without a database or when it is down (`api` backend only) | one record per API request: times, model, mode, token counts, cost, outcome, a random conversation id. **No text**, no user id, no address. Also without consent to save conversations ([ADR 0008](adr/0008-api-usage-records.md)) | not deleted automatically yet |
| Postgres (`AI_TUTOR_DATABASE_URL`; only after consent) | **the text** of every saved conversation, titles, times, model names; a user id on every row; no sign-in name. Not encrypted by the app | **Delete** / **Delete all** under **Chats**; backups expire after 60 days |
| Postgres, table `notes` | **the text** of the imported notes | `python -m ai_tutor.db delete-note NAME`, or a re-import; backups as above |
| `state/db-outbox.json` (chmod 600) | **the text** of messages the database does not have yet | removed once written, or with the conversation |
| `state/db-refused.json` (chmod 600) | **the text** of messages the database refused (should not happen) | with the conversation or **Delete all** |
| `state/db-saving.json` (chmod 600) | whether saving is on. No text | |
| The browser's `localStorage` (`alcall.conv`) | the id of the saved conversation on screen | **New conversation** and deleting replace it |
| OpenCode's own database on the computer | the whole session history, as for any OpenCode session | only OpenCode removes it (`opencode session delete <id>`). **New conversation** and **Sign out** stop using a session, they do not delete it |

* With the OpenCode backend the server stores no conversation text of its own; with the `api` backend it keeps the history file
  or the database rows above. No conversation or note text is written to the log or to telemetry.
* A browser never gets a transcript that belongs to another sign-in: the page shows nothing before `GET /api/conversation`
  has told whose it is (a tag that changes with the token, the password and the tailnet login), and the server does not
  continue a session for another tag. This is a privacy guard, not authentication: today there is one account, whoever has the
  password or the token is that account, and somebody with access to the unlocked device can read its storage directly.
* Stored messages are put on the page as text, never as HTML.
* `opencode run -s <id>` does not fail for a session that no longer exists, so before a restore and before every turn the
  server asks `opencode session export <id>` whether it is there (output discarded). Only "Session not found" counts.

## Saved conversations and notes (optional, [ADR 0006](adr/0006-conversations-and-notes-in-postgres.md))

* **Consent first.** No conversation is written to the database until the signed-in user accepts on the page. Refusing is
  recorded too, and keeps the behaviour without a database. Notes are imported by the operator on the computer and are used
  independently of that answer.
* **The password** is part of `AI_TUTOR_DATABASE_URL` in `.env` (keep it mode 600). The variable is taken out of the process
  environment at start, so no child process inherits it. Database errors are logged as a class name and SQLSTATE only: a
  driver message can quote the values, which are the conversation.
* **Transport:** the app adds no encryption of its own. Use an SSH tunnel (the server then talks to `127.0.0.1`) or require
  TLS in the URL (`?sslmode=verify-full`). Never expose Postgres to the internet for this.
* **SQL:** every statement is a constant in `db.py` with parameters; a test checks that each one that touches personal data
  names the user id. The database role should own only this database and must not be a superuser.
* **Routes** (`/api/conversations`, `/api/conversations/<id>`, `/api/store`, `/api/saving`, `/api/conversations/delete`,
  `.../delete-all`) follow the rules of all others: sign-in, and same-origin for POST.
* **Per user** (see [Users](#users)). Today there is one account: whoever has the password or the token sees all saved
  conversations, also from another tailnet login (unlike the temporary file history).
* **Deleting** removes rows at once (messages go with their conversation). Backups made before are kept up to 60 days, and
  Postgres itself may keep deleted data on disk until it reuses the space.
* **Another device** keeps its copy of a deleted conversation in the browser until the page is opened there again.

## Calls with the screen off

* The page's CSP allows `media-src blob:` for one thing: the silent audio the page builds itself, which gives a call its
  Android notification.
* `POST /api/call-visibility` (same sign-in and same-origin rules, 1 KB, 60/min) writes one log line when a running call
  is hidden or shown again, every 15 s in between, when the system mutes the microphone and when the page plays its
  "I can't hear you" warning: loudness levels, counts and
  sizes, never audio or words. Only clamped numbers and state words from a fixed list reach the log.

* `POST /api/mic-report` (same sign-in and same-origin rules, 512 bytes, 60/min per user) writes one log line when a page
  opens the microphone: listed words and clamped numbers only. The names and ids of the input devices stay in the
  browser (`localStorage`), where the choice is kept per device, not per account.

## Resource limits

Request body <= 4 MB, utterance <= 60 s, audio segment <= 2 MB (90 per minute, 4 in flight), text turn <= 4000 characters / 32 KB, 20 turns/minute, one turn at a time (these per user; see [Users](#users)), 16 connections, agent timeout 150 s, header read
timeout 30 s. The model comes from an allowlist (`sonnet`, `haiku`) and so does the reasoning effort (`X-Effort`: `default`, `low`, `medium`, `high`; the final `--model` value is the allowlisted id plus `#<effort>`); anything else is HTTP 400 before an agent starts.
`POST /api/admin/restart` follows the rules of every other POST (token or cookie, same-origin only, rate limit 3/min, no body); it only works when systemd started the process (`INVOCATION_ID`), otherwise 409. It can only make the server exit cleanly (systemd then restarts it): it cannot run a command, and **there is no stop endpoint** on purpose. See [operations](operations.md). The
`opencode` command is built as an argument list (no shell); the spoken text is a single argument.

## The `api` backend (`AI_TUTOR_AGENT=api`, off by default)

The server calls the Claude API itself ([ADR 0005](adr/0005-claude-api-directly.md)); no agent runs on the computer.

* **No tools on a normal turn:** no files, no shell, no network access for the model. The sections below about the agent, its
  permission rules and git hardening apply to the OpenCode backend only.
* **The news button** is the one request with a tool: Anthropic's web search, at most one search. It is sent **without the
  conversation, the learner's name or language**, so none of that can end up in a search query. Its reply can contain text taken
  from web pages: it is shown as text and spoken, and the model has nothing it could act with. It stays in the history, so later
  turns send it along.
* **The key** (`AI_TUTOR_ANTHROPIC_API_KEY`) is read once and removed from the process environment, so no child process inherits
  it. It is not logged and not sent to the browser. The API address is fixed (`https://api.anthropic.com`; `ANTHROPIC_BASE_URL`
  is ignored), SDK debug logging (`ANTHROPIC_LOG`, which would log the conversation) is removed and the SDK's tracing is off.
  The variable is removed whichever backend is selected.
* **Spending:** a turn is counted before its request is sent; when the daily turn or cost limit is reached, or the usage file is
  damaged or cannot be written, nothing is sent. No retries. The cost is an estimate from list prices; a cancelled reply has no
  final count and is estimated from its length. The limit is per state folder, and it is no substitute for a spend limit and
  prepaid credit in the Claude Console.
* **Retention:** Anthropic deletes API inputs and outputs within 30 days, with exceptions (usage policy violations: up to 2
  years; legal requirements). Zero data retention needs a separate agreement. A privacy notice for other users must say this.

## What the agent can do (read-only by permission policy, not only by prompt)

The voice session runs as its own OpenCode agent, `ai-tutor-voice`, generated from `agents/ai-tutor-voice.md.template`
by `python -m ai_tutor.agent_policy install` (OpenCode V2 permission rules, "the last matching rule wins"):

1. `* * deny` first: no edit/write/patch, no glob/grep tools (their permission resource is the pattern, not the path, so they cannot
   be confined), no web, no subagents, no skills, no MCP, no code execution, no `external_directory`.
2. **Default (no context project): nothing can be read at all**; the only allowed shell commands are `date` and `date +...`.
3. **With `AI_TUTOR_CONTEXT_DIR`:** `read` of that folder only (relative and absolute path forms), and an exact allowlist of read-only
   shell commands for it: `git --no-optional-locks -c core.fsmonitor=false -c core.pager=cat -c core.hooksPath=/dev/null -C <dir>
   status|log|diff|show|ls-files|grep ...` (the prompt tells the model to type that exact prefix) and `ls -lt --time-style=long-iso`
   of the folder and its first-level sub-folders (plain names, no symlinks, listed explicitly).
4. After the allows, denies always apply: for **reads** `*.env`, `*.env.*`, `*token*`, `*credentials*`, `*secret*`, `*.pem`, `*.key`,
   any `..`; for the **shell** see "Shell rules" below.
5. The server **fails closed**: if the agent file is not installed the call reports it instead of falling back to another agent.
   `AI_TUTOR_AGENT=<other>` is an explicit operator override; then *you* own the permissions.
6. `tests/test_agent_policy.py` evaluates the rendered rules with OpenCode's semantics (e.g. 25+ allowed/denied commands and paths) and
   a real run against OpenCode confirmed the generated rules allow what the tutor needs (ls, git status/log/diff, reading notes).

Limits you should know: the model provider still sees whatever the agent reads (like any OpenCode session); path confinement is
exactly as strong as OpenCode's path matching; the git config inside the context repo is only partly neutralised (see
"git hardening" below).
The context path must not contain spaces or quotes (the shell allowlist matches command text), and a path containing `secret`,
`token`, `credentials` or `.env` is denied by rule 4 even if it is your context folder.

### Shell rules (with a context project)

Wildcards in OpenCode permission rules: `*` is any text **including spaces and `/`**, `?` is exactly one character, a shell pattern
ending in ` *` also matches the bare command, the match is on the whole command text, and **the last matching rule wins**
(https://opencode.ai/docs/permissions/). Allowed git commands are therefore an anchored literal prefix + anything, and the denies that
follow remove what must not pass. OpenCode's own docs warn that a deny list cannot recognise every dangerous command; this one is a
second layer on top of a narrow allowlist, not a sandbox. What it blocks, and why (each was tried against git 2.34.1, see
`tests/test_agent_policy.py`):

* **`git grep -O<cmd>` / `--open-files-in-pager[=<cmd>]` run `<cmd>`.** git accepts abbreviations (`--op`, `--open-f` ... all work) and
  short-option clusters (`-nOcmd`, `-inOcmd`), so the rules deny ` -O*`, `--op*` and, for `grep`, clusters `-?O*` ... up to 10 flags.
* `--ext-diff`, `--textconv` (and its abbreviation `--textc`), `--output` / `--ou`, `--no-index` / `--no-in`, `--git-dir`, `--work-tree`,
  `--exec*`, `--config-env`, `--no-exclude*` (searches ignored files), `--help` (starts `man`), `-c` after the sub-command, a second `-C <path>`.
* **Any absolute path, `~`, `$VAR` or `..` argument.** `git diff /dev/null /etc/passwd` is an implicit `--no-index` and prints the file;
  `git diff` of two paths outside the repo does the same. `git grep -f FILE` is refused too (a file as pattern list).
* Shell syntax: `;`, `&` (also `&&`), `|` (also `||`), `>`, `<`, newline, `$(`, `${`, backticks.
* File names ending in `.env`, `.env.*`, `.pem`, `.key`. (`*token*`, `*secret*`, `*credentials*` are **not** denied for the shell: a project
  called `token-service` would lose all git access; use the read tool for files, and keep secrets out of the context repo.)
* `date`, which is allowed so the tutor knows the time: `date +%F -f /etc/hostname` prints the first line of any file in its error
  message, so `-f`, `-s`, `-r` (and abbreviations) are denied.

Deliberate false positives (harmless commands that the glob language cannot tell from an attack): a regex containing `|`, `<`, `&`
or a `$` token; `grep -c`; `grep -n Order` (a flag cluster, a space and a capital `O` looks like `-nO<cmd>`: use `-i` and lower case).
Not covered: a `grep` flag cluster of **more than 10 letters before `O`**, and anything the shell scanner presents differently from
the text typed (the tests assume the documented behaviour; the matcher in the tests mirrors the documentation, not OpenCode's source).

### git hardening (repo-controlled config)

A repository's own `.git/config` can name programs that git runs: `core.pager` (when output goes to a terminal), `core.fsmonitor`
(on `git status`), `diff.external` and `diff.<driver>.textconv` (on `git diff`/`log -p`/`show`), `filter.*`, `alias.*` ... The agent
has **no write access** to `.git/config` and `git clone` never copies it, so this needs a repo directory that already contains hostile
config (a copied folder, a shared project). Defence in depth:

1. The allowed prefix itself forces `-c core.fsmonitor=false -c core.pager=cat -c core.hooksPath=/dev/null` (command scope beats the
   repo config; the model cannot drop it because the allow rule is an anchored literal).
2. The `opencode run` child gets `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_PAGER=PAGER=MANPAGER=cat`,
   `GIT_TERMINAL_PROMPT=0`, `GIT_OPTIONAL_LOCKS=0` and `GIT_CONFIG_COUNT/KEY_n/VALUE_n` for the same three keys (git >= 2.32 needed; `--check` warns
   otherwise), and loses `GIT_DIR`, `GIT_WORK_TREE`, `GIT_EXTERNAL_DIFF` ... from the server's environment. **This reaches the agent's shell
   tool only when OpenCode runs tools inside that child (`AI_TUTOR_OPENCODE_STANDALONE=1`)**; with the shared background service the tool
   runs in the service process, so set the same variables there (`python -m ai_tutor.agent_policy git-env` prints them). Not tested
   against a real agent turn; prefix (1) does not depend on it.
3. `--check` and the server start list the keys in the context repo's `.git/config` that can run a program and are **not** neutralised.

**Residual risk:** `diff.external` cannot be neutralised by environment (an empty value makes `git diff` fail with "cannot run : No such
file"), and `diff.<driver>.textconv` / `filter.*` / `alias.*` driver names are repo-specific. A hostile `.git/config` plus `.gitattributes`
can therefore still run a program on `git diff`/`log -p`/`show`/`grep --textconv`. Keep the context repo's config yours, and treat a folder
you did not create like code you did not review. A real boundary (running the agent in a sandbox/container with the folder mounted
read-only) is the stronger fix and is not part of this project.

### Supply chain

* `requirements.txt` is **hash-pinned** (`uv pip compile --generate-hashes` from `requirements.in`, every wheel and sdist of each of
  ~40 packages) and `scripts/setup.sh` installs it with `--require-hashes` (a wrong hash or a requirement without a hash is refused;
  tried). The project is installed with `--no-deps --no-build-isolation`, so its build backend is the pinned, hashed `setuptools`.
  To update: edit `requirements.in`, run `scripts/compile-requirements.sh`, review the diff.
  The optional packages (Supertonic, OpenTelemetry) are pinned the same way in `requirements-optional.txt`.
* **Provenance of unusual packages.** `httpx2` and `httpcore2` look like typosquats of `httpx` / `httpcore` but are not: PyPI lists
  **Tom Christie** (the author of httpx) as author, the project is `github.com/pydantic/httpx2` ("The next generation HTTP client",
  BSD-3-Clause, 29 releases since 2026-05), `httpx2` requires `httpcore2==<same version>`, and **`huggingface-hub` 2.7.0 declares
  `httpx2<3,>=2.0.0`** (checked in its PyPI metadata and in the installed `Requires-Dist`); that is how they enter this project (via
  `faster-whisper` and `tokenizers` -> `huggingface-hub`). Do not remove them while `huggingface-hub` 2.x is used.

## Speech recognition in the browser (the default)

On unless `AI_TUTOR_DEVICE_STT=0` (or the files are not downloaded), see [ADR 0001](adr/0001-on-device-speech-recognition.md).

* **The transcript from the browser is untrusted input.** `POST /api/segment-text` needs the same sign-in and same-origin
  check as audio, shares the segment rate limit, is limited to 32 KB and 4000 characters, is cleaned (control characters) and
  goes through the same junk guard as server recognition. The numbers with it (times, loudness) are clamped and only feed
  that guard, the log and telemetry. It gives a signed-in user nothing that typing into `/api/text-turn` did not.
* **Third-party code runs in the page's origin:** Transformers.js and ONNX Runtime Web, self-hosted, pinned by version and
  SHA-256 in `scripts/models.manifest.json`, never loaded from a CDN. The server hashes them again at start and refuses to
  serve altered files. One change is made while serving: the runtime import is pointed at the CPU-only build.
* **CSP:** recognition changes nothing in the page's policy. Only the worker script and the library scripts it loads allow
  `'wasm-unsafe-eval'` (WebAssembly, not JavaScript `eval`), with `connect-src 'self'`.
* **Headers:** with the feature on, every response carries `Cross-Origin-Opener-Policy: same-origin` and
  `Cross-Origin-Embedder-Policy: require-corp` (needed for multi-threaded WASM).
* The `/stt/...` files need the sign-in like everything else; the URL can only name a file of the manifest.

## Speech synthesis speed test (`/tts-test`)

A page for one measurement: can the phone synthesise Supertonic 3 itself? (Calls use a subset of its files, under the
same URLs: see below.)

* The page, its scripts, the files and `POST /api/tts-test-result` need the sign-in; the POST also the same origin. The
  URL can only name a file of the model manifest; the code among them is hashed by the server before it is served.
* A report becomes one log line of listed words and clamped numbers (backend, times, audio length, memory, operating
  system, browser and its major version, cores, memory class). It is limited to 1 KB and 120 a minute.
* Only its worker and library scripts allow `'wasm-unsafe-eval'`; every `/tts-test` response is cross-origin isolated.

## Speech recognition comparison (`/stt-test`)

A page for one measurement: which speech recognition suits the owner's phone? ([operations](operations.md))

* The page, its scripts, the files, `GET /api/stt-test` and the two POSTs need the sign-in; the POSTs also the same
  origin. The URL can only name a file of the model manifest; the code among them is hashed by the server before
  it is served. Nothing is loaded from another site.
* The recordings are kept in the browser (IndexedDB) until deleted on the page. They are uploaded only when the owner
  presses the button for a reference transcription.
* **`POST /api/stt-test-reference`**: one recording (at most 2 MB, 60 s) -> the text the call's server recognition makes
  of it. Owner only (403), and only recordings of the signed-in account (`X-Account`, else 409). One at a time, 60 a
  minute. Recognition serves one job after the other, so a call waits behind one recording at most. The audio is written
  to a private temporary directory for the converter and removed before the reply; nothing of it is kept, and it uses no
  call history, daily count or usage record of a turn. This route logs numbers only.
* **Per user** ([Users](#users)): recordings and results in the browser belong to the account that made them and are
  removed when another account opens this page or the call page. Reports are limited per user (240 a minute, 2 KB each).
  A report names the account it was measured under; for any other sign-in it is refused (409) and nothing is logged.
* A report becomes one log line of listed words and clamped numbers. **For the owner only**, the line of one numbered
  sentence also has the text recognised in it (at most 300 characters, quotes and control characters replaced): the one
  place where recognised speech reaches the log; the page says so and asks to read the shown sentence only. Another
  user can use the page; their lines hold numbers only, marked `user=other`, with no name.
* **`'unsafe-eval'`:** the Moonshine Voice WebAssembly library builds its call wrappers with `new Function`, so the
  Content-Security-Policy of its worker (`/stt-test-worker.js`) and of `lib/moonshine.mjs` (its threads) allows it. No
  page and no other script of the app does. Using the library in the call would need the same decision for the call.
* Every `/stt-test` response is cross-origin isolated.

## Speech synthesis on the device (on by default)

The page speaks the replies itself ([ADR 0009](adr/0009-speech-synthesis-on-the-device.md)), with the worker and
Content-Security-Policy of the speed test and its files without the WebGPU ones. `AI_TUTOR_DEVICE_TTS=0` turns it off:
then the two endpoints below do not exist and the header is ignored.

* The files and `GET /api/device-voice` need the sign-in; a URL can only name a file of the model manifest, and the code
  among them is hashed by the server before it is served.
* `X-Device-Voice: 1` on a turn only leaves out the audio; it changes nothing about the agent, model or limits.
* `POST /api/speak` synthesises text given by the page (for a phone that fails part of the way). It needs the sign-in and
  the same origin; the text is at most 800 characters, the body 4 KB, 60 requests a minute. The text is not logged.
* `POST /api/device-voice-report` becomes one log line of listed words and clamped numbers; 2 KB, 60 a minute.
* Every response is cross-origin isolated (needed for multi-threaded WASM), as with recognition.
* The model is sent to every browser that uses this (see [THIRD_PARTY_NOTICES](../THIRD_PARTY_NOTICES.md)). Size, licence
  and the use restrictions are shown before the download: on the sign-in page (with a link to the publisher's copy of the
  licence) or, for a browser signed in before, on the call page.
* The browser remembers in `localStorage` that the notice was shown, and a verdict about the device. Neither leaves it.

## Voice worker (a second machine, off by default)

`python -m ai_tutor.tts_worker` synthesises speech for an ai-tutor server on another machine. It runs no agent and serves no
files.

* Binds **127.0.0.1** unless `AI_TUTOR_WORKER_HOST` says otherwise (it warns then). It speaks **plain HTTP**: publish it with
  `tailscale serve` (HTTPS, tailnet only) or bind it to an address of an encrypted private network. Never `funnel`, never a
  public address: the secret and the reply text would cross it readably.
* Every request needs `Authorization: Bearer <secret>` (compared in constant time). The secret has at least 32 characters and
  comes from `AI_TUTOR_WORKER_SECRET` or a file (`AI_TUTOR_WORKER_SECRET_FILE`, keep it `chmod 600`). It is never logged, and
  the app removes `AI_TUTOR_WORKER_SECRET` from the environment of the agent process. There is no lockout: the secret has to be
  random. Rotate it by changing both sides and restarting.
* Limits: 4 KB body, 600 characters, installed Supertonic voices from the catalogue only, steps and speed within the app's ranges, a bounded queue (`503` beyond it), 16 connections.
* The app trusts the worker only for audio: the answer is size-capped and must parse as WAV.

### The worker of the public server (reverse SSH tunnel)

Set up by `scripts/deploy-worker.sh` and, as root on the worker machine, `scripts/worker-setup.sh`. The worker machine
connects **out** to the server and opens `127.0.0.1:8766` there. The server gets no route and no login into the home
network.

**On the server**

* **The tunnel account** `aivoicetunnel` has no shell and no password; root owns its `authorized_keys`, so it cannot
  change them. The key line is
  `restrict,port-forwarding,permitlisten="127.0.0.1:8766",permitopen="127.0.0.1:1",command="/bin/false"`.
  Checked: no command, shell, pty or SFTP; no other listen port or address; no outgoing forward to a TCP port or a Unix
  socket.
* **One thing the key options cannot stop:** `permitlisten` covers TCP only. Whoever holds the key can also make the
  server *listen* on a Unix socket in a world-writable folder such as `/tmp`. The socket is mode 600 and belongs to
  `aivoicetunnel`, so only that account and root can connect to it. Closing this needs an sshd change (not made), in a
  file under `/etc/ssh/sshd_config.d/`: `Match User aivoicetunnel` / `AllowStreamLocalForwarding no`.
* **The port is open to every local process** (loopback). Without the secret it gets `401`. While the tunnel is down,
  another local process could listen on 8766 and receive the secret and reply text from the app; so could another SSH
  key of the server that is allowed to forward ports without a `permitlisten` limit.

**On the worker machine**

* **Its own account** `ai-tutor-worker`: no password, no shell, no `sudo`, no `docker` or other group. Code, Python and
  models are under `/opt/ai-tutor-worker`, owned by root: neither this account nor an ordinary user can change them.
* **Secret and tunnel key** are root's files, mode 600, in `/etc/ai-tutor-worker/`. Each service gets only its own one,
  as a systemd credential, and sees only its own processes (both run as one account). The server's copy of the secret is `/etc/ai-tutor/worker-secret` (mode 600, user
  `ai-tutor`). The tunnel encrypts it on the way.
* **System services, sandboxed:** read-only file system, no home folders, no Plane or Docker data or socket, no devices,
  private `/tmp`, no capabilities, system call filter, memory and CPU limits. The worker has **no network except
  loopback**; the tunnel cannot reach private or link-local addresses (public IPv6 addresses of home devices are not
  covered).
* **Loopback stays open to both:** like any local user, the account can connect to services of that machine that listen
  on `127.0.0.1` or on all addresses (including other software's web pages). Nothing in the code does.
* **The server's host key is pinned** (`StrictHostKeyChecking yes`, copied over the root connection, not scanned).
* **Root runs** only `setup.sh`, by hand, with the owner's password. It takes the code from an archive whose checksum is
  given on the command line, a pinned `uv` with a pinned checksum, and hash-pinned wheels (no package code runs while
  installing). The script itself lies in the owner's home folder: check its checksum before running it.
* **The worker machine is trusted with the reply text** (one sentence per request) and can send any audio back.

## Telemetry (off by default)

`AI_TUTOR_TELEMETRY=jsonl|console` writes OpenTelemetry spans and metrics locally (the file is created `0600`). Recorded:
engine, model, which machine spoke, fallback reason, durations, queue wait, audio seconds, error class. Never recorded: what was said, reply
text, audio, exception messages. Nothing is exported over the network.

## What leaves the machine

* **Never:** your audio, the token, the models.
* **With recognition in the browser** the audio stays on the phone and only text reaches your computer; a part the phone
  cannot recognise is still sent to your computer as audio, where it is held in a temporary file only while it is recognised
  (a short part in which the phone found no words is usually dropped on the phone instead).
* **Only with a voice worker, to your own second machine:** the reply text (one sentence per request); the synthesised audio comes
  back. In every other setup the synthesised voice never leaves the machine either.
* **To your model provider (via OpenCode):** the text transcript of each utterance, the tutor prompt, the tutor's replies, and any file
  text the agent reads from the context project.
* **With the `api` backend, to Anthropic directly:** the transcript of each utterance, the tutor prompt, the kept history and
  the saved notes. For the news button: a fixed question, from which Anthropic's web search tool makes a search query.
* **With `AI_TUTOR_DATABASE_URL`, to your database server:** the notes, and after consent the conversations.
* **Not collected:** no analytics, no CDN, nothing is reported to anyone (the optional telemetry above stays in a local file).
  Logs hold timings and model names only.

## Hardening checklist

- [ ] `tailscale serve status` says "(tailnet only)"; `tailscale funnel status` shows nothing public.
- [ ] Tailscale ACLs: only your own devices can reach this machine on 443 (default for a personal tailnet).
- [ ] `state/` and `.env` are not world-readable (the app creates the token file with 0600).
- [ ] Phone has a screen lock; if it is lost, `--rotate-token`.
- [ ] You did not set `AI_TUTOR_AGENT` to a full-power agent.
- [ ] With the `api` backend: `.env` is mode 600, the Claude account has prepaid credit without automatic top-up, and a spend
      limit is set in the Console.
- [ ] With a database: it is reached through a tunnel or with verified TLS, the role is not a superuser, backups expire.
- [ ] `AI_TUTOR_PUBLIC_HOST` is set to your `<machine>.<tailnet>.ts.net` name.
- [ ] `~/.local/state/opencode/service.json` (OpenCode service URL + password, read by the "hang up" helper) is mode 600: the server
      warns at start and in `--check` if it is readable by group/others.
- [ ] The context repo is yours (no foreign `.git/config`); `--check` shows no `warn the context repo's .git/config ...` line.
