# ADR 0007: Public access goes through a Cloudflare Tunnel

- Status: Accepted
- Date: 2026-12-31

## Context

The tutor ran on one person's computer and was reached over Tailscale. It moves to a server, and people must be able to
open it in an ordinary browser, without installing a VPN. The server shares an IPv4 address, has a public IPv6 address,
and also runs the database.

## Decision

The app keeps listening on loopback only. **cloudflared** on the same server opens a Cloudflare Tunnel outwards and
forwards visitors to it; no port is opened for the app. The stricter rules of public mode are switched on explicitly
(`AI_TUTOR_PUBLIC_MODE=cloudflare`, see [security](../security.md)).

## Why

- No inbound port, so nothing new to firewall, and no certificate to issue or renew on the server.
- It works for every visitor, on IPv4 and IPv6, despite the shared IPv4 address.
- Cloudflare absorbs floods and gives the client's address, which the sign-in limits need.

## What is given up

- **Cloudflare ends TLS, so it can read everything**: passwords, session cookies, the text of conversations and, when a
  phone cannot recognise speech itself, its audio. The replies' audio passes too. This contradicts part of the reason of
  [ADR 0005](0005-claude-api-directly.md) (conversation data should not pass through further providers). The user
  accepted it.
- The site depends on Cloudflare being up and on the account that holds the tunnel: whoever controls that account can
  point the name elsewhere.

## Alternatives

- **An own port with end-to-end TLS** (nginx and a certificate on the public IPv6 address or a forwarded IPv4 port). No
  third party reads the traffic. Not chosen: IPv6-only excludes visitors, the shared IPv4 address does not give port
  443, and it opens the database's server to direct traffic.
- **Tailscale or WireGuard.** Private and end-to-end encrypted, but every visitor would have to install a VPN client and
  be admitted: not usable for ordinary users.

## Revisit when

- Other people's conversations are stored: the privacy notice must name Cloudflare, or an own endpoint is needed.
- The server gets its own IPv4 address.
