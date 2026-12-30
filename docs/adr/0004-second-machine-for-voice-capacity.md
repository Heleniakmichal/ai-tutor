# ADR 0004: A second machine adds voice capacity

- Status: Proposed (draft, not deployed)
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

## Consequences

- The target of ten users at once is **not met**.
- Most of the latency capacity is at home. If the laptop is offline, capacity falls from about 6 users to 1.
- The VPS adds throughput and keeps the service alive; it adds little to the number of users within 3 s.
- Two machines to run and secure, and a private network between them (not set up yet).
- Reply text passes through the home server, which also runs other services.
- The web app still handles one turn at a time, so these numbers are not yet real users.

## Revisit when

Multi-user support and the model API are in place (repeat the test with them), or before inviting users. Levers:
shorter tutor replies, a lower synthesis step count, a bigger VPS.
