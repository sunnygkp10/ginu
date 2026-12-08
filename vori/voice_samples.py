"""Voice previews for Settings > Voice: a rotated line, rendered once, cached.

The page plays the clip itself (an audio element, so pause/resume/position are
native and the preview works from a phone too), and Kokoro makes the whole
clip at once — so this returns finished WAV bytes with the exact duration.
Clips live on disk under cache/voice-samples, so a repeat — even after a
restart — is a file read, not a synthesis.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import threading
import wave

import numpy as np

from .config import CFG
from .storage import paths
from .voice_sample_lines import DEFAULT_LINES, LINES

KEEP_PER_VOICE = 8      # clips on disk per voice; the oldest go first
_lock = threading.Lock()
_next: dict[str, int] = {}


def lines_for(voice: str) -> list[str]:
    return list(LINES.get(voice) or DEFAULT_LINES)


def next_line(voice: str) -> str:
    """The next line for this voice, round-robin: never the same twice running
    (unless the voice has only one)."""
    lines = lines_for(voice)
    with _lock:
        i = _next.get(voice, 0) % len(lines)
        _next[voice] = i + 1
    return lines[i]


def to_wav(audio: np.ndarray, rate: int) -> bytes:
    pcm = (np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def _identity(mouth) -> str:
    """What the audio depends on besides the text: the TTS backend and model
    file, the speed, the pronunciation vocabulary and the loudness pass. A
    change to any of them is a different key, so a stale clip is never replayed."""
    from .audio_dsp import NORMALIZE_VERSION
    from .extensions import vocab_outbound
    tts = getattr(mouth, "_tts", None)
    model = getattr(tts, "_path", None)
    try:
        stat = os.stat(model) if model else None
        model_id = f"{os.path.basename(str(model))}:{stat.st_size}:{int(stat.st_mtime)}" if stat else ""
    except OSError:
        model_id = str(model or "")
    return (f"{getattr(tts, 'id', '')}|{CFG.TTS_BACKEND}|{model_id}|{CFG.SPEECH_SPEED}"
            f"|{vocab_outbound.revision()}|n{NORMALIZE_VERSION}")


def _path(mouth, voice: str, text: str):
    key = hashlib.sha1(f"{voice}|{text}|{_identity(mouth)}".encode()).hexdigest()[:16]
    return paths.cache("voice-samples") / voice / f"{key}.wav"


def _read(path) -> dict | None:
    """A cached clip, or None if it is missing or unreadable (the caller then
    regenerates; a damaged file is never an error the user sees)."""
    try:
        raw = path.read_bytes()
        with wave.open(io.BytesIO(raw)) as w:
            frames, rate = w.getnframes(), w.getframerate()
        if not frames or not rate:
            return None
        return {"duration": round(frames / rate, 3),
                "wav_b64": base64.b64encode(raw).decode("ascii")}
    except (OSError, EOFError, wave.Error):
        return None


def _prune(directory) -> None:
    try:
        files = sorted(directory.glob("*.wav"), key=lambda f: f.stat().st_mtime, reverse=True)
        for old in files[KEEP_PER_VOICE:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


def clip(mouth, voice: str, text: str | None = None) -> dict | None:
    """{line, duration, wav_b64} for a voice, or None when the voice is not
    loaded or synthesis produced nothing. Generated once per (voice, line,
    model identity), kept on disk, replayed from there after a restart."""
    text = text or next_line(voice)
    path = _path(mouth, voice, text)
    hit = _read(path)
    if hit is not None:
        return {"line": text, **hit}
    audio = mouth.render_sample(text, voice)
    if audio is None or not len(audio):
        return None
    wav = to_wav(audio, CFG.TTS_SAMPLE_RATE)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(wav)
        os.replace(tmp, path)
        _prune(path.parent)
    except OSError:
        pass    # cache trouble costs the next play a regeneration, nothing more
    return {"line": text, "duration": round(len(audio) / CFG.TTS_SAMPLE_RATE, 3),
            "wav_b64": base64.b64encode(wav).decode("ascii")}
