#!/usr/bin/env python3
"""The real capability detector (tool-readiness brief §8 task 2), on fakes.

Pinned: the fresh-machine steps 1-2 (§7) for all four platform keys with
every detect failing; a hung probe returns absent inside its timeout; a
present tool is ready; every subprocess carries winproc.creationflags();
PATH is refreshed before probing; mcp-present reads user scope.

Run:  python scripts/test_capability_detect.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import capability as cap  # noqa: E402
from vori import winproc  # noqa: E402
from vori.onboarding import capabilities as caps  # noqa: E402
from vori.onboarding import capability_detect as cd  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name, ok, detail=""):
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}" + (f"  — {detail}" if detail and not ok else ""))


def det(**kw):
    base = dict(bundle="/B", which=lambda n: None, exists=lambda p: False, glob=lambda p: [],
                run=lambda a, t: (-1, ""), user_mcp=lambda: {},
                cli_installed=lambda i: False, refresh=None)
    base.update(kw)
    return cd.RealDetector(**base)


m = caps.default()

# 1-2. all-absent detector, every capability, every platform key
for plat in caps.PLATFORMS:
    bad = []
    for c in m.capabilities:
        r = m.evaluate(c.id, det(), plat)
        if not (isinstance(r, cap.Absent) and r.reason):
            bad.append(c.id)
    check(f"all absent on {plat}: every capability is Absent with a reason", not bad, str(bad))

# everything present -> every tool with a real (non not-here) detect is Ready
for plat in caps.PLATFORMS:
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = os.environ["LOCALAPPDATA"] = "/pw"
    d = det(which=lambda n: "/x/" + n, exists=lambda p: True, glob=lambda p: [p],
            run=lambda a, t: (0, "version 9.9.1"),
            user_mcp=lambda: {"playwright": {}, "chrome-devtools": {}},
            cli_installed=lambda i: True)
    bad, n = [], 0
    for t in m.tools:
        probes = t.detect_for(plat)
        if not probes or t.not_here(plat):
            continue
        n += 1
        if not isinstance(m.evaluate_tool(t.id, d, plat), caps.Ready):
            bad.append(t.id)
    check(f"present tools evaluate Ready on {plat} ({n} tools)", n > 0 and not bad, str(bad))

# per-kind
check("which: all names must resolve",
      det(which=lambda n: "/x" if n == "a" else None)("t", caps.Probe("which", names=("a", "b"))) is False
      and det(which=lambda n: "/x")("t", caps.Probe("which", names=("a", "b"))) is True)
check("path: any one existing wins",
      det(exists=lambda p: p == "/B/r/tmux")("t", caps.Probe("path", paths=("/nope", "{bundle}/r/tmux"))))
check("path: no bundle -> placeholder path skipped, not rooted",
      det(bundle="", exists=lambda p: True)("t", caps.Probe("path", paths=("{bundle}/r",))) is False)
os.environ.pop("CAPTEST_UNSET", None)
check("path: unset ${VAR} skipped",
      det(exists=lambda p: True)("t", caps.Probe("path", paths=("${CAPTEST_UNSET}/x",))) is False)
check("path: ~ expands",
      det(exists=lambda p: p == os.path.expanduser("~/z"))("t", caps.Probe("path", paths=("~/z",))))
git = caps.Probe("cmd", argv=("git", "--version"), timeout_s=5.0,
                 version_regex=r"(\d+)\.(\d+)(?:\.\S+)?", min_version="2.30")
check("cmd: new enough git is present", det(run=lambda a, t: (0, "git version 2.45.1"))("git", git))
check("cmd: old git is absent", det(run=lambda a, t: (0, "git version 2.29.0"))("git", git) is False)
check("cmd: nonzero exit is absent", det(run=lambda a, t: (1, "git version 2.45.1"))("git", git) is False)
check("cmd: unparseable output is absent", det(run=lambda a, t: (0, "hello"))("git", git) is False)
seen = []
det(run=lambda a, t: (seen.append(t) or (0, "")))("t", caps.Probe("cmd", argv=("x",)))
check("cmd: a probe with no timeout still gets one", seen == [cd.DEFAULT_TIMEOUT_S])
check("mcp-present reads user scope",
      det(user_mcp=lambda: {"playwright": {}})("p", caps.Probe("mcp-present", server_name="playwright"))
      and not det()("p", caps.Probe("mcp-present", server_name="playwright")))
check("cli defers to the cli seam", det(cli_installed=lambda i: i == "claude")("c", caps.Probe("cli", cli_id="claude")))
check("not-here is absent", det()("t", caps.Probe("not-here", reason="r")) is False)

# refresh before probing
order = []
cd.RealDetector(refresh=lambda: order.append("refresh"), which=lambda n: order.append("which"),
                bundle="")("t", caps.Probe("which", names=("a",)))
check("PATH refreshed before the first probe", order[:2] == ["refresh", "which"], str(order))
def boom():
    raise RuntimeError("registry")
check("a failing refresh does not stop detection",
      cd.RealDetector(refresh=boom, which=lambda n: "/x", bundle="")("t", caps.Probe("which", names=("a",))))

# real subprocess behaviour (a harmless local python child, not machine state)
t0 = time.monotonic()
code, out = cd._run_cmd((sys.executable, "-c", "import time; time.sleep(30)"), 0.5)
el = time.monotonic() - t0
check("hung probe returns absent inside its timeout", code != 0 and el < 0.5 + cd._REAP_S + 1.0, f"{el:.2f}s")
check("hung probe via detector is absent",
      cd.RealDetector(refresh=None, bundle="")("t", caps.Probe(
          "cmd", argv=(sys.executable, "-c", "import time; time.sleep(30)"), timeout_s=0.5)) is False)
code, out = cd._run_cmd((sys.executable, "-c", "print('hi')"), 10)
check("a present tool runs and reports", code == 0 and out.strip() == "hi")
check("a missing binary is absent, not an exception", cd._run_cmd(("/no/such/bin",), 1)[0] != 0)

# creationflags on every subprocess
flags = []
real = subprocess.Popen
class Spy(real):
    def __init__(self, *a, **k):
        flags.append(k.get("creationflags", "MISSING"))
        super().__init__(*a, **k)
subprocess.Popen = Spy
try:
    cd._run_cmd((sys.executable, "-c", "pass"), 10)
finally:
    subprocess.Popen = real
check("Popen is given winproc.creationflags()", flags == [winproc.creationflags()], str(flags))
_real_platform = sys.platform
check("flag is CREATE_NO_WINDOW on win32", (lambda: (setattr(sys, "platform", "win32"),
      winproc.creationflags())[1])() == winproc.CREATE_NO_WINDOW)
# restore what it was (os.uname() does not exist on Windows, and guessing
# "darwin"/"linux" from it made the Windows runner crash here)
sys.platform = _real_platform

# globbed path probes + the browse capability on real layouts (fake listing)
import fnmatch
import glob as _g

def listing(*entries):
    return lambda pat: [e for e in entries if fnmatch.fnmatchcase(e, pat)]

HOME = os.path.expanduser("~")
CACHE = HOME + "/Library/Caches/ms-playwright"
os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
check("path: a glob matches any revision",
      det(glob=listing("/pw/chromium-9999"))("t", caps.Probe("path", paths=("/pw/chromium-*",))) is True)
check("path: a glob with no match is absent",
      det(glob=listing("/pw/ffmpeg-1011"))("t", caps.Probe("path", paths=("/pw/chromium-*",))) is False)
check("path: a glob is not sent through exists()",
      det(exists=lambda p: True)("t", caps.Probe("path", paths=("/pw/chromium-*",))) is False)
check("path: ~ expands inside a glob",
      det(glob=listing(CACHE + "/chromium-1"))("t", caps.Probe("path", paths=("~/Library/Caches/ms-playwright/chromium-*",))))
os.environ["CAPTEST_BR"] = "/we[ird]"
check("path: a substituted value is glob-escaped",
      det(glob=lambda pat: [pat] if pat == _g.escape("/we[ird]") + "/c-*" else [])(
          "t", caps.Probe("path", paths=("${CAPTEST_BR}/c-*",))) is True)
os.environ.pop("CAPTEST_BR")
real_dir = os.path.join(os.environ.get("TMPDIR", "/tmp"), "captest-pw")
os.makedirs(real_dir + "/chromium_headless_shell-77", exist_ok=True)
check("path: the real glob finds a real dir",
      cd.RealDetector(refresh=None, bundle="")("t", caps.Probe("path", paths=(real_dir + "/chromium_headless_shell-*",))) is True)

THIS_MAC = [CACHE + "/" + n for n in ("chromium_headless_shell-1234", "ffmpeg-1011",
                                       "mcp-chrome-23c0cb9", "mcp-chrome-4acdb18")]
playwright_mcp = {"playwright": {}}
base = dict(which=lambda n: "/x/" + n, user_mcp=lambda: playwright_mcp,
            run=lambda a, t: (0, "v9.9.9"))
r = m.evaluate("browse", det(glob=listing(*THIS_MAC), exists=lambda p: False, **base), "darwin")
check("this Mac (headless shell r1234, no Chrome probe hit): chromium tool is Ready",
      isinstance(m.evaluate_tool("chromium", det(glob=listing(*THIS_MAC)), "darwin"), caps.Ready))
check("this Mac: browse is Ready", isinstance(r, caps.Ready) and "chromium" in r.tools, repr(r))
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
r = m.evaluate("browse", det(glob=listing(), exists=lambda p: p == CHROME, **base), "darwin")
check("installed Chrome alone (no Playwright browser) satisfies browse",
      isinstance(r, caps.Ready) and r.tools[-1] == "chrome" and "chromium" not in r.tools, repr(r))
r = m.evaluate("browse", det(glob=listing(), exists=lambda p: False, **base), "darwin")
check("no browser at all: browse is Absent and says so",
      cap.is_absent(r) and "none of" in r.reason and "Google Chrome" in r.reason, repr(r))
r = m.evaluate("browse", det(glob=listing(CACHE + "/chromium-1247"), exists=lambda p: False,
                             which=lambda n: None if n == "npx" else "/x/" + n,
                             user_mcp=lambda: playwright_mcp, run=lambda a, t: (0, "v9.9.9")), "darwin")
check("a browser without the MCP server is still Absent", cap.is_absent(r), repr(r))

print(f"\n{sum(_results)}/{len(_results)} passed")
sys.exit(0 if all(_results) else 1)
