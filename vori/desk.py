"""The desk store: vori's own git repo for what lanes produce.

Separate from the vault (memory) on purpose — the vault holds what vori
knows, the desk holds what it made. Every git call goes through
`storage/git.py`. Reading never needs the desk to exist: a missing desk is
an empty desk to every reader.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from .storage import git, paths
from .storage.vault import commit_message
from .storage.writer import WriteRefused

logger = logging.getLogger(__name__)


class DeskUnavailable(RuntimeError):
    """The desk cannot be created or opened (git missing, unwritable home)."""


_README = """# The desk

This is Ginu's desk: a git repository Ginu owns, where the work its
background lanes produce is kept — notes, drafts, logs and other
deliverables, grouped by project or product.

It is separate from vori's memory, which lives in its own repository (the
vault). Nothing here is memory, and nothing in memory is written here.
"""
_GITIGNORE = ".DS_Store\nThumbs.db\n"
# Notes stay byte-identical across platforms.
_GITATTRIBUTES = "* -text\n"


def ensure() -> Path:
    """Create the desk on first use; on later calls only verify. Idempotent."""
    root = paths.desk()
    if (root / ".git").exists():
        if git.version() is None:
            raise DeskUnavailable("install git first")
        return root
    if git.version() is None:
        raise DeskUnavailable("install git first")
    try:
        root.mkdir(parents=True, exist_ok=True)
        git._run(root, "init", "-q", "-b", "main")
        git.config_set(root, "commit.gpgsign", "false")
        if sys.platform == "win32":
            git.config_set(root, "core.longpaths", "true")
            git.config_set(root, "core.autocrlf", "false")
        for name, text in (("README.md", _README), (".gitignore", _GITIGNORE),
                           (".gitattributes", _GITATTRIBUTES)):
            (root / name).write_text(text, encoding="utf-8", newline="")
        git.add(root)
        git.commit(root, "desk: create")
    except (OSError, git.GitError) as e:
        raise DeskUnavailable(f"could not create the desk at {root}: {e}") from e
    return root


class DeskWriteRefused(WriteRefused):
    """The desk writer rejected a path before anything touched disk."""


def _check_rel(root: Path, rel: str) -> Path:
    """The mirror of `VaultWriter._check_path`: refuse anything that is not
    a plain path inside the desk, and anything that lands in the vault."""
    p = Path(rel)
    if not rel or p.is_absolute() or p.drive or ".." in p.parts:
        raise DeskWriteRefused(f"path escapes the desk: {rel}")
    if ".git" in p.parts:
        raise DeskWriteRefused(f"path touches .git: {rel}")
    target = root / p
    # resolve symlinks through the existing part of the path, so a link
    # inside the desk cannot carry a write into the vault or out of the desk
    real = target.resolve()
    vault_root = paths.vault().resolve()
    if real == vault_root or vault_root in real.parents:
        raise DeskWriteRefused(f"path is inside the vault: {rel}")
    if root.resolve() not in real.parents:
        raise DeskWriteRefused(f"path escapes the desk: {rel}")
    return target


def write(rel: str, text: str, *, actor: str, subject: str) -> str:
    """Write one file into the desk and commit it; returns the commit hash.

    Raises `DeskWriteRefused` (a `WriteRefused`) for a path outside the desk
    or inside the vault, and `DeskUnavailable` when the desk cannot be made.
    """
    root = ensure()
    target = _check_rel(root, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        target.write_text(text, encoding="utf-8", newline="")
        git.add(root, [Path(rel).as_posix()])
        return git.commit(root, commit_message(subject, actor=actor))
    except (OSError, git.GitError) as e:
        try:
            git.checkout_paths(root, [Path(rel).as_posix()])
            git.clean_paths(root, [Path(rel).as_posix()])
        except Exception:
            pass
        raise DeskUnavailable(f"desk write failed: {e}") from e


# ── importing ~/.vori/notes (design §7.2) ─────────────────────────────────

# Machine state moved to state/runtime by the boot migration; never a deliverable.
_RUNTIME_NAMES = ("continuity.md", "session.md")


def project_slugs() -> list[str]:
    """The vault's project slugs, read straight off disk — the same rule as
    `Work._slugs("projects")`, without needing a running session."""
    try:
        return sorted(p.name for p in (paths.vault() / "projects").iterdir()
                      if p.is_dir() and (p / "project.md").exists())
    except OSError:
        return []


def _is_runtime(name: str) -> bool:
    return name in _RUNTIME_NAMES or (name.startswith("session.md.")
                                      and name.endswith(".tmp"))


def _dest_dir(name: str, slugs: list[str]) -> str:
    # longest slug first so `foo-bar` wins over `foo` when both match
    for slug in sorted(slugs, key=lambda s: (-len(s), s)):
        if slug in name:
            return f"projects/{slug}/imported"
    return "loose/imported-notes"


def _files_under(p: Path) -> list[Path]:
    return [p] if p.is_file() else sorted(f for f in p.rglob("*") if f.is_file())


def plan_import(src: Path, slugs: list[str]) -> list[tuple[Path, str]]:
    """Every top-level entry of `src` (files and whole directories) mapped to
    its desk-relative destination. Deterministic; touches nothing."""
    try:
        entries = sorted(src.iterdir())
    except OSError:
        return []
    return [(e, f"{_dest_dir(e.name, slugs)}/{e.name}")
            for e in entries if not _is_runtime(e.name)]


def _pairs(plan: list[tuple[Path, str]]) -> list[tuple[Path, str]]:
    """The plan flattened to one (source file, desk path) pair per file."""
    out = []
    for entry, dst in plan:
        if entry.is_file():
            out.append((entry, dst))
        else:
            out += [(f, f"{dst}/{f.relative_to(entry).as_posix()}")
                    for f in _files_under(entry)]
    return out


def _on_main(root: Path, rel: str) -> str:
    """The blob id of `rel` on the desk's `main`, or '' when absent."""
    return git._run(root, "rev-parse", "-q", "--verify", f"main:{rel}",
                    check=False).strip()


def _twin_problems(root: Path, pairs: list[tuple[Path, str]]) -> list[str]:
    bad = []
    for src, rel in pairs:
        want = _on_main(root, rel)
        if not want:
            bad.append(f"missing on desk main: {rel}")
        elif git._run(root, "hash-object", "--", str(src)).strip() != want:
            bad.append(f"differs from desk main: {rel}")
    return bad


def import_tree(src: Path, *, apply: bool = False, retire: bool = False,
                slugs: list[str] | None = None) -> dict:
    """Import `src` (the old `~/.vori/notes`) into the desk, one commit.

    Dry run by default: returns the `src → dst` mapping and writes nothing
    (the desk is not even created). `apply` copies and commits; sources are
    left in place. `retire` (with `apply`) then removes a source only after
    every one of its files is verified byte-identical on desk `main`, and
    removes nothing at all when any one is missing or differs.
    """
    slugs = project_slugs() if slugs is None else slugs
    plan = plan_import(src, slugs)
    pairs = _pairs(plan)
    mapping = [{"src": str(e), "dst": d} for e, d in plan]
    touched = [rel for _, rel in pairs]
    reply: dict = {"ok": True, "applied": False, "retired": False,
                   "mapping": mapping, "files": len(pairs)}
    if retire and not apply:
        return {**reply, "ok": False, "error": "--retire needs --apply"}
    if any(Path(r).parts[:1] == ("docs",) for r in touched):
        return {**reply, "ok": False,
                "error": "refused: the import would touch docs/"}
    if not apply:
        return reply
    root = ensure()
    conflicts = []
    for s, rel in pairs:
        t = _check_rel(root, rel)
        if t.exists() and t.read_bytes() != s.read_bytes():
            conflicts.append(rel)
    if conflicts:
        return {**reply, "ok": False,
                "error": "refused: differing files already on the desk: "
                         + ", ".join(conflicts)}
    new = [(s, rel) for s, rel in pairs if not (root / rel).exists()]
    if new:
        try:
            for s, rel in new:
                t = root / rel
                t.parent.mkdir(parents=True, exist_ok=True)
                t.write_bytes(s.read_bytes())
            git.add(root, [rel for _, rel in new])
            reply["commit"] = git.commit(root, commit_message(
                f"desk: import ~/.vori/notes ({len(new)} files)",
                actor="taskctl"))
        except (OSError, git.GitError) as e:
            raise DeskUnavailable(f"desk import failed: {e}") from e
    reply["applied"] = True
    if retire:
        bad = _twin_problems(root, pairs)
        if bad:
            return {**reply, "ok": False, "error": "refused to retire: "
                    + "; ".join(bad)}
        import shutil
        for entry, _ in plan:
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        reply["retired"] = True
    return reply
