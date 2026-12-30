# ADR 0003: One voice engine, Supertonic, on the VPS

- Status: Accepted (not deployed to the VPS yet)
- Date: 2026-12-30
- Supersedes: ADR 0002

## Context

ADR 0002 assumed that Kokoro sounds clearly better, enough to be the reason to pay. In a real conversation on a
phone, Supertonic sounded very good and close to Kokoro.

## Decision

All users get **Supertonic 3 (8 steps)** on the VPS. Kokoro and the laptop server are not part of the product.

## Why

- Supertonic is good enough in real use.
- One machine to run, secure and update.
- No dependency on home power or internet, and no extra provider.

## Consequences

- Capacity is that of one 2 vCPU machine: about 5.2 replies per minute (load test, engines only). Ten users at
  once is not met.
- The voice no longer separates free from paid. What a paid plan offers is an open question.
- Fallback speech recognition shares the same CPU.

## Evidence and limits

One listener (the author), on one phone. No recorded blind-test result. This judges quality as "good enough", it
does not show that other users cannot tell the engines apart.

## Revisit when

Users complain about the voice, or capacity becomes the limit. First levers: shorter tutor replies, fewer
synthesis steps, then a bigger server.
