#!/usr/bin/env python3
"""Permission modes T20: the upgrade, said once (design §9).

  - a pre-upgrade permissions.toml granting `push` and `publish` loads with
    both inert (still in the file) and the first start says one line:
    "Pushes and publishing now always ask; those two exceptions no longer
    apply." — and never again;
  - a serious class that appears later gets its own line, once;
  - nothing serious granted: nothing said, nothing written;
  - VORI_PERMISSION_MODE=bypassPermissions is read as full_auto, and the
    log says the old spelling was mapped; so is an old mode file.

    python scripts/test_permission_migration.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import permissions as P  # noqa: E402
from vori.config import CFG  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'ok' if ok else 'FAIL'}  {label}")
    if not ok:
        FAILS.append(label)


def notices(td: str) -> None:
    print("\n  serious grants from before the upgrade (§9.2)\n")
    toml = os.path.join(td, "permissions.toml")
    with open(toml, "w") as fh:
        fh.write('grants = ["commit", "push", "publish"]\n')
    g = P.Grants(path=toml)
    check(g.inert() == ["push", "publish"] and not g.allows("push")
          and not g.allows("publish") and g.allows("commit"),
          "push and publish load inert; commit still applies")
    line = P.migration_notice(g)
    check(line == "Pushes and publishing now always ask; those two "
                  "exceptions no longer apply.",
          f"the first start says the design's line: {line!r}")
    check(P.migration_notice(g) == "", "the second start says nothing")
    check('"push"' in open(toml).read(), "the grant is ignored, not deleted")
    with open(toml, "w") as fh:
        fh.write('grants = ["push", "publish", "sudo"]\n')
    line = P.migration_notice(g)
    check(line == "Sudo now always asks; that exception no longer applies.",
          f"a serious class added later gets its own line, once: {line!r}")
    check(P.migration_notice(g) == "", "...and only once")

    clean = os.path.join(td, "clean")
    os.makedirs(clean)
    marker = os.path.join(clean, "m.json")
    g2 = P.Grants(path=os.path.join(clean, "permissions.toml"))
    check(P.migration_notice(g2, marker=marker) == ""
          and not os.path.exists(marker),
          "nothing serious granted: nothing said, nothing written")
    with open(g2.path, "w") as fh:
        fh.write('grants = ["push", "delete", "history"]\n')
    check(P.migration_notice(g2, marker=marker) ==
          "Pushes, deletes outside the project and history rewrites now "
          "always ask; those exceptions no longer apply.",
          "three are named in one line")


def aliases(td: str) -> None:
    print("\n  old mode spellings (§9.1)\n")
    os.environ["VORI_PERMISSION_MODE"] = "bypassPermissions"
    try:
        check(P.current_mode() == P.FULL_AUTO,
              "VORI_PERMISSION_MODE=bypassPermissions is full_auto")
        note = P.alias_notice()
        check("VORI_PERMISSION_MODE=bypassPermissions" in note
              and "full_auto" in note, f"...and the log says so: {note!r}")
        os.environ["VORI_PERMISSION_MODE"] = "full_auto"
        check(P.alias_notice() == "", "a Ginu id needs no notice")
    finally:
        os.environ.pop("VORI_PERMISSION_MODE", None)
    with open(CFG.PERMISSION_MODE_PATH, "w") as fh:
        json.dump({"mode": "acceptEdits"}, fh)
    P._mode_cache.clear()
    check(P.current_mode() == P.EDIT and "acceptEdits" in P.alias_notice(),
          "an old mode file reads acceptEdits as edit, and says so")
    P.set_mode(P.ASK_MODE)
    check(P.alias_notice() == "", "once rewritten, nothing to say")


def session(td: str) -> None:
    print("\n  the session says it at start, once\n")
    from vori.session import VoiceSession
    toml = os.path.join(td, "s-permissions.toml")
    with open(toml, "w") as fh:
        fh.write('grants = ["push", "publish"]\n')
    pushed: list = []

    def make():
        s = VoiceSession.__new__(VoiceSession)
        s._grants = P.Grants(path=toml)
        s._log = lambda line: None
        s._outbound = type("O", (), {"push": lambda self, text, **k:
                                     pushed.append(text)})()
        return s
    make()._permission_migration_notice()
    check(pushed == ["Pushes and publishing now always ask; those two "
                     "exceptions no longer apply."],
          "the first session queues the line to be said")
    make()._permission_migration_notice()
    check(len(pushed) == 1, "the next session says nothing")


def main() -> int:
    os.environ.pop("VORI_PERMISSION_MODE", None)
    old = CFG.PERMISSION_MODE_PATH
    with tempfile.TemporaryDirectory() as td:
        CFG.PERMISSION_MODE_PATH = os.path.join(td, "permission-mode.json")
        P._mode_cache.clear()
        try:
            notices(td)
            aliases(td)
            os.remove(os.path.join(td, "permission-migration.json"))
            session(td)
        finally:
            CFG.PERMISSION_MODE_PATH = old
            P._mode_cache.clear()
    print(f"\n{'all passed' if not FAILS else f'{len(FAILS)} FAILED'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
