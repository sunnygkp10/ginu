"""Workers: separate CLI processes the main session delegates to.
The main session does not do work — it converses, delegates, and reports. Each
worker here is its own `claude -p` on the bridge, in its own git worktree,
tracked in the on-disk registry. Not in-session subagents: their output would
flood the main context, and subagents never share the parent's prompt cache anyway
(docs/decisions/0001).

Four verbs and no more — spawn, query, send, interrupt — because every
future agent adapter has to implement the whole surface. They are exposed to
the main session as a *shell command* (`python -m vori.taskctl`, described
in the voice prompt) speaking JSON-lines over a unix socket to the
`VerbServer` here. A shell command rather than MCP because the smallest
common denominator across agent CLIs is a shell tool, and agent-agnostic is
the design goal (docs/decisions/0013).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
import traceback
from dataclasses import asdict, fields
from datetime import datetime, timezone
from typing import Callable

from . import (activity, clock, crash, ipc, origin, policy, roles, tasklog,
              tasks, ui, winproc)
from .extensions import last_used, workflow_failure
from .state import runtime
from .state import schema as state_schema
from .state.leases import LeaseTable
from .state.restore import pid_alive
from .cli_bridge import bridge_for
from . import attention as attention_items
from . import loose_ends
from .config import CFG
from .prompts import SELF_PROTECTION
from .storage import paths
from .storage import sessions as session_log

# Gutter of a message sent to a worker, as echoed into its tail; the web
# terminal (terminal/colorize.ts) recognises it. Change both together.
SENT_GUTTER = "▌ "
SOCKET_PATH = str(paths.home() / "run/session.sock")

# Where per-task worktrees are cut. A module constant rather than an inline
# expanduser so a test can point it somewhere disposable — the branch/commit
# discipline is only worth anything if it is exercised against real git.
WORKTREE_ROOT = str(paths.home() / "worktrees")

# state/42: set by the session when the state server (and so the lease
# endpoint) is up — {"settings_path": ..., "env": {...}}. Every worker CLI
# spawned after that carries the PreToolUse lease hook and knows the port.
# Empty means no review layer this session; workers spawn exactly as before.
lease_wiring: dict = {}

# The same, for a VS Code tab's process: a settings file carrying the lease
# hook and NOTHING else (`ide_hooks_settings`). Set by the session beside
# `lease_wiring`. A tab has no finish line to guard.
ide_wiring: dict = {}

# The main session's composed prompt, set by the session when its bridge is
# built. An `IdeWorker` speaks in the same voice and holds the same rules the
# main brain does, plus `IDE_ADDENDUM`; it is not a lane and gets no
# `WORKER_PROMPT` ("commit, finish with NEWS:").
main_prompt: str = ""

# What a worker is told over and above the project's own instructions.
# Appended, never replacing — the project's CLAUDE.md conventions stay in
# force.
WORKER_PROMPT = """\
You are a background worker with one task. Work autonomously; do not ask
optional questions — make reasonable choices and note them. Only ask when
genuinely blocked, and then ask ONE precise question and stop. The one
exception to autonomy: before anything destructive or hard to reverse —
deleting files, force-pushing, dropping data, rewriting history — stop and
ask first. While you are blocked you cost nothing; an irreversible mistake
cannot be unasked.

Your work lives in your own git worktree on your own branch. COMMIT IT before
you report done — a real message saying what changed, no attribution trailers
of any kind. If you report finished with a dirty tree the harness commits it
for you under a generic message, which is strictly worse than yours. Never run
a destructive git command: no reset --hard, no clean -fd, no checkout that
throws work away, and no `git stash` at all — the stash stack is shared with
every other task on this machine. Commit instead; a messy extra commit costs
nothing and a lost change cannot be recovered.

Your shell already has this project's virtualenv on PATH — the same one the
parent session uses, dependencies and models included. `python`, `pytest`,
and `uv run` resolve there automatically; there is no `.venv` in this
worktree because none is needed. Do not run `uv venv`, `python -m venv`, or
`uv sync` to build a fresh one — that reinstalls gigabytes for zero benefit.
If a task genuinely needs different dependencies, say so in the handover
instead of installing them into the shared environment.

You may read extensions (`python -m vori.taskctl ext list|show`) but not
create, change, switch on or run them. To add a workflow, write it as a YAML
file in your worktree and run `python -m vori.taskctl ext workflow propose
<file>`; the user reviews it, and nothing in it runs until they accept.

Nothing will ever wake you. Claude Code's usual promise — end your turn and
you are re-invoked when the background task completes — is an interactive-mode
contract and it does NOT hold here: between turns your process blocks on
input, and no notification can reach it. So never end a turn in order to wait
for something. Run long commands in the foreground and wait for them, or poll
their output file yourself, inside the turn you are already in. A turn that
ends without the NEWS: line below is read as work still in flight and you are
sent straight back to it; three of those and the task is called failed.

When the task is done, end with a short handover: what was asked, what you
did, what changed on disk, what you decided and why, anything left undone.
A few sentences — not your reasoning, not a tool log. Then close with one
final line beginning exactly "NEWS: " — a single spoken sentence, under 25
words, reporting the outcome as it should be said aloud: plain words, no
markdown, no file paths, what happened rather than "the task finished".

If you are leaving a next step for whoever is running the work — merge a
branch, rebase, rebuild, delete something, follow up on a finding — add one
more line after NEWS:, beginning exactly "FOLLOW-UP: ", one sentence saying
what. The conversation reads it and does the step. Leave it out when there is
none; a follow-up line that isn't true is worse than none.

Separately, and far more rarely: if something cannot move without the user
personally — a decision, a spend, a sign-in, a send, or a result they asked to see
— add a line beginning exactly "ACTION: " after NEWS:, one imperative
sentence that starts with a verb and names the object ("Review the
engine-switching research"). Not a report ("the scan finished"), not a chore
the conversation can do. Most lanes write none, and that is correct.\
"""

# What a worker is sent when it ends a turn without the finish line — the one
# fact it is missing, plus the two ways out. Deliberately not a scolding: on
# the night this was written for, twelve of twelve yielding lanes had done
# nothing wrong except believe a notification would arrive.
RESUME_PROMPT = """\
Your turn ended with no NEWS: line, so nothing is finished and this task is
still open.

Background task notifications do not reach you in this harness — nothing will
ever wake you, and a turn you end to wait is a turn you never come back from.
If you are waiting on a command you backgrounded, run it again in the
foreground and wait for it, or poll its output file yourself, now, in this
turn.

If the work is genuinely done: commit it, then write the handover, ending
with one line beginning exactly "NEWS: ". If you are blocked on something
only the user can decide, ask ONE question and make the last line of that
turn end in a question mark — that is what parks you safely instead of
ending you.\
"""

def _has_finish_line(text: str) -> bool:
    """Did this turn end because the worker said it was DONE?

    `summarize.news_line`'s parser, deliberately, and not a second regex of
    our own: it is already the thing that decides what gets SPOKEN when a
    task finishes, it is already lenient about the ways a model writes the
    line (leading `>`/`*`/`-`, any case, the last match winning over an
    instruction quoted back early), and a token with two readers is a token
    that drifts. Reusing it buys one property worth having — the harness
    finishes a task if and only if there is a line it can actually announce.

    That includes the strictness: a handover that dumps a paragraph after
    `NEWS:` is *distrusted* there, so it reads as unfinished here and the
    worker gets a nudge saying what is missing. Anchored to the start of a
    line either way, so a lane merely TALKING about the line it will write
    later ("I'll close with a NEWS: line once the suite is green") has not
    written one — that sentence is a yield, and reading it as a finish is
    the whole bug.
    """
    from . import summarize        # deferred: nothing else here needs it

    return summarize.news_line(text) is not None


# Appended only when the task was spawned with narration on. Raw tool events
# make bad narration, so the worker is asked for INTENT notes — a line before
# a significant change, not a play-by-play — and the session speaks them into
# gaps at the lowest priority.
NARRATE_PROMPT = """\

This task is being narrated to the user out loud. Before each significant
step — not each tool call — write one short plain line saying what you are
about to do and why, on its own, before you do it ("adding the retry
wrapper, then the test"). Spoken register: no markdown, no paths spelled
out, under fifteen words. Keep them rare — one per meaningful change; the
boring mechanics between them need no note.\
"""


def _worker_env(worktree_path: str, repo: str = "") -> dict[str, str]:
    """What this worker's process environment gets on top of vori's own.

    Always carries WF-15's marker (`VORI_WORKER=1`): an agent inside a
    task never starts a workflow, and this is what makes that refusal real
    rather than prompt-only — `vori/extensions/workflow_failure.py`'s
    `refuse_if_worker` reads it back out of the environment of whatever
    process calls `ext workflow run|answer|resume`. Set here rather than
    beside the venv keys below because it is true of every worker,
    worktree or not.

    The rest points the worker's `python`/`uv`/`pytest` at the PARENT's
    already-built virtualenv, instead of leaving it to discover none in a
    fresh worktree and build its own — measured at ~1.4 GB and
    several minutes per worker, for a project that already has every
    dependency installed one directory up. Skipped when there is nothing
    to override: a worker with no worktree (worktrees disabled, or `git
    worktree add` failed) already sits in the project directory, where
    `.venv` is right there; a project with no `.venv` yet has nothing to
    hand down either.

    The virtualenv is the one in the repo the worktree was cut from
    (`repo`, the spawn-time fact) — a lane in a second repo, or on the
    desk, never inherits the launch folder's. Only a record from before
    placement, with no repo, falls back to the launch folder.
    """
    env = dict(workflow_failure.WORKER_ENV_MARKER)
    if not worktree_path:
        return env
    project = repo or CFG.WORKDIR or os.getcwd()
    venv = os.path.join(project, ".venv")
    if not os.path.isdir(venv):
        return env
    env.update({
        "VIRTUAL_ENV": venv,
        "PATH": os.path.join(venv, "bin") + os.pathsep + os.environ.get("PATH", ""),
        # uv defaults a bare `uv sync`/`uv run` to a `.venv` relative to cwd;
        # point both at the shared one so a worker that reaches for uv anyway
        # reuses it rather than building a second full stack. UV_NO_SYNC stops
        # `uv run`'s own auto-sync check — cwd here is the worktree, a
        # different path than the venv's recorded project, and without this
        # that mismatch would make uv think the env is stale and try to
        # reconcile the shared editable install out from under every other
        # worker (and the parent session) using it at the same time.
        "UV_PROJECT_ENVIRONMENT": venv,
        "UV_NO_SYNC": "1",
    })
    return env


def _lane_dir(rec: tasks.TaskRecord) -> str:
    """Where a lane works: its worktree, narrowed to the scope folder on the
    desk (`workdir_rel`, design §1.3), so a desk lane's permission workspace
    is `projects/<slug>/` and not the whole desk. The CLI's cwd and the
    permission workspace both come from here, so they never disagree. A lane
    with no worktree (the explicit-repo kill-switch) works in its repo; ""
    for a record that carries neither."""
    if rec.worktree_path:
        if rec.workdir_rel:
            return os.path.normpath(os.path.join(rec.worktree_path, rec.workdir_rel))
        return rec.worktree_path
    return rec.repo


def _team_table() -> dict:
    """The team's role names: the vault's six system agents plus the user's
    own enabled agents (vori.roles). Named against the
    PROJECT workspace — never a task's own worktree, which is just a private
    git clone of it, not a workspace in its own right."""
    return roles.for_workspace(CFG.WORKDIR or os.getcwd())


def _migrate_agent_slugs(store: tasks.TaskStore, team: dict) -> tuple[int, int]:
    """One-shot, idempotent: rec.agent is empty and rec.role is a word ->
    fill rec.agent from the CURRENT table. A word that no longer resolves
    is left empty and counted, never guessed (requirements: "Migrate the
    existing 292 task records ... at boot").
    Live and archived records are written back through separate doors
    (Fix 1): `store.save()` can only
    ever write the live directory, so handing it a record read from
    `store.archived()` un-archives it as a side effect. `touch=False` on
    both — a backfill is not a state change (Fix 2)."""
    migrated = flagged = 0

    def resolve(rec: tasks.TaskRecord) -> bool:
        nonlocal flagged
        if rec.agent or not rec.role:
            return False
        role = roles.get(rec.role, team)
        if role is None:
            flagged += 1
            tasklog.write({"kind": "agent-migration", "label": rec.label,
                           "word": rec.role, "outcome": "unresolved"})
            return False
        rec.agent = role.slug
        return True

    for rec in store.all():
        if resolve(rec):
            store.save(rec, touch=False)   # status unchanged -> no tasklog noise
            migrated += 1
    for rec in store.archived():
        if resolve(rec):
            store.save_archived(rec)
            migrated += 1
    return migrated, flagged


def _stamp_all_task_lines(w) -> int:
    """One-shot-per-boot, idempotent: stamp every unstamped checkbox line
    across every project's `tasks.md`.

    `_migrate_task_line_ids` used to trigger this sweep as a side effect of
    backfilling `rec.task_line_id` from the now-deleted `rec.project`
    field (unified-state row 5) — that backfill is gone, but the sweep
    itself has to survive: without it, a `tasks.md` row only ever gets an
    id via a tasks-stage re-accept, never at boot. Returns 0 and writes
    nothing once nothing's left to stamp."""
    stamped = 0
    for slug in w.project_slugs():
        stamped += w.stamp_task_lines(slug)
    if stamped:
        print(f"task-line stamp sweep: stamped {stamped} line(s)")
    return stamped


def _product_context(slugs: tuple[str, ...]) -> list[str]:
    """The declared context of every product an agent owns, for its worker's
    system prompt (Extensions §3.1.4, AG-21).

    Two conditions, both meaning the same thing — the product is real HERE:
    the vault this machine is running against has a note for that slug, and
    that note is `active` rather than archived. A slug naming a product that
    was archived, or that arrived inside somebody else's pack and does not
    exist on this machine, contributes nothing and says nothing: the agent is
    still perfectly usable, it just carries no context it cannot back up.
    """
    if not slugs:
        return []
    from . import work as work_mod

    w = work_mod.current()
    if w is None:
        return []
    out: list[str] = []
    for slug in slugs:
        try:
            prod = w.product(slug)
            if prod is None or str(prod.get("status") or "active") != "active":
                continue
            text = w.product_context(slug)
        except Exception:
            continue
        if text:
            out.append(text)
    return out


def mode_refusal(platform: str) -> str:
    """Why a worker on `platform` cannot run under the user's current mode,
    or "" if it can (permission-modes design §3.3: an engine that cannot
    be gated is refused below Full auto, because there the mode would be a
    lie)."""
    from . import permissions
    mode = permissions.current_mode()
    why = permissions.mode_unavailable(platform, mode)
    if not why or mode == permissions.READ_ONLY:
        return ""
    return (f"can't start a Gemini task in {permissions.MODES[mode]} mode — "
            f"{why}")


def auth_refusal(platform: str) -> str:
    """Why a worker cannot be spawned right now, or "" if it can.

    Check before the long wait, not after. A worker started on a dead
    credential does not fail fast, which is the entire problem: it reserves
    a worktree, starts a process that comes up looking perfectly healthy,
    and only then burns the CLI's whole retry ladder — a shade over three
    minutes on Claude — before dying. Every cost was paid before anybody
    could be told, and the death report used to be an exit code.

    `platform` is the one THIS worker will actually run on — resolved by
    the caller (`WorkerPool.spawn`, via `models.platform_for_worker`/the
    `--engine` override) BEFORE this is called, the same way
    `cli_bridge.bridge_for` resolves it, rather than assumed to be whatever
    the session is on. The seam exists precisely so the two can differ.

    **Fails open on "unknown".** A definite no refuses; uncertainty does
    not. An installed CLI can be authenticated in ways its own status
    command does not describe, and a probe that wrongly refuses blocks
    every task on the machine, whereas a probe that wrongly allows costs
    one failed worker that now says exactly why (`Worker._auth_note`).
    """
    from . import cli_discovery

    try:
        status = cli_discovery.auth_for(platform)
    except Exception:       # a broken probe must never block the work
        return ""
    label = status.get("label") or platform
    if status.get("installed") is False:
        return (f"{label} is not installed on this machine, so there is "
                f"nothing to run the task with")
    if status.get("auth") == "unauthenticated":
        return (f"{label} is signed out — a task spawned now would sit "
                f"retrying for minutes and then die. Sign in first "
                f"({' '.join(cli_discovery.login_argv(platform))}), then "
                f"start it again")
    return ""


def _no_such_role(role: str, team: dict) -> str:
    """Why a role word did not resolve. A PAUSED agent is named as paused:
    it is still on the Agents screen, so "unknown role" would read as vori
    having lost it rather than as the switch the user themselves flipped."""
    paused = roles.disabled_agent(role)
    if paused:
        return (f"agent {paused!r} is turned off — enable it in "
                f"Extensions → Agents, or pick another")
    return (f"unknown role: {role!r} — not a role word or slug — use one "
            f"of {', '.join(sorted(team))}")


def _role_prompt(role) -> str:
    """What a named agent adds to `WORKER_PROMPT`, in the order design
    §3.1.4 fixes: the agent's brief (its identity line and its body), then
    each of its products' declared context. `NARRATE_PROMPT` is appended by
    the caller, after this, when narration is on."""
    if role is None:
        return ""
    parts = [role.brief] + _product_context(getattr(role, "products", ()))
    return "".join(f"\n\n{p}" for p in parts if p)


class Worker:
    """One task, one CLI process, one registry record."""

    def __init__(self, rec: tasks.TaskRecord, store: tasks.TaskStore,
                 on_event: Callable[[str, tasks.TaskRecord, str], None]):
        from . import models

        self.rec = rec
        self.store = store
        self.on_event = on_event    # (kind, record, detail) → the session
        # Intent notes stream in as text blocks; buffered per block and
        # flushed whole, because half a sentence is not narration. Only ever
        # touched when the record's narrate flag is on at flush time — the
        # flag is read live, so `narrate off` takes effect mid-turn.
        self._narr_buf: list[str] = []
        # The raw tee (UI spec §7.1): every text delta and tool call, as
        # lines, into a bounded buffer a panel can tail. A tap on the stream
        # the orchestrator already consumes — it observes, it never filters,
        # and nothing downstream of it can disturb the consumption it taps.
        from .screen import LineBuffer
        self.tail = LineBuffer()
        self._tail_line = ""
        # The state layer's stream tap: set by the pool after construction
        # (flag-on only). Called per finished tail line, enqueue-only.
        self.on_tail_line: Callable[[str, int, str], None] | None = None
        # The permission gate — §4.3's harness-level confinement made real.
        # The worker's CLI runs in "vori" mode: every tool call its own
        # sandbox would have prompted a human for comes here instead, and the
        # tier classifier decides. The workspace the classifier confines to
        # is the worktree, which is the whole point of worktrees.
        team = _team_table()
        role = roles.get(rec.role, team)
        if rec.role and role is None:
            # Fail closed (AG-25). An unresolved role must never fall
            # through to the gate's "no role" default: read_only=False plus
            # an empty tools list is UNRESTRICTED (PermissionGate._allowed_
            # tool treats [] as "covers everything"), which is strictly more
            # permissive than whatever mandate this record actually carried.
            # A rename in the Agents tab (vori/extensions/agents.py — only
            # slug is immutable) or a momentarily unreadable vault
            # (roles.for_workspace's default_vocabulary() fallback) are both
            # enough to make rec.role stop resolving. spawn() already
            # refuses this exact condition loudly (_no_such_role, below);
            # resume must not be more permissive than spawn would have been
            # for the same record, so it refuses too rather than guessing a
            # fallback mandate.
            raise RuntimeError(_no_such_role(rec.role, team))
        # Every worker is gated (permission-modes design §9.3: the ungated
        # `WORKER_PERMISSIONS=0` shape is retired — there is no ungated mode
        # left for Claude or Codex, and Gemini is ungated by engine, not by
        # setting). The gate reads the worker's effective mode live, so a
        # switch is seen by its very next request.
        self._role = role
        from . import permissions
        self.gate = permissions.PermissionGate(
            respond=lambda rid, allow, msg, inp:
                self.bridge.respond_permission(rid, allow, msg, inp),
            workspace=self._workspace(),
            on_notify=lambda d: self.on_event(
                "permission_notify", self.rec, d.obj),
            on_ask=self._on_permission_ask,
            label=rec.label,
            origin=rec.origin,
            read_only=role is not None and role.mandate == roles.READ_ONLY,
            # The agent's own allow-list (AG-25). Only `read_only` and
            # this are harness-enforced; `mandate: tests` is prompt text
            # and nothing here may quietly turn it into more than that.
            tools=list(role.tools) if role is not None else [],
            actor="worker",
            mode=self.effective_mode,
            judge_facts=self._judge_facts,
            on_checking=self._on_checking,
        )
        self._role_prompt = _role_prompt(role)
        self._build_bridge()
        # ONE waiter thread per worker, never one per send
        # (the false-finish race). `_turn` is the turn that
        # waiter is currently watching, `_watching` says whether it is still
        # on duty, and `_turn_lock` covers both — the handover between a
        # waiter about to stand down and a `send` about to open a new turn is
        # the one place where "nobody is watching" could otherwise slip in.
        self._waiter: threading.Thread | None = None
        self._turn = None
        self._watching = False
        self._turn_lock = threading.Lock()
        # How many turns this worker has ended without the `NEWS:` finish
        # line (`_yield_turn`). Cumulative over the worker's life, not per
        # streak — the cap is on how long the harness keeps asking, and an
        # answer that only ever arrives after another nudge is the loop the
        # cap exists to break. Reset by `send_message`, because an
        # instruction from outside is a new mandate, not more of the loop.
        self._yielded = 0
        # Set when this Worker's process is stopped deliberately by someone
        # who owns the verdict (cancel, sleep-resume, session teardown). Its
        # waiter thread wakes up to a dead process and must NOT write one of
        # its own — that is how a rebuilt worker's record used to get
        # overwritten by the ghost of the one it replaced.
        self._retired = False

    def _build_bridge(self) -> None:
        """(Re)make the CLI bridge from the record. A tab's resume from park
        calls this again: `rec.session_id` is set by then, so `resume=` names
        the stored conversation."""
        from . import models
        rec = self.rec
        role_prompt = self._role_prompt
        # `rec.platform` was resolved once at spawn (`WorkerPool.spawn`, via
        # `models.platform_for_worker`/an explicit `--engine`) and persisted
        # — read back here rather than re-resolved, so a restart resumes the
        # SAME bridge even if the worker engine setting moved since. Empty
        # only for a record from before this field existed; `bridge_for`'s
        # own default (the session platform) is the correct read for those.
        platform = rec.platform or None
        self.bridge = bridge_for(
            platform=platform,
            on_text=self._on_text,
            on_block_end=self._on_block_end,
            on_tool_use=self._on_tool_use,
            on_tool_result=self._on_tool_result,
            system_prompt=self._compose_prompt(role_prompt),
            workdir=self._bridge_workdir(),
            model=self._bridge_model(platform),
            # Both axes from the same spec: a light task must not inherit
            # whatever reasoning effort the user's CLI config happens to name.
            effort=self._bridge_effort(platform),
            resume=rec.session_id or None,
            permission_mode=self._bridge_permission_mode(platform),
            on_permission=(
                (lambda rid, name, inp: self.gate.handle(rid, name, inp))
                if self.gate is not None else None),
            settings_path=self._wiring().get("settings_path"),
            # The lease wiring first, the shared virtualenv over the top —
            # they touch disjoint keys, and the venv half must win if that
            # ever stops being true (a worker with a broken PATH cannot run
            # anything at all).
            env_extra={**(self._wiring().get("env") or {}),
                       **self._extra_env(),
                       **_worker_env(rec.worktree_path, rec.repo)},
        )

    def _bridge_model(self, platform: str | None) -> str:
        from . import models
        if self.rec.agent_model:
            return self.rec.agent_model
        return models.for_worker(self.rec.model, platform=platform)

    def _bridge_effort(self, platform: str | None) -> str:
        from . import models
        return models.effort_for(self.rec.model, platform=platform)

    # The four things an `IdeWorker` differs in at construction, as seams so
    # the rest of `__init__` stays one path.
    def _workspace(self) -> str:
        # a record from before placement has neither a worktree nor a repo
        return _lane_dir(self.rec) or CFG.WORKDIR or os.getcwd()

    def _bridge_workdir(self) -> str | None:
        return _lane_dir(self.rec) or None

    def _compose_prompt(self, role_prompt: str) -> str:
        return (SELF_PROTECTION + WORKER_PROMPT + role_prompt
                + (NARRATE_PROMPT if self.rec.narrate else "")
                + _capability_line(self.rec))

    def _wiring(self) -> dict:
        return lease_wiring

    def _extra_env(self) -> dict:
        # `taskctl spawn` in this lane's process reads it back: the lane it
        # spawns carries `lane:<this run id>` and so may not raise to the user.
        return {"VORI_LANE": self.rec.run_id} if self.rec.run_id else {}

    def _on_permission_ask(self, decision) -> None:
        """An ask-tier tool call parked. The worker is now BLOCKED in the
        full sense the attention model already knows: safe, waiting on
        the user, its question at the top of the queue with no clock on it."""
        self.rec.status = tasks.BLOCKED
        self.rec.blocked_since = time.time()
        self.rec.checking = ""
        self.rec.question = f"permission to {decision.obj}"
        from . import permissions
        gate = getattr(self, "gate", None)
        ask = gate.ask_for(decision) if gate is not None else None
        line = permissions.why_line(ask.why, ask.reason) if ask else ""
        if line:
            self.rec.question += f" — {line}"
        self.store.save(self.rec,
                        reason=f"parked on a permission: {decision.obj}")
        self.on_event("permission_ask", self.rec, decision.obj)

    def resolve_permission(self, allow: bool, why: str = "",
                           always: str = ""):
        """Answer the parked ask and un-block the record. Returns the
        decision, or None if nothing was pending.
        `always` ("tool" or "server") also creates the standing grant, as
        far as the gate allows this ask to become one. The CALLER must
        confirm the outcome to the user — `permissions.effective_scope(decision,
        always)` says which way it went."""
        if self.gate is None:
            return None
        decision = self.gate.resolve(allow, why, always=always)
        if decision is None:
            return None
        if self.rec.status == tasks.BLOCKED and self.gate.pending is None:
            self.rec.status = tasks.RUNNING
            self.rec.blocked_since = 0.0
            self.rec.question = ""
            self.store.save(
                self.rec,
                reason=f"permission {'allowed' if allow else 'denied'}"
                       + (f": {why[:80]}" if why else ""))
        return decision

    def _judge_facts(self):
        """What Ginu's judge is told about this task (design §4.3): fields
        from the record and the last tool lines, never a file."""
        from . import judge
        role = getattr(self, "_role", None)
        try:
            _, lines = self.tail.read(0)
        except Exception:
            lines = []
        return judge.TaskFacts(
            label=self.rec.label, role=self.rec.role or "",
            mandate=getattr(role, "mandate", "") or "",
            brief=self.rec.prompt or "", repo=self.rec.repo or "",
            worktree=self.rec.worktree_path or self._workspace(),
            running_s=int(time.time() - (self.rec.spawned_at or time.time())),
            tail=[ln for ln in lines if ln.startswith("⟩")][-judge.TAIL_LINES:])

    def _on_checking(self, obj: str) -> None:
        """`checking` on: Ginu is deciding a permission for this task; off
        ("") when it has. RUNNING throughout — not waiting on the user."""
        self.rec.checking = obj or ""
        try:
            self.store.save(self.rec, reason=(f"Ginu is checking: {obj}"
                                              if obj else "Ginu decided"))
        except Exception:
            pass

    def effective_mode(self) -> str:
        """The narrower of the user's live mode and this role's ceiling
        (`roles.effective_mode`). Read on every gate decision."""
        from . import permissions
        return roles.effective_mode(permissions.current_mode(),
                                    getattr(self, "_role", None))

    def _bridge_permission_mode(self, platform) -> str | None:
        """What the engine is spawned under: the effective Ginu mode, which
        each bridge maps (§1.3) — Claude `plan` for Read only and `default`
        + vori's gate otherwise; Codex `readOnly`+`never` or
        `workspaceWrite`+`untrusted`. Gemini cannot be gated: Full auto is
        ungated (said once per session), and the spawn has already refused
        it below Full auto (`mode_refusal`)."""
        from . import models, permissions
        mode = self.effective_mode()
        if (platform or models.engine_status()["platform"]) == models.GEMINI.name:
            if mode == permissions.FULL_AUTO and permissions.note_ungated(
                    self.rec.label):
                self.on_event("permission_ungated", self.rec,
                              permissions.UNGATED_LINE)
        return mode

    def _follow_mode(self) -> None:
        """A live worker follows a mode switch (§3.1): its engine is told
        the new effective mode. Codex reads it on the next turn; Claude
        moves into or out of `plan` in place; anything that cannot switch
        in place keeps its spawn mode until it next spawns, while the gate
        (which reads the mode live) enforces the new one regardless."""
        from . import permissions
        bridge = getattr(self, "bridge", None)
        if bridge is None:
            return
        new = self.effective_mode()
        old = permissions.normalize_mode(
            getattr(bridge, "_permission_mode", "") or "")
        bridge._permission_mode = new
        if (old == permissions.READ_ONLY) != (new == permissions.READ_ONLY):
            try:
                bridge.set_permission_mode(
                    "plan" if new == permissions.READ_ONLY else "default")
            except Exception:       # noqa: BLE001 — the gate still holds
                pass

    def redecide_permissions(self) -> int:
        """The mode moved: re-run the policy on this worker's parked asks
        (permission-modes design §1.5) and un-block the record if nothing
        is left waiting on the user. Returns how many were answered."""
        if self.gate is None:
            return 0
        self._follow_mode()
        n = self.gate.redecide()
        if n and self.rec.status == tasks.BLOCKED and self.gate.pending is None:
            self.rec.status = tasks.RUNNING
            self.rec.blocked_since = 0.0
            self.rec.question = ""
            self.store.save(self.rec, reason="permission re-decided under a "
                                             "new mode")
        return n

    def _on_text(self, delta: str) -> None:
        if self.rec.narrate:
            self._narr_buf.append(delta)
        self._tail_line += delta
        while "\n" in self._tail_line:
            line, self._tail_line = self._tail_line.split("\n", 1)
            self._tail_append(line)

    def _tail_append(self, line: str) -> None:
        seq = self.tail.append(line)
        cb = self.on_tail_line
        if cb is not None:
            try:
                cb(line, seq, self.rec.run_id)
            except Exception:
                pass    # a state listener must never cost the worker

    def _on_block_end(self) -> None:
        if self._tail_line.strip():
            self._tail_append(self._tail_line)
        self._tail_line = ""
        text = "".join(self._narr_buf).strip()
        self._narr_buf.clear()
        if text and self.rec.narrate:
            self.on_event("narration", self.rec, text)

    # -- lifecycle -----------------------------------------------------------

    def start(self, first_message: str) -> None:
        self.bridge.start()
        self.rec.status = tasks.RUNNING
        # The OS-level truth restore will check with kill -0. getattr, not
        # attribute access — test fakes have no proc and must stay valid.
        proc = getattr(self.bridge, "proc", None)
        self.rec.pid = proc.pid if proc is not None else 0
        self.store.save(self.rec, reason="started")
        self._send(first_message)

    def _send(self, text: str) -> None:
        """Open a turn, and make sure exactly one thread is watching it.

        One waiter per WORKER, never one per send. Two waiters on one worker
        is what the false finish was made of: the second send's waiter and
        the first send's waiter both woke on the same bridge-wide event, and
        the loser read a turn it had never waited on
        (the false-finish race). A thread that is never started
        cannot race, and — unlike stopping the old waiter — nothing here has
        to be remembered by whoever writes the next send path.

        The lock spans `bridge.send`, so the running waiter cannot pick up
        `_turn` between the old turn being superseded and the new one being
        published. `bridge.send` can block for up to ten seconds waiting on
        an interrupt to resolve; a waiter parked on the lock for that long
        costs nothing, because the turn it would be watching does not exist
        yet.
        """
        with self._turn_lock:
            self._turn = self.bridge.send(text)
            if self._watching:
                return          # the standing waiter follows the new turn
            self._watching = True
            self._waiter = threading.Thread(
                target=self._await_turn, daemon=True,
                name=f"worker-{self.rec.label}")
            self._waiter.start()

    def _stand_down(self, judged) -> bool:
        """May this waiter stop? Only if the turn it just judged is still the
        worker's current one.

        The other half of "one waiter": a send that lands while the waiter is
        deciding a verdict would otherwise find `_watching` still true, start
        no thread, and leave the new turn with nobody on it — the same hole
        as two waiters, seen from the other side. Checked under the lock that
        `_send` holds, so the two cannot interleave.
        """
        with self._turn_lock:
            if self._turn is judged:
                self._watching = False
                return True
        return False

    def _await_turn(self) -> None:
        """The worker's one waiter: watch the current turn, decide what its
        ending MEANS, then either stand down or follow the next turn.

        The loop covers three cases, and keeping them apart is the point.
        A worker **parked on a permission**. The turn clock is a backstop
        against a hang, and a parked worker is not hung — it is doing exactly
        what it was told to do, safely, waiting on a person, with its
        question at the top of the queue and *no clock on it*
        (`_on_permission_ask`). This used to write FAILED anyway, and did so
        four times in one week, at 3600.1s each, over workers whose processes
        were still alive and idle hours later (cause 1). So the timeout re-arms
        while the ask stands.

        A turn **superseded by a send**. Somebody gave this worker more work;
        the turn we were watching was interrupted to make room for theirs.
        Nothing is written — the worker is mid-task, and a verdict here is
        precisely the false finish. We pick up the new turn and carry on.

        Otherwise, the turn genuinely ended, and `_judge_turn` says what that
        means.

        Wrapped (graceful-failure audit G7, §1 #8): an exception anywhere in
        the loop below used to leave `_watching` stuck `True` with nobody
        actually watching — `_send`'s "the standing waiter follows the new
        turn" branch would then never start a fresh one, and the task
        stayed RUNNING forever with no waiter, no verdict, and no error
        anyone could see. `_watching` is reset in the `except` below,
        specifically so the next `_send` spawns a new waiter instead of
        trusting a dead one.
        """
        try:
            self._await_turn_loop()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as e:      # noqa: BLE001 — any class, logged alike
            with self._turn_lock:
                self._watching = False
            try:
                ui.event(
                    "error",
                    f"  ✗ worker {self.rec.label}'s turn watcher died "
                    f"({type(e).__name__}: {e}) — a new one starts on the "
                    f"next send\n{traceback.format_exc().rstrip()}", ui.QUIET)
            except Exception:
                pass

    def _await_turn_loop(self) -> None:
        while True:
            with self._turn_lock:
                mine = self._turn
            turn = self.bridge.wait_for_turn(
                timeout=CFG.WORKER_TURN_TIMEOUT_S, turn=mine)
            # The session id arrives on the init event; record it — and the
            # transcript path it implies — the moment it exists, because the
            # crash fallback reads the transcript when no handover was
            # written.
            if self.bridge.session_id and not self.rec.session_id:
                self.rec.session_id = self.bridge.session_id
                self.rec.transcript_path = _transcript_path(
                    self._workspace(), self.bridge.session_id)
            if turn is None:
                if self._silence_is_terminal():
                    self._stand_down(mine)
                    return
                continue        # parked: nothing changed, wait again
            if getattr(turn, "superseded", False):
                continue        # a send replaced it; follow the new turn
            self._judge_turn(turn)
            if self._stand_down(mine):
                return
            # A send landed while we were judging: stay on duty for it.

    def _judge_turn(self, turn) -> None:
        """One ended turn, one verdict — or none, which is also a verdict."""
        text = turn.full_text.strip()
        if self._retired or self.rec.status == tasks.CANCELLED:
            self.store.save(self.rec)
            return
        if turn.was_interrupted:
            # An interrupt() we sent; cancel() owns the bookkeeping.
            return
        if turn.is_error:
            if self._pause_for_limit(turn):
                return
            if self._fail_for_login(text, getattr(turn, "error_detail", ""),
                                    auth_flag=bool(getattr(turn, "auth_failed", False))):
                return
            self._close(tasks.FAILED)
            note = _harvest(self.rec, "work in flight when the task errored")
            if self._finish_if_delivered(
                    "the CLI returned an error turn after it had delivered",
                    (self._auth_note() or text), note):
                return
            # An error turn's own text is usually empty, so the record's
            # `result` reads "failed" and nothing more — which is exactly
            # the report that sends somebody hunting for a bug in the task.
            # When the bridge saw the credential rejected, SAY THAT: it is
            # the one failure whose fix is not in this worktree at all.
            head = self._auth_note() or text
            self.rec.result = head + (f"\n\n({note})" if note else "")
            self.store.save(self.rec, reason="the CLI returned an error turn")
            self.on_event("failed", self.rec,
                          head[-300:] + (f" — {note}" if note else ""))
            return
        if not text:
            self._turn_without_handover()
            return
        if _is_question(text):
            self.rec.status = tasks.BLOCKED
            self.rec.blocked_since = time.time()
            self.rec.question = _last_sentence(text)
            self.store.save(self.rec, reason="asked a question in words")
            self.on_event("blocked", self.rec, self.rec.question)
            return
        if not _has_finish_line(text):
            self._yield_turn(text)
            return
        # The order here IS the end state being verified, one step at a time:
        # the process is stopped first (`_stop_process`), so the worktree is
        # still and the task cannot go on working behind a record that is
        # about to be judged; then the work is harvested, which is what
        # makes `rec.commits` and `rec.dirty_files` true numbers instead of
        # stale ones; only THEN is a terminal status chosen from those
        # numbers and written (`_close`), and only then is anyone told.
        # Nothing announces a completion it has not already made true.
        #
        # A non-empty handover is necessary but not sufficient for FINISHED,
        # and from here down every line runs behind the finish token, so
        # "at finish" is a claim the worker actually made.
        # A worker can end a turn mid-wait on a backgrounded command ("the
        # linter is still
        # going") — a plausible-sounding handover over a branch that
        # never moved — and be recorded finished, clean, and (because they
        # were empty) trivially "merged"; the janitor then deleted both
        # worktrees and branches. The guard written that day chose BRANCH
        # STATE as its proxy for "did this lane finish", and the night after
        # it, eighteen more lanes yielded with files on the tree and sailed
        # straight through it. The proxy is gone: the
        # `NEWS:` line above is the thing itself. What survives here is the
        # narrower question the branch numbers really answer — a lane that
        # DECLARES itself done over a branch nothing was ever put on has
        # still finished nothing, and that stays FAILED. An analysis-only
        # task that wrote a note but never committed it has `dirty_files > 0`
        # (harvest tries to commit everything loose and only leaves it dirty
        # if the commit itself failed), so it is not caught and reads
        # FINISHED.
        self._stop_process()
        note = _harvest(self.rec, "uncommitted work at finish")
        text = text + (f"\n\n({note})" if note else "")
        # Only a real worktree makes `commits`/`dirty_files` a signal at all
        # — with worktrees off (or no repo), `branches.harvest` short-circuits
        # to all-zero facts for every task, worktree or none, and "zero" there
        # would mean "unmeasured", not "nothing happened".
        harvest_unknown = note.startswith(_HARVEST_ERROR_PREFIX)
        nothing_on_branch = (self.rec.worktree_path and not harvest_unknown
                              and not self.rec.commits
                              and not self.rec.dirty_files)
        if nothing_on_branch and _read_only_deliverable(self.rec):
            # A read-only role's deliverable is a note, not a commit: it is
            # forbidden the worktree and writes to ~/.vori/notes. An empty
            # branch is the NORMAL end state for a planner, not a failure.
            nothing_on_branch = False
        if nothing_on_branch and _workflow_step_output(self.rec, text):
            # A workflow agent step's deliverable is its JSON output line,
            # not a commit: a branch-only step (`git branch X base`) or a
            # fast-forward merge of ANOTHER branch legitimately leaves this
            # one untouched. A step that declared done with no output line
            # still fails here.
            nothing_on_branch = False
        if nothing_on_branch and self.rec.resumed_count:
            # A lane a follow-up reopened (lane reuse) already delivered once;
            # if its work was merged meanwhile, `sync_with_base` moved
            # `base_commit` up to the base, so an empty count here means "no
            # NEW commit", and a follow-up that was a question is answered.
            nothing_on_branch = False
        if nothing_on_branch:
            self._close(tasks.FAILED)
            reason = "the worker ended its turn with nothing on its branch"
            self.rec.result = text
            self.store.save(self.rec, reason=reason)
            self.on_event("failed", self.rec, reason)
            return
        self._close(tasks.FINISHED)
        # FINISHED is asserted from an end state that was CHECKED, not from
        # the mere arrival of a turn-end: a handover exists (above), and
        # either a commit landed or the worktree has nothing loose left in
        # it (checked above). `dirty_files` is non-zero only when the
        # harvest tried to commit and git refused, so the work is not where
        # "finished" implies it is — a real and separately reportable
        # condition, not something to leave in a field nobody reads. The
        # transition reason says which of the two happened, because "the
        # worker wrote a handover" written over an empty result is exactly
        # the log line that made six running workers look done.
        # And it carries the harvest note verbatim, because the old wording
        # ("its worktree is clean") reported the tree as clean BECAUSE the
        # harness had just cleaned it two lines up — `_harvest` commits what
        # it finds and zeroes `dirty_files` doing so. That single line is why
        # harness rescues were invisible in the task log
        # and had to be found by reading `harvest_note` and
        # `git log`. A rescue must be legible from
        # the log row alone.
        if self.rec.dirty_files:
            reason = (f"the worker wrote a handover, but {self.rec.dirty_files}"
                      f" file(s) could not be committed")
        else:
            reason = ("the worker wrote a handover; "
                      + (self.rec.harvest_note or "its worktree was already "
                                                  "clean"))
        self.rec.result = text
        self.store.save(self.rec, reason=reason)
        self.on_event("finished", self.rec, text)

    def _yield_turn(self, text: str) -> None:
        """A turn ended with words but no `NEWS:` line. That is a YIELD.

        Lanes used to be cut off mid-task and written down as FINISHED. Not a
        race, and not one lane believing
        it was done — they said so in the sentence the harness took
        as their handover ("Holding on for the linter
        before saving"). They had ended their turn to wait for a
        background task notification that, under this bridge, can never
        arrive: `claude -p --output-format stream-json` does not own its own
        loop, it emits `result` and blocks on stdin. So they parked, and
        parking is spelled exactly the same way as finishing.
        `_judge_turn` could not tell the two apart because it was asking "did
        the worker say something?". The question it needed is "did the worker
        say it was DONE?", and the answer has been sitting in `WORKER_PROMPT`
        the whole time: a handover closes with a line beginning `NEWS: `.
        Tested against every lane observed it separates the two
        groups with zero errors — every rescued lane lacked the token, every
        lane that emitted it had already committed.

        So: no token, no verdict. The record goes back to RUNNING and the
        lane is sent the one fact it is missing. Three things follow from
        that and are worth being explicit about.

        - **It is capped.** A lane that will not finish would otherwise be
          nudged forever, so `WORKER_MAX_YIELDS` nudges and then `_die` —
          with the lane's own last sentence as the death notice, which is
          better evidence than anything we would write.
        - **A dead process is still a death.** Non-empty text over an exited
          process is not a yield; nothing would read the prompt.
        - **A send that will not go must not vanish.** This runs on the
          waiter thread, and an exception here kills that thread and leaves
          the record RUNNING with nobody watching it — the same silence, by
          another road. Hence the catch.

        The lenient direction is deliberate. A lane that genuinely finished
        but forgot the token gets one extra turn and is told exactly what is
        missing; the same slip today gets it killed mid-work and announced as
        finished. Most lanes that self-commit emit
        the token unprompted, so the common path costs nothing.
        """
        # A turn that ended with tool calls since the last yield made
        # progress — typically a long test run backgrounded and then waited
        # on. That is a wait, not a refusal to finish; only CONSECUTIVE
        # yields with no new activity count toward the cap.
        tools = self.rec.tool_uses
        if tools > getattr(self, "_yield_tools", -1):
            self._yielded = 0
        self._yield_tools = tools
        self._yielded += 1
        last = _last_sentence(text)[:120]
        if self._yielded > CFG.WORKER_MAX_YIELDS:
            self._die(f"ended {self._yielded} turns without a finish line — "
                      f"last said: {last}",
                      "work in flight when the task would not finish")
            return
        proc = getattr(self.bridge, "proc", None)
        if proc is not None and proc.poll() is not None:
            stderr = " / ".join(self.bridge.stderr_tail(6))
            self._die(f"the claude process exited with code {proc.poll()} "
                      f"after a turn with no finish line — last said: {last}"
                      + (f" — stderr: {stderr}" if stderr else ""),
                      "work in flight when the task died")
            return
        reason = (f"turn ended with no NEWS line — treated as a yield, not a "
                  f"finish ({self._yielded} of {CFG.WORKER_MAX_YIELDS}): "
                  f"{last}")
        was = self.rec.status
        self.rec.status = tasks.RUNNING
        self.store.save(self.rec, reason=reason)
        if was == tasks.RUNNING:
            # `save` logs a TRANSITION, and a yield is deliberately not one —
            # the record was running and goes on running. Log it anyway, or
            # the nudge is invisible in exactly the way harness
            # rescues were.
            tasklog.record(self.rec, was, reason=reason)
        try:
            # `_send`, not `bridge.send`: it publishes the new turn under
            # `_turn_lock`, which is what keeps this thread on duty for it.
            # Going round the bridge directly would leave `_turn` pointing at
            # the turn we just judged, `_stand_down` would find them equal,
            # and the waiter would retire over a worker that is still running
            # — nobody watching the very turn we just asked for.
            self._send(RESUME_PROMPT)
        except Exception as e:
            if self._retired or self.rec.status == tasks.CANCELLED:
                return      # a cancel got there first; that verdict is theirs
            self._die(f"could not resume a worker that ended its turn with no "
                      f"finish line: {e} — last said: {last}",
                      "work in flight when the task could not be resumed")

    def _turn_without_handover(self) -> None:
        """A turn ended and the worker said nothing at all. Never a finish.

        FINISHED with `result: ""` used to be written right here, and it is
        the state every false completion was announced from — the summariser
        turns an empty result into "finished, but left no handover", which
        reads as a worker that died doing nothing. An empty turn is not
        evidence of a clean finish; the worker prompt mandates a handover, so
        no text means the ending has some OTHER cause. Two of them, told
        apart by asking the process rather than by a clock:

        - the process is gone: a death this session watched, so FAILED with
          the exit code and stderr as evidence, and the work harvested.
        - the process is alive: the worker is still working, whatever ended
          this turn. The record stays RUNNING — which also keeps it inside
          OPEN_STATES, so reconcile, the orphan sweep and the harvest can all
          still reach its worktree. A false FINISHED removes it from every
          one of those paths permanently.
        """
        proc = getattr(self.bridge, "proc", None)
        exited = proc is not None and proc.poll() is not None
        if exited:
            stderr = " / ".join(self.bridge.stderr_tail(6))
            self._die(f"the claude process exited with code {proc.poll()} "
                      f"before writing a handover"
                      + (f" — stderr: {stderr}" if stderr else ""),
                      "work in flight when the task died")
            return
        tasklog.record(
            self.rec, self.rec.status,
            reason="a turn ended with no handover and the process is still "
                   "alive — still running, not finished")

    def _pause_for_limit(self, turn) -> bool:
        """An error turn that is the engine's usage limit is a pause, not a
        death: park the lane (conversation and worktree kept, no process) and
        hand the wait to `limitwatch`, which resumes it when the limit clears.

        False — and the ordinary FAILED path runs — whenever any part of that
        is unavailable: no watcher installed (nothing would ever wake it), no
        CLI session to resume, an IDE tab (its next message resumes it), or an
        error that is not a limit. Never raises: this sits on the failure path
        and must not add a second failure to the first.
        """
        try:
            from . import engine_errors, limitwatch
            watcher = limitwatch.current()
            if (watcher is None or not self.rec.session_id
                    or self.rec.kind == IDE_KIND):
                return False
            platform = getattr(self.bridge, "platform", "") or self.rec.platform
            message = engine_errors.classify(engine_errors.EngineFailure(
                platform=platform, auth_failed=turn.auth_failed,
                error_detail=turn.error_detail,
                codex_error_info=getattr(turn, "codex_error_info", None)))
            if message.kind is not engine_errors.ErrorKind.RATE_LIMIT:
                return False
            reset = limitwatch.reset_from_claude_event(
                getattr(self.bridge, "rate_limit_info", None))
            self._stop_process()
            note = _harvest(self.rec, "work in flight when the usage limit hit")
            pause = watcher.note_hit(platform, message.log_detail or turn.error_detail,
                                     label=self.rec.label, reset_at=reset)
            self.rec.status = tasks.PARKED
            self.rec.paused_reason = "usage limit"
            self.rec.resume_at = pause.wake_at
            self.rec.pid = 0
            if note:
                self.rec.harvest_note = note
            self.store.save(self.rec, reason="paused on the engine's usage limit")
            self.on_event("paused", self.rec, limitwatch.card_phrase(pause))
            return True
        except Exception as e:      # noqa: BLE001 — see docstring
            tasks.note(f"could not pause '{self.rec.label}' on a usage limit "
                       f"({type(e).__name__}: {e}); failing it instead")
            return False

    def _fail_for_login(self, *texts: str, auth_flag: bool = False) -> bool:
        """A lane that died because the ENGINE'S LOGIN was rejected is not an
        ordinary failure: nothing in the task is wrong, and the raw error
        (a Cloudflare 403 page, on Claude) reads like an outage. Close it
        FAILED with a plain result, put the engine on hold
        (`vori/loginwatch.py`) and — for the first one only — raise the
        "login" event so the user is told once, in one sentence.

        False when it is not a login failure, no watch is installed, or this
        is a VS Code tab (its next message is the retry). Never raises.
        """
        try:
            from . import loginwatch
            watch = loginwatch.current()
            platform = getattr(self.bridge, "platform", "") or self.rec.platform
            if watch is None or self.rec.kind == IDE_KIND:
                return False
            if not loginwatch.is_login_failure(
                    platform, *texts, getattr(self.bridge, "auth_detail", ""),
                    auth_flag=auth_flag):
                return False
            raw = " ".join(t for t in texts if t)[:300]
            self._close(tasks.FAILED)
            note = _harvest(self.rec, "work in flight when the login was rejected")
            msg = loginwatch.message(platform)
            self.rec.result = msg + " This task stopped before it could run."
            self.rec.login_hold = platform
            if note:
                self.rec.harvest_note = note
            self.store.save(self.rec, reason=f"engine login rejected: {raw}")
            first = watch.note_failure(platform, self.rec.label)
            tasks.note(f"worker '{self.rec.label}' stopped: {platform} login "
                       f"rejected ({raw})")
            if first:
                self.on_event("login", self.rec, msg)
            return True
        except Exception as e:      # noqa: BLE001 — failure path, see docstring
            tasks.note(f"login-failure handling for '{self.rec.label}' raised "
                       f"{type(e).__name__}: {e}; failing it the ordinary way")
            return False

    def _auth_note(self) -> str:
        """What to say instead of the exit code, when the engine said no to
        the credential rather than to the work.

        Read off the BRIDGE, not off a turn: by the time a worker is being
        buried the turn may be gone, superseded, or never have resulted at
        all, and "this process was told its token was bad" stays true of
        the process either way. Empty when that never happened, so every
        caller can just `or` its existing detail after it.
        """
        detail = getattr(self.bridge, "auth_detail", "")
        if not detail:
            return ""
        platform = getattr(self.bridge, "platform", "the")
        return (f"{detail} — this task never got to run. Sign the "
                f"{platform} CLI back in and start it again.")

    def _die(self, detail: str, why: str) -> None:
        """Write FAILED with the evidence, and get the work off the tree.

        One place, because every caller needs the same four things done in
        the same order: reap the process (`_close`, which is also what stops
        a "hung" worker burning tokens behind a record that calls it dead),
        harvest — a death is exactly when partial work matters most, and the
        tree is still now the process is gone — then a `result` that says in
        words what was observed ("failed" on its own sent four separate
        investigations looking for an error that never existed), then the
        record, then the session.
        """
        if self._fail_for_login(detail):
            return
        self._close(tasks.FAILED)
        note = _harvest(self.rec, why)
        if self._finish_if_delivered(detail, "", note):
            return
        if note:
            detail = f"{detail} — {note}"
        self.rec.result = self.rec.result or detail
        self.store.save(self.rec, reason=detail)
        self.on_event("failed", self.rec, detail)

    def _finish_if_delivered(self, how_it_ended: str, said: str,
                             note: str) -> bool:
        """Status follows what the task PRODUCED, not how its process exited.

        Called on every abnormal ending (error turn, turn timeout, process
        death, yield cap) after the harvest. If the branch has commits past
        its base, or a read-only role wrote its note, the work exists and the
        record says FINISHED; the exit information survives in `result` and
        the transition reason, so nothing is hidden. Returns False — and the
        caller writes FAILED — only when nothing was produced. The caller
        has already reaped the process (`_close`).
        """
        made = _deliverable(self.rec, harvest_note=note)
        if not made:
            return False
        self.rec.status = tasks.FINISHED
        head = (said or self.rec.result or "").strip()
        tail = (f"(ended abnormally after delivering: {how_it_ended}"
                f" — {made}" + (f" — {note}" if note else "") + ")")
        self.rec.result = (head + "\n\n" if head else "") + tail
        self.store.save(self.rec, reason=f"{how_it_ended}; {made} — finished "
                                         f"on what it produced")
        self.on_event("finished", self.rec, self.rec.result)
        return True

    def _silence_is_terminal(self) -> bool:
        """The turn clock ran out. Is that a death, or just a wait?

        Three outcomes, and the whole point of this function is that they
        used to be one:

        - **parked on a permission** — no clock applies. Nothing is written,
          nothing is reported, and the caller re-arms the wait. A row goes to
          the task log so the silence is still *visible* afterwards; it is
          the record staying BLOCKED that matters.
        - **the process is gone** — a death this session watched, with an
          exit code and stderr to prove it. FAILED, with the evidence in
          `result` (never a bare label).
        - **alive, nothing pending, no reply** — the genuine hang the
          backstop was built for. Also FAILED, and `result` says exactly
          that, in seconds, so nobody has to guess later.

        Returns True when the waiter should stop — a terminal state was
        written here, or somebody else already owns this worker's verdict.
        False means "still waiting, go round again".
        """
        if self._retired or self.rec.status == tasks.CANCELLED:
            return True             # somebody else owns this verdict
        waited = CFG.WORKER_TURN_TIMEOUT_S
        proc = getattr(self.bridge, "proc", None)
        exited = proc is not None and proc.poll() is not None
        parked = self.gate.pending if self.gate is not None else None
        if not exited and (parked is not None
                           or self.rec.status == tasks.BLOCKED):
            # The process check comes FIRST on purpose: a parked worker whose
            # process has died is holding an ask nobody can ever answer, and
            # re-arming over that would wait forever on a conversation that
            # no longer exists.
            for_s = int(time.time() - (self.rec.blocked_since or time.time()))
            tasklog.record(
                self.rec, self.rec.status,
                reason=(f"turn timeout after {waited}s ignored — parked "
                        f"{for_s}s on: {self.rec.question or 'a question'}"))
            return False
        if exited:
            stderr = " / ".join(self.bridge.stderr_tail(6))
            # An exit code is only worth reporting when nothing better is
            # known, and a rejected credential is strictly better: the same
            # "exited with code 1" covers a crash, a bad flag and an expired
            # token, and only one of those is fixed by signing in.
            detail = self._auth_note() or (
                f"the {getattr(self.bridge, 'platform', 'claude')} process "
                f"exited with code {proc.poll()}"
                + (f" — stderr: {stderr}" if stderr else ""))
            why = "work in flight when the task died"
        else:
            # Alive and silent. Say so in words: "failed" alone sent four
            # separate investigations looking for an error that never existed.
            detail = (f"no reply in {waited}s — the process was still alive "
                      f"and nothing was waiting on an answer")
            why = "work in flight when the task stopped answering"
        # A death is exactly when the partial work matters most, and `_die`
        # reaps the process before it harvests — so on both branches the tree
        # is still by the time anything is committed, and a worker that was
        # merely wedged stops burning tokens behind a record that calls it
        # dead. The commit takes the tree exactly as it stands without
        # discarding anything: half a file on a branch beats a whole one
        # nobody can find.
        self._die(detail, why)
        return True

    def _stop_process(self) -> None:
        """Stop the worker's CLI process, without writing a verdict onto the
        record. Split out of `_close` so a caller can stop the process,
        harvest the now-still worktree, and THEN decide the status the
        harvest implies — `_judge_turn`'s finish path is the one caller that
        needs the process gone before it knows what status to write.

        Idempotent: `bridge.interrupt()`/`bridge.stop()` are both no-ops on a
        process that is already gone, so calling this and then `_close`
        (which calls it again) costs nothing.
        """
        self._retired = True
        # Separate blocks on purpose: a bridge that cannot be interrupted
        # must still be STOPPED — one failure here used to be enough to leave
        # a process alive under a closed record.
        try:
            self.bridge.interrupt()     # cut a turn still in flight
        except Exception:
            pass
        try:
            self.bridge.stop()          # stdin, then SIGTERM, then SIGKILL
        except Exception:
            pass

    def _close(self, status: str) -> None:
        """A task becomes terminal by having its PROCESS reaped, here, first.

        The invariant, in one place because it was previously in none: if the
        record says finished, the process is gone; if the process is alive,
        the record does not say finished. Nothing else may write a closed
        status onto a record that owns a live worker.

        This is the expensive half of the false finish. A record going
        terminal used to leave the `claude -p` running — nothing in the
        finish path ever stopped it — so a worker was only ever reaped when
        the whole session ended. A FALSE finish made that permanent and
        invisible at once: gone from the board, gone from every recovery
        path (`_is_dead` ignores closed records), still burning tokens.
        Workers could go on running with none of them on the board.

        Order matters and is the point. Interrupt, then stop, THEN let the
        caller harvest and save: with the process provably gone the worktree
        is still, so the commit catches whole files, and there is no window
        in which the record reads finished while the worker is still
        writing. `_retired` goes up first so the waiter treats the silence it
        is about to see as ordered rather than suffered.
        """
        if status not in tasks.CLOSED_STATES:
            return
        self._stop_process()
        # the process is gone: nothing can answer what it had parked, and a
        # card for it must not outlive it
        self._drop_asks(status)
        self.rec.status = status
        if self.bridge.alive:
            # stop() escalates to SIGKILL, so this should be unreachable —
            # which is exactly why it must be visible rather than assumed.
            tasklog.record(self.rec, self.rec.status,
                           reason=(f"the process for '{self.rec.label}' would "
                                   f"not stop; pid {self.rec.pid} may still "
                                   f"be running"))
            return
        # Nothing to look for any more. A pid left on a closed record is a
        # number the OS is free to hand to something else.
        self.rec.pid = 0

    def retire(self) -> None:
        """Stop the process WITHOUT writing a verdict — for the callers that
        own the verdict themselves (sleep-resume rebuilding this worker,
        session teardown). The waiter thread will wake to a dead process and
        must not race the real decision; `_retired` is what tells it so."""
        self._retired = True
        try:
            self.bridge.stop()
        except Exception:
            pass
        self._drop_asks("retired")

    def _drop_asks(self, why: str) -> None:
        """Whatever this worker had parked on the permission gate can never
        be answered now; its cards must not outlive it."""
        if self.gate is not None:
            try:
                self.gate.drop_all(why)
            except Exception:
                pass

    def _on_tool_result(self, result: dict) -> None:
        """A tool's result payload, as the CLI reported it. A lane has no use
        for it; a VS Code tab turns file results into linked lines."""

    def _on_tool_use(self, name: str, inp: dict) -> None:
        # Narration must be grounded in actual events, never stale status —
        # confidently wrong narration is worse than silence (§2.2). Count and
        # forward; the session decides what is worth saying.
        self.rec.tool_uses += 1
        detail = str(inp.get("command") or inp.get("file_path")
                     or inp.get("pattern") or "")[:100]
        self._tail_append(f"⟩ {name}  {detail}".rstrip())
        self.on_event("tool", self.rec, name)

    # -- the verbs that reach a live worker ----------------------------------

    def send_message(self, text: str) -> tuple[bool, str]:
        """One verb for both answering a question and unprompted redirection —
        a worker is just another persistent CLI process on the bridge.

        EXCEPT when the worker is parked on the permission gate. There are two
        different reasons a worker is BLOCKED — it asked a question in words,
        or an ask-tier tool call parked — and they are answered down different
        channels. A parked permission is an OPEN control_request the CLI is
        holding; injecting a new user turn while it is outstanding aborts it,
        and the worker gets back `AbortError: Stream closed` on a tool call it
        can no longer complete. A worker can be killed exactly this way by a
        well-meaning `send`
        carrying the word "yes". Route consent to the gate, never to the wire.
        """
        from . import permissions   # deferred, as in __init__

        # A closed task has no process — that is now an invariant (`_close`),
        # not a hope. Refuse in words rather than writing down a pipe that
        # isn't there: `send` used to answer "ok" to a finished task and drop
        # the message on the floor, which is the same class of lie as the
        # false finish, told in the other direction.
        if self.rec.status in tasks.CLOSED_STATES or not self.alive:
            return (False, f"{self.rec.label} is {self.rec.status} and its "
                    f"process is gone — nothing can be sent to it; resume or "
                    f"spawn a new task instead")
        pending = self.gate.pending if self.gate is not None else None
        if pending is not None:
            always = permissions.always_answer(text)  # ""|"tool"|"server"
            answer = True if always else permissions.consent_answer(text)
            if answer is None:
                # Not a consent token. Do NOT push it down the wire — that is
                # the exact move that aborts the open request. The ask stands.
                return (False, "worker is parked on a permission — answer it "
                        "with allow, deny, \"always allow\", or \"always "
                        "allow all\", not a message")
            decision = self.resolve_permission(
                answer, why=text.strip()[:200], always=always or "")
            self.on_event("unblocked", self.rec, "")
            if always and decision is not None:
                # This path has no mouth, so the confirmation rides back on
                # the return value — which is what the browser toasts and
                # what the model relays. It is never silent.
                return (True, permissions.grant_outcome(decision, always))
            return (True, "allowed" if answer else "denied")

        was_blocked = self.rec.status == tasks.BLOCKED
        if was_blocked:
            self.rec.blocked_since = 0.0
            self.rec.question = ""
        # Somebody outside gave this worker new work, so the yield budget is
        # not spent: a task that answers three follow-ups without declaring
        # itself finished is behaving correctly, and dying on the fourth
        # would be the false finish's mirror image.
        self._yielded = 0
        self.rec.status = tasks.RUNNING
        self.store.save(self.rec, reason=("answered and resumed" if was_blocked
                                          else "sent a message"))
        if was_blocked:
            # The question this worker was holding open is answered. Anyone
            # still planning to raise it — the outbound queue holds blocked
            # lines with NO expiry, precisely because open loops must not
            # time out — needs to hear that the loop closed.
            self.on_event("unblocked", self.rec, "")
        self._echo_sent(text)
        self._send(text)
        return (True, "sent")

    def _echo_sent(self, text: str) -> None:
        """Put a delivered message into THIS worker's own tail, so every
        surface showing this agent (and a reload, via `agent.tail`) shows
        what was said to it. The tail is per worker, so the line can never
        reach another agent's panel or the main conversation. Shape: a
        `▌ you  sent to <role>` header, then the text, each line behind the
        same `▌ ` gutter the conversation's user bubble uses — the web
        terminal inks lines that start with it in the --you hue."""
        who = self.rec.role or self.rec.label
        self._tail_append(f"{SENT_GUTTER}you  sent to {who}")
        for line in text.strip().split("\n"):
            self._tail_append(f"{SENT_GUTTER}{line}")

    def interrupt(self) -> None:
        # First-class, and the SAME control-request mechanism as barge-in —
        # not a second path that can rot.
        self.bridge.interrupt()

    def cancel(self) -> str:
        """Halt first, report second. Reverting is the caller's third step.

        Never ask "are you sure?" while the worker keeps writing files — the
        halt is immediate. What comes back is the honest partial state, not a
        cheerful "cancelled!".
        """
        # `_close` is the halt: this verdict is mine, the waiter's isn't, and
        # the process is gone before the record claims anything.
        self._close(tasks.CANCELLED)
        # Cancelled on disk BEFORE the harvest, because the harvest is a git
        # commit and can take real seconds: if vori dies inside it the record
        # must already say cancelled, not running.
        self.store.save(self.rec, reason="cancelled")
        # Halted, THEN harvested. A cancelled task's half-finished work is the
        # partial state the user most needs to be able to look at, so it goes onto
        # the branch before anyone is told the task is gone. Reverting is
        # still the user's separate decision — and now it is a decision they can take,
        # because there is a commit to revert.
        note = _harvest(self.rec, "work in flight when the task was cancelled")
        state = f"{self.rec.tool_uses} tool calls in"
        if note:
            state += f" — {note}"
        elif self.rec.commits:
            state += (f", its work is committed on "
                      f"{self.rec.branch or self.rec.head_commit}")
        else:
            state += ", nothing changed on disk"
        # Keep it. This used to exist for exactly one socket reply and then
        # vanish, which is why all four cancelled records in the diagnosis
        # window had an empty summary and no recoverable story.
        self.rec.summary = f"cancelled — {state}"
        self.store.save(self.rec)
        self.on_event("cancelled", self.rec, state)
        return state

    @property
    def alive(self) -> bool:
        return self.bridge.alive


IDE_ADDENDUM = """\

# You are in a VS Code chat tab
The user is talking to you from an editor, in the folder you are running in,
on whatever branch is checked out. Answer in text, not speech: no spoken
register, no filler. When you point at code, cite it as `path:line`. Do not
commit, branch or merge unless you are asked to. A request that belongs to
Ginu itself, not to this folder (a task for a lane, a reminder, a question
about the user's other work), is forwarded with `taskctl`, not done here.
"""


_TYPED_LOG = None


def _typed_log():
    """A `TurnModel` used only for its row writer (`log`): the same file, the
    same INCOGNITO/TURN_LOG guards, and `typed` is not a row the eagerness
    learner watches. Built lazily; it opens no model until asked to decide."""
    global _TYPED_LOG
    if _TYPED_LOG is None:
        from .turn_model import TurnModel
        _TYPED_LOG = TurnModel()
    return _TYPED_LOG


def lane_pretool_hooks(hook_script: str, subagent_script: str) -> list:
    """A lane's PreToolUse hooks: the review lease, and the sub-agent matcher
    (vscode design §13.3, T36). A lane has no IDE lease id, so
    `/subagent-check` always answers "Lanes don't spawn sub-agents." """
    return ide_hooks_settings(hook_script, subagent_script)["hooks"]["PreToolUse"]


def ide_hooks_settings(hook_script: str, subagent_script: str = "") -> dict:
    """The hooks a VS Code tab's CLI spawns with: the review lease, plus the
    sub-agent check when `subagent_script` is given (design §13.3). Never a
    `Stop` hook — that one is the lanes' finish guard, and a tab never
    finishes (design §3.2). The sub-agent tool is `Agent` in a hook payload
    and `Task` in the init list (T3 spike), so the matcher names both."""
    pre = [{
        "matcher": "Write|Edit|NotebookEdit",
        "hooks": [{"type": "command", "command": f"python3 {hook_script}"}],
    }]
    if subagent_script:
        pre.append({
            "matcher": "Agent|Task",
            "hooks": [{"type": "command",
                       "command": f"python3 {subagent_script}"}],
        })
    return {"hooks": {"PreToolUse": pre}}


def _runs_claude_binary(platform: str | None) -> bool:
    """Sub-agents exist only where the Claude binary runs the tab (Claude,
    DeepSeek): the tool and the hook are known there. Codex and Gemini tabs
    delegate through lanes only (design §13.2)."""
    from . import models
    return models._effective_adapter(platform or None).name in (
        "claude", "deepseek")


def _model_rank(spec: str, platform: str | None) -> int | None:
    """Where a model name sits on the tier ladder, or None if it can't be
    placed. The platform's own adapter first, then the Claude names a call
    may use whatever the platform (`haiku`, `sonnet`, `opus`, full ids)."""
    from . import models
    spec = (spec or "").strip().lower()
    if spec in models.TIERS:
        return models.TIERS.index(spec)
    for adapter in (models._effective_adapter(platform or None), models.CLAUDE):
        for tier, name in adapter.tiers.items():
            if spec == name.lower() or (adapter is models.CLAUDE
                                        and name.lower() in spec):
                return models.TIERS.index(tier)
    return None


# -- file separation (design §4.3, T15) ---------------------------------------
# Every file a tab writes is leased to that tab under its own standing lease
# id, in a `LeaseTable` of its own (not the review table: a tab's lease timing
# out is not a review timing out, and must not be announced as one). The
# main brain and every other tab ask it through the same `/lease-check` the
# review leases use, and are told who to forward the change to.
_FILE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})


def _tab_title(label: str) -> str:
    pool = _current
    rec = None
    if pool is not None:
        w = pool.workers.get(label)
        rec = w.rec if w is not None else pool.store.load(label)
    return (rec.title if rec is not None and rec.title else "") or label


def _ide_deny_reason(holder: str, caller: str | None) -> str:
    """The sentence the blocked agent reads. It names the tab holding the
    file, because forwarding the change there is the whole instruction."""
    forward = (f"Forward the change with `taskctl send {holder} …` and tell "
               f"the user you did.")
    if caller is not None:
        return (f'Another VS Code chat ("{_tab_title(holder)}") is editing '
                f"this file. {forward}")
    return f"VS Code is editing this file. {forward}"


def _ide_lease_expired(label: str, paths: list[str]) -> None:
    """Ten minutes after a tab's last turn ended: its files are free, and
    `touching` says so."""
    pool = _current
    w = pool.workers.get(label) if pool is not None else None
    if isinstance(w, IdeWorker) and w.touching:
        w.touching = []
        w._changed()


ide_leases = LeaseTable(on_expire=_ide_lease_expired,
                        timeout_s=CFG.IDE_TOUCH_HOLD_S,
                        deny_reason=_ide_deny_reason)


class IdeWorker(Worker):
    """One VS Code chat tab: a persistent CLI process in the folder the user
    has open. Not a lane — no worktree, no branch, no harvest, no finish.

    The folder lives in `rec.workdir`; `rec.worktree_path` is always empty,
    which is what switches every branch/commit/delivery/reaper path off by
    construction. The overrides below are the second guard."""

    def __init__(self, rec, store, on_event):
        rec.kind = IDE_KIND
        rec.worktree_path = ""
        rec.branch = rec.base_branch = ""
        if not rec.workdir:
            raise RuntimeError("an ide worker needs a folder to work in")
        # Before the bridge is built: it travels in the process env, never in
        # prompt text, and stays this tab's across park and resume.
        self.lease_id = ide_leases.register(rec.label)
        super().__init__(rec, store, on_event)
        # Park clocks (design §3.2b), all `clock.now()` — durations, never
        # written to disk. `_idle_since` is set when a turn ends.
        self._idle_since = clock.now()
        self.client_connected = True
        self._client_gone_at = 0.0
        self._compacting = False
        self._compact_broken = False
        # Memory in, corpus out (design §3.4). `turn_context` is the main
        # session's `_turn_context`, handed in by the pool; None (a bare
        # pool, a test) means no recall, never an error.
        self.turn_context: Callable[..., str] | None = None
        self._started_at = datetime.now(timezone.utc)
        self._turns = 0
        self._user_turns = 0
        self._first_ask = ""
        # The tab's own conversation for the `ide` slice (design §12, T13):
        # bounded, and never the main conversation's. `touching` is the set
        # of files this tab holds leases on: what it wrote, until ten minutes
        # after its last turn ended, or until it parks (design §4.3).
        self.lines: list[dict] = []
        self.touching: list[str] = []
        # Set by the pool (flag-on); told after every change to the above
        # and to `client_connected`. A listener must never cost the tab.
        self.on_change: Callable[["IdeWorker"], None] | None = None
        # A model change on a live process waits for the turn to end; the
        # next message then restarts it on `--resume` (design §3.5).
        self.model_dirty = False
        # Auto (design §3.5): the last pick, the tier it sets up the next
        # step-down check against, and whether a compaction just ran.
        self.auto_pick: dict = {}
        self._auto_tier: str | None = None
        # Foreground sub-agents this tab has running, by the call that
        # started them, and how many this turn has started (design §13.3).
        # Both end with the turn: an interrupt takes the children with it.
        self.subagents: dict[str, float] = {}
        self._subagent_turn_n = 0
        self._subagent_turn_id = ""
        # The record's view of them (design §13.5): `{id, description,
        # started_at, tools, status}` for the current turn, the last five.
        # Not persisted — a turn's sub-agents die with its process.
        self.subagent_log: list[dict] = []
        self._typed_pending: dict | None = None
        self._turn_subagents = 0
        self._call_parent: dict[str, str] = {}      # call id -> its sub-agent
        self._ask_sub: dict[str, str] = {}          # permission request -> label
        self._agent_call: dict[str, str] = {}       # CLI agent id -> its call id
        self._sub_counted: dict[str, int] = {}      # call id -> nested calls seen
        self._sub_reported: dict[str, int] = {}     # call id -> the CLI's count
        self._after_compaction = False
        # The text `send_message` already picked for, so `_send` does not
        # pick twice; and the model the live process was built with, so an
        # Auto turn restarts only when the pick actually moved.
        self._auto_for: str | None = None
        self._live_model = ""
        # Spoken messages the router sent here (design §4.2): `voice_pending`
        # waits for the turn in flight to end rather than interrupting it;
        # `_via` marks a message's `you` line as spoken when it goes.
        self.voice_pending: list[str] = []
        self._via: dict[str, str] = {}
        # T34: the turn in flight was asked for aloud, so its reply is said
        # as one sentence through `on_voice_reply` (the session's mouth).
        self._turn_voice = False
        self.on_voice_reply: Callable[[str], None] | None = None
        self._speak_thread: threading.Thread | None = None

    def _changed(self) -> None:
        cb = self.on_change
        if cb is not None:
            try:
                cb(self)
            except Exception:
                pass

    def _build_bridge(self) -> None:
        super()._build_bridge()
        # Set after construction: only the Claude-binary bridge reads them,
        # and no other engine's constructor needs to know (§13.5, §13.6).
        self.bridge.on_tool_call = self._on_tool_call
        self.bridge.on_permission_meta = self._on_permission_meta
        self.bridge.on_task_event = self._on_task_event
        if self.gate is not None:
            self.gate.subagent_of = lambda rid: self._ask_sub.get(rid, "")
        self._live_model = self._bridge_model(self.rec.platform or None)

    def _on_tool_call(self, call: dict) -> None:
        """Every tool call on the stream, with the call it ran under (A22). A
        call with no parent that is the sub-agent tool starts a sub-agent; one
        with a parent is that sub-agent's own work, counted against it."""
        cid, parent = call.get("id") or "", call.get("parent") or ""
        if cid and parent:
            self._call_parent[cid] = parent
        if parent:
            self._sub_counted[parent] = self._sub_counted.get(parent, 0) + 1
            self._set_tools(parent)
            return
        if call.get("name") not in ("Task", "Agent") or not cid:
            return
        inp = call.get("input") or {}
        self._start_subagent(cid, inp.get("description") or inp.get("prompt"))

    def _set_tools(self, cid: str, reported=None) -> None:
        """A sub-agent's tool count: what its nested calls added up to, or
        what the CLI's own `task_*` events say, whichever is larger."""
        if isinstance(reported, int):
            self._sub_reported[cid] = reported
        n = max(self._sub_counted.get(cid, 0), self._sub_reported.get(cid, 0))
        for sa in self.subagent_log:
            if sa["id"] == cid and sa["tools"] != n:
                sa["tools"] = n
                self._changed()

    def _start_subagent(self, cid: str, description) -> dict:
        for sa in self.subagent_log:
            if sa["id"] == cid:
                return sa
        # `subagents` (the caps) stays the hook's: counting here too would
        # make three parallel calls in one message refuse each other.
        sa = {"id": cid, "description": " ".join(
                  str(description or "sub-agent").split())[:80],
              "started_at": clock.wall(), "tools": 0, "status": "running"}
        self.subagent_log.append(sa)
        self._turn_subagents += 1
        del self.subagent_log[:-5]
        self._changed()
        return sa

    def _on_task_event(self, ev: dict) -> None:
        """The CLI's own word on a sub-agent: started (with the id its asks
        carry), progress (its tool count), and how it ended."""
        cid = ev.get("tool_use_id") or ""
        if not cid:
            return
        kind = ev.get("subtype")
        if kind == "task_started":
            sa = self._start_subagent(cid, ev.get("description"))
            sa["description"] = " ".join(
                str(ev.get("description") or sa["description"]).split())[:80]
            if ev.get("task_id"):
                self._agent_call[ev["task_id"]] = cid
            self._changed()
        elif kind == "task_progress":
            self._set_tools(cid, (ev.get("usage") or {}).get("tool_uses"))
        elif kind == "task_notification":
            self._set_tools(cid, (ev.get("usage") or {}).get("tool_uses"))
            status = str(ev.get("status") or "completed")
            self._finish_subagent(
                cid, "ended" if status == "completed" else status)

    def _on_permission_meta(self, request_id: str, req: dict) -> None:
        """Which sub-agent is asking, when the CLI says (A21). Unsaid means
        the ask is the chat's own and shows unlabelled."""
        sub = (self._agent_call.get(req.get("agent_id") or "")
               or req.get("parent_tool_use_id")
               or self._call_parent.get(req.get("tool_use_id") or "") or "")
        for sa in self.subagent_log:
            if sa["id"] == sub:
                self._ask_sub[request_id] = sa["description"]
                break
        self._ask_sub.pop("", None)

    def _finish_subagent(self, call_id: str, status: str = "ended") -> None:
        self.subagents.pop(call_id, None)
        for sa in self.subagent_log:
            if sa["id"] == call_id and sa["status"] == "running":
                sa["status"] = status
                self._changed()

    def _add_line(self, kind: str, text: str, **extra) -> None:
        from .state.schema import IDE_LINE_BOUND
        self.lines.append({"kind": kind, "text": text,
                           "at": clock.wall(), **extra})
        del self.lines[:-IDE_LINE_BOUND]
        self._changed()

    def _on_tool_result(self, result: dict) -> None:
        """A file edit becomes a line that knows where it happened: the
        absolute `path` and the first hunk's `line` (`activity.Entry`), which
        is what a click opens. Reads and non-file tools stay silent, as they
        do in the main conversation."""
        parent = ""
        if isinstance(result, dict):
            self._finish_subagent(result.get("_tool_use_id") or "")
            parent = result.get("_parent_tool_use_id") or ""
        try:
            entry = activity.summarise(result)
        except Exception:
            return
        if entry is None or entry.tool == "read" or not entry.path:
            return
        try:
            rel = os.path.relpath(entry.path, self.rec.workdir)
        except ValueError:
            rel = entry.path
        if rel.startswith(".."):
            rel = entry.path
        head = f"✎ {rel}" + (f"  {entry.counts}" if entry.counts else "")
        if entry.note:
            head += f"  ({entry.note})"     # `userModified`: changed under it
        extra = {"path": entry.path}
        if entry.line:
            extra["line"] = entry.line
        if parent:
            extra["parent"] = parent    # folds under that sub-agent's line
        self._add_line("tool", head, **extra)

    def _on_tool_use(self, name: str, inp: dict) -> None:
        """The touch set (design §4.3): a file this tab is about to write is
        leased to it, unless another tab already holds it — then the lease
        hook denies the write and names that tab. `Read` doesn't count."""
        super()._on_tool_use(name, inp)
        if name not in _FILE_TOOLS:
            return
        path = str(inp.get("file_path") or inp.get("notebook_path") or "")
        if not path:
            return
        real = os.path.realpath(os.path.join(self.rec.workdir,
                                              os.path.expanduser(path)))
        if ide_leases.claim(self.rec.label, real) and real not in self.touching:
            self.touching.append(real)
            self._changed()

    def _release_leases(self) -> None:
        ide_leases.release(self.rec.label)
        if self.touching:
            self.touching = []
            self._changed()

    @property
    def session_key(self) -> str:
        """The `sessions` log id: one tab, one session, so three tabs are
        three conversations to the dreamer."""
        return f"ide-{self.rec.label}"

    def _send(self, text: str) -> None:
        """Every user message passes here — first message, follow-up, resume.
        The compaction command is the one thing that is not the user's."""
        from .compaction import COMPACT
        # A turn is opening: the leases hold, whatever its length.
        ide_leases.pin(self.rec.label, True)
        if self._compacting or text == COMPACT:
            return super()._send(text)
        if self._auto_for != text:
            self._auto(text)
        self._auto_for = None
        self.rec.ide_turns += 1
        self.subagent_log = []          # the record is the current turn's
        self._record_user(text)
        via = self._via.pop(text, "")
        self._turn_voice = via == "voice"
        self._add_line("you", text, **({"via": via} if via else {}))
        payload = text
        if self.turn_context is not None:
            try:
                ctx = self.turn_context(text, folder=self.rec.workdir)
            except Exception:
                ctx = ""        # recall failing must not cost the turn
            if ctx:
                payload = f"{ctx}\n\n{text}"
        super()._send(payload)

    def _auto(self, text: str, chips=None) -> None:
        """Pick this message's tier when the tab is on Auto (design §3.5).
        Cold means the cache is gone anyway: the first turn, the first after a
        compaction, or an idle stretch longer than the prompt cache lives."""
        if self.rec.model != "auto":
            self.auto_pick = {}
            return
        from . import ide_auto, models
        cold = ide_auto.cache_cold(
            first_turn=self.rec.ide_turns == 0,
            after_compaction=self._after_compaction,
            idle_s=clock.now() - self._idle_since)
        self._after_compaction = False
        tier, rule = ide_auto.pick(text, chips, self._auto_tier, cold)
        self._auto_tier = tier
        self.auto_pick = {
            "model": models.for_worker(tier, platform=self.rec.platform or None),
            "tier": tier, "auto_rule": rule}
        self._changed()

    def _bridge_model(self, platform):
        if self.rec.model == "auto":
            from . import models
            tier = self.auto_pick.get("tier") or models.STANDARD
            return models.for_worker(tier, platform=platform)
        return super()._bridge_model(platform)

    # -- the corpus (design §3.4) --------------------------------------------
    # Every writer below is behind CFG.INCOGNITO, as the main session's
    # `_log_turn` is: under incognito a tab still works and leaves no trace.

    def _record_user(self, text: str) -> None:
        if CFG.INCOGNITO:
            return
        self._turns += 1
        self._user_turns += 1
        self._first_ask = self._first_ask or " ".join(text.split())
        session_log.record_turn("user", text, session=self.session_key,
                                via="vscode")
        self._transcript("user", text)
        # Written when the turn ends, not now: `subagents: n` is how many the
        # turn started, so real use can set the caps later (design §13.4).
        self._flush_typed()
        self._typed_pending = {"chars": len(text), **self.auto_pick}
        self._turn_subagents = 0

    def _flush_typed(self) -> None:
        row, self._typed_pending = self._typed_pending, None
        if row is None:
            return
        try:
            _typed_log().log("typed", via="vscode",
                             subagents=self._turn_subagents, **row)
        except Exception:
            pass

    def _record_reply(self, text: str) -> None:
        if CFG.INCOGNITO or not text.strip():
            return
        self._turns += 1
        session_log.record_turn("vori", text, session=self.session_key,
                                via="vscode")
        self._transcript("vori", text)

    def _record_summary(self) -> None:
        if CFG.INCOGNITO or not self._user_turns:
            return
        ask = self._first_ask
        if len(ask) > 160:
            ask = ask[:160].rstrip() + "..."
        folder = os.path.basename(self.rec.workdir.rstrip("/\\")) or self.rec.workdir
        session_log.record_summary(
            self.session_key, f"VS Code chat in {folder}: {ask}",
            started=self._started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            turns=self._turns, user_turns=self._user_turns,
            cli_session=self.rec.session_id, cli_workdir=self.rec.workdir)

    def _transcript(self, who: str, text: str) -> None:
        """`ide-<tab id>-<date>.md`, the main transcript's shape: a bold
        speaker, then the words."""
        try:
            os.makedirs(CFG.TRANSCRIPT_DIR, exist_ok=True)
            path = os.path.join(
                CFG.TRANSCRIPT_DIR,
                f"{self.session_key}-{self._started_at.astimezone():%Y-%m-%d}.md")
            name = "you" if who == "user" else "claude"
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"**{name}**: {text.strip()}\n\n")
        except Exception:
            pass

    def _workspace(self) -> str:
        return self.rec.workdir

    def _bridge_workdir(self) -> str | None:
        return self.rec.workdir

    def _bridge_effort(self, platform: str | None) -> str:
        # An Auto tab runs at the effort of the tier Auto picked this turn.
        if self.rec.model == "auto":
            from . import models
            tier = self.auto_pick.get("tier") or models.STANDARD
            return models.effort_for(tier, platform=platform)
        # A tab stores the `(model, effort)` it was given, not a tier: the
        # same Codex model at two efforts is two choices (design §3.5).
        return self.rec.effort or super()._bridge_effort(platform)

    def _compose_prompt(self, role_prompt: str) -> str:
        return main_prompt + IDE_ADDENDUM

    def _wiring(self) -> dict:
        # The sub-agent matcher is in the file only for a tab whose platform
        # runs the Claude binary; any other gets the lease-only file.
        if (ide_wiring.get("settings_path_plain")
                and not _runs_claude_binary(self.rec.platform)):
            return {**ide_wiring,
                    "settings_path": ide_wiring["settings_path_plain"]}
        return ide_wiring

    def _extra_env(self) -> dict:
        # `taskctl spawn` in this tab's process reads it back: the lane it
        # spawns carries `ide:<this tab>` (design §3.2a).
        env = {"VORI_IDE": self.rec.label, "VORI_LEASE_ID": self.lease_id}
        if _runs_claude_binary(self.rec.platform):
            env["CLAUDE_CODE_SUBAGENT_MODEL"] = self._subagent_model()
        return env

    def _subagent_model(self) -> str:
        """Sub-agents run on the worker role for this tab's platform (design
        §13.4) — the env sets the default; a call that names a model is
        checked by `/subagent-check`. A tab on a cheaper tier than the worker
        role keeps its own: a sub-agent never outranks its chat."""
        from . import models
        platform = self.rec.platform or None
        worker = models.resolve(models.WORKER, platform=platform)
        own = self._bridge_model(platform)
        w_rank, o_rank = _model_rank(worker, platform), _model_rank(own, platform)
        if w_rank is not None and o_rank is not None and o_rank < w_rank:
            return own
        return worker

    def subagent_refused(self, reason: str, call_id: str = "") -> None:
        self._finish_subagent(call_id, "refused")
        self._add_line("system", f"sub-agent refused: {reason}")

    def running_subagents(self) -> int:
        """How many the stream says are running now (design §13.5)."""
        return sum(1 for sa in self.subagent_log if sa["status"] == "running")

    def _end_subagents(self) -> None:
        for sa in self.subagent_log:
            if sa["status"] == "running":
                sa["status"] = "stopped"        # the turn ended around it
        self.subagents.clear()
        self._call_parent.clear()
        self._ask_sub.clear()
        self._agent_call.clear()
        self._sub_counted.clear()
        self._sub_reported.clear()
        self._subagent_turn_n = 0
        self._subagent_turn_id = ""

    def note(self, text: str) -> None:
        """A `system` line in this tab: news from a lane the tab spawned. It
        is the tab's own conversation and nothing else's."""
        self._add_line("system", text)

    def _judge_turn(self, turn) -> None:
        """Every turn end is `idle`. A tab never finishes: no question ->
        BLOCKED, no yield, no nudge, no `WORKER_MAX_YIELDS`, no finished
        event, and nothing pushed outward. An error turn is written down and
        the tab stays open — the next message resumes it."""
        self._flush_typed()
        if self._retired or self.rec.status == tasks.CANCELLED:
            self.store.save(self.rec)
            return
        if turn.was_interrupted:
            # Stop, or a spoken "stop". A send that replaced the turn never
            # reaches here (the waiter follows a superseded turn), so the tab
            # is now simply waiting, and a message queued behind the turn can
            # go (design §4.2).
            self._compacting = False    # an abandoned /compact leaves history whole
            self._idle()
            self.store.save(self.rec, reason="turn interrupted")
            return
        if self._compacting:
            self._compacting = False
            if getattr(turn, "compact_error", "") or turn.is_error:
                self._compact_broken = True     # don't spend a turn per turn
                ui.event("error", f"  ✗ tab {self.rec.label}: /compact failed "
                         f"({getattr(turn, 'compact_error', '') or 'error turn'})",
                         ui.QUIET)
            self._idle()
            self._after_compaction = True
            self.store.save(self.rec, reason="compacted")
            return
        if turn.is_error:
            head = self._auth_note() or turn.full_text.strip() or "error turn"
            self.rec.result = head
            reason = "the CLI returned an error turn; the tab stays open"
            ui.event("error", f"  ✗ tab {self.rec.label}: {head[-300:]}",
                     ui.QUIET)
            self._add_line("error", head[-300:])
        else:
            reason = "turn ended"
            self._record_reply(turn.full_text)
            if turn.full_text.strip():
                self._add_line("claude", turn.full_text.strip())
                self._speak_reply(turn.full_text)
        self._turn_voice = False
        self._idle()
        self.store.save(self.rec, reason=reason)
        if not turn.is_error and self._compact_due(turn):
            self._compact()

    def _speak_reply(self, text: str) -> None:
        """A reply to a spoken request becomes one queued sentence (design
        §4.2). A typed request, the setting off, or no voice wired says
        nothing. The summary is a model call, so it runs off the reader."""
        cb = self.on_voice_reply
        if not (self._turn_voice and cb is not None and CFG.IDE_SPEAK_REPLIES):
            return

        def run():
            from . import ide_speak
            try:
                sentence = ide_speak.summarise(text)
                if sentence and CFG.IDE_SPEAK_REPLIES:
                    cb(sentence)
            except Exception:
                pass
        self._speak_thread = threading.Thread(
            target=run, name=f"ide-speak-{self.rec.label}", daemon=True)
        self._speak_thread.start()

    def _stand_down(self, judged) -> bool:
        """The waiter has stepped off a finished turn: this tab is now
        parkable, which is what a queued message (design §12.4) waits on."""
        stood = super()._stand_down(judged)
        if stood:
            self._changed()
        return stood

    def _idle(self) -> None:
        """The turn ended. The leases stay, on a clock: `IDE_TOUCH_HOLD_S`
        from now, unless another turn opens first."""
        self.rec.status = tasks.IDLE
        self._idle_since = clock.now()
        self._end_subagents()
        ide_leases.pin(self.rec.label, False)

    # -- compaction (design §3.2b) -------------------------------------------

    def _compact_due(self, turn) -> bool:
        """A turn's largest single call is the window it actually held
        (`max_call_tokens`, not the summed depth). Past 60% of the window,
        once: the compaction turn itself reports zero usage, so it cannot
        re-arm this."""
        if self._compact_broken or self._retired:
            return False
        window = CFG.IDE_CONTEXT_WINDOW * CFG.IDE_COMPACT_AT
        return (getattr(turn, "max_call_tokens", 0) or 0) >= window

    def _compact(self) -> None:
        """`/compact` over the same pipe, as an ordinary turn — the CLI
        compacts itself in place (compaction.py). Sent only at a turn end,
        never mid-turn; a message that arrives meanwhile interrupts it and the
        history is left whole."""
        from .compaction import COMPACT
        self._compacting = True
        self.rec.status = tasks.RUNNING
        self.store.save(self.rec, reason="context past the threshold; compacting")
        self._send(COMPACT)

    # -- park and resume (design §3.2b) --------------------------------------

    def set_client(self, connected: bool) -> None:
        """A VS Code window attached or went away."""
        if connected == self.client_connected:
            return
        self.client_connected = connected
        if not connected:
            self._client_gone_at = clock.now()
        self._changed()

    def park_reason(self) -> str:
        """Why this tab should park now, or "". Never while a turn is open:
        only an idle record with no waiter on duty and no compaction under
        way is a candidate."""
        with self._turn_lock:
            if (self.rec.status != tasks.IDLE or self._watching
                    or self._compacting or not self.alive):
                return ""
        now = clock.now()
        if now - self._idle_since >= CFG.IDE_PARK_IDLE_S:
            return f"idle {int(CFG.IDE_PARK_IDLE_S // 60)} minutes"
        if (not self.client_connected and now - max(
                self._idle_since, self._client_gone_at)
                >= CFG.IDE_PARK_NOCLIENT_S):
            return (f"{int(CFG.IDE_PARK_NOCLIENT_S // 60)} minutes with no "
                    f"VS Code client")
        return ""

    def park_if_due(self) -> bool:
        reason = self.park_reason()
        return bool(reason) and self.park(reason)

    def clientless_for(self) -> float:
        """Seconds this tab has had no VS Code client; 0 while one is there."""
        if self.client_connected:
            return 0.0
        return clock.now() - self._client_gone_at

    def park(self, reason: str = "parked") -> bool:
        """Stop the CLI process; keep the record and the session id. Refuses
        anything but a settled idle tab, checked again under the turn lock so
        a send that lands now wins."""
        with self._turn_lock:
            if (self.rec.status != tasks.IDLE or self._watching
                    or self._compacting):
                return False
            try:
                self.bridge.stop()
            except Exception:
                pass
            self.rec.status = tasks.PARKED
            self.rec.pid = 0
        self._release_leases()
        self._end_subagents()
        self.store.save(self.rec, reason=f"parked: {reason}")
        self._record_summary()
        return True

    def send_message(self, text: str) -> tuple[bool, str]:
        if self.rec.model == "auto":
            # Pick this turn's tier before anything is built. A turn already
            # running is never switched: the message joins it, and the row
            # keeps recording the pick that is actually running.
            if self.rec.status != tasks.RUNNING:
                self._auto(text)
                if (self.alive and self.rec.status == tasks.IDLE
                        and self.auto_pick.get("model") != self._live_model):
                    self.park("auto picked another model")
            self._auto_for = text
        elif self.model_dirty and self.rec.status == tasks.IDLE and self.alive:
            if self.park("model changed"):
                self.model_dirty = False    # the resume below builds from the record
        if self.rec.status == tasks.PARKED or (
                self.rec.status == tasks.IDLE and not self.alive):
            return self._resume(text)      # parked, or the CLI died between turns
        return super().send_message(text)

    def _resume(self, text: str) -> tuple[bool, str]:
        """A parked tab's next message: a fresh process on the stored CLI
        session id (`--resume`), the message as its first turn."""
        self._build_bridge()
        self.model_dirty = False
        self._retired = False
        self._yielded = 0
        try:
            self.start(text)
        except Exception as e:
            self.rec.status = tasks.PARKED
            self.store.save(self.rec, reason=f"resume failed: {e}")
            return False, f"could not resume the chat: {e}"
        self.store.save(self.rec, reason="resumed from park")
        self._echo_sent(text)
        return True, "sent"

    def _close(self, status: str) -> None:
        super()._close(status)
        if status in tasks.CLOSED_STATES:
            self._flush_typed()
            self._end_subagents()       # the interrupt took them with it (A24)
            ide_leases.unregister(self.rec.label)
            if self.touching:
                self.touching = []
                self._changed()

    def cancel(self) -> str:
        """Halt, record, report — and never harvest. There is no worktree to
        commit and it is not this method's place to touch the user's
        checkout."""
        self._close(tasks.CANCELLED)
        self.store.save(self.rec, reason="cancelled")
        state = f"{self.rec.tool_uses} tool calls in"
        self.rec.summary = f"cancelled — {state}"
        self.store.save(self.rec)
        self.on_event("cancelled", self.rec, state)
        return state


def _is_question(text: str) -> bool:
    return bool(text) and _last_sentence(text).endswith("?")


def _last_sentence(text: str) -> str:
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else ""


AGENT_TAIL_MAX_BYTES = 32768

#: `tasks.page` (on-demand remote T19): the fields the board card, its lane
#: classifier, `unseen`, `inFinishedWindow` and `queueSort` read
#: (vori-web `screens/tasks/shared.tsx`) and nothing more — no tail, no
#: prompt, no result. A card is a few hundred bytes where a `_record_view`
#: row is 1.5-3 KB.
TASK_ROW_FIELDS = (
    "label", "run_id", "title", "status", "executor", "priority", "role",
    "source", "kind", "project_slug", "queued_at", "sort_key", "spawned_at",
    "updated_at", "terminal_at", "done_at", "seen_at", "closed_at",
    "blocked_since", "question", "due", "dirty_files", "commits",
    "delivery", "delivery_note", "delivery_branch", "outcome", "needs_you",
    "checking", "comment_count", "category", "category_by")

TASKS_PAGE_LANES = ("queued", "running", "blocked", "done")
TASKS_PAGE_MAX = 100
_PRIORITY_BAND = {"high": 0, "normal": 1, "low": 2}


NEXT_UP_DUE_DAYS = 7


def _due_within(due: str, days: int, now: float) -> bool:
    """A loose task's display-only `due` (" ", or an ISO datetime)
    is within `days` of now, overdue included. Anything that is not a date is
    not due: the lane never guesses."""
    import datetime as _dt
    try:
        d = _dt.date.fromisoformat(str(due or "").strip()[:10])
    except ValueError:
        return False
    return (d - _dt.date.fromtimestamp(now)).days <= days


def _task_lane(status: str) -> str:
    """The board's classifier (`lane()` in shared.tsx), kept in step by
    `scripts/test_tasks_page.py`: queued has no lane of its own on the
    board proper, and any unfamiliar status folds into DONE."""
    if status in (tasks.SPAWNED, tasks.RUNNING):
        return "running"
    if status == tasks.BLOCKED:
        return "blocked"
    if status == tasks.QUEUED:
        return "queued"
    return "done"


def delete_task_act(pool: "WorkerPool", work, p: dict) -> tuple[bool, str, dict]:
    """The one `task_delete` (tasks-board design §7, B6). `{label}` is the
    board's own delete; `{project, task_line_id}` is Work's row delete. A
    QUEUED record bound to a `tasks.md` line goes through
    `Work.task_line_delete` either way — the line and its card leave in one
    vault commit and the reply carries the undo payload. Loose and closed
    records delete the record only, as before; a live one is refused by the
    same two checks as ever (the pool's, and Work's board-status guard).

    An id that resolves to no project is not a reason to widen the delete:
    the record alone goes, never a line chosen by name (decision 0035).
    Returns (ok, message, data)."""
    label = str(p.get("label") or "").strip()
    project = str(p.get("project") or "").strip()
    line_id = str(p.get("task_line_id") or "").strip()
    if not label and project and line_id:
        if work is None:
            return False, "work is not up", {}
        ok, got = work.task_line_delete(project=project, task_line_id=line_id)
        return (True, "deleted", got) if ok else (False, str(got), {})
    if not label:
        return False, "name the task: a label, or a project and task_line_id", {}
    rec = pool.store.load(label)
    if rec is None:
        return False, f"no task {label!r}", {}
    if rec.status == tasks.QUEUED and rec.task_line_id and work is not None:
        slug = work.project_of_line(rec.task_line_id)
        if slug:
            ok, got = work.task_line_delete(project=slug,
                                            task_line_id=rec.task_line_id)
            if not ok:
                return False, str(got), {}
            # The card normally leaves inside `task_line_delete`; if the
            # board index was stale and it stayed, remove it here.
            if pool.store.load(label) is not None:
                ok, why = pool.delete_task(label)
                if not ok:
                    return False, why, {}
            return True, f"deleted {label}", got
    ok, why = pool.delete_task(label)
    return ok, why, {}


def register_agent_queries(reg, pool_fn) -> None:
    """`agent.tail` and `agent.record` on the state registry. `pool_fn` is a callable because
    the pool is built later in boot than the registry."""
    from pydantic import BaseModel

    from .state.registry import HandlerError

    class TailParams(BaseModel):
        label: str
        since: int | None = None
        run: str | None = None
        max_bytes: int = AGENT_TAIL_MAX_BYTES

    @reg.query("agent.tail", params=TailParams)
    def agent_tail(p: TailParams):
        pool = pool_fn()
        if pool is None:
            raise HandlerError("unavailable", "workers are not running")
        out = pool.agent_tail(p.label, p.since, p.run, p.max_bytes)
        if out is None:
            raise HandlerError("not_found", f"no such agent {p.label!r}")
        return out

    class PageParams(BaseModel):
        page: int = 0
        size: int = 25
        filter: dict | None = None

    @reg.query("tasks.page", params=PageParams)
    def tasks_page(p: PageParams):
        pool = pool_fn()
        if pool is None:
            raise HandlerError("unavailable", "workers are not running")
        return pool.tasks_page(p.page, p.size, p.filter or {})

    class RecordParams(BaseModel):
        label: str

    class CommentsParams(BaseModel):
        label: str
        run_id: str = ""

    @reg.query("task.comments", params=CommentsParams)
    def task_comments(p: CommentsParams):
        pool = pool_fn()
        if pool is None:
            raise HandlerError("unavailable", "workers are not running")
        return {"label": p.label,
                "comments": pool.store.comments(p.label, p.run_id)}

    @reg.query("agent.record", params=RecordParams)
    def agent_record(p: RecordParams):
        pool = pool_fn()
        if pool is None:
            raise HandlerError("unavailable", "workers are not running")
        out = pool.agent_record(p.label)
        if out is None:
            raise HandlerError("not_found", f"no such agent {p.label!r}")
        return out


def _record_view(rec: tasks.TaskRecord, tail: list[str]) -> dict:
    """A record as the agents slice carries it: everything a client renders,
    with the two unbounded fields trimmed — the full prompt and result live
    on disk; the slice is the present, not the archive.

    `project_slug` is resolved HERE and nowhere else (unified-state §1.2c).
    `vori-web` has no `tasks.md` and must not acquire one, so the browser is
    given the answer rather than the means to work it out — which is what
    `projectOf()` was, re-deriving a project in the browser by re-parsing a
    free-text `source` tag, and getting `''` for 15 of 102 bound records.
    This is the one wire boundary every browser-visible record passes
    through, so it is the one place the resolution belongs.

    Named `project_slug`, not `project`. Reusing the retired name would
    leave every future reader of `.project` ambiguous between the dead
    stored field and the live derived one, and the grep that makes R1
    checkable would stop discriminating. One word, one meaning: *the
    project this record's line lives in, as the server resolved it at push
    time, `""` if it does not resolve.*
    """
    from dataclasses import asdict
    d = asdict(rec)
    d["task"] = d.pop("prompt", "")[:400]
    d["result"] = d.get("result", "")[:400]
    d["tail"] = list(tail)
    # Must not raise, for two reasons that are both real: this runs during
    # boot seeding (:1664) before the vault is up, and the archive and
    # history acts push 440+ records through it at once. `""` is not a
    # fallback to something wider — it is the refusal itself, the same
    # answer an id that resolves to nothing already gets.
    slug = ""
    try:
        from . import work as work_mod
        w = work_mod.current()
        if w is not None:
            slug = w.project_of_line(rec.task_line_id)
    except Exception:
        slug = ""
    d["project_slug"] = slug
    # Lane reuse: the epoch a `send` stops reopening this lane, 0 when it
    # cannot (any more). Computed, like `project_slug` — the window is a
    # setting and the worktree a fact on disk, neither stored on the record.
    try:
        from . import lane_reuse
        d["resumable_until"] = lane_reuse.open_until(rec)
    except Exception:
        d["resumable_until"] = 0.0
    # Same reasoning as `project_slug`: the browser is given the verdict,
    # not a second copy of the rule. The bell admits a task record on this
    # and nothing else, so a routine finish can never reach it.
    d["needs_you"] = tasks.needs_you(rec)
    # The one status word (`tasks.outcome`), merge folded in. The browser
    # shows it and never re-derives it.
    d["outcome"] = tasks.outcome(rec)
    return d


_BUSY = (tasks.SPAWNED, tasks.RUNNING, tasks.BLOCKED)

LOST_TURN_NOTE = ("Ginu restarted while answering. Sub-agent work in that "
                  "turn was lost.")


def _ide_view(rec: tasks.TaskRecord, w: "IdeWorker | None",
              lines: list | None = None, present: bool = False) -> dict:
    """A tab as the `ide` slice carries it. Everything a client draws for one
    chat; nothing from another tab or from the main conversation."""
    return {
        "id": rec.label, "label": rec.label, "folder": rec.workdir,
        "title": rec.title or rec.label, "status": rec.status,
        # a tab with no process yet is as connected as its window is
        "connected": bool(w.client_connected) if w is not None else present,
        "touching": list(w.touching) if w is not None else [],
        "model": rec.model or "auto", "effort": rec.effort,
        "platform": rec.platform, "opened_at": rec.spawned_at,
        # What Auto last picked for this tab ({} off Auto): the footer's label.
        "auto_pick": dict(w.auto_pick) if w is not None and rec.model == "auto" else {},
        "lines": list(w.lines) if w is not None else list(lines or []),
        # Sub-agents of the current turn, last five (design §13.5); the count
        # is how many are running now, for the satellite and the board chip.
        "subagents": [dict(sa) for sa in w.subagent_log] if w is not None else [],
        "subagents_running": w.running_subagents() if w is not None else 0,
        # Spoken messages waiting for this tab's turn to end (design §4.2).
        "pending": list(w.voice_pending) if w is not None else [],
    }


def _picker_safe() -> list:
    """The model picker's entries for the `ide` slice; a registry that can't
    be read leaves the picker empty rather than costing the slice."""
    try:
        from . import models
        return models.picker_options()
    except Exception:
        return []


def _tab_n(label: str) -> int:
    """The `n` of `vscode-<slug>-<n>`; 0 for anything else."""
    tail = label.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def tab_title(text: str) -> str:
    """A tab's title from its first message: its first whole words, cut at 32
    characters. No model call (design §12.1)."""
    out = ""
    for word in str(text or "").split():
        cand = f"{out} {word}".strip()
        if len(cand) > 32:
            return out or word[:32]
        out = cand
    return out


def _folder_slug(folder: str) -> str:
    import re
    base = os.path.basename(folder.rstrip("/\\")) or "folder"
    return re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-") or "folder"


def _repo_base(project: str) -> tuple[str, str]:
    """What a new worktree is cut from: (branch, commit). Best effort —
    not a repo, or a detached HEAD, degrades to partial answers, never an
    error; a worker without provenance beats no worker."""
    branch = commit = ""
    try:
        r = subprocess.run(["git", "-C", project, "symbolic-ref", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=5,
                           creationflags=winproc.creationflags())
        if r.returncode == 0:
            branch = r.stdout.strip()
        r = subprocess.run(["git", "-C", project, "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=5,
                           creationflags=winproc.creationflags())
        if r.returncode == 0:
            commit = r.stdout.strip()
    except Exception:
        pass
    return branch, commit


def _transcript_path(workdir: str, session_id: str) -> str:
    # The CLI's own convention: one project directory per munged cwd.
    munged = workdir.replace("/", "-").replace(".", "-")
    return os.path.expanduser(
        f"~/.claude/projects/{munged}/{session_id}.jsonl")


#: The board's reason for a lane whose process vanished while its record said
#: it was running; `reconcile()` sharpens it when it can tell how vori ended.
DIED_REASON = "stopped when Ginu stopped unexpectedly — its process is gone"


def _pid_is_stranger(pid: int) -> bool:
    """True only when this pid is provably somebody ELSE's process.

    A pid outlives nothing: the OS recycles the number, and a record that
    sat open for days can name a pid the kernel has since handed to a text
    editor. `kill -0` cannot tell the difference — `ps` can, so ask it, and
    only downgrade a record to ORPHANED when the answer clearly isn't a
    claude process.

    Every unreadable answer means "not proven a stranger", i.e. treat the
    worker as alive. Declaring a live worker dead is the more expensive
    mistake by far — it is the mistake this whole change exists to stop.
    """
    try:
        r = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                           capture_output=True, text=True, timeout=5)
    except Exception:
        return False
    if r.returncode != 0:
        return False                # ps could not say; assume it is ours
    line = r.stdout.strip().lower()
    if not line:
        return False
    return os.path.basename(CFG.CLAUDE_BIN).lower() not in line


# The first line of WORKER_PROMPT, which rides on every worker's command line
# as `--append-system-prompt`. No other claude process on the machine carries
# it — not the voice session's own bridge, not a hand-run CLI — so it is what
# tells OUR workers apart from everything else `ps` reports.
_WORKER_MARKER = WORKER_PROMPT.split("\n", 1)[0].strip()


def live_worker_processes() -> list[dict]:
    """Every worker process actually running on this machine, from `ps`.
    Read-only, and deliberately so: this exists to make an invisible process
    VISIBLE, never to decide its fate. Some untracked workers are doing real
    work two of the eleven that nothing was tracking were
    mid-task with uncommitted files — so anything that kills is a separate,
    deliberate act by a person, never a sweep.

    Returns [{"pid": int, "etime": str, "worktree": str}]; `worktree` is the
    task's tree when the command line names one, "" otherwise.
    """
    try:
        r = subprocess.run(["ps", "-eo", "pid=,etime=,command="],
                           capture_output=True, text=True, timeout=10)
    except Exception:
        return []
    if r.returncode != 0:
        return []
    binary = os.path.basename(CFG.CLAUDE_BIN).lower()
    out = []
    for line in r.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        pid, etime, command = parts
        # The marker alone is not enough: a grep for it, or this very
        # function's own `ps`, would match their own command line. The
        # process must actually BE the CLI.
        if _WORKER_MARKER not in command:
            continue
        if os.path.basename(command.split(None, 1)[0]).lower() != binary:
            continue
        try:
            out.append({"pid": int(pid), "etime": etime,
                        "worktree": _cwd_of(int(pid))})
        except ValueError:
            continue
    return out


def _cwd_of(pid: int) -> str:
    """Which worktree a process is sitting in — the only thing on a bare pid
    that says WHICH task it is. Not on the command line (cwd never is), so
    ask `lsof`; measured at ~30ms, and only a handful of pids ever reach it."""
    try:
        r = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                           capture_output=True, text=True, timeout=10)
    except Exception:
        return ""
    for line in r.stdout.splitlines():
        if line.startswith("n/"):
            return line[1:]
    return ""


# The prefix `_harvest` writes into `rec.harvest_note` when `branches.harvest`
# itself raised, rather than returning zeros for a genuinely empty worktree.
# `_judge_turn` checks for it: a harvest that could not be *performed* is
# unknown, not "nothing happened", and must not be read as zero commits.
_HARVEST_ERROR_PREFIX = "the harness could not check the worktree:"


IDE_KIND = "ide"


def _notes_dir() -> str:
    return str(paths.home() / "notes")


def _read_only_deliverable(rec: tasks.TaskRecord) -> str:
    """For a read-only role: the note it wrote since it was spawned, or ""."""
    try:
        role = roles.get(rec.role, _team_table()) if rec.role else None
    except Exception:       # noqa: BLE001 — a lookup must not fail a verdict
        role = None
    if role is None or role.mandate != roles.READ_ONLY:
        return ""
    root = _notes_dir()
    since = (rec.spawned_at or 0) - 1
    try:
        for base, _dirs, files in os.walk(root):
            for name in files:
                full = os.path.join(base, name)
                try:
                    if os.path.getmtime(full) >= since:
                        return f"wrote {os.path.relpath(full, root)} to notes/"
                except OSError:
                    continue
    except OSError:
        pass
    return ""


def _workflow_step_output(rec: tasks.TaskRecord, text: str) -> bool:
    """True for a workflow-spawned task whose handover carries a JSON-object
    line — the step's output, which is what the runner consumes."""
    if not (rec.source or "").startswith("workflow:"):
        return False
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return isinstance(json.loads(line), dict)
            except ValueError:
                continue
    return False


def _deliverable(rec: tasks.TaskRecord, harvest_note: str = "") -> str:
    """What the task produced, in words — "" when it produced nothing.

    The one definition of "did work happen" that the verdict uses: commits on
    the branch beyond its base (after `_harvest`, so a rescue commit counts),
    or a read-only role's note. Exit paths never enter into it.
    """
    if rec.commits:
        n = rec.commits
        return f"{n} commit{'s' if n != 1 else ''} on {rec.branch or 'its branch'}"
    return _read_only_deliverable(rec)


def _harvest(rec: tasks.TaskRecord, reason: str) -> str:
    """Nothing this task did is allowed to stay loose in a worktree.

    Called on EVERY terminal transition — finished, failed, cancelled, and
    ORPHANED, the one a dead session leaves behind and the one whose worktree
    nobody would ever otherwise open. The worker is asked to commit its own
    work (WORKER_PROMPT) because its message is better than ours; this is
    what happens when it doesn't, and that is why it isn't left at the
    asking. Additive only: `vori.branches` cannot destroy anything, and the
    failure mode here is an extra commit, never a lost one.
    Returns the one sentence worth telling the user, or "" when there was nothing
    to do. Mutates the record; the CALLER saves it — every call site here is
    already about to.
    """
    from . import branches

    if rec.kind == IDE_KIND:
        # A tab works in the user's own checkout. Nothing is ever committed
        # on its behalf — `branches.harvest` is a no-op for an empty path,
        # but "no-op" is a fact about somebody else's file (design §3.2a).
        return ""
    try:
        facts = branches.harvest(rec.worktree_path, rec.label, reason,
                                 base_commit=rec.base_commit)
    except Exception as e:
        # A git problem must not turn a finished task into a failed one, but
        # it must not be silent either: the note is the record of it.
        rec.harvest_note = f"{_HARVEST_ERROR_PREFIX} {e}"
        return rec.harvest_note
    if facts["branch"]:
        rec.branch = facts["branch"]
    rec.head_commit = facts["commit"]
    rec.dirty_files = facts["dirty"]
    rec.commits = facts["commits"]
    rec.harvest_note = facts["note"]
    _note_repo(rec)
    _stamp_delivery(rec)
    return facts["note"]


def _stamp_placement(rec: tasks.TaskRecord, where) -> None:
    """Write the resolver's answer on the record as facts at spawn
    (workspace-boundaries §2.6) — `repo` included, so no record waits for
    harvest to learn which repository it belongs to."""
    rec.repo = where.repo
    rec.store, rec.store_source = where.store, where.source
    rec.scope, rec.workdir_rel = where.scope, where.workdir_rel
    rec.repo_identity, rec.repo_display = where.repo_identity, where.display
    rec.reference_repo = where.reference_repo


def _note_repo(rec: tasks.TaskRecord) -> None:
    """Confirm, while the worktree still exists to be asked, that the task
    ran in the repository spawn recorded.

    A record placed by the resolver (`rec.store` set) already carries `repo`
    as a fact; a disagreement here is logged, never written over it. A
    record from before placement carries only the old launch-folder guess,
    so for those this still writes the answer — which matters for the
    lanes whose worktree was made by hand in a SECOND repo (vori-server):
    once the janitor reaps that worktree, nothing else on the record says
    where its branch lives. Never destructive: a `git` that cannot answer
    leaves the spawn-time value alone."""
    from . import delivery

    if not rec.worktree_path or not os.path.isdir(rec.worktree_path):
        return
    resolved = delivery.repo_root_of(rec.worktree_path)
    if not resolved:
        return
    if not rec.store:
        rec.repo = resolved
        return
    if os.path.realpath(resolved) != os.path.realpath(rec.repo or resolved):
        tasks.note(f"{rec.label}: spawn recorded repo {rec.repo} but its "
                   f"worktree belongs to {resolved} — keeping the spawn fact")


def _stamp_delivery(rec: tasks.TaskRecord) -> str:
    """Did this task's work reach the integration branch? Persist the answer
    on the record, at the terminal transition, while the worktree that says
    which repo it belongs to still exists.

    The verdict genuinely changes over a task's life — right after a finish
    the branch is normally still unmerged, and it is a person's later merge
    that settles it — so this is only the first of two writers. The janitor's
    bounded sweep refreshes it. The rule itself lives in `delivery.stamp`,
    one implementation for both."""
    from . import delivery

    return delivery.stamp(rec)


# ── the live pool, for callers that cannot be handed one ─────────────────
#
# `vori/extensions/agents.py` writes agent files but has no reference to the
# session's pool; it needs one only to ask a just-unblocked task to retry.
# Same shape `vori/work.py`'s `_current`/`current()` pair uses.
_current: "WorkerPool | None" = None


def current() -> "WorkerPool | None":
    return _current


# ── the CLI's view of a record: DERIVED from the dataclass, not retyped ──
#
# `WorkerPool.query()` was a hand-built dict of 22 keys. Nothing connected
# it to `TaskRecord`, so a field added to the record simply never appeared
# in `taskctl list`, and the only way to find out was to miss it. R6 asks
# for that to be impossible at build time, and the strongest form of
# impossible is "there is nothing to mismatch" — so `query()` now reads
# `asdict(rec)` through these tables, and EVERY field has to be in exactly
# one of them (unified-state §7).
#
# Four names where the design had three, because a bucket called OMITTED
# that also holds the fields we DO emit is a lie a later reader would act
# on. Three of them are buckets and they partition the record:
#
#   _QUERY_FIELDS     passed straight through
#   _QUERY_COMPUTED   reaches the CLI, but only under a condition or after
#                     a computation — laid on by hand in `query()`'s body
#   _QUERY_OMITTED    never reaches the CLI at all
#
# `_QUERY_RENAMED` is the fourth name and is NOT a bucket: it is an
# annotation on `_QUERY_FIELDS` saying which output key a passthrough
# lands under, so it is checked as a subset rather than as a partition
# member. A field in two buckets is as broken as a field in none — the
# union would still cover the record while something else went missing —
# and the check below says so.
#
# Tuple order is the output order for the plain pass; it matches what the
# hand-built dict emitted, less `role`, which is computed and is appended
# after. Nothing keys on dict order — the change is cosmetic in `--json`.
_QUERY_FIELDS = (
    "label", "status", "session_id", "tool_uses", "worktree_path",
    "branch", "title", "executor", "priority", "queued_at",
    # R6's checkable names this one. `taskctl` has accepted `--task <id>`
    # as INPUT since the creation door landed (taskctl.py:418, :495, :985)
    # with no way to read one back, so a card's binding was writable and
    # unreadable from the same tool.
    "task_line_id",
    # Placement (workspace-boundaries T3): where the lane's work lives.
    "store", "store_source", "scope", "workdir_rel", "repo_identity",
    "repo_display", "reference_repo",
)
_QUERY_RENAMED = {
    # "the directory", not "the field it is stored in"
    "worktree_path": "worktree",
}
_QUERY_COMPUTED = {
    # → `role`: `rec.role`, else "" for a `me` reminder (inferring one is
    #   how a queue item comes back labelled "specialist"),
    #   else `roles.infer(rec.model)` for a legacy record.
    "role", "model",
    # → `uncommitted`, only when non-zero. Measured live for a running
    #   task; the harvest's observation for a terminal one, because 80
    #   records must not mean 80 git calls per `list`.
    "dirty_files",
    # → `commit_note`, only when the harness had something to say.
    "harvest_note",
    # → shown only when set. `platform` is empty on a QUEUED record —
    #   nothing has spawned, so nothing has been resolved — while
    #   `platform_override` is the ask and shows before the run exists.
    "platform", "platform_override", "platform_fallback",
    # → shown only when an agent's model override chose it.
    "agent_model",
    # → shown only when on.
    "narrate",
    # → `resumed`, only once a follow-up has reopened the lane (lane reuse);
    #   `resumed_at` is its clock and rides the board, not a status read.
    "resumed_count", "resumed_at",
    # → `question` and `blocked_for_s`, only while BLOCKED; `options` when
    #   the question is a placement one with set answers.
    "question", "blocked_since", "question_options",
    # → `checking`, only while Ginu is judging a permission for it.
    "checking",
    # → the engine whose login stopped this lane (queued behind it, or died
    #   on it): says why a task is waiting or failed when nothing is wrong
    #   with the task itself.
    "login_hold",
    # → `summary`, the handover or the first 400 chars of the result.
    "summary", "result",
    # → `partial_state`, and only for a dead worker with nothing to say
    #   for itself: the crash fallback reads the transcript on demand.
    "transcript_path",
}
_QUERY_OMITTED = {
    # Input, not output. The brief is not a status line; the placement
    # inputs are what was asked for, and `store`/`repo_display` already
    # say where the lane went.
    "prompt", "place_project", "place_product", "place_store", "place_repo",
    # Board mechanics the CLI has no verb for.
    "sort_key", "seen_at", "chain_depth", "dependents",
    "irreversible_pending",
    # Provenance shown on the board, not in a status read.
    "source", "due", "agent", "stream", "stream_source", "follow_up", "origin",
    # Identity and repository provenance: `taskctl` addresses tasks by
    # label, and these answer questions `taskctl delivery`/`archive` own.
    "run_id", "schema_version", "pid", "repo", "kind", "workdir",
    "base_branch", "base_commit", "head_commit", "commits",
    # A VS Code tab's own picks; they ride the `ide` slice, not a status read.
    "effort", "ide_turns",
    # The delivery verdict has its own verb (`taskctl delivery`) which
    # prints all three together with the reasoning. Splitting one of them
    # into `list` would show a verdict without its argument.
    "delivery", "delivery_note", "delivery_at", "delivery_branch",
    # A count of comments; the thread has its own query (`task.comments`).
    "comment_count",
    # The tag and who set it; the checked clock is bookkeeping.
    "category", "category_by", "category_checked_at",
    # Clocks. `list` shows a board, not a timeline; `queued_at` is in
    # `_QUERY_FIELDS` because it is the queue's sort key and explains the
    # order on screen, which is the one thing a reader needs here.
    "spawned_at", "updated_at", "done_at", "reported_at", "terminal_at",
    "reaped_at", "interrupted_by", "interrupted_at",
    # Shown on the card (`paused: usage limit, resumes ~2:30`); the watcher
    # (`limitwatch`) owns them, `taskctl` has no verb for either.
    "paused_reason", "resume_at",
    # The attention queue's own pair. `taskctl attention` owns them.
    "closed_at", "closed_note",
}


def _query_table_error() -> str:
    """Empty when every TaskRecord field is classified exactly once;
    otherwise every problem found, in one sentence each."""
    known = {f.name for f in fields(tasks.TaskRecord)}
    parts = {"_QUERY_FIELDS": set(_QUERY_FIELDS),
             "_QUERY_COMPUTED": set(_QUERY_COMPUTED),
             "_QUERY_OMITTED": set(_QUERY_OMITTED)}
    listed: set[str] = set()
    problems = []
    for name, s in parts.items():
        clash = sorted(s & listed)
        if clash:
            # Two homes is as broken as none: the union would still cover
            # `known` while some OTHER field went unclassified, and the
            # check would pass on the strength of the duplicate.
            problems.append(f"{name} re-lists {clash}")
        listed |= s
    if len(_QUERY_FIELDS) != len(set(_QUERY_FIELDS)):
        problems.append("_QUERY_FIELDS has a repeated name")
    orphan_renames = sorted(set(_QUERY_RENAMED) - set(_QUERY_FIELDS))
    if orphan_renames:
        problems.append(
            f"_QUERY_RENAMED names {orphan_renames}, which are not passed "
            f"through — a rename of a field nobody emits renames nothing")
    missing = sorted(known - listed)
    if missing:
        problems.append(
            f"TaskRecord field(s) {missing} are in none of the query tables "
            f"— put each in _QUERY_FIELDS (show it), _QUERY_RENAMED (show "
            f"it under another name), _QUERY_COMPUTED (show it "
            f"conditionally, and write that code) or _QUERY_OMITTED (do "
            f"not show it), with the reason")
    stale = sorted(listed - known)
    if stale:
        problems.append(
            f"{stale} are listed in a query table but are not TaskRecord "
            f"fields any more — delete the entries")
    return "; ".join(problems)


# Checked at IMPORT, not at call time and not by a linter: a field added to
# `TaskRecord` and forgotten here stops the module loading, which is the
# first thing anyone does — a test, a `taskctl`, a boot — so it cannot be
# shipped past. Raised rather than `assert`ed on purpose: `python -O`
# strips asserts, and this is exactly the guard that must not evaporate
# under a flag nobody remembers setting. The message names the fields,
# because the person who sees it is the person who just added one.
_QUERY_TABLE_ERROR = _query_table_error()
if _QUERY_TABLE_ERROR:
    raise RuntimeError(f"vori.workers query tables are out of date with "
                       f"TaskRecord: {_QUERY_TABLE_ERROR}")


def _kernel_boot_time() -> float:
    """When the machine last booted, as epoch seconds; 0.0 if it cannot say.

    Zero reads as "unknown", which makes the cause `crash` — the honest
    default when there is nothing to say a reboot happened.
    """
    try:
        if os.path.exists("/proc/stat"):
            with open("/proc/stat", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("btime "):
                        return float(line.split()[1])
        out = subprocess.run(["sysctl", "-n", "kern.boottime"],
                             capture_output=True, text=True, timeout=3).stdout
        # "{ sec = 1727000000, usec = 0 } Sun Sep 22 ..."
        return float(out.split("sec =")[1].split(",")[0])
    except Exception:
        return 0.0


class WorkerPool:
    #: Set by `reconcile()`; a class default because a test builds a pool
    #: with `__new__` and skips `__init__` (scripts/test_worker_deaths.py).
    _harvest_thread: threading.Thread | None = None
    #: Same reason: `agents_live`'s pen, None until `__init__` claims it.
    _live_state = None
    #: And `agents_news`'s.
    _news_state = None
    _news_labels: set = frozenset()
    """The registry's live half: spawn, resolve, cap, route."""

    def __init__(self, on_event: Callable[[str, tasks.TaskRecord, str], None],
                 store: tasks.TaskStore | None = None):
        self.store = store or tasks.TaskStore()
        self.on_event = on_event
        self.workers: dict[str, Worker] = {}
        self._lock = threading.Lock()
        # label -> `updated_at` as `reconcile()` found it, before its own
        # saves moved it; orders `resume_interrupted` when the cap bites.
        self._last_heard: dict[str, float] = {}
        # -- state layer (state/6): the pool holds the agents pen ------------
        # Flag-off, none of this exists. Flag-on, the pool claims the slice,
        # hooks the registry (every save/remove, from ANY store instance,
        # including the janitor's), and seeds the slice from disk so a
        # restart shows the whole registry, not just what moved since.
        self._state = None
        self._live_state = None
        # Serialises the agents / agents_live pair. They are two slices, so
        # two store mutations; without this, two threads saving one label
        # (a worker's reader and the janitor) could land A,B on `agents`
        # and B,A on `agents_live`, leaving a finished record on Home's
        # ring for good. Taken only inside the save/remove hooks.
        self._live_lock = threading.Lock()
        self._live_labels: set[str] = set()   # what `agents_live` holds
        self._news_state = None
        self._news_labels: set[str] = set()   # what `agents_news` holds
        self._ide_state = None
        # Messages waiting on a process slot (design §12.4): (label, text).
        self._ide_slots = threading.RLock()
        self._ide_queue: list[tuple[str, str]] = []
        # VS Code windows: id -> {folder, seen}; folder -> when it last had one.
        self._ide_windows: dict[str, dict] = {}
        self._ide_last_window: dict[str, float] = {}
        self._ide_boot_at = clock.now()
        self._ide_draining = False
        # Closing by evidence: any save of
        # a record may be the proof an open item was waiting for. Registered
        # whether or not a state runtime exists; the listener is a bound
        # method, so a re-boot cannot double it.
        tasks.register_record_saved(self._sweep_attention_on_save)
        rt = runtime.get()
        if rt is not None:
            self._state = rt.claim("agents", by="workers")
            tasks.register_record_saved(self._state_record_saved)
            tasks.on_record_removed = self._state_record_removed
            existing = {r.label: _record_view(r, []) for r in self.store.all()}
            # `kind=` matters here, not just the mutation: the store bumps
            # its version either way, but the relay only learns about a
            # change from the bus (store.py's own docstring says so). The
            # state server starts accepting connections well before this
            # constructor runs (session.py boots it ~20s earlier, before the
            # model loads), so a browser is routinely already attached with
            # `agents` at its version-0 default when this seed lands. Skip
            # the publish and that client is stuck showing an empty board
            # until some unrelated task activity happens to touch the slice
            # again — which, for a queue nobody has run yet, may be never.
            self._state.update(
                lambda d: d["agents"].update(existing),
                kind="agent_seed", payload={"count": len(existing)},
            )
            # Home's projection (option 1): the live rows of the same seed,
            # replacing rather than merging so nothing from before this boot
            # survives in it.
            self._live_state = rt.claim("agents_live", by="workers")
            live = {k: v for k, v in existing.items()
                    if state_schema.is_live_view(v)}
            self._live_labels = set(live)
            self._live_state.update(
                lambda d: (d["agents"].clear(), d["agents"].update(live)),
                kind="agent_live_seed", payload={"count": len(live)},
            )
            # The bell's projection (on-demand remote T6): rows the server
            # flagged `needs_you`, slim. Seeded replacing, like the above.
            self._news_state = rt.claim("agents_news", by="workers")
            news = {k: n for k, v in existing.items()
                    if (n := state_schema.news_view(v)) is not None}
            self._news_labels = set(news)
            self._news_state.update(
                lambda d: (d["agents"].clear(), d["agents"].update(news)),
                kind="agent_news_seed", payload={"count": len(news)},
            )
            # The VS Code tabs' own slice (T13): same pen owner, seeded the
            # same way, so a restarted engine shows its open tabs at once.
            self._ide_state = rt.claim("ide", by="workers")
            seeded = {r.label: _ide_view(r, None)
                      for r in self.store.all()
                      if r.kind == IDE_KIND and r.status in tasks.OPEN_STATES}
            self._ide_state.update(
                lambda d: (d["tabs"].update(seeded),
                           d.__setitem__("models", _picker_safe())),
                kind="ide_seed", payload={"count": len(seeded)})
        _migrate_agent_slugs(self.store, _team_table())
        from . import work as work_mod
        w = work_mod.current()
        if w is not None:
            _stamp_all_task_lines(w)
            # R1: local.json's two artifact maps go from bare `identity`
            # keys to `product/identity`. Self-guarded — it stamps the
            # scheme on local.json and returns {} on every later boot.
            w.migrate_identity_keys_to_composite()
        global _current
        _current = self

    def retry_unresolved_agents(self) -> None:
        """Every `BLOCKED` task whose `role` now resolves, picked back up.

        Called after `vori/extensions/agents.py` writes an agent file —
        create, rename/enable/disable, or delete — so a task stuck on
        "no such role" is not left there until someone happens to look
        (requirements: "retried automatically the next time the agent
        table changes")."""
        team = _team_table()
        for rec in self.store.live_tasks():
            if rec.status == tasks.BLOCKED and rec.role \
                    and roles.get(rec.role, team) is not None:
                self.resume(rec.label)

    def _state_record_saved(self, rec: tasks.TaskRecord,
                            previous: str = "") -> None:
        # `previous` is unused here on purpose: the agents slice carries
        # what is true now, so every save is a push regardless of what the
        # record came from. The renderer listener is the one that needs it.
        if self._state is None:
            return
        w = self.workers.get(rec.label)
        tail = w.tail.dump()[-3:] if w is not None else []
        view = _record_view(rec, tail)
        with self._live_lock:
            self._state.update(
                lambda d: d["agents"].__setitem__(rec.label, view),
                kind="agent_update",
                payload={"label": rec.label, "status": rec.status},
            )
            self._live_put(rec.label, view)
            self._news_put(rec.label, view)
        if rec.kind == IDE_KIND:
            self._ide_put(rec, w)

    def _state_record_removed(self, label: str) -> None:
        if self._state is None:
            return
        with self._live_lock:
            self._state.update(
                lambda d: d["agents"].pop(label, None) and None,
                kind="agent_removed", payload={"label": label},
            )
            self._live_put(label, None)
            self._news_put(label, None)

    def _news_put(self, label: str, view: dict | None) -> None:
        """`agents_news`'s half of a save or removal, under `_live_lock`.
        A `needs_you` flip off, or a removal, drops the row in the same
        update; a record never on the bell costs no mutation."""
        w = self._news_state
        if w is None:
            return
        row = state_schema.news_view(view) if view is not None else None
        if row is None and label not in self._news_labels:
            return
        if row is not None:
            self._news_labels.add(label)
            w.update(lambda d: d["agents"].__setitem__(label, row),
                     kind="agent_news_update",
                     payload={"label": label, "status": row.get("status")})
        else:
            self._news_labels.discard(label)
            w.update(lambda d: d["agents"].pop(label, None) and None,
                     kind="agent_news_removed", payload={"label": label})

    def _live_put(self, label: str, view: dict | None) -> None:
        """`agents_live`'s half of a save or a removal, called under
        `_live_lock` right after `agents` took the same record. `view` None
        or not live drops the label; a live view replaces it. A record
        that was never live and still is not costs no mutation — the
        projection's version only moves when Home's picture does."""
        w = self._live_state
        if w is None:
            return
        live = view is not None and state_schema.is_live_view(view)
        if not live and label not in self._live_labels:
            return
        if live:
            self._live_labels.add(label)
            w.update(lambda d: d["agents"].__setitem__(label, view),
                     kind="agent_live_update",
                     payload={"label": label, "status": view.get("status")})
        else:
            self._live_labels.discard(label)
            w.update(lambda d: d["agents"].pop(label, None) and None,
                     kind="agent_live_removed", payload={"label": label})

    def _state_tail_publisher(self, label: str):
        def _publish(line: str, seq: int, run: str) -> None:
            if self._state is not None:
                self._state.publish("tail", payload={
                    "label": label, "line": line, "run": run, "seq": seq})
        return _publish

    def publish_scratchpad(self, occupant) -> None:
        """state/29: the scratchpad projection. Single-slot, same shape as
        ReviewSlice.active — one surface, one occupant, tagged:

            None                                → closed
            "label" (legacy str)                → the agent panel `show`
                                                  puts up
            {"kind": "component", "obj": {...}} → one rich component
                                                  (show-component)
        """
        if self._state is None:
            return
        if not occupant:
            data: dict = {}
        elif isinstance(occupant, str):
            data = {"kind": "agent", "agent": occupant,
                    "opened_at": clock.wall()}
        elif occupant.get("kind") == "component":
            data = {"kind": "component", "component": occupant.get("obj"),
                    "opened_at": clock.wall()}
        else:
            data = {}
        self._state.update(
            lambda d: d.__setitem__("scratchpad", data),
            kind="scratchpad_opened" if data else "scratchpad_closed",
            payload={"agent": data.get("agent", ""),
                     "occupant": data.get("kind", "")},
        )

    def publish_page_position(self, state: dict | None) -> None:
        """`scratchpad.page` (htmlpad §4.4): where the voice has taken the
        page on screen — {id, version, title, at, step, steps, status}.

        Written into the scratchpad slot only while that slot shows the
        same page, so a position can never outlive its page or land on the
        next occupant: a new push replaces the slot whole, and with it this
        key. None removes it."""
        if self._state is None:
            return
        rt = runtime.get()
        if rt is None:
            return
        current, _ = rt.store.snapshot("agents")
        slot = current.get("scratchpad") or {}
        obj = slot.get("component") or {}
        if state is not None and (obj.get("type") != "page"
                                  or obj.get("page") != state.get("id")):
            return
        if state is None and "page" not in slot:
            return

        def _apply(d):
            cur = dict(d.get("scratchpad") or {})
            comp = cur.get("component") or {}
            if state is None:
                cur.pop("page", None)
            elif comp.get("type") == "page" and comp.get("page") == state.get("id"):
                cur["page"] = dict(state)
            else:
                return
            d["scratchpad"] = cur

        self._state.update(_apply, kind="scratchpad_page",
                           payload={"page": (state or {}).get("id", ""),
                                    "status": (state or {}).get("status", "")})

    def close_scratchpad(self, if_opened_at: float | None = None) -> bool:
        """The browser's own × (padclose): clears the persisted slot so a
        reload doesn't replay it — the bug this fixes is that the old close
        only ever cleared the browser's own in-memory dismissal, and this
        slot is exactly what a reload re-reads from.

        `if_opened_at` is the stamp the browser had on screen when it
        clicked ×. A push that lands after it wins the race: this becomes a
        no-op rather than clobbering content the browser hasn't rendered
        yet, the same newest-wins rule the client applies to itself.
        """
        if self._state is None:
            return False
        rt = runtime.get()
        if rt is None:
            return False
        current, _ = rt.store.snapshot("agents")
        slot = current.get("scratchpad") or {}
        if not slot:
            return False
        if if_opened_at is not None and (slot.get("opened_at") or 0) > if_opened_at:
            return False
        self._state.update(
            lambda d: d.__setitem__("scratchpad", {}),
            kind="scratchpad_closed", payload={"agent": "", "occupant": ""},
        )
        return True

    def spawn(self, label: str, prompt: str, model: str = "",
              narrate: bool = False, role: str = "",
              title: str = "", stream: str = "",
              existing: "tasks.TaskRecord | None" = None,
              source: str = "", project: str = "",
              task_line_id: str = "", platform: str = "",
              ide: str = "", place_project: str = "",
              store: str = "", repo: str = "",
              product: str = "", on_ask: str = "block",
              caller_cwd: str = "", parent_lane: str = "") -> tuple[bool, str]:
        """`parent_lane` is the run id of the lane that ran `taskctl spawn`
        (`VORI_LANE`); the new record's origin becomes `lane:<run id>`. It
        must name a lane that exists or the spawn refuses (0035).
        `caller_cwd` is the folder `taskctl` ran in; it picks the repo
        only when no binding does (`placement.resolve`).
        `store`/`repo`/`product` are `--store`, `--repo` and `--product`:
        inputs to `placement.resolve`, which decides — once, here, before
        anything is reserved — which repo (or the desk) the worktree is cut
        from. The launch folder is never an input (workspace-boundaries
        §2). A refusal or a question from the resolver refuses the spawn.
        For the `existing` branch each falls back to what `queue_task`
        stored, and the resolver runs against the links as they are now.

        When the resolver's answer is a question (C2: a code-changing task
        with no repo), `on_ask="block"` files the task BLOCKED on it — no
        process, no worktree — with its answers in `question_options`, and
        `answer_placement` takes the reply; `on_ask="refuse"` (a workflow
        step, which cannot wait on a person) only refuses. Either way the
        reply is not ok and carries the question.

        `place_project` binds where the lane runs to a project without
        claiming one of its `tasks.md` lines — the `project` of a workflow
        step or a trigger action, which run again and again and so can never
        own a line. Resolved through the same name lookup `queue_task` uses;
        an unknown or ambiguous name refuses, never widens (0035). For the
        `existing` branch it falls back to what `queue_task` stored.

        `ide` is the id of the VS Code tab this lane was asked for from
        (`VORI_IDE`, design §3.2a). It must resolve to a tab that exists —
        open or closed — or the spawn refuses; it never falls back to no
        origin, which would send the lane's news to the voice instead.

        `platform` is the per-task `--engine`/`--platform` escape hatch
        (dualstack) — secondary to the Settings > Engine > Workers setting,
        which decides for every task that doesn't name one. Empty means
        "follow the setting". For the `existing` branch (`run_queued`) an
        empty `platform` here falls back to whatever `queue_task` already
        stamped on the record, the same discipline `source` above keeps —
        the override is decided once, at filing, not silently re-asked at
        run time.

        `source` is a free-text origin tag (`TaskRecord.source`) —
        `queue_task`/`file_task` already thread one through for a queued
        record, but nothing wired it into an IMMEDIATE spawn until a
        workflow's `agent`/`skill` step (Extensions task 58) needed to
        tag its task `"workflow:<slug>"` for the Tasks board to hide by
        default (decision 10b). Left empty for the `existing` branch does
        not clear whatever `queue_task` already stamped — only a
        caller that actually passes one can set it.
        `project`/`task_line_id` go through the exact same door as
        `queue_task` (`_resolve_project_task`, task-core-design.md §A):
        a direct spawn that names a project must bind to one of its open
        `tasks.md` lines or the spawn is refused — a spawned task that
        finished with no line to tick was the whole bug (browser-audio
        Steps 4a/4b). Only `task_line_id` lands on the record,
        never `project` itself — same discipline `queue_task` already
        keeps (continuity step 7: the line id alone carries the identity).
        For the `existing` branch (`run_queued`) this is empty by
        construction — the binding already happened at queue time and
        stays on the record untouched, same as `source` above."""
        bound_project = ""
        if existing is not None and existing.task_line_id:
            from . import work as work_mod
            w = work_mod.current()
            if w is None:
                return False, "the project vault is unavailable — cannot validate queued work"
            bound_project = w.project_of_line(existing.task_line_id)
            refusal = w.project_execution_refusal(bound_project)
            if refusal:
                return False, refusal
        project, task_line_id, why = self._resolve_project_task(
            project, task_line_id, title)
        if why:
            return False, why
        place_project, why = self._resolve_place_project(
            place_project or (existing.place_project if existing is not None else ""))
        if why:
            return False, why
        if place_project and project and place_project != project:
            return False, (f"bound to a line in {project} but placed in "
                           f"{place_project} — one project, not two")
        lane_origin = ""
        if ide and existing is None:
            tab, why = self._ide_record(ide)
            if tab is None:
                return False, why
            lane_origin = origin.ide_origin(tab.label)
        elif parent_lane and existing is None:
            if not self._lane_exists(parent_lane):
                return False, (f"spawned from lane {parent_lane!r}, which "
                               "does not exist")
            lane_origin = origin.lane_origin(parent_lane)
        role = (role or "").strip()
        team = _team_table()
        resolved_role = roles.get(role, team) if role else None
        if role and resolved_role is None:
            return False, _no_such_role(role, team)
        # Choosing a role IS choosing the tier — unless `--model` explicitly
        # overrides, which is not an error, just an escape hatch (the role
        # still stands for the mandate and the brief). For a queued record
        # the tier resolves HERE, at spawn — the queue stored the role.
        tier = model or (resolved_role.tier if resolved_role else "")
        # The engine this run actually lands on (dualstack): an explicit
        # `--engine` here or already on `existing` (queued) wins; otherwise
        # `models.platform_for_worker` reads the Workers section of Settings
        # > Engine, which itself defaults to inheriting the session's own
        # platform. Resolved and stamped on the record ONCE, here, rather
        # than re-read every time the worker is touched — the same
        # discipline `rec.model` already keeps for its tier.
        platform_override = (platform or (
            existing.platform_override if existing is not None else "")
            ).strip().lower()
        resolved_platform, platform_fallback = self._resolve_platform(
            platform_override, tier)
        # The agent's own model override (vori/agent_models.py) — only when
        # nobody named a model for this spawn. It may move the platform
        # (`always`) and never refuses: an override it can't honour falls
        # back to the tier and says so once.
        agent_model = ""
        if resolved_role is not None and not model:
            from . import agent_models
            pick = agent_models.resolve(resolved_role.slug, resolved_platform,
                                        can_switch=not platform_override)
            resolved_platform, agent_model = pick.platform, pick.model or ""
        # The engine's login was rejected earlier (vori/loginwatch.py): starting
        # another lane on it only produces another identical death. Queue it.
        held = self._hold_for_login(
            resolved_platform, label, prompt, existing=existing, role=role,
            title=title, source=source, task_line_id=task_line_id,
            platform_override=platform_override, narrate=narrate,
            place=(place_project, store, repo, product))
        if held is not None:
            return held
        # Session continuity §C/Step 6: `--stream` names an EXISTING stream
        # (0035 — an id that fails to resolve refuses rather than defaulting
        # wider); absence of the flag is the only thing that gets the
        # active stream, and that still counts as a resolution (`stream_source
        # ="default"`), never a guess.
        stream = (stream or "").strip()
        if not stream and existing is not None and existing.stream_source == "explicit":
            # a task blocked on "which repo?" keeps the stream it asked for
            stream = existing.stream
        if stream:
            from . import streams as streams_mod
            all_streams = streams_mod.all()
            resolved_stream = streams_mod.find(stream, all_streams)
            if resolved_stream is None:
                names = ", ".join(sorted(s.name for s in all_streams))
                return False, (
                    f"no stream called {stream!r} — streams: "
                    f"{names or 'none yet — work stream own <name> first'}")
            stream_slug, stream_source = resolved_stream.slug, "explicit"
        else:
            from . import work as work_mod
            w = work_mod.current()
            stream_slug = w.active_stream() if w is not None else ""
            stream_source = "default"
            resolved_stream = None
        # Where the lane runs. The project is the one the task is bound to
        # — its line, its placement-only project, or an EXPLICIT stream's
        # project; the active stream binds nothing (D1).
        from . import placement
        from . import work as work_mod
        if existing is not None:
            store = store or existing.place_store
            repo = repo or existing.place_repo
            product = product or existing.place_product
        place_store = (store or "").strip().lower()
        place_repo = (repo or "").strip()
        place_product = (product or "").strip()
        where = placement.resolve(
            mandate=resolved_role.mandate if resolved_role else roles.CODE,
            explicit_store=place_store, explicit_repo=place_repo,
            project=(project or bound_project or place_project
                     or (resolved_stream.project if resolved_stream else "")),
            product=place_product, work=work_mod.current(),
            caller_cwd=caller_cwd)
        if where.refusal:
            return False, where.refusal
        if where.ask:
            if on_ask != "block":
                return False, where.ask
            return self._block_on_placement(
                where.ask, label=label, prompt=prompt, title=title, role=role,
                narrate=narrate, existing=existing, source=source,
                task_line_id=task_line_id, origin=lane_origin,
                stream=(stream_slug, stream_source),
                platform_override=platform_override,
                place=(place_project, place_store, place_repo, place_product))
        # Last refusal before anything is reserved. Queuing a task while
        # signed out is fine — `queue_task` is deliberately not gated, a
        # queue is for later — but giving one a worktree and a process is
        # not (`auth_refusal`).
        refusal = auth_refusal(resolved_platform) or mode_refusal(
            resolved_platform)
        if refusal:
            return False, refusal
        with self._lock:
            # The cap counts PROCESSES, so LIVE_STATES: a queue of forty
            # reminders must never block a spawn.
            live = [w for w in self.workers.values()
                    if w.rec.status in tasks.LIVE_STATES
                    and w.rec.kind != IDE_KIND]
            if len(live) >= CFG.WORKER_CAP:
                return False, (
                    f"already running {len(live)} tasks — the cap is "
                    f"{CFG.WORKER_CAP}, so something has to finish or be "
                    f"cancelled first")
            if existing is None:
                label = self.store.unique_label(label)
            # this is the moment a queued record acquires a process: the
            # worktree is reserved at spawn, never at queue time
            worktree, branch, why = self._make_worktree(label, where)
            if why:
                return False, why
            base_branch, base_commit = _repo_base(where.repo)
            if existing is not None:
                rec = existing
                rec.status = tasks.SPAWNED
                rec.prompt = prompt
                rec.spawned_at = time.time()
                rec.worktree_path, rec.branch = worktree, branch
                rec.model, rec.role, rec.narrate = tier, role, narrate
                rec.platform = resolved_platform
                rec.platform_override = platform_override
                rec.platform_fallback = platform_fallback
                rec.agent_model = agent_model
                rec.stream, rec.stream_source = stream_slug, stream_source
                rec.agent = resolved_role.slug if resolved_role else ""
                rec.base_branch, rec.base_commit = base_branch, base_commit
                # A fact, from the resolver (§2.6). Reset here with
                # everything else a fresh run must not inherit: a re-run under
                # the same label in a different repo would otherwise be read
                # against the previous run's repository.
                _stamp_placement(rec, where)
                rec.delivery, rec.delivery_note, rec.delivery_at = "", "", 0.0
                rec.seen_at = 0.0
                # A re-run under the same label must re-enter the attention
                # queue clean if it finishes again, not inherit a closure
                # that described a different run (docs/attention-queue-
                # spec.md §2.4 — the identical reason `seen_at` resets above).
                rec.closed_at = 0.0
                rec.closed_note = ""
                rec.follow_up = ""
                if source:
                    rec.source = source
                # `project` itself is deliberately left unwritten here too
                # (task-core-design.md, continuity step 7) — same as
                # `queue_task`, `task_line_id` alone carries the identity.
                if task_line_id:
                    rec.task_line_id = task_line_id
                rec.place_project = place_project
                rec.place_store, rec.place_repo = place_store, place_repo
                rec.place_product = place_product
            else:
                rec = tasks.TaskRecord(
                    label=label, title=(title or "").strip(),
                    prompt=prompt, spawned_at=time.time(),
                    worktree_path=worktree, branch=branch, model=tier,
                    base_branch=base_branch, base_commit=base_commit,
                    narrate=narrate, role=role,
                    platform=resolved_platform,
                    platform_override=platform_override,
                    platform_fallback=platform_fallback,
                    agent_model=agent_model,
                    stream=stream_slug, stream_source=stream_source,
                    agent=resolved_role.slug if resolved_role else "",
                    executor=role or "assistant", source=source,
                    task_line_id=task_line_id, origin=lane_origin,
                    place_project=place_project, place_store=place_store,
                    place_repo=place_repo, place_product=place_product)
                _stamp_placement(rec, where)
            # the archive's id for this run, stamped now so the finished
            # detail can jump straight to the log (board brief, part 4)
            rec.run_id = f"{rec.label}@{int(rec.spawned_at)}"
            worker = Worker(rec, self.store, self.on_event)
            worker.on_tail_line = self._state_tail_publisher(label)
            self.workers[label] = worker
        try:
            worker.start(prompt)
        except Exception as e:
            # A start that threw may still have left a process behind — the
            # CLI spawns before the first turn is written. Close through the
            # worker so the record and the machine agree.
            worker._close(tasks.FAILED)
            rec.result = f"could not start the worker: {e}"
            self.store.save(rec, reason=rec.result)
            return False, f"could not start the worker: {e}"
        tasks.note(f"spawned worker '{label}': {prompt[:80]}")
        if resolved_role is not None:
            # This is the moment an agent is actually used (B4/decision 9)
            # — a worker was really spawned by this role, not merely
            # queued or requested. `resolved_role.slug` is the agent's own
            # file slug for a user agent, and the spine slot for a system
            # one, both of which are exactly what `extensions/agents/
            # <slug>.md` is keyed by.
            last_used.touch("agent", resolved_role.slug)
        return True, label

    #: The main session's `_turn_context`, set by the session after the pool
    #: is built (design §3.4). Read through `_ide_context` so a tab spawned
    #: before it is set still gets it.
    turn_context: Callable[..., str] | None = None
    #: The session's mouth, for a spoken reply's one sentence (T34).
    voice_reply: Callable[[str], None] | None = None

    def _ide_speak(self, sentence: str) -> None:
        fn = self.voice_reply
        if fn is not None:
            fn(sentence)

    def _ide_context(self, text: str, folder: str = "") -> str:
        """Context for a tab's turn, from ITS folder (see
        `Session._turn_context`) — never the machine's active project."""
        fn = self.turn_context
        return fn(text, folder=folder) if fn is not None else ""

    def spawn_ide(self, label: str, workdir: str, prompt: str,
                  model: str = "", title: str = "") -> tuple[bool, str]:
        """Start a VS Code tab's worker in `workdir`. Not a lane: no
        worktree is cut (`_make_worktree` is never called), no branch, and
        `WORKER_CAP` neither counts it nor is consulted — `IDE_CAP` on running
        tab processes is the only limit (design §3.2)."""
        workdir = (workdir or "").strip()
        if not workdir or not os.path.isdir(workdir):
            return False, f"no such folder {workdir!r} — a tab needs one"
        with self._lock:
            running = [w for w in self.workers.values()
                       if w.rec.kind == IDE_KIND and w.alive
                       and w.rec.status in tasks.LIVE_STATES]
            if len(running) >= CFG.IDE_CAP:
                return False, (f"{len(running)} chats are already running — "
                               f"the cap is {CFG.IDE_CAP}")
            label = self.store.unique_label(label)
            platform, fallback = self._resolve_platform("", model)
            rec = tasks.TaskRecord(
                label=label, title=(title or "").strip(), prompt=prompt,
                spawned_at=time.time(), kind=IDE_KIND, workdir=workdir,
                model=model, platform=platform, platform_fallback=fallback,
                executor="assistant")
            rec.run_id = f"{rec.label}@{int(rec.spawned_at)}"
            worker = IdeWorker(rec, self.store, self.on_event)
            worker.turn_context = self._ide_context
            worker.on_voice_reply = self._ide_speak
            worker.on_tail_line = self._state_tail_publisher(label)
            worker.on_change = self._ide_publish
            self.workers[label] = worker
            self._ensure_park_timer()
        try:
            worker.start(prompt)
        except Exception as e:
            worker._close(tasks.FAILED)
            rec.result = f"could not start the chat: {e}"
            self.store.save(rec, reason=rec.result)
            return False, rec.result
        tasks.note(f"opened chat '{label}' in {workdir}")
        return True, label

    # -- VS Code tabs on the wire (design §12, T13) --------------------------
    # A tab's id is its record label: minted once when the tab is created,
    # never reused, and the only thing a client binds to. An id that does not
    # resolve to an open tab of the folder asked about REFUSES — it never
    # falls back to another tab, and never mints (decision 0035).

    def _ide_put(self, rec: tasks.TaskRecord, w) -> None:
        if self._ide_state is None:
            return
        if rec.status in tasks.CLOSED_STATES:
            self._ide_state.update(
                lambda d: d["tabs"].pop(rec.label, None) and None,
                kind="ide_closed", payload={"id": rec.label})
            return
        def _apply(d):
            old = d["tabs"].get(rec.label) or {}
            d["tabs"][rec.label] = _ide_view(
                rec, w, old.get("lines"),
                present=self.ide_folder_present(rec.workdir))
        self._ide_state.update(_apply, kind="ide_update",
                               payload={"id": rec.label,
                                        "status": rec.status})

    def _ide_lost_turn(self, rec: tasks.TaskRecord) -> None:
        """The engine restarted mid-turn (design §13.7): the process died and
        its sub-agents with it. One `system` line says so, with `resend` so a
        client can offer the button; the tab stays open and parked."""
        if self._ide_state is None:
            return
        from .state.schema import IDE_LINE_BOUND

        def _apply(d):
            tab = d["tabs"].get(rec.label)
            if tab is None:
                return
            tab["lines"] = [*tab.get("lines", []), {
                "kind": "system", "text": LOST_TURN_NOTE, "at": clock.wall(),
                "resend": True}][-IDE_LINE_BOUND:]
        self._ide_state.update(_apply, kind="ide_update",
                               payload={"id": rec.label,
                                        "status": rec.status})

    def _ide_publish(self, w: "IdeWorker") -> None:
        self._ide_put(w.rec, w)
        if w.voice_pending:
            self._ide_voice_drain(w)
        if self._ide_queue:
            try:
                self.ide_drain()
            except Exception as e:
                ui.event("error", f"[workers] chat queue drain failed: {e}",
                         ui.DEBUG)

    def ide_tabs(self, folder: str) -> list[tasks.TaskRecord]:
        """The folder's open tabs, in the order they were opened. Two windows
        on one folder get the same list. The list is not stored apart from
        the records: it is the folder's open `ide` records, so it persists
        with the task store and a restart restores it."""
        real = os.path.realpath(folder)
        recs = [r for r in self.store.all()
                if r.kind == IDE_KIND and r.status in tasks.OPEN_STATES
                and r.workdir and os.path.realpath(r.workdir) == real]
        return sorted(recs, key=lambda r: (r.spawned_at, _tab_n(r.label)))

    def ide_stats(self) -> dict:
        """`/health.ide` (design §2.5): open tabs, tabs with a process, tabs
        mid-turn, and the sub-agents the streams say are running."""
        with self._lock:
            tabs = [w for w in self.workers.values()
                    if isinstance(w, IdeWorker)
                    and w.rec.status in tasks.OPEN_STATES]
        parked = sum(1 for r in self.store.all()
                     if r.kind == IDE_KIND and r.status in tasks.OPEN_STATES
                     and r.label not in {w.rec.label for w in tabs})
        return {
            "tabs": len(tabs) + parked,
            "live": sum(1 for w in tabs if w.rec.status in tasks.LIVE_STATES),
            "busy": sum(1 for w in tabs if w.rec.status in _BUSY),
            "subagents": sum(w.running_subagents() for w in tabs),
        }

    def ide_marker(self) -> str:
        """One line per folder with an open tab, for the main brain's per-turn
        marker (design §3.3, §13.5): `VS Code: ~/code/app, 3 chats: "parser
        fix" busy, 2 sub-agents, 2 idle`. Empty when no tab is open. Counts
        and titles only — nothing a tab said."""
        with self._lock:
            tabs = [w for w in self.workers.values()
                    if isinstance(w, IdeWorker)
                    and w.rec.status in tasks.OPEN_STATES]
        by_folder: dict[str, list] = {}
        for w in sorted(tabs, key=lambda w: (w.rec.spawned_at, w.rec.label)):
            by_folder.setdefault(w.rec.workdir, []).append(w)
        home = os.path.expanduser("~")
        out = []
        for folder, ws in by_folder.items():
            shown = "~" + folder[len(home):] if folder.startswith(home + os.sep) \
                else folder
            busy = [w for w in ws if w.rec.status in _BUSY]
            bits = []
            for w in busy:
                n = w.running_subagents()
                bits.append(f'"{w.rec.title or w.rec.label}" busy'
                            + (f", {n} sub-agent{'s' if n != 1 else ''}"
                               if n else ""))
            if len(ws) > len(busy):
                bits.append(f"{len(ws) - len(busy)} idle")
            out.append(f"VS Code: {shown}, {len(ws)} chat"
                       f"{'s' if len(ws) != 1 else ''}: " + ", ".join(bits))
        return " · ".join(out)

    def ide_folder_label(self, label: str
                         ) -> tuple[tasks.TaskRecord | None, str]:
        """`taskctl send vscode-<slug>`: the folder's label, not a tab's.
        (None, "") when `label` is not one: an exact tab label, or nothing
        of ours, falls through to the ordinary lookup. One open tab answers
        to it; more than one REFUSES with the list, because picking one would
        be a guess about which conversation the sender meant."""
        import re
        label = str(label or "").strip()
        if not label.startswith("vscode-") or self.store.load(label) is not None:
            return None, ""
        pat = re.compile(rf"^{re.escape(label)}-\d+$")
        tabs = sorted(
            (r for r in self.store.all()
             if r.kind == IDE_KIND and r.status in tasks.OPEN_STATES
             and pat.match(r.label)),
            key=lambda r: (r.spawned_at, _tab_n(r.label)))
        if len(tabs) == 1:
            return tabs[0], ""
        if not tabs:
            return None, ""
        listing = "; ".join(f'{r.label} "{r.title or "untitled"}"'
                            for r in tabs)
        return None, (f"{label} has {len(tabs)} chats open; send to one "
                      f"by its label: {listing}")

    def _ide_row(self, rec: tasks.TaskRecord) -> dict:
        w = self.workers.get(rec.label)
        return {"id": rec.label, "title": rec.title or rec.label,
                "status": rec.status, "model": rec.model or "auto",
                "connected": bool(w.client_connected) if w is not None
                else False}

    def _next_ide_n(self, slug: str) -> int:
        """One more than the highest `n` any tab of this slug ever had —
        closed and archived tabs count, so a number is never handed out
        twice."""
        import re
        pat = re.compile(rf"^vscode-{re.escape(slug)}-(\d+)$")
        seen = [r.label for r in self.store.all()]
        try:
            seen += [r.label for r in self.store.archived_list()]
        except Exception:
            pass
        ns = [int(m.group(1)) for lb in seen if (m := pat.match(lb))]
        return max(ns, default=0) + 1

    def _ide_mint(self, folder: str, model: str = "") -> tasks.TaskRecord:
        """A new tab: a record and nothing else. No process starts until the
        first message (`IdeWorker._resume` builds the bridge then), so an
        empty chat costs nothing."""
        real = os.path.realpath(folder)
        with self._lock:
            slug = _folder_slug(real)
            label = f"vscode-{slug}-{self._next_ide_n(slug)}"
            from . import models
            effort = ""
            opt = models.find_option(model) if model else None
            if opt is not None and opt["available"]:
                model, effort, platform, fallback = (
                    opt["model"], opt["effort"], opt["platform"], "")
            elif model:
                platform, fallback = self._resolve_platform("", model)
            else:
                # the main conversation's model, read now and stored: a later
                # change to the main model never moves an open tab
                platform, fallback = models._effective_adapter().name, ""
                model = models.resolve(models.MAIN)
                effort = models.resolve_effort(models.MAIN)
            rec = tasks.TaskRecord(
                label=label, title="", prompt="", spawned_at=time.time(),
                kind=IDE_KIND, workdir=real, model=model, effort=effort,
                platform=platform, platform_fallback=fallback,
                executor="assistant", status=tasks.PARKED)
            rec.run_id = f"{rec.label}@{int(rec.spawned_at)}"
            self.store.save(rec, reason="chat opened")
        tasks.note(f"opened chat '{label}' in {real}")
        return rec

    def _ide_folder(self, folder) -> tuple[str, str]:
        """(real folder, "") or ("", why). A folder that is gone is a
        refusal, not a tab pointing nowhere."""
        folder = str(folder or "").strip()
        if not folder or not os.path.isdir(folder):
            return "", f"no such folder {folder!r} — open a folder first"
        return os.path.realpath(folder), ""

    def ide_open(self, folder, tab_id="") -> tuple[bool, str, dict | None]:
        """The folder's tabs, minting the first if there are none. With a
        `tab_id` (the extension's cached one) it must be one of THIS folder's
        open tabs — otherwise refuse, and offer a new chat; never rebind to
        a guess and never mint on a stale id."""
        real, why = self._ide_folder(folder)
        if why:
            return False, why, None
        tabs = self.ide_tabs(real)
        tab_id = str(tab_id or "").strip()
        if tab_id and tab_id not in {r.label for r in tabs}:
            return False, (f"no open chat {tab_id!r} in {real} — "
                           f"start a new chat instead"), None
        if not tabs:
            tabs = [self._ide_mint(real)]
        self._ide_refresh_models()
        data = {"folder": real, "tabs": [self._ide_row(r) for r in tabs]}
        if tab_id:
            data["active"] = tab_id
        return True, f"{len(tabs)} chat{'s' if len(tabs) != 1 else ''}", data

    def _ide_refresh_models(self) -> None:
        """Availability moves (a key set, a CLI signed in), so the picker is
        re-read whenever a client opens or adds a tab."""
        if self._ide_state is not None:
            self._ide_state.update(
                lambda d: d.__setitem__("models", _picker_safe()),
                kind="ide_models", payload={})

    def ide_new_tab(self, folder, model="") -> tuple[bool, str, dict | None]:
        real, why = self._ide_folder(folder)
        if why:
            return False, why, None
        rec = self._ide_mint(real, str(model or ""))
        self._ide_refresh_models()
        return True, rec.label, {
            "folder": real, "tab": self._ide_row(rec),
            "tabs": [self._ide_row(r) for r in self.ide_tabs(real)]}

    def _ide_record(self, tab_id) -> tuple[tasks.TaskRecord | None, str]:
        """The tab this id names, open or closed, or (None, why). Exact match
        on the id — a title, a prefix or a folder never resolves, and a lane's
        label is not a tab."""
        tab_id = str(tab_id or "").strip()
        # a label is a file name in the store: nothing that walks a path
        # may resolve, whatever it would have found
        if tab_id and os.path.basename(tab_id) != tab_id:
            tab_id = ""
        rec = self.store.load(tab_id) if tab_id else None
        if rec is None or rec.kind != IDE_KIND:
            return None, f"no such chat {tab_id!r}"
        return rec, ""

    def _ide_tab(self, tab_id) -> tuple[tasks.TaskRecord | None, str]:
        """The open tab this id names, or (None, why)."""
        rec, why = self._ide_record(tab_id)
        if rec is None:
            return None, why
        if rec.status in tasks.CLOSED_STATES:
            return None, f"chat {tab_id!r} is closed"
        return rec, ""

    def ide_rename(self, tab_id, title) -> tuple[bool, str]:
        rec, why = self._ide_tab(tab_id)
        if rec is None:
            return False, why
        title = " ".join(str(title or "").split())[:32]
        if not title:
            return False, "a chat needs a title"
        w = self.get(rec.label)
        rec = w.rec if w is not None else rec
        rec.title = title
        self.store.save(rec, reason="renamed")
        return True, title

    def ide_set_model(self, tab_id, model, effort=None,
                      platform=None) -> tuple[bool, str]:
        """Pick a picker entry for one tab. Before its first turn anything
        available goes, platform included. After it the platform is fixed
        (a CLI session id belongs to one CLI), so another platform refuses
        and offers a new chat; within the platform the tab restarts on
        `--resume` with the new model at its next message, and a running turn
        is never switched (design §3.5)."""
        from . import models
        rec, why = self._ide_tab(tab_id)
        if rec is None:
            return False, why
        if str(model or "") == "auto":
            return self._ide_set_auto(rec, platform)
        opt = models.find_option(str(model or ""), effort, platform)
        if opt is None:
            return False, f"no such model {model!r} in the picker"
        if not opt["available"]:
            return False, f"{opt['model']} is unavailable — {opt['reason']}"
        w = self.get(rec.label)
        rec = w.rec if w is not None else rec
        if rec.ide_turns and opt["platform"] != rec.platform:
            return False, (f"a chat can't change platform after its first "
                           f"turn — start a new chat on {opt['platform']}")
        changed = (rec.model, rec.effort) != (opt["model"], opt["effort"])
        rec.model, rec.effort, rec.platform = (
            opt["model"], opt["effort"], opt["platform"])
        rec.platform_fallback = ""
        self.store.save(rec, reason=f"model set to {opt['model']}")
        if changed and isinstance(w, IdeWorker) and rec.ide_turns:
            w.model_dirty = True
        self._ide_put(rec, w)
        return True, opt["model"]

    def _ide_set_auto(self, rec, platform) -> tuple[bool, str]:
        """Auto as the tab's stored choice (design §3.5): it stays on the
        tab's platform, and each message picks the tier. Before the first
        turn a `platform` may name where Auto runs; after it the platform is
        fixed. The next message restarts on `--resume` only if the pick
        differs from the model the live process runs."""
        from . import models
        w = self.get(rec.label)
        rec = w.rec if w is not None else rec
        if platform and platform != rec.platform:
            if rec.ide_turns:
                return False, (f"a chat can't change platform after its first "
                               f"turn — start a new chat on {platform}")
            why = models.platform_unavailable_reason(platform)
            if platform not in models.REGISTRY or why:
                return False, f"{platform} is unavailable — {why or 'unknown'}"
            rec.platform, rec.platform_fallback = platform, ""
        rec.model, rec.effort = "auto", ""
        self.store.save(rec, reason="model set to auto")
        if isinstance(w, IdeWorker):
            w.model_dirty = False       # Auto decides at the next message
        self._ide_put(rec, w)
        return True, "auto"

    def ide_say(self, tab_id, text) -> tuple[bool, str]:
        """Typed into ONE tab's composer: straight to that tab's worker. It
        is not the main session's input — no voice turn, no keystroke, no
        preemption of what vori is saying."""
        text = str(text or "").strip()
        if not text:
            return False, "nothing to say"
        rec, why = self._ide_tab(tab_id)
        if rec is None:
            return False, why
        return self.ide_send(rec.label, text, _rec=rec)

    # -- the process cap (design §12.4) --------------------------------------
    # `IDE_CAP` counts running tab processes. A message to a tab with no
    # process needs a slot: a free one, else the idle tab untouched longest
    # parks to make one, else every live tab is mid-turn and the message
    # queues, in order, until one settles.

    def _ide_room(self, w: "IdeWorker") -> bool:
        """A process slot for `w`, parking the least-recently-used idle tab
        if the cap is full. Caller holds `_ide_slots`."""
        with self._lock:
            live = [x for x in self.workers.values()
                    if isinstance(x, IdeWorker) and x is not w and x.alive
                    and x.rec.status in tasks.LIVE_STATES]
        if len(live) < CFG.IDE_CAP:
            return True
        for x in sorted(live, key=lambda x: x._idle_since):
            if x.park("making room for another chat"):
                return True
        return False

    def ide_send(self, tab_id, text, _rec=None) -> tuple[bool, str]:
        """A message to one tab, with the cap applied and the title taken from
        the first one. Refuses an id that is not an open tab."""
        text = str(text or "").strip()
        if not text:
            return False, "nothing to say"
        rec, why = (_rec, "") if _rec is not None else self._ide_tab(tab_id)
        if rec is None:
            return False, why
        w = self.get(rec.label)
        if w is None or not isinstance(w, IdeWorker):
            return False, f"chat {rec.label!r} is not available"
        with self._ide_slots:
            if not w.rec.title:
                w.rec.title = tab_title(text)
                self.store.save(w.rec, reason="titled from the first message")
            waiting = any(lb == rec.label for lb, _ in self._ide_queue)
            needs_process = (w.rec.status == tasks.PARKED or (
                w.rec.status == tasks.IDLE and not w.alive))
            if waiting or (needs_process and not self._ide_room(w)):
                self._ide_queue.append((rec.label, text))
                w.note(f"{CFG.IDE_CAP} chats are working. This one starts "
                       f"when one finishes.")
                return True, "queued"
            ok, msg = w.send_message(text)
        return ok, ("sent" if ok else msg)

    def ide_drain(self) -> list[str]:
        """Start queued messages, oldest first, for as long as a slot can be
        had. Returns the labels started. Cheap when the queue is empty."""
        if not self._ide_queue:
            return []
        started = []
        with self._ide_slots:
            if self._ide_draining:
                return []
            self._ide_draining = True
            try:
                while self._ide_queue:
                    label, text = self._ide_queue[0]
                    w = self.get(label)
                    rec = w.rec if isinstance(w, IdeWorker) else None
                    if rec is None or rec.status in tasks.CLOSED_STATES:
                        self._ide_queue.pop(0)      # closed while it waited
                        continue
                    if (rec.status == tasks.PARKED or (
                            rec.status == tasks.IDLE and not w.alive)):
                        if not self._ide_room(w):
                            break
                    self._ide_queue.pop(0)
                    ok, _ = w.send_message(text)
                    if ok:
                        started.append(label)
            finally:
                self._ide_draining = False
        return started

    # -- voice into a tab (design §4.2, T33) ---------------------------------

    def ide_voice(self, tab_id, text) -> tuple[bool, str]:
        """An utterance the router sent to this tab. Its `you` line is marked
        spoken. A tab mid-turn, or waiting on a permission, is never
        interrupted by it: the message waits, shown as pending, and goes when
        the turn ends. Anything already waiting keeps its place in front."""
        text = str(text or "").strip()
        if not text:
            return False, "nothing to say"
        rec, why = self._ide_tab(tab_id)
        if rec is None:
            return False, why
        w = self.get(rec.label)
        if not isinstance(w, IdeWorker):
            return False, f"chat {rec.label!r} is not available"
        with self._ide_slots:
            if w.voice_pending or w.rec.status in (tasks.RUNNING,
                                                   tasks.BLOCKED):
                w.voice_pending.append(text)
                w._changed()
                return True, "queued"
            w._via[text] = "voice"
        ok, msg = self.ide_send(rec.label, text, _rec=rec)
        if not ok:
            w._via.pop(text, None)
        return ok, msg

    def _ide_voice_drain(self, w: "IdeWorker") -> None:
        """The tab's turn ended: send the next spoken message that waited.
        Once the waiter has stood down, never from inside a send."""
        if getattr(self, "_voice_draining", False):
            return
        if (w.rec.status in (tasks.RUNNING, tasks.BLOCKED)
                or w.rec.status in tasks.CLOSED_STATES or w._watching):
            return
        self._voice_draining = True
        try:
            with self._ide_slots:
                if not w.voice_pending:
                    return
                text = w.voice_pending.pop(0)
                w._via[text] = "voice"
            ok, _ = self.ide_send(w.rec.label, text, _rec=w.rec)
            if not ok:
                w._via.pop(text, None)
        finally:
            self._voice_draining = False

    def ide_withdraw(self, tab_id, text) -> tuple[bool, str]:
        """"No, that was for vori": the spoken message is taken back. Still
        waiting, it never goes. Already sent, its line is marked withdrawn,
        and if it is the turn the tab is working on, that turn stops."""
        rec, why = self._ide_tab(tab_id)
        if rec is None:
            return False, why
        w = self.get(rec.label)
        if not isinstance(w, IdeWorker):
            return False, f"chat {rec.label!r} is not available"
        with self._ide_slots:
            if text in w.voice_pending:
                w.voice_pending.remove(text)
                w._changed()
                return True, "dropped before it was sent"
        mine = [ln for ln in w.lines if ln.get("kind") == "you"]
        hit = next((ln for ln in reversed(mine) if ln.get("text") == text
                    and ln.get("via") == "voice"), None)
        if hit is None:
            return False, "that message is not in this chat"
        hit["withdrawn"] = True
        stopped = (w.rec.status == tasks.RUNNING and mine and mine[-1] is hit)
        if stopped:
            w.interrupt()
        w._changed()
        return True, "withdrawn and stopped" if stopped else "withdrawn"

    def ide_route_tabs(self, window_open: bool) -> list:
        """Every open tab as the voice router sees it. Which window shows
        which tab is not tracked here; `window_open` (a VS Code client is
        connected) stands for all of them, and focus names the one in front."""
        from .ide_router import Tab
        return [Tab(r.label, r.title or "", r.status, bool(window_open))
                for r in self.store.all()
                if r.kind == IDE_KIND and r.status in tasks.OPEN_STATES]

    def ide_interrupt(self, tab_id) -> tuple[bool, str]:
        rec, why = self._ide_tab(tab_id)
        if rec is None:
            return False, why
        w = self.workers.get(rec.label)
        if w is None or rec.status != tasks.RUNNING:
            return False, "that chat is not working on anything"
        w.interrupt()
        return True, "interrupted"

    def ide_close(self, tab_id, stop=False) -> tuple[bool, str]:
        """Mark the tab `done` and drop it from the folder's list. Mid-turn
        needs `stop` — the extension's Stop-and-close; without it the tab is
        left alone (§13.7)."""
        rec, why = self._ide_tab(tab_id)
        if rec is None:
            return False, why
        w = self.get(rec.label)
        if rec.status in (tasks.SPAWNED, tasks.RUNNING, tasks.BLOCKED) \
                and not stop:
            return False, "that chat is mid-turn — stop it to close"
        if w is not None:
            w._close(tasks.DONE)
            rec = w.rec
        else:
            rec.status = tasks.DONE
        self.store.save(rec, reason="closed")
        self._ide_put(rec, w)
        self.ide_drain()        # the closed tab's process slot is free
        return True, "closed"

    # -- windows: who is still there (deregistration) -------------------------
    #
    # A tab is a conversation inside an open VS Code window. When the window
    # goes the tab must go from every list — the chat strip, the orbit dock,
    # the board, the main brain's marker — not sit there as an idle chat. All
    # of those read the record's status and the `ide` slice, so deregistering
    # IS closing the record (`ide_close`): one door, every surface.

    def _ide_window_map(self) -> dict:
        # a pool built with `__new__` (tests) has no __init__ state
        if "_ide_windows" not in self.__dict__:
            self._ide_windows = {}
            self._ide_last_window = {}
            self._ide_boot_at = clock.now()
        return self._ide_windows

    def ide_alive(self, win, folder) -> tuple[bool, str]:
        """A window's heartbeat: it is there, and has this folder open."""
        win = str(win or "").strip()[:80]
        real, why = self._ide_folder(folder)
        if not win or why:
            return False, why or "no window id"
        wins = self._ide_window_map()
        now = clock.now()
        wins[win] = {"folder": real, "seen": now}
        self._ide_last_window[real] = now
        self._ide_sync_presence(real, now)
        return True, ""

    def ide_detach(self, win) -> tuple[bool, str]:
        """A window is closing (the extension's deactivate, or the page
        going away): its lease ends now. Its chats follow after the grace."""
        gone = self._ide_window_map().pop(str(win or "").strip()[:80], None)
        if gone is not None:
            # the lease ends now: as if its last beat was a lease ago
            f = gone["folder"]
            self._ide_last_window[f] = clock.now() - CFG.IDE_WINDOW_LEASE_S
            self._ide_sync_presence(f, clock.now())
        return True, ""

    def _ide_sync_presence(self, real: str, now: float) -> None:
        """Make every open tab of this folder say whether its window is
        there — the process-backed ones through `set_client`, the rest by
        republishing — but only when the answer changed."""
        present = self.ide_folder_present(real, now)
        shown = self.__dict__.setdefault("_ide_shown_present", {})
        if shown.get(real) is present:
            return
        shown[real] = present
        for rec in self.store.all():
            if (rec.kind != IDE_KIND or rec.status not in tasks.OPEN_STATES
                    or not rec.workdir or os.path.realpath(rec.workdir) != real):
                continue
            w = self.workers.get(rec.label)
            if isinstance(w, IdeWorker):
                w.set_client(present)
            else:
                self._ide_put(rec, None)

    def ide_folder_present(self, folder: str, now: float | None = None) -> bool:
        """Is there a window with a fresh lease on this folder?"""
        now = clock.now() if now is None else now
        wins = self._ide_window_map()
        real = os.path.realpath(folder)
        return any(w["folder"] == real and now - w["seen"] < CFG.IDE_WINDOW_LEASE_S
                   for w in wins.values())

    def ide_presence_sweep(self, now: float | None = None) -> list[str]:
        """Tell each tab whether its window is there, and deregister (close)
        the open tabs of every folder that has had none for the lease plus
        the grace. A tab mid-turn is left to finish; the next sweep gets it."""
        now = clock.now() if now is None else now
        self._ide_window_map()
        closed: list[str] = []
        with self._lock:
            tabs = [r for r in self.store.all()
                    if r.kind == IDE_KIND and r.status in tasks.OPEN_STATES
                    and r.workdir]
        for rec in tabs:
            real = os.path.realpath(rec.workdir)
            present = self.ide_folder_present(real, now)
            self._ide_sync_presence(real, now)
            if present:
                continue
            live = self.workers.get(rec.label)
            status = live.rec.status if live is not None else rec.status
            if status in (tasks.SPAWNED, tasks.RUNNING, tasks.BLOCKED):
                continue            # mid-turn: let it finish
            # the lease ended a lease after the last beat (or the boot, for
            # a folder nobody has spoken for since the engine came up)
            lease_end = (self._ide_last_window.get(real, self._ide_boot_at)
                         + CFG.IDE_WINDOW_LEASE_S)
            if now - lease_end < CFG.IDE_DEREGISTER_GRACE_S:
                continue
            ok, _ = self.ide_close(rec.label)
            if ok:
                closed.append(rec.label)
                tasks.note(f"chat '{rec.label}' deregistered: no VS Code window "
                           f"on {rec.workdir}")
        return closed

    # -- lanes a tab spawned (design §3.3, §4.4, §13.7) ----------------------

    def ide_route(self, rec: tasks.TaskRecord) -> tuple[str, str]:
        """Where this lane's news and asks go: `("", "")` for a lane no tab
        spawned; `("tab", tab_id)` while the tab is open and its window is
        there (or was, within `IDE_ASK_FALLBACK_S`); `("app", label)`
        otherwise — `label` is "from a closed VS Code chat" when the tab is
        closed, empty when the window has merely been gone two minutes."""
        tab_id = origin.ide_tab(rec.origin)
        if not tab_id:
            return "", ""
        tab, _ = self._ide_record(tab_id)
        if tab is None or tab.status in tasks.CLOSED_STATES:
            return "app", origin.CLOSED_TAB_LABEL
        w = self.get(tab_id)
        if (not isinstance(w, IdeWorker)
                or w.clientless_for() >= CFG.IDE_ASK_FALLBACK_S):
            return "app", ""
        return "tab", tab_id

    def ide_note(self, tab_id: str, text: str) -> bool:
        """A `system` line in that tab, for a lane's news."""
        w = self.get(tab_id)
        if not isinstance(w, IdeWorker):
            return False
        w.note(text)
        return True

    def lane_fallback_sweep(self) -> list[str]:
        """Lanes waiting on an answer whose tab's window has been gone long
        enough: raise the same event again so the session, which now routes
        them to the app, puts the ask there with its buttons. Once per ask."""
        with self._lock:
            lanes = [w for w in self.workers.values()
                     if w.rec.origin and w.rec.status == tasks.BLOCKED
                     and not isinstance(w, IdeWorker)]
        moved = []
        for w in lanes:
            pending = w.gate.pending if w.gate is not None else None
            key = pending.request_id if pending is not None \
                else w.rec.blocked_since
            if getattr(w, "_fallback_key", None) == key:
                continue
            if self.ide_route(w.rec)[0] != "app":
                continue
            w._fallback_key = key
            if pending is not None:
                self.on_event("permission_ask", w.rec, pending.decision.obj)
            else:
                self.on_event("blocked", w.rec, w.rec.question)
            moved.append(w.rec.label)
        return moved

    def _resolve_platform(self, override: str, tier: str) -> tuple[str, str]:
        """Which CLI this spawn actually runs on, and a fallback note when
        the choice can't run (dualstack). `override` — an explicit
        `--engine`/`--platform` — wins outright when given; otherwise
        `models.platform_for_worker(tier)` decides, which is itself the
        Settings > Engine > Workers table, defaulting to inheriting the
        session's own platform.

        An override names a platform directly rather than falling through
        the worker engine table, so it is checked the same way
        `_set_engine_platform` checks a person's choice on the CLI dropdown
        — unknown or unavailable degrades to `models.DEFAULT_PLATFORM` with
        a fallback note, never a raise. `""` for `fallback` means the
        resolution held exactly what was asked.
        """
        from . import models
        if override:
            if override not in models.REGISTRY:
                return models.DEFAULT_PLATFORM, (
                    f"unknown platform {override!r} — falling back to "
                    f"{models.DEFAULT_PLATFORM!r}")
            reason = models.bridge_unavailable_reason(override)
            if reason:
                return models.DEFAULT_PLATFORM, (
                    f"{reason} — falling back to {models.DEFAULT_PLATFORM!r}")
            return override, ""
        platform, fallback = models.platform_for_worker(
            models.tier_for_spec(tier))
        return platform, fallback or ""

    def _resolve_project_task(self, project: str, task_line_id: str,
                              title: str) -> tuple[str, str, str]:
        """THE creation door's validator (task-core-design.md §A), shared
        by `queue_task` and `spawn` so a task filed either way — queued
        first or spawned straight off — binds through `work.bind_task_line`
        and refuses the same way, with the same listing. One validator,
        two doors; a project declared to either must resolve to a real
        open `tasks.md` line or the filing is refused, never silently
        dropped (the browser-audio Steps 4a/4b loss this closes).

        Returns `(project, task_line_id, error)` — `error` is "" on
        success. `project == ""` is the legitimate no-project path and
        passes straight through."""
        project = (project or "").strip()
        task_line_id = (task_line_id or "").strip()
        # A line id without the project it lives in resolves nowhere;
        # refusing beats picking a project to look in (0035).
        if task_line_id and not project:
            return "", "", ("a task line id belongs to a project — give the "
                            "project too, or file it with neither")
        if not project:
            return "", "", ""
        from . import work as work_mod
        w = work_mod.current()
        if w is None:
            return project, task_line_id, ""
        slug = w.resolve_project(project)
        if slug is None:
            return "", "", f"no project called {project!r}"
        if slug == "":
            return "", "", (f"more than one project matches "
                            f"{project!r} — which one?")
        # The one validator; `file_task`/`spawn` reach it through here
        # rather than keeping a second copy of the rule.
        task_line_id, why = w.bind_task_line(
            slug, task_line_id=task_line_id, title=title or "")
        if not task_line_id:
            return "", "", why
        return slug, task_line_id, ""

    def _block_on_placement(self, ask: str, *, label: str, prompt: str,
                            title: str, role: str, narrate: bool,
                            existing: "tasks.TaskRecord | None", source: str,
                            task_line_id: str, origin: str,
                            stream: tuple[str, str], platform_override: str,
                            place: tuple[str, str, str, str]) -> tuple[bool, str]:
        """C2 (workspace-boundaries §3): file the task BLOCKED on the
        resolver's question instead of spawning it. Nothing is reserved —
        no process, no worktree — so `_is_dead` leaves it alone; the answer
        comes through `answer_placement`, which re-runs it through
        `run_queued`."""
        from . import placement

        with self._lock:
            if existing is not None:
                rec = existing
            else:
                rec = tasks.TaskRecord(
                    label=self.store.unique_label(label),
                    title=(title or "").strip(), prompt=prompt,
                    executor=role or "assistant", role=role, narrate=narrate,
                    source=source, task_line_id=task_line_id, origin=origin,
                    queued_at=time.time(),
                    platform_override=platform_override)
            rec.stream, rec.stream_source = stream
            (rec.place_project, rec.place_store, rec.place_repo,
             rec.place_product) = place
            rec.status = tasks.BLOCKED
            rec.question = ask
            rec.question_options = placement.options_for(ask)
            rec.blocked_since = time.time()
            self.store.save(rec, reason=f"waiting on a placement answer: {ask}")
        # Every other way a task becomes BLOCKED on a question tells the
        # conversation (`on_event("blocked")` -> session's bracketed update).
        # This one saved the record and went quiet, so a trigger-filed task
        # sat on "Which repo?" until the 15m no-progress nudge. Outside the
        # lock, like the other emitters.
        self.on_event("blocked", rec, rec.question)
        return False, (f"{ask} — {rec.label} is waiting: answer with "
                       f"`send {rec.label} <answer>` — "
                       + ", ".join(rec.question_options))

    def answer_placement(self, label: str, text: str) -> tuple[bool, str]:
        """The answer to a spawn's "which repo?" question (C2). Applies it
        (`placement.answer_repo_question`: a link, a new repo, or the desk),
        then runs the task through `run_queued`, which resolves again. A
        reply that does not answer it leaves the task blocked and says why."""
        from . import placement
        from . import work as work_mod

        rec = self.store.load(label)
        if rec is None or rec.status != tasks.BLOCKED or not rec.question_options:
            return False, f"{label} is not waiting on where to run"
        w = work_mod.current()
        if w is None:
            return False, "the project vault is unavailable — cannot link a repo"
        ok, detail = placement.answer_repo_question(rec, text, w)
        if not ok:
            rec.question = detail
            self.store.save(rec, reason=f"placement answer refused: {detail}")
            return False, detail
        rec.status = tasks.QUEUED
        rec.question, rec.question_options, rec.blocked_since = "", [], 0.0
        self.store.save(rec, reason=f"placement answered: {detail}")
        ran, why = self.run_queued(label)
        return ran, (f"{detail}; running {label}" if ran else why)

    def _resolve_place_project(self, name: str) -> tuple[str, str]:
        """A placement-only project name → its slug, or ("", refusal).
        The same lookup and the same refusals `_resolve_project_task` gives
        a line-bound project — unknown, ambiguous, or not open for
        execution — minus the line binding. Unlike that door, a vault that
        is not there refuses: a name nothing can check never passes."""
        name = (name or "").strip()
        if not name:
            return "", ""
        from . import work as work_mod
        w = work_mod.current()
        if w is None:
            return "", (f"the project vault is unavailable — cannot check "
                        f"project {name!r}")
        slug = w.resolve_project(name)
        if slug is None:
            return "", f"no project called {name!r}"
        if slug == "":
            return "", f"more than one project matches {name!r} — which one?"
        refusal = w.project_execution_refusal(slug)
        if refusal:
            return "", refusal
        return slug, ""

    def queue_task(self, label: str, prompt: str, *, title: str,
                   executor: str = "assistant", priority: str = "normal",
                   source: str = "", due: str = "",
                   role: str = "", project: str = "",
                   task_line_id: str = "",
                   chain_depth: int = 0,
                   platform: str = "",
                   place_project: str = "", store: str = "",
                   repo: str = "", product: str = "") -> tuple[bool, str]:
        """`platform` (dualstack) is stamped as `platform_override` only —
        the same explicit `--engine`/`--platform` escape hatch `spawn` takes
        directly, held here until `run_queued` actually spawns, since a
        queued record has nothing to resolve it against yet.
        File a task WITHOUT spawning (work-queue): no pid,
        no worktree, no branch — queueing is free. The role is stored,
        not resolved; the tier resolves at spawn. `chain_depth` is a
        trigger-filed task's hop count (`vori/extensions/trigger_action.py`)
        — 0 for anything else.

        THE creation door (task-core-design.md §A). A project is not an
        optional label on a card: declaring one means declaring which of
        that project's open `tasks.md` lines this card IS, by `task_line_id`
        or by a title that resolves to exactly one of them — anything else
        is refused here, at creation, rather than discovered at finish when
        the tick finds no line (the diagnosis's `appsign` card). Filing with
        `project: ""` — the `me` reminder, most real work — stays exactly
        the one-argument path it was; "none" is a declared choice, not a
        field nobody thought about."""
        executor = (executor or role or "assistant").strip()
        resolved = None
        if executor != "me":
            team = _team_table()
            resolved = roles.get(executor, team)
            if resolved is None:
                paused = roles.disabled_agent(executor)
                if paused:
                    return False, (f"agent {paused!r} is turned off — enable "
                                   f"it in Extensions → Agents, or pick another")
                return False, (f"unknown executor: {executor!r} — not a "
                               f"role word or slug — 'me' or one of "
                               f"{', '.join(sorted(team))}")
        if priority not in ("low", "normal", "high"):
            return False, f"priority must be low, normal or high, not {priority!r}"
        project, task_line_id, why = self._resolve_project_task(
            project, task_line_id, title)
        if why:
            return False, why
        # `spawn`'s placement-only project, validated now so a bad name is
        # refused at filing, and stored as an input for `run_queued`
        place_project, why = self._resolve_place_project(place_project)
        if why:
            return False, why
        # `--store`/`--repo`/`--product` are stored as asked; the resolver
        # runs at `run_queued`, against the links as they are then
        # (workspace-boundaries §2.5). Only the shape is checked now.
        store = (store or "").strip().lower()
        if store and store not in ("repo", "desk"):
            return False, f"--store must be repo or desk, not {store!r}"
        # R7 (unified-state §8): a queued record gets the same stream a
        # spawned one would. `spawn` has resolved this since session
        # continuity §C (:1731-1735) and `queue_task` never did, so filing a
        # task and running it wrote two different answers for the same fact.
        #
        # This is `spawn`'s default branch, lifted verbatim so the two doors
        # cannot drift — deliberately NOT its explicit-`--stream` branch
        # (:1721-1730): `queue_task` has no `--stream` argument, and adding
        # one is a new door, which this change is not. Filing takes the
        # active stream; `run_queued` re-resolves at spawn and overwrites
        # both fields, so a stream that changes between filing and running
        # is already handled by the code that runs it.
        #
        # `stream_source="default"` is provenance, not a guess: it says the
        # stream was inherited rather than asked for. `~/.vori/vault/streams/`
        # does not exist on this machine, so `active_stream()` returns "" and
        # every queued record still gets `stream: ""` — the observable change
        # here is the one honest word, and the unit test with a faked
        # `work.current()` is the only proof available (design §8).
        from . import work as work_mod
        _w = work_mod.current()
        stream_slug = _w.active_stream() if _w is not None else ""
        with self._lock:
            label = self.store.unique_label(label)
            rec = tasks.TaskRecord(
                label=label, title=(title or "").strip(), prompt=prompt,
                status=tasks.QUEUED, executor=executor, priority=priority,
                queued_at=time.time(), source=source, due=due,
                role="" if executor == "me" else executor,
                agent=resolved.slug if resolved else "",
                task_line_id=task_line_id,
                stream=stream_slug, stream_source="default",
                chain_depth=chain_depth,
                platform_override=(platform or "").strip().lower(),
                place_project=place_project, place_store=store,
                place_repo=(repo or "").strip(),
                place_product=(product or "").strip())
            self.store.save(rec, reason="queued")
        return True, label

    def file_task(self, label: str, prompt: str, *, title: str,
                  executor: str = "assistant", priority: str = "normal",
                  source: str = "", due: str = "",
                  role: str = "", project: str = "",
                  task_line_id: str = "",
                  chain_depth: int = 0,
                  platform: str = "", store: str = "", repo: str = "",
                  product: str = "") -> tuple[bool, str, bool]:
        """The board's and taskctl's front door: queue, then apply the
        one rule that makes priority behaviour rather than sort — a HIGH
        agent task spawns on creation, no play needed (10j annotation;
        nothing running is paused or displaced for it). Returns
        (ok, label-or-error, spawned). `me` tasks never spawn; for them
        HIGH only sorts.

        The project/line rule lives in `queue_task` and is reached through
        it, never re-implemented here: two doors, one validator."""
        ok, detail = self.queue_task(
            label, prompt, title=title, executor=executor,
            priority=priority, source=source, due=due, role=role,
            project=project, task_line_id=task_line_id,
            chain_depth=chain_depth, platform=platform,
            store=store, repo=repo, product=product)
        if not ok:
            return False, detail, False
        ex = (executor or role or "assistant").strip()
        if priority != "high" or ex == "me":
            return True, detail, False
        ran, why = self.run_queued(detail)
        # a refused spawn (the cap, a bad CLI) leaves the record QUEUED
        # with its ▶ live — the queue never lies about a process
        return True, detail, ran

    def mark_seen(self, label: str) -> tuple[bool, str]:
        """Finished ≠ acknowledged: a user action (opening the detail,
        retiring the finished notification) is the only writer. Idempotent;
        never touches an open task."""
        rec = self.store.load(label)
        if rec is None:
            return False, f"no task {label!r}"
        if rec.status not in tasks.CLOSED_STATES:
            return False, f"{label} is {rec.status} — nothing to see yet"
        if rec.seen_at:
            return True, "already seen"
        rec.seen_at = time.time()
        self.store.save(rec)
        return True, "seen"

    def run_queued(self, label: str, model: str = "") -> tuple[bool, str]:
        """Spawn-from-queue: reuse the spawn path with the stored payload,
        queued → spawned. The one door a ▶ ever opens."""
        rec = self.store.load(label)
        if rec is None:
            return False, f"no task {label!r}"
        if rec.status != tasks.QUEUED:
            return False, f"{label} is {rec.status}, not queued"
        if rec.executor == "me":
            return False, (f"{label} is yours — it closes with done, it "
                           "never spawns")
        return self.spawn(rec.label, self._brief_with_notes(rec), model=model,
                          narrate=rec.narrate, role=rec.role or rec.executor,
                          title=rec.title, existing=rec)

    def _brief_with_notes(self, rec: tasks.TaskRecord) -> str:
        """The brief handed to the agent: the stored prompt, then every
        comment filed while it waited, under "Notes" (tasks-board Q3).
        Comments on running work stay notes — only a spawn reads them."""
        notes = self.store.comments(rec.label)
        if not notes:
            return rec.prompt
        lines = "\n".join(f"- {c.get('text', '')}" for c in notes
                          if c.get("text"))
        return f"{rec.prompt}\n\nNotes\n{lines}" if lines else rec.prompt

    def add_comment(self, label: str, text: str,
                    by: str = "user") -> tuple[bool, str, dict | None]:
        """File a comment on a task, in any state while its record is live."""
        ok, why, row = self.store.add_comment(label, text, by)
        if ok:
            # a live worker holds its own copy of the record; keep its
            # count in step so its next save does not undo the number
            w = self.workers.get(label)
            if w is not None:
                w.rec.comment_count = self.store.load(label).comment_count
        return ok, why, row

    def set_category(self, label: str, category: str) -> tuple[bool, str]:
        """A person's tag, any state while the record is live."""
        ok, why = self.store.set_category(label, category)
        if ok:
            w = self.workers.get(label)
            if w is not None:
                fresh = self.store.load(label)
                w.rec.category = fresh.category
                w.rec.category_by = fresh.category_by
                w.rec.category_checked_at = fresh.category_checked_at
        return ok, why

    def mark_done(self, label: str) -> tuple[bool, str]:
        """The one user-set status: queued + executor me → done."""
        rec = self.store.load(label)
        if rec is None:
            return False, f"no task {label!r}"
        if rec.status != tasks.QUEUED or rec.executor != "me":
            return False, ("done is for your own queued reminders — "
                           f"{label} is {rec.status}"
                           + ("" if rec.executor == "me"
                              else f" with executor {rec.executor or 'unset'}"))
        rec.status = tasks.DONE
        # This is the only door a ticked reminder ever goes through — it
        # never spawns a worker, so `done_event` (janitor.py:420, reap-only:
        # git-merge verification, worktree cleanup) does not apply. But a
        # terminal record with no `done_at` is invisible to anything sorted
        # or windowed on it — History's 24h window most of all — so it gets
        # the same timestamp `done_event` sets at the end of its own body.
        rec.done_at = time.time()
        self.store.save(rec, reason="checked off by the user")
        return True, f"done: {rec.title or label}"

    def cancel_queued(self, label: str) -> tuple[bool, str]:
        """`cancel` for a task that never ran. Before this a
        queued task could be filed but never removed: cancel only knew the
        pool's live workers and answered "no such task" for a record that
        demonstrably existed, and done refused anything but a `me`
        reminder. The verb stays cancel — it is what a person reaches for —
        and this is its second half, for records with no process.

        The record is marked cancelled and ARCHIVED, never deleted, the
        same drawer finished runs go to, so a slip is recoverable from
        ~/.vori/tasks/archive. Only QUEUED is touched: a live task is the
        worker's cancel (halt, harvest), and this method refuses it so the
        two can never be confused."""
        rec = self.store.load(label)
        if rec is None:
            return False, f"no task {label!r}"
        died = False
        if rec.status in tasks.LIVE_STATES:
            # A record that claims a process. Ask the kernel; a live one is
            # never touched from here — only the worker's own cancel halts it.
            if not self._reconcile(rec):
                return False, (f"{label} is {rec.status} and its process is "
                               "alive — cancel stops it through its worker")
            rec = self.store.load(label) or rec
            died = True
        elif rec.status == tasks.ORPHANED:
            died = True
        elif rec.status != tasks.QUEUED:
            return False, f"{label} is {rec.status}, not queued"
        with self._lock:
            if label in self.workers:      # spawning right now: not ours
                return False, f"{label} is spawning, not queued"
            rec.status = tasks.CANCELLED
            rec.summary = ("cancelled — it had already died; its branch is "
                           "untouched" if died else
                           "cancelled — removed from the queue before it ran")
            self.store.save(rec, reason=("cancelled after it died" if died
                                         else "removed from the queue"))
            # archive fires on_record_removed: the live slice drops it,
            # the Archived tab keeps it
            self.store.archive(label)
        if died:
            return True, f"cancelled {label} (it had died; branch untouched)"
        return True, f"removed {label} from the queue (archived)"

    def reorder_queued(self, label: str, sort_key: float) -> tuple[bool, str]:
        """Persist the user's explicit order within a priority band."""
        rec = self.store.load(label)
        if rec is None or rec.status != tasks.QUEUED:
            return False, f"no queued task {label!r}"
        rec.sort_key = float(sort_key)
        self.store.save(rec, reason="reordered")
        return True, "reordered"

    def edit_queued(self, label: str, *, title: str | None = None,
                    prompt: str | None = None, role: str | None = None,
                    priority: str | None = None,
                    project: str | None = None,
                    task_line_id: str | None = None,
                    due: str | None = None) -> tuple[bool, str]:
        """Amend a queued task's own brief in place.

        Before this, a wrong title, a stale prompt or the wrong role meant
        cancelling and re-filing under a new label — a board with forty
        queued tasks and no way to correct one, only replace it. `None` on
        a field means "leave it"; every field actually given is validated
        the same way `queue_task` validates it at creation.

        QUEUED only, and it says why rather than guessing at the caller's
        intent: a live task's record belongs to its worker (amending
        underneath it while a process is writing to it is the exact "ok"
        that lies `send` refuses on a closed task, aimed the other way),
        and a finished one is history, not a draft — `delete_task` is the
        verb for a record whose story is already over.
        """
        rec = self.store.load(label)
        if rec is None:
            return False, f"no task {label!r}"
        if rec.status != tasks.QUEUED:
            if rec.status in tasks.LIVE_STATES:
                return False, (f"{label} is {rec.status} — its record "
                               "belongs to the worker; cancel it first, "
                               "then file a new one")
            return False, (f"{label} is {rec.status} — edit only reaches "
                           "a brief before it runs; the record is closed")
        resolved = None
        if role is not None:
            role = role.strip()
            if role and role != "me":
                team = _team_table()
                resolved = roles.get(role, team)
                if resolved is None:
                    return False, (f"unknown role: {role!r} — not a role "
                                   f"word or slug — 'me' or one of "
                                   f"{', '.join(sorted(team))}")
        if priority is not None and priority not in ("low", "normal", "high"):
            return False, (f"priority must be low, normal or high, not "
                           f"{priority!r}")
        # Requirement A has to hold at EVERY door, not just at creation:
        # filing loose and then editing a project in would otherwise mint
        # exactly the unbound card `queue_task` now refuses. Same
        # validator, reached the same way.
        bound = task_line_id
        if project is not None:
            project = project.strip()
            if project:
                from . import work as work_mod
                w = work_mod.current()
                if w is not None:
                    slug = w.resolve_project(project)
                    if slug is None:
                        return False, f"no project called {project!r}"
                    if slug == "":
                        return False, (f"more than one project matches "
                                       f"{project!r} — which one?")
                    project = slug
                    # Re-bind when the project moves, when an explicit id
                    # is given, or when the record never had one. A record
                    # staying on its own project with its own id is left
                    # alone: an id is minted once and never re-minted.
                    if (bound or project != w.project_of_line(rec.task_line_id)
                            or not rec.task_line_id):
                        want = title if title is not None else rec.title
                        bound, why = w.bind_task_line(
                            project, task_line_id=bound or "",
                            title=want or "")
                        if not bound:
                            return False, why
                    else:
                        bound = rec.task_line_id
            else:
                # "no project" is a declared choice here too, and a line id
                # cannot outlive the project whose file it lives in.
                bound = ""
        elif bound:
            return False, ("a task line id belongs to a project — say "
                           "which project too")
        with self._lock:
            if label in self.workers:
                return False, f"{label} is spawning right now, not queued"
            if title is not None:
                rec.title = title.strip()
            if prompt is not None:
                rec.prompt = prompt
            if role is not None and role:
                rec.executor = role
                rec.role = "" if role == "me" else role
                rec.agent = resolved.slug if resolved else ""
            if priority is not None:
                rec.priority = priority
            if project is not None:
                rec.task_line_id = bound or ""
            elif bound:
                rec.task_line_id = bound
            if due is not None:
                # display-only, exactly as `file_task` treats it — no
                # scheduler reads this, so any string the date input
                # produces is stored verbatim and "" clears it.
                rec.due = due.strip()
            self.store.save(rec, reason="edited")
        return True, f"edited {label}"

    def delete_task(self, label: str) -> tuple[bool, str]:
        """Remove a task's record from the board. Board bookkeeping only —
        never a branch, never a worktree, even for a task that already ran
        and committed: that work lives in git, independent of this
        registry, exactly the assumption `cancel_queued`'s archive already
        makes. This is the one door that truly deletes the JSON record
        rather than archiving it, because a registry that can file a task
        but never discard a dead one is what let forty queued records pile
        up with no way to clear the stale ones.

        Refuses a task with a live process — spawned, running or
        blocked — loudly: deleting the record out from under a worker
        would leave it running with nothing on the board watching it, the
        same shape as the false-finish bug this registry exists to stop
        repeating. `cancel` it first, then delete.
        """
        rec = self.store.load(label)
        if rec is None:
            return False, f"no task {label!r}"
        with self._lock:
            if label in self.workers and self.workers[label].alive:
                return False, f"{label} is running — cancel it first, then delete"
            if rec.status in tasks.LIVE_STATES:
                return False, f"{label} is {rec.status} — cancel it first, then delete"
            self.store.remove(label)
        return True, f"deleted {label}"

    def _make_worktree(self, label: str,
                       where: "placement.Placement") -> tuple[str, str, str]:
        """A private copy of the repo ON ITS OWN BRANCH, so parallel workers
        cannot collide and finished work has somewhere to be.
        The worktree is the universal pattern across every parallel-agent tool
        surveyed; the branch is the half that was missing previously,
        when a task finished onto a detached HEAD and its whole output was
        recoverable only by luck. One integration branch, short-lived task
        branches off it, merged back deliberately — the branch is cut here so
        that no code path can produce a task without one.

        Cut from `where.repo` — the resolver's answer, never the launch
        folder (workspace-boundaries §2.7). A desk lane always gets a
        worktree (the desk is vori's own repo, never a plain folder), with
        its scope folder made so the CLI has somewhere to stand; the
        `WORKER_WORKTREES` kill-switch only applies to an explicitly named
        user repo, a developer's debug path. Returns (worktree_path, branch,
        why): `why` is the reason no worktree could be cut, and the caller
        refuses on it rather than running somewhere else.
        """
        from . import branches, desk, placement

        if where.store == placement.DESK:
            try:
                desk.ensure()
            except desk.DeskUnavailable as e:
                return "", "", f"the desk is unavailable: {e}"
        elif not CFG.WORKER_WORKTREES and where.source == "explicit":
            return "", "", ""
        if not where.repo:
            return "", "", "no repository to cut a worktree from"
        path = os.path.join(WORKTREE_ROOT, tasks._slug(label))
        try:
            os.makedirs(WORKTREE_ROOT, exist_ok=True)
            worktree, branch, why = branches.cut_worktree(where.repo, path, label)
        except Exception as e:
            return "", "", f"could not cut a worktree from {where.repo}: {e}"
        if why:
            return "", "", f"could not cut a worktree from {where.repo}: {why}"
        if where.workdir_rel:
            os.makedirs(os.path.join(worktree, where.workdir_rel), exist_ok=True)
        return worktree, branch, ""

    def resume(self, label: str, note: str | None = None,
               reopen_only: bool = False) -> tuple[bool, str]:
        """Pick a task from a previous session back up, by remembered id.
        The registry outlives the session precisely so this verb can exist:
        the record carries the CLI session id, and `--resume` returns the
        same conversation with its full context.

        `note` replaces the default first turn (the boot-time resume tells the
        lane it was interrupted). `reopen_only` opens the channel and sends
        nothing, for a lane that was waiting on an answer.
        """
        with self._lock:
            if label in self.workers and self.workers[label].alive:
                return False, "that task is already running"
            rec = self.store.load(label)
            if rec is not None and not rec.session_id:
                if rec.status in tasks.LIVE_STATES:
                    self._reconcile(rec)
                if rec.status == tasks.ORPHANED and rec.prompt:
                    # no conversation to return to: carry on from the branch
                    return self.resume_from_branch(label)
            if rec is None or not rec.session_id:
                return False, "no resumable record for that label"
            live = [w for w in self.workers.values()
                    if w.rec.status in tasks.LIVE_STATES and w.alive
                    and w.rec.kind != IDE_KIND]
            if len(live) >= CFG.WORKER_CAP:
                return False, f"the cap is {CFG.WORKER_CAP}; free a slot first"
            try:
                worker = (IdeWorker if rec.kind == IDE_KIND
                          else Worker)(rec, self.store, self.on_event)
            except Exception as e:
                tasks.note(f"refused to resume worker '{label}': {e}")
                rec.status = tasks.BLOCKED
                rec.question = _no_such_role(rec.role, _team_table())
                self.store.save(rec, reason="agent no longer resolves")
                return False, f"could not resume: {e}"
            worker.on_tail_line = self._state_tail_publisher(label)
            if isinstance(worker, IdeWorker):
                worker.on_change = self._ide_publish
            self.workers[label] = worker
        try:
            if reopen_only:
                worker.bridge.start()
                self.store.save(rec, reason="channel reopened; still "
                                            "waiting on an answer")
            else:
                worker.start(note or "Continue the task. Pick up exactly "
                                     "where the transcript leaves off.")
        except Exception as e:
            return False, f"could not resume: {e}"
        tasks.note(f"resumed worker '{label}'")
        return True, label

    def reopen(self, label: str, text: str) -> tuple[bool, str]:
        """Lane reuse (vori/lane_reuse.py): a follow-up to a lane that ended
        inside its resumable window relaunches the SAME engine session in the
        SAME worktree on the SAME branch, with `text` as the new turn.

        Order is the point. Every refusal is decided before anything is
        touched; the base sync is the one step that changes the tree, and a
        failed sync leaves it as it was (`sync_with_base` aborts its own
        rebase). Only then is the record reset and `resume` — the same door
        boot-resume uses, cap and role check included — run. A resume that
        still fails puts the record back exactly as it was."""
        import copy
        from . import lane_reuse

        with self._lock:
            w = self.workers.get(label)
            if w is not None and w.alive:
                return False, "that task is already running"
            rec = self.store.load(label)
            why = lane_reuse.refusal(rec)
            if why:
                return False, why
            before = copy.deepcopy(rec)
            ok, note = lane_reuse.sync_with_base(rec)
            if not ok:
                tasks.note(f"lane reuse refused for '{label}': {note}")
                return False, note
            # The previous story's ending is over: its handover, its attention
            # close and its delivery verdict all describe a branch that is
            # about to move. The finish path writes them afresh.
            rec.closed_at, rec.closed_note = 0.0, ""
            rec.seen_at = rec.reported_at = 0.0
            rec.result = rec.summary = rec.follow_up = ""
            rec.delivery = rec.delivery_note = rec.delivery_branch = ""
            rec.delivery_at = 0.0
            rec.interrupted_by, rec.interrupted_at = "", 0.0
            rec.resumed_count += 1
            rec.resumed_at = time.time()
            self.store.save(rec, reason="reopened by a follow-up (lane reuse)")
        ok, detail = self.resume(label, note=lane_reuse.first_turn(text, note))
        if not ok:
            # The tree may have been synced onto the base already; that move
            # is not undone (it would take a reset), so the record keeps the
            # base it now really sits on.
            before.base_commit = rec.base_commit
            self.store.save(before, reason=f"lane reuse failed: {detail}")
            return False, detail
        worker = self.workers.get(label)
        if worker is not None:
            worker._echo_sent(text)
        tasks.note(f"reopened finished lane '{label}' for a follow-up"
                   + (f" — {note}" if note else ""))
        return True, "resumed" + (f" — {note}" if note else "")

    def resume_from_branch(self, label: str) -> tuple[bool, str]:
        """One-step resume for a lane that died: the same brief respawned
        under a new label, told it is picking up from the dead lane's branch.

        The old branch and worktree are never touched, only named in the
        note; the old record is archived once the new lane is running. A lane
        that is still alive is refused.
        """
        rec = self.store.load(label)
        if rec is None:
            return False, f"no task {label!r}"
        if rec.status in tasks.LIVE_STATES:
            if not self._reconcile(rec):
                return False, f"{label} is still running"
            rec = self.store.load(label) or rec
        if rec.status != tasks.ORPHANED:
            return False, f"{label} is {rec.status} — only a lane that died resumes"
        if not rec.prompt:
            return False, f"{label} kept no brief to respawn"
        where = (f"branch `{rec.branch}`" if rec.branch else "its worktree")
        if rec.worktree_path:
            where += f" (worktree {rec.worktree_path})"
        note = (f"You are RESUMING a task, not starting it: the previous lane "
                f"'{label}' died when Ginu stopped unexpectedly. Its work so "
                f"far is on {where}. Look at what is there first "
                f"(git log, git diff against its base), build on it, and do "
                f"not redo finished work. Then continue the brief below.\n\n")
        ok, new = self.spawn(f"{label}-resumed", note + rec.prompt,
                             narrate=rec.narrate, role=rec.role or rec.executor,
                             title=rec.title)
        if not ok:
            return False, new
        rec = self.store.load(label) or rec
        rec.summary = f"stopped when Ginu crashed — resumed as {new}"
        self.store.save(rec, reason=f"resumed from its branch as {new}")
        self.store.archive(label)
        return True, new

    # -- an engine's login expired (vori/loginwatch.py) ----------------------

    def _hold_for_login(self, platform: str, label: str, prompt: str, *,
                        existing, role: str, title: str, source: str,
                        task_line_id: str, platform_override: str,
                        narrate: bool, place: tuple) -> tuple[bool, str] | None:
        """None when the engine is not held (spawn carries on). Otherwise the
        spawn is NOT started: a queued record stays queued and a new request is
        filed as one, both tagged `login_hold`, and the caller gets a plain
        refusal that says so. Nothing running is touched."""
        from . import loginwatch
        watch = loginwatch.current()
        if watch is None or not watch.held(platform):
            return None
        msg = loginwatch.message(platform)
        try:
            if existing is not None:
                existing.login_hold = platform
                self.store.save(existing, reason=f"held: {platform} login lost")
                label = existing.label
            else:
                place_project, store, repo, product = place
                ok, filed = self.queue_task(
                    label, prompt, title=title or label, role=role,
                    source=source, task_line_id=task_line_id,
                    platform=platform_override, place_project=place_project,
                    store=store, repo=repo, product=product)
                if not ok:
                    return False, f"{msg} ({filed})"
                label = filed
                rec = self.store.load(label)
                if rec is not None:
                    rec.login_hold = platform
                    rec.narrate = narrate
                    self.store.save(rec, reason=f"held: {platform} login lost")
            watch.hold_spawn(platform, label)
        except Exception as e:      # noqa: BLE001 — never turn a hold into a crash
            return False, f"{msg} (could not queue '{label}': {e})"
        tasks.note(f"spawn of '{label}' held: {platform} login lost")
        return False, f"held in the queue — {msg}"

    def retry_login(self, platform: str = "claude", *,
                    probe: bool = True) -> dict:
        """The user is logged back in: start what was held and what died on the
        login. A probe that says DEFINITELY logged out refuses (the hold stays);
        one that cannot tell lets the retry go, because the person said so.

        Returns {ok, started: [labels], failed: [(label, why)], message}.
        """
        from . import loginwatch
        watch = loginwatch.current()
        platform = (platform or "claude").lower()
        row = loginwatch.row_for(platform)
        if row is None:
            return {"ok": False, "error": f"no login handling for {platform!r}"}
        if watch is None or not watch.held(platform):
            return {"ok": True, "started": [], "failed": [],
                    "message": f"{row.label} isn't on hold — nothing to retry."}
        if probe and watch._probe(platform) is False:
            return {"ok": False, "error": f"{row.label} is still logged out — "
                                          f"{row.login_words}, then say retry."}
        held, failed_labels = watch.release(platform)
        started, failed = [], []
        for label in held:
            rec = self.store.load(label)
            if rec is None or rec.status != tasks.QUEUED:
                continue
            rec.login_hold = ""
            self.store.save(rec, reason=f"{platform} login back; starting")
            ok, why = self.run_queued(label)
            (started if ok else failed).append(label if ok else (label, why))
        for label in failed_labels:
            ok, why = self._rerun_login_failed(label)
            (started if ok else failed).append(why if ok else (label, why))
        parts = []
        if started:
            parts.append(f"started {len(started)} task{'s' if len(started) != 1 else ''}")
        if failed:
            parts.append(f"{len(failed)} could not start")
        return {"ok": True, "started": started, "failed": failed,
                "message": f"{row.label} is back — " + (", ".join(parts) or "nothing was waiting") + "."}

    def _rerun_login_failed(self, label: str) -> tuple[bool, str]:
        """A lane that died on the login never ran: start its brief again under
        `<label>-retry` and archive the dead record, as `resume_from_branch`
        does for a crash. Returns (ok, new label or why not)."""
        rec = self.store.load(label)
        if rec is None or rec.status != tasks.FAILED or not rec.login_hold:
            return False, "no longer a login failure"
        if not rec.prompt:
            return False, "kept no brief to start again"
        ok, new = self.spawn(f"{label}-retry", rec.prompt, narrate=rec.narrate,
                             role=rec.role or rec.executor, title=rec.title,
                             source=rec.source, task_line_id=rec.task_line_id,
                             platform=rec.platform_override,
                             place_project=rec.place_project, store=rec.place_store,
                             repo=rec.place_repo, product=rec.place_product)
        if not ok:
            return False, new
        rec = self.store.load(label) or rec
        rec.login_hold = ""
        rec.summary = f"stopped on the engine login — started again as {new}"
        self.store.save(rec, reason=f"login failure restarted as {new}")
        self.store.archive(label)
        return True, new

    # -- waiting out a usage limit (vori/limitwatch.py) ---------------------

    def resume_after_limit(self, platform: str,
                           labels: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
        """The engine's limit has cleared: resume every lane that parked on
        it, on the same conversation, worktree and branch. Returns
        (resumed labels, [(label, why not)]). A lane that is no longer
        paused (cancelled, resumed by hand meanwhile) is skipped silently."""
        resumed, failed = [], []
        for label in labels:
            rec = self.store.load(label)
            if rec is None or rec.status != tasks.PARKED or not rec.paused_reason:
                continue
            rec.paused_reason, rec.resume_at = "", 0.0
            self.store.save(rec, reason="usage limit cleared; resuming")
            ok, why = self.resume(
                label, note=("The engine's usage limit has reset. Continue the "
                             "task exactly where you left off; do not redo "
                             "finished work."))
            if ok:
                resumed.append(label)
                continue
            failed.append((label, why))
            rec = self.store.load(label) or rec
            if rec.status == tasks.PARKED:
                rec.status = tasks.FAILED
                rec.result = rec.result or f"could not resume after the usage limit: {why}"
                self.store.save(rec, reason=f"resume after usage limit failed: {why}")
        return resumed, failed

    def refresh_pause(self, platform: str, pause) -> None:
        """The watcher moved its wake time: the cards follow."""
        for label in list(pause.labels):
            rec = self.store.load(label)
            if (rec is not None and rec.status == tasks.PARKED
                    and rec.paused_reason and rec.resume_at != pause.wake_at):
                rec.resume_at = pause.wake_at
                self.store.save(rec, reason="usage-limit wake time moved", touch=False)

    def adopt_paused(self, watcher) -> int:
        """Boot safety net: a lane parked on a limit whose pending wake is not
        in the watcher's file (deleted, or written by an older build) would
        sit parked forever. Hand it to the probe path."""
        n = 0
        for rec in self.store.all():
            if rec.status != tasks.PARKED or not rec.paused_reason:
                continue
            platform = rec.platform or "claude"
            pause = watcher.summary(platform)
            if pause is None or rec.label not in pause.labels:
                watcher.note_hit(platform, "", label=rec.label)
                n += 1
        return n

    # -- coming back from a quit, a kill or a reboot (resume design §10) ------

    def stamp_interrupted(self, by: str = "shutdown") -> list[str]:
        """Mark every lane that has a process as interrupted by `by`.

        Called before `stop_all()`. The status stays open — the "no verdict at
        teardown" rule in `stop_all` — the stamp is only the cause, so the
        next boot does not have to guess. Returns the labels stamped.
        """
        now = time.time()
        stamped = []
        for rec in self.store.live_tasks():
            rec.interrupted_by = by
            rec.interrupted_at = now
            # touch=False: `updated_at` is the last time the lane DID
            # something, which is what orders the resume when the cap bites.
            self.store.save(rec, reason=f"interrupted: {by}", touch=False)
            stamped.append(rec.label)
        return stamped

    def resume_interrupted(self, records: list[tasks.TaskRecord]) -> dict:
        """Pick the lanes the last vori left mid-task back up, unasked.
        `records` is what `reconcile()` returned: only records that were live
        at THIS boot, so a lane orphaned by an earlier boot and never
        resumed is not retried forever. Each one that is now ORPHANED with a
        session id is relaunched through `resume()` with an interruption note,
        most recently updated first, up to `WORKER_CAP` (`resume()` enforces
        it and its refusal is reported, not swallowed). `CANCELLED` is a
        closed state `reconcile` never touches, so a lane the user stopped is never
        in `records` as ORPHANED and needs no rule of its own.

        Returns `{"resumed": [(label, cause)], "waiting": [(label, cause)],
        "failed": [(label, why, cause)]}`.
        """
        from . import wakeup

        out: dict = {"resumed": [], "waiting": [], "failed": []}
        cands = [r for r in records if r.status == tasks.ORPHANED
                 and r.interrupted_by]
        cands.sort(key=lambda r: self.__dict__.get("_last_heard", {}).get(
                       r.label, r.updated_at),
                   reverse=True)
        if not cands:
            return out
        # The harvest commits whatever the dead process left in the tree. It
        # must be finished before the lane touches that tree, and the note
        # quotes what it committed.
        t = getattr(self, "_harvest_thread", None)
        if t is not None:
            t.join(timeout=120)
        if not CFG.RESUME_INTERRUPTED_LANES:
            for r in cands:
                out["failed"].append((r.label, "auto-resume is off",
                                      r.interrupted_by))
            return out
        for rec in cands:
            cause = rec.interrupted_by
            if not rec.session_id:
                out["failed"].append((rec.label, "no session id was recorded "
                                                 "before it died", cause))
                continue
            rec = self.store.load(rec.label) or rec
            ago = time.time() - (rec.interrupted_at or rec.updated_at)
            on_words = bool(rec.blocked_since and rec.question
                            and not rec.question.startswith("permission to "))
            permission = (rec.question[len("permission to "):]
                          if rec.blocked_since
                          and rec.question.startswith("permission to ")
                          else "")
            note = wakeup.interrupted_resume_note(
                cause, ago, rec.harvest_note, permission=permission)
            rec.interrupted_by, rec.interrupted_at = "", 0.0
            if on_words:
                rec.status = tasks.BLOCKED
            elif permission:
                rec.blocked_since, rec.question = 0.0, ""
            self.store.save(rec, reason=f"resuming after {cause}")
            ok, why = self.resume(rec.label, note=note, reopen_only=on_words)
            if ok:
                out["waiting" if on_words else "resumed"].append(
                    (rec.label, cause))
                continue
            # Put the stamp back: the record is still ORPHANED and still says
            # why, which is what the manual verb and the board will want.
            rec = self.store.load(rec.label) or rec
            rec.interrupted_by, rec.interrupted_at = cause, time.time() - ago
            self.store.save(rec, reason=f"resume after {cause} failed: {why}")
            out["failed"].append((rec.label, why, cause))
        return out

    # -- coming back from a machine sleep (wakeup.py) -------------------------

    def resume_after_sleep(self, slept: float) -> dict:
        """Every open task, picked back up without anyone being asked.
        The welcome-back briefing at cold start is right to wait for "resume"
        — that session is over and the user may not want it back. This is not that.
        The user was mid-conversation, they closed the lid, and they consented to this
        work when they started it; a prompt sitting there on the user's return is the
        exact failure this exists to prevent. Resume, then report.

        Three states, three different right answers:

        - **running / spawned** — the case that matters. Killed and relaunched
          on the same CLI session, and told IN WORDS that it was interrupted
          and must reconcile its worktree before touching anything
          (`wakeup.sleep_resume_note`). Not silent, because a silent resume is
          the one that re-applies an edit it already made.
        - **blocked on a question** — it asked something and is waiting on a
          person. Relaunched so the channel is live again and an answer can
          actually reach it, but sent NOTHING: pushing "continue" past its own
          question would answer it with noise. It idles, still blocked.
        - **blocked on a permission** — the parked `can_use_tool` was an open
          control request on a connection that no longer exists. It cannot be
          answered, by anyone, ever. So that one IS resumed actively, and told
          the request died unanswered so it can ask again properly.

        Returns facts, not prose — the session decides what is worth saying.
        `{"resumed": [...], "waiting": [...], "failed": [(label, why), ...]}`.
        """
        from . import wakeup

        resumed: list[str] = []
        waiting: list[str] = []
        failed: list[tuple[str, str]] = []

        with self._lock:
            live = list(self.workers.items())
        # The registry is the source of truth, not the in-memory dict: a task
        # this session spawned is in both, but one adopted from an earlier
        # session is only on disk, and it slept just the same.
        # LIVE_STATES on both halves: only a record with a process can have
        # been interrupted by the sleep. A queued record has no session to
        # resume, and falling into the loop below would take the
        # `not rec.session_id` branch and write FAILED over the whole queue.
        seen = {label for label, _ in live}
        records = [w.rec for _, w in live if w.rec.status in tasks.LIVE_STATES]
        records += [r for r in self.store.live_tasks() if r.label not in seen]

        for rec in records:
            old = self.workers.get(rec.label)
            parked = (old.gate.pending if old is not None
                      and old.gate is not None else None)
            # Kill first, always. The old process outlived the sleep but its
            # connection did not, and keeping it means the next turn hangs
            # rather than fails — the failure mode with no error message.
            if old is not None:
                # retire(), not stop(): its waiter thread is about to see a
                # dead process, and the record it would write a verdict on is
                # the same object the rebuilt worker is about to use.
                old.retire()
            if not rec.session_id:
                # Spawned moments before the lid closed: the init event never
                # arrived, so there is no conversation to resume. Named, not
                # quietly dropped — that is the whole rule for this report.
                rec.status = tasks.FAILED
                rec.result = rec.result or ("no session id was recorded "
                                            "before the machine slept")
                _harvest(rec, "work in flight when the machine slept")
                self.store.save(rec, reason="unresumable after a machine sleep")
                failed.append((rec.label, "no session id was recorded before "
                                          "the machine slept"))
                continue

            blocked_on_words = (rec.status == tasks.BLOCKED and parked is None)
            try:
                worker = Worker(rec, self.store, self.on_event)
                worker.on_tail_line = self._state_tail_publisher(rec.label)
            except Exception as e:
                rec.status = tasks.BLOCKED
                rec.question = _no_such_role(rec.role, _team_table())
                self.store.save(rec, reason="agent no longer resolves")
                failed.append((rec.label, f"could not rebuild it: {e}"))
                continue
            with self._lock:
                self.workers[rec.label] = worker
            try:
                if blocked_on_words:
                    # Live channel, no new turn. `start()` would send one.
                    worker.bridge.start()
                    self.store.save(rec, reason="channel reopened after sleep; "
                                                "still waiting on an answer")
                    waiting.append(rec.label)
                    continue
                note = wakeup.sleep_resume_note(
                    slept,
                    permission=(parked.decision.obj if parked is not None
                                else ""),
                )
                if parked is not None:
                    rec.status = tasks.RUNNING
                    rec.blocked_since = 0.0
                    rec.question = ""
                worker.start(note)
            except Exception as e:
                # `start()` may have got as far as a live process before it
                # threw. Close through the worker, so a FAILED record cannot
                # be left owning one.
                worker._close(tasks.FAILED)
                rec.result = rec.result or f"could not resume after sleep: {e}"
                _harvest(rec, "work in flight when the machine slept")
                self.store.save(rec, reason=f"resume after sleep failed: {e}")
                failed.append((rec.label, str(e)))
                continue
            resumed.append(rec.label)

        for label in resumed:
            tasks.note(f"resumed worker '{label}' after the machine slept")
        for label, why in failed:
            tasks.note(f"could NOT resume worker '{label}' after sleep: {why}")
        return {"resumed": resumed, "waiting": waiting, "failed": failed}

    def get(self, label: str) -> Worker | None:
        with self._lock:
            w = self.workers.get(label)
            if w is None:
                w = self._restore_parked(label)
            return w

    def _restore_parked(self, label: str) -> Worker | None:
        """A parked tab has no worker after a restart (nothing respawns until
        a message arrives). Give the caller one, process-less, so
        `send_message` resumes it. Caller holds `self._lock`."""
        rec = self.store.load(label)
        if (rec is None or rec.kind != IDE_KIND
                or rec.status != tasks.PARKED):
            return None
        try:
            w = IdeWorker(rec, self.store, self.on_event)
            w.turn_context = self._ide_context
            w.on_voice_reply = self._ide_speak
        except Exception as e:
            tasks.note(f"could not restore parked chat '{label}': {e}")
            return None
        w.on_tail_line = self._state_tail_publisher(label)
        w.on_change = self._ide_publish
        self.workers[label] = w
        self._ensure_park_timer()
        return w

    def park_sweep(self) -> list[str]:
        """Park every tab whose clock has run out. Returns the labels."""
        with self._lock:
            tabs = [w for w in self.workers.values()
                    if isinstance(w, IdeWorker)]
        try:
            self.ide_presence_sweep()
        except Exception as e:
            ui.event("error", f"[workers] presence sweep failed: {e}", ui.DEBUG)
        parked = [w.rec.label for w in tabs if w.park_if_due()]
        ide_leases.sweep()      # files held past IDE_TOUCH_HOLD_S let go
        self.ide_drain()
        return parked

    def merge_refusal(self, command: str, cwd: str) -> tuple[bool, str]:
        """The main brain's `git merge` into a checkout a VS Code chat is
        working in (design §4.3): refused while that chat is mid-turn, or
        while the merge would change a file it holds. `/lease-check` asks
        this; it answers like the lease table does."""
        from . import checkout_guard
        held = ide_leases.visible()
        with self._lock:
            tabs = [{"label": w.rec.label, "title": w.rec.title,
                     "folder": w.rec.workdir,
                     "busy": w.rec.status in (tasks.SPAWNED, tasks.RUNNING,
                                              tasks.BLOCKED),
                     "paths": held.get(w.rec.label, [])}
                    for w in self.workers.values()
                    if isinstance(w, IdeWorker)
                    and w.rec.status not in tasks.CLOSED_STATES]
        why = checkout_guard.refusal(command, cwd, tabs)
        return (not why), why

    def subagent_check(self, lease: str, background: bool, model: str,
                       call_id: str, turn_id: str) -> tuple[bool, str]:
        """A tab's sub-agent call (design §13.3): allow and count it, or
        deny with the sentence the worker reads. `/subagent-check` asks. A
        refusal also writes one `sub-agent refused:` line in that tab."""
        from . import models
        with self._lock:
            tab = next((w for w in self.workers.values()
                        if isinstance(w, IdeWorker) and lease
                        and w.lease_id == lease
                        and w.rec.status not in tasks.CLOSED_STATES), None)
            if tab is None:
                return False, "Lanes don't spawn sub-agents."
            if turn_id and turn_id != tab._subagent_turn_id:
                tab.subagents.clear()           # a new turn: a clean slate
                tab._subagent_turn_n = 0
                tab._subagent_turn_id = turn_id
            platform = tab.rec.platform or None
            own = _model_rank(tab._bridge_model(platform), platform)
            asked = _model_rank(model, platform) if model.strip() else None
            running = sum(len(w.subagents) for w in self.workers.values()
                          if isinstance(w, IdeWorker))
            if background:
                why = ("Background sub-agents aren't available in a VS Code "
                       "chat. Run it in the foreground, or spawn a Ginu lane "
                       "with `taskctl spawn`.")
            elif len(tab.subagents) >= CFG.IDE_SUBAGENT_CAP:
                why = (f"{CFG.IDE_SUBAGENT_CAP} sub-agents are already "
                       f"running in this chat. Wait for one to finish.")
            elif tab._subagent_turn_n >= CFG.IDE_SUBAGENT_TURN_MAX:
                why = (f"This turn has used its {CFG.IDE_SUBAGENT_TURN_MAX} "
                       f"sub-agents. Finish with what you have.")
            elif running >= CFG.IDE_SUBAGENT_MACHINE_CAP:
                why = ("Other chats are using the sub-agent slots. Wait, or "
                       "do it yourself.")
            elif model.strip() and model.strip().lower() != "inherit" and (
                    asked is None or (own is not None and asked > own)):
                # a name that can't be placed can't be shown not to be bigger
                why = "Sub-agents can't use a bigger model than this chat."
            else:
                tab.subagents[call_id or f"anon-{tab._subagent_turn_n}"] = \
                    clock.now()
                tab._subagent_turn_n += 1
                why = ""
        if why:
            tab.subagent_refused(why, call_id)
            return False, why
        tab._changed()
        return True, ""

    def _ensure_park_timer(self) -> None:
        if getattr(self, "_park_thread", None) is not None:
            return
        def loop():
            while not self._park_stop.wait(CFG.IDE_PARK_TICK_S):
                try:
                    self.park_sweep()
                    self.lane_fallback_sweep()
                except Exception as e:
                    ui.event("error", f"[workers] park sweep failed: {e}",
                             ui.DEBUG)
        self._park_stop = threading.Event()
        self._park_thread = threading.Thread(target=loop, daemon=True,
                                             name="ide-park")
        self._park_thread.start()

    def set_narrate(self, label: str, on: bool) -> tuple[bool, str]:
        """Flip talk-while-coding, both directions, honoured immediately.

        A flag flip on the record — it does not need to reach the worker
        process, because the flag is read at every flush. Turning it OFF
        also tells the session to drop this task's queued narration: a line
        delivered after silence was requested is the exact failure §7 names.
        Turning it ON mid-run works without the intent-note prompt addendum
        the spawn-time flag buys; the notes get richer on the next spawn.
        """
        with self._lock:
            w = self.workers.get(label)
            rec = w.rec if w else self.store.load(label)
        if rec is None:
            return False, "no such task"
        rec.narrate = on
        self.store.save(rec)
        if not on:
            self.on_event("narrate_off", rec, "")
        return True, f"narration {'on' if on else 'off'} for '{rec.label}'"

    # -- process reality vs what the registry claims --------------------------
    # A record is a claim; a pid is a fact. Everything below exists to keep
    # the two from drifting: one record in the diagnosis window sat `running`
    # on disk for 4.7 days after its process died with the session that
    # spawned it, invisible to every count because nothing ever asked the
    # kernel (cause 3).

    def _lookup(self, label: str) -> tasks.TaskRecord | None:
        return (self.workers[label].rec if label in self.workers
                else self.store.load(label))

    def _is_dead(self, rec: tasks.TaskRecord) -> bool:
        """The record claims a LIVE state, but the process behind it is
        gone. A worker this session spawned is asked directly (its own
        Popen); a record with no in-memory Worker — inherited from a session
        that is over — is judged on its recorded pid, and then on whether
        that pid still looks like OUR process rather than whoever the OS
        handed the number to next.

        LIVE_STATES, not OPEN_STATES: a QUEUED record is open but has no pid
        by design, `pid_alive(0)` is False, and this used to answer "dead"
        for every task in the queue (see `tasks.repair_queue_orphans`)."""
        if rec.status not in tasks.LIVE_STATES:
            return False
        if rec.question_options and tasks.no_process_evidence(rec):
            # blocked on "which repo?" before anything was spawned (C2)
            return False
        w = self.workers.get(rec.label)
        if w is not None:
            return not w.alive
        if not pid_alive(rec.pid):
            return True
        return _pid_is_stranger(rec.pid)

    def _reconcile(self, rec: tasks.TaskRecord, harvest: bool = True) -> bool:
        """Downgrade an open-but-dead record to ORPHANED, on disk, once, and
        get whatever it left loose onto a branch.

        Never touches worktree/summary/result — that partial state is the
        only trace of what a dead worker was doing, and is kept exactly as
        found. The harvest only ever ADDS: a branch and, if the tree is
        dirty, a commit. Returns whether the record was found dead.

        `harvest=False` is for the startup pass, which wants the verdicts
        immediately and the git calls on a thread; it takes on the harvest
        itself. Nothing else should pass it — an ORPHANED record that never
        got harvested is the original bug wearing a new state name.
        """
        if not self._is_dead(rec):
            return False
        if rec.kind == IDE_KIND:
            # A tab whose process is gone is parked, never orphaned: the
            # conversation is on disk under `session_id` and the next message
            # resumes it. Nothing to harvest — it never had a worktree.
            was_busy = rec.status in (tasks.SPAWNED, tasks.RUNNING, tasks.BLOCKED)
            rec.status = tasks.PARKED
            rec.pid = 0
            self.store.save(rec, reason="the process is gone; the tab is "
                                        "parked, not orphaned")
            if was_busy:
                self._ide_lost_turn(rec)
            return False
        if tasks.was_never_born(rec):
            # Belt and braces behind the LIVE_STATES fix, narrowed to the
            # exact shape `queue_task` writes (bare `no_process_evidence`
            # also matches a pre-pid-tracking RUNNING record — "ancient" in
            # scripts/test_worker_deaths.py, 79 of 96 real records the day
            # this reconciler was built — and refusing to orphan THOSE just
            # reintroduces the original never-corrected-RUNNING bug). A
            # record this predicate matches was never started, so there is
            # no death to observe — say so in the log rather than writing a
            # second wrong verdict over the first.
            tasks.note(f"refusing to orphan '{rec.label}': it is "
                       f"{rec.status} but was never started (queued, no "
                       f"pid, no worktree) — there is no death to observe")
            return False
        rec.status = tasks.ORPHANED
        if not rec.summary:
            # a plain reason for the board; the branch is left as found
            rec.summary = DIED_REASON
        self.store.save(rec, reason=(
            f"process {rec.pid or '(never recorded)'} is gone and nothing "
            f"ever transitioned this record"))
        if harvest:
            self._harvest_orphan(rec)
        return True

    def _harvest_orphan(self, rec: tasks.TaskRecord) -> None:
        """An orphan is the case `vori.branches` exists for.
        Every other terminal transition is watched by someone: a worker that
        finishes, errors or is cancelled has a session standing over it that
        will at least be told where its work went. An orphan has nobody —
        the session that spawned it is gone, its record was the only trace,
        and its worktree is precisely the one nobody would ever open again.
        That is the shape exactly.

        Safe to commit under, and for the reason the old sweep gave: the
        process is provably gone (`_is_dead` asked the kernel, then asked
        `ps` whether the pid is still ours), so nothing is mid-write. Commits
        only — nothing on this path can destroy anything.
        """
        note = _harvest(rec, "uncommitted work found after the session that "
                             "spawned it ended")
        self.store.save(rec)
        if note:
            tasks.note(f"rescued work from '{rec.label}': {note}")

    def process_report(self) -> dict:
        """Where the registry and the operating system disagree. Reports
        only — nothing here kills anything, ever.

        Two disagreements, both bugs, both previously silent:

        - **untracked**: a worker process alive with no open record naming
          its pid. Either its record was closed while it went on running
          (the false finish, before `_close`), or the session that spawned it
          died. Invisible on the board, still spending money.
        - **missing**: an open record whose process is gone. `reconcile`
          already downgrades those to ORPHANED; they are listed here so one
          call answers "does the board match the machine?" in both
          directions.
        Killing is deliberately NOT part of this. Two of the
        eleven untracked workers on this machine were mid-task with
        uncommitted files; a sweep would have destroyed both. The report is
        what a person acts on, one process at a time.
        """
        live = live_worker_processes()
        open_pids = {r.pid: r.label for r in self.store.live_tasks() if r.pid}
        untracked, tracked = [], []
        for proc in live:
            label = open_pids.get(proc["pid"], "")
            (tracked if label else untracked).append({**proc, "label": label})
        missing = [{"label": r.label, "pid": r.pid, "status": r.status}
                   for r in self.store.live_tasks()
                   if r.pid and r.pid not in {p["pid"] for p in live}]
        return {"live": len(live), "tracked": tracked,
                "untracked": untracked, "missing": missing}

    def report_process_drift(self) -> dict:
        """The report, said out loud. Called from `reconcile` so a session
        that boots into a machine full of orphans is TOLD, rather than
        leaving eleven workers to be found by accident hours later."""
        report = self.process_report()
        for proc in report["untracked"]:
            where = proc["worktree"] or "an unknown directory"
            line = (f"a worker process is running untracked: pid "
                    f"{proc['pid']}, up {proc['etime']}, in {where}")
            ui.event(ui.KIND_NOTICE, f"   ⚠ {line}", ui.QUIET)
            tasks.note(line)
        return report

    def redecide_permissions(self) -> int:
        """Every live worker's parked asks, re-decided under the new mode."""
        with self._lock:
            live = list(self.workers.values())
        n = 0
        for w in live:
            try:
                n += w.redecide_permissions()
            except Exception:       # noqa: BLE001 — one worker never stops the rest
                pass
        return n

    def live_status(self, label: str) -> str | None:
        """A single record's status, corrected against process reality if
        stale. What any direct reader should call instead of trusting
        `rec.status` off disk."""
        rec = self._lookup(label)
        if rec is None:
            return None
        self._reconcile(rec)
        return rec.status

    def reconcile(self) -> list[tasks.TaskRecord]:
        """Startup honesty pass: every LIVE record on disk when a fresh
        session comes up belongs to a process this session never spawned —
        `self.workers` is still empty — so each is judged on its recorded pid
        alone. Dead ones are downgraded to ORPHANED.

        Returns every record that had a process when the pass began,
        corrected — so the welcome-back briefing can say "these did not
        finish" without also claiming any of them is still running. Queued
        records are deliberately not in it: they did not fail to finish,
        they have not started.

        The boot repair runs first: the damage it undoes was written by this
        very pass in an earlier vori, and every machine that ever listed a
        queue has some.
        The verdicts are written here and now, because the briefing is about
        to read them. The HARVEST of each newly-orphaned worktree goes on a
        thread: it is a git commit per orphan, and a boot with forty stale
        records must never put forty git calls between the user and a working
        session. Deferred, not skipped — the work is already dead and still
        on disk, so a few seconds late costs nothing, and dropping it costs
        everything.
        """
        repaired = tasks.repair_queue_orphans(self.store)
        if repaired:
            line = (f"repaired {len(repaired)} queued task"
                    f"{'' if len(repaired) == 1 else 's'} wrongly marked "
                    f"orphaned: {', '.join(repaired)}")
            ui.event(ui.KIND_NOTICE, f"   ↺ {line}", ui.QUIET)
            tasks.note(line)
        out, orphaned = [], []
        boot = _kernel_boot_time()
        for rec in self.store.live_tasks():
            heard = rec.updated_at
            self.__dict__.setdefault("_last_heard", {})[rec.label] = heard
            if self._reconcile(rec, harvest=False):
                orphaned.append(rec)
                if not rec.interrupted_by:
                    # Only this pass can tell how it died, and the save above
                    # just moved `updated_at`, so the last-heard time is read
                    # before it (resume design §10, "Cause").
                    rec.interrupted_by = ("reboot" if boot and heard
                                          and boot > heard else "crash")
                    rec.interrupted_at = heard
                    if rec.summary == DIED_REASON:
                        rec.summary = ("stopped when the machine restarted"
                                       if rec.interrupted_by == "reboot"
                                       else "stopped when Ginu crashed")
                    self.store.save(rec, reason=f"interrupted: "
                                                f"{rec.interrupted_by}")
            if rec.kind != IDE_KIND:    # a parked tab did not "fail to finish"
                out.append(rec)
        if orphaned:
            self._harvest_thread = threading.Thread(
                target=lambda: [self._harvest_orphan(r) for r in orphaned],
                daemon=True, name="orphan-harvest")
            self._harvest_thread.start()
        # The other direction, which nothing used to ask: a live worker with
        # no open record. Reported, never reaped — see `process_report`. On a
        # thread with the harvest, because it shells out to ps and lsof and a
        # boot must not wait on either.
        threading.Thread(target=self._safe_drift_report, daemon=True,
                         name="process-drift").start()
        return out

    def _safe_drift_report(self) -> None:
        try:
            self.report_process_drift()
        except Exception as e:
            ui.event("error", f"[workers] process drift check failed: {e}",
                     ui.DEBUG)

    def agent_tail(self, label: str, since: int | None = None,
                   run: str | None = None,
                   max_bytes: int = AGENT_TAIL_MAX_BYTES) -> dict | None:
        """The `agent.tail` snapshot / gap fill (on-demand remote design
        §3.2). None for a label that names no record.

        `since` with a matching `run` is a gap fill: whatever of the stream
        past `since` still exists (LineBuffer.read), uncapped — a gap is
        bounded by the buffer itself. Anything else is a snapshot: the
        newest lines that fit `max_bytes`, `truncated` when older lines
        exist that it left out. With no live worker the reply is the record
        and its short tail, `truncated: true` — the full transcript is not
        on this path (ADR 0004)."""
        rec = self._lookup(label)
        if rec is None:
            return None
        w = self.workers.get(label)
        if w is None:
            view = _record_view(rec, [])
            return {"label": label, "run": rec.run_id, "seq": 0,
                    "lines": list(view["tail"]), "truncated": True,
                    "record": view}
        w_run = w.rec.run_id
        if since is not None and run == w_run:
            seq, lines = w.tail.read(max(0, since))
            truncated = False
        else:
            seq, lines, truncated = w.tail.snapshot(max(1, max_bytes))
        return {"label": label, "run": w_run, "seq": seq, "lines": lines,
                "truncated": truncated,
                "record": _record_view(w.rec, w.tail.dump()[-3:])}

    def _run_next_labels(self) -> set[str]:
        """Labels of the queued cards that are some active project's "Run
        next" row — first not-done line in file order whose bound card is
        queued and not the user's own (`taskBinding.ts` `nextRunnable`).
        Joined by `task_line_id`, never by title (decision 0035). One
        `work.current()` read; any failure is an empty set, never a raise."""
        try:
            from . import work as work_mod
            w = work_mod.current()
            if w is None:
                return set()
            by_line = {r.task_line_id: r.label for r in self.store.all()
                       if r.status == tasks.QUEUED and r.executor != "me"
                       and r.task_line_id}
            out: set[str] = set()
            for proj in w.projects():
                if proj.get("status") != "active":
                    continue
                for row in proj["tasks"]["rows"]:
                    if row["done"]:
                        continue
                    label = by_line.get(row.get("task_line_id") or "")
                    if label:
                        out.add(label)
                        break
            return out
        except Exception:
            return set()

    def tasks_page(self, page: int = 0, size: int = 25,
                   flt: dict | None = None) -> dict:
        """The `tasks.page` query: slim board rows, one page of one lane,
        so a phone's board needs neither the whole `agents` slice nor all
        of a lane at once (on-demand remote T19, design §1.6).

        `flt` keys, all optional: `lane` (queued / running / blocked /
        done; absent means every lane's rows, newest spawned first);
        `project` (comma-separated slugs, same vocabulary as the board's
        `?project=` param, applied BEFORE paging); `workflow` (true shows
        workflow-spawned tasks, hidden by default like the board);
        `next_up` (queued rows that are next: each active project's Run-next
        row, plus loose rows due within 7 days; run-next first, loose newest
        first); `unbound` (older: queued rows with no project);
        `window_s` (done only: the rolling window, keyed on
        `terminal_at || done_at || updated_at`; a row with none ages out;
        a ticked reminder is never in the Done lane).

        Returns `{rows, page, size, total, counts, new, projects}`:
        `counts` is per lane under the project/workflow filter (not the
        lane filter), so the lane headers stay true while paging, plus
        `next_up`, the queued rows that are next (see the filter); `new` is
        the unseen DONE count in the window; `projects` is every slug on
        the board, for the filter's option list. Ordering matches the
        board: done unseen-first then newest, queued by `queueSort`'s
        band/sort_key, the rest newest spawned. Past the last page `rows`
        is empty with the true `total`: asking too far is not an error."""
        try:
            page = max(0, int(page))
        except (TypeError, ValueError):
            page = 0
        try:
            size = int(size)
        except (TypeError, ValueError):
            size = 25
        size = max(1, min(size, TASKS_PAGE_MAX))
        flt = flt if isinstance(flt, dict) else {}
        want_lane = flt.get("lane")
        if want_lane not in TASKS_PAGE_LANES:
            want_lane = None
        wanted = {s.strip() for s in str(flt.get("project") or "").split(",")
                  if s.strip()}
        show_workflow = bool(flt.get("workflow"))
        unbound = bool(flt.get("unbound"))
        only_next_up = bool(flt.get("next_up"))
        want_cat = {s.strip() for s in str(flt.get("category") or "").split(",")
                    if s.strip()}
        window_s = flt.get("window_s")
        window_s = float(window_s) if isinstance(window_s, (int, float)) \
            and not isinstance(window_s, bool) and window_s > 0 else None
        now = time.time()
        run_next = self._run_next_labels()

        counts = {lane: 0 for lane in TASKS_PAGE_LANES}
        projects: set[str] = set()
        new = next_up = 0
        picked: list[dict] = []
        for stored in self.store.all():
            w = self.workers.get(stored.label)
            rec = w.rec if w is not None else stored
            if rec.kind == IDE_KIND:
                continue
            if not show_workflow and (rec.source or "").startswith("workflow:"):
                continue
            view = _record_view(rec, [])
            slug = view.get("project_slug") or ""
            if slug:
                projects.add(slug)
            if wanted and slug not in wanted:
                continue
            if want_cat and (rec.category or "none") not in want_cat:
                continue
            # a lane waiting out a usage limit is parked, but it is coming
            # back on its own: it stays in the running lane (shared.tsx lane())
            lane = _task_lane(tasks.RUNNING if rec.paused_reason
                              and rec.status == tasks.PARKED else rec.status)
            in_window = True
            if lane == "done":
                # A ticked reminder is not finished work: it never enters
                # the Done lane or its count (History serves it).
                if rec.status == tasks.DONE:
                    continue
                # `updated_at` is the last resort, so a record with no
                # terminal stamp ages out on its own instead of staying
                # forever; only a record with no clock at all (t == 0) with a
                # window set is dropped too. Keep in step with
                # `inFinishedWindow` (shared.tsx).
                t = (view.get("terminal_at") or view.get("done_at")
                     or view.get("updated_at") or 0)
                if window_s is not None and (not t or now - t >= window_s):
                    continue
                if not view.get("seen_at"):
                    new += 1
            counts[lane] += 1
            is_next = lane == "queued" and (
                rec.label in run_next
                or (not slug and _due_within(rec.due, NEXT_UP_DUE_DAYS, now)))
            if is_next:
                next_up += 1
            if want_lane is not None and lane != want_lane:
                continue
            if unbound and lane == "queued" and slug:
                continue
            if only_next_up and not is_next:
                continue
            picked.append(view)

        def spawned(v):
            return v.get("spawned_at") or 0

        if want_lane == "queued" and only_next_up:
            # Run-next rows first (they are what is actually next), then the
            # loose items NEWEST created first — the oldest-first list was
            # entirely stale.
            picked.sort(key=lambda v: (
                v["label"] not in run_next,
                _PRIORITY_BAND.get(v.get("priority") or "normal", 1),
                -(v.get("queued_at") or 0)))
        elif want_lane == "queued":
            picked.sort(key=lambda v: (
                _PRIORITY_BAND.get(v.get("priority") or "normal", 1),
                v.get("sort_key") or v.get("queued_at") or 0))
        elif want_lane == "done":
            picked.sort(key=lambda v: (
                -int(v.get("status") != tasks.DONE and not v.get("seen_at")),
                -(v.get("updated_at") or 0)))
        else:
            picked.sort(key=spawned, reverse=True)
        total = len(picked)
        start = page * size
        rows = [{k: v[k] for k in TASK_ROW_FIELDS if k in v}
                for v in picked[start:start + size]]
        counts["next_up"] = next_up
        return {"rows": rows, "page": page, "size": size, "total": total,
                "counts": counts, "new": new, "projects": sorted(projects),
                "categories": tasks.categories()}

    def agent_record(self, label: str) -> dict | None:
        """The `agent.record` query: one record as the agents slice carries
        it. None for a label that names no record."""
        rec = self._lookup(label)
        if rec is None:
            return None
        w = self.workers.get(label)
        return _record_view(w.rec if w else rec, w.tail.dump()[-3:] if w else [])

    def query(self, label: str, reconcile: bool = True) -> dict | None:
        """One record, as a dict. `reconcile=False` makes the read a read:
        `listing()` passes it for everything that has no process, so that
        merely looking at the board cannot write to it."""
        rec = self._lookup(label)
        if rec is None:
            return None
        if reconcile:
            self._reconcile(rec)
        if rec.role:
            role = rec.role
        elif rec.executor == "me":
            # A reminder has no role ON PURPOSE — `queue_task` writes role=""
            # for executor "me". Inferring one here is how six of the user's own
            # queue items came back from `taskctl list` labelled "specialist",
            # which is why nobody spotted the queue was being corrupted.
            role = ""
        else:
            # Legacy records (and plain `--model` spawns) carry no role —
            # infer one from the tier they actually ran on, so `list`/`query`
            # never crash and never go silent on the field. A broken
            # vocabulary must not take a status read down with it — that
            # failure belongs to `spawn`, which is where it actually matters
            # (vori.roles.for_workspace's docstring).
            try:
                role = roles.infer(rec.model, _team_table())
            except Exception:
                role = roles.infer(rec.model, roles.default_vocabulary())
        # DERIVED, not retyped (§7). The queue half of this — title,
        # executor, priority, queued_at — was omitted previously,
        # which made a queue structurally unreadable from the CLI: no title
        # to recognise it by, no executor to tell a reminder from an agent
        # task, no band to explain the order. It was added by hand, and the
        # next field after it would have gone the same way. Now the tables
        # above decide, and a field in none of them stops the import.
        src = asdict(rec)
        d = {_QUERY_RENAMED.get(name, name): src[name]
             for name in _QUERY_FIELDS}
        d["role"] = role
        # Where the work IS, always — and whether any of it is still loose.
        # A finished task whose output nobody can see is the failure this
        # whole layer was built after, so it gets its own field rather than
        # hiding inside a summary. Live tasks are measured now; terminal ones
        # report what the harvest observed, because 80-odd records must not
        # mean 80 git calls on every `list`.
        dirty = rec.dirty_files
        if rec.status in tasks.LIVE_STATES and rec.worktree_path:
            from . import branches

            dirty = branches.dirt(rec.worktree_path)
            if not d["branch"]:
                d["branch"] = branches.branch_of(rec.worktree_path)
        if dirty:
            d["uncommitted"] = dirty
        if rec.harvest_note:
            d["commit_note"] = rec.harvest_note
        # Which CLI this task is on (dualstack) — spoken out loud on request,
        # so it has to be in this dict, not just the browser's record view.
        # `platform` is empty on a QUEUED record: nothing has spawned yet,
        # so nothing has been resolved. `platform_override` shows even then
        # — it is the ask, visible before the run exists to answer it.
        if rec.platform:
            d["platform"] = rec.platform
        if rec.platform_override:
            d["platform_override"] = rec.platform_override
        if rec.platform_fallback:
            d["platform_fallback"] = rec.platform_fallback
        # The model an agent's own override picked (vori/agent_models.py) —
        # "which model is the designer on?" must be answerable aloud.
        if rec.agent_model:
            d["agent_model"] = rec.agent_model
        if rec.narrate:
            d["narrate"] = True
        # Lane reuse: "resumed N times" while it runs, and the clock a
        # finished lane can still be sent a follow-up until.
        if rec.resumed_count:
            d["resumed"] = rec.resumed_count
        from . import lane_reuse
        until = lane_reuse.open_until(rec)
        if until:
            d["resumable_until"] = until
            d["resumable_until_hhmm"] = lane_reuse.hhmm(until)
        if rec.kind == IDE_KIND:
            w = self.workers.get(rec.label)
            if isinstance(w, IdeWorker):
                d["touching"] = list(w.touching)
                d["subagents"] = [dict(sa) for sa in w.subagent_log]
        if rec.checking and rec.status == tasks.RUNNING:
            d["checking"] = rec.checking
        if rec.status == tasks.BLOCKED:
            d["question"] = rec.question
            d["blocked_for_s"] = int(time.time() - rec.blocked_since)
            if rec.question_options:
                d["options"] = list(rec.question_options)
        if rec.summary or rec.result:
            d["summary"] = rec.summary or rec.result[:400]
        # A dead worker with nothing to say for itself: the crash fallback
        # (§6). `reconcile` stamps DIED_REASON as the board's reason, which is
        # the system speaking, not the worker, so it still counts as silence.
        # Read on demand, not at load — lazy memory, same pattern as the
        # vault. Facts from the transcript, not a model.
        if (rec.status in tasks.DEAD_STATES and rec.transcript_path
                and not rec.result
                and (not rec.summary or rec.summary == DIED_REASON)):
            state = crash.partial_state(rec.transcript_path)
            if state:
                d["partial_state"] = state
        return d

    def listing(self) -> list[dict]:
        """The whole board. A READ — reconciling only the records that have
        a process to reconcile against.
        `query()`'s correction is a deliberate single-record "is this still
        true?"; running it over every record on every list made `taskctl
        list` a write, and that write orphaned eleven queued
        tasks in one pass. It is also cheaper: no `branches.dirt()` shell-out
        for records that never had a worktree.
        """
        return [q for q in
                (self.query(r.label, reconcile=r.status in tasks.LIVE_STATES)
                 for r in self.store.all())
                if q is not None]

    def worktree_report(self) -> list[dict]:
        """What the janitor is holding onto right now, and why — so 79 stale
        worktrees can never again accumulate silently (the disk-cost incident
        `janitor.reap_worktrees` was built to fix)."""
        from . import janitor

        # no launch folder: each record says which repo it belongs to
        return janitor.held_worktrees(self.store)

    def worktree_sweep(self) -> dict:
        """Run the reaper now, on demand, instead of waiting for the next
        janitor tick — `taskctl worktrees sweep`. Runs the exact same
        predicate as the automatic pass regardless of
        `CFG.JANITOR_REAP_WORKTREES`: an explicit ask for a sweep right now
        already is the yes that flag exists to gate."""
        from . import janitor

        live = [w.rec.label for w in self.workers.values() if w.alive]
        return janitor.reap_worktrees(self.store, live=live)

    # -- the attention queue -----------------

    def attention_list(self) -> list[dict]:
        """The board's "what's finished and not dealt with" — a filtered
        `listing()`, ranked (§6: a real signal first, a clean finish with
        nothing to review last), never a second schema."""
        now = time.time()
        out = []
        for rec in tasks.attention_ranked(self.store):
            d = {"label": rec.label, "title": rec.title, "status": rec.status,
                "since_s": int(now - rec.updated_at),
                "summary": rec.summary or rec.result[:400],
                "branch": rec.branch, "worktree_path": rec.worktree_path,
                "dirty_files": rec.dirty_files, "commits": rec.commits}
            if rec.follow_up:
                d["follow_up"] = rec.follow_up
            out.append(d)
        return out

    def attention_count(self) -> int:
        return len(tasks.needs_attention(self.store))

    # -- delivery (vori/delivery.py) ------------------------------------------

    def delivery_report(self, label: str = "") -> dict:
        """Did the work reach the integration branch? One task when named —
        checked live, and the answer persisted, so the board and nightwatch
        inherit the freshest truth — or a summary of every terminal task
        when not.

        The summary path runs one BOUNDED refresh pass first and then reports
        what the records say; it does not re-check the whole registry, which
        would be several hundred git calls for a question the janitor already
        re-asks on its own clock. The counts say which is which, and
        `refresh_delivery` returns exactly how many records it looked at."""
        from . import delivery, janitor

        if label:
            rec = self._lookup(label)
            if rec is None:
                return {"ok": False, "error": f"no task {label!r}"}
            delivery.stamp(rec)
            self.store.save(rec, touch=False)
            return {"ok": True, "label": rec.label, "status": rec.status,
                    "branch": rec.branch, "head_commit": rec.head_commit,
                    "commits": rec.commits, "repo": rec.repo,
                    "delivery": rec.delivery, "why": rec.delivery_note,
                    "checked_at": rec.delivery_at}

        ran = janitor.refresh_delivery(self.store)
        rows = []
        counts: dict = {}
        for rec in self.store.all():
            if rec.status not in tasks.ATTENTION_STATES:
                continue
            state = rec.delivery or delivery.UNKNOWN
            counts[state] = counts.get(state, 0) + 1
            if state in (delivery.UNMERGED, delivery.UNKNOWN):
                rows.append({"label": rec.label, "status": rec.status,
                             "branch": rec.branch, "commits": rec.commits,
                             "delivery": state, "why": rec.delivery_note})
        rows.sort(key=lambda r: (r["delivery"] != delivery.UNMERGED, r["label"]))
        return {"ok": True, "counts": counts, "refreshed": ran, "rows": rows}

    def _lane_exists(self, run_id: str) -> bool:
        return (any(r.run_id == run_id for r in self.store.all())
                or self.store.find_closed(run_id) is not None)

    def _sweep_attention_on_save(self, rec: tasks.TaskRecord,
                                 previous: str = "") -> None:
        """Record-saved listener: close open items this save proves done
        (a delivery turning merged, a blocked lane moving on, a reminder
        ticked). Only a save that changed status or touched a closed record
        can prove anything, so a running record's progress saves skip it.
        Never raises: bookkeeping must not break a save."""
        try:
            if previous == rec.status and rec.status not in tasks.CLOSED_STATES:
                return
            attention_items.sweep(
                self.attention_store(),
                attention_items.evidence_for(self.store))
        except Exception:
            pass

    def attention_store(self):
        """The new attention items (vori/attention.py), made on first use.
        Separate from the disk queue `attention_list`/`attention_close` read."""
        if getattr(self, "_attention_store", None) is None:
            self._attention_store = attention_items.AttentionStore()
        return self._attention_store

    def attention_close(self, label: str, note: str) -> tuple[bool, str]:
        """The one door out (§2.5). Refuses on a label not presently in the
        queue — mirroring `mark_seen`'s refusal on an open task — and on an
        empty note: a close with nothing said is a checkbox, not the
        follow-through this exists for."""
        note = " ".join((note or "").split())
        if not note:
            return False, "closing a loose end wants a note saying what happened"
        # The card on the conversation screen is NOT the task record: it is
        # an entry in the permissions slice, and closing the record never
        # touched it — which is how a finished task's card sat there with
        # live buttons. Clear it by label first, so it works on an orphan
        # whose task is finished, closed, or gone from the registry.
        from . import permissions

        purged, hidden = permissions.clear_cards_for(label)
        parts = []
        if purged:
            parts.append(f"removed {purged} orphaned permission card(s)")
        if hidden:
            parts.append(f"dismissed {hidden} card(s) whose ask is still parked")
        cards = "".join(f"; {x}" for x in parts)
        rec = self.store.load(label)
        if rec is None or not tasks.in_attention_queue(rec):
            if cards:
                return True, f"closed {label}{cards}"
            if rec is None:
                return False, f"no task {label!r}"
            return False, loose_ends.not_a_loose_end(label)
        rec.closed_at = time.time()
        rec.closed_note = note
        self.store.save(rec)
        # A synthetic row rather than growing tasklog.record's status-diff
        # logic: `status` itself does not change here, and that logic is
        # specifically about status transitions.
        tasklog.write({"ts": round(time.time(), 3), "label": label,
                      "to": "attention_closed", "reason": note})
        # Routed through the same event hook every other worker event uses —
        # the session (not this pool) owns the outbound queue, so dropping
        # the stale "finished"/poke lines this closure retires happens there.
        self.on_event("attention_closed", rec, note)
        return True, f"closed {label}{cards}"

    def stop_all(self) -> None:
        """The processes die with us; the records do not get a verdict here.

        Deliberate. This session is ending, not judging: a worker killed at
        teardown was healthy a second earlier, and stamping it FAILED on the
        way out would be exactly the lie this change removes elsewhere. The
        record stays open, and the NEXT session's `reconcile()` finds the pid
        dead and writes ORPHANED — a verdict passed by something that
        actually checked, which is the only kind worth writing.

        `retire()` rather than a bare `stop()` so each worker's waiter thread
        knows the silence it is about to see was ordered, not suffered.
        """
        stop = getattr(self, "_park_stop", None)
        if stop is not None:
            stop.set()
        with self._lock:
            live = [w for w in self.workers.values() if w.alive]
        self._retire_parallel(live, self.STOP_ALL_CAP)

    # Per-worker ceiling on session teardown. The shell gives the whole engine
    # 10 s before SIGKILL; a bridge that needs its full stdin-close, SIGTERM and
    # SIGKILL ladder (5 + 3 + 2 s) must not be able to eat that on its own while
    # the workers behind it wait their turn.
    STOP_ALL_CAP = 6.0

    @staticmethod
    def _retire_parallel(live: list, cap: float) -> None:
        """Retire every worker at once, and give each at most `cap` seconds.
        A straggler past the cap is SIGKILLed outright rather than waited on:
        this session is ending, and a worker left running becomes an orphan."""
        threads = []
        for w in live:
            t = threading.Thread(target=w.retire, daemon=True,
                                 name=f"retire-{getattr(w.rec, 'label', '?')}")
            t.start()
            threads.append((w, t))
        deadline = time.monotonic() + cap
        for w, t in threads:
            t.join(max(0.0, deadline - time.monotonic()))
            if t.is_alive():
                proc = getattr(getattr(w, "bridge", None), "proc", None)
                try:
                    if proc is not None:
                        proc.kill()
                except Exception:      # noqa: BLE001 — teardown, best effort
                    pass


def _capability_line(rec) -> str:
    """What is missing on this machine for this worker's engine — one line,
    or "" when nothing is (tool-readiness §4.1)."""
    import sys
    try:
        from . import models
        from .onboarding import capability_ask
        engine = (getattr(rec, "platform", "")
                  or models.engine_status()["platform"])
        return capability_ask.prompt_line(engine, sys.executable)
    except Exception:      # noqa: BLE001 — never block a spawn on it
        return ""


class VerbServer:
    """JSON-lines over a unix socket: how the shell verb reaches the pool.

    One session at a time owns `~/.vori/run/session.sock` — the launcher
    already reaps stale sessions, and the socket is replaced on start. Each
    connection is one request, one reply, closed; there is no protocol state
    to corrupt.
    """

    def __init__(self, pool: WorkerPool,
                 on_model: Callable[[str], str] | None = None,
                 on_screen: Callable[[str, str], tuple[bool, str]] | None = None,
                 on_remote: Callable[[str, str], tuple[bool, str]] | None = None,
                 on_component: Callable[[dict], tuple[bool, str]] | None = None,
                 on_work: Callable[[dict], dict] | None = None,
                 on_docs: Callable[[dict], dict] | None = None,
                 on_help: Callable[[dict], dict] | None = None,
                 on_memory: Callable[[dict], dict] | None = None,
                 on_ext: Callable[[dict], dict] | None = None,
                 on_eagerness: Callable[[dict], dict] | None = None,
                 on_notify: Callable[[dict], dict] | None = None,
                 on_conversation: Callable[[dict], dict] | None = None,
                 on_page: Callable[[dict], dict] | None = None):
        self.pool = pool
        # `taskctl page …` (vori/pages/verbs.py): scratchpad pages — save,
        # list, get, show. The handler lives with the rest of the page code.
        self.on_page = on_page
        # the Work section's verbs (D9): the
        # voice door into the same methods the screen's acts call
        self.on_work = on_work
        # the docs scope's two queries, from the terminal side (about brief
        # §3: nothing may exist that only the web client can reach)
        self.on_docs = on_docs
        # `help list|search|get|surface` (in-app help design §5): the app's
        # own guide, read on demand from the packaged copy — never loaded
        # into a prompt.
        self.on_help = on_help
        # the `ext` verb branch (Extensions design §2.10): `list`/`show`
        # against the shared index — the same two verbs that make sense
        # before any area has registered a kind.
        self.on_ext = on_ext
        # the memory verb (memory design §3): the voice door into the
        # vault's registered commands — search, read, remember, edit,
        # forget, confirm, thread, reindex, dreamer. The memory SCREEN is
        # deliberately read-only; this is the only write path, and it is
        # the reason that read-only screen isn't a lie.
        self.on_memory = on_memory
        # `command`/`commands`: the session's own slash commands, run on the
        # user's behalf. Set by the session. The tier that decides whether
        # this call was allowed to happen at all was enforced upstream, in
        # the permission gate — by the time a request reaches this socket
        # the yes already exists (vori/commands.py).
        self.on_command = None
        # `capability ensure <id>`: the just-in-time install
        # (onboarding/capability_ask.py). Set by the session. Consent is
        # NOT assumed to have happened upstream here — the verb itself asks
        # when no gate approved it, because the main session's default
        # permission mode never routes Bash through a gate at all.
        self.on_capability = None
        # state/46: the voice path into the review layer — set by the
        # session once a ReviewManager exists; None means reviews are off.
        self.on_review = None
        # The session's hook for the `model` verb: the main model asking to
        # retier ITSELF. The session owns the bridge and the restart rules
        # (mid-turn requests defer to the turn boundary), so all this layer
        # does is validate and forward.
        self.on_model = on_model
        # The `show`/`hide` verbs — how "show me the tests one" said out
        # loud becomes a panel (UI spec §4.2: offers come from the
        # orchestrator or the user; this is the orchestrator relaying the
        # user). (action, label) → (ok, spoken message).
        self.on_screen = on_screen
        # The `show-component` verb: one validated rich component object
        # → the browser scratchpad. (obj) → (ok, message).
        self.on_component = on_component
        # The `remote` verb (remote-build-plan.md remote/9): (action,
        # duration-or-empty) → (ok, message). `message` is safe to hand
        # straight back to the model — the session's hook (`_remote_verb`)
        # never reads the pairing token/passcode into it (docs/decisions/
        # 0026); this layer doesn't know or care that distinction exists,
        # it just forwards.
        self.on_remote = on_remote
        # The `eagerness` verb: get | set <value-or-phrase>, live over the
        # same socket the settings screen's slider writes through
        # (vori/eagerness.py). (req) → full reply dict.
        self.on_eagerness = on_eagerness
        # The `notify` verb: `vori/nightwatch.py`'s door into the
        # conversation, over this same socket, from a process that is not
        # a worker and never will be. None means the session hasn't wired
        # it (or nightwatch is talking to an old build) — refused loudly
        # rather than silently dropped.
        self.on_notify = on_notify
        # T7 (resume-continuity-design §3.3): `conversation fresh` — the
        # model's own door onto `Session._start_fresh`. None means the
        # session hasn't wired it, same posture as every other optional
        # hook here.
        self.on_conversation = on_conversation
        # G1 (workflow redesign plan §5.3): the pids of the main session's
        # own engine process(es), read fresh on every call because the
        # bridge restarts. Set by the session; None means no session engine
        # is known, so no socket caller can be the session.
        self.session_pids: Callable[[], set[int]] | None = None
        self._sock = None

    def start(self) -> None:
        self._sock = ipc.listen(SOCKET_PATH, backlog=8)
        threading.Thread(target=self._serve, daemon=True,
                         name="verb-server").start()

    def stop(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
        ipc.unlink(SOCKET_PATH)

    def _serve(self) -> None:
        assert self._sock is not None
        while True:
            try:
                conn = self._sock.accept()
            except OSError:
                return                     # closed; we're shutting down
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _lane_pids(self) -> dict[int, str]:
        """pid → task label for every engine process the pool started that
        it still holds. Both the live bridge's pid and the record's are
        taken: they are the same process, but either may be the one that
        is filled in."""
        out: dict[int, str] = {}
        pool_workers = getattr(self.pool, "workers", None) or {}
        try:
            items = list(pool_workers.items())
        except Exception:
            return out
        for label, w in items:
            for pid in (getattr(getattr(getattr(w, "bridge", None), "proc", None), "pid", 0),
                        getattr(getattr(w, "rec", None), "pid", 0)):
                if isinstance(pid, int) and pid > 0:
                    out[pid] = str(getattr(getattr(w, "rec", None), "label", "") or label)
        return out

    def _session_pids(self) -> set[int]:
        fn = self.session_pids
        if fn is None:
            return set()
        try:
            return {int(p) for p in (fn() or ()) if p and int(p) > 0}
        except Exception:
            return set()

    def caller_of(self, conn) -> str:
        """G1: who is on the other end of `conn` — `session`, `lane:<label>`
        or `lane:?` (vori/origin.py). From the kernel's peer pid and that
        process's parents, never from the request. Every failure is
        `lane:?`."""
        pid = ipc.peer_pid(conn)
        if pid <= 0:
            return origin.CALLER_LANE_UNKNOWN
        try:
            import psutil
        except Exception:
            return origin.CALLER_LANE_UNKNOWN

        def parent_of(p: int) -> int:
            return psutil.Process(p).ppid()

        return origin.classify_pid(pid, lanes=self._lane_pids(),
                                   session=self._session_pids(),
                                   parent_of=parent_of)

    def _handle(self, conn) -> None:
        try:
            # Read who is calling before reading what they ask: the peer is
            # alive and blocked on our reply for as long as this takes.
            caller = self.caller_of(conn)
            raw = conn.makefile("r").readline()
            req = json.loads(raw)
            reply = self._dispatch(req, caller=caller)
        except Exception as e:
            reply = {"ok": False, "error": str(e)}
        try:
            conn.sendall((json.dumps(reply) + "\n").encode())
        except Exception:
            pass
        finally:
            conn.close()

    RESTART_MARKER = "run/restart-requested"

    def _restart(self) -> dict:
        """End this session so whoever supervises it starts a fresh one.

        onboarding design §3.5. `vm` used to reap every `-m vori` process
        before starting; under app ownership that would kill the app's child,
        so `vm --restart` asks over this socket instead.

        Two things make this more than `os.kill`:

        - The **ack comes first.** The reply is written and the socket closed
          before the signal goes anywhere, so the caller learns the restart was
          accepted rather than watching its connection drop and having to guess
          whether that meant yes.
        - The **marker is written first.** The shell's crash-loop guard counts
          unexpected exits and gives up after four; a restart someone asked for
          is not a crash, and `run/restart-requested` is how the supervisor
          tells the difference. Writing it after the signal would be a race
          against the supervisor noticing the exit.

        SIGINT rather than anything harder: `run()` catches `KeyboardInterrupt`
        and calls `shutdown()`, which is the only clean way out of a session.
        """
        marker = paths.home() / self.RESTART_MARKER
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                            time.gmtime()) + "\n", encoding="utf-8")
        except OSError as e:
            return {"ok": False, "error": f"could not record the restart: {e}"}

        def _fire() -> None:
            # Long enough for `_handle` to send the reply and close. A signal
            # that beat its own acknowledgement would look to the caller
            # exactly like a session that crashed when asked to restart.
            time.sleep(0.25)
            os.kill(os.getpid(), signal.SIGINT)

        threading.Thread(target=_fire, daemon=True, name="restart").start()
        return {"ok": True, "status": "restarting"}

    def _dispatch(self, req: dict, *, caller: str | None = None) -> dict:
        # Stamp where this came from, overwriting anything the payload said
        # (vori/origin.py). Everything on this socket arrived through
        # `taskctl` — the model's door, in the main session and in every
        # worker — so it is voice-origin by construction. IN-12 refuses a
        # credential value from voice, and a request that could name its own
        # origin would be a one-line way around that rule.
        req = origin.stamp(req, origin.VOICE)
        # …and WHO sent it (G1). `_handle`, the only door anything outside
        # this process reaches, always passes the caller it read from the
        # kernel. `None` is an in-process call (tests, the session itself),
        # which is the session; the payload's own `caller` is overwritten
        # either way.
        req = origin.stamp_caller(
            req, origin.CALLER_SESSION if caller is None else caller)
        verb = req.get("verb", "")
        if verb == "restart":
            return self._restart()
        if verb == "work":
            if self.on_work is None:
                return {"ok": False, "error": "the work section is off this session"}
            return self.on_work(req)
        if verb == "docs":
            if self.on_docs is None:
                return {"ok": False, "error": "the docs scope is off this session"}
            return self.on_docs(req)
        if verb == "page":
            if self.on_page is None:
                return {"ok": False, "error": "pages are off this session"}
            return self.on_page(req)
        if verb == "help":
            if self.on_help is None:
                return {"ok": False, "error": "help is off this session"}
            return self.on_help(req)
        if verb == "memory":
            if self.on_memory is None:
                return {"ok": False, "error": "memory is not open this session"}
            return self.on_memory(req)
        if verb == "capability":
            if self.on_capability is None:
                return {"ok": False, "error": "this session cannot install tools"}
            return self.on_capability(req)
        if verb == "ext":
            if self.on_ext is None:
                return {"ok": False, "error": "extensions are not open this session"}
            return self.on_ext(req)
        if verb in ("command", "commands"):
            if self.on_command is None:
                return {"ok": False, "error": "no command registry this session"}
            return self.on_command(
                {**req, "action": "list" if verb == "commands" else "run"})
        if verb == "queue":
            ok, detail, ran = self.pool.file_task(
                req.get("label", "task"), req.get("prompt", ""),
                title=req.get("title", ""),
                executor=req.get("executor", ""),
                role=req.get("role", ""),
                priority=req.get("priority", "normal"),
                source=req.get("source", ""), due=req.get("due", ""),
                project=req.get("project", ""),
                task_line_id=req.get("task_line_id", ""),
                platform=req.get("platform", ""),
                store=req.get("store", ""), repo=req.get("repo", ""),
                product=req.get("product", ""))
            out = {"ok": ok, "label" if ok else "error": detail}
            if ok:
                out["status"] = "spawned" if ran else "queued"
            return out
        if verb == "run":
            ok, detail = self.pool.run_queued(req.get("label", ""))
            return {"ok": ok, "label" if ok else "error": detail}
        if verb == "done":
            ok, detail = self.pool.mark_done(req.get("label", ""))
            return {"ok": ok, "status" if ok else "error": detail}
        if verb == "spawn":
            ok, detail = self.pool.spawn(req.get("label", "task"),
                                         req.get("prompt", ""),
                                         model=req.get("model", ""),
                                         narrate=bool(req.get("narrate")),
                                         role=req.get("role", ""),
                                         title=req.get("title", ""),
                                         stream=req.get("stream", ""),
                                         project=req.get("project", ""),
                                         task_line_id=req.get("task_line_id", ""),
                                         platform=req.get("platform", ""),
                                         ide=req.get("ide", ""),
                                         store=req.get("store", ""),
                                         repo=req.get("repo", ""),
                                         product=req.get("product", ""),
                                         caller_cwd=req.get("cwd", ""),
                                         parent_lane=req.get("parent_lane", ""))
            return {"ok": ok, "label" if ok else "error": detail}
        if verb == "narrate":
            state = str(req.get("state", "")).strip().lower()
            if state not in {"on", "off"}:
                return {"ok": False, "error": "narrate wants on or off"}
            ok, detail = self.pool.set_narrate(req.get("label", ""),
                                               state == "on")
            return {"ok": ok, ("status" if ok else "error"): detail}
        if verb == "notify":
            # The one door `vori/nightwatch.py` uses: an OUT-OF-PROCESS
            # observer, reachable on this same socket, reporting a line
            # into the conversation the way any other background-task
            # update arrives. Never wired to a worker; `self.on_notify` is
            # the session's own hook straight into its outbound queue.
            if self.on_notify is None:
                return {"ok": False, "error": "notify is not wired this session"}
            return self.on_notify(req)
        if verb == "query":
            q = self.pool.query(req.get("label", ""))
            return {"ok": q is not None, **(q or {"error": "no such task"})}
        if verb == "list":
            return {"ok": True, "tasks": self.pool.listing()}
        if verb == "login":
            action = req.get("action", "status")
            platform = req.get("platform", "") or "claude"
            if action == "retry":
                return self.pool.retry_login(platform)
            from . import loginwatch
            watch = loginwatch.current()
            return {"ok": True, "held": watch.status() if watch else {}}
        if verb == "worktrees":
            if req.get("action") == "sweep":
                return {"ok": True, **self.pool.worktree_sweep()}
            return {"ok": True, "held": self.pool.worktree_report()}
        if verb == "delivery":
            # `vori/delivery.py`'s question, asked on demand: has a finished
            # task's work reached the integration branch? The board reads the
            # field the janitor keeps current; this is the door for asking
            # NOW about one task, or for the whole stranded list at once.
            return self.pool.delivery_report(req.get("label", ""))
        if verb == "attention":
            action = req.get("action", "")
            if action == "list":
                return {"ok": True, "tasks": self.pool.attention_list()}
            if action == "count":
                return {"ok": True, "count": self.pool.attention_count()}
            if action == "close":
                ok, detail = self.pool.attention_close(
                    req.get("label", ""), req.get("note", ""))
                return {"ok": ok, ("status" if ok else "error"): detail}
            if action in attention_items.VERBS_NEW:
                return attention_items.handle(
                    req, self.pool.attention_store(),
                    attention_items.default_resolver(self.pool.store))
            return {"ok": False,
                    "error": "attention wants list, close <label> <note...>, "
                             "count, or raise / items / resolve / drop / "
                             "snooze / merge / stats"}
        if verb == "send":
            label = req.get("label", "")
            tab, refusal = self.pool.ide_folder_label(label)
            if refusal:
                return {"ok": False, "error": refusal}
            if tab is not None:
                label = tab.label
            rec = self.pool.store.load(label)
            if rec is not None and rec.kind == IDE_KIND:
                # a tab may be parked; the pool resumes it and applies the cap
                ok, detail = self.pool.ide_send(label, req.get("text", ""))
                return {"ok": ok, ("detail" if ok else "error"): detail}
            if rec is not None and rec.question_options:
                # blocked on "which repo?" — no process to send to (C2)
                ok, detail = self.pool.answer_placement(label, req.get("text", ""))
                return {"ok": ok, ("detail" if ok else "error"): detail}
            w = self.pool.get(label)
            if w is None or not w.alive:
                if rec is None:
                    return {"ok": False, "error": "no live worker by that label"}
                # A lane that ended inside its resumable window comes back on
                # its own session, worktree and branch (vori/lane_reuse.py);
                # outside it, the refusal says which rule said no.
                ok, detail = self.pool.reopen(label, req.get("text", ""))
                return {"ok": ok, ("detail" if ok else "error"): detail}
            ok, detail = w.send_message(req.get("text", ""))
            return {"ok": ok, ("detail" if ok else "error"): detail}
        if verb in ("allow", "deny"):
            # The unambiguous way to answer a parked permission. `send` will
            # route a plain "yes" correctly, but only consent tokens qualify;
            # these two verbs never guess.
            w = self.pool.get(req.get("label", ""))
            if w is None or not w.alive:
                return {"ok": False, "error": "no live worker by that label"}
            if w.gate is None or w.gate.pending is None:
                return {"ok": False,
                        "error": "that worker is not parked on a permission"}
            w.resolve_permission(verb == "allow", why=req.get("text", ""))
            w.on_event("unblocked", w.rec, "")
            return {"ok": True, "detail": verb + "ed"}
        if verb == "interrupt":
            w = self.pool.get(req.get("label", ""))
            if w is None:
                return {"ok": False, "error": "no such task"}
            w.interrupt()
            return {"ok": True}
        if verb == "cancel":
            label = req.get("label", "")
            w = self.pool.get(label)
            if w is None:
                # not live: the queued half of cancel (removes, archives)
                ok, detail = self.pool.cancel_queued(label)
                if not ok:
                    return {"ok": False, "error": detail}
                tasks.note(f"cancelled queued task '{label}' — {detail}")
                return {"ok": True, "label": label, "status": "cancelled",
                        "archived": True, "detail": detail}
            state = w.cancel()
            tasks.note(f"cancelled worker '{w.rec.label}' — {state}")
            return {"ok": True, "partial_state": state}
        if verb == "edit":
            ok, detail = self.pool.edit_queued(
                req.get("label", ""), title=req.get("title"),
                prompt=req.get("prompt"), role=req.get("role"),
                priority=req.get("priority"), project=req.get("project"),
                task_line_id=req.get("task_line_id"), due=req.get("due"))
            if ok:
                tasks.note(f"edited task '{req.get('label', '')}'")
            return {"ok": ok, ("status" if ok else "error"): detail}
        if verb == "comment":
            ok, why, _row = self.pool.add_comment(
                req.get("label", ""), req.get("text", ""),
                by=req.get("by", "") or "user")
            return {"ok": ok, ("status" if ok else "error"): why}
        if verb == "delete":
            label = req.get("label", "")
            ok, detail = self.pool.delete_task(label)
            if ok:
                tasks.note(f"deleted task '{label}' from the board")
            return {"ok": ok, ("status" if ok else "error"): detail}
        if verb == "resume":
            ok, detail = self.pool.resume(req.get("label", ""))
            return {"ok": ok, "label" if ok else "error": detail}
        if verb in ("show", "hide"):
            if self.on_screen is None:
                return {"ok": False, "error": "no screen this session"}
            ok, msg = self.on_screen(verb, req.get("label", ""))
            return {"ok": ok, ("status" if ok else "error"): msg or "done"}
        if verb == "show-component":
            if self.on_component is None:
                return {"ok": False, "error": "no screen this session"}
            obj = req.get("component")
            if not isinstance(obj, dict):
                return {"ok": False,
                        "error": "show-component needs a JSON object"}
            from .components import VOCABULARY, diagram_warning, url_refusal
            kind = str(obj.get("type", ""))
            allowed = sorted(VOCABULARY)
            if kind not in allowed:
                # loud, never a silent TextFallback: a mis-typed component
                # would otherwise look like a rendering bug
                return {"ok": False,
                        "error": f"unknown component type {kind!r} — one of "
                                 f"{', '.join(allowed)}"}
            bad_url = url_refusal(obj)
            if bad_url:
                return {"ok": False, "error": bad_url}
            if kind == "image":
                # Local paths in, store ids out: the files are copied into
                # vori's own served store HERE, and nothing downstream (the
                # browser, the phone, the stub) ever holds a path it could
                # be asked to read. Refusals — a missing file, a non-image,
                # an SVG — come back as the sentence the sender reads now.
                from . import scratch_images
                try:
                    obj = scratch_images.resolve(obj)
                except scratch_images.ImageRefusal as e:
                    return {"ok": False, "error": str(e)}
            if kind == "page":
                # By id only: the object is rebuilt from the stored
                # manifest, so a hand-built push can neither name a page
                # that was never saved nor carry text the page lacks.
                # `taskctl page show` is the usual door; this one works too.
                from .pages import component as page_component
                from .pages import store as page_store
                try:
                    obj = page_component.resolve(obj.get("page"))
                except page_store.PageMissing:
                    return {"ok": False,
                            "error": f"no page {str(obj.get('page'))[:20]!r} — "
                                     f"`taskctl page list` names the stored ones"}
            surface_warning = None
            if kind == "surface":
                # The one component type that is a NAME plus data rather than
                # finished content: look the slug up, validate the data
                # against the surface's declared inputs, fill the template,
                # and hand on the resolved object. Both refusals land here,
                # BEFORE anything renders — an unknown slug and data that
                # fails the schema — because a surface that would render
                # wrong must be a sentence the sender reads now, not a blank
                # pane two turns later (design §3.6.8).
                from .extensions import surfaces_host
                from .state.registry import HandlerError
                try:
                    obj, surface_warning = surfaces_host.resolve(obj)
                except HandlerError as e:
                    return {"ok": False, "error": e.message}
                except Exception as e:      # noqa: BLE001 — a push may not crash
                    return {"ok": False,
                            "error": f"surface: {type(e).__name__}: {e}"}
            ok, msg = self.on_component(obj)
            reply = {"ok": ok, ("status" if ok else "error"): msg or "shown"}
            if surface_warning:
                # the degraded push: it landed, as markdown, carrying the
                # same content — the sender needs to know which it got
                reply["warning"] = surface_warning
            # Alongside, never instead of: the browser still gets the source
            # and falls back to text on its own if this call is right, so a
            # known-bad Mermaid shape rides along as a warning rather than
            # blocking the push — the sender learns why AT THE PUSH SITE
            # instead of from "it did not render" two turns later.
            warning = diagram_warning(obj)
            if warning:
                reply["warning"] = warning
            return reply
        if verb == "remote":
            if self.on_remote is None:
                return {"ok": False, "error": "no remote controller this session"}
            action = req.get("action", "")
            if action not in ("open", "off", "status", "extend"):
                return {"ok": False,
                        "error": "remote wants open <duration>, extend "
                                 "<duration>, off, or status"}
            ok, msg = self.on_remote(action, req.get("duration", ""))
            return {"ok": ok, ("status" if ok else "error"): msg}
        if verb == "model":
            from . import models

            tier = req.get("tier", "").strip()
            if self.on_model is None:
                return {"ok": False, "error": "no session attached"}
            if not models.known_spec(tier):
                return {"ok": False, "error":
                        f"unknown tier: {tier or '(empty)'} — use one of "
                        f"{', '.join(models.TIERS)}, an adapter alias "
                        f"({', '.join(sorted(models.ADAPTER.aliases))}), or "
                        f"a full model id"}
            return {"ok": True, "status": self.on_model(tier)}
        if verb == "review":
            # state/46: "want to review this before I submit?" — the voice
            # side. open <label> takes the leases; accept [summary…] feeds
            # the lesson back; abandon undoes the review's own edits; defer
            # ("not now") parks it, undecided, on the durable pending list
            # (reviewdefer brief §1/§5) — "not-now" is accepted as a synonym
            # so a spoken "not now" maps to the same verb.
            if self.on_review is None:
                return {"ok": False, "error": "reviews are off this session"}
            action = req.get("action", "")
            if action == "not-now":
                action = "defer"
            if action not in ("open", "accept", "abandon", "defer", "comments",
                              "comment-focus", "comment-discussed"):
                return {"ok": False,
                        "error": "review wants open <label>, "
                                 "accept [summary…], abandon, defer, "
                                 "comments [hold|live], or "
                                 "comment <id> focus|discussed"}
            if action in ("comment-focus", "comment-discussed") \
                    and not req.get("label"):
                return {"ok": False, "error": "review comment wants <id> "
                                              "focus|discussed"}
            if action == "comments" and req.get("label") not in (
                    None, "", "hold", "live"):
                return {"ok": False,
                        "error": "review comments wants hold, live, or nothing"}
            ok, msg = self.on_review(action, req.get("label", ""),
                                     req.get("summary", ""))
            return {"ok": ok, ("status" if ok else "error"): msg}
        if verb == "conversation":
            # T7: `conversation fresh` — the only action today. Validated
            # here rather than left to the session's hook, so a typo in
            # the action name answers with a usage error instead of
            # silently starting a fresh conversation anyway.
            if self.on_conversation is None:
                return {"ok": False, "error": "no session attached"}
            action = req.get("action", "")
            if action != "fresh":
                return {"ok": False, "error": "conversation wants fresh"}
            return self.on_conversation(req)
        if verb == "eagerness":
            if self.on_eagerness is None:
                return {"ok": False, "error": "no eagerness controller this session"}
            action = req.get("action", "get")
            if action not in ("get", "set"):
                return {"ok": False,
                        "error": "eagerness wants get, or set <value-or-phrase>"}
            return self.on_eagerness(req)
        if verb == "profile":
            # state/35+36: the model's door into the profile — same filtered
            # set_field the browser uses, so nothing sensitive lands however
            # it arrives.
            from .state import profile as state_profile
            action = req.get("action", "")
            if action == "set":
                ok, msg = state_profile.set_field(req.get("key", ""),
                                                  req.get("value", ""))
                return {"ok": ok, ("status" if ok else "error"): msg}
            if action == "delete":
                ok, msg = state_profile.delete_field(req.get("key", ""))
                return {"ok": ok, ("status" if ok else "error"): msg}
            if action == "list":
                return {"ok": True, "fields": state_profile.fields()}
            if action in ("defer", "decline", "status"):
                # The model's way to say "later" / "don't ask":
                # without it the harness cannot tell a later from silence.
                from . import profile_ask
                ok, msg, st = profile_ask.apply(action)
                return {"ok": ok, ("status" if ok else "error"): msg,
                        "ask": st}
            return {"ok": False,
                    "error": "profile wants set <key> <value>, delete <key>, "
                             "list, defer, decline or status"}
        return {"ok": False, "error": f"unknown verb: {verb}"}
