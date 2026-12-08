#!/usr/bin/env python3
"""extensions/T1+T2 (triggerdoor, hookui) — the Triggers and Hooks screens'
write doors, driven through the real one.

Every existing suite for this area (`test_extensions_trigger_verbs.py`,
`test_extensions_hook_verbs.py`, `test_extensions_triggerui.py`) drives
`on_ext` with an already-prefixed action — `"trigger-create"`, never
`"create"`. That tests the HANDLER. It says nothing about whether the
screen's own act, `trigger_verb`/`hook_verb` (`vori/session.py`,
`_state_register_acts`), is actually wired to a running server, actually
does the `action` → `trigger-<action>`/`hook-<action>` prefixing the
handler expects, or actually hands the handler's answer back in the shape
the screen reads. This project has shipped that exact gap before — a
screen with a working handler and a door nobody registered — and every one
of those tests stayed green while the feature was dead. This file is the
door test, built the way `test_extensions_integration_doors.py` and
`test_extensions_skill_agent_doors.py` already are for their own areas:

  1. the act is REGISTERED — a lookup by name on the server finds it
     (`srv._acts`), the assertion that would have caught a dead door on its
     own, with nothing downstream needed to explain why
  2. a well-formed call reaches `on_ext` with the action correctly
     prefixed, and the handler's answer flows back with `ok` stripped and
     everything else preserved — proved twice: once with the REAL `on_ext`
     end to end (create/edit/enable/disable/pause/delete, checked on disk),
     and once with `on_ext` swapped for a spy, so the prefixing and the
     shape of the pass-through are asserted directly rather than inferred
     from what the real handler happens to return
  3. the refusal side, which matters more than the happy path: no `action`
     never reaches `on_ext` at all (the spy proves it); a real handler
     error (`name: required`, a bad `trigger_source.kind`) surfaces
     verbatim, not a generic one; and a handler answering `{"ok": false}`
     with no `error` at all — which no real code path here produces, so
     this is the one place a spy is the only way to ask the question —
     still gives back a usable message
  4. every one of the six trigger actions and five hook actions
     `trigger_verb`/`hook_verb` can send is one `on_ext`'s own dispatch
     (`vori/extensions/verbs.py:1240-1244`) actually accepts, extracted
     from the running module's own source rather than hand-copied, so a
     future rename on either side fails HERE instead of silently
     dead-ending a screen button; and the five trigger CRUD actions (not
     `pause`, which never touches the vault writer) are also covered by
     the vault-write reentry guard at `verbs.py:146`
`trigger_verb`/`hook_verb` live on `StateServer` — the browser's act
registry, not `workers.VerbServer`'s taskctl socket. `ext trigger …`/
`ext hook …` now exist on the command line too (Finding 2), proved by
`scripts/test_extensions_cli_doors.py`, so this is no longer the only way
in — but it remains the ONLY proof that the SCREEN's act is wired, which
the CLI door says nothing about. So the "real door" here is a direct call
through the registered act function, the same shape
`test_extensions_integration_doors.py`'s "the screen's door is the SAME
door" section already uses for `integration_verb`.

`CFG.TRIGGERS = False`, the same setting every trigger-area test in this
tree uses, means no engine thread starts this session — which is also
what makes `pause`'s real refusal ("the trigger engine is not running this
session") a genuine handler answer to assert on, not a mock.

Run:  .venv/bin/python scripts/test_extensions_trigger_doors.py
"""
from __future__ import annotations

import ast
import inspect
import os
import pathlib
import sys
import tempfile
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def _extract_action_tuple(source: str, anchor: str) -> tuple[str, ...]:
    """Pull the literal `("x-a", "x-b", …)` tuple that contains `anchor`
    straight out of `on_ext`'s own source — the drift guard skill and
    agent doors get for free from an importable `*_SUBS` constant, which
    trigger and hook don't have: their allow-list is an inline tuple in
    the `if action in (...)` dispatch itself."""
    idx = source.index(anchor)
    start = source.rindex("(", 0, idx)
    end = source.index(")", idx)
    return ast.literal_eval(source[start:end + 1])


def main() -> int:
    import numpy as np

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        os.environ["VORI_HOME"] = tmp
        # NEVER the real ~/.claude/skills — booting a session boots the
        # skill sync adapter, and its prune is a real delete.
        os.environ["VORI_CLAUDE_SKILLS"] = os.path.join(tmp, "claude", "skills")

        from vori import workers as workers_mod
        from vori.config import CFG
        from vori.extensions import verbs as ext_verbs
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
        CFG.TRIGGERS = False  # no engine thread — makes `pause` a real, honest refusal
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
        sess._session_id = "test"
        events: list[str] = []
        from vori import ui as _ui
        _orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            Session._work_start(sess, rt)
        finally:
            _ui.event = _orig_event

        check("the vault booted", sess._extensions is not None
              and not sess._extensions.failed, " | ".join(events))
        vault_dir = pathlib.Path(sess._memory.vault.path)

        scratch_sock = os.path.join(tmp, "run", "session.sock")
        orig_sock, workers_mod.SOCKET_PATH = workers_mod.SOCKET_PATH, scratch_sock
        vs = workers_mod.VerbServer(None)
        sess._verb_server = vs
        Session._wire_vault_verbs(sess)
        vs.start()

        # The screen's acts. A live session registers these from
        # `_start_workers`; `_work_start` alone does not, so this has to be
        # called on purpose or this file would be checking a door that was
        # never hung in the first place.
        Session._state_register_acts(sess, srv)

        def on_disk(slug: str) -> str:
            p = vault_dir / "extensions" / "triggers" / f"{slug}.yaml"
            return p.read_text() if p.is_file() else ""

        try:
            print("\n1 — the act is REGISTERED")
            acts = getattr(srv, "_acts", {})
            trigger_act = acts.get("trigger_verb")
            hook_act = acts.get("hook_verb")
            check("`trigger_verb` is registered as an act on the server — "
                  "the lookup that would have caught a dead door on its own",
                  trigger_act is not None, str(sorted(acts))[:400])
            check("`hook_verb` is registered too",
                  hook_act is not None, str(sorted(acts))[:400])
            if trigger_act is None or hook_act is None:
                print("\nFATAL — the door itself is missing; nothing below "
                      "can be checked")
                return 1

            print("\n2/3 — the pass-through shape, with `on_ext` swapped "
                  "for a spy")
            orig_on_ext = ext_verbs.on_ext
            calls: list[dict] = []

            def restore() -> None:
                ext_verbs.on_ext = orig_on_ext

            def spy_returning(payload):
                def spy(req):
                    calls.append(dict(req))
                    return payload
                return spy

            calls.clear()
            ext_verbs.on_ext = spy_returning(
                {"ok": True, "item": {"slug": "spied"}, "warnings": ["w"]})
            try:
                result = trigger_act({"action": "create", "fields": {"name": "Spy"}})
            finally:
                restore()
            check("`trigger_verb` prefixes the bare action before calling "
                  "`on_ext` — create becomes trigger-create",
                  bool(calls) and calls[-1].get("action") == "trigger-create",
                  str(calls))
            check("…forwarding the rest of the payload untouched",
                  calls[-1].get("fields") == {"name": "Spy"}, str(calls))
            check("…and on success, `ok` is stripped and everything else "
                  "is preserved",
                  result == (True, "", {"item": {"slug": "spied"}, "warnings": ["w"]}),
                  str(result))

            calls.clear()
            ext_verbs.on_ext = spy_returning(
                {"ok": True, "item": {"slug": "spied-hook"}})
            try:
                result = hook_act({"action": "edit", "slug": "x",
                                    "patch": {"use_when": "y"}})
            finally:
                restore()
            check("`hook_verb` prefixes the bare action too — edit becomes "
                  "hook-edit", bool(calls) and calls[-1].get("action") == "hook-edit",
                  str(calls))
            check("…forwarding slug and patch untouched",
                  calls[-1].get("slug") == "x" and calls[-1].get("patch") == {"use_when": "y"},
                  str(calls))
            check("…and the pass-through shape is the same for hooks",
                  result == (True, "", {"item": {"slug": "spied-hook"}}), str(result))

            print("\n3 — refusals: no action never reaches on_ext")
            for act, label, msg in (
                (trigger_act, "trigger_verb", "which trigger action?"),
                (hook_act, "hook_verb", "which hook action?"),
            ):
                for payload in ({"fields": {"name": "x"}}, {"action": "", "fields": {}}):
                    calls.clear()
                    ext_verbs.on_ext = spy_returning({"ok": True})
                    try:
                        result = act(dict(payload))
                    finally:
                        restore()
                    check(f"`{label}` refuses a missing/empty action "
                          f"({payload!r}) without ever calling on_ext",
                          result == (False, msg) and calls == [],
                          f"{result} calls={calls}")

            print("\n3 — refusals: ok:false with no error still gives a "
                  "usable message (no real handler path produces this, so "
                  "a spy is the only way to ask)")
            for act, label in ((trigger_act, "trigger_verb"), (hook_act, "hook_verb")):
                ext_verbs.on_ext = spy_returning({"ok": False})
                try:
                    result = act({"action": "create", "fields": {}})
                finally:
                    restore()
                check(f"`{label}` falls back to a usable message",
                      result == (False, "that didn't work"), str(result))

            print("\n2 — the REAL `on_ext`, end to end: TRIGGERS")
            r = trigger_act({"action": "create", "fields": {
                "name": "Nightly vault check",
                "use_when": "checking the vault stayed healthy overnight",
                "trigger_source": {"kind": "schedule", "interval_s": 3600},
                "action": {"kind": "call", "verb": "ext skill list"},
            }})
            ok, why, *rest = r
            check("`trigger_verb` create answers ok", ok is True, f"{ok} {why}")
            item = (rest[0] if rest else {}).get("item") or {}
            slug = item.get("slug") or ""
            check("…with the slug derived from the name",
                  slug == "nightly-vault-check", str(item)[:200])
            check("…and the definition is really on disk in the vault",
                  "ext skill list" in on_disk(slug), on_disk(slug)[:300])

            r = trigger_act({"action": "edit", "slug": slug, "patch": {
                "use_when": "checking overnight, and after any large import"}})
            ok, why, *rest = r
            check("`trigger_verb` edit answers ok", ok is True, f"{ok} {why}")
            check("…and the use-when changed on disk",
                  "after any large import" in on_disk(slug), on_disk(slug)[:300])

            r = trigger_act({"action": "disable", "slug": slug})
            ok, why, *rest = r
            item = (rest[0] if rest else {}).get("item") or {}
            check("`trigger_verb` disable flips only enabled",
                  ok is True and item.get("enabled") is False, str(item)[:200])
            r = trigger_act({"action": "enable", "slug": slug})
            ok, why, *rest = r
            item = (rest[0] if rest else {}).get("item") or {}
            check("`trigger_verb` enable puts it back",
                  ok is True and item.get("enabled") is True, str(item)[:200])

            r = trigger_act({"action": "pause", "slug": slug, "reason": "testing"})
            ok, why, *rest = r
            check("`trigger_verb` pause reaches the engine door and gives "
                  "a real, honest refusal — no engine is running this "
                  "session (CFG.TRIGGERS is off)",
                  ok is False and why == "the trigger engine is not running this session",
                  f"{ok} {why}")

            r = trigger_act({"action": "nonsense", "slug": slug})
            ok, why, *rest = r
            check("an action the screen never sends is refused by on_ext's "
                  "own dispatch, not silently accepted",
                  ok is False and "unknown ext action: trigger-nonsense" in why,
                  f"{ok} {why}")

            r = trigger_act({"action": "delete", "slug": slug})
            ok, why, *rest = r
            check("`trigger_verb` delete answers ok", ok is True, f"{ok} {why}")
            check("…and the file is gone", on_disk(slug) == "")

            print("\n3 — refusals: a real handler error surfaces verbatim")
            r = trigger_act({"action": "create", "fields": {}})
            ok, why, *rest = r
            check("a trigger create with no name is refused in the "
                  "handler's own words, not a generic one",
                  ok is False and why == "name: required", f"{ok} {why}")
            r = trigger_act({"action": "create", "fields": {
                "name": "Bad source", "trigger_source": {"kind": "nonsense"},
                "action": {"kind": "call", "verb": "ext skill list"}}})
            ok, why, *rest = r
            check("a bad trigger_source.kind is refused naming the field",
                  ok is False and "trigger_source.kind" in why, f"{ok} {why}")
            r = trigger_act({"action": "edit", "slug": "no-such-trigger",
                              "patch": {"use_when": "x"}})
            ok, why, *rest = r
            check("editing a trigger that isn't there is refused, not a "
                  "generic message", ok is False and "no-such-trigger" in why,
                  f"{ok} {why}")

            print("\n2 — the REAL `on_ext`, end to end: HOOKS")
            r = hook_act({"action": "create", "fields": {
                "name": "Pre-turn ping",
                "use_when": "before every user turn reaches the bridge",
                "event": "session.pre_turn",
                "timeout_s": 2,
                "action": {"kind": "call", "verb": "ext skill list"},
            }})
            ok, why, *rest = r
            check("`hook_verb` create answers ok", ok is True, f"{ok} {why}")
            item = (rest[0] if rest else {}).get("item") or {}
            hslug = item.get("slug") or ""
            check("…with the slug derived from the name",
                  hslug == "pre-turn-ping", str(item)[:200])
            check("…and the event is really on disk in the vault",
                  "session.pre_turn" in on_disk(hslug), on_disk(hslug)[:300])

            r = hook_act({"action": "edit", "slug": hslug, "patch": {
                "use_when": "before every turn, including the first"}})
            ok, why, *rest = r
            check("`hook_verb` edit answers ok", ok is True, f"{ok} {why}")
            check("…and the use-when changed on disk",
                  "including the first" in on_disk(hslug), on_disk(hslug)[:300])

            r = hook_act({"action": "disable", "slug": hslug})
            ok, why, *rest = r
            item = (rest[0] if rest else {}).get("item") or {}
            check("`hook_verb` disable flips only enabled",
                  ok is True and item.get("enabled") is False, str(item)[:200])
            r = hook_act({"action": "enable", "slug": hslug})
            ok, why, *rest = r
            item = (rest[0] if rest else {}).get("item") or {}
            check("`hook_verb` enable puts it back",
                  ok is True and item.get("enabled") is True, str(item)[:200])

            r = hook_act({"action": "pause", "slug": hslug})
            ok, why, *rest = r
            check("`hook_verb` pause isn't a hook action at all — the "
                  "generic door forwards it, and on_ext's own dispatch (not "
                  "a second rulebook here) is what refuses it",
                  ok is False and "unknown ext action: hook-pause" in why,
                  f"{ok} {why}")

            r = hook_act({"action": "delete", "slug": hslug})
            ok, why, *rest = r
            check("`hook_verb` delete answers ok", ok is True, f"{ok} {why}")
            check("…and the file is gone", on_disk(hslug) == "")

            print("\n3 — refusals: a real handler error surfaces verbatim")
            r = hook_act({"action": "create", "fields": {"name": "No event"}})
            ok, why, *rest = r
            check("a hook create with no event is refused naming the field",
                  ok is False and "trigger_source.event" in why, f"{ok} {why}")
            r = hook_act({"action": "edit", "slug": "no-such-hook",
                           "patch": {"use_when": "x"}})
            ok, why, *rest = r
            check("editing a hook that isn't there is refused, not a "
                  "generic message", ok is False and "no-such-hook" in why,
                  f"{ok} {why}")

            print("\n4 — every action the door can send is one on_ext "
                  "actually accepts (drift guard, source-extracted)")
            on_ext_src = inspect.getsource(ext_verbs.on_ext)
            trigger_dispatch = set(_extract_action_tuple(on_ext_src, '"trigger-create"'))
            hook_dispatch = set(_extract_action_tuple(on_ext_src, '"hook-create"'))

            expected_trigger = {f"trigger-{a}" for a in
                                 ("create", "edit", "delete", "enable", "disable", "pause")}
            expected_hook = {f"hook-{a}" for a in
                              ("create", "edit", "delete", "enable", "disable")}

            check("on_ext's dispatch accepts exactly the six trigger "
                  "actions trigger_verb can send — a rename here would "
                  "dead-end the screen's button, not just this test",
                  trigger_dispatch == expected_trigger, str(sorted(trigger_dispatch)))
            check("…and at least the five hook actions hook_verb can send",
                  expected_hook <= hook_dispatch, str(sorted(hook_dispatch)))

            trigger_crud = expected_trigger - {"trigger-pause"}
            check("the five trigger CRUD actions are covered by the "
                  "vault-write reentry guard too (verbs.py ~146) — pause "
                  "deliberately isn't, since it never touches the writer",
                  trigger_crud <= ext_verbs.VAULT_WRITE_ACTIONS
                  and "trigger-pause" not in ext_verbs.VAULT_WRITE_ACTIONS,
                  str(sorted(ext_verbs.VAULT_WRITE_ACTIONS)))

        finally:
            vs.stop()
            workers_mod.SOCKET_PATH = orig_sock

    print(f"\n{'FAILED' if FAILED else 'all good'}"
          + (f" — {FAILED} check(s)" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
