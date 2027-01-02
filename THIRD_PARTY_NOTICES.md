# Third-party software, models and voices

ai-tutor itself is MIT-licensed (see [LICENSE](LICENSE)). Apart from one font ([below](#font-shipped-in-this-repository)) and
one ported source file ([below](#code-ported-into-this-repository)) it
**does not contain or redistribute** any of the software or model files below: `scripts/setup.sh` installs them from their official sources onto *your* machine, and each keeps its own
licence. Checked on 2026-12-12 against the project pages, PyPI metadata and model cards linked here. This is a plain
summary, not legal advice - read the linked licences if you plan to redistribute anything or use it commercially.

## What you need to know in one paragraph

* **Using ai-tutor privately** (the intended use): everything below is fine, nothing to sign, nothing to pay except
  your own model-provider subscription.
* **The one real restriction:** the default fallback voice `piper en_US-lessac-medium` (and the optional
  `en_US-lessac-high`) was trained on the *Blizzard 2013 Lessac* data, whose licence allows **research purposes only** and
  explicitly excludes commercial use. If you want a fully permissive stack, use Kokoro (Apache-2.0) as the voice and
  switch the fallback with `AI_TUTOR_FALLBACK_VOICE` (see "Fully permissive setup" below; the default is **not** changed for you).
* **GPL components are installed, not bundled:** `piper-tts`, `phonemizer`, the espeak-ng library and the ffmpeg binary
  are GPL-licensed. Running them from MIT code is fine. If you *redistribute* a virtualenv, container image or installer that
  contains them, the GPL applies to what you ship.

## Python packages (installed into `.venv` from PyPI, pinned in `requirements.txt`)

| Package (pinned) | Licence | Role / note |
|---|---|---|
| faster-whisper 1.2.1 | MIT | speech-to-text runtime |
| ctranslate2 4.9.2 | MIT | inference engine under faster-whisper |
| onnxruntime 1.23.2 | MIT | runs Kokoro and Piper models |
| kokoro-onnx 0.6.1 | MIT | Kokoro runtime (https://github.com/thewh1teagle/kokoro-onnx) |
| espeakng-loader 0.2.4 | MIT (loader; verified in its GitHub repo) | ships `libespeak-ng` - **GPL-3.0-or-later** (espeak-ng, https://github.com/espeak-ng/espeak-ng) |
| phonemizer 3.6.0 | **GPL-3.0-or-later** | text to phonemes for Kokoro |
| piper-tts 1.8.0 | **GPL-3.0-or-later** | Piper voice runtime (https://github.com/OHF-voice/piper1-gpl) |
| imageio-ffmpeg 0.8.2 | BSD-2-Clause | wheel ships a static `ffmpeg` executable built `--enable-gpl --enable-version3` (**GPL-3.0**); only run as a separate process to decode the browser's audio |
| psycopg 3.3.11, psycopg-binary 3.3.11 | **LGPL-3.0-only** | Postgres driver for saved conversations and notes; the binary wheel bundles `libpq` and its dependencies under their own licences |
| av 17.1.0 | BSD-3-Clause | PyAV; its wheel bundles FFmpeg shared libraries under their own licences (see the package's `licenses/` and `sboms/`) |
| numpy 2.2.6 and the other pure-Python helpers | BSD-3-Clause / MIT / Apache-2.0 / similar | see each package's metadata |

The browser page (`web/`) uses **no** third-party code or CDN assets (its only third-party file is the font below), except for recognition
in the browser (the default; `AI_TUTOR_DEVICE_STT=0` turns it off). For it your own server also serves these files, fetched
by `scripts/setup.sh` (or `scripts/download_models.py --with stt-browser`) and not part of this repository:

| File set `stt-browser` (pinned) | Licence | Role |
|---|---|---|
| Transformers.js 4.4.0 (`@huggingface/transformers`, includes its tokenizer and template helpers) | Apache-2.0 | runs the model in the browser |
| ONNX Runtime Web 1.31.1 (`onnxruntime-web`, CPU/WASM build) | MIT | inference engine |
| Moonshine base, ONNX conversion (https://huggingface.co/onnx-community/moonshine-base-ONNX) | MIT | speech-to-text model (Useful Sensors) |

Optional packages (`requirements-optional.txt`, not installed by `setup.sh`):

| Package (pinned) | Licence | Role / note |
|---|---|---|
| supertonic 1.3.1 | MIT (code) | Supertonic 3 runtime (https://github.com/supertone-oss-archive/supertonic-py, archived). The app never lets it download anything: the model files come from the manifest |
| soundfile 0.14.0 | BSD-3-Clause | dependency of supertonic; its wheel bundles libsndfile (**LGPL-2.1**) |
| opentelemetry-sdk / -api / -semantic-conventions | Apache-2.0 | telemetry |

The Supertonic 3 **model** (`scripts/download_models.py --with supertonic-3`, https://huggingface.co/supertone-oss-archive/supertonic-3,
the publisher's archive; the revision is pinned in the manifest) is
under **BigScience Open RAIL-M**: commercial use is allowed with use restrictions (listed in its `LICENSE`, downloaded next to
the model), and people who hear the speech must be told it is machine-generated. Read it before offering the voice to others.

**The speed test page `/tts-test` sends the model itself to the signed-in browser**, which is distribution in the licence's
sense (paragraph 4). The files are served unmodified, the licence file is served with them, and the page says before the
download that the use restrictions (paragraph 5 and Attachment A) apply to whoever receives a copy. The page also uses the
WebGPU build of ONNX Runtime Web 1.31.1 (file set `tts-test`, MIT).

**Calls do the same by default** (speech synthesis on the device): every signed-in browser that can run it gets the model,
unmodified, with the CPU build of ONNX Runtime Web (MIT). Before the download it shows the name, the licence and that the
use restrictions apply to whoever receives a copy: on the sign-in page, or on the call page for a browser signed in before.
The owner of a server can turn this off with `AI_TUTOR_DEVICE_TTS=0`.

## Code ported into this repository

`web/tts-test-pipeline.js` is ported from `web/helper.js` of https://github.com/supertone-oss-archive/supertonic
(**MIT**, Copyright (c) 2025 Supertone Inc.; the full text is at the top of the file).

## Recognition comparison page (`/stt-test`, downloaded, not in this repository)

| Files (set `stt-test`) | Licence | Notes |
|---|---|---|
| `@moonshine-ai/moonshine-wasm` 0.1.6 (the scripts and `moonshine.wasm`, from jsDelivr at setup) | **MIT** | https://github.com/moonshine-ai/moonshine; contains ONNX Runtime (MIT) and the Silero voice activity model (MIT) |
| English streaming models Tiny, Small, Medium (`download.moonshine.ai`, directory `quantized_26_07_30`) | **MIT** | Moonshine AI; the repository's `LICENSE` puts every streaming model under MIT |

## Font (shipped in this repository)

| Files | Licence | Notes |
|---|---|---|
| **Courier Prime** 400 and 700, Latin and Latin-extended subsets (`web/fonts/*.woff2`) | **SIL Open Font License 1.1** (full text: [web/fonts/OFL.txt](web/fonts/OFL.txt)) | Copyright 2015 The Courier Prime Project Authors (https://github.com/quoteunquoteapps/CourierPrime). The woff2 files are the unchanged ones of the npm package `@fontsource/courier-prime` 6.0.0; the licence text is from https://github.com/google/fonts/tree/main/ofl/courierprime. No Reserved Font Name is declared |

Your own server serves it to the page; nothing is fetched from a font service. The OFL allows bundling and redistribution
with software; keep `OFL.txt` with the font files, and do not sell the font on its own.

## Models and voices (downloaded by `scripts/download_models.py`, not in git)

| Model | Licence | Notes |
|---|---|---|
| Whisper `small.en` (CTranslate2 conversion `Systran/faster-whisper-small.en`) | MIT | OpenAI Whisper weights, converted; model card: `license: mit` |
| Kokoro v1.0 weights (`kokoro-v1.0.onnx`, `voices-v1.0.bin`; https://huggingface.co/hexgrad/Kokoro-82M) | Apache-2.0 | the model card states the weights are Apache-licensed and may be deployed commercially. Its training data included CC BY audio (SIWIS - CC BY 4.0, Koniwa - CC BY 3.0), credited on the model card |
| Piper `en_US-lessac-medium` (**default fallback voice**) | **research use only** | dataset: Blizzard 2013 Lessac (https://www.cstr.ed.ac.uk/projects/blizzard/2013/lessac_blizzard2013/license.html). The licence is a *Research Licence Agreement* that limits use of the data to "research and exploration" and excludes "any commercial purpose, including the development ... of voice synthesis ... products or services". The Piper model card links to it and states no other licence. Whether that restriction carries over to a model trained on the data is not settled by the card; treat the voice as **personal / research use only** and do not redistribute the file |
| Piper `en_US-lessac-high` (optional) | research use only | same dataset and same restriction as above |
| Piper `en_GB-alba-medium` (optional) | CC BY 4.0 | dataset: https://datashare.ed.ac.uk/handle/10283/3270 - **attribution required**; commercial use allowed. Credit the dataset (University of Edinburgh, CC BY 4.0, link above) wherever you redistribute the voice or audio made with it |
| Piper `en_GB-cori-high` (optional) | public domain | dataset: LibriVox recordings (public domain) |

Where the Piper voice is used: only as the **fallback** when the default Kokoro voice is missing, as a selectable voice
in the page, and by the tests/benchmark to synthesise the "learner" audio. Kokoro is the default voice.

### Fully permissive setup (no research-only voice)

The default is unchanged (`en_US-lessac-medium`, research use only) until you switch it. The switch is one setting,
`AI_TUTOR_FALLBACK_VOICE` (a Piper voice name, or a full id such as `piper:en_GB-alba-medium`; the older `AI_TUTOR_FALLBACK_TTS`
still works). Ready to copy:

```bash
# A) British voice, CC BY 4.0 (credit required, commercial use allowed), same size/speed as lessac-medium (63 MB):
scripts/setup.sh --fallback-voice en_GB-alba-medium
# B) British voice, public domain, no credit needed, larger/slower (114 MB, RTF ~0.3):
scripts/setup.sh --fallback-voice en_GB-cori-high
```
`--fallback-voice` makes the default model set download that voice **instead of** `en_US-lessac-medium` (so the research-only file is
never fetched; checksum-verified like everything else) and writes `AI_TUTOR_FALLBACK_VOICE=...` to `.env`. Already installed? Do it by hand:

```bash
python scripts/download_models.py --fallback-voice en_GB-alba-medium     # fetch + verify only that voice (plus whisper/kokoro if missing)
echo 'AI_TUTOR_FALLBACK_VOICE=en_GB-alba-medium' >> .env                 # or edit the line in .env
rm -f models/piper/en_US-lessac-*                                        # optional: remove the research-only files
.venv/bin/python -m ai_tutor --check                                      # prints "fallback voice: piper:en_GB-alba-medium (installed)"
```
The page's voice drop-down only lists installed voices, so it then shows no Lessac voice. `AI_TUTOR_FALLBACK_VOICE` must name a voice of the
catalogue in `src/ai_tutor/tts.py` (`en_GB-alba-medium`, `en_GB-cori-high`, `en_US-lessac-*`); `--check` warns when it does not.

Checked 2026-12-12 against the Piper voice model cards (`rhasspy/piper-voices`, pinned revision in the manifest) and the manifest's
SHA-256 values (the two `.onnx` files against Hugging Face's LFS digests; the small `.onnx.json` files by hashing them):

| Voice | Model card says | Obligation |
|---|---|---|
| `en_GB-alba-medium` | dataset https://datashare.ed.ac.uk/handle/10283/3270, licence CC BY 4.0. The card adds: fine-tuned from the `hifi_tts_92` base model (Hi-Fi TTS, reader Cori Samuel; NVIDIA, CC BY 4.0) | credit: "Voice: Alba (Piper `en_GB-alba-medium`), dataset University of Edinburgh, CC BY 4.0; fine-tuned from a model trained on the Hi-Fi TTS dataset (NVIDIA, CC BY 4.0)" wherever you redistribute the voice or audio made with it |
| `en_GB-cori-high` | dataset LibriVox recordings, licence "public domain" | none |

Not in the manifest, to avoid confusion: `en_GB-cori-medium` is a *different* model than `cori-high` and its card says **CC BY 4.0** (Hi-Fi TTS), not public domain.
"Public domain" applies to `cori-high` only. This is a plain summary, not legal advice.

## Things that are not part of this repository but that you use

* **OpenCode** (the agent runtime) - installed separately; see its own licence and terms.
* **Your model provider** (Anthropic Claude through OpenCode's `claude-agent` provider by default) - your subscription and
  its terms of service apply. Transcripts of what you say (text only, never audio) and the tutor's replies go to it.
* **Tailscale** - installed separately; used only to reach the server from your phone.
