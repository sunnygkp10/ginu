"""vori/nightwatch.py — the out-of-process observer that notices a task has
gone quiet or run too long, from outside the session that spawned it.

Everything here drives the module's functions directly with injected
clocks, a scratch task-registry directory, and a fake socket client — never
the real `~/.vori`, never a real unix socket, never a real process (except
this test's own pid, used deliberately as a live one).

    python scripts/test_nightwatch.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# A scratch VORI_HOME before anything under vori/ resolves a path from it —
# `main()`'s watch/unwatch/status/run verbs read defaults straight off
# `paths.home()`, and this must never be the real store.
os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-nightwatch-test-")

from vori import nightwatch as nw  # noqa: E402
from vori import workers  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


def check_true(name: str, cond) -> None:
    check(name, bool(cond), True)


def scratch_dir() -> str:
    return tempfile.mkdtemp()


def write_record(directory: str, label: str, **fields) -> str:
    path = os.path.join(directory, f"{label}.json")
    rec = {"label": label, "status": "running", "pid": 0, "spawned_at": 0.0,
          "transcript_path": "", "worktree_path": "", **fields}
    with open(path, "w") as f:
        json.dump(rec, f)
    return path


class Reports:
    """A fake `report_fn` — records every call instead of touching a
    socket or a file."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, label: str, text: str) -> None:
        self.calls.append((label, text))

    def labels(self) -> list[str]:
        return [label for label, _ in self.calls]


print("\n  durations and formatting\n")

check("parses minutes", nw.parse_duration("10m"), 600.0)
check("parses hours", nw.parse_duration("2h"), 7200.0)
check("bare number is seconds", nw.parse_duration("90"), 90.0)
check("garbage is unparseable", nw.parse_duration("soon"), None)
check("humanizes minutes", nw.humanize_s(20 * 60), "20m")
check("humanizes hours", nw.humanize_s(3 * 3600), "3h")

print("\n  alive-but-stuck: reported once, silent after\n")

tasks_a = scratch_dir()
now = 1_000_000.0
write_record(tasks_a, "stuck", pid=os.getpid(), status="running",
            spawned_at=now - 100)

reports = Reports()
state = nw.run_tick(now, tasks_a, scratch_dir(), {}, {}, report_fn=reports)
check("first tick, nothing stale yet, no report", reports.calls, [])

# Advance the WATCHER's own clock past the default quiet threshold. The
# record file's mtime hasn't moved — nothing touched it — so this is a
# stuck-but-alive task, the case the whole module exists for.
state = nw.run_tick(now + nw.DEFAULT_QUIET_S + 60, tasks_a, scratch_dir(),
                    state, {}, report_fn=reports)
check("quiet threshold crossed: reported exactly once", reports.labels(), ["stuck"])
check_true("the report names the label",
          "stuck" in reports.calls[0][1])

state = nw.run_tick(now + nw.DEFAULT_QUIET_S + 90, tasks_a, scratch_dir(),
                    state, {}, report_fn=reports)
check("same condition next tick: not reported again", reports.labels(), ["stuck"])

print("\n  a dead pid behind a `running` record\n")

tasks_b = scratch_dir()
write_record(tasks_b, "gone", pid=999_999_999, status="running", spawned_at=now)

reports2 = Reports()
state_b = nw.run_tick(now, tasks_b, scratch_dir(), {}, {}, report_fn=reports2)
check("orphaned pid reported on first sight", reports2.labels(), ["gone"])
check_true("the report calls it orphaned", "orphaned" in reports2.calls[0][1])

state_b = nw.run_tick(now + 30, tasks_b, scratch_dir(), state_b, {},
                      report_fn=reports2)
check("same dead pid next tick: not reported again", reports2.labels(), ["gone"])

print("\n  a healthy task making real progress is silent\n")

tasks_c = scratch_dir()
healthy_path = write_record(tasks_c, "healthy", pid=os.getpid(),
                            status="running", spawned_at=now)
reports3 = Reports()
state_c = {}
t = now
for _ in range(5):
    t += 60
    os.utime(healthy_path, (t, t))     # simulate the worker touching its record
    state_c = nw.run_tick(t, tasks_c, scratch_dir(), state_c, {},
                          report_fn=reports3)
check("no reports at all across a healthy run", reports3.calls, [])

print("\n  a malformed record does not end the tick\n")

tasks_d = scratch_dir()
with open(os.path.join(tasks_d, "broken.json"), "w") as f:
    f.write("{not valid json at all")
write_record(tasks_d, "fine", pid=os.getpid(), status="running", spawned_at=now)

reports4 = Reports()
try:
    state_d = nw.run_tick(now, tasks_d, scratch_dir(), {}, {}, report_fn=reports4)
    survived = True
except Exception:
    survived = False
check_true("the tick survives a truncated JSON file", survived)
check("the other task in the same directory is still evaluated",
      "fine" in state_d, True)

# Truncated file, valid JSON but half a record (empty object) — different
# failure shape, same requirement.
tasks_e = scratch_dir()
with open(os.path.join(tasks_e, "empty.json"), "w") as f:
    f.write("{}")
write_record(tasks_e, "fine2", pid=os.getpid(), status="running", spawned_at=now)
reports5 = Reports()
state_e = nw.run_tick(now, tasks_e, scratch_dir(), {}, {}, report_fn=reports5)
check("a record with no label is skipped, not fatal", "fine2" in state_e, True)

print("\n  an unreachable socket parks the report, never raises\n")

pending_file = os.path.join(scratch_dir(), "pending.md")


def refusing_notify(label, text, sock_path):
    raise ConnectionRefusedError("no vori session is listening")


delivered = nw.report("parked", "hello from the watcher",
                      pending=pending_file, notify=refusing_notify)
check("report() says it was not delivered live", delivered, False)
with open(pending_file) as f:
    parked = f.read()
check_true("the line landed in pending.md", "hello from the watcher" in parked)
check_true("the label is in the parked line", "[parked]" in parked)

# A second failed report appends, it does not overwrite or raise either.
nw.report("parked", "a second line", pending=pending_file, notify=refusing_notify)
with open(pending_file) as f:
    parked2 = f.read()
check_true("a second parked report appends rather than replacing",
          "hello from the watcher" in parked2 and "a second line" in parked2)


def raising_notify(label, text, sock_path):
    raise RuntimeError("socket is on fire")


try:
    nw.report("x", "y", pending=os.path.join(scratch_dir(), "p.md"),
              notify=raising_notify)
    no_exception = True
except Exception:
    no_exception = False
check_true("an exception from the notify callable never escapes report()",
          no_exception)

print("\n  hard_after fires even while the task keeps making progress\n")

tasks_f = scratch_dir()
long_path = write_record(tasks_f, "marathon", pid=os.getpid(),
                         status="running", spawned_at=now)
reports6 = Reports()
watches_f = {"marathon": {"quiet_s": nw.DEFAULT_QUIET_S, "hard_s": 3600.0}}
state_f = {}
t = now
for step in range(4):
    t += 1000
    os.utime(long_path, (t, t))        # progress every step: quiet never fires
    state_f = nw.run_tick(t, tasks_f, scratch_dir(), state_f, watches_f,
                          report_fn=reports6)
check("hard_after fired despite continuous progress",
      any("overrunning" in text for _, text in reports6.calls), True)
check("quiet never fired for this task",
      any(r[0] == "marathon" and "no progress" in r[1] for r in reports6.calls),
      False)
hard_reports = [r for r in reports6.calls if r[0] == "marathon"]
check("hard_after reported exactly once across the run", len(hard_reports), 1)

print("\n  registration tunes thresholds; an unregistered task still gets defaults\n")

check("thresholds_for on an unregistered label returns the defaults",
      nw.thresholds_for("nope", {}), (nw.DEFAULT_QUIET_S, nw.DEFAULT_HARD_S))
check("thresholds_for on a registered label returns the tuned values",
      nw.thresholds_for("tuned", {"tuned": {"quiet_s": 60.0, "hard_s": 120.0}}),
      (60.0, 120.0))

watch_path = os.path.join(scratch_dir(), "watch.json")
entry = nw.watch_task("auth", quiet_s=600.0, hard_s=7200.0, note="flaky one",
                      path=watch_path)
check("watch_task records the tuned quiet threshold", entry["quiet_s"], 600.0)
check("watch_task records the tuned hard threshold", entry["hard_s"], 7200.0)
check("watch_task keeps the note", entry["note"], "flaky one")

reloaded_watches = nw.load_watches(watch_path)
check("the registration survives a reload", reloaded_watches["auth"]["quiet_s"], 600.0)

check_true("unwatch_task reports success for a known label",
          nw.unwatch_task("auth", path=watch_path))
check("unwatch_task removes the entry", nw.load_watches(watch_path), {})
check("unwatching an unknown label reports failure",
      nw.unwatch_task("auth", path=watch_path), False)

# An unregistered task actually gets watched in a real tick, at the defaults —
# the core claim of the module, not just the pure thresholds_for lookup.
tasks_g = scratch_dir()
unreg_path = write_record(tasks_g, "unregistered", pid=os.getpid(),
                          status="running", spawned_at=now - nw.DEFAULT_HARD_S - 1)
reports7 = Reports()
state_g = nw.run_tick(now, tasks_g, scratch_dir(), {}, {}, report_fn=reports7)
check("an unregistered task still crosses the default hard_after",
      any("overrunning" in t for _, t in reports7.calls), True)

print("\n  the CLI verbs: watch / unwatch / status round-trip\n")

rc = nw.main(["watch", "cliauth", "--quiet", "5m", "--hard", "1h",
             "--note", "cli test"])
check("watch exits clean", rc, 0)
rc_status = nw.main(["status"])
check("status exits clean", rc_status, 0)
watches_after_cli = nw.load_watches()
check("the CLI's watch call actually persisted", "cliauth" in watches_after_cli, True)
rc_unwatch = nw.main(["unwatch", "cliauth"])
check("unwatch exits clean", rc_unwatch, 0)
check("...and it's really gone", "cliauth" in nw.load_watches(), False)
check("unwatching a second time is a clean failure, not a crash",
      nw.main(["unwatch", "cliauth"]), 1)

print("\n  the `notify` verb: nightwatch's one door into a live session\n")

notify_calls: list[dict] = []
server = workers.VerbServer(pool=None,
                            on_notify=lambda req: (notify_calls.append(req),
                                                   {"ok": True})[1])
reply = server._dispatch({"verb": "notify", "label": "stuck",
                          "text": "the 'stuck' task has not moved in 20m"})
check("a wired session accepts the notify verb", reply, {"ok": True})
check("...and the text/label reached the session's own hook",
      (notify_calls[0]["label"], notify_calls[0]["text"]),
      ("stuck", "the 'stuck' task has not moved in 20m"))

unwired = workers.VerbServer(pool=None)
reply2 = unwired._dispatch({"verb": "notify", "label": "x", "text": "y"})
check("an unwired session refuses rather than silently dropping it",
      reply2["ok"], False)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
