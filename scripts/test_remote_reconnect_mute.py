#!/usr/bin/env python3
"""A remote drop and reconnect must leave the user exactly as muted as they were.
A phone whose network comes and goes could end up named-only — speaker off,
mic off, nothing pressed. The drops themselves moved nothing;
what moved it was the absence detector reading the drop as the user ignoring us:

    1. connection dropped
    2. "the room has gone quiet" nudge — into the dead peer
    3. a second one — two unanswered, `Pacing.muted`
    4. phone connected
    5. ◦ gone quiet — parked: speaker off, mic named-only

and, on the shorter drops, the silence clock that ran through the drop
fired a nudge seconds after the reconnect.
This drives the real `_wire_remote` hooks and the real absence verdict
against a stub, and asserts the refusal side: nothing gathered while the
phone was gone may park the user once it is back, and the mute switches come
back exactly as they were before the drop — their own mute included.

Run:  uv run scripts/test_remote_reconnect_mute.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

LOG_PATH = os.path.join(tempfile.mkdtemp(prefix="vori-reconnect-mute-"),
                        "remote-log.jsonl")
os.environ["VORI_REMOTE_LOG_PATH"] = LOG_PATH

from vori import clock, ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.outbound import Pacing  # noqa: E402
from vori.screen import LineBuffer  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.transport import LocalTransport  # noqa: E402

CFG.REMOTE_LOG_PATH = LOG_PATH
CFG.REMOTE_STATE_CLIENT = False
CFG.ABSENCE = True

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> None:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")


class FakeUI:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.tap = LineBuffer(200)

    def event(self, kind: str, text: str, level: int = 1) -> None:
        self.events.append((kind, text))


class FakeScreen:
    panels: dict = {}

    def status_line(self, state: str) -> str:
        return state


class FakeMouth:
    muted = False


class FakeEars:
    frames_since_bind = 500
    _last_voiced_at = 0.0


class FakePeer:
    def add_track(self, track) -> None:
        pass

    def on(self, kind, fn) -> None:
        pass

    on_track = None


class FakeRemote:
    """The controller surface `_wire_remote` reads and writes, no more."""

    audio_only_active = False

    def __init__(self) -> None:
        self.attached = False

    def indicator(self) -> str:
        return "connected" if self.attached else "waiting"

    def mark_display_dirty(self) -> None:
        pass

    def handle_gesture(self, msg) -> None:
        pass


class Session:
    _wire_remote = VoiceSession._wire_remote
    # The recorded-explainer player (pages 3C) is not under test here.
    _wire_player = lambda self: None
    _wire_page_cues = lambda self: None
    _log = lambda self, *a, **k: None          # the RenderQueue's log sink
    _player_pause = lambda self, reason: None
    _should_park_for_absence = VoiceSession._should_park_for_absence
    _absence_suspected = VoiceSession._absence_suspected
    _remote_audio_stranded = VoiceSession._remote_audio_stranded
    _remote_peer_returned = VoiceSession._remote_peer_returned
    _clear_absence_evidence = VoiceSession._clear_absence_evidence
    _mic_dictating = VoiceSession._mic_dictating
    mode = VoiceSession.mode

    def __init__(self, mic_muted_by: str = "none") -> None:
        self.ui = FakeUI()
        self.screen = FakeScreen()
        self.mouth = FakeMouth()
        self.ears = FakeEars()
        self._pacing = Pacing()
        self._pool = None
        self._last_nudge_at = 0.0
        self._last_audio_at = clock.now()
        self.mic_muted_by = mic_muted_by
        self._mic_held_open = False
        self._active_transport = LocalTransport(self)
        self._remote = None

    def _awaiting_worker_reports(self) -> bool:
        return False

    def _adopt_now(self, transport, still_wanted) -> None:
        self._active_transport = transport

    def _audio_is_local(self) -> bool:
        return isinstance(self._active_transport, LocalTransport)

    def _on_remote_control(self, msg) -> None:
        pass

    def _on_remote_text(self, msg) -> None:
        pass

    def _on_typed_line(self, text, preempt=True) -> None:
        pass


def rig(mic_muted_by: str = "none"):
    s = Session(mic_muted_by)
    remote = FakeRemote()
    s._remote = remote
    s._wire_remote(remote)
    return s, remote


def connect(s: Session, remote: FakeRemote) -> FakePeer:
    peer = FakePeer()
    remote.on_peer_built(peer)
    remote.attached = True
    remote.on_peer_connected(peer)
    return peer


def drop(remote: FakeRemote, peer: FakePeer) -> None:
    remote.attached = False
    remote.on_peer_closed(peer)


def nudge_into_the_drop(s: Session) -> None:
    """What `_outbound_loop` does on each nudge — spend, stamp, ask."""
    for _ in range(CFG.OUTBOUND_IGNORED_LIMIT):
        s._pacing.spent()
        s._last_nudge_at = clock.now()


def the_1243_sequence() -> None:
    print(f"\n{BOLD}nudges spent into a dropped phone do not park the user on "
          f"return{OFF}\n")
    s, remote = rig()
    peer = connect(s, remote)
    check(not isinstance(s._active_transport, LocalTransport),
          "the phone has the audio", "the phone never adopted")
    drop(remote, peer)
    check(s._remote_audio_stranded(),
          "a dropped phone holding the audio reads as stranded",
          "the drop is not recognised as stranded")
    check(not isinstance(s._active_transport, LocalTransport),
          "...and the audio stays on the phone (T12, unchanged)",
          "the drop moved the audio")

    nudge_into_the_drop(s)
    # Room sound after the nudge, still inside the drop.
    s.ears._last_voiced_at = clock.now() + 0.01
    check(not s._should_park_for_absence(),
          "no park verdict while the phone is gone",
          "parked on evidence gathered while the phone could not hear")

    # The drop lasted two minutes; the silence
    # clock has been running the whole time.
    s._last_audio_at = clock.now() - 125.0
    peer2 = connect(s, remote)
    check(not s._pacing.muted,
          "the reconnect clears the unanswered count",
          f"the drop's unanswered nudges survived the reconnect "
          f"({s._pacing._unanswered})")
    # The user's first words back: voiced audio after every nudge there was.
    s.ears._last_voiced_at = clock.now() + 0.02
    check(not (s._pacing.muted and s._should_park_for_absence()),
          "the user's first sound back does not park them",
          "the first sound after the reconnect parked the user")
    check(clock.now() - s._last_audio_at < 1.0,
          "the silence clock restarts at the reconnect, so no instant nudge",
          "the silence clock ran through the drop — a nudge fires on return")
    check(s.mic_muted_by == "none" and not s.mouth.muted
          and s.mode == ui.VOICE and s._mic_dictating(),
          "the user comes back unmuted, as they left",
          f"came back muted: mic={s.mic_muted_by} "
          f"speaker_muted={s.mouth.muted}")
    drop(remote, peer2)


def his_own_mute_survives() -> None:
    print(f"\n{BOLD}a mute the user set themselves comes back exactly as the user set it"
          f"{OFF}\n")
    s, remote = rig(mic_muted_by="user")
    peer = connect(s, remote)
    drop(remote, peer)
    connect(s, remote)
    check(s.mic_muted_by == "user" and not s._mic_dictating(),
          "the user's own mic mute is still their after the reconnect",
          f"the reconnect moved the user's mute: {s.mic_muted_by}")
    check(not s.mouth.muted, "...and the speaker the user left on is still on",
          "the reconnect muted the speaker")


def a_desk_session_is_never_stranded() -> None:
    print(f"\n{BOLD}waiting for a first phone is not stranded{OFF}\n")
    s, remote = rig()
    check(not s._remote_audio_stranded(),
          "remote open, nobody yet, audio local: nudges and parks run as before",
          "a desk session waiting for its first phone reads as stranded")


def main() -> int:
    the_1243_sequence()
    his_own_mute_survives()
    a_desk_session_is_never_stranded()
    print()
    if _fails:
        print(f"{RED}{len(_fails)} failed{OFF}")
        return 1
    print(f"{GREEN}all passed{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
