#!/usr/bin/env python3
"""extensions/27 — keeping Claude Code in sync
(`vori/extensions/adapters/claude_mcp.py`, Extensions design §7.3, decision
"MCP posture", implementation task 27 `integrationsync`).

Guards, the spec's own list first:
  - `reconcile()` add / remove / adopt scenarios against a faked
    `~/.claude.json`
  - a foreign-config find (Cursor, in this file) is listed by `scan_foreign`
    but never touched by `reconcile`, and is adopted only when
    `adopt_scanned` is called on it by name
  - a version drift on a floating `@latest` server produces the one
    sentence in `said` without touching the definition

Then the things that make those true rather than decorative:
  - user scope only — nothing here ever calls `add`/`remove` for a
    per-project map or a workdir `.mcp.json`
  - a header-authenticated mcp integration is never added, removed or
    replaced — it is named in `blocked` instead, because its credential has
    nowhere to live but the config file itself
  - a definition turned `enabled: false` while its server is still live in
    Claude Code gets removed from Claude Code
  - one server failing to sync does not stop the rest of the pass, and the
    failure is never silently swallowed

Nothing here reads or writes the real `~/.claude.json`, the real Claude
Desktop config, or spawns the real `claude` binary: every file path is
pointed at a scratch temp file via the module's own env overrides, and
every read/write goes through a fake `Runner` that never touches disk or a
subprocess. State lives in a scratch `VORI_HOME`.

Run:  python scripts/test_extensions_integration_sync.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


# ── the fake machine: every file read, every `claude mcp` call ──────────

def make_runner(mod):
    class Fake(mod.Runner):
        def __init__(self) -> None:
            self.claude_json: dict = {}
            self.desktop: dict = {}
            self.cursor: dict = {}
            self.windsurf: dict = {}
            self.workdir_mcp: dict = {}
            self.added: list[tuple[str, dict]] = []
            self.removed: list[str] = []
            self.fail_add: set[str] = set()
            self.fail_remove: set[str] = set()

        def _table(self, path):
            path = str(path)
            return {
                str(mod.claude_json_path()): self.claude_json,
                str(mod.desktop_config_path()): self.desktop,
                str(mod.cursor_config_path()): self.cursor,
                str(mod.windsurf_config_path()): self.windsurf,
                str(mod.workdir_mcp_path()): self.workdir_mcp,
            }.get(path, {})

        def read_json(self, path):
            return self._table(path)

        def add(self, name, spec):
            if name in self.fail_add:
                raise RuntimeError("claude mcp add failed")
            self.added.append((name, dict(spec)))
            servers = self.claude_json.setdefault("mcpServers", {})
            entry = {"type": spec.get("type", "stdio")}
            if spec.get("type", "stdio") == "stdio":
                entry["command"] = spec.get("command", "")
                entry["args"] = list(spec.get("args", []))
            else:
                entry["url"] = spec.get("url", "")
            servers[name] = entry

        def remove(self, name):
            if name in self.fail_remove:
                raise RuntimeError("claude mcp remove failed")
            self.removed.append(name)
            self.claude_json.get("mcpServers", {}).pop(name, None)

    return Fake()


def make_probe_runner(probe_mod):
    class Fake(probe_mod.Runner):
        def __init__(self) -> None:
            self.next_handshake = probe_mod.Handshake(ok=True, server_version="1.0.0")

        def handshake(self, spec, timeout_s, env, headers):
            return self.next_handshake

    return Fake()


PLAYWRIGHT_FIELDS = {
    "name": "Playwright",
    "integration_kind": "mcp",
    "use_when": "browser automation",
    "mcp": {"transport": "stdio", "command": "npx",
            "args": ["-y", "@playwright/mcp@latest"]},
}

HOSTED_FIELDS = {
    "name": "Hosted API",
    "integration_kind": "mcp",
    "use_when": "a hosted MCP server behind an API key",
    "secrets": [{"key": "token", "env_var": "", "required": True,
                 "hint": "from the provider's dashboard"}],
    "mcp": {"transport": "http", "url": "https://example.com/mcp",
            "headers": [{"name": "Authorization", "secret": "token"}]},
}


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        # Belt and braces: even though the fake Runner never touches disk,
        # point every vendor path at a scratch location that does not
        # exist, so a bug that fell back to the real Runner would read
        # nothing rather than the user's own files.
        scratch_vendor = os.path.join(tmp, "vendor")
        os.makedirs(scratch_vendor, exist_ok=True)
        os.environ["VORI_CLAUDE_JSON"] = os.path.join(scratch_vendor, "claude.json")
        os.environ["VORI_CLAUDE_DESKTOP_CONFIG"] = os.path.join(scratch_vendor, "desktop.json")
        os.environ["VORI_CURSOR_MCP_CONFIG"] = os.path.join(scratch_vendor, "cursor.json")
        os.environ["VORI_WINDSURF_MCP_CONFIG"] = os.path.join(scratch_vendor, "windsurf.json")
        os.environ["VORI_WORKDIR_MCP_JSON"] = os.path.join(scratch_vendor, "workdir-mcp.json")

        from vori.extensions import integration_probe as probe_mod
        from vori.extensions import integrations
        from vori.extensions.adapters import claude_mcp
        from vori.state.registry import HandlerError
        from vori.storage import bootstrap
        from vori.storage.writer import VaultWriter

        report = bootstrap.start(skip_lock=True)
        w = VaultWriter(report.vault)
        r = make_runner(claude_mcp)

        # ── add: an enabled definition with no Claude Code entry ─────────
        print("add — an enabled mcp definition absent from Claude Code")
        row = integrations.create_integration(dict(PLAYWRIGHT_FIELDS), writer=w, actor="test")
        result = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("it was added", result["added"] == ["playwright"], result)
        check("the CLI was actually driven", r.added and r.added[0][0] == "playwright", r.added)
        check("nothing was removed or adopted",
              not result["removed"] and not result["adopted"], result)
        check("vori says once what happened", "added 'playwright'" in result["said"], result)

        # calling again is a no-op: it already matches
        again = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("reconciling an already-synced server changes nothing",
              not again["added"] and not again["changed"], again)

        # ── differing: same name, different args → remove then re-add ────
        print("\ndiffer — the vault wins, and vori says once what changed")
        r.claude_json["mcpServers"]["playwright"]["args"] = ["-y", "@playwright/mcp@1.0.0"]
        result = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("it was replaced, not added again",
              result["changed"] == ["playwright"] and not result["added"], result)
        check("remove happened before the re-add",
              r.removed[-1] == "playwright" and r.added[-1][0] == "playwright", (r.removed, r.added))
        check("the live entry now matches the vault definition",
              r.claude_json["mcpServers"]["playwright"]["args"]
              == ["-y", "@playwright/mcp@latest"], r.claude_json)
        check("said it once", result["said"].count("playwright") <= 2, result["said"])

        # ── disabled: vault says off, Claude Code still has it ───────────
        print("\ndisabled — a paused integration has no business staying live")
        integrations.update_integration("playwright", {"enabled": False}, writer=w, actor="test")
        result = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("it was removed from Claude Code",
              result["removed"] == ["playwright"], result)
        check("and is actually gone from the fake config",
              "playwright" not in r.claude_json.get("mcpServers", {}), r.claude_json)
        integrations.update_integration("playwright", {"enabled": True}, writer=w, actor="test")
        claude_mcp.reconcile(writer=w, actor="test", runner=r)  # back in sync for what follows

        # ── adopt: present in Claude Code, absent from the vault ─────────
        print("\nadopt — a server the user added by hand is not vori's to delete")
        r.claude_json.setdefault("mcpServers", {})["handwritten"] = {
            "type": "stdio", "command": "npx", "args": ["-y", "@some/server@latest"]}
        result = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("it was adopted into the vault", result["adopted"] == ["handwritten"], result)
        adopted_row = integrations.get_integration("handwritten")
        check("the vault now has it", adopted_row is not None, adopted_row)
        check("with the mcp shape read back from Claude Code",
              adopted_row and adopted_row["mcp"]["command"] == "npx"
              and adopted_row["mcp"]["args"] == ["-y", "@some/server@latest"], adopted_row)
        check("it was never asked for by voice or the screen — no source claimed",
              adopted_row and adopted_row["source"] is None, adopted_row)
        check("adopting never called remove", "handwritten" not in r.removed, r.removed)

        again = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("the adopted definition is not re-adopted or re-added",
              not again["adopted"] and not again["added"] and not again["changed"], again)

        # ── blocked: a header carries a credential, so it is left alone ──
        print("\nblocked — a header-authenticated server is never auto-synced")
        integrations.create_integration(dict(HOSTED_FIELDS), writer=w, actor="test")
        before_added, before_removed = len(r.added), len(r.removed)
        result = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("it is named in blocked",
              any(b["slug"] == "hosted-api" for b in result["blocked"]), result["blocked"])
        check("and never touched", len(r.added) == before_added
              and len(r.removed) == before_removed, (r.added, r.removed))

        # ── foreign scan: found, listed, never adopted on its own ────────
        print("\nforeign scan — listed, never adopted without being asked")
        r.cursor["mcpServers"] = {"cursor-tool": {"type": "stdio", "command": "cursor-mcp",
                                                  "args": []}}
        found = claude_mcp.scan_foreign(runner=r)
        cursor_hits = [f for f in found if f["where"] == claude_mcp.CURSOR]
        check("the cursor server is found", len(cursor_hits) == 1, found)
        check("named where it came from",
              cursor_hits and cursor_hits[0]["name"] == "cursor-tool", cursor_hits)

        before_added, before_removed = len(r.added), len(r.removed)
        result = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("reconcile never touches a foreign find",
              "cursor-tool" not in [n for n, _ in r.added]
              and len(r.added) == before_added and len(r.removed) == before_removed, r.added)
        check("and never silently adds it to the vault",
              integrations.get_integration("cursor-tool") is None)

        adopted_cursor = claude_mcp.adopt_scanned(cursor_hits[0], writer=w, actor="test")
        check("adopt_scanned brings it in once actually asked",
              adopted_cursor["slug"] == "cursor-tool", adopted_cursor)
        check("with its command carried over",
              adopted_cursor["mcp"]["command"] == "cursor-mcp", adopted_cursor)

        try:
            claude_mcp.adopt_scanned({"name": ""}, writer=w, actor="test")
            check("adopt_scanned refuses a nameless entry", False)
        except HandlerError as e:
            check("adopt_scanned refuses a nameless entry", e.code == "invalid", e.message)

        # ── version drift: noticed, never written into the definition ────
        print("\nversion drift — surfaced once, the definition is untouched")
        pr = make_probe_runner(probe_mod)
        pr.next_handshake = probe_mod.Handshake(ok=True, server_version="1.2.0")
        probe_mod.probe("playwright", reason=probe_mod.SESSION_START, runner=pr)
        before_mcp = dict(integrations.get_integration("playwright")["mcp"])
        result = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("no drift line on the very first observation", "1.2.0" not in result["said"])

        pr.next_handshake = probe_mod.Handshake(ok=True, server_version="1.3.0")
        probe_mod.probe("playwright", reason=probe_mod.SESSION_START, runner=pr)
        result = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("the version change is said once",
              "1.3.0" in result["said"] and "1.2.0" in result["said"], result["said"])
        after_mcp = integrations.get_integration("playwright")["mcp"]
        check("the definition itself never changed", after_mcp == before_mcp, after_mcp)

        # ── errors: one failure never stops the rest of the pass ─────────
        print("\nerrors — named, never silently swallowed, never fatal to a neighbour")
        integrations.create_integration({
            "name": "Flaky",
            "integration_kind": "mcp",
            "use_when": "a server whose CLI call fails",
            "mcp": {"transport": "stdio", "command": "flaky", "args": []},
        }, writer=w, actor="test")
        r.fail_add.add("flaky")
        r.claude_json.setdefault("mcpServers", {})["one-more"] = {
            "type": "stdio", "command": "npx", "args": ["-y", "@another/server@latest"]}
        result = claude_mcp.reconcile(writer=w, actor="test", runner=r)
        check("the failure is named", any("flaky" in e for e in result["errors"]), result)
        check("said out loud too", any("flaky" in ln for ln in [result["said"]]), result["said"])
        check("a sibling server still adopted despite the failure",
              "one-more" in result["adopted"], result)

        print(f"\n{'FAILED' if FAILED else 'all good'} — {FAILED} check(s) failed")
        return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
