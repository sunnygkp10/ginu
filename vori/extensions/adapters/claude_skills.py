"""The Claude-Code adapter for Skills (implementation task 16 `skillsync`).

The vault holds the skill (`extensions/skills/<slug>/SKILL.md`, decision 4
and `vori/extensions/skills.py`); the CLI reads `~/.claude/skills/<slug>/`.
This module is the one-way street between them: it **renders** the vault's
copy out to the CLI's directory and never reads anything back. Nothing in
`vori/` may import a vendor path except through here.

**What gets written.** The native-only form of the skill: the frontmatter
minus the `vori:` block — native keys and third-party passthrough copied
byte-for-byte out of `parse()`'s raw spans — then the body, then every
resource file that sits beside the `SKILL.md` in the vault. The CLI never
sees vori's envelope, because the envelope is vori's bookkeeping and an
unknown key in a vendor's frontmatter is a liability, not a feature.

**Pausing takes the directory off the CLI's search path.** The CLI has no
"disabled" state for a skill, so `enabled: false` removes the synced copy
while the vault original stays exactly where it was. That is what keeps
PR-19's *everything pauses* guarantee true without depending on how the CLI
treats a dot-directory or a stray key. Deleting the vault copy removes the
synced copy the same way, by the same code path — `sync_one` reconciles one
slug from whatever the vault says right now, so create, edit, enable,
disable and delete are all the same call.

**Ownership, stated once because pruning depends on it.** A synced directory
whose slug the vault manages is vori's projection and holds exactly what the
vault holds — a file no longer in the vault is removed from the projection.
A directory whose slug the vault does *not* manage is somebody else's skill
and is never read, written, pruned or deleted, not even by `resync_all()`.
There are seven hand-written skills in the real `~/.claude/skills` on this
machine; the boundary is not theoretical.

*Consequence for task 17:* `ext skill adopt` must copy the whole found
directory into the vault, resources included. Adopting only the `SKILL.md`
of a skill that already lives in `~/.claude/skills` would make the vault the
authority on a directory whose resources it does not have, and the first
sync would then prune them — and `~/.claude/skills` is not a git repo, so
that delete is final.

**The root is injectable** (`VORI_CLAUDE_SKILLS`, or `root=` at
construction), resolved per call in the same discipline `storage/paths.py`
uses for `VORI_HOME`. It lives here rather than in `paths.py` because that
module is the single resolution point for *vori's own* store, and a vendor's
directory is precisely not that. Tests must always point it somewhere
temporary: this adapter deletes directories, and the real one has the user's
own skills in it.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Callable, Iterable

from ...storage import paths as storage_paths
from ...storage.vault import Vault
from .. import index as ext_index
from .. import skills as skills_area

#: The environment override, exactly parallel to `VORI_HOME`.
ENV_ROOT = "VORI_CLAUDE_SKILLS"

#: What one `sync_one` call did, in the words a caller can log or show.
SYNCED = "synced"
REMOVED = "removed"
ABSENT = "absent"

#: A vault path that belongs to a skill: `extensions/skills/<slug>/...`.
#: Anything shallower (the directory itself) names no slug and is ignored.
_SKILL_PATH_RE = re.compile(r"^extensions/skills/([^/]+)/.+")

_SKILL_FILE = "SKILL.md"


def skills_root() -> Path:
    """`~/.claude/skills`, or `VORI_CLAUDE_SKILLS` when set.

    Resolved per call rather than cached at import, for the reason
    `storage/paths.py` gives: a module-level constant captured at import
    time is exactly the hidden global that makes a test — or an embedded
    second instance — write somewhere nobody asked for.
    """
    override = os.environ.get(ENV_ROOT)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".claude" / "skills"


def native_text(parsed: skills_area.ParsedSkill) -> str:
    """The bytes the CLI gets: frontmatter without the `vori:` block, then
    the body.

    `parse()` has already dropped `vori` from `order` and `raw`, and every
    remaining span is that key's exact original text — so this is a copy,
    not a re-serialisation, and a third party's `argument-hint: "[x]"`
    reaches the CLI quoted the way its author wrote it.
    """
    fm = "".join(parsed.raw[k] for k in parsed.order).rstrip("\n")
    body = parsed.body.rstrip()
    if not fm:
        return f"{body}\n"
    return f"---\n{fm}\n---\n\n{body}\n"


def slugs_touched(paths: Iterable[str]) -> list[str]:
    """The skill slugs a vault write touched, in first-seen order. Used by
    the post-commit hook so one commit that rewrote a `SKILL.md` and three
    resources syncs the slug once, not four times."""
    out: list[str] = []
    for rel in paths:
        m = _SKILL_PATH_RE.match(str(rel).replace(os.sep, "/"))
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


class ClaudeSkills:
    """The adapter. Reads one vault, writes one skills root.

    `problems` collects what went wrong, because `VaultWriter`'s post-commit
    hooks are deliberately exception-swallowing (`writer.py:126-129`) — a
    sync that failed would otherwise be silent, and a skill the user thinks
    is live but the CLI cannot see is the worst outcome this module has.
    """

    def __init__(self, *, vault: Vault, root: Path | None = None):
        self.vault = vault
        self._root = Path(root) if root is not None else None
        self.problems: list[str] = []

    @property
    def root(self) -> Path:
        """The skills directory. An injected root wins; otherwise resolved
        per read, so setting `VORI_CLAUDE_SKILLS` after construction still
        works the way `VORI_HOME` does."""
        return self._root if self._root is not None else skills_root()

    # ── where the two copies live ────────────────────────────────────────

    def vault_dir(self, slug: str) -> Path:
        """The skill's directory in *this* vault. Derived from
        `index.path_for` rather than spelled out again, so decision 4's
        layout is stated in exactly one place; rebased onto `self.vault`
        so an embedded second vault is not silently read from the first."""
        rel = ext_index.path_for(skills_area.KIND, slug).parent.relative_to(
            storage_paths.vault())
        return self.vault.path / rel

    def synced_dir(self, slug: str) -> Path:
        """Where the CLI looks."""
        ext_index.path_for(skills_area.KIND, slug)   # refuses a non-slug, so
        return self.root / slug                     # nothing walks out of the root

    def managed_slugs(self) -> list[str]:
        """Every slug the vault holds — the only slugs this adapter will
        write to or delete under the skills root."""
        base = self.vault.path / "extensions" / "skills"
        if not base.is_dir():
            return []
        return sorted(p.parent.name for p in base.glob(f"*/{_SKILL_FILE}"))

    # ── the sync ─────────────────────────────────────────────────────────

    def sync_one(self, slug: str) -> str:
        """Reconcile one slug: `SYNCED`, `REMOVED`, or `ABSENT`.

        Total, not incremental — it asks the vault what is true now rather
        than what changed, which is why create, edit, enable, disable and
        delete need no separate paths and why running it twice is a no-op.
        """
        src = self.vault_dir(slug)
        dst = self.synced_dir(slug)
        src_file = src / _SKILL_FILE
        if not src_file.is_file():                    # deleted, or never was
            return self._remove(dst)
        parsed = skills_area.parse(src_file.read_text(encoding="utf-8"))
        if not parsed.vori.get("enabled", True):      # paused: off the path
            return self._remove(dst)

        resources = {str(p.relative_to(src)): p
                     for p in sorted(src.rglob("*"))
                     if p.is_file() and p != src_file}

        dst.mkdir(parents=True, exist_ok=True)
        _write_text(dst / _SKILL_FILE, native_text(parsed))
        for rel, source in resources.items():
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not (target.is_file()
                    and target.read_bytes() == source.read_bytes()):
                shutil.copy2(source, target)          # mode too: a script stays runnable
        _prune(dst, {_SKILL_FILE, *resources})
        return SYNCED

    def resync_all(self) -> dict[str, str]:
        """An idempotent full pass — `{slug: what happened}`.

        Run at vault boot, so a hand-deleted synced copy, a fresh checkout,
        or anything that changed while vori was not running ends up correct
        without anyone asking. It walks the vault's slugs and no others: a
        directory under the root that the vault knows nothing about is not
        a stale sync, it is somebody's own skill.
        """
        return {slug: self.sync_one(slug) for slug in self.managed_slugs()}

    # ── the hook ─────────────────────────────────────────────────────────

    def on_vault_write(self, paths: Iterable[str], commit: str = "") -> dict[str, str]:
        """`VaultWriter` post-commit shape: every write under
        `extensions/skills/**` syncs the slugs it touched, and every other
        write costs one regex per path."""
        out: dict[str, str] = {}
        for slug in slugs_touched(paths):
            try:
                out[slug] = self.sync_one(slug)
            except Exception as e:                    # never break the write
                self.problems.append(f"{slug}: {e}")
        return out

    def hook(self) -> Callable[[Iterable[str], str], None]:
        """The callable to hand `VaultWriter(post_commit=[...])`."""
        def _hook(paths: Iterable[str], commit: str = "") -> None:
            self.on_vault_write(paths, commit)
        return _hook

    # ── removal ──────────────────────────────────────────────────────────

    def _remove(self, dst: Path) -> str:
        if not dst.is_dir():
            return ABSENT
        shutil.rmtree(dst)
        return REMOVED


def _write_text(path: Path, text: str) -> None:
    """Written only when it would differ — an idempotent pass should not
    churn mtimes the CLI (or a watcher) might be reading."""
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    path.write_text(text, encoding="utf-8")


def _prune(dst: Path, keep: set[str]) -> None:
    """Everything under a managed slug's directory that the vault no longer
    has. Emptied subdirectories go too; `dst` itself never does."""
    for p in sorted(dst.rglob("*"), reverse=True):
        rel = str(p.relative_to(dst))
        if p.is_file() or p.is_symlink():
            if rel not in keep:
                p.unlink()
        elif p.is_dir() and not any(p.iterdir()):
            p.rmdir()
