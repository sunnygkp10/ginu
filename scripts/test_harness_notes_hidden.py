#!/usr/bin/env python3
"""Harness notes to the assistant never reach the conversation.

Every note kind is sent through the real `VoiceSession._send_turn` (and the
typed-line door for machine-composed typed notes), then `conversation.history`
— what the panel pages back after a restart — is read. None of the note text
may be in it; the user's own words must be; and the turn log must still hold
every note (it is the source for handovers).

Red-proof: revert `is_note` in `_send_turn` / the filter in
`conversation_query._is_note` and this fails.

Run:  python scripts/test_harness_notes_hidden.py
"""
from __future__ import annotations

import atexit, os, shutil, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TMP = tempfile.mkdtemp(prefix="vori-notes-hidden-")
os.environ["VORI_HOME"] = _TMP
atexit.register(shutil.rmtree, _TMP, True)

from vori import conversation_query  # noqa: E402
from vori.session import VoiceSession, _Note  # noqa: E402
from vori.state.registry import Registry  # noqa: E402
from vori.storage import sessions as session_log  # noqa: E402
from vori import continuity  # noqa: E402

CONV = "conv_20260101T000000Z_note"
NOTES = {
    "background task update": "[background task update — mention it naturally and briefly, then carry on: a lane just finished and nothing is queued behind it — you own X]",
    "owned-register nudge": "[you own 'stream', nothing running under it, pick it up]",
    "continuity": "[continuity — this is the handover your system prompt describes.]",
    "paused": "[paused — the user is not listening and will not hear this turn.]",
    "room quiet": "[voice mode: the room has gone quiet. Say ONE short thing]",
    "just started": "[Ginu just started — you own the register]",
    "voice reminder": "[voice mode reminder: you're being spoken aloud]",
    "profile": "[profile: ask one question]",
    "review": "[review r1: the user has finished commenting]",
    "permission": "[permission request from the 'x' task: it wants to run ls.]",
    "resume digest": "[you just unpaused after 1h 2m. Tasks that finished: a, b]",
    "consent noted": "[consent noted: I approved the 'x' task's request]",
    "panel note": "[panel note: I typed directly to the 'x' worker]",
    "keep-warm": "[keep-warm has run out with nobody here]",
}
TYPED_NOTES = {
    "work run request": "[task_run_request: project p, task t — begin the stage]",
    "attachment note": "[attached file /tmp/x.png — read it if asked]",
}


class Stub:
    _log_turn = VoiceSession._log_turn
    _next_conv_seq = VoiceSession._next_conv_seq
    _seed_conv_seq = VoiceSession._seed_conv_seq
    _send_turn = VoiceSession._send_turn
    _tag_live_seq = lambda self, *a: None
    _brain_error = "no engine"
    _retry_brain = lambda self: False
    _session_id = "20260101-000000"
    _conv_seq_state = None
    _state_conversation = None
    _held_prefix = staticmethod(VoiceSession._held_prefix)
    bridge = object()

    class _D:
        conversation_id = CONV
    _continuity_decision = _D()
    mode = "text"

    def _log(self, *_a, **_k): ...
    def _join_held_turns(self, e): return False
    def _note_user_turn(self, t): ...
    def _clear_chain_stop(self, *_a): ...
    def _drop_resume(self): ...
    def _drop(self, *_a, **_k): ...
    def _note_reply_owed(self): ...
    class _P:
        def user_spoke(self): ...
    _pacing = _P()
    class _O:
        def user_turn(self): ...
    _outbound = _O()
    class _U:
        def event(self, *a, **k): ...
    ui = _U()
    class _M:
        def say(self, *a): ...
    mouth = _M()
    _absence_asked = False
    _absence_ask_until = 0.0
    _reply_owed_since = 0.0

    def _await_bridge(self, *a, **k): return "ok"


s = Stub()
FAILS = []


def check(name, ok):
    print(("  ok  " if ok else "FAIL  ") + name)
    if not ok:
        FAILS.append(name)


# CFG.INCOGNITO must be off for the log to be written
from vori.config import CFG  # noqa: E402
CFG.INCOGNITO = False

s._send_turn("what time is it")
for kind, t in NOTES.items():
    s._send_turn(t, from_user=False)
    s._send_turn(t, from_user=False, silent=True)
for kind, t in TYPED_NOTES.items():
    s._send_turn(_Note(t))        # the typed-line worker's hand-off
s._send_turn("thanks, that works")

reg = Registry()
conversation_query.register(reg, lambda: CONV)
turns = reg.run_query("conversation.history", {"limit": 200})["turns"]
blob = "\n".join(t["text"] for t in turns)
for kind, t in {**NOTES, **TYPED_NOTES}.items():
    core = t.strip("[]")[:30]
    check(f"{kind}: not in the conversation", core not in blob)
check("the user's own words are", "what time is it" in blob and "thanks, that works" in blob)
check("exactly the user's two turns remain", len(turns) == 2)

rows = session_log.conversation_rows(CONV)
alltext = "\n".join(r["text"] for r in rows)
check("the turn log keeps every note for handovers",
      all(t.strip("[]")[:30] in alltext for t in {**NOTES, **TYPED_NOTES}.values()))

# rows written before the flag existed: system rows and bracketed user rows
OLD = "conv_20260101T000000Z_old"
session_log.record_turn("user", "hello there", conv=OLD, seq=0)
session_log.record_turn("system", NOTES["background task update"], conv=OLD, seq=1)
session_log.record_turn("user", TYPED_NOTES["attachment note"], conv=OLD, seq=2)
reg2 = Registry()
conversation_query.register(reg2, lambda: OLD)
old = reg2.run_query("conversation.history", {"limit": 200})["turns"]
check("legacy rows (no note flag) are hidden too", len(old) == 1)

print("\nFAILED: " + ", ".join(FAILS) if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)
