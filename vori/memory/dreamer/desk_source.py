"""The dreamer reads the desk — vori's own store, read-only, on by default.

The desk (`vori/desk.py`) is where lanes put what they make. Unlike a
vendor CLI's directory it is vori's own, so there is no allow-list to opt
into (`cli_sources.py` is that mechanism, and it is shaped around other
tools' declared files — it cannot name this). `memory.desk_source.enabled`
switches it off.

**Committed work only.** The list and every byte read come from the
desk's `main` commit (`git ls-tree` / `git show`), never the working
tree, so a lane's half-written file is invisible until it is merged.

**A pointer, never a copy.** The desk holds the document; memory holds
that it existed, as of when. Desk notes are investigations, and an
investigation goes stale the moment its fix lands — memory once repeated
an outage as current long after it was over. So each desk note
gets exactly one *pointer*:

  * kind `assumption`, title `As of <date>: <the note's heading>`, a body
    that says it is a snapshot and where the note is — never the note's
    body. `source.path` is `desk/<path>@<blob>`; `source.imported_at` is
    the desk commit time of that blob, the snapshot's "as of".
  * tags carry what would close it: `task:<label>`, `branch:<name>`,
    `project:<slug>`, `task-line:<id>` from the note's frontmatter (and
    the project from its path). No task, branch or task box ⇒ `unlinked`,
    which recall drops after `retrieve.UNLINKED_RECALL_DAYS`.
  * `thread: open` — the same open/closed mechanism a personal thread
    uses, so a resolution is a closing with its own `closed_at`.

A changed note supersedes its previous pointer with a new snapshot
(`supersedes`/`superseded_by`, the contradiction shape `plan.py` writes).
Pointers do not go through the classifier: a pointer's identity is its
desk path, and a classifier that "refines" a snapshot into a standing fact
is exactly the staleness this exists to prevent.

**Every pass re-checks the open pointers** and resolves one — `status:
dead`, thread closed, a `**RESOLVED <date>** — <evidence>` line appended,
reason `desk-pointer-resolved` in the commit — when any of these holds:

  1. a merge commit on `main` in the task's repo names the branch, made
     after the snapshot (a branch merely cut from main proves nothing);
  2. the note gained a FIXED banner (`> **FIXED <date> …` under the title);
  3. a later note in the same project says it supersedes this one
     (frontmatter `supersedes:` or a `Supersedes:` line under the title);
  4. the linked task box (`^<line id>` in `projects/<slug>/tasks.md`) is
     ticked. Bound by id only (decision 0035) — a title never matches.

It is an edit in history, never a delete; the dreamer cannot delete.

**Never a write to the desk.** This module imports `paths` and the git
read helpers only — no desk writer — and a test holds it to that.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import yaml

from ...storage import defaults, git, paths
from ...storage.schema import parse_frontmatter, render_frontmatter, utcnow
from .. import notes

SETTINGS = "settings/settings.yaml"
#: Pointers written per pass; the rest wait for the next one.
MAX_CANDIDATES_PER_PASS = 40
#: Desk top-level folders that name a memory scope: `projects/<slug>/…`.
_SCOPED = ("projects", "products")

#: Tags a pointer carries. `desk` predates pointers and stays the
#: "came from the desk" mark; `pointer` is what the re-check looks for.
DESK_TAG = "desk"
POINTER_TAG = "pointer"
UNLINKED_TAG = "unlinked"
RESOLVED_TAG = "resolved"
#: link kinds, each a `<kind>:<value>` tag
_LINK_KINDS = ("task", "branch", "project", "task-line")
#: the links that tie a note to work that can ship; `project` alone does not
_RESOLVING = ("task", "branch", "task-line")
RESOLVED_REASON = "desk-pointer-resolved"

_FIXED_RE = re.compile(r"^\s*>\s*\*\*\s*FIXED\b")
_SUPERSEDES_LINE_RE = re.compile(r"^\s*>?\s*\**\s*supersedes\s*\**\s*:\s*\**(.+)$",
                                 re.I)
_LINE_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
#: how far down a note its header block may run — banners sit under the title
_HEADER_LINES = 40


def ledger_path():
    # v2 (pointers): a new file, so every desk note is re-seen once and the
    # fact-shaped notes the first version wrote are superseded by pointers
    return paths.state() / "dreamer" / "desk_pointers.json"


def enabled(vault: Any) -> bool:
    try:
        data = yaml.safe_load(vault.read(SETTINGS))
    except Exception:       # noqa: BLE001 — absent/unreadable reads as defaults
        data = {}
    raw = (defaults.merged(data).get("memory") or {}).get("desk_source") or {}
    return bool(raw.get("enabled", True)) if isinstance(raw, dict) else True


def _scope(rel: str) -> str:
    """`projects/<slug>/…` → that scope; anything else is None. No memory
    beats a memory filed in the wrong section."""
    parts = rel.split("/")
    if len(parts) >= 3 and parts[0] in _SCOPED:
        return f"{parts[0]}/{parts[1]}"
    return ""


def committed(root) -> dict[str, str]:
    """`{path: blob}` for every markdown file at the desk's `main`. A desk
    that does not exist, or has no `main`, is empty."""
    if not (root / ".git").exists():
        return {}
    try:
        out = git._run(root, "ls-tree", "-r", "-z", "main")
    except (git.GitError, OSError):
        return {}
    files: dict[str, str] = {}
    for row in out.split("\0"):
        meta, _, rel = row.partition("\t")
        fields = meta.split()
        if len(fields) == 3 and fields[1] == "blob" and rel.endswith(".md") \
                and _scope(rel):
            files[rel] = fields[2]
    return files


def _load() -> dict[str, str]:
    try:
        data = json.loads(ledger_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(seen: dict[str, str]) -> None:
    p = ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(seen, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(p)


# ── reading one desk note ────────────────────────────────────────────────

def _text(root, rel: str) -> str:
    try:
        return git.show_path(root, "main", rel)
    except (git.GitError, OSError):
        return ""


def _title(text: str, rel: str) -> str:
    """The file's first `# ` heading, else its name. Read to name the
    pointer; nothing else from the body is kept."""
    m = re.search(r"^#\s+(.+?)\s*#*\s*$", text, re.M)
    if m:
        return m.group(1).strip()
    return rel.rsplit("/", 1)[-1][:-3].replace("-", " ").replace("_", " ")


def _committed_at(root, rel: str) -> int:
    """Unix time of the last commit on `main` that touched `rel`, or 0."""
    try:
        out = git._run(root, "log", "-1", "--format=%ct", "main", "--", rel)
        return int(out.strip() or 0)
    except (git.GitError, OSError, ValueError):
        return 0


def _header(text: str) -> list[str]:
    """The lines between the frontmatter and the first `## ` section —
    where a banner or a `Supersedes:` line lives."""
    _, body = parse_frontmatter(text)
    out = []
    for ln in body.splitlines()[:_HEADER_LINES]:
        if ln.startswith("## "):
            break
        out.append(ln)
    return out


def fixed_banner(text: str) -> str:
    """The FIXED banner's first line, cleaned, or "" when there is none."""
    for ln in _header(text):
        if _FIXED_RE.match(ln):
            clean = re.sub(r"^\s*>\s*", "", ln).replace("**", "").strip()
            return clean[:160]
    return ""


def _meta(text: str) -> dict[str, Any]:
    try:
        meta, _ = parse_frontmatter(text)
    except yaml.YAMLError:
        return {}
    return meta if isinstance(meta, dict) else {}


def links_from_note(text: str, rel: str) -> dict[str, str]:
    """What would resolve this note, from its frontmatter and its path.

    `task:`/`label:` name a task label, `branch:` a branch (a `task/<x>`
    branch implies label `<x>` and back), `task_line:`/`task_line_id:` a
    project task box by its line id, `project:` the project — else the
    path's `projects/<slug>/`. Anything malformed is left out rather than
    guessed at: a wrong link resolves a pointer that is still true.
    """
    meta = _meta(text)

    def one(*keys: str) -> str:
        for k in keys:
            v = meta.get(k)
            if isinstance(v, (str, int)) and str(v).strip():
                return str(v).strip()
        return ""

    out: dict[str, str] = {}
    label, branch = one("task", "label"), one("branch")
    if label.startswith("task/"):
        branch = branch or label
        label = label[len("task/"):]
    if branch and not label and branch.startswith("task/"):
        label = branch[len("task/"):]
    if label and not branch:
        branch = f"task/{label}"
    if label and re.fullmatch(r"[\w.-]+", label):
        out["task"] = label
    if branch and re.fullmatch(r"[\w./-]+", branch) and ".." not in branch:
        out["branch"] = branch
    line = one("task_line", "task_line_id").lstrip("^")
    if _LINE_ID_RE.match(line):
        out["task-line"] = line
    project = one("project")
    parts = rel.split("/")
    if not project and len(parts) >= 3 and parts[0] == "projects":
        project = parts[1]
    if _SLUG_RE.match(project):
        out["project"] = project
    return out


def link_tags(links: dict[str, str]) -> list[str]:
    return [f"{k}:{links[k]}" for k in _LINK_KINDS if links.get(k)]


def links_of(tags: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for t in tags or []:
        k, sep, v = str(t).partition(":")
        if sep and k in _LINK_KINDS and v:
            out[k] = v
    return out


def is_linked(links: dict[str, str]) -> bool:
    return any(links.get(k) for k in _RESOLVING)


def _supersedes_named(text: str) -> list[str]:
    names: list[str] = []
    raw = _meta(text).get("supersedes")
    if isinstance(raw, str):
        names.append(raw)
    elif isinstance(raw, list):
        names.extend(str(x) for x in raw if isinstance(x, (str, int)))
    for ln in _header(text):
        m = _SUPERSEDES_LINE_RE.match(ln)
        if m:
            ticked = re.findall(r"`([^`]+)`", m.group(1))
            names.extend(ticked or m.group(1).replace(",", " ").split())
    return [n.strip().strip("*").strip() for n in names if n.strip()]


def _names_for(rel: str) -> set[str]:
    """Every way a later note may name `rel`: its desk path (with or
    without `desk/`), its path inside the project, its file name."""
    base = rel.rsplit("/", 1)[-1]
    inner = rel.split("/", 2)[2] if rel.count("/") >= 2 else rel
    return {rel, f"desk/{rel}", inner, base, base[:-3]}


# ── the pointer ──────────────────────────────────────────────────────────

def _stamp(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _epoch(stamp: str) -> float:
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return 0.0


def pointer_note(*, rel: str, blob: str, heading: str, links: dict[str, str],
                 as_of: str, now: str, title: str = "") -> notes.Note:
    """One pointer. Its body is built from the path, the date and the
    links — the note's own text never reaches it."""
    day = as_of[:10]
    title = title or f"As of {day}: {heading}"
    closes = []
    if links.get("branch"):
        closes.append(f"`{links['branch']}` merges to main")
    if links.get("task-line"):
        closes.append(f"task box `^{links['task-line']}` in "
                      f"projects/{links.get('project', '?')}/tasks.md is ticked")
    closes += ["the note gains a FIXED banner",
               "a later note in the project supersedes it"]
    body = (f"A point-in-time snapshot, not a standing fact. On {day} the desk "
            f"note `desk/{rel}` (version {blob[:12]}) recorded this as open; "
            "it may have shipped since. Its body is not copied here — read "
            "the note before relying on it.\n\n"
            f"Resolves when: {'; or '.join(closes)}.")
    if not is_linked(links):
        body += ("\n\nUnlinked: the note names no task, branch or task box, "
                 "so it drops out of recall as it ages.")
    tags = [DESK_TAG, POINTER_TAG, *link_tags(links)]
    if not is_linked(links):
        tags.append(UNLINKED_TAG)
    note = notes.new_note(scope=_scope(rel), kind="assumption", title=title,
                          body=body, actor="dreamer", ref=f"desk:{rel}",
                          tags=tags, now=now, thread="open")
    note.meta.source.tool = "desk"
    note.meta.source.path = f"desk/{rel}@{blob[:12]}"
    note.meta.source.sha256 = blob
    note.meta.source.imported_at = as_of
    return note


def resolved_content(content: str, *, evidence: str, now: str) -> str:
    """The resolution as an edit: retired, thread closed, the evidence
    appended under the snapshot. Nothing above it is rewritten."""
    meta, body = parse_frontmatter(content)
    meta = dict(meta)
    meta["status"] = "dead"
    meta["thread"] = "closed"
    meta["closed_at"] = now
    tags = list(meta.get("tags") or [])
    if RESOLVED_TAG not in tags:
        tags.append(RESOLVED_TAG)
    meta["tags"] = tags
    body = f"{body.rstrip()}\n\n**RESOLVED {now[:10]}** — {evidence}\n"
    return render_frontmatter(meta, body)


# ── the four resolution checks ───────────────────────────────────────────

class _Checks:
    """Per-pass caches for the evidence a resolution rests on."""

    def __init__(self, ctx: Any, root, files: dict[str, str]):
        self.ctx, self.root, self.files = ctx, root, files
        self._texts: dict[str, str] = {}
        self._merges: dict[str, list[tuple[str, int, str]]] = {}
        self._supersessions: dict[str, tuple[str, int]] | None = None

    def text(self, rel: str) -> str:
        if rel not in self._texts:
            self._texts[rel] = _text(self.root, rel)
        return self._texts[rel]

    # 2 — the FIXED banner
    def fixed(self, rel: str) -> str:
        banner = fixed_banner(self.text(rel))
        return (f"the desk note `desk/{rel}` now carries a FIXED banner: "
                f"“{banner}”") if banner else ""

    # 3 — a later note supersedes it
    def superseded(self, rel: str, since: float) -> str:
        if self._supersessions is None:
            self._supersessions = {}
            for other in sorted(self.files):
                named = _supersedes_named(self.text(other))
                if not named:
                    continue
                at = _committed_at(self.root, other)
                project = other.split("/", 2)[:2]
                for target in self.files:
                    if target == other or target.split("/", 2)[:2] != project:
                        continue
                    if _names_for(target) & set(named):
                        self._supersessions[target] = (other, at)
        hit = self._supersessions.get(rel)
        if hit and hit[1] >= since:
            return (f"superseded by the later desk note `desk/{hit[0]}` "
                    f"({_stamp(hit[1])[:10]})")
        return ""

    # 1 — the task branch merged to main
    def _repo(self, links: dict[str, str]) -> str:
        label = links.get("task", "")
        repo = ""
        if label:
            try:
                from ... import janitor, tasks
                store = tasks.TaskStore()
                rec = store.load(label) or next(
                    (r for r in store.archived() if r.label == label), None)
                if rec is not None:
                    repo = janitor.task_repo(rec)
            except Exception:       # noqa: BLE001 — no repo is "unproven"
                repo = ""
        if not repo and links.get("project"):
            try:
                from ... import work
                w = work.current()
                repo = w.project_repo_path(links["project"]) if w else ""
            except Exception:       # noqa: BLE001
                repo = ""
        return repo

    def merged(self, links: dict[str, str], since: float) -> str:
        """Proven only by a merge commit on `main` naming the branch, made
        after the snapshot. Ancestry alone is not enough: a branch cut
        from main a minute ago is "reachable from main" with nothing on
        it, and merged branches here are reaped, so the tip is usually
        gone by the time anyone asks."""
        branch = links.get("branch", "")
        if not branch:
            return ""
        repo = self._repo(links)
        if not repo:
            return ""
        if repo not in self._merges:
            rows: list[tuple[str, int, str]] = []
            try:
                out = git._run(Path(repo), "log", "main", "--merges",
                               "--format=%H%x1f%ct%x1f%s")
                for ln in out.splitlines():
                    h, ct, subj = (ln.split("\x1f") + ["", ""])[:3]
                    rows.append((h, int(ct or 0), subj))
            except (git.GitError, OSError, ValueError):
                rows = []
            self._merges[repo] = rows
        want = re.compile(rf"(?<![\w/.-]){re.escape(branch)}(?![\w/-])")
        for h, ct, subj in self._merges[repo]:
            if ct >= since and want.search(subj):
                return (f"`{branch}` merged to main in {h[:12]} "
                        f"({_stamp(ct)[:10]}): “{subj[:120]}”")
        return ""

    # 4 — the linked task box ticked
    def ticked(self, links: dict[str, str]) -> str:
        line, slug = links.get("task-line", ""), links.get("project", "")
        if not (line and slug):
            return ""
        rel = f"projects/{slug}/tasks.md"
        try:
            _, body = parse_frontmatter(self.ctx.vault.read(rel))
            from ... import work
            rows = work._task_rows(body)
        except Exception:           # noqa: BLE001 — no file, no evidence
            return ""
        for r in rows:
            if r.get("task_line_id") == line:
                return (f"task box `^{line}` “{r.get('title', '')}” ticked in "
                        f"{rel}") if r.get("done") else ""
        return ""                   # an id that does not resolve refuses


# ── the stage ────────────────────────────────────────────────────────────

def job(ctx: Any, **kw: Any) -> Iterator[tuple]:
    """Isolated like the CLI stage: a fault here is this stage's report,
    never a failed pass."""
    try:
        yield from _job(ctx, **kw)
    except Exception as e:      # noqa: BLE001
        yield ("desk_report", {"error": f"{e.__class__.__name__}: {e}"})


def _open_pointers(ctx: Any, rel: str | None = None
                   ) -> list[tuple[str, dict[str, Any]]]:
    """Active desk notes — for one desk path, or every pointer."""
    if rel is not None:
        return ctx.index.list(kind="memory", status="active",
                              source_ref=f"desk:{rel}")
    return [(p, e) for p, e in ctx.index.list(kind="memory", status="active")
            if POINTER_TAG in (e.get("tags") or [])]


def _resolve(ctx: Any, path: str, evidence: str, now: str) -> tuple:
    content = ctx.vault.read(path)
    return ("mutation", [(path, resolved_content(content, evidence=evidence,
                                                 now=now))],
            RESOLVED_REASON, f"dreamer: resolve {path} — {evidence}")


def _snapshot_mutation(ctx: Any, note: notes.Note,
                       prev: list[tuple[str, dict[str, Any]]], now: str
                       ) -> tuple[list[tuple[str, str]], str, str]:
    """The writes for a fresh snapshot: new, or superseding what the
    previous version of the note left behind."""
    same = [p for p, _ in prev if p == note.path]
    if same:
        # a same-day re-snapshot lands on its own predecessor's path: the
        # pointer is rewritten in place, keeping its id and creation
        meta, _ = parse_frontmatter(ctx.vault.read(same[0]))
        meta = dict(meta)
        new = note.meta.model_dump()
        for k in ("source", "tags", "kind", "title"):
            meta[k] = new[k]
        meta["last_confirmed"] = now
        muts = [(same[0], render_frontmatter(meta, note.body))]
        for p, e in prev:
            if p != same[0]:
                muts.append(_superseded(ctx, p, str(meta.get("id"))))
        return muts, "memory-refine", f"dreamer: re-snapshot {same[0]}"
    if not prev:
        return [(note.path, note.render())], "memory-new", \
            f"dreamer: remember {note.path}"
    note.meta.supersedes = str(prev[0][1].get("id") or "") or None
    muts = [_superseded(ctx, p, note.meta.id) for p, _ in prev]
    muts.append((note.path, note.render()))
    return muts, "memory-supersede", \
        f"dreamer: supersede {prev[0][0]} with {note.path}"


def _superseded(ctx: Any, path: str, by: str) -> tuple[str, str]:
    meta, body = parse_frontmatter(ctx.vault.read(path))
    meta = dict(meta)
    meta["status"] = "superseded"
    meta["superseded_by"] = by
    return path, render_frontmatter(meta, body)


def _job(ctx: Any, *, limit: int = MAX_CANDIDATES_PER_PASS) -> Iterator[tuple]:
    report: dict[str, Any] = {"files": 0, "candidates": 0, "resolved": 0,
                              "unlinked": 0, "born_fixed": 0, "deferred": 0}
    if not enabled(ctx.vault):
        yield ("desk_report", {**report, "skipped": "switched off"})
        return
    root = paths.desk()
    files = committed(root)
    report["files"] = len(files)
    seen = _load()
    checks = _Checks(ctx, root, files)
    stamp = utcnow()

    # 1. new and changed notes → a snapshot, or a resolution when the
    #    change was the FIXED banner going on
    for rel, blob in sorted(files.items()):
        if seen.get(rel) == blob:
            continue
        if report["candidates"] >= limit:
            report["deferred"] += 1
            continue
        text = checks.text(rel)
        prev = _open_pointers(ctx, rel)
        fixed = checks.fixed(rel)
        if fixed:
            if not prev:
                report["born_fixed"] += 1   # closed before memory saw it
            for p, _ in prev:
                yield _resolve(ctx, p, fixed, stamp)
                report["resolved"] += 1
            seen[rel] = blob
            _save(seen)
            continue
        as_of = _stamp(_committed_at(root, rel) or int(_epoch(stamp)))
        links = links_from_note(text, rel)
        note = pointer_note(rel=rel, blob=blob, heading=_title(text, rel),
                            links=links, as_of=as_of, now=stamp)
        held = ctx.index.get(note.path)
        if held is not None and note.path not in {p for p, _ in prev}:
            # someone else's note already holds this title's path
            base = rel.rsplit("/", 1)[-1]
            note = pointer_note(rel=rel, blob=blob, heading="", links=links,
                                as_of=as_of, now=stamp,
                                title=f"{note.meta.title} ({base}, {blob[:7]})")
        muts, reason, summary = _snapshot_mutation(ctx, note, prev, stamp)
        report["candidates"] += 1
        if UNLINKED_TAG in note.meta.tags:
            report["unlinked"] += 1
        yield ("mutation", muts, reason, summary)
        # the runner resumes this generator only after the write landed
        seen[rel] = blob
        _save(seen)

    # 2. every open pointer, re-checked against the four triggers
    for path, e in _open_pointers(ctx):
        rel = str((e.get("source") or {}).get("ref") or "")
        rel = rel[len("desk:"):] if rel.startswith("desk:") else ""
        if rel not in files:
            continue                # gone from main: nothing to judge by
        links = links_of(e.get("tags") or [])
        since = _epoch(str((e.get("source") or {}).get("imported_at") or "")) \
            or _epoch(str(e.get("created") or ""))
        evidence = (checks.fixed(rel) or checks.superseded(rel, since)
                    or checks.merged(links, since) or checks.ticked(links))
        if evidence:
            yield _resolve(ctx, path, evidence, stamp)
            report["resolved"] += 1

    yield ("desk_report", report)


def pending(vault: Any) -> str:
    """Why a pass has desk material to read, or "" — `git ls-tree` only,
    for the boot catch-up question (`scope.pending`)."""
    try:
        if not enabled(vault):
            return ""
        seen = _load()
        for rel, blob in committed(paths.desk()).items():
            if seen.get(rel) != blob:
                return f"desk file changed: {rel.rsplit('/', 1)[-1]}"
    except Exception:       # noqa: BLE001 — a question, never a failure
        return ""
    return ""
