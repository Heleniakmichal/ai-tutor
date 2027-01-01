/* Supertonic 3 synthesis in the browser, for the speed test page only.
 *
 * Ported from web/helper.js of https://github.com/supertone-oss-archive/supertonic (commit 1e9799e). Changes: the ONNX
 * Runtime module is passed in instead of imported by package name; one sentence at a time (no batch, no chunking); the
 * arrays stay flat.
 *
 * MIT License
 *
 * Copyright (c) 2025 Supertone Inc.
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
 * rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit
 * persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of the
 * Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
 * WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
 * COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
 * OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
 */

export function preprocessText(text, lang) {
  text = text.normalize('NFKD');
  text = text.replace(/[\u{1F600}-\u{1F64F}\u{1F300}-\u{1F5FF}\u{1F680}-\u{1F6FF}\u{1F700}-\u{1F77F}\u{1F780}-\u{1F7FF}\u{1F800}-\u{1F8FF}\u{1F900}-\u{1F9FF}\u{1FA00}-\u{1FA6F}\u{1FA70}-\u{1FAFF}\u{2600}-\u{26FF}\u{2700}-\u{27BF}\u{1F1E6}-\u{1F1FF}]+/gu, '');
  const replacements = {
    '–': '-', '‑': '-', '—': '-', '¯': ' ', '_': ' ', '\u201C': '"', '\u201D': '"', '\u2018': "'", '\u2019': "'",
    '´': "'", '`': "'", '[': ' ', ']': ' ', '|': ' ', '/': ' ', '#': ' ', '→': ' ', '←': ' ',
  };
  for (const [k, v] of Object.entries(replacements)) text = text.replaceAll(k, v);
  text = text.replace(/[♥☆♡©\\]/g, '');
  for (const [k, v] of Object.entries({ '@': ' at ', 'e.g.,': 'for example, ', 'i.e.,': 'that is, ' })) {
    text = text.replaceAll(k, v);
  }
  text = text.replace(/ ([,.!?;:'])/g, '$1');
  text = text.replace(/(["'`])\1+/g, '$1');
  text = text.replace(/\s+/g, ' ').trim();
  if (!/[.!?;:,'\"')\]}…。」』】〉》›»]$/.test(text)) text += '.';
  return `<${lang}>${text}</${lang}>`;
}

export function textToIds(indexer, text, lang) {
  const processed = preprocessText(text, lang);
  const ids = [];
  for (let j = 0; j < processed.length; j++) {
    const codePoint = processed.codePointAt(j);
    ids.push(codePoint < indexer.length ? indexer[codePoint] : -1);
  }
  return ids;
}

export function styleFromJson(ort, json) {
  const tensor = (s) => new ort.Tensor('float32', Float32Array.from(s.data.flat(Infinity)), [1, s.dims[1], s.dims[2]]);
  return { ttl: tensor(json.style_ttl), dp: tensor(json.style_dp) };
}

function noise(length) {                       // Box-Muller, as in the example
  const out = new Float32Array(length);
  for (let i = 0; i < length; i++) {
    const u1 = Math.max(0.0001, Math.random());
    out[i] = Math.sqrt(-2.0 * Math.log(u1)) * Math.cos(2.0 * Math.PI * Math.random());
  }
  return out;
}

/* sessions: {dp, textEnc, vectorEst, vocoder}. -> {wav: Float32Array, sampleRate, seconds} */
export async function synthesize(ort, sessions, cfgs, indexer, style, text, lang, totalStep, speed) {
  const ids = textToIds(indexer, text, lang);
  const textIds = new ort.Tensor('int64', BigInt64Array.from(ids, (x) => BigInt(x)), [1, ids.length]);
  const textMask = new ort.Tensor('float32', new Float32Array(ids.length).fill(1), [1, 1, ids.length]);

  const predicted = await sessions.dp.run({ text_ids: textIds, style_dp: style.dp, text_mask: textMask });
  const seconds = predicted.duration.data[0] / speed;
  const encoded = await sessions.textEnc.run({ text_ids: textIds, style_ttl: style.ttl, text_mask: textMask });

  const sampleRate = cfgs.ae.sample_rate;
  const chunkSize = cfgs.ae.base_chunk_size * cfgs.ttl.chunk_compress_factor;
  const latentDim = cfgs.ttl.latent_dim * cfgs.ttl.chunk_compress_factor;
  const latentLen = Math.floor((Math.floor(seconds * sampleRate) + chunkSize - 1) / chunkSize);
  const shape = [1, latentDim, latentLen];
  const latentMask = new ort.Tensor('float32', new Float32Array(latentLen).fill(1), [1, 1, latentLen]);
  const total = new ort.Tensor('float32', Float32Array.of(totalStep), [1]);

  let xt = noise(latentDim * latentLen);
  for (let step = 0; step < totalStep; step++) {
    const out = await sessions.vectorEst.run({
      noisy_latent: new ort.Tensor('float32', xt, shape),
      text_emb: encoded.text_emb,
      style_ttl: style.ttl,
      latent_mask: latentMask,
      text_mask: textMask,
      current_step: new ort.Tensor('float32', Float32Array.of(step), [1]),
      total_step: total,
    });
    xt = Float32Array.from(out.denoised_latent.data);
  }
  const vocoded = await sessions.vocoder.run({ latent: new ort.Tensor('float32', xt, shape) });
  const wav = vocoded.wav_tts.data.slice(0, Math.floor(sampleRate * seconds));
  return { wav, sampleRate, seconds };
}

export function writeWav(samples, sampleRate) {          // 16-bit mono
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const text = (offset, s) => { for (let i = 0; i < s.length; i++) view.setUint8(offset + i, s.charCodeAt(i)); };
  text(0, 'RIFF'); view.setUint32(4, 36 + samples.length * 2, true); text(8, 'WAVE'); text(12, 'fmt ');
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true); view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  text(36, 'data'); view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    view.setInt16(44 + i * 2, Math.floor(Math.max(-1, Math.min(1, samples[i])) * 32767), true);
  }
  return buffer;
}
