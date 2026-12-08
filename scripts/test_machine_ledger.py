#!/usr/bin/env python3
"""The machine channel's durable half (A5, `machine-channel.md` §4.3).

`test_record_routing.py` pins which slice a recorded line lands in;
this pins the second, independent thing that happens to a machine-kind
line — a row on disk, one JSONL file per UTC day, same retention as
`sessions` (`test_session_log.py`'s own pattern). It is a parallel
consumer of the same event `Interface._record` sees, not downstream of
the in-memory slice, so this file also checks that trimming the slice
never touches what already reached disk.

Run:  python scripts/test_machine_ledger.py
"""
from __future__ import annotations

import atexit
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_TMP = tempfile.mkdtemp(prefix="vori-machine-ledger-")
os.environ["VORI_HOME"] = _TMP
atexit.register(shutil.rmtree, _TMP, True)

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}"
          + (f"\n        {detail}" if detail and not ok else ""))


from vori import ui  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.storage import logs, machine as machine_log, paths  # noqa: E402


def rows(day: datetime | None = None) -> list[dict]:
    return [json.loads(ln) for ln in logs.tail(machine_log.path_for(day), 10_000)]


def fresh() -> "ui.Interface":
    iface = ui.Interface(on_line=lambda t: None)
    iface.session_id = "20260908-103056"
    return iface


# ── the writer, directly ────────────────────────────────────────────────────
print("\n  the row\n")

ok = machine_log.record("notice", "✔ [convkinds] finished",
                        session="20260908-103056",
                        when=datetime(2026, 9, 8, 17, 25, 3, tzinfo=timezone.utc))
check("a row was written", ok)
row = rows(datetime(2026, 9, 8, tzinfo=timezone.utc))[0]
check("shape is exactly the five fields",
      set(row) == {"at", "session", "kind", "label", "text"}, str(sorted(row)))
check("at, in UTC", row["at"] == "2026-09-08T17:25:03Z", row["at"])
check("session, traceable", row["session"] == "20260908-103056")
check("kind, unchanged", row["kind"] == "notice")
check("label, pulled from the leading [tag]", row["label"] == "convkinds")
check("text, verbatim", row["text"] == "✔ [convkinds] finished")

check("a line with no [tag] gets an empty label",
      machine_log.record("tool", "  ├─ ran pytest", session="s") or True)
last = rows()[-1]
check("...empty, not missing", last["label"] == "", str(last))

check("blank text writes nothing", not machine_log.record("notice", "   "))

# ── N events, one row each ──────────────────────────────────────────────────
print("\n  N events, N rows\n")

day = datetime(2026, 9, 9, tzinfo=timezone.utc)
before = len(rows(day))
N = 12
for i in range(N):
    machine_log.record("notice", f"✔ [batch] item {i}", session="s", when=day)
got = rows(day)
check("one row per event", len(got) - before == N, str(len(got) - before))
check("in the order they happened",
      [r["text"] for r in got[before:]] == [f"✔ [batch] item {i}" for i in range(N)])

# ── the day boundary ─────────────────────────────────────────────────────────
print("\n  the UTC day boundary\n")

check("today's file, named by UTC day",
      machine_log.path_for() ==
      f"machine/{datetime.now(timezone.utc):%Y-%m-%d}.jsonl")

tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
check("a different day is a different file",
      machine_log.path_for(tomorrow) != machine_log.path_for())
machine_log.record("notice", "✔ [rollover] tomorrow's row", session="s", when=tomorrow)
check("...and it actually lands there",
      (paths.logs() / machine_log.path_for(tomorrow)).exists())

# ── retention: the day file is the unit the 90-day rule acts on ────────────
print("\n  retention\n")

aged = paths.logs() / machine_log.path_for(
    datetime.now(timezone.utc) - timedelta(days=120))
aged.parent.mkdir(parents=True, exist_ok=True)
aged.write_text('{"at":"2026-05-07T09:00:00Z","session":"","kind":"notice",'
                '"label":"","text":"old"}\n')
old_t = time.time() - 120 * 86400
os.utime(aged, (old_t, old_t))
removed = logs.janitor()
check("a day file past 90 days is dropped", aged.name in " ".join(removed), str(removed))
check("today's is kept", (paths.logs() / machine_log.path_for()).exists())

# ── wired at `Interface._record`, and gated ─────────────────────────────────
print("\n  through the interface\n")

iface = fresh()
mark = len(rows())
iface._record("notice", "✔ [ifacewrite] finished")
wrote = rows()[mark:]
check("a machine-kind line reaches the ledger", len(wrote) == 1, str(wrote))
check("stamped with the interface's session id", wrote[0]["session"] == "20260908-103056")
check("...and it's still in the in-memory slice too — two independent readers",
      [e["kind"] for e in iface.machine.lines] == ["notice"])

mark = len(rows())
iface._record("you", "how far along is the auth refactor?")
check("a conversation-kind line never reaches the ledger", len(rows()) == mark)

# B5 (§6.7): a `held` row's status has to reach DISK, because the resume
# report is composed from the ledger and not from the 300-line slice — a
# status that lived only in memory would be gone by the time the one thing
# that needs it reads it.
mark = len(rows())
iface.event(ui.KIND_HELD, "stopped at the rebase — main needs a human",
            ui.QUIET, status=ui.HELD_STOPPED)
wrote = rows()[mark:]
check("a held row carries its status onto disk",
      len(wrote) == 1 and wrote[0].get("status") == "stopped", str(wrote))
mark = len(rows())
iface._record("notice", "✔ [nostatus] finished")
check("...and a row without one has no status key at all",
      "status" not in rows()[mark:][0], str(rows()[mark:]))

mark = len(rows())
CFG.INCOGNITO = True
try:
    iface._record("tool", "  ├─ ran pytest incognito")
finally:
    CFG.INCOGNITO = False
check("incognito writes nothing", len(rows()) == mark, str(rows()[mark:]))
check("...but the slice still saw it — incognito is a disk gate, not a panel one",
      any(t == "  ├─ ran pytest incognito" for _, t in
          [(e["kind"], e["text"]) for e in iface.machine.lines]))

# The two consumers are independent: trimming the bounded slice must never
# reach back and touch what already landed on disk.
print("\n  the slice and the ledger don't share a fate\n")

iface = fresh()
before = len(rows())
for i in range(320):
    iface._record("tool", f"line {i}")
check("the slice is bounded at 300", len(iface.machine.lines) == 300)
check("...but every one of the 320 events still reached disk",
      len(rows()) - before == 320, str(len(rows()) - before))

failed = _results.count(False)
print(f"\n  {len(_results) - failed}/{len(_results)} pass"
      + (f"  —  {failed} FAILED" if failed else ""))
sys.exit(1 if failed else 0)
