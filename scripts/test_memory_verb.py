#!/usr/bin/env python3
"""The `memory` verb, end to end, through a real session over a real
unix socket — not by calling `Session._memory_verb` directly.

Memory design §3: the memory SCREEN is deliberately read-only. A person
corrects or forgets a memory by asking vori, and `on_memory` is what makes
that instruction true rather than a lie on screen. Every write path must
call the registered command (never touch a file, never shell out to git)
so it re-indexes as part of the write, not as a follow-up. This test drives
the socket the way the model actually would: `taskctl.request({"verb":
"memory", ...})`, against a real (throwaway) vault.

Run:  .venv/bin/python scripts/test_memory_verb.py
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
        from vori.memory.system import MemorySystem
        from vori.session import VoiceSession as Session
        from vori import taskctl, workers

        # a hermetic encoder, as test_work_e2e / dreamer_smoke use: no
        # model download in a test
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
            return real_boot(cls, **kw)
        MemorySystem.boot = classmethod(boot)

        CFG.VAULT = True
        CFG.WORKDIR = tmp

        # a real VerbServer on a real (throwaway) socket
        workers.SOCKET_PATH = os.path.join(tempfile.mkdtemp(), "test.sock")
        sess = Session.__new__(Session)
        sess._pool = None
        sess._review = None
        sess._state_server = None
        sess._state_session = None
        sess._resume_project = ""
        sess._verb_server = workers.VerbServer(None)
        sess._verb_server.start()

        events = []
        from vori import ui as _ui
        _orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            Session._work_start(sess, None)
        finally:
            _ui.event = _orig_event

        print("the boot")
        check("the vault booted, fully",
              any("vault:" in e and "partial" not in e for e in events),
              " | ".join(events))
        check("on_memory is wired onto the real socket",
              sess._verb_server.on_memory is not None)

        def call(**payload):
            return taskctl.request({"verb": "memory", **payload},
                                   path=workers.SOCKET_PATH)

        print("\n  the write path: remember, over the real socket")
        r = call(action="remember", scope="conventions", title="package manager",
                 kind="fact", body="Always use pnpm, never npm.")
        check("remember acks ok", r.get("ok") is True, str(r))
        check("…as a registered-command reply, not a bare file write",
              "commit" in r and "verdict" in r, str(r))

        print("\n  the read path: search finds it")
        r = call(action="search", text="package manager")
        check("search acks ok", r.get("ok") is True, str(r))
        hits = r.get("hits") or []
        check("…and the note comes back", len(hits) >= 1, str(r))
        note_id = hits[0]["id"] if hits else ""

        print("\n  read / history")
        r = call(action="read", id=note_id)
        check("read acks ok", r.get("ok") is True, str(r))
        check("…with a body and a content_hash",
              "body" in r and "content_hash" in r, str(r))
        check("…and the body vori just wrote",
              "pnpm" in r.get("body", ""), str(r))

        r = call(action="history", id=note_id)
        check("history acks ok", r.get("ok") is True, str(r))
        check("…and a chain comes back", "chain" in r, str(r))

        print("\n  the correction path: edit re-indexes, not just rewrites")
        r = call(action="edit", id=note_id,
                 body="Always use pnpm — never npm, never yarn.")
        check("edit acks ok", r.get("ok") is True, str(r))
        r = call(action="read", id=note_id)
        check("…and the read-back shows the new words",
              "never yarn" in r.get("body", ""), str(r))

        print("\n  a stale edit is a conflict, not a silent clobber")
        reg = sess._registry
        real_run_query = reg.run_query

        def stale_query(name, params):
            out = real_run_query(name, params)
            if name == "memory.note":
                out = {**out, "content_hash": "0" * 40}
            return out
        reg.run_query = stale_query
        try:
            r = call(action="edit", id=note_id, body="a clobber that must not land")
        finally:
            reg.run_query = real_run_query
        check("a stale hash is refused, not overwritten", r.get("ok") is False, str(r))
        check("…with the read-it-again message",
              "read it again" in r.get("error", ""), str(r))
        r = call(action="read", id=note_id)
        check("…and the note is unchanged",
              "never yarn" in r.get("body", ""), str(r))

        print("\n  confirm: assumption becomes fact")
        r = call(action="remember", scope="decisions", title="tts stays kokoro",
                 kind="assumption", body="Kokoro, unless the dial goes per-utterance.")
        check("remember (assumption) acks ok", r.get("ok") is True, str(r))
        r = call(action="search", text="tts stays kokoro")
        hits = r.get("hits") or []
        assumption_id = hits[0]["id"] if hits else ""
        check("…and it is findable", bool(assumption_id), str(r))
        r = call(action="confirm", id=assumption_id)
        check("confirm acks ok", r.get("ok") is True, str(r))
        r = call(action="read", id=assumption_id)
        check("…and the frontmatter now says fact",
              (r.get("frontmatter") or {}).get("kind") == "fact", str(r))

        print("\n  the deletion path: forget")
        r = call(action="forget", id=note_id)
        check("forget acks ok", r.get("ok") is True, str(r))
        r = call(action="read", id=note_id)
        check("…and the note is gone", r.get("ok") is False, str(r))

        print("\n  degrade, don't crash: reindex ahead of step 5")
        r = call(action="reindex")
        check("reindex answers something rather than hanging or 500ing",
              isinstance(r, dict) and "ok" in r, str(r))

        print("\n  the dreamer, run by voice")
        r = call(action="dreamer")
        check("dreamer acks ok", r.get("ok") is True, str(r))

        print("\n  unknown action refuses cleanly")
        r = call(action="not-a-real-action")
        check("unknown action is refused, not a stack trace",
              r.get("ok") is False and "unknown memory action" in r.get("error", ""),
              str(r))

        print("\n  the socket-level guard: no memory this session")
        bare_path = os.path.join(tempfile.mkdtemp(), "bare.sock")
        bare = workers.VerbServer(None)
        real_path = workers.SOCKET_PATH
        workers.SOCKET_PATH = bare_path
        bare.start()
        workers.SOCKET_PATH = real_path
        r = taskctl.request({"verb": "memory", "action": "search", "text": "x"},
                            path=bare_path)
        check("a session with memory off answers ok:false, not a hang",
              r == {"ok": False, "error": "memory is not open this session"}, str(r))
        bare.stop()

        sess._verb_server.stop()
        # the voice-run pass is on its own thread: it must be stopped and
        # joined before the vault under it is deleted
        check("the dreamer thread is stopped before the vault goes",
              sess._memory.stop(), "")
        from vori.extensions import integration_probe
        check("the session-start integration probe is joined too",
              integration_probe.wait_idle(), "")

    print(f"\n  {'all passed' if not FAILED else f'{FAILED} failed'}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
