# Tests and known limitations

Module map and request flow: [architecture](architecture.md). Decisions: [ADRs](adr/).

## Tests

```bash
.venv/bin/python -m unittest discover -s tests            # 523 tests, about 70 s on 2027-01-01 (13 skipped); real-engine tests skip without models / optional packages
# the database layer against a THROWAWAY Postgres (every test drops its tables; the database name must end in _test):
docker run -d --name tutor-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=tutor_test -p 127.0.0.1:55432:5432 postgres:17
TUTOR_TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/tutor_test .venv/bin/python -m unittest discover -s tests -p test_db_postgres.py
docker rm -f tutor-test-pg
.venv/bin/python -m unittest tests/test_server.py -v      # one file
# against a running server, real agent, one model turn (costs a turn on your subscription):
AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test .venv/bin/python -m ai_tutor &
AI_TUTOR_STATE_DIR=/tmp/tutor-test .venv/bin/python tests/e2e_voice_call.py "Yesterday I goed to the park." 8766
# headless Chromium with a fake microphone (needs: pip install playwright && playwright install chromium):
AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test python3 tests/e2e_browser.py    # smoke test: the turn ends by the silence timeout, so start that server with AI_TUTOR_END_TIMEOUT_MS=3000
# end-phrase scenarios in the real page (pause / midphrase / timeout / button / clear); start the server with AI_TUTOR_END_TIMEOUT_MS=4000 for 'timeout':
AI_TUTOR_PORT=8766 AI_TUTOR_STATE_DIR=/tmp/tutor-test python3 tests/e2e_browser_phrase.py pause
node tests/turn_logic_test.js                              # phrase matcher + segment accumulator (also run by the suite)
.venv/bin/python tests/bench_models.py --limit 3          # Sonnet vs Haiku smoke run
```
The unit tests run the real server with fake engines (auth, limits, streaming, abort on hang-up), real Whisper/ffmpeg/TTS with
WebM/Opus and MP4/AAC clips, the generated agent permission rules (allowed and denied commands/paths), prompts, config, the model
checksum downloader, and the end-phrase endpoints (`/api/segment`, `/api/text-turn`, hallucination guard), the browser JavaScript (VAD, parser, phrase matcher) under `node` when it is installed.

## Known limitations (honest list)

* **The end phrase depends on Whisper hearing it.** Tested with synthetic speech in headless Chromium, not with a real accent or microphone. If it is often missed, use a longer phrase, **Send**, or the 10 s timeout (see [how to end your turn](using-the-app.md#how-to-end-your-turn-the-end-phrase)).
* **Phone features are not systematically tested.** The author uses the app on an Android phone, but there is no recorded
  check of: the "Lock screen" button, the spoken microphone warning, MIUI/HyperOS background limits and battery-menu
  wording, Mi Browser, Bluetooth headsets and echo in a real room. The automated checks use headless Chromium with a fake
  microphone.
* **iOS / Safari is untested.** The code accepts MP4/AAC and has iOS workarounds (audio unlock, separate cookie jar for home-screen apps -> paste the link
  into the login box), but it was never run on an iPhone.
* **Barge-in ("Let me interrupt the tutor") is untested on real hardware** and without headphones the tutor can hear itself; the first ~0.3 s of the interrupting speech is lost.
* English only: Whisper `small.en` is English-only; Polish words are misrecognised; replies containing Polish diacritics are shown but not spoken.
* Turn based, not full duplex: it listens, then thinks, then speaks. On one computer with the OpenCode backend, first audio about 5 s after you stop talking (Sonnet, 4 CPU cores, [benchmark](benchmark.md)).
* Long tutor replies: only the first ~800 characters are spoken (the rest is text).
* Developed with Python 3.10 on Linux x86_64 (WSL2 Ubuntu) and OpenCode 2.4.5 (the public server and the voice worker run Python 3.12); other versions are untested; the pip fallback of `setup.sh` was exercised only up to `pip install -r requirements.txt` in a uv-made venv (the test machine has no `python3-venv`).
* The Windows Task Scheduler auto-start idea and WSL NAT-mode port forwarding are **untested**; `tailscale serve` was verified on Windows with WSL mirrored networking (Tailscale 1.84.2).
* One turn at a time, one user. Several conversations only with a database (`api` backend); two devices do not update each other live: a device shows the other's messages when you come back to the page.
* The fallback Piper voice `en_US-lessac-medium` is **research-use-only** data - see [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
