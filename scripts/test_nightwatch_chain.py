"""vori/nightwatch.py's fifth signal: a chain that stopped being advanced.

Pinned at the behaviour boundary: a chain of lanes must not stall part-way
because nobody started the next one. Given every member of a chain queued with
`source=f"chain:{slug}"`, a tick past the quiet window reports the stall
exactly once when the last-closed hop is old and a later hop is still
queued, and stays silent whenever something is live, the chain never
started, or the chain is simply done. Nothing here reads
`state["_chains"]` directly; every assertion is on what `run_tick` reports.

    python scripts/test_nightwatch_chain.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-nightwatch-chain-test-")

from vori import nightwatch as nw  # noqa: E402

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


def write_lane(directory: str, label: str, **fields) -> str:
    # `seen_at` defaulted non-zero: these fixtures are testing signal 5
    # (chain progress), not signal 4 (delivery evidence) — without this, a
    # `finished` lane with no `seen_at` would also trip the unrelated
    # undelivered signal and pollute the report count these tests assert on.
    path = os.path.join(directory, f"{label}.json")
    rec = {"label": label, "status": "queued", "pid": 0, "spawned_at": 0.0,
          "updated_at": 0.0, "sort_key": 0.0, "source": "", "seen_at": 1.0,
          **fields}
    with open(path, "w") as f:
        json.dump(rec, f)
    return path


class Reports:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, label: str, text: str) -> None:
        self.calls.append((label, text))

    def labels(self) -> list[str]:
        return [label for label, _ in self.calls]


now = 1_000_000.0
SRC = "chain:nightwatch75"

print("\n  a stalled chain: the head closed long ago, the next hop still queued\n")

tasks_a = scratch_dir()
for i in range(1, 46):
    write_lane(tasks_a, f"lane-{i:02d}", status="finished", source=SRC,
              sort_key=float(i), updated_at=now - 10000)
write_lane(tasks_a, "lane-46", status="finished", source=SRC, sort_key=46.0,
          updated_at=now - nw.DEFAULT_QUIET_S - 100)
for i in range(47, 76):
    write_lane(tasks_a, f"lane-{i:02d}", status="queued", source=SRC,
              sort_key=float(i))

reports = Reports()
state = nw.run_tick(now, tasks_a, scratch_dir(), {}, {}, report_fn=reports)
check("exactly one report for the whole chain", len(reports.calls), 1)
check_true("names the chain slug", "nightwatch75" in reports.calls[0][1])
check_true("names the last-closed hop", "lane-46" in reports.calls[0][1])
check_true("names the next queued hop", "lane-47" in reports.calls[0][1])

reports2 = Reports()
state = nw.run_tick(now + 30, tasks_a, scratch_dir(), state, {}, report_fn=reports2)
check("same stall next tick: not reported again", reports2.calls, [])

print("\n  a chain still inside the quiet window is silent\n")

tasks_b = scratch_dir()
write_lane(tasks_b, "lane-01", status="finished", source=SRC, sort_key=1.0,
          updated_at=now - 60)
write_lane(tasks_b, "lane-02", status="queued", source=SRC, sort_key=2.0)
reports3 = Reports()
nw.run_tick(now, tasks_b, scratch_dir(), {}, {}, report_fn=reports3)
check("closed a minute ago: no stall report yet", reports3.calls, [])

print("\n  a chain with something live is advancing, never stalled\n")

tasks_c = scratch_dir()
write_lane(tasks_c, "lane-01", status="finished", source=SRC, sort_key=1.0,
          updated_at=now - nw.DEFAULT_QUIET_S - 500)
write_lane(tasks_c, "lane-02", status="running", source=SRC, sort_key=2.0,
          pid=os.getpid())
write_lane(tasks_c, "lane-03", status="queued", source=SRC, sort_key=3.0)
reports4 = Reports()
nw.run_tick(now, tasks_c, scratch_dir(), {}, {}, report_fn=reports4)
check("a live member means no stall report", reports4.calls, [])

print("\n  a chain that finished cleanly is not a stall\n")

tasks_d = scratch_dir()
write_lane(tasks_d, "lane-01", status="finished", source=SRC, sort_key=1.0,
          updated_at=now - nw.DEFAULT_QUIET_S - 500)
write_lane(tasks_d, "lane-02", status="finished", source=SRC, sort_key=2.0,
          updated_at=now - nw.DEFAULT_QUIET_S - 400)
reports5 = Reports()
nw.run_tick(now, tasks_d, scratch_dir(), {}, {}, report_fn=reports5)
check("nothing queued behind the closed head: silent", reports5.calls, [])

print("\n  a chain that has not started yet (all queued) is not a stall\n")

tasks_e = scratch_dir()
write_lane(tasks_e, "lane-01", status="queued", source=SRC, sort_key=1.0)
write_lane(tasks_e, "lane-02", status="queued", source=SRC, sort_key=2.0)
reports6 = Reports()
nw.run_tick(now, tasks_e, scratch_dir(), {}, {}, report_fn=reports6)
check("nothing closed yet: silent", reports6.calls, [])

print("\n  non-chain sources are never grouped or reported on\n")

tasks_f = scratch_dir()
write_lane(tasks_f, "solo", status="finished", source="slack-watch",
          sort_key=1.0, updated_at=now - nw.DEFAULT_QUIET_S - 500)
reports7 = Reports()
nw.run_tick(now, tasks_f, scratch_dir(), {}, {}, report_fn=reports7)
check("a non-chain source produces no chain report", reports7.calls, [])

print("\n  a chain that resumes after being reported clears its memory\n")

tasks_g = scratch_dir()
write_lane(tasks_g, "lane-01", status="finished", source=SRC, sort_key=1.0,
          updated_at=now - nw.DEFAULT_QUIET_S - 100)
write_lane(tasks_g, "lane-02", status="queued", source=SRC, sort_key=2.0)
reports8 = Reports()
state_g = nw.run_tick(now, tasks_g, scratch_dir(), {}, {}, report_fn=reports8)
check("first tick past the window: reported once", len(reports8.calls), 1)

tasks_g2 = scratch_dir()
write_lane(tasks_g2, "lane-01", status="finished", source=SRC, sort_key=1.0,
          updated_at=now - nw.DEFAULT_QUIET_S - 100)
write_lane(tasks_g2, "lane-02", status="running", source=SRC, sort_key=2.0,
          pid=os.getpid())
reports9 = Reports()
state_g = nw.run_tick(now + 10, tasks_g2, scratch_dir(), state_g, {},
                      report_fn=reports9)
check("lane-02 picked up: silent while live", reports9.calls, [])

tasks_g3 = scratch_dir()
write_lane(tasks_g3, "lane-01", status="finished", source=SRC, sort_key=1.0,
          updated_at=now - nw.DEFAULT_QUIET_S - 100)
write_lane(tasks_g3, "lane-02", status="finished", source=SRC, sort_key=2.0,
          updated_at=now + 10)
write_lane(tasks_g3, "lane-03", status="queued", source=SRC, sort_key=3.0)
reports10 = Reports()
nw.run_tick(now + 20, tasks_g3, scratch_dir(), state_g, {}, report_fn=reports10)
check("chain advanced past lane-02, fresh head: no immediate re-report",
      reports10.calls, [])

print("\n  a malformed chain member does not end the tick\n")

tasks_h = scratch_dir()
with open(os.path.join(tasks_h, "broken.json"), "w") as f:
    f.write("{not valid json at all")
write_lane(tasks_h, "lane-01", status="finished", source=SRC, sort_key=1.0,
          updated_at=now - nw.DEFAULT_QUIET_S - 100)
write_lane(tasks_h, "lane-02", status="queued", source=SRC, sort_key=2.0)
reports11 = Reports()
try:
    nw.run_tick(now, tasks_h, scratch_dir(), {}, {}, report_fn=reports11)
    survived = True
except Exception:
    survived = False
check_true("the tick survives a truncated JSON file alongside a chain", survived)
check("the chain is still evaluated despite the broken sibling file",
      len(reports11.calls), 1)

print("\n  status_report surfaces a stalled chain without breaking on task labels\n")

state_report = nw.run_tick(now, tasks_a, scratch_dir(), {}, {})
text = nw.status_report({}, state_report)
check_true("the chain slug appears in status", "nightwatch75" in text)
check_true("marked stalled", "stalled" in text)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
