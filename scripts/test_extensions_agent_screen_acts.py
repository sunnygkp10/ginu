#!/usr/bin/env python3
"""extensions/14 (`agentswrite`) — the Agents "+ new agent" builder's own
direct acts (`vori/session.py`'s `_state_register_acts`): `agent_propose`
(task 12's draft-and-show step, never writes), `agent_create` (the
acceptance — always `accepted=True`), `agent_delete`.

Built the same way `test_extensions_surface_screen_acts.py` does: boot a
bare `Session` shell, call `_state_register_acts`, invoke the registered
handlers directly.

Run:  python scripts/test_extensions_agent_screen_acts.py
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
        from vori.extensions import agents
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

        for name in ("agent_propose", "agent_create", "agent_delete",
                    "agent_references", "agent_body_edit"):
            check(f"{name} is registered", name in acts)

        print("agent_propose never writes — a draft comes back, nothing new on disk")
        before = {r["slug"] for r in agents.list_agents()}
        result = acts["agent_propose"]({"name": "Ticket Triage",
                                        "description": "Sorts incoming tickets by urgency."})
        ok, why, *rest = result
        data = rest[0] if rest else None
        check("it succeeds", ok, why)
        check("status is proposed", data is not None and data.get("status") == "proposed", str(data))
        check("a use-when came back", bool(data and data.get("use_when")), str(data))
        after = {r["slug"] for r in agents.list_agents()}
        check("no new agent landed on disk", after == before, str(after - before))

        print("agent_propose refuses with no name")
        ok, why, *_ = acts["agent_propose"]({"name": "  "})
        check("it fails", ok is False)
        check("naming the reason", "name" in why, why)

        print("agent_create writes for real — always accepted, one call")
        ok, why, data = acts["agent_create"]({
            "name": "Ticket Triage", "use_when": "sorting incoming tickets by urgency",
            "tier": "standard", "mandate": "code",
            "products": ["support"], "tools": ["search"], "body": "You triage tickets.",
        })
        check("it succeeds", ok, why)
        slug = data.get("slug") if data else ""
        check("a slug came back", slug == "ticket-triage", str(data))
        row = agents.get_agent(slug)
        check("it is really on disk", row is not None)
        check("use_when landed", row is not None and row.get("use_when") == "sorting incoming tickets by urgency", str(row))
        check("products landed", row is not None and row.get("products") == ["support"], str(row))

        print("agent_create refuses a name collision")
        ok, why, *_ = acts["agent_create"]({
            "name": "Ticket Triage", "use_when": "a duplicate",
        })
        check("it fails", ok is False)
        check("naming the collision", "already exists" in why, why)

        print("agent_references reports honestly empty — no trigger or workflow step names this agent")
        ok, why, data = acts["agent_references"]({"slug": slug})
        check("it succeeds", ok, why)
        check("no referrers", data is not None and data.get("refs") == [], str(data))

        print("agent_body_edit fails gracefully with no review surface wired "
              "(this harness never calls _state_wire_review — the real "
              "session does, at boot)")
        ok, why, *_ = acts["agent_body_edit"]({"slug": slug})
        check("it fails, not crashes", ok is False)
        check("naming the reason", "review surface" in why, why)

        print("_agent_review_closed commits the raw file as-is on accept — "
              "the same 'the review edited the working tree, accept commits "
              "it' contract Work.commit_file gives a stage or a note")
        full = os.path.join(str(sess._memory.vault.path), "extensions", "agents", f"{slug}.md")
        with open(full, encoding="utf-8") as f:
            original = f.read()
        edited = original.replace("You triage tickets.", "You triage tickets fast.")
        with open(full, "w", encoding="utf-8") as f:
            f.write(edited)
        sess._agent_review_closed(f"vori:extensions/agents/{slug}.md", accepted=True)
        row = agents.get_agent(slug)
        check("the edited body landed", row is not None and "fast" in row.get("body", ""), str(row))

        print("…and a REFUSED (abandoned) review never commits — the file on "
              "disk may still carry the edit (abandon's own job to revert), "
              "but nothing new lands as a vault commit")
        import subprocess
        vault_path = str(sess._memory.vault.path)
        before = subprocess.run(
            ["git", "-C", vault_path, "rev-list", "--count", "HEAD"],
            capture_output=True, text=True, check=True).stdout.strip()
        with open(full, "w", encoding="utf-8") as f:
            f.write(edited.replace("fast", "faster still"))
        sess._agent_review_closed(f"vori:extensions/agents/{slug}.md", accepted=False)
        after = subprocess.run(
            ["git", "-C", vault_path, "rev-list", "--count", "HEAD"],
            capture_output=True, text=True, check=True).stdout.strip()
        check("no new commit landed", after == before, f"{before} -> {after}")

        print("B3/B4: wiring the real review manager — 'edit >' commits go "
              "through review_accept from here on, the exact door the "
              "screen uses")
        Session._state_wire_review(sess, srv)
        acts = srv._acts  # re-peek: _state_wire_review registered more
        vault_path = str(sess._memory.vault.path)

        def head_text(rel: str) -> str:
            """What's actually committed, as opposed to whatever the
            working file says — the two must be told apart everywhere
            below, since a rejection deliberately leaves the file edited
            but uncommitted."""
            r = subprocess.run(["git", "-C", vault_path, "show", f"HEAD:{rel}"],
                              capture_output=True, text=True, check=True)
            return r.stdout

        def edit_whole_file(full_path: str, new_text: str) -> None:
            """The review's OWN tracked edit path (span rewrite over the
            whole file) rather than a bare write — keeps `a['hashes']`
            in step with disk the same way a real edit surface would, so
            the accept-time drift guard (review.py's `expect=`) checks
            what it's meant to check here rather than an unrelated,
            pre-existing wrinkle in how that guard interacts with a raw
            out-of-band write."""
            with open(full_path, encoding="utf-8") as f:
                n = len(f.read().splitlines())
            ok_rw, why_rw = sess._review.rewrite(
                os.path.basename(full_path), 1, n, new_text)
            check(f"setup: rewrite onto {os.path.basename(full_path)} lands",
                  ok_rw, why_rw)

        rel = f"extensions/agents/{slug}.md"

        print("B3: a raw edit that fails area validation (a bad tier) is "
              "refused — never committed, the same check update_agent's "
              "patch already enforces")
        ok, why, _view = sess._review.open_for_file(full, agent=f"vori:{rel}")
        check("the review opens on the agent's own file", ok, why)
        with open(full, encoding="utf-8") as f:
            good_content = f.read()
        check("sanity: the fixture really says tier: standard",
              "tier: standard" in good_content, good_content)
        committed_before = head_text(rel)

        edit_whole_file(full, good_content.replace("tier: standard", "tier: apex"))
        ok, why = acts["review_accept"]({"summary": "sneaking apex in"})
        check("the bad tier is refused, not accepted", ok is False)
        check("naming apex as the reason", "apex" in why, why)
        # the scratchpad shows this string verbatim to the person who has
        # to fix the edit — a refusal is a verdict on their text, not a
        # traceback, so no exception type may ride in front of it
        check("no exception class name leaks into the refusal",
              "Error:" not in why, why)
        check("the review is left OPEN by the rejection, not half-closed "
              "(agentedit/B4)", sess._review.view() != {})
        check("nothing committed — HEAD's copy is untouched",
              head_text(rel) == committed_before)
        check("the user's rejected edit is still on disk, not reverted — "
              "nothing to retype", "tier: apex" in open(full).read())

        print("B3/B4: fixing the SAME open review and accepting again "
              "succeeds and closes it for real")
        check("sanity: the fixture body is what this step expects to replace",
              "You triage tickets faster still." in good_content, good_content)
        edit_whole_file(full, good_content.replace(
            "You triage tickets faster still.", "You triage tickets fastest."))
        ok, why = acts["review_accept"]({"summary": "fixed the tier back"})
        check("the corrected edit is accepted", ok, why)
        check("the review is actually closed now", sess._review.view() == {})
        check("the fix actually landed in HEAD, not just on disk",
              "fastest" in head_text(rel) and "tier: apex" not in head_text(rel))
        row = agents.get_agent(slug)
        check("…and reading it back agrees",
              row is not None and "fastest" in row.get("body", ""), str(row))

        print("B3: a raw edit cannot change `slug` either — same identity "
              "rule update_agent enforces, on every agent, not just a "
              "system one")
        with open(full, encoding="utf-8") as f:
            current_content = f.read()
        ok, why, _view = sess._review.open_for_file(full, agent=f"vori:{rel}")
        check("review reopens on the (now-fixed) agent file", ok, why)
        edit_whole_file(full, current_content.replace(
            f"slug: {slug}", "slug: not-the-real-slug"))
        ok, why = acts["review_accept"]({"summary": "renaming the slug"})
        check("changing the slug is refused", ok is False)
        check("naming slug as the reason", "slug" in why, why)
        check("the review stays open after the slug refusal",
              sess._review.view() != {})
        # leave the review clean for what follows: undo the bad edit and
        # accept the harmless no-op, closing this review out
        edit_whole_file(full, current_content)
        ok, why = acts["review_accept"]({"summary": "leaving it as is"})
        check("reverting the slug and accepting again closes the review", ok, why)

        print("B3: AG-6 — the same raw-edit door cannot smuggle a "
              "tier/mandate/tools change through a system agent either")
        sys_row = agents.create_agent(
            {"name": "Spine One", "use_when": "being one of vori's own",
             "tier": "light", "mandate": "read_only", "body": "You spine.",
             "system": True},
            writer=sess._memory.writer, actor="test")
        sys_slug = sys_row["slug"]
        sys_rel = f"extensions/agents/{sys_slug}.md"
        full_s = os.path.join(vault_path, "extensions", "agents", f"{sys_slug}.md")
        with open(full_s, encoding="utf-8") as f:
            sys_original = f.read()
        sys_committed = head_text(sys_rel)
        ok, why, _view = sess._review.open_for_file(full_s, agent=f"vori:{sys_rel}")
        check("review opens on the system agent's file", ok, why)

        edit_whole_file(full_s, sys_original.replace("tier: light", "tier: deep"))
        ok, why = acts["review_accept"]({"summary": "bumping tier"})
        check("AG-6 refuses the tier change even with no patch involved",
              ok is False)
        check("naming AG-6", "AG-6" in why, why)
        check("the review stays open after the AG-6 refusal",
              sess._review.view() != {})
        check("the system agent's committed tier never moved",
              head_text(sys_rel) == sys_committed)

        print("…but a body-only edit on that same system agent — what AG-6 "
              "still allows — commits fine")
        edit_whole_file(full_s, sys_original.replace(
            "You spine.", "You spine, reworded."))
        ok, why = acts["review_accept"]({"summary": "just wording"})
        check("a body-only edit on a system agent still commits", ok, why)
        check("the reworded body actually landed in HEAD",
              "reworded" in head_text(sys_rel))
        row = agents.get_agent(sys_slug)
        check("…and the stored tier is still light, untouched",
              row is not None and row.get("tier") == "light", str(row))

        print("agent_delete removes it, and a second delete refuses by name")
        ok, why, *_ = acts["agent_delete"]({"slug": slug})
        check("delete succeeds", ok, why)
        check("it is really gone", agents.get_agent(slug) is None)
        ok, why, *_ = acts["agent_delete"]({"slug": slug})
        check("deleting again refuses", ok is False)
        check("naming the agent", slug in why, why)

        print()
        if FAILED:
            print(f"{FAILED} check(s) failed")
            return 1
        print("all good")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
