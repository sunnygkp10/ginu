#!/usr/bin/env python3
"""remote-build-plan.md remote/17: session and control messages — the two
switches, one door each, driven from the phone.
Fake server + fake phone + the real unbound session methods (the
`test_remote_takeover.py` Stub, grown a real mute machine: the actual
`_set_mute`, `_set_mic_mute`, `_set_speaker_mute` and `_on_remote_control`
run against a FakeUI that holds no mode of its own). The plan's Verify
clause, as modeone leaves it:

- the fake phone toggles `control`/`mic`, the MICROPHONE closes, a
  `mute_ack` comes back — and mode does not move, because the mic has no
  vote in mode;
- a Mac-side `/mute` ALSO produces a `mute_ack` — one machine, every door;
- the hello burst (mute state, remaining duration, capability confirm)
  arrives right after the hellos, before anything else;
- duration ticks on a fake clock;
- and `control`/`speaker` flips `Mouth.muted`, which IS the mode: muting
  the phone's speaker puts the session in text mode, unmuting returns it
  to voice, and there is no third thing to keep in step with either.

Run:  uv run scripts/test_remote_messages.py
"""
from __future__ import annotations

import asyncio
import json
import os
import queue
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_phone import FakePhone  # noqa: E402
from fake_remote_server import FakeServer  # noqa: E402

from vori import ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402
from vori.screen import LineBuffer  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.transport import LocalTransport, Transport  # noqa: E402

# This file's FakePhone speaks the frame dialect (a `hello`, never `have`) —
# pin it explicitly now that REMOTE_STATE_CLIENT defaults on
# (config.py). Without this the Mac would wait for a `have` that never
# arrives and every check below would time out.
CFG.REMOTE_STATE_CLIENT = False

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return cond


def wait_for(cond, timeout: float = 15.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return cond()


class PhoneLoop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever,
                         name="fake-phone", daemon=True).start()

    def run(self, coro, timeout: float = 25.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call(self, fn, *args) -> None:
        self.loop.call_soon_threadsafe(fn, *args)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


class FakeUI:
    """Carries exactly what the mute doors touch. Like the real one it
    holds NO mode — it reads a speaker, which is the wiring under test."""

    def __init__(self, speaker_muted) -> None:
        self.speaker_muted = speaker_muted
        self.mode_door: str | None = None
        self.on_mode = lambda mode: None
        self.events: list[tuple[str, str]] = []
        self.tap = LineBuffer(2000)

    @property
    def mode(self) -> str:
        return ui.TEXT if self.speaker_muted() else ui.VOICE

    def set_mode(self, mode: str, *, announce: bool = True,
                 door: str | None = None) -> None:
        if mode == self.mode:
            return
        self.mode_door = door
        self.on_mode(mode)

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text))


class FakeMouth:
    is_speaking = False
    muted = False

    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        return True


class FakeEars:
    quiet_for = 999.0

    def rebind_source(self, source) -> bool:
        return True

    def set_coupled(self, coupled: bool) -> None:
        pass


class FakeBridge:
    alive = True


class FakeScreen:
    """What `_wire_remote`'s frame-painter wiring reads: the live panel
    dict and the composed status line."""

    def __init__(self) -> None:
        self.panels: dict = {}

    def status_line(self, vori_state: str) -> str:
        return f"vori {vori_state}"


class Stub:
    swap_gap = VoiceSession.swap_gap
    adopt_transport = VoiceSession.adopt_transport
    _adopt_now = VoiceSession._adopt_now
    _wire_remote = VoiceSession._wire_remote
    # The recorded-explainer player (pages 3C) is not under test here.
    _wire_player = lambda self: None
    _wire_page_cues = lambda self: None
    _log = lambda self, *a, **k: None          # the RenderQueue's log sink
    _player_pause = lambda self, reason: None
    _on_remote_control = VoiceSession._on_remote_control
    _on_remote_text = VoiceSession._on_remote_text
    _set_mute = VoiceSession._set_mute
    _adopt_mode = VoiceSession._adopt_mode
    _discard_muted_capture = lambda self: None   # unmute flush: not under test here
    _set_speaker_mute = VoiceSession._set_speaker_mute
    _set_mic_mute = VoiceSession._set_mic_mute
    _mic_dictating = VoiceSession._mic_dictating
    _clear_composer_partial = VoiceSession._clear_composer_partial
    _publish_mic = VoiceSession._publish_mic
    _send_mute_ack = VoiceSession._send_mute_ack
    _leave_landing = VoiceSession._leave_landing
    mode = VoiceSession.mode
    _landing = False

    def __init__(self) -> None:
        self._shutdown = threading.Event()
        self.bridge = FakeBridge()
        self._turn_active = threading.Event()
        self._warming = False
        self.mouth = FakeMouth()
        self._utterance_in_flight = False
        self._pending_consent = None
        self._main_gate = None
        self._resume_timer = None
        self._pending_restart = None
        self.ears = FakeEars()
        self.mic_muted_by = "none"
        self._mic_held_open = False
        # muting the speaker drops the echo reference — pinned in
        # test_own_echo.py §5, and only a side effect from here
        self._forget_spoken = lambda: None
        self.ui = FakeUI(lambda: self.mouth.muted)
        self.ui.on_mode = lambda mode: self._set_speaker_mute(
            mode == ui.TEXT, door=self.ui.mode_door or "unknown")
        self._typed_q: queue.Queue = queue.Queue()
        self._active_transport: Transport = LocalTransport(self)
        self.screen = FakeScreen()
        self.typed: list[str] = []
        self.panel_inputs: list[tuple[str, str]] = []
        self._remote = None

    def _status(self) -> dict:
        return {"activity": "listening"}

    def _on_typed_line(self, text: str) -> None:
        self.typed.append(text)

    def _on_panel_input(self, label: str, text: str) -> None:
        self.panel_inputs.append((label, text))

    def _reprobe_posture(self, force: bool = False) -> None:
        pass

    def _clear_absence_evidence(self) -> None:
        pass

    def _on_mode_change(self, mode: str) -> None:
        pass


def _write_secret(td: str, value: str) -> str:
    path = os.path.join(td, "remote-secret")
    with open(path, "w") as fh:
        fh.write(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def session_msgs(fp: FakePhone, kind: str) -> list[dict]:
    return [m for m in fp.received
            if m.get("type") == "session" and m.get("kind") == kind]


def main() -> int:
    SECRET = "messages-secret"
    CFG.MUTE = False
    clock_now = {"t": 5000.0}
    with tempfile.TemporaryDirectory() as td, \
            FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        session = Stub()
        controller = RemoteController(
            base_url=srv.base_url, secret_path=secret_path,
            offer_poll_s=0.2, now=lambda: clock_now["t"])
        session._remote = controller
        session._wire_remote(controller)

        result = controller.open(1800)
        phone = PhoneLoop()
        fp = FakePhone(srv.base_url)
        phone.run(fp.connect(
            token=result.pairing.token, passcode=result.pairing.passcode,
            silence=True, answer_poll_interval_s=0.2, answer_giveup_s=15.0))

        # -- the hello burst -------------------------------------------------
        print(f"\n{BOLD}the hello burst paints reality first{OFF}\n")
        check(wait_for(lambda: len(session_msgs(fp, "capability")) >= 1),
              "the burst arrived",
              f"no capability confirm; received: {fp.received}")
        session_kinds = [m.get("kind") for m in fp.received
                        if m.get("type") == "session"][:3]
        check(session_kinds == ["mute_ack", "duration", "capability"],
              "mute state, remaining duration, capability — in that order, "
              "right after the hellos",
              f"first session messages were {session_kinds}")
        burst_ack = session_msgs(fp, "mute_ack")[0]
        check(burst_ack.get("muted") is False,
              "the burst's mute_ack carries the Mac's real state (unmuted)",
              f"burst mute_ack was {burst_ack}")
        burst_duration = session_msgs(fp, "duration")[0]
        check(abs(burst_duration.get("remaining_seconds", -1) - 1800) <= 2,
              f"...and the real remaining duration "
              f"({burst_duration.get('remaining_seconds')}s of 1800)",
              f"burst duration was {burst_duration}")
        check(session_msgs(fp, "capability")[0].get("display") is True,
              "...and echoes the phone's declared capability",
              f"capability confirm was {session_msgs(fp, 'capability')}")

        # -- phone-side mute: the MIC's door, and only the mic ---------------
        print(f"\n{BOLD}control/mic drives the microphone, and nothing else"
              f"{OFF}\n")
        acks_before = len(session_msgs(fp, "mute_ack"))
        phone.call(lambda: fp.send({"type": "control", "kind": "mic",
                                    "muted": True}))
        check(wait_for(lambda: session._mic_dictating() is False),
              "the phone's mic-mute closed the microphone",
              "the mic stayed open after control/mic muted=true")
        check(session.mode == ui.VOICE and session.mouth.muted is False,
              "...and left mode alone — a muted mic is not text mode",
              f"session.mode = {session.mode!r}")
        check(wait_for(lambda: any(
                m.get("muted") is True
                for m in session_msgs(fp, "mute_ack")[acks_before:])),
              "...and a mute_ack(muted=true) came back",
              "no mute_ack answered the phone's toggle")

        # Put the mic back before the next section: a mic the user muted BY HAND
        # stays muted when the speaker returns (that is the provenance rule),
        # and leaving it set would make the section below about the wrong
        # thing.
        phone.call(lambda: fp.send({"type": "control", "kind": "mic",
                                    "muted": False}))
        wait_for(lambda: session._mic_dictating() is True)

        # -- Mac-side mute: same machine, same ack ---------------------------
        print(f"\n{BOLD}a Mac-side /mute produces the same ack{OFF}\n")
        acks_before = len(session_msgs(fp, "mute_ack"))
        session._set_mute("on")         # the /mute door, Mac-side: the speaker
        check(session.mode == ui.TEXT and session.mouth.muted is True,
              "a Mac-side /mute is the speaker's switch — that IS text mode",
              f"session.mode = {session.mode!r}")
        session._set_mute("off")        # the /unmute door, Mac-side
        check(wait_for(lambda: any(
                m.get("muted") is False
                for m in session_msgs(fp, "mute_ack")[acks_before:])),
              "a Mac-side unmute reached the phone as mute_ack(muted=false)",
              "no mute_ack for the Mac-side unmute")
        check(session.mode == ui.VOICE,
              "and the speaker came back with it",
              f"session.mode = {session.mode!r}")

        # -- speaker: the output gate AND the mode door (state/26 → state/58)
        print(f"\n{BOLD}control/speaker flips the output gate and the mode{OFF}\n")
        phone.call(lambda: fp.send({"type": "control", "kind": "speaker",
                                    "muted": True}))
        check(wait_for(lambda: session.mouth.muted is True),
              "the phone's speaker-mute flips Mouth.muted — one output "
              "machine",
              f"mouth.muted = {session.mouth.muted!r}")
        check(session.mode == ui.TEXT,
              "...which IS text mode — the same fact, not a second one "
              "kept in step with it (modeone)",
              f"session.mode = {session.mode!r}")
        check(session.ui.mode == session.mode,
              "...and the interface reads the identical thing",
              f"ui.mode = {session.ui.mode!r}")
        phone.call(lambda: fp.send({"type": "control", "kind": "speaker",
                                    "muted": False}))
        check(wait_for(lambda: session.mouth.muted is False),
              "...and unmuting flips Mouth.muted back",
              f"mouth.muted stayed {session.mouth.muted!r}")
        check(session.mode == ui.VOICE,
              "...and returns the session to voice mode",
              f"session.mode = {session.mode!r}")

        # -- duration ticks on a fake clock ----------------------------------
        print(f"\n{BOLD}duration ticks on a fake clock{OFF}\n")
        sent_before = len(session_msgs(fp, "duration"))
        clock_now["t"] += CFG.REMOTE_DURATION_TICK_S + 1
        check(wait_for(lambda: len(session_msgs(fp, "duration")) > sent_before),
              "a tick's worth of fake time produced a fresh duration message",
              "no duration message after the tick interval passed")
        latest = session_msgs(fp, "duration")[-1]
        expect = 1800 - (CFG.REMOTE_DURATION_TICK_S + 1)
        check(abs(latest.get("remaining_seconds", -1) - expect) <= 2,
              f"...with the clock's own remaining "
              f"({latest.get('remaining_seconds')}s ≈ {expect}s)",
              f"latest duration was {latest}, expected ≈{expect}")

        controller.off()
        controller.stop()
        phone.run(fp.close())
        phone.stop()

    CFG.MUTE = False
    print(f"\n{BOLD}summary{OFF}")
    if _fails:
        print()
        for f in _fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}one mute machine, and the phone always knows the truth{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
