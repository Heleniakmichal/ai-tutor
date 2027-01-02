# ai-tutor

**A voice tutor for practising spoken English, used from a phone's browser.** You talk, pause as long as you need to find a
word, and end your turn with a phrase. The tutor answers aloud, corrects you gently and remembers the conversation.

Polish version / wersja polska: [README.pl.md](README.pl.md)

It is a personal project, small enough to read and run, that deals with the problems of a real voice product:

* **Speech recognition runs on the phone** (Moonshine in the browser); the server recognises only what the device cannot.
* **The reply is spoken by the phone too** (Supertonic in the browser); the server voice is the fallback.
* **The server's synthesis is self-hosted and split over two machines**: a small rented server and a computer at home,
  which connects out over a restricted reverse SSH tunnel. If it is off, the server does everything.
* **Published without opening a port**, through a Cloudflare Tunnel with Cloudflare Access in front.
* **The model is called directly**, with streaming, hard daily spending limits and one usage record per request.
* **Decisions are written down** as [ADRs](#engineering-decisions), with measurements, including the
  [target it misses](#measured).

## Architecture (the public deployment)

```mermaid
flowchart TB
    subgraph phone["Phone browser"]
        page["Call page: microphone, turn-taking, playback"]
        stt["Moonshine speech recognition, on the device"]
        say["Supertonic speech synthesis, on the device"]
    end
    cf["Cloudflare Tunnel + Access<br/>(TLS ends here)"]
    subgraph vps["VPS, 2 vCPU"]
        app["ai-tutor server, loopback only"]
        tts["Supertonic speech synthesis, fallback"]
        whisper["faster-whisper, fallback recognition"]
        db[("Postgres: conversations, notes, usage")]
    end
    claude["Claude API (Anthropic)"]
    subgraph home["Home server"]
        worker["Supertonic synthesis worker"]
    end
    page --- stt
    page --- say
    page <-->|"text, and audio when the phone cannot speak"| cf
    cf <--> app
    app <-->|"text, streamed"| claude
    app --- db
    app --- tts
    app -.-|"only when the phone cannot"| whisper
    worker -->|"opens a reverse SSH tunnel"| app
    app -->|"one sentence"| worker
    worker -->|"its audio"| app
```

The reply is spoken while it is still being written: the phone synthesises each finished piece of it. When it cannot,
each sentence goes to whichever server machine will have its audio sooner. Both are played in order.
[Request flow and modules](docs/architecture.md).

You can also run everything on one computer, reached from your phone over Tailscale, with Kokoro or Piper voices and either
the Claude API or an [OpenCode](https://opencode.ai) agent (read-only by permission policy) as the tutor's brain.

## Engineering decisions

| Decision | Why it matters | Record |
|---|---|---|
| Recognise speech on the user's device, with a device test and a server fallback | privacy, and no server CPU for capable phones | [ADR 0001](docs/adr/0001-on-device-speech-recognition.md) (Accepted) |
| One voice engine, Supertonic, instead of a free and a paid tier | good enough by ear, and much cheaper to run; supersedes [ADR 0002](docs/adr/0002-two-tier-tutor-voice.md) | [ADR 0003](docs/adr/0003-single-voice-supertonic.md) (Accepted) |
| A second machine adds synthesis capacity; per-sentence choice, timeout and circuit breaker | latency without renting a bigger server; the tunnel account has no shell and cannot forward outwards | [ADR 0004](docs/adr/0004-second-machine-for-voice-capacity.md) (**Proposed**, running on trial) |
| Call the Claude API directly, behind one small module | fewer processors see the conversation; gives up easy provider switching | [ADR 0005](docs/adr/0005-claude-api-directly.md) (Accepted) |
| Conversations in Postgres, only after consent; a reply never waits for a write | the call keeps working when the database is away | [ADR 0006](docs/adr/0006-conversations-and-notes-in-postgres.md) (**Proposed**) |
| Public access through a Cloudflare Tunnel | no inbound port; the price is that Cloudflare can read the traffic | [ADR 0007](docs/adr/0007-public-access-through-cloudflare-tunnel.md) (Accepted) |
| One usage record per API request, no content | cost and latency are measured, not guessed | [ADR 0008](docs/adr/0008-api-usage-records.md) (**Proposed**) |
| Speak the reply on the user's device; no call before it is ready, the server voice only where it cannot | no server synthesis for capable phones; a first visit waits for the download, and on the measured phone a reply starts later | [ADR 0009](docs/adr/0009-speech-synthesis-on-the-device.md) (**Proposed**) |

Other things worth a look: turn-taking built for learners (a pause never ends your turn; [how](docs/using-the-app.md#how-to-end-your-turn-the-end-phrase)),
a [security model](docs/security.md) written per setup, hash-pinned dependencies and checksum-verified models.

## Measured

All samples are small. These are measurements of one person's deployment, not benchmarks.

**Speech synthesis of one sentence**, median of 5 runs, 2 vCPU VPS against a 4-core laptop server reached through the
tunnel ([ADR 0004](docs/adr/0004-second-machine-for-voice-capacity.md), 2026-12-31):

| Sentence | VPS alone | Home worker, through the tunnel |
|---|---|---|
| 42 characters | 2.33 s | 1.22 s |
| 81 characters | 3.54 s | 1.88 s |
| 158 characters | 5.71 s | 3.28 s |

**Time to first audio without the model.** Whole turns through the server code with a fake model, one user, so the model's
own time comes on top and the phone's network is not included: **1.24 s** median with the worker (57 turns) against
**2.27 s** on the VPS alone (5 turns). When the home machine freezes without closing the connection, 2 of 10 turns took 8.4 s.

**Capacity: the target of ten users at once is not met.** Load test of the speech engines only, each user asking for a
reply of about 250 characters every 60 s, 8-minute steps, one arrival pattern (treat user counts as plus or minus one):

| Setup | Users with 95% of replies starting within 3 s | Replies per minute, saturated |
|---|---|---|
| VPS alone | 1 | 5.3 |
| Laptop server alone | 5 | 9.4 |
| Both | 6 | 13.2 |

The web app also still handles one turn at a time per user, and three over all.

**Model API**, from the usage report of the public server: 17 requests on one day (2026-12-31), one account. Cost is computed
from list prices, not from an invoice.

| Model | Replies | Cost per reply | Time to first text, p50 / p95 | Prompt cache hit |
|---|---|---|---|---|
| Haiku 5.5 | 10 | $0.00024 | 0.61 s / 1.52 s | 65% |
| Sonnet 5.6 | 7 | $0.00291 | 1.17 s / 1.30 s | 85% |

**On-device recognition** ([ADR 0001](docs/adr/0001-on-device-speech-recognition.md)): six sentences, one speaker, two
Android phones with different recordings. Moonshine base took 1.8 s with 5 word errors of 99 on a mid-range phone, and
3.1 s with 11 errors (7 from one empty result) on an old one. Whisper `small.en` on a computer made 2 errors on each set.

Not measured: the time from the end of speech to the first sound on a real phone through the public deployment, and the
quality of the tutoring. The one-computer setup has its own [Sonnet against Haiku benchmark](docs/benchmark.md).

## Observability

| What | State |
|---|---|
| One usage record per model API request: tokens, cost, time to first text, outcome; OpenTelemetry GenAI-style names; Postgres, or a private file without a database; a report command. No message text | **Done** |
| OpenTelemetry spans and metrics for turns, speech recognition, model call and synthesis, written as JSON lines or to the console. **Off by default** | **Done** |
| OTLP export to a self-hosted Langfuse (traces) | **Planned, not done** |
| An evaluation set for the tutor's answers | **Planned, not done** |

## Quick start (one computer)

Linux, or Windows with WSL2. Python 3.10+ with [uv](https://docs.astral.sh/uv/) (or `python3-venv`), about 1.6 GB of disk
(keep 3 GB free while installing), 4+ cores and 8 GB of RAM recommended, no GPU. You need a
[Claude API](https://platform.claude.com) key; replies are billed to it.

```bash
git clone https://github.com/Heleniakmichal/ai-tutor.git && cd ai-tutor
scripts/setup.sh --skip-agent        # virtualenv, hash-pinned packages, about 1 GB of models, checks
```

Add two lines to the `.env` that setup created:

```
AI_TUTOR_AGENT=api
AI_TUTOR_ANTHROPIC_API_KEY=your-key
```

```bash
.venv/bin/python -m ai_tutor         # listens on 127.0.0.1:8765 only
scripts/show-link.sh                 # in a second terminal: prints your private link; open it in a browser
```

The link holds your access token: treat it like a password. Sending is limited to 200 replies and $0.50 a day by default.

* **From your phone:** browsers allow the microphone only over HTTPS. [Local setup](docs/local-setup.md) does it with
  Tailscale, and also covers running as a service and the OpenCode backend (a Claude subscription instead of an API key).
* **Supertonic and a second machine:** [configuration](docs/configuration.md#supertonic-voice-worker-telemetry-and-load-test).
* **A public server:** [operations](docs/operations.md#the-public-server) (`scripts/deploy-vps.sh`, Cloudflare Tunnel,
  `scripts/deploy-worker.sh`). The script expects a Postgres already running on the server. Cloudflare Access is set up in
  the Cloudflare dashboard; the repository has no script for it.

## Privacy and security

For the public deployment:

* **Audio:** with on-device recognition your voice stays on the phone. When the phone is too weak or cannot
  do a part, that audio goes to the server, is held in a temporary file while recognised, and is not kept.
* **Anthropic** receives the text of your turns, the recent history, the tutor's instructions and any notes. It deletes API
  inputs and outputs within 30 days, with exceptions (usage policy violations: up to 2 years; legal requirements). The news
  button also runs a web search there.
* **Cloudflare** ends TLS, so it **can read everything**: password, cookies, text and audio in both directions.
* **Your own machines:** the home worker receives reply text, one sentence at a time. Conversations are stored only after
  you agree, and the app does not encrypt the rows; backups are expected to expire after 60 days. The server's provider
  and administrator can technically read what is on it.
* **Access:** Cloudflare Access, then the app's own sign-in with throttling; the server listens on loopback only.
* The voice you hear is machine-generated. No analytics, no CDN assets.

Running it on one computer: no Cloudflare; the text goes to your model provider. Full [security model](docs/security.md).

## Documentation

| | |
|---|---|
| [Local setup](docs/local-setup.md) | computer, phone and Tailscale checklist |
| [Using the app](docs/using-the-app.md) | modes and controls, the end phrase, calls with the screen off |
| [Configuration](docs/configuration.md) | every setting, API backend, saved conversations, voices |
| <a id="operations"></a>[Operations](docs/operations.md) | start, stop, logs, deploy, roll back, the voice worker |
| [Troubleshooting](docs/troubleshooting.md) | run `.venv/bin/python -m ai_tutor --check` first |
| [Tests and known limitations](docs/development.md) | how to test, and what is not verified |
| [Architecture](docs/architecture.md) · [Security](docs/security.md) · [Tailscale](docs/tailscale-serve.md) · [Benchmark](docs/benchmark.md) | |

## Licence

**MIT**, Copyright (c) 2026 Michał Heleniak ([LICENSE](LICENSE)), with no warranty. The software and models that ai-tutor
installs keep their own licences: some are GPL, the default fallback voice is for research use only (it can be
[replaced](THIRD_PARTY_NOTICES.md#fully-permissive-setup-no-research-only-voice)), and the Supertonic model has use
restrictions. Read [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) before redistributing or using it commercially.
