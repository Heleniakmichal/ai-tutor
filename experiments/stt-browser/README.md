# STT in the browser - benchmark (throwaway experiment)

Can speech recognition run in the phone's browser instead of on the server? This page measures, on the real phone
and the owner's own voice, for `whisper-base.en`, `whisper-small.en` and `moonshine-base-ONNX`
([Transformers.js](https://huggingface.co/docs/transformers.js) 4.4.0):

* model size, how much was downloaded, load time (download + initialisation) and warm-up time,
* transcription time per clip and speed relative to real time,
* word error rate (WER) against six fixed sentences, plus the recognised text.

WebGPU is used when an adapter is available (fp32 encoder, q4 decoder), otherwise WASM (q8; Moonshine keeps an
fp32 encoder). "Force WASM" compares the two. The page shows the device and dtype actually used.

"Normalise volume before recognition" (on by default) scales each clip to a peak of 0.9, at most 40x, for the copy
given to the browser model only. The recordings on the phone and the uploaded WAV files stay raw, so
`score_server.py` scores unnormalised audio. `results.json` has `normalise` and each clip's `gain`. To compare, run
once with it on and once with it off on the same recordings. A single loud click limits the gain of its clip.

## Run

From the repository root:

```bash
python3 experiments/stt-browser/serve.py            # http://127.0.0.1:8799/
tailscale serve --bg --https=8443 8799              # another terminal (on Windows, if the app runs in WSL2)
```

On the phone (Tailscale on, **Wi-Fi**, Chrome) open `https://<machine>.<tailnet>.ts.net:8443/`, record the six
sentences, press **Run benchmark**. Keep the screen on. Turn the proxy off afterwards:
`tailscale serve --https=8443 off`, then stop `serve.py` with Ctrl+C.

Score the server model on the identical audio:

```bash
.venv/bin/python experiments/stt-browser/score_server.py experiments/stt-browser/results/<timestamp>
```

## Where the data goes

`results/<timestamp>/` holds `results.json` and `clip1..6.wav` (16 kHz mono). It is git-ignored: **this is a real
voice, never commit it**. Delete the folder when done. Unticking "Send my recordings" keeps the audio on the phone;
timings, device info and recognised text are still sent. The phone keeps recordings and results in the browser's
storage until you press "Delete all recordings and results on this phone".

The library comes from jsDelivr and the models from the Hugging Face hub (they see the phone's IP address, not the
audio). The server has no login: anyone on the tailnet who opens the port can use the page and upload results
(size and folder-count limits apply).

## Known limits

* Six sentences, one speaker, one take: WER differences of a few percent are noise. One wrong word in a short
  sentence is a large percentage.
* WER compares words literally: "P W A" for "PWA" counts as errors (for every model alike).
* Load time includes the download unless the line says "from cache". Run twice for both numbers;
  "Delete downloaded models" resets. The ONNX runtime download is reported separately; the library script is not
  measured.
* Sizes in the model list are estimates; approximate downloads: WASM 450 MB for all three, WebGPU 950 MB.
  whisper-small.en on WebGPU (about 590 MB, fp32 encoder) may not fit in the phone's memory.
* If Android kills the tab, reload: the model is marked as failed and you can continue with the rest.
* `deviceMemory` is rounded and capped by Chrome. Thermal throttling and battery saver affect timings.
* Moonshine gets a token limit of 6.5 per second of audio (the library default rounds the length down).
* The server scorer uses the same settings as the running app (int8, beam 5, VAD filter, temperature 0). Its
  timings are from the computer and do not include the upload from the phone.
