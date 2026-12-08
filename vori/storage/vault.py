"""The vault: read surface, creation, classification (storage spec §2, §6).

`Vault` is the read-only surface most of the server imports; writes go
through `VaultWriter` (writer.py) and nowhere else. Creation lays down the
§2.2 skeleton with repo-local git identity (§2.3) so the user's global
config is never touched or required.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from . import defaults, git
from .schema import CURRENT_SCHEMA, parse_frontmatter

#: §2.4 — every commit carries these trailers; assembled here so vault
#: creation, recovery, the writer and migrations cannot drift on format.
def commit_message(summary: str, actor: str, source: str = "",
                   reason: str = "", paragraph: str = "") -> str:
    lines = [summary, ""]
    if paragraph:
        lines += [paragraph, ""]
    lines.append(f"Vori-Actor: {actor}")
    if source:
        lines.append(f"Vori-Source: {source}")
    if reason:
        lines.append(f"Vori-Reason: {reason}")
    return "\n".join(lines)


_SKELETON_DIRS = [
    "memory/about-me", "memory/products", "memory/projects",
    "memory/conventions", "memory/decisions",
    "products", "projects",
    "extensions/agents", "extensions/skills", "extensions/triggers",
    "extensions/surfaces", "extensions/integrations",
    "extensions/workflows", "extensions/vocabulary", "extensions/packs",
]

_SKELETON_FILES = {
    ".gitignore": "# the vault should have nothing to ignore\n",
    # Not `{}` — a fresh vault says what its defaults are (ON-29,
    # onboarding design §10.1). The baseline stays `{}` because `{}` IS
    # its declared default (`defaults.BASELINE_DEFAULTS`): an empty
    # baseline grants nothing, which is the correct starting posture.
    "settings/settings.yaml": defaults.settings_document(),
    "profile/profile.md": "# profile\n",
    "permissions/baseline.yaml": "{}\n",
}


class Vault:
    """Read-only surface over an opened vault."""

    def __init__(self, path: Path):
        self.path = path

    def read(self, rel: str) -> str:
        return (self.path / rel).read_text(encoding="utf-8")

    def read_frontmatter(self, rel: str) -> tuple[dict[str, Any], str]:
        return parse_frontmatter(self.read(rel))

    def exists(self, rel: str) -> bool:
        return (self.path / rel).exists()

    def head(self) -> str:
        return git.rev_parse(self.path)

    def schema_version(self) -> int:
        """The integer in `.vori-schema`; raises ValueError when missing
        or non-integer (which classify() treats as corrupt)."""
        return int(self.read(".vori-schema").strip())


def seed_system_agents(path: Path) -> list[str]:
    """Lay down the six system agents (`extensions/agents/<slot>.md`) that
    have no file yet, and return the paths written.

    Part of the skeleton, not an area concern: `vori.roles` resolves every
    `--role` word against these, so a vault without them has no team. The
    import is local because `vori.extensions` reads this package — the
    dependency only runs one way at import time.
    """
    from .. import roles
    from ..extensions import agents as ext_agents

    return ext_agents.ensure_system_agents(roles.system_agent_seeds(),
                                           vault_path=path)


def seed_vori_vocab_example(path: Path) -> list[str]:
    """Lay down the `vori` worked example (`extensions/vocabulary/vori.yaml`)
    if no vocabulary entry with that slug exists yet (VO-5). Unlike the six
    system agents, this is a demonstration, not a load-bearing part of the
    skeleton — it seeds on first run only, never backfilled onto an
    existing vault the way `seed_system_agents` is."""
    from ..extensions import vocab as ext_vocab

    return ext_vocab.ensure_vori_example(vault_path=path)


def seed_trigger_example(path: Path) -> list[str]:
    """Lay down one seeded trigger example (`extensions/triggers/vault-watch.yaml`)
    if no trigger with that slug exists yet. Part of the skeleton, seeded on
    first run only."""
    from ..extensions import triggers as ext_triggers

    return ext_triggers.ensure_seeded_example(vault_path=path)


def seed_surface_example(path: Path) -> list[str]:
    """Lay down one seeded surface example (`extensions/surfaces/ticket-report.yaml`)
    if no surface with that slug exists yet. Part of the skeleton, seeded on
    first run only."""
    from ..extensions import surfaces as ext_surfaces

    return ext_surfaces.ensure_seeded_example(vault_path=path)


def seed_workflow_example(path: Path) -> list[str]:
    """Lay down one seeded workflow example (`extensions/workflows/demo-two-step.yaml`)
    if no workflow with that slug exists yet. Part of the skeleton, seeded on
    first run only."""
    from ..extensions import workflows as ext_workflows

    return ext_workflows.ensure_seeded_example(vault_path=path)


def create(path: Path, *, seed: bool = True) -> Vault:
    """First run (§6.2): skeleton, git init + local config, schema file,
    the six system agents, one initial commit.

    `seed` gates only the three worked-example seeds added by task 73
    (trigger, surface, workflow) — a genuinely fresh vault should have
    them, but a test fixture that wants to assert on an empty vault needs
    to say so explicitly rather than fight three examples it didn't ask
    for. The six system agents and the vocabulary example predate that
    task and are unconditional, same as ever.
    """
    git.init(path)
    git.config_set(path, "commit.gpgsign", "false")
    git.config_set(path, "core.autocrlf", "false")
    for d in _SKELETON_DIRS:
        (path / d).mkdir(parents=True, exist_ok=True)
    for rel, content in _SKELETON_FILES.items():
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")
    (path / ".vori-schema").write_text(f"{CURRENT_SCHEMA}\n", encoding="utf-8")
    seed_system_agents(path)
    seed_vori_vocab_example(path)
    if seed:
        seed_trigger_example(path)
        seed_surface_example(path)
        seed_workflow_example(path)
    git.add(path)
    git.commit(path, commit_message("vori: initialise vault",
                                    actor="vori", reason="init"))
    return Vault(path)


State = Literal["clean", "dirty", "corrupt"]


def classify(path: Path) -> tuple[State, str]:
    """§6.3 — (state, detail). Detail is the evidence, for the refusal
    message; never guess past it."""
    if not (path / ".git").exists():
        return "corrupt", f"{path}/.git is missing"
    try:
        git.rev_parse(path)
    except (git.GitError, FileNotFoundError) as e:
        return "corrupt", f"git rev-parse HEAD failed: {e}"
    schema_file = path / ".vori-schema"
    if not schema_file.exists():
        return "corrupt", f"{schema_file} is missing"
    try:
        int(schema_file.read_text(encoding="utf-8").strip())
    except ValueError:
        return "corrupt", f"{schema_file} is not an integer"
    if not git.fsck_ok(path):
        return "corrupt", "git fsck reports errors"
    porcelain = git.status_porcelain(path)
    if porcelain.strip():
        return "dirty", porcelain
    return "clean", ""
