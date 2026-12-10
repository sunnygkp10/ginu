"""Persistent Codex app-server stdio transport, normalized to Vori's Turn API.
Protocol: installed Codex 0.154.0 generate-json-schema.
The reader never waits for a response or user approval. Every RPC and turn
has its own identity; late notifications cannot complete a newer turn.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import time
import urllib.parse
import urllib.request

from . import brand
from .cli_bridge import ClaudeBridge, Turn
from .config import CFG


def _auth_error_reason(error) -> str:
    """This Codex `TurnError`, if it is a rejected credential. Else "".
    Structured, not prose. `codexErrorInfo` is Codex's own closed error
    category — the schema calls it exactly that, "closed error categories;
    native diagnostic payloads must not cross this boundary" — and it comes
    in two shapes, both verified against the installed 0.154.0's
    `app-server generate-json-schema --experimental`:

    - the bare string `"unauthorized"`, one of thirteen enum members; or
    - a one-key object variant (`responseStreamConnectionFailed`,
      `httpConnectionFailed`, `responseTooManyFailedAttempts`, …) which
      forwards the upstream status in `httpStatusCode`, 401 for a dead
      token.

    `TurnError.message` is also there and is also English. It is used for
    nothing but the words we show; the decision is taken off the fields.
    """
    if not isinstance(error, dict):
        return ""
    info = error.get("codexErrorInfo")
    if info == "unauthorized":
        return "the CLI's credential was rejected (unauthorized)"
    if isinstance(info, dict):
        for variant in info.values():
            if isinstance(variant, dict) and variant.get("httpStatusCode") == 401:
                return "the CLI's credential was rejected (401)"
    return ""


_SANDBOX_KEBAB = {"readOnly": "read-only", "workspaceWrite": "workspace-write"}


class CodexBridge(ClaudeBridge):
    platform = "codex"

    def __init__(self, *args, ephemeral=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.ephemeral = ephemeral
        self._rpc_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._rpc_seq = 0
        self._pending = {}
        self._turn_id = None
        self._started_at = 0.0
        self._items = {}
        self._streamed = set()
        self._permissions = {}
        self._compacting = False
        self.transcript_path = ""
        # Turns Codex reports as running on our thread, by turn id, with
        # when each was seen to start. Tracked whoever started them: `_handle`
        # ignores a turn's content once ours is done, so without this a turn
        # the session stopped waiting for — or one Codex runs on its own —
        # is invisible, and a context swap (an engine switch away from Codex)
        # would kill it mid-tool-call. `engine_turn_open` reads it.
        self._open_turns: dict[str, float] = {}

    def _argv(self):
        from .models import CODEX
        return [CODEX.binary, "app-server", "--listen", "stdio://"]

    def _write(self, message):
        with self._write_lock:
            if not self.alive or not self.proc.stdin:
                raise RuntimeError("Codex process is not running")
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()

    def _request(self, method, params, timeout=30):
        answer = queue.Queue(maxsize=1)
        with self._rpc_lock:
            self._rpc_seq += 1
            rid = self._rpc_seq
            self._pending[rid] = answer
        try:
            self._write({"id": rid, "method": method, "params": params})
            try:
                reply = answer.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError(f"Codex {method} timed out") from None
            if "error" in reply:
                raise RuntimeError(f"Codex {method}: {reply['error'].get('message', 'failed')}")
            return reply.get("result", {})
        finally:
            with self._rpc_lock:
                self._pending.pop(rid, None)

    def _policy(self) -> tuple[str, str]:
        """(approvalPolicy, sandboxPolicy type) for the effective Ginu mode
        — decision 0040. Read only is Codex's own
        `readOnly` + `never`: it declines writes itself and nothing reaches
        the gate. Every other mode is `workspaceWrite` + `untrusted`: the
        model is told it may write (under `readOnly` it concludes it cannot
        and never asks), while every non-trusted command
        and every patch still comes to vori's gate as a requestApproval.
        No mode is ungated any more: `never` + full access is how the
        serious list went uncaught."""
        from . import permissions
        if self._disallow_tools:
            return "never", "readOnly"
        mode = permissions.normalize_mode(
            self._permission_mode or CFG.PERMISSION_MODE) or permissions.ASK_MODE
        if mode == permissions.READ_ONLY:
            return "never", "readOnly"
        return "untrusted", "workspaceWrite"

    def _thread_params(self):
        # Approval routing stays with Vori, never the auto reviewer.
        approval, sandbox = self._policy()
        config = {"mcp_servers": {}, "web_search": "disabled"}
        # Vori owns delegation and permission policy. Do not introduce other
        # executors or account-connected tools behind its gate.
        for feature in ("apps", "plugins", "hooks", "multi_agent", "browser_use",
                        "computer_use", "in_app_browser", "image_generation",
                        "code_mode", "code_mode_host", "artifact"):
            config[f"features.{feature}"] = False
        if self._disallow_tools:
            config["features.shell_tool"] = False
        params = {"model": self.model, "cwd": self.workdir or CFG.WORKDIR or os.getcwd(),
                  "approvalPolicy": approval,
                  "approvalsReviewer": "user",
                  # thread/start spells the sandbox kebab-case; turn/start's
                  # sandboxPolicy.type is camelCase (decision 0040).
                  "sandbox": _SANDBOX_KEBAB[sandbox],
                  "config": config,
                  "developerInstructions": self.system_prompt or ""}
        if self._resume:
            params["threadId"] = self._resume
        else:
            params["ephemeral"] = self.ephemeral
        return params

    def start(self):
        super().start()
        try:
            self._request("initialize", {"clientInfo": {"name": brand.CLI_COMMAND, "version": "0.1.0"},
                                         "capabilities": {"experimentalApi": True}})
            self._write({"method": "initialized", "params": {}})
            result = self._request("thread/resume" if self._resume else "thread/start", self._thread_params())
            self.session_id = result["thread"]["id"]
            self.transcript_path = result["thread"].get("path") or ""
        except Exception:
            self.stop()
            raise

    def send(self, text):
        with self._send_lock:
            if not self._turn_done.is_set():
                self.interrupt()
                if not self._turn_done.wait(10):
                    raise TimeoutError("Codex did not finish the interrupted turn")
            with self._lock:
                if self._current:
                    self._current.superseded = True
                self._turn_seq += 1
                turn = Turn([], [], seq=self._turn_seq)
                self._current = turn
                self._turn_id = None
                self._items = {}
                self._streamed = set()
                self._compacting = text.strip() == "/compact"
                self._started_at = time.monotonic()
                self._turn_done.clear()
            try:
                if self._compacting:
                    self._request("thread/compact/start", {"threadId": self.session_id})
                else:
                    params = {"threadId": self.session_id, "model": self.model,
                              "input": [{"type": "text", "text": text}]}
                    # Per turn, not per thread: `turn/start` takes `effort`
                    # directly, so a tier change takes effect on the next
                    # turn without restarting the conversation. Omitted when
                    # empty — sending "" would be a value, and Codex would
                    # take it over the user's config.toml.
                    if self.effort:
                        params["effort"] = self.effort
                    # The permission policy rides every turn, so a mode
                    # switch lands on the next turn with no restart; Codex
                    # also keeps it as the thread default (0040).
                    approval, sandbox = self._policy()
                    params["approvalPolicy"] = approval
                    params["sandboxPolicy"] = {"type": sandbox}
                    result = self._request("turn/start", params)
                    with self._lock:
                        if self._current is turn:
                            self._turn_id = result["turn"]["id"]
            except Exception:
                turn.is_error = True
                self._turn_done.set()
                raise
            return turn

    def set_permission_mode(self, cli_mode, on_result=None):
        """Nothing to send now: the next `turn/start` carries the policy
        for the mode already on CFG (`_policy`). Never a respawn."""
        if on_result is not None:
            on_result(True, "")
        return True

    def interrupt(self):
        if self.alive and self._turn_id and not self._turn_done.is_set():
            try:
                self._request("turn/interrupt", {"threadId": self.session_id, "turnId": self._turn_id}, timeout=10)
            except RuntimeError as exc:
                # The turn can end between our check and Codex reading the
                # request. "No active turn" is the goal state of an
                # interrupt, not a failure — and callers fire this from the
                # utterance path, where a raise becomes a traceback on screen.
                if "no active turn" not in str(exc).lower():
                    raise

    def _read_stdout(self):
        proc = self.proc
        try:
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                try:
                    self._handle(event)
                except Exception as exc:
                    # A broken handler must result in failure, not an empty
                    # successful turn and not a reader thread that vanishes.
                    self._fail(str(exc))
        finally:
            self._fail("Codex stream closed")
            with self._rpc_lock:
                for waiting in self._pending.values():
                    if waiting.empty():
                        waiting.put_nowait({"error": {"message": "Codex stream closed"}})

    def _fail(self, message):
        with self._lock:
            if self._current and not self._turn_done.is_set():
                self._current.is_error = True
                if self._compacting:
                    self._current.compact_error = message
            self._turn_done.set()
        if self._stderr_tail.full():
            self._stderr_tail.get_nowait()
        self._stderr_tail.put_nowait(message)

    def _handle(self, event):
        method = event.get("method")
        if method is None and "id" in event:
            with self._rpc_lock:
                pending = self._pending.get(event["id"])
                if pending is not None and pending.empty():
                    pending.put_nowait(event)
            return
        p = event.get("params") or {}
        if "id" in event:
            self._approval(event["id"], method, p)
            return
        if p.get("threadId") == self.session_id:
            self._track_open_turn(method, p)
        if p.get("threadId") != self.session_id or self._turn_done.is_set():
            return
        if method == "turn/started":
            self._turn_id = p["turn"]["id"]
        turn_id = p.get("turnId") or (p.get("turn") or {}).get("id")
        if turn_id and self._turn_id and turn_id != self._turn_id:
            return
        turn = self._current
        if turn is None:
            return
        if method == "item/agentMessage/delta":
            self._streamed.add(p["itemId"])
            self.on_text(p.get("delta", ""))
        elif method in ("item/started", "item/completed"):
            item = p["item"]
            self._items[item["id"]] = item
            kind = item["type"]
            if method == "item/started" and kind == "commandExecution":
                inp = {"command": item.get("command", ""), "cwd": item.get("cwd", "")}
                turn.tool_calls.append(("Bash", inp))
                self.on_tool_use("Bash", inp)
            elif method == "item/started" and kind == "fileChange":
                for change in item.get("changes", []):
                    inp = {"file_path": change["path"], "patch": change.get("diff", "")}
                    turn.tool_calls.append(("Edit", inp))
                    self.on_tool_use("Edit", inp)
            elif method == "item/completed" and kind == "agentMessage":
                text = item.get("text", "")
                turn.text_blocks.append(text)
                if item["id"] not in self._streamed:
                    self.on_text(text)
                self.on_block_end()
            elif method == "item/completed" and kind == "userMessage":
                for content in item.get("content", []):
                    if content.get("type") == "text":
                        self.on_user_echo(content.get("text", ""))
            elif method == "item/completed" and kind in ("commandExecution", "fileChange"):
                self.on_tool_result(item)
            elif method == "item/completed" and kind == "contextCompaction":
                turn.compacted = True
                if self._compacting:
                    self._turn_done.set()
        elif method == "item/fileChange/patchUpdated":
            self._items[p["itemId"]] = {"changes": p.get("changes", [])}
        elif method == "thread/tokenUsage/updated":
            usage = (p.get("tokenUsage") or {}).get("last") or {}
            turn.cache_read = usage.get("cachedInputTokens", 0)
            turn.input_tokens = max(0, usage.get("inputTokens", 0) - turn.cache_read)
            turn.output_tokens = usage.get("outputTokens", 0)
            # `last` is this one call's own breakdown, and this event can
            # fire several times per turn as Codex works through a tool-use
            # round trip — same shape as the Claude bridge's per-`assistant`-
            # event usage. Track the running max rather than overwriting, so
            # a later, smaller call can't hide an earlier peak.
            call_tokens = turn.cache_read + turn.input_tokens
            if call_tokens > turn.max_call_tokens:
                turn.max_call_tokens = call_tokens
        elif method == "turn/completed":
            status = p["turn"].get("status")
            turn.was_interrupted = status == "interrupted"
            turn.is_error = status == "failed" or bool(p["turn"].get("error"))
            turn.duration_ms = int((time.monotonic() - self._started_at) * 1000)
            turn_error = p["turn"].get("error")
            if isinstance(turn_error, dict) and "codexErrorInfo" in turn_error:
                turn.codex_error_info = turn_error.get("codexErrorInfo")
            reason = _auth_error_reason(turn_error)
            if reason:
                self._note_auth_failure(reason, final=True)
            if self._compacting and not turn.compacted:
                turn.compact_error = "Codex did not confirm compaction"
            self._turn_done.set()
        elif method == "error":
            # `willRetry` is Codex's own word for "this is not the end", and
            # a retrying error was previously dropped whole. For an auth
            # error that dropped the only early warning there was: the turn
            # then sat there re-failing until the retries ran out, which is
            # the same three-minute silence the Claude side has. Recorded on
            # both branches now; only a terminal one fails the turn.
            error = p.get("error") or {}
            reason = _auth_error_reason(error)
            final = not p.get("willRetry")
            if reason:
                self._note_auth_failure(reason, final=final)
            if final:
                if "codexErrorInfo" in error and self._current is not None:
                    self._current.codex_error_info = error.get("codexErrorInfo")
                self._fail(error.get("message", "Codex failed"))

    def _track_open_turn(self, method, p):
        if method not in ("turn/started", "turn/completed"):
            return
        tid = str((p.get("turn") or {}).get("id") or p.get("turnId") or "")
        if not tid:
            return
        with self._lock:
            if method == "turn/started":
                self._open_turns[tid] = time.monotonic()
            else:
                self._open_turns.pop(tid, None)

    @property
    def engine_turn_open(self) -> bool:
        """True while Codex is doing anything at all on this thread: a turn
        of ours that has not completed (the session may have stopped waiting
        on it), any turn Codex reports started and not completed, or an
        approval still owed an answer. The base class learns this from the
        Claude stream; this transport never fed it, so the swap's gap check
        saw a Codex process mid-tool-call as idle (engine switching §5).
        A turn reported open for longer than a background job is allowed
        (`BG_TASK_STALE_S`) is written off as lost, so a report that never
        comes cannot hold the gap shut for good."""
        from .cli_bridge import BG_TASK_STALE_S
        if not self.alive:
            return False
        now = time.monotonic()
        with self._lock:
            self._open_turns = {k: t for k, t in self._open_turns.items()
                                if now - t < BG_TASK_STALE_S}
            ours = (self._current is not None and not self._turn_done.is_set()
                    and now - self._started_at < BG_TASK_STALE_S)
            return bool(ours or self._open_turns or self._permissions)

    def _lease_allows(self, path):
        port = self._env_extra.get("VORI_LEASE_PORT")
        if not port:
            return True
        query = urllib.parse.urlencode({"path": path, "lease": self._env_extra.get("VORI_LEASE_ID", "")})
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{int(port)}/lease-check?{query}",
                headers={"X-Vori-Key": self._env_extra.get("VORI_LEASE_KEY", "")})
            with urllib.request.urlopen(request, timeout=2) as response:
                return bool(json.load(response).get("allow", True))
        except Exception:
            return True  # Same cooperative-lock failure policy as lease_hook.py.

    def _approval(self, rid, method, params):
        if method not in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            self._write({"id": rid, "error": {"code": -32601, "message": f"{brand.NAME} does not support {method}"}})
            return
        if params.get("threadId") != self.session_id or self._disallow_tools:
            self._write({"id": rid, "result": {"decision": "decline"}})
            return
        if method == "item/commandExecution/requestApproval":
            inputs = [("Bash", {"command": params.get("command") or "", "cwd": params.get("cwd") or ""})]
        else:
            changes = self._items.get(params["itemId"], {}).get("changes", [])
            if not changes or any(not self._lease_allows(c["path"]) for c in changes):
                self._write({"id": rid, "result": {"decision": "decline"}})
                return
            inputs = [("Edit", {"file_path": c["path"], "patch": c.get("diff", "")}) for c in changes]
        group = {"rid": rid, "remaining": len(inputs), "allow": True}
        from . import permissions
        mode = permissions.normalize_mode(
            self._permission_mode or CFG.PERMISSION_MODE)
        for index, (_name, inp) in enumerate(inputs):
            self._permissions[f"{rid}:{index}"] = (group, inp)
        for index, (name, inp) in enumerate(inputs):
            request_id = f"{rid}:{index}"
            if mode == permissions.READ_ONLY:
                self.respond_permission(request_id, False)
            else:
                self.on_permission(request_id, name, inp)

    def respond_permission(self, request_id, allow, message="", updated_input=None):
        entry = self._permissions.pop(request_id, None)
        if entry is None:
            return
        group, original = entry
        # Codex approvals cannot rewrite arguments. Refuse a requested hook
        # rewrite rather than silently approving the unmodified command.
        if updated_input is not None and updated_input != original:
            allow = False
        group["allow"] = group["allow"] and allow
        group["remaining"] -= 1
        if not group["remaining"]:
            self._write({"id": group["rid"], "result": {"decision": "accept" if group["allow"] else "decline"}})
