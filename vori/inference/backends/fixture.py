"""T1.2 — Deterministic test double for all seven inference roles (§2.1–§2.6).

This backend implements all seven role protocols with predictable, repeatable
behaviour. It has no external dependencies and is safe to use in tests,
measurement scripts (T0.4), and during development. The fixture is selected via
`VORI_BACKENDS=<role>=fixture` and supports the test knobs FR-10's measurement
suite needs, especially `VORI_FIXTURE_STT_DELAY` (§2.9) to inject latency and
test the warm-up budget gate.

Each implementation:
  - Returns the same output for the same input, every time
  - Never raises, and degrades gracefully (e.g., Fingerprint.embed abstains)
  - Honors its role's contract exactly (sample rates, tensor shapes, ranges)
  - Respects the environment variables in its own section below

To use as the STT backend:
    VORI_BACKENDS=stt=fixture python -c "from vori.ears import Ears; ..."

To test budget overages:
    VORI_FIXTURE_STT_DELAY=2.5 python scripts/measure_reference.py
"""
from __future__ import annotations

import os
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING

from vori.config import CFG
from vori.inference import roles

if TYPE_CHECKING:
    import numpy as np

# Module contract for T1.4's selector
id = "fixture"


# ---------------------------------------------------------------------------
# Test knobs (FR-10 — test the measurement suite)
# ---------------------------------------------------------------------------

def _get_delay(name: str) -> float:
    """Read a delay value from the environment at call time. This allows
    tests to change the delay after import."""
    return float(os.environ.get(name, "0.0"))


# ---------------------------------------------------------------------------
# Availability — the fixture runs everywhere
# ---------------------------------------------------------------------------

#: All seven, not one. `roles.Implementation` is one module per role and
#: every real backend is exactly that; this module is the documented
#: exception, because one deterministic double for seven roles is one thing
#: to keep in step and seven copies of it are seven. The selector accepts a
#: tuple here on one condition — that `build()` takes the role, since a
#: module claiming several has no other way to know which one it is being
#: built for (`select._claims`).
#:
#: The selector never reads this to *choose* the fixture: it is in
#: `select.OVERRIDE_ONLY`, so only `VORI_BACKENDS=<role>=fixture` reaches
#: it. A double that says yes on every machine must never win a walk.
role = roles.ROLES

def available(hardware: roles.Hardware) -> roles.Availability:
    """The fixture backend is available on every target — this is its whole
    point (FR-2: "a machine with no addressing classifier, no GPU, no local
    weights is a supported machine")."""
    return roles.Availability.yes()


# ---------------------------------------------------------------------------
# The seven role implementations
# ---------------------------------------------------------------------------

class FixtureSpeechToText:
    """Deterministic transcription: the audio length maps to a predictable
    output so tests can assert on the content without caring about the
    length (a 10 s clip returns a different sentence than a 5 s clip, so
    timing-based tests can vary their inputs). Always says English, never
    empty."""

    id = "fixture"
    device = "cpu"
    tier = "turbo"
    contract = roles.DecodeContract(
        language="en",
        greedy=True,
        temperature=0.0,
        fallback_temperature=None,
        condition_on_previous_text=False,
        prompt_keep="tail",
        prompt_max_tokens=223,
        min_clip_s=0.2,
    )

    def transcribe(self, audio: "np.ndarray", prompt: str | None) -> str:
        """Return a deterministic transcript based on the audio length. The
        audio is float32 at 16 kHz, so its length in samples divided by 16000
        is the duration in seconds."""
        delay_s = _get_delay("VORI_FIXTURE_STT_DELAY")
        if delay_s > 0:
            time.sleep(delay_s)

        # Derive a sentence from the audio length so tests can assert on it
        # without needing actual speech recognition.
        duration_s = len(audio) / 16_000
        minutes = int(duration_s // 60)
        seconds = int(duration_s % 60)

        if minutes > 0:
            return f"Fixture transcript, {minutes} minute{'' if minutes == 1 else 's'} and {seconds} second{'' if seconds == 1 else 's'}."
        elif seconds > 0:
            return f"Fixture transcript, {seconds} second{'' if seconds == 1 else 's'}."
        else:
            return "Fixture transcript."


class FixureTextToSpeech:
    """Deterministic synthesis: yields one chunk with silence (audio zeros)
    and, if the backend declares word timing, a minimal word clock."""

    id = "fixture"
    device = "cpu"
    has_word_timing = True
    voices = (
        "af_heart",
        "af_sarah",
        "am_michael",
        "bf_emma",
        "bf_isabella",
    )

    def synthesise(
        self, text: str, voice: str, speed: float
    ) -> Iterator[roles.Synthesis]:
        """Yield one chunk of silence (the audio buffer is all zeros) with a
        minimal word clock if timing is declared. The sample rate is
        CFG.TTS_SAMPLE_RATE (24 kHz)."""
        delay_s = _get_delay("VORI_FIXTURE_TTS_DELAY")
        if delay_s > 0:
            time.sleep(delay_s)

        import numpy as np

        # Yield one chunk: 0.5 s of silence at 24 kHz
        sample_rate = CFG.TTS_SAMPLE_RATE
        samples = int(0.5 * sample_rate)
        audio = np.zeros(samples, dtype=np.float32)

        words = None
        if self.has_word_timing and text.strip():
            # One word per 0.1 s, for readability in karaoke
            words = []
            word_list = text.split()
            for i, word in enumerate(word_list):
                start_s = i * 0.1
                end_s = (i + 1) * 0.1
                if end_s > 0.5:
                    break
                words.append(roles.WordTiming(word, start_s, end_s))

        yield roles.Synthesis(audio=audio, sample_rate=sample_rate, words=words)


class FixtureVoiceActivity:
    """Deterministic voice detection: frames at even indices are speech,
    frames at odd indices are silence. Probability is 0.9 for speech, 0.1 for
    silence."""

    id = "fixture"
    device = "cpu"
    frame = 512  # must be 512, per roles.VoiceActivity

    def __init__(self) -> None:
        self._frame_count = 0

    def probability(self, frame: "np.ndarray") -> float:
        """Return 0.9 for even frame indices (speech), 0.1 for odd (silence).
        Frames must be exactly 512 samples at 16 kHz."""
        delay_s = _get_delay("VORI_FIXTURE_VAD_DELAY")
        if delay_s > 0:
            time.sleep(delay_s)

        assert len(frame) == 512, f"fixture VAD requires 512-sample frames, got {len(frame)}"
        result = 0.9 if (self._frame_count % 2) == 0 else 0.1
        self._frame_count += 1
        return result

    def reset(self) -> None:
        """Clear recurrent state (frame counter)."""
        self._frame_count = 0


class FixtureEndOfTurn:
    """Deterministic turn detection: returns 0.9 (finished) for features
    where the energy is above a threshold, 0.1 otherwise."""

    id = "fixture"
    device = "cpu"

    def p_finished(self, features: "np.ndarray") -> float:
        """Return p(finished) based on the mean energy of the features.
        Features are (1, 80, 800) float32 log-mel spectrogram."""
        delay_s = _get_delay("VORI_FIXTURE_TURN_DELAY")
        if delay_s > 0:
            time.sleep(delay_s)

        # Compute mean energy; return high confidence if above a threshold
        mean_energy = float(features.mean())
        return 0.9 if mean_energy > -20 else 0.1


class FixtureAddressing:
    """Deterministic addressing: returns a fixed reply based on the user
    message length. This is not real classification; it is a test double."""

    id = "fixture"
    device = "cpu"

    def reply(self, system: str, user: str, max_tokens: int) -> str:
        """Return a deterministic response based on the user message.
        In this fixture, shorter messages get shorter replies."""
        delay_s = _get_delay("VORI_FIXTURE_ADDRESSING_DELAY")
        if delay_s > 0:
            time.sleep(delay_s)

        if len(user) < 10:
            return "yes"
        elif len(user) < 50:
            return "I agree with that statement."
        else:
            return (
                "That is a thoughtful point. I appreciate you sharing it. "
                "Here is my considered response."
            )


class FixtureFingerprint:
    """Deterministic voice embedding: returns None to abstain on clips
    shorter than 1 second (FR-2's degrade path), or a fixed vector otherwise.
    Fingerprint.embed() returning None is **abstain**, not absence."""

    id = "fixture"
    device = "cpu"

    def embed(
        self, audio: "np.ndarray", sr: int
    ) -> "np.ndarray | None":
        """Return a fingerprint embedding (256-d, L2-normalized) or None
        to abstain. Audio is float32 at sample rate `sr`."""
        delay_s = _get_delay("VORI_FIXTURE_FINGERPRINT_DELAY")
        if delay_s > 0:
            time.sleep(delay_s)

        import numpy as np

        # Abstain on clips shorter than 1 second
        duration_s = len(audio) / sr
        if duration_s < 1.0:
            return None

        # Return a fixed embedding (256-d, normalized)
        # All ones, then normalized
        embed = np.ones(256, dtype=np.float32)
        norm = float(np.linalg.norm(embed))
        return embed / norm


class FixtureEmbedding:
    """Deterministic sentence embedding: returns a fixed 384-d vector for
    every input, L2-normalized. Status is always "ready" in this fixture."""

    id = "fixture"
    device = "cpu"
    model = "all-MiniLM-L6-v2"
    status = "ready"

    def encode(self, texts: list[str]) -> "np.ndarray":
        """Return a (len(texts), 384) array of embeddings, L2-normalized."""
        delay_s = _get_delay("VORI_FIXTURE_EMBEDDING_DELAY")
        if delay_s > 0:
            time.sleep(delay_s)

        import numpy as np

        # One fixed embedding per text (same for all)
        embeds = np.ones((len(texts), 384), dtype=np.float32)
        # Normalize each row
        norms = np.linalg.norm(embeds, axis=1, keepdims=True)
        return embeds / norms


# ---------------------------------------------------------------------------
# The Implementation contract for T1.4's selector
# ---------------------------------------------------------------------------

def build(role: str = roles.STT) -> roles.Backend:
    """Construct the fixture double for one role.

    The role is a parameter because this one module fills all seven, and
    the selector passes the role it is building for
    (`VORI_BACKENDS=tts=fixture` gives `role="tts"`). It defaults to STT so
    that a bare `fixture.build()` — a script, a REPL, a measurement run —
    still gets the one that FR-10's latency knob is about."""

    if role == roles.STT:
        return FixtureSpeechToText()
    elif role == roles.TTS:
        return FixureTextToSpeech()
    elif role == roles.VAD:
        return FixtureVoiceActivity()
    elif role == roles.TURN:
        return FixtureEndOfTurn()
    elif role == roles.ADDRESSING:
        return FixtureAddressing()
    elif role == roles.FINGERPRINT:
        return FixtureFingerprint()
    elif role == roles.EMBEDDING:
        return FixtureEmbedding()
    else:
        raise ValueError(
            f"fixture backend does not implement role {role!r}; "
            f"known roles are {', '.join(roles.ROLES)}"
        )
