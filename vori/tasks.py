"""The task registry: who is doing what, owned by vori's layer, never by the agent.

One JSON file per task under `~/.vori/tasks/`, written atomically at every
state change. On disk rather than in memory because the registry has to
survive the session that created it — a crashed vori must be able to come
back, list what was running, and offer to resume it. The files ARE the
welcome-back briefing's source.

The layer tracks and routes; it never interprets. Everything in a record is
a fact a machine observed (status, timestamps, paths) or a fact the worker
reported (blocked, dependents) — never a judgement. Judgements are computed
from facts by `policy.py`, which is what keeps priority ungameable
(docs/decisions/0002).
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, fields

from . import tasklog
from .state import disk
from .storage import paths

# The lifecycle. `blocked` means the worker asked something and is waiting;
# every terminal state is explicit because "gone quietly" is the one state
# this file exists to make impossible. `orphaned` is that impossible state
# made honest anyway: a record still claims spawned/running/blocked, but the
# process behind it is gone and nothing ever transitioned it — a crash, a
# force-quit, a machine sleep. Distinct from `failed`, which means a live
# session watched the worker error out; `orphaned` means we only found out
# after the fact, from the outside, that it isn't there any more. Keeping
# them apart is what stopped one week's records claiming `running` for 4.7
# days (cause 3).
SPAWNED, RUNNING, BLOCKED, FINISHED, FAILED, CANCELLED, ORPHANED = (
    "spawned", "running", "blocked", "finished", "failed", "cancelled",
    "orphaned",
)
# Tasks without processes (work-queue redesign): `queued` is
# FIRST in the lifecycle — a record with no pid, no worktree, no branch,
# so queueing is free; the worktree is reserved at spawn, not here. `done`
# is the one status a user may set directly: it closes an executor-"me"
# reminder from `queued`, and only that.
QUEUED, DONE = "queued", "done"
# A VS Code tab between turns (`IdeWorker`): its process is up and it is
# waiting on a person. Never a lane's state — a lane's turn end is a verdict.
IDLE = "idle"
# A tab whose CLI process was stopped on purpose (or found gone after a
# restart). Open, because the conversation is still there; NOT live, because
# nothing is running — so no liveness check ever calls it dead. The next
# message resumes it with `--resume` (design §3.2b).
PARKED = "parked"
OPEN_STATES = {QUEUED, SPAWNED, RUNNING, BLOCKED, IDLE, PARKED}
# OPEN_STATES used to carry two meanings that happened to coincide: "this
# task is not finished yet" and "this record has a process behind it". The
# queue split them — QUEUED is the first WITHOUT the second, by design: no
# pid, no worktree, no branch. Every consumer that meant the second and
# said OPEN_STATES became wrong the day the queue landed, and one of them
# (`WorkerPool._is_dead`) wrote ORPHANED over queued records because
# `pid_alive(0)` is False.
#
# So: ask "is it unfinished?" with OPEN_STATES, and "should the kernel know
# about it?" with LIVE_STATES. A liveness check, a process count, a resume,
# a worktree measurement — all of those want LIVE_STATES.
LIVE_STATES = {SPAWNED, RUNNING, BLOCKED, IDLE}
# Every state whose story is over. `orphaned` belongs here even though
# nobody chose it: the task is not coming back on its own.
CLOSED_STATES = {FINISHED, FAILED, CANCELLED, ORPHANED, DONE}
# The two ways a task ends badly. Anything reading "did this die?" wants
# both — the crash fallback, the reviewer, the priority function.
DEAD_STATES = {FAILED, ORPHANED}
# CLOSED_STATES minus DONE: DONE is a `queue`d reminder checked off by the
# user directly (`mark_done`) — a second close step for it would be asking
# twice for the same action, so it never enters the attention queue.
ATTENTION_STATES = {FINISHED, FAILED, CANCELLED, ORPHANED}

_DIR = str(paths.home() / "tasks")


@dataclass
class TaskRecord:
    label: str                       # the human handle: "the auth one"
    # Short human-readable name, written AT SPAWN by the spawner — never
    # derived afterwards. Distinct from the label (a handle) and the
    # prompt (a brief). Empty on records from before this change; displays
    # fall back to the label, deliberately not a migration.
    title: str = ""
    prompt: str = ""
    # Work-queue fields. `executor` is "me" (a reminder that
    # never spawns) or one of the roles; role still sets the tier at
    # spawn. Queue order = priority band, then the user's explicit
    # sort_key within the band, then queued_at.
    executor: str = ""
    priority: str = "normal"         # low | normal | high
    queued_at: float = 0.0
    sort_key: float = 0.0            # persisted on manual reorder
    source: str = ""                 # externally-filed ("slack-watch")
    due: str = ""                    # display-only date; no scheduler yet
    # task-core-design.md step 1: the checkbox line's own id (an Obsidian
    # block reference stamped into the file, `uuid4().hex[:12]`), minted
    # once. Empty is legal — a plain reminder, a task filed with no
    # project, or any record written before this field existed and never
    # resolved by the backfill migration.
    task_line_id: str = ""
    # Finished is not acknowledged (board brief, part 4). The runtime
    # writes `finished`; ONLY a user action writes `seen_at` — opening
    # the task's detail, or retiring its finished notification. 0 = not
    # yet seen; the board draws the dot and sorts unseen first.
    seen_at: float = 0.0
    # The run that did the work, `<label>@<spawned_at>` — the archive's
    # own id, stamped at spawn so a finished task can deep-link straight
    # to its log instead of dumping the user at the archive list.
    run_id: str = ""
    status: str = SPAWNED
    session_id: str = ""             # the CLI session, for --resume
    # Bumped only on a change an old reader would misread; additive fields
    # are free because load() filters to known names.
    schema_version: int = 1
    # The OS-level truth validate-on-restore needs: is this process alive?
    # 0 = never recorded (records from before state/5).
    pid: int = 0
    # What the worktree was cut from. `--detach` worktrees carry no branch,
    # so without these two fields nothing says where the work came from.
    base_branch: str = ""
    base_commit: str = ""
    # Where the work GOES — the task's own branch, cut off the integration
    # branch at spawn (vori.branches). Persisted because a finished task
    # whose branch nobody recorded is a finished task nobody can merge; that
    # is the exact loss this field was added after.
    branch: str = ""
    # Observed at the last terminal transition, never a judgement:
    # `dirty_files` is what the harness could NOT commit (so: normally 0, and
    # a number here means go and look), `commits` is how far ahead of
    # base_commit the branch is, `harvest_note` is the one sentence saying
    # what the harness had to do.
    head_commit: str = ""
    dirty_files: int = 0
    commits: int = 0
    harvest_note: str = ""
    # Did the work REACH the integration branch — because merging is
    # delivery, and `seen_at`/`closed_at` (a person opening the card) is not
    # (vori/delivery.py). One of delivery.MERGED / UNMERGED /
    # EMPTY / UNKNOWN; empty means never checked, which reads the same as
    # UNKNOWN. Last-writer-wins and always re-derivable, so a stale value
    # costs one re-check, never a wrong claim.
    delivery: str = ""
    # The one sentence saying WHERE that verdict came from — the commit and
    # the branch it was read off. A verdict with no reason cannot be argued
    # with, and the whole point of this field is that a wrong answer stays
    # diagnosable; `taskctl delivery` prints it verbatim.
    delivery_note: str = ""
    # When `delivery` was last computed. Its own clock, not `updated_at`:
    # a re-check is not a state change and must never reset the record's
    # timestamp (see `save(touch=False)`), or a sweep would keep pushing the
    # board's "updated" column and nightwatch's grace window forward.
    delivery_at: float = 0.0
    # Which target branch proved a MERGED verdict (`delivery.verdict_branch`):
    # an integration branch ("merged to main") or the lane's own base branch
    # ("merged to release"). "" for every other state.
    delivery_branch: str = ""
    # How many comments the task carries (`TaskStore.add_comment`); the text
    # lives in `comments/<label>.jsonl` beside the record, so the slice and
    # card rows carry a number, not the thread.
    comment_count: int = 0
    # A category tag ("Personal", "Ginu"…), never a place: the task stays in
    # its project. `category_by` is "auto" (the janitor's guess) or "user"
    # (set by a person — never overwritten, and an empty `category` with
    # "user" means "deliberately untagged"). `category_checked_at` is when the
    # janitor last looked, tagged or not, so no record is asked about twice.
    category: str = ""
    category_by: str = ""
    category_checked_at: float = 0.0
    # The repository the worktree was actually cut from, resolved at harvest
    # (`delivery.repo_root_of`) while the worktree still exists — the one
    # field that still says which repo a task belongs to after the janitor
    # reaps that worktree. Spawn writes a guess; harvest writes the fact.
    repo: str = ""
    # Placement, written as fact at spawn (workspace-boundaries design §2.6).
    # All default "" so records from before this load unchanged. `store` is
    # "repo" | "desk"; `store_source` says which binding rule chose it;
    # `scope` / `workdir_rel` locate the lane inside the store; `repo_identity`
    # is the remote-style id and `repo_display` the short name shown on
    # cards; `reference_repo` is the linked repo a desk lane may READ.
    store: str = ""
    store_source: str = ""
    scope: str = ""
    workdir_rel: str = ""
    repo_identity: str = ""
    repo_display: str = ""
    reference_repo: str = ""
    # Placement INPUTS, as asked for — never results. Held on the record so a
    # queued task resolves where it runs at `run_queued` time, against the
    # links as they are then. `place_project` is a project slug that binds
    # where the lane runs without claiming a `tasks.md` line (a workflow
    # step's or trigger action's `project`); a line-bound task reaches its
    # project through `task_line_id` instead. `place_product`, `place_store`
    # and `place_repo` are `--product`, `--store` and `--repo` as given.
    place_project: str = ""
    place_product: str = ""
    place_store: str = ""
    place_repo: str = ""
    # Recorded the moment it is known, not at the end — the crash fallback
    # (read the transcript tail when no handover exists) depends on it.
    transcript_path: str = ""
    worktree_path: str = ""
    # `"ide"` for a VS Code tab's worker; empty for every lane. An `ide`
    # record lives in a folder the user already had open, so that folder goes
    # in `workdir` and `worktree_path` stays "" — every harvest, delivery and
    # reaper path keys on `worktree_path`, so leaving it empty switches them
    # all off by construction (design §3.2a).
    kind: str = ""
    workdir: str = ""
    # Where a lane was asked for from: `ide:<tab id>` when a VS Code chat tab
    # spawned it (design §3.2a), empty for every other lane. The tab id is
    # minted once and the record outlives the tab, so it still resolves after
    # the tab closes (vori/origin.py).
    origin: str = ""
    spawned_at: float = 0.0
    updated_at: float = 0.0
    # Why the process went away without a verdict (resume design §10):
    # `"shutdown"` (stamped by the session on a clean quit), `"reboot"` or
    # `"crash"` (decided by the boot-time reconcile, which is the only thing
    # that can tell). Empty on every record that was not interrupted, and
    # cleared again the moment the lane is resumed, so a stale stamp can never
    # explain a later death. `interrupted_at` is when it happened, as best
    # known — the stamp time, or the last time the record was written.
    interrupted_by: str = ""
    interrupted_at: float = 0.0
    # Fact fields for the priority function. Reported, never self-scored.
    blocked_since: float = 0.0
    question: str = ""               # what it is blocked on, verbatim
    # While RUNNING: what Ginu is checking for it — a permission it asked
    # for that Ginu, not the user, is judging (permission-modes design
    # §3.4). Not BLOCKED: BLOCKED means "waiting on you". Cleared on verdict.
    checking: str = ""
    # Paused on an engine's usage limit (vori/limitwatch.py). The status is
    # PARKED — open, conversation kept, no process — and these two say why
    # and until when, so the card can read "paused: usage limit, resumes
    # ~2:30". `resume_at` is the watcher's current best guess (epoch), moved
    # whenever it reschedules; both clear the moment the lane is resumed.
    paused_reason: str = ""
    resume_at: float = 0.0
    # The engine whose LOGIN stopped this lane (vori/loginwatch.py): set on a
    # QUEUED record that a spawn was held back on, and on a FAILED one that
    # died on a rejected credential. Cleared when the lane is started again.
    login_hold: str = ""
    # The answers a placement question (workspace-boundaries C2) takes, in
    # words a person reads. Non-empty only while a spawn is BLOCKED on
    # "which repo?" — such a record has no process, and is answered through
    # `WorkerPool.answer_placement`, never a live worker.
    question_options: list = field(default_factory=list)
    dependents: int = 0
    irreversible_pending: bool = False
    # The handover: what the worker said when it finished. The summariser
    # speaks a line derived from this; the full text is here for "details".
    result: str = ""
    summary: str = ""
    tool_uses: int = 0               # honest partial-state on cancellation
    # The tier this task runs on. Persisted so resume comes back on the same
    # model the task was priced for. Empty = the resolved worker default.
    model: str = ""
    # The reasoning effort that goes with `model` where the platform has the
    # axis (a VS Code tab picks a `(model, effort)` pair; Codex's gpt-6-astra
    # is two entries). Empty = none sent.
    effort: str = ""
    # User turns this record has had. A VS Code tab's platform is fixed once
    # it is above zero (a CLI session cannot be resumed by another CLI).
    ide_turns: int = 0
    # Per-task engine selection (dualstack). `platform` is the CLI this run
    # is ACTUALLY on — resolved once at spawn from the worker engine setting
    # (or the `--engine` override below) and persisted so a restart resumes
    # the same bridge rather than re-resolving against settings that may
    # have moved since. Empty on a QUEUED record: nothing has spawned yet,
    # so nothing has been decided. `platform_override` is the explicit
    # `--engine`/`--platform` a spawn or queue asked for — the per-task
    # escape hatch, secondary to the setting; empty means "follow it".
    # `platform_fallback` is set only when the resolved platform is NOT the
    # one asked for (override or setting unavailable), so a silent
    # Codex→Claude degrade is impossible to miss on the board.
    platform: str = ""
    platform_override: str = ""
    platform_fallback: str = ""
    # The model id an agent's own override chose (vori/agent_models.py),
    # resolved once at spawn and persisted so a resume sends the same one.
    # Empty = no override applied: `model` (the tier) decides, as before.
    # `model` keeps the tier even when this is set, so the effort still
    # comes from the tier the agent was defined at.
    agent_model: str = ""
    # The team role it was spawned under (vori.roles) — sets `model` at
    # spawn time and never drifts from it. Empty on records from before
    # roles existed; `roles.infer(model)` stands in for those.
    role: str = ""
    # The resolved agent's own slug (A1) — bindings should point at an id
    # that already exists, not the seed word in `role`. Empty on records
    # written before this field, and on any record whose word no longer
    # resolves; `_migrate_agent_slugs` backfills what it can at boot.
    agent: str = ""
    # Talk-while-coding, held HERE — a flag on the worker, never a
    # conversational standing instruction (the
    # structural fix for the hana leak). Off by default, set at spawn or
    # flipped mid-run by the `narrate` verb; flipping off also drops any
    # narration lines still queued for this task.
    narrate: bool = False
    # The attention queue: finished ≠ closed,
    # one level under finished ≠ seen. 0 = still sitting in the queue; else
    # `time.time()` at the one door out, `attention close`. `closed_note` is
    # required non-empty by that door — a close with nothing said is a
    # checkbox, not the follow-through the queue exists for.
    closed_at: float = 0.0
    closed_note: str = ""
    # The worker's own "there is something to act on" line — a second,
    # optional marker beside NEWS:, parsed the same way (`summarize.py`'s
    # `_FOLLOWUP_RE`). Reported, never invented by the harness: it decides
    # ORDER in the attention queue, never admission (§6 — rank, don't
    # filter every terminal task enters regardless of this field).
    follow_up: str = ""
    # How many trigger hops filed this task (`vori/extensions/trigger_action.py`,
    # Extensions §3.4.2). 0 for anything not trigger-filed, or for a trigger's
    # first hop. A `task_finished` trigger reacting to THIS task's completion
    # fires its next action one hop deeper — read this field back to compute
    # it — and `CFG.TRIGGER_CHAIN_MAX` refuses once it climbs too high.
    chain_depth: int = 0
    # Session continuity. `done_at` is
    # when the task transitioned to its terminal done state; `reported_at` is
    # when its result was witnessed; both 0 means unset.
    done_at: float = 0.0
    reported_at: float = 0.0
    # unified-state R9 §9.2. Three clocks that all sound like "the end" and
    # are three different facts; nothing may stand in for another.
    #
    #   terminal_at  WHEN the status became terminal. Written by
    #                `TaskStore.save`, once per terminal life (below).
    #                Deliberately status-BLIND: a cancel, a failure, an
    #                orphaning and a ticked reminder all end a story, and
    #                the difference between them is `status`, which is
    #                already there. Asking "how did it end" of a timestamp
    #                is what made `done_at` ambiguous in the first place.
    #   done_at      THE REAPER PROVED IT AND CLEANED UP. Reaper-only
    #                (`janitor.done_event`, plus `mark_done` for a ticked
    #                `me` reminder that never reaches the reaper at all).
    #                `vori/delivery.py:43` — "done_at IS PROOF" — and
    #                `delivery.verdict` short-circuits on it, so a
    #                `done_at` set by anything else claims a verdict
    #                nobody earned. This is why R9's terminal clock could
    #                not simply be `done_at`.
    #   reaped_at    `done_event` HAS RUN for this record. Its run-once
    #                guard, and nothing else's: it used to guard on
    #                `done_at`, which conflated "the reaper ran" with "the
    #                reaper proved delivery" and made the two impossible
    #                to separate. Set at the TOP of `done_event`'s body;
    #                `done_at` is still set last, after `delivery.stamp`.
    #
    # NO BACKFILL (§9.4): there is no honest source for the 41 live / 292
    # archived records that were already terminal when this landed, so they
    # carry `terminal_at: 0` forever. Every reader must render 0 as *no
    # time* — never the epoch, never `updated_at`. A reader wanting a
    # best-available time may write `terminal_at or done_at`, which is an
    # explicit fallback between two fields that each mean something.
    terminal_at: float = 0.0
    reaped_at: float = 0.0
    # Which stream owns this task (session-continuity §C). `stream_source` says
    # how it got there: "default" if unspecified at spawn, "explicit" if
    # `--stream` was used, "" if predates this feature.
    stream: str = ""
    stream_source: str = ""
    # Lane reuse (vori/lane_reuse.py): how many times a follow-up `send`
    # reopened this lane after it finished, and when the last one did. Never
    # cleared — the board's "Resumed" word reads them while the lane runs.
    resumed_count: int = 0
    resumed_at: float = 0.0

    def touch(self) -> None:
        self.updated_at = time.time()


def _slug(label: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    return s or "task"


# Archive retention (archive-history: a label can now own many runs, not
# one). A flat global cap alone lets one busy label — or one busy agent
# spanning many labels — evict every OTHER label's history just by
# re-running often enough. Three independent caps, each answering a
# different starvation question, oldest-mtime-first within each:
#
#   PER_LABEL_CAP = 20   Product copy has quoted "last 20 runs per
#                        template" since the Agents info panel shipped,
#                        before the archive could actually hold more than
#                        one run per label. This is the change that finally
#                        makes that number true rather than aspirational,
#                        so it is the number kept.
#   PER_AGENT_CAP = 100  Five labels' worth of full per-label history for
#                        one agent. An agent reused across many one-off
#                        labels (each already bounded to 20 on its own)
#                        could otherwise still keep growing without limit
#                        just by varying the label; this is the fence for
#                        that case. Only applied to records that carry
#                        `agent` — a plain reminder or unassigned task
#                        never competes for this budget.
#   GLOBAL_CAP = 500     The old flat cap's replacement, kept as a
#                        backstop on total disk and parse cost —
#                        `archived()` reads every file in the directory —
#                        sized so it only bites when the two caps above are
#                        themselves being hit across many different labels
#                        or agents at once, not in ordinary single-label use.
_PER_LABEL_CAP = 20
_PER_AGENT_CAP = 100
_GLOBAL_CAP = 500


def _prune_archive(archive_dir: str) -> None:
    """Apply the three caps above to whatever is on disk right now.

    Each file is read once (mtime, `label`, `agent`) to build one flat list,
    which is then filtered three separate times — per label, per agent,
    globally — and every file any pass wants gone is removed, once, after
    all three have voted. Nothing here queues its own removal; a corrupt or
    unreadable file is skipped rather than guessed about, same discipline
    as `TaskStore.all()`."""
    try:
        names = [n for n in os.listdir(archive_dir) if n.endswith(".json")]
    except OSError:
        return
    entries = []   # (mtime, path, label, agent), oldest first once sorted
    for name in names:
        path = os.path.join(archive_dir, name)
        try:
            mtime = os.path.getmtime(path)
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        entries.append((mtime, path, str(data.get("label") or ""),
                        str(data.get("agent") or "")))
    entries.sort(key=lambda e: e[0])

    doomed: set[str] = set()

    def _cap_groups(key_fn, cap: int) -> None:
        groups: dict[str, list] = {}
        for e in entries:
            key = key_fn(e)
            if key:
                groups.setdefault(key, []).append(e)
        for rows in groups.values():
            if len(rows) > cap:
                doomed.update(e[1] for e in rows[:-cap])

    _cap_groups(lambda e: e[2], _PER_LABEL_CAP)
    _cap_groups(lambda e: e[3], _PER_AGENT_CAP)

    remaining = [e for e in entries if e[1] not in doomed]
    if len(remaining) > _GLOBAL_CAP:
        doomed.update(e[1] for e in remaining[:-_GLOBAL_CAP])

    for path in doomed:
        try:
            os.remove(path)
        except OSError:
            pass


# Loads tolerate unknown keys — a record written by a newer vori must not
# crash an older one, and one written by an older vori (missing keys) gets
# the dataclass defaults. TaskRecord(**data) gave neither guarantee.
_KNOWN_FIELDS = {f.name for f in fields(TaskRecord)}


def _from_dict(data: dict) -> TaskRecord:
    return TaskRecord(**{k: v for k, v in data.items() if k in _KNOWN_FIELDS})


def _copy_record(rec: TaskRecord) -> TaskRecord:
    """A private copy: shallow, with the (few) list/dict fields copied too."""
    new = copy.copy(rec)
    for k, v in vars(new).items():
        if isinstance(v, (list, dict, set)):
            setattr(new, k, copy.copy(v))
    return new


# The state layer's ear. Every material change to a record lands on disk
# via save() — the registry discipline — so one hook here gives every
# listener complete coverage without touching a dozen call sites, and it
# fires for EVERY store instance (the pool's, the janitor's), which is
# exactly why it is module-level and not per-store.
# A LIST, not a slot (task-core-design.md, step 3). It was one slot for as
# long as there was one listener — the pool, carrying news to the agents
# slice — and a second claimer would have silently displaced the first,
# which is the same failure as two subsystems claiming one state pen
# (memory_meta claimed twice, Work half-booted). The session's
# tasks.md renderer is that second listener.
_record_saved: list = []    # list[Callable[[TaskRecord, str], None]]
on_record_removed = None    # Callable[[str], None] | None


def register_record_saved(fn) -> None:
    """Listen to every save. `fn(rec, previous)` — `previous` is the status
    on disk BEFORE this save, "" for a record that is new, which is the
    only way a listener can tell "just became finished" from "is finished"
    and so the only way it can act once rather than on every later save.

    Registering the same listener twice is a no-op: it fires once, not
    twice. (Bound methods of the same object compare equal, so a re-boot
    that re-registers the same method does not double up either.)"""
    if fn is None or fn in _record_saved:
        return
    _record_saved.append(fn)


def unregister_record_saved(fn) -> None:
    """Stop listening. Unregistering something that was never registered is
    not an error — a teardown path must not have to remember whether the
    boot path got far enough to register."""
    try:
        _record_saved.remove(fn)
    except ValueError:
        pass


class TaskStore:
    """The on-disk registry. Every mutation lands on disk before it returns."""

    def __init__(self, root: str | None = None) -> None:
        self.root = root or _DIR
        os.makedirs(self.root, exist_ok=True)
        # name -> ((mtime_ns, size, ino), TaskRecord). Keyed on the file's
        # own stat, never on our writers, so a write by any store instance,
        # the janitor or a hand edit is seen: atomic replace changes the
        # inode and mtime. See all().
        self._all_cache: dict = {}
        # Saves of one record come from several threads (the turn waiter and
        # the caller that just sent). Without this the record is serialised
        # before the write, so a slower disk lets an older snapshot land last.
        self._save_lock = threading.Lock()

    def _path(self, label: str) -> str:
        return os.path.join(self.root, f"{_slug(label)}.json")

    def _archive_path(self, key: str) -> str:
        return os.path.join(self.root, "archive", f"{_slug(key)}.json")

    # -- comments (tasks-board design §7) -----------------------------------
    # One JSONL file per task beside the record: rows {id, at, by, text}.
    # They follow the record into the archive (filed under the run's archive
    # key) and are removed with `remove`.

    COMMENT_MAX = 4000

    def _comments_path(self, label: str) -> str:
        return os.path.join(self.root, "comments", f"{_slug(label)}.jsonl")

    def _archived_comments_path(self, key: str) -> str:
        return os.path.join(self.root, "archive", "comments",
                            f"{_slug(key)}.jsonl")

    @staticmethod
    def _read_comments(path: str) -> list[dict]:
        out: list[dict] = []
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue    # a torn line must not hide the others
                    if isinstance(row, dict):
                        out.append(row)
        except OSError:
            pass
        return out

    def comments(self, label: str, run_id: str = "") -> list[dict]:
        """The task's comments, oldest first. A live record's file first;
        for a closed run `run_id` reads the copy that moved with it into the
        archive."""
        rows = self._read_comments(self._comments_path(label))
        if not rows and run_id:
            rows = self._read_comments(self._archived_comments_path(run_id))
        return rows

    def add_comment(self, label: str, text: str,
                    by: str = "user") -> tuple[bool, str, dict | None]:
        """Append one comment to a LIVE record (open or closed but not yet
        archived). (ok, why, row). Empty text refuses; text is capped."""
        text = (text or "").strip()
        if not text:
            return False, "a comment needs some text", None
        if len(text) > self.COMMENT_MAX:
            return False, (f"a comment is at most {self.COMMENT_MAX} "
                           "characters"), None
        rec = self.load(label)
        if rec is None:
            return False, f"no task {label!r}", None
        row = {"id": uuid.uuid4().hex[:12], "at": time.time(),
               "by": (by or "user").strip() or "user", "text": text}
        path = self._comments_path(label)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        # The count is re-derived from the file, so a stale writer that
        # overwrote the record heals on the next comment.
        rec.comment_count = len(self._read_comments(path))
        self.save(rec, touch=False)
        return True, "commented", row

    def set_category(self, label: str, category: str) -> tuple[bool, str]:
        """A person's tag. Wins over the janitor for good; "" clears it."""
        category = (category or "").strip()
        if category and category not in categories():
            return False, (f"unknown category {category!r} — one of "
                           f"{', '.join(categories())}")
        rec = self.load(label)
        if rec is None:
            return False, f"no task {label!r}"
        rec.category, rec.category_by = category, "user"
        rec.category_checked_at = time.time()
        self.save(rec, touch=False)
        return True, "tagged" if category else "tag cleared"

    def _archive_key(self, rec: TaskRecord) -> str:
        """The archive filename stem for THIS run: `run_id` when the record
        has one (every record spawned since workers.py stamped it), the
        label otherwise. Two runs of the same label get two files because
        their `run_id`s differ — the whole point (archived history, not a
        single latest-run slot)."""
        return rec.run_id or rec.label

    def _existing_archive_path(self, rec: TaskRecord) -> str | None:
        """Where THIS RUN's archived file actually sits, if it exists.

        The run_id-keyed path first, then the bare-label path — every file
        written before this feature shipped is label-keyed regardless of
        whether the record's own `run_id` field happens to be set, because
        the old `archive()` never consulted it. Reading both is how those
        files keep loading with no rename and no migration.

        The label fallback is only taken when the file on disk is the SAME
        run: it is read and its `run_id` compared. Without that check the
        fallback answers "yes, archived" for a legacy file belonging to an
        EARLIER run of the same label, which is precisely what re-running a
        label is now allowed to do. A file too corrupt to parse is treated
        as not this run — the caller's other guards (`_status_on_disk`, the
        live path) still apply, and guessing is worse than declining."""
        if rec.run_id:
            by_run = self._archive_path(rec.run_id)
            if os.path.exists(by_run):
                return by_run
        by_label = self._archive_path(rec.label)
        if not os.path.exists(by_label):
            return None
        try:
            with open(by_label, encoding="utf-8") as f:
                on_disk = str(json.load(f).get("run_id") or "")
        except (OSError, ValueError):
            return None
        return by_label if on_disk == rec.run_id else None

    def _status_on_disk(self, label: str) -> str:
        """What the last writer left, "" if this record is new. Read before
        every save so the transition log can name a real `from` state
        without any caller having to remember to pass one."""
        try:
            with open(self._path(label), encoding="utf-8") as f:
                return str(json.load(f).get("status") or "")
        except Exception:
            return ""

    def save(self, rec: TaskRecord, reason: str = "", *,
             touch: bool = True, unarchive: bool = False) -> None:
        """Write the record, and log the transition if this save is one.
        `reason` is free text for the log only — never stored on the record.
        It is how a row says *why* a status changed, which is the whole
        difference between "failed" and "relabelled failed by a clock that
        should not have been running".

        `touch=False` skips the clock reset — for a backfill that rewrites a
        field without the record having lived through anything, like the
        agent/project migrations. A backfill is not a state change and must
        not claim to be one.
        A record that exists in `archive/` but not live is history, not a
        live binding: writing it
        here would un-archive it as a side effect of whatever the caller
        actually meant to do. Refused unless `unarchive=True` — an explicit
        verb a person asks for, not a side effect of a backfill.
        """
        live_path = self._path(rec.label)
        # Keyed on THIS run's own identity, not the label: a label whose
        # PREVIOUS run is archived must still be free to spawn a new one
        # under the same name — that is the feature, not the bug the guard
        # exists to catch. It has to go through `_existing_archive_path`
        # rather than `_archive_path(_archive_key(rec))`, because every one
        # of the ~200 files already in the archive is label-keyed while its
        # record carries a run_id: matching on the run_id path alone would
        # miss all of them and let a boot backfill un-archive the lot,
        # which is the bug bootfix closed (§4 of the boot-rewrite notes).
        if (not unarchive and not os.path.exists(live_path)
                and self._existing_archive_path(rec) is not None):
            tasklog.write({"kind": "save-refused", "label": rec.label,
                           "reason": "would resurrect an archived record"})
            return
        with self._save_lock:
            previous = self._status_on_disk(rec.label)
            if touch:
                rec.touch()
            # R9's terminal clock (unified-state §9.3). `save` is the only place
            # this can live: every material change lands here (the registry
            # discipline the listener fan-out below already relies on), so no
            # transition can slip past it, and it costs one set-membership test
            # on the open path.
            #
            # TWO DEVIATIONS from §9.3's literal code
            # (`if rec.status in CLOSED_STATES and not rec.terminal_at:`), both
            # in service of §9.4's rule that 0 means *no time* and is never to be
            # faked. Flagged here and pinned by tests rather than done quietly.
            #
            # 1. `previous not in CLOSED_STATES` — only the save that MAKES the
            #    transition may stamp. Without it, the 41 live records that were
            #    already terminal when this landed get stamped with `now` the
            #    next time anything saves them (a delivery re-check, an
            #    `attention close`, a harvest note) — which is an accidental
            #    backfill with a fabricated time, the precise thing §9.4 refuses.
            #    With it they stay 0, honestly, forever. A brand-new record
            #    (`previous == ""`) still stamps, and so does a re-open that
            #    ends again.
            # 2. The `elif` — a record CAN leave a terminal status:
            #    `repair_queue_orphans` drags ORPHANED back to QUEUED, and an
            #    unarchive-and-retry does the same by hand. Without the clear,
            #    that record's NEXT ending would report the PREVIOUS one's time.
            #    So `terminal_at` means "when this record's CURRENT story ended",
            #    and is 0 while it has not ended.
            #
            # `not rec.terminal_at` stays as the belt: set-once is the contract,
            # and it should not depend on the disk read being right.
            #
            # A move BETWEEN terminal statuses (failed → cancelled) does not
            # re-stamp. Relabelling how a story ended is not a second ending.
            if rec.status in CLOSED_STATES:
                if not rec.terminal_at and previous not in CLOSED_STATES:
                    rec.terminal_at = time.time()
            elif rec.terminal_at:
                rec.terminal_at = 0.0
            disk.write_json_atomic(live_path, asdict(rec))
            if previous != rec.status:
                tasklog.record(rec, previous, reason)
        # Every listener, in registration order, each one fenced off from
        # the others: bookkeeping must never cost the registry, and one
        # listener's bug must never cost another listener's news. Iterated
        # over a snapshot so a listener that registers or unregisters
        # during the fan-out cannot change the list underneath it.
        for cb in list(_record_saved):
            try:
                cb(rec, previous)
            except Exception:
                pass

    def save_archived(self, rec: TaskRecord) -> None:
        """Rewrite a record IN the archive. No touch(): history's clock is
        the clock it stopped at. No hooks: the live slice does not hold this
        record. Never creates an archive entry that doesn't already exist —
        that would make this a second way into the live directory's twin.

        Looks the record up by `_existing_archive_path` rather than assuming
        `_archive_key`'s path, because a record handed back by `archived()`
        may still be sitting under its old label-keyed filename."""
        path = self._existing_archive_path(rec)
        if path is None:
            return
        disk.write_json_atomic(path, asdict(rec))

    def load(self, label: str) -> TaskRecord | None:
        try:
            with open(self._path(label), encoding="utf-8") as f:
                return _from_dict(json.load(f))
        except Exception:
            return None

    def all(self) -> list[TaskRecord]:
        """Every live record. Parsed once per file *version*: a file is
        re-read only when its (mtime_ns, size, inode) changed, because the
        attention tick calls this every 2 s and 500 records is 8 MB of JSON.
        Returns copies, so a caller that mutates a record without saving it
        cannot poison the next caller."""
        cache = self._all_cache
        out = []
        seen = set()
        with os.scandir(self.root) as it:
            entries = sorted((e for e in it if e.name.endswith(".json")),
                             key=lambda e: e.name)
        for e in entries:
            name = e.name
            try:
                st = e.stat()
            except OSError:
                continue            # vanished between scandir and stat
            key = (st.st_mtime_ns, st.st_size, st.st_ino)
            hit = cache.get(name)
            if hit is not None and hit[0] == key:
                rec = hit[1]
            else:
                try:
                    with open(e.path, encoding="utf-8") as f:
                        rec = _from_dict(json.load(f))
                except Exception:
                    cache.pop(name, None)
                    continue        # a corrupt record must not hide the others
                cache[name] = (key, rec)
            seen.add(name)
            out.append(_copy_record(rec))
        for gone in [n for n in cache if n not in seen]:
            del cache[gone]
        return out

    def open_tasks(self) -> list[TaskRecord]:
        """Everything unfinished, queue included — the "what is on my plate"
        question. Callers asking about PROCESSES want `live_tasks()`."""
        return [r for r in self.all() if r.status in OPEN_STATES]

    def live_tasks(self) -> list[TaskRecord]:
        """Unfinished AND expected to have a process. The set a liveness
        check, a worker-cap count or a resume may safely be pointed at."""
        return [r for r in self.all() if r.status in LIVE_STATES]

    def archive(self, label: str) -> None:
        """Move a terminal-status record into `<root>/archive/` (ruling R2):
        the Archived tab promises history, so pruning must stop meaning
        deleting.

        Filed under `_archive_key` (the run's own `run_id`, falling back to
        the label for a run_id-less legacy record) rather than the bare
        label — re-running the same label used to `os.replace` straight
        over its previous archive entry, so only the latest run per label
        ever survived. Keying on the run is what makes that history real.

        Retention is `_prune_archive`'s job (per-label/per-agent/global
        caps, see there) — this call just files the run and lets pruning
        run after. Fires the removed hook: the LIVE slice drops the record;
        the archive is read on demand."""
        src = self._path(label)
        if not os.path.exists(src):
            return
        rec = self.load(label)
        key = (rec.run_id if rec else "") or label
        archive_dir = os.path.join(self.root, "archive")
        os.makedirs(archive_dir, exist_ok=True)
        try:
            os.replace(src, self._archive_path(key))
        except OSError:
            return
        cpath = self._comments_path(label)
        if os.path.exists(cpath):
            try:
                os.makedirs(os.path.dirname(self._archived_comments_path(key)),
                            exist_ok=True)
                os.replace(cpath, self._archived_comments_path(key))
            except OSError:
                pass
        _prune_archive(archive_dir)
        cb = on_record_removed
        if cb is not None:
            try:
                cb(label)
            except Exception:
                pass

    def archived(self) -> list[TaskRecord]:
        archive_dir = os.path.join(self.root, "archive")
        out = []
        try:
            names = sorted(os.listdir(archive_dir), reverse=True)
        except OSError:
            return []
        for name in names:
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(archive_dir, name), encoding="utf-8") as f:
                    out.append(_from_dict(json.load(f)))
            except Exception:
                continue
        return out

    def archived_list(self) -> list[TaskRecord]:
        """The Archive tab's own list: `archived()` plus every closed run
        still sitting live (the janitor only archives after
        `JANITOR_PRUNE_H` hours) — a task that finished a minute ago must
        resolve its `?log=<run_id>` deep link today, not after the sweep.
        A `queued` record ticked `done` is a reminder, not a run, and never
        appears here.

        Deduped by run — `run_id`, falling back to the label for a
        run_id-less legacy record — not by label alone: a label can now own
        several archived runs, and label-only dedup would show only the
        first one back."""
        rows = self.archived()
        seen = {r.run_id or r.label for r in rows}
        for r in self.all():
            key = r.run_id or r.label
            if (r.status in CLOSED_STATES and r.status != DONE
                    and r.spawned_at and key not in seen):
                rows.append(r)
        return rows

    def history_list(self) -> list[TaskRecord]:
        """History's own query (T2.1) — `archived_list()` widened for a
        surface that wants everything closed, ticked reminders included.

        `archived_list()` deliberately excludes `DONE`: the Archive tab
        promises runs, and a ticked `me` reminder never ran
        (`scripts/test_task_archive.py`'s "a done reminder is not a run").
        History makes the opposite promise — every closed record, spawned
        or not — so this is a second query rather than a relaxed
        `archived_list()`: narrowing the Archive tab's own contract would
        be the fix moving, not landing (design §6/§8.1).

        Same dedup as `archived_list()` (by `run_id`, falling back to the
        label), except a `DONE` record is admitted on status alone —
        `mark_done` never sets `spawned_at`, so the `r.spawned_at` guard
        that gates every other closed status here would silently exclude
        it right back out."""
        rows = self.archived()
        seen = {r.run_id or r.label for r in rows}
        for r in self.all():
            key = r.run_id or r.label
            if key in seen:
                continue
            if r.status == DONE or (r.status in CLOSED_STATES and r.spawned_at):
                rows.append(r)
                seen.add(key)
        return rows

    def find_closed(self, run_id: str) -> TaskRecord | None:
        """A single record from `archived_list()`'s own set, by the id
        that set is opened with — the log overlay opening one run
        (remote-state-transport design §6.3) does not fetch all of it to
        find one. Same key `vori-web`'s `runId()` computes client-side
        (`AgentsScreen.tsx`): `run_id`, falling back to `label@spawned_at`
        for a run_id-less legacy record — the archive's own dedup key
        (`run_id or label` alone) is not enough here because it is not
        what the client asks for."""
        for r in self.archived_list():
            key = r.run_id or f"{r.label}@{int(r.spawned_at or 0)}"
            if key == run_id:
                return r
        return None

    def remove(self, label: str) -> None:
        try:
            os.remove(self._path(label))
        except FileNotFoundError:
            pass
        try:
            os.remove(self._comments_path(label))
        except OSError:
            pass
        cb = on_record_removed
        if cb is not None:
            try:
                cb(label)
            except Exception:
                pass

    def unique_label(self, wanted: str) -> str:
        """`auth`, then `auth-2`, `auth-3` — never silently overwrite a task."""
        if not os.path.exists(self._path(wanted)):
            return wanted
        n = 2
        while os.path.exists(self._path(f"{wanted}-{n}")):
            n += 1
        return f"{wanted}-{n}"


# -- repair: queued records orphaned by a liveness check ----------------------


def no_process_evidence(rec: TaskRecord) -> bool:
    """Nothing on this record says a process ever existed for it.

    `spawn` stamps `spawned_at` before it starts anything, so every record
    that ever reached SPAWNED carries it even if the pid was never
    recorded — which means this can only be true of a record that was never
    born. What a liveness check must refuse to pass judgement on.
    """
    return not rec.pid and not rec.spawned_at and not rec.worktree_path


def was_never_born(rec: TaskRecord) -> bool:
    """`no_process_evidence`, and it got here from the queue.

    The exact shape `queue_task` writes and nothing else does. A REAL
    orphan always has a pid or a worktree — that is what made it observable
    as dead — so this predicate cannot match one, which is what makes it
    safe to repair on.
    """
    return no_process_evidence(rec) and rec.queued_at > 0


def in_attention_queue(rec: TaskRecord) -> bool:
    """A terminal task nobody has closed.
    Rank, don't filter (resolved as a third
    option beyond the spec's A/B): EVERY terminal task enters — a
    verification task that correctly changed nothing revealed a real stale
    board entry the night this was written, and a filter keyed on the
    worker's own words would have hidden exactly that. `closed_at` is the
    one door out (`attention_close`); ordering the noise out of the way is
    `policy.attention_rank`'s job, not admission's.

    DONE is excluded via `ATTENTION_STATES` (see its comment). A task
    cancelled before it ever ran (`was_never_born`) has nothing to review by
    construction and is excluded regardless.
    """
    if rec.closed_at or rec.status not in ATTENTION_STATES:
        return False
    if was_never_born(rec):
        return False
    return True


def outcome(rec) -> str:
    """One word for where a task stands, decided here and shown unchanged on
    cards, rows, the detail and History — the browser never re-derives it.

    queued, running, paused, blocked while open; once finished, what the
    delivery verdict says: awaiting_review (branch work in no target),
    merged_release (landed in a target that is not an integration branch —
    its base branch), merged_main, no_changes, or finished when the merge
    state cannot be told. failed, cancelled, orphaned as they are; done is a
    ticked reminder. A merged verdict with no recorded `delivery_branch`
    (written before the field) reads merged_main: `verdict`'s `done_at`
    shortcut means proved against an integration branch."""
    get = (rec.get if isinstance(rec, dict)
           else lambda k, d=None: getattr(rec, k, d))
    status = get("status", "")
    if status == QUEUED:
        return "queued"
    if status in (SPAWNED, RUNNING, IDLE):
        # a lane a follow-up reopened after it finished (lane reuse)
        return "resumed" if get("resumed_count", 0) else "running"
    if status == PARKED:
        return "paused"
    if status == BLOCKED:
        return "blocked"
    if status == DONE:
        return "done"
    if status in (FAILED, CANCELLED, ORPHANED):
        return status
    if status != FINISHED:
        return "finished"
    state = get("delivery", "") or ""
    if state == "unmerged":
        return "awaiting_review"
    if state == "empty":
        return "no_changes"
    if state == "merged":
        from . import delivery as _delivery
        via = (get("delivery_branch", "") or "").strip()
        if via and via not in _delivery.integration_branches():
            return "merged_release"
        return "merged_main"
    return "finished"


#: `history_list`'s `status` filter vocabulary -> the `outcome` words it
#: admits. `failed` is both ways a run dies (failed, orphaned); cancelled is
#: a choice, not a failure, and has no filter of its own.
HISTORY_STATUS_FILTERS = {
    "awaiting_review": ("awaiting_review",),
    "merged": ("merged_release", "merged_main"),
    "failed": ("failed", "orphaned"),
    "reminders": ("done",),
}


def categories() -> list[str]:
    """The category list (`TASK_CATEGORIES`, comma separated, in order)."""
    from .config import CFG
    seen: list[str] = []
    for c in str(CFG.TASK_CATEGORIES or "").split(","):
        c = c.strip()
        if c and c not in seen:
            seen.append(c)
    return seen


def filter_category(views: list[dict], wanted) -> list[dict]:
    """Keep views tagged with one of `wanted` (comma list). `none` matches
    untagged. Empty means no filter."""
    want = {w.strip() for w in str(wanted or "").split(",") if w.strip()}
    if not want:
        return views
    return [v for v in views
            if (v.get("category") or "none") in want]


def filter_history(views: list[dict], status) -> list[dict]:
    """Keep the record views whose `outcome` matches `status` (one word or a
    comma list from `HISTORY_STATUS_FILTERS`). Empty means no filter. An
    unknown word raises ValueError rather than widening to everything."""
    wanted = [w.strip() for w in str(status or "").split(",") if w.strip()]
    if not wanted:
        return views
    allowed: set[str] = set()
    for w in wanted:
        if w not in HISTORY_STATUS_FILTERS:
            raise ValueError(
                f"unknown status {w!r} — one of "
                f"{', '.join(HISTORY_STATUS_FILTERS)}")
        allowed.update(HISTORY_STATUS_FILTERS[w])
    return [v for v in views if v.get("outcome") in allowed]


def needs_you(rec: TaskRecord) -> bool:
    """Does this record belong on the bell — is a person actually owed here?

    SUPERSEDED as the bell's admission (decision 0041): the bell now shows
    attention items someone raised as an action, and a finished lane never
    reaches it. Only the migration (`attention_migrate`) and the blocked-lane
    projection still read this verdict.
    Not `in_attention_queue`. That admits every terminal task on purpose
    (rank, don't filter) because the spoken queue and `taskctl attention`
    exist to make sure nothing is forgotten. The bell is a different
    promise: it holds only what genuinely needs them, and a routine finish
    is not that — a card per finished lane was noise.
    Admitted, and nothing else:
      - BLOCKED — waiting on a person, a permission or a question in words
        (decision 0033: waiting has no clock, so neither does this).
      - FAILED / ORPHANED — a death needs a decision; a record cancelled
        out of the queue before it ever ran (`was_never_born`) does not.
      - FINISHED / CANCELLED that left something behind for a human: the
        worker's own FOLLOW-UP line, or files the harvest could not commit.
    A clean finish, a bare cancel (someone chose it), and DONE (the user ticked
    it themselves) never are. Read state (`seen_at`/`closed_at`) is not
    decided here — the bell's own read/unread handles that.
    """
    if rec.status == BLOCKED:
        return True
    if rec.status in DEAD_STATES:
        return not was_never_born(rec)
    if rec.status in (FINISHED, CANCELLED):
        return bool(rec.follow_up) or rec.dirty_files > 0
    return False


def needs_attention(store: TaskStore) -> list[TaskRecord]:
    """Everything finished and unclosed — the same non-answer `open_tasks()`
    gives for "what's unfinished," one predicate further. Unsorted, like its
    siblings; `attention_ranked` is the ordered view."""
    return [r for r in store.all() if in_attention_queue(r)]


def attention_ranked(store: TaskStore) -> list[TaskRecord]:
    """`needs_attention`, ordered: a real signal (a dead state, an
    uncommitted worktree, the worker's own FOLLOW-UP) first; a clean finish
    with nothing to review last, where clearing it is a one-word close."""
    from . import policy

    return sorted(
        needs_attention(store),
        key=lambda r: policy.attention_rank(
            status=r.status, dirty_files=r.dirty_files,
            follow_up=r.follow_up, updated_at=r.updated_at))


def repair_queue_orphans(store: TaskStore) -> list[str]:
    """Undo the corruption: ORPHANED written over QUEUED.

    `WorkerPool._is_dead` read OPEN_STATES as "has a process", asked the
    kernel about `pid = 0`, and wrote a death verdict for every queued
    record the first time anything listed the board. One field was hit —
    `status` — and every door out of the queue (`run_queued`, `mark_done`,
    `reorder_queued`) is gated on it, so the record was bricked with its
    whole payload intact.

    Runs on boot rather than by hand because every machine that ever ran a
    `taskctl list` has the same damage. Idempotent: once the cause is fixed
    nothing new matches, and the transitions are logged so
    `~/.vori/task-log.jsonl` records the repair instead of quietly
    disagreeing with itself.
    """
    repaired = []
    for rec in store.all():
        if rec.status != ORPHANED or not was_never_born(rec):
            continue
        rec.status = QUEUED
        store.save(rec, reason=("repair: never had a process to lose — "
                                "orphaned by the OPEN_STATES liveness bug"))
        repaired.append(rec.label)
    return repaired


# -- the incremental note -----------------------------------------------------
# "Where we left off", written DURING the session — after decisions, after
# completions — never at exit, because end-of-session writing fails exactly
# when it is needed most: a crash. The literature calls the pattern
# write-before-compaction.

_NOTE = str(paths.state() / "runtime/session.md")
_NOTE_MAX_LINES = 200


def note(line: str) -> None:
    """Append one durable line. Bounded, timestamped, never raises."""
    from .config import CFG
    if CFG.INCOGNITO:
        return                      # state/16: the session leaves no note
    line = " ".join(line.split())
    if not line:
        return
    try:
        os.makedirs(os.path.dirname(_NOTE), exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M")
        lines = []
        if os.path.exists(_NOTE):
            with open(_NOTE, encoding="utf-8") as f:
                lines = f.read().splitlines()
        lines.append(f"- {stamp} — {line}")
        disk.write_text_atomic(_NOTE, "\n".join(lines[-_NOTE_MAX_LINES:]) + "\n")
    except Exception:
        pass                       # the note is a convenience, never a crash


def note_tail(n: int = 8) -> list[str]:
    try:
        with open(_NOTE, encoding="utf-8") as f:
            return f.read().splitlines()[-n:]
    except Exception:
        return []


def note_age() -> float:
    """Seconds since the note was last written, or infinity."""
    try:
        return time.time() - os.path.getmtime(_NOTE)
    except Exception:
        return float("inf")
