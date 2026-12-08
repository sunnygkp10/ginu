#!/usr/bin/env python3
"""memory §4/step 13 — vault-unavailable honesty.

When the vault lock is held by another vori, `Session._work_start`'s
`except` used to report and continue silently: no `memory.*` queries ever
reach the registry, `MemoryScreen` sees `vaultMode.wired` false and falls
back to `LegacyMemory` as though nothing were wrong. Guards:

  - the boot failure reaches the session slice as
    `vault: {status: "unavailable", error: <message>}`
  - the session survives: `_work`/`_memory` stay None, nothing raises out
    of `_work_start`
  - a session with no `_state_session` pen (the layer off) doesn't crash
    reaching for it

Run:  .venv/bin/python scripts/test_vault_unavailable.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori import ui as _ui
        from vori.config import CFG
        from vori.memory.system import MemorySystem
        from vori.session import VoiceSession as Session
        from vori.state import runtime
        from vori.storage.bootstrap import BootstrapRefused

        CFG.VAULT = True
        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")
        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")

        def refuse(**_kw):
            raise BootstrapRefused("Another vori is already running against this vault.")
        real_boot = MemorySystem.boot.__func__
        MemorySystem.boot = classmethod(lambda cls, **kw: refuse(**kw))

        events = []
        _orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)

        print("boot refused with the session slice wired")
        sess = Session.__new__(Session)
        sess._pool = None
        sess._verb_server = None
        sess._review = None
        sess._state_server = None
        sess._state_session = w_sess
        sess._resume_project = ""
        try:
            Session._work_start(sess, rt)
        finally:
            _ui.event = _orig_event

        check("reported as a partial boot, not silently", any("partial" in e for e in events), " | ".join(events))
        check("the session holds no Work handle", sess._work is None)
        check("the session holds no memory handle", sess._memory is None)

        snap, _v = rt.snapshot("session")
        vault = (snap or {}).get("vault", {})
        check("slice says unavailable", vault.get("status") == "unavailable", str(vault))
        check("slice carries the real error", "already running" in vault.get("error", ""), str(vault))

        print("boot refused with no session pen (layer off)")
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        sess2 = Session.__new__(Session)
        sess2._pool = None
        sess2._verb_server = None
        sess2._review = None
        sess2._state_server = None
        sess2._state_session = None
        sess2._resume_project = ""
        try:
            Session._work_start(sess2, None)
            ok = True
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"    raised: {e!r}")
        finally:
            _ui.event = _orig_event
        check("no pen to update → no crash", ok)

        MemorySystem.boot = classmethod(real_boot)

        # ON-7: git missing means the boot is never ATTEMPTED. The old
        # behaviour found it inside bootstrap._check_git, where the only
        # thing it could do was refuse — this checks first and says what
        # to install, with the same slice shape the refusal used.
        print("\ngit missing: the boot is not attempted at all")
        from vori.onboarding import prereqs as _prereqs

        runtime.reset()
        rt2 = runtime.get()
        w_sess2 = rt2.claim("session")

        sess3 = Session.__new__(Session)
        sess3._state_session = w_sess2
        sess3._prereqs = [
            _prereqs.Row(id="git", ok=False, version="",
                         required_for="memory", hint="brew install git"),
            _prereqs.Row(id="tmux", ok=False, hint="brew install tmux"),
            _prereqs.Row(id="cli", ok=False, hint="install Claude Code"),
        ]
        attempted = []
        sess3._work_boot = lambda: attempted.append(True)

        blocked = Session._vault_blocked_by_prereq(sess3)
        check("a missing git blocks the boot", bool(blocked), repr(blocked))
        check("the reason names git and the floor",
              "git" in blocked and "2.30" in blocked, blocked)
        check("the reason carries no shell command — that is the row's hint",
              "brew" not in blocked, blocked)

        # the three lines start() runs, in order
        if blocked:
            Session._publish_vault_unavailable(sess3, blocked)
        else:
            sess3._work_boot()
        check("_work_boot was never called", attempted == [])
        snap3, _ = rt2.snapshot("session")
        vault3 = (snap3 or {}).get("vault", {})
        check("the slice shape matches the failed-boot path",
              vault3.get("status") == "unavailable"
              and vault3.get("error") == blocked, str(vault3))

        print("\na too-old git says so rather than 'not installed'")
        sess3._prereqs = [_prereqs.Row(id="git", ok=False, version="2.20.1")]
        old = Session._vault_blocked_by_prereq(sess3)
        check("names the version found", "2.20.1" in old and "too old" in old, old)

        print("\ntmux and a CLI are optional — neither blocks the vault (ON-8)")
        sess3._prereqs = [
            _prereqs.Row(id="git", ok=True, version="2.39.5"),
            _prereqs.Row(id="tmux", ok=False, hint="brew install tmux"),
            _prereqs.Row(id="cli", ok=False, hint="install Claude Code"),
        ]
        check("the boot goes ahead", Session._vault_blocked_by_prereq(sess3) == "")

        print("\na prerequisite check that explodes never stops a boot")
        real_check = _prereqs.check

        def _boom():
            raise RuntimeError("probe exploded")
        _prereqs.check = _boom
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            rows = Session._prereqs_check(sess3)
        finally:
            _ui.event = _orig_event
            _prereqs.check = real_check
        check("no rows rather than a raise", rows == [], repr(rows))
        sess3._prereqs = rows
        check("and nothing known against the vault",
              Session._vault_blocked_by_prereq(sess3) == "")

        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
