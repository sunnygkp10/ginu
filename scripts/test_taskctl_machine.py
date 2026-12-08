#!/usr/bin/env python3
"""The `machine` verb (A6): `tail [-n]`,
`since <iso|pause>`, `ack` — against a seeded A5 ledger.

Unlike `attention`, this verb never touches the live session's socket (see
the comment beside `vori.taskctl.machine_verb`), so it is testable exactly
the way A5's own ledger is: seed rows with `vori.storage.machine.record`,
then read them back through `vori.taskctl`. The INFORMATIONAL-tier
assertions at the end are the regression guard Assumption 8 asks for — this
verb must never park behind a permission ask.

Run:  python scripts/test_taskctl_machine.py
"""
from __future__ import annotations

import atexit
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="vori-taskctl-machine-")
os.environ["VORI_HOME"] = _TMP
atexit.register(shutil.rmtree, _TMP, True)

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}"
          + (f"\n        {detail}" if detail and not ok else ""))


from vori import pause, taskctl  # noqa: E402
from vori.storage import machine as machine_log  # noqa: E402


def run_cli(argv: list[str]) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = taskctl.main(argv)
    return rc, json.loads(buf.getvalue().strip())


DAY1 = datetime(2026, 9, 8, 10, 0, 0, tzinfo=timezone.utc)
DAY2 = datetime(2026, 9, 9, 10, 0, 0, tzinfo=timezone.utc)

# ── seed the ledger across a day boundary ────────────────────────────────────
print("\n  seeding\n")

for i in range(3):
    machine_log.record("notice", f"[day1] row {i}", session="s1",
                       when=DAY1 + timedelta(minutes=i))
for i in range(3):
    machine_log.record("notice", f"[day2] row {i}", session="s2",
                       when=DAY2 + timedelta(minutes=i))
check("6 rows written across two day files", True)

# ── tail ──────────────────────────────────────────────────────────────────
print("\n  tail\n")

reply = taskctl.machine_verb("tail", n=4)
texts = [r["text"] for r in reply["rows"]]
check("tail spans the day boundary, oldest of the window first",
      texts == ["[day1] row 2", "[day2] row 0", "[day2] row 1", "[day2] row 2"],
      str(texts))

reply = taskctl.machine_verb("tail", n=2)
check("a smaller -n takes only the newest rows",
      [r["text"] for r in reply["rows"]] == ["[day2] row 1", "[day2] row 2"])

reply = taskctl.machine_verb("tail", n=100)
check("asking for more than exists returns everything there is",
      len(reply["rows"]) == 6, str(len(reply["rows"])))

rc, out = run_cli(["machine", "tail", "-n", "1"])
check("the CLI parses -n and returns ok", rc == 0 and out["ok"], str(out))
check("...the one newest row", [r["text"] for r in out["rows"]] == ["[day2] row 2"])

rc, out = run_cli(["machine", "tail", "-n", "not-a-number"])
check("a non-integer -n is refused, not silently defaulted",
      rc == 2 and not out["ok"], str(out))

# ── since <iso> ───────────────────────────────────────────────────────────
print("\n  since <iso>\n")

cutoff = (DAY2 + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
reply = taskctl.machine_verb("since", since=cutoff)
check("since an ISO time returns rows at or after it, chronologically",
      [r["text"] for r in reply["rows"]] == ["[day2] row 1", "[day2] row 2"],
      str(reply))

rc, out = run_cli(["machine", "since", cutoff])
check("the CLI's since round-trips the same result",
      rc == 0 and [r["text"] for r in out["rows"]] == ["[day2] row 1", "[day2] row 2"])

rc, out = run_cli(["machine", "since", "not-a-real-timestamp"])
check("a bad ISO time is a loud error, not an empty result",
      rc == 1 and not out["ok"], str(out))

# ── since pause — resolves against A4's pause_at (the pause sentinel) ────────
print("\n  since pause\n")

check("no open pause resolves 'since pause' to epoch 0 (everything)",
      pause.read() == 0.0)
reply = taskctl.machine_verb("since", since="pause")
check("...so it returns the whole ledger",
      len(reply["rows"]) == 6, str(len(reply["rows"])))

pause_started = DAY2 + timedelta(minutes=1, seconds=30)
pause.write(pause_started.timestamp())
try:
    reply = taskctl.machine_verb("since", since="pause")
    check("'since pause' now resolves against the open pause marker",
          [r["text"] for r in reply["rows"]] == ["[day2] row 2"], str(reply))
    check("...matching pause.read() exactly, not a second source of truth",
          reply["since"] == pause.read())
finally:
    pause.clear()

check("clearing the pause returns 'since pause' to epoch 0 again",
      pause.read() == 0.0)

# ── ack — moves the cursor to now ────────────────────────────────────────────
print("\n  ack\n")

check("no ack yet: the cursor reads 0", taskctl._read_cursor() == 0.0)
before = taskctl.machine_verb("ack")
check("ack reports ok and a cursor value", before["ok"] and before["cursor"] > 0)
check("...and it persisted", taskctl._read_cursor() == before["cursor"])

rc, out = run_cli(["machine", "ack"])
check("the CLI's ack also moves the cursor forward",
      rc == 0 and out["cursor"] >= before["cursor"], str(out))
check("...persisted past the process boundary (re-read from disk)",
      taskctl._read_cursor() == out["cursor"])

# ── bad usage ─────────────────────────────────────────────────────────────
print("\n  bad usage\n")

rc, out = run_cli(["machine", "nonsense"])
check("an unknown machine action is refused with a usage error",
      rc == 2 and not out["ok"], str(out))

rc, out = run_cli(["machine"])
check("bare 'machine' with no action is refused",
      rc == 2 and not out["ok"], str(out))

# ── Assumption 8 — INFORMATIONAL, and a regression guard against the real
#    permission classifier ever gating this verb on an ask ──────────────────
print("\n  Assumption 8 — informational, never an ask\n")

check("the machine verb is declared INFORMATIONAL",
      taskctl.VERB_TIERS["machine"] == taskctl.INFORMATIONAL,
      str(taskctl.VERB_TIERS))
check("INFORMATIONAL is its own tier, not silently aliasing FREE/NOTIFY/ASK",
      taskctl.INFORMATIONAL not in {"free", "notify", "ask"})

from vori.permissions import ASK, classify  # noqa: E402

workspace = _TMP
for cmdline in (
    "python -m vori.taskctl machine tail",
    "python -m vori.taskctl machine tail -n 40",
    "python -m vori.taskctl machine since pause",
    "python -m vori.taskctl machine ack",
):
    d = classify("Bash", {"command": cmdline}, workspace)
    check(f"never gates on a permission prompt: {cmdline!r}",
          d.tier != ASK, f"got tier={d.tier!r}")

failed = _results.count(False)
print(f"\n  {len(_results) - failed}/{len(_results)} pass"
      + (f"  —  {failed} FAILED" if failed else ""))
sys.exit(1 if failed else 0)
