"""VaultWriter — the single writer (storage spec §3).

Every mutation anywhere in the server goes through `write()`: validate →
stage → update index → commit, all inside one asyncio lock, one commit
per mutation however many files it touches. On any failure after staging,
the working tree is rolled back with checkout+clean and the error
re-raised — the vault is never left dirty by a failed write.

`index_update` and `content_lint` are seams: the index (storage/5) and
the secret lint (storage/7) plug in without this module importing them.
`post_commit` hooks run outside the lock (§3.3) — embeddings and state
patches later.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Callable, Iterable

from . import git
from .schema import content_hash, validate_file
from .vault import Vault, commit_message

#: (path, content) — content None means delete (§3.3).
Mutation = Iterable[tuple[str, str | None]]


class WriteRefused(ValueError):
    """The mutation was rejected before anything touched disk."""


class Conflict(RuntimeError):
    """An expected_hash precondition failed — the file moved underneath
    the caller (a stale Monaco buffer must not clobber a dreamer edit,
    storage spec §13)."""


log = logging.getLogger(__name__)

class VaultWriter:
    def __init__(self, vault: Vault, *,
                 index: object | None = None,
                 content_lint: Callable[[str, str], None] | None = None,
                 post_commit: list[Callable[[list[str], str], None]] | None = None):
        self.vault = vault
        self.lock = asyncio.Lock()
        #: duck-typed Index: .update(paths) inside the pipeline,
        #: .commit_head(hash) once the commit lands — both under the lock
        self.index = index
        self._content_lint = content_lint
        self._post_commit = post_commit or []

    def _check_path(self, rel: str) -> None:
        p = Path(rel)
        if p.is_absolute() or ".." in p.parts:
            raise WriteRefused(f"path escapes the vault: {rel}")
        if p.parts and p.parts[0] == ".git":
            raise WriteRefused(f"path touches .git: {rel}")

    async def write(self, mutation: Mutation, *, actor: str,
                    source: str = "", reason: str = "",
                    summary: str | None = None,
                    expect: dict[str, str | None] | None = None) -> str:
        """Apply one logical change as one commit; returns the hash.

        Callers batch: a change that touches three files is one call with
        three entries, never three calls (§3.3). `expect` maps paths to
        the content hash the caller last saw (None = "must not exist");
        checked inside the lock, a mismatch raises Conflict before
        anything is staged.
        """
        items = list(mutation)
        if not items:
            raise WriteRefused("empty mutation")

        # step 1 — validate before anything touches disk
        for rel, content in items:
            self._check_path(rel)
            if content is not None:
                # lint first: a token in an unparseable file must still be
                # refused as a secret, not as a syntax error
                if self._content_lint is not None:
                    self._content_lint(rel, content)
                validate_file(rel, content)

        paths = [rel for rel, _ in items]
        vroot = self.vault.path

        async with self.lock:
            # preconditions, under the lock so nothing can move between
            # check and stage
            for rel, want in (expect or {}).items():
                f = vroot / rel
                have = content_hash(f.read_text(encoding="utf-8")) if f.exists() else None
                if have != want:
                    raise Conflict(
                        f"{rel}: expected {want or 'absent'}, found "
                        f"{have or 'absent'}")
            try:
                # step 2 — stage to the final paths
                for rel, content in items:
                    f = vroot / rel
                    if content is None:
                        if f.exists():
                            f.unlink()
                    else:
                        f.parent.mkdir(parents=True, exist_ok=True)
                        f.write_text(content, encoding="utf-8")
                # step 3 — index entries for touched paths
                if self.index is not None:
                    self.index.update(paths)
                # step 4 — one commit
                git.add(vroot, paths)
                msg = commit_message(
                    summary or _default_summary(actor, items),
                    actor=actor, source=source, reason=reason)
                commit = git.commit(vroot, msg)
            except Exception:
                # step 5 — never leave the vault dirty
                git.checkout_paths(vroot, paths)
                git.clean_paths(vroot, paths)
                raise
            if self.index is not None:
                self.index.commit_head(commit)

        # post-commit hooks outside the lock (§3.3)
        for hook in self._post_commit:
            try:
                hook(paths, commit)
            except Exception:
                pass
        return commit


    # ── the sync door ────────────────────────────────────────────────
    # The state server and its query/command handlers are thread-based;
    # they must share the same asyncio lock as async callers, so a
    # dedicated loop thread owns the coroutine and everyone serialises
    # through it.

    _loop: asyncio.AbstractEventLoop | None = None

    def on_loop_thread(self) -> bool:
        """True when the caller is running on the writer's own loop thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return False
        try:
            return asyncio.get_running_loop() is loop
        except RuntimeError:
            return False

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None or self._loop.is_closed():
            loop = asyncio.new_event_loop()
            import threading
            t = threading.Thread(target=loop.run_forever,
                                 name="vault-writer", daemon=True)
            t.start()
            self._loop = loop
        return self._loop

    def write_sync(self, mutation: Mutation, *, actor: str,
                   source: str = "", reason: str = "",
                   summary: str | None = None,
                   expect: dict[str, str | None] | None = None,
                   timeout: float = 30.0) -> str:
        if self.on_loop_thread():
            # The coroutine below can only run on this very thread, so
            # waiting for it is a guaranteed self-deadlock. Refuse loudly
            # instead of hanging until the timeout.
            msg = ("VaultWriter.write_sync called on the vault-writer loop "
                   "thread (e.g. from a post-commit hook); it would wait "
                   "forever on itself. Hand the write to another thread.")
            log.error(msg)
            raise RuntimeError(msg)
        fut = asyncio.run_coroutine_threadsafe(
            self.write(mutation, actor=actor, source=source, reason=reason,
                       summary=summary, expect=expect),
            self._ensure_loop())
        return fut.result(timeout=timeout)


def _default_summary(actor: str, items: list[tuple[str, str | None]]) -> str:
    if len(items) == 1:
        rel, content = items[0]
        verb = "delete" if content is None else "edit"
        return f"{actor}: {verb} {rel}"
    return f"{actor}: update {len(items)} files"
