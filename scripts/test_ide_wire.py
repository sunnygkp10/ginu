"""T13 — the VS Code tabs on the wire: the `ide` slice and the `ide_*` acts,
over a real socket, against a real `VoiceSession`'s act table and a real
`WorkerPool` with a fake bridge.

What each test pins, and the refusal it is the other side of:
  * the folder's tab list is the pool's, not the client's — twice the same;
  * an id that does not resolve refuses and never mints, never widens;
  * `ide_say` is one tab's composer, not the main session's input;
  * an edit line carries the file and the line to open.

Run:  python scripts/test_ide_wire.py   (or pytest)
"""
from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# `VoiceSession.__init__` reads machine state under `paths.home()`.
os.environ.setdefault("VORI_HOME", os.path.join(
    tempfile.mkdtemp(prefix="vori-idewire-"), "home"))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True
CFG.ADDRESSING = False

from vori import activity, tasks, workers  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402

from test_ide_worker import FakeBridge, FakeTurn, _rows, _wait, env_ctx  # noqa: E402
from test_state_server import TestClient  # noqa: E402


class Rig:
    def __init__(self, pool, folder, sess, server, mp):
        self.pool, self.folder, self.sess, self.server, self.mp = (
            pool, folder, sess, server, mp)
        self.calls: list[str] = []
        self._n = 0
        self._clients: list[TestClient] = []

    def client(self) -> TestClient:
        c = TestClient(self.server.port)
        self._clients.append(c)
        return c

    def act(self, name: str, c: TestClient | None = None, **params) -> dict:
        c = c or self.client()
        self._n += 1
        rid = f"r{self._n}"
        c.send({"type": "act", "act": name, "rid": rid, **params})
        deadline = time.time() + 5
        while time.time() < deadline:
            msg = c.recv()
            if msg is None:
                break
            if msg.get("type") == "ack" and msg.get("rid") == rid:
                return msg
        raise AssertionError(f"no ack for {name}")

    def slice(self) -> dict:
        """The `ide` slice as a fresh client's hello carries it."""
        c = self.client()
        c.send({"type": "have", "versions": {}})
        hello = c.recv()
        assert hello and hello["type"] == "hello", hello
        return (hello["state"].get("ide") or {}).get("tabs", {})

    def ids(self, folder=None) -> list[str]:
        ack = self.act("ide_open", folder=folder or self.folder)
        assert ack["ok"], ack
        return [t["id"] for t in ack["data"]["tabs"]]


@contextlib.contextmanager
def rig():
    with env_ctx() as (pool, folder, mp, _events):
        rt = runtime.get()
        server = StateServer(rt, Relay(rt), port=0)
        sess = VoiceSession()
        sess._pool = pool
        r = Rig(pool, folder, sess, server, mp)
        # Anything the main session would do with typed text is recorded:
        # a tab's message must reach none of it.
        for name in ("_on_keystroke", "_on_typed_line", "_leave_landing"):
            mp.setattr(sess, name, lambda *a, _n=name, **k: r.calls.append(_n))
        sess._state_register_acts(server)
        try:
            yield r
        finally:
            for c in r._clients:
                c.close()
            for w in list(pool.workers.values()):
                with contextlib.suppress(Exception):
                    w._stop_process()
            server.stop()


def test_same_folder_gives_the_same_tab_list_twice():
    with rig() as r:
        a = r.act("ide_open", folder=r.folder)
        b = r.act("ide_open", folder=r.folder)
        assert a["ok"] and b["ok"], (a, b)
        assert len(a["data"]["tabs"]) == 1, "the first open mints one tab"
        assert a["data"]["tabs"] == b["data"]["tabs"], (
            "a second window on the folder sees the same tab, not a new one")
        assert a["data"]["tabs"][0]["id"].startswith("vscode-proj-")
        assert len(r.pool.ide_tabs(r.folder)) == 1


def test_new_tab_adds_exactly_one_with_a_fresh_id():
    with rig() as r:
        first = r.ids()
        ack = r.act("ide_new_tab", folder=r.folder)
        assert ack["ok"], ack
        assert len(ack["data"]["tabs"]) == 2
        new = ack["data"]["tab"]["id"]
        assert new not in first
        assert r.ids() == first + [new], "order is creation order"
        assert set(r.slice()) == set(first + [new]), (
            "both tabs are in the ide slice a client is handed")
        # a closed tab's number is not handed out again
        assert r.act("ide_close", tab_id=new)["ok"]
        again = r.act("ide_new_tab", folder=r.folder)["data"]["tab"]["id"]
        assert again not in (new, *first), "ids are minted once"


def test_bogus_ids_refuse_and_never_mint_or_widen():
    with rig() as r:
        ids = r.ids()
        before = len(FakeBridge.instances)
        bogus = "vscode-proj-99"
        for name, params in (
                ("ide_say", {"tab_id": bogus, "text": "hi"}),
                ("ide_rename", {"tab_id": bogus, "title": "x"}),
                ("ide_interrupt", {"tab_id": bogus}),
                ("ide_close", {"tab_id": bogus}),
                ("ide_say", {"tab_id": "../x", "text": "hi"}),
                ("ide_say", {"tab_id": "", "text": "hi"}),
                ("ide_say", {"tab_id": "vscode-proj", "text": "hi"}),
                ("show_agent", {"label": bogus})):
            ack = r.act(name, **params)
            assert ack["ok"] is False, (name, params, ack)
        # a stale cached id on open refuses rather than minting a new tab
        ack = r.act("ide_open", folder=r.folder, tab_id=bogus)
        assert ack["ok"] is False and "no open chat" in ack["why"], ack
        assert r.ids() == ids, "nothing was minted by any refusal"
        assert len(FakeBridge.instances) == before, "no process for a refusal"
        # a real tab id from ANOTHER folder does not resolve here either
        other = Path(r.folder).parent / "elsewhere"
        other.mkdir()
        theirs = r.ids(str(other))
        ack = r.act("ide_open", folder=r.folder, tab_id=theirs[0])
        assert ack["ok"] is False, "another folder's tab is not this folder's"
        # a folder that is gone refuses
        ack = r.act("ide_open", folder=str(other / "missing"))
        assert ack["ok"] is False and "no such folder" in ack["why"], ack
        assert r.act("ide_new_tab", folder="")["ok"] is False


def test_say_reaches_that_tabs_bridge_and_not_the_main_session():
    with rig() as r:
        a = r.ids()[0]
        b = r.act("ide_new_tab", folder=r.folder)["data"]["tab"]["id"]
        ack = r.act("ide_say", tab_id=b, text="fix the parser")
        assert ack["ok"], ack
        wb = r.pool.get(b)
        assert _wait(lambda: wb.bridge.sent), "the tab's bridge got a message"
        assert wb.bridge.sent == ["fix the parser"], wb.bridge.sent
        wa = r.pool.get(a)
        assert not getattr(wa.bridge, "sent", []), "the other tab heard nothing"
        assert r.calls == [], (
            f"a tab's message must not enter the main session: {r.calls}")
        lines = r.slice()[b]["lines"]
        assert [(ln["kind"], ln["text"]) for ln in lines][:1] == [
            ("you", "fix the parser")], lines
        assert r.slice()[a]["lines"] == [], "nothing leaked into the other tab"
        assert r.act("ide_say", tab_id=b, text="   ")["ok"] is False


def test_say_in_reply_lines_out_and_sessions_rows_written():
    """A8's engine half over the socket: `ide_say` in, the reply as a line
    in that tab's slice, and both sides in the `sessions` log."""
    with rig() as r:
        tab = r.ids()[0]
        r.pool.get(tab)     # restores the parked record; `_resume` rebuilds
        FakeBridge.next_turn = FakeTurn("the parser is fixed")   # the bridge
        assert r.act("ide_say", tab_id=tab, text="fix the parser")["ok"]
        assert _wait(lambda: any(ln["kind"] == "claude"
                                 for ln in r.slice()[tab]["lines"])), (
            "the reply never reached the tab's lines")
        lines = r.slice()[tab]["lines"]
        assert [(ln["kind"], ln["text"]) for ln in lines] == [
            ("you", "fix the parser"), ("claude", "the parser is fixed")]
        assert r.slice()[tab]["status"] == "idle"
        rows = [x for x in _rows(r.pool)
                if x.get("session") == f"ide-{tab}" and "who" in x]
        assert [(x["who"], x.get("via")) for x in rows] == [
            ("user", "vscode"), ("vori", "vscode")], rows


def test_an_edit_line_carries_path_and_line():
    with rig() as r:
        tab = r.ids()[0]
        assert r.act("ide_say", tab_id=tab, text="go")["ok"]
        w = r.pool.get(tab)
        assert _wait(lambda: w.bridge.sent)
        target = os.path.join(r.folder, "src", "a.ts")
        # the touch set is fed from the tool call, before the write (T15)
        w.bridge.kw["on_tool_use"]("Edit", {"file_path": target})
        # two hunks: the link must open at the FIRST one's newStart
        w.bridge.kw["on_tool_result"]({
            "filePath": target, "oldString": "a", "newString": "b",
            "structuredPatch": [
                {"oldStart": 40, "newStart": 42, "oldLines": 2, "newLines": 3,
                 "lines": [" ctx", "-old", "+new", "+more"]},
                {"oldStart": 90, "newStart": 93, "oldLines": 1, "newLines": 1,
                 "lines": ["-x", "+y"]}]})
        line = [ln for ln in r.slice()[tab]["lines"] if ln["kind"] == "tool"]
        assert len(line) == 1, line
        assert line[0]["path"] == target and line[0]["line"] == 42, line[0]
        assert "src/a.ts" in line[0]["text"] and "+3" in line[0]["text"]
        assert r.slice()[tab]["touching"] == [os.path.realpath(target)]
        # the file changed on disk under the worker (`userModified`, A11):
        # the line says so, and still links
        w.bridge.kw["on_tool_result"]({
            "filePath": target, "userModified": True,
            "structuredPatch": [{"newStart": 5, "lines": ["+z"]}]})
        last = [ln for ln in r.slice()[tab]["lines"] if ln["kind"] == "tool"][-1]
        assert "you edited this too" in last["text"] and last["line"] == 5, last
        del w.lines[-1]
        w._changed()
        # a read is not an edit and gets no link
        w.bridge.kw["on_tool_result"](
            {"type": "text", "file": {"filePath": target, "numLines": 9}})
        assert len([ln for ln in r.slice()[tab]["lines"]
                    if ln["kind"] == "tool"]) == 1


def test_activity_keeps_each_hunks_new_start():
    e = activity.summarise({"filePath": "/x/a.py", "structuredPatch": [
        {"newStart": 7, "lines": ["+a"]}, {"newStart": 30, "lines": ["-b"]}]})
    assert e.starts == [7, 30] and e.line == 7
    assert activity.summarise({"filePath": "/x/a.py", "content": "hi"}).line == 0


def test_rename_interrupt_and_close():
    with rig() as r:
        tab = r.ids()[0]
        ack = r.act("ide_rename", tab_id=tab, title="  parser   fix ")
        assert ack["ok"] and r.slice()[tab]["title"] == "parser fix", ack
        assert r.act("ide_rename", tab_id=tab, title="  ")["ok"] is False
        assert r.act("ide_interrupt", tab_id=tab)["ok"] is False, (
            "an idle tab has nothing to interrupt")
        assert r.act("ide_say", tab_id=tab, text="go")["ok"]
        w = r.pool.get(tab)
        assert _wait(lambda: w.rec.status == tasks.RUNNING)
        assert r.act("ide_interrupt", tab_id=tab)["ok"]
        ack = r.act("ide_close", tab_id=tab)
        assert ack["ok"] is False and "mid-turn" in ack["why"], ack
        assert r.act("ide_close", tab_id=tab, stop=True)["ok"]
        assert r.pool.store.load(tab).status == tasks.DONE
        assert tab not in r.slice(), "a closed tab leaves the slice"
        assert tab not in r.ids(), "...and the folder's list"
        assert r.act("ide_say", tab_id=tab, text="again")["ok"] is False


def test_a_lane_label_is_not_a_tab_on_any_tab_act():
    """`_ide_tab` resolves IDE tabs only: a lane's label handed in as a
    tab_id refuses on every act and reaches no worker."""
    with rig() as r:
        tab = r.ids()[0]
        lane = tasks.TaskRecord(label="fix-router", prompt="fix it",
                                status=tasks.RUNNING)
        r.pool.store.save(lane, reason="test")
        before = len(FakeBridge.instances)
        for name, params in (
                ("ide_say", {"tab_id": lane.label, "text": "hi"}),
                ("ide_rename", {"tab_id": lane.label, "title": "x"}),
                ("ide_interrupt", {"tab_id": lane.label}),
                ("ide_close", {"tab_id": lane.label, "stop": True})):
            ack = r.act(name, **params)
            assert ack["ok"] is False, (name, ack)
            assert "no such chat" in ack["why"], (name, ack)
        rec = r.pool.store.load(lane.label)
        assert rec.status == tasks.RUNNING and rec.title != "x", (
            "the lane was left exactly as it was")
        assert len(FakeBridge.instances) == before
        assert tab in r.ids(), "the real tab is untouched"


def test_ide_focus_over_the_wire_orders_against_an_onset():
    """T32: the act is on the table, feeds the session's log, and a report
    stamped after onset does not change what onset saw."""
    with rig() as r:
        tab = r.ids()[0]
        onset = time.time()
        a = r.act("ide_focus", focused=True, tab=tab, ts=(onset - 2) * 1000)
        b = r.act("ide_focus", focused=False, tab=tab, ts=(onset + 1) * 1000)
        assert a["ok"] and b["ok"], (a, b)
        log = r.sess._ide_focus
        assert log.focused_tab_at(onset) == tab
        assert log.focused_tab_at(onset + 2) is None
        bad = r.act("ide_focus", focused="yes", tab=tab, ts=1)
        assert bad["ok"] is False, bad
        assert r.calls == [], (
            "focus is no input to the main session")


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
