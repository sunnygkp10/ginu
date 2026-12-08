#!/usr/bin/env python3
"""The zombie session of: a turn that arrives while the engine
bridge is restarting waits for it, is parked if it does not come back, and is
never dropped — and nothing but `shutdown()` may set `_shutdown`.

After a Mac wake, `ClaudeBridge.restart()` stopped the old CLI
before spawning the new one. The old process's EOF ended the turn in flight,
which freed the outbound loop, whose next tick sent a paused background
report into the ~1 s gap. `_send_turn`'s dead-bridge branch dropped it and set
`_shutdown` bare — no `shutdown()` — so STT, the phone audio hand-over and
every reply stopped while the UI and the remote link stayed up, until a
manual restart. The six tests below:
  1. the race, deterministic: a fake bridge that is restarting for 300 ms
  2. the race as it happened: a real ClaudeBridge on a stub CLI, a hung turn,
     a queued driving item, the outbound loop running, `_recover_from_sleep`
  3. the bridge never comes back: the turn is parked, the user is told, the typed
     worker still drains a second line behind it, both replay in order
  4. the /model race: `_apply_restart` while a turn is being sent
  5. the rule: `_shutdown.set(` appears only inside `shutdown()`
  6. the owed-reply notice at 10 s, and its red form when a worker is dead
  plus: the half-shutdown guard, `shutdown()`'s reason row, loop-exit rows,
  the phone hand-over's abandoned row.

Run:  python scripts/test_bridge_restart_race.py
"""
from __future__ import annotations

import ast
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import scratch_home  # noqa: E402

_TMP = scratch_home.make("vori-restartrace-")

from vori import cli_bridge, drops, ui                # noqa: E402
from vori import outbound as outbound_mod             # noqa: E402
from vori.config import CFG                           # noqa: E402
from vori.session import VoiceSession                 # noqa: E402

CFG.INCOGNITO = True
CFG.WORKERS = False
CFG.NIGHTWATCH = False
CFG.REMOTE = False
CFG.TRIGGERS = False
CFG.VOICEID = False
CFG.SPOKEN_ACKS = False
CFG.DEBUG = False
CFG.KEEPWARM = False
CFG.SILENCE_NUDGE = False
CFG.ABSENCE = False
CFG.ACK_TONE = False
CFG.SAVE_AUDIO = False
CFG.DIAGNOSTICS = False
CFG.SHOW_TIMING = False
CFG.SHOW_COST = False

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


# Every drop/held row, captured in memory — passed through to the real writer.
_drop_rows: list[dict] = []
_real_record = drops.record


def _capture(where, reason, text="", *, log=None, **fields):
    _drop_rows.append({"where": where, "reason": reason, "text": text, **fields})
    return _real_record(where, reason, text, log=log, **fields)


drops.record = _capture


def lifecycle_rows(what):
    try:
        from vori import lifecycle_log
    except ImportError:
        return []
    return lifecycle_log.rows(what)


class Mouth(SimpleNamespace):
    def __init__(self) -> None:
        super().__init__(
            is_speaking=False, muted=True, first_audio_at=None,
            delivery_fault=lambda: "",
            silent_for=float("inf"), has_salvage=False, cut_remaining=None,
            output_level=0.0, playback_position=None, said=[])
        self.say = lambda text: self.said.append(text)
        self.stop = lambda salvage=False: None
        self.stop_bed = lambda: None
        self.start_bed = lambda: None
        self.play_audio = lambda a: None
        self.mark_turn_start = lambda: None
        self.drop_salvage = lambda: None


class RestartingBridge:
    """Shaped like a ClaudeBridge mid-restart: `alive` False and
    `restarting` True until `come_back()`. Today's bridge has no
    `restarting`, so on today's code `alive=False` alone is what the
    session sees — exactly the racing read."""
    platform = "claude"

    def __init__(self, alive=False, restarting=True) -> None:
        self.alive = alive
        self.restarting = restarting
        self.session_id = "stub-session"
        self.sent: list[str] = []
        self.restarts = 0

    def come_back(self) -> None:
        self.alive = True
        self.restarting = False

    def wait_ready(self, timeout: float) -> bool:
        time.sleep(min(timeout, 0.02))
        return self.alive and not self.restarting

    def restart(self, resume: bool = True) -> None:
        # the new contract: announced before the old process goes, lowered
        # only once the new one is up
        self.restarts += 1
        self.restarting = True
        self.alive = False
        time.sleep(0.3)
        self.alive = True
        self.restarting = False

    def send(self, payload: str):
        self.sent.append(payload)
        return None

    def wait_for_turn(self, timeout=600.0, turn=None):
        return cli_bridge.Turn(text_blocks=["noted"], tool_calls=[])

    def interrupt(self) -> None:
        pass

    def stderr_tail(self, n: int = 10):
        return []


def session(bridge) -> VoiceSession:
    sess = VoiceSession(no_ears=True)
    sess.mouth = Mouth()             # speaker off: text mode, nothing spoken
    sess.bridge = bridge
    sess._brain_error = None
    sess.HELD_POLL_S = 0.05
    return sess


def bridge_dead_rows(since: int) -> list[dict]:
    return [r for r in _drop_rows[since:] if r["reason"] == "bridge is dead"]


# --------------------------------------------------------------------------
def part1() -> None:
    print("\n\033[1m1. the race, deterministic: the bridge is back after "
          "300 ms\033[0m")
    n = len(_drop_rows)
    bridge = RestartingBridge()
    sess = session(bridge)
    text = "[background task update — the 'cleanrepo2' task failed 31m ago]"
    t = threading.Thread(target=lambda: sess._send_turn(
        text, from_user=False, silent=True), daemon=True)
    t.start()
    time.sleep(0.3)
    bridge.come_back()
    t.join(10)
    check("the turn returned", not t.is_alive())
    check("send() received the text once the bridge was back",
          len(bridge.sent) == 1 and text in bridge.sent[0],
          f"sent={bridge.sent!r}")
    check("no 'bridge is dead' drop row", not bridge_dead_rows(n),
          repr(bridge_dead_rows(n)))
    check("_shutdown is NOT set", not sess._shutdown.is_set())
    check("nothing was parked", not getattr(sess, "_held_turns", []))


# --------------------------------------------------------------------------
STUB = r'''#!{python}
import json, os, sys
log = os.environ["VORI_STUB_LOG"]
count = os.environ["VORI_STUB_COUNT"]
try:
    n = int(open(count).read() or "0") + 1
except OSError:
    n = 1
open(count, "w").write(str(n))
def out(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()
out({{"type": "system", "subtype": "init", "session_id": "stub-session",
     "model": "stub"}})
for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    with open(log, "a") as f:
        f.write(json.dumps({{"spawn": n, "msg": msg}}) + "\n")
    if msg.get("type") != "user":
        continue
    if n == 1:
        continue          # the pre-sleep process: never a result
    out({{"type": "result", "subtype": "success", "is_error": False,
         "result": "ok", "session_id": "stub-session", "usage": {{}}}})
'''


class SlowSpawnBridge(cli_bridge.ClaudeBridge):
    """The real bridge, with the gap between the old process exiting and
    the new one spawning widened to a second — the window the outbound loop
    falls into."""
    spawn_delay = 0.0

    def start(self) -> None:
        if self.spawn_delay:
            time.sleep(self.spawn_delay)
        super().start()


def part2() -> None:
    print("\n\033[1m2. the race as it happened: real bridge, stub CLI, hung "
          "turn, outbound loop, wake recovery\033[0m")
    stub = os.path.join(_TMP, "claude-stub")
    with open(stub, "w") as f:
        f.write(STUB.format(python=sys.executable))
    os.chmod(stub, 0o755)
    log = os.path.join(_TMP, "stub-log.jsonl")
    os.environ["VORI_STUB_LOG"] = log
    os.environ["VORI_STUB_COUNT"] = os.path.join(_TMP, "stub-count")
    CFG.CLAUDE_BIN = stub
    CFG.OUTBOUND = True

    n = len(_drop_rows)
    bridge = SlowSpawnBridge(on_text=lambda t: None, disallow_tools=True,
                             workdir=_TMP)
    bridge.start()
    sess = session(bridge)
    sess._paused = True          # the user was paused: the report goes silent
    sess._landing = False

    first = threading.Thread(target=lambda: sess._send_turn(
        "the turn that was in flight when the lid closed",
        from_user=False, silent=True), daemon=True, name="hung-turn")
    first.start()
    end = time.monotonic() + 5
    while not sess._turn_active.is_set() and time.monotonic() < end:
        time.sleep(0.02)
    check("a turn is in flight against the pre-sleep process",
          sess._turn_active.is_set())

    report = "the 'cleanrepo2' task failed 31m ago"
    sess._outbound.push(report, source=outbound_mod.TASK, via_model=True,
                        tag="task:cleanrepo2", ttl=0.0)
    loop = threading.Thread(target=sess._outbound_loop, daemon=True,
                            name="outbound")
    loop.start()

    bridge.spawn_delay = 1.0
    sess._recover_from_sleep(9 * 3600)

    def delivered():
        try:
            with open(log) as f:
                rows = [json.loads(x) for x in f if x.strip()]
        except OSError:
            return []
        return [r for r in rows
                if r["spawn"] >= 2 and report in json.dumps(r["msg"])]

    end = time.monotonic() + 15
    while not delivered() and time.monotonic() < end and \
            not sess._shutdown.is_set():
        time.sleep(0.1)
    check("the queued report reached the NEW process", bool(delivered()),
          f"stub log: {open(log).read() if os.path.exists(log) else '(none)'}")
    check("_shutdown was never set", not sess._shutdown.is_set(),
          f"reason={getattr(sess, '_shutdown_reason', '?')!r}")
    check("no 'bridge is dead' drop row", not bridge_dead_rows(n),
          repr(bridge_dead_rows(n)))
    check("the outbound loop is still running", loop.is_alive())
    restart_rows = lifecycle_rows("bridge_ready")
    check("the restart's step timings are on record",
          bool(restart_rows) and "stop_ms" in restart_rows[-1]
          and "spawn_ms" in restart_rows[-1], repr(restart_rows[-1:]))
    check("...and so is whether wake recovery got the turn lock",
          any("busy_got" in r for r in lifecycle_rows("wake_bridge_restart")))
    sess._shutdown.set()     # test teardown: stop the loop thread
    bridge.stop()
    CFG.OUTBOUND = False


# --------------------------------------------------------------------------
def part3() -> None:
    print("\n\033[1m3. the bridge does not come back: parked, told, "
          "replayed in order\033[0m")
    n = len(_drop_rows)
    bridge = RestartingBridge()
    sess = session(bridge)
    sess.BRIDGE_READY_WAIT_S = 0.3
    worker = threading.Thread(target=sess._typed_worker, daemon=True)
    worker.start()

    report = "[background task update — the 'cleanrepo2' task failed]"
    sess._send_turn(report, from_user=False, silent=True)
    held = list(getattr(sess, "_held_turns", []))
    check("the turn is parked, not dropped",
          [h["text"] for h in held] == [report], repr(held))
    rows = [r for r in _drop_rows[n:] if r.get("held")]
    check("a held row is on disk with its own reason",
          len(rows) == 1 and "held" in rows[0]["reason"]
          and rows[0]["text"] == report, repr(_drop_rows[n:]))
    check("no 'bridge is dead' drop row", not bridge_dead_rows(n))
    lines = [e["text"] for e in sess.ui.machine.lines]
    check("the user is told an update is waiting for the engine",
          any("waiting for the engine" in x for x in lines), repr(lines[-3:]))
    check("_shutdown is NOT set", not sess._shutdown.is_set())

    typed = "are you still there?"
    sess._on_typed_line(typed)
    end = time.monotonic() + 5
    while len(getattr(sess, "_held_turns", [])) < 2 and time.monotonic() < end:
        time.sleep(0.02)
    check("the typed worker still drains a second line — into the held list",
          [h["text"] for h in getattr(sess, "_held_turns", [])]
          == [report, typed])
    check("...and the typed worker is still alive", worker.is_alive())
    lines = [e["text"] for e in sess.ui.machine.lines]
    check("the user is told their message is saved",
          any("Your message is saved" in x for x in lines), repr(lines[-3:]))

    bridge.come_back()
    end = time.monotonic() + 10
    while (len(bridge.sent) < 2 or getattr(sess, "_held_turns", [1])) \
            and time.monotonic() < end:
        time.sleep(0.05)
    check("both replayed once the bridge is back", len(bridge.sent) == 2,
          f"sent={len(bridge.sent)}")
    if len(bridge.sent) == 2:
        check("...in order", report in bridge.sent[0] and typed in bridge.sent[1])
        check("...each with the [held …] prefix",
              all("while the engine reconnected]" in s for s in bridge.sent))
    check("the held list is empty", not getattr(sess, "_held_turns", [1]))
    check("_shutdown still not set", not sess._shutdown.is_set())
    check("turn_parked and turn_replayed rows are on record",
          len(lifecycle_rows("turn_parked")) >= 2
          and len(lifecycle_rows("turn_replayed")) >= 2)
    sess._typed_q.put(None)


# --------------------------------------------------------------------------
def part4() -> None:
    print("\n\033[1m4. the /model race: _apply_restart while a turn is "
          "being sent\033[0m")
    n = len(_drop_rows)
    bridge = RestartingBridge(alive=True, restarting=False)
    sess = session(bridge)
    text = "[background task update — 'lint' finished]"
    r = threading.Thread(target=lambda: sess._apply_restart("model", "opus"),
                         daemon=True)
    r.start()
    time.sleep(0.05)               # inside restart()'s window
    s = threading.Thread(target=lambda: sess._send_turn(
        text, from_user=False, silent=True), daemon=True)
    s.start()
    r.join(10)
    s.join(10)
    check("the restart happened", bridge.restarts == 1)
    check("send() received the text", any(text in p for p in bridge.sent),
          f"sent={bridge.sent!r}")
    check("no 'bridge is dead' drop row", not bridge_dead_rows(n))
    check("_shutdown is NOT set", not sess._shutdown.is_set())


# --------------------------------------------------------------------------
def part5() -> None:
    print("\n\033[1m5. the rule: only shutdown() sets _shutdown\033[0m")
    offenders = []
    vori_dir = os.path.join(ROOT, "vori")
    for dirpath, _dirs, files in os.walk(vori_dir):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read(), path)
            stack: list[str] = []

            def visit(node):
                is_fn = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                if is_fn:
                    stack.append(node.name)
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "set"
                        and isinstance(node.func.value, ast.Attribute)
                        and node.func.value.attr == "_shutdown"):
                    where = stack[-1] if stack else "<module>"
                    if not (name == "session.py" and where == "shutdown"):
                        offenders.append(
                            f"{os.path.relpath(path, ROOT)}:{node.lineno} "
                            f"in {where}()")
                for child in ast.iter_child_nodes(node):
                    visit(child)
                if is_fn:
                    stack.pop()

            visit(tree)
    check("no `_shutdown.set(` outside VoiceSession.shutdown()",
          not offenders, "; ".join(offenders))


# --------------------------------------------------------------------------
def part6() -> None:
    print("\n\033[1m6. a message with no turn after 10 s is said out "
          "loud\033[0m")
    bridge = RestartingBridge(alive=True, restarting=False)
    sess = session(bridge)
    check_owed = getattr(sess, "_check_reply_owed", None)
    check("the session has an owed-reply check", check_owed is not None)
    if check_owed is None:
        return
    sess._on_typed_line("hello?")     # no worker: no turn will open
    since = sess._reply_owed_since
    check("a typed line starts the owed clock", since > 0)
    check("nothing at 9.9 s", check_owed(now=since + 9.9) is None)
    check("at 10 s with the bridge healthy: the plain notice",
          check_owed(now=since + 10.1) == "waiting")
    check("...said once, not every tick", check_owed(now=since + 11) is None)

    bridge.restarting = True
    sess._on_typed_line("hello again?")
    since = sess._reply_owed_since
    check("bridge restarting: 'reconnecting'",
          check_owed(now=since + 10.1) == "reconnecting")
    lines = [e["text"] for e in sess.ui.machine.lines]
    check("...worded as reconnecting",
          any("Reconnecting to Claude" in x for x in lines), repr(lines[-2:]))
    bridge.restarting = False

    dead = threading.Thread(target=lambda: None)
    dead.start()
    dead.join()
    sess._typed_thread = dead
    sess._on_typed_line("anyone?")
    since = sess._reply_owed_since
    check("a dead typed worker: the red notice",
          check_owed(now=since + 10.1) == "dead")
    errors = [e["text"] for e in sess.ui.machine.lines if e["kind"] == "error"]
    check("...which says to restart",
          any("isn't processing input" in x for x in errors), repr(errors[-2:]))

    sess._typed_thread = None
    sess._on_typed_line("one more")
    sess._send_turn("one more")       # the turn opens
    check("a turn opening for the user clears what was owed",
          sess._reply_owed_since == 0.0)
    check("...so nothing is said at 10 s",
          check_owed(now=time.monotonic() + 60) is None)


# --------------------------------------------------------------------------
def part7() -> None:
    print("\n\033[1m7. shutdown's record, the half-shutdown guard, loop "
          "exits, the abandoned hand-over\033[0m")
    sess = session(RestartingBridge(alive=True, restarting=False))
    tick = getattr(sess, "_health_guard_tick", None)
    check("the session has a health guard", tick is not None)
    if tick is None:
        return
    stopped = []
    sess.ui.stop = lambda: stopped.append(True)
    sess._ui_running = True
    sess._shutdown.set()           # a bare set, as a future bug would do
    t0 = time.monotonic()
    tick(now=t0)
    tick(now=t0 + 29)
    check("not before the grace period", not stopped)
    tick(now=t0 + 31)
    check("after 30 s with the UI still up, the guard ends ui.run()",
          stopped == [True])
    check("...and records it",
          bool(lifecycle_rows("half_shutdown_detected")))

    sess2 = session(RestartingBridge(alive=True, restarting=False))
    sess2.ui.stop = lambda: None
    sess2._shutdown_teardown = lambda: None
    sess2.shutdown(reason="test says so", where="part7")
    rows = [r for r in lifecycle_rows("shutdown") if r.get("where") == "part7"]
    check("shutdown() records its reason and caller",
          bool(rows) and rows[-1]["reason"] == "test says so", repr(rows))

    def boom():
        raise RuntimeError("worker fell over")
    t = threading.Thread(target=sess2._run_loop("test_loop", boom), daemon=True)
    t.start()
    t.join(5)
    exits = [r for r in lifecycle_rows("loop_exit") if r["name"] == "test_loop"]
    check("a loop killed by an exception leaves a loop_exit row naming it",
          bool(exits) and "worker fell over" in exits[-1]["why"], repr(exits))

    from vori.remote import log as remote_log
    events = []
    real = remote_log.event
    remote_log.event = lambda what, **f: events.append((what, f))
    try:
        sess2._adopt_now(SimpleNamespace(display="phone"), lambda: True)
        end = time.monotonic() + 3
        while not events and time.monotonic() < end:
            time.sleep(0.02)
    finally:
        remote_log.event = real
    check("an adopt abandoned for shutdown says so",
          any(w == "adopt_abandoned" and "shutdown" in f.get("reason", "")
              for w, f in events), repr(events))

# --------------------------------------------------------------------------
def part8() -> None:
    print("\n\033[1m8. engine switched mid-session: a live Claude bridge "
          "must keep resolving Claude models\033[0m")
    from vori import models
    assert os.path.realpath(models.__file__).startswith(
        os.path.realpath(ROOT)), f"imports {models.__file__}, not this worktree"
    restore = models.read_engine_settings()["platform"]
    saved_model = CFG.MODEL
    models._settings_path().parent.mkdir(parents=True, exist_ok=True)
    try:
        models.write_engine_settings(platform="claude")
        CFG.MODEL = ""
        bridge = cli_bridge.ClaudeBridge(workdir=_TMP, on_text=lambda t: None)
        claude_ids = set(models.REGISTRY["claude"].tiers.values()) | set(
            models.REGISTRY["claude"].roles.values())
        codex_main = models.REGISTRY["codex"].model_for_role(models.MAIN)
        check("setup: the bridge was built on a Claude model",
              bridge.model in claude_ids, repr(bridge.model))
        check("setup: codex's main model is not a Claude id",
              codex_main not in claude_ids, repr(codex_main))
        bridge.stop = lambda: None
        bridge.start = lambda: None

        # Settings > Engine > codex, the bridge still the live Claude one.
        models.write_engine_settings(platform="codex")
        check("setup: settings now say codex, bridge.platform says claude",
              models.read_engine_settings()["platform"] == "codex"
              and bridge.platform == "claude")

        bridge.restart()
        check("restart() on a live ClaudeBridge resolves a Claude model",
              bridge.model in claude_ids,
              f"bridge.model={bridge.model!r}; claude ids={sorted(claude_ids)}")

        # /model path: _set_model sets CFG.MODEL then restarts the same bridge.
        models.write_engine_settings(platform="claude")
        b2 = cli_bridge.ClaudeBridge(workdir=_TMP, on_text=lambda t: None)
        b2.stop = lambda: None
        b2.start = lambda: None
        models.write_engine_settings(platform="codex")
        CFG.MODEL = "deep"
        b2.restart()
        check("/model deep then restart() resolves a Claude model",
              b2.model == models.REGISTRY["claude"].tiers[models.DEEP],
              f"bridge.model={b2.model!r}")

        # swap path: swap_build_bridge builds ClaudeBridge(platform-pinned
        # args) with no model=, so __init__ (cli_bridge.py:313) re-resolves.
        CFG.MODEL = ""
        b3 = cli_bridge.ClaudeBridge(workdir=_TMP, on_text=lambda t: None)
        check("a ClaudeBridge built with no model= gets a Claude model",
              b3.model in claude_ids, f"bridge.model={b3.model!r}")
        check("...and a Claude effort, not codex's",
              b3.effort == models.resolve_effort(models.MAIN,
                                                 platform="claude"),
              f"bridge.effort={b3.effort!r}")

        # DeepSeek is the Claude binary on another endpoint; until it had a
        # class of its own it reported platform "claude" and resolved
        # Claude's models (the mislabel note).
        ds = cli_bridge.bridge_for(platform="deepseek", workdir=_TMP,
                                   on_text=lambda t: None)
        ds_ids = set(models.REGISTRY["deepseek"].tiers.values()) | set(
            models.REGISTRY["deepseek"].roles.values())
        check("bridge_for(deepseek) says platform deepseek",
              ds.platform == "deepseek", repr(ds.platform))
        check("...and resolves a DeepSeek model with settings on codex",
              ds.model in ds_ids, repr(ds.model))
    finally:
        CFG.MODEL = saved_model
        models.write_engine_settings(platform=restore)


def main() -> int:
    for part in (part1, part2, part3, part4, part5, part6, part7, part8):
        try:
            part()
        except Exception as e:      # noqa: BLE001 — a crash is a failure
            import traceback
            traceback.print_exc()
            check(f"{part.__name__} ran without raising", False, repr(e))
    print()
    bad = _results.count(False)
    print(f"  {len(_results) - bad}/{len(_results)} passed\n")
    return 1 if bad else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)      # daemon threads (stub CLIs, held-turn loops) die here
