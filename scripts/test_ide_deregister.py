"""A closed VS Code window takes its chats off every list.

Today a tab outlives its window as an idle chat — in the chat strip, on the
orbit's dock, on the board, in the main brain's marker, and in the agents
slice behind the System overview. Presence is a lease the window renews with
`ide_alive` (every ~15 s); `ide_detach` (the extension's deactivate) ends it
at once, and a killed editor simply stops beating. Once a folder has had no
window for the lease plus the grace, its open chats are closed through
`ide_close` — one door, so every surface that reads a record or the `ide`
slice drops it together. A chat mid-turn is left to finish.

Run:  python scripts/test_ide_deregister.py   (or pytest)
"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_ide_wire import rig  # noqa: E402
from test_ide_worker import _Clock  # noqa: E402
from vori import tasks  # noqa: E402
from vori.config import CFG  # noqa: E402

LEASE = CFG.IDE_WINDOW_LEASE_S
GRACE = CFG.IDE_DEREGISTER_GRACE_S


def _clock(r) -> _Clock:
    clk = _Clock(r.mp)
    r.pool._ide_boot_at = clk.t      # the pool was built before the fake clock
    return clk


def _agents_slice(r) -> dict:
    c = r.client()
    c.send({"type": "have", "versions": {}})
    hello = c.recv()
    return (hello["state"].get("agents") or {}).get("agents", {})


def _everywhere_gone(r, tab: str) -> None:
    """Every surface that listed the chat, asked directly."""
    assert r.pool.ide_tabs(r.folder) == [], "the chat strip / folder list"
    assert tab not in r.slice(), "the ide slice: orbit dock, board group, VS Code chip"
    assert r.pool.ide_marker() == "", "the main brain's VS Code marker"
    assert r.pool.store.load(tab).status in tasks.CLOSED_STATES, "the task record"
    row = _agents_slice(r).get(tab)
    assert row is None or row["status"] in tasks.CLOSED_STATES, (
        f"the agents slice behind the System overview still lists it: {row}")
    assert r.act("ide_open", folder=r.folder, tab_id=tab)["ok"] is False, (
        "the closed id must not resolve (and never rebinds)")


def test_a_window_that_keeps_beating_keeps_its_chat():
    with rig() as r:
        clk = _clock(r)
        tab = r.ids()[0]
        for _ in range(10):
            assert r.act("ide_alive", win="w1", folder=r.folder)["ok"]
            clk.advance(15)
            assert r.pool.ide_presence_sweep() == []
        assert [x.label for x in r.pool.ide_tabs(r.folder)] == [tab]
        assert r.slice()[tab]["connected"] is True


def test_closing_the_window_drops_the_chat_from_every_surface():
    with rig() as r:
        clk = _clock(r)
        tab = r.ids()[0]
        assert r.act("ide_alive", win="w1", folder=r.folder)["ok"]
        assert tab in r.slice()
        assert r.act("ide_detach", win="w1")["ok"]
        # the grace covers a window reload: nothing closes yet, but the dock
        # already sees no window
        assert r.pool.ide_presence_sweep() == []
        assert r.slice()[tab]["connected"] is False
        clk.advance(GRACE + 1)
        assert r.pool.ide_presence_sweep() == [tab]
        _everywhere_gone(r, tab)


def test_a_reload_reattaches_within_the_grace_and_keeps_the_chat():
    with rig() as r:
        clk = _clock(r)
        tab = r.ids()[0]
        r.act("ide_alive", win="old", folder=r.folder)
        r.act("ide_detach", win="old")
        clk.advance(GRACE - 5)
        r.act("ide_alive", win="new", folder=r.folder)
        clk.advance(GRACE)
        assert r.pool.ide_presence_sweep() == []
        assert [x.label for x in r.pool.ide_tabs(r.folder)] == [tab]


def test_a_killed_editor_is_caught_by_the_heartbeat_timeout():
    with rig() as r:
        clk = _clock(r)
        tab = r.ids()[0]
        r.act("ide_alive", win="w1", folder=r.folder)
        clk.advance(LEASE - 1)
        assert r.pool.ide_presence_sweep() == [], "still inside the lease"
        clk.advance(2 + GRACE)
        assert r.pool.ide_presence_sweep() == [tab]
        _everywhere_gone(r, tab)


def test_a_chat_that_was_never_attached_ages_out_after_a_restart():
    with rig() as r:
        clk = _clock(r)
        tab = r.ids()[0]           # persisted, but no window has spoken since boot
        clk.advance(LEASE + GRACE + 1)
        assert r.pool.ide_presence_sweep() == [tab]
        _everywhere_gone(r, tab)


def test_one_window_left_on_the_folder_keeps_the_chats():
    with rig() as r:
        clk = _clock(r)
        tab = r.ids()[0]
        r.act("ide_alive", win="a", folder=r.folder)
        r.act("ide_alive", win="b", folder=r.folder)
        r.act("ide_detach", win="a")
        clk.advance(GRACE + LEASE - 1)
        r.act("ide_alive", win="b", folder=r.folder)
        assert r.pool.ide_presence_sweep() == []
        assert [x.label for x in r.pool.ide_tabs(r.folder)] == [tab]


def test_a_chat_mid_turn_is_left_to_finish():
    with rig() as r:
        clk = _clock(r)
        tab = r.ids()[0]
        w = r.pool.get(tab)
        w.rec.status = tasks.RUNNING
        clk.advance(LEASE + GRACE + 1)
        assert r.pool.ide_presence_sweep() == []
        assert r.pool.get(tab).rec.status == tasks.RUNNING
        w.rec.status = tasks.IDLE
        assert r.pool.ide_presence_sweep() == [tab]


def test_the_extensions_deactivate_route_ends_the_lease():
    with rig() as r:
        clk = _clock(r)
        tab = r.ids()[0]
        r.act("ide_alive", win="sess-1", folder=r.folder)
        req = urllib.request.Request(
            f"http://127.0.0.1:{r.server.port}/ide-detach?win=sess-1", method="POST")
        with urllib.request.urlopen(req, timeout=3) as resp:
            assert resp.status == 204
        clk.advance(GRACE + 1)
        assert r.pool.ide_presence_sweep() == [tab]
        _everywhere_gone(r, tab)


def test_the_route_refuses_a_foreign_origin():
    with rig() as r:
        r.ids()
        req = urllib.request.Request(
            f"http://127.0.0.1:{r.server.port}/ide-detach?win=x", method="POST",
            headers={"Origin": "https://evil.example"})
        try:
            urllib.request.urlopen(req, timeout=3)
        except urllib.error.HTTPError as e:
            assert e.code == 403
        else:
            raise AssertionError("a foreign origin must not end a lease")


def main() -> int:
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                import traceback
                traceback.print_exc()
                print(f"  FAIL {name}: {e}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
