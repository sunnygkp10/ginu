#!/usr/bin/env python3
"""The launch agent definition, checked as data — launchctl is never run.

What matters here is the contract of proposal §1's two decided calls: the
agent wakes named-only (--mute), it points at a real interpreter resolved at
enable-time, and it never relaunches itself after a crash.

Two modules, since T2.2 split them at the platform seam. `vori.autostart`
is the facade: the decision to auto-start and the *command* that gets
auto-started, which is the same question on every target.
`vori.platform.darwin.autostart` is launchd's answer to it — the plist,
the label, the paths. The assertions below are unchanged; each one now
asks whichever of the two actually owns the fact, which is the whole
point of the split.

Run:  .venv/bin/python scripts/test_autostart.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import autostart
from vori.platform.darwin import autostart as launchd

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  the launch agent, as data\n")

d = launchd.plist_dict(autostart.default_command())
check("wakes into named-only (call #1)", "--mute" in d["ProgramArguments"], True)
check("runs this interpreter, not PATH's",
      d["ProgramArguments"][0], sys.executable)
check("module entry, so the venv is enough",
      d["ProgramArguments"][1:3], ["-m", "vori"])
check("starts at login", d["RunAtLoad"], True)
check("a crash stays down — no relaunch loop", d["KeepAlive"], False)
check("label matches the plist filename",
      launchd.PLIST_PATH.endswith(f"{d['Label']}.plist"), True)
check("logs land in ~/.vori, not the void",
      d["StandardOutPath"], launchd.LOG_PATH)
check("the label is the Ginu one", d["Label"], "ai.ginu.autostart")
check("the pre-rename label is evicted at enable",
      sorted(os.path.basename(x) for x in launchd.LEGACY_PLIST_PATHS),
      ["dev.vori.autostart.plist"])
check("a workdir is honoured when given",
      launchd.plist_dict(autostart.default_command(),
                         "~/code/x")["WorkingDirectory"],
      os.path.expanduser("~/code/x"))
check("home is the default room",
      d["WorkingDirectory"], os.path.expanduser("~"))

print("\n  status without an agent\n")

# Point the implementation at a path that cannot exist, so this passes on a
# machine where the real agent IS installed. Patching the module rather than
# the built object is deliberate: the service is selected once per process,
# and an implementation that had captured the path at construction would go
# on answering about the real agent — which is exactly the bug this patch
# would then be hiding.
_real = launchd.PLIST_PATH
launchd.PLIST_PATH = "/nonexistent/no.plist"
check("uninstalled reads as off",
      autostart.status(), "auto-start: off (no launch agent installed)")
launchd.PLIST_PATH = _real

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
