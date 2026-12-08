"""MemorySystem — the one object that owns the vault-backed memory stack:
vault, index, writer (with secret lint + re-embed hook), embedding store,
dreamer. The session and the demo server construct one of these; the
query/command handlers (handlers.py) take it as their world.
"""
from __future__ import annotations

from typing import Any, Callable

from ..extensions.adapters.claude_mcp import ClaudeMCP
from ..extensions.adapters.claude_skills import ClaudeSkills
from ..storage import bootstrap, secrets
from ..storage.index import Index
from ..storage.vault import Vault
from ..storage.writer import VaultWriter
from .dreamer import Dreamer
from .embeddings import DEFAULT_MODEL, EmbeddingStore
from .retrieve import RetrievalConfig


class MemorySystem:
    def __init__(self, *, vault: Vault, index: Index, writer: VaultWriter,
                 store: EmbeddingStore | None, dreamer: Dreamer,
                 boot_status: str = "ok", cfg: RetrievalConfig | None = None,
                 claude_skills: ClaudeSkills | None = None,
                 claude_mcp: ClaudeMCP | None = None):
        self.vault = vault
        self.index = index
        self.writer = writer
        self.store = store
        self.dreamer = dreamer
        self.boot_status = boot_status
        self.cfg = cfg or RetrievalConfig()
        #: The Claude-Code skills adapter (task 16). The vault is the source
        #: of truth; this keeps `~/.claude/skills` a rendered projection of
        #: it. None when the stack was assembled by hand rather than booted.
        self.claude_skills = claude_skills
        #: The Claude-Code MCP adapter (task 27). Reconciles Claude Code's
        #: user-scope `mcpServers` with the vault's `mcp` integrations, both
        #: directions. None when the stack was assembled by hand.
        self.claude_mcp = claude_mcp

    def stop(self, timeout: float = 10.0) -> bool:
        """Stop background work before the vault goes away: cancel and
        join the dreamer thread, bounded."""
        return self.dreamer.stop(timeout)

    @classmethod
    def boot(cls, *, model: Callable[[str], str],
             #: `model.extractor()` — log records → `model.Extraction`
             #: (a stub returning a bare candidate list also works)
             extractor: Callable[[dict[str, list[str]]], Any] | None = None,
             attention: Callable[[dict[str, Any]], str | None] | None = None,
             encoder=None, model_name: str = DEFAULT_MODEL,
             skip_lock: bool = False, seed: bool = True) -> "MemorySystem":
        """Bootstrap the storage layer and assemble the stack. `model` is
        the classify callable; `encoder` overrides sentence-transformers
        (tests, or a future MLX backend). `seed` is passed straight
        through to `bootstrap.start` (a test fixture wanting an unseeded
        vault)."""
        report = bootstrap.start(skip_lock=skip_lock, seed=seed)
        vault = report.vault
        index = Index.load_or_rebuild(vault)
        store = EmbeddingStore(vault, index, model_name=model_name,
                               encoder=encoder)
        claude_skills = ClaudeSkills(vault=vault)
        claude_mcp = ClaudeMCP()
        post_commit = [lambda paths, _c: store.reembed(paths), claude_skills.hook()]
        writer = VaultWriter(vault, index=index,
                             content_lint=secrets.lint_content,
                             post_commit=post_commit)
        # `claude_mcp.hook()` needs the writer it is itself registered on
        # (its adoption path writes to the vault), so it is appended to the
        # same list object post_commit already handed to the writer rather
        # than built before construction like the other two hooks.
        post_commit.append(claude_mcp.hook(writer=writer))
        # Vault boot repairs the projection: a hand-deleted synced copy or a
        # fresh checkout is corrected here, before anyone asks. A vault with
        # no skills writes nothing and creates nothing.
        try:
            claude_skills.resync_all()
        except Exception as e:                # a vendor directory never fails boot
            claude_skills.problems.append(f"resync at boot: {e}")
        # Same discipline for MCP: Claude Code's own ~/.claude.json may have
        # drifted from the vault while vori was not running.
        try:
            claude_mcp.reconcile(writer=writer)
        except Exception as e:                # a vendor CLI never fails boot
            claude_mcp.problems.append(f"reconcile at boot: {e}")
        dreamer = Dreamer(vault=vault, index=index, writer=writer,
                          store=store, model=model, extractor=extractor,
                          attention=attention)
        return cls(vault=vault, index=index, writer=writer, store=store,
                   dreamer=dreamer, boot_status=report.status,
                   claude_skills=claude_skills, claude_mcp=claude_mcp)
