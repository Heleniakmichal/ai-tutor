# ADR 0002: Two voice tiers, both self-hosted

- Status: Superseded by ADR 0003
- Date: 2026-12-29

## Context

The voice is part of the product for a language tutor. Kokoro sounds clearly better (accent, intonation), but it
is heavy. There will be a free version and a paid subscription.

## Decision

- **Free:** Supertonic 3 (8 steps) on a rented VPS with 2 vCPU.
- **Paid:** Kokoro on our own laptop server with 4 cores.
- Fallback: if the laptop is unreachable, paid users get Supertonic and a short notice.
- The voice engine stays swappable.

## Why

- Kokoro is too slow for the VPS (14 s to make 14 s of speech), so it needs a stronger machine.
  We assume old phones cannot run it either (not tested).
- Supertonic is good enough for the free version and needs no extra hardware.
- The better voice gives users a reason to pay.

## Measurements

Time to synthesise a reply of about 14 s.

| Engine | VPS, 2 threads | Laptop, 4 threads |
|---|---|---|
| Piper | 1.8 s | 0.8 s |
| Supertonic, 8 steps | 7.9 s | not measured |
| Kokoro | 14 s | 8 s |

## Alternatives

- **One voice for everyone:** simpler, but either lower quality for paying users or too heavy for the VPS.
- **Kokoro through a hosted API** (about $0.25 per 1000 replies): no home hardware, but reply text goes to one more
  provider and there is a running cost.
- **Piper:** fastest, but sounds robotic.

## Consequences

- Two machines to run, secure and update.
- Paid users depend on home power and internet. A UPS covers short power cuts (the router must be on it too), not
  an outage at the internet provider.
- Capacity is limited. Load test (239-character reply, engines only, no model or network time): about 5.2
  replies per minute on the VPS and 7.3 on the laptop. With ten users asking at once, the median wait for the first
  audio was 19 s and 12 s. The target of ten users at once is not met. Fallback recognition uses the same VPS CPU
  and was measured separately.
- Reply text passes through the rented VPS and already goes to the language model provider. Self-hosting the voice
  adds no other external provider.
- Supertonic's licence (OpenRAIL-M) has use restrictions; users must be told the speech is machine-generated.

## Revisit when

The load test has already failed for ten users. Revisit when subscription income can pay for a hosted voice API or a bigger server.
