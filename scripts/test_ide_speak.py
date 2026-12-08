"""T34 — spoken VS Code summaries (design §4.2, "Who speaks the reply").

A reply to a request that came by voice is said as ONE sentence through the
main outbound queue; a reply to a typed request is not; the setting silences
it; and nothing code-shaped ever reaches the voice, whatever the summary
model returns.

Run:  python scripts/test_ide_speak.py   (or pytest)
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("VORI_HOME", os.path.join(
    tempfile.mkdtemp(prefix="vori-idespeak-"), "home"))

from vori import ide_speak, oneshot  # noqa: E402
from vori.config import CFG  # noqa: E402
from test_ide_worker import FakeBridge, FakeTurn, _wait, env_ctx  # noqa: E402
from vori import tasks  # noqa: E402

IDLE = tasks.IDLE

CODEY = ("I fixed the bug in `parser.py` — see /Users/alex/code/app/src/"
         "parser.py:42 and src/lexer.ts. Run `pytest -q` to check.")
REPLY = "Here is the change:\n```py\nx = 1\n```\nDone in src/parser.py."


def _speaking(monkeypatch_model_says):
    """Stand the summary model in with a fixed answer."""
    real = oneshot.run
    oneshot.run = lambda *a, **k: monkeypatch_model_says
    return real


def _tab(pool, folder, said):
    pool.voice_reply = said.append
    FakeBridge.next_turn = FakeTurn("ok")
    ok, label = pool.spawn_ide("t", folder, "hi")
    w = pool.get(label)
    assert _wait(lambda: w.rec.status == IDLE and not w._watching)
    return w, label, FakeBridge.instances[-1]


def _reply(w, bridge, text=REPLY):
    """The CLI answers the turn in flight; returns once the worker has
    handled it and any summary thread it started has finished."""
    n = sum(1 for ln in w.lines if ln["kind"] == "claude")
    bridge.turn = FakeTurn(text)
    assert _wait(lambda: sum(1 for ln in w.lines if ln["kind"] == "claude") > n
                 and not w._turn_voice)
    t = w._speak_thread
    if t is not None:
        t.join(5)


def test_a_reply_to_a_spoken_request_is_one_queued_sentence():
    real = _speaking("I fixed the parser bug and the tests pass.")
    try:
        with env_ctx() as (pool, folder, _mp, _ev):
            said = []
            w, label, bridge = _tab(pool, folder, said)
            ok, _ = pool.ide_voice(label, "fix the parser")
            assert ok
            _reply(w, bridge)
            assert said == ["I fixed the parser bug and the tests pass."], said
            assert "`" not in said[0] and "/" not in said[0]
    finally:
        oneshot.run = real


def test_a_reply_to_a_typed_request_says_nothing():
    real = _speaking("I fixed the parser bug.")
    try:
        with env_ctx() as (pool, folder, _mp, _ev):
            said = []
            w, label, bridge = _tab(pool, folder, said)
            ok, _ = pool.ide_send(label, "fix the parser")
            assert ok
            _reply(w, bridge)
            assert any("fix the parser" in s for s in bridge.sent)
            assert said == [], said
    finally:
        oneshot.run = real


def test_a_typed_turn_after_a_spoken_one_is_not_spoken():
    real = _speaking("Done.")
    try:
        with env_ctx() as (pool, folder, _mp, _ev):
            said = []
            w, label, bridge = _tab(pool, folder, said)
            pool.ide_voice(label, "first by voice")
            _reply(w, bridge)
            assert len(said) == 1
            pool.ide_send(label, "second by keyboard")
            _reply(w, bridge)
            assert len(said) == 1, said
    finally:
        oneshot.run = real


def test_the_setting_silences_it():
    real = _speaking("I fixed the parser bug.")
    old = CFG.IDE_SPEAK_REPLIES
    CFG.IDE_SPEAK_REPLIES = False
    try:
        with env_ctx() as (pool, folder, _mp, _ev):
            said = []
            w, label, bridge = _tab(pool, folder, said)
            pool.ide_voice(label, "fix the parser")
            _reply(w, bridge)
            assert said == [], said
            assert any(ln["kind"] == "claude" for ln in w.lines), \
                "the reply is still on screen in the tab"
    finally:
        CFG.IDE_SPEAK_REPLIES = old
        oneshot.run = real


def test_code_and_paths_never_reach_the_voice():
    for model_said in (
            CODEY,
            "Done. I changed `foo()` in ~/code/x/y.py",
            "```\nrm -rf /\n```",
            "",
            "See https://example.com/a/b for src/lexer.ts:9"):
        s = ide_speak.one_sentence(model_said)
        assert not re.search(r"[`/\\]|\.py|\.ts|://", s), (model_said, s)
        assert s.count(". ") == 0 and len(s) < 240
    # the fallback keeps a code-only answer from being silent
    real = _speaking("```\nonly code\n```")
    try:
        assert ide_speak.summarise(REPLY) == ide_speak.FALLBACK
    finally:
        oneshot.run = real
    assert ide_speak.one_sentence(
        "I fixed it. Then I also ran the tests.") == "I fixed it."


def test_the_session_wires_the_one_voice_to_the_pool():
    from test_ide_router import session_rig
    with session_rig() as r:
        import inspect
        Session = type(r.sess)
        assert "self._pool.voice_reply = self._speak_ide_reply" in \
            inspect.getsource(Session._start_workers)
        r.sess._speak_ide_reply("It is done.")
        assert r.sess.mouth.said[-1] == "It is done."


if __name__ == "__main__":
    import inspect
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and inspect.isfunction(fn):
            try:
                fn()
                print(f"ok   {name}")
            except Exception as e:      # noqa: BLE001
                fails += 1
                print(f"FAIL {name}: {e!r}")
    sys.exit(1 if fails else 0)
