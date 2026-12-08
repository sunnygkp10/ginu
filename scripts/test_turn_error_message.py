#!/usr/bin/env python3
"""A failed turn used to say exactly one thing — "Something went wrong on my
end." — whatever actually went wrong. On a real Windows ARM64 box every turn
ended that way with nothing in the machine feed to say why, and the one
cause the CLI already tells us about structurally (`Turn.auth_failed`, set by
`cli_bridge._note_auth_failure` off a 401) was thrown away right alongside
everything else.

This checked the one upgrade `session.py`'s end-of-turn branch used to make
on its own: an auth-failed turn gets a short, actionable line instead of the
generic one. That branch is now `engine_errors.classify` (task/errwire) —
the exact wording it hands back is `scripts/test_engine_errors.py`'s job to
pin down; what this file still owns is that `_send_turn` actually calls it,
speaks its `voice` line, and falls back to the old generic line for anything
`classify` doesn't recognise. `scripts/test_turn_error_wiring.py` covers the
same seam with fake turns across more engines and causes, including
`classify` raising; the real reason for ANY `is_error` (auth or not) is
covered separately, in `cli_bridge`, by `scripts/test_cli_error_detail.py`.

Run:  python scripts/test_turn_error_message.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="vori-turnerr-")
os.environ["VORI_HOME"] = os.path.join(_TMP, "home")

from vori import cli_bridge                                        # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.session import VoiceSession                              # noqa: E402

CFG.INCOGNITO = False
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = False
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SPOKEN_ACKS = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.DIAGNOSTICS = False
CFG.SHOW_TIMING = False
CFG.SHOW_COST = False
CFG.KEEPWARM = False
CFG.TRANSCRIPT_DIR = _TMP

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class Mouth(SimpleNamespace):
    def __init__(self) -> None:
        super().__init__(
            is_speaking=False, muted=False, first_audio_at=None,
            delivery_fault=lambda: "",
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None, said=[])
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: None
        self.stop_bed = lambda: None
        self.start_bed = lambda: None
        self.play_audio = lambda a: None
        self.mark_turn_start = lambda: None
        self.drop_salvage = lambda: None


class Journal(list):
    def note_turn(self, payload: str, reply: str) -> None:
        self.append((payload, reply))


class Bridge:
    """Reduced to what `_send_turn` calls — see
    `scripts/test_superseded_turn.py` for the fuller version this borrows
    the shape of."""

    alive = True
    platform = "claude"

    def __init__(self, **flags) -> None:
        self._flags = flags
        self.handle: cli_bridge.Turn | None = None
        self.sent: list[str] = []

    def send(self, payload: str) -> cli_bridge.Turn:
        self.sent.append(payload)
        self.handle = cli_bridge.Turn(text_blocks=[], tool_calls=[], seq=1)
        return self.handle

    def wait_for_turn(self, timeout: float = 600.0, turn=None):
        assert self.handle is not None
        self.handle.text_blocks.append("")
        for name, value in self._flags.items():
            setattr(self.handle, name, value)
        return self.handle

    def interrupt(self) -> None:
        pass

    def stderr_tail(self, n: int = 10) -> list[str]:
        return []


def drive(platform: str = "claude", **flags):
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()
    sess.mouth.muted = False
    sess._ctxswap = Journal()
    sess._visuals_shown = []
    sess._show_visuals = lambda: sess._visuals_shown.append(list(sess._visuals))
    bridge = Bridge(**flags)
    bridge.platform = platform
    sess.bridge = bridge
    sess._send_turn("say something")
    return sess


print("\n\033[1mgeneric is_error keeps the generic line\033[0m")
sess = drive(is_error=True)
check("says the generic line",
      "Something went wrong on my end." in sess.mouth.said)
check("...and not the auth-specific one",
      any("signed in" in s for s in sess.mouth.said), False)

print("\n\033[1man auth-failed turn gets the actionable line\033[0m")
sess = drive(is_error=True, auth_failed=True)
check("says the claude-specific sign-in line",
      "Claude isn't signed in — open Engine settings and sign in again."
      in sess.mouth.said)
check("...and never the generic one — one diagnosis, not two",
      "Something went wrong on my end." in sess.mouth.said, False)

print("\n\033[1mthe same, on the codex platform\033[0m")
sess = drive(platform="codex", is_error=True, auth_failed=True)
check("names the actual platform rather than assuming claude",
      any("Codex isn't signed in" in s
          for s in sess.mouth.said), True)

print("\n\033[1mcontrol: an ordinary turn says nothing\033[0m")
sess = drive()
check("no failure line for a clean turn",
      any("went wrong" in s or "signed in" in s for s in sess.mouth.said),
      False)

print(f"\n  {_results.count(False)} failures" if False in _results
      else "\n  ALL PASS")
sys.exit(1 if False in _results else 0)
