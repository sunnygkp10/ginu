#!/usr/bin/env python3
"""Cold boot preserves only an open project as voice context.

The old test called _load_resume_project/_work_resume_line, removed before
this branch. Current startup reads the janitor greeting, not a generated
project-resume outbound item. Exercise the real Work boot and its context
instead, including a persisted pointer to a subsequently closed project.

Run: .venv/bin/python scripts/test_resume_line.py
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


class _FakeUi:
    """`self.ui.event` — `_work_resume_line`'s shown-line twin uses the
    instance attribute, not the `ui` module function `_ui.event` patches
    below (that's what a bare `Session.__new__` shell doesn't have)."""

    def __init__(self, sink: list) -> None:
        self.sink = sink

    def event(self, kind, text, level=0, status=None) -> None:
        self.sink.append(text)


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        os.environ["VORI_VERIFY"] = "0"
        import numpy as np

        from vori import outbound
        from vori.config import CFG
        from vori.memory.system import MemorySystem
        from vori.session import VoiceSession as Session
        from vori.state import memmeta, runtime
        from vori.storage import bootstrap, paths, secrets
        from vori.storage.index import Index
        from vori.storage.writer import VaultWriter
        from vori import work as work_mod

        # a hermetic encoder, as test_work_e2e.py uses: no model download here
        class Bag:
            status = "ready"

            def encode(self, texts):
                out = np.zeros((len(texts), 8))
                for i, t in enumerate(texts):
                    out[i, len(t) % 8] += 1.0
                return out / (np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)

        real_boot = MemorySystem.boot.__func__

        def boot(cls, **kw):
            kw.setdefault("encoder", Bag())
            kw.setdefault("model_name", "test-bag")
            kw.setdefault("skip_lock", True)
            return real_boot(cls, **kw)
        MemorySystem.boot = classmethod(boot)

        CFG.VAULT = True
        CFG.VERIFY = False
        CFG.WORKDIR = tmp
        CFG.STATE_STORE = True
        CFG.STATE_DIR = os.path.join(tmp, "state")   # never the real ~/.vori/state
        memmeta.NOTES_DIR = os.path.join(tmp, "notes")
        memmeta.PRIMERS_DIR = os.path.join(tmp, "primers")

        # A project, active, before any session boots — the same file
        # `_load_resume_project` reads (`storage.paths.local_json()`), and
        # the same vault `_work_start`'s own `Work` instance will read the
        # stage state from.
        v = bootstrap.start(skip_lock=True).vault
        idx = Index.load_or_rebuild(v)
        w = VaultWriter(v, index=idx, content_lint=secrets.lint_content)
        seed_work = work_mod.Work(vault=v, writer=w, index=idx,
                                  board_open=lambda slug: 0)
        ok, pslug = seed_work.project_create(
            name="browser audio", problem="Voice never reaches a browser tab.")
        check("seed project created", ok, str(pslug))
        ok, why = seed_work.set_active(pslug)
        check("seed project set active", ok, why)
        check("…persisted outside the vault",
              __import__("json").load(open(paths.local_json())).get("active_project") == pslug)

        runtime.reset()
        rt = runtime.get()
        w_sess = rt.claim("session")
        memmeta.reindex()

        print("cold boot reads the persisted active project")
        sess = Session.__new__(Session)
        sess._pool = None
        sess._verb_server = None
        sess._review = None
        sess._state_server = None
        sess._state_session = w_sess
        sess._outbound = outbound.OutboundQueue()
        events: list = []
        sess.ui = _FakeUi(events)
        from vori import ui as _ui
        _orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            Session._work_start(sess, rt)
        finally:
            _ui.event = _orig_event

        check("the vault booted", sess._work is not None)
        items = sess._outbound.snapshot()
        resume_items = [i for i in items if i.text.startswith("[resume:")]
        check("boot does not enqueue the obsolete generated resume line", len(resume_items) == 0,
              str([i.text for i in items]))
        check("the active project survived boot", sess._work.active() == pslug)
        check("the marker names the project", "browser audio" in sess._work.marker())
        check("the resume description is still available", "not started" in sess._work.resume_line())
        check("declared intent is available to the prompt", "Voice never reaches" in sess._work.context_block())
        sess._work.project_status(slug=pslug, status="complete")
        # Emulate a stale local pointer restored from before closure.
        local = sess._work._local()
        local["active_project"] = pslug
        sess._work._save_local(local)

        print("a stale pointer to a closed project is not resumed")
        sess2 = Session.__new__(Session)
        sess2._pool = None
        sess2._verb_server = None
        sess2._review = None
        sess2._state_server = None
        sess2._state_session = w_sess
        sess2._outbound = outbound.OutboundQueue()
        sess2.ui = _FakeUi([])
        _ui.event = lambda kind, text, *a, **k: None
        try:
            # A second runtime cannot claim the first session\'s pens.
            Session._work_start(sess2, None)
        finally:
            _ui.event = _orig_event
        check("closed project has no active voice context", sess2._work.active() == "")
        check("closed project produces no marker", sess2._work.marker() == "")
        check("closed project produces no resume description", sess2._work.resume_line() == "")
        check("closed project produces no declared prompt block", sess2._work.context_block() == "")
        check("no obsolete resume line on a second boot",
              not any(i.text.startswith("[resume:") for i in sess2._outbound.snapshot()))

        # Each boot starts a daemon `vault-embed` warm-up that reads the vault's
        # git HEAD and appends to its logs. Leaving the tempdir with one still
        # running races rmtree (ENOTEMPTY, errno 66) — let them finish first.
        import threading
        for t in threading.enumerate():
            # `integration-probe`: the extensions boot probes its integrations
            # on a thread that reads the same tree.
            if t.name in ("vault-embed", "integration-probe"):
                t.join(timeout=30)

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
