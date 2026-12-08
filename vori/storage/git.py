"""Thin subprocess wrapper around the `git` binary (storage spec §3.3, §12).

Shelling out is a decision, not a shortcut (D-ST-13): one fewer native
dependency than pygit2/dulwich, and the binary's presence and version are
checked once at startup (§6.1). Every function takes the repo path
explicitly — the wrapper holds no state — and raises `GitError` with the
command and stderr on failure, so callers never parse a return code.
"""
from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

from .. import winproc

logger = logging.getLogger(__name__)

#: Minimum supported git (spec §16 default).
MIN_VERSION = (2, 30)


class GitError(RuntimeError):
    """A git command failed; carries the command and stderr."""

    def __init__(self, args: list[str], code: int, stderr: str):
        super().__init__(f"git {' '.join(args)} failed ({code}): {stderr.strip()}")
        self.args_run = args
        self.code = code
        self.stderr = stderr


#: This was the only `subprocess.run` in the package with no `timeout=`
#: (graceful-failure audit G9, §1 #9) — called on the boot path
#: (`bootstrap._check_git`, `_repair_dirty`, the seed commit) and on the
#: vault-writer's own asyncio loop for every later memory write. A global
#: `core.hooksPath` hook, a vault on a stalled network drive, or a Windows
#: credential prompt would otherwise hang boot, or every write after it,
#: with no way out. 30s is generous for a local-repo operation and still
#: short enough that a genuinely stuck call surfaces as a `GitError` inside
#: one turn rather than as a session that looks merely slow.
_TIMEOUT_S = 30.0


def _run(repo: Path | None, *args: str, check: bool = True) -> str:
    cmd = ["git"]
    if repo is not None:
        cmd += ["-C", str(repo)]
    # Disabled for every call vori makes, not only the commit path: any git
    # subcommand can run a hook (`pre-commit`, `post-checkout`, ...), and a
    # global `core.hooksPath` is a machine-wide setting vori's own bookkeeping
    # on its private vault repo has no business triggering or waiting on.
    cmd += ["-c", "core.hooksPath="]
    cmd += list(args)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=_TIMEOUT_S,
                              creationflags=winproc.creationflags())
    except subprocess.TimeoutExpired as e:
        raise GitError(list(args), -1,
                       f"timed out after {_TIMEOUT_S:g}s") from e
    if check and proc.returncode != 0:
        raise GitError(list(args), proc.returncode, proc.stderr)
    return proc.stdout


def version() -> tuple[int, int] | None:
    """(major, minor) of the git on PATH, or None when git is absent."""
    try:
        out = _run(None, "--version")
    except (FileNotFoundError, GitError):
        return None
    m = re.search(r"(\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else None


def init(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run(repo, "init", "-q")


def config_set(repo: Path, key: str, value: str) -> None:
    """Repo-local config only — never touch the user's global identity (§2.3)."""
    _run(repo, "config", key, value)


def status_porcelain(repo: Path) -> str:
    # -uall lists individual untracked files rather than collapsing an
    # untracked directory to `dir/` — recovery needs real file names.
    return _run(repo, "status", "--porcelain", "-uall")


def add(repo: Path, paths: list[str] | None = None) -> None:
    _run(repo, "add", "-A", "--", *(paths or ["."]))


#: Used ONLY when git itself can resolve no identity for a repo. Passed as
#: per-command `-c` flags; never written to any repo's config.
FALLBACK_IDENTITY = ("vori", "vori@localhost")


def identity_args(repo: Path | str) -> list[str]:
    """`-c` flags that supply a commit identity, or [] when git has one.

    A commit the harness makes on a user's behalf is authored by whoever git
    would resolve for that repository (repo config, then global, then env).
    Only when git resolves nothing at all do we fall back to the vori
    identity, and that fallback is logged. Nothing is ever written to config.
    """
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        try:
            _run(Path(repo), "var", var)
            ok = True
        except (GitError, OSError):
            ok = False
        if not ok:
            name, email = FALLBACK_IDENTITY
            logger.warning("git has no identity for %s; committing as %s <%s>",
                           repo, name, email)
            return ["-c", f"user.name={name}", "-c", f"user.email={email}"]
    return []


def commit(repo: Path, message: str) -> str:
    """Commit staged changes; returns the new HEAD hash."""
    _run(repo, *identity_args(repo), "commit", "-q", "--allow-empty",
         "-m", message)
    return rev_parse(repo, "HEAD")


def rev_parse(repo: Path, ref: str = "HEAD") -> str:
    return _run(repo, "rev-parse", ref).strip()


def is_ancestor(repo: Path, maybe_ancestor: str, of: str = "HEAD") -> bool:
    try:
        _run(repo, "merge-base", "--is-ancestor", maybe_ancestor, of)
        return True
    except GitError:
        return False


def diff_names(repo: Path, since: str, until: str = "HEAD",
               pathspec: str | list[str] | None = None) -> list[tuple[str, str]]:
    """`git diff --name-status since..until` → [(status, path)]."""
    args = ["diff", "--name-status", f"{since}..{until}"]
    if pathspec:
        args += ["--", *([pathspec] if isinstance(pathspec, str) else pathspec)]
    out = _run(repo, *args)
    rows: list[tuple[str, str]] = []
    for line in out.splitlines():
        if not line.strip():
            continue
        status, _, path = line.partition("\t")
        # renames come as R<sim>\told\tnew — both sides matter to a
        # consumer keyed by path: the old entry dies, the new one appears
        if status.startswith("R"):
            old, _, new = path.partition("\t")
            rows.append(("D", old))
            rows.append(("A", new))
            continue
        rows.append((status[:1], path))
    return rows


def log(repo: Path, path: str | None = None, *, follow: bool = False,
        fmt: str = "%H%x1f%an%x1f%aI%x1f%B%x1e", max_count: int | None = None) -> str:
    args = ["log", f"--format={fmt}"]
    if max_count:
        args.append(f"-n{max_count}")
    if path:
        if follow:
            args.append("--follow")
        args += ["--", path]
    return _run(repo, *args)


def show(repo: Path, commit_hash: str) -> str:
    return _run(repo, "show", commit_hash)


def show_commit(repo: Path, commit_hash: str,
                fmt: str = "%aI%x1f%B") -> str:
    """A commit's own metadata — `git show -s`, no diff. Reading a
    unified diff is not the same task as reading what a commit *says*
    (memory brief 2, dreamer readability): a caller that wants the
    message and trailers without the patch body uses this instead of
    `show()`."""
    return _run(repo, "show", "-s", f"--format={fmt}", commit_hash)


def show_path(repo: Path, rev: str, path: str) -> str:
    """A file's content at a revision — `git show <rev>:<path>`, the
    result rather than the edit. Raises `GitError` when the path did not
    exist at that revision (e.g. it was added or removed by the commit)."""
    return _run(repo, "show", f"{rev}:{path}")


def changed_paths(repo: Path, commit_hash: str) -> list[tuple[str, str]]:
    """Paths one commit touched — `diff_names` scoped to a single commit
    rather than a range."""
    return diff_names(repo, f"{commit_hash}^", commit_hash)


def checkout_paths(repo: Path, paths: list[str]) -> None:
    """Discard working-tree changes to tracked paths (rollback, §3.3 step 5)."""
    _run(repo, "checkout", "--", *paths, check=False)


def clean_paths(repo: Path, paths: list[str]) -> None:
    """Remove untracked files at the given paths (rollback, §3.3 step 5)."""
    _run(repo, "clean", "-f", "-q", "--", *paths, check=False)


def fsck_ok(repo: Path) -> bool:
    try:
        _run(repo, "fsck", "--no-progress")
        return True
    except (GitError, FileNotFoundError):
        return False
