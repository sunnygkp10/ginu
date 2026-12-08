"""state/35 — the profile store: filtered intake, durable fields.

    python scripts/test_state_profile.py
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import profile, runtime  # noqa: E402
from vori.state.snapshot import Snapshotter  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def main() -> int:
    print("\n\033[1mthe profile store (state/35)\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        CFG.STATE_DIR = td
        runtime.reset()
        profile.reset_for_tests()
        rt = runtime.get()

        ok, why = profile.set_field("name", "Robin", learned="first run")
        check(ok and why == "name = Robin", "a plain fact lands")
        ok, _ = profile.set_field("timezone", "America/Denver",
                                  learned="first run")
        check(ok and len(profile.fields()) == 2, "fields accumulate")

        ok, _ = profile.set_field("name", "Example Developer")
        vals = {f["key"]: f["value"] for f in profile.fields()}
        check(ok and vals["name"] == "Example Developer"
              and len(profile.fields()) == 2,
              "setting an existing key replaces, never duplicates")

        # the R10 filter
        ok, why = profile.set_field("health", "has a bad back")
        check(not ok and "filtered" in why,
              "a health fact is refused with the reason")
        ok, why = profile.set_field("note", "salary is 50000")
        check(not ok, "finances are refused even under an innocent key")
        check(len(profile.fields()) == 2, "…and nothing filtered ever lands")

        ok, why = profile.delete_field("timezone")
        check(ok and len(profile.fields()) == 1, "delete forgets a field")
        ok, why = profile.delete_field("nonexistent")
        check(not ok, "deleting the absent fails honestly")

        # durability: snapshot, rebuild the runtime, re-seed
        snap = Snapshotter(rt, directory=td)
        time.sleep(0.7)
        snap.flush()
        snap.stop()
        usage = [{"session": "local", "started_ms": 1000,
                  "ended_ms": 61000, "turns": 2}]
        pathlib.Path(td, "usage.json").write_text(json.dumps(usage))
        runtime.reset()
        profile.reset_for_tests()
        check({f["key"] for f in profile.fields()} == {"name"},
              "a rebuilt runtime re-seeds profile from the snapshot")
        check(runtime.get().snapshot("profile")[0].get("usage") == usage,
              "the profile slice reads the local usage projection")

    CFG.STATE_STORE = False
    CFG.STATE_DIR = "~/.vori/state"
    runtime.reset()
    profile.reset_for_tests()
    n = 10
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
