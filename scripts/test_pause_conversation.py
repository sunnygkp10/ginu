#!/usr/bin/env python3
"""Pause holds the conversation, not the work.

While paused: the mic is deaf and the speaker silent, nothing is written
into the conversation pane, and the model still gets every background task
update, owned-work nudge and watcher line, so it keeps verifying, merging
and spawning. What it says goes to held rows on the machine channel. On
unpause: ONE divider that names where the pause began and ended, then ONE
spoken summary turn built from what was held.

The key assertion is in §1: a task update delivered while paused reaches the
model and produces no conversation-pane line. It runs a real `_send_turn`
against a fake bridge and pages the real `conversation.history` query, so
the reload path is covered as well as the live one.

Run:  python scripts/test_pause_conversation.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-pauseconvo-")
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")
os.environ["VORI_DROP_LOG_PATH"] = os.path.join(_tmp, "drop-log.jsonl")

from vori import cli_bridge, clock, conversation_query, outbound, pause, ui  # noqa: E402
from vori.config import CFG                                        # noqa: E402
from vori.session import VoiceSession                              # noqa: E402

CFG.DROP_LOG_PATH = os.environ["VORI_DROP_LOG_PATH"]
# Off on purpose: §1 reads the real turn ledger back through
# `conversation.history`, and `_log_turn` writes nothing under incognito.
# Everything lands under the scratch VORI_HOME above.
CFG.INCOGNITO = False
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


class Mouth(SimpleNamespace):
    def __init__(self) -> None:
        super().__init__(
            is_speaking=False, muted=False, first_audio_at=None,
            first_text_queued_at=None, bed_running=False,
            delivery_fault=lambda: "", output_held=False,
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None, said=[], stops=[],
            beds=[])
        self.say = lambda text, *a, **k: self.said.append(text)
        self.stop = lambda salvage=False: self.stops.append(salvage)
        self.stop_bed = lambda: None
        self.start_bed = lambda: self.beds.append(True)
        self.play_audio = lambda a: None
        self.mark_turn_start = lambda: None
        self.duck = lambda: None
        self.unduck = lambda: None
        self.resume = lambda: None
        self.drop_salvage = lambda: None


class Bridge:
    """The CLI process: records what the model was handed, and answers
    each turn with one sentence through `_emit`, as the real reader does."""
    alive = True
    platform = "claude"

    def __init__(self, sess: VoiceSession) -> None:
        self.sess = sess
        self.payloads: list[str] = []
        self.replies: list[str] = []

    def send(self, payload: str):
        self.payloads.append(payload)
        reply = self.replies.pop(0) if self.replies else "Done."
        self.sess._emit(reply)
        return None

    def wait_for_turn(self, timeout=600.0, turn=None):
        return cli_bridge.Turn(text_blocks=[], tool_calls=[])

    def interrupt(self) -> None:
        pass


CONV = "conv-pauseconvo"


def session() -> tuple[VoiceSession, Bridge]:
    pause.clear()
    pause.clear_reports_paused()
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()
    sess.ears = SimpleNamespace(quiet_for=99.0, input_level=0.0,
                                 capturing=False)
    sess.ui.set_mode(ui.VOICE, announce=False, door="test")
    sess._continuity_decision = SimpleNamespace(conversation_id=CONV)
    sess._log = lambda *a, **k: None
    bridge = Bridge(sess)
    sess.bridge = bridge
    # The resume hop runs inline, so a test reads its result on the next
    # line instead of racing a daemon thread.
    sess._start_resume_delivery = (
        lambda since, runner=None, thread_name="":
        (runner or sess._resume_from_pause)(since))
    return sess, bridge


def history_texts() -> list[str]:
    """What the conversation pane would page back in on a reload: the real
    `conversation.history` query over the real turn ledger."""
    handlers: dict = {}

    class Reg:
        def query(self, name, params=None):
            def deco(fn):
                handlers[name] = (fn, params)
                return fn
            return deco

        def command(self, name, params=None):
            return lambda fn: fn

    conversation_query.register(Reg(), lambda: CONV)
    fn, params = handlers["conversation.history"]
    return [t["text"] for t in fn(params())["turns"]]


def write_streams() -> None:
    streams = pathlib.Path(os.environ["VORI_HOME"]) / "vault" / "streams"
    streams.mkdir(parents=True, exist_ok=True)
    now = time.time()
    p = streams / "remote.md"
    ago = 9 * 86400
    p.write_text(
        f"---\nname: Remote\nslug: remote\nkind: loose\n"
        f"project: ''\nstate: owned\nowned_at: {now - ago}\n"
        f"parked_at: 0.0\ndone_at: 0.0\ndone_when: 'it ships'\n"
        f"touched_at: {now - ago}\n---\n\nRemote\n")
    os.utime(p, (now - ago, now - ago))


def run_loop_until(sess: VoiceSession, cond, timeout: float = 4.0) -> bool:
    """The real `_outbound_loop`, on its own thread, until `cond()` holds
    or `timeout` passes."""
    sess._shutdown.clear()
    t = threading.Thread(target=sess._outbound_loop, daemon=True)
    t.start()
    deadline = time.monotonic() + timeout
    ok = False
    while time.monotonic() < deadline:
        if cond():
            ok = True
            break
        time.sleep(0.05)
    sess._shutdown.set()
    t.join(2.0)
    return ok


try:
    # -----------------------------------------------------------------------
    print("\n\033[1m1. a task update while paused reaches the model and "
          "writes nothing into the conversation pane\033[0m")
    sess, bridge = session()
    before = len(sess.ui.conversation.lines)
    sess._set_paused(True, "test")
    check("entering pause writes nothing into the conversation pane",
          sess.ui.conversation.lines[before:], [])
    bridge.replies = ["Merged lane1 into main and started lane2."]
    sess._outbound.push(
        "the 'lane1' task finished: built and tested",
        source=outbound.TASK, tag="lane1", via_model=True, ttl=0.0,
        ref="finished")
    check("the driving door takes the update while paused",
          sess._deliver_driving_item(), True)
    check("...and it reached the model",
          any("'lane1' task finished" in p for p in bridge.payloads), True)
    check("...nothing was spoken", sess.mouth.said, [])
    check("...the update produced no conversation-pane line",
          sess.ui.conversation.lines[before:], [])
    check("...what the model said is a held row on the machine channel",
          [e["text"] for e in sess.ui.machine.lines if e["kind"] == "held"],
          ["Merged lane1 into main and started lane2."])
    check("...and a reload's conversation.history does not page the silent "
          "turn back into the pane",
          [t for t in history_texts() if "lane1" in t], [])

    # -----------------------------------------------------------------------
    print("\n\033[1m2. the owned-work nudge still reaches the model while "
          "paused — once per stretch of lane news\033[0m")
    write_streams()
    sess, bridge = session()
    sess._set_paused(True, "test")
    sess._last_turn_at = clock.now() - CFG.DREAMER_IDLE_S - 1
    sess._owned_nudge_at = 0.0
    sent_silent: list = []
    real_send = sess._send_turn

    def spy(text, *a, **k):
        sent_silent.append((text, k.get("silent")))
        real_send(text, *a, **k)

    sess._send_turn = spy
    got = run_loop_until(sess, lambda: bool(sent_silent))
    check("an idle pause with owned work and nothing running nudges the "
          "model", got, True)
    check("...silently, naming the owned entry",
          [(("'Remote'" in t), s) for t, s in sent_silent], [(True, True)])
    check("...and nothing reached the conversation pane or the speaker",
          ([ln for ln in sess.ui.conversation.lines
            if "Remote" in str(ln)], sess.mouth.said), ([], []))
    # Its own silent turn re-arms the ordinary rule (`_last_turn_at` moved).
    # Under a pause that must NOT re-nudge every idle window all night.
    # Played as it happens for real: the nudge, then the model's silent
    # turn after it, then another idle window.
    sent_silent.clear()
    sess._owned_nudge_at = clock.now() - 2 * CFG.DREAMER_IDLE_S
    sess._last_turn_at = clock.now() - CFG.DREAMER_IDLE_S - 1
    run_loop_until(sess, lambda: bool(sent_silent), timeout=1.5)
    check("without new lane news the same pause is not nudged again",
          sent_silent, [])
    sess._note_lane_news()
    got = run_loop_until(sess, lambda: bool(sent_silent))
    check("...a lane finishing re-arms it", got, True)

    # -----------------------------------------------------------------------
    print("\n\033[1m3. unpause: one divider, then one spoken summary built "
          "from what was held\033[0m")
    sess, bridge = session()
    before = len(sess.ui.conversation.lines)
    sess._set_paused(True, "test")
    bridge.replies = ["Merged lane1 into main and started lane2."]
    sess._outbound.push(
        "the 'lane1' task finished: built and tested",
        source=outbound.TASK, tag="lane1", via_model=True, ttl=0.0,
        ref="finished")
    sess._deliver_driving_item()
    n_payloads = len(bridge.payloads)
    started = time.time() - 2 * 3600 - 5 * 60
    sess._pause_started_at = started
    bridge.replies = ["While you were away I merged lane1 and started lane2."]
    sess._set_paused(False, "test")
    new = sess.ui.conversation.lines[before:]
    marks = [ln for ln in new if ln.get("kind") == ui.KIND_MARK]
    check("exactly one pause mark in the pane", len(marks), 1)
    begin = time.strftime("%H:%M", time.localtime(started))
    check("...naming when the pause began",
          begin in (marks[0]["text"] if marks else ""), True)
    check("...and how long it held",
          "2h 05m" in (marks[0]["text"] if marks else ""), True)
    check("...and it is the first thing written since pausing",
          new[0].get("kind") if new else None, ui.KIND_MARK)
    resume = bridge.payloads[n_payloads:]
    check("exactly one model turn on unpause", len(resume), 1)
    check("...built from the held lines",
          "Merged lane1 into main and started lane2." in
          (resume[0] if resume else ""), True)
    check("...asking for one short spoken summary",
          "summary" in (resume[0] if resume else "").lower(), True)
    check("...and it is spoken, not silent",
          sess.mouth.said,
          ["While you were away I merged lane1 and started lane2."])
    check("the held buffer is spent, not carried into the next pause",
          sess._pause_held, None)

    # The double: the first loop tick after unpause
    # fired an owned nudge as its own spoken turn, ahead of the summary.
    sess._last_turn_at = clock.now() - CFG.DREAMER_IDLE_S - 1
    sess._maybe_nudge_owned_work()
    check("no owned nudge of its own right after the summary",
          [i.ref for i in sess._outbound.snapshot()], [])

    # -----------------------------------------------------------------------
    print("\n\033[1m4. the summary waits for a silent turn still running "
          "rather than cutting it\033[0m")
    sess, bridge = session()
    sess._set_paused(True, "test")
    sess._hold("Rebasing lane3 onto main.")
    sess._turn_active.set()
    sess._turn_silent = True
    sess._start_resume_delivery = VoiceSession._start_resume_delivery.__get__(sess)
    sess._set_paused(False, "test")
    time.sleep(0.6)
    check("nothing is sent while the silent turn is still running",
          bridge.payloads, [])
    check("...and the loop treats the resume as holding the floor",
          sess._resuming, True)
    sess._turn_silent = False
    sess._turn_active.clear()
    deadline = time.monotonic() + 3
    while not bridge.payloads and time.monotonic() < deadline:
        time.sleep(0.05)
    check("once it ends, the summary goes", len(bridge.payloads), 1)
    deadline = time.monotonic() + 2
    while sess._resuming and time.monotonic() < deadline:
        time.sleep(0.05)
    check("...and the floor is released", sess._resuming, False)

    # -----------------------------------------------------------------------
    print("\n\033[1m5. a pause with nothing held and nothing to report stays "
          "silent on unpause\033[0m")
    sess, bridge = session()
    before = len(sess.ui.conversation.lines)
    sess._set_paused(True, "test")
    sess._set_paused(False, "test")
    check("no model turn", bridge.payloads, [])
    check("...still exactly one divider",
          [ln.get("kind") for ln in sess.ui.conversation.lines[before:]],
          [ui.KIND_MARK])

    # -----------------------------------------------------------------------
    print("\n\033[1m6. the speaker stays silent under pause — no thinking "
          "bed under a silent turn\033[0m")
    sess, bridge = session()
    sess._set_paused(True, "test")
    sess._turn_silent = True
    sess._turn_active.set()
    sess._last_audio_at = clock.now() - 60
    t = threading.Thread(target=sess._silence_watchdog, daemon=True)
    t.start()
    time.sleep(0.6)
    sess._turn_active.clear()
    t.join(2)
    check("the bed never started", sess.mouth.beds, [])
finally:
    pause.clear()
    pause.clear_reports_paused()

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
