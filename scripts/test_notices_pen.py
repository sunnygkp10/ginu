"""The `notices` slice's one pen (service-notice plan, task 3).

    python scripts/test_notices_pen.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

FAILS: list[str] = []
NOW = datetime(2026, 10, 6, 12, 0, 0, tzinfo=timezone.utc)


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def notice(**kw) -> dict:
    base = {"id": "relay-load", "severity": "warning", "title": "Slow",
            "body": "Desktop is fine.", "starts": "2026-10-06T00:00:00Z",
            # far out, so the live notice never expires under the real clock
            "ends": "2099-01-01T00:00:00Z"}
    base.update(kw)
    return base


def main() -> int:
    print("\n\033[1mthe notices pen\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        home = pathlib.Path(td) / "vori-home"
        home.mkdir()
        os.environ["VORI_HOME"] = str(home)
        try:
            _run(home)
        finally:
            os.environ.pop("VORI_HOME", None)
    CFG.STATE_STORE = False
    print(f"\n  {len(FAILS)} FAILED\n" if FAILS else "\n  all passed\n")
    return 1 if FAILS else 0


def _run(home: pathlib.Path) -> None:
    from vori.notices import check as chk
    from vori.notices import pen
    from vori.state import runtime
    from vori.state.bus import MILESTONE

    runtime.reset()
    pen.reset_for_tests()

    # The cache is on disk from a previous run; the slice seeds from it.
    chk.write_record({"list": [notice(), notice(id="gone",
                                                ends="2026-10-06T01:00:00Z")],
                      "dismissed": ["old-one"],
                      "checked_at": "2026-10-06T11:00:00Z"})
    rt = runtime.get()
    events: list = []
    sub = rt.bus.subscribe("t", {MILESTONE}, events.append)
    check(rt._claimed.get("notices") is None, "importing the pen claims nothing")

    pen.note_result([notice(id="a")], "2026-10-06T12:30:00Z")
    sub.drain()
    check(rt._claimed.get("notices") == "notices", "the first write claims the slice, once")
    v = pen.view()
    check([x["id"] for x in v["items"]] == ["a"], "…and the write lands")
    check(v["dismissed"] == ["old-one"],
          "…the dismissed ids are seeded from local.json")
    check(v["checked_at"] == "2026-10-06T12:30:00Z", "…with when it was checked")
    check(any(e.slice == "notices" for e in events),
          "…and publishes a milestone on the notices slice")

    raised = ""
    try:
        rt.claim("notices", by="somebody-else")
    except RuntimeError as e:
        raised = str(e)
    check("already claimed" in raised, "a second claim on the pen raises")

    # A runtime rebuilt re-claims and re-seeds — from the cache, with the
    # expired entry dropped.
    runtime.reset()
    pen.reset_for_tests()
    runtime.get()
    pen.note_dismissed(["old-one", "x"])
    v = pen.view()
    check([x["id"] for x in v["items"]] == ["relay-load"],
          "a fresh runtime seeds from the cache, and an expired entry is not shown")
    check(v["dismissed"] == ["old-one", "x"], "note_dismissed mirrors the ids")

    # The slice is in the schema and the phone is sent it promptly.
    from vori.remote import priority
    from vori.state import schema
    check(runtime.get().snapshot("notices")[0] is not None and
          schema.NoticesSlice is not None, "the slice is registered")
    check("notices" in priority.TIER1_SLICES,
          "the phone gets the slice at tier 1, beside attention")


if __name__ == "__main__":
    sys.exit(main())
