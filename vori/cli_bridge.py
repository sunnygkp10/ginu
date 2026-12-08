"""The brain, unchanged.

One long-lived `claude` process in bidirectional stream-json mode. We spawn it
once and keep it for the whole voice session, so every turn after the first
skips the ~2.5 s startup and auth handshake.

Protocol details are in docs/phase0-stream-protocol.md — all verified against
the installed CLI rather than taken from documentation.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional

from .config import CFG
from . import ui
from . import winproc
# The redaction function only — never the module (test_account_session_
# isolation.py, ID-7 §2): this file is on the voice loop's no-keychain-
# handle list, and importing `vori.storage.secrets` itself, even under an
# alias, reads as holding one. `redact` cannot reach a keychain value in
# either direction — it is pure text substitution against token-shaped
# patterns — which is exactly the "imports the failure type, not the
# getter" distinction that test draws.
from .storage.secrets import redact


@dataclass
class Turn:
    """One complete reply, assembled from the event stream."""
    text_blocks: list[str]
    tool_calls: list[tuple[str, dict]]
    is_error: bool = False
    # True when the turn ended because we interrupted it, not because it broke.
    # The CLI reports both as is_error, so they have to be told apart here.
    was_interrupted: bool = False
    # -- identity (the false-finish race) -----------------------
    # A turn is a THING, not "whatever the bridge is doing right now". `seq`
    # is its id, handed out by `send`, and it exists so a waiter can name the
    # turn it is waiting on instead of reading `self._current` when it wakes
    # and hoping that is still the same object. It is also what makes a stale
    # waiter legible in a log line rather than invisible.
    seq: int = 0
    # Set by `send` on the turn it REPLACES. A mid-run send interrupts the
    # turn in flight and installs a fresh empty one; anyone waiting on the
    # old turn wakes to a bridge whose current turn is not theirs. Before
    # this flag existed they read the new, empty Turn — no text, no error,
    # not interrupted — and the worker layer scored that as a clean finish
    # with no handover. Marked here, so being superseded is a fact about the
    # turn rather than something each waiter has to infer.
    superseded: bool = False
    # Set the moment THIS turn's `result` event has been written onto it, by
    # `_handle`'s result branch and nowhere else. It is not "the turn is
    # over" — an interrupt, a crash and a restart all end a turn without one —
    # it is "the CLI has accounted for this turn and owes it nothing more".
    # Needed because a compaction genuinely results with an empty string and
    # an all-zero usage block, so the fields themselves cannot tell a turn
    # that resulted at zero from one that never resulted at all, and the
    # difference decides who the NEXT result belongs to.
    resulted: bool = False
    # -- credentials --------------------------------------------------------
    # Set when the engine rejected our CREDENTIAL rather than our request.
    # Same precedent as the two flags above, for the same reason: `is_error`
    # cannot tell a crash from an interrupt from a superseded turn, so each
    # of those got a fact of its own rather than a guess at the reading end.
    # Dead auth is the next one, and it is the one that costs most to guess
    # wrong — a worker whose token expired reports "the claude process
    # exited with code 1", which is exactly what it reports for a segfault,
    # and nobody reading that goes and signs in.
    #
    # Recognised per engine, in its own output, from a structured field
    # wherever the CLI has one (`ClaudeBridge._handle`, `codex_bridge.
    # _auth_error_reason`) — never by matching the English error prose,
    # which both CLIs also emit and neither promises to keep.
    auth_failed: bool = False
    cost_usd: float = 0.0
    duration_ms: int = 0
    # Prompt-cache health, straight off the result event. Healthy is high
    # reads and near-zero creation after turn one; creation staying high
    # means something in the prefix mutates per turn and the cache never
    # holds — the diagnostic docs/vori-research-findings.md §1.5 asks for.
    cache_read: int = 0
    cache_creation: int = 0
    # The rest of the same usage block. `input_tokens` is what was NOT served
    # from cache, so the three together are the size of the prompt this turn —
    # the number decision 0022 needs written down beside the timing. Summed
    # across every call the turn made, not the size of any one window the
    # swap actually has to fit in — see `max_call_tokens` below for that.
    # Carried rather than derived later because `result` is the only event
    # that has it.
    input_tokens: int = 0
    output_tokens: int = 0
    # The single largest API call's prompt made during this turn — cache_read
    # + cache_creation + input_tokens for ONE call, never summed across the
    # turn's internal tool-use round trips the way `context_tokens` is.
    # `context_tokens` (below) measures turn DEPTH: a turn that made 8 calls
    # sums 8 growing windows, so it can read as several times the size of any
    # single prompt the model actually saw. This measures window SIZE, which
    # is what a context-limit trigger needs (62/173 turns in one session tripped the
    # threshold on the summed figure while only 3 had a single window near
    # it). Accumulated turn-by-turn from each `assistant` event's own `usage`
    # block as they stream in (`_handle`) — the `result` event only carries
    # the final/cumulative figure, so the per-call max is not observable any
    # other way.
    max_call_tokens: int = 0
    # The `result` event's `modelUsage`, per model, as sent. `usage` above is
    # the tab's own model only: T3's recorded stream shows a sub-agent's
    # tokens ONLY here (A23, vscode design §13.4), so a figure that has to
    # include them reads this.
    model_usage: dict = field(default_factory=dict)
    # -- compaction (compaction.py) -----------------------------------------
    # Set when this turn was a `/compact` and the CLI reported the outcome.
    # It reports on a `system`/`status` event and NOT on the result — the
    # result of a compaction is a success with an empty string and an all-zero
    # usage block, which is indistinguishable from several other things. So
    # the outcome is recorded on the turn as it happens, and the controller
    # reads `compacted` rather than trying to infer anything from the result.
    compacted: bool = False
    compact_error: str = ""
    # -- diagnostics ----------------------------------------------------
    # Why `is_error` is true, in the CLI's own words — the `result` event's
    # subtype/terminal_reason/result text, plus the tail of the process's
    # own stderr, redacted and truncated. `is_error` alone used to reach
    # session.py with nothing behind it: on a field machine every failure
    # read the same ("something went wrong on my end"), whether the cause
    # was a dead credential, no credits, a missing binary or a bad model
    # name, and the machine feed carried no trace of which. Set once, at
    # the moment `is_error` is, by `_handle`'s result branch or
    # `_note_process_death` — never re-derived later, because the CLI's
    # own stderr is gone by the time anyone downstream would ask again.
    error_detail: str = ""
    #: Codex's own closed error category for this turn — the raw
    #: `codexErrorInfo` value off its `turn/completed`/`error` events (the
    #: bare enum string, or the one-key `{variant: {"httpStatusCode": ...}}`
    #: object), passed straight through for `engine_errors.classify` to read
    #: (see that module's docstring). `None` on every platform but Codex.
    codex_error_info: Any = None

    @property
    def full_text(self) -> str:
        return "\n".join(self.text_blocks)

    @property
    def context_tokens(self) -> int:
        """Everything the model read across every call this turn made.

        Cached prefix plus fresh input, off the end-of-turn `result` event —
        summed over the turn's internal tool-use round trips, so it measures
        turn DEPTH rather than the size of any one window. Not a cost figure
        either — the three are priced differently. Kept as the log's
        original column; `max_call_tokens` is the figure the swap now
        triggers on.
        """
        return self.cache_read + self.cache_creation + self.input_tokens


#: How long `send` waits for an interrupted turn to produce its `result`
#: before it gives up and opens a new turn anyway. The CLI answers an
#: interrupt in milliseconds (verified, v2.1.246), so reaching this at all is
#: a fault; ten seconds of patience still beats deadlocking the voice loop.
#: Named rather than inline so the abandonment path is reachable in a test
#: without a ten-second sleep — it is otherwise unreachable by construction.
INTERRUPT_DRAIN_S = 10.0

#: How long a turn `send` walked away from can still claim its `result`.
#: Past this the straggler is declared lost and the turn stops holding a
#: place in the queue below. The bound exists because the alternative is
#: worse than the bug: a turn whose `result` the CLI never emits would keep
#: its slot forever, every later result would be handed to it instead of to
#: the turn that earned it, and the bridge would run one turn behind for the
#: life of the process.
ORPHAN_RESULT_GRACE_S = 120.0


def _missing_engine_message(binary: str) -> str:
    """What to say when `binary` (argv[0] of a bridge's own CLI) isn't on
    this machine — named, with the install command, from the same registry
    `vori/cli_discovery.py` already keeps one hint per known CLI in, so
    this can't drift from what the onboarding screen already says."""
    from . import cli_discovery
    row = next((c for c in cli_discovery.CLIS if c.binary() == binary), None)
    label = row.label if row else binary
    install = f" Install it with `{row.install_hint}`." if row and row.install_hint else ""
    return (f"Ginu cannot start: the `{binary}` CLI ({label}) is not "
            f"installed, or not on PATH.{install}")


def _launch_failed_message(binary: str, exc: OSError) -> str:
    """What to say when `binary` resolved to a real path but `Popen` still
    couldn't run it — a `PermissionError` (not executable), or on Windows an
    `OSError` for a wrong-architecture or corrupt binary (WinError 193/206).
    Distinct from `_missing_engine_message`: the file is there, so "not
    installed" would be the wrong diagnosis (graceful-failure audit G1)."""
    if isinstance(exc, FileNotFoundError):
        return _missing_engine_message(binary)
    from . import cli_discovery
    row = next((c for c in cli_discovery.CLIS if c.binary() == binary), None)
    label = row.label if row else binary
    return f"Ginu cannot start: the `{binary}` CLI ({label}) could not be launched: {exc}"


#: Cap on the stderr slice folded into a logged error line — generous enough
#: for a real diagnostic (a stack trace, a JSON error body) without letting
#: one bad turn write an unbounded blob into the machine feed.
_ERROR_DETAIL_CHARS = 2000


def _format_error_detail(event: dict, stderr_lines: list[str]) -> str:
    """One line of WHY a turn's `result` carried `is_error`, built only from
    fields the CLI itself supplies plus its own recent stderr — never from
    guessing at the English prose (same rule `_auth_error_reason` follows).
    Redacted and truncated before it ever reaches a log: stderr is the
    process's own output, not something vori wrote, so it is the one place
    here a stray credential could actually appear.
    """
    parts = []
    subtype = event.get("subtype")
    if subtype:
        parts.append(f"subtype={subtype}")
    reason = event.get("terminal_reason")
    if reason:
        parts.append(f"terminal_reason={reason}")
    result_text = (event.get("result") or "").strip()
    if result_text:
        parts.append(f"result={result_text[:300]!r}")
    head = " ".join(parts) or "no structured fields on the result event"
    tail = " | ".join(ln for ln in stderr_lines if ln)
    if tail:
        head += f" | stderr: {tail}"
    return redact(head)[:_ERROR_DETAIL_CHARS]


#: Pass the system prompt as a file rather than inline. Windows caps a whole
#: command line at 32,767 characters (8,191 once it goes through a `.cmd`
#: shim, which is what npm installs), and the session prompt alone is ~40k,
#: so inline it made `Popen` fail with WinError 206 — "The filename or
#: extension is too long" — which surfaced as "the `claude` CLI is not
#: installed" (cloud install test, Windows run 3). macOS and
#: Linux keep the inline form they have always used.
_PROMPT_VIA_FILE = os.name == "nt"


class EngineNotFound(RuntimeError):
    """The CLI this bridge shells out to isn't on this machine.
    Raised in place of the raw `FileNotFoundError` `subprocess.Popen`
    throws when its argv[0] doesn't resolve — a genuine, expected absence
    on a fresh machine (cloud install test, finding 3), but one
    that used to take the whole process down with a bare traceback instead
    of a sentence anyone could act on. Carries the missing binary and an
    install hint, when one is known, so a caller can print both without
    re-deriving them from the platform's CLI registry.
    """

    def __init__(self, binary: str, message: str):
        super().__init__(message)
        self.binary = binary


#: A background job that has not reported in this long is presumed lost.
BG_TASK_STALE_S = 4 * 3600


class ClaudeBridge:
    """Spawn once, talk many times.

    Events are pushed to callbacks as they arrive so the mouth can start
    speaking before the turn is over.
    """

    #: which engine platform this bridge speaks to — `CodexBridge` overrides it
    platform = "claude"

    def __init__(
        self,
        on_text: Callable[[str], None],
        on_tool_use: Callable[[str, dict], None] | None = None,
        on_user_echo: Callable[[str], None] | None = None,
        on_block_end: Callable[[], None] | None = None,
        on_tool_result: Callable[[dict], None] | None = None,
        system_prompt: str | None = None,
        workdir: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        resume: str | None = None,
        permission_mode: str | None = None,
        on_permission: Callable[[str, str, dict], None] | None = None,
        on_auth_failed: Callable[[str], None] | None = None,
        on_session_id: Callable[[str], None] | None = None,
        settings_path: str | None = None,
        env_extra: dict[str, str] | None = None,
        disallow_tools: bool = False,
    ):
        # Per-instance overrides, because a worker is a bridge too: it runs in
        # its own worktree, possibly on its own model, possibly resuming a
        # session vori remembered across a restart. The main session passes
        # none of these and behaves exactly as before.
        from . import models

        self.workdir = workdir
        self._model_override = model is not None
        # Resolved, never guessed: user override → adapter declaration. An
        # empty CFG.MODEL means the adapter's main-role pick, not the CLI's
        # account default (models.py, decision 0016).
        # Against THIS bridge's platform, never the stored setting: the
        # setting is what the next conversation runs on, and after a
        # Settings > Engine change mid-conversation it names a different
        # CLI from the one this process speaks to (engine switching). Unpinned,
        # `--model gpt-…` reached the Claude CLI.
        self.model = (model if model is not None
                      else models.resolve(models.MAIN, platform=self.platform))
        # The second axis, resolved through the same chain and carried even
        # by adapters that have none — `""` there, and never sent. Only
        # `CodexBridge` puts it on the wire; the Claude CLI has no such flag.
        self._effort_override = effort is not None
        self.effort = (effort if effort is not None
                       else models.resolve_effort(models.MAIN,
                                                  platform=self.platform))
        # on_text fires per token delta, not per finished block, so speech can
        # start mid-generation. on_block_end marks a completed text block, which
        # is when any half-buffered sentence should be flushed.
        self.on_text = on_text
        self.on_block_end = on_block_end or (lambda: None)
        self.on_tool_use = on_tool_use or (lambda name, inp: None)
        self.on_user_echo = on_user_echo or (lambda text: None)
        # What a tool actually did. Discarded until now, which is why file
        # activity never reached the screen
        self.on_tool_result = on_tool_result or (lambda result: None)
        # Set after construction (a tab does; no other engine's constructor
        # needs to know): `{id, name, input, parent}` for every tool call, with
        # `parent` the sub-agent call it ran under or "" (vscode design §13.5).
        self.on_tool_call: Callable[[dict], None] | None = None
        # Likewise: `(request_id, request)` just before `on_permission`, so a
        # tab can say which sub-agent is asking (design §13.6, A21).
        self.on_permission_meta: Callable[[str, dict], None] | None = None
        # The `system` `task_*` events of a sub-agent, as the CLI sent them.
        self.on_task_event: Callable[[dict], None] | None = None
        # Fired on the read thread with (request_id, tool_name, input) when
        # the CLI asks whether a tool may run — only ever in "vori"
        # permission mode. The handler must not block: a parked ask is
        # answered later through `respond_permission`, and the CLI holds the
        # tool call open however long that takes (verified: the can_use_tool
        # control_request blocks the tool, not the process).
        # Every spawn is gated now, so a bridge built without a handler
        # (a warm-up replacement before `swap_install` wires one) must not
        # leave a tool call waiting on nobody: it says no.
        self.on_permission = on_permission or (
            lambda rid, name, inp: self.respond_permission(
                rid, False, "no permission handler is wired yet"))
        # Fired on the read thread, at most once per turn, when this engine
        # says the credential was rejected. Like `on_permission` it must not
        # block — see `_note_auth_failure` for when it fires and why not
        # sooner.
        self.on_auth_failed = on_auth_failed or (lambda detail: None)
        # Fired at most once per bridge — the first time this process's own
        # CLI session id is known, whether that is at construction (a
        # resumed or reattached bridge) or on the first `init` event (a
        # fresh one). The one hook the conversation ref (`continuity.py`)
        # needs to learn an id it did not mint itself (§7.2).
        self.on_session_id = on_session_id or (lambda sid: None)
        # Fired on the read thread when the CLI reports it compacted this
        # conversation — vori's own `/compact` or the CLI's built-in
        # auto-compact, which vori does not switch off. The session wires
        # it after construction; it must not block.
        self.on_compact: Callable[[], None] = lambda: None
        # A worker's gate is not the session's: per-bridge override, falling
        # back to the global setting the same way `model` does.
        self._permission_mode = permission_mode
        self.system_prompt = system_prompt
        # state/42: the lease hook rides a --settings file, and the caller's
        # identity (port; lease id for a review session's own spawns) rides
        # the environment — like a session token, never prompt text.
        self._settings_path = settings_path
        self._env_extra = dict(env_extra or {})
        # A session with every tool denied at the CLI level —
        # "--disallowedTools *", verified against the installed CLI —
        # cannot touch a file however its prompt is confused. Flag-level,
        # not prompt-level, on purpose. (Built for the removed light path;
        # kept because the guarantee is the bridge's, not the caller's.)
        self._disallow_tools = disallow_tools

        self.proc: Optional[subprocess.Popen] = None
        self.session_id: Optional[str] = None
        self._turn_done = threading.Event()
        # Set means idle: no turn between `send` and its `result`. Starts set —
        # a bridge that has never sent has nothing in flight — so `send`'s
        # single-in-flight check below reads correctly from the first turn.
        self._turn_done.set()
        self._current: Turn | None = None
        # Turn ids, monotonic per bridge. Never reset, never reused.
        self._turn_seq = 0
        # Turns `send` gave up on: it interrupted, waited INTERRUPT_DRAIN_S,
        # got no `result`, said so, and opened a new turn anyway. The CLI
        # still owes each of these a result, and that result is on its way.
        # Oldest first, `(turn, abandoned_at)` — see `_claim_result`, which
        # is the whole reason this list exists.
        self._orphans: list[tuple[Turn, float]] = []
        self._lock = threading.Lock()
        # The engine is mid-turn on its own: it streamed text or a tool call
        # with no `send` of ours owed a result (a background shell finished
        # and the CLI re-invoked the model). Raised by the first such event,
        # lowered by that turn's `result`. `swap_gap` reads it — killing the
        # process now kills work nobody in this program started or can see
        # (swapstall, : ds11's install repair died at swap_done).
        self._engine_turn_open = False
        # CLI-owned background work that has started and not yet reported:
        # task_id -> (description, monotonic start). Its notification is
        # addressed to THIS process, so a swap that kills it loses the
        # result for good and nothing tells the replacement.
        self._bg_tasks: dict[str, tuple[str, float]] = {}
        # True from the moment `stop()` starts tearing the process down
        # until the next `start()`. Lets `_read_stdout` tell "we did this on
        # purpose" (restart, shutdown) from "the process just disappeared
        # out from under us" (crash, OOM kill, killed externally) — only
        # the second one is a turn failure nobody decided.
        self._stopping = False
        # Readiness across a restart (zombiefix). `restart()`
        # used to leave a window — old process gone, new one not yet spawned
        # — in which `alive` read False exactly as it does for a crash, and
        # the old process's own EOF is what woke the outbound loop INTO that
        # window. `_restarting` is raised before `stop()` and lowered only
        # after `start()` returns, so anyone woken by that EOF sees
        # "restarting", never "dead". `_restart_done` is the event a waiter
        # blocks on; `restart_failed` says why the last attempt did not
        # come back ("" when it did).
        self._restarting = False
        self._restart_done = threading.Event()
        self._restart_done.set()
        self._restart_lock = threading.Lock()
        self.restart_failed: str = ""
        self._stderr_tail: queue.Queue[str] = queue.Queue(maxsize=200)
        self._interrupt_count = 0
        # Our own control requests awaiting an answer: request id ->
        # callback(ok, error). Only `set_permission_mode` uses it.
        self._control_waiters: dict = {}
        self._control_count = 0
        # Credential state, bridge-wide rather than only per turn, so a
        # caller that missed the turn can still ask this process whether it
        # has ever been told no. Never a token, never an account — the time
        # and the engine's own words for why, nothing else.
        self.auth_failed_at: float = 0.0
        self.auth_detail: str = ""
        #: The last `rate_limit_event.rate_limit_info` the CLI emitted (Claude
        #: sends one every turn). `limitwatch`
        #: reads the reset epoch off it when a turn dies on the limit.
        self.rate_limit_info: dict | None = None
        self._auth_turn = -1        # which turn `_auth_seen` is counting
        self._auth_seen = 0
        self._auth_said = False
        # Set by restart() so the new process picks the conversation back up,
        # or at construction to reattach a worker vori remembered.
        self._resume: Optional[str] = resume
        if resume:
            self.session_id = resume

    # -- lifecycle ----------------------------------------------------------

    def _argv(self) -> list[str]:
        argv = [
            CFG.CLAUDE_BIN, "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--replay-user-messages",
            # Continue the conversation the previous process was holding, when
            # this is a restart for a settings change rather than a fresh start.
            *(["--resume", self._resume] if self._resume else []),
            # Token-level deltas. Without this the final answer arrives as one
            # block only after it's fully generated — measured at 6.1s of dead
            # air on a repo-search turn. With it we start speaking the first
            # sentence while the rest is still being written.
            "--include-partial-messages",
        ]
        if self.system_prompt:
            # APPEND, never replace. --system-prompt would discard the vault
            # rules, project context and conventions we're deliberately
            # inheriting for free. This flag stacks on top of them.
            if _PROMPT_VIA_FILE:
                argv += ["--append-system-prompt-file", self._prompt_file()]
            else:
                argv += ["--append-system-prompt", self.system_prompt]
        if self._settings_path:
            argv += ["--settings", self._settings_path]
        if not self._disallow_tools:
            # vori's own default toolkit (browsing), from a file vori owns —
            # never ~/.claude.json. No --strict-mcp-config: the user's own
            # servers still load beside it. Absent when there is nothing to
            # add (onboarding/mcp_config.py). One-shots never come here.
            from .onboarding import mcp_config
            mcp_file = mcp_config.ensure()
            if mcp_file:
                argv += ["--mcp-config", mcp_file]
        if self._disallow_tools:
            argv += ["--disallowedTools", "*"]
        if self.model:
            argv += ["--model", self.model]
        argv += self._permission_argv()
        for d in CFG.EXTRA_DIRS.split(","):
            d = os.path.expanduser(d.strip())
            if d:
                argv += ["--add-dir", d]
        return argv

    # Tools the main engine never gets, though the gated spawn would add
    # them (decision 0040: `default`+stdio adds AskUserQuestion,
    # EnterPlanMode and ExitPlanMode over bypass). A voice session has no
    # surface for AskUserQuestion, and entering plan mode is the user's
    # choice (Read only), not the model's. ExitPlanMode stays, so Read only
    # can refuse it with a reason.
    MAIN_DISALLOWED = "AskUserQuestion,EnterPlanMode"

    def _permission_argv(self) -> list[str]:
        """The engine is always gated: every would-be prompt comes to vori's
        gate over stream-json, and the Ginu mode is a policy inside it
        (permission-modes design §1.3). Only Read only changes the CLI's own
        mode, to `plan`. A bridge with every tool disallowed has nothing to
        ask about and gets no prompt tool, so nothing can wait on an answer.
        """
        from . import permissions
        if self._disallow_tools:
            return ["--permission-mode", "default"]
        raw = self._permission_mode or CFG.PERMISSION_MODE
        mode = permissions.normalize_mode(raw) or permissions.ASK_MODE
        argv = ["--permission-mode",
                "plan" if mode == permissions.READ_ONLY else "default",
                "--permission-prompt-tool", "stdio"]
        if self._permission_mode is None:       # the main engine
            argv += ["--disallowedTools", self.MAIN_DISALLOWED]
        return argv

    def _prompt_file(self) -> str:
        """The system prompt on disk, for `--append-system-prompt-file`.
        Written once per prompt and reused across respawns; `stop()`
        removes it."""
        path = getattr(self, "_prompt_path", None)
        if path and getattr(self, "_prompt_written", None) == self.system_prompt \
                and os.path.exists(path):
            return path
        self._discard_prompt_file()
        fd, path = tempfile.mkstemp(prefix="vori-system-prompt-", suffix=".md")
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(self.system_prompt)
        self._prompt_path, self._prompt_written = path, self.system_prompt
        return path

    def _discard_prompt_file(self) -> None:
        path = getattr(self, "_prompt_path", None)
        self._prompt_path = None
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def restart(self, resume: bool = True) -> None:
        """Bring the process back on the current settings, keeping the talk.
        `--model` and `--permission-mode` are read once, at spawn, so changing
        either means a new process — and the obvious fear is that a new process
        means a new conversation. It doesn't. Respawning with `--resume` and the
        session id recorded from the `init` event returns the same session id
        and the full history, including across a model change. Verified rather
        than assumed; the test is

        Costs one CLI startup (~2.5s), so the caller is responsible for not
        doing this mid-turn.
        Serialised and announced (zombiefix): two restarts run
        one after the other, never interleaved, and `restarting` is True for
        the whole of each — raised BEFORE `stop()`, so the EOF that ends the
        old process's turn wakes its waiters into "restarting", not into
        "dead". Each step's timing goes to the lifecycle ledger.
        """
        from . import lifecycle_log
        with self._restart_lock:
            self._restarting = True
            self._restart_done.clear()
            self.restart_failed = ""
            t0 = time.monotonic()
            old_pid = getattr(self.proc, "pid", None)
            lifecycle_log.record("bridge_restart_begin", platform=self.platform,
                                 resume=resume, old_pid=old_pid)
            try:
                keep = self.session_id if resume else None
                self.stop()
                t_stopped = time.monotonic()
                lifecycle_log.record(
                    "bridge_old_exited", platform=self.platform,
                    ms=round((t_stopped - t0) * 1000))
                self.proc = None
                self._resume = keep
                self.session_id = keep
                # /model changed CFG.MODEL and restarted us to apply it; a
                # bridge constructed without its own model follows the live
                # setting, resolved through the same chain as construction.
                # Against this bridge's own platform, as at construction:
                # the stored setting may already name the engine a pending
                # switch is moving the conversation to.
                if not self._model_override:
                    from . import models
                    self.model = models.resolve(models.MAIN,
                                                platform=self.platform)
                if not self._effort_override:
                    from . import models
                    self.effort = models.resolve_effort(
                        models.MAIN, platform=self.platform)
                with self._lock:
                    # The process that owed those results is gone, so nothing
                    # is owed. Left in place they would claim the FIRST result
                    # of the resumed conversation and the bridge would run a
                    # turn behind from here on.
                    self._orphans.clear()
                self._turn_done.set()   # release anyone still waiting on the old one
                self.start()
            except BaseException as e:
                self.restart_failed = f"{type(e).__name__}: {e}"
                lifecycle_log.record(
                    "bridge_restart_failed", platform=self.platform,
                    ms=round((time.monotonic() - t0) * 1000),
                    why=self.restart_failed)
                raise
            else:
                lifecycle_log.record(
                    "bridge_ready", platform=self.platform,
                    new_pid=getattr(self.proc, "pid", None),
                    stop_ms=round((t_stopped - t0) * 1000),
                    spawn_ms=round((time.monotonic() - t_stopped) * 1000),
                    alive=self.alive)
            finally:
                self._restarting = False
                self._restart_done.set()

    @property
    def restarting(self) -> bool:
        """True from the first act of `restart()` until it has returned."""
        return self._restarting

    def wait_ready(self, timeout: float) -> bool:
        """Block until no restart is in progress (or `timeout`), then say
        whether the process is up. Returns at once when nothing is
        restarting."""
        self._restart_done.wait(max(0.0, timeout))
        return not self._restarting and self.alive

    #: The CLI ships a system-reminder — gated behind the `tengu_thrifty_sonic`
    #: cohort flag, so it arrives from Anthropic's remote config and exists
    #: nowhere on disk — telling the model to do its file edits through `sed`
    #: and heredocs inside Bash rather than through Read/Edit/Write. Under
    #: `bypassPermissions` it gates nothing either way; what it costs is the
    #: transcript. An Edit call is a discrete reviewable operation, a heredoc
    #: buried in a shell string is not, and reading back what an agent did is
    #: how work gets checked here. `nzt()` in the CLI reads this env var
    #: directly and short-circuits the cohort check, so setting it false
    #: suppresses the attachment entirely. It can be mistaken for a prompt
    #: injection; it is first-party and
    #: benign in origin, and we still don't want it.
    _CLI_ENV_BASE = {"CLAUDE_CODE_THRIFTY_SONIC": "false"}

    def start(self) -> None:
        self._stopping = False
        workdir = self.workdir or CFG.WORKDIR or os.getcwd()
        # Written back, not just read: `self.workdir` was often None coming
        # in (defaulted here from CFG/cwd), and the resolved value is what
        # the CLI actually used as `cwd` for its OWN transcript directory
        # (`~/.claude/projects/<munged workdir>/...`) — a caller resolving
        # that path later needs the value that was actually used, not the
        # constructor argument that may never have been set.
        self.workdir = workdir
        env = dict(os.environ)
        env.update(self._CLI_ENV_BASE)
        env.update(self._env_extra)
        argv = self._argv()
        # Resolve argv[0] ourselves rather than handing Popen a bare name:
        # CreateProcess only ever auto-appends `.exe` to a bare command, so
        # on Windows it never finds npm's `claude.cmd`/`codex.cmd` shim even
        # when it is sitting right on PATH (cloud install test, Windows re-test
        # finding B). `shutil.which` honours PATHEXT and gets this right on
        # every platform; an explicit CFG.*_BIN override (a path with a
        # directory component) is passed through unchanged.
        from . import cli_discovery
        configured = argv[0]
        resolved = cli_discovery.resolve_binary(configured)
        if resolved is None:
            raise EngineNotFound(configured, _missing_engine_message(configured))
        argv[0] = resolved
        try:
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                # Explicit, not inherited: `text=True` with no `encoding=`
                # falls back to `locale.getpreferredencoding()`, which on a
                # non-UTF-8 Windows locale (cp1252) is not what the CLI
                # actually writes. A single character outside that codepage
                # in a tool result or an error message used to raise
                # `UnicodeDecodeError` on the read thread before
                # `_turn_done.set()` ever ran, and the turn then sat at
                # "thinking" for the full 600s timeout with the mismatch
                # nowhere in the log (graceful-failure audit G7, §1 #8).
                encoding="utf-8", errors="replace",
                bufsize=1,
                cwd=workdir,
                env=env,
                creationflags=winproc.creationflags(),
            )
        except OSError as e:
            # Not just `FileNotFoundError`: a resolved-but-broken binary
            # (no execute permission, or a wrong-architecture DLL on
            # Windows — WinError 193/206) raises a plain `OSError` too, and
            # used to escape as a bare traceback instead of a clean refusal
            # (graceful-failure audit G1, finding 1's "only one launch error
            # is recognised").
            raise EngineNotFound(configured, _launch_failed_message(configured, e)) from e
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def stop(self, grace: float = 5.0) -> None:
        """Shut the CLI down gently. Nothing here may surface an OS crash
        dialog: a worker the user never sees should not die in a way the
        operating system reports as a crash.
        Three steps, each given its own chance: close stdin (the CLI's own
        clean exit), then SIGTERM (a signal it handles and exits on), and
        only as a last resort SIGKILL. The old code went from a closed stdin
        straight to .kill() on ANY exception — including the timeout that
        merely means "still winding down" — which is how a routine cancel
        became "Python program exited unexpectedly" on the user's screen.
        """
        self._stopping = True
        # The CLI read it at spawn; nothing needs it past this point.
        self._discard_prompt_file()
        if not self.proc:
            return
        proc = self.proc
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except Exception:
            pass
        if _reap(proc, grace):
            return
        # Still there: ask it to leave. SIGTERM is a normal exit path.
        try:
            proc.terminate()
        except Exception:
            pass
        if _reap(proc, 3.0):
            return
        # Wedged. SIGKILL is the honest last resort, but say so — a silent
        # hard kill is what we could never explain afterwards.
        try:
            proc.kill()
            _reap(proc, 2.0)
        except Exception:
            pass
        if CFG.DEBUG:
            ui.event("error", "[bridge] worker needed SIGKILL to stop",
                     ui.DEBUG)

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # -- sending ------------------------------------------------------------

    def _fire_compact(self) -> None:
        try:
            self.on_compact()
        except Exception as e:      # noqa: BLE001 — never the read thread
            ui.event("error", f"[bridge] compact handler: {e}", ui.DEBUG)

    def send(self, text: str) -> Turn:
        """Write one user turn as NDJSON. Schema confirmed in Phase 0.

        Returns the Turn this send opened, so the caller can wait on THAT
        turn rather than on whatever the bridge happens to be doing later —
        see `wait_for_turn`.

        At most one request in flight, ever (spec §4): if the previous turn
        has not produced its `result` — an interrupt whose answer hasn't
        landed yet, a wait that timed out upstream — the only legal sequence
        is abort, then send. Sending alongside is what built the server-side
        queue of abandoned generations behind which every new request waited;
        that queue is where the eleven-second time-to-first-token came from.
        The wait below is bounded: a CLI that answers interrupts (verified,
        v2.1.246) resolves it in milliseconds, and if it genuinely never
        results, INTERRUPT_DRAIN_S of patience beats deadlocking the voice
        loop.

        Giving up on that wait is the one thing that can leave TWO turns
        owed a `result` at once, so it is also the only thing that writes to
        `_orphans`. Everything `_claim_result` does downstream is a
        consequence of this branch being taken.
        """
        if not self.alive:
            raise RuntimeError("claude process is not running")
        abandoning = False
        if not self._turn_done.is_set():
            self.interrupt()
            if not self._turn_done.wait(timeout=INTERRUPT_DRAIN_S):
                abandoning = True
        msg = {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
            "parent_tool_use_id": None,
        }
        stranded: Turn | None = None
        with self._lock:
            # The turn being replaced is superseded, and says so from now on.
            # This is the whole of the false-finish fix on the bridge side:
            # the swap below is unavoidable (a new user turn IS a new turn),
            # so the old object has to carry the news that it lost the seat.
            if self._current is not None:
                self._current.superseded = True
                # `resulted` is re-read HERE, under the lock, rather than
                # trusting the timeout: the wait can expire microseconds
                # before the result lands, in which case the CLI owes this
                # turn nothing and queueing it would misdirect the NEXT
                # turn's result instead of protecting it.
                if abandoning and not self._current.resulted:
                    stranded = self._current
                    self._orphans.append((stranded, time.monotonic()))
            self._turn_seq += 1
            turn = Turn(text_blocks=[], tool_calls=[], seq=self._turn_seq)
            self._current = turn
            self._turn_done.clear()
        if abandoning:
            # Said outside the lock, and said with both ids. This line is the
            # only warning that two turns are in flight on a process that is
            # only ever meant to have one, and the id is what lets the late
            # result below be matched back to the turn it came from.
            ui.event("error",
                     f"[bridge] turn {stranded.seq if stranded else '?'} "
                     f"never resulted within {INTERRUPT_DRAIN_S:g}s of the "
                     f"interrupt; opening turn {turn.seq} anyway — its result "
                     f"is still owed and will NOT be counted as turn "
                     f"{turn.seq}'s", ui.QUIET)
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        return turn

    def interrupt(self) -> None:
        """Cut the current turn off mid-flight.

        Verified in Phase 0: the CLI answers this control request immediately,
        emits a `result` with subtype `error_during_execution`, and the session
        stays alive and usable for the next turn. Without this, talking over it
        would only stop the audio — the model would keep working and the next
        turn would queue behind it.
        """
        if not self.alive:
            return
        self._interrupt_count += 1
        msg = {
            "type": "control_request",
            "request_id": f"voice-interrupt-{self._interrupt_count}",
            "request": {"subtype": "interrupt"},
        }
        try:
            assert self.proc and self.proc.stdin
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except Exception as e:
            if CFG.DEBUG:
                ui.event("error", f"[bridge] interrupt failed: {e}", ui.DEBUG)

    def set_permission_mode(self, cli_mode: str, on_result=None) -> bool:
        """Switch the CLI's own mode in place, no respawn (decision 0040:
        verified against the installed CLI — the ack is
        `{"subtype": "success", "response": {"mode": ...}}` and the same
        process carries on). Used only on the Read-only edge (`plan` <->
        `default`); every other Ginu mode is a policy in vori's gate.

        Returns False when nothing was sent (no live process), so the
        caller falls back to a respawn. `on_result(ok, error)` is called on
        the read thread when the CLI answers."""
        if not self.alive:
            return False
        self._control_count += 1
        rid = f"ginu-{self._control_count}"
        msg = {"type": "control_request", "request_id": rid,
               "request": {"subtype": "set_permission_mode", "mode": cli_mode}}
        try:
            assert self.proc and self.proc.stdin
            with self._lock:
                self._control_waiters[rid] = on_result
                self.proc.stdin.write(json.dumps(msg) + "\n")
                self.proc.stdin.flush()
        except Exception:
            with self._lock:
                self._control_waiters.pop(rid, None)
            return False
        return True

    def respond_permission(self, request_id: str, allow: bool,
                           message: str = "",
                           updated_input: dict | None = None) -> None:
        """Answer a parked can_use_tool. Schema verified against the CLI:
        allow carries updatedInput, deny carries the message the model sees
        as the tool's error.

        **`updated_input` is normally the unmodified input**, and for years
        this docstring said flatly that we never rewrite a command behind
        the model's back. There is now exactly one exception, decided
        deliberately: a `tool.pre` hook with the `change` verdict
        (`vori/hooks.py`, task 44 `hookchange`). It is narrow on purpose and
        it is gated four ways — opt-in per hook via `may_change`, said aloud
        every time it fires, diffed before-and-after into the run record,
        and stripped by `install.clamp()` from anything that arrived in a
        pack. All four, none optional.
        The reversal is only of "behind the *model's* back". Nothing here
        happens behind *the user's* back, and if a rewrite ever becomes silent —
        if the announcement or the run-record diff is ever made
        conditional — this exception has to go with it.
        """
        if not self.alive:
            return
        body: dict = {"behavior": "allow",
                      "updatedInput": updated_input or {}} if allow else \
            {"behavior": "deny", "message": message or "denied"}
        msg = {"type": "control_response",
               "response": {"subtype": "success",
                            "request_id": request_id,
                            "response": body}}
        try:
            assert self.proc and self.proc.stdin
            with self._lock:
                self.proc.stdin.write(json.dumps(msg) + "\n")
                self.proc.stdin.flush()
        except Exception as e:
            if CFG.DEBUG:
                ui.event("error", f"[bridge] permission response failed: {e}",
                         ui.DEBUG)

    # -- credentials --------------------------------------------------------

    def _note_auth_failure(self, detail: str, *, final: bool = False) -> None:
        """The engine rejected our credential. Record it, and say so once.

        Recognising it is each engine's own job — this is only what every
        engine then does with the answer, so the two bridges cannot drift on
        the part that matters to everyone downstream.
        `final` means the observation ended the turn. A non-final one is a
        retry, and a retry is not yet proof: a CLI that can refresh its own
        token gets another go between attempts and may well succeed, so
        shouting on the first 401 would cry wolf over a refresh that was
        about to work. The SECOND one is proof — the refresh has had its
        chance — and on Claude that costs about a second and a half rather
        than the three minutes and ten attempts the full retry ladder takes
        (measured against the installed 2.1.261).

        Deliberately NOT done here: cutting the turn short. The ladder is
        the CLI's, and killing it would report as `was_interrupted`, which
        is a lie about who stopped the turn — the very confusion this flag
        exists to end. We say it early and let the turn die honestly.
        """
        fire = ""
        with self._lock:
            turn = self._current
            if turn is None:
                return
            if self._auth_turn != turn.seq:
                self._auth_turn, self._auth_seen = turn.seq, 0
                self._auth_said = False
            self._auth_seen += 1
            turn.auth_failed = True
            self.auth_failed_at = time.time()
            self.auth_detail = detail
            if (final or self._auth_seen >= 2) and not self._auth_said:
                self._auth_said = True
                fire = detail
        if not fire:
            return
        ui.event("error", f"[bridge] {self.platform}: {fire}", ui.QUIET)
        try:
            self.on_auth_failed(fire)
        except Exception as e:      # a handler must never kill the reader
            if CFG.DEBUG:
                ui.event("error", f"[bridge] auth handler: {e}", ui.DEBUG)

    def wait_for_turn(self, timeout: float = 600.0,
                      turn: Turn | None = None) -> Turn | None:
        """Block until the `result` event lands. Deterministic — no guessing.

        `turn` is the handle `send` returned, and naming it is what makes a
        waiter immune to the false-finish race
        (the false-finish race). `_turn_done` is one event for
        the whole bridge, so a mid-run `send` — which interrupts, waits for
        the interrupt's `result`, then installs a fresh empty Turn — wakes
        every waiter, including one that was waiting on the turn just
        replaced. Without a handle that waiter read `self._current` and got
        the NEW turn: empty text, no error, not interrupted, i.e. a clean
        finish with no handover. Six of those went out as completion
        notifications over three days.

        With a handle there is nothing to get wrong: a waiter is only ever
        handed the turn it asked about. A superseded one comes back FLAGGED
        rather than as None, because "your turn was replaced" and "nothing
        answered in an hour" are different facts and only the second one is
        evidence of anything being wrong.

        Passing no handle keeps the old behaviour, for the callers (and
        fakes) that only ever have one turn in flight.
        """
        done = self._turn_done.wait(timeout=timeout)
        with self._lock:
            if turn is not None and turn is not self._current:
                # Belt: `send` marks what it replaces, and this asserts the
                # same invariant from the reading end, so a future path that
                # swaps `_current` without marking still cannot hand a waiter
                # somebody else's turn unflagged.
                turn.superseded = True
                return turn
            return self._current if done else None

    # -- receiving ----------------------------------------------------------

    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                if CFG.DEBUG:
                    ui.event(ui.KIND_NOTICE, f"[bridge] non-JSON line: {line[:160]}", ui.DEBUG)
                continue
            try:
                self._handle(event)
            except Exception as e:  # a bad event must never kill the session
                if CFG.DEBUG:
                    ui.event("error", f"[bridge] handler error: {e}", ui.DEBUG)
        crashed: tuple[int, str] | None = None
        with self._lock:
            self._orphans.clear()   # dead process owes nobody a result
            current = self._current
            # stdout closed with no `result` for the turn in flight, and
            # nobody called `stop()` to make that happen — the process is
            # gone (crash, OOM kill, killed externally) rather than having
            # answered. `_handle`'s result branch never runs again, so this
            # is the only chance to say why, instead of leaving the turn
            # `is_error=False` and the reply silently truncated.
            if (not self._stopping and current is not None
                    and not current.resulted and not current.superseded):
                code = self.proc.poll() if self.proc else None
                current.is_error = True
                current.error_detail = _format_error_detail(
                    {"subtype": "process_exit",
                     "result": "claude process exited unexpectedly"
                               + (f" (code {code})" if code is not None else "")},
                    self.stderr_tail(20))
                crashed = (current.seq, current.error_detail)
        if crashed is not None:
            ui.event("error",
                     f"[bridge] {self.platform} turn {crashed[0]} died: "
                     f"{crashed[1]}", ui.QUIET)
        self._turn_done.set()  # process died — unblock any waiter

    def _claim_result(self) -> tuple[Turn | None, bool, list[Turn]]:
        """Whose `result` this is. The caller must hold `_lock`.

        A `result` event carries no turn id — session id, subtype, cost,
        usage, nothing that names the user message it answers — so it cannot
        be matched against `_turn_seq` the way a Codex `turn/*` event can.
        What the wire DOES give is order: the CLI emits exactly one result
        per user message, in the order the messages were written down one
        stdin. So identity here is queue position, and the queue is
        `_orphans` plus `_current`: the oldest turn still owed a result is
        whose result this is.
        Normally `_orphans` is empty and this returns `_current`, which is
        what the branch did unconditionally before and why a late result
        from an abandoned turn used to land on the turn that replaced it —
        carrying its `is_error`, its cost and its usage block onto a turn
        that had produced none of them, and setting `_turn_done` so that
        turn's waiter woke and read them as its own (§"What the handle does NOT fix").

        Returns `(turn, is_orphan, expired)`. `is_orphan` is the caller's
        cue NOT to set `_turn_done`: the current turn has not resulted, so
        the bridge is not idle and nobody waiting on it may be released.
        `expired` are orphans given up on — see ORPHAN_RESULT_GRACE_S — and
        are returned rather than logged here because this runs under the
        lock and `ui.event` must not.

        **What this rests on, said plainly:** that the CLI emits one result
        per message and never drops one. If it ever DID drop one, an orphan
        would claim the next turn's result instead, and the bridge would run
        a turn behind until something restarted it. That failure is not
        silent — the caller's log line fires on every misdirected result and
        `send`'s fires on every turn that follows — and no ordering scheme
        can do better, because a `result` carries nothing to match on. The
        grace above is the backstop for the other shape of the same fault:
        an orphan whose result never arrives AND no later result to hand it.
        """
        now = time.monotonic()
        expired = [t for t, since in self._orphans
                   if now - since > ORPHAN_RESULT_GRACE_S]
        if expired:
            self._orphans = [(t, since) for t, since in self._orphans
                             if now - since <= ORPHAN_RESULT_GRACE_S]
        if self._orphans:
            turn, _since = self._orphans.pop(0)
            return turn, True, expired
        return self._current, False, expired

    def _note_engine_activity(self) -> None:
        """Streamed output arrived. If no turn of ours is owed a result, the
        engine started this one itself."""
        with self._lock:
            cur = self._current
            if (cur is None or cur.resulted) and not self._orphans:
                self._engine_turn_open = True

    def _track_bg_task(self, event: dict) -> None:
        key = str(event.get("task_id") or event.get("tool_use_id") or "")
        if not key:
            return
        with self._lock:
            if event.get("subtype") == "task_started":
                desc = " ".join(str(event.get("description") or
                                    "a background task").split())[:80]
                self._bg_tasks[key] = (desc, time.monotonic())
            elif event.get("subtype") == "task_notification":
                self._bg_tasks.pop(key, None)

    @property
    def background_tasks(self) -> list[str]:
        """Descriptions of CLI-owned background jobs still owing a report.
        Entries older than BG_TASK_STALE_S are dropped as lost: a report that
        never came must not hold the swap shut for good."""
        now = time.monotonic()
        with self._lock:
            self._bg_tasks = {k: v for k, v in self._bg_tasks.items()
                              if now - v[1] < BG_TASK_STALE_S}
            return [d for d, _ in self._bg_tasks.values()]

    @property
    def engine_turn_open(self) -> bool:
        """True while the engine is in a turn we did not send."""
        return self._engine_turn_open

    def _handle(self, event: dict) -> None:
        etype = event.get("type")

        if etype == "system":
            subtype = event.get("subtype")
            if subtype == "init":
                # Emitted at the start of every turn, not only once — and also
                # after a compaction, carrying the SAME session id, which is
                # the clearest evidence on the wire that compaction is an
                # in-place operation and not a new conversation. Record the id
                # the first time and ignore the repeats.
                if self.session_id is None:
                    self.session_id = event.get("session_id")
                    # §7.2 row 1: the first id of a fresh conversation — a
                    # resumed one already had this at construction and never
                    # reaches this branch with `session_id is None`.
                    if self.session_id:
                        self.on_session_id(self.session_id)
                return
            if subtype in ("task_started", "task_progress",
                           "task_notification"):
                # A sub-agent's own lifecycle (recorded by T3, A22): the CLI
                # says when one starts, how far it is, and how it ended.
                self._track_bg_task(event)
                if self.on_task_event is not None:
                    try:
                        self.on_task_event(event)
                    except Exception as e:
                        ui.event("error", f"[bridge] task event handler: {e}",
                                 ui.DEBUG)
                return
            if subtype == "api_retry":
                # THE structured auth signal on this CLI, and the reason
                # this is recognised here rather than on the `result`.
                # Verified against the installed 2.1.261 (an
                # invalid ANTHROPIC_API_KEY under `--bare`): a rejected
                # credential arrives as `error_status: 401` with
                # `error: "authentication_failed"` — two machine fields —
                # and does so TEN times, backing off to a little over three
                # minutes before the turn ends at all. The `result` that
                # finally lands is `subtype: "success"`, `is_error: true`,
                # `terminal_reason: "api_error"` — no auth field anywhere,
                # the only auth-specific words being an English `result`
                # string. So the end of the turn can say "an API error" and
                # nothing more, and everything worth knowing is up here.
                # And EVERY retry gets a row, not only the 401s. A CLI backing
                # off against an overloaded API streams nothing, stays
                # responsive to control requests, and — until this line — left
                # no trace at all: no log row, no UI event, not even a debug
                # line, because every non-401 status fell to the bare `return`
                # below. That is precisely why the 4m35s of silence could not
                # be attributed (candidate A: "unfalsifiable purely
                # because this line does not exist"). QUIET rather than DEBUG
                # deliberately: a row only written when somebody thought to
                # raise the verbosity first is not evidence a post-mortem can ever find.
                ui.event(ui.KIND_NOTICE,
                         f"   [bridge] api_retry status="
                         f"{event.get('error_status') or '?'} "
                         f"attempt {event.get('attempt') or 0}/"
                         f"{event.get('max_retries') or 0} "
                         f"{event.get('error') or ''}".rstrip(),
                         ui.QUIET)
                if (event.get("error_status") == 401
                        or event.get("error") == "authentication_failed"):
                    attempt = event.get("attempt") or 0
                    total = event.get("max_retries") or 0
                    self._note_auth_failure(
                        f"the CLI's credential was rejected (401) on "
                        f"attempt {attempt} of {total}")
                return
            if subtype == "status":
                # Where compaction reports. `status: "compacting"` when it
                # starts, then a second event carrying `compact_result` —
                # "success", or "failed" with a `compact_error` naming the
                # reason. Verified against the installed CLI 2.1.260.
                outcome = event.get("compact_result")
                if outcome:
                    with self._lock:
                        if self._current:
                            self._current.compacted = outcome == "success"
                            self._current.compact_error = (
                                event.get("compact_error") or "")
                    if outcome == "success":
                        self._fire_compact()
                return
            if subtype == "compact_boundary":
                # The CLI's marker that the history before this point was
                # replaced by a summary — emitted for a `/compact` and for
                # its own auto-compact alike (`compact_metadata.trigger` is
                # "manual" or "auto"; read from the 2.1.296 binary). The
                # auto case is the one vori never asked for and cannot see
                # any other way.
                self._fire_compact()
                return
            return

        # A sub-agent's events carry the call that started it (vscode design
        # §13.5, A22). Its words are not the tab's reply and its calls are not
        # the tab's window, so the tab's text, usage peak and call list below
        # skip them; its tool calls and results still reach the callbacks,
        # tagged, because they write under the tab's lease.
        nested = event.get("parent_tool_use_id") or ""

        if etype in ("stream_event", "assistant") and not nested:
            self._note_engine_activity()

        if etype == "stream_event":
            if nested:
                return
            inner = event.get("event", {})
            itype = inner.get("type")
            if itype == "content_block_delta":
                delta = inner.get("delta", {})
                if delta.get("type") == "text_delta":
                    self.on_text(delta.get("text", ""))
            elif itype == "content_block_stop":
                self.on_block_end()
            return

        if etype == "assistant":
            # Each `assistant` event is one complete API response — one call —
            # and carries that call's own `usage` block. This is the only
            # place the per-call figure is observable; the `result` event at
            # the end of the turn reports the cumulative total instead. Track
            # the running max rather than the latest value: a later call in
            # the same turn (e.g. after a tool result shrinks the prompt) can
            # report a smaller window than an earlier one.
            usage = event.get("message", {}).get("usage") or {}
            if usage and not nested:
                call_tokens = (
                    (usage.get("cache_read_input_tokens", 0) or 0)
                    + (usage.get("cache_creation_input_tokens", 0) or 0)
                    + (usage.get("input_tokens", 0) or 0)
                )
                with self._lock:
                    if self._current and call_tokens > self._current.max_call_tokens:
                        self._current.max_call_tokens = call_tokens
            for block in event.get("message", {}).get("content", []):
                btype = block.get("type")
                if btype == "text":
                    # Already spoken token-by-token above; keep it only for the
                    # transcript, or we'd say the whole answer a second time.
                    text = block.get("text", "")
                    if text.strip() and not nested:
                        with self._lock:
                            if self._current:
                                self._current.text_blocks.append(text)
                elif btype == "tool_use":
                    name, inp = block.get("name", "?"), block.get("input", {})
                    if self.on_tool_call is not None:
                        try:
                            self.on_tool_call({
                                "id": block.get("id") or "", "name": name,
                                "input": inp, "parent": nested})
                        except Exception as e:
                            ui.event("error", f"[bridge] tool call handler: {e}",
                                     ui.DEBUG)
                    if not nested:
                        with self._lock:
                            if self._current:
                                self._current.tool_calls.append((name, inp))
                    self.on_tool_use(name, inp)
            return

        if etype == "user":
            # Overloaded event. Our replayed turn carries text blocks; a tool
            # result carries tool_result blocks and a top-level tool_use_result.
            if "tool_use_result" in event:
                # An Edit result carries a ready-made structuredPatch, so the
                # interface renders rather than infers. Reported, not dropped.
                try:
                    result = event["tool_use_result"]
                    if isinstance(result, dict):
                        # Which call this answers — a tab counts its
                        # sub-agents out by it (vscode design §13.3).
                        for block in event.get("message", {}).get("content", []):
                            if isinstance(block, dict) and block.get("tool_use_id"):
                                result = {**result,
                                          "_tool_use_id": block["tool_use_id"]}
                                if nested:
                                    result["_parent_tool_use_id"] = nested
                                break
                    self.on_tool_result(result)
                except Exception as e:
                    ui.event("error", f"[bridge] tool result handler: {e}", ui.DEBUG)
                return
            if nested:
                return      # a sub-agent's brief, not something the user said
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "text":
                    self.on_user_echo(block.get("text", ""))
            return

        if etype == "control_request":
            # The CLI asking US something — today that is only can_use_tool,
            # a tool call paused until we answer. Handed to the gate and NOT
            # awaited here: this is the read thread, and blocking it would
            # deafen the bridge to everything else the process says.
            req = event.get("request", {})
            if req.get("subtype") == "can_use_tool":
                if self.on_permission_meta is not None:
                    try:
                        self.on_permission_meta(event.get("request_id", ""), req)
                    except Exception:
                        pass
                self.on_permission(
                    event.get("request_id", ""),
                    req.get("tool_name", "?"),
                    req.get("input", {}) or {},
                )
            return

        if etype == "control_response":
            # Our own interrupt being acknowledged, or a mode switch being
            # answered — the latter has someone waiting to hear which.
            resp = event.get("response") or {}
            with self._lock:
                cb = self._control_waiters.pop(resp.get("request_id", ""), None)
            if cb is not None:
                ok = resp.get("subtype") == "success"
                try:
                    cb(ok, "" if ok else str(resp.get("error") or "refused"))
                except Exception:
                    pass
            return

        if etype == "result":
            # Which turn this belongs to is decided BEFORE anything is
            # written, and the answer is not always `_current`.
            failed_turn: tuple[int, str] | None = None
            with self._lock:
                target, orphan, expired = self._claim_result()
                current = self._current
                if target is not None:
                    interrupted = event.get("subtype") == "error_during_execution"
                    target.was_interrupted = interrupted
                    target.is_error = bool(event.get("is_error")) and not interrupted
                    target.cost_usd = event.get("total_cost_usd", 0.0) or 0.0
                    target.duration_ms = event.get("duration_api_ms", 0) or 0
                    usage = event.get("usage") or {}
                    target.cache_read = usage.get(
                        "cache_read_input_tokens", 0) or 0
                    target.cache_creation = usage.get(
                        "cache_creation_input_tokens", 0) or 0
                    target.input_tokens = usage.get(
                        "input_tokens", 0) or 0
                    target.output_tokens = usage.get(
                        "output_tokens", 0) or 0
                    mu = event.get("modelUsage")
                    target.model_usage = mu if isinstance(mu, dict) else {}
                    # The spend is real and lands on the turn that incurred
                    # it, orphan or not — an abandoned turn still cost money
                    # and still read a context, and a reader holding its
                    # handle is entitled to both. What it does NOT get is
                    # the next turn's seat.
                    target.resulted = True
                    ui.event(ui.KIND_NOTICE,
                             f"[cache] read {target.cache_read} · "
                             f"wrote {target.cache_creation} · "
                             f"ctx {target.context_tokens}", ui.DEBUG)
                    if target.is_error:
                        # The one place this fact stops being a blank
                        # `is_error=True` and starts being a sentence a
                        # human can act on — the CLI's own result fields
                        # plus its own recent stderr, not a guess.
                        target.error_detail = _format_error_detail(
                            event, self.stderr_tail(20))
                        failed_turn = (target.seq, target.error_detail)
            for lost in expired:
                ui.event("error",
                         f"[bridge] turn {lost.seq} was abandoned over "
                         f"{ORPHAN_RESULT_GRACE_S:g}s ago and its result "
                         f"never arrived; giving up on it, so its cost and "
                         f"usage are lost", ui.QUIET)
            if failed_turn is not None:
                ui.event("error",
                         f"[bridge] {self.platform} turn {failed_turn[0]} "
                         f"failed: {failed_turn[1]}", ui.QUIET)
            if orphan:
                # Loud on purpose. A late result is not a curiosity: it is
                # proof that `send`'s interrupt wait timed out, which is a
                # fault in its own right, and it is the ONLY record of what
                # the abandoned turn spent. Both ids, so a human reading the
                # log can say which turn this belonged to and which turn it
                # was very nearly charged to.
                ui.event("error",
                         f"[bridge] late result for abandoned turn "
                         f"{target.seq if target else '?'} arrived while turn "
                         f"{current.seq if current else '?'} is in flight — "
                         f"booked to turn {target.seq if target else '?'} "
                         f"(interrupted={target.was_interrupted if target else '?'}, "
                         f"${target.cost_usd if target else 0.0:.4f}, "
                         f"ctx {target.context_tokens if target else 0}); turn "
                         f"{current.seq if current else '?'} is still running "
                         f"and its waiters stay blocked", ui.QUIET)
                return
            with self._lock:
                self._engine_turn_open = False
            self._turn_done.set()
            return

        if etype == "rate_limit_event":
            info = event.get("rate_limit_info")
            if isinstance(info, dict):
                self.rate_limit_info = info
            return

        # anything else: metadata, not conversation.

    def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for line in self.proc.stderr:
            line = line.rstrip()
            if not line:
                continue
            if self._stderr_tail.full():
                try:
                    self._stderr_tail.get_nowait()
                except queue.Empty:
                    pass
            self._stderr_tail.put(line)
            if CFG.DEBUG:
                ui.event(ui.KIND_NOTICE, f"[claude stderr] {line}", ui.DEBUG)

    def stderr_tail(self, n: int = 10) -> list[str]:
        items = list(self._stderr_tail.queue)
        return items[-n:]


def _reap(proc, timeout: float) -> bool:
    """Wait for `proc` to exit. True if it did, False on timeout. Never
    raises — a failure to reap must not become an exception that some caller
    answers with a hard kill."""
    try:
        proc.wait(timeout=timeout)
        return True
    except Exception:
        return proc.poll() is not None


def bridge_for(*args, platform: Optional[str] = None, **kwargs) -> ClaudeBridge:
    """The live bridge class for the platform in effect, constructed.

    The one seam where "which CLI is the engine" becomes a running process.
    `platform` defaults to whatever `models.engine_status()` resolves right
    now — including its fallback, so a stored platform whose bridge cannot
    run degrades to Claude here exactly as it does in `models.resolve`,
    rather than the two disagreeing about which CLI is live.
    """
    from . import models
    name = platform or models.engine_status()["platform"]
    if name == "codex":
        # Deferred: codex_bridge imports this module.
        from .codex_bridge import CodexBridge
        return CodexBridge(*args, **kwargs)
    if name == models.GEMINI.name:
        # A CLI of its own, so the bridge is a second transport rather than
        # a second endpoint — but it is reached through this same seam, and
        # for the same reason: this is the only place a platform becomes a
        # process, so it is the only place the child's environment can be
        # built without the risk that comes of doing it anywhere wider.
        from .gemini_bridge import GeminiBridge
        # GEMINI_API_KEY and GEMINI_BASE_URL land in the CHILD's environment
        # and nowhere else — the DeepSeek rule, applied to an engine that is
        # a real subprocess rather than an endpoint. The CLI reads both
        # itself; the only case this covers is a key that arrived through
        # CFG's file layer and so is not already in os.environ. Empty means
        # the CLI's own sign-in, which is the normal case, so nothing is
        # set rather than an empty string being exported over it.
        extra = dict(kwargs.get("env_extra") or {})
        if CFG.GEMINI_API_KEY:
            extra["GEMINI_API_KEY"] = CFG.GEMINI_API_KEY
        if CFG.GEMINI_BASE_URL:
            extra["GEMINI_BASE_URL"] = CFG.GEMINI_BASE_URL
        if extra:
            kwargs["env_extra"] = extra
        return GeminiBridge(*args, **kwargs)
    if name == models.DEEPSEEK.name:
        # DeepSeek runs on the Claude CLI pointed at their Anthropic-
        # compatible endpoint. These two variables go into the CHILD's
        # environment and nowhere else — this function is the one place a
        # platform becomes a process, so it is the one place they can be
        # set without the risk that makes them dangerous. Exported into the
        # session's own environment instead, they would move the
        # conversation onto DeepSeek too, silently, and that is precisely
        # the outcome the worker/brain split exists to prevent.
        kwargs["env_extra"] = {
            **(kwargs.get("env_extra") or {}),
            "ANTHROPIC_BASE_URL": CFG.DEEPSEEK_BASE_URL,
            "ANTHROPIC_AUTH_TOKEN": CFG.DEEPSEEK_API_KEY,
            # The CLI prefers ANTHROPIC_API_KEY when both are present, and
            # this process may well have a real Anthropic one inherited
            # from the parent. Blanking it is what stops the worker falling
            # back to Anthropic's billing while claiming to be on DeepSeek.
            "ANTHROPIC_API_KEY": "",
        }
        return DeepSeekBridge(*args, **kwargs)
    return ClaudeBridge(*args, **kwargs)


class DeepSeekBridge(ClaudeBridge):
    """The Claude CLI pointed at DeepSeek's endpoint (`bridge_for` sets the
    environment). A class of its own only so `platform` says what it is:
    as a plain `ClaudeBridge` a DeepSeek conversation reported "claude",
    so its model resolved against Claude's table, a context swap rebuilt
    it as Claude, and a switch Claude ↔ DeepSeek looked like a no-op
    (the mislabel note)."""

    platform = "deepseek"
