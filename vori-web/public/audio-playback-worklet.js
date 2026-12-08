// vori's playback worklet (browser-audio design.md §1.3/§1.4/§2.2, Step 3).
//
// A REAL FILE, not a blob: URL (design.md F10) — same reason as
// audio-capture-worklet.js: the shell's CSP is script-src 'self'. Loaded by
// AudioContext.audioWorklet.addModule('/audio-playback-worklet.js').
//
// A fixed ring at CFG.TTS_SAMPLE_RATE (24 kHz), sized for a whole sentence
// (30 s, ~2.9 MB as Float32Array — design.md §1.4: the AEC leg hands a
// whole sentence to play() in one call and sleeps for its duration,
// mouth.py:1050-1077). Speech and probe frames (kind 0x02/0x03 — the
// worklet treats them identically, design.md §4.3) arrive from the main
// thread as {type:'frame', epoch, seq, samples} messages already decoded
// to Float32Array; a {type:'flush', epoch} message is design.md §1.3's cut:
// the ring resets and any frame whose epoch is below the new one, arriving
// before or after, is discarded rather than queued.
//
// process() runs once per render quantum at the AudioContext's own rate.
// The ring holds 24 kHz samples; output is produced by walking a
// fractional read position through it at ratio = 24000 / sampleRate and
// linearly interpolating between neighbours — exact enough for
// already-band-limited Kokoro output at the common 2:1 (48 kHz context)
// ratio, and the same general fallback for a non-multiple context rate
// like 44.1 kHz (mirrors remote/audio.py:20-22 and :214-217, the Python
// side's own upsample). Playback only starts once 20 ms (480 samples @
// 24 kHz) is buffered, so the very first render quanta after a flush (or
// after a prior item drained) don't stutter through a near-empty ring;
// running the ring dry while primed is an underrun — zeros out, counted
// once, and the ring drops back to buffering so the next item (or the
// rest of a stalled one) re-primes the same way rather than chattering
// zeros sample by sample through a whole gap.
//
// A {kind:'consumed', epoch, seq, samples, underruns} report goes back to
// the main thread every ~100 ms, from this worklet's own sample count —
// design.md §1.3's "free upgrade" for playback_position, logged session-side
// and not (yet) wired into Mouth's own wall-clock timing.

const SOURCE_RATE = 24000;
const RING_SECONDS = 30;
const RING_SAMPLES = SOURCE_RATE * RING_SECONDS;
const PRIME_SAMPLES = Math.round(SOURCE_RATE * 0.02); // 20 ms
const REPORT_MS = 100;

class VoriPlaybackProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._ring = new Float32Array(RING_SAMPLES);
    this._writePos = 0;      // total 24 kHz samples ever written, monotonic
    this._readPos = 0;       // fractional 24 kHz read position, monotonic
    this._primed = false;
    this._epoch = 0;
    this._lastSeq = 0;
    this._consumed = 0;      // context-rate samples produced this epoch
    this._underruns = 0;     // this epoch
    this._samplesSinceReport = 0;
    this._reportEvery = Math.max(1, Math.round((REPORT_MS / 1000) * sampleRate));

    this.port.onmessage = (e) => this._onMessage(e.data);
  }

  _onMessage(msg) {
    if (!msg) return;
    if (msg.type === 'frame') {
      if (msg.epoch < this._epoch) return; // stale — flushed away already
      const samples = msg.samples;
      for (let i = 0; i < samples.length; i++) {
        this._ring[this._writePos % RING_SAMPLES] = samples[i];
        this._writePos++;
      }
      this._lastSeq = msg.seq;
    } else if (msg.type === 'flush') {
      this._epoch = msg.epoch;
      this._writePos = 0;
      this._readPos = 0;
      this._primed = false;
      this._consumed = 0;
      this._underruns = 0;
    }
  }

  _buffered() {
    return this._writePos - Math.floor(this._readPos);
  }

  process(_inputs, outputs) {
    const output = outputs[0];
    const n = output[0].length;
    const ratio = SOURCE_RATE / sampleRate;

    if (!this._primed && this._buffered() >= PRIME_SAMPLES) {
      this._primed = true;
    }

    for (let i = 0; i < n; i++) {
      let sample = 0;
      if (this._primed) {
        const i0 = Math.floor(this._readPos);
        if (i0 + 1 <= this._writePos) {
          const frac = this._readPos - i0;
          const s0 = this._ring[i0 % RING_SAMPLES];
          const s1 = this._ring[(i0 + 1) % RING_SAMPLES];
          sample = s0 + (s1 - s0) * frac;
          this._readPos += ratio;
        } else {
          // The ring caught up to what's been written: either the item
          // just ended (the ordinary case — mouth.py pauses between
          // sentences with nothing queued) or a real stall. Either way,
          // count it once and drop back to the buffering state rather
          // than chattering zeros sample by sample for a whole silent gap
          // — the next item reprimes at PRIME_SAMPLES exactly as the first
          // one did.
          this._underruns++;
          this._primed = false;
        }
      }
      for (let ch = 0; ch < output.length; ch++) output[ch][i] = sample;
    }

    this._consumed += n;
    this._samplesSinceReport += n;
    if (this._samplesSinceReport >= this._reportEvery) {
      this._samplesSinceReport = 0;
      this.port.postMessage({
        kind: 'consumed',
        epoch: this._epoch,
        seq: this._lastSeq,
        samples: this._consumed,
        underruns: this._underruns,
      });
    }

    return true;
  }
}

registerProcessor('vori-playback', VoriPlaybackProcessor);
