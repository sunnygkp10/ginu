"""`search.global` — one literal search over what this vori holds on this
machine.

Four scopes are answered here, the ones whose text is not already in the
browser: `memory` (note title, tags and body), `stage_files` (a project's
research/requirements/design/tasks `.md`), `conversation_history` (the
session log's day files, newest 30) and `task_history` (closed task records).
The machine feed, the loaded conversation, project metadata and live tasks
are searched in the page and never asked of this module.

What it is not:

- **Not semantic.** Literal, case-insensitive substring; several terms are
  ANDed in any order across one note / file / turn; quotes force a phrase.
  Ranked recall stays the Memory page's job (`memory.search` → `recall()`).
  This module never calls `recall()`, loads no model and touches no embedding.
- **Not a retrieval.** A note found here did not reach a prompt, so nothing
  here writes `retrieval_log` (its docstring draws exactly this line).
- **Not a network call.** Everything it reads is a file or an in-memory
  table on this machine.
- **Read-only.** The only paths opened are ones this module builds itself —
  an index entry's `rel`, or `projects/<slug>/<stage>.md` for a slug the work
  store listed — and the work store's own `_safe` check still stands in front
  of the stage files. Nothing in the query text is ever used as a path.

Bounds: a per-scope hit cap, a snippet of at most `SNIPPET_CHARS`, and a time
budget. A scope that runs out of time says so (`truncated: true`) and returns
the hits it had; one that fails says why (`error`) and the others still
answer. The wire shape is:

    {"groups": [{"scope", "total", "truncated", "hits": [
        {"ref", "title", "snippet", "spans": [[s, e], ...], "at",
         "detail", "jump": {"route", "params"}}]}]}

`jump` is a route plus params the frontend resolves; never a free-form URL.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Iterable

from pydantic import BaseModel, Field

from .state.registry import HandlerError, Registry
from .storage import sessions as session_log
from .storage.schema import parse_frontmatter

SCOPES = ("conversation_history", "stage_files", "task_history", "memory")
#: the fixed order groups come back in, matching how the dialog lists them
ORDER = ("conversation_history", "stage_files", "task_history", "memory")

MIN_CHARS = 2
SNIPPET_CHARS = 160
#: the session log's own reach (`conversation_query.HISTORY_DAYS`)
LOG_DAYS = 30
_STAGES = ("research", "requirements", "design", "tasks")


class SearchParams(BaseModel):
    text: str = ""
    scopes: list[str] | None = None
    per_scope: int = Field(default=20, ge=1, le=100)
    budget_ms: int = Field(default=500, ge=0, le=5000)


# ── parsing and matching ─────────────────────────────────────────────────

def parse_terms(text: str) -> list[str]:
    """`foo "bar baz" qux` → `['foo', 'bar baz', 'qux']`, lowercased. An
    unterminated quote takes the rest of the line as one phrase. A text
    shorter than `MIN_CHARS` once trimmed has no terms."""
    text = text.strip()
    if len(text) < MIN_CHARS:
        return []
    terms: list[str] = []
    for m in re.finditer(r'"([^"]*)"?|(\S+)', text):
        t = (m.group(1) if m.group(1) is not None else m.group(2)).strip().lower()
        if t:
            terms.append(t)
    return terms


def _flat(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def matches(terms: list[str], *texts: str) -> bool:
    """Every term occurs somewhere in the joined texts."""
    low = "\n".join(texts).lower()
    return all(t in low for t in terms)


def _spans(low: str, terms: Iterable[str], start: int, end: int) -> list[list[int]]:
    found: list[tuple[int, int]] = []
    for t in terms:
        i = low.find(t, start)
        while 0 <= i and i + len(t) <= end:
            found.append((i - start, i + len(t) - start))
            i = low.find(t, i + len(t))
    found.sort()
    merged: list[list[int]] = []
    for s, e in found:
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return merged


def snippet(texts: list[str], terms: list[str]) -> tuple[str, list[list[int]]]:
    """≤ `SNIPPET_CHARS` of context around the first match in the first text
    that has one (so a hit that is only in the title still shows the title),
    with match offsets into the returned string. Whitespace is collapsed
    first so the offsets stay true to what is shown."""
    for raw in texts:
        text = _flat(raw)
        low = text.lower()
        pos = [i for i in (low.find(t) for t in terms) if i >= 0]
        if not pos:
            continue
        first = min(pos)
        if len(text) <= SNIPPET_CHARS:
            return text, _spans(low, terms, 0, len(text))
        start = max(0, first - SNIPPET_CHARS // 4)
        end = min(len(text), start + SNIPPET_CHARS)
        start = max(0, end - SNIPPET_CHARS)
        lead = "…" if start > 0 else ""
        tail = "…" if end < len(text) else ""
        body = text[start + len(lead):end - len(tail)]
        shown = lead + body + tail
        # offsets are into `shown`; the lead is real text in the string
        spans = _spans(low, terms, start + len(lead), end - len(tail))
        return shown, [[s + len(lead), e + len(lead)] for s, e in spans]
    return "", []


class _Clock:
    def __init__(self, budget_ms: int) -> None:
        self.deadline = time.monotonic() + budget_ms / 1000.0

    def out(self) -> bool:
        return time.monotonic() >= self.deadline


class _Group:
    def __init__(self, scope: str, cap: int) -> None:
        self.scope, self.cap = scope, cap
        self.total = 0
        self.truncated = False
        self.hits: list[dict[str, Any]] = []

    def add(self, make: Callable[[], dict[str, Any]]) -> None:
        self.total += 1
        if len(self.hits) < self.cap:
            self.hits.append(make())

    def wire(self, error: str = "") -> dict[str, Any]:
        out: dict[str, Any] = {"scope": self.scope, "total": self.total,
                               "truncated": self.truncated, "hits": self.hits}
        if error:
            out["error"] = error
        return out


# ── the four scopes ──────────────────────────────────────────────────────

def _search_memory(system: Any, terms: list[str], clock: _Clock, g: _Group) -> None:
    vault, index = system.vault, system.index
    rows = [(rel, e) for rel, e in index.list(kind="memory")
            if e.get("status") not in ("superseded", "dead")]
    # newest confirmed first, so a capped list shows the notes most likely to matter
    rows.sort(key=lambda re_: str(re_[1].get("last_confirmed") or re_[1].get("created") or ""),
              reverse=True)
    for rel, e in rows:
        if clock.out():
            g.truncated = True
            return
        try:
            _meta, body = parse_frontmatter(vault.read(rel))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        title = str(e.get("title") or "")
        tags = " ".join(str(t) for t in (e.get("tags") or []))
        if not matches(terms, title, tags, body):
            continue

        def make(rel=rel, e=e, title=title, tags=tags, body=body) -> dict[str, Any]:
            snip, spans = snippet([body, title, tags], terms)
            return {"ref": str(e.get("id") or rel), "title": title or rel,
                    "snippet": snip, "spans": spans,
                    "at": str(e.get("last_confirmed") or e.get("created") or ""),
                    "detail": str(e.get("scope") or ""),
                    "jump": {"route": "/memory", "params": {"note": str(e.get("id") or "")}}}
        g.add(make)


def _search_stage_files(work: Any, terms: list[str], clock: _Clock, g: _Group) -> None:
    for slug in work._slugs("projects"):
        names: dict[str, tuple[str, str]] = {}
        for stage in _STAGES:
            if clock.out():
                g.truncated = True
                return
            got = work.read_file(f"projects/{slug}", f"{stage}.md")
            if not got or not matches(terms, str(got.get("content") or "")):
                continue

            def make(slug=slug, stage=stage, got=got) -> dict[str, Any]:
                if not names:
                    p = work.project(slug) or {}
                    names["p"] = (str(p.get("name") or slug), str(p.get("status") or ""))
                name, status = names["p"]
                snip, spans = snippet([str(got.get("content") or "")], terms)
                return {"ref": f"{slug}/{stage}", "title": name,
                        "snippet": snip, "spans": spans,
                        "at": str(got.get("updated_at") or ""),
                        "detail": f"{stage}.md" + (f" · {status}" if status and status != "active" else ""),
                        "jump": {"route": f"/work/projects/{slug}", "params": {"open": stage}}}
            g.add(make)


def _search_conversation(terms: list[str], clock: _Clock, g: _Group) -> None:
    days = session_log._day_files()[-LOG_DAYS:]
    for day in reversed(days):
        rows = [r for r in session_log.read_day(day)
                if str(r.get("who") or "") in session_log.WHO and r.get("text")]
        for r in reversed(rows):
            if clock.out():
                g.truncated = True
                return
            text = str(r.get("text") or "")
            if not matches(terms, text):
                continue

            def make(r=r, text=text) -> dict[str, Any]:
                snip, spans = snippet([text], terms)
                who = str(r.get("who") or "")
                conv = str(r.get("conv") or "")
                session = str(r.get("session") or "")
                seq = r.get("seq")
                params = {"tab": "sessions", "session": session or conv}
                if isinstance(seq, int):
                    params["seq"] = str(seq)
                return {"ref": f"{conv or session}:{seq if isinstance(seq, int) else ''}",
                        "title": {"user": "you", "vori": "Ginu"}.get(who, who),
                        "snippet": snip, "spans": spans, "at": str(r.get("at") or ""),
                        "detail": who, "jump": {"route": "/memory", "params": params}}
            g.add(make)


def _task_jump(r: Any, label: str) -> dict[str, Any]:
    """A closed run opens in the log overlay by its run id: one record
    fetched by id (`archived_get`), so it resolves wherever it sits in
    History's pages. A record with no run (a ticked reminder never ran) has
    only its label, and History is the one place it lives."""
    run_id = str(getattr(r, "run_id", "") or "")
    if run_id:
        return {"route": "/agents", "params": {"log": run_id}}
    return {"route": "/tasks", "params": {"tab": "history", "task": label}}


def _search_tasks(pool: Any, terms: list[str], clock: _Clock, g: _Group) -> None:
    records = list(pool.store.history_list())
    records.sort(key=lambda r: getattr(r, "terminal_at", 0) or getattr(r, "done_at", 0)
                 or getattr(r, "spawned_at", 0) or 0, reverse=True)
    for r in records:
        if clock.out():
            g.truncated = True
            return
        label = str(getattr(r, "label", "") or "")
        title = str(getattr(r, "title", "") or "")
        prompt = str(getattr(r, "prompt", "") or "")
        result = str(getattr(r, "result", "") or "")
        if not matches(terms, label, title, prompt, result):
            continue

        def make(r=r, label=label, title=title, prompt=prompt, result=result) -> dict[str, Any]:
            snip, spans = snippet([prompt, result, title, label], terms)
            stamp = (getattr(r, "terminal_at", 0) or getattr(r, "done_at", 0)
                     or getattr(r, "spawned_at", 0) or 0)
            return {"ref": str(getattr(r, "run_id", "") or label), "title": title or label,
                    "snippet": snip, "spans": spans, "at": str(stamp or ""),
                    "detail": str(getattr(r, "status", "") or ""),
                    "jump": _task_jump(r, label)}
        g.add(make)


# ── registration ─────────────────────────────────────────────────────────

def register(reg: Registry, system: Any, work: Any,
             pool: Callable[[], Any] = lambda: None) -> None:
    """`pool` is a callable because the worker pool is built later in boot
    than the vault is; it is read at query time, never frozen here."""

    @reg.query("search.global", params=SearchParams)
    def search_global(p: SearchParams) -> dict[str, Any]:
        wanted = list(p.scopes) if p.scopes is not None else list(SCOPES)
        for s in wanted:
            if s not in SCOPES:
                raise HandlerError("invalid", f"unknown scope: {s}")
        terms = parse_terms(p.text)
        if not terms:
            return {"groups": []}
        clock = _Clock(p.budget_ms)
        groups = []
        for scope in ORDER:
            if scope not in wanted:
                continue
            g = _Group(scope, p.per_scope)
            error = ""
            try:
                if scope == "memory":
                    _search_memory(system, terms, clock, g)
                elif scope == "stage_files":
                    _search_stage_files(work, terms, clock, g)
                elif scope == "conversation_history":
                    _search_conversation(terms, clock, g)
                else:
                    live = pool()
                    if live is None:
                        error = "task history is not available yet"
                    else:
                        _search_tasks(live, terms, clock, g)
            except Exception as e:      # noqa: BLE001 — one group failing must not take the others
                error = f"{type(e).__name__}: {e}"
            groups.append(g.wire(error))
        return {"groups": groups}
