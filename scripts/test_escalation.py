#!/usr/bin/env python3
"""B5: the escalation rule, §6.7.

Three outcomes for a turn nobody heard — recovered, left, stopped — and the
thing under test is NOT the `status` field. The field is metadata for the
resume report; decision 3 is about what the QUEUE does next, and a test that
reads the field alone can pass while the queue behaviour is wrong in exactly
the way that matters. So each scenario asserts the downstream effect:

  a. recovered — the model fixed it itself; the next lane still ran.
  b. left      — it couldn't, nothing depended on it; the next lane still ran.
  c. stopped   — nothing else could run; the next lane did NOT run, no turn
                 fired at all, and it only ran once a human came back.

Everything goes through the real doors: `_deliver_driving_item` (the one
place a driving item reaches the model while paused), the real outbound
queue, and the real stripper — the `<escalate>` tag is streamed as model
text, so "the tag never reaches the mouth" is exercised rather than assumed.
The work is real git merges, so "the chain continued" means a commit landed,
not that a counter moved.

Run:  python scripts/test_escalation.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-escalation-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import cli_bridge, outbound, ui                          # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.session import VoiceSession                              # noqa: E402

CFG.INCOGNITO = True
CFG.UI_COMPONENTS = False
CFG.OUTBOUND = True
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


def git(*args: str, cwd: str, check_: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check_ and r.returncode != 0:
        raise RuntimeError(f"git {args}: {r.stderr}")
    return r.stdout


def repo_with_lanes() -> str:
    """A repo with two independent lanes waiting to merge, plus one that
    conflicts with main — the chain the scenarios below drive."""
    repo = tempfile.mkdtemp(dir=_tmp)
    git("init", "-q", "-b", "main", cwd=repo)
    git("config", "user.email", "t@example.com", cwd=repo)
    git("config", "user.name", "test", cwd=repo)
    write(repo, "base.txt", "base\n")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "base", cwd=repo)
    for lane in ("lane-one", "lane-two"):
        git("checkout", "-q", "-b", lane, cwd=repo)
        write(repo, f"{lane}.txt", f"{lane}\n")
        git("add", "-A", cwd=repo)
        git("commit", "-q", "-m", f"{lane} work", cwd=repo)
        git("checkout", "-q", "main", cwd=repo)
    return repo


def write(repo: str, name: str, body: str) -> None:
    with open(os.path.join(repo, name), "w") as f:
        f.write(body)


def merged(repo: str, lane: str) -> bool:
    return f"{lane} work" in git("log", "--oneline", "main", cwd=repo)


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
        self.drop_salvage = lambda: None


class Bridge:
    """One scripted reply per turn. `act` does the turn's real work; `reply`
    is streamed through `_on_model_text` in small chunks, so it goes through
    the same stripper a real reply does — tags and all."""
    alive = True

    def __init__(self, sess: VoiceSession, scripts: list) -> None:
        self._sess = sess
        self._scripts = list(scripts)
        self._last = ""
        self.payloads: list[str] = []

    def send(self, payload: str) -> None:
        self.payloads.append(payload)
        act, reply = self._scripts.pop(0) if self._scripts else (None, "")
        if act is not None:
            act()
        for i in range(0, len(reply), 7):
            self._sess._on_model_text(reply[i:i + 7])
        self._sess._on_block_end()
        self._last = reply

    def wait_for_turn(self, timeout=600.0, turn=None):
        return cli_bridge.Turn(text_blocks=[self._last], tool_calls=[])

    def stderr_tail(self):
        return []

    def interrupt(self):
        pass


def session(scripts: list) -> VoiceSession:
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()
    # A voice session is one fact now, not three: the speaker is on
    # (modefix2/modeone — `mode` is a read of `Mouth.muted`, and the stub
    # above boots unmuted). There is no `sess.mode` to assign and no
    # `CFG.MUTE` beside it to keep in step.
    sess.mouth.muted = False
    sess.bridge = Bridge(sess, scripts)
    sess._set_paused(True, door="test")
    # The pause banner is a conversation-channel mark (fix 3c) — real, but
    # setup noise as far as this file's "nothing reached the conversation
    # panel" checks are concerned; they are about what a silent driving-item
    # turn adds, not about the fixture entering pause to build itself.
    sess.ui.conversation.lines.clear()
    return sess


def queue_lane(sess: VoiceSession, lane: str) -> None:
    """A finished task, exactly as `_on_worker_event` queues one.

    Queued one at a time, between turns, because that is what happens: lanes
    finish minutes apart. Two pushed together are one delivery by design
    (`OutboundQueue._take_siblings` coalesces TASK siblings), which would
    make "the next lane still ran" untestable by making it the same turn.
    """
    sess._outbound.push(f"the '{lane}' task finished — ready to merge",
                        source=outbound.TASK, via_model=True, tag=lane,
                        ref="finished")


def held_rows(sess: VoiceSession) -> list[tuple[str, str]]:
    return [(e["text"], e.get("status", ""))
            for e in sess.ui.machine.lines if e["kind"] == ui.KIND_HELD]


# --------------------------------------------------------------------------
print("\n\033[1ma. recoverable — it fixes it itself, and the chain carries "
      "on\033[0m")

repo = repo_with_lanes()


def merge_one_recovering() -> None:
    """The §6.7(a) case: the obvious path fails, so it tries another itself
    rather than parking a question in an empty room."""
    git("merge", "--no-commit", "-q", "nonexistent-lane", cwd=repo,
        check_=False)                              # fails: no such branch
    git("merge", "-q", "lane-one", cwd=repo)       # the recovered path


sess = session([
    (merge_one_recovering,
     "The branch name was wrong; merged lane-one on the second try."),
    (lambda: git("merge", "-q", "lane-two", cwd=repo),
     "Merged lane-two."),
])
queue_lane(sess, "lane-one")

check("turn 1 ran", sess._deliver_driving_item())
check("...and did the work: lane-one is on main", merged(repo, "lane-one"))
check("the chain was not stopped", sess._chain_stop, "")
queue_lane(sess, "lane-two")
check("turn 2 ran — the next lane, on a later turn",
      sess._deliver_driving_item())
check("...and lane-two landed too", merged(repo, "lane-two"))
check("two turns, no more", len(sess.bridge.payloads), 2)
check("nothing was spoken across either", sess.mouth.said, [])
check("nothing reached the conversation panel", sess.ui.conversation.lines, [])
check("both accounts held, both `recovered`", held_rows(sess),
      [("The branch name was wrong; merged lane-one on the second try.",
        ui.HELD_RECOVERED),
       ("Merged lane-two.", ui.HELD_RECOVERED)])

# --------------------------------------------------------------------------
print("\n\033[1mb. not recoverable, nothing depends on it — left standing, "
      "and the next lane still runs\033[0m")

repo = repo_with_lanes()
# lane-one now conflicts with main: a merge that cannot complete.
write(repo, "lane-one.txt", "main's own version\n")
git("add", "-A", cwd=repo)
git("commit", "-q", "-m", "main touches the same file", cwd=repo)


def merge_one_conflicting() -> None:
    git("merge", "-q", "lane-one", cwd=repo, check_=False)
    git("merge", "--abort", cwd=repo, check_=False)


sess = session([
    (merge_one_conflicting,
     "lane-one conflicts with main and I can't judge which side wins; "
     "leaving it and carrying on. <escalate>left — lane-one conflicts on "
     "lane-one.txt</escalate>"),
    (lambda: git("merge", "-q", "lane-two", cwd=repo), "Merged lane-two."),
])
queue_lane(sess, "lane-one")

check("turn 1 ran", sess._deliver_driving_item())
check("...and lane-one did NOT merge — that's the failure",
      merged(repo, "lane-one"), False)
check("a `left` does not stop the chain", sess._chain_stop, "")
queue_lane(sess, "lane-two")
check("turn 2 ran — the next queued lane, on a later turn",
      sess._deliver_driving_item())
check("...and lane-two landed, which is the whole point of `left`",
      merged(repo, "lane-two"))
check("the model's account is held, stamped `left`",
      held_rows(sess)[0][1], ui.HELD_LEFT)
check("...and the tag itself never became text",
      "escalate" in held_rows(sess)[0][0], False)
check("the second lane's account is ordinary again",
      held_rows(sess)[1], ("Merged lane-two.", ui.HELD_RECOVERED))
check("nothing was spoken", sess.mouth.said, [])

# --------------------------------------------------------------------------
print("\n\033[1mc. chain-blocking — stop and wait, and NOTHING runs until a "
      "human is back\033[0m")

repo = repo_with_lanes()


def cannot_proceed() -> None:
    git("merge", "-q", "lane-one", cwd=repo, check_=False)
    git("merge", "--abort", cwd=repo, check_=False)


sess = session([
    (cannot_proceed,
     "The rebase left main mid-merge and every queued lane branches off it, "
     "so nothing else can run. <escalate>stopped — main is mid-merge and "
     "needs a human</escalate>"),
    # If the queue ever runs this, lane-two lands and the assertion below
    # catches it. It is here precisely so the failure is visible on disk.
    (lambda: git("merge", "-q", "lane-two", cwd=repo), "Merged lane-two."),
])
queue_lane(sess, "lane-one")

check("turn 1 ran", sess._deliver_driving_item())
check("the chain is stopped, with the model's reason",
      sess._chain_stop, "main is mid-merge and needs a human")
# The lane that queued up behind the stop — the one that would have run next.
queue_lane(sess, "lane-two")
check("the next queued item does NOT run", sess._deliver_driving_item(), False)
check("...and no second turn fired at all", len(sess.bridge.payloads), 1)
check("...and lane-two is still unmerged: nothing behind the stop ran",
      merged(repo, "lane-two"), False)
check("...and it is still queued, not thrown away",
      len(sess._outbound), 1)
check("ten more ticks of the loop change nothing",
      [sess._deliver_driving_item() for _ in range(10)], [False] * 10)
check("the stop is the last thing held, stamped `stopped`",
      held_rows(sess)[-1][1], ui.HELD_STOPPED)
check("still nothing spoken — a stop is shown, never announced",
      sess.mouth.said, [])
check("...and nothing reached the conversation panel",
      sess.ui.conversation.lines, [])
check("the stop is on the machine channel as a notice, for the resume report",
      any("[chain] stopped" in e["text"] for e in sess.ui.machine.lines))

print("\n  \033[1mc2. and it clears when a human comes back\033[0m")

sess.bridge._scripts = [(lambda: git("merge", "-q", "lane-two", cwd=repo),
                         "Merged lane-two.")]
sess._set_paused(False, door="test")
check("unpausing cleared the stop", sess._chain_stop, "")
# Unpausing also clears the outbound queue on its own thread — the resume
# report is re-derived from disk, never replayed (`_resume_from_pause`), so
# the item that was held is gone by design and this waits for that to
# happen rather than racing it. What is under test is the NEXT pause: a
# lane finishing after the user has been and gone must drive the model again.
time.sleep(0.3)
sess._set_paused(True, door="test")
queue_lane(sess, "lane-two")
check("a lane finishing in the next pause is queued", len(sess._outbound), 1)
check("...and it runs — the stop was the user's to clear, and they cleared it",
      sess._deliver_driving_item())
check("...and lane-two finally landed", merged(repo, "lane-two"))

print("\n\033[1md. the CHAIN_STOP flag is a real door, not decoration\033[0m")

repo = repo_with_lanes()
CFG.CHAIN_STOP = False
try:
    sess = session([
        (lambda: None,
         "nothing else can run. <escalate>stopped — blocked</escalate>"),
        (lambda: git("merge", "-q", "lane-two", cwd=repo), "Merged lane-two."),
    ])
    queue_lane(sess, "lane-one")
    check("turn 1 ran", sess._deliver_driving_item())
    check("the stop is still recorded and still phrased as a stop",
          held_rows(sess)[-1][1], ui.HELD_STOPPED)
    queue_lane(sess, "lane-two")
    check("...but with the flag off the queue keeps running",
          sess._deliver_driving_item())
    check("...and the work behind it happened", merged(repo, "lane-two"))
finally:
    CFG.CHAIN_STOP = True

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
