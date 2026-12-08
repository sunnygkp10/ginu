"""Persistent Gemini / Antigravity CLI stdio transport, normalized to Vori's Turn API.

Protocol: Gemini CLI (agy / gemini) stream-json mode. One long-lived
process, spawned once and talked to over stdin/stdout for the life of the
session — the same shape as the Claude and Codex bridges, and deliberately
NOT an HTTP client. Nothing in this module imports a network library.

The two halves of that protocol are not equally established, and the
difference matters to anyone reading this as a spec:

READ side — grounded in the shipped binary. The CLI's own changelog
documents the stream-json output as "typed `init`, `step_update`, and
terminal `result` events with a stable, closed-vocabulary `step_type`
discriminator", and the binary carries every identifier `_handle` reads
(`step_update`, `step_type`, `agent_response`, `text_delta`,
`conversation_id`, and the `cache_read_tokens` usage key).

  {"event": "init", "conversation_id": "..."}
  {"event": "step_update", "step_update": {...}}
  {"event": "result", "result": {...}}

WRITE side — NOT yet verified against the binary:

  {"event": "user", "message": {"content": prompt}}
  {"event": "interrupt"}
`agy --help` confirms `--input-format stream-json` reads "one NDJSON
message per line from stdin, and runs a turn for each", but the exact
envelope those messages carry has not been checked with a live run. The
binary does contain `streamInputUserMessage` and `streamInputContentBlock`
type names, which hints at a content-block shape nearer the Claude
bridge's than the flat string below. Treat the write side as the one thing
a live probe must settle before Gemini is trusted to hold a conversation;
it is recorded as still open.
"""
from __future__ import annotations

import json
import os
import time

from .cli_bridge import ClaudeBridge, Turn
from .config import CFG
from . import ui

#: `agy --effort` accepts exactly these three — read off the installed
#: binary's own `--help`, not assumed from the Codex axis,
#: which has six.
#:
#: The guard is still kept, though its original cause is gone:
#: `ClaudeBridge.__init__` used to resolve `self.effort` against the
#: SESSION's platform (engine switching), so a worker
#: spawned from a Codex session arrived here holding "xhigh". A caller
#: that passes `effort=` explicitly can still hand it one.
#: Passing that through would fail the spawn on an unknown flag value, and
#: the failure would look like Gemini being broken rather than effort
#: leaking across engines. `GEMINI.efforts` is empty on purpose — the model
#: id already names the tier's depth — so nothing legitimate is dropped.
_EFFORTS = frozenset({"low", "medium", "high"})


class GeminiBridge(ClaudeBridge):
    """Persistent Gemini / Antigravity stream-json transport."""

    platform = "gemini"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._gemini_turn_at = 0.0
        if not self._model_override:
            # The base resolves a missing model against the SESSION's
            # platform, which is right for a bridge whose engine *is* the
            # session's and wrong for this one. `bridge_for(platform="gemini")`
            # from a Claude session would otherwise hand agy `--model opus`,
            # a name it does not have, and the failure would read as Gemini
            # being broken rather than as resolution leaking across engines.
            # Callers that name a model are untouched: `workers.py` resolves
            # it against the worker's own platform already, which is why the
            # real spawn paths were never hit by this.
            from . import models
            self.model = models.resolve(models.MAIN, platform=self.platform)

    @property
    def engine_turn_open(self) -> bool:
        """True while a turn sent to agy has not resulted, as well as the
        base class's engine-started turn. agy's own event shape never feeds
        the base flag, so without this the swap's gap check saw a Gemini
        process mid-tool-call as idle once the session stopped waiting on
        it (engine switching §5). Bounded like a background job's report."""
        from .cli_bridge import BG_TASK_STALE_S
        if not self.alive:
            return False
        with self._lock:
            ours = self._current is not None and not self._turn_done.is_set()
            started = self._gemini_turn_at
        if ours and time.monotonic() - started < BG_TASK_STALE_S:
            return True
        return super().engine_turn_open

    def _argv(self) -> list[str]:
        from .models import GEMINI
        argv = [
            GEMINI.binary,
            # `-p=` and not a bare `-p`: print mode is what routes the run
            # through --input-format, and `-p` is the short alias for it.
            # The empty value is deliberate — prompts arrive on stdin, not
            # in argv. NOTE: this is the one flag here not confirmed against
            # the shipped binary.
            "-p=",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
        ]
        if self._resume:
            argv += ["--conversation", self._resume]
        if self.model:
            argv += ["--model", self.model]
        if self.effort and self.effort in _EFFORTS:
            argv += ["--effort", self.effort]
        # agy speaks no approval protocol vori can answer (no prompt tool), so
        # only two Ginu modes are honest here (permission-modes design §1.3, 0040 §3):
        #
        # - Full auto: `--dangerously-skip-permissions`. UNGATED — the
        #   serious list is not caught on this engine, and the spawn says so
        #   (`permissions.note_ungated`).
        # - Read only: the plain headless spawn. Verified: `agy -p` with no
        #   bypass flag auto-denies every tool permission it cannot prompt
        #   for ("a tool required the write_file permission that headless
        #   mode cannot prompt for, so it was auto-denied").
        #
        # Ask and Edit automatically would need agy to ask vori, which it
        # cannot: refused with the reason rather than approximated. The main
        # engine falls back to Read only instead — the narrower of the two
        # honest modes — because a session that cannot start is worse than
        # one that asks you to switch. `disallow_tools` has no verified agy
        # equivalent and must NOT take the bypass branch (auto-approving
        # every tool is the inverse of "allow no tools").
        from . import permissions
        raw = self._permission_mode or CFG.PERMISSION_MODE
        mode = permissions.normalize_mode(raw) or permissions.ASK_MODE
        if self._disallow_tools:
            raise RuntimeError(
                "the Gemini engine has no verified way to deny every tool, "
                "so a no-tools bridge is refused rather than run with tools. "
                "See docs/architecture.md.")
        why = permissions.mode_unavailable("gemini", mode)
        if why and self._permission_mode is None:
            mode = permissions.READ_ONLY
        elif why:
            raise permissions.ModeUnavailable(why)
        if mode == permissions.FULL_AUTO:
            argv += ["--dangerously-skip-permissions"]
        for d in CFG.EXTRA_DIRS.split(","):
            d = os.path.expanduser(d.strip())
            if d:
                argv += ["--add-dir", d]
        return argv

    def send(self, text: str) -> Turn:
        """Write one user turn as Gemini CLI stream-json input."""
        if not self.alive:
            raise RuntimeError("gemini process is not running")
        if not self._turn_done.is_set():
            self.interrupt()
            if not self._turn_done.wait(timeout=10.0):
                ui.event("error",
                         "[bridge] previous turn never resulted; sending anyway",
                         ui.QUIET)
        msg = {
            "event": "user",
            "message": {
                "content": text,
            },
        }
        with self._lock:
            if self._current is not None:
                self._current.superseded = True
            self._turn_seq += 1
            turn = Turn(text_blocks=[], tool_calls=[], seq=self._turn_seq)
            self._current = turn
            self._gemini_turn_at = time.monotonic()
            self._turn_done.clear()
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()
        return turn

    def set_permission_mode(self, cli_mode, on_result=None):
        """Not a Claude control request: Gemini takes no in-place switch
        (yet), so the caller respawns."""
        return False

    def interrupt(self) -> None:
        """Cut the current turn off mid-flight."""
        if not self.alive:
            return
        self._interrupt_count += 1
        msg = {
            "event": "interrupt",
        }
        try:
            assert self.proc and self.proc.stdin
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except Exception:
            pass

    def _handle(self, event: dict) -> None:
        # Fallback to ClaudeBridge._handle if event carries Claude-style structure.
        if "type" in event and "event" not in event:
            super()._handle(event)
            return

        ev_name = event.get("event")

        if ev_name == "init":
            cid = event.get("conversation_id")
            if not cid:
                init_data = event.get("init", {})
                if isinstance(init_data, dict):
                    cid = init_data.get("conversation_id")
            if cid and self.session_id is None:
                self.session_id = cid
            return

        if ev_name == "step_update":
            step = event.get("step_update", {})
            if not isinstance(step, dict):
                return
            cid = step.get("conversation_id")
            if cid and self.session_id is None:
                self.session_id = cid

            stype = step.get("step_type")
            state = step.get("state")

            if stype == "agent_response":
                delta = step.get("text_delta", "")
                if delta:
                    self.on_text(delta)
                    with self._lock:
                        if self._current:
                            self._current.text_blocks.append(delta)
                if state == "DONE":
                    self.on_block_end()
                    usage = step.get("usage", {})
                    if usage and isinstance(usage, dict):
                        with self._lock:
                            if self._current:
                                self._current.input_tokens = usage.get(
                                    "input_tokens", self._current.input_tokens)
                                self._current.output_tokens = usage.get(
                                    "output_tokens", self._current.output_tokens)
                                self._current.cache_read = usage.get(
                                    "cache_read_tokens", self._current.cache_read)
                return

            if stype == "tool":
                tool_name = step.get("tool_name") or ""
                tool_info = step.get("tool_info", {})
                if not isinstance(tool_info, dict):
                    tool_info = {}
                if not tool_name and "name" in tool_info:
                    tool_name = tool_info["name"]
                params = tool_info.get("parameters") or {}

                if state == "ACTIVE":
                    with self._lock:
                        if self._current:
                            self._current.tool_calls.append((tool_name, params))
                    self.on_tool_use(tool_name, params)
                elif state in ("DONE", "ERROR") or "result" in tool_info or "error" in tool_info:
                    try:
                        self.on_tool_result(tool_info)
                    except Exception as e:
                        if CFG.DEBUG:
                            ui.event("error", f"[bridge] tool result handler: {e}", ui.DEBUG)
                return

            return

        if ev_name == "result":
            res = event.get("result", {})
            if not isinstance(res, dict):
                res = {}
            cid = res.get("conversation_id")
            if cid and self.session_id is None:
                self.session_id = cid

            # Held only to mutate the turn. The auth call below must NOT be
            # made from inside this block: `_note_auth_failure` takes
            # `self._lock` itself, the lock is a plain non-reentrant
            # `threading.Lock`, and calling it here deadlocks the read thread
            # outright — on the one event where a person most needs the news.
            # The base class gets this right (its `api_retry` branch calls
            # `_note_auth_failure` outside the lock); this handler did not,
            # and it was invisible until the refusal side was exercised.
            auth_detail = ""
            with self._lock:
                turn = self._current
                if turn:
                    status = res.get("status")
                    if status and status != "SUCCESS":
                        turn.is_error = True
                        err = str(res.get("error") or "")
                        err_lower = err.lower()
                        # Prose, because no structured auth field on this
                        # CLI's result event has been confirmed — the least
                        # bad option, and the Turn docstring's warning about
                        # matching English applies. Kept deliberately narrow:
                        # these are words that appear in a rejected-credential
                        # message and essentially nowhere else. A bare "auth"
                        # was in this list and is gone from it, because it
                        # matches "author" and would mark an ordinary tool
                        # failure as a dead credential.
                        if any(w in err_lower for w in
                               ("unauthorized", "unauthenticated", "401",
                                "credential", "permission denied", "api key")):
                            auth_detail = f"Gemini credential rejected: {err}"
                    usage = res.get("usage")
                    if isinstance(usage, dict):
                        turn.input_tokens = usage.get("input_tokens", turn.input_tokens)
                        turn.output_tokens = usage.get("output_tokens", turn.output_tokens)
                        turn.cache_read = usage.get("cache_read_tokens", turn.cache_read)
                    duration_s = res.get("duration_seconds")
                    if isinstance(duration_s, (int, float)):
                        turn.duration_ms = int(duration_s * 1000)
                    resp = res.get("response")
                    if resp and not turn.text_blocks:
                        turn.text_blocks.append(str(resp).strip())
            # Outside the lock, for the reason written above it.
            if auth_detail:
                self._note_auth_failure(auth_detail)
            self._turn_done.set()
            return
