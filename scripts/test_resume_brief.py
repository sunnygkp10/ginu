#!/usr/bin/env python3
"""T6 — the
since-you-left note on a resumed boot, and the fresh-boot pointer line, in
the vault boot brief push.

T3/T5 already wired `_boot_continuity`'s decision and the screen's own
`resumed`/`divider`/`unanswered` marks (`_emit_continuity_screen_rows`).
This covers the OTHER half of §9 step 8: what the model itself is told, via
`VoiceSession._continuity_brief_push`, which wraps `bootbrief.compose_boot_
brief`'s plain output before `start()` pushes it.

Each section names the mutation that would turn it red:
  1. `bootbrief.compose_since_you_left` — red if the gap wording, the
     "Since you left" band text, or the unanswered clause stopped
     appearing (or appeared when there was nothing unanswered).
  2. `bootbrief.compose_fresh_pointer` — red if the ended-how, the "ago"
     wording, or the transcript path stopped appearing.
  3. `VoiceSession._continuity_brief_push`, resumed — red if it stopped
     returning the since-you-left variant, or stopped tagging it
     `ref="since_you_left"`.
  4. ...fresh — red if it stopped appending the pointer line, or kept
     tagging it anything other than `ref="boot_brief"`.
  5. unanswered detection — red if it fired when vori had already replied,
     or never fired when the user's last logged row was the final one.
  6. incognito — red if either a note or a pointer leaked into the push.
  7. a raising builder — red if an exception out of `bootbrief.compose_
     since_you_left` (or a missing/malformed `previous` block) ever
     escaped `_continuity_brief_push` instead of degrading to the plain
     brief.

Run:  python scripts/test_resume_brief.py
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="vori-resume-brief-")
os.environ["VORI_HOME"] = _TMP
atexit.register(shutil.rmtree, _TMP, True)

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import bootbrief, continuity, wakeup  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.storage import sessions as session_log  # noqa: E402
from vori.storage.cli_transcript import transcript_path  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
FAILS: list[str] = []
RAN = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global RAN
    RAN += 1
    print(f"{PASS if ok else FAIL}  {name}"
          + (f"\n        {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


NOW = 1_790_012_345.0


# == 1. bootbrief.compose_since_you_left (§8.1) ==============================

print("\n\033[1mbootbrief.compose_since_you_left (§8.1)\033[0m\n")

text = bootbrief.compose_since_you_left(
    gap_s=8000.0, brief="One thing wants you: echo-gate lane is asking: "
    "which timbre threshold?.", unanswered=None)
check("opens with the continuity wrapper, naming this as the same "
      "conversation",
      text.startswith("[continuity — resumed: this is the same "
                       "conversation, picked up after"))
check("the gap is said the way wakeup.describe says it, not a raw number",
      wakeup.describe(8000.0) in text)
check("the plain brief's own text rides through unchanged, behind "
      "'Since you left:'",
      "Since you left: One thing wants you: echo-gate lane is asking: "
      "which timbre threshold?." in text)
check("no unanswered clause when there is nothing unanswered",
      "didn't get an answer" not in text and "got no reply" not in text)
check("the wrapper closes its own bracket", text.endswith("]"))

text_unanswered = bootbrief.compose_since_you_left(
    gap_s=120.0, brief="Nothing is running and nothing is waiting on you.",
    unanswered="are you still there?")
check("an unanswered message adds its own clause, quoting the text verbatim",
      'Your last message before the gap got no reply: "are you still '
      'there?" — answer it if it still matters.' in text_unanswered)

# == 2. bootbrief.compose_fresh_pointer (§8.2) ===============================

print("\n\033[1mbootbrief.compose_fresh_pointer (§8.2)\033[0m\n")

pointer = bootbrief.compose_fresh_pointer(
    ended_at=NOW - 30000, ended_how="window",
    transcript_path="/Users/alex/.claude/projects/x/y.jsonl", now=NOW)
check("names how the previous conversation ended",
      "(window)" in pointer)
check("says how long ago, the way wakeup.describe says it",
      wakeup.describe(30000.0) in pointer)
check("names the transcript path so a reference can be checked, not "
      "guessed",
      "/Users/alex/.claude/projects/x/y.jsonl" in pointer)
check("never quotes a word of the old conversation itself",
      '"' not in pointer)


# == 3-7. VoiceSession._continuity_brief_push ================================

print("\n\033[1mVoiceSession._continuity_brief_push (§8, §9 step 8)\033[0m\n")


class PushStub:
    _continuity_brief_push = VoiceSession._continuity_brief_push

    def __init__(self, decision):
        self._continuity_decision = decision


BRIEF = "Nothing is running and nothing is waiting on you."


def _resumed_decision(conv: str, gap_s: float = 45.0) -> continuity.Decision:
    return continuity.Decision(resume=True, cli_session=str(uuid.uuid4()),
                               conversation_id=conv, reason="resumed",
                               gap_s=gap_s)


def _fresh_decision(conv: str, reason: str = "window") -> continuity.Decision:
    return continuity.Decision(resume=False, cli_session=None,
                               conversation_id=conv, reason=reason)


# -- resumed boot carries the note --------------------------------------

CONV_R1 = "conv_20260929T050000Z_r001"
session_log.record_turn("user", "still there?", session="20260929-045000",
                        conv=CONV_R1, seq=0)
session_log.record_turn("vori", "yes, here", session="20260929-045000",
                        conv=CONV_R1, seq=1)
push_text, push_ref = PushStub(_resumed_decision(CONV_R1))._continuity_brief_push(BRIEF)
check("a resumed boot's push carries the since-you-left wrapper",
      push_text.startswith("[continuity — resumed:"))
check("...tagged since_you_left, not boot_brief",
      push_ref == "since_you_left")
check("...and no unanswered clause, since vori already replied",
      "got no reply" not in push_text)

# -- fresh boot carries the pointer and no note --------------------------

orig_state_dir = CFG.STATE_DIR
with tempfile.TemporaryDirectory() as td:
    CFG.STATE_DIR = td
    try:
        prev_sid = str(uuid.uuid4())
        prev_workdir = "/Users/alex/code/ginu"
        ref = continuity.rotate(
            {"conversation_id": "conv_old", "cli_session": prev_sid,
             "cli_workdir": prev_workdir, "started_at": NOW - 40000},
            ended_how="window", new_conversation_id="conv_new", now=NOW)
        continuity.write(ref)

        import vori.clock as clock_mod
        orig_wall = clock_mod.wall
        clock_mod.wall = lambda: NOW
        try:
            push_text, push_ref = PushStub(
                _fresh_decision("conv_new"))._continuity_brief_push(BRIEF)
        finally:
            clock_mod.wall = orig_wall

        check("a fresh boot's push carries the plain brief",
              push_text.startswith(BRIEF))
        check("...plus the §8.2 pointer line, naming how it ended",
              "(window)" in push_text)
        expect_path = str(transcript_path(prev_sid, prev_workdir))
        check("...naming the previous conversation's own transcript path",
              expect_path in push_text)
        check("...and carries no since-you-left note",
              "continuity — resumed" not in push_text)
        check("...tagged boot_brief, same as the plain path",
              push_ref == "boot_brief")

        # First run ever: no previous conversation at all -> no pointer.
        ref_first_run = continuity.rotate(
            {}, ended_how="missing", new_conversation_id="conv_first",
            now=NOW)
        continuity.write(ref_first_run)
        push_text2, push_ref2 = PushStub(
            _fresh_decision("conv_first", reason="missing")
        )._continuity_brief_push(BRIEF)
        check("first run ever (no previous conversation) adds no pointer",
              push_text2 == BRIEF and push_ref2 == "boot_brief")
    finally:
        CFG.STATE_DIR = orig_state_dir

# -- unanswered detection: only when the user's message is the last row --------

CONV_R2 = "conv_20260929T051000Z_r002"
session_log.record_turn("user", "did that land?", session="20260929-050500",
                        conv=CONV_R2, seq=0)
push_text, _ = PushStub(_resumed_decision(CONV_R2))._continuity_brief_push(BRIEF)
check("unanswered fires when the user's message is the last row before the gap",
      'Your last message before the gap got no reply: "did that land?" '
      '— answer it if it still matters.' in push_text)

CONV_R3 = "conv_20260929T052000Z_r003"
session_log.record_turn("user", "question", session="20260929-051500",
                        conv=CONV_R3, seq=0)
session_log.record_turn("vori", "answer", session="20260929-051500",
                        conv=CONV_R3, seq=1)
push_text, _ = PushStub(_resumed_decision(CONV_R3))._continuity_brief_push(BRIEF)
check("unanswered does not fire once vori's reply is the last row",
      "got no reply" not in push_text)

# -- incognito carries neither -------------------------------------------
# Set up a REAL previous-conversation block on disk first — otherwise a
# missing guard would coincidentally look fine, because an empty `previous`
# already short-circuits to the plain brief on its own (§12's "no previous"
# case). Only a populated `previous` proves the incognito guard, not the
# fresh path's own emptiness check, is what is keeping the pointer out.

with tempfile.TemporaryDirectory() as td:
    CFG.STATE_DIR = td
    try:
        ref = continuity.rotate(
            {"conversation_id": "conv_before_incog",
             "cli_session": str(uuid.uuid4()),
             "cli_workdir": "/Users/alex/code/ginu",
             "started_at": NOW - 90000},
            ended_how="window", new_conversation_id="conv_incog", now=NOW)
        continuity.write(ref)

        push_text, push_ref = PushStub(
            _fresh_decision("conv_incog", reason="incognito")
        )._continuity_brief_push(BRIEF)
        check("incognito's push is the plain brief, untouched, even with a "
              "real previous conversation on disk",
              push_text == BRIEF and push_ref == "boot_brief")
    finally:
        CFG.STATE_DIR = orig_state_dir

# a boot that never ran _boot_continuity at all (decision is None) must
# also fall through to the plain brief rather than raising.
push_text, push_ref = PushStub(None)._continuity_brief_push(BRIEF)
check("no decision at all (e.g. a bare test harness) -> plain brief, "
      "never a crash",
      push_text == BRIEF and push_ref == "boot_brief")

# -- a raising builder doesn't break boot (R5) ---------------------------

orig_compose = bootbrief.compose_since_you_left


def _raising_compose(*a, **k):
    raise RuntimeError("boom")


bootbrief.compose_since_you_left = _raising_compose
try:
    raised = False
    try:
        push_text, push_ref = PushStub(
            _resumed_decision("conv_raise"))._continuity_brief_push(BRIEF)
    except Exception:
        raised = True
    check("a raising note builder never escapes _continuity_brief_push",
          not raised)
    check("...and degrades to the plain brief, tagged boot_brief",
          push_text == BRIEF and push_ref == "boot_brief")
finally:
    bootbrief.compose_since_you_left = orig_compose

# A malformed `previous` block on the fresh path (not a dict) must also
# degrade rather than raise out of `.get(...)`.
orig_read = continuity.read
continuity.read = lambda: {"previous": "not-a-dict"}
try:
    raised = False
    try:
        push_text, push_ref = PushStub(
            _fresh_decision("conv_bad_prev"))._continuity_brief_push(BRIEF)
    except Exception:
        raised = True
    check("a malformed previous block degrades to the plain brief instead "
          "of raising",
          not raised and push_text == BRIEF and push_ref == "boot_brief")
finally:
    continuity.read = orig_read


print(f"\n  {RAN - len(FAILS)}/{RAN} checks passed\n")
sys.exit(0 if not FAILS else 1)
