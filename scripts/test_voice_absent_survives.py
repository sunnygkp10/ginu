#!/usr/bin/env python3
"""A machine with no TTS implementation still boots to text.

Reported starting from a real Windows 11 ARM64 laptop where chat would not
start at all: whatever the reason TTS ends up `Absent` (no candidate row for
the target, an override, a broken build), the session died before it ever
reached a typed prompt. This fixture reproduces the general shape of that
failure without depending on the target-resolution question, which is a
separate piece of work — see `vori/capability.py`'s `no_implementation()`
and `vori/inference/select.py`'s candidate tables for that half.

`Ears.load()` (STT/VAD) already degrades: `VoiceSession.start()` guards
`ears_errors` with `_handle_ears_failure`, which sets `no_ears = True` and
publishes `session.ears = {status: unavailable, error}` — see
`scripts/test_ears_unavailable.py`. `Mouth.load()` (TTS) used to have no
such guard. `_load_voice()` calls `self.mouth.start()`, which calls
`Mouth.load()`, which calls `roles.require(select.use(roles.TTS),
door="Mouth.load()")` — and when TTS is `Absent`, that raises
`CapabilityAbsent`. `start()` used to collect it in `voice_errors` and then,
unconditionally, `for exc in voice_errors: raise exc`. The exception came
back out of `start()` on whatever thread called it, and everything after
that point in `start()` — including `threading.Thread(target=
self._typed_worker, ...).start()` — never ran. A typed line had somewhere
to queue (`_on_typed_line` -> `_typed_q`, wired at `__init__`) but nothing
left to drain it, forever.
`session.py` now has `_handle_voice_failure`, `Mouth.load()`'s own
`require()` sibling to `_handle_ears_failure`: it sets `no_voice = True`,
publishes `session.mouth = {status: unavailable, error}`, and logs loudly
— `Mouth.load()` itself still refuses just as loudly as before (ADR 0035);
only `start()` stops treating that refusal as fatal. `self.mouth` stays the
real, unloaded `Mouth()` from `__init__`, so `Mouth.delivery_fault()`
already reads "no output stream is open" for it and every reply routes
through `_display_reply_sentences`'s existing text-fallback path (built for a
speaker that goes dead mid-session) without further change.

This is the fixture: force TTS `Absent` with `VORI_BACKENDS=tts=none` (the
same `Absent(..., DISABLED_BY_OVERRIDE)` shape a machine with no
implementation at all produces — `capability.py`'s vocabulary is one shape
for both), boot a real `VoiceSession` with `CFG.STATE_STORE = False` so
this stays off the vault/websocket machinery entirely, and watch what
`start()` does.

Run:  python scripts/test_voice_absent_survives.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scratch_home  # noqa: E402

scratch_home.make("vori-voiceabsent-")
# The override namespace both selectors share (`capability.py`): turn TTS
# off deliberately, the same `Absent` shape a target with no candidate row
# at all produces (`DISABLED_BY_OVERRIDE` vs. `no_implementation()` differ
# only in the sentence, never in the shape `roles.require()` sees).
os.environ["VORI_BACKENDS"] = "tts=none"

from vori.config import CFG                       # noqa: E402
from vori.inference import select as inference_select  # noqa: E402
from vori.session import VoiceSession              # noqa: E402
from vori.state import runtime as state_runtime    # noqa: E402

CFG.STATE_STORE = False     # skip the vault/websocket layer entirely
CFG.WORKERS = False
CFG.NIGHTWATCH = False   # a booted session would leave a detached watcher
CFG.REMOTE = False
CFG.TRIGGERS = False
CFG.INCOGNITO = True
CFG.VOICEID = False
CFG.SPOKEN_ACKS = False
CFG.DEBUG = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def main() -> int:
    state_runtime.reset()
    inference_select.reset()

    sess = VoiceSession(text_mode=True, no_ears=True)

    errors: list[BaseException] = []

    def run() -> None:
        try:
            sess.start()
        except BaseException as e:      # noqa: BLE001 — this is the bug
            errors.append(e)

    print("booting a session with TTS forced Absent (VORI_BACKENDS=tts=none)")
    t = threading.Thread(target=run, name="boot", daemon=True)
    t.start()
    t.join(60)

    check("start() finished (did not hang)", not t.is_alive())
    check("start() did not raise out to the caller", not errors,
          f"raised: {errors[0]!r}" if errors else "")
    if errors:
        msg = str(errors[0])
        check("...and the raise is the TTS-absence one, not something else",
              "tts" in msg.lower(), msg)

    check("the session records that voice never loaded",
          getattr(sess, "no_voice", None) is True, repr(getattr(sess, "no_voice", None)))
    fault = sess.mouth.delivery_fault()
    check("...and the mouth honestly reports it cannot deliver",
          bool(fault), repr(fault))

    seen: list[tuple[str, str]] = []
    real_event = sess.ui.event
    sess.ui.event = lambda kind, text, *a, **k: (seen.append((kind, text)),
                                                 real_event(kind, text, *a, **k))
    sess._enter_text_fallback(fault)
    sess.ui.event = real_event
    said = " ".join(t for _, t in seen)
    check("the fallback names the synthesiser, not the speaker",
          "speech synthesis did not load" in said
          and "speaker not responding" not in said, said)

    sess._on_typed_line("hello, can you hear this")
    drained = False
    end = time.monotonic() + 3.0
    while time.monotonic() < end:
        if sess._typed_q.empty():
            drained = True
            break
        time.sleep(0.05)
    check("a typed line put on the queue after boot is actually drained",
          drained, f"queue size after 3s: {sess._typed_q.qsize()}")

    print()
    bad = _results.count(False)
    print(f"  {len(_results) - bad}/{len(_results)} passed\n")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
