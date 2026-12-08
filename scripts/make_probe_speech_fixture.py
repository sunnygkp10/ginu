#!/usr/bin/env python3
"""Generate `vori/inference/fixtures/probe-speech.wav`, the accelerator
probe's answer-check clip. Windows GPU build tasks W08, decision D2.

The warm-up fixture (`warmup-3s.wav`) is tones, and Whisper's output on tones
is not stable enough to pin (F3). This clip is real (synthesised) speech:
Kokoro says `SENTENCE` on the CPU, scipy resamples 24 kHz to 16 kHz, and the
standard library writes 16-bit mono PCM. Synthetic speech raises no privacy
question, and the words are known in advance.

The words are pinned in `budget.PROBE_SPEECH_WORDS` only after Whisper
transcribes this clip to them. Pass `--check` to transcribe the committed
file with every Whisper engine available on this machine and print what each
heard.

Run on the Mac:  python scripts/make_probe_speech_fixture.py [--check]
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SENTENCE = "Checking the graphics card now."
VOICE = "af_heart"
OUT = ROOT / "vori" / "inference" / "fixtures" / "probe-speech.wav"


def synthesise():
    import numpy as np
    import torch
    from kokoro import KPipeline
    from scipy.signal import resample_poly

    torch.manual_seed(0)
    pipe = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M", device="cpu")
    parts = [np.asarray(r.audio, dtype=np.float32)
             for r in pipe(SENTENCE, voice=VOICE, speed=1.0)]
    audio24 = np.concatenate(parts)
    audio16 = resample_poly(audio24, 2, 3).astype(np.float32)
    peak = float(np.max(np.abs(audio16))) or 1.0
    audio16 = audio16 / peak * 0.7
    pcm = np.clip(np.round(audio16 * 32767), -32768, 32767).astype("<i2")
    return pcm.tobytes()


def write(pcm: bytes, path: Path = OUT) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16_000)
        w.writeframes(pcm)


def check() -> int:
    from vori.inference import budget

    audio, sr = budget.load_fixture_audio(budget.PROBE_SPEECH_PATH)
    print(f"{OUT.name}: {len(audio) / sr:.2f} s at {sr} Hz, "
          f"sha256 {hashlib.sha256(OUT.read_bytes()).hexdigest()[:16]}…")
    heard = {}
    try:
        import mlx_whisper
        heard["mlx-whisper turbo"] = mlx_whisper.transcribe(
            audio, path_or_hf_repo="mlx-community/whisper-large-v3-turbo",
            language="en", temperature=0.0,
            condition_on_previous_text=False)["text"]
    except Exception as e:                                  # noqa: BLE001
        print(f"  mlx-whisper turbo: not run ({e!r})")
    try:
        from transformers import WhisperForConditionalGeneration, WhisperProcessor
        proc = WhisperProcessor.from_pretrained("openai/whisper-small.en")
        model = WhisperForConditionalGeneration.from_pretrained(
            "openai/whisper-small.en")
        feats = proc(audio, sampling_rate=16_000, return_tensors="pt").input_features
        ids = model.generate(feats, num_beams=1, do_sample=False)
        heard["transformers small.en"] = proc.batch_decode(
            ids, skip_special_tokens=True)[0]
    except Exception as e:                                  # noqa: BLE001
        print(f"  transformers small.en: not run ({e!r})")
    try:
        from faster_whisper import WhisperModel
        m = WhisperModel("dropbox-dash/faster-whisper-large-v3-turbo",
                         device="cpu", compute_type="int8")
        segs, _ = m.transcribe(audio, language="en", beam_size=1,
                               temperature=0.0, condition_on_previous_text=False)
        heard["ct2 turbo"] = " ".join(s.text for s in segs)
    except Exception as e:                                  # noqa: BLE001
        print(f"  ct2 turbo: not run ({e!r})")
    ok = True
    for engine, text in heard.items():
        edits = budget.probe_speech_edits(text)
        print(f"  {engine}: {text.strip()!r} — {edits} word edit(s)")
        ok = ok and edits <= 1
    return 0 if ok and heard else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true",
                    help="transcribe the committed clip, write nothing")
    a = ap.parse_args()
    if a.check:
        return check()
    write(synthesise())
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
    return check()


if __name__ == "__main__":
    sys.exit(main())
