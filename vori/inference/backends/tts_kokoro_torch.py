"""Text to speech — Kokoro-82M on torch, pinned to the CPU.

T1.3, design §1.1's inventory rows `Mouth.load()` (`mouth.py:163-182`) and
`Mouth._synth` (`:879-1001`), and §2.2. What moved is the pipeline
construction and the loop that pulls audio and tokens out of it. What
stayed in `mouth.py` is everything that is about the *sentence* rather than
the model: the vocabulary respelling, the cue walk that turns word timings
into character offsets, the chunk offset accumulation, the epochs, the
queues and the three threads.

**`device="cpu"`, explicitly (FR-2, §2.2).** Kokoro 0.9.4 takes the
parameter and, given none, decides for itself — which on this machine
happens to land on the CPU today and is not a promise. FR-2 is a promise,
the report prints `device` as the evidence for it, and MPS on the Mac is a
knowingly-unpulled lever (§13). On Windows and Linux this is `"cuda"` when
the accelerated component is present; that target's row is not in this
build.

The word clock is the reason this role has a `Synthesis` record rather than
a bare array. Kokoro's pipeline yields the tokens it used alongside the
audio, with `start_ts`/`end_ts` already filled in by
`KPipeline.join_timestamps` from the model's own duration predictor — real
timings, not an estimate from word length, and the karaoke highlight is
built out of nothing else. `WordTiming` carries them **chunk-relative and
raw**: `end_s` stays exactly what the model said, including `None` and
including `0.0`, because `mouth.py` falls back to the start for both
(`token.end_ts or start`) and a backend that helpfully filled the gap in
would change which words crawl and which light whole.

`has_word_timing` is `True` and is a claim about the implementation, not
about a sentence: a chunk whose tokens all normalised past recognition
yields `words=[]`, which is a different fact from `words=None` ("this
backend has no clock at all") and `mouth.py` reads them differently.
Budget: `roles.BUDGETS["tts"]` — 1.2 s to the first chunk (Mac p90 1.16 s, row 9).
"""
from __future__ import annotations

import importlib.util
import sys
import threading
import types
from typing import TYPE_CHECKING, Iterator

from ...config import CFG
from .. import roles
from . import _kokoro_lexicon

if TYPE_CHECKING:
    import numpy as np

id = "kokoro_torch"
role = roles.TTS

#: The published repo this pipeline loads. Passing it explicitly suppresses
#: kokoro's own "defaulting to" warning; it is the same repo it would have
#: chosen anyway. Moved verbatim from `mouth.py:176-179`.
REPO = "hexgrad/Kokoro-82M"


class _NoEspeak(RuntimeError):
    """Raised by the stub backend below — never by real espeak-ng."""


def _stub_espeak_if_absent() -> None:
    """Let `kokoro` import on a licence-clean tree that never installs
    phonemizer-fork/espeakng-loader (`build/licence-exceptions.toml`,
    `refused."espeakng-loader"` / `refused."phonemizer-fork"`).
    `kokoro/pipeline.py:5` does `from misaki import en, espeak`
    unconditionally — not lazily inside the English branch — and
    `misaki/espeak.py:1-10` imports `phonemizer` and `espeakng_loader` and
    calls `EspeakWrapper.set_library(...)` at *module import time*. On a
    tree missing those two GPL packages that whole chain raises
    `ModuleNotFoundError` before `KPipeline` can even be constructed
    (proven against a real `scripts/runtime_tree.py` build,
    `build/licence-exceptions.toml`'s `refused."phonemizer-fork"` CORRECTION note).

    This installs no-op stand-ins for exactly the two module-scope calls
    misaki's import makes, so that import succeeds. It does not make
    espeak-ng work: `EspeakBackend(...)` — the only thing that would
    actually need the C library — still raises. `kokoro/pipeline.py:106-112`
    already wraps that construction in a `try/except Exception` for
    English and turns it into `fallback = None`, logging "EspeakFallback
    not Enabled: OOD words will be skipped" — the same honest degrade the
    licence note already promises for Linux. Non-English `lang_code`s
    (`kokoro/pipeline.py:131-134`) are NOT wrapped in that try/except and
    would raise on construction; `CFG.KOKORO_LANG` is `'a'`/`'b'` only, so
    that path is untouched here.

    A no-op, not a silent no-op: `available()` still calls `find_spec` and
    would say yes regardless, but from here on out `_load()` genuinely
    constructs a pipeline rather than crashing on it, so `available()`'s
    answer stops being a lie on a licence-clean tree.
    """
    if "phonemizer" in sys.modules:
        # Already imported, or already stubbed by an earlier call. Asking
        # find_spec about a stub raises ValueError (its __spec__ is None),
        # so a second Kokoro build in one process lost its voice (Surface).
        return
    if importlib.util.find_spec("phonemizer") is not None:
        return  # the real package is installed; nothing to stand in for

    class _EspeakWrapper:
        @classmethod
        def set_library(cls, path):
            pass

        @classmethod
        def set_data_path(cls, path):
            pass

    class _EspeakBackend:
        def __init__(self, *a, **k):
            raise _NoEspeak(
                "espeak-ng is a licence-refused GPL dependency and is not "
                "installed on this tree (build/licence-exceptions.toml)")

    wrapper_mod = types.ModuleType("phonemizer.backend.espeak.wrapper")
    wrapper_mod.EspeakWrapper = _EspeakWrapper
    espeak_mod = types.ModuleType("phonemizer.backend.espeak")
    espeak_mod.wrapper = wrapper_mod
    backend_mod = types.ModuleType("phonemizer.backend")
    backend_mod.espeak = espeak_mod
    backend_mod.EspeakBackend = _EspeakBackend
    phonemizer_mod = types.ModuleType("phonemizer")
    phonemizer_mod.backend = backend_mod

    loader_mod = types.ModuleType("espeakng_loader")
    loader_mod.get_library_path = lambda: ""
    loader_mod.get_data_path = lambda: ""

    for fullname, mod in (
        ("phonemizer", phonemizer_mod),
        ("phonemizer.backend", backend_mod),
        ("phonemizer.backend.espeak", espeak_mod),
        ("phonemizer.backend.espeak.wrapper", wrapper_mod),
        ("espeakng_loader", loader_mod),
    ):
        sys.modules.setdefault(fullname, mod)


def available(hardware: roles.Hardware) -> roles.Availability:
    """Are torch and kokoro importable here.

    `find_spec`, not an import — see `backends/__init__` for why selecting a
    role may not load one. There is no weights branch: kokoro resolves the
    repo through the Hugging Face cache on first use and a cold cache is a
    slow first sentence, not a machine without a voice.
    """
    for name, what in (("torch", "torch"), ("kokoro", "kokoro")):
        if importlib.util.find_spec(name) is None:
            return roles.Availability.no(
                f"{what} is not installed",
                hint="it is a declared dependency; a runtime missing it is a "
                     "broken install rather than a machine that cannot speak")
    return roles.Availability.yes()


def build() -> "KokoroTorchTTS":
    return KokoroTorchTTS()


class KokoroTorchTTS:
    """One `KPipeline`, built on first use and kept for the session."""

    id = "kokoro_torch"
    device = "cpu"
    runtime = "torch"
    has_word_timing = True

    @property
    def threads(self) -> "int | None":
        """torch's intra-op thread count once torch is loaded — what the
        start-up report prints (`_runtime_info`)."""
        from ._runtime_info import torch_threads
        return torch_threads()

    #: The voices the settings screen offers previews for. Kokoro ships far
    #: more; `Mouth.say_sample` passes whichever name it was given and this
    #: tuple is what the report prints, so it lists the ones vori actually
    #: presents rather than claiming the whole pack.
    voices = ("af_heart", "af_sarah", "af_bella", "am_michael", "am_adam",
              "bf_emma", "bf_isabella", "bm_george", "bm_lewis")

    def __init__(self) -> None:
        self._pipeline = None
        self._lock = threading.Lock()

    def _load(self):
        if self._pipeline is not None:
            return self._pipeline
        with self._lock:
            if self._pipeline is None:
                import warnings

                # Kokoro's model construction trips two torch deprecation
                # warnings that we can do nothing about — they're inside the
                # published model, not our call. Silence them here rather
                # than let them scroll past on every startup and train you
                # to ignore the console.
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", category=UserWarning,
                                            module="torch")
                    warnings.filterwarnings("ignore", category=FutureWarning,
                                            module="torch")
                    _stub_espeak_if_absent()
                    from kokoro import KPipeline  # heavy import, deferred

                    self._pipeline = KPipeline(
                        lang_code=CFG.KOKORO_LANG, repo_id=REPO,
                        device=self.device,
                    )
                    _kokoro_lexicon.apply(self._pipeline)
        return self._pipeline

    def synthesise(self, text: str, voice: str,
                   speed: float) -> Iterator[roles.Synthesis]:
        """One chunk per pipeline result, with its word clock.

        An iterator because that is what "time to first chunk" means: the
        budget is time-to-first-yield, not time-to-complete. A result with
        no audio is skipped rather than yielded empty — `mouth.py` used to
        `continue` past exactly those and a zero-length chunk would now
        move its offset by nothing while still costing a cue flush.
        """
        import numpy as np

        for result in self._load()(text, voice=voice, speed=speed):
            audio = result.audio
            if audio is None:
                continue
            arr = (audio.detach().cpu().numpy() if hasattr(audio, "detach")
                   else np.asarray(audio))
            arr = arr.astype(np.float32).reshape(-1)
            words: list[roles.WordTiming] = []
            for token in getattr(result, "tokens", None) or ():
                start, word = token.start_ts, (token.text or "").strip()
                if start is None or not word:
                    continue
                # `end_ts` is passed through as the model gave it, `None`
                # and `0.0` included — the caller's `end or start` fallback
                # is what decides what those mean (§2.2, `WordTiming`).
                words.append(roles.WordTiming(word, float(start), token.end_ts))
            yield roles.Synthesis(audio=arr,
                                  sample_rate=CFG.TTS_SAMPLE_RATE,
                                  words=words)
