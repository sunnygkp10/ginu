#!/usr/bin/env python3
"""The first-run record — the one file that has to outlive a purge.

`~/.vori/first-run.json` answers two questions nothing else can: was the
agreement accepted, and against which text; and how far did the first run
get. Both have to survive a vault reset and both levels of `vori logs
purge`, and neither may be able to stop a session booting.

    python scripts/test_first_run_record.py
"""
from __future__ import annotations

import glob
import json
import os
import pathlib
import stat
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


LEGAL = {"terms": {"version": "1", "sha256": "a" * 64},
         "privacy": {"version": "1", "sha256": "b" * 64},
         "disclosure_version": "1"}


def _accepted(**over) -> "object":
    from vori.onboarding import record
    rec = record.FirstRunRecord()
    rec.agreement = {"version": "1", "sha256": "a" * 64,
                     "accepted_at": "2026-09-15T09:12:03Z",
                     "app_version": "0.1.0", "declined_at": None}
    for k, v in over.items():
        setattr(rec, k, v)
    return rec


def main() -> int:
    print("\n\033[1mthe first-run record\033[0m\n")
    from vori.onboarding import record

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        print("load and save")
        check(record.load() is None, "no file reads as None, never a raise")

        rec = _accepted()
        record.save(rec)
        p = record.path()
        check(os.path.exists(p), "save() writes the file")
        check(stat.S_IMODE(os.stat(p).st_mode) == 0o600,
              "…owner-only", oct(stat.S_IMODE(os.stat(p).st_mode)))
        back = record.load()
        check(back is not None and back.agreement == rec.agreement,
              "…and it round-trips")
        check(json.load(open(p)).get("schema") == record.SCHEMA,
              "the file declares its schema")

        print("\na corrupt file is moved aside, not fatal")
        with open(p, "w") as f:
            f.write('{"agreement": {"acce')       # a torn write
        check(record.load() is None, "a truncated file reads as None")
        aside = glob.glob(p + ".bad-*")
        check(len(aside) == 1, "…and is renamed out of the way", str(aside))
        check(not os.path.exists(p), "…leaving no file to trip over")
        check(record.load() is None, "…so the next load is a clean absence")

        # A second corruption must not overwrite the first one's evidence.
        record.save(_accepted())
        with open(p, "w") as f:
            f.write("[]")                          # valid JSON, wrong shape
        check(record.load() is None, "a JSON document of the wrong shape too")
        check(len(glob.glob(p + ".bad-*")) == 2,
              "…and the earlier bad file is kept beside it",
              str(glob.glob(p + ".bad-*")))

        print("\na record from an older or partial writer still loads")
        with open(p, "w") as f:
            json.dump({"schema": 1, "agreement": {"declined_at": "then"}}, f)
        rec = record.load()
        check(rec is not None, "the shell's decline-only marker loads")
        check(set(rec.steps) == set(record.STEPS)
              and all(v == "pending" for v in rec.steps.values()),
              "…with every step defaulted rather than missing", str(rec.steps))
        check(rec.scan_roots == [] and rec.imports == []
              and rec.pending_engine is None,
              "…and every other field at its default")
        with open(p, "w") as f:
            json.dump({"steps": {"prereqs": "done", "gone": "done",
                                 "engine": "nonsense"}}, f)
        rec = record.load()
        check(rec.steps == {"prereqs": "done", "engine": "pending",
                            "import": "pending", "finish": "pending"},
              "an unknown step name and an unknown state are both dropped",
              str(rec.steps))

        print("\ncurrent_step")
        check(record.current_step(None, LEGAL) == "gate",
              "no record at all → gate")
        check(record.current_step(record.FirstRunRecord(), LEGAL) == "gate",
              "a record with nothing accepted → gate")

        declined = record.FirstRunRecord()
        declined.agreement = {"version": "1", "declined_at": "then",
                              "accepted_at": None}
        check(record.current_step(declined, LEGAL) == "gate",
              "a declined record → gate again on the next launch (ON-6)")

        rec = _accepted()
        check(record.current_step(rec, LEGAL) == "prereqs",
              "accepted → the first unanswered step")

        stale_v = _accepted()
        stale_v.agreement["version"] = "0"
        check(record.current_step(stale_v, LEGAL) == "gate",
              "a version that is not the shipped one → gate (ON-4)")

        stale_h = _accepted()
        stale_h.agreement["sha256"] = "c" * 64
        check(record.current_step(stale_h, LEGAL) == "gate",
              "same version, different text → gate (§2.5)")

        # A re-acceptance must not rewind an upgrade user through
        # prerequisites, engine and import a second time.
        mid = _accepted()
        record.mark(mid, "prereqs", "done")
        mid.agreement["version"] = "0"
        check(record.current_step(mid, LEGAL) == "gate",
              "a changed agreement shows the gate to a part-way user")
        mid.agreement["version"] = "1"
        check(record.current_step(mid, LEGAL) == "engine",
              "…and re-accepting resumes where they were, never at the start")

        done = _accepted()
        for name in record.STEPS:
            record.mark(done, name, "done")
        check(record.current_step(done, LEGAL) == "",
              "every step answered → nothing to show")

        hid = _accepted()
        record.mark(hid, "prereqs", "done")
        record.mark(hid, "engine", "done")
        check(record.current_step(hid, LEGAL) == "finish",
              "the hidden import step is stepped over, still pending in the record")
        record.mark(hid, "finish", "done")
        check(record.settled(hid) and hid.steps["import"] == "pending",
              "…and the first run settles without it")

        # A build with no legal manifest cannot compare, and must not lock
        # out someone who has already accepted.
        check(record.current_step(_accepted(), {}) == "prereqs",
              "no shipped manifest → the record is trusted")

        print("\nmark and completed_at")
        rec = _accepted()
        record.mark(rec, "prereqs", "done")
        record.mark(rec, "engine", "skipped")
        record.mark(rec, "import", "skipped")
        check(rec.completed_at is None,
              "three of four answered is not complete", str(rec.steps))
        record.mark(rec, "finish", "done")
        check(rec.completed_at is not None, "the fourth stamps it")
        stamp = rec.completed_at
        record.mark(rec, "finish", "skipped")
        check(rec.completed_at == stamp,
              "changing a settled answer does not move when it ended")
        for bad, why in ((("nope", "done"), "an unknown step"),
                         (("finish", "pending"), "an unsettled state")):
            try:
                record.mark(rec, *bad)
                check(False, f"{why} is refused")
            except ValueError:
                check(True, f"{why} is refused")

        print("\nthe purge keeps it (ON-3, ON-33)")
        from vori import purge
        rows = [(path, cls) for path, _what, cls in purge.manifest()
                if "first-run.json" in path]
        check(len(rows) == 1, "the manifest has exactly one row for it", str(rows))
        check(rows and rows[0][1] == "keep", "…and its class is keep", str(rows))

        record.save(_accepted())
        purge.purge(everything=True)
        check(os.path.exists(record.path()),
              "the file survives purge --all, the nuclear option")
        check(record.load() is not None, "…and still loads afterwards")

        os.environ.pop("VORI_HOME", None)

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
