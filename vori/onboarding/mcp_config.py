"""vori's own MCP config file for the Claude CLI (tool-readiness brief, task 4).

vori's default toolkit (browsing today) reaches a Claude session through a
file vori owns, passed as `--mcp-config <file>` by `cli_bridge._argv` to the
main session and to workers — never through `~/.claude.json`, which is the
user's and is reconciled with the vault by `claude_mcp.py` (brief §2.1: a
server written there would be adopted into the vault and could replicate to
machines with no `npx`). There is no `--strict-mcp-config` beside it, so the
user's own servers still load. One-shots (`oneshot.py`, `summarize.py`)
never get it: they run with zero MCP on purpose.

What goes in, read from the manifest and fresh detection, never cached:

- every tool with an `mcp` block that a capability usable on Claude needs;
- only when everything else that capability needs is present here — the
  tool's own `needs`, the capability's other `needs`, and one of its
  `needs_any`. The MCP tool's own `mcp-present` probe is not asked: it
  answers "the user already has it", which is the next rule;
- never when the user's Claude user scope already has a server of that
  name (`claude_mcp.read_user_scope()`), and never the same name twice.
  Which entry wins a clash between the two scopes is unverified, so vori
  never makes one.

The launch line is the manifest's per-platform one (`cmd /c npx …` on
native Windows, plain `npx` elsewhere). For browsing, an installed Chrome
is preferred over Playwright's own Chromium when both are there — its
alternative's `mcp_args` replace the launch line's `--browser` pair — and
`--browser chromium` stays only when Chromium is the one that satisfies it.

When nothing is needed (a user scope that already has every server, or a
box with no Node), there is **no file**: `ensure()` removes a stale one and
returns None, and the CLI is spawned with no `--mcp-config` at all, exactly
as before this existed.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping

from ..storage import paths
from . import capabilities

log = logging.getLogger(__name__)

#: The only engine this file is for. Codex keeps `mcp_servers={}` by
#: decision (`codex_bridge.py`); Gemini's per-invocation MCP is unverified.
ENGINE = "claude"

FILE_NAME = "claude-mcp.json"


def config_path() -> Path:
    """`~/.vori/state/claude-mcp.json` — vori's own state, resolved per call
    so `VORI_HOME` is honoured."""
    return paths.state() / FILE_NAME


def _read_user_scope() -> Mapping[str, Any]:
    from ..extensions.adapters import claude_mcp
    return claude_mcp.read_user_scope()


def _strip_browser(args: tuple[str, ...]) -> list[str]:
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
            continue
        if a == "--browser":
            skip = True
            continue
        if a.startswith("--browser="):
            continue
        out.append(a)
    return out


def servers(detector: capabilities.Detector, *, platform: str | None = None,
            user_scope: Mapping[str, Any] | None = None,
            manifest: capabilities.Manifest | None = None) -> dict[str, dict]:
    """`{server_name: {"command", "args"}}` vori should add on `platform`.
    `user_scope` defaults to Claude's user-scope servers, read fresh."""
    m = manifest or capabilities.default()
    key = platform or capabilities.platform_key()
    taken = set(user_scope if user_scope is not None else _read_user_scope())
    present: dict[str, bool] = {}

    def has(tid: str) -> bool:
        if tid not in present:
            present[tid] = isinstance(m.evaluate_tool(tid, detector, key),
                                      capabilities.Ready)
        return present[tid]

    out: dict[str, dict] = {}
    for cap in m.capabilities:
        if not cap.usable_on(ENGINE):
            continue
        for tid in cap.needs:
            tool = m.tool(tid)
            if tool.mcp is None:
                continue
            name = tool.mcp.server_name
            if name in taken or name in out:
                continue
            launch = tool.mcp.launch_for(key)
            if launch is None:      # no row for this platform: refuse
                continue
            others = [t for t in (*tool.needs, *cap.needs)
                      if t != tid and m.tool(t).mcp is None]
            if not all(has(t) for t in others):
                continue
            args = list(launch.args)
            if cap.needs_any:
                alt = next((a for a in cap.alternatives
                            if a.use in cap.needs_any and key in a.platforms
                            and has(a.use)), None)
                if alt is not None:
                    args = _strip_browser(launch.args) + list(alt.mcp_args)
                elif not any(has(t) for t in cap.needs_any):
                    continue
            out[name] = {"command": launch.command, "args": args}
    return out


def render(found: Mapping[str, Mapping]) -> str:
    return json.dumps({"mcpServers": dict(found)}, indent=2, sort_keys=True) + "\n"


def ensure(*, detector: capabilities.Detector | None = None,
           platform: str | None = None,
           user_scope: Mapping[str, Any] | None = None,
           path: Path | None = None) -> str | None:
    """Rebuild the file from fresh detection; its path, or None when there
    is nothing to add (and then no file). Never raises: a failure is logged
    and reads as "no vori servers", so a session always starts."""
    target = path or config_path()
    try:
        if detector is None:
            from .capability_detect import RealDetector
            detector = RealDetector()
        found = servers(detector, platform=platform, user_scope=user_scope)
        if not found:
            if target.exists():
                target.unlink()
            return None
        text = render(found)
        try:
            if target.read_text(encoding="utf-8") == text:
                return str(target)
        except OSError:
            pass
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
        return str(target)
    except Exception:   # noqa: BLE001 — degrade to no vori servers, never crash a spawn
        log.warning("Ginu MCP config not built; spawning without it", exc_info=True)
        return None
