# ADR 0008: One usage record per model API request

- Status: Proposed
- Date: 2026-12-31

## Context

Cost and latency of the `api` backend were estimates, or had to be read out of log lines that rotate away. Questions such
as "what does a reply cost", "does the prompt cache pay off" and "did the first words get slower" need measurements.

## Decision

Every API request (reply and news, also failed and aborted ones) leaves one record. A turn that the daily limit refuses
sends no request and leaves none.

- **Recorded:** start time, model id, effort, mode (`news` for the news button), conversation id, token counts, web
  searches, cost from the price table in `claude_api.py`, time to first text, duration of the request, outcome
  (`ok` / `error` / `aborted`), error class, and whether the token counts are estimated.
- **Never recorded:** message text, notes, search queries or results, keys, IP addresses, a user id, a sign-in name.
- **Where:** the table `api_usage` in Postgres, with or without the user's consent to save conversations, since there is
  no content in it. Without a database, or when it does not take a write, the record goes to the private file that
  telemetry already uses (`<state>/telemetry.jsonl`). The report reads both.
- **Never in the way:** a background thread with its own database connection writes. A full queue or an unwritable file
  drops the record with a log line.
- **Retention (proposed):** 13 months, to compare a month with the same month a year before. **Nothing deletes old records
  yet**; until a job does, they stay. Database backups last 60 days (ADR 0006). Deleting conversations does not delete
  usage records: the random conversation id in them then points at nothing.

### Names

The OpenTelemetry GenAI conventions
([repository](https://github.com/open-telemetry/semantic-conventions-genai), status "Development", read 2026-12-31) are
used where they have a name; the database column has `_` for `.`.

| Field | Note |
|---|---|
| `gen_ai.request.model`, `gen_ai.request.reasoning.level`, `gen_ai.conversation.id` | |
| `gen_ai.usage.input_tokens` | **includes** cached tokens. Anthropic reports them separately, so it is a sum |
| `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_write.input_tokens`, `gen_ai.usage.output_tokens` | |
| `gen_ai.client.inference.duration` | a metric name in the conventions; here the value of one request, in seconds |
| `error.type` | set only when the outcome is `error` |
| `ai_tutor.mode`, `ai_tutor.web_searches`, `ai_tutor.cost_usd`, `ai_tutor.outcome`, `ai_tutor.usage.estimated` | not defined by the conventions |
| `ai_tutor.time_to_first_text` | deliberately not `gen_ai.response.time_to_first_chunk`: a "chunk" there also is reasoning or a tool call, so for the news it would be the start of the search, long before anything can be spoken |

An exporter adds the required constants `gen_ai.operation.name = chat` and `gen_ai.provider.name = anthropic`.

### What the numbers can and cannot say

- A reply that was cut off has no final count from the API. Output (and input, if it never arrived) is estimated on the
  high side from the text length, the same numbers the daily limit counts, and the record says `estimated`.
- When a request failed before anything came back, it is recorded with zero tokens and zero cost. After a timeout or a
  dropped connection the provider may still have billed it.
- A news request that was aborted may have searched without reporting it.
- The cost is computed from our price table, not from an invoice.
- "aborted" means the request was cut off. A page that hangs up after the whole reply has arrived counts as `ok`.

## Why Postgres now, OpenTelemetry export and Langfuse later

- The database is already there, backed up and private. A table and one query answer today's questions.
- Self-hosted Langfuse is several services (web, worker, Postgres, ClickHouse, Redis, object storage) on a machine
  without swap that also runs the database and the tutor. That is a decision of its own.
- The conventions are still marked "Development". Records that already use their names can be exported or replayed later
  with a mapping in one place; adding the SDK now would add a dependency without a receiver.

## What is given up

- No traces: a slow turn cannot be split here into speech recognition, model and speech synthesis.
- No dashboard and no alerts, only the report command.
- A new table that grows with use, about one short row per reply.

## Revisit when

- Quality evaluation or prompt comparison is needed (that needs content, and a new consent decision), or traces across
  speech recognition, model and synthesis.

## Interview questions

1. *Your total from the usage table and the provider's invoice differ by 8 %. Where do you look?* (Aborted streams with
   estimated counts, failures recorded as free, prices that changed, tiered pricing for long prompts, retries, dropped
   records, the day boundary's time zone.)
2. *Why is `gen_ai.usage.input_tokens` not the number the provider calls `input_tokens`, and what goes wrong if the two
   are mixed up?* (Cached tokens are counted apart by Anthropic; the cache hit share can exceed 100 %, and the price is
   wrong because cache reads and writes are billed differently.)
3. *Why should observability not be on the request path, and what do you accept by making it asynchronous?* (Latency and
   availability of a voice call come first; records can be lost on a crash or a full queue, so they are not a billing
   ledger. The hard spending limit is kept elsewhere, and it is synchronous.)
