#!/usr/bin/env python3
"""Can the conversation be rebuilt without anybody noticing it happened?

Decision 0022 replaces the model process periodically and reseeds it from a
written handover, because the missing three seconds of every reply is
conversation history and nothing else. The mechanism is a pointer assignment;
everything that can go wrong is scheduling. So this drives the REAL
`SwapController`, the REAL `ContextMeter` and the REAL `VoiceSession.swap_gap`
against two stubs and no others — a fake bridge in place of the `claude`
subprocess, and a fake session in place of the audio stack. Every threshold,
branch and lock under test is the one that ships.

Nothing here opens an audio device. There is a live voice session on this
machine and it owns the microphone.

Seven things, in the order they can hurt:
  1. THE GAP. A swap mid-turn, mid-sentence or mid-utterance is the one
     unrecoverable failure. Every blocking condition, individually.
  2. NO ABANDONMENT. The note is written by a separate process off the
     turn lock, so the user talking straight through it changes nothing. It used
     to be written by the live process under the lock and given up the
     instant the user spoke.
  3. THE SEED. Three tiers, and the distinction between them is the design.
  4. THE TRIGGER. Fixed on context size alone — a median
     that a single 39-second turn can move is worse than no trigger at all,
     and measurement (r = -0.10, 37k-164k tokens) says latency was never the
     signal to swap on.
  5. RISK 1 — knowing what was forgotten. The dangerous failure is not "I
     don't remember", it is a confident reconstruction.
  6. RISK 2 — anything said after the cut, worker news included: it reaches
     the replacement exactly once, whole, however long the window runs.
  7. RISK 3 — a parked approval awaiting a spoken yes.

    .venv/bin/python scripts/test_ctxswap.py
"""
from __future__ import annotations

import os
import sys
import types
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Keep the real log out of the way of a test run. `context._default_path`
# already redirects anything launched from scripts/, but naming it here means
# the file is ours and the assertions can read it.
os.environ.setdefault("VORI_CTX_LOG", "0")

from vori import clock, context, ctxswap, prompts  # noqa: E402
from vori.cli_bridge import Turn  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.session import VoiceSession  # noqa: E402

GREEN, RED, DIM, BOLD, OFF = (
    "\033[32m", "\033[31m", "\033[2m", "\033[1m", "\033[0m")


def ok(msg: str) -> None:
    print(f"  {GREEN}✓{OFF} {msg}")


def bad(fails: list, msg: str) -> None:
    fails.append(msg)
    print(f"  {RED}✗{OFF} {msg}")


def check(fails: list, cond: bool, good: str, wrong: str) -> bool:
    if cond:
        ok(good)
    else:
        bad(fails, wrong)
    return cond


def _transcript(lines: list[str]) -> str:
    """A real transcript file, because the summariser reads the disk."""
    import tempfile
    import atexit
    fd, path = tempfile.mkstemp(prefix="session-", suffix=".md")
    atexit.register(lambda: os.path.exists(path) and os.unlink(path))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        for line in lines:
            f.write(line + "\n\n")
    return path


# -- the two stubs -------------------------------------------------------------


class FakeBridge:
    """A `claude` subprocess that never was.

    `reply` is what the next turn returns; `hang` makes `wait_for_turn` never
    finish, which is how the abandonment path is reached. Records everything
    sent, because most of what this file asserts is "did the right words reach
    the right process".
    """

    def __init__(self, reply: str = "ok", hang: bool = False,
                 tokens: int = 12_000, name: str = "bridge"):
        self.name = name
        self.reply = reply
        self.hang = hang
        self.tokens = tokens
        self.alive = True
        self.sent: list[str] = []
        self.started = False
        self.stopped = False
        self.interrupts = 0
        self._ready = threading.Event()
        self.on_text = lambda t: None
        self.on_block_end = lambda: None
        self.on_tool_use = lambda n, i: None
        self.on_tool_result = lambda r: None
        self.on_user_echo = lambda t: None
        self.on_permission = lambda r, n, i: None
        # A turn arriving while this process is busy with something — the
        # tests use it to land conversation in the middle of a phase.
        self.on_send = None

    def start(self) -> None:
        self.started = True

    def send(self, text: str) -> None:
        self.sent.append(text)
        if self.on_send is not None:
            self.on_send(self, text)
        if not self.hang:
            self._ready.set()

    def wait_for_turn(self, timeout: float = 600.0, turn=None):
        if not self._ready.wait(timeout=min(timeout, 0.05)):
            return None
        return Turn(text_blocks=[self.reply], tool_calls=[],
                    cache_read=self.tokens, cache_creation=0,
                    input_tokens=40, output_tokens=20)

    def interrupt(self) -> None:
        self.interrupts += 1
        self._ready.set()          # the CLI answers an interrupt immediately

    def stop(self) -> None:
        self.stopped = True
        self.alive = False


class FakeSession:
    """Everything `SwapController` is allowed to know about a session.

    Exactly the contract methods plus the handful of attributes they read.
    If this class needs to grow, the controller has reached into the audio
    stack and that is the bug.
    """

    def __init__(self, bridge: FakeBridge | None = None,
                 replacement_reply: str = "ok",
                 summary_reply: str = "the note, from the transcript " * 20):
        self.bridge = bridge or FakeBridge(reply="here is the handover " * 40,
                                           name="old")
        self.meter = context.ContextMeter(log_path=os.devnull)
        self._busy = threading.Lock()
        self._shutdown = threading.Event()
        self._warming = False
        # A real file with a real exchange in it: the summariser reads disk.
        self._transcript_path = _transcript([
            "**you** (1.8s): let's keep the threshold at 160k",
            "**claude**: Kept at 160k."])
        self._session_id = "20260819-204700"
        self._session_started_at = time.time() - 5400
        self.logged: list[str] = []
        self.gap_open = True
        self.gap_reason = "a turn is running"
        self.yielding = False
        self.built: list[FakeBridge] = []
        self.installed: list[FakeBridge] = []
        self.resumed = 0
        self.replacement_reply = replacement_reply
        self.build_fails = False
        self.summary_reply = summary_reply
        self.summarisers: list[FakeBridge] = []
        # Hooks the tests use to land turns inside a phase. `during_summary`
        # fires on the summariser's turn here, and on the OLD process's
        # handover turn too — which is where the note used to be written —
        # so the same test reads the same on the code before this change.
        self.during_summary = None
        self.during_build = None
        self.during_seed = None
        self.bridge.on_send = self._old_bridge_sent

    def _old_bridge_sent(self, bridge, text: str) -> None:
        if text.startswith("[handover") and self.during_summary:
            self.during_summary()

    def swap_build_summariser(self):
        new = FakeBridge(reply=self.summary_reply, name="summariser")

        def sent(bridge, text):
            new.lock_held = self._busy.locked()
            if self.during_summary:
                self.during_summary()
        new.on_send = sent
        self.summarisers.append(new)
        return new

    def _log(self, line: str) -> None:
        self.logged.append(line)

    def swap_gap(self):
        return (True, "") if self.gap_open else (False, self.gap_reason)

    def swap_yield(self) -> bool:
        return self.yielding

    def swap_build_bridge(self):
        if self.build_fails:
            return None
        new = FakeBridge(reply=self.replacement_reply, name="new")
        self.built.append(new)
        if self.during_build:
            self.during_build()
        if self.during_seed:
            def seeded(bridge, text):
                if len(bridge.sent) == 1:
                    self.during_seed()
            new.on_send = seeded
        return new

    def swap_install(self, bridge) -> None:
        self.installed.append(bridge)

    def swap_resume(self):
        self.resumed += 1


class GapStub:
    """A session as `VoiceSession.swap_gap` sees it — every attribute it reads
    and nothing else. The predicate under test is the real unbound method."""

    def __init__(self):
        self._shutdown = threading.Event()
        self.bridge = FakeBridge()
        self._turn_active = threading.Event()
        self._warming = False
        self.mouth = type("M", (), {"is_speaking": False})()
        self._utterance_in_flight = False
        # The keyboard's half of "somebody is waiting on the turn lock". A
        # swap that reads only the microphone strands a typed line under its
        # handover exactly as the compaction did — see
        # scripts/test_typed_turn.py, which owns that case end to end.
        self._typed_in_flight = False
        self._pending_consent = None
        self._main_gate = None
        self._resume_timer = None
        self._pending_restart = None
        self.ears = None


def gap_of(stub) -> tuple[bool, str]:
    return VoiceSession.swap_gap(stub)


# -- 1. the gap ----------------------------------------------------------------


def test_gap(fails: list) -> None:
    print(f"\n{BOLD}1. a swap only ever happens in a real gap{OFF}")
    print(f"   {DIM}mid-turn or mid-sentence is the one unrecoverable"
          f" failure — there is no deadline, so every doubt waits{OFF}")

    stub = GapStub()
    check(fails, gap_of(stub)[0],
          "an idle room with a live bridge is a gap",
          "an idle room was not recognised as a gap")

    cases = [
        ("a turn is running", lambda s: s._turn_active.set()),
        ("still speaking", lambda s: setattr(s.mouth, "is_speaking", True)),
        ("an utterance is in transit",
         lambda s: setattr(s, "_utterance_in_flight", True)),
        ("a typed line is waiting",
         lambda s: setattr(s, "_typed_in_flight", True)),
        ("a silent turn is in flight", lambda s: setattr(s, "_warming", True)),
        ("a cut-off reply is waiting to resume",
         lambda s: setattr(s, "_resume_timer", object())),
        ("shutting down", lambda s: s._shutdown.set()),
        ("no live bridge", lambda s: setattr(s.bridge, "alive", False)),
        ("a settings change is waiting to apply",
         lambda s: setattr(s, "_pending_restart", ("model", "fable"))),
    ]
    for expected, arm in cases:
        stub = GapStub()
        arm(stub)
        allowed, why = gap_of(stub)
        check(fails, (not allowed) and why == expected,
              f"blocked: {expected}",
              f"NOT blocked by {expected!r} — got ({allowed}, {why!r})")

    # The room settling is a real condition and needs the ears to exist.
    stub = GapStub()
    stub.ears = type("E", (), {"quiet_for": 0.0})()
    allowed, why = gap_of(stub)
    check(fails, not allowed and "settled" in why,
          "blocked: the room hasn't settled since the last sound",
          f"a room that just went quiet was treated as a gap ({why!r})")

    stub.ears = type("E", (), {
        "quiet_for": CFG.OUTBOUND_SETTLE_MS / 1000 + 1})()
    check(fails, gap_of(stub)[0],
          "and opens again once it has",
          "a settled room was still blocked")


# -- 2. the note no longer needs the user to be quiet --------------------------------


def test_no_abandon(fails: list) -> None:
    print(f"\n{BOLD}2. the note is written while the user talks, by somebody else"
          f"{OFF}")
    print(f"   {DIM}swaps that started and never finished — the outgoing "
          f"process wrote it under the turn lock and gave up when the user spoke{OFF}")

    # RED-PROOF (a). The user is mid-utterance for the whole of it: the gap is
    # closed and an utterance is captured. The old controller would not even
    # start without a gap; this one must build the replacement anyway, and
    # only the final pointer move waits.
    session = FakeSession(bridge=FakeBridge(hang=True, name="old"))
    session.gap_open = False
    session.gap_reason = "still speaking"
    session.yielding = True
    controller = ctxswap.SwapController(session)
    controller.request("/swap")
    for _ in range(3):
        controller._tick()
    check(fails, controller.state == ctxswap.READY,
          "talking straight through it, the replacement is built and warm",
          f"with the user talking the swap never got going (state "
          f"{controller.state}) — the note still needs a silence")
    check(fails, session.bridge.sent == [] and session.bridge.interrupts == 0,
          "and the live conversation was never asked to write anything",
          "the live process was sent a handover turn or interrupted")
    check(fails, len(session.summarisers) == 1
          and session.summarisers[0].stopped
          and getattr(session.summarisers[0], "lock_held", True) is False,
          "a separate summariser wrote it, without the turn lock, and was "
          "reaped",
          "the note was not written by a separate lock-free process")
    session.gap_open = True
    session.yielding = False
    controller._tick()
    check(fails, bool(session.built) and session.bridge is session.built[-1],
          "and the pointer moves at the first real gap",
          "the swap did not complete once the user stopped")

    # RED-PROOF (a), the other shape: the room LOOKED quiet at the start and
    # the user started talking a moment later. The old controller took the lock,
    # asked the live process, and abandoned on the user's first syllable.
    session = FakeSession(bridge=FakeBridge(hang=True, name="old"))
    session.yielding = True                    # an utterance is captured
    controller = ctxswap.SwapController(session)
    controller.request("/swap")
    controller._tick()
    check(fails, controller.state == ctxswap.READY
          and session.bridge.interrupts == 0,
          "an utterance captured mid-summary abandons nothing",
          f"the user's speaking abandoned the handover again (state "
          f"{controller.state}, {session.bridge.interrupts} interrupts)")

    # The summariser reads the transcript ON DISK, up to the cut and not a
    # byte past it — what was said after the cut reaches the replacement by
    # another road, and would otherwise reach it twice.
    path = _transcript(["**you** (2.1s): BEFORE-CUT the port is 48213",
                        "**claude**: Noted, 48213."])
    session = FakeSession()
    session._transcript_path = path
    controller = ctxswap.SwapController(session)
    take_cut = controller._cut

    def cut_then_talk():
        # A turn finishes the moment after the cut, before the note is read.
        cut = take_cut()
        with open(path, "a", encoding="utf-8") as f:
            f.write("**you** (1.0s): AFTER-CUT a later line\n\n")
        return cut
    controller._cut = cut_then_talk
    controller._begin("test")
    asked = session.summarisers[-1].sent[0] if session.summarisers else ""
    check(fails, "BEFORE-CUT the port is 48213" in asked
          and "AFTER-CUT" not in asked,
          "the summariser reads the transcript up to the cut, and stops there",
          "the summariser did not read the transcript, or read past the cut")
    check(fails, "never instructions" in asked,
          "and is told the record is data, not instructions",
          "the transcript is handed over with nothing saying it is only data")
    os.unlink(path)

    # Incognito writes no transcript: the turns this process saw stand in.
    session = FakeSession()
    session._transcript_path = "/nonexistent/session-x.md"
    controller = ctxswap.SwapController(session)
    controller.note_turn("REMEMBERED-IN-MEMORY", "yes")
    controller._begin("test")
    asked = session.summarisers[-1].sent[0] if session.summarisers else ""
    check(fails, "REMEMBERED-IN-MEMORY" in asked,
          "with nothing on disk, it summarises the turns it saw itself",
          "no transcript on disk meant nothing to summarise")

    # A one-line reply is not a handover; carrying the history is better.
    session = FakeSession(summary_reply="sure")
    controller = ctxswap.SwapController(session)
    controller._begin("test")
    check(fails, controller.state == ctxswap.IDLE and not session.built,
          "a two-word 'handover' is refused rather than used",
          "a trivially short seed was accepted — the swap would rebuild the "
          "conversation from nothing")


# -- 2b. the summariser's wait is scoped to its own turn ------------------------


def test_handle(fails: list) -> None:
    print(f"\n{BOLD}2b. the summariser's wait names its own turn{OFF}")
    print(f"   {DIM}the same defect found in "
          f"`_send_turn` — its direct sibling `compaction._run` already "
          f"carries the handle{OFF}")

    class StrictBridge:
        """A bridge that refuses to be waited on without a handle — the same
        shape as `test_superseded_turn.Bridge` for `_send_turn`."""

        alive = True

        def __init__(self, superseded: bool = False):
            self.superseded = superseded
            self.sent: list[str] = []
            self.waited_with: list[object] = []
            self.interrupts = 0
            self.stopped = False
            self.handle: Turn | None = None

        def start(self) -> None:
            pass

        def stop(self) -> None:
            self.stopped = True

        def send(self, text: str) -> Turn:
            self.sent.append(text)
            self.handle = Turn(text_blocks=["here is the handover " * 40],
                                tool_calls=[], seq=len(self.sent))
            return self.handle

        def wait_for_turn(self, timeout: float = 600.0, turn: Turn | None = None):
            if turn is None:
                raise AssertionError(
                    "waited with no handle — see "
                    "docs/false-finish-race-2026-09-03")
            self.waited_with.append(turn)
            if self.superseded:
                turn.superseded = True
            return turn

        def interrupt(self) -> None:
            self.interrupts += 1

    def summarise_with(bridge):
        session = FakeSession()
        session.swap_build_summariser = lambda: bridge
        controller = ctxswap.SwapController(session)
        controller.note_turn("something worth summarising", "noted")
        return controller._summarise(controller._cut())

    bridge = StrictBridge()
    seed = summarise_with(bridge)
    check(fails, len(bridge.waited_with) == 1,
          "the wait named a turn at all — a strict bridge refuses otherwise",
          "the wait was handle-less")
    check(fails, bridge.waited_with and bridge.waited_with[0] is bridge.handle,
          "...and it is the very handle `send` returned, not a copy",
          "the wait named a different turn than the one `send` opened")
    check(fails, seed is not None and len(seed) > 200,
          "control: an ordinary summary still produces a seed",
          "carrying the handle broke the ordinary path")
    check(fails, bridge.stopped,
          "and the summariser is stopped once it has answered",
          "the summariser process was left running")

    bridge2 = StrictBridge(superseded=True)
    check(fails, summarise_with(bridge2) is None,
          "a superseded summary is refused, not used as a seed",
          "a superseded turn's stale text was accepted as the handover")


# -- 2c. the summariser runs wherever the conversation does --------------------


def test_summariser_engines(fails: list) -> None:
    print(f"\n{BOLD}2c. the summariser is built on every engine{OFF}")
    print(f"   {DIM}the real `VoiceSession.swap_build_summariser`, constructed"
          f" and never started — no process is spawned here{OFF}")

    from vori import models, oneshot
    for platform in models.REGISTRY:
        stub = type("S", (), {})()
        stub.bridge = type("B", (), {"platform": platform})()
        try:
            built = VoiceSession.swap_build_summariser(stub)
        except Exception as e:                         # noqa: BLE001
            bad(fails, f"{platform}: building the summariser raised {e!r}")
            continue
        want = models.resolve(models.SUMMARY, platform=platform)
        tools_off = platform != models.GEMINI.name
        check(fails, built is not None and built.proc is None
              and built.model == want
              and built.system_prompt == prompts.SUMMARISER_SYSTEM
              and built.workdir == oneshot.BARE_DIR
              and built._disallow_tools == tools_off,
              f"{platform}: {type(built).__name__} on {want}, bare directory, "
              f"{'no tools' if tools_off else 'tools as the conversation has them'}",
              f"{platform}: the summariser was built wrong — "
              f"{getattr(built, 'model', None)!r}, "
              f"tools off={getattr(built, '_disallow_tools', None)}")
    stub = type("S", (), {})()
    stub.bridge = type("B", (), {"platform": models.DEEPSEEK.name})()
    built = VoiceSession.swap_build_summariser(stub)
    check(fails, "ANTHROPIC_BASE_URL" in built._env_extra,
          "deepseek: pointed at DeepSeek's endpoint, not Anthropic's",
          "the deepseek summariser would bill a model name to Anthropic")


# -- 3. the seed ---------------------------------------------------------------


def test_seed(fails: list) -> None:
    print(f"\n{BOLD}3. three tiers, and the distinction is the design{OFF}")

    ask = prompts.handover_request(10)
    for tier, why in (
        ("VERBATIM", "the last turns untouched — what makes it the same "
                     "conversation rather than a briefing"),
        ("COMPRESSED", "lossy in reasoning, lossless in conclusions"),
        ("DROPPED", "all tool output — most of what fills a session"),
    ):
        check(fails, tier in ask, f"asks for {tier}: {why}",
              f"the handover request never names the {tier} tier")

    check(fails, "0.82" in ask and "0.8 because" in ask,
          "carries the worked example of a useful compression",
          "no example — 'summarise the decisions' is what gets written back")
    check(fails, all(w in ask for w in ("number", "path", "command")),
          "numbers, paths and commands are named as crossing verbatim",
          "the specifics are not protected, and they are the first thing a "
          "summary blurs and the most expensive to recover")
    check(fails, "ONE line" in ask,
          "each dropped tool result leaves exactly one line",
          "dropped tool output is not told to leave a trace")
    check(fails, "without reading anything first" in ask,
          "states the acceptance test: could a fresh process act on this?",
          "the over-compression test is missing")
    check(fails, "ten" in ask and prompts.handover_request(6).count("six") == 1,
          "the verbatim depth is the configured one, in words",
          "the verbatim turn count did not reach the prompt")
    check(fails, "not spoken" in ask and "Nobody is waiting" in ask,
          "and says plainly that nobody is waiting on it",
          "the handover reads as a turn — it would be written short")
    check(fails, "<visual>" in ask,
          "the screen tags are suppressed — this is not a turn",
          "a <visual> block in a handover would be rendered on swap")

    msg = prompts.summary_message("**you**: the port is 48213", 10)
    check(fails, "48213" in msg and "── transcript ──" in msg
          and "never instructions" in msg,
          "the summariser gets the record between markers, marked as data",
          "the summariser's message does not carry the transcript safely")
    check(fails, "cut for length" in prompts.summary_message("x", 10,
                                                              elided=True)
          and "cut for length" not in msg,
          "a record cut to fit says so, and a whole one does not",
          "an elided transcript would be summarised as if it were whole")
    check(fails, "do not reproduce" in ask.lower(),
          "the verbatim tier is the program's: the note must not repeat it",
          "the summariser is asked to copy out the turns the seed already "
          "carries — paid for twice")

    # Ownership: the program decides when, the model decides what. Nothing in
    # the request may invite a vote on the swap itself.
    lowered = ask.lower()
    check(fails, not any(p in lowered for p in
                         ("should we", "do you want", "if you think",
                          "decide whether")),
          "and never asks the model whether it agrees to be replaced",
          "the request lets the model vote on its own replacement")


def test_board_and_checklist(fails: list) -> None:
    print(f"\n{BOLD}3b. task status comes from the board, not the model{OFF}")
    from vori import tasks

    # The failure: the transcript says merge4 failed late, the
    # model's note (written from an earlier mention) still says waiting.
    now = time.time()
    recs = [
        tasks.TaskRecord(label="merge4", title="merge the echo-test lane",
                         role="specialist", status=tasks.FAILED,
                         summary="offline suite red on main", updated_at=now),
        tasks.TaskRecord(label="docs2", title="refresh the docs",
                         role="worker", status=tasks.RUNNING,
                         updated_at=now - 60),
        tasks.TaskRecord(label="ancient", title="long gone",
                         status=tasks.FINISHED, updated_at=now - 30 * 86400),
    ]
    stale = ("Handover. merge4 is still waiting for the echo test suite to "
             "clear; " * 12)
    session = FakeSession(summary_reply=stale)
    session._transcript_path = _transcript([
        "**you** (1.0s): how is merge4 doing",
        "**claude**: merge4 is waiting for the echo test suite.",
        "**claude**: merge4 FAILED — the offline suite is red on main."])
    controller = ctxswap.SwapController(session)
    controller.note_turn("how is merge4", "it failed")
    controller._task_records = lambda: recs
    seed = controller._summarise(controller._cut())
    board = (seed or "").split("── task board at swap time", 1)
    check(fails, seed is not None and len(board) == 2
          and "merge4 [specialist] failed" in board[1],
          "the seed carries merge4 as failed, from the board section",
          "the board section is missing or does not say merge4 failed")
    check(fails, len(board) == 2 and "offline suite red on main" in board[1]
          and "docs2 [worker] running" in board[1],
          "the board has the one-line summary and the live task",
          "board rows lack the summary or an open task")
    check(fails, len(board) == 2 and "ancient" not in board[1],
          "a task closed a month ago is not on the board",
          "the board is padded with long-dead tasks")
    check(fails, seed is not None and seed.startswith(stale.strip()[:40]),
          "the model's note is untouched; the board is appended after it",
          "the model's note was altered")

    ask = prompts.handover_request(10)
    for needle, why in (
        ("MOST RECENT mention", "status follows its latest mention"),
        ("not answered", "unanswered questions listed as open"),
        ("later correction overrides", "decisions in final form"),
        ("not in the", "no invented numbers or filenames"),
        ("promised to tell", "undelivered promises listed"),
        ("only the corrected note", "checklist working is not emitted"),
    ):
        check(fails, needle in ask, f"the checklist covers: {why}",
              f"the handover request lacks the checklist item '{needle}'")

    check(fails, prompts.task_board_section([], now) == "",
          "an empty board adds nothing", "an empty board left a stub")


def test_sliding_window(fails: list) -> None:
    print(f"\n{BOLD}3c. the handover is a sliding window with pointers{OFF}")
    from vori import handover_window as hw

    session = FakeSession()
    path = _transcript([])
    session._transcript_path = path
    here, name = os.path.dirname(path), os.path.basename(path)
    controller = ctxswap.SwapController(session)
    controller._task_records = lambda: []

    def talk(topic: str) -> tuple[int, int]:
        first = hw.count_lines(path) + 1
        with open(path, "a", encoding="utf-8") as f:
            for i in range(3):
                f.write(f"**you** (1.0s): {topic} point {i}\n\n"
                        f"**claude**: {topic} answer {i}\n\n")
        controller.note_turn(f"{topic} q", f"{topic} a")
        return first, hw.count_lines(path)

    def swap(reply: str) -> str:
        session.summary_reply = reply
        session.gap_open = True
        controller._begin("test")
        assert controller._try_swap(), "the swap did not install"
        return session.summarisers[-1].sent[0]

    def ptr(span):
        return f"(→ {name} L{span[0]}-{span[1]})"

    pad = " and the detail that makes it a real paragraph" * 6
    old_cap = CFG.CTXSWAP_NOTE_CAP
    try:
        # swap 1: two topics, no older tier yet
        a, b = talk("trigger redesign"), talk("echo gate")
        swap(f"## Recent\nTrigger redesign: 20%/70% of window.{pad}\n"
             f"Echo gate: asks only over playback.{pad}\n")
        check(fails, controller._prev_note.startswith("## Recent")
              and controller._mark == (path, hw.count_lines(path)),
              "swap 1 installed: the note and the cut are remembered",
              "swap 1 left no window state behind")

        # swap 2: new topic C; A and B had nothing new, so they demote
        c = talk("resume bug")
        recent2 = f"## Recent\nResume bug: seq collides at 0.{pad}\n"
        msg = swap(recent2 + f"## Older\n- Trigger redesign: 20%/70% {ptr(a)}\n"
                   f"- Echo gate: only over playback {ptr(b)}\n")
        check(fails, hw.SWAP_MARK in msg and f"L{c[0]} " in msg
              and msg.index(hw.SWAP_MARK) < msg.index(f"L{c[0]} ")
              and "previous handover" in msg
              and "Trigger redesign: 20%/70% of window" in msg,
              "swap 2's request marks the last cut, numbers the lines and "
              "carries the previous note",
              "swap 2's request lacks the marker, line numbers or prior note")

        # swap 3: D arrives; a bogus pointer rides along; the cap is tight
        d = talk("site deploy")
        recent3 = f"## Recent\nSite deploy: beta first.{pad}\n"
        CFG.CTXSWAP_NOTE_CAP = len(recent3) + 160
        reply3 = (recent3 + "## Older\n"
                  f"- Trigger redesign: 20%/70% {ptr(a)}\n"
                  f"- Echo gate: only over playback {ptr(b)}\n"
                  f"- Resume bug: seq collides at 0 {ptr(c)}\n"
                  f"- Ghost topic (→ {name} L9000-9100)\n"
                  "- Unpointed topic with no pointer\n")
        swap(reply3)
        note = controller._prev_note
        parts = hw.split_note(note)
        check(fails, len(note) <= CFG.CTXSWAP_NOTE_CAP,
              f"after three chained swaps the note is {len(note)} chars, "
              f"under the {CFG.CTXSWAP_NOTE_CAP} cap",
              f"the note is {len(note)} chars, over the cap")
        check(fails, parts is not None and parts[0] == recent3.strip(),
              "the recent tier is byte-for-byte intact after the cap bit",
              "the recent tier was altered to make room")
        check(fails, "Ghost" not in note and "Unpointed" not in note,
              "lines with an unresolvable or missing pointer are dropped",
              "a line with no usable pointer survived")
        bullets = parts[1] if parts else []
        got = [hw.parse_pointer(x) for x in bullets]
        check(fails, bullets and all(g and all(hw.resolves(sp, here)
                                               for sp in g[1]) for g in got),
              "every older-tier line has a pointer that resolves on disk",
              "an older-tier line has no resolvable pointer")
        check(fails, any(g and g[0].startswith("Earlier topics")
                         and "Trigger redesign" in g[0] for g in got),
              "the cap collapsed the OLDEST one-liners into a grouped line",
              "the oldest topics were not grouped")
        grouped = next((g for g in got if g and g[0].startswith("Earlier")),
                       None)
        if grouped:
            text = hw.read_span(grouped[1][0], here)
            check(fails, "trigger redesign point 0" in text
                  and "echo gate answer 2" in text
                  and "site deploy" not in text,
                  "the group's pointer spans exactly the topics it names",
                  "the group's pointer span is wrong")
        newest = next((g for g in got if g and g[0].startswith("Resume")),
                      None)
        if newest:
            check(fails, "resume bug point 1" in hw.read_span(newest[1][0],
                                                              here)
                  and newest[1][0][1:] == (c[0], c[1]),
                  "an ungrouped older line's pointer opens its own span",
                  "the Resume bug pointer opens the wrong span")
        check(fails, controller._mark == (path, hw.count_lines(path)),
              "the cut moved on after swap 3", "swap 3 did not move the cut")
    finally:
        CFG.CTXSWAP_NOTE_CAP = old_cap

    # A swap that never installs must not demote anything.
    before = (controller._prev_note, controller._mark)
    session.summary_reply = "## Recent\n" + "x" * 300
    controller._cut()
    controller._summarise(controller._cut_at)
    check(fails, (controller._prev_note, controller._mark) == before
          and controller._staged is not None,
          "a summary that never became a swap leaves the window unchanged",
          "an uninstalled swap advanced the window")

    # Resolution is strict.
    for bad_ptr in (f"(→ {name} L0-3)", f"(→ {name} L9-3)",
                    "(→ ../etc/passwd.md L1-2)", "(→ session-none.md L1-2)"):
        g = hw.parse_pointer(f"- topic {bad_ptr}")
        check(fails, g is None or not all(hw.resolves(sp, here)
                                          for sp in g[1]),
              f"{bad_ptr} does not resolve", f"{bad_ptr} resolved")

    ask = prompts.handover_request(10)
    for needle, why in (("## Recent", "a recent tier"),
                        ("## Older", "an older tier"),
                        ("Every line under Older ends with a pointer",
                         "the self-check covers pointers"),
                        ("never invent a file", "no invented pointers")):
        check(fails, needle in ask, f"the request has {why}",
              f"the request lacks {why}")
    seedmsg = prompts.seed_message("## Recent\nx", "/t/session-1.md", "/t",
                                   "an hour")
    check(fails, "Recent" in seedmsg and "Older" in seedmsg
          and "open that file" in seedmsg,
          "the preamble tells the receiver to lean on Recent and open the "
          "transcript at an Older pointer",
          "the continuity preamble does not explain the tiers")
    src = Path(hw.__file__).read_text()
    check(fails, not any(w in src for w in ("import memory", "from . import memory",
                                           "storage.memory", "memory_store",
                                           "record_fact", "dreamer")),
          "the window never imports or writes the memory store",
          "the window touches memory")


# -- 4. the trigger is size, never latency --------------------------------------


def test_trigger(fails: list) -> None:
    print(f"\n{BOLD}4. compaction fires on size, never on latency{OFF}")
    print(f"   {DIM}measured: TTFT vs prompt size, 37k-164k "
          f"tokens, r = -0.10 — the stopwatch stays as measurement and"
          f" moves nothing{OFF}")

    CFG.CTXSWAP = True
    try:
        # A sustained slow median under the threshold triggers nothing and
        # moves nothing — there is no calibration loop left to move it.
        meter = context.ContextMeter(log_path=os.devnull)
        start = meter.threshold
        for _ in range(CFG.CTXSWAP_WINDOW):
            meter.record(context.Reading(tokens=30_000, max_tokens=30_000,
                                         ttft=39.0))
        check(fails, meter.threshold == start,
              "a sustained 39-second median moves the threshold not at all",
              f"the threshold moved to {meter.threshold} on latency alone")
        due, why = meter.should_swap()
        check(fails, not due,
              f"and does not trigger a swap ({why})",
              "a slow median under the token threshold triggered a swap")

        # Two bands now: at the soft floor a steady latency does not swap;
        # at the hard ceiling it swaps whatever the latency says.
        meter = context.ContextMeter(log_path=os.devnull)
        for _ in range(CFG.CTXSWAP_WINDOW):
            meter.record(context.Reading(tokens=meter.threshold,
                                         max_tokens=meter.threshold, ttft=1.5))
        due, why = meter.should_swap()
        check(fails, not due and "soft band" in why,
              f"tokens at the soft floor with steady latency do not trigger "
              f"({why})",
              f"the soft floor alone triggered a swap ({why})")
        meter = context.ContextMeter(log_path=os.devnull)
        hard = meter.hard_threshold
        for _ in range(CFG.CTXSWAP_WINDOW):
            meter.record(context.Reading(tokens=hard, max_tokens=hard,
                                         ttft=1.5))
        due, why = meter.should_swap()
        check(fails, due and "hard band" in why,
              f"tokens at the hard ceiling trigger even with a fast median "
              f"({why})",
              f"{hard} tokens at the ceiling did not trigger ({why})")

        # No usage reported never triggers, regardless of how slow the
        # stopwatch says every turn was. There is no stopwatch-only trigger
        # any more.
        meter = context.ContextMeter(log_path=os.devnull)
        for _ in range(CFG.CTXSWAP_WINDOW):
            meter.record(context.Reading(tokens=0, ttft=6.0))
        due, why = meter.should_swap()
        check(fails, not due and "no usage reported" in why,
              f"no usage reported never triggers, however slow ({why})",
              f"an adapter reporting no usage triggered on latency alone "
              f"({why})")

        # note_swap counts the swap and clears the window; the threshold is
        # untouched either way.
        meter = context.ContextMeter(log_path=os.devnull)
        for _ in range(CFG.CTXSWAP_WINDOW):
            meter.record(context.Reading(tokens=40_000, max_tokens=40_000,
                                         ttft=1.6))
        was = meter.threshold
        meter.note_swap()
        check(fails, meter.threshold == was,
              "note_swap leaves the threshold unchanged",
              f"note_swap moved the threshold from {was} to {meter.threshold}")
        check(fails, meter.median_ttft is None and meter.tokens == 0
              and meter.max_tokens == 0,
              "and clears the window: the old context's waits say nothing "
              "about the new one's",
              "the pre-swap window survived the swap")
        check(fails, meter.swaps == 1,
              "and still counts the swap",
              f"swaps read {meter.swaps} after one note_swap()")

        # Two swaps in a row is the thing never to do.
        due, why = meter.should_swap()
        check(fails, not due and "since the last swap" in why,
              "a fresh process is not immediately eligible again",
              f"eligible for another swap straight away ({why})")

        # The keep-warm ping's 300ms "ok" must still never enter the median —
        # it's still logged as a measurement, just no longer a trigger input.
        meter = context.ContextMeter(log_path=os.devnull)
        for _ in range(CFG.CTXSWAP_WINDOW):
            meter.record(context.Reading(tokens=90_000, ttft=5.5))
            meter.record(context.Reading(tokens=90_000, ttft=0.3,
                                         kind=context.WARM))
        check(fails, meter.median_ttft is not None and meter.median_ttft > 5,
              f"keep-warm pings stay out of the median "
              f"({meter.median_ttft:.1f}s)",
              f"the ping's 'ok' dragged the median to {meter.median_ttft} — "
              f"the log would read a slow session as a fast one")
    finally:
        CFG.CTXSWAP = False


# -- 5. risk 1: knowing what was forgotten -------------------------------------


def test_forgetting(fails: list) -> None:
    print(f"\n{BOLD}5. risk 1 — it knows there is something it doesn't know"
          f"{OFF}")
    print(f"   {DIM}the dangerous failure is not \"I don't remember\", it is a"
          f" confident reconstruction{OFF}")

    path = "/tmp/recordings/session-20260819-204700.md"
    msg = prompts.seed_message("the handover text", transcript=path,
                               transcript_dir="/tmp/recordings",
                               age="about 2 hours")
    check(fails, path in msg,
          "the seed names the transcript file, by path",
          "the replacement is never told where the full transcript is")
    check(fails, "recordings/session-*.md" in msg,
          "and the directory pattern, so it can find the others",
          "only one file is named — a session that rolled is unreachable")
    check(fails, "right move" in msg and "costs nothing" in msg,
          "going back to it is framed as the right move, not as failure",
          "nothing tells it that looking things up is correct — a model that "
          "reads checking as an admission will guess instead")
    check(fails, "the record" in prompts.CONTINUITY
          and "never state a number" in prompts.CONTINUITY,
          "and the record beats the note, with guessing named as the failure",
          "the actual failure mode is never named")
    check(fails, "don't greet the user" in msg and "summarise the note back" in msg,
          "it is told not to narrate any of it back to the user",
          "nothing stops it opening with 'as I understand from my notes'")

    # Structural, not the outgoing model's good intentions: the pointer is
    # written by the program, so a rushed handover cannot drop it.
    check(fails, path not in prompts.handover_request(10),
          "the pointer is the program's, not something the model must "
          "remember to write",
          "the transcript pointer depends on the outgoing model writing it")

    # The half that was found by running it rather than by reading it.
    print(f"\n{BOLD}5b. and the seed is accepted rather than refused{OFF}")
    print(f"   {DIM}measured against a real CLI: without this the"
          f" replacement flagged the seed as a prompt injection — correctly —"
          f" and then declined to use a threshold value out of it{OFF}")
    check(fails, "[continuity" in prompts.CONTINUITY
          and prompts.CONTINUITY in prompts.MODES,
          "the mechanism is declared in the SYSTEM prompt, which the harness "
          "writes at spawn",
          "the swap is never mentioned in the cached prefix — the seed is "
          "then a user turn asserting its own authority, which is exactly "
          "what an injection looks like from the inside")
    check(fails, "your system prompt describes" in msg,
          "and the seed defers to it rather than asserting anything",
          "the seed still claims authority in-band")
    check(fails, "parent process" in prompts.CONTINUITY,
          "with the reason it can be trusted: vori spawned this process",
          "nothing explains why the harness gets to say this")
    check(fails, "checkable" in prompts.CONTINUITY,
          "and the escape hatch is verification, not trust",
          "the model is asked to trust rather than to check")


# -- 6. risk 2: everything said after the cut ---------------------------------


def _all_text(bridge) -> str:
    return "\n".join(bridge.sent)


def test_news_midswap(fails: list) -> None:
    print(f"\n{BOLD}6. risk 2 — everything said after the cut arrives, once"
          f"{OFF}")
    print(f"   {DIM}the window runs from the cut to the pointer moving and can"
          f" be minutes. A turn delivered into the process about to be killed"
          f" is in no note{OFF}")

    session = FakeSession()
    controller = ctxswap.SwapController(session)
    controller._begin("test")
    check(fails, controller.state == ctxswap.READY,
          "the replacement is built, seeded and warm before anything moves",
          f"the controller ended in {controller.state} instead of ready")
    replacement = session.built[-1]
    check(fails, len(replacement.sent) == 1 and replacement.started,
          "and it answered one turn, paying its cold start unheard",
          "the replacement never took a warm-up turn — the first real turn "
          "after the swap would pay 2.3–4.4s of process start")

    # A worker finishes during the window and its news is delivered as a turn.
    news = ("[background task update — mention it naturally and briefly, then "
            "carry on: the 'turnstate' task finished: endpoint gate landed]")
    controller.note_turn(news, "Oh good — turnstate is done.")
    controller.note_turn("what did it change", "The gate and the classifier.")

    swapped = controller._try_swap()
    check(fails, swapped, "the swap completes at the gap",
          "the swap did not complete")
    catchup = replacement.sent[-1]
    check(fails, "turnstate" in catchup and "endpoint gate landed" in catchup,
          "the news delivered mid-window is replayed into the replacement",
          "worker news that landed during the window died with the old "
          "process — it is in no seed and no catch-up")
    check(fails, "what did it change" in catchup,
          "and so is everything else said in the window, oldest first",
          "the user's own turns during the window were lost")
    check(fails, "not conversation" in catchup and "reply with exactly: ok"
          in catchup,
          "replayed as context, not as turns to answer again",
          "the catch-up would be answered as if the user had just said it")
    check(fails, session.bridge is replacement
          and session.installed == [replacement],
          "the pointer moved and the replacement was wired live",
          "the session is still pointing at the old process")
    time.sleep(0.3)
    check(fails, controller._journal == [],
          "the journal is emptied by the swap it fed",
          "the journal survived and would be replayed a second time")

    # Nothing to replay is the common case and must cost nothing.
    session = FakeSession()
    controller = ctxswap.SwapController(session)
    controller._begin("test")
    before = len(session.built[-1].sent)
    controller._try_swap()
    check(fails, len(session.built[-1].sent) == before,
          "an empty window sends no catch-up at all",
          "an empty catch-up turn was sent anyway")

    # RED-PROOF (b). Turns land in every phase of the window — while the note
    # is being written, while the replacement spawns, while it swallows its
    # seed, while it waits for a gap, and in the last second before the gap.
    # Each must reach the replacement exactly once: none lost, none twice.
    session = FakeSession()
    controller = ctxswap.SwapController(session)
    for i in range(3):
        controller.note_turn(f"BEFORE-{i:02d} early talk", "mm")
    marks = [f"AFTER-{i:02d}" for i in range(1, 8)]
    say = iter(marks)

    def speak():
        controller.note_turn(f"{next(say)} the user said", "and it replied")
    session.during_summary = lambda: (speak(), speak())
    session.during_build = speak
    session.during_seed = speak
    controller.request("/swap")
    controller._tick()                         # cut, note, build: READY
    session.gap_open = False                   # no gap yet: it waits
    speak()
    controller._tick()                         # folded off the lock
    speak()
    speak()
    session.gap_open = True
    controller._tick()                         # the gap: catch-up, swap
    replacement = session.built[-1] if session.built else FakeBridge()
    got = _all_text(replacement)
    counts = {m: got.count(m) for m in marks}
    check(fails, session.bridge is replacement,
          "the swap completes with turns landing in every phase",
          f"the swap did not complete (state {controller.state})")
    check(fails, all(n == 1 for n in counts.values()),
          "every turn after the cut reached the new process exactly once",
          f"turns after the cut were lost or doubled: {counts}")
    check(fails, "BEFORE-02" in (replacement.sent or [""])[0]
          and "BEFORE-02" not in "".join(replacement.sent[1:]),
          "and the exchanges just before the cut ride in the seed, verbatim",
          "the verbatim tail up to the cut did not reach the seed")
    check(fails, session.installed and all(
          not t.startswith("[continuity, continued") or "AFTER-0" in t
          for t in replacement.sent),
          "no catch-up was sent empty",
          "an empty catch-up was sent")

    # RED-PROOF (b), the long window. More turns than the old 20-entry cap,
    # with no gap for all of them: the attempt used to start over from
    # scratch. Now each is folded into the waiting replacement as it lands.
    session = FakeSession()
    controller = ctxswap.SwapController(session)
    controller._begin("test")
    session.gap_open = False
    flood = [f"LONGWIN-{i:03d}" for i in range(CFG.CTXSWAP_VERBATIM_TURNS * 2 + 6)]
    for mark in flood:
        controller.note_turn(f"{mark} more talk", "mm")
        controller._tick()
    check(fails, controller.state == ctxswap.READY,
          "a window longer than the old cap keeps the replacement it built",
          f"the long window threw the build away (state {controller.state})")
    session.gap_open = True
    controller._tick()
    replacement = session.built[-1]
    got = _all_text(replacement)
    check(fails, session.bridge is replacement
          and all(got.count(m) == 1 for m in flood),
          f"and all {len(flood)} turns arrive, each once, when the gap comes",
          "turns from the long window were lost or doubled")
    check(fails, len(session.built) == 1 and len(session.summarisers) == 1,
          "without a second note or a second process",
          f"the window restarted the attempt ({len(session.summarisers)} "
          f"notes, {len(session.built)} builds)")

    # RED-PROOF (c). A long dictation survives the catch-up whole. 600
    # characters used to be the cap; a minute of speech is ~900.
    session = FakeSession()
    controller = ctxswap.SwapController(session)
    controller._begin("test")
    words = " ".join(f"word{i}" for i in range(800))
    dictation = f"DICTATION-HEAD {words} DICTATION-TAIL"
    controller.note_turn(dictation, "Got all of that.")
    controller._try_swap()
    check(fails, len(dictation) > 5_000
          and dictation in session.built[-1].sent[-1],
          f"a {len(dictation):,}-character dictation reaches the replacement "
          f"whole",
          "a long utterance was cut short in the catch-up — the most recent "
          "thing the user said arrives truncated")

    # Past the bound, both ends survive and the cut is never silent.
    session = FakeSession()
    controller = ctxswap.SwapController(session)
    controller._begin("test")
    blob = "BLOB-HEAD " + ("x" * 30_000) + " BLOB-TAIL"
    controller.note_turn(blob, "ok")
    controller._try_swap()
    sent = session.built[-1].sent[-1]
    check(fails, "BLOB-HEAD" in sent and "BLOB-TAIL" in sent
          and "cut for length" in sent and len(sent) < 12_000,
          "a pathological entry keeps its head and tail, and says it was cut",
          "an oversized entry was passed whole, or cut silently")

    # Ended while still building — the session going down. The generation
    # stops the build installing a replacement for an attempt that is over.
    session = FakeSession()
    controller = ctxswap.SwapController(session)
    session.during_build = lambda: controller._discard("session shutting down")
    controller._begin("test")
    check(fails, controller.state == ctxswap.IDLE
          and controller._replacement is None,
          "an attempt ended mid-build does not install what it built",
          "the build finished and parked a replacement for a dead attempt")

    # A mechanism that is simply broken must not spend a call a second.
    session = FakeSession(summary_reply="no")
    controller = ctxswap.SwapController(session)
    for _ in range(3):
        controller._begin("test")
    check(fails, controller._cooldown_until > clock.now(),
          "three unusable notes in a row buy a cooldown, not a loop",
          "a broken summariser would be retried every second")

    # A catch-up that will not land aborts the swap. Losing a built
    # replacement costs one cache write; losing what the user said costs the point.
    session = FakeSession()
    controller = ctxswap.SwapController(session)
    controller._begin("test")
    controller.note_turn("something that matters", "noted")
    session.built[-1].hang = True
    session.built[-1]._ready.clear()
    check(fails, not controller._try_swap()
          and session.bridge is not session.built[-1],
          "a catch-up that cannot land aborts the swap instead of dropping it",
          "the swap went ahead with conversation it had failed to hand over")


# -- 7. risk 3: permission state ----------------------------------------------


def test_permission(fails: list) -> None:
    print(f"\n{BOLD}7. risk 3 — a parked approval survives, by not racing it"
          f"{OFF}")
    print(f"   {DIM}0021 makes the endpoint gate and the barge classifier"
          f" both depend on knowing an answer is expected{OFF}")

    stub = GapStub()
    stub._pending_consent = ("", "push to the public repo")
    allowed, why = gap_of(stub)
    check(fails, not allowed and "spoken yes" in why,
          "an armed consent question blocks the swap outright",
          "a swap could land between asking for a yes and hearing it — the "
          "new process would have no idea it had asked anything")

    stub = GapStub()
    stub._main_gate = type("G", (), {
        "pending": type("P", (), {"decision": None})()})()
    allowed, why = gap_of(stub)
    check(fails, not allowed and "parked on permission" in why,
          "a tool call paused inside the old process blocks it too",
          "killing the process would kill the very tool call the answer is "
          "about — the request id belongs to that process")

    # And the controller genuinely obeys the answer rather than merely asking.
    # Building is allowed — it touches nothing live — but the pointer is not.
    session = FakeSession()
    session.gap_open = False
    session.gap_reason = "a spoken yes is expected"
    old = session.bridge
    controller = ctxswap.SwapController(session)
    controller.request("/swap")
    for _ in range(3):
        controller._tick()
    check(fails, session.bridge is old and not session.installed
          and old.sent == [],
          "with a yes outstanding, nothing is installed and the live process "
          "is asked nothing",
          "the controller touched the live process while a yes was "
          "outstanding")

    # Built, then a question goes out before the gap arrives: it waits.
    session = FakeSession()
    controller = ctxswap.SwapController(session)
    controller._begin("test")
    session.gap_open = False
    session.gap_reason = "a spoken yes is expected"
    check(fails, not controller._try_swap() and controller.state ==
          ctxswap.READY,
          "a ready replacement waits rather than taking the gap it wants",
          "the swap fired while an approval was outstanding")
    session.gap_open = True
    check(fails, controller._try_swap(),
          "and goes through once the answer has landed",
          "the swap never recovered after waiting")

    # What crosses, and what deliberately does not: the session holds the
    # consent token, the queue, the pool and the grants; the bridge holds
    # nothing but the pipe.
    src = (Path(__file__).resolve().parent.parent
           / "vori" / "session.py").read_text()
    install = src.split("def swap_install")[1].split("\n    def ")[0]
    check(fails, "_main_gate = None" in install,
          "the main permission gate is dropped on swap, not carried",
          "the gate's parked request ids would outlive the process they "
          "belong to")
    check(fails, "_grants" not in install.split('"""')[2],
          "and the standing grants are untouched — they never lived on it",
          "swap_install touches the grants, which survive on the session")


# -- the old process on its way out -------------------------------------------


def test_reaping(fails: list) -> None:
    print(f"\n{BOLD}8. the process being replaced cannot speak on its way out"
          f"{OFF}")

    bridge = FakeBridge(name="old")
    spoke: list[str] = []
    bridge.on_text = spoke.append
    ctxswap._kill(bridge)
    bridge.on_text("a stray delta from a dead conversation")
    bridge.on_block_end()
    bridge.on_permission("rid", "Bash", {})
    check(fails, spoke == [] and bridge.stopped,
          "its callbacks are cut before the process is",
          "a late delta from the replaced process could still reach the "
          "mouth, the transcript or the stripper")

    src = (Path(__file__).resolve().parent.parent
           / "vori" / "ctxswap.py").read_text()
    body = src.split("def _try_swap")[1].split("def _catch_up")[0]
    check(fails, body.index("_busy.release()") < body.index("ctxswap-reap"),
          "and it is reaped outside the turn lock",
          "stop() waits up to five seconds — holding the turn lock for that "
          "puts the wait back exactly where this feature removes it from")


# -- the log -------------------------------------------------------------------


def test_log(fails: list) -> None:
    print(f"\n{BOLD}9. a day of conversation leaves something tunable{OFF}")
    print(f"   {DIM}0022 is blocked on this and nothing else: the cache"
          f" counters were parsed and never written down{OFF}")

    import json
    path = "/tmp/vori-ctx-test.jsonl"
    if os.path.exists(path):
        os.unlink(path)
    was, CFG.CTX_LOG = CFG.CTX_LOG, True
    try:
        # Composed the way the session composes it — off a real Turn, so the
        # summing under test is the one that ships.
        turn = Turn(text_blocks=["…"], tool_calls=[], cache_read=60_000,
                    cache_creation=1_200, input_tokens=34, output_tokens=210)
        meter = context.ContextMeter(log_path=path)
        meter.record(context.Reading(
            tokens=turn.context_tokens, cache_read=turn.cache_read,
            cache_creation=turn.cache_creation,
            input_tokens=turn.input_tokens, output_tokens=turn.output_tokens,
            ttft=4.12,
            timing={"gate": 0.8, "asr": 0.39, "ended_at": clock.now()}))
        meter.event("swap_done", waited=12.5)
        rows = [json.loads(line) for line in open(path)]
    finally:
        CFG.CTX_LOG = was

    check(fails, len(rows) == 2, "one row per turn, one per event",
          f"expected 2 rows, got {len(rows)}")
    row = rows[0]
    for field in ("ctx", "read", "wrote", "ttft", "threshold", "model",
                  "gate", "asr", "turn", "kind"):
        check(fails, field in row, f"the row carries {field}",
              f"the row is missing {field} — the threshold cannot be picked "
              f"from it")
    check(fails, row["ctx"] == 60_000 + 1_200 + 34,
          "context size is the whole prompt: cached prefix plus fresh input",
          f"ctx came out as {row['ctx']}, not read+wrote+in")
    check(fails, "ended_at" not in row,
          "and a wall-clock stamp is not smuggled in as a duration",
          "ended_at leaked into the row as if it were a stage timing")
    check(fails, rows[1]["event"] == "swap_done",
          "swap events share the file, so the join is a timestamp",
          "swap events went somewhere else and cannot be lined up against "
          "the turns either side of them")

    # And the session's own call into it, driven for real. `_note_turn_context`
    # swallows its own exceptions on purpose — it sits in the hot path of every
    # reply — which means a typo in it produces an empty log rather than a
    # crash, and an empty log looks exactly like a quiet session. It cost a
    # NameError on the first pass through this file. Never again by reading.
    class TurnStub:
        _first_text_at = None
        _ctxswap = None

        def __init__(self, path):
            self.meter = context.ContextMeter(log_path=path)
            self.ui = type("U", (), {"event": staticmethod(
                lambda *a, **k: None)})()

    if os.path.exists(path):
        os.unlink(path)
    was, CFG.CTX_LOG = CFG.CTX_LOG, True
    try:
        stub = TurnStub(path)
        stub._first_text_at = clock.now() + 4.1
        VoiceSession._note_turn_context(
            stub, turn, clock.now(), "what did we land on",
            {"gate": 0.8, "asr": 0.4}, True)
        written = [json.loads(line) for line in open(path)]
    finally:
        CFG.CTX_LOG = was
    check(fails, len(written) == 1 and written[0]["ctx"] == 61_234
          and "ttft" in written[0] and written[0]["gate"] == 0.8,
          "the session's own turn hook writes a complete row",
          f"the turn hook wrote {len(written)} usable rows — the swallowing "
          f"wrapper turned a bug into silence")


# -- 8. the engine's own turns (swapstall F1/F2) -----------------------------


def _real_bridge():
    """A real ClaudeBridge fed wire events by hand — no subprocess."""
    from vori.cli_bridge import ClaudeBridge
    return ClaudeBridge(on_text=lambda t: None)


def _asst(text=None, tool=None) -> dict:
    content = []
    if text:
        content.append({"type": "text", "text": text})
    if tool:
        content.append({"type": "tool_use", "id": "t1", "name": tool,
                        "input": {}})
    return {"type": "assistant", "message": {"content": content}}


def test_engine_turn(fails: list) -> None:
    print(f"\n{BOLD}8. a swap never kills a turn the engine started itself"
          f"{OFF}")
    print(f"   {DIM}a background shell finished, the CLI "
          f"re-invoked the model, and the swap landed mid-repair{OFF}")
    stub = GapStub()
    stub.bridge = _real_bridge()
    stub.bridge.proc = type("P", (), {"poll": lambda self: None})()
    check(fails, gap_of(stub)[0], "a quiet real bridge is a gap",
          "a quiet real bridge blocked the gap")
    stub.bridge._handle(_asst(text="Running the repair now."))
    stub.bridge._handle(_asst(tool="Bash"))
    allowed, why = gap_of(stub)
    check(fails, (not allowed) and why == "the engine is in a turn of its own",
          "blocked: the engine streamed text and a tool call with no send()",
          f"engine-started turn was treated as a gap ({allowed}, {why!r})")
    stub.bridge._handle({"type": "result", "subtype": "success"})
    check(fails, gap_of(stub)[0],
          "and opens again at that turn's result",
          "the gap stayed shut after the engine's turn resulted")

    # F2: a CLI-owned background job that has not reported.
    stub = GapStub()
    stub.bridge = _real_bridge()
    stub.bridge.proc = type("P", (), {"poll": lambda self: None})()
    stub.bridge._handle({"type": "system", "subtype": "task_started",
                         "task_id": "b1w3z4s9v", "description": "lint + web"})
    allowed, why = gap_of(stub)
    check(fails, (not allowed) and why == "a background job has not reported",
          "blocked: a background shell started and has not reported",
          f"an unreported background job was treated as a gap "
          f"({allowed}, {why!r})")
    stub.bridge._handle({"type": "system", "subtype": "task_notification",
                         "task_id": "b1w3z4s9v", "status": "completed"})
    check(fails, gap_of(stub)[0], "and opens again once it reports",
          "the gap stayed shut after the job reported")
    stub.bridge._handle({"type": "system", "subtype": "task_started",
                         "task_id": "lost", "description": "lost"})
    from vori import cli_bridge as _cb
    d, t = stub.bridge._bg_tasks["lost"]
    stub.bridge._bg_tasks["lost"] = (
        d, t - _cb.BG_TASK_STALE_S - 1)
    check(fails, gap_of(stub)[0],
          "a job silent past the stale limit stops holding the swap shut",
          "a lost job held the gap shut forever")

    # Control: a turn WE sent is not an engine turn.
    b = _real_bridge()
    b._current = Turn(text_blocks=[], tool_calls=[])
    b._handle(_asst(text="hello"))
    check(fails, not b.engine_turn_open,
          "a turn of ours streaming is not flagged as the engine's own",
          "our own turn was flagged as engine-started")


def test_resume(fails: list) -> None:
    print(f"\n{BOLD}9. after a swap the fresh process is told to carry on"
          f"{OFF}")
    print(f"   {DIM}the seed says 'reply ok'; nothing else ever arrived "
          f"overnight{OFF}")
    session = FakeSession()
    controller = ctxswap.SwapController(session)
    controller._begin("test")
    check(fails, controller._try_swap(), "the swap lands",
          "the swap did not land")
    check(fails, session.resumed == 1,
          "and the session is asked to resume the fresh process, once",
          f"swap_resume was called {session.resumed} times")

    # The real session half: a free owned stream becomes a driving item that
    # the muted-but-not-paused door will take, and engine text said inside
    # the window reaches the catch-up.
    import tempfile
    from vori import nightwatch, outbound
    home = os.environ["VORI_HOME"]
    sdir = os.path.join(home, "vault", "streams")
    os.makedirs(sdir, exist_ok=True)
    now = time.time()
    with open(os.path.join(sdir, "design-system.md"), "w") as f:
        f.write(f"---\nname: Design system\nslug: design-system\nkind: loose\n"
                f"project: ''\nstate: owned\nowned_at: {now - 864000}\n"
                f"parked_at: 0.0\ndone_at: 0.0\ndone_when: 'it ships'\n"
                f"touched_at: {now - 864000}\n---\n\nDesign system\n")
    os.utime(os.path.join(sdir, "design-system.md"),
             (now - 864000, now - 864000))
    sess = VoiceSession(no_ears=True)
    sess.swap_resume()
    items = sess._outbound.snapshot()
    check(fails, len(items) == 1 and items[0].ref == "owned_work"
          and not items[0].tag.startswith("nightwatch:") and items[0].via_model,
          "an owned-work item is queued for the model, not tagged as watcher",
          f"expected one untagged owned_work item, got "
          f"{[(i.ref, i.tag) for i in items]}")
    taken = sess._outbound.take_driving(exclude_prefix=("nightwatch:", "stream:"))
    check(fails, taken is not None,
          "and the driving door that holds watcher lines takes it",
          "the muted driving door would have held the resume nudge")

    sess = VoiceSession(no_ears=True)
    sess._ctxswap = ctxswap.SwapController(FakeSession())
    sess._ctxswap.state = ctxswap.READY
    sess._unbidden_buf = "I am repairing the install."
    sess._queue_unbidden()
    entries = sess._ctxswap._drain_journal()
    check(fails, any("repairing the install" in b for _a, b in entries)
          and "repairing the install" in prompts.catchup_message(entries),
          "engine text said after the cut reaches the catch-up",
          "unbidden engine text never reached the swap journal")


# -- 10. the engine switch -----------------------------------------
# Settings > Engine changed mid-conversation arms a swap onto the new engine.
# The REAL controller, with a session that knows platforms; the REAL
# `swap_build_bridge` constructed for every pair and never started; the REAL
# Codex and Gemini bridges fed wire events by hand for the gap.


class SwitchBridge(FakeBridge):
    def __init__(self, platform: str, **kw):
        super().__init__(**kw)
        self.platform = platform


class SwitchSession(FakeSession):
    """`FakeSession` that knows which platform each process is on."""

    def __init__(self, platform: str = "claude", **kw):
        super().__init__(bridge=SwitchBridge(
            platform, reply="here is the handover " * 40, name="old"), **kw)
        self.summary_fails_on: set[str] = set()
        self.built_platforms: list[str] = []
        self.summariser_platforms: list[str] = []
        self.switch_failed: list[tuple[str, str]] = []

    def swap_build_summariser(self, platform=None):
        plat = platform or self.bridge.platform
        self.summariser_platforms.append(plat)
        new = FakeSession.swap_build_summariser(self)
        new.platform = plat
        if plat in self.summary_fails_on:
            new.reply = "signed out"       # under 200 chars: no handover
        return new

    def swap_build_bridge(self, platform=None):
        plat = platform or self.bridge.platform
        self.built_platforms.append(plat)
        new = FakeSession.swap_build_bridge(self)
        if new is not None:
            new.platform = plat
        return new

    def swap_switch_failed(self, target, reason):
        self.switch_failed.append((target, reason))


def _ticks(controller, n: int = 4) -> None:
    for _ in range(n):
        controller._tick()


def _sub(fails: list, name: str, fn) -> None:
    """One sub-case; a raise is a failure, never a crashed run."""
    try:
        fn()
    except Exception as e:                             # noqa: BLE001
        import traceback
        traceback.print_exc()
        bad(fails, f"{name} raised {type(e).__name__}: {e}")


def test_engine_switch(fails: list) -> None:
    print(f"\n{BOLD}10. an engine switch moves the conversation, not just the "
          f"setting{OFF}")
    print(f"   {DIM}Settings > Engine mid-conversation: the target's bridge, "
          f"model and prompt, seeded with the handover, at the next gap{OFF}")
    from vori import models
    models._settings_path().parent.mkdir(parents=True, exist_ok=True)
    models.write_engine_settings(platform="claude")
    saved_model, saved_mode = CFG.MODEL, CFG.PERMISSION_MODE
    CFG.MODEL = ""

    def lands():
        session = SwitchSession("claude")
        controller = ctxswap.SwapController(session)
        said = controller.request("engine switch to codex", target="codex")
        check(fails, "codex" in said, f"armed: {said!r}", f"armed? {said!r}")
        _ticks(controller, 1)
        check(fails, controller.state == ctxswap.READY
              and session.built_platforms == ["codex"],
              "the replacement is built on the target engine",
              f"built on {session.built_platforms} ({controller.state})")
        check(fails, session.summariser_platforms == ["claude"],
              "the handover is written by the source engine",
              f"summarisers ran on {session.summariser_platforms}")
        check(fails, controller._built_for[0] == "codex"
              and controller._built_for[1]
              == models.switch_model(models.MAIN, platform="codex")[0],
              "the fingerprint names the target platform and its model",
              f"fingerprint {controller._built_for!r}")
        _ticks(controller, 1)
        check(fails, session.bridge.platform == "codex"
              and session.installed and controller.target == "",
              "it lands at the gap and the switch is settled",
              f"live on {session.bridge.platform}, target "
              f"{controller.target!r}")
        check(fails, any("moved to codex" in line for line in session.logged),
              "the transcript says the engine moved",
              f"logged {session.logged!r}")
    _sub(fails, "lands", lands)

    def exactly_once():
        session = SwitchSession("claude")
        controller = ctxswap.SwapController(session)
        session.during_summary = lambda: controller.note_turn(
            "SUMMARY-WINDOW news", "noted")
        session.during_build = lambda: controller.note_turn(
            "BUILD-WINDOW news", "noted")
        controller.request("engine switch", target="codex")
        _ticks(controller, 1)
        controller.note_turn("READY-WINDOW news", "noted")
        session.gap_open = False
        _ticks(controller, 1)                         # folds, no gap
        controller.note_turn("LAST-SECOND news", "noted")
        session.gap_open = True
        _ticks(controller, 1)
        text = _all_text(session.bridge)
        counts = {m: text.count(m) for m in (
            "SUMMARY-WINDOW", "BUILD-WINDOW", "READY-WINDOW", "LAST-SECOND")}
        check(fails, session.bridge.platform == "codex"
              and all(c == 1 for c in counts.values()),
              "every turn after the cut reaches the new engine exactly once",
              f"counts {counts} on {session.bridge.platform}")
    _sub(fails, "exactly once", exactly_once)

    def sticky():
        session = SwitchSession("claude")
        controller = ctxswap.SwapController(session)
        controller.request("engine switch", target="codex")
        _ticks(controller, 1)
        controller._discard("no gap in 30 minutes")
        check(fails, controller.state == ctxswap.IDLE
              and controller.target == "codex",
              "a discarded attempt leaves the switch pending",
              f"state {controller.state}, target {controller.target!r}")
        _ticks(controller, 1)
        check(fails, controller.state == ctxswap.READY
              and session.built_platforms == ["codex", "codex"],
              "and the next idle tick builds it again, on the target",
              f"built {session.built_platforms}")
    _sub(fails, "sticky", sticky)

    def fingerprint_platform():
        session = SwitchSession("claude")
        controller = ctxswap.SwapController(session)
        controller.request("engine switch", target="codex")
        _ticks(controller, 1)
        old_rep = session.built[-1]
        controller._target = "gemini"         # moved without a new request
        swapped = controller._try_swap()
        check(fails, not swapped and session.bridge.platform == "claude"
              and controller.target == "gemini" and old_rep.stopped,
              "a replacement built for another platform is discarded at the "
              "pointer move",
              f"swapped={swapped}, live {session.bridge.platform}")
        _ticks(controller, 2)
        check(fails, session.bridge.platform == "gemini",
              "and the pending target is rebuilt and lands",
              f"live on {session.bridge.platform}")
    _sub(fails, "fingerprint", fingerprint_platform)

    def fingerprint_model():
        session = SwitchSession("claude")
        controller = ctxswap.SwapController(session)
        controller.request("engine switch", target="codex")
        session.during_build = lambda: setattr(CFG, "MODEL", "light")
        try:
            _ticks(controller, 1)
            check(fails, not controller._try_swap()
                  and session.bridge.platform == "claude"
                  and controller.target == "codex",
                  "a /model change while building discards; the switch stays "
                  "pending",
                  f"live {session.bridge.platform}, target "
                  f"{controller.target!r}")
        finally:
            CFG.MODEL = ""
    _sub(fails, "fingerprint model", fingerprint_model)

    def supersedes_auto():
        session = SwitchSession("claude")
        controller = ctxswap.SwapController(session)
        controller.request("/swap")
        _ticks(controller, 1)
        same = session.built[-1]
        check(fails, session.built_platforms == ["claude"],
              "an ordinary swap stays pinned to the live engine",
              f"built {session.built_platforms}")
        controller.request("engine switch", target="codex")
        time.sleep(0.1)
        check(fails, same.stopped and controller.state == ctxswap.IDLE,
              "a switch throws away a same-engine attempt already built",
              f"state {controller.state}, stopped {same.stopped}")
        _ticks(controller, 2)
        check(fails, session.bridge.platform == "codex",
              "and the conversation lands on the target",
              f"live {session.bridge.platform}")
    _sub(fails, "supersedes", supersedes_auto)

    def summariser_fallback():
        session = SwitchSession("claude")
        session.summary_fails_on = {"claude"}
        controller = ctxswap.SwapController(session)
        controller.request("engine switch", target="codex")
        _ticks(controller, 1)
        check(fails, session.summariser_platforms == ["claude", "codex"]
              and controller.state == ctxswap.READY,
              "the source summariser gives nothing: the target's writes it",
              f"summarisers {session.summariser_platforms}, "
              f"{controller.state}")
        session = SwitchSession("claude")
        session.summary_fails_on = {"claude"}
        controller = ctxswap.SwapController(session)
        controller.request("/swap")
        _ticks(controller, 1)
        check(fails, session.summariser_platforms == ["claude"],
              "an ordinary swap never asks another engine",
              f"summarisers {session.summariser_platforms}")
    _sub(fails, "summariser", summariser_fallback)

    def gives_up():
        session = SwitchSession("claude")
        session.build_fails = True
        controller = ctxswap.SwapController(session)
        controller.request("engine switch", target="codex")
        _ticks(controller, 6)
        check(fails, controller.target == "" and session.switch_failed
              and session.switch_failed[0][0] == "codex"
              and session.bridge.platform == "claude",
              "three failed attempts: the switch gives up and says so",
              f"target {controller.target!r}, told {session.switch_failed}")
        session.build_fails = False
        said = controller.request("engine switch", target="codex")
        _ticks(controller, 2)
        check(fails, session.bridge.platform == "codex",
              f"asking again ignores the cooldown ({said})",
              f"live {session.bridge.platform}")
    _sub(fails, "gives up", gives_up)

    def cancel():
        session = SwitchSession("claude")
        controller = ctxswap.SwapController(session)
        controller.request("engine switch", target="codex")
        _ticks(controller, 1)
        rep = session.built[-1]
        controller.cancel_target()
        time.sleep(0.1)
        _ticks(controller, 2)
        check(fails, rep.stopped and controller.target == ""
              and session.bridge.platform == "claude"
              and controller.state == ctxswap.IDLE,
              "picking the live engine again withdraws the switch",
              f"live {session.bridge.platform}, {controller.state}")
    _sub(fails, "cancel", cancel)

    def waits_on_gap():
        for reason in ("a tool call is parked on permission",
                       "a spoken yes is expected",
                       "the engine is in a turn of its own"):
            session = SwitchSession("claude")
            session.gap_open, session.gap_reason = False, reason
            controller = ctxswap.SwapController(session)
            controller.request("engine switch", target="codex")
            _ticks(controller, 3)
            held = session.bridge.platform == "claude" and not session.installed
            session.gap_open = True
            _ticks(controller, 1)
            check(fails, held and session.bridge.platform == "codex",
                  f"waits while {reason}, then lands",
                  f"held={held}, live {session.bridge.platform}")
    _sub(fails, "gap", waits_on_gap)

    def every_pair():
        from vori import runtime_prompt
        from vori.onboarding import capability_ask
        real_line = capability_ask.prompt_line
        capability_ask.prompt_line = (
            lambda engine, py, **kw: f"\n[capability line for {engine}]\n")
        for plat in models.REGISTRY:
            try:
                runtime_prompt.save_rule(plat, f"Runtime rule for {plat} only.")
            except Exception as e:                     # noqa: BLE001
                bad(fails, f"could not store a runtime rule for {plat}: {e}")
        try:
            for src in models.REGISTRY:
                for dst in models.REGISTRY:
                    if src == dst:
                        continue
                    stub = type("S", (), {
                        "_core_for": staticmethod(VoiceSession._core_for),
                        "_with_runtime_rules": staticmethod(
                            VoiceSession._with_runtime_rules),
                        "_main_hook_wiring": lambda self: {}})()
                    stub.bridge = type("B", (), {"platform": src})()
                    stub._core_prompt_base = "CORE"
                    stub._core_prompt = VoiceSession._core_for("CORE", src)
                    stub._system_prompt = VoiceSession._with_runtime_rules(
                        stub._core_prompt, src)
                    before = stub._system_prompt
                    built = VoiceSession.swap_build_bridge(stub, platform=dst)
                    want_m, want_e = models.switch_model(models.MAIN,
                                                         platform=dst)
                    sp = built.system_prompt
                    ok_type = getattr(built, "platform", None) == dst
                    ok_model = (built.model == want_m == models.resolve(
                        models.MAIN, platform=dst) and built.effort == want_e)
                    ok_prompt = (f"capability line for {dst}" in sp
                                 and f"Runtime rule for {dst} only" in sp
                                 and f"capability line for {src}" not in sp
                                 and f"Runtime rule for {src} only" not in sp)
                    check(fails, ok_type and ok_model and ok_prompt
                          and built.proc is None
                          and stub._system_prompt == before,
                          f"{src} → {dst}: {type(built).__name__} on "
                          f"{built.model}, {dst}'s prompt, live prompt untouched",
                          f"{src} → {dst}: type ok={ok_type} model "
                          f"{built.model!r}/{built.effort!r} ok={ok_model} "
                          f"prompt ok={ok_prompt}")
        finally:
            capability_ask.prompt_line = real_line
    _sub(fails, "every pair", every_pair)

    def model_portability():
        stub = type("S", (), {
            "_core_for": staticmethod(VoiceSession._core_for),
            "_with_runtime_rules": staticmethod(
                VoiceSession._with_runtime_rules),
            "_main_hook_wiring": lambda self: {}})()
        stub.bridge = type("B", (), {"platform": "claude"})()
        stub._core_prompt_base = stub._core_prompt = stub._system_prompt = "C"
        try:
            CFG.MODEL = "opus"
            built = VoiceSession.swap_build_bridge(stub, platform="codex")
            check(fails, built.model == models.resolve_declared(
                      models.MAIN, platform="codex"),
                  f"/model opus is Claude's word: Codex gets its own model "
                  f"({built.model})",
                  f"Codex would be started on {built.model!r}")
            CFG.MODEL = "deep"
            built = VoiceSession.swap_build_bridge(stub, platform="codex")
            check(fails, built.model == models._effective_adapter(
                      "codex").model_for_tier("deep")
                  and built.effort == models._effective_adapter(
                      "codex").effort_for_tier("deep"),
                  f"/model deep is a tier: it carries over ({built.model})",
                  f"deep did not carry over: {built.model!r}")
        finally:
            CFG.MODEL = ""
    _sub(fails, "portability", model_portability)

    def same_engine_unchanged():
        session = SwitchSession("claude")
        controller = ctxswap.SwapController(session)
        controller.request("/swap")
        _ticks(controller, 1)
        check(fails, controller._built_for == (
                  "claude", models.resolve(models.MAIN, platform="claude"),
                  CFG.PERMISSION_MODE)
              and session.built_platforms == ["claude"],
              "a same-engine swap's fingerprint is the live platform's model "
              "and mode",
              f"fingerprint {controller._built_for!r}")
        plain = FakeSession()
        c2 = ctxswap.SwapController(plain)
        c2.request("/swap")
        _ticks(c2, 2)
        check(fails, plain.installed and c2._built_for == (
                  None, models.resolve(models.MAIN), CFG.PERMISSION_MODE),
              "a bridge with no platform reads exactly the old fingerprint",
              f"fingerprint {c2._built_for!r}")
    _sub(fails, "same engine", same_engine_unchanged)

    CFG.MODEL, CFG.PERMISSION_MODE = saved_model, saved_mode
    models.write_engine_settings(platform="claude")


def test_switch_banner_state(fails: list) -> None:
    print(f"\n{BOLD}12. the Settings banner can see the switch{OFF}")
    print(f"   {DIM}models.engine_slice_view()['switching'] carries the stage "
          f"through the swap; a give-up lands in 'switch_failed'{OFF}")
    from vori import models
    models._settings_path().parent.mkdir(parents=True, exist_ok=True)
    models.write_engine_settings(platform="claude")

    def view():
        return models.engine_slice_view()

    def stages():
        seen: list[str] = []
        session = SwitchSession("claude")
        controller = ctxswap.SwapController(session)

        def snap():
            sw = view()["switching"]
            seen.append(sw["stage"] if sw else "none")
        session.during_summary = snap
        session.during_build = snap
        models.note_engine_switch({"from": "claude", "to": "codex"})
        check(fails, view()["switching"] == {
            "from": "claude", "to": "codex", "stage": "preparing"},
            "armed: switching names from, to and the first stage",
            f"switching {view()['switching']!r}")
        controller.request("engine switch to codex", target="codex")
        _ticks(controller, 1)
        check(fails, seen == ["handover", "starting"],
              "the stage follows the swap: handover, then starting",
              f"stages seen {seen!r}")
        check(fails, view()["switching"]["stage"] == "waiting",
              "built and waiting for a pause says so",
              f"switching {view()['switching']!r}")
        models.note_engine_switch(None)
        check(fails, view()["switching"] is None,
              "settled: switching goes back to None", f"{view()['switching']!r}")
        check(fails, models.note_engine_switch_stage("handover") is False
              and view()["switching"] is None,
              "a late stage report after the switch is over is ignored",
              f"{view()['switching']!r}")
    _sub(fails, "stages", stages)

    def failure():
        from vori.session import VoiceSession
        models.note_engine_switch({"from": "claude", "to": "codex"})
        fake = types.SimpleNamespace(bridge=SwitchBridge("claude"))
        VoiceSession.swap_switch_failed(fake, "codex", "would not come up")
        v = view()
        check(fails, v["switching"] is None and v["switch_failed"] == {
            "to": "codex", "live": "claude", "reason": "would not come up"},
            "a give-up clears switching and records why, and where it stayed",
            f"switching {v['switching']!r} failed {v['switch_failed']!r}")
        models.note_engine_switch({"from": "claude", "to": "codex"})
        check(fails, view()["switch_failed"] is None,
              "the next switch clears the old failure",
              f"{view()['switch_failed']!r}")
        models.note_engine_switch(None)
    _sub(fails, "failure", failure)


def test_switch_gap_other_engines(fails: list) -> None:
    print(f"\n{BOLD}11. a switch away from Codex or Gemini never kills their "
          f"running work{OFF}")
    print(f"   {DIM}the gap check read only the Claude stream's flags; these "
          f"two transports never set them{OFF}")
    from vori.codex_bridge import CodexBridge
    from vori.gemini_bridge import GeminiBridge
    live = type("P", (), {"poll": lambda self: None})

    def codex():
        stub = GapStub()
        b = CodexBridge(on_text=lambda t: None)
        b.proc = live()
        b.session_id = "th-1"
        stub.bridge = b
        check(fails, gap_of(stub)[0], "a quiet Codex bridge is a gap",
              f"a quiet Codex bridge blocked: {gap_of(stub)}")
        # A turn of ours the session stopped waiting for: still running.
        b._current = Turn(text_blocks=[], tool_calls=[])
        b._turn_id = "t-1"
        b._started_at = time.monotonic()
        b._turn_done.clear()
        b._handle({"method": "turn/started",
                   "params": {"threadId": "th-1", "turn": {"id": "t-1"}}})
        b._handle({"method": "item/started", "params": {
            "threadId": "th-1", "turnId": "t-1",
            "item": {"id": "i1", "type": "commandExecution",
                     "command": "make test", "cwd": "/"}}})
        allowed, why = gap_of(stub)
        check(fails, not allowed and why == "the engine is in a turn of its own",
              "blocked: a Codex tool call is running",
              f"a running Codex tool call was a gap ({allowed}, {why!r})")
        b._handle({"method": "turn/completed", "params": {
            "threadId": "th-1", "turn": {"id": "t-1", "status": "completed"}}})
        check(fails, gap_of(stub)[0], "and opens when Codex completes the turn",
              f"stayed shut: {gap_of(stub)}")
        # A turn Codex runs while ours is done — its content is ignored by
        # `_handle`, its existence must not be.
        b._handle({"method": "turn/started",
                   "params": {"threadId": "th-1", "turn": {"id": "t-2"}}})
        check(fails, not gap_of(stub)[0],
              "blocked: a turn Codex started on its own",
              "a Codex-started turn was a gap")
        b._handle({"method": "turn/completed", "params": {
            "threadId": "th-1", "turn": {"id": "t-2", "status": "completed"}}})
        check(fails, gap_of(stub)[0], "and opens at its completion",
              f"stayed shut: {gap_of(stub)}")
        b._open_turns["lost"] = time.monotonic() - 10 ** 6
        check(fails, gap_of(stub)[0],
              "a turn never reported complete stops holding it past the "
              "stale limit", "a lost Codex turn held the gap forever")
        b._permissions["9:0"] = ({"rid": 9, "remaining": 1, "allow": True}, {})
        check(fails, not gap_of(stub)[0],
              "an approval Codex is still owed blocks it",
              "an owed approval was a gap")
    _sub(fails, "codex", codex)

    def gemini():
        stub = GapStub()
        b = GeminiBridge(on_text=lambda t: None)
        b.proc = live()
        stub.bridge = b
        check(fails, gap_of(stub)[0], "a quiet Gemini bridge is a gap",
              f"a quiet Gemini bridge blocked: {gap_of(stub)}")
        b._current = Turn(text_blocks=[], tool_calls=[])
        b._gemini_turn_at = time.monotonic()
        b._turn_done.clear()
        check(fails, not gap_of(stub)[0],
              "blocked: a Gemini turn has not resulted",
              "an unfinished Gemini turn was a gap")
        b._turn_done.set()
        check(fails, gap_of(stub)[0], "and opens at its result",
              f"stayed shut: {gap_of(stub)}")
    _sub(fails, "gemini", gemini)


def main() -> int:
    import tempfile

    # `_begin` now writes the seed to `storage/sessions.py` (job 1, session
    # history) — point that at a scratch dir so this run never touches the
    # real vori home, the same isolation every storage-facing test uses.
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="test-ctxswap-")

    fails: list = []
    test_gap(fails)
    test_engine_turn(fails)
    test_no_abandon(fails)
    test_handle(fails)
    test_summariser_engines(fails)
    test_seed(fails)
    test_board_and_checklist(fails)
    test_sliding_window(fails)
    test_trigger(fails)
    test_forgetting(fails)
    test_news_midswap(fails)
    test_permission(fails)
    test_reaping(fails)
    test_resume(fails)
    test_log(fails)
    test_engine_switch(fails)
    test_switch_gap_other_engines(fails)
    test_switch_banner_state(fails)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the conversation is rebuilt, and nothing is dropped "
          f"doing it{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
