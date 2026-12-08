#!/usr/bin/env python3
"""T3 — wiring the ref and
the resume decision into the bridge and boot.

T2 (`scripts/test_continuity.py`) already covers `decide()`'s branches and
`read()`/`write()`/`rotate()` in isolation. This file covers the wiring T3
adds on top, against the REAL `cli_bridge.ClaudeBridge` and the REAL
`VoiceSession` methods, driven through minimal duck-typed stubs the same
way `scripts/test_ctxswap.py` drives `VoiceSession._note_turn_context` —
never a mock of `continuity` itself, so a typo in the read-modify-write
path shows up here rather than in a mock's forgiving hands.

Each section names the mutation that would turn it red:

  1. `cli_bridge`'s `on_session_id` callback — red if `_handle`'s init
     branch stops calling it, or starts calling it on a resumed bridge
     that already had the id.
  2. `continuity.jsonl_ok` — red if the 64 KB tail read or the trailing-
     blank-line skip breaks.
  3. `continuity.note_session_id` / `note_turn` — red if either stops
     being idempotent, stops self-healing a missing ref, or stops
     respecting incognito.
  4. `VoiceSession._boot_continuity` — red if the `continuity.decide()`
     call is removed (the decision would stay whatever the stub started
     as, never a real `Decision`), or if the fresh-path rotate/write is
     removed (the ref on disk would stay exactly as it was).
  5. `VoiceSession._continuity_resume_failed` — the one-shot fallback.
     Red if `restart(resume=False)` stops being called, or if the ref
     stops being rotated with `ended_how="resume-failed"`.
  6. `VoiceSession._continuity_check_resume_turn` — red if the first-turn
     detection stops firing the fallback, or fires on a turn it should
     not (a plain API error, or turn two).
  7. `VoiceSession._apply_restart` (`/model`, `/permission`) — red if it
     stops calling `_on_continuity_session_id` after a successful restart.
  8. `VoiceSession.start` / `_recover_from_sleep` (+ `_recover_from_sleep_steps`,
     where the wrapper's body now lives) — these two are where
     `_wake_bridge` (a closure, not a method — `start()` is thousands of
     lines of audio/vault/worker boot and cannot be run in a unit test)
     and the wake path's bridge restart actually call the pieces proven
     in isolation above. Proven here by source inspection rather than
     execution — an honest proxy, not a behavioural test, but one that
     goes red the moment a call site is deleted or renamed.
  9. `VoiceSession._on_continuity_session_id` — red if the
     `continuity.note_session_id(...)` call inside it is deleted. Every
     test above this one drives the callback through a stub that
     overrides `_on_continuity_session_id` itself (sections 4-8), so none
     of them would notice that deletion; this one calls the REAL method
     and reads the ref back off disk.
 10. `VoiceSession._note_turn_context` — red if the
     `continuity.note_turn(...)` call inside it (the `counted and
     from_user` branch, §7.2 row 5) is deleted. `test_ctxswap.py` drives
     this same method for the context log, but never reads continuity's
     ref, so that deletion also left every existing test green.
 11. `VoiceSession._boot_continuity` — red if the try/except around its
     body is removed. An exception out of `continuity.write` (or
     `models.engine_status`/`continuity.jsonl_ok`) must degrade to a
     fresh Decision rather than propagate out of `start()` (R5).
 12. `VoiceSession.swap_install` (T4, §7.2) — red if the
     `continuity.note_session_id(...)` call inside it is deleted.
     `test_ctxswap.py` drives `swap_install` against a `FakeSession` stub
     that never touches `continuity`, so it would not notice. Covers: the
     ref's `cli_session` moves to the replacement's id while
     `conversation_id` and `previous` stay put (a swap is the same
     conversation), incognito leaves the file byte-identical, and a
     raising `continuity.write` never escapes the method (R5). Also red if
     `bridge.on_session_id = self._on_continuity_session_id` is deleted
     (T5 review fix) — a swapped-in bridge that later restarts would stop
     reporting its new id.

    python scripts/test_resume_wiring.py
"""
from __future__ import annotations

import inspect
import os
import pathlib
import sys
import tempfile
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import cli_bridge, context, continuity  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

FAILS: list[str] = []
RAN: list[str] = []


def check(ok: bool, what: str) -> None:
    RAN.append(what)
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


NOW = 1_790_012_345.0
WINDOW = 21_600


# == 1. cli_bridge's on_session_id callback ==================================

def test_bridge_on_session_id() -> None:
    print("\n\033[1mcli_bridge: on_session_id callback (§7.2 row 1)\033[0m\n")

    seen: list[str] = []
    bridge = cli_bridge.ClaudeBridge(
        on_text=lambda t: None, on_session_id=lambda sid: seen.append(sid))
    bridge._handle({"type": "system", "subtype": "init",
                    "session_id": "sid-fresh-1"})
    check(seen == ["sid-fresh-1"],
          "a fresh conversation's first init event fires on_session_id once")
    check(bridge.session_id == "sid-fresh-1",
          "...and records it on the bridge, same as before this task")

    # A second init event (compaction reports one too) must never re-fire —
    # this is the existing "record the id the first time and ignore the
    # repeats" rule, which the callback must not break.
    bridge._handle({"type": "system", "subtype": "init",
                    "session_id": "sid-fresh-1"})
    bridge._handle({"type": "system", "subtype": "init",
                    "session_id": "sid-somehow-different"})
    check(seen == ["sid-fresh-1"],
          "repeat init events never re-fire on_session_id")

    # A bridge constructed with resume= already knows its id before a single
    # byte arrives — §7.2 row 2 says that write belongs to Session._wake_bridge,
    # never to this callback, so it must not fire here at all.
    seen2: list[str] = []
    resumed = cli_bridge.ClaudeBridge(
        on_text=lambda t: None, on_session_id=lambda sid: seen2.append(sid),
        resume="sid-resumed-1")
    check(resumed.session_id == "sid-resumed-1",
          "resume= sets session_id immediately, at construction")
    resumed._handle({"type": "system", "subtype": "init",
                     "session_id": "sid-resumed-1"})
    check(seen2 == [],
          "...and the init event that follows never calls on_session_id "
          "(the id was already known)")

    # No callback given at all must never raise — cli_bridge's own default.
    plain = cli_bridge.ClaudeBridge(on_text=lambda t: None)
    plain._handle({"type": "system", "subtype": "init", "session_id": "x"})
    check(plain.session_id == "x",
          "on_session_id is optional — a bridge built without one still "
          "records its id")


# == 2. continuity.jsonl_ok ===================================================

def test_jsonl_ok() -> None:
    print("\n\033[1mcontinuity.jsonl_ok (§9 step 4)\033[0m\n")

    with tempfile.TemporaryDirectory() as td:
        orig = os.environ.get("VORI_CLAUDE_PROJECTS_DIR")
        os.environ["VORI_CLAUDE_PROJECTS_DIR"] = td
        try:
            sid = str(uuid.uuid4())
            workdir = "/Users/alex/code/ginu"
            from vori.storage.cli_transcript import transcript_path
            path = transcript_path(sid, workdir)

            check(not continuity.jsonl_ok(sid, workdir),
                  "no transcript file at all -> False")

            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("", encoding="utf-8")
            check(not continuity.jsonl_ok(sid, workdir),
                  "an empty transcript file -> False")

            path.write_text(
                '{"type": "user", "message": {}}\n'
                '{"type": "assistant", "message": {}}\n',
                encoding="utf-8")
            check(continuity.jsonl_ok(sid, workdir),
                  "a well-formed trailing line -> True")

            path.write_text(
                '{"type": "user", "message": {}}\n'
                '{not json at all\n',
                encoding="utf-8")
            check(not continuity.jsonl_ok(sid, workdir),
                  "a corrupt trailing line -> False, even though earlier "
                  "lines parse fine")

            path.write_text(
                '{"type": "user", "message": {}}\n\n\n',
                encoding="utf-8")
            check(continuity.jsonl_ok(sid, workdir),
                  "trailing blank lines are skipped — the last REAL line "
                  "is what's checked")
        finally:
            if orig is None:
                os.environ.pop("VORI_CLAUDE_PROJECTS_DIR", None)
            else:
                os.environ["VORI_CLAUDE_PROJECTS_DIR"] = orig


# == 3. continuity.note_session_id / note_turn ===============================

def _base_ref(sid: str, workdir: str, platform: str) -> dict:
    return {
        "schema_version": 1,
        "conversation_id": "conv_20260928T083012Z_3f9a",
        "platform": platform,
        "cli_session": sid,
        "cli_workdir": workdir,
        "model": "claude-opus-5-5",
        "started_at": NOW - 3600,
        "last_user_turn_at": NOW - 3600,
        "ctx_tokens": 1000,
        "vori_sessions": ["20260928-083012"],
        "previous": {},
    }


def test_note_functions() -> None:
    print("\n\033[1mcontinuity.note_session_id / note_turn (§7.2 rows 1-3, 5)\033[0m\n")
    orig_state_dir = CFG.STATE_DIR
    orig_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            sid = str(uuid.uuid4())
            workdir = "/Users/alex/code/ginu"
            continuity.write(_base_ref(sid, workdir, "claude"))

            new_sid = str(uuid.uuid4())
            continuity.note_session_id(
                cli_session=new_sid, cli_workdir=workdir,
                model="claude-haiku-4-5-20251001", platform="claude",
                vori_session_id="20260928-141500", now=NOW)
            ref = continuity.read()
            check(ref["cli_session"] == new_sid,
                  "note_session_id overwrites cli_session")
            check(ref["model"] == "claude-haiku-4-5-20251001",
                  "...and model")
            check(ref["vori_sessions"] == ["20260928-083012", "20260928-141500"],
                  "...and appends the new vori session id (not replaces)")

            continuity.note_session_id(
                cli_session=new_sid, cli_workdir=workdir, model="x",
                platform="claude", vori_session_id="20260928-141500", now=NOW)
            ref = continuity.read()
            check(ref["vori_sessions"] == ["20260928-083012", "20260928-141500"],
                  "...but never appends the SAME vori session id twice "
                  "(idempotent — this is called on every restart)")

            # Missing ref (a corrupted/first-run state) must self-heal
            # rather than silently drop the id.
            os.remove(continuity._path())
            continuity.note_session_id(
                cli_session=new_sid, cli_workdir=workdir, model="x",
                platform="claude", vori_session_id="20260928-141500", now=NOW)
            ref = continuity.read()
            check(ref.get("cli_session") == new_sid,
                  "note_session_id with no ref on disk still writes one "
                  "(self-heals) rather than losing the id")

            # note_turn
            continuity.write(_base_ref(sid, workdir, "claude"))
            continuity.note_turn(last_user_turn_at=NOW, ctx_tokens=55_000)
            ref = continuity.read()
            check(ref["last_user_turn_at"] == NOW and ref["ctx_tokens"] == 55_000,
                  "note_turn moves the window's anchor and records ctx_tokens")

            os.remove(continuity._path())
            continuity.note_turn(last_user_turn_at=NOW, ctx_tokens=1)
            check(continuity.read() == {},
                  "note_turn with no ref on disk is a no-op, not a crash "
                  "(the hot path of every reply must never raise)")

            # Incognito: neither function may touch the ref at all.
            continuity.write(_base_ref(sid, workdir, "claude"))
            CFG.INCOGNITO = True
            continuity.note_session_id(
                cli_session="should-not-land", cli_workdir=workdir,
                model="x", platform="claude", vori_session_id="s", now=NOW)
            continuity.note_turn(last_user_turn_at=NOW, ctx_tokens=999)
            ref = continuity.read()
            check(ref["cli_session"] == sid and ref["ctx_tokens"] == 1000,
                  "§12: incognito leaves the ref untouched by either "
                  "function — not written, not rotated")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.INCOGNITO = orig_incognito


# == 4. VoiceSession._boot_continuity =========================================

class BootStub:
    _boot_continuity = VoiceSession._boot_continuity
    _continuity_decision = None


def test_boot_continuity() -> None:
    print("\n\033[1mVoiceSession._boot_continuity (§9 steps 3-4)\033[0m\n")
    orig_state_dir = CFG.STATE_DIR
    orig_workdir = CFG.WORKDIR
    orig_incognito = CFG.INCOGNITO
    orig_window = CFG.RESUME_WINDOW_S
    orig_claude_projects = os.environ.get("VORI_CLAUDE_PROJECTS_DIR")
    with tempfile.TemporaryDirectory() as state_td, \
            tempfile.TemporaryDirectory() as projects_td:
        CFG.STATE_DIR = state_td
        CFG.INCOGNITO = False
        CFG.RESUME_WINDOW_S = WINDOW
        os.environ["VORI_CLAUDE_PROJECTS_DIR"] = projects_td
        try:
            from vori import models as real_models
            platform = real_models.engine_status()["platform"]
            workdir = "/tmp/vori-test-workdir"
            CFG.WORKDIR = workdir

            # -- no ref at all (first run) -> fresh, and mints+writes one --
            stub = BootStub()
            VoiceSession._boot_continuity(stub)
            d = stub._continuity_decision
            check(d is not None and not d.resume and d.reason == "missing",
                  "no ref on disk -> a real Decision, fresh, reason "
                  "missing (proves decide() actually ran)")
            on_disk = continuity.read()
            check(on_disk.get("conversation_id") == d.conversation_id,
                  "the fresh decision's conversation_id is written to disk "
                  "before the bridge ever spawns")

            # -- a resumable ref: within the window, same folder/platform,
            #    transcript present -> resume, ref untouched -------------
            sid = str(uuid.uuid4())
            from vori.storage.cli_transcript import transcript_path
            path = transcript_path(sid, workdir)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"type": "user", "message": {}}\n',
                            encoding="utf-8")
            ref = _base_ref(sid, workdir, platform)
            ref["last_user_turn_at"] = NOW - 60
            continuity.write(ref)
            import vori.clock as clock_mod
            orig_wall = clock_mod.wall
            clock_mod.wall = lambda: NOW
            try:
                stub = BootStub()
                VoiceSession._boot_continuity(stub)
            finally:
                clock_mod.wall = orig_wall
            d = stub._continuity_decision
            check(d.resume and d.cli_session == sid,
                  "a fresh, in-window, same-folder ref -> resume")
            check(continuity.read() == ref,
                  "...and the ref on disk is untouched — resuming never "
                  "rotates (§12)")

            # -- past the window -> fresh, rotated on disk ---------------
            ref["last_user_turn_at"] = NOW - WINDOW - 1
            continuity.write(ref)
            clock_mod.wall = lambda: NOW
            try:
                stub = BootStub()
                VoiceSession._boot_continuity(stub)
            finally:
                clock_mod.wall = orig_wall
            d = stub._continuity_decision
            check(not d.resume and d.reason == "window",
                  "a ref past the six-hour window -> fresh, reason window")
            on_disk = continuity.read()
            check(on_disk["previous"]["conversation_id"] == ref["conversation_id"]
                  and on_disk["previous"]["ended_how"] == "window",
                  "...and the ref is rotated on disk — the old "
                  "conversation moves into previous")
            check(on_disk["cli_session"] == "",
                  "...with a fresh, empty cli_session waiting for the "
                  "next init event")

            # -- incognito -> fresh, but the ref on disk must NOT move ---
            continuity.write(ref)
            CFG.INCOGNITO = True
            before = continuity.read()
            stub = BootStub()
            VoiceSession._boot_continuity(stub)
            CFG.INCOGNITO = False
            d = stub._continuity_decision
            check(not d.resume and d.reason == "incognito",
                  "incognito at boot -> fresh, reason incognito")
            check(continuity.read() == before,
                  "§12: incognito never rotates the ref — the pre-"
                  "incognito conversation is still there afterwards")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.WORKDIR = orig_workdir
            CFG.INCOGNITO = orig_incognito
            CFG.RESUME_WINDOW_S = orig_window
            if orig_claude_projects is None:
                os.environ.pop("VORI_CLAUDE_PROJECTS_DIR", None)
            else:
                os.environ["VORI_CLAUDE_PROJECTS_DIR"] = orig_claude_projects


# == 5. VoiceSession._continuity_resume_failed ===============================

class FakeBridge:
    def __init__(self, alive_after_restart=True, raise_on_restart=False):
        self.session_id = "sid-original"
        self.workdir = "/tmp/vori-test-workdir"
        self.model = "claude-opus-5-5"
        self.platform = "claude"
        self.restart_calls: list[bool] = []
        self._alive_after_restart = alive_after_restart
        self._raise = raise_on_restart

    def restart(self, resume: bool = True) -> None:
        self.restart_calls.append(resume)
        if self._raise:
            raise RuntimeError("boom")
        self.session_id = "sid-fresh-after-restart" if not resume else self.session_id


class ResumeFailStub:
    _continuity_resume_failed = VoiceSession._continuity_resume_failed
    _continuity_resume_pending = True

    def __init__(self, bridge):
        self.bridge = bridge


def test_continuity_resume_failed() -> None:
    print("\n\033[1mVoiceSession._continuity_resume_failed — the one-shot "
          "fallback (§9 step 5)\033[0m\n")
    orig_state_dir = CFG.STATE_DIR
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            sid = str(uuid.uuid4())
            ref = _base_ref(sid, "/tmp/vori-test-workdir", "claude")
            continuity.write(ref)

            bridge = FakeBridge()
            stub = ResumeFailStub(bridge)
            stub._continuity_resume_pending = True
            VoiceSession._continuity_resume_failed(stub, "process died at spawn")

            check(bridge.restart_calls == [False],
                  "calls bridge.restart(resume=False) — exactly the one-"
                  "shot fallback, never resume=True")
            check(stub._continuity_resume_pending is False,
                  "clears the pending flag (never a second try)")
            on_disk = continuity.read()
            check(on_disk["previous"]["conversation_id"] == ref["conversation_id"]
                  and on_disk["previous"]["ended_how"] == "resume-failed",
                  "rotates the ref with ended_how=resume-failed, so Memory "
                  "-> Sessions can say why")
            check(stub._continuity_decision.reason == "resume-failed"
                  and not stub._continuity_decision.resume,
                  "installs a fresh Decision on the session so nothing "
                  "downstream still thinks it resumed")

            # Degrade, never crash: a restart that itself raises must not
            # propagate, and must not rotate a ref it never got to.
            continuity.write(ref)
            bad_bridge = FakeBridge(raise_on_restart=True)
            stub2 = ResumeFailStub(bad_bridge)
            stub2._continuity_resume_pending = True
            raised = False
            try:
                VoiceSession._continuity_resume_failed(
                    stub2, "process died at spawn")
            except Exception:
                raised = True
            check(not raised,
                  "a restart() that itself raises never propagates — R5, "
                  "never crash")
            check(continuity.read() == ref,
                  "...and does not rotate a ref on a restart that never "
                  "actually completed")
        finally:
            CFG.STATE_DIR = orig_state_dir


# == 6. VoiceSession._continuity_check_resume_turn ============================

class CheckTurnStub:
    _continuity_check_resume_turn = VoiceSession._continuity_check_resume_turn
    _continuity_looks_like_missing_session = staticmethod(
        VoiceSession._continuity_looks_like_missing_session)

    def __init__(self):
        self._continuity_resume_pending = False
        self.failed_calls: list[str] = []

    def _continuity_resume_failed(self, why: str) -> None:
        self.failed_calls.append(why)


def _turn(is_error=False, was_interrupted=False, error_detail=""):
    return cli_bridge.Turn(text_blocks=[], tool_calls=[], is_error=is_error,
                           was_interrupted=was_interrupted,
                           error_detail=error_detail)


def test_check_resume_turn() -> None:
    print("\n\033[1mVoiceSession._continuity_check_resume_turn (§3.1 step 6)"
          "\033[0m\n")

    # Not pending at all (no resume was attempted) -> never fires, whatever
    # the turn looks like.
    stub = CheckTurnStub()
    stub._continuity_resume_pending = False
    VoiceSession._continuity_check_resume_turn(
        stub, _turn(is_error=True, error_detail="no conversation found"),
        False)
    check(stub.failed_calls == [],
          "never fires when no resume was attempted this boot")

    # Pending, first turn clean -> consumes the flag, never fires.
    stub = CheckTurnStub()
    stub._continuity_resume_pending = True
    VoiceSession._continuity_check_resume_turn(stub, _turn(), False)
    check(stub.failed_calls == [] and stub._continuity_resume_pending is False,
          "a clean first turn consumes the pending flag without firing")

    # Pending, first turn errors with a real API error (not a missing-
    # session signal) -> must NOT fire. This is the false-positive guard:
    # firing here would throw away a perfectly good conversation over a
    # transient outage.
    stub = CheckTurnStub()
    stub._continuity_resume_pending = True
    VoiceSession._continuity_check_resume_turn(
        stub, _turn(is_error=True, error_detail="subtype=success "
                    "terminal_reason=api_error result='overloaded_error'"),
        False)
    check(stub.failed_calls == [],
          "a first-turn error that does NOT look like a missing session "
          "never triggers the fallback")

    # Pending, first turn errors with the CLI's own missing-session
    # wording -> fires, exactly once.
    stub = CheckTurnStub()
    stub._continuity_resume_pending = True
    VoiceSession._continuity_check_resume_turn(
        stub, _turn(is_error=True,
                    error_detail="result='No conversation found with "
                                "session ID abc'"),
        False)
    check(stub.failed_calls == ["result='No conversation found with "
                                "session ID abc'"],
          "a first-turn error that DOES look like a missing session "
          "triggers the fallback")

    # Interrupted (the user talked over it) must never read as a resume failure.
    stub = CheckTurnStub()
    stub._continuity_resume_pending = True
    VoiceSession._continuity_check_resume_turn(
        stub, _turn(is_error=True, was_interrupted=True,
                    error_detail="no conversation found"),
        False)
    check(stub.failed_calls == [],
          "an interrupted turn never triggers the fallback, even with "
          "the missing-session wording")

    # Superseded must never read as a resume failure either — its is_error
    # belongs to the turn that took the seat, not to this one.
    stub = CheckTurnStub()
    stub._continuity_resume_pending = True
    VoiceSession._continuity_check_resume_turn(
        stub, _turn(is_error=True, error_detail="no conversation found"),
        True)
    check(stub.failed_calls == [],
          "a superseded turn never triggers the fallback")

    # Turn TWO of a resumed conversation errors the same way -> the flag
    # was already consumed by turn one, so it must not fire again.
    stub = CheckTurnStub()
    stub._continuity_resume_pending = True
    VoiceSession._continuity_check_resume_turn(stub, _turn(), False)  # turn 1
    VoiceSession._continuity_check_resume_turn(
        stub, _turn(is_error=True, error_detail="no conversation found"),
        False)  # turn 2
    check(stub.failed_calls == [],
          "only the first turn back is ever checked — turn two's errors "
          "are just errors")


# == 7. VoiceSession._apply_restart (/model, /permission) ====================

class StubUI:
    def event(self, *a, **k):
        pass


class ApplyRestartStub:
    _apply_restart = VoiceSession._apply_restart

    def __init__(self, bridge):
        self.bridge = bridge
        self.ui = StubUI()
        self.continuity_calls: list[str] = []

    def _on_continuity_session_id(self, cli_session: str) -> None:
        self.continuity_calls.append(cli_session)


def test_apply_restart_calls_continuity() -> None:
    print("\n\033[1mVoiceSession._apply_restart — /model, /permission "
          "(§7.2 row 3)\033[0m\n")

    bridge = FakeBridge()
    stub = ApplyRestartStub(bridge)
    VoiceSession._apply_restart(stub, "model", "claude-haiku-4-5-20251001")
    check(bridge.restart_calls == [True],
          "restart() is called with its default resume=True — same "
          "conversation, new process")
    check(stub.continuity_calls == ["sid-original"],
          "...and _on_continuity_session_id runs afterwards with the "
          "surviving id")

    # A restart that fails must not call it at all — there is no new
    # process to write down.
    class RaisingBridge(FakeBridge):
        def restart(self, resume: bool = True) -> None:
            self.restart_calls.append(resume)
            raise RuntimeError("boom")

    stub2 = ApplyRestartStub(RaisingBridge())
    VoiceSession._apply_restart(stub2, "permission", "vori")
    check(stub2.continuity_calls == [],
          "a restart() that raises never reaches the continuity write")


# == 8. wiring present in start() / _recover_from_sleep (source proxy) ======

def test_wiring_present_in_start_and_wake() -> None:
    print("\n\033[1mwiring present in start() / _recover_from_sleep\033[0m\n")
    print("  (source-inspection proxy — start() and the wake path are too "
          "entangled with the audio stack to run in a unit test)\n")

    start_src = inspect.getsource(VoiceSession.start)
    check("self._boot_continuity()" in start_src,
          "start() calls _boot_continuity() before the bridge thread")
    # `_wake_bridge` stopped being a closure inside start(): the bridge is
    # built by `_build_brain_bridge` and brought up by `_start_brain_bridge`.
    build_src = inspect.getsource(VoiceSession._build_brain_bridge)
    bring_up_src = inspect.getsource(VoiceSession._start_brain_bridge)
    check("self._start_brain_bridge" in inspect.getsource(VoiceSession)
          and "_build_brain_bridge()" in bring_up_src,
          "the bridge bring-up (the old _wake_bridge) is still reached")
    check("resume=self._continuity_decision.cli_session" in build_src,
          "_wake_bridge passes the decision's cli_session into bridge_for "
          "as resume=")
    check("on_session_id=self._on_continuity_session_id" in build_src,
          "_wake_bridge wires on_session_id into bridge_for")
    check('self._continuity_resume_failed("process died at spawn")'
          in bring_up_src,
          "_wake_bridge falls back when the resumed process is already "
          "dead right after spawn")
    check("self._on_continuity_session_id(self.bridge.session_id)"
          in bring_up_src,
          "_wake_bridge writes the ref immediately for a resume that came "
          "up alive")

    # `_recover_from_sleep` is a thin wrapper since ebac8260; the body (and
    # the ref write) lives in `_recover_from_sleep_steps`.
    wake_src = (inspect.getsource(VoiceSession._recover_from_sleep)
                + inspect.getsource(VoiceSession._recover_from_sleep_steps))
    check("self._on_continuity_session_id(self.bridge.session_id)" in wake_src,
          "the wake path (restart(resume=True) after a sleep) also writes "
          "the ref")


# == 9. VoiceSession._on_continuity_session_id really writes the ref ========

class OnSessionIdStub:
    _on_continuity_session_id = VoiceSession._on_continuity_session_id

    def __init__(self, bridge):
        self.bridge = bridge
        self._session_id = "20260929-120000"


def test_on_continuity_session_id_writes_ref() -> None:
    print("\n\033[1mVoiceSession._on_continuity_session_id — the write "
          "actually lands (§7.2 rows 1-3)\033[0m\n")
    print("  mutation this proves: deleting the "
          "continuity.note_session_id(...) call inside "
          "_on_continuity_session_id. Sections 4-8 above all stub that "
          "method out, so none of them would notice.\n")
    orig_state_dir = CFG.STATE_DIR
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            new_sid = str(uuid.uuid4())
            bridge = FakeBridge()
            bridge.session_id = new_sid
            stub = OnSessionIdStub(bridge)
            VoiceSession._on_continuity_session_id(stub, new_sid)
            ref = continuity.read()
            check(ref.get("cli_session") == new_sid,
                  "the real method calls continuity.note_session_id — the "
                  "ref on disk carries the id, not just a stub's call-list")
            check(ref.get("cli_workdir") == bridge.workdir
                  and ref.get("model") == bridge.model
                  and ref.get("platform") == bridge.platform,
                  "...with the bridge's own workdir/model/platform")
        finally:
            CFG.STATE_DIR = orig_state_dir


# == 10. VoiceSession._note_turn_context really writes continuity ===========

class NoteTurnContextStub:
    _note_turn_context = VoiceSession._note_turn_context
    _first_text_at = None
    _ctxswap = None
    _continuity_decision = None
    _conv_seq_state = None

    def __init__(self):
        self.meter = context.ContextMeter(log_path=os.devnull)
        self.ui = type("U", (), {"event": staticmethod(
            lambda *a, **k: None)})()


def test_note_turn_context_writes_continuity() -> None:
    print("\n\033[1mVoiceSession._note_turn_context — the six-hour "
          "window's anchor actually moves (§7.2 row 5)\033[0m\n")
    print("  mutation this proves: deleting the continuity.note_turn(...) "
          "call inside _note_turn_context. test_ctxswap.py drives this "
          "same method for the context log but never reads continuity's "
          "ref, so that deletion left it — and all 50 tests here — "
          "green.\n")
    orig_state_dir = CFG.STATE_DIR
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            sid = str(uuid.uuid4())
            workdir = "/tmp/vori-test-workdir"
            continuity.write(_base_ref(sid, workdir, "claude"))

            turn = cli_bridge.Turn(text_blocks=["hi"], tool_calls=[],
                                   cache_read=1000, cache_creation=200,
                                   input_tokens=50, output_tokens=10)
            stub = NoteTurnContextStub()
            import vori.clock as clock_mod
            orig_wall = clock_mod.wall
            clock_mod.wall = lambda: NOW
            try:
                VoiceSession._note_turn_context(
                    stub, turn, NOW - 1, "hello", {}, True)
            finally:
                clock_mod.wall = orig_wall
            ref = continuity.read()
            check(ref["last_user_turn_at"] == NOW,
                  "a counted, from_user turn moves last_user_turn_at to "
                  "the real clock.wall() — the actual six-hour anchor, "
                  "not a mock's expectation")
            check(ref["ctx_tokens"] == turn.context_tokens,
                  "...and records ctx_tokens off the real turn")

            # A superseded turn is not `counted` — the anchor must not move.
            continuity.write(_base_ref(sid, workdir, "claude"))
            superseded_turn = cli_bridge.Turn(
                text_blocks=[], tool_calls=[], superseded=True)
            VoiceSession._note_turn_context(
                stub, superseded_turn, NOW - 1, "hello", {}, True)
            ref = continuity.read()
            check(ref["last_user_turn_at"] == NOW - 3600,
                  "a superseded turn is not counted, so the anchor does "
                  "not move")
        finally:
            CFG.STATE_DIR = orig_state_dir


# == 10b. _note_turn_context's seq matches the row _log_turn just wrote =====

def test_note_turn_context_writes_seq() -> None:
    print("\n\033[1mVoiceSession._note_turn_context — the ref's seq matches "
          "the turn row _log_turn just wrote (T5 follow-up)\033[0m\n")
    print("  mutation this proves: dropping `seq=seq` from the "
          "continuity.note_turn(...) call inside _note_turn_context — "
          "section 10 above never sets _conv_seq_state, so it would not "
          "notice.\n")
    orig_state_dir = CFG.STATE_DIR
    orig_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            sid = str(uuid.uuid4())
            workdir = "/tmp/vori-test-workdir"
            conv = "conv_20260929T020000Z_seqd"
            ref = _base_ref(sid, workdir, "claude")
            ref["conversation_id"] = conv
            continuity.write(ref)

            turn = cli_bridge.Turn(text_blocks=["hi"], tool_calls=[],
                                   cache_read=0, cache_creation=0,
                                   input_tokens=5, output_tokens=5)
            decision = continuity.Decision(
                resume=True, cli_session=sid, conversation_id=conv,
                reason="resumed", gap_s=10.0)

            import vori.clock as clock_mod
            orig_wall = clock_mod.wall
            clock_mod.wall = lambda: NOW
            try:
                stub = NoteTurnContextStub()
                stub._continuity_decision = decision
                # `_log_turn` already handed `record_turn` seq 5 for this
                # turn's row and advanced its own counter past it — the
                # state `_note_turn_context` sees is (conv, 6), one AHEAD
                # of what was actually written.
                stub._conv_seq_state = (conv, 6)
                VoiceSession._note_turn_context(
                    stub, turn, NOW - 1, "hello", {}, True)
            finally:
                clock_mod.wall = orig_wall

            got = continuity.read()
            check(got.get("seq") == 5,
                  "the ref's seq is the seq just written to the turn row "
                  "(state[1] - 1 = 5), not the state's own next-seq "
                  "lookahead (6)")

            # incognito: note_turn is a no-op, so the ref — seq included —
            # must not move at all.
            CFG.INCOGNITO = True
            before = continuity.read()
            clock_mod.wall = lambda: NOW + 100
            try:
                stub2 = NoteTurnContextStub()
                stub2._continuity_decision = decision
                stub2._conv_seq_state = (conv, 9)
                VoiceSession._note_turn_context(
                    stub2, turn, NOW - 1, "hello", {}, True)
            finally:
                clock_mod.wall = orig_wall
            after = continuity.read()
            check(after == before,
                  "incognito leaves the ref byte-identical, seq included, "
                  "even though the turn was counted and from_user")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.INCOGNITO = orig_incognito


# == 11. VoiceSession._boot_continuity degrades on exception (R5) ===========

def test_boot_continuity_degrades_on_exception() -> None:
    print("\n\033[1mVoiceSession._boot_continuity — degrades on exception, "
          "never crashes boot (R5)\033[0m\n")
    print("  mutation this proves: removing the try/except around "
          "_boot_continuity's body — a disk-full or permission error out "
          "of continuity.write (or models.engine_status / "
          "continuity.jsonl_ok) used to propagate straight out of "
          "start().\n")
    orig_state_dir = CFG.STATE_DIR
    orig_workdir = CFG.WORKDIR
    orig_incognito = CFG.INCOGNITO
    orig_window = CFG.RESUME_WINDOW_S
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        CFG.INCOGNITO = False
        CFG.RESUME_WINDOW_S = WINDOW
        CFG.WORKDIR = "/tmp/vori-test-workdir"
        try:
            stub = BootStub()
            orig_write = continuity.write

            def raising_write(*a, **k):
                raise OSError("disk full")

            continuity.write = raising_write
            raised = False
            try:
                try:
                    VoiceSession._boot_continuity(stub)
                except Exception:
                    raised = True
            finally:
                continuity.write = orig_write
            check(not raised,
                  "an exception out of continuity.write during the boot "
                  "decision never propagates out of _boot_continuity")
            d = stub._continuity_decision
            check(d is not None and not d.resume and d.reason == "error",
                  "...a fresh Decision (reason=error) is installed anyway, "
                  "so the session still has something to start with")
            check(bool(d.conversation_id),
                  "...carrying a real minted conversation_id, not an "
                  "empty placeholder")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.WORKDIR = orig_workdir
            CFG.INCOGNITO = orig_incognito
            CFG.RESUME_WINDOW_S = orig_window


# == 12. VoiceSession.swap_install rewrites the ref (T4, §7.2) ==============

class SwapInstallStub:
    swap_install = VoiceSession.swap_install
    _on_continuity_session_id = VoiceSession._on_continuity_session_id

    def __init__(self):
        self._session_id = "20260929-120000"
        self._main_gate = object()
        self.bridge = None
        self.ui = type("U", (), {
            "note_activity": staticmethod(lambda *a, **k: None)})()
        self._on_model_text = lambda *a, **k: None
        self._on_main_tool_result = lambda *a, **k: None
        self._on_tool_use = lambda *a, **k: None
        self._on_block_end = lambda *a, **k: None
        self._on_bridge_permission = lambda *a, **k: None


def test_swap_install_rewrites_ref() -> None:
    print("\n\033[1mVoiceSession.swap_install — a ctxswap rewrites the ref, "
          "same conversation (T4, §7.2)\033[0m\n")
    print("  mutation this proves: deleting the "
          "continuity.note_session_id(...) call inside swap_install — "
          "test_ctxswap.py drives swap_install against a FakeSession stub "
          "and would not notice a missing continuity call.\n")
    orig_state_dir = CFG.STATE_DIR
    orig_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        CFG.INCOGNITO = False
        try:
            sid = str(uuid.uuid4())
            workdir = "/tmp/vori-test-workdir"
            base = _base_ref(sid, workdir, "claude")
            continuity.write(base)

            new_sid = str(uuid.uuid4())
            replacement = FakeBridge()
            replacement.session_id = new_sid
            replacement.workdir = workdir
            replacement.model = "claude-opus-5-5"
            replacement.platform = "claude"

            VoiceSession.swap_install(SwapInstallStub(), replacement)

            ref = continuity.read()
            check(ref.get("cli_session") == new_sid,
                  "swap_install rewrites cli_session to the replacement's "
                  "id")
            check(ref.get("conversation_id") == base["conversation_id"],
                  "...but conversation_id is untouched — a swap is the "
                  "same conversation, not a new one (§7.1)")
            check(ref.get("previous") == {},
                  "...and nothing is rotated into `previous` — ctxswap is "
                  "not in the rotate list of §7.2")

            # Incognito: the ref must not move at all — same posture as
            # _boot_continuity (§12: "neither written nor rotated").
            CFG.INCOGNITO = True
            continuity.write(base)
            path = continuity._path()
            with open(path, "rb") as f:
                before_bytes = f.read()
            replacement2 = FakeBridge()
            replacement2.session_id = str(uuid.uuid4())
            VoiceSession.swap_install(SwapInstallStub(), replacement2)
            with open(path, "rb") as f:
                after_bytes = f.read()
            check(before_bytes == after_bytes,
                  "incognito leaves the ref file byte-identical")
            CFG.INCOGNITO = False

            # R5: a raising continuity.write must not escape swap_install
            # and break the swap already in flight.
            orig_write = continuity.write

            def raising_write(*a, **k):
                raise OSError("disk full")

            continuity.write = raising_write
            raised = False
            try:
                try:
                    VoiceSession.swap_install(SwapInstallStub(), replacement)
                except Exception:
                    raised = True
            finally:
                continuity.write = orig_write
            check(not raised,
                  "a raising continuity.write does not escape swap_install "
                  "(R5: degrade, never break the swap)")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.INCOGNITO = orig_incognito


def test_swap_install_wires_on_session_id() -> None:
    print("\n\033[1mVoiceSession.swap_install wires on_session_id onto the "
          "replacement (T5 review fix)\033[0m\n")
    print("  mutation this proves: deleting the `bridge.on_session_id = "
          "self._on_continuity_session_id` assignment inside swap_install — "
          "a swapped-in bridge that later restarts (a wake, /model) would "
          "silently stop reporting its new id to the ref.\n")
    orig_state_dir = CFG.STATE_DIR
    orig_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        CFG.INCOGNITO = False
        try:
            sid = str(uuid.uuid4())
            workdir = "/tmp/vori-test-workdir"
            base = _base_ref(sid, workdir, "claude")
            continuity.write(base)

            replacement = FakeBridge()
            replacement.session_id = str(uuid.uuid4())
            replacement.workdir = workdir

            stub = SwapInstallStub()
            VoiceSession.swap_install(stub, replacement)
            # ctxswap.py assigns `session.bridge = replacement` right after
            # `swap_install` returns, still holding the same lock — by the
            # time any restart could fire the callback, `self.bridge` is
            # always the replacement.
            stub.bridge = replacement

            check(replacement.on_session_id == stub._on_continuity_session_id,
                  "swap_install wires bridge.on_session_id to the session's "
                  "_on_continuity_session_id, the same callback a fresh or "
                  "resumed bridge gets")

            # A later restart on the swapped-in bridge (a wake, /model,
            # /permission) reports its new id the same way §7.2 row 3 says
            # any other restart does.
            new_id = str(uuid.uuid4())
            replacement.on_session_id(new_id)
            ref = continuity.read()
            check(ref.get("cli_session") == new_id,
                  "...so a restart on the swapped-in bridge reaches the ref "
                  "with its new cli_session id")
            check(ref.get("conversation_id") == base["conversation_id"],
                  "...without touching conversation_id — still the same "
                  "conversation")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.INCOGNITO = orig_incognito


def main() -> int:
    total_before = len(RAN)
    test_bridge_on_session_id()
    test_jsonl_ok()
    test_note_functions()
    test_boot_continuity()
    test_continuity_resume_failed()
    test_check_resume_turn()
    test_apply_restart_calls_continuity()
    test_wiring_present_in_start_and_wake()
    test_on_continuity_session_id_writes_ref()
    test_note_turn_context_writes_continuity()
    test_note_turn_context_writes_seq()
    test_boot_continuity_degrades_on_exception()
    test_swap_install_rewrites_ref()
    test_swap_install_wires_on_session_id()
    n = len(RAN) - total_before
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
