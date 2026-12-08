#!/usr/bin/env python3
"""Choosing Codex in setup installed and signed it in, and the session still
started on Claude — "no CLI found" until the engine was switched in Settings.

Two causes, two halves:
  * the setup choice sat in the first-run record as `pending_engine` and was
    applied only when the vault booted, so a vault that opened first never
    got it (`acts.recheck` now applies it at once, and install/sign-in of a
    CLI records that CLI as the pick);
  * a configured engine that is not installed failed outright even with
    another signed-in CLI present (`VoiceSession._adopt_ready_engine`).

Red-prove notes: removing `_apply_setup_engine` from `recheck` fails A;
removing `_adopt_ready_engine` from `_bring_up_brain` fails C and D;
dropping the `installed is not False` guard fails E.

    python scripts/test_setup_engine_default.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

_TMP = tempfile.mkdtemp(prefix="vori-setupengine-")
os.environ["HOME"] = os.path.join(_TMP, "home")
os.makedirs(os.environ["HOME"])
os.environ["VORI_HOME"] = os.path.join(_TMP, "vori")

from vori import cli_discovery, engine_automap, models   # noqa: E402
from vori.config import CFG                              # noqa: E402
from vori.onboarding import acts, prereqs, record       # noqa: E402
from vori.session import VoiceSession                    # noqa: E402

engine_automap.remap_async = lambda *a, **k: None   # a pass spawns the CLI
CFG.INCOGNITO = True

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    print(f"  {'✓' if ok else '✗'} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


_STATE: dict[str, dict] = {}


def machine(**clis: tuple[bool, str]) -> None:
    """What is installed and whether it is signed in, per CLI id."""
    _STATE.clear()
    for cid in ("claude", "codex", "kiro", "gemini"):
        inst, auth = clis.get(cid, (False, "unknown"))
        _STATE[cid] = {"installed": inst, "auth": auth}


cli_discovery.auth_for = lambda p, **k: dict(_STATE.get(p, {"installed": False}))


def reset() -> None:
    import shutil
    shutil.rmtree(os.environ["VORI_HOME"], ignore_errors=True)
    os.makedirs(os.path.join(os.environ["VORI_HOME"], "vault", "settings"))


def stored() -> str:
    return models.read_engine_settings()["platform"]


def bare_session() -> SimpleNamespace:
    """Just enough of a VoiceSession for the two methods under test."""
    s = SimpleNamespace(_work=object())
    s._set_engine_platform = lambda p: VoiceSession._set_engine_platform(s, p)
    return s


def a_setup_picks_codex() -> None:
    print("\nA. Setup picks Codex -> the engine is Codex, vault already up")
    reset()
    machine(codex=(True, "authenticated"))
    rec = record.FirstRunRecord()
    record.save(rec)
    check(stored() == "claude", "starts on the Claude default")
    acts.note_setup_cli("codex")           # install / sign-in of the card
    check(record.load().pending_engine == "codex", "the card is recorded as the pick")
    sess = bare_session()
    acts._apply_setup_engine(sess)         # what recheck does after the install
    check(stored() == "codex", "main engine persisted as codex", stored())
    check(models.engine_status()["platform"] == "codex", "session resolves codex")
    check(record.load().pending_engine is None, "pending choice cleared")
    # a later detection pass must not undo it
    prereqs._maybe_preselect_engine(["claude", "codex"])
    check(record.load().pending_engine is None, "detection order never overrules it")
    acts.note_setup_cli("claude")
    check(record.load().pending_engine == "claude",
          "a later setup pick may still replace a setup-applied one")


def b_explicit_choice_wins() -> None:
    print("\nB. An explicit choice is never overruled by a later install")
    reset()
    machine(claude=(True, "authenticated"), codex=(True, "authenticated"))
    record.save(record.FirstRunRecord())
    ok, _ = acts.engine(SimpleNamespace(_work=None), {"platform": "claude"})
    check(ok and record.load().engine_chosen == "user", "user pick recorded")
    acts.note_setup_cli("codex")
    check(record.load().pending_engine == "claude", "the user's pick is not replaced")
    check(stored() == "claude", "engine stays claude")


def c_claude_missing_codex_present() -> None:
    print("\nC. Claude missing + Codex signed in -> Codex used, said on screen")
    reset()
    machine(codex=(True, "authenticated"))
    from vori import ui
    seen: list[str] = []
    real = ui.event
    ui.event = lambda kind, text, *a, **k: seen.append(text)
    try:
        sess = bare_session()
        got = VoiceSession._adopt_ready_engine(sess)
    finally:
        ui.event = real
    check(got == "codex", "adopted codex", got)
    check(stored() == "codex", "persisted", stored())
    check(any("using Codex CLI" in t for t in seen), "says so on screen", str(seen))


def d_brain_blocker_clears() -> None:
    print("\nD. The brain's pre-check passes after the fallback")
    reset()
    machine(codex=(True, "authenticated"))
    sess = bare_session()
    VoiceSession._adopt_ready_engine(sess)
    check(VoiceSession._brain_blocker(sess) == "", "no 'no CLI found' blocker")


def e_claude_users_unchanged() -> None:
    print("\nE. Claude users unchanged")
    for what, m in (
        ("claude installed", dict(claude=(True, "authenticated"), codex=(True, "authenticated"))),
        ("claude signed out", dict(claude=(True, "unauthenticated"), codex=(True, "authenticated"))),
        ("claude auth unknown", dict(claude=(True, "unknown"), codex=(True, "authenticated"))),
        ("codex present but signed out", dict(codex=(True, "unauthenticated"))),
        ("nothing installed", dict()),
    ):
        reset()
        machine(**m)
        got = VoiceSession._adopt_ready_engine(bare_session())
        check(got == "" and stored() == "claude", f"{what}: stays claude", f"{got!r} {stored()}")


def main() -> int:
    for fn in (a_setup_picks_codex, b_explicit_choice_wins,
               c_claude_missing_codex_present, d_brain_blocker_clears,
               e_claude_users_unchanged):
        fn()
    print()
    print(f"{len(FAILS)} failed" if FAILS else "all passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
