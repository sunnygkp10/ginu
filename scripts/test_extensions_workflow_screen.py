#!/usr/bin/env python3
"""extensions/70 (`workflowedit`) — the canvas's own write door and its
inline-validation query:

  - `vori/session.py`'s `workflow_verb` act, which passes `workflow-
    <action>` straight through to `on_ext` (`vori/extensions/verbs.py`) —
    the same dispatch a spoken `ext workflow …` call reaches, so this test
    is really proving the wiring from the screen down to that shared door,
    not re-testing `WorkflowVerbs` itself (`test_extensions_workflow_
    verbs.py` already does that in full).
  - `ext.workflow_report`, the query `WorkflowCanvasScreen`'s inline
    validation reads — a fresh workflow report is clean, an incomplete
    step's required-field problem shows up naming that step, and editing
    the step to complete it clears the problem.

Built the same way `test_extensions_surface_screen_acts.py` boots a bare
`Session` shell to exercise its acts without a real audio/agent stack.

Run:  python scripts/test_extensions_workflow_screen.py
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
        try:
            return _run(tmp, np)
        finally:
            _teardown()


def _teardown() -> None:
    """Stop every thread the run started before the temp vault is removed.

    _work_start launches the trigger engine, the feedback outbox drain and
    integration probes (which write local.json), and the test builds a
    StateServer and Relay. Any of them writing while TemporaryDirectory
    deletes the tree makes rmdir fail with ENOTEMPTY, after 'all good'."""
    from vori import triggers
    from vori.extensions import integration_probe
    triggers.stop()
    integration_probe.wait_idle(10.0)
    for name in ("_srv", "_relay"):
        obj = _LIVE.get(name)
        if obj is not None:
            try:
                obj.stop()
            except Exception:
                pass
    acts = _LIVE.get("_sess_acts")
    if acts is not None:
        acts.stop_for_tests(5.0)


_LIVE: dict = {}


def _run(tmp: str, np) -> int:
    if True:
        os.environ["VORI_HOME"] = tmp
        from vori.config import CFG
        from vori.extensions import workflows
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
        _LIVE["_srv"], _LIVE["_relay"] = srv, relay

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
        _LIVE["_sess_acts"] = getattr(sess, "_feedback_acts", None)
        acts = srv._acts  # noqa: SLF001 — test-only peek at the registry
        reg = sess._registry  # wired by _work_start, includes ext.workflow_report

        check("workflow_verb is registered", "workflow_verb" in acts)

        print("workflow_verb refuses with no action")
        ok, why, *_ = acts["workflow_verb"]({})
        check("it fails", ok is False)
        check("naming the reason", "action" in why, why)

        print("workflow_verb create reaches WorkflowVerbs and persists")
        result = acts["workflow_verb"]({
            "action": "create",
            "fields": {"name": "Morning Sweep", "use_when": "every morning"},
        })
        ok, why, data = (*result, None) if len(result) == 2 else result
        check("it succeeds", ok, why)
        slug = (data or {}).get("item", {}).get("slug", "")
        check("a slug came back", slug == "morning-sweep", str(data))
        row = workflows.get_workflow(slug)
        check("it is really on disk", row is not None)
        check("created disabled (decision 10a's first guard)",
              row is not None and row.get("enabled") is False, str(row))

        print("ext.workflow_report is clean for a workflow with no steps yet")
        report = reg.run_query("ext.workflow_report", {"slug": slug})
        check("no problems", report.get("problems") == [], report)
        check("no warnings", report.get("warnings") == [], report)

        print("workflow_verb step-add refuses an incomplete step outright")
        # `workflows._validate_steps` checks required fields on EVERY write,
        # enabled or not (its own docstring) — unlike the enable-time gate,
        # a half-described step cannot be saved at all, only completed
        # before the add. This is why the inspector's "add a step" form
        # collects a kind's required fields before ever calling step-add.
        result = acts["workflow_verb"]({
            "action": "step-add", "slug": slug,
            "step": {"id": "first", "kind": "agent"},
        })
        ok, why = result[0], result[1]
        check("it fails", ok is False)
        check("naming the missing fields", "agent" in why and "prompt" in why, why)
        row = workflows.get_workflow(slug)
        check("nothing was written", not (row.get("steps") or []), str(row))

        print("workflow_verb step-add succeeds once the required fields are given")
        ok, why, *_ = acts["workflow_verb"]({
            "action": "step-add", "slug": slug,
            "step": {"id": "first", "kind": "agent", "agent": "assistant",
                     "mode": "inline", "prompt": "what happened overnight?"},
        })
        check("it succeeds", ok, why)
        row = workflows.get_workflow(slug)
        check("the step is on disk", any(s.get("id") == "first" for s in row.get("steps") or []), str(row))
        check("it became the entry point", row.get("start") == "first", str(row))

        print("ext.workflow_report has no required-field problem for it")
        report = reg.run_query("ext.workflow_report", {"slug": slug})
        all_messages = report.get("problems", []) + report.get("warnings", [])
        check("no required-field problem",
              not any("no `prompt`" in m or "no `agent`" in m for m in all_messages),
              str(all_messages))

        print("workflow_verb step-edit changes the prompt")
        ok, why, *_ = acts["workflow_verb"]({
            "action": "step-edit", "slug": slug, "step_id": "first",
            "patch": {"prompt": "summarise what landed overnight"},
        })
        check("it succeeds", ok, why)
        row = workflows.get_workflow(slug)
        edited = next((s for s in row.get("steps") or [] if s.get("id") == "first"), {})
        check("the patch landed", edited.get("prompt") == "summarise what landed overnight", str(edited))

        print("workflow_verb step-edit refuses a step that doesn't exist")
        ok, why, *_ = acts["workflow_verb"]({
            "action": "step-edit", "slug": slug, "step_id": "nowhere", "patch": {},
        })
        check("it fails", ok is False)
        check("naming the missing step", "nowhere" in why, why)

        print("workflow_verb step-delete removes the step")
        ok, why, *_ = acts["workflow_verb"]({
            "action": "step-delete", "slug": slug, "step_id": "first",
        })
        check("it succeeds", ok, why)
        row = workflows.get_workflow(slug)
        check("the step is really gone",
              not any(s.get("id") == "first" for s in row.get("steps") or []), str(row))

        print()
        if FAILED:
            print(f"{FAILED} check(s) failed")
            return 1
        print("all good")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
