#!/usr/bin/env python3
"""extensions voice door, Finding 2
— `ext trigger|hook|vocab|workflow|audit|migrate` get a command line.

The note's Finding 2: `vori/taskctl.py`'s `ext` branch had no sub-branch for
any of these six words, so every one of them fell into the catch-all `else`
and answered `rc 2` with the parser's own usage string — even though
`vori/extensions/verbs.py`'s `on_ext` dispatch, the handlers behind it, and
the boot wiring were all already correct. Fixing the handler side (which was
never broken) would have done nothing; the gap was entirely in this CLI.

Built on the same harness `scripts/test_extensions_skill_agent_doors.py`
uses for the identical shape of bug in Skills and Agents (its own docstring
explains why): **nothing below calls `on_ext` directly for a happy path.**
Every write goes `argv → vori.taskctl.main() → a real JSON line → a real
unix socket → VerbServer → Session._ext_verb → on_ext → the vault`. That is
the chain the model actually uses. `scripts/e2e_ext_lab.py:162-181`
`block_doors` calls `on_ext` as a bare function instead and is the reason
this stayed invisible: it reads green for all four kinds today and will
keep reading green however long the CLI stays missing.

Each write below asserts BOTH halves the note calls out:
  - `ok` is `True`, AND the reply is not the parser's own usage string
    (`"ext wants list [--kind <kind>]"` — every one of these six came back
    exactly that today, with `main()` returning 2, because the socket was
    never reached)
  - something real landed on disk (`vault/extensions/triggers/<slug>.yaml`,
    `.../vocabulary/<slug>.yaml`, `.../workflows/<slug>.yaml`) — an `ok`
    that wrote nothing is the other way this could still be broken

The drift guard at the bottom is the one the note asks for by name: the set
of `<kind>` words this parser accepts under `ext` must equal the set
`vori/extensions/index.py`'s `_KINDS` advertises an `actions=` tuple for,
plus its single-word `_VERBS` names. That is the assertion that would have
caught this the day `ext vocab` (or hook, or workflow, or trigger) was first
advertised, and the only one that stops a future seventh kind repeating it.

Run:  .venv/bin/python scripts/test_extensions_cli_doors.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

FAILED = 0


def check(name: str, ok: bool, detail: object = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


_USAGE_PREFIX = "ext wants list [--kind <kind>]"


def not_the_usage_string(reply: dict) -> bool:
    """The load-bearing half of every write assertion below (the note's own
    words): today all six of these come back exactly this string, with
    `main()` returning 2, because the CLI never reaches the socket."""
    return not str(reply.get("error", "")).startswith(_USAGE_PREFIX)


class FakeReview:
    def __init__(self) -> None:
        self.opened: list[str] = []

    def open_for_file(self, path, agent=""):
        self.opened.append(str(path))
        return True, "rev_1", None


def main() -> int:
    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp

        from vori import taskctl
        from vori import workers as workers_mod
        from vori.config import CFG
        from vori.extensions import index as ext_index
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
        CFG.TRIGGERS = False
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

        review = FakeReview()
        sess = Session.__new__(Session)
        sess._pool = None
        sess._verb_server = None
        sess._review = review
        sess._state_server = srv
        sess._state_session = w_sess
        sess._resume_project = ""
        events: list[str] = []
        from vori import ui as _ui
        _orig_event = _ui.event
        _ui.event = lambda kind, text, *a, **k: events.append(text)
        try:
            Session._work_start(sess, rt)
        finally:
            _ui.event = _orig_event

        check("the vault booted", sess._extensions is not None
              and not sess._extensions.failed,
              " | ".join(events))
        vault_dir = pathlib.Path(sess._memory.vault.path)

        # ── the real door: taskctl argv over a real unix socket ──────────
        scratch_sock = os.path.join(tmp, "run", "session.sock")
        orig_sock, workers_mod.SOCKET_PATH = workers_mod.SOCKET_PATH, scratch_sock
        vs = workers_mod.VerbServer(None)
        # taskctl runs in this very process, so this process plays the main
        # session's engine: anything else on the socket is a lane now, and
        # a lane may not write extensions (workflow redesign plan §5.3 G1/G2;
        # scripts/test_ext_caller_identity.py is the lane side).
        vs.session_pids = lambda: {os.getpid()}
        sess._verb_server = vs
        Session._wire_vault_verbs(sess)
        vs.start()

        _orig_request = taskctl.request

        def ctl(*argv: str) -> dict:
            taskctl.request = lambda payload: _orig_request(payload, path=scratch_sock)
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    taskctl.main(list(argv))
            finally:
                taskctl.request = _orig_request
            return json.loads(out.getvalue().strip().splitlines()[-1])

        def on_disk(rel: str) -> str:
            p = vault_dir / rel
            return p.read_text() if p.is_file() else ""

        try:
            print("\nTRIGGER — `ext trigger create|edit|delete|enable|disable`")
            r = ctl("ext", "trigger", "create", json.dumps({
                "name": "Nightly Report",
                "use_when": "every night, to summarize the day",
                "trigger_source": {"kind": "schedule", "interval_s": 3600},
                "action": {"kind": "task", "agent": "janitor", "brief": "summarize"},
            }))
            check("`ext trigger create` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…not the parser's own usage string", not_the_usage_string(r), json.dumps(r)[:300])
            slug = ((r.get("item") or {}).get("slug")) or ""
            check("…with the derived slug", slug == "nightly-report", json.dumps(r)[:300])
            check("…and it is really on disk",
                  "Nightly Report" in on_disk(f"extensions/triggers/{slug}.yaml"),
                  on_disk(f"extensions/triggers/{slug}.yaml")[:200])

            r = ctl("ext", "trigger", "edit", slug,
                    json.dumps({"use_when": "every night at nine"}))
            check("`ext trigger edit` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…and it changed on disk",
                  "every night at nine" in on_disk(f"extensions/triggers/{slug}.yaml"))

            r = ctl("ext", "trigger", "disable", slug)
            check("`ext trigger disable` answers ok",
                  r.get("ok") is True and (r.get("item") or {}).get("enabled") is False,
                  json.dumps(r)[:200])
            r = ctl("ext", "trigger", "enable", slug)
            check("`ext trigger enable` puts it back",
                  (r.get("item") or {}).get("enabled") is True, json.dumps(r)[:200])
            r = ctl("ext", "trigger", "delete", slug)
            check("`ext trigger delete` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            check("…and it is gone from disk",
                  on_disk(f"extensions/triggers/{slug}.yaml") == "")

            print("\nHOOK — `ext hook create|edit|delete|enable|disable|list`, "
                  "no door of any kind until now")
            r = ctl("ext", "hook", "create", json.dumps({
                "name": "Lint Before Edits",
                "use_when": "checks a command against the house rules first",
                "event": "tool.pre",
                "timeout_s": 5,
                "action": {"kind": "call", "verb": "ext skill check", "args": {}},
            }))
            check("`ext hook create` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…not the parser's own usage string", not_the_usage_string(r), json.dumps(r)[:300])
            hslug = ((r.get("item") or {}).get("slug")) or ""
            check("…with the derived slug", hslug == "lint-before-edits", json.dumps(r)[:300])
            check("…and it is really on disk, as a trigger row",
                  "Lint Before Edits" in on_disk(f"extensions/triggers/{hslug}.yaml"),
                  on_disk(f"extensions/triggers/{hslug}.yaml")[:200])

            r = ctl("ext", "hook", "list")
            check("`ext hook list` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            check("…and finds the new hook",
                  any(i.get("slug") == hslug for i in (r.get("items") or [])),
                  json.dumps(r)[:300])

            r = ctl("ext", "hook", "edit", hslug, json.dumps({"may_change": True}))
            check("`ext hook edit` answers ok",
                  r.get("ok") is True and (r.get("item") or {}).get("may_change") is True,
                  json.dumps(r)[:300])
            r = ctl("ext", "hook", "disable", hslug)
            check("`ext hook disable` answers ok",
                  r.get("ok") is True and (r.get("item") or {}).get("enabled") is False,
                  json.dumps(r)[:200])
            r = ctl("ext", "hook", "enable", hslug)
            check("`ext hook enable` puts it back",
                  (r.get("item") or {}).get("enabled") is True, json.dumps(r)[:200])
            r = ctl("ext", "hook", "delete", hslug)
            check("`ext hook delete` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            check("…and it is gone from disk",
                  on_disk(f"extensions/triggers/{hslug}.yaml") == "")

            print("\nVOCAB — `ext vocab add|edit|remove|list`, no door of any "
                  "kind until now")
            r = ctl("ext", "vocab", "add", json.dumps({
                "written": "gizmo", "spoken": "giz-mo", "note": "a made-up word",
            }))
            check("`ext vocab add` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…not the parser's own usage string", not_the_usage_string(r), json.dumps(r)[:300])
            vslug = ((r.get("item") or {}).get("slug")) or ""
            check("…with the derived slug", vslug == "gizmo", json.dumps(r)[:300])
            check("…and it is really on disk",
                  "giz-mo" in on_disk(f"extensions/vocabulary/{vslug}.yaml"),
                  on_disk(f"extensions/vocabulary/{vslug}.yaml")[:200])

            r = ctl("ext", "vocab", "list")
            check("`ext vocab list` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            check("…and finds the new entry",
                  any(i.get("slug") == vslug for i in (r.get("items") or [])),
                  json.dumps(r)[:300])

            r = ctl("ext", "vocab", "edit", vslug, json.dumps({"priority": 9}))
            check("`ext vocab edit` answers ok",
                  r.get("ok") is True and (r.get("item") or {}).get("priority") == 9,
                  json.dumps(r)[:300])
            r = ctl("ext", "vocab", "remove", vslug)
            check("`ext vocab remove` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            check("…and it is gone from disk",
                  on_disk(f"extensions/vocabulary/{vslug}.yaml") == "")

            print("\nWORKFLOW — `ext workflow create|edit|delete|enable|disable` "
                  "and `ext workflow step add|edit|delete|move`")
            r = ctl("ext", "workflow", "create", json.dumps({
                "name": "Morning Sweep",
                "use_when": "clearing the overnight queue",
            }))
            check("`ext workflow create` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…not the parser's own usage string", not_the_usage_string(r), json.dumps(r)[:300])
            wslug = ((r.get("item") or {}).get("slug")) or ""
            check("…with the derived slug", wslug == "morning-sweep", json.dumps(r)[:300])
            check("…created disabled (decision 10a)",
                  (r.get("item") or {}).get("enabled") is False, json.dumps(r)[:300])
            check("…and it is really on disk",
                  "Morning Sweep" in on_disk(f"extensions/workflows/{wslug}.yaml"),
                  on_disk(f"extensions/workflows/{wslug}.yaml")[:200])

            r = ctl("ext", "workflow", "edit", wslug,
                    json.dumps({"use_when": "clearing the overnight queue by hand"}))
            check("`ext workflow edit` answers ok", r.get("ok") is True, json.dumps(r)[:300])

            r = ctl("ext", "workflow", "step", "add", wslug,
                    json.dumps({"id": "step-one", "kind": "stop"}))
            check("`ext workflow step add` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…not the parser's own usage string", not_the_usage_string(r), json.dumps(r)[:300])
            check("…the step is really on disk",
                  "step-one" in on_disk(f"extensions/workflows/{wslug}.yaml"),
                  on_disk(f"extensions/workflows/{wslug}.yaml")[:300])

            r = ctl("ext", "workflow", "step", "edit", wslug, "step-one",
                    json.dumps({"message": "First"}))
            check("`ext workflow step edit` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…and it changed on disk",
                  "First" in on_disk(f"extensions/workflows/{wslug}.yaml"))

            # one real step and a `start` now exists, so this is the first
            # point `enable`'s full validation pass (`workflows._gate`) can
            # honestly pass — tried any earlier, it refuses for having no
            # steps, which would prove nothing about this CLI door.
            r = ctl("ext", "workflow", "enable", wslug)
            check("`ext workflow enable` answers ok",
                  r.get("ok") is True and (r.get("item") or {}).get("enabled") is True,
                  json.dumps(r)[:300])
            r = ctl("ext", "workflow", "disable", wslug)
            check("`ext workflow disable` answers ok",
                  (r.get("item") or {}).get("enabled") is False, json.dumps(r)[:200])

            r = ctl("ext", "workflow", "step", "add", wslug,
                    json.dumps({"id": "step-two", "kind": "stop"}))
            check("a second step add answers ok", r.get("ok") is True, json.dumps(r)[:300])
            r = ctl("ext", "workflow", "step", "move", wslug, "step-two")
            check("`ext workflow step move` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            r = ctl("ext", "workflow", "step", "delete", wslug, "step-two")
            check("`ext workflow step delete` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…and it is off disk",
                  "step-two" not in on_disk(f"extensions/workflows/{wslug}.yaml"))

            r = ctl("ext", "workflow", "delete", wslug)
            check("`ext workflow delete` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            check("…and it is gone from disk",
                  on_disk(f"extensions/workflows/{wslug}.yaml") == "")

            print("\nAUDIT — `ext audit [--area <a>]…`")
            r = ctl("ext", "audit")
            check("`ext audit` (bare) answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…not the parser's own usage string", not_the_usage_string(r), json.dumps(r)[:300])
            check("…with the shape `audit.run` answers",
                  "findings" in r and "label" in r, json.dumps(r)[:300])
            r = ctl("ext", "audit", "--area", "trigger")
            check("`ext audit --area trigger` answers ok too",
                  r.get("ok") is True, json.dumps(r)[:300])

            print("\nMIGRATE — `ext migrate status|apply [--kind] [--dry-run]`")
            r = ctl("ext", "migrate", "status")
            check("`ext migrate status` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…not the parser's own usage string", not_the_usage_string(r), json.dumps(r)[:300])
            check("…with the shape `migrate_apply.status` answers",
                  "outstanding" in r, json.dumps(r)[:300])
            r = ctl("ext", "migrate", "apply", "--dry-run")
            check("`ext migrate apply --dry-run` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…not the parser's own usage string", not_the_usage_string(r), json.dumps(r)[:300])
            check("…with the shape `migrate_apply.apply` answers",
                  "migrated" in r, json.dumps(r)[:300])

            print("\nthe drift guard — a seventh kind cannot repeat this silently")
            advertised = ({k for k, reg in ext_index._KINDS.items() if reg.actions}  # noqa: SLF001
                          | {v for v in ext_index._VERBS  # noqa: SLF001
                             if " " not in v and v not in ("list", "show")})
            check("taskctl's ext branch has not drifted from what the index "
                  "advertises",
                  taskctl._EXT_KIND_WORDS == advertised,  # noqa: SLF001
                  f"{sorted(taskctl._EXT_KIND_WORDS)} != {sorted(advertised)}")

        finally:
            vs.stop()
            workers_mod.SOCKET_PATH = orig_sock

    print(f"\n{'FAILED' if FAILED else 'all good'}"
          + (f" — {FAILED} check(s)" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
