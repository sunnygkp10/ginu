"""A live state server with a scripted session — the SPA's real-path harness.

Runs the actual Store → Bus → Relay → WebSocket → browser chain with no
audio and no model: slices seed from the fixtures, then a scripted feed
mutates them — tail lines, level sweeps, a permission ask, a mode flip —
so the browser at http://127.0.0.1:<port>/ shows live movement over the
REAL protocol. This is what the acceptance record points Chrome at.

    python scripts/serve_state_demo.py [port]
"""

from __future__ import annotations

import pathlib
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import fixtures, runtime, schema  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    # Serve the new SPA when it has been built (pnpm --filter vori-web
    # build); fall back to the old vori/web otherwise. Deep-link refresh
    # (GET /agents) still 404s — the index fallback is a one-line
    # vori/state/server.py change deferred to pass two.
    dist = pathlib.Path(__file__).resolve().parent.parent / "vori-web" / "dist"
    web_root = str(dist) if dist.is_dir() else None
    runtime.reset()
    rt = runtime.get()
    writers = {name: rt.claim(name) for name in schema.SLICES}
    for name, make in fixtures.ALL.items():
        data = schema.to_json(make())
        data.pop("schema_version", None)
        writers[name].update(lambda d, _data=data: d.update(_data))
    relay = Relay(rt)
    srv = StateServer(rt, relay, port=port, web_root=web_root)
    # the landing (home brief 10r): the demo boots there; Start (mic_mute
    # off) and a typed say are the doors that end it, once
    writers["session"].update(lambda d: d.update(landing=True, mic_attention="text",
                                                 activity="muted"),
                              kind="session_changed")

    def mic_mute(p):
        on = bool(p.get("on"))
        writers["session"].update(
            lambda d: d.update(mic_attention="text" if on else "voice",
                               activity="muted" if on else "listening",
                               landing=d["landing"] and on),
            kind="session_changed")
        return True, "named-only" if on else "listening"

    def speaker_mute(p):
        on = bool(p.get("on"))
        writers["session"].update(lambda d: d.update(speaker_muted=on),
                                  kind="session_changed")
        return True, "muted" if on else "audible"

    srv.register_act("mic_mute", mic_mute)
    srv.register_act("speaker_mute", speaker_mute)
    srv.register_act("approve", lambda p: (
        writers["permissions"].update(lambda d: d.update(pending=[]),
                                      kind="permission_answered"),
        writers["attention"].update(
            lambda d: d.update(queue=[i for i in d["queue"]
                                      if i.get("ref") != "permission"]),
            kind="attention_changed"),
        (True, "approved"))[-1])
    srv.register_act("deny", lambda p: (True, "denied"))
    def say(p):
        text = str(p.get("text", "")).strip()
        if not text:
            return False, "nothing to say"
        writers["conversation"].update(
            lambda d: d.update(lines=(d["lines"] + [{"kind": "you", "text": text}])[-60:]),
            kind="conversation_changed")
        writers["session"].update(lambda d: d.update(landing=False), kind="session_started")
        return True, "queued"

    srv.register_act("say", say)

    def attach(p):
        name = str(p.get("name", "")).strip() or "attachment"
        writers["conversation"].update(
            lambda d: d.update(lines=(d["lines"]
                                      + [{"kind": "notice",
                                          "text": f"📎 attached {name}"}])[-60:]),
            kind="conversation_line")
        return True, f"attached {name}"

    srv.register_act("attach", attach)

    # -- the tasks board (work-queue): fixture-backed acts ------
    import re as _re
    import time as _time

    def _agents_mut(fn):
        writers["agents"].update(lambda d: fn(d["agents"]),
                                 kind="agent_update")

    def _mk_queued(label, title, executor, priority="normal", prompt="",
                   source="", due=""):
        return {"label": label, "title": title, "status": "queued",
                "executor": executor, "priority": priority,
                "queued_at": _time.time(), "sort_key": 0.0,
                "source": source, "due": due, "task": prompt, "result": "",
                "tail": [], "dirty_files": 0, "commits": 0, "branch": "",
                "role": "" if executor == "me" else executor,
                "spawned_at": 0, "updated_at": _time.time(),
                "blocked_since": 0, "question": "", "summary": ""}

    def _mk_closed(label, title, executor, status, *, commits=0,
                   dirty=0, summary="", result="", seen=0.0, age_s=1800,
                   ran_s=1920):
        now = _time.time()
        return {"label": label, "title": title, "status": status,
                "executor": executor, "priority": "normal",
                "queued_at": 0.0, "sort_key": 0.0, "source": "", "due": "",
                "task": f"Full prompt for {title}, verbatim.", "result": result,
                "tail": [f"⟩ Edit  vori/{label}.py  +40 −12",
                         "All tests pass."] if executor != "me" else [],
                "dirty_files": dirty, "commits": commits,
                "branch": f"vori/{label}" if executor != "me" else "",
                "worktree_path": f"~/.vori/worktrees/{label}"
                                 if executor != "me" else "",
                "role": "" if executor == "me" else executor,
                "spawned_at": now - age_s - ran_s if executor != "me" else 0,
                "updated_at": now - age_s, "blocked_since": 0,
                "question": "", "summary": summary, "seen_at": seen,
                "run_id": f"{label}@{int(now - age_s - ran_s)}"
                          if executor != "me" else ""}

    _agents_mut(lambda a: a.update({
        "token-path": _mk_closed(
            "token-path", "Fix token path", "specialist", "finished",
            commits=4,
            summary="Moved token cache resolution to XDG paths, added a "
                    "migration for existing caches, and covered both with "
                    "tests. All 214 tests pass.",
            result="Moved token cache resolution to XDG paths…"),
        "asr-window": _mk_closed(
            "asr-window", "Tighten ASR retry window", "assistant", "failed",
            result="Traceback (most recent call last):\n  File "
                   "\"vori/ears.py\", line 212\nRuntimeError: retry "
                   "landed inside the same rate window",
            age_s=7200, seen=_time.time() - 7000),
        "dinner": _mk_closed("dinner", "Book the team dinner", "me", "done",
                             age_s=3600, seen=_time.time() - 3600),
        "sweep": _mk_queued("sweep", "Sweep open tickets", "analyst", "high",
                            "Sweep the open tickets and file what matters."),
        "milk": _mk_queued("milk", "Buy oat milk", "me",
                           due="Sep 19"),
        "slackw": _mk_queued("slackw", "Reply to the infra thread",
                             "assistant", "normal",
                             "Read the infra thread and draft a reply.",
                             source="slack-watch"),
    }))

    def task_queue(p):
        title = str(p.get("title", "")).strip()
        if not title:
            return False, "a task needs a title"
        label = str(p.get("label", "")).strip() or \
            _re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40]
        executor = str(p.get("executor", "assistant"))
        priority = str(p.get("priority", "normal"))
        rec = _mk_queued(label, title, executor, priority,
                         str(p.get("prompt", "")))
        # priority is behaviour: a HIGH agent task spawns on create
        ran = priority == "high" and executor != "me"
        if ran:
            rec.update(status="running", spawned_at=_time.time(),
                       run_id=f"{label}@{int(_time.time())}")
        _agents_mut(lambda a: a.__setitem__(label, rec))
        return (True, f"{'running' if ran else 'queued'} {label}",
                {"label": label, "spawned": ran})

    def task_seen(p):
        label = str(p.get("label", ""))
        def mut(a):
            r = a.get(label)
            if r and r.get("status") in {"finished", "failed", "cancelled",
                                         "orphaned", "done"} \
                    and not r.get("seen_at"):
                r["seen_at"] = _time.time()
        _agents_mut(mut)
        return True, "seen"

    def task_run(p):
        label = str(p.get("label", ""))
        def mut(a):
            r = a.get(label)
            if r and r.get("status") == "queued" and r.get("executor") != "me":
                r.update(status="running", spawned_at=_time.time())
        _agents_mut(mut)
        return True, f"running {label}"

    def task_done(p):
        label = str(p.get("label", ""))
        def mut(a):
            r = a.get(label)
            if r and r.get("status") == "queued" and r.get("executor") == "me":
                r.update(status="done", updated_at=_time.time())
        _agents_mut(mut)
        return True, "done"

    def task_reorder(p):
        label = str(p.get("label", ""))
        def mut(a):
            r = a.get(label)
            if r:
                r["sort_key"] = float(p.get("sort_key", 0))
        _agents_mut(mut)
        return True, "reordered"

    srv.register_act("task_queue", task_queue)
    srv.register_act("task_seen", task_seen)
    srv.register_act("task_run", task_run)
    srv.register_act("task_done", task_done)
    srv.register_act("task_reorder", task_reorder)
    srv.register_act("task_cancel", lambda p: (True, "cancelled — demo"))
    srv.register_act("task_show", lambda p: (True, "showing"))
    srv.register_act("navigate_report", lambda p: (True, "noted"))
    srv.register_act("always", lambda p: (True, "approved — and standing"))

    def agent_send(p):
        label, text = str(p.get("label", "")), str(p.get("text", "")).strip()
        relay.publish_stream("tail", {"label": label, "line": f"⟩ you: {text}"})
        return True, "sent"

    srv.register_act("agent_send", agent_send)
    def _archived_rows():
        # the archive plus every closed run still on the board — the
        # finished detail's "Open agent log" deep link resolves either way
        rows = [{
            "label": "review-sweep-0847", "role": "review", "status": "finished",
            "task": "review sweep", "result": "Report", "summary": "4m · ok",
            "spawned_at": 1787117599.8, "updated_at": 1787117839.8, "tail": [],
            "tool_uses": 9, "run_id": "review-sweep-0847@1787117599",
        }]
        snap, _v = rt.snapshot("agents")
        for r in snap.get("agents", {}).values():
            if r.get("status") in {"finished", "failed", "cancelled",
                                   "orphaned"} and r.get("spawned_at"):
                rows.append(dict(r))
        return rows

    def archived_list(p):
        # paginated, same shape as the real act (remote-state-transport
        # design §6.3) — the demo's own fixture list is tiny, but the web
        # bundle now expects `{rows, page, size, total}`, not a bare list.
        rows = _archived_rows()
        try:
            page = max(0, int(p.get("page", 0)))
        except (TypeError, ValueError):
            page = 0
        try:
            size = int(p.get("size", 50))
        except (TypeError, ValueError):
            size = 50
        size = max(1, min(size, 200))
        start = page * size
        return True, "", {"rows": rows[start:start + size], "page": page,
                          "size": size, "total": len(rows)}

    def archived_get(p):
        run_id = str(p.get("run_id") or "")
        for r in _archived_rows():
            key = r.get("run_id") or f"{r.get('label')}@{int(r.get('spawned_at') or 0)}"
            if key == run_id:
                return True, "", r
        return False, "not found"

    srv.register_act("archived_list", archived_list)
    srv.register_act("archived_get", archived_get)

    # memory: an in-memory copy of the fixture index, line-level like memmeta
    mem_lines = {
        f["name"]: [f"line {i + 1} of {f['name']}" for i in range(min(int(f.get("lines", 3)), 8))]
        for f in schema.to_json(fixtures.memory_meta()).get("files", [])
    }

    def _mem_reindex():
        writers["memory_meta"].update(
            lambda d: d.update(files=[dict(f, lines=len(mem_lines.get(f["name"], [])))
                                      for f in d["files"]]),
            kind="memory_changed")

    srv.register_act("memory_search", lambda p: (True, "", [
        {"name": n, "line": i + 1, "text": t}
        for n, lines in mem_lines.items()
        for i, t in enumerate(lines)
        if str(p.get("q", "")).lower() in (n + " " + t).lower()][:20]))
    srv.register_act("memory_read", lambda p: (
        (True, "", mem_lines[str(p.get("name", ""))])
        if str(p.get("name", "")) in mem_lines
        else (False, f"no memory file {p.get('name')!r}")))

    def memory_delete(p):
        name, line = str(p.get("name", "")), int(p.get("line", 0))
        if name not in mem_lines or not (1 <= line <= len(mem_lines[name])):
            return False, "no such line"
        mem_lines[name].pop(line - 1)
        _mem_reindex()
        return True, "deleted"

    def memory_add(p):
        name = str(p.get("name", ""))
        if name not in mem_lines:
            return False, f"no memory file {name!r}"
        mem_lines[name].append(str(p.get("text", "")))
        _mem_reindex()
        return True, "added"

    srv.register_act("memory_delete", memory_delete)
    srv.register_act("memory_add", memory_add)

    # settings + profile: mutate the slices the way settingspen/profile do
    def _set(field, value, note):
        writers["settings"].update(lambda d: d.update({field: value}),
                                   kind="settings_changed")
        return True, note

    srv.register_act("set_voice", lambda p: _set("voice", str(p.get("voice", "af_heart")),
                                                 f"voice is now {p.get('voice')}"))
    srv.register_act("play_sample", lambda p: (True, "playing"))

    def set_speed(p):
        delta = int(p.get("delta", 0))
        if delta == 0:
            return False, "delta must be +1 or -1"
        snap, _v = rt.snapshot("settings")
        sp = dict(snap["speed"])
        cur = round(min(sp["max"], max(sp["min"], sp["current"] + delta * sp["step"])), 2)
        sp["current"] = cur
        writers["settings"].update(lambda d: d.update(speed=sp), kind="settings_changed")
        return True, f"{cur:.1f}x"

    srv.register_act("set_speed", set_speed)
    srv.register_act("set_tone", lambda p: _set("tone", str(p.get("tone", "warm")),
                                                f"tone is {p.get('tone')}"))

    def set_eagerness(p):
        value = min(0.95, max(0.5, float(p.get("value", 0.8))))
        snap, _v = rt.snapshot("settings")
        ad = dict(snap["adaptive"], eagerness=value)
        writers["settings"].update(lambda d: d.update(adaptive=ad), kind="settings_changed")
        return True, f"eagerness {value:.2f}"

    srv.register_act("set_eagerness", set_eagerness)

    def profile_set(p):
        key, value = str(p.get("key", "")), str(p.get("value", ""))
        if not key:
            return False, "key required"

        def mut(d):
            rows = [f for f in d["fields"] if f["key"] != key]
            rows.append({"key": key, "value": value, "learned": "edited"})
            d.update(fields=rows)
        writers["profile"].update(mut, kind="profile_changed")
        return True, "saved"

    def profile_delete(p):
        key = str(p.get("key", ""))
        writers["profile"].update(
            lambda d: d.update(fields=[f for f in d["fields"] if f["key"] != key]),
            kind="profile_changed")
        return True, "deleted"

    srv.register_act("profile_set", profile_set)
    srv.register_act("profile_delete", profile_delete)

    # review: the fixture review, openable/closable, with file payloads
    demo_diff = ("--- a/vori/session.py\n+++ b/vori/session.py\n"
                 "@@ -1042,7 +1042,9 @@\n def _resolve(self):\n"
                 "-        gate = None\n+        gate = self._gate()\n"
                 "+        if gate is None:\n+            return\n")

    def review_open(p):
        active = schema.to_json(fixtures.review()).get("active", {})
        writers["review"].update(lambda d: d.update(active=active,
                                                    lease_paths=["vori/session.py"]),
                                 kind="review_opened")
        return True, "", active

    def _review_close(p):
        writers["review"].update(lambda d: d.update(active={}, lease_paths=[]),
                                 kind="review_closed")
        return True, "closed"

    srv.register_act("review_open", review_open)

    review_texts = {"default": demo_diff}

    srv.register_act("review_file", lambda p: (True, "", {
        "path": str(p.get("path", "")),
        "kind": "document" if str(p.get("path", "")).endswith(".md") else "diff",
        "text": review_texts.get(str(p.get("path", "")),
                                 review_texts["default"])}))

    def review_select(p):
        # the rewritten-cue demo, as the old fixture staged it: vori
        # answers in conversation, then rewrites the anchored span and
        # notes it in review.active.rewritten (the client refetches)
        path = str(p.get("path", ""))
        start, end = int(p.get("start", 1)), int(p.get("end", 1))

        def record_selection(d):
            active = dict(d["active"])
            active["selection"] = {"path": path, "start_line": start,
                                   "end_line": end}
            d.update(active=active)
        writers["review"].update(record_selection, kind="review_selected")

        def answer_and_rewrite():
            time.sleep(1.2)
            writers["conversation"].update(
                lambda d: d.update(lines=(d["lines"] + [{
                    "kind": "claude",
                    "text": "That loop can lean on the session backoff "
                            "instead of a magic constant — rewriting it "
                            "now."}])[-60:]),
                kind="conversation_changed")
            time.sleep(1.4)
            review_texts[path] = review_texts.get(
                path, review_texts["default"]).replace(
                "gate = self._gate()",
                "gate = self._gate(backoff=self.rate.backoff)")

            def note_rewrite(d):
                active = dict(d["active"])
                active["rewritten"] = list(active.get("rewritten", [])) + [{
                    "path": path, "start_line": start, "end_line": end,
                    "at": time.time()}]
                d.update(active=active)
            writers["review"].update(note_rewrite, kind="review_rewritten")

        threading.Thread(target=answer_and_rewrite, daemon=True).start()
        return True, "noted"

    srv.register_act("review_select", review_select)
    srv.register_act("review_rewrite", lambda p: (False, "demo server: read-only"))
    srv.register_act("review_accept", _review_close)
    srv.register_act("review_abandon", _review_close)

    # ── the vault-backed memory system (storage + memory specs) ─────────
    # A REAL MemorySystem over a scratch VORI_HOME: real git vault, real
    # index, real reconcile pipeline — only the classifier and encoder are
    # stand-ins (no model download for a demo).
    import os
    import tempfile

    if not os.environ.get("VORI_HOME"):
        os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-demo-home-")
    # `MemorySystem.boot()` wires the Claude-skills sync unconditionally
    # (memory/system.py), and that adapter's root is `~/.claude/skills` on
    # the real machine regardless of `VORI_HOME` (`VORI_HOME` only scopes
    # vori's own vault, never a vendor directory — extensions design
    # decision 4). Left unset, any skill this demo creates or seeds lands
    # in the real, shared `~/.claude/skills` and is never cleaned up once
    # this scratch vault is thrown away. Scope it the same way.
    if not os.environ.get("VORI_CLAUDE_SKILLS"):
        os.environ["VORI_CLAUDE_SKILLS"] = tempfile.mkdtemp(prefix="vori-demo-claude-skills-")

    import numpy as _np

    from vori.memory import handlers as mem_handlers, notes as mem_notes
    from vori.memory.system import MemorySystem
    from vori.state.registry import Registry
    from vori.storage import bootstrap as storage_bootstrap
    from vori.storage import handlers as storage_handlers

    class _Bag:
        status = "ready"

        def encode(self, texts):
            out = _np.zeros((len(texts), 256))
            for i2, t in enumerate(texts):
                for tok in t.lower().split():
                    out[i2, hash(tok) % 256] += 1.0
            return out / (_np.linalg.norm(out, axis=1, keepdims=True) + 1e-12)

    system = MemorySystem.boot(model=lambda p: '{"verdict": "new"}',
                               encoder=_Bag(), model_name="demo-bag",
                               skip_lock=True)
    if not system.index.list(kind="memory"):
        seed = [
            ("decisions", "decision", "Reuse the ingest retry wrapper",
             "The auth token path uses the ingest wrapper rather than a new "
             "one. One retry policy, one place to tune it."),
            ("decisions", "decision", "Worktree per agent",
             "Each agent runs in its own git worktree."),
            ("conventions", "convention", "Never npm in bazel workspaces",
             "Build with bazel build; the version set resolves dependencies."),
            ("about-me", "assumption", "Probably prefers evening passes",
             "Inferred from run times; unconfirmed."),
        ]
        for scope_, kind_, title_, body_ in seed:
            n = mem_notes.new_note(scope=scope_, kind=kind_, title=title_,
                                   body=body_, actor="vori", ref="demo-seed")
            system.writer.write_sync([(n.path, n.render())], actor="vori",
                                     reason="memory-new",
                                     summary=f"vori: remember {n.path}")
    system.store.ensure_current()

    # ── the Work section over the same vault:
    # real verbs, real files, the slice computed from them; a stage review
    # opens the fixture review surface on the file's own text
    from vori import work as work_mod

    work_local = pathlib.Path(os.environ["VORI_HOME"]) / "local.json"

    class _DemoProbe:
        """The fixtures name a corp host that does not exist, so the real
        probe would answer "couldn't reach it" for every row and the three
        outcomes would be indistinguishable on screen. This scripts one of
        each instead — and never opens a socket."""

        rotted = False          # flipped below to age one artifact

        def http(self, url):
            return (404, "") if "capture-flow" in url else (200, "")

        def git(self, url):
            if "ledger-writer" in url:
                return 128, "git@corp: Permission denied (publickey)."
            if "billing-core" in url and self.rotted:
                return 128, "ERROR: Repository not found."
            return 0, ""

        def isdir(self, path):
            return False

        def isfile(self, path):
            return False

    demo_probe = _DemoProbe()
    work = work_mod.Work(vault=system.vault, writer=system.writer,
                         index=system.index, local_path=work_local, probe=demo_probe,
                         board_open=lambda slug: 3 if slug == "payments-retry-migration" else 0)
    if not work.products():
        work.product_create(
            name="billing-core",
            description="Everything the payments team owns: capture, retries, "
                        "reconciliation, and the ledgers they write to.",
            artifacts=[{"kind": "repo", "identity": "git@corp:payments/billing-core"},
                       {"kind": "repo", "identity": "git@corp:payments/ledger-writer"},
                       {"kind": "pipeline", "identity": "deploy/payments-prod"},
                       {"kind": "doc", "identity": "wiki/payments/capture-flow"}],
            build_test="make bootstrap · make test-fast",
            guidelines="One retry policy, one place to tune it.", actor="vori")
        work.map_artifact("billing-core", "git@corp:payments/billing-core",
                          "~/code/billing-core")
        work.project_create(
            name="payments retry migration", product="billing-core",
            problem="Retries double-charge when the gateway times out mid-capture. "
                    "Move retry ownership out of the workers into one idempotent queue.",
            actor="vori")
        slug = "payments-retry-migration"
        work.section_write(scope=f"projects/{slug}", file="research.md", actor="vori",
                           content="# Research\n\n" + "\n".join(
                               f"- finding {i} https://corp/wiki/{i}" for i in range(1, 7))
                           + "\n- three more findings\n- and the ledger\n- and the gateway\n")
        work.section_write(scope=f"projects/{slug}", file="requirements.md", actor="vori",
                           content="# Requirements\n\n" + "\n".join(
                               f"{i}. requirement {i}" for i in range(1, 13)) + "\n")
        work.section_write(scope=f"projects/{slug}", file="design.md", actor="vori",
                           content="# Retry queue design\n\nOwnership moves from workers to a "
                                   "single idempotent queue keyed on capture id.\n\n"
                                   "## Assumptions\n\n- gateway timeout ≤ 30s (checked v. config)\n"
                                   "- capture ids unique per attempt\n- retries are at-least-once\n"
                                   "- the queue survives a deploy\n"
                                   "- Δ ledger writes are single-writer — challenged by commit 8f31c2\n")
        work.product_create(name="ingest", description="Event intake, sharding, the firehose consumers.",
                            artifacts=[{"kind": "repo", "identity": "git@corp:ingest/firehose"},
                                       {"kind": "repo", "identity": "git@corp:ingest/consumers"},
                                       {"kind": "pipeline", "identity": "deploy/ingest-shard"}],
                            build_test="make check", actor="vori")
        work.product_create(name="tooling", description="Internal CLIs and the deploy scripts nobody owns.",
                            actor="vori")
        work.project_create(name="ingest sharding", product="billing-core",
                            problem="Shard the firehose by tenant before the consumers fall over.",
                            actor="vori")
        work.section_write(scope="projects/ingest-sharding", file="research.md",
                           content="# Research\n\n- one shard per tenant\n", actor="vori")
        work.project_create(name="oncall runbook rewrite",
                            problem="The runbook describes the old pager rotation.", actor="vori")
        for st, body in (("research.md", "# Research\n\n- old rotation\n- new rotation\n"),
                         ("requirements.md", "# Requirements\n\n1. one\n2. two\n"),
                         ("design.md", "# Design\n\n## Assumptions\n\n- pagers page\n"),
                         ("tasks.md", "# Tasks\n\n" + "\n".join(
                             f"- [{'x' if i <= 9 else ' '}] step {i}" for i in range(1, 15)) + "\n")):
            work.section_write(scope="projects/oncall-runbook-rewrite", file=st,
                               content=body, actor="vori")
        work.set_active("payments retry migration")
        # one artifact that WAS verified and has gone: two dreamer runs of
        # it, so the demo carries a real flag and a real attention item
        # rather than a hand-written one
        settle = time.time() + 10
        while work.checks_in_flight() and time.time() < settle:
            time.sleep(0.02)               # let the adds' own checks land
        demo_probe.rotted = True
        work.reverify()
        work.reverify()

    def _stage_review(scope, name):
        rel = f"{scope}/{name}"
        text = system.vault.read(rel)
        review_texts[name] = text
        active = {"id": "rev_stage", "agent": f"vori:{rel}",
                  "base_version": "vault",
                  "files": [{"path": name, "kind": "document"}],
                  "selection": {}, "rewritten": []}
        writers["review"].update(lambda d: d.update(active=active, lease_paths=[rel]),
                                 kind="review_opened")
        return True, "rev_stage"

    reg = Registry()
    mem_handlers.register(reg, system)
    storage_handlers.register(reg, vault=system.vault, writer=system.writer,
                              index=system.index)
    work_mod.register(reg, work, review_open=_stage_review)
    from vori import docs as docs_mod
    demo_docs = docs_mod.Docs()
    docs_mod.register(reg, demo_docs)

    # -- Extensions: Skills (skillsui, task 18's real-path harness) -------
    # A real `Skills` store over the same demo vault/writer, seeded with a
    # couple of real skills so the Skills screens have something to show
    # over the real protocol. A real session assembles every area through
    # `vori/extensions/boot.py:wire()`; this harness does not call it,
    # because it claims the `extensions` slice itself below (a second
    # claim raises) and only needs the one area to drive these screens.
    from vori.extensions import verbs as ext_verbs
    from vori.extensions.skill_verbs import SkillVerbs
    from vori.extensions.skills import Skills

    skills_store = Skills(vault=system.vault, writer=system.writer)
    skill_verbs = SkillVerbs(store=skills_store)
    skills_store.register()
    ext_verbs.register(reg)
    if not skills_store.list_slugs():
        skill_verbs.create(
            name="Deploy to staging",
            use_when="deploying a change to the staging environment",
            body="# Deploy to staging\n\n1. Run `make deploy-staging`.\n"
                 "2. Watch the health check go green.\n"
                 "3. Post in #deploys.\n")
        skill_verbs.create(
            name="Write a design note",
            use_when="writing a design note in house style",
            body="# Write a design note\n\nOpen with the decision, then "
                 "the reasoning that led there, then the alternatives "
                 "considered and why they lost.\n",
            products=["billing-core"])

    def _push_skills(_paths=None, _commit=None):
        view = skills_store.view()["extensions"]
        writers["extensions"].update(
            lambda d: d.update(skills=view["skills"],
                               counts={**d["counts"], **view["counts"]}),
            kind="extensions_changed")

    system.writer._post_commit.append(_push_skills)
    _push_skills()

    # -- session commands (vori/commands.py) ------------------------------
    # A scripted stand-in for the terminal Interface: real `ui.Command`
    # records in a real registry, so `commands.listing` and `commands.run`
    # run their actual code here — only the handlers are stubs, which is
    # what the rest of this file is too. Without it the browser's `/` menu
    # renders unwired against the harness the SPA is verified on.
    from vori import commands as commands_mod
    from vori import ui as ui_mod

    class _DemoUI:
        def __init__(self):
            self.commands: dict[str, ui_mod.Command] = {}
            self._aliases: dict[str, str] = {}
            self.lines: list[tuple[str, str]] = []
            self.emitted = 0

        def event(self, kind, text, level=1):
            for part in str(text).split("\n"):
                self.lines.append((kind, part))
                self.emitted += 1
            writers["conversation"].update(
                lambda d: d.update(
                    lines=(d["lines"] + [{"kind": "notice", "text": text}])[-60:]),
                kind="conversation_line")

        def register(self, name, handler, what="", args="", group="session",
                     aliases=()):
            self.commands[name] = ui_mod.Command(
                name=name, handler=handler, what=what, args=args, group=group,
                aliases=aliases, tier=commands_mod.tier_of(name))
            for alias in aliases:
                self._aliases[alias] = name

    demo_ui = _DemoUI()

    def _demo_say(text):
        return lambda arg: demo_ui.event("notice", text.format(arg=arg or "—"))

    for _name, _what, _args, _group in [
        ("help", "every command and key", "", "session"),
        ("verbose", "quiet · normal · debug (ctrl-L cycles)", "[level]", "session"),
        ("quit", "stop the session", "", "session"),
        ("voice", "back to voice — speaking creates turns again", "", "mode"),
        ("text", "text mode — the mic stays open, but only for barge-in", "", "mode"),
        ("model", "switch the main model — alone, cycles (ctrl-O)", "[tier]", "settings"),
        ("permission", "CLI permission mode — alone, cycles (ctrl-P)", "[mode]", "settings"),
        ("mute", 'named-only — "hey vori" wakes it', "[on|off]", "mic"),
        ("unmute", "mic fully back on — the guaranteed way out of mute", "", "mic"),
        ("swap", "rebuild the conversation from a written handover", "", "settings"),
        ("remote", 'open remote access for a duration, or "off" — no default',
         "<duration>|off", "settings"),
        ("diagnostics", "clip lengths, timings and cost in the conversation",
         "[on|off]", "settings"),
        ("show", "open a worker's panel — raw stream, split screen", "<label>", "screen"),
        ("hide", "collapse panels back to plain output (or one, by label)",
         "[label]", "screen"),
    ]:
        demo_ui.register(_name, _demo_say(f"   demo: /{_name} {{arg}}"),
                         what=_what, args=_args, group=_group,
                         aliases=("exit",) if _name == "quit" else ())

    reg.query("session.commands")(
        lambda _p: {"commands": commands_mod.listing(demo_ui)})

    def session_command(p):
        out = commands_mod.run(demo_ui, str(p.get("name", "")),
                               str(p.get("arg", "")))
        if not out.get("ok"):
            return False, out.get("error", "that command failed")
        return True, "", out

    srv.register_act("session_command", session_command)
    srv.attach_registry(reg)

    def _push_work(_paths=None, _commit=None):
        view = work.view()
        writers["projects"].update(lambda d: d.update(**view), kind="projects_changed")

    system.writer._post_commit.append(_push_work)
    work.on_change = _push_work

    def _push_work_attention(*_a):
        """Work's own attention items alongside whatever the fixtures put
        in the queue — replaced wholesale, since Work is the only truth
        about which artifacts have rotted."""
        items = work.attention_items()
        writers["attention"].update(
            lambda d: d.update(queue=[i for i in d["queue"]
                                      if i.get("source") != "work"] + items),
            kind="attention_changed")

    work.on_attention = _push_work_attention
    _push_work()
    _push_work_attention()

    def _push_meta(_paths=None, _commit=None):
        meta = mem_handlers.build_meta(system)
        writers["memory_meta"].update(lambda d: d.update(**meta),
                                      kind="memory_changed")

    system.writer._post_commit.append(_push_meta)
    _push_meta()
    boot_report = storage_bootstrap.BootReport(
        vault=system.vault, head=system.vault.head(),
        schema=system.vault.schema_version(), status=system.boot_status)
    writers["session"].update(
        lambda d: d.update(vault=storage_bootstrap.slice_fields(boot_report)),
        kind="session_changed")

    def _vitals():
        # the machine's real vitals, so the overview's sparklines move
        import psutil as _ps
        _ps.cpu_percent(None)
        while True:
            time.sleep(2)
            try:
                cpu, mem = _ps.cpu_percent(None), _ps.virtual_memory().percent
                writers["session"].update(lambda d: d.update(cpu_pct=round(cpu), mem_pct=round(mem)),
                                          kind="vitals")
            except Exception:
                pass

    threading.Thread(target=_vitals, daemon=True).start()

    def _meta_poll():
        last = None
        while True:
            time.sleep(2)
            cur = (system.dreamer.status,
                   len(system.dreamer.recent(1)))
            if cur != last:
                last = cur
                _push_meta()

    threading.Thread(target=_meta_poll, daemon=True).start()

    print(f"serving http://127.0.0.1:{srv.port}/  (ctrl-C to stop)")

    phase = 0.0
    i = 0
    try:
        while True:
            time.sleep(0.083)
            phase += 0.083
            cycle = phase % 12
            if cycle < 3:
                act, level = "listening", 0.0
            elif cycle < 6:
                import math
                act = "hearing"
                level = 0.12 + 0.1 * abs(math.sin(phase * 7))
            elif cycle < 9:
                act, level = "thinking", 0.0
            else:
                import math
                act = "speaking"
                level = 0.1 + 0.06 * abs(math.sin(phase * 5))
            relay.publish_stream("level", {
                "activity": act,
                "in": round(level if act == "hearing" else 0.0, 4),
                "out": round(level if act == "speaking" else 0.0, 4),
                "detail": "", "spoken": 0.0})
            i += 1
            if i % 12 == 0:
                relay.publish_stream("tail", {
                    "label": "tickets",
                    "line": f"⟩ Bash  step {i // 12} of the sweep"})
            if i % 60 == 0:
                relay.publish_stream("line", {
                    "kind": "notice",
                    "text": f"heartbeat {i // 60} from the demo feed"})
    except KeyboardInterrupt:
        pass
    srv.stop()
    relay.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
