#!/usr/bin/env python3
"""Tool readiness task 3 — the manifest-driven installer
(`installer.plan_for` / `plan_chain` / `run_chain`, and the
`onboarding_install` act on top of it).

What `scripts/test_installer.py` already pins (git and the engine CLIs,
unchanged) is not repeated here. This covers what is new:

- **the order test** (brief §7.4): `browse` on an all-absent box installs
  Node, then Playwright's MCP server, then Chromium, and stops at the first
  failure with a one-line reason that names the failed step;
- **needs ordering**: Codex and Gemini bring Node first, only when it is
  missing, and only after the caller says `accept_needs` — refused, with
  nothing run, otherwise;
- **every automatic row is a plan**: any tool whose first usable option
  runs something gets a plan on that platform; copy-only rows never do;
- **hidden means CREATE_NO_WINDOW**: every hidden install and every probe
  behind it, on both Windows rows, passes the flag (simulated Windows, so
  it runs — and can go red — on any machine, not only on a Windows box);
- **timeouts** come from the manifest row; **failures** are one line;
- **progress** reaches `session.onboarding.install` step by step, and one
  install at a time still holds.

    python scripts/test_installer_manifest.py
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import time
import types

os.environ["HOME"] = tempfile.mkdtemp(prefix="vori-installer-manifest-home-")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import capability as cap  # noqa: E402
from vori import winproc  # noqa: E402
from vori.onboarding import capabilities as caps  # noqa: E402
from vori.onboarding import install_acts, installer, pathprobe  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str, detail: object = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail != "" and not ok else ""))
    if not ok:
        FAILS.append(what)


M = caps.default()


class _Proc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = ""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


#: Which tool a hidden argv installs, from the manifest itself.
_ARGV_TOOL = {tuple(o.argv): t.id for t in M.tools for _p, opts in t.install
              for o in opts if o.automatic and not o.visible}


class Machine:
    """A fake box: which tools are present, and what each install does.
    Installs through `installer`'s own `subprocess.run` / `shutil.which`,
    swapped for these, so nothing real is ever run or probed."""

    def __init__(self, platform: str, present: set[str] = frozenset(), fail: dict | None = None):
        self.platform = platform
        self.present = set(present)
        self.fail = dict(fail or {})          # tool id -> _Proc to return
        self.calls: list[tuple[tuple, dict]] = []

    # installer.subprocess
    def run(self, argv, **kw):
        self.calls.append((tuple(argv), kw))
        tool = _ARGV_TOOL.get(tuple(argv))
        if tool in self.fail:
            return self.fail[tool]
        if tool:
            self.present.add(tool)
            return _Proc(0, "done\n")
        if tuple(argv[:2]) == ("git", "--version"):
            return _Proc(0, "git version 2.43.0\n") if "git" in self.present else _Proc(1, "", "nope")
        return _Proc(1, "", f"unexpected argv {argv}")

    def popen(self, argv, **kw):
        self.calls.append((tuple(argv), kw))
        raise OSError("Popen is not expected on the hidden path")

    # installer.shutil
    def which(self, name):
        owner = {"node": "node", "npm": "node", "npx": "node", "winget": "winget",
                 "brew": "brew"}.get(name)
        return f"/fake/{name}" if owner in self.present else None

    def detector(self, tool_id, probe):
        return tool_id in self.present

    @property
    def ran(self) -> list[str]:
        return [_ARGV_TOOL[a] for a, _ in self.calls if a in _ARGV_TOOL]


SYS_FOR = {"darwin": "darwin", "linux": "linux", "windows-x64": "win32", "windows-arm64": "win32"}
WIN_MACHINE = {"windows-x64": "amd64", "windows-arm64": "arm64"}


class on:
    """Stand `installer` on `machine` for the duration of a with-block."""

    def __init__(self, machine: Machine, real_detector: bool = False):
        self.m, self.real_detector = machine, real_detector

    def __enter__(self):
        m = self.m
        self.saved = (installer.sys, installer.shutil, installer.subprocess, installer._detector,
                      cap.windows_machine, winproc.sys, pathprobe.refresh_environ)
        installer.sys = types.SimpleNamespace(platform=SYS_FOR[m.platform])
        installer.shutil = types.SimpleNamespace(which=m.which)
        installer.subprocess = types.SimpleNamespace(
            run=m.run, Popen=m.popen, DEVNULL=subprocess.DEVNULL,
            TimeoutExpired=subprocess.TimeoutExpired, SubprocessError=subprocess.SubprocessError)
        if not self.real_detector:
            installer._detector = lambda refresh: m.detector
        cap.windows_machine = lambda: WIN_MACHINE.get(m.platform, "")
        # winproc reads its own sys: Windows is what puts the flag on.
        winproc.sys = types.SimpleNamespace(platform=SYS_FOR[m.platform])
        pathprobe.refresh_environ = lambda **kw: None
        return m

    def __exit__(self, *exc):
        (installer.sys, installer.shutil, installer.subprocess, installer._detector,
         cap.windows_machine, winproc.sys, pathprobe.refresh_environ) = self.saved
        return False


def main() -> int:
    print("\n\033[1minstaller — manifest-driven (tool readiness task 3)\033[0m\n")

    # ── the order test (§7.4) ─────────────────────────────────────────────
    print("browse on an all-absent box: node → playwright-mcp → chromium")
    for plat, extra in (("darwin", {"brew"}), ("windows-x64", {"winget"}),
                        ("windows-arm64", {"winget"})):
        with on(Machine(plat, extra)) as box:
            chain = installer.plan_chain("browse")
            check(chain is not None and not chain.blocked
                  and [p.id for p in chain.plans] == ["node", "playwright-mcp", "chromium"],
                  f"{plat}: the chain is node, playwright-mcp, chromium",
                  chain and ([p.id for p in chain.plans], chain.blocked))
            check(all(not p.visible for p in chain.plans), f"{plat}: every step is hidden")
            ok, why = installer.run_chain(chain)
            check(ok and box.ran == ["node", "playwright-mcp", "chromium"],
                  f"{plat}: run_chain installs them in that order", (ok, why, box.ran))

    with on(Machine("darwin", {"brew"}, fail={"node": _Proc(1, "", "==> Downloading\nError: no space left on device")})) as box:
        steps: list[tuple[str, int, int]] = []
        ok, why = installer.run_chain(installer.plan_chain("browse"),
                                      lambda p, n, t: steps.append((p.id, n, t)))
        check(not ok and box.ran == ["node"], "a failing node stops the chain: nothing after it runs", box.ran)
        check(why == "couldn't install Node.js: Error: no space left on device",
              "…with a one-line reason naming the failed step", why)
        check("\n" not in why, "…and it is one line", repr(why))
        check(steps == [("node", 1, 3)], "progress reported the step that started, and no later one", steps)

    with on(Machine("darwin", {"brew", "node", "playwright-mcp"})) as box:
        chain = installer.plan_chain("browse")
        check([p.id for p in chain.plans] == ["chromium"], "present steps are skipped", [p.id for p in chain.plans])
    with on(Machine("darwin", {"brew", "chrome"})) as box:
        chain = installer.plan_chain("browse")
        check("chromium" not in [p.id for p in chain.plans],
              "an installed Chrome satisfies browsing: no Chromium download", [p.id for p in chain.plans])
    with on(Machine("darwin", {"brew", "node", "playwright-mcp", "chromium"})) as box:
        chain = installer.plan_chain("browse")
        ok, why = installer.run_chain(chain)
        check(chain.plans == () and ok and box.calls == [], "nothing missing: nothing runs", (chain, box.calls))

    with on(Machine("darwin", set())) as box:
        chain = installer.plan_chain("browse")
        check(chain.blocked.startswith("Node.js has no automatic install here")
              and "brew install node" in chain.blocked and not chain.plans,
              "mac without Homebrew: blocked whole, with Node's copy line", chain.blocked)
        ok, why = installer.run_chain(chain)
        check(not ok and why == chain.blocked and box.calls == [], "a blocked chain runs nothing", box.calls)

    print("\nLinux: Node installs into the home dir; the distro line is the fallback")
    real_distros = installer._distro_ids
    try:
        with on(Machine("linux", set())) as box:
            np = installer.plan_for("node")
            check(np is not None and not np.visible and "sudo" not in " ".join(np.argv),
                  "node has a hidden, sudo-free plan on Linux", np)
            installer._distro_ids = lambda: ["pop", "ubuntu", "debian"]
            check(installer.copy_line("node") == "sudo apt install -y nodejs npm",
                  "ID_LIKE resolves Pop!_OS to apt", installer.copy_line("node"))
            installer._distro_ids = lambda: ["fedora"]
            check(installer.copy_line("node") == "sudo dnf install -y nodejs npm",
                  "Fedora's fallback line is dnf's", installer.copy_line("node"))
            chain = installer.plan_chain("codex")
            check([p.id for p in chain.plans] == ["node", "codex"] and not chain.blocked,
                  "codex on Linux with no Node: Node, then Codex", chain)
            installer._distro_ids = lambda: ["gentoo"]
            check(installer.copy_line("node").startswith("Install Node.js LTS with your package manager"),
                  "an unknown distro gets the hint, never somebody else's package manager",
                  installer.copy_line("node"))
            installer._distro_ids = lambda: []
            check(installer.plan_for("chromium") is not None,
                  "Chromium's npx download still has a plan on Linux (only install-deps is copy-only)")
            check(box.calls == [], "resolving plans and copy lines runs nothing")
    finally:
        installer._distro_ids = real_distros

    # ── needs ordering ───────────────────────────────────────────────────
    print("\nCodex and Gemini bring Node first, only when it is missing")
    for cli in ("codex", "gemini"):
        with on(Machine("windows-x64", {"winget"})):
            chain = installer.plan_chain(cli)
            check([p.id for p in chain.plans] == ["node", cli] and [p.id for p in chain.needs] == ["node"],
                  f"{cli} on a node-less Windows box: node, then {cli}", [p.id for p in chain.plans])
            check(not chain.plans[0].visible and chain.plans[1].visible,
                  f"…Node hidden, {cli}'s own npm install still in its visible window")
        with on(Machine("windows-x64", {"winget", "node"})):
            chain = installer.plan_chain(cli)
            check([p.id for p in chain.plans] == [cli] and chain.needs == (),
                  f"{cli} with Node present: just {cli}, exactly as before")
            check(chain.plans[0] == installer.plan_for(cli), "…the very plan plan_for gives")
        with on(Machine("windows-x64", set())):
            chain = installer.plan_chain(cli)
            check(chain.blocked.startswith("Node.js has no automatic install here — $v=")
                  and not chain.plans,
                  f"{cli} on Windows with no winget: blocked with Node's PowerShell line", chain.blocked)
    with on(Machine("darwin", {"brew"})):
        chain = installer.plan_chain("claude")
        check([p.id for p in chain.plans] == ["claude"], "Claude needs no Node: one step")
    with on(Machine("windows-x64", {"winget"})):
        check([p.id for p in installer.plan_chain("git").plans] == ["git"], "git: one step")
        check(installer.plan_chain("converse") is None, "a pure choice (converse) is no chain — name the CLI")
        check(installer.plan_chain("nosuchtool") is None, "an unknown id is no chain")

    # ── every automatic row is a plan ────────────────────────────────────
    print("\nevery tool with an automatic install here gets a plan; copy-only never does")
    for plat in caps.PLATFORMS:
        for helpers in (set(), {"winget", "brew"}):
            with on(Machine(plat, helpers)):
                for t in M.tools:
                    opts = t.install_for(plat)
                    first = next(o for o in opts if all(r in helpers for r in o.requires))
                    want = first.automatic and not t.detect_only
                    plan = installer.plan_for(t.id)
                    if (plan is not None) != want:
                        check(False, f"{plat} {sorted(helpers)} {t.id}: plan iff first usable option is automatic",
                              (plan, first.method))
    check(True, "checked every tool × platform × (no helpers, winget+brew)")
    with on(Machine("windows-x64", {"winget"})):
        node = installer.plan_for("node")
        check(node and node.argv[:4] == ["winget", "install", "--id", "OpenJS.NodeJS.LTS"]
              and not node.visible and node.timeout_s == 600.0 and "verify" in node.post,
              "Windows node: winget, hidden, the row's own 600s, verified", node)
    with on(Machine("windows-x64", set())):
        check(installer.plan_for("node") is None, "Windows node with no winget: copy-only")
    with on(Machine("darwin", {"brew"})):
        node = installer.plan_for("node")
        check(node and node.argv == ["brew", "install", "node"] and not node.visible,
              "mac node: brew install node, hidden", node)
        chromium = installer.plan_for("chromium")
        check(chromium and chromium.argv[:2] == ["npx", "-y"] and chromium.argv[-2:] == ["install", "chromium"]
              and chromium.timeout_s == 900.0,
              "chromium: npx playwright install chromium, under its own 900s", chromium)
    with on(Machine("windows-arm64", {"winget"})):
        chromium = installer.plan_for("chromium")
        check(chromium and chromium.argv[:3] == ["cmd", "/c", "npx"], "Windows chromium runs through cmd /c", chromium)

    # ── hidden means CREATE_NO_WINDOW (simulated Windows) ────────────────
    print("\nWindows: every hidden subprocess carries CREATE_NO_WINDOW")
    hidden_ids: set[str] = set()
    for plat in ("windows-x64", "windows-arm64"):
        with on(Machine(plat, {"winget", "node"}), real_detector=True) as box:
            for t in M.tools:
                plan = installer.plan_for(t.id)
                if plan is None or plan.visible:
                    continue
                hidden_ids.add(t.id)
                box.present.discard(t.id)
                installer.run(plan)
            # the probes behind a chain and a verify go the same way
            installer.plan_chain("browse")
            ok, _ = installer.run(installer.plan_for("git"))
            check(ok, f"{plat}: git's verify probe ran through the hidden runner and passed")
            check(len(box.calls) > len(hidden_ids), f"{plat}: probes ran as well as installs", len(box.calls))
            bad = [a for a, kw in box.calls if kw.get("creationflags") != winproc.CREATE_NO_WINDOW]
            check(not bad, f"{plat}: all {len(box.calls)} subprocess calls pass CREATE_NO_WINDOW", bad)
            check(all("timeout" in kw and kw["timeout"] > 0 for _a, kw in box.calls),
                  f"{plat}: …and every one has a timeout")
    check({"git", "node", "chromium", "playwright-mcp", "chrome-devtools-mcp"} <= hidden_ids,
          "the sweep covered git, node, chromium and both MCP prefetches", sorted(hidden_ids))
    with on(Machine("darwin", {"brew"})) as box:
        installer.run(installer.plan_for("node"))
        check(box.calls and box.calls[0][1].get("creationflags") == 0,
              "off Windows the flag is 0 (a no-op), never a Windows constant")

    # ── timeouts and one-line failures ───────────────────────────────────
    print("\ntimeouts come from the row; failures are one line")
    with on(Machine("darwin", {"brew", "node"})) as box:
        chromium = installer.plan_for("chromium")
        def hang(argv, **kw):
            box.calls.append((tuple(argv), kw))
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        installer.subprocess.run = hang
        ok, why = installer.run(chromium)
        check(not ok and why == "the install did not finish within 900s" and box.calls[-1][1]["timeout"] == 900.0,
              "a hung Chromium download stops at its own 900s", why)
        installer.subprocess.run = lambda argv, **kw: _Proc(1, "", "")
        ok, why = installer.run(chromium)
        check(not ok and why == "the install failed (exit code 1)", "silent failure still gets a reason", why)
        installer.subprocess.run = lambda argv, **kw: (_ for _ in ()).throw(OSError("line one\nnpx: not found"))
        ok, why = installer.run(chromium)
        check(not ok and why == "npx: not found", "a process that never starts: one line", why)
    with on(Machine("darwin", {"brew"}, fail={})) as box:
        box.run_orig = box.run
        def brew_lies(argv, **kw):
            box.calls.append((tuple(argv), kw))
            return _Proc(0, "")            # exit 0, but node never appears
        installer.subprocess.run = brew_lies
        ok, why = installer.run(installer.plan_for("node"))
        check(not ok and why == "brew reported success but Node.js still doesn't respond — "
                                "try Re-check, or install it manually",
              "an exit code is not trusted alone: node is re-detected", why)

    # ── the act: needs, progress, one at a time ──────────────────────────
    print("\nonboarding_install: asks before bringing Node, reports each step, one at a time")
    published: list[dict] = []
    real_acts = install_acts.acts
    install_acts.acts = types.SimpleNamespace(
        publish=lambda s: published.append(dict(s._onboarding_install)), recheck=lambda s: None)
    from vori.platform.darwin import login_console as mac_console
    real_open = mac_console.open_console
    consoles: list[tuple] = []
    mac_console.open_console = lambda label, cmd: consoles.append((label, cmd)) or (True, "opened")
    try:
        def wait(session):
            for _ in range(200):
                if not session._onboarding_installing:
                    return
                time.sleep(0.01)

        with on(Machine("darwin", {"brew"})) as box:
            s = types.SimpleNamespace()
            ok, why = install_acts.install_act(s, {"id": "codex"})
            check(not ok and why == "Codex CLI needs Node.js first — installing it means Node.js, then Codex CLI",
                  "Codex on a node-less Mac is refused until the user is asked", why)
            check(box.calls == [] and consoles == [] and not published,
                  "…and nothing ran, nothing opened, nothing was published")

            ok, why = install_acts.install_act(s, {"id": "codex", "accept_needs": True})
            check(ok, "with accept_needs it starts", why)
            wait(s)
            check(box.ran == ["node"] and consoles == [("Codex CLI", "npm install -g @openai/codex")],
                  "Node installed hidden first, then Codex's own window", (box.ran, consoles))
            details = [p.get("detail") for p in published]
            check(all(p["id"] == "codex" for p in published),
                  "the row that asked keeps the spinner the whole way (id stays codex)")
            check("installing Node.js (1 of 2)" in details and "installing Codex CLI (2 of 2)" in details,
                  "each step is published as it starts", details)
            check(published[-1]["state"] == "done" and published[-1]["step"] == "",
                  "finishes done, step cleared", published[-1])

        published.clear()
        consoles.clear()
        with on(Machine("darwin", {"brew"}, fail={"node": _Proc(1, "", "Error: brew is locked")})) as box:
            s = types.SimpleNamespace()
            install_acts.install_act(s, {"id": "codex", "accept_needs": True})
            wait(s)
            check(published[-1]["state"] == "error"
                  and published[-1]["error"] == "couldn't install Node.js: Error: brew is locked"
                  and consoles == [],
                  "a failed Node install stops before Codex, with a one-line reason", published[-1])

        with on(Machine("windows-x64", {"winget"})) as box:
            s = types.SimpleNamespace(_onboarding_installing=True)
            ok, why = install_acts.install_act(s, {"id": "git"})
            check(not ok and why == "an install is already running" and box.calls == [],
                  "one install at a time: a second is refused and runs nothing", why)
            ok, why = install_acts.install_act(types.SimpleNamespace(), {"id": "tmux"})
            check(not ok and "no automatic install" in why, "a tool with no automatic install is refused", why)
        with on(Machine("darwin", set())) as box:
            ok, why = install_acts.install_act(types.SimpleNamespace(), {"id": "git"})
            check(not ok and why == "there is no automatic install for 'git' on this machine",
                  "git on a Mac: the same refusal as before", why)
    finally:
        install_acts.acts = real_acts
        mac_console.open_console = real_open

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
