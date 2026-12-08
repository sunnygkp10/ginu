#!/usr/bin/env python3
"""B3 — Skills and Agents get a voice door, driven through the real one.

The e2e report's B3: `skill_verbs.SkillVerbs` was a complete, tested module
referenced NOWHERE outside itself, so a skill could be created through no
door at all; and Agents had screen acts but no `agent-*` action in `on_ext`,
so they were screen-only. This file is the proof that both are now
reachable, and it is deliberately built the way B1's lesson demands:

**Nothing below calls `on_ext` as a bare function for a happy path.** Every
write goes `argv → vori.taskctl.main() → a real JSON line → a real unix
socket → VerbServer → Session._ext_verb → on_ext → the vault`. That is the
whole chain the model uses, and it is the chain that was silently missing
its middle in B1 while the unit tests stayed green. The two-line proof that
the dispatch entry is load-bearing is at the very bottom: with
`verbs.SKILL_SUBS`/`AGENT_SUBS` emptied — deleting the dispatch entry, in
effect — the same socket call comes back `unknown ext action`.

A few validation branches call `on_ext` shapes over the same socket rather
than a second way in; only the drift checks read Python directly.

Everything lives under one temporary directory, including
`VORI_CLAUDE_SKILLS` — this file creates and deletes skills, and the
adapter that mirrors them deletes directories under the real
`~/.claude/skills` if nobody points it somewhere else.

Run:  .venv/bin/python scripts/test_extensions_skill_agent_doors.py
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


def check(name: str, ok: bool, detail: str = "") -> None:
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


class FakeReview:
    """Stands in for the session's review surface. `_agent_review_open`
    asks it for a lease on a real path; what matters here is that the
    request reached the session's method at all, and that opening a body
    for editing writes nothing."""

    def __init__(self) -> None:
        self.opened: list[str] = []

    def open_for_file(self, path, agent=""):
        self.opened.append(str(path))
        return True, "rev_1", None


def main() -> int:
    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        # NEVER the real ~/.claude/skills: the sync adapter prunes
        # directories under this root, and that delete is final.
        claude_root = os.path.join(tmp, "claude", "skills")
        os.environ["VORI_CLAUDE_SKILLS"] = claude_root

        from vori import ipc, taskctl
        from vori import workers as workers_mod
        from vori.config import CFG
        from vori.extensions import index as ext_index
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
        CFG.STATE_DIR = os.path.join(tmp, "state")   # never the real ~/.vori/state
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
        # taskctl runs in this process, so it plays the session's engine;
        # anything else on the socket is a lane, and lanes may not write
        # extensions (plan §5.3 G1/G2, scripts/test_ext_caller_identity.py).
        vs.session_pids = lambda: {os.getpid()}
        sess._verb_server = vs
        Session._wire_vault_verbs(sess)
        vs.start()

        def raw(payload: dict) -> dict:
            """One JSON line down the socket, one back."""
            s = ipc.connect(scratch_sock, timeout=10)
            s.sendall(json.dumps(payload).encode() + b"\n")
            line = s.makefile("r").readline()
            s.close()
            return json.loads(line or "{}")

        _orig_request = taskctl.request

        def ctl(*argv: str) -> dict:
            """`python -m vori.taskctl <argv>` — argv parsing included, so
            a door this file proves is a door the model can actually type.
            Only the socket path is redirected."""
            taskctl.request = lambda payload: _orig_request(payload, path=scratch_sock)
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    taskctl.main(list(argv))
            finally:
                taskctl.request = _orig_request
            return json.loads(out.getvalue().strip().splitlines()[-1])

        def skill_text(slug: str) -> str:
            p = vault_dir / "extensions" / "skills" / slug / "SKILL.md"
            return p.read_text() if p.is_file() else ""

        def agent_text(slug: str) -> str:
            p = vault_dir / "extensions" / "agents" / f"{slug}.md"
            return p.read_text() if p.is_file() else ""

        try:
            print("\nSKILLS — the area that had no door at all")

            print("create")
            r = ctl("ext", "skill", "create",
                    '{"name": "How we write tests", '
                    '"use_when": "writing or reviewing tests on this team", '
                    '"body": "# How we write tests\\n\\nOne assertion per case."}')
            check("`ext skill create` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            slug = ((r.get("item") or {}).get("slug")) or ""
            check("…with the new slug", slug == "how-we-write-tests", json.dumps(r)[:300])
            check("…and the SKILL.md is on disk in the vault",
                  "One assertion per case." in skill_text(slug), skill_text(slug)[:200])
            listed = ctl("ext", "list", "--kind", "skill")
            check("…and `ext list --kind skill` finds it",
                  any(i.get("slug") == slug for i in (listed.get("items") or [])),
                  json.dumps(listed)[:300])
            check("…and the CLI-visible copy was synced under the scratch root, "
                  "never the real ~/.claude",
                  os.path.isfile(os.path.join(claude_root, slug, "SKILL.md")),
                  claude_root)

            print("create refuses what it should")
            r = ctl("ext", "skill", "create", '{"name": "Nameless use-when"}')
            check("no use-when is refused (SK-13)", r.get("ok") is False, json.dumps(r)[:200])
            check("…naming the field", "use_when" in str(r.get("error")), json.dumps(r)[:200])
            r = ctl("ext", "skill", "create", '{"use_when": "sometimes"}')
            check("no name is refused", r.get("ok") is False, json.dumps(r)[:200])
            r = ctl("ext", "skill", "create", '{"name": "X", "use_when": "y", "colour": "red"}')
            check("a field a skill does not have is refused by name",
                  r.get("ok") is False and "colour" in str(r.get("error")),
                  json.dumps(r)[:200])

            print("edit")
            r = ctl("ext", "skill", "edit", slug,
                    '{"use_when": "writing tests, and reviewing anybody else\'s"}')
            check("`ext skill edit` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…and the use-when changed on disk",
                  "reviewing anybody else" in skill_text(slug), skill_text(slug)[:300])
            r = ctl("ext", "skill", "edit", "no-such-skill", '{"use_when": "x"}')
            check("editing a skill that isn't there is not_found",
                  r.get("ok") is False, json.dumps(r)[:200])
            r = ctl("ext", "skill", "edit", slug, '{"tier": "hard"}')
            check("a field a skill does not have is refused by name",
                  r.get("ok") is False and "tier" in str(r.get("error")),
                  json.dumps(r)[:200])

            print("disable / enable")
            r = ctl("ext", "skill", "disable", slug)
            check("`ext skill disable` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            check("…and it reads disabled", (r.get("item") or {}).get("enabled") is False,
                  json.dumps(r)[:200])
            r = ctl("ext", "skill", "enable", slug)
            check("`ext skill enable` puts it back",
                  (r.get("item") or {}).get("enabled") is True, json.dumps(r)[:200])

            print("install — the SK-13 proposal gate, over the socket")
            before = {i.get("slug") for i in (ctl("ext", "list", "--kind", "skill")
                                              .get("items") or [])}
            r = ctl("ext", "skill", "install",
                    '{"text": "# Deploying\\n\\nTag, then push the tag."}')
            check("a source with no use-when comes back proposed",
                  r.get("status") == "proposed", json.dumps(r)[:300])
            check("…with a drafted use-when to show", bool(r.get("proposed_use_when")),
                  json.dumps(r)[:300])
            after = {i.get("slug") for i in (ctl("ext", "list", "--kind", "skill")
                                             .get("items") or [])}
            check("…and NOTHING was written", after == before, str(after - before))
            r = ctl("ext", "skill", "install",
                    '{"text": "# Deploying\\n\\nTag, then push the tag.", '
                    '"use_when": "shipping a release"}')
            check("the second call, with the accepted use-when, installs",
                  r.get("status") == "installed", json.dumps(r)[:300])
            installed = r.get("slug") or ""
            check("…and it is on disk", "push the tag" in skill_text(installed),
                  skill_text(installed)[:200])
            r = ctl("ext", "skill", "install", '{"text": "a", "url": "http://x"}')
            check("two sources at once is refused", r.get("ok") is False,
                  json.dumps(r)[:200])

            print("export — the native form, no vori: block")
            r = ctl("ext", "skill", "export", installed)
            check("`ext skill export` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            check("…as a plain .md, since this one has no resource files",
                  r.get("filename") == f"{installed}.md", json.dumps(r)[:200])
            check("…carrying the body", "push the tag" in str(r.get("text")),
                  str(r.get("text"))[:200])
            check("…and NOT vori's own bookkeeping block",
                  "vori:" not in str(r.get("text")), str(r.get("text"))[:200])
            dest = os.path.join(tmp, "exports")
            os.makedirs(dest)
            r = ctl("ext", "skill", "export", installed, dest)
            check("…and with a path it writes the file there",
                  os.path.isfile(os.path.join(dest, f"{installed}.md")),
                  json.dumps(r)[:200])

            print("scan / adopt — decision 11, read then copy")
            repo = os.path.join(tmp, "somerepo")
            found_dir = os.path.join(repo, ".claude", "skills", "release-notes")
            os.makedirs(found_dir)
            with open(os.path.join(found_dir, "SKILL.md"), "w") as f:
                f.write("---\nname: release-notes\ndescription: writing the "
                        "release notes\n---\n\nGroup by area, not by commit.\n")
            r = ctl("ext", "skill", "scan", repo)
            check("`ext skill scan` finds it", any(
                x.get("slug") == "release-notes" for x in (r.get("found") or [])),
                json.dumps(r)[:300])
            r = ctl("ext", "skill", "adopt", repo, "release-notes")
            check("`ext skill adopt` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            adopted = (r.get("item") or {}).get("slug") or ""
            check("…and the vault copy carries the source's own body verbatim",
                  "Group by area, not by commit." in skill_text(adopted),
                  skill_text(adopted)[:200])
            check("…while the repo's own copy is untouched",
                  "vori:" not in open(os.path.join(found_dir, "SKILL.md")).read())

            print("delete")
            r = ctl("ext", "skill", "delete", adopted)
            check("`ext skill delete` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            # Every file in the directory, `SKILL.md` and any resource
            # beside it, in one commit. The now-empty directory itself is
            # left behind — git does not track one, `list_slugs()` globs
            # `*/SKILL.md` so it is invisible to every reader, and that is
            # `Skills.delete`'s own long-standing behaviour, not this
            # door's.
            check("…and the SKILL.md is gone", skill_text(adopted) == "")
            check("…and it is out of `ext list`", not any(
                i.get("slug") == adopted
                for i in (ctl("ext", "list", "--kind", "skill").get("items") or [])))

            print("\nAGENTS — screen-only until now")

            print("create is a conversation, not a silent write")
            before = {i.get("slug") for i in (ctl("ext", "list", "--kind", "agent")
                                             .get("items") or [])}
            r = ctl("ext", "agent", "create",
                    '{"name": "Alarm Triage", "description": "Sorts incoming '
                    'alarms by urgency. Reads dashboards.", "tier": "light", '
                    '"mandate": "read_only"}')
            item = r.get("item") or {}
            check("`ext agent create` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…proposed, not created", item.get("status") == "proposed",
                  json.dumps(r)[:300])
            check("…with a drafted use-when to show first", bool(item.get("use_when")),
                  json.dumps(r)[:300])
            check("…and the ninth pair reads slot '—' (decision 7a)",
                  item.get("slot") == "—", json.dumps(r)[:300])
            after = {i.get("slug") for i in (ctl("ext", "list", "--kind", "agent")
                                            .get("items") or [])}
            check("…and NOTHING was written", after == before, str(after - before))

            r = ctl("ext", "agent", "create",
                    '{"name": "Alarm Triage", "use_when": "an alarm needs '
                    'triaging", "body": "You sort alarms by urgency.", '
                    '"tier": "light", "mandate": "read_only"}', "--accept")
            check("…and --accept is what writes", r.get("ok") is True, json.dumps(r)[:300])
            agent_slug = (r.get("item") or {}).get("slug") or ""
            check("…the agent is on disk", "sort alarms by urgency" in agent_text(agent_slug),
                  agent_text(agent_slug)[:200])
            listed = ctl("ext", "list", "--kind", "agent")
            check("…and `ext list --kind agent` finds it",
                  any(i.get("slug") == agent_slug for i in (listed.get("items") or [])),
                  json.dumps(listed)[:200])

            print("edit — the envelope, never the body")
            r = ctl("ext", "agent", "edit", agent_slug,
                    '{"use_when": "an alarm needs triaging, out of hours"}')
            check("`ext agent edit` answers ok", r.get("ok") is True, json.dumps(r)[:300])
            check("…and the use-when changed on disk",
                  "out of hours" in agent_text(agent_slug), agent_text(agent_slug)[:300])
            before_body = agent_text(agent_slug)
            r = ctl("ext", "agent", "edit", agent_slug, '{"body": "Do something else."}')
            check("a patch carrying a body is REFUSED — the screen opens a "
                  "review for that, and there must not be a second behaviour",
                  r.get("ok") is False, json.dumps(r)[:300])
            check("…naming the door that does exist",
                  "body-edit" in str(r.get("error")), json.dumps(r)[:300])
            check("…and the stored body is untouched",
                  agent_text(agent_slug) == before_body)
            r = ctl("ext", "agent", "edit", "no-such-agent", '{"use_when": "x"}')
            check("editing an agent that isn't there is not_found",
                  r.get("ok") is False and r.get("code") == "not_found",
                  json.dumps(r)[:200])

            print("body-edit — the same review surface the screen opens")
            opened_before = len(review.opened)
            r = ctl("ext", "agent", "body-edit", agent_slug)
            check("`ext agent body-edit` answers ok", r.get("ok") is True,
                  json.dumps(r)[:300])
            check("…and it reached the SESSION's review surface, not a "
                  "second implementation", len(review.opened) == opened_before + 1,
                  str(review.opened))
            check("…on the agent's own file",
                  review.opened[-1].endswith(f"extensions/agents/{agent_slug}.md"),
                  str(review.opened[-1]))
            check("…and it wrote nothing by itself",
                  agent_text(agent_slug) == before_body)
            r = ctl("ext", "agent", "body-edit", "no-such-agent")
            check("…on a missing agent it says so, as not_found rather than "
                  "as a shut surface", r.get("ok") is False
                  and r.get("code") == "not_found", json.dumps(r)[:200])

            print("install — the same proposal gate agents already had")
            r = ctl("ext", "agent", "install",
                    '{"text": "# Dashboard Reader\\n\\nYou read dashboards."}')
            check("a source with no use-when comes back proposed",
                  (r.get("item") or {}).get("status") == "proposed", json.dumps(r)[:300])
            r = ctl("ext", "agent", "install",
                    '{"text": "# Dashboard Reader\\n\\nYou read dashboards.", '
                    '"use_when": "a dashboard needs reading"}')
            check("…and with one it installs", r.get("ok") is True, json.dumps(r)[:300])
            installed_agent = (r.get("item") or {}).get("slug") or ""
            check("…on disk", "You read dashboards." in agent_text(installed_agent),
                  agent_text(installed_agent)[:200])

            print("disable / enable / delete")
            r = ctl("ext", "agent", "disable", agent_slug)
            check("`ext agent disable` answers ok and flips only enabled",
                  r.get("ok") is True and (r.get("item") or {}).get("enabled") is False,
                  json.dumps(r)[:200])
            r = ctl("ext", "agent", "enable", agent_slug)
            check("`ext agent enable` puts it back",
                  (r.get("item") or {}).get("enabled") is True, json.dumps(r)[:200])
            r = ctl("ext", "agent", "delete", installed_agent)
            check("`ext agent delete` answers ok", r.get("ok") is True, json.dumps(r)[:200])
            check("…and the file is gone", agent_text(installed_agent) == "")
            system_agent = next(
                (i.get("slug") for i in (ctl("ext", "list", "--kind", "agent")
                                         .get("items") or [])
                 if i.get("system") is True), "")
            r = ctl("ext", "agent", "delete", system_agent)
            check("…and one of vori's own agents still refuses (AG-6)",
                  r.get("ok") is False, json.dumps(r)[:200])

            print("\nthe grammar names them, because they are now real")
            block = ext_index.extensions_mode()
            check("`ext skill create|…` is in the model's grammar",
                  "ext skill " + "|".join(ext_verbs.SKILL_SUBS) in block,
                  block[:400])
            check("`ext agent create|…` is in it too",
                  "ext agent " + "|".join(ext_verbs.AGENT_SUBS) in block,
                  block[:400])
            check("taskctl's own list has not drifted from the dispatch (skills)",
                  taskctl._SKILL_SUBS == ext_verbs.SKILL_SUBS,
                  f"{taskctl._SKILL_SUBS} != {ext_verbs.SKILL_SUBS}")
            check("…nor for agents",
                  taskctl._AGENT_SUBS == ext_verbs.AGENT_SUBS,
                  f"{taskctl._AGENT_SUBS} != {ext_verbs.AGENT_SUBS}")

            print("\nand the dispatch entry is what makes all of that work")
            # Empty the dispatch tuples — the same thing deleting the
            # `if action in (...)` line would do — and the identical socket
            # call falls through to `unknown ext action`. Without this,
            # nothing above proves the door is the reason it worked.
            keep_s, keep_a = ext_verbs.SKILL_SUBS, ext_verbs.AGENT_SUBS
            try:
                ext_verbs.SKILL_SUBS = ()
                ext_verbs.AGENT_SUBS = ()
                r = raw({"verb": "ext", "action": "skill-create",
                         "fields": {"name": "n", "use_when": "u"}})
                check("with the skill dispatch gone, `skill-create` is unknown",
                      r.get("ok") is False
                      and "unknown ext action" in str(r.get("error")),
                      json.dumps(r)[:200])
                r = raw({"verb": "ext", "action": "agent-create",
                         "fields": {"name": "n"}})
                check("with the agent dispatch gone, `agent-create` is unknown",
                      r.get("ok") is False
                      and "unknown ext action" in str(r.get("error")),
                      json.dumps(r)[:200])
            finally:
                ext_verbs.SKILL_SUBS, ext_verbs.AGENT_SUBS = keep_s, keep_a
            r = raw({"verb": "ext", "action": "skill-create",
                     "fields": {"name": "Back Again", "use_when": "proving it"}})
            check("…and putting it back makes the same call work again",
                  r.get("ok") is True, json.dumps(r)[:200])

        finally:
            vs.stop()
            workers_mod.SOCKET_PATH = orig_sock

    print(f"\n{'FAILED' if FAILED else 'all good'}"
          + (f" — {FAILED} check(s)" if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
