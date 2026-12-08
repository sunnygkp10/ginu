"""Where a lane runs: one resolver from a task's binding to a store.

A lane is cut either from a user repo (`store="repo"`) or from vori's own
desk (`store="desk"`). Which one is a pure function of the binding —
explicit `--repo`/`--store`, the project's own `repo:` link, the product's
repo artifact, then the role's mandate — and never of the folder vori was
launched from (workspace-boundaries design §2). The one folder that counts
is the CALLER's: the shell that ran `taskctl spawn`, passed in explicitly
and used only when no binding names a repo. `resolve` reads `Work` and
asks git whether a path is a work tree; it never looks at the process cwd or
`CFG.WORKDIR`, never creates anything, and the only thing it ever writes
is a `match_remotes` hit back into the artifact path map, so the next
answer is the same one (§2.4).

The active stream does not bind a repo (decision D1): the caller passes a
project only when one was named — by task line, `--project`, or an
explicit `--stream`.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import delivery, roles
from .storage import paths

REPO = "repo"
DESK = "desk"
STORES = (REPO, DESK)

ASK_WHICH_REPO = "Which repo should this go in?"


@dataclass(frozen=True)
class Placement:
    store: str = ""           # "repo" | "desk"
    repo: str = ""            # absolute git root the worktree is cut from
    scope: str = ""           # "" for repo; "projects/<slug>" | "products/<slug>" | "loose"
    repo_identity: str = ""   # artifact identity or "" — never a path (F7)
    display: str = ""         # artifact name, else folder basename (B9)
    source: str = ""          # "explicit" | "project" | "product" | "role" | "caller"
    reference_repo: str = ""  # the linked repo a desk lane may READ (B4)
    ask: str = ""             # C2 question: refuse and ask
    refusal: str = ""         # hard refusal: nothing is spawned

    @property
    def workdir_rel(self) -> str:
        """Where inside the worktree the lane works: the scope folder on
        the desk (design §1.3), the worktree root in a user repo."""
        return self.scope if self.store == DESK else ""


@dataclass(frozen=True)
class _Link:
    """A repo the binding names, before (or after) it reached a clone."""
    identity: str
    name: str
    owner: str        # product or project slug the link hangs off
    path: str         # local clone, or "" when not on this machine
    source: str       # "project" | "product"


def _under(path: str, root: Path) -> bool:
    try:
        real = Path(path).resolve()
        r = root.resolve()
    except OSError:
        return False
    return real == r or r in real.parents


def _git_root(path: str) -> str:
    """The main repository `path` belongs to, or "" when it is not an
    existing git work tree."""
    if not path or not os.path.isdir(path):
        return ""
    return delivery.repo_root_of(path)


def _repo_artifacts(work, product: str) -> list[dict]:
    p = work.product(product) if product else None
    if not p:
        return []
    return [a for a in p["artifacts"] if a.get("kind") == "repo"]


def resolve_clone(work, *, product: str, identity: str, project: str = "") -> str:
    """The local git root a repo identity lives at on this machine, or "".

    The artifact path map first (the product's key, then the project's own
    D2 key), then `match_remotes`; either answer must be an existing git
    work tree. A `match_remotes` hit is written back through the map so
    the answer is stable (B7)."""
    mapped = work.artifact_paths()
    candidates = []
    if product:
        candidates.append(mapped.get(work._akey(product, identity), ""))
    if project:
        candidates.append(mapped.get(work._project_repo_key(project, identity), ""))
    for c in candidates:
        root = _git_root(c)
        if root:
            return root
    found = _git_root(work.match_remotes(identity))
    if found:
        if product:
            work.map_artifact(product, identity, found)
        elif project:
            work.map_project_repo(project, identity, found)
    return found


def _linked(work, project: str, product: str) -> tuple[_Link | None, list[str]]:
    """The repo this binding links, or (None, the names to choose between)
    when the product has several repo artifacts and the project does not
    say which. (None, []) means nothing is linked."""
    arts = _repo_artifacts(work, product)
    if project:
        identity = str((work.project(project) or {}).get("repo") or "")
        if identity:
            name = next((str(a.get("name") or "") for a in arts
                         if a.get("identity") == identity), "")
            return _Link(identity, name, product or project,
                         resolve_clone(work, product=product,
                                       identity=identity, project=project),
                         "project"), []
    if len(arts) == 1:
        a = arts[0]
        identity = str(a.get("identity") or "")
        return _Link(identity, str(a.get("name") or ""), product,
                     resolve_clone(work, product=product, identity=identity),
                     "product"), []
    if len(arts) > 1:
        # 0035: several candidates and nothing chose one is not an answer;
        # the first one is never assumed
        return None, [str(a.get("name") or a.get("identity") or "") for a in arts]
    return None, []


def _scope(project: str, product: str) -> str:
    if project:
        return f"projects/{project}"
    if product:
        return f"products/{product}"
    return "loose"


def _display(link: _Link | None, path: str) -> str:
    if link is not None and link.name:
        return link.name
    return os.path.basename(os.path.normpath(path)) if path else ""


def _identity_of_path(work, root: str) -> str:
    """The artifact identity an explicit `--repo` folder is registered
    under, or "" — so a lane named by path still records its identity."""
    want = os.path.realpath(root)
    for key, p in work.artifact_paths().items():
        if not p or os.path.realpath(p) != want:
            continue
        # `product/identity`, or D2's `projects/<slug>/identity`
        parts = key.split("/", 2 if key.startswith("projects/") else 1)
        return parts[-1]
    return ""


def _caller_repo(cwd: str, vault: Path, desk: str) -> str:
    """The git root the invoking shell stood in, or "" — never the vault
    or the desk, which are vori's own."""
    root = _git_root(os.path.abspath(cwd)) if cwd else ""
    if not root or _under(root, vault) or _under(root, Path(desk)):
        return ""
    return root


def _is_choice(work, product: str, root: str) -> bool:
    """Is `root` the clone of one of the product's repo artifacts?"""
    want = os.path.realpath(root)
    for a in _repo_artifacts(work, product):
        clone = resolve_clone(work, product=product, identity=str(a.get("identity") or ""))
        if clone and os.path.realpath(clone) == want:
            return True
    return False


def resolve(*, mandate: str, explicit_store: str = "", explicit_repo: str = "",
            project: str = "", product: str = "", work=None,
            caller_cwd: str = "") -> Placement:
    """Decide where a lane runs. First hit wins (design §2.3):

    1. `--repo <path>` → that repo.
    2. `--store desk` → the desk; `--store repo` must reach a repo below.
    3. The project's own `repo:` link (beats the product's, B2).
    4. The product's only repo artifact (B3); several and no project
       choice → ask which.
    5. The caller's own folder, when `taskctl` ran inside a git repo and
       nothing above bound one (several repo artifacts: only when the
       folder is one of them).
    6. The mandate: READ_ONLY → the desk, with any linked clone as its
       read-only reference (B4/C1); otherwise ask (C2/C3).

    A refusal or an ask means nothing is spawned. No answer is ever under
    the vault (H3), and the launch folder is never an input."""
    mandate = mandate or roles.CODE
    explicit_store = (explicit_store or "").strip().lower()
    explicit_repo = (explicit_repo or "").strip()
    project = (project or "").strip()
    product = (product or "").strip()
    vault = paths.vault()
    desk = str(paths.desk())

    if explicit_store and explicit_store not in STORES:
        return Placement(refusal=f"--store must be repo or desk, not {explicit_store!r}")
    if explicit_repo and explicit_store == DESK:
        return Placement(refusal="--repo and --store desk contradict each other — pick one")

    if project or product:
        if work is None:
            return Placement(refusal="the project vault is unavailable — cannot resolve where this runs")
        if project:
            p = work.project(project)
            if p is None:
                return Placement(refusal=f"no project called {project!r}")
            product = product or str(p.get("product") or "")
        if product and work.product(product) is None:
            return Placement(refusal=f"no product called {product!r}")
    scope = _scope(project, product)

    if explicit_repo:
        path = os.path.abspath(os.path.expanduser(explicit_repo))
        root = _git_root(path)
        if not root:
            return Placement(refusal=f"{explicit_repo} is not a git repository")
        if _under(root, vault):
            return Placement(refusal="that is Ginu's memory — no lane runs there")
        identity = _identity_of_path(work, root) if work is not None else ""
        return Placement(store=REPO, repo=root, repo_identity=identity,
                         display=os.path.basename(root), source="explicit")

    link, choices = (_linked(work, project, product)
                     if (project or product) and work is not None else (None, []))
    if link is not None and link.path and _under(link.path, vault):
        return Placement(refusal="that is Ginu's memory — no lane runs there")

    def on_desk(source: str) -> Placement:
        return Placement(store=DESK, repo=desk, scope=scope,
                         repo_identity=link.identity if link else "",
                         display="desk", source=source,
                         reference_repo=link.path if link else "")

    if explicit_store == DESK:
        return on_desk("explicit")
    wants_repo = explicit_store == REPO or mandate != roles.READ_ONLY
    if not wants_repo:
        return on_desk("role")
    if link is not None and link.path:
        return Placement(store=REPO, repo=link.path, repo_identity=link.identity,
                         display=_display(link, link.path),
                         source="explicit" if explicit_store else link.source)
    if link is not None:
        # B7: linked, not cloned here — never a fallback to anywhere else
        return Placement(refusal=(
            f"{link.name or link.identity} is linked to {link.owner}, "
            f"but not on this machine"))
    here = _caller_repo(caller_cwd, vault, desk)
    if here and (not choices or _is_choice(work, product, here)):
        return Placement(store=REPO, repo=here,
                         repo_identity=_identity_of_path(work, here) if work is not None else "",
                         display=os.path.basename(here), source="caller")
    if choices:
        return Placement(ask=f"Which repo for {project or product}? "
                             + " or ".join(choices) + "?")
    return Placement(ask=ASK_WHICH_REPO)


# ── C2: answering "which repo?" ──────────────────────────────────────────

DESK_WORDS = {"desk", "the desk", "on the desk", "do it on the desk"}
_NEW_RE = re.compile(r"^(?:a\s+)?new(?:\s+one|\s+repo)?\s+(?:at|in)\s+(.+)$", re.I)


def options_for(ask: str) -> list[str]:
    """The answers a placement question takes, as a person reads them."""
    if ask.startswith("Which repo for "):
        named = ask[len("Which repo for "):].split("? ", 1)[-1].rstrip("?")
        return named.split(" or ") + ["desk"]
    return ["the path of an existing git folder", "new one at <path>", "desk"]


def binding_of(rec, work) -> tuple[str, str]:
    """(project, product) a record is bound to — its task line's project,
    else its placement-only project, else an EXPLICIT stream's project
    (never the active stream, D1); the product is `--product` or the
    project's own."""
    project = ""
    if rec.task_line_id and work is not None:
        project = work.project_of_line(rec.task_line_id) or ""
    project = project or rec.place_project
    if not project and rec.stream and rec.stream_source == "explicit":
        from . import streams
        s = streams.find(rec.stream, streams.all())
        project = s.project if s is not None else ""
    product = rec.place_product
    if not product and project and work is not None:
        product = str((work.project(project) or {}).get("product") or "")
    return project, product


def _identity_for(root: str) -> str:
    """How a newly linked folder is named: its `origin` remote, else its
    folder name — never its path (F7)."""
    url = delivery._git(root, "remote", "get-url", "origin")
    return (url or "").strip() or os.path.basename(os.path.normpath(root))


def _link(work, root: str, project: str, product: str) -> tuple[bool, str]:
    """Remember the answer as a link (C4), not a preference."""
    identity = _identity_for(root)
    if product:
        p = work.product(product)
        if p is None:
            return False, f"no product called {product!r}"
        if not any(a.get("identity") == identity for a in p["artifacts"]):
            ok, why = work.artifact_add(product=product, kind="repo",
                                        identity=identity, actor="vori")
            if not ok:
                return False, why
        work.map_artifact(product, identity, root)
        # several repos on the product: the project must say which is its own
        if project and len(_repo_artifacts(work, product)) > 1:
            ok, why = work.project_edit(slug=project, repo=identity)
            if not ok:
                return False, why
        return True, f"linked {os.path.basename(root)} to {product}"
    ok, why = work.project_edit(slug=project, repo=identity)
    if not ok:
        return False, why
    work.map_project_repo(project, identity, root)
    return True, f"linked {os.path.basename(root)} to {project}"


def answer_repo_question(rec, text: str, work) -> tuple[bool, str]:
    """Apply a person's answer to C2's question to `rec` and Work.

    - an existing git folder → linked as a `repo` artifact and mapped
      (on the product; or the project's own link for a productless one)
    - "new one at <path>" → `git init -b main` there, a first commit in
      the user's own git identity, then the same link
    - "desk" → this task alone runs on the desk; nothing is remembered
    - for "Which repo for X? A or B?", naming A sets the project's `repo:`

    A task with no project and no product has nowhere to keep a link: the
    folder becomes this task's own `--repo`, and nothing is remembered.
    Returns (ok, what happened) — not ok means ask again, with that text.
    """
    from .storage import git

    t = (text or "").strip().strip("'\"")
    low = t.lower().rstrip(".!")
    if low in DESK_WORDS:
        rec.place_store = DESK
        return True, "on the desk"

    project, product = binding_of(rec, work)
    for a in _repo_artifacts(work, product):
        if low in (str(a.get("name") or "").lower(), str(a.get("identity") or "").lower()):
            if not project:
                return False, "there's no project to remember that choice on — give a folder or say desk"
            ok, why = work.project_edit(slug=project, repo=str(a["identity"]))
            return (True, f"{project} now builds in {a.get('name') or a['identity']}") \
                if ok else (False, why)

    m = _NEW_RE.match(t)
    path = os.path.expanduser(m.group(1).strip() if m else t)
    if not os.path.isabs(path):
        return False, "give the full path of the folder (or say desk)"
    if _under(path, paths.vault()):
        return False, "that is Ginu's memory — no lane runs there"
    if m:
        if os.path.isdir(path) and os.listdir(path) and not _git_root(path):
            return False, f"{path} already has files in it — pick an empty or new folder"
        if not _git_root(path):
            try:
                os.makedirs(path, exist_ok=True)
                git._run(Path(path), "init", "-q", "-b", "main")
                git.commit(Path(path), "Initial commit")
            except (OSError, git.GitError) as e:
                return False, f"couldn't make a repository at {path}: {e}"
    root = _git_root(path)
    if not root:
        return False, (f"{path} isn't a git repository — say "
                       f"'new one at {path}' to make it one")
    if not project and not product:
        rec.place_repo = root
        return True, f"in {os.path.basename(root)}, this once"
    return _link(work, root, project, product)
