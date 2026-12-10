"""Path resolution — the only place ~/.vori is resolved (storage spec §1).

Nothing else in the codebase may hard-code the location; everything under
`vori/` that needs a durable path imports from here. `VORI_HOME` overrides
the default, which is what every storage test uses to run against a
scratch directory instead of the real store.

Resolved per call, not cached at import: the tests (and any embedded use)
set `VORI_HOME` after import, and a stale module-level constant is exactly
the kind of hidden global the single-resolution-point rule exists to kill.
"""
from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    """`~/.vori`, or `VORI_HOME` when set."""
    override = os.environ.get("VORI_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".vori"


def claude_projects() -> Path:
    """`~/.claude/projects` — the Claude CLI's own transcript store, not
    `~/.vori`. A real, separate directory outside vori's own home, so it
    gets its own override (`VORI_CLAUDE_PROJECTS_DIR`) rather than reusing
    `VORI_HOME`: a test pointing `VORI_HOME` at a scratch dir must not also
    have to fake up the user's entire `~/.claude` tree."""
    override = os.environ.get("VORI_CLAUDE_PROJECTS_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".claude" / "projects"


def vault() -> Path:
    """The Git repository holding everything human-editable and revertible."""
    return home() / "vault"


def desk() -> Path:
    """The desk: vori's own git repo for lane deliverables, separate from
    the vault (memory). Nothing else resolves this location."""
    return home() / "desk"


def logs() -> Path:
    """Append-only, git-ignored firehoses (storage spec §11)."""
    return home() / "logs"


def state() -> Path:
    """Machine-local runtime state and derived projections."""
    return home() / "state"


def index_path() -> Path:
    """The derived vault catalogue — rebuildable, never committed (§4)."""
    return home() / "index" / "vault.json"


def cache(name: str | None = None) -> Path:
    """Re-derivable data (§5). `cache("embeddings")` → the named area."""
    base = home() / "cache"
    return base / name if name else base


def models() -> Path:
    """Downloaded model weights (Whisper, TTS, embeddings)."""
    return home() / "models"


def lock_file() -> Path:
    """The cross-process vault lock (§3.2)."""
    return home() / "vault.lock"


def avatar_dir() -> Path:
    """The custom-photo avatar, and the small JSON beside it recording which
    preset or photo is chosen (avatar brief). Machine-local by the
    brief's own rule, not the vault: the vault is a git repo that syncs, and a
    photo dropped there would be committed and pushed the moment vori next
    touches it — the opposite of "stays on this device"."""
    return home() / "avatar"


def avatar_photo() -> Path:
    """The one custom photo this Mac holds, already downscaled by the caller
    before it reaches here. Never the original the person picked."""
    return avatar_dir() / "photo.jpg"


def recordings() -> Path:
    """Session transcripts and audio (`CFG.TRANSCRIPT_DIR`'s default) — owner-only,
    same as everything else under home, so a worker booted with a scratch
    `VORI_HOME` never writes into the real store."""
    return home() / "recordings"


def local_json() -> Path:
    """Machine-local server-side values that are neither vault nor view
    state (§9). Kept tiny; when unsure, it belongs in the vault."""
    return home() / "local.json"


def first_run_json() -> Path:
    """The first-run record (onboarding design §1.3): the agreement you
    accepted, the usage-reporting choice, and how far the first run got.

    Machine-local by rule (ON-33) and deliberately neither vault nor
    `local.json`: the vault is user-editable knowledge that a reset may
    throw away, `local.json` is server-side values, and an acceptance
    record is a fact about *this machine* that must outlive both a privacy
    purge and a vault reset. It is the one file two processes can write —
    the shell before a session exists, the session afterwards — never at
    the same time."""
    return home() / "first-run.json"


def engine_json() -> Path:
    """The engine's liveness marker (VS Code design §2.1, T4):
    `{pid, boot, state}`, written before the state server's socket binds
    and removed on clean shutdown. Machine-local, alongside
    `run/session.sock` and `run/restart-requested` — a fact about the
    process running on this machine right now, not vault or view state.
    `vm` reads it to tell a still-booting headless engine apart from a
    genuinely stale one, by pid liveness rather than by trusting the
    file's mere presence."""
    return home() / "run" / "engine.json"


def launch_key() -> Path:
    """The state server's key for this launch (`vori/state/launch_key.py`)."""
    return home() / "run" / "launch-key"


def browser_passes() -> Path:
    """What each browser tab proves to get the next launch's key."""
    return home() / "run" / "browser-passes.json"


def shells_json() -> Path:
    """The Shell registry (side-navigation design.md §4): which tmux
    sessions exist, their names and groups. Machine-local for the same
    reason `local.json` is — a tmux session lives on exactly one host."""
    return home() / "shells.json"


def triggers_json() -> Path:
    """Trigger runtime state (Extensions design §3.4.3): `last_fired_at`,
    `next_due_at`, `consecutive_errors`, `current_interval_s`,
    `last_seen_commit`, `paused_reason`. Its own file, not `local.json`,
    because a trigger firing every five minutes would otherwise rewrite
    every other machine-local value alongside it 288 times a day."""
    return home() / "triggers.json"


def last_used_json() -> Path:
    """Cross-kind "when was this item last used" (Extensions design
    decision 9): `~/.vori/last_used.json`, one flat map keyed
    `"<kind>:<slug>"`. Machine-local, never the vault — a workflow step or
    an agent spawn can happen every few seconds, and a fact that volatile
    would otherwise mean a git commit per use (`vori/extensions/
    trigger_state.py`'s own reasoning, generalised across every kind
    rather than one file per kind, because a use is a use whatever area
    owns the item)."""
    return home() / "last_used.json"


def context_windows_json() -> Path:
    """Per-model context window, as last reported by the engine. Seeded from
    the registry's declared values and corrected from provider metadata
    (`vori/context.py`); machine-local, a cache of what the engine said."""
    return home() / "context-windows.json"


def memory_retrieval_json() -> Path:
    """Per-note retrieval history: when a
    note was last put in front of the model and how many times it has
    been. Machine-local for `last_used.json`'s reason, only more so —
    twelve notes are retrieved on every single turn, so recording this in
    each note's own frontmatter would mean a git commit per turn, and the
    `last_confirmed` history the vault does keep would drown in it.

    Keyed by note **id**, never path: a note keeps its id across a
    retitle (decision 0035) and its path does not, and a counter that
    reset itself when a note was renamed would be quietly wrong."""
    return home() / "memory-retrieval.json"


def workflow_vars_json(slug: str) -> Path:
    """One workflow's persisted var **values** (Extensions design §3.5.1,
    task 55 `workflowdef`): machine-local, never the vault — a var written
    every ten minutes is not a fact about the workflow. The definition
    (`name`, `description`, `type`, `default`) lives in the workflow's own
    `extensions/workflows/<slug>.yaml`; this is the only place a live
    value may be written, and `vori/extensions/workflows.py` has no
    function that writes here — that module owns the definition alone."""
    return home() / "workflows" / "vars" / f"{slug}.json"


def workflow_runs_dir() -> Path:
    """Live and suspended workflow runs (Extensions design §3.5.3, task 65
    `workflowrunner`). Machine-local for the same reason the vars are: a
    run's cursor is a fact about what this machine is part-way through,
    not about what the workflow is. Run *history* is separate and lives
    under `logs()`, git-ignored by construction."""
    return home() / "workflows" / "runs"


def workflow_run_json(run_id: str) -> Path:
    """One run's state file. `run_id` is `<slug>@<started_at_ms>`, so it
    can never contain a separator — the caller checks that before it gets
    here, since this is where a run id becomes a path."""
    return workflow_runs_dir() / f"{run_id}.json"


def feedback_outbox_dir() -> Path:
    """The durable feedback spool (outbox rewrite): one JSON
    file per unsent report, machine-local runtime state like the workflow
    directories above — a spooled report is work still to do, not a vault
    fact and not a `logs()` firehose of things that already happened.

    One file per record rather than a shared JSONL: the drain deletes
    exactly one record on a confirmed delivery, and an atomic `unlink` of
    that record's own file is simpler and safer than rewriting a shared
    file to drop one line out of many.
    """
    return state() / "feedback" / "outbox"


def pages() -> Path:
    """Stored scratchpad pages (`vori/pages/`, htmlpad design §10): one
    directory per page id holding `manifest.json` and the fragment of each
    version. Machine-local runtime state, not the vault: a page is a
    briefing built for one conversation and pruned after 30 days, not
    knowledge to keep."""
    return home() / "pages"


def runtime_prompt_dir() -> Path:
    """The runtime prompt: one JSON file of
    learned behaviour rules per engine, appended to the main brain's system
    prompt, plus the dreamer's ledger of the corrections behind them.
    Machine-local rather than vault: the starter rules must apply with no
    vault at all, and a Settings edit must not wait on a vault commit."""
    return home() / "runtime-prompt"
