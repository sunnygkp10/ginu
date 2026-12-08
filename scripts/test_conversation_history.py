#!/usr/bin/env python3
"""T5 (step 6) — turn rows carry `conv`/`seq`, the `conversation.history` query,
the `ConversationSlice.conversation` shape, and the boot-time screen rows.

Each section names the mutation it proves red without:

  1. `storage/sessions.py.next_seq` — red if it stopped scanning the log and
     just returned an in-memory count (the thing §7.4 explicitly rules out).
  2. `VoiceSession._next_conv_seq` — red if it stopped seeding from
     `next_seq` on first use, or stopped resetting when `conv` changes.
  3. `conversation_rows` matching legacy rows by `session` — red if a row
     with no `conv` field stopped being found at all, or if its positional
     seq assignment broke.
  4. `conversation_query.register`'s paging — red if `before_seq` stopped
     being exclusive (a repeated seam turn) or `has_more` stopped tracking
     whether older rows exist.
  5. `ui.render_turn_text` — red if the grammar it hands back for a `user`/
     `vori` row stopped matching what a live line already prints.
  6. `schema.ConversationSlice.conversation` / `snapshot._excluded` — red if
     the field were removed, or accidentally added to the content exclusion.
  7. `VoiceSession._state_conversation_meta_sync` — red if it stopped
     reading `continuity`'s ref, or stopped special-casing incognito.
  8. `VoiceSession._emit_continuity_screen_rows` — red if the resumed/
     divider/unanswered kinds stopped being emitted, or `at` stopped riding
     the wire entry.
  9. `VoiceSession._state_conv_event`/`_tag_live_seq` (T8) — red if `at`
     stopped reaching the STATE_STORE wire slice (item 8 only checks
     `ui.py`'s own copy, not the one the browser actually receives), or if
     a logged turn's `seq` stopped landing on its opening `you`/`header`
     line, or landed on the wrong one.

Run:  python scripts/test_conversation_history.py
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="vori-conv-history-")
os.environ["VORI_HOME"] = _TMP
atexit.register(shutil.rmtree, _TMP, True)

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import continuity, ui  # noqa: E402
from vori import conversation_query  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import schema  # noqa: E402
from vori.state.registry import Registry  # noqa: E402
from vori.state.snapshot import _excluded  # noqa: E402
from vori.storage import sessions as session_log  # noqa: E402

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


# ── 1-2. seq: derived from the log, not a counter that resets on restart ──

print("\n\033[1mseq: derived from the log, not a counter that resets on restart\033[0m\n")

CONV_A = "conv_20260929T000000Z_aaaa"
check("a brand-new conversation's next_seq is 0",
      session_log.next_seq(CONV_A) == 0)
session_log.record_turn("user", "hi", session="20260929-000000",
                        conv=CONV_A, seq=0)
session_log.record_turn("vori", "hello", session="20260929-000000",
                        conv=CONV_A, seq=1)
check("next_seq re-derives from the log after two rows are already written",
      session_log.next_seq(CONV_A) == 2)


class SeqStub:
    _next_conv_seq = VoiceSession._next_conv_seq
    _seed_conv_seq = VoiceSession._seed_conv_seq

    def __init__(self):
        self._conv_seq_state = None


s = SeqStub()
check("a session picking this conversation up for the first time seeds its "
      "counter from the log (2 already written), not from 0",
      s._next_conv_seq(CONV_A) == 2)
check("...and increments in-process after that, without hitting disk again",
      s._next_conv_seq(CONV_A) == 3)
check("state advances past the seq just handed out",
      s._conv_seq_state == (CONV_A, 4))

CONV_B = "conv_20260929T010000Z_bbbb"
check("switching to a brand-new conversation (a failed-resume remint) "
      "starts THAT conversation's own count at 0, not wherever the old "
      "one's counter had reached",
      s._next_conv_seq(CONV_B) == 0)

# A resumed conversation across a simulated restart: one "process" (p1)
# writes two turns, dies, and a second "process" (p2) — a fresh SeqStub,
# sharing nothing but the disk — picks the numbering up.
CONV_R = "conv_20260929T020000Z_cccc"
p1 = SeqStub()
for who, text in [("user", "before the restart"), ("vori", "still before")]:
    seq = p1._next_conv_seq(CONV_R)
    session_log.record_turn(who, text, session="20260929-020000",
                            conv=CONV_R, seq=seq)

p2 = SeqStub()
seq_after_restart = p2._next_conv_seq(CONV_R)
check("a resumed conversation's next turn continues the seq a prior "
      "process already wrote (2 rows on disk), rather than colliding "
      "with seq 0 again",
      seq_after_restart == 2)
session_log.record_turn("user", "after the restart", session="20260929-020001",
                        conv=CONV_R, seq=seq_after_restart)
check("the full conversation reads back as one continuous 0,1,2 sequence "
      "across the simulated restart",
      [r["seq"] for r in session_log.conversation_rows(CONV_R)] == [0, 1, 2])

FRESH_CONV = continuity.mint_conversation_id(1790000000.0)
p3 = SeqStub()
check("a brand-new conversation's first turn is seq 0",
      p3._next_conv_seq(FRESH_CONV) == 0)


# ── 2b. _seed_conv_seq: the ref's own seq wins over the log scan ──────────
# (T5 follow-up: continuity.note_turn now takes seq=, and _seed_conv_seq
# reads it back — a conversation kept alive by resume after resume can
# outlive next_seq's day-file lookback, at which point the log scan would
# see none of its rows and collide with 0.)

print("\n\033[1m_seed_conv_seq: the continuity ref's own seq, when it "
      "still describes this conversation (T5 follow-up)\033[0m\n")

CONV_REF = continuity.mint_conversation_id(1790002000.0)
continuity.write({
    "schema_version": 1,
    "conversation_id": CONV_REF,
    "platform": "claude",
    "cli_session": "",
    "cli_workdir": "",
    "model": "",
    "started_at": 1790002000.0,
    "last_user_turn_at": 1790002000.0,
    "ctx_tokens": 0,
    "seq": 41,
    "vori_sessions": [],
    "previous": {},
})
ref_stub = SeqStub()
check("a conversation the ref still describes seeds from the ref's own "
      "seq (41 -> 42) even though the log has nothing for it at all — "
      "the case the day-file scan would get wrong",
      ref_stub._next_conv_seq(CONV_REF) == 42)

CONV_LOG_ONLY = continuity.mint_conversation_id(1790002200.0)
session_log.record_turn("user", "hi", session="20260929-030000",
                        conv=CONV_LOG_ONLY, seq=0)
ref_for_other = continuity.read()
ref_for_other["conversation_id"] = "conv_some_unrelated_conversation"
ref_for_other["seq"] = 99
continuity.write(ref_for_other)
other_stub = SeqStub()
check("a ref naming a DIFFERENT conversation is ignored — seeding falls "
      "back to the log scan (1 row already written -> 1), not the ref's "
      "unrelated seq 99",
      other_stub._next_conv_seq(CONV_LOG_ONLY) == 1)


# ── 2c. next_seq: a gap in the log is not a row count (§7.4) ───────────────

print("\n\033[1mnext_seq: max(seq) + 1, not a row count\033[0m\n")

CONV_GAP = continuity.mint_conversation_id(1790002300.0)
session_log.record_turn("user", "one", session="20260929-040000",
                        conv=CONV_GAP, seq=0)
session_log.record_turn("vori", "two", session="20260929-040000",
                        conv=CONV_GAP, seq=1)
session_log.record_turn("user", "four", session="20260929-040000",
                        conv=CONV_GAP, seq=3)
check("three rows on disk with seqs 0, 1, 3 (seq 2 missing — retention "
      "pruning a day file out from under a still-open conversation, a "
      "hand-edited log) -> next_seq is max(seq) + 1 = 4, not a row "
      "count of 3",
      session_log.next_seq(CONV_GAP) == 4)


# ── 3. legacy rows: no conv, no seq, still page (§7.4) ────────────────────

print("\n\033[1mlegacy rows: no conv, no seq, still page (§7.4)\033[0m\n")

LEGACY_SESSION = "20260101-050505"
session_log.record_turn("user", "old question", session=LEGACY_SESSION)
session_log.record_turn("vori", "old answer", session=LEGACY_SESSION)
session_log.record_turn("system", "a nudge", session=LEGACY_SESSION)

legacy_rows = session_log.conversation_rows(LEGACY_SESSION)
check("legacy rows are found by matching `session`, since they carry no `conv`",
      len(legacy_rows) == 3)
check("...and given a seq positionally, in log order, since none was ever written",
      [r["seq"] for r in legacy_rows] == [0, 1, 2])
check("next_seq counts legacy rows the same way conversation_rows does",
      session_log.next_seq(LEGACY_SESSION) == 3)
check("a real conversation's own rows are unaffected by legacy rows sharing "
      "the same day file",
      [r["seq"] for r in session_log.conversation_rows(CONV_A)] == [0, 1])


# ── 4-5. conversation.history: the query handler, paging, rendering ───────

print("\n\033[1mconversation.history: the query handler (§7.5), paging\033[0m\n")

PAGE_CONV = "conv_20260929T030000Z_dddd"
for i in range(5):
    session_log.record_turn("user" if i % 2 == 0 else "vori", f"turn {i}",
                            session="20260929-030000", conv=PAGE_CONV, seq=i)

reg = Registry()
current = {"conv": PAGE_CONV}
conversation_query.register(reg, lambda: current["conv"])

resp = reg.run_query("conversation.history", {"limit": 2})
check("conv defaults to current_conv() when the caller doesn't name one",
      resp["conv"] == PAGE_CONV)
check("no before_seq returns the newest page",
      [t["seq"] for t in resp["turns"]] == [3, 4])
check("has_more is true when older turns exist",
      resp["has_more"] is True)

resp2 = reg.run_query("conversation.history", {"before_seq": 3, "limit": 2})
check("before_seq pages strictly older than the seam, oldest-first",
      [t["seq"] for t in resp2["turns"]] == [1, 2])
check("show-earlier's before_seq is exclusive — the seam turn (3) never "
      "repeats on the older page",
      3 not in [t["seq"] for t in resp2["turns"]])

resp3 = reg.run_query("conversation.history", {"before_seq": 1, "limit": 200})
check("the last page has no more before it",
      [t["seq"] for t in resp3["turns"]] == [0] and resp3["has_more"] is False)

user_turn = next(t for t in resp["turns"] if t["who"] == "user")
vori_turn = next(t for t in resp["turns"] if t["who"] == "vori")
check("a user turn is rendered with the ▌ gutter, the live grammar's own prefix",
      user_turn["text"].startswith("▌ "))
check("a Ginu turn is rendered as a header plus an indented body",
      vori_turn["text"].startswith("▌ Ginu\n  "))

resp4 = reg.run_query("conversation.history",
                      {"conv": LEGACY_SESSION, "limit": 200})
check("an explicit conv param reaches a different conversation than the "
      "session's current one (the system nudge row is a harness note and "
      "never pages back in)",
      resp4["conv"] == LEGACY_SESSION and len(resp4["turns"]) == 2)

current["conv"] = ""
resp5 = reg.run_query("conversation.history", {})
check("no current conversation and no explicit conv degrades to an empty "
      "page, never a crash",
      resp5["turns"] == [] and resp5["has_more"] is False)
current["conv"] = PAGE_CONV

session_log.record_turn("user", "an interrupted reply upstream",
                        session="20260929-030000", conv=PAGE_CONV, seq=5,
                        cut=True)
resp6 = reg.run_query("conversation.history", {"limit": 1})
check("a cut turn carries `cut: true` on the wire, untouched by rendering",
      resp6["turns"][0]["seq"] == 5 and resp6["turns"][0].get("cut") is True)

resp7 = reg.run_query("conversation.history", {"conv": PAGE_CONV, "limit": 200})
check("started_at is the conversation's own first row, not now",
      resp7["started_at"] == session_log.conversation_rows(PAGE_CONV)[0]["at"])
check("ended_at is absent when continuity's ref doesn't name this conv as previous",
      "ended_at" not in resp7)

_orig_state_dir = CFG.STATE_DIR
with tempfile.TemporaryDirectory() as td:
    CFG.STATE_DIR = td
    try:
        ref = continuity.rotate({}, ended_how="missing",
                                new_conversation_id=PAGE_CONV, now=1000.0)
        continuity.write(ref)
        ref2 = continuity.rotate(continuity.read(), ended_how="window",
                                 new_conversation_id="conv_xyz", now=2000.0)
        continuity.write(ref2)
        resp8 = reg.run_query("conversation.history",
                              {"conv": PAGE_CONV, "limit": 200})
        check("ended_at appears once continuity's ref names this conv as `previous`",
              resp8.get("ended_at") == 2000.0)
    finally:
        CFG.STATE_DIR = _orig_state_dir


# ── 6. ConversationSlice.conversation — shape only, no words (§7.5) ───────

print("\n\033[1mConversationSlice.conversation — shape only, no words (§7.5)\033[0m\n")

import dataclasses  # noqa: E402

field_names = {f.name for f in dataclasses.fields(schema.ConversationSlice)}
check("ConversationSlice declares a `conversation` field",
      "conversation" in field_names)
check("...and it is NOT in the content exclusion — it holds no words, so "
      "it stays in the on-disk snapshot",
      "conversation" not in _excluded("conversation"))


# ── 7. VoiceSession._state_conversation_meta_sync — the slice's own shape ─

print("\n\033[1mVoiceSession._state_conversation_meta_sync — the slice's own shape (§7.5)\033[0m\n")


class Pen:
    def __init__(self):
        self.data: dict = {}

    def update(self, fn, **kw):
        fn(self.data)


class MetaStub:
    _state_conversation_meta_sync = VoiceSession._state_conversation_meta_sync

    def __init__(self, decision):
        self._state_conversation = Pen()
        self._continuity_decision = decision


_orig_incognito = CFG.INCOGNITO
with tempfile.TemporaryDirectory() as td:
    CFG.STATE_DIR = td
    CFG.INCOGNITO = False
    try:
        base = continuity.rotate({}, ended_how="missing",
                                 new_conversation_id="conv_meta_a", now=1000.0)
        continuity.write(base)

        stub = MetaStub(continuity.Decision(
            resume=False, cli_session=None,
            conversation_id="conv_meta_a", reason="missing"))
        stub._state_conversation_meta_sync()
        meta = stub._state_conversation.data["conversation"]
        check("the slice's conversation.id is the decision's own id",
              meta["id"] == "conv_meta_a")
        check("started_at comes from the ref, not from clock.wall() at sync time",
              meta["started_at"] == 1000.0)
        check("a fresh conversation's resumed_at is 0",
              meta["resumed_at"] == 0)
        check("no previous conversation yet -> previous is None",
              meta["previous"] is None)

        ref2 = continuity.rotate(continuity.read(), ended_how="window",
                                 new_conversation_id="conv_meta_b", now=2000.0)
        continuity.write(ref2)
        stub2 = MetaStub(continuity.Decision(
            resume=False, cli_session=None,
            conversation_id="conv_meta_b", reason="window"))
        stub2._state_conversation_meta_sync()
        meta2 = stub2._state_conversation.data["conversation"]
        check("previous carries its own started_at (T5's addition to "
              "rotate()), not just when it ended",
              meta2["previous"] == {"id": "conv_meta_a", "started_at": 1000.0,
                                    "ended_at": 2000.0, "ended_how": "window"})

        stub3 = MetaStub(continuity.Decision(
            resume=True, cli_session=str(uuid.uuid4()),
            conversation_id="conv_meta_b", reason="resumed", gap_s=30.0))
        stub3._state_conversation_meta_sync()
        meta3 = stub3._state_conversation.data["conversation"]
        check("a resumed conversation's resumed_at is stamped with now, not "
              "left at 0",
              meta3["resumed_at"] > 0)

        CFG.INCOGNITO = True
        stub4 = MetaStub(continuity.Decision(
            resume=False, cli_session=None,
            conversation_id="conv_meta_incog", reason="incognito"))
        stub4._state_conversation_meta_sync()
        meta4 = stub4._state_conversation.data["conversation"]
        check("incognito gets its own self-contained shape rather than "
              "borrowing the pre-incognito ref's started_at/previous",
              meta4["previous"] is None and meta4["id"] == "conv_meta_incog")
    finally:
        CFG.STATE_DIR = _orig_state_dir
        CFG.INCOGNITO = _orig_incognito


# ── 8. VoiceSession._emit_continuity_screen_rows — the three kinds ────────

print("\n\033[1mVoiceSession._emit_continuity_screen_rows — the three kinds, "
      "at boot (§9 step 6)\033[0m\n")


class RowsStub:
    _emit_continuity_screen_rows = VoiceSession._emit_continuity_screen_rows

    def __init__(self, decision):
        self.ui = ui.Interface(on_line=lambda t: None)
        self._continuity_decision = decision
        self._session_id = "20260929-040000"


_orig_incognito = CFG.INCOGNITO
CFG.INCOGNITO = False
try:
    CONV_RESUME = "conv_20260929T040000Z_eeee"
    session_log.record_turn("user", "are you there?", session="20260929-035000",
                            conv=CONV_RESUME, seq=0)
    stub = RowsStub(continuity.Decision(
        resume=True, cli_session=str(uuid.uuid4()),
        conversation_id=CONV_RESUME, reason="resumed", gap_s=30.0))
    stub._emit_continuity_screen_rows()
    kinds = [k for k, _ in stub.ui.lines]
    check("a resume emits the resumed mark", ui.KIND_RESUMED in kinds)
    check("...and the unanswered mark, because the last logged row was the user's",
          ui.KIND_UNANSWERED in kinds)
    resumed_entry = next(e for e in stub.ui.conversation.lines
                         if e["kind"] == ui.KIND_RESUMED)
    check("the resumed row carries `at` on the wire (§4.1)",
          "at" in resumed_entry)
    check("the resumed row's wire text is exactly the spec's literal string",
          resumed_entry["text"] == "Picked up where we left off.")

    CONV_RESUME2 = "conv_20260929T041000Z_ffff"
    session_log.record_turn("user", "question", session="20260929-035500",
                            conv=CONV_RESUME2, seq=0)
    session_log.record_turn("vori", "answer", session="20260929-035500",
                            conv=CONV_RESUME2, seq=1)
    stub2 = RowsStub(continuity.Decision(
        resume=True, cli_session=str(uuid.uuid4()),
        conversation_id=CONV_RESUME2, reason="resumed", gap_s=30.0))
    stub2._emit_continuity_screen_rows()
    check("no unanswered mark once Ginu already replied",
          ui.KIND_UNANSWERED not in [k for k, _ in stub2.ui.lines])

    stub3 = RowsStub(continuity.Decision(
        resume=False, cli_session=None,
        conversation_id="conv_fresh", reason="window"))
    stub3._emit_continuity_screen_rows()
    kinds3 = [k for k, _ in stub3.ui.lines]
    check("a fresh start emits the divider, not the resumed mark",
          ui.KIND_DIVIDER in kinds3 and ui.KIND_RESUMED not in kinds3)
    divider_entry = next(e for e in stub3.ui.conversation.lines
                         if e["kind"] == ui.KIND_DIVIDER)
    check("the divider's wire text is exactly the spec's literal string",
          divider_entry["text"] == "New conversation")

    CFG.INCOGNITO = True
    stub4 = RowsStub(continuity.Decision(
        resume=False, cli_session=None,
        conversation_id="conv_incog", reason="incognito"))
    stub4._emit_continuity_screen_rows()
    check("incognito emits no screen row at all", stub4.ui.lines == [])
finally:
    CFG.INCOGNITO = _orig_incognito


# ── 9. the live wire line carries `seq`/`at`, not just the log row (§4.3) ─

print("\n\033[1mthe live wire line carries `seq`/`at`, not just the log row "
      "(§4.3, T8)\033[0m\n")


class Pen2:
    def __init__(self):
        self.data: dict = {"lines": []}

    def update(self, fn, **kw):
        fn(self.data)


class LiveStub:
    _state_conv_event = VoiceSession._state_conv_event
    _log_turn = VoiceSession._log_turn
    _tag_live_seq = VoiceSession._tag_live_seq
    _next_conv_seq = VoiceSession._next_conv_seq
    _seed_conv_seq = VoiceSession._seed_conv_seq

    def __init__(self, conv):
        self._state_conversation = Pen2()
        self._continuity_decision = continuity.Decision(
            resume=False, cli_session=None, conversation_id=conv, reason="fresh")
        self._conv_seq_state = None
        self._session_id = "20260929-050000"

    def _log(self, line: str) -> None:
        pass


_orig_incognito = CFG.INCOGNITO
CFG.INCOGNITO = False
try:
    CONV_LIVE = "conv_20260929T050000Z_gggg"
    live = LiveStub(CONV_LIVE)
    iface2 = ui.Interface(on_line=lambda t: None)
    iface2.on_conversation = lambda what, p: VoiceSession._state_conv_event(live, what, p)

    # the boot mark (§9 step 6's own call shape): `at` must reach the
    # SAME slice `conversation.history`'s caller reads elsewhere, not just
    # ui.py's internal copy (item 8 above only proves the latter)
    iface2.event(ui.KIND_RESUMED, "Picked up where we left off.", ui.QUIET,
                at=12345.0)
    check("`at` rides the STATE_STORE wire entry, not just ui.py's own copy",
          live._state_conversation.data["lines"][-1].get("at") == 12345.0)

    # a real turn: the wire line lands first, unlabelled — the log's own
    # seq isn't minted until `_log_turn` runs, afterwards. `_tag_live_seq`
    # finds the opening line after the fact and stamps the same number
    # `conversation.history` will hand back for this row.
    iface2._record("you", "how far along is the auth refactor?")
    live._log_turn("user", "how far along is the auth refactor?")
    you_entry = next(e for e in live._state_conversation.data["lines"]
                     if e["kind"] == "you")
    check("the turn's own seq lands on its opening wire line",
          you_entry.get("seq") == 0)

    iface2._record("header", "▌ ◒‿◒ Ginu")
    iface2._record("claude", "  The auth refactor is nearly done.")
    live._log_turn("vori", "The auth refactor is nearly done.")
    header_entry = next(e for e in live._state_conversation.data["lines"]
                        if e["kind"] == "header")
    check("Ginu's turn tags its HEADER line — the turn's first — not every "
          "sentence under it",
          header_entry.get("seq") == 1)
    claude_entries = [e for e in live._state_conversation.data["lines"]
                      if e["kind"] == "claude"]
    check("...and the sentence line underneath stays untagged",
          bool(claude_entries) and all("seq" not in e for e in claude_entries))

    # a turn that never reaches `_log_turn` (an override, a quiet-request
    # ack — both speak a `you` line and stop, never logging it) must not
    # have its wire line mistaken for the NEXT turn that actually logs
    iface2._record("you", "wait, ignore that")
    iface2._record("you", "actually, run the tests first")
    live._log_turn("user", "actually, run the tests first")
    lines = live._state_conversation.data["lines"]
    ignored = next(e for e in lines if e["text"].endswith("ignore that"))
    real = next(e for e in lines if e["text"].endswith("run the tests first"))
    check("an unlogged turn's wire line is never mistaken for the next "
          "one's seq",
          "seq" not in ignored and real.get("seq") == 2)
finally:
    CFG.INCOGNITO = _orig_incognito


print(f"\n  {RAN - len(FAILS)}/{RAN} passed"
      + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
sys.exit(1 if FAILS else 0)
