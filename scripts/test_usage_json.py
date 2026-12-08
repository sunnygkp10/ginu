#!/usr/bin/env python3
"""Incremental session-log derivation of ``state/usage.json``.

Run:  python scripts/test_usage_json.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori.storage import paths, usage

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def line(at: str, session: str, who: str) -> str:
    return json.dumps({"at": at, "session": session, "who": who, "text": "x"}) + "\n"


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        logs = paths.logs() / "sessions"
        logs.mkdir(parents=True)

        # A missing day needs no special case; an empty one contributes no rows.
        (logs / "2026-09-15.jsonl").write_text("")
        first = logs / "2026-09-16.jsonl"
        second = logs / "2026-09-17.jsonl"
        first.write_text(
            line("2026-09-16T23:59:58Z", "across-midnight", "user")
            + line("2026-09-16T23:59:59Z", "across-midnight", "vori")
        )
        second.write_text(
            line("2026-09-17T00:00:02Z", "across-midnight", "user")
            + '{"at":"2026-09-17T00:00:03Z","session":"crashed"'
        )

        rows = usage.refresh()
        check("midnight-spanning lines collapse to one session", rows == [{
            "session": "across-midnight",
            "started_ms": 1789603198000,
            "ended_ms": 1789603202000,
            "turns": 2,
        }], str(rows))
        check("truncated final line is skipped",
              all(r["session"] != "crashed" for r in rows), str(rows))
        check("usage.json contains the returned projection",
              json.loads((paths.state() / "usage.json").read_text()) == rows)

        # Observable proof of the boundary: change already-accounted bytes in
        # place, without changing file length. A rescan would now count the
        # first assistant turn as a third user turn; an offset read cannot.
        old = first.read_text()
        changed = old.replace('"who": "vori"', '"who": "user"')
        check("the probe mutation preserves the accounted byte boundary",
              len(changed.encode()) == len(old.encode()))
        first.write_text(changed)
        rows_second_boot = usage.refresh()
        check("second boot does not reread accounted input",
              rows_second_boot[0]["turns"] == 2, str(rows_second_boot))

        with second.open("a") as f:
            f.write(line("2026-09-17T00:04:00Z", "later", "user"))
        rows_with_append = usage.refresh()
        check("a later append is read incrementally",
              any(r["session"] == "later" and r["turns"] == 1
                  for r in rows_with_append), str(rows_with_append))

        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
