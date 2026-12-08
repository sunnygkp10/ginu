#!/usr/bin/env python3
"""AirPods play, but the AirPods mic is never heard.
Two faults in one session, both proven from the log
(in the airpodsmic lane):

1. **Speech recognition died at boot and nothing restarted it.** The plain
   capture stream failed to open on a stale PortAudio table (`'!obj'`,
   -9986). `_start_ears` routed that through `_handle_ears_failure`, which
   set `self.ears = None` for the life of the process, and the reconnect
   path skips every Ears step when `ears is None`.
2. **Every reconnect put the AirPods in speaker mode on the built-in mic.**
   The forced re-probe landed in the ambiguous band, which assumed coupled
   and cached nothing; speaker mode then started `aec_io` with an empty
   input UID, which the helper resolves to the built-in microphone.

What this proves, hermetically (no PortAudio, no CoreAudio, no subprocess):

  A. A capture-open failure keeps the loaded `Ears`, and the reconnect
     path opens capture again — the end-to-end case.
  B. The backoff retry re-opens capture on its own, and stops once it has.
  C. A Bluetooth default input the person did not choose refuses the
     canceller instead of sending "" (= built-in mic); a non-Bluetooth one
     is passed by UID.
  D. With no canceller unit, the coupling probe still measures (plain
     streams) instead of "probe failed, assuming speakers".
  E. An ambiguous re-probe keeps the pair's last decisive verdict, and
     only a decisive one.

Run:  python scripts/test_airpods_mic_recovery.py
"""
from __future__ import annotations

import os
import pathlib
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


def wait_for(pred, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


class _UI:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def event(self, kind, text="", *a, **kw) -> None:
        self.lines.append(str(text))


class _Stream:
    def __init__(self) -> None:
        self.started = self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class _Mouth:
    is_speaking = False
    muted = False

    def __init__(self) -> None:
        self.calls: list[str] = []

    def stop(self) -> None:
        self.calls.append("stop")

    def close_output(self) -> bool:
        self.calls.append("close_output")
        return True

    def reopen_output(self) -> bool:
        self.calls.append("reopen_output")
        return True

    def unhold_output(self) -> bool:
        return False


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        import sounddevice as sd

        from vori import coupling
        from vori import ears as ears_mod
        from vori import ui as ui_mod
        from vori.config import CFG
        from vori.ears import CaptureUnavailable, Ears
        from vori.platform import legacy_audio_index
        from vori.session import VoiceSession as Session
        from vori.state import runtime
        from vori.transport import LocalTransport

        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")
        saved = {
            "has": legacy_audio_index.has_input_device,
            "open": legacy_audio_index.open_input_stream,
            "leg": legacy_audio_index.leg_spec,
            "resolve": ears_mod.resolve_device,
            "local": CFG.LOCAL_AUDIO,
            "speaker": CFG.SPEAKER_MODE,
            "ui_event": ui_mod.event,
        }
        ui_lines: list[str] = []
        ui_mod.event = lambda kind, text="", *a, **kw: ui_lines.append(str(text))

        # The opener everything below shares: fails while `opens["fail"]`,
        # then hands back a fake stream. No PortAudio anywhere.
        opens = {"fail": True, "n": 0}

        def fake_open(**kw):
            opens["n"] += 1
            if opens["fail"]:
                raise sd.PortAudioError(
                    "Error starting stream: Internal PortAudio error [-9986]")
            return _Stream()

        CFG.LOCAL_AUDIO = True
        legacy_audio_index.has_input_device = lambda spec: True
        legacy_audio_index.open_input_stream = fake_open
        legacy_audio_index.leg_spec = lambda spec, want_input: (spec, str(spec))
        ears_mod.resolve_device = lambda *a, **kw: None

        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")

        def make_session(ears):
            s = Session.__new__(Session)
            s._state_session = w_sess
            s.ears = ears
            s.no_ears = False
            s._ears_failure_reason = ""
            s._capture_down = None
            s._capture_retry_thread = None
            s._shutdown = threading.Event()
            s._reprobe_lock = threading.Lock()
            s._audio_lock = threading.Lock()
            s._audio_epoch = 0
            s._watchdog = None
            s.mouth = _Mouth()
            s.ui = _UI()
            s._active_transport = LocalTransport(s)
            s.refreshes = 0

            def refresh():
                s.refreshes += 1
            s._refresh_portaudio = refresh
            s._log = lambda *a, **kw: None
            return s

        try:
            # -- A. the boot failure, then a reconnect --------------------
            print("A. capture fails to open at boot; a reconnect brings it back")
            e = Ears(on_utterance=lambda u: None)
            e._vad = object()       # start() only checks `is None`
            raised = None
            try:
                e.start()
            except Exception as exc:  # noqa: BLE001
                raised = exc
            check("an open failure is a retryable CaptureUnavailable",
                  isinstance(raised, CaptureUnavailable)
                  and getattr(raised, "retryable", False) is True,
                  repr(raised))

            legacy_audio_index.has_input_device = lambda spec: False
            e0 = Ears(on_utterance=lambda u: None)
            e0._vad = object()
            try:
                e0.start()
                raised0 = None
            except Exception as exc:  # noqa: BLE001
                raised0 = exc
            check("no input device at all is NOT retryable",
                  isinstance(raised0, CaptureUnavailable)
                  and raised0.retryable is False, repr(raised0))
            legacy_audio_index.has_input_device = lambda spec: True

            e = Ears(on_utterance=lambda u: None)
            e._vad = object()
            s = make_session(e)
            armed: list[int] = []
            s._arm_capture_retry = lambda: armed.append(1)
            ok = s._start_ears()
            check("_start_ears() reports the session still has ears", ok is True)
            check("the loaded Ears is kept, not thrown away", s.ears is e)
            check("no_ears stays False", s.no_ears is False)
            check("the reason is recorded", bool(s._capture_down)
                  and "-9986" in s._capture_down, repr(s._capture_down))
            check("the listen loop is running with nothing bound",
                  e._running.is_set() and not e.capture_bound)
            check("a retry was armed", armed == [1])
            snap, _v = rt.snapshot("session")
            check("the page is told, with the reason",
                  (snap or {}).get("ears", {}).get("status") == "unavailable"
                  and "-9986" in (snap or {}).get("ears", {}).get("error", ""),
                  str((snap or {}).get("ears")))

            # The device change: the AirPods came back. Plain posture (no
            # canceller) is the branch this session was on.
            CFG.SPEAKER_MODE = False
            opens["fail"] = False
            s._reprobe_posture_locked(False, device_changed=True)
            check("the reconnect re-opened capture",
                  e.capture_bound and e._stream is not None)
            check("the capture-down flag cleared", s._capture_down is None)
            snap, _v = rt.snapshot("session")
            check("the page is told the microphone is back",
                  (snap or {}).get("ears") in ({}, None),
                  str((snap or {}).get("ears")))
            e.stop()

            # -- B. the retry, with no device change ----------------------
            print("\nB. the backoff retry re-opens capture by itself")
            opens["fail"] = True
            e2 = Ears(on_utterance=lambda u: None)
            e2._vad = object()
            s2 = make_session(e2)
            s2.CAPTURE_RETRY_DELAYS_S = (0.01, 0.01, 0.01, 0.01)
            before = opens["n"]
            fails_left = {"n": 2}

            def flaky_open(**kw):
                opens["n"] += 1
                if fails_left["n"] > 0:
                    fails_left["n"] -= 1
                    raise sd.PortAudioError("Internal PortAudio error [-9986]")
                return _Stream()
            legacy_audio_index.open_input_stream = flaky_open
            fails_left["n"] = 2         # boot open + first retry fail
            s2._start_ears()
            check("boot left capture down", s2._capture_down is not None)
            check("the retry thread brought capture back",
                  wait_for(lambda: s2._capture_down is None))
            check("...by refreshing PortAudio and re-opening, not by a probe",
                  s2.refreshes >= 2 and e2.capture_bound
                  and "reopen_output" in s2.mouth.calls,
                  f"refreshes={s2.refreshes} calls={s2.mouth.calls}")
            check("...and it stopped once it had",
                  wait_for(lambda: not s2._capture_retry_thread.is_alive()))
            check("opens attempted: boot, one failed retry, one good",
                  opens["n"] - before == 3, str(opens["n"] - before))
            e2.stop()

            # A held reprobe lock is a rebuild in flight: the retry backs off.
            e3 = Ears(on_utterance=lambda u: None)
            e3._vad = object()
            s3 = make_session(e3)
            s3._capture_down = "x"
            e3.start_unbound()
            s3._reprobe_lock.acquire()
            r = s3._retry_capture()
            s3._reprobe_lock.release()
            check("a retry during a rebuild does nothing and says not yet",
                  r is False and s3.refreshes == 0)
            e3.stop()
            legacy_audio_index.open_input_stream = fake_open
        finally:
            legacy_audio_index.has_input_device = saved["has"]
            legacy_audio_index.open_input_stream = saved["open"]
            legacy_audio_index.leg_spec = saved["leg"]
            ears_mod.resolve_device = saved["resolve"]
            CFG.LOCAL_AUDIO = saved["local"]
            CFG.SPEAKER_MODE = saved["speaker"]

        # -- C. the canceller's input -----------------------------------
        print("\nC. speaker mode never binds the built-in mic behind the user's back")
        from vori import devices as pair_devices
        from vori.platform import services
        from vori.platform.darwin import audio as darwin_audio

        real_in_use = pair_devices.in_use
        real_bt = darwin_audio._is_bluetooth
        try:
            def unit(in_uid, bluetooth_ids=(), chosen_in=False):
                pair = services.DevicePair(
                    input=services.DeviceRef(id=in_uid, name="Robin’s AirPods Pro")
                    if in_uid else None,
                    output=services.DeviceRef(id="pods-out", name="AirPods"))
                pair_devices.in_use = lambda unavailable=(): pair_devices.InUse(
                    pair=pair, input_source=(pair_devices.CHOSEN if chosen_in
                                             else pair_devices.FALLBACK))
                darwin_audio._is_bluetooth = lambda uid: uid in bluetooth_ids
                u = darwin_audio.coreaudio_vpio()
                u._default_ref = lambda output: (pair.output if output
                                                 else pair.input)
                return u

            u = unit("pods-in", bluetooth_ids=("pods-in", "pods-out"))
            try:
                u._resolve_devices(None, None)
                why = None
            except darwin_audio.AECUnavailable as exc:
                why = str(exc)
            check("a followed Bluetooth mic refuses the canceller",
                  why is not None, f"input resolved to {u._input!r}")
            check("...naming the device and saying no built-in swap",
                  why is not None and "AirPods" in why
                  and "built-in" in why, repr(why))

            u = unit("builtin-in", bluetooth_ids=("pods-out",))
            u._resolve_devices(None, None)
            check("a non-Bluetooth default mic is passed by UID, not as ''",
                  u._input == "builtin-in", repr(u._input))

            u = unit("pods-in", bluetooth_ids=("pods-in",), chosen_in=True)
            u._resolve_devices(None, None)
            check("a Bluetooth mic the person CHOSE is still tried, once",
                  u._input == "pods-in" and u._input_is_chosen_bluetooth)

            u = unit(None)
            u._resolve_devices(None, None)
            check("an unknown default input still goes as '' (nothing to name)",
                  u._input is None)
        finally:
            pair_devices.in_use = real_in_use
            darwin_audio._is_bluetooth = real_bt

        # -- D. the probe with no canceller -------------------------------
        print("\nD. no canceller unit: the probe measures through plain streams")
        from vori.capability import Absent
        from vori.platform import select as platform_select
        real_use = platform_select.use
        real_plain = coupling._through_plain_streams
        plain_calls: list[int] = []
        try:
            platform_select.use = lambda service: Absent(service, "bt mic")

            def plain(burst):
                plain_calls.append(len(burst))
                return 0.002, 0.08          # a loud, clear speaker
            coupling._through_plain_streams = plain
            try:
                got = coupling.measure()
                err = None
            except Exception as exc:  # noqa: BLE001
                got, err = None, exc
            check("measure() answers instead of raising", err is None, repr(err))
            check("...through the plain streams, coupled",
                  plain_calls and got is not None and got[0] is True, repr(got))
        finally:
            platform_select.use = real_use
            coupling._through_plain_streams = real_plain

        # -- E. ambiguous re-probe ----------------------------------------
        print("\nE. an ambiguous re-probe keeps the last decisive verdict")
        try:
            coupling._verdict(0.0003, 0.0009, "coreaudio_vpio/plain")
            amb = None
        except Exception as exc:  # noqa: BLE001
            amb = exc
        check("the reading (0.0003 → 0.0009, 3.2×) is ambiguous",
              isinstance(amb, coupling.AmbiguousVerdict)
              and isinstance(amb, coupling.RoomUnmeasurable), repr(amb))

        real = {k: getattr(coupling, k) for k in
                ("measure", "cached", "output_is_loudspeaker", "device_key")}
        saved_probe, saved_local = CFG.COUPLING_PROBE, CFG.LOCAL_AUDIO
        try:
            CFG.COUPLING_PROBE = True
            CFG.LOCAL_AUDIO = True
            coupling.output_is_loudspeaker = lambda: None   # Bluetooth
            coupling.device_key = lambda: "pods-out → pods-in"

            def ambiguous():
                raise coupling.AmbiguousVerdict("3.2× at 0.0009")
            coupling.measure = ambiguous

            def detect_with(entry):
                coupling.cached = lambda: entry
                return coupling.detect(force=True)

            pods = {"coupled": False, "ratio": 1.3,
                    "detail": "room 0.0004 → probe 0.0005 (1.3×)",
                    "room": 0.0004}
            check("cached earphones for the pair → earphones, not speakers",
                  detect_with(pods) is False)
            spk = {"coupled": True, "ratio": 14.3, "room": 0.0065,
                   "detail": "room 0.0065 → probe 0.0934 (14.3×)"}
            check("a decisive speakers verdict is kept as speakers",
                  detect_with(spk) is True)
            old_amb = {"coupled": False, "ratio": 3.6, "room": 0.0001,
                       "detail": "room 0.0001 → probe 0.0004 (3.6×)"}
            check("an entry that was itself ambiguous is not trusted (None)",
                  detect_with(old_amb) is None)
            soundcore = {"coupled": False, "ratio": 7.8,
                         "detail": "room 0.0000 → probe 0.0001 (7.8×)"}
            check("SoundCore's room-0.0000 entry is not trusted (None)",
                  detect_with(soundcore) is None)
            check("no entry at all → None, assume coupled",
                  detect_with(None) is None)

            def heard_nothing():
                raise coupling.RoomUnmeasurable("room 0.0000")
            coupling.measure = heard_nothing
            check("'heard nothing' still ignores the cache (None)",
                  detect_with(pods) is None)
        finally:
            for k, v in real.items():
                setattr(coupling, k, v)
            CFG.COUPLING_PROBE, CFG.LOCAL_AUDIO = saved_probe, saved_local
            ui_mod.event = saved["ui_event"]

        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
