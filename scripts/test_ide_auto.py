"""T28 — Auto for a VS Code tab (design §3.5, A18).

Run:  python scripts/test_ide_auto.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_ide_worker import (FakeBridge, FakeTurn, _tab, _turn_log,  # noqa: E402
                             _wait, with_env)
from vori import ide_auto, models, tasks  # noqa: E402
from vori.ide_auto import pick  # noqa: E402

ONE_SMALL = [{"path": "a.py", "lines": 40}]
FOUR_FILES = [{"path": f"f{i}.py", "lines": 5} for i in range(4)]
THREE_FILES = FOUR_FILES[:3]

# text, chips, prev_tier, cold, expected (tier, rule)
RULES = [
    # 1 named
    ("use opus for this", [], None, True, ("deep", "named")),
    ("use sonnet", [], None, True, ("standard", "named")),
    ("quick one: what does x do", [], None, True, ("light", "named")),
    ("think hard about the retry", [], None, True, ("deep", "named")),
    ("ultrathink this", [], None, True, ("apex", "named")),
    ("use fable please", [], None, True, ("apex", "named")),
    ("use opus, rename foo to bar", [], None, True, ("deep", "named")),  # beats 3
    # 2 deep
    ("Traceback (most recent call last):\n  File x", [], None, True, ("deep", "deep")),
    ("panic: runtime error", [], None, True, ("deep", "deep")),
    ("got Error: boom at src/app.ts:42", [], None, True, ("deep", "deep")),
    ("Error: boom with no location", [], None, True, ("standard", "standard")),
    ("why does this hang", [], None, True, ("deep", "deep")),
    ("root cause of the flaky test", [], None, True, ("deep", "deep")),
    ("sketch the architecture", [], None, True, ("deep", "deep")),
    ("trace the call", [], None, True, ("standard", "standard")),  # not 'race'
    ("tidy these", FOUR_FILES, None, True, ("deep", "deep")),
    ("tidy these", THREE_FILES, None, True, ("standard", "standard")),
    ("rename foo to bar, why not", [], None, True, ("deep", "deep")),  # beats 3
    # 3 light
    ("rename foo to bar", [], None, True, ("light", "light")),
    ("format this file", ONE_SMALL, None, True, ("light", "light")),
    ("run the tests", [], None, True, ("light", "light")),
    ("commit", [], None, True, ("light", "light")),
    ("fix typo in the readme", [], None, True, ("light", "light")),
    ("rename foo to bar?", [], None, True, ("standard", "standard")),
    ("rename " + "x " * 12, [], None, True, ("standard", "standard")),  # 13 words
    ("rename " + "x " * 11, [], None, True, ("light", "light")),        # 12 words
    ("format this", [{"path": "a", "lines": 51}], None, True, ("standard", "standard")),
    ("format this", [{"path": "a", "lines": 50}], None, True, ("light", "light")),
    ("format this", [{"path": "a", "lines": 1}, {"path": "b", "lines": 1}],
     None, True, ("standard", "standard")),
    ("make it nicer", [], None, True, ("standard", "standard")),
    # 4 otherwise
    ("add a retry to the fetch helper", [], None, True, ("standard", "standard")),
]

# stickiness: (text, prev_tier, cold, expected tier)
STICKY = [
    ("add a retry to the fetch helper", "light", False, "standard"),  # up, warm
    ("why does this hang", "light", False, "deep"),                   # up, warm
    ("add a retry to the fetch helper", "deep", False, "deep"),       # no step down warm
    ("rename foo to bar", "standard", False, "standard"),             # light held
    ("rename foo to bar", "deep", False, "deep"),
    ("quick one", "deep", False, "deep"),                             # even when named
    ("add a retry to the fetch helper", "deep", True, "standard"),    # cold: down
    ("rename foo to bar", "deep", True, "light"),
    ("rename foo to bar", None, False, "light"),                      # no history: first turn
    ("add a retry to the fetch helper", "apex", False, "apex"),
]


def test_every_rule():
    for text, chips, prev, cold, want in RULES:
        assert pick(text, chips, prev, cold) == want, (text, chips)


def test_stickiness():
    for text, prev, cold, want in STICKY:
        assert pick(text, [], prev, cold)[0] == want, (text, prev, cold)


def test_cache_cold_moments():
    cc = ide_auto.cache_cold
    assert cc(first_turn=True)                       # first turn
    assert cc(after_compaction=True)                 # after compaction
    assert cc(idle_s=301)                            # after 5 idle minutes
    assert not cc(idle_s=300)                        # at 5 minutes: still warm
    assert not cc(idle_s=10)
    # and it feeds pick: a warm tab holds, a cold one steps down
    assert pick("rename foo to bar", [], "deep", cc(idle_s=10))[0] == "deep"
    assert pick("rename foo to bar", [], "deep", cc(idle_s=301))[0] == "light"


def test_auto_never_returns_apex_unless_named():
    texts = ["", "x", "why", "Traceback (most recent call last)", "plan the design",
             "rename a", "think hard", "use opus", "think", "ultra", "fable",
             "apex tier please", "use the apex"]
    for text in texts:
        for chips in ([], ONE_SMALL, FOUR_FILES):
            for prev in (None, "light", "standard", "deep"):
                for cold in (True, False):
                    tier, rule = pick(text, chips, prev, cold)
                    if tier == "apex":
                        assert rule == "named", (text, prev)
    assert pick("ultrathink", [], "light", False) == ("apex", "named")


def _typed():
    return [r for r in _turn_log() if r["outcome"] == "typed"]


@with_env
def test_typed_row_carries_model_tier_and_rule_only_on_auto(env):
    pool, folder, mp, _ = env
    plain = _tab(pool, folder, "p", "rename foo to bar", "ok")
    typed = _typed()
    assert len(typed) == 1 and "tier" not in typed[0]      # not on Auto: unchanged

    a = _tab(pool, folder, "a", "hello", "hi")
    a.rec.model = "auto"
    FakeBridge.next_turn = FakeTurn("done")          # Auto moves it to deep: a new bridge
    assert a.send_message("why does this hang?") == (True, "sent")
    assert _wait(lambda: len(_typed()) == 3 and a.rec.status == tasks.IDLE)
    row = _typed()[-1]
    assert (row["tier"], row["auto_rule"]) == ("deep", "deep")
    assert row["model"] == models.for_worker("deep", platform=a.rec.platform or None)
    # warm and just ran deep: a mechanical message holds the tier (no step down)
    FakeBridge.instances[-1].turn = FakeTurn("done")
    assert a.send_message("rename foo to bar") == (True, "sent")
    assert _wait(lambda: len(_typed()) == 4 and a.rec.status == tasks.IDLE)
    row = _typed()[-1]
    assert (row["tier"], row["auto_rule"]) == ("deep", "light")


# -- wired into the tab: stored choice, picked per turn, resumed on change ----

def _say(pool, tab, text):
    w = pool.get(tab)
    FakeBridge.next_turn = FakeTurn("ok")       # a bridge built for this turn
    if FakeBridge.instances:
        FakeBridge.instances[-1].turn = FakeTurn("ok")   # or the one still alive
    assert pool.ide_say(tab, text)[0]
    assert _wait(lambda: w.rec.status == tasks.IDLE and not w._watching)
    return w


@with_env
def test_auto_is_stored_per_tab_and_each_turn_runs_on_the_pick(env):
    pool, folder, mp, _ = env
    from test_ide_models import _no_overrides
    _no_overrides(mp)
    ok, tab, _d = pool.ide_new_tab(folder)
    assert pool.ide_set_model(tab, "auto") == (True, "auto")
    assert pool.store.load(tab).model == "auto"
    # first turn is cold: a mechanical message steps all the way down
    _say(pool, tab, "rename foo to bar")
    b1 = FakeBridge.instances[-1]
    assert b1.kw["model"] == models.for_worker("light", platform="claude")
    # a hard one steps up mid-conversation: restart on the stored session id
    _say(pool, tab, "why does this hang?")
    b2 = FakeBridge.instances[-1]
    assert b2 is not b1 and not b1.alive
    assert b2.kw["model"] == models.for_worker("deep", platform="claude")
    assert b2.kw["resume"] == "fake-session"
    # warm and just ran deep: a mechanical message holds the model — no restart
    n = len(FakeBridge.instances)
    _say(pool, tab, "rename foo to bar")
    assert len(FakeBridge.instances) == n and b2.alive
    assert pool.get(tab).auto_pick["tier"] == "deep"
    # five idle minutes make it cold: the step down is taken
    from vori import clock
    w = pool.get(tab)
    w._idle_since = clock.now() - ide_auto.CACHE_TTL_S - 1
    _say(pool, tab, "rename foo to bar")
    b3 = FakeBridge.instances[-1]
    assert b3 is not b2 and b3.kw["model"] == models.for_worker("light", platform="claude")
    assert b3.kw["resume"] == "fake-session"
    assert pool.store.load(tab).model == "auto"          # still Auto, not the pick


@with_env
def test_an_auto_tab_runs_at_the_effort_of_the_picked_tier(env):
    """Two `_bridge_effort` overrides on `IdeWorker` once shadowed each other
    after a merge, and Auto's lost: an Auto tab on an effort platform ran at
    the registry's effort for the literal model "auto" rather than the pick's."""
    pool, folder, mp, _ = env
    from test_ide_models import _no_overrides
    _no_overrides(mp)
    ok, tab, _d = pool.ide_new_tab(folder)
    assert pool.ide_set_model(tab, "auto") == (True, "auto")
    w = pool.get(tab)
    for tier in ("light", "standard", "deep"):
        w.auto_pick = {"tier": tier}
        assert w._bridge_effort("codex") == models.effort_for(
            tier, platform="codex"), tier
    assert models.effort_for("light", platform="codex") != models.effort_for(
        "deep", platform="codex")

@with_env
def test_auto_does_not_switch_a_running_turn(env):
    pool, folder, mp, _ = env
    from test_ide_models import _no_overrides
    _no_overrides(mp)
    ok, tab, _d = pool.ide_new_tab(folder)
    pool.ide_set_model(tab, "auto")
    pool.get(tab)
    FakeBridge.next_turn = None                          # a turn that never ends
    assert pool.ide_say(tab, "add a retry to the fetch helper")[0]
    first = FakeBridge.instances[-1]
    built = len(FakeBridge.instances)
    assert pool.ide_say(tab, "ultrathink about it")[0]   # joins the running turn
    assert first.alive and len(FakeBridge.instances) == built
    assert pool.get(tab).auto_pick["tier"] == "standard"


@with_env
def test_auto_after_the_first_turn_keeps_the_platform(env):
    pool, folder, mp, _ = env
    from test_ide_models import _no_overrides
    _no_overrides(mp)
    ok, tab, _d = pool.ide_new_tab(folder)
    assert pool.ide_set_model(tab, "auto", platform="gemini")[0]
    assert pool.store.load(tab).platform == "gemini"
    _say(pool, tab, "hello")
    ok, why = pool.ide_set_model(tab, "auto", platform="claude")
    assert not ok and "new chat on claude" in why
    assert pool.store.load(tab).platform == "gemini"
    assert FakeBridge.instances[-1].kw["model"] == models.for_worker(
        "standard", platform="gemini")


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
