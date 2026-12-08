#!/usr/bin/env python3
"""`update_fetch` — the consent boundary (§4.5, FR-8).

This is the verb where pretending means installing software on somebody's
machine, so every refusal is tested for being *stated*, not merely for
happening. A silent no and a silent yes are the same bug from the far side
of the screen.

It is also tested for what it does **not** do: no download, no `stage`
write, no network. On a yes it returns the event name and the version, and
that is the whole of it — the shell fetches, the plugin verifies.

    python scripts/test_updates_fetch.py
"""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime  # noqa: E402
from vori.updates import acts, pen  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class FakeServer:
    def __init__(self) -> None:
        self.acts: dict = {}

    def register_act(self, name, handler) -> None:
        self.acts[name] = handler


def found(latest: str = "0.2.0", available: bool = True) -> None:
    pen.note_result(latest=latest, available=available,
                    checked_at="2026-09-22T09:31:00Z")


def main() -> int:
    print("\n\033[1mupdate_fetch — the consent boundary (§4.5, FR-8)\033[0m\n")
    runtime.reset()
    pen.reset_for_tests()
    runtime.get()

    server = FakeServer()
    acts.register(server)
    check("update_fetch" in server.acts, "the act is registered")
    fetch = server.acts["update_fetch"]
    stage = server.acts["update_stage"]

    # ── nothing checked yet ───────────────────────────────────────────
    ok, why, *_ = fetch({"version": "0.2.0"})
    check(ok is False and "check for one first" in why,
          f"with no manifest ever read, it refuses ({why!r})")
    ok, why, *_ = fetch({})
    check(ok is False and "no version" in why,
          f"a call with no version is refused ({why!r})")

    # ── an update is found ────────────────────────────────────────────
    found("0.2.0")
    ok, why, *_ = fetch({"version": "0.1.9"})
    check(ok is False and "0.2.0" in why,
          f"a version that is not the one on offer is refused, naming the "
          f"one that is ({why!r})")

    ok, why, *rest = fetch({"version": "0.2.0"})
    check(ok, f"the version on offer is accepted ({why!r})")
    check(bool(rest) and rest[0].get("event") == "vori://update-fetch"
          and rest[0].get("version") == "0.2.0",
          "…and answers with the event the shell acts on, carrying the "
          "version")
    check(pen.view().get("stage") == "idle",
          "…while `stage` is untouched — the act consents, the shell "
          "fetches, and a browser tab that heard nothing must not sit on "
          "a download that is not happening")

    # ── a latest that is not an update here ───────────────────────────
    found("0.2.0", available=False)
    ok, why, *_ = fetch({"version": "0.2.0"})
    check(ok is False and "not an update this machine can install" in why,
          f"a latest with no artefact for this machine is refused ({why!r})")

    # ── the stage gate ────────────────────────────────────────────────
    found("0.2.0")
    for st, word in (("fetching", "already downloading"),
                     ("ready", "when you restart"),
                     ("failed", "failed")):
        pen.note_stage(st, "bad signature" if st == "failed" else None)
        ok, why, *_ = fetch({"version": "0.2.0"})
        check(ok is False and word in why,
              f"stage {st!r} refuses in words ({why!r})")

    # ── update_stage, the shell's answer coming back ──────────────────
    pen.note_stage("idle")
    ok, why = stage({"stage": "sideways"})
    check(ok is False and "not one of" in why,
          f"an unknown stage is refused, never written ({why!r})")
    check(pen.view().get("stage") == "idle", "…and the slice did not move")

    stage({"stage": "fetching"})
    check(pen.view().get("stage") == "fetching", "the shell can say fetching")
    stage({"stage": "failed"})
    check(pen.view().get("stage_error") == "the download could not be verified",
          "a failure with no reason still becomes words — §8's refusal is "
          "never a silent stall")
    stage({"stage": "failed", "error": "the signature did not verify"})
    check(pen.view().get("stage_error") == "the signature did not verify",
          "…and a reason the shell gave is kept as it was given")
    stage({"stage": "ready"})
    check(pen.view().get("stage") == "ready"
          and pen.view().get("stage_error") is None,
          "reaching ready clears the last failure's sentence")
    # the shell's reconcile on relaunch: nothing staged there, so a stale
    # `ready` (or a stale failure) must be reset by an `idle` from the shell
    ok, _ = stage({"stage": "idle"})
    check(ok and pen.view().get("stage") == "idle"
          and pen.view().get("stage_error") is None,
          "the shell can reset a stale ready to idle, clearing any error")

    pen.reset_for_tests()
    runtime.reset()
    CFG.STATE_STORE = False
    n = 18
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
