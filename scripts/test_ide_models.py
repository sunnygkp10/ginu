"""T27 — the model picker and a tab's own model (design §3.5).

Run:  python scripts/test_ide_models.py   (or pytest)
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from test_ide_worker import (FakeBridge, FakeTurn, _wait,  # noqa: E402
                             with_env)
from vori import models, tasks, workers  # noqa: E402
from vori.config import CFG  # noqa: E402

# design §3.5, at the pinned registry: (platform, model, effort) in order
TABLE = [
    ("claude", "haiku", ""), ("claude", "sonnet", ""),
    ("claude", "opus", ""), ("claude", "fable", ""),
    ("codex", "gpt-5.6-luna", "low"), ("codex", "gpt-5.6-terra", "medium"),
    ("codex", "gpt-6-astra", "high"), ("codex", "gpt-6-astra", "xhigh"),
    ("deepseek", "deepseek-flash", ""), ("deepseek", "deepseek-v4-pro", ""),
    ("gemini", "gemini-3.8-flash-low", ""),
    ("gemini", "gemini-3.8-flash-medium", ""),
    ("gemini", "gemini-3.1-pro-low", ""), ("gemini", "gemini-3.1-pro-high", ""),
]


def _no_overrides(mp):
    """The pinned registry: no stored engine rows, nothing signed out."""
    mp.setattr(models, "read_engine_settings",
               lambda for_platform=None: {
                   "platform": "claude", "rows": {}, "cli_version": "",
                   "mapped_at": None})
    mp.setattr(models, "platform_unavailable_reason", lambda p: None)
    mp.setattr(CFG, "MODEL", "")


def _shape(opts):
    return [(o["platform"], o["model"], o["effort"]) for o in opts]


@with_env
def test_options_equal_the_table_one_per_model_and_effort(env):
    _, _, mp, _ = env
    _no_overrides(mp)
    opts = models.picker_options()
    assert _shape(opts) == TABLE
    assert len(set(_shape(opts))) == len(opts)
    assert all(o["available"] and o["reason"] == "" for o in opts)
    ds = [o for o in opts if o["model"] == "deepseek-flash"][0]
    assert ds["tiers"] == ["light", "standard"] and ds["roles"] == [
        "worker", "summary"]


@with_env
def test_a_platform_with_no_key_is_disabled_with_its_reason(env):
    _, _, mp, _ = env
    _no_overrides(mp)
    mp.setattr(models, "platform_unavailable_reason",
               lambda p: "no DeepSeek API key" if p == "deepseek" else None)
    opts = models.picker_options()
    ds = [o for o in opts if o["platform"] == "deepseek"]
    assert ds and all(not o["available"] and o["reason"] == "no DeepSeek API key"
                      for o in ds)
    assert all(o["available"] for o in opts if o["platform"] != "deepseek")


@with_env
def test_a_fifth_adapter_appears_with_no_other_change(env):
    _, _, mp, _ = env
    _no_overrides(mp)
    fifth = models.Adapter(
        name="fake", tiers={"light": "fake-s", "standard": "fake-m",
                            "deep": "fake-l", "apex": "fake-l"},
        roles={"main": "fake-l", "worker": "fake-m", "summary": "fake-s"})
    mp.setattr(models, "REGISTRY", {**models.REGISTRY, "fake": fifth})
    got = [o for o in models.picker_options() if o["platform"] == "fake"]
    assert [o["model"] for o in got] == ["fake-s", "fake-m", "fake-l"]


@with_env
def test_a_tab_starts_on_the_main_model_and_keeps_it(env):
    pool, folder, mp, _ = env
    _no_overrides(mp)
    ok, _, data = pool.ide_new_tab(folder)
    rec = pool.store.load(data["tab"]["id"])
    assert (rec.model, rec.platform) == ("opus", "claude")
    mp.setattr(CFG, "MODEL", "sonnet")           # the main model moves later
    assert pool.store.load(rec.label).model == "opus"
    assert models.picker_options()               # and the slice carries them


def _tab(pool, folder):
    return pool.ide_new_tab(folder)[2]["tab"]["id"]


def _turn(pool, tab, text="hi"):
    pool.get(tab)
    FakeBridge.next_turn = FakeTurn("ok")
    assert pool.ide_say(tab, text)[0]
    w = pool.get(tab)
    assert _wait(lambda: w.rec.status == tasks.IDLE and not w._watching)
    return w


@with_env
def test_a_cross_platform_change_after_turn_one_refuses(env):
    pool, folder, mp, _ = env
    _no_overrides(mp)
    tab = _tab(pool, folder)
    ok, _ = pool.ide_set_model(tab, "gemini-3.1-pro-high")   # before turn one
    assert ok and pool.store.load(tab).platform == "gemini"
    ok, _ = pool.ide_set_model(tab, "opus")
    assert ok and pool.store.load(tab).platform == "claude"
    _turn(pool, tab)
    ok, why = pool.ide_set_model(tab, "gemini-3.1-pro-high")
    assert not ok and "new chat on gemini" in why
    assert pool.store.load(tab).model == "opus"
    assert not pool.ide_set_model(tab, "no-such-model")[0]


@with_env
def test_an_unavailable_model_refuses(env):
    pool, folder, mp, _ = env
    _no_overrides(mp)
    mp.setattr(models, "platform_unavailable_reason",
               lambda p: "no key" if p == "deepseek" else None)
    tab = _tab(pool, folder)
    ok, why = pool.ide_set_model(tab, "deepseek-flash")
    assert not ok and "no key" in why


@with_env
def test_a_same_platform_change_passes_the_new_model_and_session_id(env):
    pool, folder, mp, _ = env
    _no_overrides(mp)
    tab = _tab(pool, folder)
    w = _turn(pool, tab)
    assert w.rec.session_id == "fake-session"
    first = FakeBridge.instances[-1]
    assert first.kw["model"] == "opus"
    assert pool.ide_set_model(tab, "sonnet") == (True, "sonnet")
    assert first.alive                     # nothing restarts until the next turn
    FakeBridge.next_turn = FakeTurn("ok")
    assert pool.ide_say(tab, "again")[0]
    assert _wait(lambda: len(FakeBridge.instances) >= 2)
    second = FakeBridge.instances[-1]
    assert not first.alive
    assert second.kw["model"] == "sonnet"
    assert second.kw["resume"] == "fake-session"
    assert pool.store.load(tab).model == "sonnet"


@with_env
def test_a_running_turn_is_never_switched(env):
    pool, folder, mp, _ = env
    _no_overrides(mp)
    tab = _tab(pool, folder)
    pool.get(tab)
    FakeBridge.next_turn = None              # a turn that never ends
    assert pool.ide_say(tab, "long one")[0]
    first = FakeBridge.instances[-1]
    built = len(FakeBridge.instances)
    assert pool.ide_set_model(tab, "haiku")[0]
    assert first.alive and len(FakeBridge.instances) == built
    assert pool.get(tab).model_dirty is True         # applied once the turn ends
    assert pool.store.load(tab).model == "haiku"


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
