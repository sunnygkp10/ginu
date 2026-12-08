#!/usr/bin/env python3
"""The muted-speech nudge: once, only for a mute the user did not choose.
the user "if I muted the mic or the speaker myself, play
nothing, ever, however long it lasts" — the user mutes on purpose in crowds and
still wants the replies. So the refusal side is most of this file: every
door the user can mute through stays silent through ten seconds of talking, and
only the absence park — the system muting them — earns the one nudge.

Also pins the privacy half: the nudge reads `Ears.voiced_run_s`, a number
derived from per-frame VAD that already exists; nothing here sends or
transcribes audio.

Run:  uv run scripts/test_muted_speech_nudge.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vori import clock  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> None:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")


class Writer:
    def __init__(self) -> None:
        self.d: dict = {"muted_speech_nudge": 0}

    def update(self, fn, kind=None, payload=None) -> None:
        fn(self.d)


class Mouth:
    muted = False


class TalkingEars:
    run = 0.0

    def voiced_run_s(self) -> float:
        return self.run


class Session:
    _mute_by = VoiceSession._mute_by
    _check_muted_speech = VoiceSession._check_muted_speech
    _mic_dictating = VoiceSession._mic_dictating

    def __init__(self) -> None:
        self.mouth = Mouth()
        self.ears = TalkingEars()
        self.mic_muted_by = "none"
        self._mic_held_open = False
        self._named_since = None
        self._muted_speech_nudged_for = None
        self._state_session = Writer()
        self.logged: list[str] = []

    def _log(self, line: str) -> None:
        self.logged.append(line)

    # The three shapes a mute can leave behind, as `_adopt_mode` and
    # `_set_mic_mute` leave them.
    def speaker_off(self, door: str) -> None:
        self.mouth.muted = True
        if self.mic_muted_by != "user":
            self.mic_muted_by = "system"
        self._named_since = {"door": door, "at": clock.wall() + len(door)}

    def mic_off_by_hand(self) -> None:
        self.mic_muted_by = "user"

    def talk(self, seconds: float) -> int:
        self.ears.run = seconds
        self._check_muted_speech()
        return self._state_session.d["muted_speech_nudge"]


def his_own_mutes_are_silent() -> None:
    print(f"\n{BOLD}a mute the user chose never sounds, however long the user talks{OFF}\n")
    for door in ("speaker", "mute-key", "command", "typed", "boot"):
        s = Session()
        s.speaker_off(door)
        check(s._mute_by() == "user" and s.talk(10.0) == 0,
              f"speaker off via {door!r}: silent",
              f"speaker off via {door!r} nudged the user ({s._mute_by()})")
    s = Session()
    s.mic_off_by_hand()
    check(s._mute_by() == "user" and s.talk(10.0) == 0,
          "mic muted by the user's own button, speaker on: silent",
          "the user's own mic mute nudged them")
    s = Session()
    s.mic_off_by_hand()
    s.speaker_off("absence")
    check(s._mute_by() == "user" and s.talk(10.0) == 0,
          "the user's mic mute stays their even when the park lands on top: silent",
          "the park turned the user's own mic mute into an automatic one")


def the_automatic_mute_nudges_once() -> None:
    print(f"\n{BOLD}the absence park nudges once, after a few seconds of "
          f"voice{OFF}\n")
    s = Session()
    check(s._mute_by() == "", "nothing muted reads as nobody",
          f"an open session reads as {s._mute_by()!r}")
    s.speaker_off("absence")
    check(s._mute_by() == "auto", "the park reads as automatic",
          f"the park reads as {s._mute_by()!r}")
    check(s.talk(1.5) == 0, "a word or a cough does not nudge",
          "nudged on a second and a half")
    check(s.talk(CFG.MUTED_SPEECH_NUDGE_S) == 1,
          f"{CFG.MUTED_SPEECH_NUDGE_S:.0f} s of voice nudges",
          "no nudge after a sustained run of voice")
    check(3.0 <= CFG.MUTED_SPEECH_NUDGE_S <= 5.0,
          "the threshold sits inside the 3-5 s the user asked for",
          f"threshold {CFG.MUTED_SPEECH_NUDGE_S} outside 3-5 s")
    check(s.talk(20.0) == 1 and s.talk(30.0) == 1,
          "...and never again in the same episode",
          "the nudge repeated inside one mute")
    # Unparked, then parked again: a new episode.
    s.mouth.muted = False
    s.mic_muted_by = "none"
    s._named_since = None
    check(s.talk(10.0) == 1, "unmuted: nothing", "nudged with nothing muted")
    s.speaker_off("absence")
    s._named_since["at"] += 100
    check(s.talk(5.0) == 2, "a fresh park earns one fresh nudge",
          "a second park never nudged")


def ears_measure_runs_from_vad_only() -> None:
    print(f"\n{BOLD}the run is measured from frames already judged{OFF}\n")
    e = Ears.__new__(Ears)
    e._last_voiced_at = 0.0
    e._voiced_run_from = 0.0
    check(e.voiced_run_s() == 0.0, "nothing heard: no run",
          "a run with nothing heard")
    now = clock.now()
    e._voiced_run_from = now - 4.2
    e._last_voiced_at = now - 0.1
    check(abs(e.voiced_run_s() - 4.1) < 0.05,
          "a run still going reads its length",
          f"run read {e.voiced_run_s()}")
    e._last_voiced_at = now - CFG.MUTED_SPEECH_GAP_S - 0.5
    check(e.voiced_run_s() == 0.0,
          "a run that has gone quiet reads as over",
          "a finished run still counts toward the nudge")


def main() -> int:
    his_own_mutes_are_silent()
    the_automatic_mute_nudges_once()
    ears_measure_runs_from_vad_only()
    print()
    if _fails:
        print(f"{RED}{len(_fails)} failed{OFF}")
        return 1
    print(f"{GREEN}all passed{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
