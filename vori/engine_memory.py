"""Where each engine keeps what it knows — the memory-source declaration.

Every agent CLI vori drives keeps its own memory and instruction files:
Claude Code's `CLAUDE.md` and per-project auto-memory, Codex's
`AGENTS.md`, Gemini's `GEMINI.md`. vori's vault is the store of record, so
those files are *sources*: read, never written, never used as storage
(the vendor-directory rule — a CLI's folder only ever gets a sync adapter).

This module is the one table of what those files are. Two readers use it:

- the onboarding scanner (`onboarding/scan.py`), whose `SOURCES` is
  derived from `scan_rows()` — the one-off, previewed import;
- the dreamer's CLI-store sync (`memory/dreamer/cli_sources.py`), which
  re-reads the allow-listed ones incrementally on every pass.

**A declaration is required to register an engine.** Every id in
`models.REGISTRY` and every CLI in `cli_discovery.CLIS` must have an entry
in `DECLARATIONS`; `scripts/test_engine_memory_sources.py` fails otherwise.
An engine that keeps nothing of its own says so in `none_because` — an
empty tuple on its own is not an answer, because it cannot be told apart
from someone forgetting.
A declaration says what *could* be read. It is never a licence to read it:
the dreamer reads only paths a person has allow-listed by hand
(`memory.cli_sources.allow` in the vault settings), path-exact, because
`~/.claude` and `~/.codex` span all of someone's work, their employer's
included.

Stdlib only: `models.py` and `cli_discovery.py` are both imported by this
module's test, and neither may be imported from here.
"""
from __future__ import annotations

from dataclasses import dataclass

#: `user` rows resolve against the CLI's own home (`cli_discovery.Cli.home`);
#: `project` rows against a folder a person named.
SCOPES = ("user", "project")
#: `instructions` — standing rules a person wrote for the agent;
#: `rules` — the same, split into files; `memory` — one fact per file,
#: written by the agent itself.
KINDS = ("instructions", "rules", "memory")
#: `markdown` — split into notes by heading; `frontmatter-markdown` — one
#: note per file, frontmatter describing it (Claude's auto-memory).
FORMATS = ("markdown", "frontmatter-markdown")


@dataclass(frozen=True)
class MemorySource:
    """One shape of file, in one place.

    `glob` is relative to the CLI's home (`scope == "user"`) or to a folder
    someone chose (`scope == "project"`). A project row may not wildcard a
    directory: a chosen folder must never fan out into folders nobody
    named. A user row may (`projects/*/memory/*.md`), and the dreamer only
    ever reads the one directory an allow-list entry names exactly.
    """
    scope: str
    kind: str
    glob: str
    format: str = "markdown"


@dataclass(frozen=True)
class EngineMemory:
    """One engine's declaration."""
    engine: str
    sources: tuple[MemorySource, ...] = ()
    #: Required when `sources` is empty: why this engine keeps nothing vori
    #: could read.
    none_because: str = ""
    #: Which `cli_discovery` row's home the user rows resolve against —
    #: the engine's own id unless it borrows another CLI's.
    home_cli: str = ""
    #: What the home holds that is deliberately NOT read, and why. Never
    #: consulted at read time (consulting it would mean finding the file
    #: first); written down so the omission reads as a decision.
    not_read: tuple[tuple[str, str], ...] = ()

    @property
    def home_id(self) -> str:
        return self.home_cli or self.engine


def _md(scope: str, kind: str, glob: str) -> MemorySource:
    return MemorySource(scope, kind, glob, "markdown")


CLAUDE = EngineMemory(
    engine="claude",
    sources=(
        _md("user", "instructions", "CLAUDE.md"),
        _md("user", "rules", "rules/*.md"),
        MemorySource("user", "memory", "projects/*/memory/*.md",
                     "frontmatter-markdown"),
        _md("project", "instructions", "CLAUDE.md"),
        _md("project", "instructions", ".claude/CLAUDE.md"),
        _md("project", "instructions", "CLAUDE.local.md"),
        _md("project", "rules", ".claude/rules/*.md"),
    ),
    not_read=(
        ("projects/*/*.jsonl", "session transcripts, not distilled facts"),
        ("settings.json, .credentials.json, ~/.claude.json",
         "configuration and credentials"),
    ),
)

CODEX = EngineMemory(
    engine="codex",
    sources=(
        _md("user", "instructions", "AGENTS.md"),
        _md("project", "instructions", "AGENTS.md"),
    ),
    not_read=(
        ("memories_1.sqlite", "Codex's own memory store: sqlite, and empty "
         "on every machine checked"),
        ("rules/*.rules", "command-approval policy, not knowledge"),
        ("sessions/, history.jsonl, *.sqlite", "raw thread history"),
        ("auth.json, config.toml", "credentials and configuration"),
    ),
)

# Gemini CLI keeps its global context, and the facts its own `save_memory`
# tool writes, in one file: `~/.gemini/GEMINI.md`. The project file of the
# same name is its per-repo equivalent.
GEMINI = EngineMemory(
    engine="gemini",
    sources=(
        _md("user", "instructions", "GEMINI.md"),
        _md("project", "instructions", "GEMINI.md"),
    ),
    not_read=(
        ("antigravity/, antigravity-cli/", "conversation and knowledge "
         "stores in undocumented binary formats"),
        ("history/, tmp/", "raw session history"),
        ("oauth_creds.json, settings.json", "credentials and configuration"),
    ),
)

DEEPSEEK = EngineMemory(
    engine="deepseek",
    none_because="runs on the Claude binary with Claude's own config "
                 "directory, so everything it keeps is already one of "
                 "Claude's rows — declaring them twice would read each file "
                 "twice",
)

KIRO = EngineMemory(
    engine="kiro",
    sources=(
        _md("user", "instructions", "steering/*.md"),
        _md("project", "instructions", ".kiro/steering/*.md"),
    ),
)

#: Every engine's declaration, keyed by the id `models.REGISTRY` and
#: `cli_discovery.CLIS` use. Order is the order the scanner lists them.
DECLARATIONS: dict[str, EngineMemory] = {
    d.engine: d for d in (CLAUDE, CODEX, KIRO, GEMINI, DEEPSEEK)}


def declaration(engine: str) -> EngineMemory:
    """The declaration for `engine`; KeyError names the missing duty."""
    try:
        return DECLARATIONS[engine]
    except KeyError:
        raise KeyError(
            f"engine {engine!r} has no memory-source declaration — add one "
            f"to vori/engine_memory.py DECLARATIONS") from None


def scan_rows() -> tuple[tuple[str, MemorySource], ...]:
    """`(cli id, source)` for every declared row, user rows first per
    engine — the order the onboarding scanner walks."""
    out: list[tuple[str, MemorySource]] = []
    for d in DECLARATIONS.values():
        for s in d.sources:
            out.append((d.home_id if s.scope == "user" else d.engine, s))
    return tuple(out)
