#!/usr/bin/env python3
"""`session.py`'s end-of-turn failure branch (task/errwire) used to know
exactly one structured fact about a failed turn — `turn.auth_failed` — and
otherwise said "Something went wrong on my end." to every cause alike. It now
builds an `engine_errors.EngineFailure` from what the turn and bridge already
carry and calls `engine_errors.classify` for the real line — this is the
overlapping second copy of that judgment (the standalone `auth_failed`
branch) removed, so there is exactly one place that decides what a failed
turn says.

Drives `VoiceSession._send_turn` with the same fake `Bridge`/`Turn` harness
`scripts/test_turn_error_message.py` uses, across enough real causes to prove
the wiring — not just the one `engine_errors.classify` itself already proves
in `scripts/test_engine_errors.py`. Two cases (`classify` raising, and a
`binary_missing` failure — which nothing today constructs from a live turn,
since a missing CLI is caught before any turn exists, `session.run`) drive
the seam directly by monkeypatching `engine_errors.classify`, because there
is no other way to reach them through a `Turn`.

Run:  python scripts/test_turn_error_wiring.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="vori-turnerrwire-")
os.environ["VORI_HOME"] = os.path.join(_TMP, "home")

from vori import cli_bridge                                        # noqa: E402
from vori import engine_errors                                     # noqa: E402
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


def _result_detail(subtype: str, terminal_reason: str, result: str) -> str:
    """The same join `cli_bridge._format_error_detail` produces — built
    independently, like `test_engine_errors.py`'s own `_detail` helper, so a
    format drift there shows up as a real miss here."""
    return f"subtype={subtype} terminal_reason={terminal_reason} result={result!r}"


print("\n\033[1mauth expired (claude) -> classify's actionable line, not the generic one\033[0m")
sess = drive(is_error=True, auth_failed=True)
check("speaks classify's claude sign-in line",
      "Claude isn't signed in — open Engine settings and sign in again."
      in sess.mouth.said)
check("...and never the generic line",
      "Something went wrong on my end." in sess.mouth.said, False)

print("\n\033[1musage limit with a reset time (claude) -> the reset time reaches the voice\033[0m")
detail = _result_detail(
    "success", "api_error",
    "You've hit your session limit · resets 4:15pm (America/Denver)")
sess = drive(is_error=True, error_detail=detail)
check("says the usage-limit line",
      any("usage limit" in s for s in sess.mouth.said), True)
check("...carrying the actual reset time, not a canned one",
      any("4:15pm (America/Denver)" in s for s in sess.mouth.said), True)

print("\n\033[1mcodex auth error -> classify names Codex, not claude\033[0m")
sess = drive(platform="codex", is_error=True, auth_failed=True)
check("speaks classify's codex sign-in line",
      "Codex isn't signed in — open Engine settings and sign in again."
      in sess.mouth.said)

print("\n\033[1munrecognised error text -> the generic line, not a wrong guess\033[0m")
sess = drive(is_error=True, error_detail=_result_detail(
    "success", "api_error", "a completely novel failure mode nobody has seen"))
check("falls back to the generic line",
      "Something went wrong on my end." in sess.mouth.said)

print("\n\033[1mbinary_missing (a NOT_INSTALLED classification) is spoken, not swallowed\033[0m")
_orig_classify = engine_errors.classify
try:
    engine_errors.classify = lambda failure: engine_errors.EngineErrorMessage(
        kind=engine_errors.ErrorKind.NOT_INSTALLED,
        voice="Codex isn't installed on this machine.",
        text="The `codex` CLI (Codex) isn't installed, or isn't on PATH.",
        log_detail="binary_missing='codex'")
    sess = drive(platform="codex", is_error=True)
    check("speaks whatever classify returns for this kind, unmodified",
          "Codex isn't installed on this machine." in sess.mouth.said)
finally:
    engine_errors.classify = _orig_classify

print("\n\033[1mclassify raising -> the old generic line, never silence or a crash\033[0m")
_orig_classify = engine_errors.classify
try:
    def _boom(failure):
        raise RuntimeError("simulated classifier bug")
    engine_errors.classify = _boom
    sess = drive(is_error=True, auth_failed=True)
    check("still speaks the generic fallback line",
          "Something went wrong on my end." in sess.mouth.said)
    check("...not classify's own auth line, which never ran",
          any("signed in" in s for s in sess.mouth.said), False)
finally:
    engine_errors.classify = _orig_classify

print("\n\033[1mcontrol: an ordinary turn says nothing\033[0m")
sess = drive()
check("no failure line for a clean turn",
      any("went wrong" in s or "signed in" in s or "installed" in s
          for s in sess.mouth.said), False)

print(f"\n  {_results.count(False)} failures" if False in _results
      else "\n  ALL PASS")
sys.exit(1 if False in _results else 0)
