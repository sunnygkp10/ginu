"""The dreamer reads the other CLIs' own memory — allow-listed, read-only.

Claude Code, Codex and Gemini each keep instruction and memory files of
their own (`vori/engine_memory.py` declares where). vori's vault is the
store of record, so on every pass the dreamer re-reads the ones a person
has allow-listed and proposes what changed into memory, through the same
`propose()` every other candidate takes — so a fact the vault already
holds comes back `duplicate` and confirms the note instead of copying it.
**Nothing is read unless named.** `~/.claude` and `~/.codex` span all of
someone's work, their employer's included, and a directory's name is not
a reliable signal of which is which. So the design is the one that note requires:
per-source allow-list, opt-in, path-exact. Not a deny-list, not a
heuristic. An empty allow-list — every vault by default — reads nothing
and opens nothing. Concretely, each entry of `memory.cli_sources.allow`
in `settings/settings.yaml` is one of:

- a file or directory inside a CLI's home that is exactly one declared
  location — `~/.claude/CLAUDE.md`, or `~/.claude/projects/<one>/memory`.
  The home itself, or `~/.claude/projects`, is refused: naming it would
  mean every project on the machine;
- a project folder, whose declared instruction files (`CLAUDE.md`,
  `AGENTS.md`, `GEMINI.md`, ...) are read — never a folder that contains
  a CLI's home, which would reach into it by the back door;
- one such instruction file on its own.

Every file is resolved through symlinks and must still sit inside the
entry that named it; `memory.cli_sources.never` lists folders refused even
when an entry would reach them — the work wall, stated by hand.

**Which model sees it.** A proposed note is classified by the selected
engine's model. `memory.cli_sources.providers` is the opt-in list of
engines whose model may see notes read from these files; by default only
`claude`. With another engine selected the stage reads nothing and says so.

**Never a write.** This module only ever opens a vendor file for reading,
through the builtin `open` (so a test spy sees every read). What it has
seen is kept machine-locally under `~/.vori/state/dreamer/` — the paths
are this machine's — and every note it lands carries its provenance in
`source` (tool, path, sha256, imported_at), with one line per candidate in
`logs/dreamer/cli_sources.jsonl`.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is source-available under the Functional "
    "Source License, FSL-1.1-ALv2 (see LICENSE). It may be used, copied and "
    "modified for any purpose except a Competing Use, as that licence defines "
    "it; each version becomes Apache-2.0 two years after its release."
)

import yaml

from ... import engine_memory
from ...engine_memory import MemorySource
from ...storage import defaults, logs, paths
from ...storage.schema import parse_frontmatter, utcnow
from .. import notes

LOG = "dreamer/cli_sources.jsonl"
SETTINGS = "settings/settings.yaml"
#: Files per pass stop being started once this many candidates have gone
#: out; the rest wait for the next pass. A first pass over a big auto-memory
#: folder is otherwise one long run of classifier calls.
MAX_CANDIDATES_PER_PASS = 60
#: A section this short says nothing on its own.
_MIN_SECTION_CHARS = 20


def ledger_path():
    return paths.state() / "dreamer" / "cli_sources.json"


# ── configuration ────────────────────────────────────────────────────────

@dataclass
class Config:
    allow: list[str] = field(default_factory=list)
    never: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=lambda: ["claude"])


def config(vault: Any) -> Config:
    """`memory.cli_sources` from the vault's settings, defaults under it."""
    try:
        data = yaml.safe_load(vault.read(SETTINGS))
    except Exception:       # noqa: BLE001 — absent/unreadable reads as defaults
        data = {}
    raw = (defaults.merged(data).get("memory") or {}).get("cli_sources") or {}

    def strings(key: str) -> list[str]:
        v = raw.get(key) if isinstance(raw, dict) else None
        return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else []

    cfg = Config(allow=strings("allow"), never=strings("never"))
    if isinstance(raw, dict) and isinstance(raw.get("providers"), list):
        cfg.providers = strings("providers")
    return cfg


def _homes() -> dict[str, str]:
    """Each CLI's home — the seam tests replace."""
    from ... import cli_discovery
    return {c.id: c.home() for c in cli_discovery.CLIS}


def _platform() -> str:
    """The engine whose model the classifier will call — the seam tests
    replace."""
    from ... import models
    return str(models.engine_status()["platform"])


# ── resolution: allow-list entry → files ─────────────────────────────────

@dataclass(frozen=True)
class SourceFile:
    engine: str
    source: MemorySource
    path: str               # realpath
    base: str               # the home or project folder it sits in
    entry: str              # the allow-list entry that named it


def _real(p: str) -> str:
    return os.path.realpath(os.path.expanduser(p))


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def _segments_match(rel: str, pattern: str) -> bool:
    """fnmatch per path segment — plain fnmatch lets `*` cross a `/`."""
    a, b = rel.split("/"), pattern.split("/")
    return len(a) == len(b) and all(fnmatch.fnmatchcase(x, y)
                                    for x, y in zip(a, b))


def _wild(s: str) -> bool:
    return any(ch in s for ch in "*?[")


def _files_in(directory: str, pattern: str) -> list[str]:
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    return [os.path.join(directory, n) for n in names
            if fnmatch.fnmatchcase(n, pattern)
            and os.path.isfile(os.path.join(directory, n))]


def resolve(cfg: Config, homes: dict[str, str]
            ) -> tuple[list[SourceFile], list[dict[str, str]]]:
    """Every file the allow-list names, and every entry it refused.

    Opens nothing: names, `stat` and `listdir` only."""
    never = [_real(n) for n in cfg.never]
    real_homes = {k: _real(v) for k, v in homes.items() if v}
    out: list[SourceFile] = []
    refused: list[dict[str, str]] = []
    seen: set[str] = set()

    def refuse(entry: str, why: str) -> None:
        refused.append({"entry": entry, "reason": why})

    for entry in cfg.allow:
        p = _real(entry)
        if any(_under(p, n) for n in never):
            refuse(entry, "inside a folder listed under never")
            continue
        if not os.path.exists(p):
            refuse(entry, "not found on this machine")
            continue
        found = _in_home(entry, p, real_homes)
        if found is None:
            inside = [e for e, h in real_homes.items() if _under(h, p)]
            if inside and os.path.isdir(p):
                refuse(entry, f"contains {', '.join(sorted(inside))}'s home — "
                              "allow-list the files inside it instead")
                continue
            found = _in_project(entry, p)
        if not found:
            refuse(entry, "not a declared memory or instruction location")
            continue
        for sf in found:
            if sf.path in seen:
                continue
            if any(_under(sf.path, n) for n in never):
                refuse(entry, f"{sf.path} is inside a folder listed under never")
                continue
            seen.add(sf.path)
            out.append(sf)
    return _drop_index_only(out), refused


def _in_home(entry: str, p: str, homes: dict[str, str]
             ) -> list[SourceFile] | None:
    """Files for an entry inside a CLI's home; None when it is in none.
    An entry inside a home is never also a project folder."""
    for d in engine_memory.DECLARATIONS.values():
        home = homes.get(d.home_id)
        if not home or not _under(p, home):
            continue
        rel = os.path.relpath(p, home).replace(os.sep, "/")
        out: list[SourceFile] = []
        for s in d.sources:
            if s.scope != "user":
                continue
            parent, name = os.path.split(s.glob)
            if not _wild(s.glob):
                if rel == s.glob and os.path.isfile(p):
                    out.append(SourceFile(d.engine, s, p, home, entry))
            elif os.path.isdir(p) and parent and _segments_match(rel, parent):
                out += [SourceFile(d.engine, s, f, home, entry)
                        for f in _contained(_files_in(p, name), p)]
            elif os.path.isfile(p) and _segments_match(rel, s.glob):
                out.append(SourceFile(d.engine, s, p, home, entry))
        return out
    return None


def _in_project(entry: str, p: str) -> list[SourceFile]:
    """A project folder's declared files, or one such file named alone."""
    out: list[SourceFile] = []
    for d in engine_memory.DECLARATIONS.values():
        for s in d.sources:
            if s.scope != "project":
                continue
            if os.path.isdir(p):
                parent, name = os.path.split(s.glob)
                where = os.path.join(p, parent) if parent else p
                cands = (_files_in(where, name) if _wild(name)
                         else [os.path.join(where, name)])
                cands = [c for c in cands if os.path.isfile(c)]
                out += [SourceFile(d.engine, s, f, p, entry)
                        for f in _contained(cands, p)]
            elif not _wild(s.glob) and p.endswith("/" + s.glob):
                out.append(SourceFile(d.engine, s, p,
                                      p[:-len(s.glob) - 1], entry))
    return out


def _contained(files: list[str], root: str) -> list[str]:
    """Resolved through symlinks, and still inside `root` — a link in an
    allow-listed folder must not reach somewhere nobody named."""
    real_root = _real(root)
    out = []
    for f in files:
        rf = _real(f)
        if _under(rf, real_root):
            out.append(rf)
    return out


def _drop_index_only(files: list[SourceFile]) -> list[SourceFile]:
    """Claude's `MEMORY.md` is the index of the folder it sits in; it is
    read only when the folder holds nothing else (the scanner's rule)."""
    by_dir: dict[str, list[SourceFile]] = {}
    for f in files:
        if f.source.kind == "memory":
            by_dir.setdefault(os.path.dirname(f.path), []).append(f)
    drop = set()
    for group in by_dir.values():
        idx = [f for f in group if os.path.basename(f.path).lower() == "memory.md"]
        if idx and len(group) > len(idx):
            drop.update(f.path for f in idx)
    return [f for f in files if f.path not in drop]


# ── what has been seen ───────────────────────────────────────────────────

def load_ledger() -> dict[str, Any]:
    try:
        with open(ledger_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_ledger(ledger: dict[str, Any]) -> None:
    p = ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(ledger, fh, indent=1, sort_keys=True)
    os.replace(tmp, p)


def _stat(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def _unchanged(entry: dict | None, stat: tuple[int, int] | None) -> bool:
    return bool(entry) and stat is not None and \
        [entry.get("size"), entry.get("mtime_ns")] == list(stat)


# ── a file → sections ────────────────────────────────────────────────────

_FENCE = re.compile(r"^\s*(```|~~~)")


def sections(raw: str, fmt: str) -> list[tuple[str, str]]:
    """`(heading, body)` for each piece of a file worth one note.

    A frontmatter file (Claude's auto-memory) is one fact, one note. An
    instruction file is several standing rules, so it splits at `##` — or
    at `#` when it uses only top-level headings — and the text before the
    first split rides under the document's own title. Headings inside code
    fences are text, not structure."""
    meta, body = parse_frontmatter(raw)
    if fmt == "frontmatter-markdown":
        title = str((meta or {}).get("name") or "").strip()
        text = body.strip() or str((meta or {}).get("description") or "")
        return [(title, text.strip())] if text.strip() else []

    lines = body.splitlines()
    heads: list[tuple[int, int, str]] = []       # (line no, level, text)
    fenced = False
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        m = None if fenced else re.match(r"^(#{1,2})\s+(.+?)\s*#*\s*$", line)
        if m:
            heads.append((i, len(m.group(1)), m.group(2).strip()))
    level = 2 if any(h[1] == 2 for h in heads) else (
        1 if sum(1 for h in heads if h[1] == 1) > 1 else 0)
    doc_title = next((t for _, lv, t in heads if lv == 1), "")
    if level == 0:
        text = "\n".join(l for i, l in enumerate(lines)
                         if not (heads and i == heads[0][0])).strip()
        return [(doc_title, text)] if len(text) >= _MIN_SECTION_CHARS else []

    cuts = [(i, t) for i, lv, t in heads if lv == level]
    out: list[tuple[str, str]] = []
    pre = "\n".join(l for i, l in enumerate(lines[:cuts[0][0]])
                    if not any(h[0] == i and h[1] < level for h in heads))
    if len(pre.strip()) >= _MIN_SECTION_CHARS:
        out.append((doc_title, pre.strip()))
    for n, (start, title) in enumerate(cuts):
        end = cuts[n + 1][0] if n + 1 < len(cuts) else len(lines)
        text = "\n".join(lines[start + 1:end]).strip()
        if len(text) >= _MIN_SECTION_CHARS:
            out.append((title, text))
    return out


def section_key(heading: str, text: str) -> str:
    return hashlib.sha256(f"{heading}\0{text}".encode()).hexdigest()[:24]


# ── the stage ────────────────────────────────────────────────────────────

def _read(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:     # read-only, always
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return None


def job(ctx: Any, **kw: Any) -> Iterator[tuple]:
    """The dreamer stage, isolated: a fault reading another CLI's files is
    this stage's report, never a failed pass — a failed pass holds back the
    log offsets, and a vendor directory must not be able to stall vori's
    own memory."""
    try:
        yield from _job(ctx, **kw)
    except Exception as e:      # noqa: BLE001
        yield ("cli_report", {"error": f"{e.__class__.__name__}: {e}"})


def _job(ctx: Any, *, homes: dict[str, str] | None = None,
         platform: Callable[[], str] | None = None,
         limit: int = MAX_CANDIDATES_PER_PASS) -> Iterator[tuple]:
    """The stage proper. Yields `("cli_candidate", note, on_result)` per
    new or changed section, then one `("cli_report", dict)`.

    `on_result(verdict, note_path)` is the runner's call-back once the
    candidate has been proposed; only then is the section recorded as
    seen, so a pass that stops early re-offers what it did not finish."""
    report: dict[str, Any] = {"files": 0, "changed": 0, "candidates": 0,
                              "verdicts": {}, "refused": [], "blocked": [],
                              "deferred": 0}
    cfg = config(ctx.vault)
    if not cfg.allow:
        yield ("cli_report", {**report, "skipped": "nothing allow-listed"})
        return
    engine = (platform or _platform)()
    if engine not in cfg.providers:
        yield ("cli_report", {**report, "skipped":
                              f"{engine} is not in memory.cli_sources.providers"})
        return

    files, refused = resolve(cfg, homes if homes is not None else _homes())
    report["refused"] = refused
    report["files"] = len(files)
    ledger = load_ledger()
    known = ledger.setdefault("files", {})
    taken = {rel for rel, _ in ctx.index.list(kind="memory")}
    stamp = utcnow()

    for sf in files:
        stat = _stat(sf.path)
        prior = known.get(sf.path)
        if _unchanged(prior, stat):
            continue
        if report["candidates"] >= limit:
            report["deferred"] += 1
            continue
        raw = _read(sf.path)
        if raw is None or stat is None:
            continue
        sha = hashlib.sha256(raw.encode()).hexdigest()
        if prior and prior.get("sha256") == sha:
            prior.update(size=stat[0], mtime_ns=stat[1])
            save_ledger(ledger)
            continue
        report["changed"] += 1
        blocked = _blocked(sf.path, raw, len(raw.encode()))
        entry = {"engine": sf.engine, "size": stat[0], "mtime_ns": stat[1],
                 "sha256": sha, "sections": dict((prior or {}).get("sections") or {})}
        if blocked:
            report["blocked"].append({"path": sf.path, "reason": blocked})
            known[sf.path] = {**entry, "blocked": blocked}
            save_ledger(ledger)
            continue

        meta, _ = parse_frontmatter(raw)
        pending = []
        for heading, text in sections(raw, sf.source.format):
            key = section_key(heading, text)
            if key in entry["sections"]:
                continue
            note = _note(sf, meta, heading, text, sha, stamp, taken)
            if note is not None:
                pending.append((key, note))
        if not pending:
            known[sf.path] = entry
            save_ledger(ledger)
            continue

        remaining = [len(pending)]

        def done(key: str, note: notes.Note, verdict: str, rel: str,
                 sf: SourceFile = sf, entry: dict = entry,
                 remaining: list = remaining) -> None:
            entry["sections"][key] = {"title": note.meta.title,
                                      "verdict": verdict, "note": rel}
            report["verdicts"][verdict] = report["verdicts"].get(verdict, 0) + 1
            logs.append(LOG, {"at": utcnow(), "engine": sf.engine,
                              "path": sf.path, "sha256": entry["sha256"],
                              "section": key, "title": note.meta.title,
                              "verdict": verdict, "note": rel})
            remaining[0] -= 1
            if remaining[0] == 0:
                known[sf.path] = entry       # the file is now fully seen
            save_ledger(ledger)

        for key, note in pending:
            report["candidates"] += 1
            yield ("cli_candidate", note,
                   lambda verdict, rel, key=key, note=note, done=done:
                   done(key, note, verdict, rel))

    yield ("cli_report", report)


def _blocked(path: str, raw: str, size: int) -> str:
    from ...onboarding import scan
    return scan._blocked(path, raw, size)


def _note(sf: SourceFile, meta: Any, heading: str, text: str, sha: str,
          stamp: str, taken: set[str]) -> notes.Note | None:
    """A candidate note seated where the onboarding importer would seat
    the same file (`scan.placement`), carrying where it came from."""
    from ...onboarding import scan
    from .jobs import _personal_gate
    rel = os.path.relpath(sf.path, sf.base).replace(os.sep, "/")
    item = scan.Item(
        id="", cli=sf.engine, scope=sf.source.scope, kind=sf.source.kind,
        path=sf.path, rel=rel, title=heading or os.path.basename(sf.path),
        bytes=0, sha256=sha,
        project_hint=(scan._memory_project_hint(sf.path)
                      if sf.source.kind == "memory" else
                      sf.base if sf.source.scope == "project" else ""),
        frontmatter=(scan.memory_frontmatter(meta)
                     if sf.source.kind == "memory" and isinstance(meta, dict)
                     else {}))
    if sf.source.kind == "memory":
        item.title = scan._title(sf.path, text, item.frontmatter)
    place = scan.placement(item)
    title = place.title
    if sf.source.kind != "memory" and heading:
        title = f"{place.title} — {heading}"
    title = scan.unique_title(title, place.scope, taken)
    if not _personal_gate({"scope": place.scope, "title": title, "body": text}):
        return None
    tags = ["cli-sync" if t == "imported" else t for t in place.tags]
    note = notes.new_note(scope=place.scope, kind=place.kind, title=title,
                          body=text, actor="dreamer",
                          ref=f"cli-sync:{sf.engine}", tags=tags, now=stamp)
    note.meta.source.tool = sf.engine
    note.meta.source.path = sf.path
    note.meta.source.sha256 = sha
    note.meta.source.imported_at = stamp
    taken.add(note.path)
    return note


def pending(vault: Any, *, homes: dict[str, str] | None = None,
            platform: Callable[[], str] | None = None) -> str:
    """Why a pass has CLI-store material to read, or "" — `stat` only, for
    the boot catch-up question (`scope.pending`)."""
    try:
        cfg = config(vault)
        if not cfg.allow or (platform or _platform)() not in cfg.providers:
            return ""
        files, _ = resolve(cfg, homes if homes is not None else _homes())
        known = load_ledger().get("files") or {}
        for sf in files:
            if not _unchanged(known.get(sf.path), _stat(sf.path)):
                return f"{sf.engine} file changed: {os.path.basename(sf.path)}"
    except Exception:       # noqa: BLE001 — a question, never a failure
        return ""
    return ""
