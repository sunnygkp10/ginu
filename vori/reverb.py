"""How roomy did that voice sound? A distance proxy, logged before trusted.
The third-party problem's cheapest layer (turn-taking spec §5.1): the user at
their normal position reaches the mic mostly directly; a voice across the room
arrives proportionally far more reflected. A true direct-to-reverberant ratio
needs more than one microphone, but its audible fingerprint survives in one
channel: reverberation FILLS THE GAPS. Direct speech has deep valleys between
syllables — the envelope collapses and snaps back — while a roomy voice's
tail smears energy into every valley. So the proxy is envelope modulation
depth (how empty the valleys are, low percentile over high) plus crest
factor (how sharp the peaks stay), both of which fall as reverberance rises.
Deliberately OBSERVATIONAL for now: this module measures and logs, and
nothing gates on it. The spec's own instruction is to calibrate against the user's
voice at their normal position before believing anything, and the calibration
data does not exist until sessions have logged it. The `score` lands in the
turn log next to the owner-gate score for every accepted and rejected
utterance; once the two distributions separate in real recordings, the gate
gets built on the measured boundary instead of a guessed one. (Known limit,
also from the spec: someone standing next to the user defeats distance entirely —
this layer only ever catches the common case.)
"""
from __future__ import annotations

import numpy as np

_HOP_MS = 10.0


def roominess(audio: np.ndarray, sample_rate: int = 16_000) -> float | None:
    """0.0 = bone dry (deep inter-syllable valleys) → 1.0 = washed out.

    None when the clip is too short to carry syllable structure at all —
    under ~0.4 s there are no valleys to measure, and a number invented from
    that would be exactly the kind of confident nonsense this layer exists
    to keep out of the pipeline.
    """
    if audio is None or len(audio) < int(0.4 * sample_rate):
        return None
    a = audio.astype(np.float32)
    hop = max(1, int(sample_rate * _HOP_MS / 1000))
    n = len(a) // hop
    if n < 20:
        return None
    env = np.sqrt(np.mean(
        a[: n * hop].reshape(n, hop) ** 2, axis=1))
    peak = float(np.percentile(env, 95))
    if peak <= 1e-8:
        return None
    # The valleys, taken above the true minimum so a stray zeroed frame
    # can't fake a dry room, and normalised by the peaks so the measure is
    # about SHAPE — level already has its own gate.
    valley = float(np.percentile(env, 15))
    fill = valley / peak                       # 0 dry … →1 smeared
    crest = peak / (float(np.mean(env)) + 1e-8)
    # Crest of clean close speech sits well above 2; reverb drags it toward
    # 1. Folded in at half weight — it corroborates fill rather than
    # doubling it, the same one-signal-decides rule rhythm.py follows.
    crest_term = float(np.clip((2.5 - crest) / 1.5, 0.0, 1.0))
    return float(np.clip(0.7 * fill / 0.6 + 0.3 * crest_term, 0.0, 1.0))
