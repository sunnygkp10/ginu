#!/usr/bin/env python3
"""The dismiss store and the `update_dismiss` act (§4.4, FR-11).

The whole of FR-11 is one string comparison, and the test that matters is
that it is *exact*: dismissing 0.2.0 hides the chip for 0.2.0 and for
nothing else, so 0.2.1 raises it again without anybody having to remember
to clear anything. A "dismiss forever" or a "remind me in N days" would
both be ways for a security fix to go unseen, so neither exists and this
file is what keeps it that way.

The store half is machine-local: `~/.vori/local.json` under `app_update`,
sibling to `update_check` and `integration_status`. A dismissal is a fact
about this laptop's user having waved a version away, not a fact about
vori, so it never reaches the vault — and the write must not eat the
neighbours' keys.

    python scripts/test_updates_dismiss.py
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

from vori.state import runtime  # noqa: E402
from vori.storage import paths as storage_paths  # noqa: E402
from vori.updates import acts, check as chk, pen  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def manifest(latest: str) -> str:
    return json.dumps({
        "schema": 1,
        "channel": "stable",
        "latest": latest,
        "releases": [{
            "version": latest,
            "pub_date": "2026-09-22T09:14:03Z",
            "notes": "### Fixed\n\n- A thing.",
            "platforms": {
                chk.platform_key(): {
                    "min_os": "14.0",
                    "update": {"url": f"/releases/{latest}/vori.app.tar.gz",
                               "size": 812739481, "signature": "RWQ…"},
                },
            },
        }],
    })


class Canned:
    """The one seam to the network. Every version this test wants the
    service to be on is just a different string here."""

    def __init__(self, latest: str) -> None:
        self.latest = latest

    def get(self, url: str, timeout_s: int) -> str:
        return manifest(self.latest)


def chip_shows() -> bool:
    """The chip's rule, written once (§4.2): `available && latest !==
    dismissed`. The web layer renders exactly this; the test asserts on
    the same predicate so the two cannot drift silently."""
    s = pen.view()
    return bool(s.get("available")) and s.get("latest") != s.get("dismissed")


def main() -> int:
    print("\n\033[1mthe dismiss store and update_dismiss (§4.4, FR-11)\033[0m\n")

    with tempfile.TemporaryDirectory() as td:
        home = pathlib.Path(td) / "vori-home"
        home.mkdir()
        os.environ["VORI_HOME"] = str(home)
        try:
            _run()
        finally:
            os.environ.pop("VORI_HOME", None)

    n = 14
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


def _run() -> None:
    runtime.reset()
    pen.reset_for_tests()
    runtime.get()

    # A neighbour's key, written first: the dismissal write must be a
    # merge into `local.json`, not a replacement of it.
    path = pathlib.Path(str(storage_paths.local_json()))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"update_check": {"kept": True}}))

    class FakeServer:
        def __init__(self) -> None:
            self.acts: dict = {}

        def register_act(self, name, handler) -> None:
            self.acts[name] = handler

    server = FakeServer()
    acts.register(server)
    check("update_dismiss" in server.acts, "the act is registered")
    dismiss = server.acts["update_dismiss"]

    # ── nothing found yet: there is nothing to dismiss ────────────────
    ok, why = dismiss({"version": "0.2.0"})
    check(ok is False and "no update" in why,
          f"before any check, it refuses in words ({why!r})")

    # ── a check finds 0.2.0 ───────────────────────────────────────────
    # `current` comes from the build, so pin the comparison instead of
    # asserting against whatever version this tree happens to be on.
    real_current = chk._current_version
    chk._current_version = lambda: "0.1.0"
    try:
        chk.run_check(fetcher=Canned("0.2.0"))
        check(pen.view().get("latest") == "0.2.0", "the check finds 0.2.0")
        check(chip_shows(), "…and the chip shows")

        # ── the refusals ──────────────────────────────────────────────
        ok, why = dismiss({})
        check(ok is False and "no version" in why,
              f"a call with no version is refused ({why!r})")
        ok, why = dismiss({"version": "0.1.9"})
        check(ok is False and "0.2.0" in why,
              f"a version that is not the one on offer is refused ({why!r})")
        check(chip_shows(), "…and a refused dismissal changed nothing")

        # ── the dismissal itself ──────────────────────────────────────
        ok, why = dismiss({"version": "0.2.0"})
        check(ok, f"dismissing the version on offer is accepted ({why!r})")
        check(not chip_shows(), "…and the chip is gone")
        check(pen.view().get("available") is True,
              "…while `available` is untouched — About still says 0.2.0 "
              "exists, it is the indication that was waved away")

        rec = chk.record()
        check(rec.get("dismissed_version") == "0.2.0",
              "local.json carries dismissed_version")
        check(bool(rec.get("last_check_at")) and
              rec.get("last_seen_version") == "0.2.0",
              "…beside last_check_at and last_seen_version")
        on_disk = json.loads(path.read_text())
        check(on_disk.get("update_check") == {"kept": True},
              "…and the neighbour's key survived the write")

        # ── a re-check of the same version stays dismissed ────────────
        chk.run_check(fetcher=Canned("0.2.0"))
        check(not chip_shows(),
              "a second check of the same version does not re-raise it")

        # ── 0.2.1 is a different string ───────────────────────────────
        chk.run_check(fetcher=Canned("0.2.1"))
        check(chip_shows(),
              "0.2.1 raises the chip again — no clearing step, no timer")
    finally:
        chk._current_version = real_current

    pen.reset_for_tests()
    runtime.reset()
    CFG.STATE_STORE = False


if __name__ == "__main__":
    sys.exit(main())
