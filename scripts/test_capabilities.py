#!/usr/bin/env python3
"""The capability manifest (`vori/onboarding/capabilities.json` + `.py`).

Tool-readiness brief §8 task 1. Pinned here:

- the shipped manifest loads and round-trips (dump -> load is equal, and a
  second dump is byte-identical);
- the loader REFUSES a dangling `needs`/`needs_any`/`requires`, a missing
  platform `install` (or `detect`) key, an empty `fallback` on an optional
  capability, a cycle, a guessed `size_mb` of 0, an untimed `cmd` probe,
  and an installable tool no capability uses — and still ACCEPTS the
  explicit `copy-only` row a missing key should have been;
- Codex and Gemini declare `needs: node` (their install is npm);
- `evaluate` returns `Absent` with a reason for every capability on every
  platform when nothing is installed, `Ready` when everything is, never
  raises for a throwing probe, refuses a platform it has no row for
  without asking the detector, and refuses browsing on a non-Claude engine;
- the platform key comes from `capability.detect_target()`, never
  `platform.machine()`;
- the git and CLI rows describe today's `installer.py` / `prereqs.py`
  behaviour exactly, so task 3 can switch those rows over with no change.

Run:  python scripts/test_capabilities.py
"""
from __future__ import annotations

import ast
import copy
import json
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import capability as cap  # noqa: E402
from vori.onboarding import capabilities as caps  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}" + (f"  — {detail}" if detail and not ok else ""))


def raw() -> dict:
    with open(caps.MANIFEST_PATH, encoding="utf-8") as f:
        return json.load(f)


def tool_row(data: dict, tid: str) -> dict:
    return next(t for t in data["tools"] if t["id"] == tid)


def cap_row(data: dict, cid: str) -> dict:
    return next(c for c in data["capabilities"] if c["id"] == cid)


def refused(data: dict, *needles: str) -> tuple[bool, str]:
    """(True, msg) when load_dict raises ManifestError whose text holds every
    needle; (False, why) otherwise — including when it loads fine."""
    try:
        caps.load_dict(data)
    except caps.ManifestError as e:
        text = str(e)
        missing = [n for n in needles if n not in text]
        return (not missing), (f"error lacks {missing}: {text}" if missing else text)
    return False, "loaded without complaint"


def accepted(data: dict) -> tuple[bool, str]:
    try:
        caps.load_dict(data)
    except caps.ManifestError as e:
        return False, str(e)
    return True, ""


ABSENT = lambda tid, probe: False          # noqa: E731
PRESENT = lambda tid, probe: True          # noqa: E731


def main() -> int:
    # ── the shipped manifest ────────────────────────────────────────────
    m = caps.load()
    check("shipped manifest loads", isinstance(m, caps.Manifest))
    again = caps.loads(m.dumps())
    check("round-trip: dump -> load is equal", again == m)
    check("round-trip: second dump is byte-identical", again.dumps() == m.dumps())
    check("round-trip: to_dict survives JSON", caps.load_dict(json.loads(json.dumps(m.to_dict()))) == m)

    ids = {c.id for c in m.capabilities}
    check("§3.2 capability rows present",
          {"converse", "memory", "shell", "node", "browse", "browser-debug"} <= ids, str(ids))
    tool_ids = {t.id for t in m.tools}
    wanted = {"claude", "codex", "gemini", "git", "node", "tmux", "playwright-mcp",
              "chromium", "chrome", "chrome-devtools-mcp", "edge"}
    check("every external tool in scope has a row", wanted <= tool_ids, str(wanted - tool_ids))
    for t in m.tools:
        for p in caps.PLATFORMS:
            ok = t.install_for(p) is not None and t.detect_for(p) is not None
            if not ok:
                check(f"{t.id}: row for {p}", False)
    check("every tool answers detect and install for all four platforms",
          all(t.install_for(p) and t.detect_for(p) for t in m.tools for p in caps.PLATFORMS))

    # ── the bug the brief found: codex/gemini install needs node ────────
    check("codex needs node", "node" in m.tool("codex").needs)
    check("gemini needs node", "node" in m.tool("gemini").needs)
    check("install order for codex puts node first", m.install_order("codex") == ("node", "codex"),
          str(m.install_order("codex")))
    check("install order for browse is node -> playwright-mcp -> chromium",
          m.install_order("browse") == ("node", "playwright-mcp", "chromium"), str(m.install_order("browse")))

    # ── refusals ────────────────────────────────────────────────────────
    d = raw(); cap_row(d, "browse")["needs"].append("no-such-tool")
    ok, why = refused(d, "browse", "no-such-tool")
    check("rejects a dangling capability needs", ok, why)

    d = raw(); cap_row(d, "converse")["needs_any"].append("ghost-cli")
    ok, why = refused(d, "converse", "ghost-cli")
    check("rejects a dangling needs_any", ok, why)

    d = raw(); tool_row(d, "codex")["needs"] = ["nodejs"]
    ok, why = refused(d, "codex", "nodejs")
    check("rejects a dangling tool needs", ok, why)

    d = raw(); tool_row(d, "git")["install"]["windows-x64"][0]["requires"] = ["choco"]
    ok, why = refused(d, "git", "choco")
    check("rejects a dangling install requires", ok, why)

    d = raw(); del tool_row(d, "git")["install"]["windows-arm64"]
    ok, why = refused(d, "git", "windows-arm64")
    check("rejects a missing platform install key", ok, why)

    d = raw(); tool_row(d, "git")["install"]["windows-arm64"] = [
        {"method": "copy-only", "command": "winget install Git.Git"}]
    ok, why = accepted(d)
    check("accepts the same platform as an explicit copy-only", ok, why)

    d = raw(); del tool_row(d, "node")["detect"]["linux"]
    ok, why = refused(d, "node", "linux")
    check("rejects a missing platform detect key", ok, why)

    d = raw(); tool_row(d, "node")["install"]["darwin"] = [tool_row(d, "node")["install"]["darwin"][0]]
    ok, why = refused(d, "node", "darwin", "requires")
    check("rejects a platform whose every option has requires", ok, why)

    d = raw(); cap_row(d, "browse")["fallback"] = "   "
    ok, why = refused(d, "browse", "fallback")
    check("rejects an empty fallback on an optional row", ok, why)

    d = raw(); del cap_row(d, "shell")["fallback"]
    ok, why = refused(d, "shell", "fallback")
    check("rejects a missing fallback on an optional row", ok, why)

    d = raw(); cap_row(d, "memory")["fallback"] = ""
    ok, why = accepted(d)
    check("a hard row may leave fallback empty", ok, why)

    d = raw(); tool_row(d, "node")["needs"] = ["codex"]
    ok, why = refused(d, "cycle")
    check("rejects a cycle in tool needs", ok, why)

    d = raw(); tool_row(d, "chromium")["size_mb"] = 0
    ok, why = refused(d, "chromium", "size_mb")
    check("rejects size_mb 0 (unknown is null, never a guess)", ok, why)

    d = raw(); del tool_row(d, "chromium")["size_mb"]
    ok, why = refused(d, "chromium", "size_mb")
    check("rejects a missing size_mb", ok, why)

    d = raw(); del tool_row(d, "git")["detect"]["darwin"][0]["timeout_s"]
    ok, why = refused(d, "git", "timeout_s")
    check("rejects a cmd probe without a timeout", ok, why)

    d = raw(); tool_row(d, "git")["detect"]["linux"] = [{"kind": "shell", "line": "git --version"}]
    ok, why = refused(d, "git", "shell")
    check("rejects a free-form shell probe", ok, why)

    d = raw(); tool_row(d, "kiro")["detect_only"] = False; tool_row(d, "kiro")["ask_text"] = "Kiro"
    ok, why = refused(d, "kiro", "detect_only")
    check("rejects an installable tool no capability uses", ok, why)

    d = raw(); tool_row(d, "chrome")["install"]["darwin"] = [
        {"method": "brew", "argv": ["brew", "install", "--cask", "google-chrome"], "visible": False}]
    ok, why = refused(d, "chrome", "detect_only")
    check("rejects an automatic install on a detect_only tool", ok, why)

    d = raw(); tool_row(d, "tmux")["install"]["windows-x64"] = [{"method": "copy-only", "hint": "x"}]
    ok, why = refused(d, "tmux", "not-here")
    check("rejects detect/install disagreeing about not-here", ok, why)

    d = raw(); tool_row(d, "node")["install"]["darwin"][0]["shell_command"] = "brew install node"
    ok, why = refused(d, "node", "argv")
    check("rejects a hidden install carrying a shell_command", ok, why)

    d = raw(); cap_row(d, "browse")["levels"] = "optional"
    ok, why = refused(d, "browse", "levels")
    check("rejects an unknown key (a typo is not silently ignored)", ok, why)

    d = raw(); d["tools"].append(copy.deepcopy(tool_row(d, "git")))
    ok, why = refused(d, "duplicate")
    check("rejects a duplicate tool id", ok, why)

    d = raw(); cap_row(d, "browse")["alternatives"][0]["use"] = "safari"
    ok, why = refused(d, "safari")
    check("rejects an alternative that is not a tool", ok, why)

    # ── evaluate ────────────────────────────────────────────────────────
    all_absent_ok = True
    for c in m.capabilities:
        for p in caps.PLATFORMS:
            try:
                r = m.evaluate(c.id, ABSENT, p)
            except Exception as e:   # noqa: BLE001
                check(f"evaluate({c.id}, {p}) on an empty machine", False, repr(e))
                all_absent_ok = False
                continue
            if not (cap.is_absent(r) and r.capability == c.id and r.reason.strip()):
                check(f"evaluate({c.id}, {p}) on an empty machine is Absent", False, repr(r))
                all_absent_ok = False
    check("empty machine: every capability, every platform -> Absent with a reason", all_absent_ok)

    r = m.evaluate("browse", ABSENT, "darwin")
    check("absent reason names each missing tool",
          all(s in r.reason for s in ("Node.js", "Playwright MCP", "Playwright Chromium", "Google Chrome")), r.reason)

    r = m.evaluate("browse", PRESENT, "windows-x64")
    check("everything present -> Ready with the tools in order",
          isinstance(r, caps.Ready) and r.tools == ("node", "playwright-mcp", "chromium", "chrome"), repr(r))

    r = m.evaluate("converse", lambda tid, p: tid == "codex", "linux")
    check("needs_any: one engine CLI is enough", isinstance(r, caps.Ready) and r.tools == ("codex",), repr(r))

    asked: list[tuple[str, str]] = []

    def spy(tid: str, probe: caps.Probe) -> bool:
        asked.append((tid, probe.kind))
        return True

    r = m.evaluate("shell", spy, "windows-arm64")
    check("not-here: Absent with the declared reason, detector never asked",
          cap.is_absent(r) and "not available on Windows" in r.reason and not asked, f"{r!r} asked={asked}")

    asked.clear()
    r = m.evaluate("memory", spy, "windows-x86")
    check("a platform with no row refuses, never defaults wider",
          cap.is_absent(r) and cap.no_implementation("windows-x86") in r.reason and not asked,
          f"{r!r} asked={asked}")

    def boom(tid: str, probe: caps.Probe) -> bool:
        raise TimeoutError("probe hung")

    r = m.evaluate("memory", boom, "darwin")
    check("a throwing probe reads as absent, with the reason", cap.is_absent(r) and "probe hung" in r.reason,
          repr(r))

    r = m.evaluate("browse", PRESENT, "darwin", engine="codex")
    check("browse on Codex: not available on this engine",
          cap.is_absent(r) and "not available on this engine" in r.reason, repr(r))
    r = m.evaluate("browse", PRESENT, "darwin", engine="gemini")
    check("browse on Gemini: not available on this engine", cap.is_absent(r), repr(r))
    r = m.evaluate("browse", PRESENT, "darwin", engine="claude")
    check("browse on Claude with everything present: Ready", isinstance(r, caps.Ready), repr(r))
    r = m.evaluate("memory", PRESENT, "darwin", engine="codex")
    check("an any-engine capability is not refused by engine", isinstance(r, caps.Ready), repr(r))

    r = m.evaluate("browse", lambda tid, p: tid not in ("chromium", "chrome"), "windows-x64")   # Edge present
    check("a declared alternative (Edge) does not satisfy browse on its own", cap.is_absent(r), repr(r))

    try:
        m.evaluate("teleport", PRESENT, "darwin")
        check("an unknown capability id raises, never resolves to something nearby", False)
    except KeyError:
        check("an unknown capability id raises, never resolves to something nearby", True)

    # ── platform key: detect_target, never platform.machine ─────────────
    import platform as _platform
    real_dt, real_machine = cap.detect_target, _platform.machine

    def no_machine():
        raise AssertionError("platform.machine() was called")

    try:
        _platform.machine = no_machine
        for target, key in [(("windows", "arm64"), "windows-arm64"), (("windows", "x64"), "windows-x64"),
                            (("darwin", "arm64"), "darwin"), (("darwin", "x64"), "darwin"),
                            (("linux", "x64"), "linux"), (("windows", "x86"), "windows-x86"),
                            (("freebsd", "x64"), "freebsd-x64")]:
            cap.detect_target = lambda t=target: t
            got = caps.platform_key()
            check(f"platform_key under detect_target={target} -> {key}", got == key, got)
        cap.detect_target = lambda: ("windows", "arm64")
        r = caps.evaluate("shell", PRESENT, manifest=m)
        check("evaluate with no target uses detect_target()", cap.is_absent(r) and "Windows" in r.reason, repr(r))
    finally:
        cap.detect_target, _platform.machine = real_dt, real_machine

    src = open(caps.__file__, encoding="utf-8").read()
    calls = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Attribute) and n.attr == "machine"]
    check("capabilities.py never touches .machine", not calls, f"{len(calls)} reference(s)")

    # ── today's behaviour, described exactly (task 3's contract) ────────
    from vori.onboarding import installer, prereqs
    from vori import cli_discovery, models
    from vori.storage import git as vgit
    from vori.shell import tmux as vtmux

    for cli in ("claude", "codex", "gemini"):
        t = m.tool(cli)
        lin = t.install_for("linux")
        check(f"{cli} linux: first option is a hidden, sudo-free install with a copy fallback",
              lin[0].automatic and not lin[0].visible and "sudo" not in " ".join(lin[0].argv)
              and any(o.method == "copy-only" for o in lin[1:]), str(lin[0].to_dict()))
        for p in caps.PLATFORMS:
            if p == "linux":
                continue
            first = t.install_for(p)[0]
            want = installer.CLI_INSTALL_COMMANDS[cli].get("windows" if p.startswith("windows") else p)
            if want:
                check(f"{cli} {p}: visible install runs installer's own command",
                      first.automatic and first.visible and first.shell_command == want,
                      f"{first.shell_command!r} != {want!r}")
            else:
                check(f"{cli} {p}: no automatic install (installer has none)",
                      not any(o.automatic for o in t.install_for(p)))
        hint = cli_discovery.cli(cli).install_hint
        linux = [o for o in t.install_for("linux") if o.method == "copy-only"][0]
        if cli != "claude":
            check(f"{cli} linux copy matches cli_discovery's install_hint",
                  hint in (linux.command, linux.hint), f"{hint!r} vs {linux.to_dict()}")
    check("claude's install runs fix-cli-path afterwards",
          all("fix-cli-path" in m.tool("claude").install_for(p)[0].post for p in ("darwin", "windows-x64")))
    check("claude copy lines use Anthropic's installers",
          m.tool("claude").install_for("linux")[1].command.endswith(installer.CLAUDE_INSTALL_SH_URL + " | bash")
          and installer.CLAUDE_INSTALL_URL in m.tool("claude").install_for("windows-x64")[1].command)

    real_sys, real_wa = installer.sys, installer.winget_available
    try:
        installer.sys = types.SimpleNamespace(platform="win32")
        installer.winget_available = lambda: True
        plan = installer.plan_for("git")
    finally:
        installer.sys, installer.winget_available = real_sys, real_wa
    for p in ("windows-x64", "windows-arm64"):
        first = m.tool("git").install_for(p)[0]
        check(f"git {p}: winget argv identical to installer.plan_for",
              plan is not None and list(first.argv) == plan.argv and not first.visible
              and first.requires == ("winget",) and first.timeout_s == installer.INSTALL_TIMEOUT_S
              and "verify" in first.post, f"{first.argv} vs {plan and plan.argv}")
    for p in ("darwin", "linux"):
        check(f"git {p}: no automatic install (plan_for is None off Windows)",
              not any(o.automatic for o in m.tool("git").install_for(p)))

    real_psys = prereqs.sys
    try:
        for p, sp in (("darwin", "darwin"), ("windows-x64", "win32"), ("windows-arm64", "win32"),
                      ("linux", "linux")):
            prereqs.sys = types.SimpleNamespace(platform=sp)
            copy_opt = [o for o in m.tool("git").install_for(p) if o.method == "copy-only"][0]
            check(f"git {p}: copy line == prereqs._git_command()", copy_opt.command == prereqs._git_command(),
                  f"{copy_opt.command!r}")
            check(f"git {p}: hint == prereqs._git_hint()", copy_opt.hint == prereqs._git_hint(),
                  f"{copy_opt.hint!r}")
    finally:
        prereqs.sys = real_psys
    floor = ".".join(str(n) for n in vgit.MIN_VERSION)
    check("git min_version == storage.git.MIN_VERSION",
          all(pr.min_version == floor and pr.timeout_s == prereqs.GIT_PROBE_TIMEOUT_S
              for p in caps.PLATFORMS for pr in m.tool("git").detect_for(p)))

    tlinux = m.tool("tmux").install_for("linux")[0]
    check("tmux linux by_distro == tmux._PKG_COMMANDS", dict(tlinux.by_distro) == vtmux._PKG_COMMANDS)
    check("tmux darwin copy == tmux.install_command('darwin')",
          any(o.command == vtmux.install_command("darwin") for o in m.tool("tmux").install_for("darwin")))
    tfloor = ".".join(str(n) for n in vtmux.VERSION_FLOOR)
    check("tmux min_version == tmux.VERSION_FLOOR",
          all(pr.min_version == tfloor for p in ("darwin", "linux")
              for pr in m.tool("tmux").detect_for(p) if pr.kind == "cmd"))
    check("tmux bundled path matches BUNDLED_TMUX_RELPATH",
          any(path.endswith("/" + vtmux.BUNDLED_TMUX_RELPATH.replace(os.sep, "/"))
              for pr in m.tool("tmux").detect_for("darwin") for path in pr.paths))

    known_clis = {c.id for c in cli_discovery.CLIS}
    cli_probe_ids = {pr.cli_id for t in m.tools for p in caps.PLATFORMS
                     for pr in t.detect_for(p) if pr.kind == "cli"}
    check("every cli probe names a cli_discovery id", cli_probe_ids <= known_clis, str(cli_probe_ids - known_clis))
    check("converse lists only driveable engines (models.REGISTRY)",
          all(t in models.REGISTRY for t in m.capability("converse").needs_any))

    # ── MCP launch shape ────────────────────────────────────────────────
    for tid in ("playwright-mcp", "chrome-devtools-mcp"):
        mcp = m.tool(tid).mcp
        win = [mcp.launch_for(p) for p in ("windows-x64", "windows-arm64")]
        nix = [mcp.launch_for(p) for p in ("darwin", "linux")]
        check(f"{tid}: cmd /c npx on Windows, plain npx elsewhere",
              all(lw.command == "cmd" and lw.args[:2] == ("/c", "npx") for lw in win)
              and all(ln.command == "npx" for ln in nix))
        check(f"{tid}: version pinned, never @latest",
              all("@latest" not in a for p in caps.PLATFORMS for a in mcp.launch_for(p).args))
    check("playwright-mcp launches Playwright's own Chromium",
          all(("--browser", "chromium") == tuple(mcp_l.args[-2:])
              for mcp_l in (m.tool("playwright-mcp").mcp.launch_for(p) for p in caps.PLATFORMS)))
    check("browse and browser-debug are Claude-only today",
          m.capability("browse").engines == ("claude",) and m.capability("browser-debug").engines == ("claude",))
    check("browser-debug is never offered just in time", not m.capability("browser-debug").offer_just_in_time)
    check("node and chromium install hidden", all(
        not o.visible for tid in ("node", "chromium") for p in caps.PLATFORMS
        for o in m.tool(tid).install_for(p) if o.automatic))

    failed = _results.count(False)
    print(f"\n{len(_results) - failed}/{len(_results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
