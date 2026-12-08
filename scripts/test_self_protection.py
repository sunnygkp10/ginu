#!/usr/bin/env python3
"""vori does not take its own installed app apart — the prompt says no, and
the permission gate refuses whatever the prompt fails to stop.

    python scripts/test_self_protection.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import permissions as P  # noqa: E402
from vori import prompts, workers  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


def main() -> int:
    print("\n\033[1mthe prompt clause\033[0m\n")
    check(prompts.SELF_PROTECTION in prompts.MODES,
          "the main prompt carries the clause")
    check("off limits" in prompts.MODES and "FSL-1.1-ALv2" in prompts.MODES
          and "source checkout" in prompts.MODES,
          "...says off limits, names the licence, and carves out a source checkout")
    fake = type("W", (), {"rec": type("Rec", (), {"narrate": False})()})()
    check(prompts.SELF_PROTECTION in workers.Worker._compose_prompt(fake, "x"),
          "a worker prompt carries it too")

    print("\n\033[1mthe gate\033[0m\n")
    base = tempfile.mkdtemp()
    app = os.path.join(base, "vori.app", "Contents", "Resources")
    os.makedirs(os.path.join(app, "runtime", "lib", "site-packages", "vori"))
    other = os.path.join(base, "project")
    os.makedirs(other)
    real = P._install_roots
    P._install_roots = lambda: (app,)
    try:
        inst = f"{app}/runtime/lib/site-packages/vori/permissions.pyc"
        elsewhere = f"{other}/permissions.py"
        for cmd in (f"cat {inst}", f"python -m dis {inst}",
                    f"cp {inst} {other}/x", f"cp -r {app} /tmp/x",
                    f"python -c \"import marshal;open('{inst}','rb')\"",
                    f"strings {inst} | head", f"ls {app}/runtime"):
            check(P.self_install_refusal("Bash", {"command": cmd}, other)
                  is not None, f"refused: {cmd[:60]}")
        for cmd in (f"cat {elsewhere}", f"python -m dis {elsewhere}",
                    f"cp {elsewhere} {other}/x", "git status",
                    f"{app}/runtime/python/bin/python3 -m vori.taskctl list"):
            check(P.self_install_refusal("Bash", {"command": cmd}, other)
                  is None, f"allowed: {cmd[:60]}")
        check(P.self_install_refusal("Read", {"file_path": inst}, other),
              "Read of the install is refused")
        check(P.self_install_refusal("Read", {"file_path": elsewhere}, other)
              is None, "Read elsewhere is allowed")
    finally:
        P._install_roots = real

    print("\n\033[1mthe roots\033[0m\n")
    check(P._install_roots() == (),
          "a source checkout has no install root — dev work is never refused")

    print(f"\n  {'FAILED ' + str(len(FAILS)) if FAILS else 'all passed'}\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
