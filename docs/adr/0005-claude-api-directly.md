# ADR 0005: The tutor calls the Claude API directly

- Status: Accepted (not implemented yet)
- Date: 2026-12-31

## Context

The tutor's replies come from an OpenCode agent session on one person's machine. A product for several users needs a
model API with its own key and billing. Two options were considered: the Claude API directly, or OpenRouter, which
offers many models behind one API.

## Decision

The product calls the **Claude API directly**, with an API key kept on the server.

## Why

Conversation data should not pass through further providers. Privacy weighs more here than freedom of choice.

## What is given up

- Free choice of other language models, and easy switching between them.
- Falling back to another provider when this one is down or rate limits us.

This is a conscious trade in favour of privacy.

## Consequences

- One external processor sees the conversation text: Anthropic. Speech is recognised on the device where the device is
  fast enough; otherwise audio goes to our own server only.
- Anthropic deletes API inputs and outputs within 30 days, with exceptions (usage policy violations: up to 2 years;
  legal requirements). Zero data retention needs a separate agreement. The privacy notice must say this.
- Any other service that receives conversation text would undo the reason for this decision. Tracing therefore goes
  to a self-hosted Langfuse, not to Langfuse Cloud. Traces that hold text are another copy of the conversation: they
  need the same consent and deletion as saved conversations.
- The key is a secret that spends money: server side only, prepaid credit, no automatic top-up.
- Keep the model call behind one small interface, so that the provider can be changed later.

## Cost

List prices per million tokens (input / output): Haiku 5.5 $0.10 / $0.50 (prompts up to 100k tokens), Sonnet 5.6
$2 / $10. Assuming 3,000 input and 300 output tokens per reply (**an assumption, to be measured**):

| Model | Per reply | Replies for $5 |
| --- | --- | --- |
| Haiku 5.5 | about $0.0005 | about 11,000 |
| Sonnet 5.6 | about $0.009 | about 550 |

## Revisit when

- The measured cost per active user is higher than the paid plan can carry.
- Outages or rate limits of one provider become a real problem for users.
- Another model is clearly better or cheaper for tutoring, and it can be used without an extra intermediary.

## Sources

- <https://platform.claude.com/docs/en/about-claude/pricing> (read 2026-12-31)
- <https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data> (read 2026-12-31)
