#!/usr/bin/env python3
"""B2 (and its self-mute
amendment): the outbound gate learns whose item it's holding.

Two gates used to hold EVERYTHING `OutboundQueue` carries, without asking
who the item was for:
  - `_outbound_loop`'s `if self._paused: continue` (session.py) — the
    `nightwatch` failure: 53 minutes paused, three tasks finished, nothing
    merged. A pause is meant to stop the talking, not the working.
  - `Pacing.muted` (outbound.py) — the notifygap failure: it
    trips after `OUTBOUND_IGNORED_LIMIT` (2) unanswered unprompted
    deliveries, and `_outbound_loop` then froze *everything* behind it,
    including task finishes nobody was ever "answering" in the first
    place. Four tasks finished; only the first was ever announced.
Both are the same shape: a fact the model owes ITSELF (a finished task, a
report) was gated exactly like a line that needs the user listening. The fix,
in both files: `OutboundQueue.take_driving()` (outbound.py) and
`_deliver_driving_item` (session.py) open one door through both gates for
TASK/REPORT items only — never a fresh permission ask (`ref ==
"permission"`); nobody is there to answer one, paused or muted.

Pins USER-VISIBLE behaviour, not the boolean, per the brief's warning
about `test_pause.py`'s scar: a driving item delivered during pause must
actually run a turn that calls tools, with a real, checkable side effect
(a git merge, not a mock call count) — while nothing reaches the speaker
or the conversation panel. A driving item delivered while muted must keep
reaching `_send_turn`, repeatedly, past the point the old gate gave up.

Scenario 1 also covers B3's change to what used to happen next: the
sentence gate 2 caught while paused used to be dropped outright; now
`_deliver_driving_item` passes `silent=True` down to `_send_turn`, and
`_emit` records it as a `held` row in the machine channel instead — see
`test_silent_turn.py` for the primitive on its own.

Run:  .venv/bin/python scripts/test_outbound_gate.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-outbound-gate-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

from vori import cli_bridge, outbound, pause, ui                   # noqa: E402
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


def git(*args: str, cwd: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout


class Mouth(SimpleNamespace):
    """Records every call that would make a sound or cut one."""

    def __init__(self) -> None:
        super().__init__(
            is_speaking=False, muted=False, first_audio_at=None,
            delivery_fault=lambda: "",
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None, said=[], stops=[], ducks=[])
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: self.stops.append(salvage)
        self.duck = lambda: self.ducks.append("duck")
        self.unduck = lambda: self.ducks.append("unduck")
        self.stop_bed = lambda: None
        self.play_audio = lambda a: None
        self.resume = lambda: None
        self.drop_salvage = lambda: None
        self.mark_turn_start = lambda: None


def session() -> VoiceSession:
    pause.clear()
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()
    sess.ears = SimpleNamespace(
        resolve_chunks=lambda futs: ("hello there", 0.0, 0),
        transcribe=lambda audio: ("", 0.0),
        input_level=0.0, echo_floor=0.001, coupled=False, quiet_for=99.0,
        rhythm=None, turn_model=SimpleNamespace(log=lambda *a, **k: None),
        submit_owner_embed=lambda voice: None,
    )
    # A voice session is one fact now, not three: the speaker is on
    # (modefix2/modeone — `mode` is a read of `Mouth.muted`, and the stub
    # above boots unmuted). There is no `sess.mode` to assign and no
    # `CFG.MUTE` beside it to keep in step.
    sess.mouth.muted = False
    return sess


def run_loop(sess: VoiceSession, seconds: float) -> threading.Thread:
    t = threading.Thread(target=sess._outbound_loop, daemon=True)
    t.start()
    time.sleep(seconds)
    return t


def stop_loop(sess: VoiceSession, t: threading.Thread) -> None:
    sess._shutdown.set()
    t.join(timeout=2)


try:
    # -------------------------------------------------------------------
    print("\n\033[1m1. paused: a TASK-sourced item still runs a turn that "
          "calls tools — with a real side effect — and nothing reaches "
          "the speaker or the panel\033[0m")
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

    class Bridge:
        """Stands in for the CLI process. `send` is where the model would
        stream tool calls and text — here it performs one real tool call
        (a git merge, with an observable effect on disk) and emits the
        sentence it would have said, so the turn exercises exactly the
        same gated paths (`_on_tool_use`, `_emit`) a live turn would."""
        alive = True

        def __init__(self, sess: VoiceSession, repo: str) -> None:
            self._sess = sess
            self._repo = repo

        def send(self, payload: str) -> None:
            self._sess._on_tool_use("Bash", {"command": "git merge feature"})
            git("merge", "-q", "feature", cwd=self._repo)
            self._sess._emit("Merged the feature branch into main.")

        def wait_for_turn(self, timeout=600.0, turn=None):
            return cli_bridge.Turn(
                text_blocks=["Merged the feature branch into main."],
                tool_calls=[("Bash", {"command": "git merge feature"})])

    sess.bridge = Bridge(sess, repo)
    sess._set_paused(True, "test")
    # The pause banner itself is a conversation-channel mark (notes/
    # pausehang-analysis.md §6 fix 3c) — a real, intentional line about the
    # room, not something this test is checking. Snapshotted here so the
    # assertion below is about what the DRIVING ITEM's delivery adds, not
    # about setup that happened one statement earlier.
    conv_before = len(sess.ui.conversation.lines)
    panel_events: list = []
    sess.ui.on_conversation = lambda what, payload: panel_events.append((what, payload))

    sess._outbound.push(
        "the 'merge-lane' task finished — ready to merge",
        source=outbound.TASK, priority=10, tag="merge-lane",
        via_model=True, ttl=0.0, ref="finished")

    t = run_loop(sess, 1.5)
    stop_loop(sess, t)

    check("the merge actually happened — feature.txt landed on main",
          os.path.exists(os.path.join(repo, "feature.txt")))
    check("...and main's own history carries the feature commit, not just "
          "a file on disk",
          "feature work" in git("log", "--oneline", "main", cwd=repo))
    check("nothing was spoken", sess.mouth.said, [])
    check("nothing reached the conversation panel",
          sess.ui.conversation.lines[conv_before:], [])
    check("...not even the tool trace, which stays fully suppressed",
          [e for e in panel_events if e[1].get("kind") == "tool"], [])
    # B3 (machine-channel.md §6.3): the sentence gate 2 caught is no longer
    # thrown away — it lands as a `held` row in the machine channel, the
    # model's own account of what it just did while nobody was listening.
    check("the held sentence landed in the machine channel, not dropped",
          [e for e in sess.ui.machine.lines if e["kind"] == "held"],
          [{"kind": "held", "text": "Merged the feature branch into main.",
            "status": "recovered"}])

    # -------------------------------------------------------------------
    print("\n\033[1m2. paused: a line for the user stays frozen — banked, "
          "narration, the attention poke, and a fresh permission ask\033[0m")
    sess = session()
    sent: list = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    sess._set_paused(True, "test")
    sess._outbound.push("an idea nobody asked for", source=outbound.BANKED)
    sess._outbound.push("the 'x' task went on to compile",
                        source=outbound.NARRATION, tag="x", ttl=120.0)
    sess._outbound.push("4 finished tasks unclosed", source=outbound.ATTENTION,
                        via_model=True, ref="attention_queue", tag="__attention__")
    sess._outbound.push("the 'y' task needs permission to force-push",
                        source=outbound.TASK, priority=50, tag="y",
                        via_model=True, ttl=0.0, ref="permission")
    # TASK/REPORT-sourced but never `via_model` — the wake report and
    # `Session.report`'s direct announcements speak straight to the mouth
    # and never touch the model, so they are a line for the user despite the
    # source, and stay frozen exactly like the four above.
    sess._outbound.push("we were asleep for a while", source=outbound.REPORT,
                        tag="__wake__")
    t = run_loop(sess, 1.2)
    stop_loop(sess, t)
    check("none of the five were taken — nothing reached the model",
          sent, [])
    check("...all five are still exactly where they were queued",
          len(sess._outbound), 5)

    # -------------------------------------------------------------------
    print("\n\033[1m3. the self-mute rule (outbound.py's `Pacing.muted`, "
          "OUTBOUND_IGNORED_LIMIT=2): a fifth consecutive unanswered "
          "finish is still announced\033[0m")
    sess = session()
    sent = []
    sess._send_turn = lambda text, *a, **k: sent.append(text)
    # Trip the freeze the way real, unanswered deliveries would — two
    # unprompted lines gone unanswered is exactly `OUTBOUND_IGNORED_LIMIT`.
    sess._pacing.spent()
    sess._pacing.spent()
    check("the self-mute freeze is tripped, as before",
          sess._pacing.muted, True)

    t = run_loop(sess, 0.0)
    for i in range(5):
        sess._outbound.push(
            f"the 't{i}' task finished", source=outbound.TASK, priority=10,
            tag=f"t{i}", via_model=True, ttl=0.0, ref="finished")
        deadline = time.time() + 3
        while len(sent) <= i and time.time() < deadline:
            time.sleep(0.02)
    check("all five consecutive finishes were announced despite the freeze "
          "— the old gate stopped after the first",
          len(sent), 5)
    check("...specifically the fifth, the one never heard before",
          "'t4'" in sent[4] if len(sent) > 4 else False)
    check("the freeze never lifted — this is the gate bypassing it, not a "
          "coincidence of timing", sess._pacing.muted, True)

    sess._outbound.push("an idea nobody asked for, muted or not",
                        source=outbound.BANKED)
    time.sleep(1.0)
    check("a banked line for the user stays frozen behind the same freeze — only "
          "driving items bypass it", len(sess._outbound), 1)
    check("...and nothing further was sent for it", len(sent), 5)
    stop_loop(sess, t)

    # -------------------------------------------------------------------
    print("\n\033[1m4. swapstall F4: a muted (not paused) session still "
          "raises the owned-work nudge\033[0m")
    sdir = os.path.join(os.environ["VORI_HOME"], "vault", "streams")
    os.makedirs(sdir, exist_ok=True)
    _now = time.time()
    with open(os.path.join(sdir, "design-system.md"), "w") as f:
        f.write(f"---\nname: Design system\nslug: design-system\nkind: loose\n"
                f"project: ''\nstate: owned\nowned_at: {_now - 864000}\n"
                f"parked_at: 0.0\ndone_at: 0.0\ndone_when: 'it ships'\n"
                f"touched_at: {_now - 864000}\n---\n\nDesign system\n")
    os.utime(os.path.join(sdir, "design-system.md"),
             (_now - 864000, _now - 864000))

    def owned_pushes(sess):
        pushed = []
        real = sess._outbound.push

        def spy(*a, **k):
            if str(k.get("tag", "")).startswith(("nightwatch:owned:",
                                                 "swap:owned:")):
                pushed.append(k["tag"])
            return real(*a, **k)
        sess._outbound.push = spy
        return pushed

    from vori import clock as _clock
    sess = session()
    sess._send_turn = lambda text, *a, **k: None
    pushed = owned_pushes(sess)
    sess._pacing._unanswered = 2
    sess._last_turn_at = _clock.now() - CFG.DREAMER_IDLE_S - 1
    check("pacing is muted, session is not paused", (sess._pacing.muted,
                                                     sess._paused), (True, False))
    t = run_loop(sess, 1.5)
    stop_loop(sess, t)
    check("one owned-work nudge was raised under the mute",
          len(pushed), 1)

    # -------------------------------------------------------------------
    print("\n\033[1m5. swapstall F6: deliveries nobody could hear do not "
          "latch the pacing muted\033[0m")
    for why, arm in (("speaker muted", lambda x: setattr(x.mouth, "muted", True)),
                     ("mic muted by user",
                      lambda x: setattr(x, "mic_muted_by", "user"))):
        sess = session()
        arm(sess)
        sess._deliver_outbound = lambda item, silent=False: None
        for i in range(3):
            sess._outbound.push(
                f"the 'l{i}' task finished", source=outbound.TASK, priority=10,
                tag=f"l{i}", via_model=True, ttl=0.0, ref="finished")
            sess._deliver_driving_item()
        check(f"{why}: three TASK finishes leave the pacing unmuted",
              sess._pacing.muted, False)
    sess = session()
    sess.mouth.muted = False
    sess.mic_muted_by = "none"
    sess._deliver_outbound = lambda item, silent=False: None
    for i in range(3):
        sess._outbound.push(
            f"the 'l{i}' task finished", source=outbound.TASK, priority=10,
            tag=f"l{i}", via_model=True, ttl=0.0, ref="finished")
        sess._deliver_driving_item()
    check("control: with the speaker on and the mic open it still counts",
          sess._pacing.muted, True)

    # -------------------------------------------------------------------
    print("\n\033[1m6. swapstall F7: a quiet tag mutes lines for the user, never "
          "the owned-work order\033[0m")
    sess = session()
    delivered = []
    sess._deliver_outbound = lambda item, silent=False: delivered.append(
        (item.tag, silent))
    sess._pacing.stand_down()
    sess._last_turn_at = _clock.now() - CFG.DREAMER_IDLE_S - 1
    check("stood down by a quiet tag, no unanswered count",
          (sess._pacing.muted, sess._pacing.ignored), (True, False))
    t = run_loop(sess, 1.8)
    stop_loop(sess, t)
    check("the owned-work nudge was delivered, silently",
          [d for d in delivered if d[0].startswith("nightwatch:owned:")],
          [("nightwatch:owned:design-system", True)])

    # -------------------------------------------------------------------
    print("\n\033[1m7. swapstall F8: the idle owned nudge re-arms while "
          "nothing moves\033[0m")
    sess = session()
    pushed = owned_pushes(sess)
    t0 = _clock.now()
    sess._last_turn_at = t0 - 3000
    sess._owned_nudge_at = t0 - 5 * 60          # nudged, model did nothing
    sess._maybe_nudge_owned_work()
    check("5 minutes after a nudge: still one nudge per quiet stretch",
          len(pushed), 0)
    sess._owned_nudge_at = t0 - CFG.OWNED_RENUDGE_S - 1
    sess._maybe_nudge_owned_work()
    check("20 minutes on, no movement, no turn: a second nudge",
          len(pushed), 1)
    check("and it was stamped, so the next tick is quiet",
          sess._owned_nudge_at > t0 - 5, True)
    sess._maybe_nudge_owned_work()
    check("one per window, not one per tick", len(pushed), 1)
    for _ in range(CFG.OWNED_RENUDGE_MAX + 2):
        sess._owned_nudge_at = _clock.now() - CFG.OWNED_RENUDGE_S - 1
        sess._maybe_nudge_owned_work()
    check("capped: re-nudges stop after OWNED_RENUDGE_MAX",
          len(pushed), CFG.OWNED_RENUDGE_MAX)
    sess._last_turn_at = _clock.now()
    sess._owned_nudge_at = 0.0
    sess._last_turn_at = _clock.now() - CFG.DREAMER_IDLE_S - 1
    n = len(pushed)
    sess._maybe_nudge_owned_work()
    check("a fresh quiet stretch starts the count again", len(pushed), n + 1)

    sess = session()
    sess._last_turn_at = _clock.now() - CFG.DREAMER_IDLE_S - 1
    sess._owned_nudge_at = 0.0
    sess._push_owned_nudge = lambda lead, **k: False   # nothing to pick
    sess._maybe_nudge_owned_work()
    check("a push that returned False is not stamped as a nudge",
          sess._owned_nudge_at, 0.0)

finally:
    pause.clear()

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
