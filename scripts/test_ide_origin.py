"""T14 — origin routing: a lane a VS Code tab spawned reports to that tab.

Against a real `WorkerPool` (fake bridge) and a real `VoiceSession`'s
`_on_worker_event`, with the pool's events wired into the session the way
`start()` wires them. What each test pins, and the refusal it is the other
side of:
  * a lane spawned from a tab's env carries `ide:<tab>`; a tab id that does
    not resolve REFUSES the spawn rather than making an origin-less lane
    (whose news would then be spoken);
  * its finish is a line in that tab and nothing in the main outbound;
  * its ask appears with the origin, waiting in VS Code (no fallback);
  * with no client for two minutes (fake clock) the ask is the app's;
  * after the tab closes its news reaches the app, labelled.

Run:  python scripts/test_ide_origin.py   (or pytest)
"""
from __future__ import annotations

import contextlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_ide_wire import rig  # noqa: E402  (sets the env the session needs)
from test_ide_worker import FakeBridge  # noqa: E402

from vori import clock, origin, taskctl, tasks  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.state import runtime  # noqa: E402


class Fixture:
    def __init__(self, r):
        self.r = r
        self.pool, self.sess = r.pool, r.sess
        self.tab = r.ids()[0]
        self.now = [1000.0]
        # events from every worker the pool builds go to the session
        r.pool.on_event = r.sess._on_worker_event
        r.mp.setattr(clock, "now", lambda: self.now[0])
        r.mp.setattr(r.pool, "_make_worktree", lambda *a, **k: ("", "", ""))

    def spawn(self, label="port-tests", ide=None):
        ok, got = self.pool.spawn(label, "port the tests",
                                  ide=self.tab if ide is None else ide)
        assert ok, got
        return self.pool.get(got)

    def tab_lines(self):
        return self.r.slice()[self.tab]["lines"]

    def outbound(self):
        return [i.text for i in self.sess._outbound.snapshot()]

    def asks(self):
        snap, _ = runtime.get().store.snapshot("permissions")
        return snap["pending"]

    def ask(self, w, rid="rq1"):
        w.gate.handle(rid, "Bash", {"command": "git push origin main"})
        assert w.gate.pending is not None, "the push should park as an ask"


@contextlib.contextmanager
def fx():
    with rig() as r:
        yield Fixture(r)


def test_a_lane_spawned_with_vori_ide_set_carries_the_origin():
    with fx() as f:
        w = f.spawn()
        assert w.rec.origin == f"ide:{f.tab}", w.rec.origin
        assert f.pool.store.load(w.rec.label).origin == f"ide:{f.tab}"
        assert f.pool.get(f.tab).rec.origin == "", "a tab itself has none"
        assert w.rec.kind == "", "and it is still a lane"


def test_the_tab_process_is_given_its_id_and_taskctl_sends_it():
    with fx() as f:
        f.pool.get(f.tab).send_message("hello")
        env = FakeBridge.instances[-1].kw["env_extra"]
        assert env["VORI_IDE"] == f.tab, env
        lane = f.spawn()
        assert "VORI_IDE" not in FakeBridge.instances[-1].kw["env_extra"], (
            "a lane does not inherit the id; only a tab's process has it")
        sent = {}
        import os
        os.environ["VORI_IDE"] = f.tab
        try:
            taskctl_payload = _taskctl_spawn_payload(sent)
        finally:
            del os.environ["VORI_IDE"]
        assert taskctl_payload.get("ide") == f.tab, taskctl_payload
        assert "ide" not in _taskctl_spawn_payload({}), (
            "no env, no origin claimed")
        assert lane


def _taskctl_spawn_payload(_unused) -> dict:
    captured = {}
    orig = taskctl.request
    taskctl.request = lambda payload, *a, **k: (
        captured.update(payload) or {"ok": True, "label": "x"})
    try:
        taskctl.main(["spawn", "--title", "t", "lane-a", "do", "it"])
    finally:
        taskctl.request = orig
    return captured


def test_a_tab_id_that_does_not_resolve_refuses_the_spawn():
    with fx() as f:
        before = len(f.pool.store.all())
        for bad in ("vscode-proj-99", "../x", "vscode-proj", " "):
            ok, why = f.pool.spawn("lane-x", "do it", ide=bad)
            assert not ok and "no such chat" in why, (bad, ok, why)
        lane = tasks.TaskRecord(label="some-lane", status=tasks.RUNNING)
        f.pool.store.save(lane, reason="test")
        ok, why = f.pool.spawn("lane-y", "do it", ide="some-lane")
        assert not ok, "a lane's label is not a tab"
        assert len(f.pool.store.all()) == before + 1, "nothing was minted"


def test_finished_goes_to_the_tab_and_not_the_outbound():
    with fx() as f:
        w = f.spawn()
        f.sess._on_worker_event("finished", w.rec,
                                "Ported 14 files.\nNEWS: tests ported, 14 files")
        texts = [ln["text"] for ln in f.tab_lines() if ln["kind"] == "system"]
        assert len(texts) == 1 and "port-tests" in texts[0] and "finished" in texts[0], texts
        assert f.outbound() == [], f"the voice must not hear it: {f.outbound()}"


def test_a_lane_no_tab_spawned_still_goes_to_the_outbound():
    with fx() as f:
        ok, label = f.pool.spawn("plain", "do it")
        assert ok
        f.sess._on_worker_event("finished", f.pool.get(label).rec, "NEWS: done")
        assert len(f.outbound()) == 1 and "'plain' task finished" in f.outbound()[0]
        assert f.tab_lines() == []


def test_its_ask_appears_with_the_origin_and_waits_in_vscode():
    with fx() as f:
        w = f.spawn()
        f.ask(w)
        ask = f.asks()[0]
        assert ask["agent"] == w.rec.label
        assert ask["origin"] == f"ide:{f.tab}", ask
        assert ask["fallback"] is False, "answered in the tab, not the app"
        assert any("needs permission" in ln["text"] for ln in f.tab_lines()
                   if ln["kind"] == "system"), f.tab_lines()
        assert f.outbound() == [], "and the voice is not asked"


def test_after_two_minutes_with_no_client_the_ask_is_the_apps():
    with fx() as f:
        w = f.spawn()
        tab = f.pool.get(f.tab)
        f.ask(w)
        tab.set_client(False)                      # gone at t=1000
        f.now[0] += CFG.IDE_ASK_FALLBACK_S - 1
        assert f.pool.lane_fallback_sweep() == [], "119 s is not two minutes"
        assert f.asks()[0]["fallback"] is False and f.outbound() == []
        f.now[0] += 1
        assert f.pool.lane_fallback_sweep() == [w.rec.label]
        assert f.asks()[0]["fallback"] is True, "actionable in the app now"
        out = f.outbound()
        assert len(out) == 1 and "needs permission" in out[0], out
        assert f.pool.lane_fallback_sweep() == [], "moved once, not every tick"
        assert len(f.outbound()) == 1


def test_a_client_that_comes_back_in_time_keeps_the_ask_in_the_tab():
    with fx() as f:
        w = f.spawn()
        tab = f.pool.get(f.tab)
        f.ask(w)
        tab.set_client(False)
        f.now[0] += CFG.IDE_ASK_FALLBACK_S - 5
        tab.set_client(True)
        f.now[0] += 600
        assert f.pool.lane_fallback_sweep() == []
        assert f.asks()[0]["fallback"] is False and f.outbound() == []


def test_after_the_tab_closes_its_news_reaches_the_app_with_the_label():
    with fx() as f:
        w = f.spawn()
        assert f.r.act("ide_close", tab_id=f.tab)["ok"]
        f.sess._on_worker_event("finished", w.rec, "NEWS: tests ported")
        out = f.outbound()
        assert len(out) == 1, out
        assert out[0].startswith(origin.CLOSED_TAB_LABEL), out
        assert "'port-tests' task finished" in out[0]
        assert origin.CLOSED_TAB_LABEL == "from a closed VS Code chat"


def test_a_closed_tabs_ask_is_the_apps_with_buttons_and_the_label():
    with fx() as f:
        w = f.spawn()
        f.ask(w)
        assert f.r.act("ide_close", tab_id=f.tab)["ok"]
        f.sess._on_worker_event("permission_ask", w.rec, "push to origin main")
        assert f.asks()[0]["fallback"] is True
        out = f.outbound()
        assert out and out[-1].startswith(origin.CLOSED_TAB_LABEL), out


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
