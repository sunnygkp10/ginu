#!/usr/bin/env python3
"""vori's own MCP config file and its Claude spawn wiring (tool-readiness
brief §8 task 4; §7.5).

Pinned: all absent → no playwright entry and no file; all present → one,
with `cmd /c` on native Windows and plain `npx` elsewhere; a user-scope
`playwright` → no duplicate; Chrome present → `--browser chrome`, only
Chromium → `--browser chromium`; nothing needed → no file and no flag;
`_argv` for the main session and a worker carries `--mcp-config` and never
`--strict-mcp-config`; the one-shot flags are untouched; the user's
`~/.claude.json` is byte-identical before and after (temp HOME).

Run:  python scripts/test_mcp_config.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import cli_bridge, oneshot, summarize  # noqa: E402
from vori.onboarding import capabilities as caps  # noqa: E402
from vori.onboarding import capability_detect as cd  # noqa: E402
from vori.onboarding import mcp_config  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name, ok, detail=""):
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}" + (f"  — {detail}" if detail and not ok else ""))


def only(*present):
    """A detector where exactly these tool ids are present."""
    return lambda tool_id, probe: tool_id in present


EVERYTHING = only("node", "chromium", "chrome", "playwright-mcp", "chrome-devtools-mcp")
NONE = only()
WINDOWS = ("windows-x64", "windows-arm64")

# ── §7.5: all absent, all present, per platform ──────────────────────────

for key in caps.PLATFORMS:
    got = mcp_config.servers(NONE, platform=key, user_scope={})
    check(f"{key}: all absent → no playwright entry, nothing at all", got == {}, got)

    got = mcp_config.servers(EVERYTHING, platform=key, user_scope={})
    pw = got.get("playwright")
    check(f"{key}: all present → a playwright entry", pw is not None, got)
    if pw is None:
        continue
    if key in WINDOWS:
        check(f"{key}: npx behind the cmd /c wrapper",
              pw["command"] == "cmd" and pw["args"][:3] == ["/c", "npx", "-y"], pw)
    else:
        check(f"{key}: plain npx", pw["command"] == "npx" and "cmd" not in pw["args"], pw)
    check(f"{key}: pinned server, never @latest",
          any(a.startswith("@playwright/mcp@0.") for a in pw["args"]), pw)
    check(f"{key}: Chrome present → --browser chrome, not chromium",
          pw["args"][-2:] == ["--browser", "chrome"] and pw["args"].count("--browser") == 1, pw)
    check(f"{key}: chrome-devtools rides along when node and Chrome are here",
          "chrome-devtools" in got, got)

    got = mcp_config.servers(only("node", "chromium"), platform=key, user_scope={})
    pw = got.get("playwright") or {}
    check(f"{key}: only Playwright's Chromium → --browser chromium",
          pw.get("args", [])[-2:] == ["--browser", "chromium"], got)
    check(f"{key}: ...and no chrome-devtools without Chrome", "chrome-devtools" not in got, got)

    got = mcp_config.servers(only("chromium", "chrome"), platform=key, user_scope={})
    check(f"{key}: no Node → nothing, a browser alone launches no npx", got == {}, got)

    got = mcp_config.servers(only("node"), platform=key, user_scope={})
    check(f"{key}: Node but no browser → no playwright", "playwright" not in got, got)

# Edge is a declared alternative evaluate() never counts; it must not
# satisfy browsing here either.
got = mcp_config.servers(only("node", "edge"), platform="windows-x64", user_scope={})
check("Edge alone does not configure playwright", "playwright" not in got, got)

# A platform the manifest has no row for refuses, never borrows another's.
got = mcp_config.servers(EVERYTHING, platform="freebsd-x64", user_scope={})
check("an unknown platform key emits nothing", got == {}, got)

# ── no duplicate of a user-scope name ────────────────────────────────────

got = mcp_config.servers(EVERYTHING, platform="darwin",
                         user_scope={"playwright": {"command": "npx"}})
check("user scope has playwright → vori emits no duplicate", "playwright" not in got, got)
check("...but still adds what the user does not have", "chrome-devtools" in got, got)

USER = {"playwright": {"command": "npx", "args": ["@playwright/mcp@latest"]},
         "chrome-devtools": {"command": "npx", "args": ["chrome-devtools-mcp@latest"]}}
got = mcp_config.servers(EVERYTHING, platform="darwin", user_scope=USER)
check("Robin's Mac (both already in user scope) → nothing to add", got == {}, got)

# The real detector's own mcp-present probe agrees: it is user scope, and
# the builder never relies on it to decide what to add.
real = cd.RealDetector(bundle="/B", which=lambda n: "/usr/bin/" + n,
                       exists=lambda p: "Google Chrome" in p, glob=lambda p: [],
                       run=lambda a, t: (-1, ""), user_mcp=lambda: {},
                       cli_installed=lambda i: False, refresh=None)
got = mcp_config.servers(real, platform="darwin", user_scope={})
check("RealDetector (node on PATH, Chrome.app) → playwright on Chrome",
      got.get("playwright", {}).get("args", [])[-2:] == ["--browser", "chrome"], got)

# ── the file: written under vori's state, omitted when empty ─────────────

with tempfile.TemporaryDirectory() as tmp:
    os.environ["VORI_HOME"] = os.path.join(tmp, "vori-home")
    path = mcp_config.config_path()
    check("the file lives under VORI_HOME/state",
          str(path).startswith(os.environ["VORI_HOME"]) and path.parent.name == "state", path)

    out = mcp_config.ensure(detector=EVERYTHING, platform="darwin", user_scope={})
    check("something to add → ensure() returns the file path", out == str(path), out)
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    check("...a valid mcpServers document the CLI reads",
          set(data.get("mcpServers", {})) == {"playwright", "chrome-devtools"}, data)

    out = mcp_config.ensure(detector=EVERYTHING, platform="darwin", user_scope=USER)
    check("nothing to add → ensure() returns None", out is None, out)
    check("...and removes the stale file rather than leaving old servers",
          not path.exists())

    def boom(tool_id, probe):
        raise RuntimeError("probe exploded")
    out = mcp_config.ensure(detector=boom, platform="darwin", user_scope={})
    check("a detector that throws reads as absent: no file, no crash", out is None, out)

    def bad_scope():
        raise OSError("unreadable")
    orig_scope = mcp_config._read_user_scope
    mcp_config._read_user_scope = bad_scope
    try:
        out = mcp_config.ensure(detector=EVERYTHING, platform="darwin")
        check("ensure() never raises into a spawn", out is None, out)
    finally:
        mcp_config._read_user_scope = orig_scope
    del os.environ["VORI_HOME"]

# ── the spawn wiring ─────────────────────────────────────────────────────

orig_ensure = mcp_config.ensure
try:
    mcp_config.ensure = lambda: "/tmp/vori-test/claude-mcp.json"
    main = cli_bridge.ClaudeBridge(on_text=lambda t: None)
    argv = main._argv()
    i = argv.index("--mcp-config") if "--mcp-config" in argv else -1
    check("main session: --mcp-config <vori file>",
          i >= 0 and argv[i + 1] == "/tmp/vori-test/claude-mcp.json", argv)
    check("main session: no --strict-mcp-config (user servers still load)",
          "--strict-mcp-config" not in argv, argv)

    worker = cli_bridge.ClaudeBridge(on_text=lambda t: None, workdir=tempfile.gettempdir(),
                                     permission_mode="vori", model="sonnet",
                                     system_prompt="worker brief")
    argv = worker._argv()
    check("worker: --mcp-config present", "--mcp-config" in argv, argv)
    check("worker: no --strict-mcp-config", "--strict-mcp-config" not in argv, argv)

    locked = cli_bridge.ClaudeBridge(on_text=lambda t: None, disallow_tools=True)
    argv = locked._argv()
    check("a bridge with every tool denied gets no MCP file",
          "--mcp-config" not in argv, argv)

    mcp_config.ensure = lambda: None
    argv = cli_bridge.ClaudeBridge(on_text=lambda t: None)._argv()
    check("nothing to add → no --mcp-config flag at all", "--mcp-config" not in argv, argv)
    check("...and still no --strict-mcp-config", "--strict-mcp-config" not in argv, argv)
finally:
    mcp_config.ensure = orig_ensure

# ── one-shots: byte-identical, zero MCP ──────────────────────────────────

ONESHOT_FLAGS = [
    "--no-session-persistence",
    "--strict-mcp-config",
    "--disallowed-tools", "Bash", "Read", "Write", "Edit", "NotebookEdit",
    "Glob", "Grep", "Task", "Agent", "WebFetch", "WebSearch",
]
check("oneshot flags unchanged", oneshot.NO_CONTEXT_FLAGS == ONESHOT_FLAGS,
      oneshot.NO_CONTEXT_FLAGS)
check("summarize flags unchanged", summarize._NO_CONTEXT_FLAGS == ONESHOT_FLAGS,
      summarize._NO_CONTEXT_FLAGS)
for mod in (oneshot, summarize):
    src = Path(mod.__file__).read_text(encoding="utf-8")
    check(f"{mod.__name__} never names --mcp-config or the vori file",
          "--mcp-config" not in src and "mcp_config" not in src)

# ── the user's ~/.claude.json is byte-identical (temp HOME, real paths) ──

with tempfile.TemporaryDirectory() as tmp:
    saved = {k: os.environ.get(k) for k in ("HOME", "VORI_HOME", "VORI_CLAUDE_JSON")}
    try:
        os.environ["HOME"] = tmp
        os.environ["VORI_HOME"] = os.path.join(tmp, ".vori")
        os.environ.pop("VORI_CLAUDE_JSON", None)
        claude_json = Path(tmp) / ".claude.json"
        claude_json.write_bytes(json.dumps(
            {"numStartups": 7, "mcpServers": {"chrome-devtools": {
                "type": "stdio", "command": "npx", "args": ["chrome-devtools-mcp@latest"]}},
             "projects": {}}, indent=2).encode("utf-8"))
        before = claude_json.read_bytes()
        before_mtime = claude_json.stat().st_mtime_ns

        out = mcp_config.ensure(detector=EVERYTHING, platform="darwin")
        doc = json.loads(Path(out).read_text(encoding="utf-8")) if out else {}
        check("temp HOME: the user's own chrome-devtools is read and not duplicated",
              set(doc.get("mcpServers", {})) == {"playwright"}, doc)
        check("...the vori file is not ~/.claude.json",
              out is not None and Path(out).resolve() != claude_json.resolve(), out)

        orig_ensure = mcp_config.ensure
        mcp_config.ensure = lambda: orig_ensure(detector=EVERYTHING, platform="darwin")
        try:
            argv = cli_bridge.ClaudeBridge(on_text=lambda t: None)._argv()
        finally:
            mcp_config.ensure = orig_ensure
        check("the spawn path points the CLI at the vori file",
              out in argv and "--strict-mcp-config" not in argv, argv)
        check("~/.claude.json is byte-identical after a build and a spawn argv",
              claude_json.read_bytes() == before)
        check("...and was never rewritten (mtime unchanged)",
              claude_json.stat().st_mtime_ns == before_mtime)
        check("nothing else appeared beside it in HOME",
              sorted(p.name for p in Path(tmp).iterdir()) == [".claude.json", ".vori"],
              sorted(p.name for p in Path(tmp).iterdir()))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main() -> int:
    failed = _results.count(False)
    print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
