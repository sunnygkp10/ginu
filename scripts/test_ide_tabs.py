"""T26 — several tabs on one folder, in the engine (design §12).

The list is the folder's open `ide` records; these tests drive the pool with
the same fake bridge as `test_ide_worker.py`.

Run:  python scripts/test_ide_tabs.py   (or pytest)
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_ide_worker import (FakeBridge, FakeTurn, _Clock, _wait,  # noqa: E402
                             with_env)
from vori import tasks, workers  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.state import runtime as _state_runtime  # noqa: E402


def _new(pool, folder):
    ok, _, data = pool.ide_new_tab(folder)
    assert ok
    return data["tab"]["id"]


def _say(pool, tab, text, turn="ok"):
    """`turn`: the reply, or None for a turn that never ends. The worker is
    fetched first because restoring a parked tab builds a throwaway bridge
    that would otherwise claim the fake turn."""
    pool.get(tab)
    FakeBridge.next_turn = FakeTurn(turn) if turn is not None else None
    return pool.ide_say(tab, text)


def _sent():
    return sum(len(b.sent) for b in FakeBridge.instances)


def _settled(w):
    return w.rec.status == tasks.IDLE and not w._watching


def _verb(pool, turn="ok", **req):
    for r in pool.store.all():          # restore parked tabs first (see _say)
        if r.kind == workers.IDE_KIND:
            pool.get(r.label)
    FakeBridge.next_turn = FakeTurn(turn) if turn is not None else None
    return workers.VerbServer(pool)._dispatch({"verb": "send", **req})


@with_env
def test_three_tabs_on_one_folder_get_distinct_ids_and_labels(env):
    pool, folder, _, _ = env
    ids = [_new(pool, folder) for _ in range(3)]
    slug = workers._folder_slug(folder)
    assert ids == [f"vscode-{slug}-{n}" for n in (1, 2, 3)]
    assert len({pool.store.load(i).run_id for i in ids}) == 3
    assert [r.label for r in pool.ide_tabs(folder)] == ids


@with_env
def test_a_label_number_is_never_reused_after_close(env):
    pool, folder, _, _ = env
    a, b = _new(pool, folder), _new(pool, folder)
    assert pool.ide_close(b) == (True, "closed")
    assert pool.store.load(b).status == tasks.DONE
    assert [r.label for r in pool.ide_tabs(folder)] == [a]
    assert _new(pool, folder).endswith("-3")


@with_env
def test_a_restart_restores_the_list_in_order_all_parked(env):
    pool, folder, _, _ = env
    ids = [_new(pool, folder) for _ in range(11)]    # past one digit: 10 > 9
    pool.ide_rename(ids[1], "second")
    assert _say(pool, ids[2], "hello")[0]
    assert _wait(lambda: _settled(pool.get(ids[2])))
    _state_runtime.reset()
    pool2 = workers.WorkerPool(on_event=lambda *a: None,
                               store=tasks.TaskStore(root=pool.store.root))
    pool2.reconcile()
    ok, _, data = pool2.ide_open(folder)
    assert ok
    assert [t["id"] for t in data["tabs"]] == ids
    assert {t["status"] for t in data["tabs"]} == {tasks.PARKED}
    assert data["tabs"][1]["title"] == "second"
    assert pool2.workers == {}


@with_env
def test_the_title_comes_from_the_first_message_and_is_cut(env):
    pool, folder, _, _ = env
    a, b = _new(pool, folder), _new(pool, folder)
    _say(pool, a, "fix the flaky login test in the auth module please now")
    title = pool.store.load(a).title
    assert title == "fix the flaky login test in the" and len(title) <= 32
    # a second message does not retitle; a rename wins and sticks
    assert _wait(lambda: _settled(pool.get(a)))
    _say(pool, a, "something else entirely")
    assert pool.store.load(a).title == title
    pool.ide_rename(b, "mine")
    _say(pool, b, "later words")
    assert pool.store.load(b).title == "mine"
    assert workers.tab_title("x" * 80) == "x" * 32


@with_env
def test_a_seventh_live_tab_parks_the_oldest_idle_one(env):
    pool, folder, mp, _ = env
    fc = _Clock(mp)
    tabs = []
    for _ in range(CFG.IDE_CAP):
        t = _new(pool, folder)
        assert _say(pool, t, "hi")[0]
        assert _wait(lambda: _settled(pool.get(t)))
        tabs.append(t)
        fc.advance(10)          # tabs[0] has been idle longest
    seventh = _new(pool, folder)
    assert _say(pool, seventh, "one more") == (True, "sent")
    assert pool.store.load(tabs[0]).status == tasks.PARKED
    assert all(pool.store.load(t).status == tasks.IDLE for t in tabs[1:])
    live = [w for w in pool.workers.values()
            if w.alive and w.rec.status in tasks.LIVE_STATES]
    assert len(live) == CFG.IDE_CAP


@with_env
def test_six_busy_tabs_queue_the_seventh_message_until_one_settles(env):
    pool, folder, _, _ = env
    busy = []
    for _ in range(CFG.IDE_CAP):
        t = _new(pool, folder)
        assert _say(pool, t, "long job", turn=None)[0]     # never ends
        busy.append(t)
    assert all(pool.store.load(t).status == tasks.RUNNING for t in busy)
    seventh = _new(pool, folder)
    n_sent = _sent()
    assert pool.ide_say(seventh, "waiting") == (True, "queued")
    assert _sent() == n_sent            # nothing reached a process
    assert pool.store.load(seventh).status == tasks.PARKED
    assert all(pool.store.load(t).status == tasks.RUNNING for t in busy)
    notes = [ln["text"] for ln in pool.get(seventh).lines]
    assert any("chats are working" in t for t in notes)
    # one finishes: its turn ends, and the queued message starts
    FakeBridge.next_turn = FakeTurn("ok")
    pool.get(busy[0]).bridge.turn = FakeTurn("done")
    assert _wait(lambda: pool.store.load(busy[0]).status == tasks.PARKED
                 and pool.store.load(seventh).status != tasks.PARKED, 5)
    assert FakeBridge.instances[-1].sent[-1].endswith("waiting")


@with_env
def test_the_folder_label_refuses_with_two_tabs_and_delivers_with_one(env):
    pool, folder, _, _ = env
    slug = workers._folder_slug(folder)
    label = f"vscode-{slug}"
    a = _new(pool, folder)
    r = _verb(pool, label=label, text="hello")
    assert r["ok"] is True, r
    assert FakeBridge.instances[-1].sent[-1].endswith("hello")
    assert _wait(lambda: _settled(pool.get(a)))
    b = _new(pool, folder)
    pool.ide_rename(a, "the first one")
    before = _sent()
    r = _verb(pool, label=label, text="who gets this")
    assert r["ok"] is False
    assert a in r["error"] and b in r["error"] and "the first one" in r["error"]
    assert _sent() == before
    assert pool.store.load(b).status == tasks.PARKED
    # an exact tab label still delivers
    assert _verb(pool, label=b, text="you")["ok"] is True
    # and a closed tab leaves the folder label unambiguous again
    assert _wait(lambda: _settled(pool.get(b)))
    pool.ide_close(a)
    assert _verb(pool, label=label, text="now me")["ok"] is True
    assert FakeBridge.instances[-1].sent[-1].endswith("now me")


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok    {name}")
            except BaseException as e:      # noqa: BLE001
                failed += 1
                print(f"FAIL    {name}: {type(e).__name__}: {e}")
    sys.exit(1 if failed else 0)
