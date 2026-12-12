# Benchmark: Sonnet vs Haiku (and where the time goes)

**Decision: Sonnet stays the default.** Haiku is selectable in the page (Model drop-down, remembered per browser) when you want a
lighter model, but in the measured runs it was *slower to the first words* and not clearly better in tutoring quality.

## Method

`tests/bench_models.py` (real STT -> real OpenCode agent -> real TTS; it starts its own server instance on another port with a
throw-away state dir and deletes the OpenCode sessions it creates). 10 fixed English utterances spoken by a local Piper voice:
small talk, four deliberate grammar mistakes (Polish-speaker style: "Yesterday I goed ...", "She don't ...", "I am agree ...",
"I have thirty years"), one correct control sentence, and an interview start + two interview answers. Each utterance goes through
each model in a **fresh session** per model and scenario; 2 repeats, models alternating inside a repeat. Run on a 4-core CPU,
no GPU, OpenCode v2.4.5, Kokoro `af_heart`, Whisper `small.en`. The original run had one more utterance than the shipped
script: a question about the author's private project folder, which makes the agent run ~6 read-only tool calls. Those 2 turns per
model (about 12 s each) are **included** in the medians below; the shipped `bench_models.py` leaves that utterance out (9 per
model and repeat), so a re-run will differ a little. Medians barely move because of 2 slow turns out of 14-20.

## Latency (median, milliseconds)

| model | scenario | turns | STT | agent: first text | agent: total | TTS first chunk | **first audio** (from request) |
|---|---|---|---|---|---|---|---|
| **sonnet** | tutor | 14 | 2640 | **1252** | 4410 | 772 | **5062** |
| haiku | tutor | 14 | 2526 | 2729 | 4822 | 734 | 5919 |
| **sonnet** | interview | 6 | 3582 | **3124** | 8330 | 820 | **6437** |
| haiku | interview | 6 | 3706 | 4062 | 6878 | 1079 | 8635 |
| **sonnet** | all | 20 | 2659 | **1446** | 4823 | 772 | **5214** |
| haiku | all | 20 | 2584 | 2896 | 5136 | 796 | 6132 |

(The per-model "agent first text" is the time from spawning `opencode run` to the first text event.)

## Quality (reading the replies, plus mechanical checks)

* Both models followed the Tutor-mode rules: recast the mistake naturally and add one short "Quick tip". Sonnet ended every Tutor
  reply with a follow-up question (12 of 12); Haiku left it out in 4 of its 8 replies to the mistake sentences (it ended on the tip instead).
* Sonnet's replies were slightly longer (median 148 vs 126 characters, within the 1-3 sentence target); both gave 3 spoken chunks.
* Interview mode (6 turns each, anecdotal): both asked one question per turn and gave content feedback first; on a correct answer
  Sonnet tended to move to a new topic, Haiku to dig into the same one. Neither invented an English mistake.
* With the optional context project, Haiku once compressed several read-only commands into one compound shell command, which the
  allowlist (correctly) rejected, and answered from partial information; Sonnet issued the individual allowed commands.
* Whisper sometimes "repaired" a deliberate mistake before the model saw it ("I goed" -> "I go"); both models handled either.

Small sample (20 turns per model), so read this as "no reason to switch", not as a leaderboard.

## Where the time goes (typical Tutor turn, Sonnet)

`STT ~2.5 s` -> `agent first text ~1.3-1.5 s` (shared OpenCode service; ~4 s with `AI_TUTOR_OPENCODE_STANDALONE=1`) -> `TTS first chunk ~0.8 s`
-> **first audio about 5 s after you stop speaking**; later sentences are synthesised while the previous one plays (Kokoro runs at
~0.4x real time). The first turn after a model switch is slightly slower (no shared prompt cache).

## TTS engines tried (4 CPU cores, sentence by sentence, median of 3)

| engine / voice | model MB | first audio, 42-char sentence | real-time factor |
|---|---|---|---|
| Piper lessac-medium | 63 | 0.11 s | 0.05 |
| Piper alba-medium | 63 | 0.17 s | 0.05 |
| Piper lessac-high | 114 | 0.75 s | 0.31 |
| Piper cori-high | 114 | 1.05 s | 0.33 |
| **Kokoro v1.0 fp32 `af_heart` (default)** | 326 (+ voices) | 1.00 s | 0.41 |
| Kokoro v1.0 int8 | 92 | 2.68 s | 1.11 (too slow on this CPU) |

Kokoro sounds much more natural than Piper medium voices, at ~1 s to first audio; that is why the default is Kokoro and the
server caps the first spoken chunk at ~48 characters (a clause boundary, never mid-phrase). Not used: Supertonic, Kitten TTS
(no faster than Kokoro here), Pocket TTS (gated model).

## Effort (variants)

The page's **Effort** drop-down (Default / Low / Medium / High) appends an OpenCode model variant (`claude-agent/sonnet#low`). Lower effort usually
shortens the time to the first text, but this benchmark was run **before** that option existed and has **no effort numbers**: try it yourself. The
per-turn log line carries `effort=`, so you can compare your own turns (`journalctl --user -u ai-tutor | grep 'turn model='`).

## Reproduce

```bash
.venv/bin/python tests/bench_models.py --repeats 2           # both models, ~9 real model turns each per repeat
.venv/bin/python tests/bench_models.py --models haiku --limit 2   # smoke run
```
The report is written to `<state dir>/bench/<timestamp>.md`. It costs real model turns on your subscription.
