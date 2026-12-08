"""T18 — a standing grant records where it was made.

`Grants` writes `[origins]` beside its three lists: `<tier>:<name>` ->
`ide:<tab id>` or `app`. A grant with no record has no entry (the web list
says "origin not recorded" rather than guessing), revoking drops the entry,
and a hand-edited origin that is not `app` / `ide:<id>` is never written back.

Run:  python scripts/test_grant_origins.py   (or pytest)
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import permissions as P  # noqa: E402


def _grants():
    td = tempfile.mkdtemp()
    return P.Grants(path=os.path.join(td, "grants.toml"))


def test_each_tier_records_its_origin():
    g = _grants()
    assert g.add("commit", origin="ide:vscode-site-1")
    assert g.add_tool("mcp__local__read", origin="app")
    assert g.add_server("local", origin="ide:vscode-site-2")
    assert P.Grants(path=g.path).origins() == {
        "class:commit": "ide:vscode-site-1",
        "tool:mcp__local__read": "app",
        "server:local": "ide:vscode-site-2",
    }


def test_no_origin_given_means_app():
    g = _grants()
    g.add_tool("mcp__local__read")
    assert g.origins() == {"tool:mcp__local__read": "app"}


def test_revoke_drops_the_record_and_keeps_the_others():
    g = _grants()
    g.add_tool("mcp__a__x", origin="ide:t1")
    g.add_tool("mcp__a__y", origin="ide:t2")
    g.remove_tool("mcp__a__x")
    assert g.origins() == {"tool:mcp__a__y": "ide:t2"}


def test_a_grant_typed_by_hand_has_no_record():
    g = _grants()
    Path(g.path).write_text('grants = ["commit"]\nservers = []\ntools = []\n')
    assert g.origins() == {}
    g.add_tool("mcp__a__x", origin="ide:t1")
    assert "class:commit" not in g.origins()


def test_an_unsafe_origin_is_not_written():
    g = _grants()
    g.add_tool("mcp__a__x", origin='ide:x"\ntools = ["Bash"]')
    assert g.active_tools() == ["mcp__a__x"]
    assert g.origins() == {}


def _always(origin: str):
    from vori.config import CFG
    td = tempfile.mkdtemp()
    CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
    g = P.Grants(path=os.path.join(td, "grants.toml"))
    gate = P.PermissionGate(lambda *a, **k: None,
                            "/Users/alex/code/ginu/.worktrees/auth",
                            label="vscode-site-1", grants=g, origin=origin)
    gate.handle("t1", "mcp__chrome-devtools__evaluate_script", {})
    gate.resolve(True, always=P.GRANT_TOOL)
    return g


def test_always_allow_in_a_tab_stamps_that_tab():
    g = _always("ide:vscode-site-1")
    assert g.origins() == {
        "tool:mcp__chrome-devtools__evaluate_script": "ide:vscode-site-1"}


def test_always_allow_without_an_origin_is_the_app():
    g = _always("")
    assert g.origins() == {"tool:mcp__chrome-devtools__evaluate_script": "app"}


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
