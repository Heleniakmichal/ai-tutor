# ADR 0004: A second machine adds voice capacity

- Status: Proposed (running on trial since 2026-12-31)
- Date: 2026-12-30
- Amends: ADR 0003 (the engine stays Supertonic; the laptop server returns as a synthesis worker)

## Context

One 2 vCPU VPS kept the target (95% of replies start within 3 s) for only one active user. A 4-core laptop
server is already running at home.

## Decision

The app runs on the VPS. A worker on the laptop server synthesises the same Supertonic voice. Each sentence goes
to the machine that will finish it sooner; the first sentence of a reply goes first. If the worker is unreachable,
the VPS does all the work and the user sees nothing.

## Measurements

Each user asks for a reply of about 250 characters every 60 s, randomised, 8-minute steps. Speech engines only.

| Setup | Users within 3 s (p95) | Replies per minute, saturated |
|---|---|---|
| VPS alone | 1 | 5.3 |
| Laptop server alone | 5 | 9.4 |
| Both | 6 | 13.2 |

Treat the user counts as plus or minus one: there was one arrival pattern. The test used a temporary tunnel
that added about 0.3 s per sentence.

## Deployed (2026-12-31)

The worker on the laptop server reaches the public server through a **reverse SSH tunnel**, not a private network: the
server gets no access to the home network. `scripts/deploy-worker.sh` sets up both sides; the worker and the tunnel are
system services under their own account, installed by the machine's owner with `scripts/worker-setup.sh`
([operations](../operations.md#voice-worker-a-second-machine-that-speaks-faster),
[security](../security.md#voice-worker-a-second-machine-off-by-default)).

Synthesis of one sentence, median of 5, worker with 2 threads (4 were no faster and used twice the CPU time):

| Sentence | VPS alone | Worker through the tunnel |
|---|---|---|
| 42 characters | 2.33 s | 1.22 s |
| 81 characters | 3.54 s | 1.88 s |
| 158 characters | 5.71 s | 3.28 s |

Whole turns through the server code with a fake model (so without the language model's time), one user:

| State | First audio |
|---|---|
| Worker healthy (57 turns; the worker took every first sentence) | 1.24 s median (1.22 to 1.32) |
| VPS alone (5 turns) | 2.27 s median |
| Worker service stopped (5 turns) | 2.17 to 2.40 s, the first turn included |
| Worker machine frozen (10 turns) | 2.58 s median, but 2 turns took 8.4 s |

The last row is the price of this design: until the server's sshd drops the dead connection (112 s and 152 s in two
trials), a sentence sent to the worker waits the whole 6 s timeout. A clean shutdown or a stopped service closes the
connection at once. Back after a restart of the service within 30 s; after the machine reappears, the tunnel is back
within about 15 s.

## Consequences

- The target of ten users at once is **not met**.
- Most of the latency capacity is at home. If the laptop is offline, capacity falls from about 6 users to 1.
- The VPS adds throughput and keeps the service alive; it adds little to the number of users within 3 s.
- Two machines to run and secure, and a tunnel between them.
- Reply text passes through the home server, which also runs other services.
- The web app still handles one turn at a time, so these numbers are not yet real users.

## Revisit when

Multi-user support and the model API are in place (repeat the test with them), or before inviting users. Levers:
shorter tutor replies, a lower synthesis step count, a bigger VPS.
