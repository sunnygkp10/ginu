#!/usr/bin/env python3
"""T7 — the
fresh verb, three doors.

`VoiceSession._start_fresh` is the one method behind all three doors: the
model's own verb (`taskctl conversation fresh`), the typed `/new`, and the
browser's `New conversation` button (`conversation.fresh` — T8 wires the
button itself; this only covers the backend act). This file drives the REAL
`_start_fresh` / `_fresh_try_install` / `_fresh_install_loop`, the REAL
`swap_install`, the REAL `continuity` module and a REAL `VerbServer` over a
real socket — stubbing only the bridge (a `claude` subprocess that never
was) and the minimal session state each method actually reads, the same
style `scripts/test_ctxswap.py` and `scripts/test_resume_wiring.py` use.

Each section names the mutation that would turn it red:
  1. The three doors — `VoiceSession._conversation_verb`, `VoiceSession.
     _cmd_new`, and `conversation_query`'s `conversation.fresh` command —
     all reach `_start_fresh`. Red if any of them stops calling it.
  2. `workers.VerbServer` routes `{"verb": "conversation", "action":
     "fresh"}` to `on_conversation`, refuses an unknown action, and
     refuses when no session wired it. Red if the branch is removed or
     the action check is dropped.
  3. `vori.taskctl.main`'s argv parsing for `conversation fresh`. Red if
     the `elif verb == "conversation"` branch is removed or stops setting
     `action`.
  4. `_start_fresh` rotates the ref with the given reason, mints a new
     conversation id, and is idempotent while one reset is already
     pending. Red if the rotate call or the pending guard is removed.
  5. `_start_fresh` under incognito still resets functionally but never
     touches the ref on disk (§12). Red if the incognito guard is
     removed either way.
  6. `_fresh_try_install` waits for a real gap before touching the bridge
     — never mid-turn. Red if the `swap_gap()` check is removed.
  7. The install sends NOTHING to either bridge — no handover, no seed,
     no catch-up (by design). Red if
     a seed/handover send is ever added back.
  8. The install resets `_conv_seq_state` and installs a fresh
     `_continuity_decision` naming the new conversation id — the seq a
     turn gets next genuinely comes back as 0. Red if either is dropped.
  9. The install emits the divider row and refreshes the conversation
     slice — but only outside incognito. Red if either call is removed,
     or if incognito stops suppressing them.

    python scripts/test_start_fresh.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import continuity, ui, workers  # noqa: E402
from vori import conversation_query  # noqa: E402
from vori import taskctl  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state.registry import Registry  # noqa: E402

FAILS: list[str] = []
RAN: list[str] = []


def check(ok: bool, what: str) -> None:
    RAN.append(what)
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


NOW = 1_790_100_000.0


def _base_ref(sid: str, workdir: str) -> dict:
    return {
        "schema_version": 1,
        "conversation_id": "conv_20260929T000000Z_aaaa",
        "platform": "claude",
        "cli_session": sid,
        "cli_workdir": workdir,
        "model": "claude-opus-5-5",
        "started_at": NOW - 3600,
        "last_user_turn_at": NOW - 60,
        "ctx_tokens": 5000,
        "vori_sessions": ["20260929-000000"],
        "previous": {},
    }


# == 1. the three doors reach _start_fresh ===================================

class RecordingStartFresh:
    """Shared by every "does this door reach `_start_fresh`" test — the
    real handler methods run unmodified, only `_start_fresh` itself is
    swapped for a recorder."""

    def __init__(self):
        self.calls: list[str] = []

    def _start_fresh(self, reason: str = "fresh") -> dict:
        self.calls.append(reason)
        return {"ok": True, "pending": True}


class ConversationVerbStub(RecordingStartFresh):
    _conversation_verb = VoiceSession._conversation_verb


class CmdNewStub(RecordingStartFresh):
    _cmd_new = VoiceSession._cmd_new


def test_model_verb_reaches_start_fresh() -> None:
    print("\n\033[1mdoor 1: taskctl conversation fresh -> "
          "Session._conversation_verb -> _start_fresh\033[0m\n")
    stub = ConversationVerbStub()
    result = VoiceSession._conversation_verb(stub, {"action": "fresh"})
    check(stub.calls == ["fresh"],
          "_conversation_verb calls _start_fresh('fresh')")
    check(result == {"ok": True, "pending": True},
          "...and hands back whatever _start_fresh answered, unchanged")


def test_new_command_reaches_start_fresh() -> None:
    print("\n\033[1mdoor 2: /new -> Session._cmd_new -> _start_fresh\033[0m\n")
    stub = CmdNewStub()
    VoiceSession._cmd_new(stub, "")
    check(stub.calls == ["fresh"], "_cmd_new calls _start_fresh('fresh')")

    from vori import commands
    check(commands.tier_of("new") == commands.CONSEQUENTIAL,
          "/new is CONSEQUENTIAL — the model must use the dedicated verb, "
          "never `taskctl command new`, to skip the ask")

    import inspect
    src = inspect.getsource(VoiceSession._register_commands)
    check('"new"' in src and "_cmd_new" in src,
          "/new is actually registered in _register_commands (source "
          "inspection, same proxy test_resume_wiring.py uses for start())")


def test_act_reaches_start_fresh() -> None:
    print("\n\033[1mdoor 3: act conversation.fresh -> _start_fresh\033[0m\n")
    calls: list[str] = []

    def start_fresh(reason: str) -> dict:
        calls.append(reason)
        return {"pending": True}

    reg = Registry()
    conversation_query.register(reg, lambda: "conv-x", start_fresh)
    try:
        result = reg.run_command("conversation.fresh", {})
    except Exception as e:      # noqa: BLE001 — a clean check failure beats
        result, calls[:] = {}, []                     # a bare traceback
        check(False, f"conversation.fresh command exists and runs — "
                     f"{e.__class__.__name__}: {e}")
    check(calls == ["fresh"],
          "the conversation.fresh command calls start_fresh('fresh')")
    check(result == {"pending": True},
          "...and returns exactly what it answered — the {pending: true} "
          "shape §7.5 specifies")

    # `start_fresh=None` (no caller has wired it) must not raise at
    # registration and must simply not offer the command.
    reg2 = Registry()
    conversation_query.register(reg2, lambda: "conv-x")
    check("conversation.fresh" not in reg2.commands,
          "start_fresh=None registers no command, rather than crashing")


# == 2. VerbServer routes "conversation fresh" ===============================

def test_verb_server_routes_conversation_fresh() -> None:
    print("\n\033[1mworkers.VerbServer routes {verb: conversation, "
          "action: fresh}\033[0m\n")
    seen: list[dict] = []
    server = workers.VerbServer(
        None, on_conversation=lambda req: (seen.append(req)
                                           or {"ok": True, "pending": True}))
    reply = server._dispatch({"verb": "conversation", "action": "fresh"})
    check(reply == {"ok": True, "pending": True},
          "a well-formed request reaches on_conversation and its answer "
          "comes straight back")
    check(len(seen) == 1 and seen[0].get("action") == "fresh",
          "...with the request itself, action included")

    reply = server._dispatch({"verb": "conversation", "action": "bogus"})
    check(reply.get("ok") is False and len(seen) == 1,
          "an unknown action is refused BEFORE on_conversation ever runs")

    no_hook = workers.VerbServer(None)
    reply = no_hook._dispatch({"verb": "conversation", "action": "fresh"})
    check(reply.get("ok") is False,
          "no on_conversation wired at all is refused, not a crash")


def test_verb_server_conversation_over_real_socket() -> None:
    print("\n\033[1mworkers.VerbServer, over a real unix socket\033[0m\n")
    import tempfile as _tf
    orig_socket = workers.SOCKET_PATH
    workers.SOCKET_PATH = os.path.join(_tf.mkdtemp(), "test.sock")
    seen: list[dict] = []
    server = workers.VerbServer(
        None, on_conversation=lambda req: (seen.append(req)
                                           or {"ok": True, "pending": True}))
    server.start()
    try:
        reply = taskctl.request({"verb": "conversation", "action": "fresh"},
                                path=workers.SOCKET_PATH)
        check(reply == {"ok": True, "pending": True},
              "taskctl.request over the real socket reaches on_conversation")
        check(len(seen) == 1, "...exactly once")
    finally:
        server.stop()
        workers.SOCKET_PATH = orig_socket


# == 3. taskctl.main's argv parsing ==========================================

def test_taskctl_argv_parsing() -> None:
    print("\n\033[1mvori.taskctl.main(['conversation', 'fresh'])\033[0m\n")
    captured: list[dict] = []
    real_request = taskctl.request
    taskctl.request = lambda payload, **kw: (captured.append(payload)
                                             or {"ok": True})
    try:
        taskctl.main(["conversation", "fresh"])
        got = captured[-1] if captured else None
        check(got == {"verb": "conversation", "action": "fresh"},
              f"builds the expected payload, got {got}")
    finally:
        taskctl.request = real_request

    check("conversation fresh" in taskctl.__doc__,
          "the verb is named in the module's own usage docstring")


# == 4. _start_fresh rotates the ref, mints an id, is idempotent ============

class StartFreshStub:
    _start_fresh = VoiceSession._start_fresh
    _run_loop = lambda self, name, fn: fn      # the lifecycle-row wrapper: not under test

    def __init__(self):
        self._fresh_pending = ""
        self._fresh_conv_id = ""
        self.loop_calls = 0

    def _fresh_install_loop(self) -> None:
        # The real loop is covered separately (section 6-9, via
        # _fresh_try_install directly) — this only proves _start_fresh
        # spawned exactly one attempt, without actually polling for a gap.
        self.loop_calls += 1


def test_start_fresh_rotates_and_mints() -> None:
    print("\n\033[1m_start_fresh rotates the ref and mints a new "
          "conversation id (§7.2 row 'fresh (B or C)')\033[0m\n")
    print("  mutation this proves: removing the `continuity.write("
          "continuity.rotate(...))` call inside _start_fresh — the ref "
          "would stay exactly as it was.\n")
    orig_state_dir = CFG.STATE_DIR
    orig_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        CFG.INCOGNITO = False
        try:
            sid = str(uuid.uuid4())
            workdir = "/tmp/vori-test-workdir"
            old_id = "conv_20260929T000000Z_aaaa"
            continuity.write(_base_ref(sid, workdir))

            stub = StartFreshStub()
            result = VoiceSession._start_fresh(stub, "fresh")
            check(result == {"ok": True, "pending": True},
                  "the immediate answer is {ok: true, pending: true}")
            check(bool(stub._fresh_pending) and bool(stub._fresh_conv_id),
                  "a reset is now marked pending, with an id already minted")

            ref = continuity.read()
            check(ref.get("conversation_id") == stub._fresh_conv_id,
                  "the ref's CURRENT slot already carries the new id")
            check(ref.get("conversation_id") != old_id,
                  "...which is genuinely a new id, not the old one")
            check(ref.get("cli_session") == "",
                  "...with no cli_session yet — nothing has been said to "
                  "it")
            previous = ref.get("previous") or {}
            check(previous.get("conversation_id") == old_id,
                  "the OLD conversation moved into `previous`")
            check(previous.get("ended_how") == "fresh",
                  "...tagged with the reason _start_fresh was given")

            time.sleep(0.05)
            check(stub.loop_calls == 1,
                  "exactly one install attempt was spawned")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.INCOGNITO = orig_incognito


def test_start_fresh_idempotent() -> None:
    print("\n\033[1m_start_fresh is idempotent while one reset is "
          "pending (§3.3: 'a second fresh while one is pending')\033[0m\n")
    print("  mutation this proves: removing the `if self._fresh_pending: "
          "return ...` guard — a second call would rotate the ref again "
          "and mint a second id.\n")
    orig_state_dir = CFG.STATE_DIR
    orig_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        CFG.INCOGNITO = False
        try:
            sid = str(uuid.uuid4())
            workdir = "/tmp/vori-test-workdir"
            continuity.write(_base_ref(sid, workdir))

            stub = StartFreshStub()
            VoiceSession._start_fresh(stub, "fresh")
            first_id = stub._fresh_conv_id
            ref_after_first = continuity.read()

            second = VoiceSession._start_fresh(stub, "fresh")
            check(second == {"ok": True, "pending": True},
                  "the second call answers the same shape")
            check(stub._fresh_conv_id == first_id,
                  "...without minting a second id")
            check(continuity.read() == ref_after_first,
                  "...and without touching the ref a second time")

            time.sleep(0.05)
            check(stub.loop_calls == 1,
                  "only the FIRST call spawned an install attempt")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.INCOGNITO = orig_incognito


def test_start_fresh_incognito() -> None:
    print("\n\033[1m_start_fresh under incognito — resets in memory, "
          "never touches the ref (§12)\033[0m\n")
    print("  mutation this proves: removing the `if not CFG.INCOGNITO:` "
          "guard around the rotate/write — an incognito start-fresh would "
          "leak a rotate onto disk.\n")
    orig_state_dir = CFG.STATE_DIR
    orig_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            sid = str(uuid.uuid4())
            workdir = "/tmp/vori-test-workdir"
            continuity.write(_base_ref(sid, workdir))
            path = continuity._path()
            with open(path, "rb") as f:
                before_bytes = f.read()

            CFG.INCOGNITO = True
            stub = StartFreshStub()
            result = VoiceSession._start_fresh(stub, "fresh")
            check(result == {"ok": True, "pending": True},
                  "incognito still answers pending — the control works, "
                  "it just writes nothing")
            check(bool(stub._fresh_pending) and bool(stub._fresh_conv_id),
                  "...the reset is genuinely marked pending in memory")

            with open(path, "rb") as f:
                after_bytes = f.read()
            check(before_bytes == after_bytes,
                  "the ref file on disk is byte-identical — not written, "
                  "not rotated")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.INCOGNITO = orig_incognito


# == 5-9. _fresh_try_install: the gap, no handover, seq reset, divider ======

class FreshBridge:
    """A `claude` subprocess that never was — genuinely blank, the way
    T7's replacement is: nothing is ever sent to it before install."""

    def __init__(self, name: str = "bridge"):
        self.name = name
        self.alive = True
        self.started = False
        self.stopped = False
        self.sent: list[str] = []
        self.session_id = None
        self.workdir = "/tmp/vori-test-workdir"
        self.model = "claude-opus-5-5"
        self.platform = "claude"
        self.on_text = lambda t: None
        self.on_block_end = lambda: None
        self.on_tool_use = lambda n, i: None
        self.on_tool_result = lambda r: None
        self.on_user_echo = lambda t: None
        self.on_permission = lambda r, n, i: None
        self.on_session_id = lambda sid: None

    def start(self) -> None:
        self.started = True

    def send(self, text: str) -> None:
        self.sent.append(text)

    def stop(self) -> None:
        self.stopped = True
        self.alive = False


class FakeUI:
    def __init__(self):
        self.events: list[tuple] = []

    def event(self, kind, text, level=0, status=None, at=None) -> None:
        self.events.append((kind, text, at))

    @staticmethod
    def note_activity(*a, **k) -> None:
        pass


class InstallStub:
    """Everything `_fresh_try_install` and the REAL `swap_install` need,
    and nothing else — the same discipline `test_ctxswap.py`'s
    `FakeSession` and `test_resume_wiring.py`'s `SwapInstallStub` use."""

    _fresh_try_install = VoiceSession._fresh_try_install
    swap_install = VoiceSession.swap_install
    _on_continuity_session_id = VoiceSession._on_continuity_session_id
    # Only `test_install_resets_seq_and_decision` calls this, through the
    # real `_next_conv_seq` — bound here so that call doesn't need its own
    # stub class.
    _next_conv_seq = VoiceSession._next_conv_seq
    _seed_conv_seq = VoiceSession._seed_conv_seq

    def __init__(self, old_bridge: FreshBridge | None = None):
        self.bridge = old_bridge or FreshBridge(name="old")
        self._fresh_pending = ""
        self._fresh_conv_id = ""
        self._busy = threading.Lock()
        self._continuity_decision = None
        self._conv_seq_state = None
        self._session_id = "20260929-120000"
        self._main_gate = object()
        self.ui = FakeUI()
        self._on_model_text = lambda *a, **k: None
        self._on_main_tool_result = lambda *a, **k: None
        self._on_tool_use = lambda *a, **k: None
        self._on_block_end = lambda *a, **k: None
        self._on_bridge_permission = lambda *a, **k: None
        self.gap_open = True
        self.gap_reason = ""
        self.build_fails = False
        self.built: FreshBridge | None = None
        self.meta_sync_calls = 0
        self.logged: list[str] = []

    def swap_gap(self):
        return (self.gap_open, self.gap_reason)

    def swap_build_bridge(self):
        if self.build_fails:
            return None
        self.built = self.built or FreshBridge(name="new")
        return self.built

    def _state_conversation_meta_sync(self) -> None:
        self.meta_sync_calls += 1

    def _log(self, line: str) -> None:
        self.logged.append(line)


def _pend(stub: InstallStub, reason: str = "fresh") -> str:
    """What `_start_fresh` itself already did before spawning the install
    loop, in every test that exercises `_fresh_try_install` directly:
    the ref is already rotated onto the new id by the time an install
    attempt ever runs."""
    new_id = continuity.mint_conversation_id(NOW)
    continuity.write(continuity.rotate(
        continuity.read(), ended_how=reason,
        new_conversation_id=new_id, now=NOW))
    stub._fresh_pending, stub._fresh_conv_id = reason, new_id
    return new_id


def test_install_waits_for_the_gap() -> None:
    print("\n\033[1m_fresh_try_install never touches the bridge without "
          "a real gap\033[0m\n")
    print("  mutation this proves: removing both `swap_gap()` checks "
          "inside _fresh_try_install (there are two, defence in depth "
          "around the lock acquire) — the install would land mid-turn.\n")
    orig_state_dir = CFG.STATE_DIR
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            continuity.write(_base_ref(str(uuid.uuid4()),
                                       "/tmp/vori-test-workdir"))
            stub = InstallStub()
            _pend(stub)
            stub.gap_open, stub.gap_reason = False, "a turn is running"
            old = stub.bridge

            done = VoiceSession._fresh_try_install(stub)
            check(done is False,
                  "no gap -> the attempt is not done, try again later")
            check(stub.bridge is old, "...and the live bridge never moved")
            check(bool(stub._fresh_pending),
                  "...and the reset is still pending")
            check(stub.built is None,
                  "...a replacement was never even built while blocked")

            stub.gap_open = True
            done = VoiceSession._fresh_try_install(stub)
            check(done is True, "a real gap -> the attempt completes")
            check(stub.bridge is stub.built,
                  "...and the live bridge is now the replacement")
        finally:
            CFG.STATE_DIR = orig_state_dir


def test_install_sends_no_handover() -> None:
    print("\n\033[1m_fresh_try_install carries nothing over — no seed, "
          "no handover, no catch-up (the user, 2026-09-29, answer 3)\033[0m\n")
    print("  mutation this proves: adding back a "
          "`replacement.send(prompts.seed_message(...))` (or any send to "
          "the OLD bridge) inside _fresh_try_install.\n")
    orig_state_dir = CFG.STATE_DIR
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            continuity.write(_base_ref(str(uuid.uuid4()),
                                       "/tmp/vori-test-workdir"))
            stub = InstallStub()
            _pend(stub)
            old = stub.bridge

            assert VoiceSession._fresh_try_install(stub) is True
            check(old.sent == [],
                  "the old (live) bridge was never sent anything before "
                  "being killed")
            check(stub.built.sent == [],
                  "...and neither was the replacement — it is genuinely "
                  "blank, and answers only once the user speaks to it")
            check(stub.built.started is True,
                  "...though it WAS started — spawned, just never seeded")
        finally:
            CFG.STATE_DIR = orig_state_dir


def test_install_resets_seq_and_decision() -> None:
    print("\n\033[1m_fresh_try_install installs a fresh "
          "_continuity_decision and resets the seq counter — the next "
          "turn's seq genuinely comes back as 0\033[0m\n")
    print("  mutation this proves: dropping the `self._continuity_"
          "decision = continuity.Decision(...)` assignment, or dropping "
          "`self._conv_seq_state = None` — a later turn would either log "
          "under the OLD conversation id or keep the old seq counter.\n")
    orig_state_dir = CFG.STATE_DIR
    orig_home = os.environ.get("VORI_HOME")
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        os.environ["VORI_HOME"] = td
        try:
            continuity.write(_base_ref(str(uuid.uuid4()),
                                       "/tmp/vori-test-workdir"))
            stub = InstallStub()
            new_id = _pend(stub)
            # Simulate a mid-conversation counter from the OLD conversation
            # — if this survives the install, the next turn would collide
            # with rows the new conversation never wrote.
            stub._conv_seq_state = ("conv_20260929T000000Z_aaaa", 41)

            assert VoiceSession._fresh_try_install(stub) is True
            d = stub._continuity_decision
            check(d is not None and d.conversation_id == new_id,
                  "_continuity_decision now names the new conversation")
            check(d is not None and d.resume is False and d.reason == "fresh",
                  "...marked fresh, not a resume")
            check(stub._conv_seq_state is None,
                  "_conv_seq_state was cleared, not left pointing at the "
                  "old conversation's counter")

            next_seq = VoiceSession._next_conv_seq(stub, new_id)
            check(next_seq == 0,
                  f"the very next turn's seq for the new conversation is "
                  f"0, got {next_seq}")
        finally:
            CFG.STATE_DIR = orig_state_dir
            if orig_home is None:
                os.environ.pop("VORI_HOME", None)
            else:
                os.environ["VORI_HOME"] = orig_home


def test_install_emits_divider_and_syncs_slice() -> None:
    print("\n\033[1m_fresh_try_install emits the divider row and "
          "refreshes the conversation slice — outside incognito only "
          "(§3.3 step 3, §12)\033[0m\n")
    print("  mutation this proves: removing the `ui.event(ui.KIND_"
          "DIVIDER, ...)` call, or the `_state_conversation_meta_sync()` "
          "call, or the `if not CFG.INCOGNITO:` guard around either.\n")
    orig_state_dir = CFG.STATE_DIR
    orig_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        CFG.INCOGNITO = False
        try:
            continuity.write(_base_ref(str(uuid.uuid4()),
                                       "/tmp/vori-test-workdir"))
            stub = InstallStub()
            _pend(stub)
            assert VoiceSession._fresh_try_install(stub) is True
            dividers = [e for e in stub.ui.events if e[0] == ui.KIND_DIVIDER]
            check(len(dividers) == 1 and dividers[0][1] == "New conversation",
                  "exactly one divider row, with the exact wire text §4.1 "
                  "specifies")
            check(dividers[0][2] is not None,
                  "...carrying a real `at` timestamp, not None")
            check(stub.meta_sync_calls == 1,
                  "the conversation slice was refreshed once")

            # Incognito: the bridge still swaps (the control still WORKS),
            # but neither the divider nor the slice sync may fire — §12
            # is explicit that an incognito screen shows nothing from
            # before, and the slice sync would leak the ref's `previous`
            # block, which incognito never rotated in the first place.
            CFG.INCOGNITO = True
            stub2 = InstallStub()
            _pend(stub2)
            assert VoiceSession._fresh_try_install(stub2) is True
            check(stub2.bridge is stub2.built,
                  "incognito still installs the replacement bridge")
            check(not any(e[0] == ui.KIND_DIVIDER for e in stub2.ui.events),
                  "...but no divider row")
            check(stub2.meta_sync_calls == 0,
                  "...and no slice sync either")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.INCOGNITO = orig_incognito


def test_no_divider_until_the_install_actually_lands() -> None:
    print("\n\033[1mthe divider row fires exactly once, and only once the "
          "install has actually landed\033[0m\n")
    print("  mutation this proves: the same no-op swap as above, PLUS —"
          " uniquely to this test — a divider fired while a reset is "
          "merely pending (no gap yet) would leave a ghost row on screen "
          "for a conversation that never actually changed.\n")
    orig_state_dir = CFG.STATE_DIR
    orig_incognito = CFG.INCOGNITO
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        CFG.INCOGNITO = False
        try:
            continuity.write(_base_ref(str(uuid.uuid4()),
                                       "/tmp/vori-test-workdir"))

            # Pending, but blocked mid-turn — no gap yet, so no install
            # has happened, so no divider may have fired.
            stub = InstallStub()
            _pend(stub)
            stub.gap_open, stub.gap_reason = False, "a turn is running"
            done = VoiceSession._fresh_try_install(stub)
            check(done is False, "no gap yet -> the attempt is not done")
            check(not any(e[0] == ui.KIND_DIVIDER for e in stub.ui.events),
                  "...and no divider row fired while only pending")

            # The gap opens -> the install actually lands -> exactly one
            # divider, carrying a real `at`.
            stub.gap_open = True
            done = VoiceSession._fresh_try_install(stub)
            check(done is True, "gap opens -> the install completes")
            dividers = [e for e in stub.ui.events if e[0] == ui.KIND_DIVIDER]
            check(len(dividers) == 1 and dividers[0][1] == "New conversation",
                  "exactly one divider row once installed")
            check(dividers[0][2] is not None,
                  "...carrying a real `at` timestamp, not None")

            # Incognito: the install still lands, but no divider at all.
            CFG.INCOGNITO = True
            stub2 = InstallStub()
            _pend(stub2)
            done2 = VoiceSession._fresh_try_install(stub2)
            check(done2 is True, "incognito install still completes")
            check(not any(e[0] == ui.KIND_DIVIDER for e in stub2.ui.events),
                  "...but incognito emits no divider row at all")
        finally:
            CFG.STATE_DIR = orig_state_dir
            CFG.INCOGNITO = orig_incognito


# == 10. after install: the decision, the rotated ref, and conversation.history ==

def test_decision_and_history_agree_on_the_new_id() -> None:
    print("\n\033[1mafter install, _continuity_decision, the rotated ref, "
          "and conversation.history (no conv param) all name the SAME new "
          "conversation id\033[0m\n")
    print("  mutation this proves: hard-coding the `conversation_id=` the "
          "post-install Decision carries (instead of the minted `new_id`) "
          "— the decision, the ref on disk, and the id `_start_fresh` "
          "itself handed out would quietly disagree.\n")
    orig_state_dir = CFG.STATE_DIR
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        try:
            continuity.write(_base_ref(str(uuid.uuid4()),
                                       "/tmp/vori-test-workdir"))
            stub = InstallStub()
            new_id = _pend(stub)

            assert VoiceSession._fresh_try_install(stub) is True
            d = stub._continuity_decision
            check(d is not None and d.conversation_id == new_id,
                  "_continuity_decision names the id _start_fresh minted")
            ref_after = continuity.read()
            check(ref_after.get("conversation_id") == new_id,
                  "...which matches the rotated ref's own conversation_id "
                  "on disk (non-incognito)")

            reg = Registry()
            conversation_query.register(
                reg, lambda: (stub._continuity_decision.conversation_id
                             if stub._continuity_decision else ""))
            resp = reg.run_query("conversation.history", {})
            check(resp.get("conv") == new_id,
                  "conversation.history with no conv param resolves to "
                  "the new conversation id, not the old one")
        finally:
            CFG.STATE_DIR = orig_state_dir


def test_fresh_takes_a_pending_engine_switch() -> None:
    """Engine switching §6.4: `/new` and an engine switch armed together
    resolve to ONE install, on the engine the user picked — and with nothing
    pending, a fresh start stays pinned to the live platform."""
    print("\n\033[1ma fresh start lands a pending engine switch, once\033[0m\n")
    from vori import ctxswap, models

    class SwitchStub(InstallStub):
        swap_switch_settled = VoiceSession.swap_switch_settled
        _install_engine_switch = VoiceSession._install_engine_switch

        def __init__(self):
            super().__init__()
            self.asked: list = []
            self._on_auth_failed = lambda *a: None
            self._on_main_task_event = lambda *a: None
            from vori import context
            self.meter = context.ContextMeter(log_path=os.devnull)

        def swap_build_bridge(self, platform=None):
            self.asked.append(platform)
            b = InstallStub.swap_build_bridge(self)
            if b is not None:
                b.platform = platform or self.bridge.platform
            return b

    orig_state_dir = CFG.STATE_DIR
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        os.environ["VORI_HOME"] = os.path.join(td, "home")
        try:
            models._settings_path().parent.mkdir(parents=True, exist_ok=True)
            continuity.write(_base_ref(str(uuid.uuid4()),
                                       "/tmp/vori-test-workdir"))
            stub = SwitchStub()
            stub._ctxswap = ctxswap.SwapController(stub)   # never started
            stub._ctxswap.request("engine switch to codex", target="codex")
            # An attempt already built from the conversation that is ending.
            stale = FreshBridge(name="stale-switch")
            stub._ctxswap._replacement = stale
            stub._ctxswap.state = ctxswap.READY
            _pend(stub)
            done = VoiceSession._fresh_try_install(stub)
            time.sleep(0.1)
            check(done is True and stub.asked == ["codex"]
                  and stub.bridge.platform == "codex",
                  "the fresh conversation starts on the engine the user picked")
            check(stub._ctxswap.target == "" and stub._ctxswap._forced == ""
                  and stub._ctxswap.state == ctxswap.IDLE,
                  "...and the switch is settled, not left armed")
            check(stale.stopped,
                  "...and the attempt seeded with the old conversation is "
                  "thrown away, never installed over the new one")

            stub2 = SwitchStub()
            stub2._ctxswap = ctxswap.SwapController(stub2)
            _pend(stub2)
            VoiceSession._fresh_try_install(stub2)
            check(stub2.asked == [None] and stub2.bridge.platform == "claude",
                  "with no switch pending a fresh start is pinned to the "
                  "live platform, as before")
        finally:
            CFG.STATE_DIR = orig_state_dir


def main() -> int:
    total_before = len(RAN)
    test_model_verb_reaches_start_fresh()
    test_new_command_reaches_start_fresh()
    test_act_reaches_start_fresh()
    test_verb_server_routes_conversation_fresh()
    test_verb_server_conversation_over_real_socket()
    test_taskctl_argv_parsing()
    test_start_fresh_rotates_and_mints()
    test_start_fresh_idempotent()
    test_start_fresh_incognito()
    test_install_waits_for_the_gap()
    test_install_sends_no_handover()
    test_install_resets_seq_and_decision()
    test_install_emits_divider_and_syncs_slice()
    test_no_divider_until_the_install_actually_lands()
    test_decision_and_history_agree_on_the_new_id()
    test_fresh_takes_a_pending_engine_switch()
    n = len(RAN) - total_before
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
