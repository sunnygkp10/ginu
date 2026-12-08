"""Speaker embeddings — Resemblyzer's pretrained GE2E encoder, torch CPU.

T1.3, design §1.1's inventory row `owner._load_encoder`, `embed`
(`owner.py:120-200`) and §2.6. Everything below is that code, moved: the
module-level encoder behind its double-checked lock,
`normalize_volume(x, -30, increase_only=True)`, `embed_utterance`, and the
three abstentions that make `None` mean "no opinion" rather than "reject".
`owner.py` keeps `similarity`, `OwnerPrint`, `warm()` and every caller; what
it lost is the paragraph that names the library.

`owner.py`'s docstring is the long-form reasoning for why this model and
not a cepstral summary, and it stays there — it is about the *problem*,
not about the runtime. What belongs here is one wrinkle it also records:
`resemblyzer` imports `webrtcvad` unconditionally, and `webrtcvad`'s own
import line calls `pkg_resources.get_distribution(...)` purely to read a
version string, which recent setuptools no longer ships.

**T4.3 vendors the GE2E encoder class instead of papering over that
import** — `_resemblyzer_encoder.py`, a sibling module, carries a trimmed
copy of `resemblyzer.voice_encoder.VoiceEncoder` and the one function of
`resemblyzer.audio` this backend actually calls, `normalize_volume`. Read
that module's docstring for the reasoning; the short version is that this
is the **only place in the whole design where a library is copied rather
than called**, and the reason is a dead 2017 dependency with no py3.12
Windows wheel, not preference. `resemblyzer` itself is never imported by
this module or anything downstream of it any more — the `pkg_resources`
shim that used to stand in for `webrtcvad`'s one broken call is gone,
because nothing here reaches `webrtcvad` at all now. Nothing here ever
used `webrtcvad`'s *output* either: the audio arrives already gated by
Silero and already at 16 kHz, so the resampling and silence-trimming
upstream's `preprocess_wav` exists for were both unneeded before this task
and stay unneeded now — only `VoiceEncoder` and `normalize_volume` are
vendored.

The *weights* are a separate question from the *code*. `pretrained.pt`
(17 MB) still ships inside the installed `resemblyzer` wheel, and this
module still loads it from there — located with `importlib.util.find_spec`,
which resolves the package's on-disk path without executing a single line
of its Python (`_locate_weights` below). `webrtcvad` is not this design's
dependency; `resemblyzer` is, and `webrtcvad` only rides along as its
transitive one. Dropping `resemblyzer` from the requirements files (and
`webrtcvad` with it) needs the weights to come from somewhere else — see
T4.3's row in the project task list for why that half is not done here.

Budget: `roles.BUDGETS["fingerprint"]` — 150 ms per embed (measured
18–140 ms on this Mac, `ears.py:2002`).
"""
from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from ...config import CFG
from .. import roles
from . import _resemblyzer_encoder

if TYPE_CHECKING:
    import numpy as np

id = "resemblyzer"
role = roles.FINGERPRINT

#: Below this there isn't enough audio for a stable embed.
#: `owner.py:_MIN_SECONDS`, moved with the guard that reads it.
_MIN_SECONDS = 0.2


def _locate_weights() -> Path | None:
    """Where `pretrained.pt` lives inside the installed `resemblyzer`
    wheel, found without importing `resemblyzer` — `find_spec` resolves the
    package's on-disk location through the path finder alone, so this never
    runs `resemblyzer/__init__.py` (and therefore never reaches its
    `webrtcvad` import). Returns None if the package isn't installed or the
    file isn't where the wheel puts it, either of which `available()` below
    already reports as a broken install rather than trying and catching
    here too.
    """
    spec = importlib.util.find_spec("resemblyzer")
    if spec is None or not spec.submodule_search_locations:
        return None
    weights = Path(list(spec.submodule_search_locations)[0]) / "pretrained.pt"
    return weights if weights.exists() else None


def available(hardware: roles.Hardware) -> roles.Availability:
    """Can the vendored encoder load here.

    Checked by locating files, not by importing anything: `find_spec` for
    `resemblyzer` (for the weights) and for `torch` (the one runtime
    `_resemblyzer_encoder` needs) never drags a runtime into a process
    that then selects something else (`backends/__init__`).

    `librosa` is deliberately not checked here any more (T-winarm64/B4):
    `_resemblyzer_encoder._wav_to_mel_spectrogram` reimplements the one
    thing it used librosa for (an STFT + mel filterbank) with scipy
    instead, so librosa is no longer a real requirement of this backend —
    checking for it would report unavailable on a target that can run it
    fine (win_arm64 has no llvmlite wheel, so no librosa install, but
    scipy and torch both ship native wheels there).
    """
    if _locate_weights() is None:
        return roles.Availability.no(
            "resemblyzer is not installed, or its pretrained.pt is missing",
            hint="it is a declared dependency; a runtime missing it is a "
                 "broken install rather than a machine that cannot tell "
                 "voices apart")
    if importlib.util.find_spec("torch") is None:
        return roles.Availability.no("torch is not installed")
    return roles.Availability.yes()


def build() -> "ResemblyzerFingerprint":
    return ResemblyzerFingerprint()


class ResemblyzerFingerprint:
    """The GE2E encoder, loaded once on first embed and kept resident."""

    id = "resemblyzer"
    device = "cpu"

    def __init__(self) -> None:
        self._encoder = None
        self._failed = False
        self._lock = threading.Lock()

    def _load(self):
        """The Resemblyzer voice encoder, loaded once and reused.

        Failing to load — no torch, a broken install, an incompatible
        resemblyzer release — degrades to "nothing can be embedded" rather
        than crashing the session. `embed()` then always returns None,
        `Session._check_owner` already treats that as abstain, and the rest
        of the session runs exactly as it would with OWNER_VERIFY off. A
        voice session that can't answer "is this the owner" is still better
        than one that can't start at all.
        """
        if self._encoder is not None or self._failed:
            return self._encoder
        with self._lock:
            if self._encoder is not None or self._failed:
                return self._encoder
            try:
                weights = _locate_weights()
                if weights is None:
                    raise FileNotFoundError("resemblyzer pretrained.pt not found")
                self._encoder = _resemblyzer_encoder.load_encoder(
                    weights, device="cpu", verbose=False)
            except Exception:
                self._failed = True
                return None
        return self._encoder

    def embed(self, audio: "np.ndarray", sr: int) -> "np.ndarray | None":
        """A 256-d speaker embedding, L2-normalised, or None if it can't be
        trusted.

        None covers everything that makes an embedding meaningless rather
        than merely different: too little audio, a model that failed to
        load, or a sample rate this pipeline never actually produces. Every
        caller treats None as "abstain" — never as "reject" — because a
        verdict drawn from too little signal is exactly how a real turn gets
        thrown away.
        """
        import numpy as np

        if audio is None:
            return None
        x = np.asarray(audio, dtype=np.float32).reshape(-1)
        if sr != CFG.SAMPLE_RATE or len(x) < int(sr * _MIN_SECONDS):
            return None

        encoder = self._load()
        if encoder is None:
            return None

        try:
            # The same volume normalisation `preprocess_wav` applies — the
            # model was trained on utterances brought to a common loudness,
            # and mic gain otherwise varies with distance and hardware in a
            # way that has nothing to do with who is speaking.
            # `increase_only` so a loud utterance isn't quietened into the
            # noise floor.
            wav = _resemblyzer_encoder.normalize_volume(
                x, -30, increase_only=True)
            vec = encoder.embed_utterance(wav)
        except Exception:
            return None

        norm = float(np.linalg.norm(vec))
        if norm <= 0 or not np.isfinite(norm):
            return None
        return (vec / norm).astype(np.float32)

    def embed_windows(self, audio: "np.ndarray", sr: int):
        """Per-window embeddings: [(start_sample, stop_sample, unit vector)],
        or None when the clip can't be trusted (same abstentions as `embed`).

        `embed` is the L2-normed *mean* of these same ~1.6 s partials
        (GE2E `embed_utterance`, rate 1.3/s, so ~50% overlap) — which is
        why a second voice inside one clip is blended, not seen. This hands
        the partials back instead of averaging them, from one forward pass.
        """
        import numpy as np

        if audio is None:
            return None
        x = np.asarray(audio, dtype=np.float32).reshape(-1)
        if sr != CFG.SAMPLE_RATE or len(x) < int(sr * _MIN_SECONDS):
            return None
        encoder = self._load()
        if encoder is None:
            return None
        try:
            wav = _resemblyzer_encoder.normalize_volume(
                x, -30, increase_only=True)
            spans, parts = encoder.embed_partials(wav)
        except Exception:
            return None
        if not np.all(np.isfinite(parts)):
            return None
        return [(a, b, parts[i].astype(np.float32))
                for i, (a, b) in enumerate(spans)]
