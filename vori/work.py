"""The Work section: products and projects.

One store, one set of verbs, two doors. The store is vori's own vault
(never `~/my-vault`), scoped `products/<slug>/` and
`projects/<slug>/` as siblings (O6) — the product link is a field on the
project note and the nesting is computed here. Every change is one vault
commit through the storage writer, so there is exactly one way to change
a project (D9); voice (taskctl) and the screen (acts) call the identical
methods on this class and produce identical bytes (O5).

What lives where:

- `products/<slug>/product.md` — the CONSTITUTION (D6, D13): user-owned,
  the dreamer never overwrites it. Frontmatter carries name, slug,
  description and the artifact list (kind + identity, never a path, D8);
  the body holds the build-and-test and guidelines prose.
- `projects/<slug>/project.md` — thin (D7): name, slug, product, status,
  one problem paragraph. Nothing else grows here.
- `projects/<slug>/{research,requirements,design,tasks}.md` — the stage
  files ARE the state (D3). "Where are we" is computed from which exist
  and which boxes are ticked; no stored stage field. The note's status is
  the user's outcome/shelf decision, independent of stage progress.
- `~/.vori/local.json` — machine-local (D8, D10): the artifact → path map,
  the active project, and every artifact's last verification result. Both
  artifact maps are keyed `product_slug/identity` (R1, `_akey`), never by
  the bare identity: an identity is unique only within one product, so a
  bare key silently merged two products' answers about two different
  things.
  Outside the vault because "where it lives on this machine", "what I'm
  doing here" and "could I reach this from here, just now" are not vault
  facts — and because a note whose bytes changed every time a network
  check ran would turn the vault history into check noise. Existing
  product notes therefore load completely unchanged: an artifact with no
  stored result is PENDING, never failed, and no migration exists.

Verification itself is vori/verify.py — one verifier per kind, three
outcomes (verified / unreachable / missing) plus a neutral
not-verifiable. This module owns WHEN it runs: on add, on edit, on an
explicit retry, and on a dreamer pass. Never on a page load, never on a
poll.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import janitor
from . import streams as streams_mod
from . import tasks as tasks_mod
from . import verify as verify_mod
from .config import CFG
from .storage import paths as storage_paths
from .storage.schema import content_hash, parse_frontmatter, render_frontmatter
from .storage.writer import Conflict, WriteRefused

# The owned-work marker rides EVERY turn, so it must be cheap and bounded.
# Recomputing it reads the register directory and the task registry; 20s is
# short enough that a stream owned mid-conversation shows up in the next
# breath and long enough that a busy exchange is not re-listing 250 task
# files per turn.
# How long the project-line index may be served before it is rebuilt from
# disk; see Work._line_index.
_LINE_INDEX_MAX_AGE_S = 10.0
_OWNED_MARKER_TTL_S = 20.0
# Names before it collapses to "+N more". There is NO ceiling on how much
# can be owned, which is exactly why the marker needs one:
# the string is appended to every prompt.
_OWNED_MARKER_CAP = 8
# Under this, a stream reads as "moving" rather than "quiet Nd" — anything
# touched, committed to, or with a lane writing inside the last hour.
_OWNED_MOVING_S = 3600.0

STAGES = ("research", "requirements", "design", "tasks")
PROJECT_STATUSES = ("active", "complete", "cancelled", "archived")
KINDS = ("repo", "package", "doc", "pipeline", "dashboard", "test-suite", "custom")
#: every kind is a promise about what the dreamer can do with it (D6);
#: dashboards and test suites are context-only until it learns to read them
KIND_PROMISE = {
    "repo": "watched", "package": "named, watched for releases",
    "doc": "fetched and diffed on change", "pipeline": "status readable",
    "dashboard": "context only, for now", "test-suite": "context only, for now",
    "custom": "context only — anything else",
}

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def slugify(name: str, *, max_len: int = 60) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:max_len].rstrip("-")
    return s or "item"


def product_path(slug: str) -> str:
    return f"products/{slug}/product.md"


def project_path(slug: str) -> str:
    return f"projects/{slug}/project.md"


def stage_path(slug: str, stage: str) -> str:
    return f"projects/{slug}/{stage}.md"


# ── the notes, rendered deterministically (O5: same params → same bytes) ──

def render_product(*, name: str, slug: str, description: str = "",
                   artifacts: list[dict] | None = None,
                   build_test: str = "", guidelines: str = "") -> str:
    meta = {
        "name": name.strip(), "slug": slug, "description": description.strip(),
        "artifacts": [_artifact_stored(a) for a in (artifacts or [])],
    }
    body = (f"## Build and test\n\n{build_test.strip() or '_not written yet_'}\n\n"
            f"## Guidelines\n\n{guidelines.strip() or '_not written yet_'}\n")
    return render_frontmatter(meta, body)


def render_project(*, name: str, slug: str, product: str = "",
                   status: str = "active", problem: str = "",
                   repo: str = "") -> str:
    meta = {"name": name.strip(), "slug": slug, "product": product or "",
            "status": status}
    if repo.strip():
        meta["repo"] = repo.strip()
    body = (problem.strip() or "_problem statement not written yet_") + "\n"
    return render_frontmatter(meta, body)


def _artifact_stored(a: dict) -> dict:
    """The frontmatter shape (D8): kind + identity, plus whichever of
    name / url / description / custom_type are set. These are presentation
    only — nothing matches or resolves against them — so a blank one is
    simply left out, and an artifact written before they existed
    round-trips unchanged."""
    out = {"kind": str(a["kind"]), "identity": str(a["identity"])}
    for f in ("name", "url", "description", "custom_type"):
        v = str(a.get(f) or "").strip()
        if v:
            out[f] = v
    return out


def _check_custom_type(kind: str, custom_type: str) -> str:
    """A product-scoped kind the screen invents (D6 does not cover it —
    there is no taxonomy for it, only a name): the card the screen shows
    for it is keyed on this, so it can't be blank."""
    if kind == "custom" and not custom_type.strip():
        return "a custom kind needs a name"
    return ""


def _derive_browse_url(identity: str) -> str:
    """A best-effort https browse URL for a repo identity, only for the
    shapes `_normalize_remote` already parses with confidence
    (`git@host:org/repo.git`, `ssh://host/org/repo`, `https://host/org/repo`)
    — anything else stays linkless rather than guessed."""
    u = re.sub(r"\.git/?$", "", identity.strip())
    if not u:
        return ""
    m = re.match(r"^[\w.-]+@([\w.-]+):(.+)$", u)
    if m:
        return f"https://{m.group(1)}/{m.group(2).strip('/')}"
    m = re.match(r"^(?:https?|ssh)://(?:[^@/]+@)?([\w.-]+)/(.+)$", u)
    if m:
        return f"https://{m.group(1)}/{m.group(2).strip('/')}"
    return ""


def _normalize_remote(url: str) -> str:
    """`git@host:org/repo.git`, `ssh://git@host/org/repo`, `https://host/org/repo`
    → `host/org/repo` — one shape, so a remote matches however it was cloned."""
    u = url.strip()
    if not u:
        return ""
    u = re.sub(r"\.git/?$", "", u)
    m = re.match(r"^[\w.-]+@([\w.-]+):(.+)$", u)
    if m:
        return f"{m.group(1)}/{m.group(2)}".lower().strip("/")
    m = re.match(r"^\w+://(?:[^@/]+@)?([^/]+)/(.+)$", u)
    if m:
        return f"{m.group(1)}/{m.group(2)}".lower().strip("/")
    return u.lower().strip("/")


def _remotes_of(repo: Path) -> list[str]:
    """Remote URLs from `.git/config` — no subprocess, no network."""
    cfg = repo / ".git" / "config"
    try:
        text = cfg.read_text(encoding="utf-8")
    except OSError:
        return []
    return [m.group(1).strip() for m in re.finditer(r"^\s*url\s*=\s*(.+)$", text, re.M)]


_CHECKBOX_RE = re.compile(r"^\s*[-*]\s+\[( |x|X)\]\s+(.+?)\s*$")
_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
# The line-id format decision (task-core-design.md): a trailing Obsidian
# block reference, e.g. "- [ ] some task ^9f2c1a4b7e01" — the vault's own
# idiom, greppable, renders as a small anchor in Obsidian, survives a
# reword of the prose ahead of it.
_LINE_ID_RE = re.compile(r"\s\^([0-9a-f]{12})$")
# How many open lines a creation-door refusal lists before it summarises
# the rest (`Work._bind_refusal`) — enough to pick from, short enough to
# read in a terminal or a toast.
_BIND_LIST_MAX = 8


def _split_line_id(text: str) -> tuple[str, str]:
    """A checkbox line's prose and its trailing `^id`, tolerant of neither
    being there: a line with no id is unstamped, not malformed, and comes
    back as (text, '')."""
    m = _LINE_ID_RE.search(text)
    if not m:
        return text, ""
    return text[: m.start()].rstrip(), m.group(1)


def _mint_line_id() -> str:
    """One minting site for a checkbox line's id (decision 0035): every
    stamping path goes through here, so there is exactly one place the
    format is decided."""
    return uuid.uuid4().hex[:12]


def _stamp_line_ids(text: str) -> tuple[str, int]:
    """Mint a fresh `task_line_id` for every checkbox line that doesn't
    already carry one, written into the file as the trailing block
    reference. Idempotent — a line already carrying `^id` is left exactly
    as it is, never re-minted, which is what makes running this twice a
    no-op."""
    lines = text.splitlines()
    stamped = 0
    for i, line in enumerate(lines):
        m = _CHECKBOX_RE.match(line)
        if not m:
            continue
        _prose, existing = _split_line_id(m.group(2))
        if existing:
            continue
        new_id = _mint_line_id()
        lines[i] = f"{line.rstrip()} ^{new_id}"
        stamped += 1
    if stamped == 0:
        return text, 0
    out = "\n".join(lines)
    if text.endswith("\n"):
        out += "\n"
    return out, stamped


def _summary(problem: str, limit: int = 140) -> str:
    """The project card's one line: the first non-empty, non-heading line of
    the brief, markdown stripped, cut at `limit` characters ('' for an empty
    brief — the card says "No brief yet" itself)."""
    for raw in (problem or "").splitlines():
        line = raw.strip()
        if line == "_problem statement not written yet_":
            continue        # render_project's placeholder is an empty brief
        if not line or line.startswith("#") or re.fullmatch(r"[-*_=\s]{3,}", line):
            continue
        line = re.sub(r"^(?:>\s*|[-*+]\s+|\d+[.)]\s+|\[[ xX]\]\s+)+", "", line)
        line = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"\[\[([^\]|]*\|)?([^\]]*)\]\]", r"\2", line)
        line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"(\*\*|__|\*|_|`|~~)", "", line)
        line = re.sub(r"\s+", " ", line).strip()
        if not line:
            continue
        if len(line) > limit:
            line = line[:limit - 1].rstrip() + "…"
        return line
    return ""


#: What `stage_create` writes. Deliberately thin: a heading to type under.
#: `tasks` carries no checkbox, so the task list reads "no checkboxes yet";
#: `design` gets its Assumptions section from `section_write` (D12).
STAGE_TEMPLATES: dict[str, str] = {
    "research": "## Findings\n\n- \n",
    "requirements": "## Requirements\n\n- \n",
    "design": "## Design\n\n",
    "tasks": "## Tasks\n\n",
}


# A dependency is only ever "stated": a phrase on the task's own lines, never
# inferred. Matches `depends on T4`, `Dependencies: …`, `blocked by …`,
# `after T4 merges`, `requires …`, `needs …` up to the end of the sentence.
_DEPENDENCY_RE = re.compile(
    r"\b(?:depends?\s+on|dependenc(?:y|ies)\s*[:\-]|blocked\s+(?:by|on)|"
    r"waits?\s+(?:for|on)|after|requires?|needs?)\b[:\s]*([^.;\n]+)", re.I)


def _stated_dependencies(row_text: str) -> list[str]:
    """The dependency phrases written on one task row (its checkbox line and
    the indented notes under it), in order, markdown stripped. [] when none
    is stated — the caller says "none stated", never guesses one."""
    out: list[str] = []
    for line in row_text.splitlines():
        cm = _CHECKBOX_RE.match(line)
        prose = _split_line_id(cm.group(2))[0] if cm else line
        for m in _DEPENDENCY_RE.finditer(prose):
            phrase = re.sub(r"(\*\*|__|`)", "", m.group(0)).strip(" :-\t")
            phrase = re.sub(r"\s+", " ", phrase)
            if phrase and phrase not in out:
                out.append(phrase[:160])
    return out


def _accepted_marker(meta: dict) -> list[str] | None:
    """The project note's `accepted_stages`, or None when the key is absent
    (a legacy project, read by the old rule). Unknown names are dropped."""
    if "accepted_stages" not in meta:
        return None
    raw = meta.get("accepted_stages")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if str(x) in STAGES]


def _checkbox_lines(text: str) -> list[tuple[str, bool]]:
    out = []
    for line in text.splitlines():
        m = _CHECKBOX_RE.match(line)
        if m:
            title, _line_id = _split_line_id(m.group(2))
            out.append((title, m.group(1).lower() == "x"))
    return out


def _task_rows(text: str) -> list[dict]:
    """`tasks.md`'s checkbox lines as rows for the redesigned list (design
    §6): each row's nearest preceding `##` heading ('' when the file has
    none, `memory/tasks.md`'s shape), and its line range — the checkbox
    line itself plus whatever indented body follows it, up to the next
    checkbox line, the next heading, or eof (`mobile-view/tasks.md`'s
    shape, a bold title line wrapping onto the next physical line, then a
    prose body). `board` is filled in by the caller, which alone knows the
    board."""
    lines = text.splitlines()
    breaks = [i for i, line in enumerate(lines)
              if _HEADING_RE.match(line) or _CHECKBOX_RE.match(line)]
    rows: list[dict] = []
    heading = ""
    n = 0
    for i, line in enumerate(lines):
        hm = _HEADING_RE.match(line)
        if hm:
            heading = hm.group(1).strip()
            continue
        m = _CHECKBOX_RE.match(line)
        if not m:
            continue
        n += 1
        title, line_id = _split_line_id(m.group(2))
        nxt = next((b for b in breaks if b > i), None)
        line_to = nxt if nxt is not None else len(lines)
        rows.append({
            "n": n, "title": title, "task_line_id": line_id,
            "done": m.group(1).lower() == "x",
            "heading": heading, "line_from": i + 1, "line_to": line_to,
        })
    return rows


def _section(text: str, heading: str) -> str:
    """The body of `## <heading>` up to the next heading, '' if absent."""
    m = re.search(rf"^##\s+{re.escape(heading)}\s*$", text, re.M | re.I)
    if not m:
        return ""
    rest = text[m.end():]
    n = re.search(r"^##\s+", rest, re.M)
    return rest[: n.start()] if n else rest


def _ago(ts: float) -> str:
    s = max(0, int(time.time() - ts))
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


# ── the session's live Work, for callers that cannot be handed one ────────
#
# The worker pool is built at session start (`session.py:1311`), a hundred
# lines BEFORE the vault boots and `Work` exists, and a spawn that inlines an
# agent's products (Extensions AG-21) needs to read them at spawn time, not
# at pool-construction time. Same shape `vori/state/runtime.get()` already
# uses for the same reason: one setter, called once by whoever booted it,
# and `None` until then rather than a second `Work` built behind the first.

_current: "Work | None" = None


def set_current(w: "Work | None") -> None:
    global _current
    _current = w


def current() -> "Work | None":
    return _current


class Work:
    def __init__(self, *, vault, writer, index, local_path: Path | None = None,
                 scan_roots: list[str] | None = None,
                 board_open: Callable[[str], int] | None = None,
                 board_status: Callable[[str, str, str], str] | None = None,
                 board_remove: Callable[[str], tuple[bool, str]] | None = None,
                 on_change: Callable[[], None] | None = None,
                 on_attention: Callable[[], None] | None = None,
                 probe: "verify_mod.Probe | None" = None) -> None:
        self.vault = vault
        self.writer = writer
        self.index = index
        self.local_path = local_path or storage_paths.local_json()
        self.scan_roots = scan_roots or []
        #: how many open board tasks carry a project (the board is how the
        #: tasks run; the file is truth — both are shown)
        self.board_open = board_open or (lambda slug: 0)
        #: a task row's board status, given the row's project, its prose
        #: and its `task_line_id` (task-core-design.md step 6). The id is
        #: what the resolver binds on; the title rides along only as the
        #: fallback for a pre-backfill line that never got one. '' when no
        #: board card matches — and '' is also what an id that resolves to
        #: nothing returns, per decision 0035
        self.board_status = board_status or (lambda slug, title, task_line_id: "")
        #: remove the QUEUED board card bound to a line id — the same pool
        #: call the board's own Delete uses. Refuses a live card. (ok, why)
        self.board_remove = board_remove or (lambda task_line_id: (True, ""))
        self.on_change = on_change
        #: the owned-work marker, and when it was computed (see
        #: `owned_marker`). Process memory, not state: it is a cache of a
        #: read, and the files are the truth.
        self._owned_marker = ""
        self._owned_marker_at = 0.0
        #: fired when what Work puts in the ATTENTION slice changed — a
        #: separate hook from on_change because the two slices have
        #: different owners and a verification result usually moves only one
        self.on_attention = on_attention
        #: the one way out to the network; tests hand in a fake
        self.probe = probe
        #: local.json is read-modify-written from verification threads too
        self._local_lock = threading.RLock()
        #: identities with a check in flight — runtime only, never stored,
        #: so "checking…" can be told apart from "never checked"
        self._checking: set[str] = set()
        self._attention_cache: list[dict] | None = None
        #: task_line_id -> project slug, every project's tasks.md inverted
        #: in one walk. `dupes` is the broken-invariant set: one id found
        #: in two projects' files resolves to NEITHER (unified-state §2.2).
        #: Shape {"at": float, "by_id": {...}, "dupes": {...}}.
        self._line_idx: dict | None = None

    # ── machine-local state (D8, D10) ─────────────────────────────────

    def _local(self) -> dict:
        try:
            with open(self.local_path, encoding="utf-8") as f:
                d = json.load(f)
                return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_local(self, d: dict) -> None:
        from .state.disk import write_json_atomic
        os.makedirs(os.path.dirname(self.local_path), exist_ok=True)
        write_json_atomic(str(self.local_path), d)

    @staticmethod
    def _akey(product: str, identity: str) -> str:
        """R1: the one place the artifact key shape is written down.

        `artifact_paths` and `artifact_checks` are keyed by
        `product_slug/identity`, never by the bare identity — an identity
        is unique only WITHIN a product (`artifact_add` refuses a
        duplicate there), so a bare key silently merges two products'
        answers about two different things. Every read and every write of
        either map goes through here."""
        return f"{product}/{identity}"

    @staticmethod
    def _project_repo_key(slug: str, identity: str) -> str:
        """D2: a productless project's own repo link lives in the same
        `artifact_paths` map under `projects/<slug>/<identity>` — a prefix
        no product slug can collide with, since the product namespace is
        `<slug>/<identity>` and the two never share a first segment with
        `projects` unless a product is literally named that."""
        return f"projects/{slug}/{identity}"

    def project_repo_path(self, slug: str) -> str:
        """The local path this project's own `repo:` identity is mapped to
        on this machine, or ''. Reads the map only; never guesses."""
        got = self._read(project_path(slug))
        if got is None:
            return ""
        identity = str(got[0].get("repo") or "")
        if not identity:
            return ""
        return self.artifact_paths().get(
            self._project_repo_key(slug, identity), "")

    def map_project_repo(self, slug: str, identity: str, path: str) -> None:
        """Record (or, with an empty path, clear) the local path for a
        project's own repo identity."""
        key = self._project_repo_key(slug, identity)
        with self._local_lock:
            d = self._local()
            m = dict(d.get("artifact_paths") or {})
            if path:
                m[key] = os.path.expanduser(path)
            else:
                m.pop(key, None)
            d["artifact_paths"] = m
            self._save_local(d)

    def artifact_paths(self) -> dict[str, str]:
        """Composite-keyed (`_akey`) — `product_slug/identity` → local path."""
        return dict(self._local().get("artifact_paths") or {})

    def map_artifact(self, product: str, identity: str, path: str) -> None:
        key = self._akey(product, identity)
        with self._local_lock:
            d = self._local()
            m = dict(d.get("artifact_paths") or {})
            if path:
                m[key] = os.path.expanduser(path)
            else:
                m.pop(key, None)
            d["artifact_paths"] = m
            self._save_local(d)

    def match_remotes(self, identity: str) -> str:
        """The local path whose git remote matches `identity`, or ''. Scans
        the configured roots one level deep — bounded, no network."""
        want = _normalize_remote(identity)
        if not want:
            return ""
        seen: set[str] = set()
        for root in self.scan_roots:
            root_p = Path(os.path.expanduser(root))
            candidates = [root_p]
            try:
                candidates += [p for p in root_p.iterdir() if p.is_dir()]
            except OSError:
                pass
            for repo in candidates:
                key = str(repo)
                if key in seen or not (repo / ".git").exists():
                    continue
                seen.add(key)
                if any(_normalize_remote(u) == want for u in _remotes_of(repo)):
                    return str(repo)
        return ""

    # ── verification: machine-local, asynchronous, three outcomes ─────
    #
    # Results live beside the path map, for the same reason: reachability
    # from THIS machine at THIS moment is not a fact about the product,
    # and a vault commit per network check would be intolerable noise.
    # Nothing here ever blocks a verb — a verb records the intent and
    # returns; the check lands later and pushes the slice.

    def verifications(self) -> dict[str, dict]:
        """Composite-keyed (`_akey`) — `product_slug/identity` → check record."""
        return dict(self._local().get("artifact_checks") or {})

    def _verification_of(self, product: str, identity: str, checks: dict) -> dict:
        """The payload shape. `pending` covers both "checking right now"
        (`checking` true) and "never checked" (`checked_at` 0) — the two
        read differently on screen, and neither is a failure. `flagged` is
        derived, never stored, so there is one source of truth for it."""
        key = self._akey(product, identity)
        rec = checks.get(key) or {}
        state = str(rec.get("state") or "pending")
        return {
            "state": state,
            "reason": str(rec.get("reason") or ""),
            "checked_at": float(rec.get("checked_at") or 0.0),
            "local": str(rec.get("local") or ""),
            "checking": key in self._checking,
            "flagged": self._is_flagged(rec),
        }

    @staticmethod
    def _is_flagged(rec: dict) -> bool:
        """The two rules that stop this crying wolf, in one place.
        TRANSITION: only something that was verified and is now missing is
        news. A thing that was never reachable in the first place going
        missing tells the user nothing they didn't already see on the row.
        TWO STRIKES: `misses` counts CONSECUTIVE dreamer runs that came
        back missing. One run is not enough — a single blip must never
        become a notification, because after three false alarms the user stops
        reading the panel and then the real one is invisible too.
        """
        return (str(rec.get("state") or "") == "missing"
                and bool(rec.get("ever_verified"))
                and int(rec.get("misses") or 0) >= max(1, CFG.VERIFY_STRIKES))

    def _record_check(self, product: str, identity: str, result, *,
                      dreamer: bool) -> str:
        key = self._akey(product, identity)
        with self._local_lock:
            d = self._local()
            checks = dict(d.get("artifact_checks") or {})
            prev = checks.get(key) or {}
            was = int(prev.get("misses") or 0)
            if result.state == "verified":
                misses = 0                  # back from the dead: streak over
            elif dreamer:
                # any non-missing answer breaks the streak. `unreachable`
                # explicitly is NOT a failure of the artifact, so it must
                # not carry a failure streak across a gap either — that
                # would let one blip either side of a real check produce a
                # flag from a single missing result.
                misses = was + 1 if result.state == "missing" else 0
            else:
                misses = was                # add / edit / retry never strike
            rec = {
                "state": result.state, "reason": result.reason,
                "checked_at": time.time(), "misses": misses,
                "ever_verified": bool(prev.get("ever_verified"))
                or result.state == "verified",
            }
            if result.local:
                rec["local"] = result.local
            checks[key] = rec
            d["artifact_checks"] = checks
            self._save_local(d)
        self._attention_cache = None
        return result.state

    def _pend_check(self, product: str, identity: str, *,
                    keep_streak: bool = False) -> None:
        """Back to pending — an edit can change what the artifact points
        at, so the old answer is no longer about the same thing. History
        (`ever_verified`) survives, because "this was real once" stays
        true and is what the transition rule is made of; the strike count
        does not, because a fresh claim deserves a fresh streak.

        `keep_streak` is the RETRY case: clicking "check again" on a
        genuinely dead repo must not silence its flag for two more dreamer
        runs. A retry that finds it again clears the streak the honest
        way — by coming back verified.
        """
        key = self._akey(product, identity)
        with self._local_lock:
            d = self._local()
            checks = dict(d.get("artifact_checks") or {})
            prev = checks.get(key) or {}
            checks[key] = {"state": "pending", "reason": "",
                           "checked_at": 0.0,
                           "misses": int(prev.get("misses") or 0) if keep_streak else 0,
                           "ever_verified": bool(prev.get("ever_verified"))}
            d["artifact_checks"] = checks
            self._save_local(d)
        self._attention_cache = None

    def _drop_check(self, product: str, identity: str) -> None:
        """A renamed or deleted artifact keeps no history: a new identity
        is a new claim about a different thing. Scoped to ONE product —
        the same identity under another product is a different claim and
        is left exactly as it was."""
        key = self._akey(product, identity)
        with self._local_lock:
            d = self._local()
            checks = dict(d.get("artifact_checks") or {})
            if key not in checks:
                return
            checks.pop(key)
            d["artifact_checks"] = checks
            self._save_local(d)
        self._attention_cache = None

    def migrate_identity_keys_to_composite(self) -> dict[str, int]:
        """R1, part 1: bare-`identity` keys in `artifact_paths` and
        `artifact_checks` become product-scoped, composite keys
        (`f"{product_slug}/{identity}"`) — a bare identity is a collision
        waiting for the day two products legitimately share one. Matched
        against every product note's own artifact list, the same
        scan-by-product-note `attention_items` does per product (below).

        A key matching exactly one product moves to that one composite key.
        A key matching more than one product's artifacts is COPIED to every
        matching composite key — a shared identity is real, not a bug to
        dedupe away. A key matching no product is dropped: nothing points
        to it any more, so there is nothing to carry forward under a new
        name.

        RUNS EXACTLY ONCE, and the marker is the only thing that can tell.
        After this has run every key is `slug/identity`, and an identity is
        routinely a URL or an SSH remote — both full of slashes — so there
        is no honest way to look at a key and decide whether it has already
        been converted. A second unguarded pass would find no key matching
        any product's bare identity and drop the entire map. So the pass
        stamps `artifact_key_scheme` on `local.json` and refuses to run
        again, and it keeps the pre-migration maps under
        `artifact_keys_pre_migration` — the rewrite is irreversible by
        design, and one snapshot is what makes a mistake recoverable by
        hand instead of not at all.

        Returns the per-map key counts AFTER the pass, or `{}` when it was
        already done and nothing was touched.
        """
        with self._local_lock:
            if str(self._local().get("artifact_key_scheme") or ""):
                return {}

        identity_slugs: dict[str, list[str]] = {}
        for slug in self._slugs("products"):
            got = self._read(product_path(slug))
            if got is None:
                continue
            meta, _body = got
            for a in meta.get("artifacts") or []:
                if not isinstance(a, dict):
                    continue
                identity = str(a.get("identity") or "")
                if identity:
                    identity_slugs.setdefault(identity, []).append(slug)

        with self._local_lock:
            d = self._local()
            if str(d.get("artifact_key_scheme") or ""):
                return {}
            counts: dict[str, int] = {}
            backup: dict[str, dict] = {}
            for field in ("artifact_paths", "artifact_checks"):
                old = dict(d.get(field) or {})
                backup[field] = old
                new: dict = {}
                for identity, value in old.items():
                    if identity.startswith("projects/"):
                        # D2: a project's own repo key is already composite
                        new[identity] = value
                        continue
                    for slug in identity_slugs.get(identity, []):
                        new[self._akey(slug, identity)] = (
                            dict(value) if isinstance(value, dict) else value)
                d[field] = new
                counts[field] = len(new)
            d["artifact_keys_pre_migration"] = {**backup, "at": time.time()}
            d["artifact_key_scheme"] = "product/identity"
            self._save_local(d)
        self._attention_cache = None
        return counts

    def _schedule_checks(self, items: list[dict]) -> None:
        """Fire and forget: the verb returns now, the answers land later
        and push the slice as each one arrives.

        Every item MUST carry `product` as well as `identity` — the answer
        is filed under the composite key, and `_checking` (which is what
        makes a row read "checking…") is keyed the same way. `a["product"]`
        is deliberately not a `.get`: an item that arrived without one is a
        caller bug, and it is worth a traceback in a test rather than a
        check that quietly lands on the wrong row."""
        items = [a for a in items if a.get("identity")]
        if not items or not CFG.VERIFY:
            return
        for a in items:
            self._checking.add(self._akey(str(a["product"]), str(a["identity"])))
        threading.Thread(target=self._run_checks, args=(items, False),
                         name="verify", daemon=True).start()

    def _run_checks(self, items: list[dict], dreamer: bool) -> list[str]:
        probe = self.probe or verify_mod.Probe()
        try:
            if len(items) == 1:
                states = [self._check_one(items[0], probe, dreamer)]
            else:
                width = max(1, min(int(CFG.VERIFY_CONCURRENCY), len(items)))
                with ThreadPoolExecutor(max_workers=width) as pool:
                    states = list(pool.map(
                        lambda a: self._check_one(a, probe, dreamer), items))
        finally:
            for a in items:
                self._checking.discard(
                    self._akey(str(a["product"]), str(a["identity"])))
        self._changed()
        self._attention_changed()
        return states

    def _check_one(self, a: dict, probe, dreamer: bool) -> str:
        identity = str(a["identity"])
        product = str(a["product"])
        a = dict(a)
        if a.get("kind") == "repo" and not a.get("path"):
            # a clone that appeared since the artifact was added — a local
            # scan, no network, and emphatically not a checkout: we look
            # for a copy, we never make one
            found = self.match_remotes(identity)
            if found:
                self.map_artifact(product, identity, found)
                a["path"] = found
        try:
            state = self._record_check(
                product, identity, verify_mod.verify(a, probe), dreamer=dreamer)
        finally:
            self._checking.discard(self._akey(product, identity))
        self._changed()             # each answer pushes as it lands
        return state

    def reverify(self, *, dreamer: bool = True) -> dict:
        """Re-check every artifact of every product — the dreamer's chore.
        Runs on the dreamer's own thread, so it is synchronous here; the
        per-check timeout bounds the whole sweep. This is the ONLY thing
        that ages a verification, which is why nothing polls: opening a
        page must never fire network requests at the user's own repos.
        """
        items: list[dict] = []
        for p in self.products():
            for a in p["artifacts"]:
                # something already being checked (an add a second ago) is
                # fresher than anything this sweep could learn, and racing
                # it would risk counting one failure as two. Per product,
                # not per identity: two products sharing an identity are
                # two separate claims and both get swept.
                if self._akey(p["slug"], a["identity"]) not in self._checking:
                    items.append(dict(a, product=p["slug"]))
        if not items or not CFG.VERIFY:
            return {"checked": 0, "verified": 0, "unreachable": 0,
                    "missing": 0, "not-verifiable": 0, "flagged": 0}
        states = self._run_checks(items, dreamer)
        out = {"checked": len(states)}
        for s in ("verified", "unreachable", "missing", "not-verifiable", "pending"):
            out[s] = sum(1 for x in states if x == s)
        out["flagged"] = len(self.attention_items())
        return out

    def checks_in_flight(self) -> int:
        return len(self._checking)

    def verify_artifact(self, *, product: str, identity: str = "",
                        ) -> tuple[bool, str]:
        """The explicit retry. Never strikes and never flags — a check the user
        asked for is a question, not evidence of rot."""
        p = self.product(product)
        if p is None:
            return False, f"no product {product!r}"
        slug = p["slug"]
        rows = [dict(a, product=slug) for a in p["artifacts"]
                if not identity or a["identity"] == identity]
        if not rows:
            return False, f"{identity} is not an artifact of {product}"
        for a in rows:
            self._pend_check(slug, a["identity"], keep_streak=True)
        self._changed()
        self._schedule_checks(rows)
        return True, identity or product

    # ── what Work puts in the attention slice ─────────────────────────

    def attention_items(self) -> list[dict]:
        """ONLY artifacts that went missing after having been verified,
        confirmed across two consecutive dreamer runs.
        `unreachable` is never here, by design and not by omission: a
        network blip or an auth wall is not news and must not raise a
        flag. What reaches the user is specific — the product, the artifact,
        and what changed — because a generic warning is one they can only
        dismiss, and one they can only dismiss is one they will.
        """
        cached = self._attention_cache
        if cached is not None:
            return list(cached)
        checks = self.verifications()
        out: list[dict] = []
        for slug in self._slugs("products"):
            got = self._read(product_path(slug))
            if got is None:
                continue
            meta, _body = got
            pname = str(meta.get("name") or slug)
            for a in meta.get("artifacts") or []:
                if not isinstance(a, dict):
                    continue
                identity = str(a.get("identity") or "")
                rec = checks.get(self._akey(slug, identity)) or {}
                if not self._is_flagged(rec):
                    continue
                kind = str(a.get("kind") or "custom")
                label = str(a.get("name") or "") or identity
                out.append({
                    "text": f"{pname}: the {kind} “{label}” was verified before "
                            f"and is missing now — {rec.get('reason') or 'not there'}. "
                            f"Fix it or take it off the product note.",
                    "source": "work", "priority": "needs-you",
                    # additive: the attention items adapter names the action
                    # from these (vori/attention_live.py)
                    "product": pname, "artifact": label,
                    "reason": str(rec.get("reason") or "not there"),
                    "tag": f"work:{slug}:{identity}",
                    "ref": f"/work/products/{slug}",
                    "queued_at": float(rec.get("checked_at") or 0.0),
                    "expires_at": None,
                })
        self._attention_cache = out
        return list(out)

    def _attention_changed(self) -> None:
        self._attention_cache = None
        cb = self.on_attention
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def active(self) -> str:
        slug = str(self._local().get("active_project") or "")
        # Raw note edits and restored local state must not revive closed work.
        return slug if slug and not self.project_execution_refusal(slug) else ""

    def project_execution_refusal(self, slug: str) -> str:
        if not _SLUG_RE.fullmatch(slug or ""):
            return "invalid project id"
        got = self._read(project_path(slug))
        if got is None:
            return f"no project {slug!r}"
        status = str(got[0].get("status") or "active")
        return "" if status == "active" else f"project {slug} is {status} — reopen it before starting work"

    def set_active(self, name_or_slug: str) -> tuple[bool, str]:
        """D10: one per machine; resolved by slug, then by name; a question
        (returned as the reason) only when two names match."""
        wanted = (name_or_slug or "").strip()
        if not wanted:
            with self._local_lock:
                d = self._local()
                d["active_project"] = ""
                self._save_local(d)
            self._changed()
            return True, "no active project"
        slug = self.resolve_project(wanted)
        if slug is None:
            return False, f"no project called {wanted!r}"
        if slug == "":
            return False, f"more than one project matches {wanted!r} — which one?"
        refusal = self.project_execution_refusal(slug)
        if refusal:
            return False, refusal
        with self._local_lock:
            d = self._local()
            d["active_project"] = slug
            self._save_local(d)
        self._changed()
        return True, slug

    def active_stream(self) -> str:
        """The stream `own` most recently made current (session-continuity
        step 5b) — machine-local, same pen as `active_project`, no
        `resolve_project`-style validation since a stream may be loose."""
        return str(self._local().get("active_stream") or "")

    def set_active_stream(self, slug: str) -> None:
        with self._local_lock:
            d = self._local()
            d["active_stream"] = slug
            self._save_local(d)
        self._changed()

    def resolve_project(self, wanted: str) -> str | None:
        """slug on a match, None on none, '' on an ambiguous name."""
        rows = self.projects()
        w = wanted.strip().lower()
        for r in rows:
            if r["slug"] == w:
                return r["slug"]
        hits = [r for r in rows if w in r["name"].lower()]
        if len(hits) == 1:
            return hits[0]["slug"]
        if not hits:
            return None
        exact = [r for r in hits if r["name"].lower() == w]
        return exact[0]["slug"] if len(exact) == 1 else ""

    # ── reading ───────────────────────────────────────────────────────

    def _read(self, rel: str) -> tuple[dict, str] | None:
        try:
            return self.vault.read_frontmatter(rel)
        except (OSError, UnicodeDecodeError):
            return None

    def _mtime(self, rel: str) -> float:
        try:
            return os.path.getmtime(self.vault.path / rel)
        except OSError:
            return 0.0

    def _slugs(self, root: str) -> list[str]:
        try:
            return sorted(p.name for p in (self.vault.path / root).iterdir()
                          if p.is_dir() and (p / f"{root[:-1]}.md").exists())
        except OSError:
            return []

    def product(self, slug: str) -> dict | None:
        got = self._read(product_path(slug))
        if got is None:
            return None
        meta, body = got
        mapped = self.artifact_paths()
        checks = self.verifications()
        artifacts = []
        for a in meta.get("artifacts") or []:
            if not isinstance(a, dict):
                continue
            identity = str(a.get("identity", ""))
            kind = str(a.get("kind", "custom"))
            url = str(a.get("url") or "")
            if not url and kind == "repo":
                url = _derive_browse_url(identity)
            artifacts.append({
                "kind": kind, "identity": identity,
                "name": str(a.get("name") or ""), "url": url,
                "description": str(a.get("description") or ""),
                "custom_type": str(a.get("custom_type") or ""),
                "promise": KIND_PROMISE.get(kind, "context only"),
                "path": mapped.get(self._akey(slug, identity), ""),
                # computed from local.json, never from the note: an
                # artifact written before verification existed simply has
                # no record and reads as pending
                "verification": self._verification_of(slug, identity, checks),
            })
        projects = [p for p in self.projects() if p["product"] == slug]
        return {
            "slug": slug, "name": str(meta.get("name") or slug),
            "description": str(meta.get("description") or ""),
            "status": str(meta.get("status") or "active"),
            "artifacts": artifacts,
            "build_test": _section(body, "Build and test").strip(),
            "guidelines": _section(body, "Guidelines").strip(),
            "projects_open": sum(1 for p in projects if p["status"] == "active"),
            "projects": [p["slug"] for p in projects],
            "learned": self._learned(f"products/{slug}"),
            "extensions": self._extensions_for(slug),
            "updated_at": self._mtime(product_path(slug)),
        }

    def _extensions_for(self, slug: str) -> list[dict]:
        """The one thing Extensions owes Work (design decision 18): pure
        reads of the `products` field every area's items already carry —
        no second store, no schema change. Each area walks its own files
        fresh on every call, the same way its own screen does; nothing
        here is cached, so a rename or a delete on the Extensions side is
        never stale here.

        Kind order matches how the areas are introduced elsewhere
        (agents, skills, surfaces, workflows); within a kind, name order."""
        from .extensions.agents import list_agents
        from .extensions.skills import Skills
        from .extensions.surfaces import list_surfaces
        from .extensions.workflows import list_workflows

        sources = (
            ("agent", list_agents()),
            ("skill", Skills(vault=self.vault, writer=self.writer).rows()),
            ("surface", list_surfaces()),
            ("workflow", list_workflows()),
        )
        out: list[dict] = []
        for kind, rows in sources:
            named = [r for r in rows if slug in (r.get("products") or [])]
            named.sort(key=lambda r: str(r.get("name") or r.get("slug") or ""))
            for r in named:
                out.append({"kind": kind, "slug": str(r.get("slug") or ""),
                            "name": str(r.get("name") or r.get("slug") or "")})
        return out

    def products(self) -> list[dict]:
        out = []
        for slug in self._slugs("products"):
            p = self.product(slug)
            if p:
                out.append(p)
        return out

    def _learned(self, scope: str) -> dict:
        """D2: learned knowledge at this scope as COUNTS — a link into the
        memory tree, never the notes themselves."""
        counts = {"decisions": 0, "conventions": 0, "total": 0}
        try:
            for _rel, e in self.index.list(kind="memory", scope=scope):
                if str(e.get("status") or "active") != "active":
                    continue    # superseded/dead: not what is recorded NOW
                counts["total"] += 1
                k = str(e.get("note_kind", ""))
                if k == "decision":
                    counts["decisions"] += 1
                elif k == "convention":
                    counts["conventions"] += 1
        except Exception:
            pass
        return counts

    def learned(self, scope: str, limit: int = 20) -> list[dict]:
        """The decisions and conventions recorded at this scope, newest
        confirmed first, for the Work page's in-place list. Same index rows
        `_learned` counts, so the list and its count agree. `summary` is the
        first non-heading body line (same rule as the project card); the
        whole body is read on expand with `memory.note`. A scope that is not
        a product or project raises ValueError."""
        root, _, slug = (scope or "").partition("/")
        if root not in ("products", "projects") or not _SLUG_RE.fullmatch(slug or ""):
            raise ValueError(f"not a work scope: {scope!r}")
        rows: list[dict] = []
        for rel, e in self.index.list(kind="memory", scope=scope):
            kind = str(e.get("note_kind", ""))
            if kind not in ("decision", "convention"):
                continue
            if str(e.get("status") or "active") != "active":
                continue
            try:
                body = parse_frontmatter(self.vault.read(rel))[1]
            except (OSError, UnicodeDecodeError):
                body = ""
            rows.append({"id": str(e.get("id") or ""), "kind": kind,
                         "title": str(e.get("title") or ""),
                         "summary": _summary(body),
                         "confirmed_at": str(e.get("last_confirmed") or "")})
        rows.sort(key=lambda r: (r["confirmed_at"], r["id"]), reverse=True)
        return rows[:max(0, int(limit))]

    def stage_state(self, slug: str) -> dict:
        """D3: the four stage files as the state. A stage is `accepted`
        when the next one exists (accepting IS what begins the next,
        D11), `drafted` while it is the newest file, `not-started` when
        absent. Tasks: accepted once the board carries this project.

        A project that carries an `accepted_stages` list in its note
        (`stage_accept` writes it) is read from that list instead: stages
        are optional, so "the next file exists" can no longer mean
        accepted. A project without the key keeps the legacy rule, so old
        projects read exactly as before."""
        out: dict[str, dict] = {}
        exists = {s: self.vault.exists(stage_path(slug, s)) for s in STAGES}
        pgot = self._read(project_path(slug))
        marked = _accepted_marker(pgot[0]) if pgot else None
        for i, s in enumerate(STAGES):
            rel = stage_path(slug, s)
            if not exists[s]:
                out[s] = {"exists": False, "state": "not-started", "fact": "",
                          "updated_at": 0.0}
                continue
            got = self._read(rel)
            _meta, body = got if got else ({}, "")
            nxt = STAGES[i + 1] if i + 1 < len(STAGES) else None
            accepted = (s in marked) if marked is not None \
                else bool(nxt and exists[nxt])
            fact = ""
            if s == "research":
                bullets = len(re.findall(r"^\s*[-*]\s+", body, re.M))
                links = len(re.findall(r"https?://|\[\[", body))
                fact = f"{bullets} findings · {links} links"
            elif s == "requirements":
                n = len(re.findall(r"^\s*(?:[-*]|\d+\.)\s+", body, re.M))
                fact = f"{n} statements"
            elif s == "design":
                assumptions = [ln for ln in _section(body, "Assumptions").splitlines()
                               if re.match(r"^\s*(?:[-*]|\d+\.)\s+", ln)]
                challenged = sum(1 for ln in assumptions
                                 if "Δ" in ln or "challenged" in ln.lower())
                fact = f"assumptions: {len(assumptions)}"
                if challenged:
                    fact += f", {challenged} challenged Δ"
            elif s == "tasks":
                boxes = _checkbox_lines(body)
                done = sum(1 for _t, d in boxes if d)
                fact = f"tasks {done}/{len(boxes)}"
                accepted = (self.board_open(slug) > 0
                            or (bool(boxes) and done == len(boxes))
                            or (marked is not None and s in marked))
            state = "accepted" if accepted else "drafted"
            if s != "tasks" and not accepted:
                fact = (f"drafted {_ago(self._mtime(rel))}" + (f" · {fact}" if fact else ""))
            out[s] = {"exists": True, "state": state, "fact": fact,
                      "updated_at": self._mtime(rel)}
        return out

    def project(self, slug: str) -> dict | None:
        got = self._read(project_path(slug))
        if got is None:
            return None
        meta, body = got
        stages = self.stage_state(slug)
        # where are we: the newest stage that exists; "building" once the
        # tasks are accepted (D18)
        current = "research"
        for s in STAGES:
            if stages[s]["exists"]:
                current = s
        if stages["tasks"]["state"] == "accepted":
            stage_label = "building"
        elif not stages[current]["exists"]:
            stage_label = "not started"
        else:
            stage_label = f"{current} stage"
        boxes = []
        rows = []
        tgot = self._read(stage_path(slug, "tasks"))
        if tgot:
            boxes = _checkbox_lines(tgot[1])
            # Each row hands the resolver its line id as well as its prose;
            # only the id binds a card to a row. A line the backfill never
            # stamped shows no card — title alone no longer joins one
            # (decision 0035, unified-state design §12, GATE answered).
            rows = [{**r, "board": self.board_status(slug, r["title"],
                                                     r["task_line_id"])}
                    for r in _task_rows(tgot[1])]
        open_n = sum(1 for _t, d in boxes if not d)
        done_n = sum(1 for _t, d in boxes if d)
        product = str(meta.get("product") or "")
        return {
            "slug": slug, "name": str(meta.get("name") or slug),
            "product": product,
            "repo": str(meta.get("repo") or ""),
            "status": str(meta.get("status") or "active"),
            "problem": body.strip(),
            "summary": _summary(body),
            "archived_from": str(meta.get("archived_from") or "active"),
            "stage": current, "stage_label": stage_label,
            "stages": stages,
            "tasks": {"open": open_n, "done": done_n,
                      "board_open": self.board_open(slug), "rows": rows},
            "learned": self._learned(f"projects/{slug}"),
            "updated_at": max([self._mtime(project_path(slug))]
                              + [v["updated_at"] for v in stages.values()]),
        }

    def projects(self) -> list[dict]:
        out = []
        for slug in self._slugs("projects"):
            p = self.project(slug)
            if p:
                out.append(p)
        return out

    def streams(self) -> list[dict]:
        """Every stream (vori/streams.py `all()`), each row's counts derived
        fresh — nothing here is stored. A `kind:project` stream's done/
        remaining come from `project()`; a `kind:loose` stream has no
        tasks.md, so its counts stay blank (None), not zero. A project slug
        that fails to resolve is surfaced as `unresolved` (0035): the row
        stays, the count is never guessed."""
        out = []
        for s in streams_mod.all():
            row = {"slug": s.slug, "name": s.name, "kind": s.kind,
                   "project": s.project, "state": s.state,
                   # The register's three fields. `done_when`
                   # is what a reader needs to judge whether a row is
                   # finished; `touched_at` is what makes a stale row
                   # visible as stale rather than just old; `done_at` is
                   # how a closed row is told from a parked one, since a
                   # closed row keeps its file and its id (0035) and never
                   # simply disappears.
                   "done_when": s.done_when, "touched_at": s.touched_at,
                   "done_at": s.done_at,
                   "done": None, "remaining": None, "unresolved": False}
            if s.kind == "project":
                proj = self.project(s.project) if s.project else None
                if proj is None:
                    row["unresolved"] = True
                else:
                    row["done"] = proj["tasks"]["done"]
                    row["remaining"] = proj["tasks"]["open"]
            out.append(row)
        return out

    def view(self) -> dict:
        """The `projects` slice: everything the two lists and the two
        detail pages render, computed fresh — nothing here is stored."""
        return {"products": self.products(), "projects": self.projects(),
                "active": self.active(), "streams": self.streams()}

    def read_file(self, scope: str, name: str) -> dict | None:
        rel = f"{scope}/{name}"
        if not self._safe(rel):
            return None
        try:
            content = self.vault.read(rel)
        except (OSError, UnicodeDecodeError):
            return None
        return {"path": rel, "content": content, "content_hash": content_hash(content),
                "updated_at": self._mtime(rel)}

    def locate(self, paths: list[str]) -> dict:
        """Shell's "by project" view (side-navigation tasks.md, task 2): for
        each working directory, its nearest enclosing git root and the
        product whose mapped artifact path owns it, if any (design
        assumptions 1–2: a project group is a directory; it borrows Work's
        name only when the path is already known there). Also the active
        project's local path, for the create form's prefill (assumption 6).
        Read-only, this machine only, bounded to the paths asked about."""
        mapped = self.artifact_paths()
        owner: dict[str, str] = {}      # mapped path -> product name
        for p in self.products():
            for a in p.get("artifacts") or []:
                path = mapped.get(self._akey(p.get("slug", ""), a.get("identity", "")))
                if path:
                    owner[os.path.realpath(path)] = p.get("name") or p.get("slug") or ""

        def git_root(start: str) -> str:
            cur = os.path.realpath(os.path.expanduser(start or "~"))
            probe = cur
            while True:
                if os.path.exists(os.path.join(probe, ".git")):
                    return probe
                parent = os.path.dirname(probe)
                if parent == probe:
                    return cur
                probe = parent

        def product_for(root: str) -> str:
            if root in owner:
                return owner[root]
            for path, name in owner.items():
                if root.startswith(path.rstrip("/") + "/"):
                    return name
            return ""

        roots = {}
        for raw in paths[:64]:
            root = git_root(raw)
            roots[raw] = {"root": root, "product": product_for(root)}
        active_path = ""
        active = self.active()
        if active:
            proj = self.project(active)
            prod = self.product(proj["product"]) if proj and proj.get("product") else None
            for a in (prod or {}).get("artifacts") or []:
                got = mapped.get(self._akey((prod or {}).get("slug", ""),
                                            a.get("identity", "")))
                if a.get("kind") == "repo" and got:
                    active_path = got
                    break
        return {"roots": roots, "active_path": active_path}

    def artifact_readme(self, product: str, identity: str) -> dict | None:
        """A mapped repo's readme (or its top-level listing) for the
        scratchpad — read-only, bounded, this machine only. `product`
        scopes the path lookup: the same identity under two products can
        be two different clones on this machine."""
        path = (self.artifact_paths().get(self._akey(product, identity))
                or self.match_remotes(identity))
        if not path or not os.path.isdir(path):
            return None
        for name in ("README.md", "readme.md", "README", "README.rst", "README.txt"):
            f = Path(path) / name
            if f.is_file():
                try:
                    return {"path": str(f), "name": name,
                            "text": f.read_text(errors="replace", encoding="utf-8")[:120_000]}
                except OSError:
                    break
        try:
            listing = "\n".join(sorted(os.listdir(path))[:200])
        except OSError:
            listing = ""
        return {"path": path, "name": "", "text": listing}

    @staticmethod
    def _safe(rel: str) -> bool:
        return bool(re.match(r"^(products|projects)/[a-z0-9][a-z0-9-]*/[a-z0-9._-]+\.md$", rel))

    # ── the verbs (D9): one way to change a project ───────────────────

    def _changed(self) -> None:
        # an artifact may have come or gone, so what belongs in the
        # attention slice has to be recomputed the next time it is asked
        self._attention_cache = None
        # a checkbox line may have been stamped, reworded or deleted, so
        # the id->project map has to be rebuilt the next time it is asked.
        # ABOVE the on_change fan-out on purpose: on_change is
        # `VoiceSession._state_projects_sync`, and `_board_open_for` — the
        # reader this index exists for — sits downstream of it. Dropping
        # the index after the fan-out would hand that reader a stale one.
        self._line_idx = None
        cb = self.on_change
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def _write(self, items, *, actor: str, reason: str, summary: str,
               expect: dict | None = None) -> str:
        return self.writer.write_sync(items, actor=actor, reason=reason,
                                      summary=summary, expect=expect)

    def product_create(self, *, name: str, description: str = "",
                       artifacts: list[dict] | None = None,
                       build_test: str = "", guidelines: str = "",
                       actor: str = "user") -> tuple[bool, str]:
        name = (name or "").strip()
        if not name:
            return False, "a product needs a name"
        if name.startswith("-"):
            return False, f"a product name can't start with '-' (got {name!r}) — that is a flag, not a name"
        slug = slugify(name)
        if self.vault.exists(product_path(slug)):
            return False, f"a product with slug {slug!r} already exists"
        arts = []
        for a in artifacts or []:
            kind = str(a.get("kind", "custom"))
            if kind not in KINDS:
                return False, f"unknown artifact kind {kind!r} — one of {', '.join(KINDS)}"
            identity = str(a.get("identity", "")).strip()
            if not identity:
                return False, "an artifact needs an identity (remote URL or name)"
            if identity.startswith(("/", "~")):
                return False, f"{identity!r} is a path — identity is the remote or name, never a path"
            custom_err = _check_custom_type(kind, str(a.get("custom_type") or ""))
            if custom_err:
                return False, custom_err
            arts.append(_artifact_stored({**a, "kind": kind, "identity": identity}))
        content = render_product(name=name, slug=slug, description=description,
                                 artifacts=arts, build_test=build_test,
                                 guidelines=guidelines)
        try:
            self._write([(product_path(slug), content)], actor=actor,
                        reason="product-create",
                        summary=f"{actor}: create product {slug}",
                        expect={product_path(slug): None})
        except (Conflict, WriteRefused) as e:
            return False, str(e)
        for a in arts:
            if a["kind"] == "repo":
                found = self.match_remotes(a["identity"])
                if found:
                    self.map_artifact(slug, a["identity"], found)
        self._changed()
        mapped = self.artifact_paths()
        self._schedule_checks([
            dict(a, product=slug,
                 path=mapped.get(self._akey(slug, a["identity"]), ""))
            for a in arts])
        return True, slug

    def project_create(self, *, name: str, product: str = "", problem: str = "",
                       repo: str = "",
                       actor: str = "user") -> tuple[bool, str]:
        name = (name or "").strip()
        if not name:
            return False, "a project needs a name"
        if name.startswith("-"):
            return False, f"a project name can't start with '-' (got {name!r}) — that is a flag, not a name"
        slug = slugify(name)
        if self.vault.exists(project_path(slug)):
            return False, f"a project with slug {slug!r} already exists"
        product = (product or "").strip()
        if product and not self.vault.exists(product_path(product)):
            # accept a product NAME too — same verb from voice and screen
            match = next((p["slug"] for p in self.products()
                          if p["name"].lower() == product.lower()), None)
            if match is None:
                return False, f"no product {product!r}"
            product = match
        repo = (repo or "").strip()
        if repo.startswith(("/", "~")):
            return False, f"{repo!r} is a path — repo is the remote identity, never a path"
        content = render_project(name=name, slug=slug, product=product,
                                 problem=problem, repo=repo)
        try:
            self._write([(project_path(slug), content)], actor=actor,
                        reason="project-create",
                        summary=f"{actor}: create project {slug}",
                        expect={project_path(slug): None})
        except (Conflict, WriteRefused) as e:
            return False, str(e)
        self._changed()
        return True, slug

    def section_write(self, *, scope: str, file: str, content: str,
                      expected_hash: str | None = None,
                      actor: str = "user", reason: str = "section-write") -> tuple[bool, str]:
        """Write one file in a product or project scope — a stage file, the
        note itself, or an in-place note. `expected_hash` guards a stale
        editor buffer (storage §13)."""
        rel = f"{scope}/{file}"
        if not self._safe(rel):
            return False, f"not a work file: {rel}"
        root = scope.split("/", 1)[0]
        note = product_path(scope.split("/")[1]) if root == "products" \
            else project_path(scope.split("/")[1])
        if not self.vault.exists(note):
            return False, f"no such {root[:-1]}: {scope}"
        stage = file[:-3]
        if root == "projects" and stage in STAGES and stage == "design" \
                and not re.search(r"^##\s+Assumptions\s*$", content, re.M | re.I):
            # D12: the design carries an explicit assumptions section
            content = content.rstrip("\n") + "\n\n## Assumptions\n\n- _none stated yet_\n"
        expect = None
        if expected_hash is not None:
            expect = {rel: expected_hash or None}
        try:
            self._write([(rel, content)], actor=actor, reason=reason,
                        summary=f"{actor}: write {rel}", expect=expect)
        except Conflict as e:
            return False, f"conflict: {e}"
        except WriteRefused as e:
            return False, str(e)
        self._changed()
        return True, rel

    def artifact_add(self, *, product: str, kind: str, identity: str,
                     path: str = "", name: str = "", url: str = "",
                     description: str = "", custom_type: str = "",
                     actor: str = "user") -> tuple[bool, str]:
        if kind not in KINDS:
            return False, f"unknown artifact kind {kind!r} — one of {', '.join(KINDS)}"
        identity = (identity or "").strip()
        if not identity:
            return False, "an artifact needs an identity (remote URL or name)"
        if identity.startswith(("/", "~")):
            return False, f"{identity!r} is a path — identity is the remote or name, never a path"
        custom_err = _check_custom_type(kind, custom_type)
        if custom_err:
            return False, custom_err
        p = self.product(product)
        if p is None:
            match = next((x for x in self.products() if x["name"].lower() == product.lower()), None)
            if match is None:
                return False, f"no product {product!r}"
            p = match
            product = p["slug"]
        if any(a["identity"] == identity for a in p["artifacts"]):
            return False, f"{identity} is already an artifact of {product}"
        rel = product_path(product)
        meta, body = self.vault.read_frontmatter(rel)
        arts = [_artifact_stored(a) for a in p["artifacts"]]
        arts.append(_artifact_stored({"kind": kind, "identity": identity, "name": name,
                                      "url": url, "description": description,
                                      "custom_type": custom_type}))
        meta["artifacts"] = arts
        try:
            self._write([(rel, render_frontmatter(meta, body))], actor=actor,
                        reason="artifact-add",
                        summary=f"{actor}: {product} gains {kind} {identity}")
        except (Conflict, WriteRefused) as e:
            return False, str(e)
        local = os.path.expanduser(path) if path else (
            self.match_remotes(identity) if kind == "repo" else "")
        if local:
            self.map_artifact(product, identity, local)
        self._changed()
        # a new artifact starts PENDING and is checked immediately — the
        # verb has already returned by the time anything touches a socket
        self._schedule_checks([{"kind": kind, "identity": identity, "url": url,
                                "product": product, "path": local,
                                "custom_type": custom_type}])
        return True, identity

    def _rewrite_artifacts(self, product: str, arts: list[dict], *, actor: str,
                           reason: str, summary: str) -> tuple[bool, str]:
        rel = product_path(product)
        try:
            meta, body = self.vault.read_frontmatter(rel)
        except OSError:
            return False, f"no product {product!r}"
        meta["artifacts"] = [_artifact_stored(a) for a in arts]
        try:
            self._write([(rel, render_frontmatter(meta, body))], actor=actor,
                        reason=reason, summary=summary)
        except (Conflict, WriteRefused) as e:
            return False, str(e)
        self._changed()
        return True, product

    def artifact_edit(self, *, product: str, identity: str, kind: str = "",
                      new_identity: str = "", path: str | None = None,
                      name: str | None = None, url: str | None = None,
                      description: str | None = None, custom_type: str | None = None,
                      actor: str = "user") -> tuple[bool, str]:
        """Edit one artifact in place (10q: the row becomes the form).
        Any of kind / identity / this machine's path may change; name,
        url, description and custom_type are presentation only — None
        leaves a field untouched, an empty string clears it (same
        convention as path)."""
        p = self.product(product)
        if p is None:
            return False, f"no product {product!r}"
        arts = [_artifact_stored(a) for a in p["artifacts"]]
        entry = next((a for a in arts if a["identity"] == identity), None)
        if entry is None:
            return False, f"{identity} is not an artifact of {product}"
        if kind:
            if kind not in KINDS:
                return False, f"unknown artifact kind {kind!r} — one of {', '.join(KINDS)}"
            entry["kind"] = kind
        for field, value in (("name", name), ("url", url), ("description", description),
                             ("custom_type", custom_type)):
            if value is None:
                continue
            if value.strip():
                entry[field] = value.strip()
            else:
                entry.pop(field, None)
        custom_err = _check_custom_type(entry["kind"], entry.get("custom_type", ""))
        if custom_err:
            return False, custom_err
        new_identity = (new_identity or "").strip()
        if new_identity and new_identity != identity:
            if new_identity.startswith(("/", "~")):
                return False, f"{new_identity!r} is a path — identity is the remote or name, never a path"
            if any(a["identity"] == new_identity for a in arts):
                return False, f"{new_identity} is already an artifact of {product}"
            old_path = self.artifact_paths().get(self._akey(product, identity), "")
            entry["identity"] = new_identity
            self.map_artifact(product, identity, "")
            if old_path and path is None:
                self.map_artifact(product, new_identity, old_path)
        final = entry["identity"]
        if path is not None:
            self.map_artifact(product, final, path)
        elif entry["kind"] == "repo" and not self.artifact_paths().get(
                self._akey(product, final)):
            found = self.match_remotes(final)
            if found:
                self.map_artifact(product, final, found)
        ok, detail = self._rewrite_artifacts(product, arts, actor=actor,
                                             reason="artifact-edit",
                                             summary=f"{actor}: {product} edits {identity}")
        if ok:
            # an edit can change what the artifact points at, so whatever
            # we knew about it is no longer an answer about this thing:
            # back to pending, and check again
            if final != identity:
                self._drop_check(product, identity)
            self._pend_check(product, final)
            self._changed()
            self._schedule_checks([dict(
                entry, product=product,
                path=self.artifact_paths().get(self._akey(product, final), ""))])
        return ok, detail

    def artifact_delete(self, *, product: str, identity: str,
                        actor: str = "user") -> tuple[bool, str]:
        """Remove one artifact — one line in a note, cheap to restore, so
        the screen undoes it with the same add verb (10q)."""
        p = self.product(product)
        if p is None:
            return False, f"no product {product!r}"
        arts = [_artifact_stored(a) for a in p["artifacts"]]
        if not any(a["identity"] == identity for a in arts):
            return False, f"{identity} is not an artifact of {product}"
        arts = [a for a in arts if a["identity"] != identity]
        ok, detail = self._rewrite_artifacts(product, arts, actor=actor,
                                             reason="artifact-delete",
                                             summary=f"{actor}: {product} drops {identity}")
        if ok:
            # scoped to this product: deleting billing-core's copy of a
            # shared identity must not take the other product's check
            # record with it
            self._drop_check(product, identity)
            self._attention_changed()   # a flagged row taken off the note
        return ok, detail

    def project_edit(self, *, slug: str, name: str | None = None,
                     product: str | None = None, problem: str | None = None,
                     repo: str | None = None,
                     actor: str = "user") -> tuple[bool, str]:
        """The thin note's fields: name, product link ("change ›", "link to
        a product ›"), problem, and the optional `repo:` identity (D2; ""
        clears it). Same file, same verb shape as creation."""
        rel = project_path(slug)
        try:
            meta, body = self.vault.read_frontmatter(rel)
        except OSError:
            return False, f"no project {slug!r}"
        if name is not None and name.strip().startswith("-"):
            return False, f"a project name can't start with '-' (got {name!r}) — that is a flag, not a name"
        if name is not None and name.strip():
            meta["name"] = name.strip()
        if product is not None:
            product = product.strip()
            if product and not self.vault.exists(product_path(product)):
                match = next((x["slug"] for x in self.products()
                              if x["name"].lower() == product.lower()), None)
                if match is None:
                    return False, f"no product {product!r}"
                product = match
            meta["product"] = product
        if repo is not None:
            repo = repo.strip()
            if repo.startswith(("/", "~")):
                return False, (f"{repo!r} is a path — repo is the remote "
                               "identity, never a path")
            old = str(meta.get("repo") or "")
            if repo:
                meta["repo"] = repo
            else:
                meta.pop("repo", None)
            if old and old != repo:
                # the old identity's local mapping no longer names anything
                self.map_project_repo(slug, old, "")
        if problem is not None:
            body = (problem.strip() or "_problem statement not written yet_") + "\n"
        try:
            self._write([(rel, render_frontmatter(meta, body))], actor=actor,
                        reason="project-edit", summary=f"{actor}: edit project {slug}")
        except (Conflict, WriteRefused) as e:
            return False, str(e)
        self._changed()
        return True, slug

    def delete_preview(self, scope: str) -> dict:
        """What a scope-deep delete would remove — the dialog names it."""
        root, _, slug = scope.partition("/")
        files = self._scope_files(scope)
        learned = self._learned_files(scope)
        return {"scope": scope, "files": len(files),
                "stage_files": sum(1 for f in files if f.rsplit("/", 1)[-1][:-3] in STAGES),
                "learned": len(learned),
                "board_open": self.board_open(slug) if root == "projects" else 0}

    def _scope_files(self, scope: str) -> list[str]:
        base = self.vault.path / scope
        out = []
        if base.is_dir():
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    out.append(str(p.relative_to(self.vault.path)))
        return out

    def _learned_files(self, scope: str) -> list[str]:
        base = self.vault.path / "memory" / scope
        out = []
        if base.is_dir():
            for p in sorted(base.rglob("*.md")):
                out.append(str(p.relative_to(self.vault.path)))
        return out

    def delete(self, *, scope: str, actor: str = "user") -> tuple[bool, str]:
        """Scope-deep, one commit (10q): the note, the stage files, and the
        learned entries at that scope. The vault is git — revertable from
        history, which is what makes an un-typed confirm acceptable."""
        root, _, slug = scope.partition("/")
        if root not in ("products", "projects") or not _SLUG_RE.match(slug or ""):
            return False, f"not a work scope: {scope}"
        note = product_path(slug) if root == "products" else project_path(slug)
        if not self.vault.exists(note):
            return False, f"no such {root[:-1]}: {scope}"
        gone = self._scope_files(scope) + self._learned_files(scope)
        try:
            self._write([(rel, None) for rel in gone], actor=actor, reason="delete",
                        summary=f"{actor}: delete {scope} ({len(gone)} files)")
        except (Conflict, WriteRefused) as e:
            return False, str(e)
        # the writer unlinks files; the empty scope directories go too, so
        # nothing half-present lingers in the tree
        for base in (self.vault.path / scope, self.vault.path / "memory" / scope):
            for d in sorted((x for x in base.rglob("*") if x.is_dir()), reverse=True) if base.is_dir() else []:
                try:
                    d.rmdir()
                except OSError:
                    pass
            try:
                base.rmdir()
            except OSError:
                pass
        if root == "projects" and self._local().get("active_project") == slug:
            with self._local_lock:
                d = self._local()
                d["active_project"] = ""
                self._save_local(d)
        if root == "products":
            # projects that pointed at it become standalone — a link, not a
            # cascade; the projects keep everything of their own
            for p in self.projects():
                if p["product"] == slug:
                    self.project_edit(slug=p["slug"], product="", actor=actor)
        self._changed()
        return True, scope

    def archive(self, *, scope: str, archived: bool = True,
                actor: str = "user") -> tuple[bool, str]:
        """O3 decided the vault way: a frontmatter flip, one commit, travels
        with the vault; nothing deleted."""
        root, _, slug = scope.partition("/")
        if root not in ("products", "projects") or not _SLUG_RE.fullmatch(slug or ""):
            return False, f"not a work scope: {scope}"
        if root == "projects":
            got = self._read(project_path(slug))
            if got is None:
                return False, f"no project {slug!r}"
            previous = str(got[0].get("archived_from") or "active")
            if previous not in ("active", "complete", "cancelled"):
                return False, "invalid archived_from status — correct the project note first"
            # Restore is idempotent, including for an already visible outcome.
            status = "archived" if archived else (previous if got[0].get("status") == "archived" else str(got[0].get("status") or "active"))
            ok, detail = self.project_status(slug=slug, status=status, actor=actor)
            return ok, scope if ok else detail
        rel = product_path(slug) if root == "products" else project_path(slug)
        if not self.vault.exists(rel):
            return False, f"no such {root[:-1] if root else 'scope'}: {scope}"
        meta, body = self.vault.read_frontmatter(rel)
        meta["status"] = "archived" if archived else "active"
        try:
            self._write([(rel, render_frontmatter(meta, body))], actor=actor,
                        reason="archive" if archived else "unarchive",
                        summary=f"{actor}: {'archive' if archived else 'restore'} {scope}")
        except (Conflict, WriteRefused) as e:
            return False, str(e)
        self._changed()
        return True, scope

    def project_status(self, *, slug: str, status: str,
                       actor: str = "user") -> tuple[bool, str]:
        """Outcome is a user decision, never inferred from checked tasks.

        Retain open tasks and allow late, id-bound tick-back. Only new work
        is gated. Archive remembers the outcome without a second live state.
        """
        if not _SLUG_RE.fullmatch(slug or "") or status not in PROJECT_STATUSES:
            return False, "invalid project id or status"
        rel = project_path(slug)
        try:
            original = self.vault.read(rel)
        except OSError:
            return False, f"no project {slug!r}"
        meta, body = parse_frontmatter(original)
        previous = str(meta.get("status") or "active")
        if previous not in PROJECT_STATUSES:
            return False, "unknown project status — correct the project note first"
        if previous != status:
            if status == "archived":
                meta["archived_from"] = previous
            else:
                meta.pop("archived_from", None)
            meta["status"] = status
            try:
                self._write([(rel, render_frontmatter(meta, body))], actor=actor,
                            reason="project-status", summary=f"{actor}: {slug} → {status}",
                            expect={rel: content_hash(original)})
            except (Conflict, WriteRefused) as e:
                return False, str(e)
        if status != "active":
            with self._local_lock:
                local = self._local()
                if local.get("active_project") == slug:
                    local["active_project"] = ""
                    self._save_local(local)
        if status == "archived" and previous != status:
            janitor.archive_project_tasks(tasks_mod.TaskStore(), slug)
        self._changed()
        return True, slug

    def commit_file(self, rel: str, *, actor: str = "user",
                    reason: str = "review-accept",
                    expect: str | None = None) -> tuple[bool, str]:
        """Commit what is on disk at `rel` — the review surface edits the
        working tree in place; accepting turns that into the one commit.
        `expect` is the content hash the review last left there — pass it
        so a file that drifted underneath the review since is refused
        rather than committed blind."""
        if not self._safe(rel):
            return False, f"not a work file: {rel}"
        try:
            content = self.vault.read(rel)
            self._write([(rel, content)], actor=actor, reason=reason,
                        summary=f"{actor}: accept {rel}",
                        expect={rel: expect} if expect else None)
        except (OSError, Conflict, WriteRefused) as e:
            return False, str(e)
        self._changed()
        return True, rel

    def stage_accept(self, *, project: str, stage: str, accepted: bool = True,
                     actor: str = "user") -> tuple[bool, str]:
        """Mark a stage accepted (or clear the mark). Refuses a stage that
        is not one of the four, a file that is missing, and a closed
        project. Accept commits the file as it stands (one vault commit),
        then records the stage in the project note's `accepted_stages`.

        A legacy project (no key) is seeded from what the old rule already
        read as accepted, so the first mark never flips a neighbouring
        stage. The caller owns the follow-ups (filing board cards for
        `tasks`) — they need the pool, which this class does not hold."""
        if stage not in STAGES:
            return False, f"stage must be one of {', '.join(STAGES)}"
        refusal = self.project_execution_refusal(project)
        if refusal:
            return False, refusal
        rel = stage_path(project, stage)
        if not self.vault.exists(rel):
            return False, f"{project} has no {stage} file yet"
        if accepted:
            ok, detail = self.commit_file(rel, actor=actor, reason="stage-accept")
            if not ok:
                return False, detail
        note = project_path(project)
        meta, body = self.vault.read_frontmatter(note)
        current = _accepted_marker(meta)
        if current is None:
            state = self.stage_state(project)
            current = [s for s in STAGES if state[s]["state"] == "accepted"]
        want = [s for s in STAGES
                if (s in current and s != stage) or (accepted and s == stage)]
        if want != [s for s in STAGES if s in current] or "accepted_stages" not in meta:
            meta["accepted_stages"] = want
            try:
                self._write([(note, render_frontmatter(meta, body))], actor=actor,
                            reason="stage-accept" if accepted else "stage-reopen",
                            summary=f"{actor}: {'accept' if accepted else 'reopen'} "
                                    f"{project}/{stage}")
            except (Conflict, WriteRefused) as e:
                return False, str(e)
        self._changed()
        return True, rel

    def stage_create(self, *, project: str, stage: str,
                     actor: str = "user") -> tuple[bool, str]:
        """Write a starter file for a stage that does not exist yet. Stage
        files are optional, so this is the manual road to one (Ginu can
        still draft it by voice). Goes through `section_write`, so a design
        gets its Assumptions section. Returns the path."""
        if stage not in STAGES:
            return False, f"stage must be one of {', '.join(STAGES)}"
        refusal = self.project_execution_refusal(project)
        if refusal:
            return False, refusal
        if self.vault.exists(stage_path(project, stage)):
            return False, f"{project} already has a {stage} file"
        return self.section_write(
            scope=f"projects/{project}", file=f"{stage}.md",
            content=STAGE_TEMPLATES[stage], expected_hash="",
            actor=actor, reason="stage-create")

    def stage_delete(self, *, project: str, stage: str,
                     actor: str = "user") -> tuple[bool, str]:
        """Remove one stage file and its accepted mark in ONE vault commit
        (the vault is git, so it is revertible). `tasks` is refused while
        the board still carries open cards for this project — cancel them
        on the board first — so a delete never orphans work in flight.
        Allowed on a closed project: removing a file starts nothing."""
        if stage not in STAGES:
            return False, f"stage must be one of {', '.join(STAGES)}"
        rel = stage_path(project, stage)
        note = project_path(project)
        if not _SLUG_RE.fullmatch(project or "") or not self.vault.exists(note):
            return False, f"no project {project!r}"
        if not self.vault.exists(rel):
            return False, f"{project} has no {stage} file"
        if stage == "tasks" and self.board_open(project) > 0:
            return False, (f"{project} has {self.board_open(project)} open task(s) "
                           "on the board — cancel them there first")
        items: list[tuple[str, str | None]] = [(rel, None)]
        meta, body = self.vault.read_frontmatter(note)
        marked = _accepted_marker(meta)
        if marked is not None and stage in marked:
            meta["accepted_stages"] = [s for s in marked if s != stage]
            items.append((note, render_frontmatter(meta, body)))
        try:
            self._write(items, actor=actor, reason="stage-delete",
                        summary=f"{actor}: delete {rel}")
        except (Conflict, WriteRefused) as e:
            return False, str(e)
        self._changed()
        return True, rel

    def task_run_request(self, *, project: str,
                         task_line_id: str) -> tuple[bool, str | dict]:
        """Compose the note that hands a "Run this task" click to Ginu
        (redesign design §12): Run goes THROUGH the main conversation, never
        straight to a worker, so Ginu can check order and conflicts and
        decide to run, queue or park it. Nothing is spawned here.

        The row is found by `task_line_id` (decision 0035). Refuses a stale
        or ambiguous id, a done row, a closed project, and a row whose board
        card is already running. Returns `{note, title, dependencies,
        board}`; delivery is the session's (see `register`)."""
        refusal = self.project_execution_refusal(project)
        if refusal:
            return False, refusal
        line_id = (task_line_id or "").strip()
        if not line_id:
            return False, "a task is run by its task_line_id, never by title"
        got = self._read(stage_path(project, "tasks"))
        if got is None:
            return False, f"{project} has no tasks file"
        rows = _task_rows(got[1])
        hits = [r for r in rows if r["task_line_id"] == line_id]
        if not hits:
            return False, f"no task with id {line_id!r} in {project} — the list changed; reload"
        if len(hits) > 1:
            return False, f"id {line_id!r} marks {len(hits)} lines in {project} — fix the file by hand"
        row = hits[0]
        if row["done"]:
            return False, f"{row['title']!r} is already done"
        board = self.board_status(project, row["title"], line_id)
        if board in self._LIVE_BOARD:
            return False, f"{row['title']!r} is already {board} on the board"
        lines = got[1].splitlines()
        deps = _stated_dependencies("\n".join(lines[row["line_from"] - 1:row["line_to"]]))
        above = [r["title"] for r in rows
                 if r["line_from"] < row["line_from"] and not r["done"]]
        name = str((self._read(project_path(project)) or ({}, ""))[0].get("name") or project)
        note = (
            f"[run request from the Work screen — project {name} ({project}), "
            f"task: \"{row['title']}\" (task id {line_id}"
            f"{', board: ' + board if board else ', not on the board yet'}). "
            f"Stated dependencies: {'; '.join(deps) if deps else 'none stated'}. "
            f"Open tasks above it in tasks.md: "
            f"{'; '.join(above[:5]) + (f' (+{len(above) - 5} more)' if len(above) > 5 else '') if above else 'none'}. "
            f"The user pressed Run; nothing has been started. Check the order "
            f"before you act: is an earlier task this one depends on still open "
            f"or running, and is a conflicting lane touching the same files? "
            f"If it is safe, run it (or queue it behind the current one) and "
            f"say which in one line. If it is not safe, do not run it: say why "
            f"in one line, park it, and name when it can run (for example "
            f"\"after T4 merges\"). If the user then says \"run it anyway\", run it.]")
        return True, {"note": note, "title": row["title"], "dependencies": deps,
                      "board": board}

    #: What the conversation panel shows for a Run click's note: the full
    #: bracketed brief is Ginu's, never the user's — they did not type it.
    _RUN_NOTE_TASK = re.compile(r'^\[run request from the Work screen\b.*?task: "(.*?)" \(task id')

    @classmethod
    def run_request_stub(cls, note: str) -> str:
        """The one-line stub for a `task_run_request` note, or '' for any
        other text (which is shown as it is)."""
        m = cls._RUN_NOTE_TASK.match(note or "")
        return f'you pressed Run on "{m.group(1)}"' if m else ""

    #: board states a line must not be deleted under: a worker may be
    #: running against it
    _LIVE_BOARD = ("spawned", "running", "blocked", "idle")

    def task_line_delete(self, *, project: str, task_line_id: str,
                         actor: str = "user") -> tuple[bool, str | dict]:
        """Remove one task row (its checkbox line and the indented notes
        under it) from tasks.md as one vault commit. The row is found by
        `task_line_id`, never by title (decision 0035) — two rows may share
        a title. An id that matches no row, or more than one, refuses.
        Refuses while the bound board card is running, spawned, blocked or
        idle; a queued card is removed through the same pool call the
        board's Delete uses. A done row can be deleted.

        On success returns a dict the screen's Undo toast can use:
        `removed` (the lines), `line_from`, `content_hash` (of the file now)
        and `previous_content` (restore with `section_write`, passing
        `content_hash` as `expected_hash`, so an edit made since refuses the
        undo instead of being overwritten)."""
        if not _SLUG_RE.fullmatch(project or "") or not self.vault.exists(project_path(project)):
            return False, f"no project {project!r}"
        line_id = (task_line_id or "").strip()
        if not line_id:
            return False, "a task is deleted by its task_line_id, never by title"
        rel = stage_path(project, "tasks")
        try:
            text = self.vault.read(rel)
        except OSError:
            return False, f"{project} has no tasks file"
        hits = [r for r in _task_rows(text) if r["task_line_id"] == line_id]
        if not hits:
            return False, f"no task with id {line_id!r} in {project} — the list changed; reload"
        if len(hits) > 1:
            return False, f"id {line_id!r} marks {len(hits)} lines in {project} — fix the file by hand"
        row = hits[0]
        status = self.board_status(project, row["title"], line_id)
        if status in self._LIVE_BOARD:
            return False, f"{row['title']!r} is {status} on the board — stop it there first"
        lines = text.splitlines(keepends=True)
        start, end = row["line_from"] - 1, row["line_to"]
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1            # leave the blank separator to the neighbours
        removed = "".join(lines[start:end])
        rest = lines[:start] + lines[end:]
        # collapse the blank pair the cut can leave behind
        if start < len(rest) and not rest[start].strip() \
                and (start == 0 or not rest[start - 1].strip()):
            del rest[start]
        new_text = "".join(rest)
        try:
            self._write([(rel, new_text)], actor=actor, reason="task-delete",
                        summary=f"{actor}: delete task {line_id} from {project}",
                        expect={rel: content_hash(text)})
        except Conflict as e:
            return False, f"conflict: {e}"
        except WriteRefused as e:
            return False, str(e)
        board_note = ""
        if status:
            ok, why = self.board_remove(line_id)
            if not ok:
                # the line is gone; a card we could not remove is reported,
                # not hidden — it is now an orphan on the board
                board_note = why or "the board card could not be removed"
        self._changed()
        out = {"removed": removed, "line_from": row["line_from"],
               "content_hash": content_hash(new_text),
               "previous_content": text, "board_removed": bool(status) and not board_note}
        if board_note:
            out["board_error"] = board_note
        return True, out

    # ── tasks (D5): the file is truth, the board is how it runs ───────

    def project_slugs(self) -> list[str]:
        return self._slugs("projects")

    def task_lines(self, slug: str) -> list[dict]:
        """This project's checkbox lines, `task_line_id` included (empty
        for a line stamping hasn't reached yet) — the join migration's own
        candidate pool, no board join."""
        got = self._read(stage_path(slug, "tasks"))
        if not got:
            return []
        return _task_rows(got[1])

    def _line_index(self) -> dict:
        """Every project's checkbox ids, inverted to `id -> slug` in one
        walk. This is `VoiceSession._board_index` the other way round —
        the same age cap (once 2 s, now ten: the 2 s attention tick outran it), the same `by_id`/`dupes` pair, the same
        rule that a broken invariant is not a tie to break — so a reader
        holding both can join a record to its project file without
        touching disk (unified-state §2.2).

        Kept true by two mechanisms covering two different failures.
        `_changed()` drops it, so every vault write vori itself makes — a
        stamp, a tick, a `commit_file` on tasks.md, a project delete — is
        seen at once. The age cap bounds the other kind: an edit vori did
        not make (Obsidian, a `git checkout` in the vault) never reaches
        `_changed()`, and ten seconds of a stale answer on a hand-edited
        line is the ceiling on that."""
        now = time.time()
        idx = self._line_idx
        if idx is not None and now - idx["at"] < _LINE_INDEX_MAX_AGE_S:
            return idx
        by_id: dict[str, str] = {}
        dupes: set[str] = set()
        try:
            for slug in self.project_slugs():
                for row in self.task_lines(slug):
                    lid = row.get("task_line_id")
                    if not lid:
                        continue
                    # the same id twice inside ONE file still names one
                    # project unambiguously; across two, it names neither
                    if lid in by_id and by_id[lid] != slug:
                        dupes.add(lid)
                    else:
                        by_id[lid] = slug
            self._line_idx = idx = {"at": now, "by_id": by_id, "dupes": dupes}
            return idx
        except Exception:
            # A walk that died partway cannot have established the
            # invariant: the id it did find in project A might also sit in
            # project B it never reached, and answering "A" would be
            # defaulting wider on data we know is incomplete — the one
            # thing decision 0035 forbids. So refuse everything for this
            # call, and do NOT cache the refusal, so the next caller
            # retries rather than inheriting two seconds of blindness.
            return {"at": now, "by_id": {}, "dupes": set()}

    def project_of_line(self, task_line_id: str) -> str:
        """Which project's tasks.md holds this line — the one resolution
        rule, on the id ALONE, sound precisely because it IS an id and so
        exactly one file can carry it (decision 0035).

        Three different things come back as `""` and callers must not
        collapse them (unified-state §3.1):

        - **no id given.** Nothing was ever bound, so nothing is broken —
          a plain reminder, a loose spawn, a record older than the field.
        - **an id that resolves to nothing.** A deleted project, a
          hand-deleted line, a typo. Something *was* bound and did not
          resolve, so this REFUSES: never a title, never `stream`, never
          `project`, never `source`. A binding that cannot resolve does
          not get to fall back to a name.
        - **an id in two projects' files.** A broken invariant, not a tie,
          so the answer is `""` and stays `""` rather than depending on
          which directory was walked first.

        Telling the last two apart belongs in a log, not in a return
        value: to a caller both mean "this binding does not name a
        project", and that is the whole of what it may act on."""
        if not task_line_id:
            return ""
        idx = self._line_index()
        if task_line_id in idx["dupes"]:
            return ""
        return idx["by_id"].get(task_line_id, "")

    def stamp_task_lines(self, slug: str, *, actor: str = "vori") -> int:
        """Mint an id for every unstamped checkbox line in `slug`'s
        tasks.md and write it back through the vault writer — one commit,
        ordinary and revertible, same as every other vault write (task-
        core-design.md, STAMPING). Idempotent: a second call finds nothing
        left to stamp and writes nothing. Returns how many lines were
        newly stamped."""
        rel = stage_path(slug, "tasks")
        if not self.vault.exists(rel):
            return 0
        try:
            text = self.vault.read(rel)
        except OSError:
            return 0
        new_text, stamped = _stamp_line_ids(text)
        if not stamped:
            return 0
        try:
            self._write([(rel, new_text)], actor=actor, reason="stamp-task-lines",
                        summary=f"{actor}: stamp {stamped} task line(s) in {slug}")
        except (Conflict, WriteRefused):
            return 0
        self._changed()
        return stamped

    def stamp_task_line(self, slug: str, line_from: int, *,
                        actor: str = "vori") -> str:
        """Mint an id for ONE checkbox line — `_task_rows`' own 1-based
        `line_from` — and write it back. The narrow half of
        `stamp_task_lines`, for the creation door binding a line that
        predates stamping (task-core-design.md §A): the file gains exactly
        the id the record is about to carry and nothing else moves.

        Returns the id, or "" if that line is not a checkbox or the write
        was refused. A line that already carries an id returns it unchanged
        and writes nothing — an id is minted once, never re-minted."""
        rel = stage_path(slug, "tasks")
        try:
            text = self.vault.read(rel)
        except OSError:
            return ""
        lines = text.splitlines()
        i = line_from - 1
        if not 0 <= i < len(lines):
            return ""
        m = _CHECKBOX_RE.match(lines[i])
        if not m:
            return ""
        _prose, existing = _split_line_id(m.group(2))
        if existing:
            return existing
        new_id = _mint_line_id()
        lines[i] = f"{lines[i].rstrip()} ^{new_id}"
        out = "\n".join(lines) + ("\n" if text.endswith("\n") else "")
        try:
            self._write([(rel, out)], actor=actor, reason="stamp-task-line",
                        summary=f"{actor}: stamp a task line in {slug}")
        except (Conflict, WriteRefused):
            return ""
        self._changed()
        return new_id

    def bind_task_line(self, slug: str, *, task_line_id: str = "",
                       title: str = "", actor: str = "vori") -> tuple[str, str]:
        """THE creation door's validator (task-core-design.md §A,
        requirement A): a task filed under a project must name a real open
        checkbox line in that project's `tasks.md`. Returns
        `(task_line_id, "")` when it binds, `("", refusal)` when it does
        not — and the refusal LISTS the project's open lines, because a
        refusal that only says no makes this an obstacle while a refusal
        that shows the options makes it the fast path.

        Three ways in, and no fourth:

        - **an explicit `task_line_id`** must match exactly one OPEN line in
          this project. Zero, several, or an already-ticked line is a
          refusal — never a guess, and never a fallback to the title, which
          is the wider default decision 0035 exists to forbid.
        - **a title** matching exactly one open line binds to it, and
          STAMPS that line if it predates stamping, so the binding is never
          text-matched again after this moment.
        - **anything else** refuses.

        Nothing here is called for a task with no project: "no project" is
        a legitimate, declared choice and stays a one-argument path."""
        refusal = self.project_execution_refusal(slug)
        if refusal:
            return "", refusal
        rows = self.task_lines(slug)
        open_rows = [r for r in rows if not r["done"]]
        if task_line_id:
            hits = [r for r in open_rows if r["task_line_id"] == task_line_id]
            if len(hits) == 1:
                return hits[0]["task_line_id"], ""
            ticked = any(r["task_line_id"] == task_line_id for r in rows)
            return "", self._bind_refusal(
                slug,
                (f"task line ^{task_line_id} in {slug} is already ticked"
                 if ticked else
                 f"no open task line ^{task_line_id} in {slug}"),
                open_rows)
        want = (title or "").strip().lower()
        if not want:
            return "", self._bind_refusal(
                slug, f"a task filed under {slug} needs a title naming one "
                      "of its task lines", open_rows)
        hits = [r for r in open_rows if r["title"].strip().lower() == want]
        if len(hits) > 1:
            # two lines with one title and no ids between them is a refusal
            # the caller cannot act on: stamp the file so the listing has
            # something to offer that tells them apart.
            if any(not r["task_line_id"] for r in hits) and \
                    self.stamp_task_lines(slug, actor=actor):
                open_rows = [r for r in self.task_lines(slug) if not r["done"]]
            return "", self._bind_refusal(
                slug, f"{title.strip()!r} matches {len(hits)} open task "
                      f"lines in {slug} — say which with a line id",
                open_rows)
        if not hits:
            return "", self._bind_refusal(
                slug, f"no open task line in {slug} matches "
                      f"{title.strip()!r}", open_rows)
        row = hits[0]
        if row["task_line_id"]:
            return row["task_line_id"], ""
        minted = self.stamp_task_line(slug, int(row["line_from"]), actor=actor)
        if not minted:
            return "", (f"could not stamp the task line for "
                        f"{title.strip()!r} in {slug} — the file refused "
                        f"the write")
        return minted, ""

    @staticmethod
    def _bind_refusal(slug: str, why: str, open_rows: list[dict]) -> str:
        """The refusal text for `bind_task_line`: what was wrong, then the
        lines that would have worked. Bounded — past `_BIND_LIST_MAX` it
        says how many more rather than pasting a whole backlog into an
        error string."""
        if not open_rows:
            return (f"{why} — {slug} has no open task lines at all; add the "
                    f"line to its tasks.md first, or file this with no "
                    f"project")
        shown = open_rows[:_BIND_LIST_MAX]
        out = [f"{why} — the open lines in {slug} are:"]
        for r in shown:
            tag = f"  ^{r['task_line_id']}" if r["task_line_id"] else ""
            out.append(f"  {r['title']}{tag}")
        if len(open_rows) > len(shown):
            out.append(f"  … and {len(open_rows) - len(shown)} more")
        return "\n".join(out)

    def open_tasks(self, slug: str) -> list[str]:
        got = self._read(stage_path(slug, "tasks"))
        if not got:
            return []
        return [t for t, done in _checkbox_lines(got[1]) if not done]

    def tick_task(self, slug: str, title: str, *, task_line_id: str = "",
                  done: bool = True, actor: str = "vori") -> bool:
        """Render a task record's state into its checkbox line (task-core-
        design.md, step 4). This is a RENDERER: it writes what the record
        already says, and nothing reads its result back as a signal.

        Resolution, in the one order that survives a reword:

        - **by `task_line_id`** when the record carries one — the line's own
          immutable id, so the prose ahead of it can be rewritten freely and
          the binding still holds (decision 0035).
        - **by title** only when it does not — an old record the backfill
          could not match. Exactly as before this field existed.

        Never guesses between two candidates: zero or more than one match is
        no match, and no match is no write. An id that resolves to nothing
        does NOT fall back to the title — that would be the wider default
        0035 exists to forbid.

        `done=False` un-ticks, so a record leaving `finished` for a
        non-terminal status takes the file back with it. A line already in
        the wanted state returns True and writes nothing: the file agrees
        with the record, which is the whole claim this returns.
        """
        rel = stage_path(slug, "tasks")
        try:
            text = self.vault.read(rel)
        except OSError:
            return False
        want_title = title.strip().lower()
        lines = text.splitlines()
        hits: list[tuple[int, re.Match]] = []
        for i, line in enumerate(lines):
            m = re.match(r"^(\s*[-*]\s+)\[( |x|X)\](\s+.+?)\s*$", line)
            if not m:
                continue
            prose, line_id = _split_line_id(m.group(3))
            if task_line_id:
                if line_id == task_line_id:
                    hits.append((i, m))
            elif want_title and prose.strip().lower() == want_title:
                hits.append((i, m))
        if len(hits) != 1:
            return False
        i, m = hits[0]
        if (m.group(2).lower() == "x") == bool(done):
            return True         # already rendered; a no-op is not a commit
        lines[i] = f"{m.group(1)}[{'x' if done else ' '}]{m.group(3)}"
        verb = "tick" if done else "untick"
        try:
            self._write([(rel, "\n".join(lines) + "\n")], actor=actor,
                        reason="task-done" if done else "task-reopened",
                        summary=f"{actor}: {verb} {(title or task_line_id)[:40]} in {slug}")
        except (Conflict, WriteRefused):
            return False
        self._changed()
        return True

    # ── the prompt (D10, D13) ─────────────────────────────────────────

    def marker(self) -> str:
        """The moving fact for the per-turn marker: active project + stage,
        and the register of owned work."""
        parts = []
        slug = self.active()
        if slug:
            p = self.project(slug)
            if p is not None:
                parts.append(f"{p['name']} ({p['stage_label']}, "
                             f"{p['tasks']['open']} tasks open)")
        owned = self.owned_marker()
        if owned:
            parts.append(owned)
        return " · ".join(parts)

    def forget_owned_marker(self) -> None:
        """Drop the cached `owned:` marker. Called on every register commit
        (`VoiceSession._projects_post_commit`): an own/park/done/touch must
        show on the very next turn, not when the TTL happens to lapse."""
        self._owned_marker_at = 0.0

    def owned_marker(self) -> str:
        """`owned: Remote (quiet 9d), Website (moving); parked: 2`
        THIS IS THE REGISTER'S MAIN SURFACE, and it is silent. It rides the
        per-turn marker — the one cache-safe slot for a value that changes —
        so the model knows on every single turn what is being carried,
        without a word of it being said. That is deliberate and it is the
        whole shape of the feature: the register is context for the session,
        not a report for the user
        (Q4). The boot brief no
        longer recites it; nothing does.

        Stalest first, so the entry most worth picking up survives the cap.
        Capped because this string is appended to every turn: an
        uncapped list would grow the per-turn suffix without bound, and the
        answer to twenty owned entries is not twenty names in every prompt.
        """
        now = time.time()
        if (self._owned_marker_at
                and now - self._owned_marker_at < _OWNED_MARKER_TTL_S):
            return self._owned_marker
        self._owned_marker_at = now
        self._owned_marker = ""
        try:
            from . import nightwatch
            rows, _skipped = nightwatch.load_streams()
            records = nightwatch.load_task_records()
        except Exception:
            return ""
        owned = [r for r in rows if r.get("state") == "owned"]
        parked = sum(1 for r in rows if r.get("state") == "parked")
        if not owned and not parked:
            return ""
        try:
            owned.sort(key=lambda r: nightwatch.movement_for(r, records, now))
        except Exception:
            owned.sort(key=lambda r: r.get("touched_at", 0.0))
        clauses = []
        for r in owned[:_OWNED_MARKER_CAP]:
            try:
                quiet = now - nightwatch.movement_for(r, records, now)
            except Exception:
                quiet = 0.0
            state = ("moving" if quiet < _OWNED_MOVING_S
                     else f"quiet {nightwatch.humanize_s(quiet)}")
            clauses.append(f"{r['name']} ({state})")
        extra = len(owned) - len(clauses)
        if extra > 0:
            clauses.append(f"+{extra} more")
        out = ("owned: " + ", ".join(clauses)) if clauses else "owned: none"
        if parked:
            out += f"; parked: {parked}"
        self._owned_marker = out
        return out

    def resume_line(self) -> str:
        """D10: what the greeting says unprompted."""
        slug = self.active()
        if not slug:
            return ""
        p = self.project(slug)
        if p is None:
            return ""
        prod = f" in {p['product']}" if p["product"] else ""
        return (f"you were on {p['name']}{prod}, at the {p['stage_label']}, "
                f"{p['tasks']['open']} tasks open")

    def _product_parts(self, prod: dict) -> list[str]:
        """The declared, authoritative half of a product note as prompt
        lines. Shared by `context_block` (the session's active project) and
        `product_context` (an agent's `products` field, Extensions AG-21) so
        the two can never describe the same product differently."""
        arts = ", ".join(f"{a['kind']} {a['identity']}"
                         + (f" at {a['path']}" if a["path"] else "")
                         for a in prod["artifacts"]) or "none declared"
        parts = [f"product {prod['name']} (declared, authoritative): "
                 f"{prod['description']}\nartifacts: {arts}"]
        if prod["build_test"] and not prod["build_test"].startswith("_"):
            parts.append(f"build and test: {prod['build_test']}")
        if prod["guidelines"] and not prod["guidelines"].startswith("_"):
            parts.append(f"guidelines: {prod['guidelines']}")
        return parts

    def product_context(self, slug: str, cap: int = 3000) -> str:
        """One product's declared context, bounded — what an agent carrying
        that product in its `products` field gets inlined at spawn
        (Extensions §3.1.4). `""` when the product does not exist here."""
        prod = self.product(slug)
        if prod is None:
            return ""
        return "\n".join(self._product_parts(prod))[:cap]

    # ── a folder's own project (VS Code chats) ───────────────────────
    #
    # A VS Code tab works in one folder, and that folder says what it is
    # part of: its git remote or its mapped path is a product's repo
    # artifact, or a project's own `repo:`. The machine-wide active
    # project is the voice conversation's, not the tab's — a tab never
    # inherits it (decision 0035: an id that does not resolve refuses; it
    # does not default wider).

    @staticmethod
    def _folder_remotes(folder: Path) -> set[str]:
        """Normalised remotes of the repo `folder` is in (it or a parent
        holding `.git`). No subprocess, no network."""
        for d in [folder, *list(folder.parents)[:8]]:
            if (d / ".git").exists():
                return {n for n in (_normalize_remote(u) for u in _remotes_of(d)) if n}
        return set()

    @staticmethod
    def _inside(folder: str, root: str) -> bool:
        if not root:
            return False
        try:
            root = os.path.realpath(os.path.expanduser(root))
        except OSError:
            return False
        return folder == root or folder.startswith(root.rstrip(os.sep) + os.sep)

    def scope_for_folder(self, folder: str) -> dict:
        """`{"project": slug, "product": slug}` for the work this folder is
        part of — either key may be '' — or `{}` when nothing matches or the
        match is ambiguous. Never the active project."""
        try:
            real = os.path.realpath(folder or "")
        except OSError:
            return {}
        if not folder or not os.path.isdir(real):
            return {}
        remotes = self._folder_remotes(Path(real))

        def hit(identity: str, path: str) -> bool:
            if self._inside(real, path):
                return True
            return bool(identity) and _normalize_remote(identity) in remotes

        own = []
        for p in self.projects():
            if p["status"] != "active" or not p["repo"]:
                continue
            if hit(p["repo"], self.project_repo_path(p["slug"])):
                own.append(p)
        if len(own) == 1:
            return {"project": own[0]["slug"], "product": own[0]["product"]}
        if len(own) > 1:
            return {}
        products = []
        for prod in self.products():
            if prod["status"] != "active":
                continue
            if any(a["kind"] == "repo" and hit(a["identity"], a["path"])
                   for a in prod["artifacts"]):
                products.append(prod)
        if len(products) != 1:
            return {}
        prod = products[0]
        live = [p for p in self.projects()
                if p["product"] == prod["slug"] and p["status"] == "active"]
        return {"project": live[0]["slug"] if len(live) == 1 else "",
                "product": prod["slug"]}

    def context_block_for(self, scope: dict, cap: int = 3000) -> str:
        """The declared context of a folder's scope (see `scope_for_folder`):
        the project's block when it names one, else the product's, else ''."""
        if scope.get("project"):
            return self.context_block(cap, slug=scope["project"])
        if scope.get("product"):
            prod = self.product(scope["product"])
            if prod:
                return "\n".join([f"product: {prod['name']}",
                                  *self._product_parts(prod)])[:cap]
        return ""

    def recall_scopes_for(self, scope: dict) -> list[str]:
        """Memory scopes for a folder's scope; empty when it has none."""
        out = []
        if scope.get("project"):
            out.append(f"projects/{scope['project']}")
        if scope.get("product"):
            out.append(f"products/{scope['product']}")
        return out + ["conventions", "decisions"] if out else []

    def context_block(self, cap: int = 3000, slug: str = "") -> str:
        """D13: the DECLARED context, inlined whenever a project is active —
        the product constitution and the project note, bounded. Learned
        memory is not here; it is retrieved on relevance elsewhere.
        `slug` names a project explicitly (a VS Code folder's own); without
        it the machine's active project is used."""
        slug = slug or self.active()
        if not slug:
            return ""
        p = self.project(slug)
        if p is None:
            return ""
        parts = [f"project: {p['name']} — {p['stage_label']}; "
                 f"tasks {p['tasks']['done']} done / {p['tasks']['open']} open"]
        if p["problem"]:
            parts.append(f"problem: {p['problem']}")
        if p["product"]:
            prod = self.product(p["product"])
            if prod:
                parts.extend(self._product_parts(prod))
        text = "\n".join(parts)
        return text[:cap]

    def scopes_for_recall(self) -> list[str]:
        slug = self.active()
        if not slug:
            return []
        p = self.project(slug)
        scopes = [f"projects/{slug}"]
        if p and p["product"]:
            scopes.append(f"products/{p['product']}")
        return scopes + ["conventions", "decisions"]


# ── the registry door: queries + commands the screen and voice share ──

def register(reg, work: Work, *, review_open: Callable[[str, str], tuple[bool, str]] | None = None,
             stream_done: Callable[..., dict] | None = None,
             review_agent: Callable[[], str] | None = None,
             stage_accepted: Callable[[str, str], None] | None = None,
             deliver_note: Callable[[str], tuple[bool, str]] | None = None) -> None:
    """Queries (`work.*`) and commands — the commands become acts through
    `StateServer.attach_registry`, so the browser and the voice verbs
    call the very same methods. `review_open(scope, file)` puts one vault
    file on the review surface. `stream_done(name, why, judgement)` is
    `Session._stream_done` (vori/streams.py owns the register itself,
    session.py owns the receipt) — the register's rows are not `Work`
    state, so unlike every other command here this one is threaded in
    rather than called on `work` directly. `review_agent()` names the
    lease holder (`vori:<rel>`) or '' — `stage_accept` refuses a file under
    review. `stage_accepted(project, stage)` is the session's follow-ups
    after an accept (the board cards for `tasks`), shared with the
    review-accept path. `deliver_note(text)` puts a bracketed note into the
    MAIN Ginu conversation (the same door the `attach` act uses) and answers
    (ok, why) — `task_run_request` is the only caller."""
    from pydantic import BaseModel

    from .state.registry import HandlerError

    class ReadParams(BaseModel):
        scope: str
        file: str

    class ArtifactReadParams(BaseModel):
        # R1: `product` is required, not defaulted — the path map is keyed
        # by product now, and a missing product would silently read the
        # wrong clone rather than refusing
        product: str
        identity: str

    class LearnedParams(BaseModel):
        scope: str
        limit: int = 20

    class LocateParams(BaseModel):
        paths: list[str] = []

    class ProductCreate(BaseModel):
        name: str
        description: str = ""
        artifacts: list[dict[str, Any]] = []
        build_test: str = ""
        guidelines: str = ""

    class ProjectCreate(BaseModel):
        name: str
        product: str = ""
        problem: str = ""
        repo: str = ""

    class SectionWrite(BaseModel):
        scope: str
        file: str
        content: str
        expected_hash: str | None = None

    class ArtifactAdd(BaseModel):
        product: str
        kind: str
        identity: str
        path: str = ""
        name: str = ""
        url: str = ""
        description: str = ""
        custom_type: str = ""

    class ArtifactEdit(BaseModel):
        product: str
        identity: str
        kind: str = ""
        new_identity: str = ""
        path: str | None = None
        name: str | None = None
        url: str | None = None
        description: str | None = None
        custom_type: str | None = None

    class ArtifactDelete(BaseModel):
        product: str
        identity: str

    class ArtifactVerify(BaseModel):
        product: str
        #: blank = every artifact of the product
        identity: str = ""

    class ProjectEdit(BaseModel):
        slug: str
        name: str | None = None
        product: str | None = None
        problem: str | None = None
        repo: str | None = None

    class ProjectStatus(BaseModel):
        slug: str
        status: str

    class Delete(BaseModel):
        scope: str

    class DeletePreview(BaseModel):
        scope: str

    class Archive(BaseModel):
        scope: str
        archived: bool = True

    class SetActive(BaseModel):
        project: str = ""

    class StageReview(BaseModel):
        project: str
        stage: str

    class NoteEdit(BaseModel):
        scope: str

    class StageRef(BaseModel):
        project: str
        stage: str

    class TaskLineDelete(BaseModel):
        project: str
        task_line_id: str

    class TaskRunRequest(BaseModel):
        project: str
        task_line_id: str

    class StageAccept(BaseModel):
        project: str
        stage: str
        accepted: bool = True

    class StreamDone(BaseModel):
        name: str
        why: str = ""

    def _or_raise(res: tuple[bool, str], code: str = "invalid") -> dict:
        ok, detail = res
        if not ok:
            raise HandlerError(code, detail)
        return {"result": detail}

    @reg.query("work.list")
    def work_list(_p):
        return work.view()

    @reg.query("work.read", params=ReadParams)
    def work_read(p: ReadParams):
        got = work.read_file(p.scope, p.file)
        if got is None:
            raise HandlerError("not_found", f"{p.scope}/{p.file} does not exist")
        return got

    @reg.query("work.learned", params=LearnedParams)
    def work_learned(p: LearnedParams):
        try:
            return work.learned(p.scope, p.limit)
        except ValueError as e:
            raise HandlerError("invalid", str(e))

    @reg.query("work.locate", params=LocateParams)
    def work_locate(p: LocateParams):
        return work.locate([str(x) for x in p.paths])

    @reg.query("work.artifact_read", params=ArtifactReadParams)
    def artifact_read(p: ArtifactReadParams):
        got = work.artifact_readme(p.product, p.identity)
        if got is None:
            raise HandlerError("not_found",
                               f"{p.identity} has no local path on this machine")
        return got

    @reg.command("product_create", params=ProductCreate)
    def product_create(p: ProductCreate):
        return _or_raise(work.product_create(
            name=p.name, description=p.description, artifacts=p.artifacts,
            build_test=p.build_test, guidelines=p.guidelines))

    @reg.command("project_create", params=ProjectCreate)
    def project_create(p: ProjectCreate):
        return _or_raise(work.project_create(name=p.name, product=p.product,
                                             problem=p.problem, repo=p.repo))

    @reg.command("section_write", params=SectionWrite)
    def section_write(p: SectionWrite):
        ok, detail = work.section_write(scope=p.scope, file=p.file,
                                        content=p.content,
                                        expected_hash=p.expected_hash)
        if not ok:
            raise HandlerError("conflict" if detail.startswith("conflict") else "invalid", detail)
        return {"result": detail, "content_hash": content_hash(p.content)}

    @reg.command("artifact_add", params=ArtifactAdd)
    def artifact_add(p: ArtifactAdd):
        return _or_raise(work.artifact_add(product=p.product, kind=p.kind,
                                           identity=p.identity, path=p.path,
                                           name=p.name, url=p.url, description=p.description,
                                           custom_type=p.custom_type))

    @reg.command("artifact_edit", params=ArtifactEdit)
    def artifact_edit(p: ArtifactEdit):
        return _or_raise(work.artifact_edit(product=p.product, identity=p.identity,
                                            kind=p.kind, new_identity=p.new_identity,
                                            path=p.path, name=p.name, url=p.url,
                                            description=p.description, custom_type=p.custom_type))

    @reg.command("artifact_delete", params=ArtifactDelete)
    def artifact_delete(p: ArtifactDelete):
        return _or_raise(work.artifact_delete(product=p.product, identity=p.identity))

    @reg.command("artifact_verify", params=ArtifactVerify)
    def artifact_verify(p: ArtifactVerify):
        """The explicit retry — the ONLY user-facing way a check starts
        other than adding or editing. Returns as soon as the check is
        queued; the answer arrives on the slice."""
        return _or_raise(work.verify_artifact(product=p.product, identity=p.identity))

    @reg.command("project_edit", params=ProjectEdit)
    def project_edit(p: ProjectEdit):
        return _or_raise(work.project_edit(slug=p.slug, name=p.name,
                                           product=p.product, problem=p.problem,
                                           repo=p.repo))

    @reg.query("work.delete_preview", params=DeletePreview)
    def delete_preview(p: DeletePreview):
        return work.delete_preview(p.scope)

    @reg.command("project_status", params=ProjectStatus)
    def project_status(p: ProjectStatus):
        return _or_raise(work.project_status(slug=p.slug, status=p.status))

    @reg.command("delete", params=Delete)
    def delete(p: Delete):
        return _or_raise(work.delete(scope=p.scope), code="not_found")

    @reg.command("archive", params=Archive)
    def archive(p: Archive):
        return _or_raise(work.archive(scope=p.scope, archived=p.archived))

    @reg.command("set_active", params=SetActive)
    def set_active(p: SetActive):
        return _or_raise(work.set_active(p.project), code="not_found")

    @reg.command("stage_review", params=StageReview)
    def stage_review(p: StageReview):
        refusal = work.project_execution_refusal(p.project)
        if refusal:
            raise HandlerError("invalid", refusal)
        if review_open is None:
            raise HandlerError("unavailable", "the review surface is not wired")
        if p.stage not in STAGES:
            raise HandlerError("invalid", f"stage must be one of {', '.join(STAGES)}")
        if not work.vault.exists(stage_path(p.project, p.stage)):
            raise HandlerError("not_found", f"{p.project} has no {p.stage} file yet")
        return _or_raise(review_open(f"projects/{p.project}", f"{p.stage}.md"), code="conflict")

    @reg.command("stage_accept", params=StageAccept)
    def stage_accept(p: StageAccept):
        """Accept (or reopen) a stage from the stage-file page. Refuses a
        file that is open in the review scratchpad — the two editors must
        not fight (design §6)."""
        if review_agent is not None and \
                review_agent() == f"vori:{stage_path(p.project, p.stage)}":
            raise HandlerError("conflict", f"{p.stage} is open in the review "
                                           "scratchpad — finish there first")
        res = work.stage_accept(project=p.project, stage=p.stage,
                                accepted=p.accepted)
        if not res[0]:
            raise HandlerError("not_found" if "no " in res[1] and "file" in res[1]
                               else "invalid", res[1])
        if p.accepted and stage_accepted is not None:
            stage_accepted(p.project, p.stage)
        return {"result": res[1]}

    def _lease_on(project: str, stage: str) -> bool:
        return review_agent is not None and \
            review_agent() == f"vori:{stage_path(project, stage)}"

    def _stage_failure(detail: str) -> HandlerError:
        low = detail.lower()
        code = "conflict" if ("already has" in low or "open task" in low) \
            else "not_found" if low.startswith("no ") or " has no " in low \
            else "invalid"
        return HandlerError(code, detail)

    @reg.command("stage_create", params=StageRef)
    def stage_create(p: StageRef):
        ok, detail = work.stage_create(project=p.project, stage=p.stage)
        if not ok:
            raise _stage_failure(detail)
        return {"result": detail}

    @reg.command("stage_delete", params=StageRef)
    def stage_delete(p: StageRef):
        if _lease_on(p.project, p.stage):
            raise HandlerError("conflict", f"{p.stage} is open in the review "
                                           "scratchpad — finish there first")
        ok, detail = work.stage_delete(project=p.project, stage=p.stage)
        if not ok:
            raise _stage_failure(detail)
        return {"result": detail}

    @reg.command("task_line_delete", params=TaskLineDelete)
    def task_line_delete(p: TaskLineDelete):
        """Delete one task row by its line id. NOT `task_delete`: that name
        is the board's act (by label, vori/session.py) and the two must
        never share one. Replies with the undo payload."""
        ok, got = work.task_line_delete(project=p.project, task_line_id=p.task_line_id)
        if not ok:
            low = str(got).lower()
            code = "conflict" if ("conflict" in low or "on the board" in low) \
                else "not_found" if low.startswith("no ") or " has no " in low else "invalid"
            raise HandlerError(code, str(got))
        return got

    #: (project, line id) -> when its note was last sent, so a double click
    #: does not put two identical requests in front of Ginu
    sent_requests: dict[tuple[str, str], float] = {}
    REQUEST_DEDUP_S = 30.0

    @reg.command("task_run_request", params=TaskRunRequest)
    def task_run_request(p: TaskRunRequest):
        """Run / Run next, through Ginu: deliver a bracketed note naming the
        project, the task line and its stated dependencies to the main
        conversation instead of spawning. Ginu decides — run, queue or park
        — and says so; the row shows the outcome from the board. Replies
        `{status: 'sent_to_ginu', title, dependencies}` for the screen, or
        `already_sent` inside the dedup window."""
        if deliver_note is None:
            raise HandlerError("unavailable", "Ginu's conversation is not wired")
        ok, got = work.task_run_request(project=p.project, task_line_id=p.task_line_id)
        if not ok:
            low = str(got).lower()
            raise HandlerError("not_found" if low.startswith("no ") or " has no " in low
                               else "invalid", str(got))
        key = (p.project, p.task_line_id)
        now = time.time()
        if now - sent_requests.get(key, 0.0) < REQUEST_DEDUP_S:
            return {"status": "already_sent", "title": got["title"],
                    "dependencies": got["dependencies"]}
        sent, why = deliver_note(got["note"])
        if not sent:
            raise HandlerError("unavailable", why or "Ginu could not be reached")
        sent_requests[key] = now
        return {"status": "sent_to_ginu", "title": got["title"],
                "dependencies": got["dependencies"]}

    @reg.command("note_edit", params=NoteEdit)
    def note_edit(p: NoteEdit):
        """edit note ›: the definition note itself on the review surface
        with the lease — Monaco on the raw file, accept commits it."""
        if review_open is None:
            raise HandlerError("unavailable", "the review surface is not wired")
        root = p.scope.split("/", 1)[0]
        name = "product.md" if root == "products" else "project.md"
        if not work.vault.exists(f"{p.scope}/{name}"):
            raise HandlerError("not_found", f"no such scope: {p.scope}")
        return _or_raise(review_open(p.scope, name), code="conflict")

    @reg.command("stream_done", params=StreamDone)
    def stream_done_cmd(p: StreamDone):
        """The register row's remove control (0035): closes the entry
        through the same `_stream_done` the CLI's `work stream done
        <name>` reaches, file and slug kept. A screen click is the USER's
        act: recorded with actor "user", never as the session's judgement
        (no "you closed it on your own judgement" receipt), and only ever
        the one named row."""
        if stream_done is None:
            raise HandlerError("unavailable", "the work register is not wired")
        # One click closes the one row it names. An empty or blank name must
        # never fall through to the CLI's "no name = the active stream".
        name = (p.name or "").strip()
        if not name:
            raise HandlerError("invalid", "stream_done wants the name of the one stream to close")
        result = stream_done(name, p.why, False, actor="user")
        if not result.get("ok"):
            raise HandlerError("not_found", str(result.get("error") or "could not close that stream"))
        return {k: v for k, v in result.items() if k != "ok"}
