#!/usr/bin/env python3
"""sttfetch bugfix — a missing STT backend reports to the page, not to a
dead process.

A real Windows install (CodeBuild 7268544d) crashed in startup:
`Ears.load()` raised `CapabilityAbsent` ("stt is absent — no working
implementation on this machine: ct2 — weights not fetched"), unguarded, on
`VoiceSession.start()`'s main thread — an unhandled exception that took the
whole process down mid-onboarding. The onboarding page was left waiting on
a connection with nothing further ever arriving: a hang with no
explanation, the exact failure mode `capability.py`'s own philosophy
("FR-2's whole point is that a missing capability is survivable") says a
degradable capability should never cause.

`VoiceSession._handle_ears_failure` is what `start()` now calls instead of
re-raising `ears_errors[0]` — mirrors `_publish_vault_unavailable` /
`test_vault_unavailable.py` exactly, one guard for one more subsystem that
can fail to boot. Guards:

  - the failure reaches the session slice as
    `ears: {status: "unavailable", error: <message>}`
  - the session is left in exactly the shape a `no_ears` boot always has:
    `self.ears is None`, `self.no_ears is True` — the shape every
    `self.ears is not None` guard elsewhere in session.py already expects
  - nothing raises out of `_handle_ears_failure` itself
  - a session with no `_state_session` pen (the layer off) doesn't crash
    reaching for it

Run:  python scripts/test_ears_unavailable.py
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
    print(f"  {'ok' if ok else 'FAIL'}  {name}"
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori.config import CFG
        from vori.session import VoiceSession as Session
        from vori.state import runtime

        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")
        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")

        print("Ears.load() raised: the session survives, the page is told")
        sess = Session.__new__(Session)
        sess._state_session = w_sess
        sess.ears = object()  # the half-built Ears _load_ears constructed
        sess.no_ears = False

        exc = RuntimeError(
            "Ears.load(): stt is absent — no working implementation on "
            "this machine: ct2 — weights not fetched")
        try:
            Session._handle_ears_failure(sess, exc)
            raised = False
        except Exception as e:  # noqa: BLE001
            raised = True
            print(f"    raised: {e!r}")
        check("nothing raises out of the handler", not raised)
        check("self.ears is reset to None, not left half-built",
              sess.ears is None)
        check("self.no_ears becomes True — the same shape a no_ears "
              "boot always has", sess.no_ears is True)

        snap, _v = rt.snapshot("session")
        ears = (snap or {}).get("ears", {})
        check("slice says unavailable", ears.get("status") == "unavailable",
              str(ears))
        check("slice carries the real reason",
              "weights not fetched" in ears.get("error", ""), str(ears))

        print("\nno _state_session pen (the layer off): still no crash")
        sess2 = Session.__new__(Session)
        sess2._state_session = None
        sess2.ears = object()
        sess2.no_ears = False
        try:
            Session._handle_ears_failure(sess2, exc)
            ok = True
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"    raised: {e!r}")
        check("no pen to update -> no crash", ok)
        check("degradation still happens with the layer off",
              sess2.ears is None and sess2.no_ears is True)

        os.environ.pop("VORI_HOME", None)

    print(f"\n{'ALL PASS' if FAILED == 0 else f'{FAILED} FAILURES'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
