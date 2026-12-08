"""Memory and dreamer queries/commands (memory spec §9.6), plus the
memory-meta composition the slice pushes.

State carries what the list needs; every open is a query here, every
control a command. Nothing in build_meta() is unbounded: `recent` caps at
20, counts are numbers.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from ..state.registry import HandlerError, Registry
from ..storage import cli_transcript, git, logs
from ..storage import sessions as session_log
from ..storage.schema import (MemoryNoteMeta, content_hash, parse_frontmatter,
                              render_frontmatter, utcnow)
from .dreamer.scope import PASS_LOG
from .forget import NotFound, forget, resolve
from .notes import new_note, touch
from .propose import propose
from .retrieve import recall
from .system import MemorySystem


#: The five topics the memory screen's left nav groups everything under
#: (VaultMemory.tsx's own `SCOPE_ORDER`, mirrored here so the paged
#: `memory.tree` query and `memory.topics` can validate/bucket without
#: reaching into the frontend). `products/<slug>` and `projects/<slug>`
#: both roll up to their bare topic — a scope's topic is its first path
#: segment, nothing after the slash.
TOPICS: tuple[str, ...] = ("about-me", "conventions", "decisions",
                          "products", "projects")


# ── params ───────────────────────────────────────────────────────────────

class TreeParams(BaseModel):
    scope: str | None = None
    #: Paged per-topic browsing (memory screen scale fix, ~257+ notes):
    #: when set, the response is filtered to this topic, newest-confirmed
    #: first, capped at `limit`, with `has_more`/`cursor` describing the
    #: rest. `scope` above is unchanged — an exact-match filter other
    #: callers (Data.tsx's revert-size count, scripts) still rely on for
    #: the old unbounded shape, so `topic` omitted keeps that behaviour.
    topic: str | None = None
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = None


class TopicsParams(BaseModel):
    pass


class RecentParams(BaseModel):
    limit: int = Field(default=20, ge=1, le=100)
    #: Newest-first paging: skip this many, return `limit`. The response
    #: carries `total` so a pager can say "page N of M" without a second read.
    offset: int = Field(default=0, ge=0)


class NoteParams(BaseModel):
    id: str


class SearchParams(BaseModel):
    text: str
    scope: str | None = None
    k: int = 12


class PassesParams(BaseModel):
    before: str | None = None
    limit: int = 20


class SessionsParams(BaseModel):
    #: `session_log.summaries(n=0, ...)` treats a falsy `n` as "no limit" —
    #: `ge=1` closes that off at the door rather than forwarding a caller's
    #: zero into an unbounded read. `le=100`/`le=90` cap the other end;
    #: 90 matches the `sessions` kind's declared retention (storage/sessions.py).
    n: int = Field(default=20, ge=1, le=100)
    days: int = Field(default=7, ge=1, le=90)
    #: Page back through the window: skip the `offset` newest sessions, then
    #: return the `n` before them. The browser only ever receives one page.
    offset: int = Field(default=0, ge=0)


class SessionParams(BaseModel):
    session: str


class TranscriptParams(BaseModel):
    session: str
    #: Not `ge`/`le`-bounded like `SessionsParams` — this query's contract
    #: is the opposite one, by design (job 2's brief): an out-of-range ask
    #: is CLAMPED by `cli_transcript.read_page`, not refused. A negative
    #: or absurd value is still valid input; what comes back is just
    #: smaller than asked.
    offset: int = 0
    limit: int = 20


class PassParams(BaseModel):
    id: str


class RememberParams(BaseModel):
    scope: str
    kind: str = "fact"
    title: str
    body: str = ""
    ref: str = ""


class ConfirmParams(BaseModel):
    id: str


class ForgetParams(BaseModel):
    id: str


class ThreadParams(BaseModel):
    id: str
    state: str = "closed"


class EditParams(BaseModel):
    id: str
    body: str
    expected_hash: str


class CancelParams(BaseModel):
    pass_id: str


# ── helpers ──────────────────────────────────────────────────────────────

def _topic_of(scope: str) -> str:
    return scope.split("/", 1)[0]


def _is_active(e: dict[str, Any]) -> bool:
    return e.get("status") not in ("superseded", "dead")


def _recency_stamp(e: dict[str, Any]) -> str:
    return str(e.get("last_confirmed") or e.get("created") or "")


def _sort_by_recency(rows: list[tuple[str, dict[str, Any]]],
                      ) -> list[tuple[str, dict[str, Any]]]:
    """Newest confirmed (falling back to created) first. `index.list()`
    already hands back `rel`-ascending order, so this stable sort's ties
    (same stamp, or both missing one) keep that as the deterministic
    tiebreak — required for cursor paging to never skip or repeat a row."""
    return sorted(rows, key=lambda re: _recency_stamp(re[1]), reverse=True)


def _parse_stamp(s: str) -> float:
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ") \
            .replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _entry_row(rel: str, e: dict[str, Any]) -> dict[str, Any]:
    # `source` rides along so the tree can mark an imported note and the
    # detail panel can say where it came from without a second query
    # (onboarding design §9.6).
    return {"path": rel, **{k: e.get(k) for k in
            ("id", "title", "scope", "status", "note_kind", "tags",
             "created", "last_confirmed", "confirmations",
             "superseded_by", "source", "content_hash")}}


def _session_row(r: dict[str, Any], *, has_handover: bool) -> dict[str, Any]:
    """One `session_log.summaries()` row, normalised to a stable wire shape.

    `record_summary` (storage/sessions.py) writes `at` and `started` as
    `%Y-%m-%dT%H:%M:%SZ` — always UTC, always with the `Z` designator, so
    they are already unambiguous; nothing here needs to convert a clock.
    `turns`/`user_turns`/`project` are written only when truthy, so they
    are defaulted here rather than left to vary row by row. `at` is when
    *this line* was recorded, which is usually the session's end but is
    the backfill time for a session that crashed (`backfill_missing`) —
    it is not a second, independently-tracked "ended" fact, so it keeps
    its source name instead of being relabelled into one.

    `has_handover` is the only field not read off `r` itself — a session
    can carry more than one handover line (ctxswap retried), so whether
    one exists is decided once, over the whole window, by the caller
    (`session_log.sessions_with_handover`) rather than per row here. The
    note's own text is NOT inlined: `record_handover` caps it at 8000
    chars — too rich for a list — so a session that has one is fetched
    separately via `memory.session.handover`, the same split
    `dreamer.passes`/`dreamer.pass` already uses for the same reason.
    """
    return {
        "session": str(r.get("session") or ""),
        "text": str(r.get("text") or ""),
        "started": str(r.get("started") or ""),
        "at": str(r.get("at") or ""),
        "turns": int(r.get("turns") or 0),
        "user_turns": int(r.get("user_turns") or 0),
        "project": str(r.get("project") or ""),
        "has_handover": has_handover,
    }


_TRAILER = re.compile(r"^Vori-(Actor|Source|Reason):\s*(.+)$", re.M)

#: `Vori-Reason` → the verb a reader wants, not the code a writer wants
#: (dreamer readability, memory brief 2). Anything not listed here still
#: gets a label — see `_file_action` — because a future reason code must
#: not fall back to nothing.
_REASON_ACTIONS = {
    "memory-refine": "Revised",
    "memory-confirm": "Reconfirmed",
    "reprocess-unreconciled": "Reprocessed",
    "retire-dead": "Retired",
    #: a desk pointer whose gap shipped (dreamer/desk_source.py)
    "desk-pointer-resolved": "Resolved",
}


def _file_action(reason: str, note_status: str) -> str:
    """What happened to one file in one commit, in the word a person
    would use — never the diff that produced it. `note_status` wins over
    `reason` where the two could disagree (a merge that lands on the
    survivor still reads as "Merged", not "Revised")."""
    if reason == "desk-pointer-resolved":
        return "Resolved"       # also `dead`, but it is not the same event
    if note_status == "dead":
        return "Retired"
    if note_status == "superseded":
        return "Merged" if reason == "consolidate-duplicates" else "Superseded"
    return _REASON_ACTIONS.get(reason, "Learned")


def _pass_changes(system: MemorySystem, commits: list[str]) -> list[dict[str, Any]]:
    """One entry per commit the pass made, each carrying the memory
    files it touched and — for every file — what it now says, not the
    patch that got it there. `dreamer.pass` used to hand back raw
    `git show` diffs and let the browser read a unified diff as prose;
    this is the readable half of that fix, done server-side because a
    diff format is not something a UI should ever have to parse."""
    changes: list[dict[str, Any]] = []
    for c in commits:
        try:
            meta_raw = git.show_commit(system.vault.path, c)
        except git.GitError:
            continue
        at, _, body = meta_raw.partition("\x1f")
        fields = dict((m.group(1).lower(), m.group(2).strip())
                      for m in _TRAILER.finditer(body))
        reason = fields.get("reason", "")
        summary = body.strip().splitlines()[0] if body.strip() else ""
        files: list[dict[str, Any]] = []
        try:
            touched = git.changed_paths(system.vault.path, c)
        except git.GitError:
            touched = []
        for status, path in touched:
            if not path.startswith("memory/") or not path.endswith(".md"):
                continue
            if status == "D":
                files.append({"path": path, "action": "Removed", "title": path,
                             "scope": "", "body": ""})
                continue
            try:
                content = git.show_path(system.vault.path, c, path)
            except git.GitError:
                continue
            note_meta, note_body = parse_frontmatter(content)
            files.append({
                "path": path,
                "action": _file_action(reason, str(note_meta.get("status", ""))),
                "title": str(note_meta.get("title") or path),
                "scope": str(note_meta.get("scope") or ""),
                "body": note_body.strip(),
            })
        changes.append({"commit": c, "at": at.strip(), "reason": reason,
                        "summary": summary, "files": files})
    return changes


def _history(system: MemorySystem, rel: str) -> list[dict[str, str]]:
    out = []
    raw = git.log(system.vault.path, rel, follow=True)
    for rec in raw.split("\x1e"):
        if not rec.strip():
            continue
        commit, _an, at, body = (rec.strip("\n").split("\x1f") + ["", "", ""])[:4]
        fields = dict((m.group(1).lower(), m.group(2).strip())
                      for m in _TRAILER.finditer(body))
        out.append({"commit": commit, "at": at,
                    "actor": fields.get("actor", ""),
                    "reason": fields.get("reason", ""),
                    "summary": body.strip().splitlines()[0] if body.strip() else ""})
    return out


# ── the §9.6 slice payload ───────────────────────────────────────────────

def build_meta(system: MemorySystem) -> dict[str, Any]:
    counts: dict[str, Any] = {"about-me": 0, "products": 0,
                              "projects": {}, "conventions": 0, "decisions": 0}
    assumptions = 0
    unreconciled = 0
    last: tuple[str, dict] | None = None
    for rel, e in system.index.list(kind="memory"):
        scope = str(e.get("scope", ""))
        if scope == "about-me":
            counts["about-me"] += 1
        elif scope.startswith("products/"):
            counts["products"] += 1
        elif scope.startswith("projects/"):
            slug = scope.split("/", 1)[1]
            counts["projects"][slug] = counts["projects"].get(slug, 0) + 1
        elif scope in ("conventions", "decisions"):
            counts[scope] += 1
        if e.get("note_kind") == "assumption" and e.get("status") == "active":
            assumptions += 1
        if "unreconciled" in (e.get("tags") or []):
            unreconciled += 1

    last_write: dict[str, Any] = {}
    try:
        raw = git._run(system.vault.path, "log", "-1",
                       "--format=%aI%x1f%B", "--name-only", "--", "memory/")
        if raw.strip():
            head_part, _, names = raw.partition("\x1f")
            fields = dict((m.group(1).lower(), m.group(2).strip())
                          for m in _TRAILER.finditer(names))
            paths = [ln for ln in names.splitlines()
                     if ln.strip().startswith("memory/")]
            last_write = {"at": head_part.strip(),
                          "actor": fields.get("actor", ""),
                          "reason": fields.get("reason", ""),
                          "path": paths[-1] if paths else ""}
    except git.GitError:
        pass

    store = system.store
    embedding = {
        "model": store.model_name if store else "",
        # T1.3: the store answers this now. It has to — the encoder may be
        # a declared `Absent`, and reaching through one of those for
        # `.status` raises rather than quietly answering (capability.py).
        "status": store.status if store else "unavailable",
        "count": len(store.ids) if store else 0,
        "stale": store.stale_count() if store else 0,
    }

    d = system.dreamer
    # `action` is the trigger envelope's own nested shape
    # (`{"kind": "call", "verb": "ext memory dream"}` — see
    # `dreamer/triggers.py::_definitions`), never the flat string this
    # used to compare against; that compare was always False, which is
    # why the dreamer's own triggers never made it into the slice the
    # memory screen reads (memory brief 2, dreamer honesty).
    triggers = [{"trigger": e.get("name") or rel.rsplit("/", 1)[-1],
                 "use_when": str(e.get("use_when") or ""), "next": ""}
                for rel, e in system.index.list(kind="trigger")
                if isinstance(e.get("action"), dict)
                and e.get("action", {}).get("verb") == "ext memory dream"
                and e.get("enabled", True)]
    return {
        "counts": counts,
        "assumptions_unconfirmed": assumptions,
        "unreconciled": unreconciled,
        "embedding": embedding,
        "last_write": last_write,
        "dreamer": {
            "status": d.status,
            "current": dict(d.current) if d.current else None,
            "scheduled": triggers,
            # Deliberate deviation from spec §9.6's slice shape: it omits
            # `status`/`error`, which is why a failed pass used to read as
            # "nothing to do" (requirement 11). `dreamer.passes` already
            # carried both; this projection didn't.
            "recent": [
                {"id": p.get("id"), "finished": p.get("finished"),
                 "verdict": p.get("verdict"), "counts": p.get("counts"),
                 "attention_items": len(p.get("attention_items") or []),
                 "status": p.get("status"), "error": p.get("error", "")}
                for p in d.recent(20)],
        },
    }


# ── registration ─────────────────────────────────────────────────────────

def register(reg: Registry, system: MemorySystem) -> None:
    vault, index = system.vault, system.index

    @reg.query("memory.tree", params=TreeParams)
    def memory_tree(p: TreeParams):
        if p.topic is not None:
            if p.topic not in TOPICS:
                raise HandlerError("invalid", f"unknown topic: {p.topic}")
            rows = [(rel, e) for rel, e in index.list(kind="memory")
                    if _is_active(e) and _topic_of(str(e.get("scope", ""))) == p.topic]
            rows = _sort_by_recency(rows)
            start = 0
            if p.cursor:
                ids = [e.get("id") for _, e in rows]
                if p.cursor not in ids:
                    raise HandlerError("invalid", "unknown cursor")
                start = ids.index(p.cursor) + 1
            page = rows[start:start + p.limit]
            has_more = start + p.limit < len(rows)
            return {"entries": [_entry_row(rel, e) for rel, e in page],
                    "has_more": has_more, "total": len(rows),
                    "cursor": page[-1][1].get("id") if page and has_more else None}
        rows = index.list(kind="memory", scope=p.scope) if p.scope \
            else index.list(kind="memory")
        return {"entries": [_entry_row(rel, e) for rel, e in rows]}

    @reg.query("memory.topics", params=TopicsParams)
    def memory_topics(_p: TopicsParams):
        """Counts for the left nav, plus the two aggregate facts the
        notes tab's liveness line used to compute off a full tree fetch
        (added this week, most recent confirmation) — bounded and cheap
        regardless of how many notes exist, since it's one pass over the
        in-memory index, never a note body."""
        counts = dict.fromkeys(TOPICS, 0)
        week_ago = datetime.now(timezone.utc).timestamp() - 7 * 86400
        added_this_week = 0
        latest_confirmed = 0.0
        for _rel, e in index.list(kind="memory"):
            if not _is_active(e):
                continue
            topic = _topic_of(str(e.get("scope", "")))
            if topic in counts:
                counts[topic] += 1
            if _parse_stamp(str(e.get("created", ""))) >= week_ago:
                added_this_week += 1
            latest_confirmed = max(latest_confirmed,
                                   _parse_stamp(str(e.get("last_confirmed", ""))))
        return {
            "topics": [{"topic": t, "count": counts[t]} for t in TOPICS],
            "added_this_week": added_this_week,
            "last_confirmed": (
                datetime.fromtimestamp(latest_confirmed, tz=timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%SZ") if latest_confirmed else ""),
        }

    @reg.query("memory.recent", params=RecentParams)
    def memory_recent(p: RecentParams):
        """The default Notes-tab view — most recently confirmed, across
        every topic — as its own small, bounded query rather than a slice
        of a full-tree fetch (memory screen scale fix)."""
        rows = [(rel, e) for rel, e in index.list(kind="memory") if _is_active(e)]
        rows = _sort_by_recency(rows)
        return {"entries": [_entry_row(rel, e)
                            for rel, e in rows[p.offset:p.offset + p.limit]],
                "total": len(rows)}

    @reg.query("memory.sessions", params=SessionsParams)
    def memory_sessions(p: SessionsParams):
        # The day files in range are parsed inside `summaries()` whatever `n`
        # is, so the whole window's summary lines are in hand: slice the
        # requested page out of them (oldest first, as before) and report
        # `total` so a pager can count pages. Only that page leaves here.
        window = session_log.summaries(0, days=p.days)
        end = max(0, len(window) - p.offset)
        start = max(0, end - p.n)
        rows = window[start:end]
        handovers = session_log.sessions_with_handover(days=p.days)
        return {"sessions": [
            _session_row(r, has_handover=str(r.get("session") or "") in handovers)
            for r in rows], "has_more": start > 0, "total": len(window)}

    @reg.query("memory.session.handover", params=SessionParams)
    def memory_session_handover(p: SessionParams):
        row = session_log.handover_for(p.session)
        if row is None:
            raise HandlerError("not_found", f"no handover for {p.session}")
        return {"session": p.session, "text": str(row.get("text") or ""),
                "at": str(row.get("at") or "")}

    @reg.query("memory.session.transcript", params=TranscriptParams)
    def memory_session_transcript(p: TranscriptParams):
        """A bounded page of the actual conversation behind a summary
        (job 2) — never the whole session; see
        `cli_transcript.read_page` for the caps and why they clamp."""
        cli_session, cli_workdir = session_log.cli_transcript_ref(p.session)
        if not cli_session or not cli_workdir:
            raise HandlerError("not_found",
                               f"no transcript on record for {p.session}")
        try:
            page = cli_transcript.read_page(cli_session, cli_workdir,
                                            offset=p.offset, limit=p.limit)
        except FileNotFoundError:
            raise HandlerError("not_found",
                               f"transcript file missing for {p.session}")
        except OSError as e:
            raise HandlerError("internal", str(e))
        return {"session": p.session, **page}

    @reg.query("memory.note", params=NoteParams)
    def memory_note(p: NoteParams):
        try:
            rel = resolve(index, note_id=p.id)
        except NotFound:
            raise HandlerError("not_found", f"no note {p.id}")
        content = vault.read(rel)
        meta, body = parse_frontmatter(content)
        # How many notes this same import wrote (onboarding §9.5's
        # revert count) — computed here, off the index's `source_ref`
        # filter, so the note pane never needs its own full-tree fetch
        # just to answer "how many notes would Revert this import undo".
        src = meta.get("source")
        ref = src.get("ref") if isinstance(src, dict) and src.get("actor") == "import" else None
        import_peers = len(index.list(kind="memory", source_ref=ref)) if ref else 0
        return {"path": rel, "frontmatter": meta, "body": body,
                "content_hash": content_hash(content),
                "history": _history(system, rel),
                "import_peers": import_peers}

    @reg.query("memory.search", params=SearchParams)
    def memory_search(p: SearchParams):
        scopes = [p.scope] if p.scope else \
            ["about-me", "conventions", "decisions",
             *{str(e.get("scope")) for _, e in index.list(kind="memory")
               if str(e.get("scope", "")).startswith(("projects/", "products/"))}]
        cfg = system.cfg
        cfg = type(cfg)(**{**cfg.__dict__, "k": p.k})
        hits = recall(index, system.store, text=p.text, scopes=scopes, cfg=cfg)
        return {"hits": [_entry_row(h.path, h.entry) | {"score": round(h.score, 4)}
                         for h in hits]}

    @reg.query("memory.note.history", params=NoteParams)
    def note_history(p: NoteParams):
        try:
            rel = resolve(index, note_id=p.id)
        except NotFound:
            raise HandlerError("not_found", f"no note {p.id}")
        chain = []
        seen = set()
        cur: str | None = p.id
        # walk backwards over supersedes, then forwards over superseded_by
        while cur and cur not in seen:
            seen.add(cur)
            try:
                r = resolve(index, note_id=cur)
            except NotFound:
                break
            meta, _ = parse_frontmatter(vault.read(r))
            chain.append(_entry_row(r, index.get(r) or {}))
            cur = meta.get("supersedes")
        chain.reverse()
        meta, _ = parse_frontmatter(vault.read(rel))
        cur = meta.get("superseded_by")
        while cur and cur not in seen:
            seen.add(cur)
            try:
                r = resolve(index, note_id=cur)
            except NotFound:
                break
            chain.append(_entry_row(r, index.get(r) or {}))
            meta, _ = parse_frontmatter(vault.read(r))
            cur = meta.get("superseded_by")
        return {"chain": chain}

    @reg.query("dreamer.passes", params=PassesParams)
    def dreamer_passes(p: PassesParams):
        rows = system.dreamer.recent(1000)
        total = len(rows)
        if p.before:
            ids = [r.get("id") for r in rows]
            if p.before not in ids:
                raise HandlerError("invalid", "unknown cursor")
            rows = rows[ids.index(p.before) + 1:]
        page = rows[:p.limit]
        has_more = len(rows) > p.limit
        return {"passes": page, "has_more": has_more, "total": total,
                "cursor": page[-1]["id"] if page and has_more else None}

    @reg.query("dreamer.pass", params=PassParams)
    def dreamer_pass(p: PassParams):
        rec = next((r for r in system.dreamer.recent(1000)
                    if r.get("id") == p.id), None)
        if rec is None:
            raise HandlerError("not_found", f"no pass {p.id}")
        changes = _pass_changes(system, rec.get("commits", []))
        proposals = []
        for line in logs.tail("dreamer/proposals.jsonl", 1000):
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if d.get("pass_id") == p.id:
                proposals.append(d)
        return {**rec, "changes": changes, "proposals": proposals}

    # ── commands ─────────────────────────────────────────────────────

    @reg.command("memory.remember", params=RememberParams)
    def memory_remember(p: RememberParams):
        try:
            cand = new_note(scope=p.scope, kind=p.kind, title=p.title,
                            body=p.body, actor="user", ref=p.ref)
        except Exception as e:
            raise HandlerError("invalid", str(e))
        r = propose(cand, vault=vault, index=index, writer=system.writer,
                    store=system.store, model=system.dreamer.model,
                    cfg=system.cfg)
        return {"verdict": r.verdict, "target": r.target,
                "commit": r.commit, "path": r.primary_path}

    @reg.command("memory.confirm", params=ConfirmParams)
    def memory_confirm(p: ConfirmParams):
        try:
            rel = resolve(index, note_id=p.id)
        except NotFound:
            raise HandlerError("not_found", f"no note {p.id}")
        meta, body = parse_frontmatter(vault.read(rel))
        meta = touch(dict(meta))
        reason = "memory-confirm"
        if meta.get("kind") == "assumption":
            meta["kind"] = "fact"
            reason = "confirm-assumption"
        commit = system.writer.write_sync(
            [(rel, render_frontmatter(meta, body))], actor="user",
            reason=reason, summary=f"user: confirm {rel}")
        return {"commit": commit, "kind": meta["kind"]}

    @reg.command("memory.thread", params=ThreadParams)
    def memory_thread(p: ThreadParams):
        """Close a personal thread, or reopen one (memory design §1).

        Separate from `memory.confirm` on purpose: confirming says the
        fact is still true, closing says the *story* finished, and they
        are not the same event — a thread can close precisely because
        what the note says stopped being the current situation."""
        from . import personal
        try:
            commit = personal.set_thread(vault=vault, index=index,
                                         writer=system.writer, note_id=p.id,
                                         state=p.state)
        except NotFound:
            raise HandlerError("not_found", f"no note {p.id}")
        except ValueError as e:
            raise HandlerError("invalid", str(e))
        return {"commit": commit, "state": p.state}

    @reg.command("memory.forget", params=ForgetParams)
    def memory_forget(p: ForgetParams):
        try:
            commit = forget(vault=vault, index=index, writer=system.writer,
                            store=system.store, note_id=p.id)
        except NotFound:
            raise HandlerError("not_found", f"no note {p.id}")
        return {"commit": commit}

    @reg.command("memory.edit", params=EditParams)
    def memory_edit(p: EditParams):
        from ..storage.writer import Conflict
        try:
            rel = resolve(index, note_id=p.id)
        except NotFound:
            raise HandlerError("not_found", f"no note {p.id}")
        meta, _ = parse_frontmatter(vault.read(rel))
        MemoryNoteMeta.model_validate(meta)
        meta = dict(meta)
        meta["source"] = {"actor": "user", "ref": ""}
        content = render_frontmatter(meta, p.body)
        try:
            commit = system.writer.write_sync(
                [(rel, content)], actor="user", reason="memory-tab-edit",
                summary=f"user: edit {rel}", expect={rel: p.expected_hash})
        except Conflict as e:
            raise HandlerError("conflict", str(e))
        return {"commit": commit, "content_hash": content_hash(content)}

    @reg.command("dreamer.run")
    def dreamer_run(_p):
        pid = system.dreamer.run(block=False)
        if pid is None:
            return {"status": "running"}       # acknowledged and ignored
        return {"status": "started", "pass_id": pid}

    @reg.command("dreamer.cancel", params=CancelParams)
    def dreamer_cancel(p: CancelParams):
        return {"cancelled": system.dreamer.cancel(p.pass_id)}

    @reg.command("memory.reindex")
    def memory_reindex(_p):
        # idempotent: ensure_current() reconciles from git + content
        # hashes, so a repeat call while one is already running just
        # re-observes the same state. Not consequential — it changes no
        # note (commands.CONSEQUENTIAL_ACTS).
        if system.store is not None:
            threading.Thread(target=system.store.ensure_current,
                             daemon=True).start()
        return {"status": "started"}

    @reg.query("memory.meta")
    def memory_meta(_p):
        # convenience for clients that want the §9.6 payload on demand;
        # the slice is still the push path
        return build_meta(system)
