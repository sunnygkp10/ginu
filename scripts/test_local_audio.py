#!/usr/bin/env python3
"""CFG.LOCAL_AUDIO — build steps 1-4 of.

Covers, in build order:

1. `CFG.LOCAL_AUDIO` defaults True and reads `VORI_LOCAL_AUDIO`; with it
   False, `Ears._open_plain_stream`/`Mouth._run_output_stream` refuse
   immediately and never call `legacy_audio_index.open_input_stream`/
   `open_output_stream` — no infinite retry against hardware that will
   never appear (§2.3). With it True (the default), both still attempt the
   open exactly as they always have — today's behaviour, byte-identical.
2. `platform.select.choose("audio")` short-circuits to `Absent` before the
   candidate walk starts, so it never imports `sounddevice`.
3. `session._start_aec` and `coupling.detect()` no-op (return `None`
   immediately) rather than attempting and silently degrading, and
   `session._detect_coupling` no longer "assumes speakers" on this box.
4. The two no-op paths report `platform.audio.NO_LOCAL_AUDIO_REASON`, a
   sentence distinct from `FALLBACK_MESSAGE`.

Every hardware-shaped call (`legacy_audio_index.open_input_stream`,
`open_output_stream`, `platform_select.reselect`, `coupling.measure`) is
monkeypatched to a fake before it is ever reached — this file must never
touch a real microphone or speaker, on this machine or anyone else's.

Run:  python scripts/test_local_audio.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` and `vori.remote.log` both read real machine state
# under `paths.home()` / `CFG.REMOTE_LOG_PATH` — scratch both before any vori
# import can resolve a path off of them, same as scripts/test_transport_swap.py.
_TMP = tempfile.mkdtemp(prefix="vori-local-audio-")
os.environ["VORI_HOME"] = os.path.join(_TMP, "home")
os.environ["VORI_REMOTE_LOG_PATH"] = os.path.join(_TMP, "remote-log.jsonl")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


class FakeStream:
    """Stands in for `sd.InputStream`/`sd.OutputStream` — records nothing
    about a real device, and is also the `with ... as stream:` context
    `Mouth._run_output_stream` opens."""

    def start(self) -> None: pass
    def stop(self) -> None: pass
    def close(self) -> None: pass
    def __enter__(self): return self
    def __exit__(self, *exc) -> bool: return False


def main() -> int:
    from vori.config import CFG  # noqa: E402
    from vori.platform.audio import (  # noqa: E402
        FALLBACK_MESSAGE, NO_LOCAL_AUDIO_REASON,
    )
    from vori.platform import services as platform_services  # noqa: E402
    from vori.platform import select as platform_select  # noqa: E402
    from vori.platform import legacy_audio_index  # noqa: E402
    from vori import coupling  # noqa: E402
    from vori import mouth as mouth_mod  # noqa: E402
    from vori.ears import Ears  # noqa: E402
    from vori.mouth import Mouth  # noqa: E402
    from vori.remote import log as remote_log  # noqa: E402
    from vori.session import VoiceSession  # noqa: E402
    from vori.state import machinepen  # noqa: E402

    check("the two reasons are different sentences",
          NO_LOCAL_AUDIO_REASON != FALLBACK_MESSAGE)

    # -- step 1: CFG.LOCAL_AUDIO, default True, reads VORI_LOCAL_AUDIO -----
    check("CFG.LOCAL_AUDIO defaults True", CFG.LOCAL_AUDIO is True)

    probe = ("from vori.config import CFG; print('T' if CFG.LOCAL_AUDIO "
             "else 'F')")
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                       text=True, env=dict(os.environ, VORI_LOCAL_AUDIO="0"),
                       timeout=30, cwd=ROOT)
    check("VORI_LOCAL_AUDIO=0 reads as False",
          r.stdout.strip() == "F", r.stdout + r.stderr)
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                       text=True, env=dict(os.environ, VORI_LOCAL_AUDIO="1"),
                       timeout=30, cwd=ROOT)
    check("VORI_LOCAL_AUDIO=1 reads as True",
          r.stdout.strip() == "T", r.stdout + r.stderr)

    # -- steps 1: Ears/Mouth's plain-stream fallback -------------------------
    saved_local_audio = CFG.LOCAL_AUDIO
    input_calls: list[dict] = []
    output_calls: list[dict] = []

    def fake_open_input_stream(**kw):
        input_calls.append(kw)
        return FakeStream()

    def fake_open_output_stream(**kw):
        output_calls.append(kw)
        return FakeStream()

    real_open_input_stream = legacy_audio_index.open_input_stream
    real_open_output_stream = legacy_audio_index.open_output_stream
    # The default-stream cases below stand in for "there is a device"; a
    # headless CI runner has none, and Mouth._run_output_stream asks first.
    real_has_input = legacy_audio_index.has_input_device
    real_has_output = legacy_audio_index.has_output_device

    remote_events: list[tuple[str, dict]] = []
    real_remote_event = remote_log.event

    def spy_event(what, **fields):
        remote_events.append((what, fields))

    try:
        legacy_audio_index.open_input_stream = fake_open_input_stream
        legacy_audio_index.open_output_stream = fake_open_output_stream
        legacy_audio_index.has_input_device = lambda spec: True
        legacy_audio_index.has_output_device = lambda spec: True
        remote_log.event = spy_event

        # -- LOCAL_AUDIO=False: refuse immediately, never touch hardware --
        CFG.LOCAL_AUDIO = False

        e = Ears(on_utterance=lambda u: None)
        ok = e._open_plain_stream()
        check("Ears._open_plain_stream() returns False under LOCAL_AUDIO=False",
              ok is False)
        check("...and never calls legacy_audio_index.open_input_stream",
              input_calls == [], repr(input_calls))
        check("...and logs a distinct, stated reason once",
              remote_events == [("local_audio_disabled",
                                 {"side": "input", "reason": NO_LOCAL_AUDIO_REASON})],
              repr(remote_events))

        remote_events.clear()
        e._open_plain_stream()
        check("...a second call does not log again (permanent state, not a retry)",
              remote_events == [], repr(remote_events))

        m = Mouth()
        raised = None
        try:
            m._run_output_stream()
        except Exception as exc:  # noqa: BLE001 — the refusal IS the exception
            raised = exc
        check("Mouth._run_output_stream() refuses under LOCAL_AUDIO=False",
              isinstance(raised, mouth_mod._LocalAudioDisabled), repr(raised))
        check("...and never calls legacy_audio_index.open_output_stream",
              output_calls == [], repr(output_calls))

        # `_plain_play_loop` is the real retry loop (§2.3) — run it on a
        # thread with a bounded join, since a build that regressed back to
        # spinning forever must fail this test rather than hang it.
        remote_events.clear()
        m3 = Mouth()
        th = threading.Thread(target=m3._plain_play_loop, daemon=True)
        th.start()
        time.sleep(0.05)
        m3._closed = True
        th.join(timeout=3.0)
        check("Mouth._plain_play_loop() exits under LOCAL_AUDIO=False instead "
              "of spinning forever against hardware that will never appear",
              not th.is_alive())
        check("...logging the stated reason exactly once, not every retry",
              remote_events == [("local_audio_disabled",
                                 {"side": "output", "reason": NO_LOCAL_AUDIO_REASON})],
              repr(remote_events))
        check("...and it never touched legacy_audio_index either",
              output_calls == [], repr(output_calls))

        # -- LOCAL_AUDIO=True (the default): unchanged, still attempts open -
        CFG.LOCAL_AUDIO = True
        input_calls.clear()
        output_calls.clear()

        e2 = Ears(on_utterance=lambda u: None)
        ok2 = e2._open_plain_stream()
        check("Ears._open_plain_stream() still opens a stream by default",
              ok2 is True and len(input_calls) == 1, repr(input_calls))

        m2 = Mouth()
        m2._audio_q.put(None)   # so the opened stream's loop exits at once
        raised2 = None
        try:
            m2._run_output_stream()
        except Exception as exc:
            raised2 = exc
        check("Mouth._run_output_stream() still opens a stream by default",
              raised2 is None and len(output_calls) == 1, repr((raised2, output_calls)))
    finally:
        legacy_audio_index.open_input_stream = real_open_input_stream
        legacy_audio_index.open_output_stream = real_open_output_stream
        legacy_audio_index.has_input_device = real_has_input
        legacy_audio_index.has_output_device = real_has_output
        remote_log.event = real_remote_event
        CFG.LOCAL_AUDIO = saved_local_audio

    # -- step 2: platform.select.choose("audio") short-circuits ------------
    A = platform_services.AUDIO
    saved_local_audio = CFG.LOCAL_AUDIO
    try:
        CFG.LOCAL_AUDIO = False
        sel = platform_select.choose(A, table={A: {}}, target="fixture-x64",
                                     overrides={})
        check("choose(AUDIO) is Absent with the LOCAL_AUDIO reason when off",
              sel.absent and sel.reason == NO_LOCAL_AUDIO_REASON, sel.reason)
        check("...it never had to consult a candidate row to know that",
              sel.tried == (), repr(sel.tried))

        probe2 = (
            "import sys; before=set(sys.modules);"
            "from vori.platform import select, services;"
            "select.choose(services.AUDIO);"
            "print(','.join(sorted((set(sys.modules)-before) & {'sounddevice'})))"
        )
        r = subprocess.run([sys.executable, "-c", probe2], capture_output=True,
                           text=True, env=dict(os.environ, VORI_LOCAL_AUDIO="0"),
                           timeout=30, cwd=ROOT)
        check("choose(AUDIO) under LOCAL_AUDIO=0 never imports sounddevice",
              r.returncode == 0 and not r.stdout.strip(),
              (r.stdout + r.stderr).strip())
    finally:
        CFG.LOCAL_AUDIO = saved_local_audio
        platform_select.reset()

    # -- step 3 & 4: coupling.detect() and session._start_aec no-op --------
    saved_local_audio = CFG.LOCAL_AUDIO
    real_measure = coupling.measure

    def exploding_measure():
        raise AssertionError("coupling.measure() must not run under LOCAL_AUDIO=False")

    try:
        CFG.LOCAL_AUDIO = False
        coupling.measure = exploding_measure
        verdict = coupling.detect()
        check("coupling.detect() no-ops (returns None) under LOCAL_AUDIO=False",
              verdict is None)
    finally:
        coupling.measure = real_measure
        CFG.LOCAL_AUDIO = saved_local_audio

    saved_local_audio = CFG.LOCAL_AUDIO
    real_reselect = platform_select.reselect
    reselect_calls: list[str] = []

    def exploding_reselect(service, **kw):
        reselect_calls.append(service)
        raise AssertionError("platform_select.reselect must not run under "
                             "LOCAL_AUDIO=False")

    health_calls: list[tuple[str, str]] = []
    real_note_audio_health = machinepen.note_audio_health

    def spy_note_audio_health(component, verdict):
        health_calls.append((component, verdict))

    try:
        CFG.LOCAL_AUDIO = False
        platform_select.reselect = exploding_reselect
        machinepen.note_audio_health = spy_note_audio_health

        sess = VoiceSession(no_ears=True)
        result = sess._start_aec()
        check("session._start_aec() no-ops (returns None) under LOCAL_AUDIO=False",
              result is None)
        check("...without ever reselecting the audio service",
              reselect_calls == [], repr(reselect_calls))
        check("...and reports the LOCAL_AUDIO reason, not FALLBACK_MESSAGE",
              health_calls == [("audio", NO_LOCAL_AUDIO_REASON)],
              repr(health_calls))

        coupled, remembered = sess._detect_coupling()
        check("session._detect_coupling() answers (False, False), not "
              "'assume speakers', under LOCAL_AUDIO=False",
              (coupled, remembered) == (False, False),
              repr((coupled, remembered)))
    finally:
        platform_select.reselect = real_reselect
        machinepen.note_audio_health = real_note_audio_health
        CFG.LOCAL_AUDIO = saved_local_audio

    failed = _results.count(False)
    print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
