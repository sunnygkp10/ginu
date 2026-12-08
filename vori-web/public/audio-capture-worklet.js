// vori's capture worklet (browser-audio design.md §1.4/§2.2, Step 2).
//
// A REAL FILE, not a blob: URL (design.md F10) — the shell's CSP is
// script-src 'self' and does not admit blob:, and this is loaded by
// AudioContext.audioWorklet.addModule('/audio-capture-worklet.js'), same
// origin, no CSP change needed. Self-contained on purpose: the
// AudioWorkletGlobalScope this runs in is a separate JS realm from the
// page's module graph, so this stays a classic script with no imports.
//
// Accumulates whatever render quanta the engine hands `process()` (128
// samples is typical, §1.4) until it holds 32 ms at the context's own
// sample rate, decimates to 16 kHz — grouped-mean when the ratio is
// integral (the common 48 kHz case, matching remote/audio.py:211-213's
// 3:1 boxcar), linear interpolation otherwise (a 44.1 kHz context, matching
// remote/audio.py:214-217) — and posts exactly one Float32Array of
// `TARGET_FRAME_SAMPLES` to the main thread, which stamps the wire header
// and sends it. The decimation lives here, not in the main thread, so the
// main thread's only job is the socket.

const TARGET_RATE = 16000;
const CHUNK_MS = 32; // CFG.VAD_FRAME (512) / CFG.SAMPLE_RATE (16000)
const TARGET_FRAME_SAMPLES = Math.round((TARGET_RATE * CHUNK_MS) / 1000); // 512

function decimate(chunk, srcRate, dstLen) {
  if (srcRate === TARGET_RATE) {
    // Same rate: still cut to exactly dstLen — the chunk was already sized
    // for it by the caller.
    return chunk.slice(0, dstLen);
  }
  if (srcRate % TARGET_RATE === 0) {
    const factor = srcRate / TARGET_RATE;
    const out = new Float32Array(dstLen);
    for (let i = 0; i < dstLen; i++) {
      let sum = 0;
      const base = i * factor;
      for (let j = 0; j < factor; j++) sum += chunk[base + j] || 0;
      out[i] = sum / factor;
    }
    return out;
  }
  const out = new Float32Array(dstLen);
  const ratio = chunk.length / dstLen;
  for (let i = 0; i < dstLen; i++) {
    const srcIdx = i * ratio;
    const i0 = Math.floor(srcIdx);
    const frac = srcIdx - i0;
    const s0 = chunk[i0] || 0;
    const s1 = chunk[Math.min(i0 + 1, chunk.length - 1)] || 0;
    out[i] = s0 + (s1 - s0) * frac;
  }
  return out;
}

class VoriCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._buf = new Float32Array(0);
  }

  process(inputs) {
    const input = inputs[0];
    const channel = input && input[0];
    if (!channel || channel.length === 0) return true;

    const merged = new Float32Array(this._buf.length + channel.length);
    merged.set(this._buf);
    merged.set(channel, this._buf.length);
    this._buf = merged;

    const srcRate = sampleRate; // AudioWorkletGlobalScope global
    const samplesNeeded = Math.round((srcRate * CHUNK_MS) / 1000);

    while (this._buf.length >= samplesNeeded) {
      const chunk = this._buf.subarray(0, samplesNeeded);
      const frame = decimate(chunk, srcRate, TARGET_FRAME_SAMPLES);
      this.port.postMessage(frame, [frame.buffer]);
      this._buf = this._buf.slice(samplesNeeded);
    }
    return true;
  }
}

registerProcessor('vori-capture', VoriCaptureProcessor);
