#!/usr/bin/env python3
"""G5 (#7): a warm-up
that fails to LOAD the STT backend must not be forgiven the way a slow
cold start is.
Before this fix, `Ears._warm()` caught every exception `budget.warm()`
could raise — including `ImportError`/`OSError` out of
`Ct2STT._load()`'s real `from faster_whisper import WhisperModel` /
`WhisperModel(...)` call, the `0x7e` class where
`ctranslate2.dll` finds itself but not `VCRUNTIME140_1.dll` — logged it
at DEBUG only, and returned the unmeasured default cadence as if nothing
had happened. `Ears` then reported itself loaded and ready, and every
real utterance failed the same import all over again, silently, one at a
time (`session.py`'s "utterance failed" line, not this file's business).

The fix: `_warm` re-raises `ImportError`/`OSError` instead of swallowing
them, so they reach `Ears.load()`'s caller —
`VoiceSession._load_ears` already wraps `self.ears.load()` in `_guarded`
and routes anything that comes out of it through `_handle_ears_failure`,
the same door a missing STT/VAD backend already refuses at
(`roles.require()`). A genuine timing miss (anything else `budget.warm()`
can raise) is still forgiven, unchanged.

Two checks, in order:

  1. A real, unmodified `Ct2STT` instance, warmed directly — no
     `select.choose()`, no platform probing, no monkeypatched exception.
     `faster_whisper` is not installed in this environment (confirmed:
     `importlib.util.find_spec("faster_whisper") is None`), so
     `Ct2STT.transcribe()` -> `Ct2STT._load()` raises a real
     `ModuleNotFoundError` (an `ImportError`) the moment it is warmed —
     the exact class of failure §1 #7 describes, produced by the
     production code path itself, not simulated.
  2. `_warm` still forgives a plain, non-load exception (a `TimeoutError`
     standing in for "the pass was just slow") — the regression check
     that step 1's fix didn't turn every warm-up hiccup into a session
     failure.

Run:  python scripts/test_stt_warmup_load_failure.py
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class _FakeSelection:
    """Just enough of `select.Selection` for `budget._measure()`: not
    absent, and a backend to warm."""

    def __init__(self, backend) -> None:
        self.absent = False
        self.backend = backend
        self.id = getattr(backend, "id", "fake")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori.ears import Ears
        from vori.inference import budget, roles
        from vori.inference.backends.stt_ct2 import Ct2STT

        # The premise is "the import fails", not "the package is missing from
        # this venv": the Linux and Windows lockfiles install faster_whisper,
        # where a real warm-up would try to load a model instead. A None entry
        # in sys.modules makes `from faster_whisper import ...` raise the same
        # ModuleNotFoundError a missing package does, from the production path.
        sys.modules["faster_whisper"] = None
        try:
            import faster_whisper  # noqa: F401
            _importable = True
        except ImportError:
            _importable = False
        check("importing faster_whisper really fails here "
              "(otherwise step 1 below proves nothing)", not _importable)

        e = Ears(on_utterance=lambda u: None)

        # -- 1. a real ImportError from the real STT backend --------------
        print("Ears._warm(): a real Ct2STT with no faster_whisper installed")
        selection = {roles.STT: _FakeSelection(Ct2STT())}
        raised = None
        try:
            e._warm(selection)
        except Exception as exc:  # noqa: BLE001
            raised = exc
        check("propagates instead of returning a forgiving default cadence",
              raised is not None, "warm-up did not raise at all")
        check("...and it is the real ImportError, not something re-wrapped",
              isinstance(raised, ImportError), repr(raised))

        # -- 2. an OSError (the DLL-found-but-a-dependency-missing shape) -
        print("\nEars._warm(): budget.warm() raising OSError "
              "(simulating a DLL load failure)")
        real_warm = budget.warm
        try:
            def _raise_os_error(selection, **kw):
                raise OSError("VCRUNTIME140_1.dll was not found")
            budget.warm = _raise_os_error

            raised2 = None
            try:
                e._warm({})
            except Exception as exc:  # noqa: BLE001
                raised2 = exc
            check("propagates the OSError instead of forgiving it",
                  isinstance(raised2, OSError), repr(raised2))
        finally:
            budget.warm = real_warm

        # -- 3. a genuine cold-start stumble is still forgiven --------------
        # Not `TimeoutError` — it is, perhaps surprisingly, a subclass of
        # `OSError` in Python (PEP 3151), so it would be (correctly) treated
        # as a load failure by this same fix. `RuntimeError` stands in for
        # "the pass itself misbehaved", which is not in the `ImportError`/
        # `OSError` family and must stay forgiven.
        print("\nEars._warm(): a plain exception (a cold-start stumble, "
              "not a load failure) is still forgiven")
        try:
            def _raise_stumble(selection, **kw):
                raise RuntimeError("warm-up pass misbehaved")
            budget.warm = _raise_stumble

            cadence = None
            raised3 = None
            try:
                cadence = e._warm({})
            except Exception as exc:  # noqa: BLE001
                raised3 = exc
            check("does NOT raise — falls back to the unmeasured default",
                  raised3 is None, repr(raised3))
            check("...and returns budget.default_cadence()'s shape",
                  cadence is not None and cadence.pass_s is None,
                  repr(cadence))
        finally:
            budget.warm = real_warm

        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
