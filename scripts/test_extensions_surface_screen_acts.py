#!/usr/bin/env python3
"""extensions/24 (`surfaceui`) — the Surfaces screen's own direct acts
(`vori/session.py`'s `_state_register_acts`): `surface_create`,
`surface_edit`, `surface_enable`, `surface_disable`, `surface_delete`.
These are the screen's door (clicking, not talking) — metadata and
lifecycle only, never template or styles, which stay conversation-only
(decision 12) and reach `ext surface create|edit` on the taskctl socket
instead (`test_extensions_surface_ui_wiring.py` covers that door).

Built the same way `test_work_e2e.py` boots a bare `Session` shell to
exercise its acts without a real audio/agent stack: `Session.__new__`,
stub the handful of attributes `_work_start` touches, boot the vault, then
call `_state_register_acts` and invoke the registered handlers directly.

Run:  python scripts/test_extensions_surface_screen_acts.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        from vori.config import CFG
        from vori.extensions import surfaces
        from vori.memory.system import MemorySystem
        from vori.session import VoiceSession as Session
        from vori.state import memmeta, runtime
        from vori.state.relay import Relay
        from vori.state.server import StateServer

        class Bag:
            status = "ready"

            def encode(self, texts):
                out = np.zeros((len(texts), 64))
                for i, t in enumerate(texts):
                    for tok in t.lower().split():
                        out[i, zlib.crc32(tok.encode()) % 64] += 1.0
                return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)

        real_boot = MemorySystem.boot.__func__

        def boot(cls, **kw):
            kw.setdefault("encoder", Bag())
            kw.setdefault("model_name", "test-bag")
            kw.setdefault("skip_lock", True)
            kw.setdefault("seed", False)
            return real_boot(cls, **kw)
        MemorySystem.boot = classmethod(boot)

        CFG.VAULT = True
        CFG.VERIFY = False
        CFG.WORKDIR = tmp
        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")
        memmeta.NOTES_DIR = os.path.join(tmp, "notes")
        memmeta.PRIMERS_DIR = os.path.join(tmp, "primers")
        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")
        memmeta.reindex()
        relay = Relay(rt)
        with open(os.path.join(tmp, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv = StateServer(rt, relay, port=0, web_root=tmp)

        sess = Session.__new__(Session)
        sess._pool = None
        sess._verb_server = None
        sess._review = None
        sess._state_server = srv
        sess._state_session = w_sess
        sess._resume_project = ""
        # _state_register_acts builds a session-scoped FeedbackActs from this;
        # a stub that skips __init__ has to supply it or registration raises.
        sess._session_id = "test"
        events: list[str] = []
        from vori import ui as _ui
        orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            Session._work_start(sess, rt)
        finally:
            _ui.event = orig_event

        Session._state_register_acts(sess, srv)
        acts = srv._acts  # noqa: SLF001 — test-only peek at the registry

        for name in ("surface_create", "surface_edit", "surface_enable",
                    "surface_disable", "surface_delete"):
            check(f"{name} is registered", name in acts)

        print("surface_create makes a bare surface — name and use_when only")
        result = acts["surface_create"]({"name": "Ticket Report",
                                         "use_when": "reporting on tickets"})
        ok, why, data = (*result, None) if len(result) == 2 else result
        check("it succeeds", ok, why)
        slug = data.get("slug") if data else ""
        check("a slug came back", slug == "ticket-report", str(data))
        row = surfaces.get_surface(slug)
        check("it is really on disk", row is not None)
        check("with an empty template — content is conversation-only",
              row is not None and row.get("template") == "", str(row))

        print("surface_create refuses with no name")
        ok, why, *_ = acts["surface_create"]({"name": "  "})
        check("it fails", ok is False)
        check("naming the reason", "name" in why, why)

        print("surface_edit patches name/use_when only")
        ok, why, *_ = acts["surface_edit"]({"slug": slug, "use_when": "one ticket"})
        check("it succeeds", ok, why)
        check("the patch landed",
              surfaces.get_surface(slug)["use_when"] == "one ticket")

        print("surface_disable / surface_enable flip the pause switch")
        ok, why, *_ = acts["surface_disable"]({"slug": slug})
        check("disable succeeds", ok, why)
        check("it reads disabled", surfaces.get_surface(slug)["enabled"] is False)
        ok, why, *_ = acts["surface_enable"]({"slug": slug})
        check("enable succeeds", ok, why)
        check("it reads enabled again", surfaces.get_surface(slug)["enabled"] is True)

        print("surface_delete removes it, and a second delete refuses by name")
        ok, why, *_ = acts["surface_delete"]({"slug": slug})
        check("delete succeeds", ok, why)
        check("it is really gone", surfaces.get_surface(slug) is None)
        ok, why, *_ = acts["surface_delete"]({"slug": slug})
        check("deleting again refuses", ok is False)
        check("naming the slug", slug in why, why)

        print()
        if FAILED:
            print(f"{FAILED} check(s) failed")
            return 1
        print("all good")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
