"""`notice_dismiss`: close means acknowledged (service-notice plan, task 3).

    python scripts/test_notices_dismiss.py
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def notice(nid: str, **kw) -> dict:
    base = {"id": nid, "severity": "outage", "title": "Down", "body": "",
            "starts": "2026-10-06T00:00:00Z", "ends": "2099-01-01T00:00:00Z"}
    base.update(kw)
    return base


class FakeServer:
    def __init__(self) -> None:
        self.acts: dict = {}

    def register_act(self, name, handler) -> None:
        self.acts[name] = handler


def main() -> int:
    print("\n\033[1mnotice_dismiss\033[0m\n")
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
    from vori.notices import acts, pen
    from vori.notices import check as chk
    from vori.state import runtime

    path = home / "local.json"
    path.write_text(json.dumps({"app_update": {"kept": True}}))
    runtime.reset()
    pen.reset_for_tests()
    runtime.get()

    server = FakeServer()
    acts.register(server)
    check("notice_dismiss" in server.acts, "the act is registered")
    dismiss = server.acts["notice_dismiss"]

    ok, why = dismiss({})
    check(ok is False and "no notice" in why, f"no id is refused in words ({why!r})")
    ok, why = dismiss({"id": "a"})
    check(ok is False and "not showing" in why,
          f"an id that is not on offer is refused, not stored ({why!r})")
    check(chk.record().get("dismissed", []) == [],
          "…and a refusal writes nothing")

    pen.note_result([notice("a"), notice("b")], "2026-10-06T12:00:00Z")
    ok, why = dismiss({"id": "a"})
    check(ok, f"dismissing a live notice is accepted ({why!r})")
    check(pen.view()["dismissed"] == ["a"], "…the slice mirrors it")
    check(chk.record()["dismissed"] == ["a"], "…local.json carries it")
    check(json.loads(path.read_text()).get("app_update") == {"kept": True},
          "…and a neighbour's key survived the write")

    # Persists across a restart, and while the notice is still live.
    runtime.reset()
    pen.reset_for_tests()
    runtime.get()
    pen.note_result([notice("a"), notice("b")], "2026-10-06T12:30:00Z")
    check(pen.view()["dismissed"] == ["a"],
          "after a restart the dismissed id is still dismissed, "
          "though the server still lists it")
    check(chk.dismissed_ids() == ["a"], "…read straight from local.json")

    # A fetch does not rewrite the dismissals.
    from vori.updates.check import Fetcher  # noqa: F401

    class F:
        def get(self, url, timeout_s, max_bytes=None, missing_ok=False):
            return json.dumps({"schema": 1, "notices": [notice("a"), notice("c")]})
    chk.run_check(fetcher=F())
    check(chk.dismissed_ids() == ["a"], "a fetch leaves the dismissals alone")
    check(pen.view()["dismissed"] == ["a"], "…on the slice too")

    # A new id shows again.
    shown = [n["id"] for n in pen.view()["items"] if n["id"] not in pen.view()["dismissed"]]
    check(shown == ["c"], "a new id is not dismissed, so it shows")

    # Idempotent.
    ok, _ = dismiss({"id": "a"})
    check(ok and chk.dismissed_ids() == ["a"], "dismissing twice stores it once")

    # The cap: the last 100 survive, the oldest are dropped.
    many = [notice(f"n{i}") for i in range(130)]
    pen.note_result(many, "2026-10-06T13:00:00Z")
    for i in range(130):
        dismiss({"id": f"n{i}"})
    ids = chk.dismissed_ids()
    check(len(ids) == 100 and ids[-1] == "n129" and "n29" not in ids
          and "n30" in ids, "capped at the last 100, oldest dropped")
    check(pen.view()["dismissed"] == ids, "…and the slice agrees")

    # A write that fails is refused in words and the slice is not touched.
    real = chk.write_record

    def boom(rec):
        raise OSError("disk full")
    chk.write_record = boom
    try:
        before = list(pen.view()["dismissed"])
        pen.note_result([notice("z")], "2026-10-06T14:00:00Z")
        ok, why = dismiss({"id": "z"})
    finally:
        chk.write_record = real
    check(ok is False and "disk full" in why
          and pen.view()["dismissed"] == before,
          "a failed write is refused in words and the slice still shows it")

    src = (pathlib.Path(__file__).resolve().parent.parent
           / "vori" / "session.py").read_text(encoding="utf-8")
    check("notices_acts.register(" in src,
          "vori/session.py wires the act beside update_dismiss")


if __name__ == "__main__":
    sys.exit(main())
