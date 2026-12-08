#!/usr/bin/env python3
"""B3: the silent turn primitive.

`_send_turn(text, from_user=False, silent=True)` runs a FULL turn — tools
called, work done — and produces ZERO conversation or speaker output. The
sentence it would have spoken becomes a `held` row in the machine slice
instead of being dropped (B2's `_deliver_driving_item` already proved the
drop was live: a paused driving item reached `_emit`'s gate 2 and the
sentence vanished. B3 is what happens at that gate now).

Pins USER-VISIBLE behaviour, not the `silent=True` flag itself: a silent
turn that performs a real action with an observable side effect (a git
merge) must leave the conversation panel and the audio output both empty,
and must leave exactly one `held` row — carrying the action's own one-line
account — in the machine slice. `status` defaults to `recovered` (B5 fills
in `left`/`stopped`).

Run:  .venv/bin/python scripts/test_silent_turn.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-silent-turn-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import cli_bridge, ui                                    # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.prompts import SILENT_TURN_WRAPPER                       # noqa: E402
from vori.session import VoiceSession                              # noqa: E402

CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = False
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.TURN_DEBOUNCE_MS = 0
CFG.DIAGNOSTICS = False
CFG.SHOW_TIMING = False
CFG.SHOW_COST = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def git(*args: str, cwd: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout


class Mouth(SimpleNamespace):
    def __init__(self) -> None:
        super().__init__(
            is_speaking=False, muted=False, first_audio_at=None,
            delivery_fault=lambda: "",
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None, said=[], stops=[])
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: None
        self.stop_bed = lambda: None
        self.start_bed = lambda: None
        self.play_audio = lambda a: None
        self.mark_turn_start = lambda: None


def session() -> VoiceSession:
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()
    # A voice session is one fact now, not three: the speaker is on
    # (modefix2/modeone — `mode` is a read of `Mouth.muted`, and the stub
    # above boots unmuted). There is no `sess.mode` to assign and no
    # `CFG.MUTE` beside it to keep in step.
    sess.mouth.muted = False
    return sess


print("\n\033[1m1. a silent turn runs the work and holds the sentence, "
      "not drops it\033[0m")

sess = session()

repo = tempfile.mkdtemp(dir=_tmp)
git("init", "-q", "-b", "main", cwd=repo)
git("config", "user.email", "t@example.com", cwd=repo)
git("config", "user.name", "test", cwd=repo)
with open(os.path.join(repo, "base.txt"), "w") as f:
    f.write("base\n")
git("add", "base.txt", cwd=repo)
git("commit", "-q", "-m", "base", cwd=repo)
git("checkout", "-q", "-b", "feature", cwd=repo)
with open(os.path.join(repo, "feature.txt"), "w") as f:
    f.write("feature\n")
git("add", "feature.txt", cwd=repo)
git("commit", "-q", "-m", "feature work", cwd=repo)
git("checkout", "-q", "main", cwd=repo)

_seen_payload: list[str] = []


class Bridge:
    """Stands in for the CLI process: one real tool call with an observable
    disk effect, then the sentence the model would have said."""
    alive = True

    def __init__(self, sess: VoiceSession, repo: str) -> None:
        self._sess = sess
        self._repo = repo

    def send(self, payload: str) -> None:
        _seen_payload.append(payload)
        self._sess._on_tool_use("Bash", {"command": "git merge feature"})
        git("merge", "-q", "feature", cwd=self._repo)
        self._sess._emit("Merged the feature branch into main.")

    def wait_for_turn(self, timeout=600.0, turn=None):
        return cli_bridge.Turn(
            text_blocks=["Merged the feature branch into main."],
            tool_calls=[("Bash", {"command": "git merge feature"})])


sess.bridge = Bridge(sess, repo)
sess._send_turn(
    "the 'merge-lane' task finished — ready to merge",
    from_user=False, silent=True)

check("the merge actually happened — feature.txt landed on main",
      os.path.exists(os.path.join(repo, "feature.txt")))
check("...and main's own history carries the feature commit",
      "feature work" in git("log", "--oneline", "main", cwd=repo))
check("the model was told the truth: nobody is listening this turn",
      SILENT_TURN_WRAPPER in _seen_payload[0])
check("nothing was spoken", sess.mouth.said, [])
check("nothing reached the conversation panel",
      sess.ui.conversation.lines, [])
held = [e for e in sess.ui.machine.lines if e["kind"] == "held"]
check("exactly one held row carries the action's one-line account",
      [e["text"] for e in held], ["Merged the feature branch into main."])
check("...defaulted to status 'recovered' — B5 fills in left/stopped",
      [e.get("status") for e in held], ["recovered"])

print("\n\033[1m2. a silent turn is silent on its own — not only because "
      "of `self._paused`\033[0m")

sess2 = session()
sent = []
sess2.bridge = SimpleNamespace(
    alive=True,
    send=lambda payload: (sent.append(payload),
                          sess2._emit("a sentence with nobody listening"))[-1],
    wait_for_turn=lambda timeout=600.0, turn=None: cli_bridge.Turn(
        text_blocks=["a sentence with nobody listening"], tool_calls=[]),
)
check("the session is not paused", sess2._paused, False)
sess2._send_turn("do a thing quietly", from_user=False, silent=True)
check("still nothing spoken, `_paused` never entered into it",
      sess2.mouth.said, [])
check("still held, not dropped",
      [e["text"] for e in sess2.ui.machine.lines if e["kind"] == "held"],
      ["a sentence with nobody listening"])

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
