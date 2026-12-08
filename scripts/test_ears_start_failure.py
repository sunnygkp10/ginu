#!/usr/bin/env python3
"""A real crash, proven from a headless Windows Server's own logs (no audio
hardware at all): the platform selector already said "no working
implementation" for the AEC candidates, warm-up finished, "waking claude"
succeeded, the user typed "hi" — and then the process died. Not inside anything
guarded: `VoiceSession.start()` -> `Ears.start()` -> `legacy_audio_index.
open_input_stream` -> `sounddevice.InputStream` -> `query_devices(-1)` ->
`PortAudioError`, unhandled, on the main thread. The desktop supervisor
restarted the process every ~60 s, so the page showed an endless "warming
up" and every typed line answered nothing, forever.

`VoiceSession._handle_ears_failure` already existed for the other half of
this story — a missing STT/VAD backend, caught around `Ears.load()` — but
nothing wrapped `Ears.start()`, which opens the actual capture stream on
this same main thread. This guards that half:

  - `Ears.start()` now raises `ears.CaptureUnavailable` instead of
    whatever PortAudio threw, in two shapes: a cheap pre-check
    (`has_input_device`) that refuses before ever calling
    `sd.InputStream(...)`, and a `try`/`except` around the open itself for
    everything the pre-check can't rule out ahead of time.
  - `VoiceSession._start_ears` — `start()`'s new caller — catches that and
    routes it through `_handle_ears_failure`, exactly like a load failure:
    `self.ears` -> `None`, `self.no_ears` -> `True`, the page told via
    `session.ears = {status: unavailable, error}`.
  - The typed path never depended on `self.ears` in the first place
    (`_typed_worker` reads only `_typed_q`), so a session degraded this
    way keeps answering what you type — the last check proves the worker
    still reaches `_send_turn` with `self.ears is None`.

Run:  python scripts/test_ears_start_failure.py
"""
from __future__ import annotations

import os
import pathlib
import queue
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        import sounddevice as sd

        from vori.config import CFG
        from vori.ears import CaptureUnavailable, Ears
        from vori.platform import legacy_audio_index
        from vori.session import VoiceSession as Session
        from vori.state import runtime

        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")

        real_has_input_device = legacy_audio_index.has_input_device
        real_open_input_stream = legacy_audio_index.open_input_stream
        saved_local_audio = CFG.LOCAL_AUDIO

        # -- 1. the exact reported shape: a device exists as far as the ------
        # pre-check can tell, but opening it fails the way PortAudio does on
        # a box with no default input device.
        print('Ears.start(): open_input_stream raises PortAudioError("Error '
              'querying device -1")')
        try:
            CFG.LOCAL_AUDIO = True
            legacy_audio_index.has_input_device = lambda spec: True

            def _raise_portaudio_error(**kw):
                raise sd.PortAudioError("Error querying device -1")

            legacy_audio_index.open_input_stream = _raise_portaudio_error

            e = Ears(on_utterance=lambda u: None)
            e._vad = object()  # skip the real model load; start() only
                                # checks `is None` before deciding to load
            raised = None
            try:
                e.start()
            except Exception as exc:  # noqa: BLE001
                raised = exc
            check("raises CaptureUnavailable, not the raw PortAudioError",
                  isinstance(raised, CaptureUnavailable), repr(raised))
            check("the original PortAudioError is chained, not swallowed",
                  isinstance(raised.__cause__, sd.PortAudioError) if raised else False,
                  repr(getattr(raised, "__cause__", None)))
            check("running is cleared, not left set on a stream that never opened",
                  not e._running.is_set())
        finally:
            legacy_audio_index.has_input_device = real_has_input_device
            legacy_audio_index.open_input_stream = real_open_input_stream
            CFG.LOCAL_AUDIO = saved_local_audio

        # -- 2. the platform already knows there's no default input device --
        # (`has_input_device` says so) — refuse before ever touching
        # sounddevice's own open call.
        print("\nEars.start(): no default input device, known ahead of the open")
        input_calls: list[dict] = []
        try:
            CFG.LOCAL_AUDIO = True
            legacy_audio_index.has_input_device = lambda spec: False

            def _record_and_open(**kw):
                input_calls.append(kw)
                raise AssertionError("must not be reached")

            legacy_audio_index.open_input_stream = _record_and_open

            e2 = Ears(on_utterance=lambda u: None)
            e2._vad = object()
            raised2 = None
            try:
                e2.start()
            except Exception as exc:  # noqa: BLE001
                raised2 = exc
            check("raises CaptureUnavailable from the pre-check",
                  isinstance(raised2, CaptureUnavailable), repr(raised2))
            check("...without ever calling open_input_stream",
                  input_calls == [], repr(input_calls))
        finally:
            legacy_audio_index.has_input_device = real_has_input_device
            legacy_audio_index.open_input_stream = real_open_input_stream
            CFG.LOCAL_AUDIO = saved_local_audio

        # -- 3. VoiceSession._start_ears: the session-level guard -------------
        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")

        print("\nVoiceSession._start_ears(): the session survives, the page is told")

        class _FakeEars:
            def start(self) -> None:
                raise sd.PortAudioError("Error querying device -1")

        sess = Session.__new__(Session)
        sess._state_session = w_sess
        sess.ears = _FakeEars()
        sess.no_ears = False

        ok = sess._start_ears()
        check("_start_ears() returns False", ok is False)
        check("self.ears is reset to None", sess.ears is None)
        check("self.no_ears becomes True", sess.no_ears is True)

        snap, _v = rt.snapshot("session")
        ears_slice = (snap or {}).get("ears", {})
        check("slice says unavailable", ears_slice.get("status") == "unavailable",
              str(ears_slice))
        check("slice carries the real reason",
              "Error querying device -1" in ears_slice.get("error", ""),
              str(ears_slice))

        # -- 4. a typed turn still reaches the engine, with ears gone ---------
        print("\na typed line still reaches _send_turn once ears is None")

        sent: list[str] = []

        sess2 = Session.__new__(Session)
        sess2.ears = None
        sess2.no_ears = True
        sess2._shutdown = threading.Event()
        sess2._typed_q = queue.Queue()
        sess2._typed_lock = threading.Lock()
        sess2._typed_pending = 1
        sess2._busy = threading.Lock()

        class _UI:
            def event(self, *a, **kw) -> None:
                pass

        sess2.ui = _UI()
        sess2._handle_consent = lambda text: False
        sess2._send_turn = lambda text: sent.append(text)

        sess2._typed_q.put("hi")
        worker = threading.Thread(target=Session._typed_worker, args=(sess2,),
                                  daemon=True)
        worker.start()
        deadline = time.monotonic() + 2.0
        while not sent and time.monotonic() < deadline:
            time.sleep(0.02)
        sess2._shutdown.set()
        sess2._typed_q.put(None)
        worker.join(timeout=2.0)

        check("the typed line reached _send_turn", sent == ["hi"], repr(sent))
        check("...with self.ears is None and no_ears is True the whole time",
              sess2.ears is None and sess2.no_ears is True)

        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
