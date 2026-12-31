# ADR 0006: Conversations and notes are stored in Postgres

- Status: Proposed
- Date: 2026-12-31

## Context

The `api` backend kept one conversation in a file on the computer that runs the server, and the page kept a copy of it in
the browser. **New conversation** destroyed it. The user wants several saved conversations, reachable from different
devices, and the tutor should know the user's own notes.

## Decision

- Conversations, messages and notes are stored in **Postgres**, on a server the operator controls, reached over an SSH
  tunnel (`AI_TUTOR_DATABASE_URL`). Without that variable nothing changes.
- **The database is the record.** The browser keeps a cache of the conversation it shows, nothing more.
- Every row belongs to a user id and every query names it. There is one user today; signing in several users is not built.
- Conversations are saved only after the user **agrees** on the page. Until then the old behaviour applies.
- A reply never waits for a write. Unwritten messages are kept in a private file on the computer until the database has
  them, and the page says that they are not saved.
- Notes are imported by a command and put into the tutor's instructions, up to `AI_TUTOR_NOTES_CHARS` characters.
- No embeddings and no vector search.

## Why

- Several devices need one place that they all ask, and that place cannot be a browser.
- Postgres is already run and backed up there; pgvector is available if search by meaning is wanted later.
- A schema with versioned migrations and a user id from the start is cheaper than adding them once there is data.
- The tutor must keep working when the tunnel or the database is down: it is a voice call, not a database client.

## What is given up

- The text of conversations now exists on a second machine and in its backups, which last **60 days**. Deleting removes
  the rows at once, but a backup made earlier still holds them until it expires.
- The rows are not encrypted by the app: whoever administers the database server can read them.
- One more thing that can fail, and one more secret (the database password, in `.env`).
- The server process must be the only writer of conversations: it answers from memory.

## Consequences

- Another external place holds personal data. A privacy notice for other users has to name it, the 60 days, and that
  notes are sent to Anthropic.
- Notes add to the cost of every reply. They are cached (their own cache breakpoint) but the cache lasts 5 minutes.
- Before a second user can sign in, the user id has to come from the sign-in, and the server's memory, outbox and usage
  limits have to be separated per user.

## Revisit when

- Notes no longer fit into the limit: then search (pgvector) instead of sending everything.
- A second user is to be added.
