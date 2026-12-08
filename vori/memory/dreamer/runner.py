"""Pass lifecycle (memory spec §8.4–§8.6).

One pass at a time; `run()` while running is acknowledged and ignored.
The dreamer never deletes: it supersedes, merges (superseding the
merged-away note, pointing at the survivor), sets `status: dead` — and
anything outside the safe table becomes an attention item carrying the
proposed mutation, applied only when the user accepts. The verdict is
derived, never judged: attention items present ⇒ wants-a-look.

`status` is `ok | degraded | cancelled | failed`. `degraded` is the one
this module exists to be honest about: the pass ran, but part of the
window it collected never reached a model, so it did NOT record those
lines as read (`_held_offsets`). A degraded pass leaves work pending and
the next pass picks it up.
"""
from __future__ import annotations

import json
import threading
import uuid
from typing import Any, Callable

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

from ...storage import git, logs
from ...storage.index import Index
from ...storage.schema import (content_hash, parse_frontmatter,
                               render_frontmatter, utcnow)
from ...storage.vault import Vault
from ...storage.writer import VaultWriter
from ..classify import Verdict, classify
from ..embeddings import EmbeddingStore
from ..forget import is_forgotten
from ..notes import Note, new_note
from ..notes import parse as parse_note
from ..plan import plan
from ..propose import neighbour_docs, propose
from . import cli_sources, desk_source, runtime_rules
from . import jobs as jobs_mod
from .scope import PASS_LOG, compute

#: §8.5 — a note this confirmed is never retired without the user.
_RETIRE_CONFIRMATIONS = 3


class Dreamer:
    def __init__(self, *, vault: Vault, index: Index, writer: VaultWriter,
                 store: EmbeddingStore | None,
                 model: Callable[[str], str],
                 #: log records → `model.Extraction`, or a bare candidate
                 #: list from a stub. Typed loosely on purpose: the seam
                 #: is a plain callable and jobs.extraction accepts both.
                 extractor: Callable[[dict[str, list[str]]], Any] | None = None,
                 attention: Callable[[dict[str, Any]], str | None] | None = None,
                 chores: list[tuple[str, Callable[[], Any]]] | None = None,
                 #: fired after `status`/`current` changes — start, every
                 #: stage transition, finish. Memory's own push to the
                 #: browser (`memory_meta`) used to ride only the writer's
                 #: post-commit hook, so a pass with nothing to commit yet
                 #: (the common case for several minutes of extraction,
                 #: which is a sequence of `claude -p` calls, not a single
                 #: fast step) left the UI showing stale "idle" the whole
                 #: time. This is the seam that fixes it — wired to the
                 #: same push in session.py, not called from here.
                 on_change: Callable[[], None] | None = None,
                 #: prompt → text for the runtime-rules rebalance
                 #: (runtime_rules.py); None is the real one-shot call
                 rebalancer: Callable[[str], str] | None = None):
        self.vault = vault
        self.index = index
        self.writer = writer
        self.store = store
        self.model = model
        self.extractor = extractor
        self.attention = attention or (lambda d: None)
        self.on_change = on_change
        self.rebalancer = rebalancer
        #: (name, callable) — periodic work that is not about the memory
        #: tree but belongs on the same beat. The pass is this process's
        #: one background beat, so anything that must re-examine standing
        #: facts registers here instead of starting a second loop. Work's
        #: artifact re-verification is the first: it re-checks that the
        #: repos and docs a product claims are still there.
        self.chores = list(chores or [])
        self.status = "idle"                    # idle | running | failed
        self.current: dict[str, Any] | None = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    # ── invocation (§8.4) ────────────────────────────────────────────

    def run(self, *, block: bool = True) -> str | None:
        """Start a pass; returns its id, or None when one is already
        running (acknowledged and ignored)."""
        with self._lock:
            if self.status == "running":
                return None
            pass_id = f"pass_{uuid.uuid4().hex[:12]}"
            self.status = "running"
            self.current = {"pass_id": pass_id, "started": utcnow(),
                            "stage": "consolidation"}
            self._cancel.clear()
        self._notify()
        if block:
            self._pass(pass_id)
        else:
            t = threading.Thread(target=self._pass, args=(pass_id,),
                                 name="dreamer", daemon=True)
            self._thread = t
            t.start()
        return pass_id

    def stop(self, timeout: float = 10.0) -> bool:
        """Shutdown: cancel a running pass and join its thread, waiting at
        most `timeout` seconds — a pass stuck in a model call is abandoned
        (it is a daemon), never waited on forever. True when nothing is
        left running."""
        t = self._thread
        if t is None or not t.is_alive():
            return True
        self._cancel.set()
        t.join(timeout)
        return not t.is_alive()

    def cancel(self, pass_id: str) -> bool:
        cur = self.current
        if self.status == "running" and cur and cur["pass_id"] == pass_id:
            self._cancel.set()      # stops before the next mutation
            return True
        return False

    def _notify(self) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change()
        except Exception:
            pass

    def recent(self, n: int = 20) -> list[dict[str, Any]]:
        out = []
        for line in logs.tail(PASS_LOG, n):
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return list(reversed(out))

    # ── the pass ─────────────────────────────────────────────────────

    def _user_touched(self, rel: str, since: str) -> bool:
        """§8.5: anything the user edited since the last pass is not
        safe to change without asking."""
        try:
            body = git._run(self.vault.path, "log", "--format=%B",
                            f"{since}..HEAD", "--", rel)
        except git.GitError:
            return False
        return "Vori-Actor: user" in body

    def _pass(self, pass_id: str) -> None:
        started = utcnow()
        #: `reprocessed` counts unreconciled notes put back in front of the
        #: classifier; `reconciled` the ones it answered for, and
        #: `unreconciled` every note this pass that it did NOT answer for
        #: (a fresh fallback or a retry that failed again) — still tagged,
        #: retried next pass, and the reason the pass reads degraded
        counts = {"merged": 0, "superseded": 0, "extracted": 0,
                  "retired": 0, "proposed": 0, "reprocessed": 0,
                  "reconciled": 0, "unreconciled": 0}
        commits: list[str] = []
        attention_items: list[str] = []
        status = "ok"
        error = ""
        scope = compute(self.vault)
        ctx = jobs_mod.Ctx(vault=self.vault, index=self.index,
                           store=self.store, scope=scope)

        def emit_proposal(d: dict[str, Any]) -> None:
            d = {"kind": "dreamer_proposal", "pass_id": pass_id, **d}
            counts["proposed"] += 1
            aid = self.attention(d) or f"att_{uuid.uuid4().hex[:8]}"
            attention_items.append(aid)
            logs.append("dreamer/proposals.jsonl", d | {"id": aid})

        #: what extraction got through — None until the stage says. None
        #: at the end means extraction never ran to the point of saying,
        #: which is not "nothing to read", it is "nothing is known".
        extract_report: dict[str, Any] | None = None
        #: what the CLI-store stage read (`cli_sources.py`) — its own
        #: record, never a reason to hold the log offsets
        cli_report: dict[str, Any] | None = None
        #: likewise for the desk stage (`desk_source.py`)
        desk_report: dict[str, Any] | None = None
        #: and the runtime-rules stage (`runtime_rules.py`)
        runtime_report: dict[str, Any] | None = None

        try:
            stages = [
                ("consolidation", jobs_mod.consolidation(ctx)),
                ("extraction", jobs_mod.extraction(ctx, extractor=self.extractor)),
                ("cli-sources", cli_sources.job(ctx)),
                ("desk-source", desk_source.job(ctx)),
                ("runtime-rules", runtime_rules.job(
                    ctx, model=self.rebalancer, pass_id=pass_id)),
                ("hygiene", jobs_mod.hygiene(ctx)),
            ]
            for stage_name, actions in stages:
                if self.current:
                    self.current["stage"] = stage_name
                    self._notify()
                for action in actions:
                    if self._cancel.is_set():
                        raise _Cancelled
                    if action[0] == "extract_report":
                        # pass bookkeeping, not a vault mutation — _apply
                        # is the "write it or queue it" path and this is
                        # neither
                        extract_report = dict(action[1])
                        continue
                    if action[0] == "cli_report":
                        cli_report = dict(action[1])
                        continue
                    if action[0] == "desk_report":
                        desk_report = dict(action[1])
                        continue
                    if action[0] == "correction":
                        ctx.corrections.append(dict(action[1]))
                        continue
                    if action[0] == "runtime_report":
                        runtime_report = dict(action[1])
                        continue
                    self._apply(action, pass_id, scope.from_head,
                                counts, commits, emit_proposal)
        except _Cancelled:
            status = "cancelled"
        except Exception as e:  # noqa: BLE001 — the vault stays at its
            status = "failed"   # last commit; each write was atomic
            error = f"{e.__class__.__name__}: {e}"

        # chores run OUTSIDE the stages' try: they are independent of the
        # memory tree, so a classifier that isn't wired or a consolidation
        # that threw must not silently stop the product notes being
        # re-checked. Each is isolated from the next for the same reason.
        chores: dict[str, Any] = {}
        if status != "cancelled":
            for name, fn in self.chores:
                if self._cancel.is_set():
                    break
                if self.current:
                    self.current["stage"] = f"chore:{name}"
                    self._notify()
                try:
                    chores[name] = fn()
                except Exception as e:  # noqa: BLE001
                    chores[name] = {"error": f"{e.__class__.__name__}: {e}"}

        # The read pointer moves LAST, and only over material a model
        # actually saw. A pass that failed or was cancelled is trusted for
        # nothing — it may have stopped between the report and the
        # candidates — so it advances no offset at all.
        trusted = extract_report if status in ("ok", "degraded") else None
        log_offsets, held = _held_offsets(scope, trusted)
        if status == "ok" and (trusted is None or not trusted.get("complete")):
            status = "degraded"
            why = (trusted or {}).get("reason") or "extraction did not report"
            # `error` is what memory/handlers.py already projects to the
            # UI alongside `status`; a degraded pass that says nothing
            # reads as a mystery, which is the failure mode this whole
            # change is about
            error = error or (f"extraction incomplete ({why})" + (
                "; held back " + ", ".join(f"{k} {n} lines"
                                           for k, n in sorted(held.items()))
                if held else ""))

        if counts["unreconciled"] and status in ("ok", "degraded"):
            # a note filed without a verdict is a memory that may duplicate
            # or contradict another one, and nobody was told; say so where
            # the pass's own status is read
            n = counts["unreconciled"]
            status = "degraded"
            left = (f"{n} note{'s' if n != 1 else ''} left unreconciled — "
                    "the classifier did not answer; retried next pass")
            error = f"{error}; {left}" if error else left

        verdict = "wants-a-look" if attention_items else "routine"
        record = {"id": pass_id, "started": started, "finished": utcnow(),
                  "from_head": scope.from_head, "to_head": scope.to_head,
                  "log_offsets": log_offsets, "commits": commits,
                  "counts": counts, "attention_items": attention_items,
                  "verdict": verdict, "status": status}
        if held:
            record["held_offsets"] = held      # kind → lines re-offered
        if chores:
            record["chores"] = chores
        if cli_report and cli_report.get("skipped") != "nothing allow-listed":
            record["cli_sources"] = cli_report
        if desk_report and desk_report.get("files"):
            record["desk_source"] = desk_report
        if runtime_report and (runtime_report.get("observed")
                               or runtime_report.get("rebalanced")
                               or runtime_report.get("tidied")
                               or runtime_report.get("failed")):
            record["runtime_rules"] = runtime_report
        if error:
            record["error"] = error
        logs.append(PASS_LOG, record)
        with self._lock:
            self.status = "failed" if status == "failed" else "idle"
            self.current = None
        self._notify()

    def _apply(self, action: tuple, pass_id: str, from_head: str,
               counts: dict, commits: list[str],
               emit_proposal: Callable[[dict], None]) -> None:
        kind = action[0]

        if kind == "candidate":
            note: Note = action[1]
            if is_forgotten(note.meta.title):
                return                          # the §10 shield
            r = propose(note, vault=self.vault, index=self.index,
                        writer=self.writer, store=self.store,
                        model=self.model)
            commits.append(r.commit)
            counts["unreconciled"] += int(r.unreconciled)
            counts["extracted"] += 1
            return

        if kind == "cli_candidate":
            # Another CLI's file, allow-listed (`cli_sources.py`). Through
            # the same shield and the same propose() as any candidate, so
            # what the vault already holds comes back `duplicate` and is
            # confirmed rather than copied. `on_result` is what marks the
            # section seen — only after it has actually been proposed.
            note, on_result = action[1], action[2]
            if is_forgotten(note.meta.title):
                on_result("forgotten", "")
                return
            r = propose(note, vault=self.vault, index=self.index,
                        writer=self.writer, store=self.store,
                        model=self.model)
            commits.append(r.commit)
            counts["unreconciled"] += int(r.unreconciled)
            on_result(r.verdict, r.primary_path)
            return

        if kind == "merge_pair":
            survivor_rel, dup_rel = action[1], action[2]
            self._merge(survivor_rel, dup_rel, pass_id, from_head,
                        counts, commits, emit_proposal)
            return

        if kind == "reprocess":
            self._reprocess(action[1], pass_id, from_head, counts, commits,
                            emit_proposal)
            return

        if kind == "mutation":
            paths, reason, summary = action[1], action[2], action[3]
            if all(p.startswith("memory/") for p, _ in paths) and \
                    not any(self._user_touched(p, from_head) for p, _ in paths):
                commits.append(self.writer.write_sync(
                    paths, actor="dreamer", source=pass_id, reason=reason,
                    summary=summary))
                # a mutation may write a new note (a desk pointer), and an
                # unembedded note is invisible to recall until the next
                # startup sweep — the same hook propose() runs
                if self.store is not None:
                    try:
                        self.store.reembed([p for p, c in paths if c is not None])
                    except Exception:
                        pass
                if reason in ("retire-dead", desk_source.RESOLVED_REASON):
                    counts["retired"] += 1
            else:
                emit_proposal({"summary": summary,
                               "proposed_mutation": [[p, c] for p, c in paths],
                               "rationale": reason})
            return

        if kind == "proposal":
            emit_proposal(dict(action[1]))
            return

    def _merge(self, survivor_rel: str, dup_rel: str, pass_id: str,
               from_head: str, counts: dict, commits: list[str],
               emit_proposal: Callable[[dict], None]) -> None:
        """Re-propose the duplicate's content; when the classifier
        confirms it belongs to the survivor, supersede the merged-away
        note pointing at the survivor (§8.5 safe column) — unless it is
        too confirmed or user-touched, which queues instead."""
        try:
            s_meta, _ = parse_frontmatter(self.vault.read(survivor_rel))
            d_meta, d_body = parse_frontmatter(self.vault.read(dup_rel))
        except OSError:
            return
        cand = new_note(scope=str(d_meta.get("scope")),
                        kind=str(d_meta.get("kind", "fact")),
                        title=str(d_meta.get("title", "")),
                        body=d_body, actor="dreamer", ref=pass_id)
        r = propose(cand, vault=self.vault, index=self.index,
                    writer=self.writer, store=self.store, model=self.model)
        commits.append(r.commit)
        counts["unreconciled"] += int(r.unreconciled)
        if r.verdict not in ("duplicate", "refinement") or \
                r.target != s_meta.get("id"):
            return                              # not actually the same fact
        if int(d_meta.get("confirmations", 1)) >= _RETIRE_CONFIRMATIONS or \
                self._user_touched(dup_rel, from_head):
            emit_proposal({
                "summary": f"merge {dup_rel} into {survivor_rel}",
                "proposed_mutation": [[dup_rel, _superseded(d_meta, d_body,
                                                            s_meta)]],
                "rationale": "merged-away note is well-confirmed or "
                             "user-edited; superseding needs a yes"})
            return
        commits.append(self.writer.write_sync(
            [(dup_rel, _superseded(d_meta, d_body, s_meta))],
            actor="dreamer", source=pass_id, reason="consolidate-duplicates",
            summary=f"dreamer: merge {dup_rel} into {survivor_rel}"))
        counts["merged"] += 1
        counts["superseded"] += 1

    def _reprocess(self, rel: str, pass_id: str, from_head: str,
                   counts: dict, commits: list[str],
                   emit_proposal: Callable[[dict], None]) -> None:
        """Put an `unreconciled` note back in front of the classifier
        (§8.2.3) — the retry its fallback promised.

        The note is classified against its neighbours, never itself:
        - no answer again → left exactly as it is, tag and all, for the
          next pass; counted, so the pass says so
        - `new` → it really was new: the tag comes off
        - `duplicate`/`refinement` → the target is confirmed (or refined,
          per `plan`) and this note superseded onto it, one commit — the
          same merge consolidation makes, under the same guard: a note
          that is well-confirmed or user-touched queues instead
        - `contradiction` → always queued. Which of two notes is the
          current truth is not obvious when the "candidate" is a note
          that has been sitting in the vault; the tag comes off so the
          question is asked once, not every pass
        Never a delete.
        """
        try:
            content = self.vault.read(rel)
            note = parse_note(content)
        except Exception:               # noqa: BLE001 — unreadable/invalid:
            return                      # leave it, never guess at a rewrite
        counts["reprocessed"] += 1
        meta = note.meta.model_dump()
        meta["tags"] = [t for t in meta.get("tags", []) if t != "unreconciled"]
        untagged = render_frontmatter(meta, note.body)
        cand = parse_note(untagged)

        docs, targets = neighbour_docs(cand, vault=self.vault,
                                       index=self.index, store=self.store,
                                       exclude=note.meta.id)
        if docs:
            result = classify(cand, docs, model=self.model)
            verdict, fell_back = result.verdict, result.fell_back
        else:
            verdict, fell_back = Verdict(verdict="new"), False
        logs.append("memory/reconcile.jsonl", {
            "reprocess": rel, "neighbour_ids": [d.id for d in docs],
            "verdict": verdict.verdict, "target": verdict.target,
            "fell_back": fell_back, "pass_id": pass_id})
        if fell_back:
            counts["unreconciled"] += 1
            return

        counts["reconciled"] += 1
        expect_self = {rel: content_hash(content)}
        if verdict.verdict == "new":
            commits.append(self.writer.write_sync(
                [(rel, untagged)], actor="dreamer", source=pass_id,
                reason="reprocess-unreconciled",
                summary=f"dreamer: reprocess {rel} (new)", expect=expect_self))
            return

        target_rel, target_content = targets[verdict.target or ""]
        t_meta, _ = parse_frontmatter(target_content)
        if verdict.verdict == "contradiction":
            commits.append(self.writer.write_sync(
                [(rel, untagged)], actor="dreamer", source=pass_id,
                reason="reprocess-unreconciled",
                summary=f"dreamer: reprocess {rel} (contradiction queued)",
                expect=expect_self))
            emit_proposal({
                "summary": f"{rel} contradicts {target_rel}",
                "proposed_mutation": [
                    [target_rel, _superseded(t_meta, parse_frontmatter(
                        target_content)[1], meta)],
                    [rel, render_frontmatter(
                        meta | {"supersedes": t_meta.get("id")}, note.body)]],
                "rationale": "the classifier says these say opposite things; "
                             "accepting keeps the newer note "
                             f"({rel}) and supersedes the other — reject "
                             "if the other one is the truth"})
            return

        pr = plan(cand, verdict, targets=targets)
        merged = (pr.mutation
                  + [(rel, _superseded(meta, note.body, t_meta))])
        if note.meta.confirmations >= _RETIRE_CONFIRMATIONS or \
                self._user_touched(rel, from_head):
            commits.append(self.writer.write_sync(
                [(rel, untagged)], actor="dreamer", source=pass_id,
                reason="reprocess-unreconciled",
                summary=f"dreamer: reprocess {rel} ({verdict.verdict} queued)",
                expect=expect_self))
            emit_proposal({
                "summary": f"merge {rel} into {target_rel}",
                "proposed_mutation": [[p, c] for p, c in merged],
                "rationale": "merged-away note is well-confirmed or "
                             "user-edited; superseding needs a yes"})
            return
        commits.append(self.writer.write_sync(
            merged, actor="dreamer", source=pass_id,
            reason="consolidate-duplicates",
            summary=f"dreamer: merge {rel} into {target_rel} "
                    f"({verdict.verdict}, reprocessed)",
            expect=pr.expect | expect_self))
        if self.store is not None:
            try:
                self.store.reembed([p for p, _ in merged])
            except Exception:
                pass
        counts["merged"] += 1
        counts["superseded"] += 1

    # ── proposals → the vault, on accept (§8.5) ──────────────────────

    def apply_proposal(self, proposal: dict[str, Any]) -> str:
        muts = [(p, c) for p, c in proposal.get("proposed_mutation", [])]
        return self.writer.write_sync(
            muts, actor="user", reason="accept-dreamer-proposal",
            summary=f"user: accept {proposal.get('summary', 'proposal')}")


def _held_offsets(scope, report: dict[str, Any] | None,
                  ) -> tuple[dict[str, int], dict[str, int]]:
    """`(offsets_to_record, held)` — how far this pass may move its read
    pointer.

    `passes.jsonl` is the only record of what has been seen, and a pass
    used to write `scope.log_offsets` unconditionally: read the week,
    get an unparseable reply, write nothing, record `status: "ok"`, and
    move the pointer past all of it. Nothing supported ever looks at that
    material again. That happened on 2 of 12 real calls and one of them
    cost the week the Apple Developer work happened.

    So: a complete extraction records the full offsets, exactly as
    before. Anything less records `start + lines_done` for each kind —
    capped at the full offset, and floored at where the pass began, since
    an offset is a flat line count and cannot describe a hole. `report is
    None` means nothing is known, so nothing moves.

    `held` is what that deferred, per kind, for the pass record. Deferred,
    not lost: the next pass re-offers it, and `propose()` reconciles a
    re-read line into a confirmation rather than a second note.
    """
    full = dict(scope.log_offsets)
    if report is not None and report.get("complete"):
        return full, {}
    done = dict((report or {}).get("lines_done") or {})
    offsets: dict[str, int] = {}
    held: dict[str, int] = {}
    for kind, end in full.items():
        start = int(scope.from_offsets.get(kind, 0) or 0)
        allowed = min(int(end), start + int(done.get(kind, 0) or 0))
        offsets[kind] = allowed
        if allowed < int(end):
            held[kind] = int(end) - allowed
    return offsets, held


def _superseded(meta: dict, body: str, survivor_meta: dict) -> str:
    meta = dict(meta)
    meta["status"] = "superseded"
    meta["superseded_by"] = survivor_meta.get("id")
    return render_frontmatter(meta, body)


class _Cancelled(Exception):
    pass
