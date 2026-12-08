"""Running an integration's probe and its repair (Extensions design §3.3.1
and §3.3.3, implementation task 26 `integrationprobe`).

Task 25 (`integrations.py`) owns the definition and never spawns anything.
This module is the half that touches the machine: it runs the probe, stores
the verdict, and runs the repair. Everything it stores is **machine-local**
— `~/.vori/local.json`, never the vault — because "the handshake worked on
this laptop at 09:14" is a fact about this laptop and would be a lie in git.

## Five states, and the three-outcome discipline

`vori/verify.py` established the rule this module inherits: **an unreadable
answer resolves to the not-a-failure verdict, never the accusing one.** Its
three outcomes become five here, because an integration can also be waiting
on a credential and can also never have been checked:

| state | what it means |
|---|---|
| `ok` | we reached it and it answered properly |
| `needs_credentials` | a required secret is absent, or the keychain is unavailable — **the probe was not run** |
| `failing` | the far end said no, in a way we could read |
| `unreachable` | every unclassifiable failure: timeout, spawn failure, DNS, a 500 |
| `pending` | nothing has been checked yet |
`unreachable` is the sink, deliberately. A probe that times out has told us
nothing about the integration, and marking it `failing` would teach the user to
ignore the mark — the same reasoning that keeps a private repo out of
`missing` in `verify.py`.
**`flagged` is derived, never stored** (design §3.3.1, Work's two rules): an
ever-ok → not-ok transition, or two consecutive **unattended** strikes. A
probe the user asked for is attended and never adds a strike, so one blip while they
are watching the screen never becomes a notification.

## Status is a past-tense fact

A stdio MCP server lives only as long as the Claude Code process that
spawned it. Nothing stays connected outside a running worker, so "connected"
here means: vori launched the server, got an `initialize` handshake back,
and closed it. Every record carries `checked_at` for exactly that reason —
the screen shows a chip and a timestamp, never a live dot (IN-11).

**Probes run on:** create · an edit that changes how the thing is reached ·
an explicit retry · session start · a dreamer pass. **Never on a page load,
never on a poll** — which is enforced rather than documented: `reason` is a
required argument checked against `PROBE_REASONS`, and there is no reason
string a render or a timer could pass.

## IN-16 — a reconnect never breaks a running task

`reconnect` finds the OS processes matching an `mcp` definition's command
and args and kills the ones that are not descendants of a live Claude
process. If **any** match belongs to one, the whole reconnect refuses and
names the task: killing the orphans and sparing the owned one would be half
an action, and the caller asked for a reconnect, not for a cull. The
ancestry walk fails safe — a process table we cannot read, a chain we cannot
follow, an owner we cannot name all resolve to *protected*, because the
expensive mistake here is killing a worker mid-task.

## An interactive repair claims nothing

`repair.interactive` opens a browser and hands the problem to a human. This
module starts it, says once that it is waiting, and then **re-probes** — the
only thing that can write `ok` into the record is a probe that observed one.
There is no path from "the login command exited 0" to "you are signed in"
(IN-9).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .. import cli_discovery, tasks, winproc
from ..config import CFG
from ..state.registry import HandlerError
from ..storage import paths as storage_paths
from ..storage import secrets as secrets_store
from ..verify import NETWORK_WORDS
from . import index as ext_index
from . import integrations
from . import register_area

# ── the five states ──────────────────────────────────────────────────────

OK = "ok"
NEEDS_CREDENTIALS = "needs_credentials"
FAILING = "failing"
UNREACHABLE = "unreachable"
PENDING = "pending"

STATES: tuple[str, ...] = (OK, NEEDS_CREDENTIALS, FAILING, UNREACHABLE, PENDING)
#: Everything that is not `ok` and not "never asked". `flagged` is derived
#: off this set, so a state added later is in it by omission rather than by
#: being remembered.
NOT_OK: tuple[str, ...] = (NEEDS_CREDENTIALS, FAILING, UNREACHABLE)

# ── the five reasons a probe may run ─────────────────────────────────────

CREATE = "create"
EDIT = "edit"
RETRY = "retry"
SESSION_START = "session-start"
DREAMER = "dreamer"

#: The whole list, and it is a list rather than a docstring because this is
#: the enforcement of "never on a page load, never on a poll": a render has
#: no reason string to pass, so it cannot probe by accident.
PROBE_REASONS: tuple[str, ...] = (CREATE, EDIT, RETRY, SESSION_START, DREAMER)

#: Nobody is watching these two, so their failures accumulate into a strike.
#: The three the user triggered themselves never do — they are already looking at the
#: answer, and a notification about it would be telling them what they can see.
UNATTENDED_REASONS: frozenset[str] = frozenset({SESSION_START, DREAMER})

#: Two in a row (design §3.3.1). One blip is not a notification.
STRIKES_TO_FLAG = 2

#: Where in `local.json` the verdicts live.
LOCAL_KEY = "integration_status"

#: How much of a far end's own words we keep. Enough to recognise the
#: failure, short enough to sit on one line of a modal.
REASON_CAP = 160

#: How long an `initialize` handshake gets. An `mcp` definition carries no
#: probe block to hold a timeout — for that kind the probe is not a field at
#: all (task 25) — so the number lives here, one for the machine.
MCP_PROBE_TIMEOUT_S = integrations.DEFAULT_PROBE_TIMEOUT_S

#: The MCP protocol version vori speaks when it introduces itself. A server
#: that wants a different one says so in its `initialize` reply, which is a
#: readable no rather than a mystery — exactly the distinction this module
#: is built on.
MCP_PROTOCOL = "2025-06-18"


def _short(text: object, cap: int = REASON_CAP) -> str:
    s = re.sub(r"\s+", " ", str(text)).strip()
    return s[:cap]


# ── what the far end said, before it is a verdict ────────────────────────

@dataclass(frozen=True)
class Completed:
    """One finished command. `spawn_error` and `timed_out` are separate from
    `rc` on purpose: "it exited 1" and "it never started" are different
    answers and only the first one is about the integration."""
    rc: int = 0
    out: str = ""
    err: str = ""
    timed_out: bool = False
    spawn_error: str = ""


@dataclass(frozen=True)
class Handshake:
    """An `initialize` exchange. `said_no` is a refusal we could read — a
    JSON-RPC error, an HTTP 401 — and becomes `failing`. `error` is
    everything else and becomes `unreachable`. Both empty means it worked."""
    ok: bool = False
    said_no: str = ""
    error: str = ""
    tools: tuple[str, ...] = ()
    server_version: str = ""


@dataclass(frozen=True)
class Result:
    """One probe's verdict. `reason` is always what we observed, never a
    judgement — it is quoted on the screen and read out loud."""
    status: str
    reason: str
    tools: tuple[str, ...] = ()
    server_version: str = ""


# ── the one way out to the machine ───────────────────────────────────────
#
# Everything that spawns a process, opens a socket or reads the process
# table goes through a Runner, so the tests drive all five states, the
# IN-16 refusal and the interactive flow without a single real process.

@dataclass
class Runner:
    def command(self, run: str, timeout_s: int, env: Mapping[str, str],
                cwd: str | None = None) -> Completed:
        """A `command` integration's probe or repair. A shell line, because
        that is what the field holds — `cloudtool whoami`, flags and all.

        `cwd` is optional and unused by any probe/repair call site — it
        exists so a workflow's `call` step (task 61,
        `vori/extensions/workflow_call.py`) can reuse this one execution
        path instead of a second copy of the same three `subprocess`
        exceptions."""
        try:
            p = subprocess.run(run, shell=True, capture_output=True, text=True,
                               timeout=timeout_s, env=dict(env), cwd=cwd,
                               creationflags=winproc.creationflags())
        except subprocess.TimeoutExpired:
            return Completed(timed_out=True)
        except OSError as e:
            return Completed(spawn_error=_short(e))
        return Completed(rc=p.returncode, out=p.stdout or "", err=p.stderr or "")

    def start(self, run: str, env: Mapping[str, str]) -> Any:
        """An interactive repair: started and left running, because the next
        thing that happens is a human at a browser tab."""
        try:
            return subprocess.Popen(run, shell=True, env=dict(env),
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    creationflags=winproc.creationflags())
        except OSError as e:
            raise HandlerError("unavailable", f"could not start it: {_short(e)}")

    def wait(self, handle: Any, timeout_s: int) -> bool:
        """True when it finished inside the timeout. A False here is not a
        failure — an interactive flow is allowed to outlive its own command,
        and the probe afterwards is what decides anything."""
        try:
            handle.wait(timeout=timeout_s)
            return True
        except Exception:
            return False

    def handshake(self, spec: Mapping[str, Any], timeout_s: int,
                  env: Mapping[str, str], headers: Mapping[str, str]) -> Handshake:
        transport = str(spec.get("transport") or "stdio")
        if transport == "stdio":
            return _stdio_handshake(spec, timeout_s, env)
        return _http_handshake(spec, timeout_s, headers)

    def processes(self) -> list[dict[str, Any]]:
        """`[{pid, ppid, command}]` — every process on the machine. Read
        only; deciding a fate is `reconnect`'s job and it does it out loud."""
        try:
            r = subprocess.run(["ps", "-eo", "pid=,ppid=,command="],
                               capture_output=True, text=True, timeout=10,
                               creationflags=winproc.creationflags())
        except Exception:
            return []
        if r.returncode != 0:
            return []
        out: list[dict[str, Any]] = []
        for line in r.stdout.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            try:
                out.append({"pid": int(parts[0]), "ppid": int(parts[1]),
                            "command": parts[2]})
            except ValueError:
                continue
        return out

    def kill(self, pid: int) -> bool:
        try:
            os.kill(pid, 15)
            return True
        except OSError:
            return False


_runner = Runner()


def _R(runner: Runner | None) -> Runner:
    return runner or _runner


def default_runner() -> Runner:
    """The one this module reaches for on its own when a caller passes no
    `runner` — real by default, swapped for a fake in a test the same way
    `probe_mod._runner = r` already does for this module's own tests.
    `vori/extensions/workflow_call.py`'s `call` step uses this so its own
    command execution shares one machine with whatever probe/repair it
    just ran, instead of defaulting to a second, unrelated `Runner()`."""
    return _runner


# ── the MCP handshake ────────────────────────────────────────────────────

def _rpc(idx: int, method: str, params: dict[str, Any] | None = None) -> str:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if idx:
        msg["id"] = idx
    if params is not None:
        msg["params"] = params
    return json.dumps(msg) + "\n"


_INIT_PARAMS = {
    "protocolVersion": MCP_PROTOCOL,
    "capabilities": {},
    "clientInfo": {"name": "vori", "version": "1"},
}


#: The reader thread's "the pipe is closed" signal, distinct from "nothing
#: yet" so a server that exits is noticed in milliseconds rather than at the
#: timeout — the difference between a fast honest answer and a slow one.
_EOF = object()


def _read_reply(lines: "list[str]", pump: Callable[[float], Any],
                want: int, deadline: float) -> dict[str, Any] | None:
    """The next JSON-RPC reply carrying `want`, or None if the pipe closes
    or the deadline passes first. Anything else on the pipe — a log line, a
    notification — is skipped rather than treated as an answer, because a
    server writing to stdout is untidy, not broken."""
    while time.monotonic() < deadline:
        line = pump(max(0.05, deadline - time.monotonic()))
        if line is _EOF:
            return None
        if line is None:
            continue
        line = str(line).strip()
        if not line:
            continue
        lines.append(line)
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and msg.get("id") == want:
            return msg
    return None


def _stdio_handshake(spec: Mapping[str, Any], timeout_s: int,
                     env: Mapping[str, str]) -> Handshake:
    """Spawn it, say hello, ask what it can do, close it. The whole point of
    §3.3.1: this is a moment, not a connection anyone holds."""
    import queue as _queue

    argv = [str(spec.get("command") or ""), *[str(a) for a in spec.get("args") or []]]
    if not argv[0]:
        return Handshake(error="no command to spawn")
    argv[0] = cli_discovery.resolve_binary(argv[0]) or argv[0]
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=dict(env),
                                creationflags=winproc.creationflags())
    except OSError as e:
        return Handshake(error=f"could not start it: {_short(e)}")

    q: "_queue.Queue[Any]" = _queue.Queue()

    def pump_stdout() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                q.put(line)
        except Exception:
            pass
        q.put(_EOF)

    threading.Thread(target=pump_stdout, daemon=True).start()

    def pump(budget: float) -> Any:
        try:
            return q.get(timeout=budget)
        except _queue.Empty:
            return None

    deadline = time.monotonic() + max(1, timeout_s)
    seen: list[str] = []
    try:
        assert proc.stdin is not None
        proc.stdin.write(_rpc(1, "initialize", _INIT_PARAMS))
        proc.stdin.flush()
        reply = _read_reply(seen, pump, 1, deadline)
        if reply is None:
            try:
                proc.wait(timeout=1)     # the pipe closing precedes the exit
            except Exception:
                pass
            if proc.poll() is not None:
                err = _short((proc.stderr.read() if proc.stderr else "") or "")
                return Handshake(error="it exited before answering"
                                       + (f": {err}" if err else ""))
            return Handshake(error=f"no initialize answer within {timeout_s}s")
        if "error" in reply:
            return Handshake(said_no=_short(_rpc_error(reply)))

        result = reply.get("result") or {}
        version = ""
        if isinstance(result, Mapping):
            info = result.get("serverInfo")
            if isinstance(info, Mapping):
                version = str(info.get("version") or "")

        tools: tuple[str, ...] = ()
        try:
            proc.stdin.write(_rpc(0, "notifications/initialized"))
            proc.stdin.write(_rpc(2, "tools/list", {}))
            proc.stdin.flush()
            listed = _read_reply(seen, pump, 2, deadline)
            tools = _tool_names(listed)
        except Exception:
            # A server that will not list its tools still shook hands. The
            # handshake is the probe; the tool list is a nicety on top of it.
            pass
        return Handshake(ok=True, tools=tools, server_version=version)
    except (BrokenPipeError, OSError) as e:
        return Handshake(error=_short(e))
    finally:
        _close(proc)


def _rpc_error(reply: Mapping[str, Any]) -> str:
    err = reply.get("error")
    if isinstance(err, Mapping):
        msg = str(err.get("message") or "").strip()
        code = err.get("code")
        return f"{msg} (code {code})" if msg else f"it answered with error {code}"
    return str(err)


def _tool_names(listed: Any) -> tuple[str, ...]:
    if not isinstance(listed, Mapping):
        return ()
    result = listed.get("result")
    if not isinstance(result, Mapping):
        return ()
    out: list[str] = []
    for tool in result.get("tools") or []:
        if isinstance(tool, Mapping) and tool.get("name"):
            out.append(str(tool["name"]))
    return tuple(out)


def _http_handshake(spec: Mapping[str, Any], timeout_s: int,
                    headers: Mapping[str, str]) -> Handshake:
    """The hosted form. A 401 or a 404 is the far end saying no and we can
    read it; a 500 or a dead socket is not an answer about the server."""
    url = str(spec.get("url") or "")
    if not url:
        return Handshake(error="no url to reach")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": _INIT_PARAMS}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **{str(k): str(v) for k, v in headers.items()},
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as r:
            text = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (400, 401, 403, 404, 405):
            return Handshake(said_no=f"the server answered HTTP {e.code}")
        return Handshake(error=f"the server answered HTTP {e.code}")
    except urllib.error.URLError as e:
        return Handshake(error=f"could not reach it: {_short(getattr(e, 'reason', e))}")
    except TimeoutError:
        return Handshake(error=f"no answer within {timeout_s}s")
    except Exception as e:                                  # noqa: BLE001
        return Handshake(error=_short(e))

    reply = _first_json(text)
    if reply is None:
        return Handshake(error="the answer was not JSON-RPC")
    if "error" in reply:
        return Handshake(said_no=_short(_rpc_error(reply)))
    result = reply.get("result")
    version = ""
    if isinstance(result, Mapping) and isinstance(result.get("serverInfo"), Mapping):
        version = str(result["serverInfo"].get("version") or "")
    return Handshake(ok=True, server_version=version)


def _first_json(text: str) -> dict[str, Any] | None:
    """Plain JSON, or the first `data:` frame of an SSE stream — the two
    shapes streamable HTTP is allowed to answer with."""
    for candidate in [text] + [ln[5:] for ln in text.splitlines()
                               if ln.startswith("data:")]:
        try:
            msg = json.loads(candidate.strip())
        except ValueError:
            continue
        if isinstance(msg, dict):
            return msg
    return None


def _close(proc: Any) -> None:
    """Shut the server down the polite way, then the other way. A probe that
    leaves a process behind is a probe that leaks one per session."""
    for step in (
        lambda: proc.stdin and proc.stdin.close(),
        proc.terminate,
        lambda: proc.wait(timeout=2),
        proc.kill,
    ):
        try:
            step()
        except Exception:
            pass


# ── credentials: values in, never out ────────────────────────────────────

def _credentials(slug: str) -> tuple[dict[str, str], dict[str, str], str]:
    """`(by_key, env, blocked)` — the declared values, the environment they
    make, and why the probe must not run, if it must not.

    `blocked` is the `needs_credentials` sentence: a required secret with no
    value, or a keychain vori cannot open. Neither is the integration's
    fault, so neither is `failing`.
    """
    status = integrations.secret_status(slug)
    if not status["keychain_available"]:
        return {}, {}, "the keychain is not available, so the probe was not run"
    if status["missing"]:
        missing = ", ".join(status["missing"])
        return {}, {}, f"waiting on a credential: {missing}"

    by_key: dict[str, str] = {}
    env: dict[str, str] = {}
    for entry in status["secrets"]:
        try:
            value = secrets_store.get(entry["ref"]) or ""
        except (secrets_store.KeychainUnavailable, ValueError):
            value = ""
        if not value:
            continue
        by_key[entry["key"]] = value
        if entry["env_var"]:
            env[entry["env_var"]] = value
    return by_key, env, ""


def _redact(text: str, values: Iterable[str]) -> str:
    """A far end's own words can quote the token it just rejected. The
    verdict is stored, shown and spoken, so the value comes out of it —
    every other path in this area already refuses to carry one."""
    out = text
    for value in values:
        if value and len(value) >= 4:
            out = out.replace(value, "…")
    return out


def command_env(slug: str) -> dict[str, str]:
    """The environment a `command` integration's own declared credentials
    make, resolved exactly the way its probe and repair get them — built
    for `vori/extensions/workflow_call.py`'s `call` step (design §10.4.3:
    "a call step's command can reference a secret by name without the
    value ever entering the definition"), which names an integration for
    its credentials without going through a probe or a repair itself.

    Best-effort, on purpose: a required secret that is missing simply
    means its `env_var` is absent from the result, not a raised error —
    the command that then fails on a missing credential produces its own
    honest error, which is a truer answer than this function guessing at
    one."""
    row = integrations.get_integration(slug)
    if row is None:
        return {}
    secret_values, env_vars, _blocked = _credentials(slug)
    return _spawn_env(row, secret_values, env_vars)


def _spawn_env(row: Mapping[str, Any], secret_values: Mapping[str, str],
               env_vars: Mapping[str, str]) -> dict[str, str]:
    """The environment an mcp server or a probe command is given: this
    process's own, the declared `env_var`s, and any literal `mcp.env`
    entries — a `{name, secret}` entry resolved from the keychain here and
    nowhere earlier, so a value never sits in a definition."""
    env = dict(os.environ)
    env.update(env_vars)
    for entry in (row.get("mcp") or {}).get("env") or []:
        if not isinstance(entry, Mapping) or not entry.get("name"):
            continue
        name = str(entry["name"])
        if entry.get("secret"):
            value = secret_values.get(str(entry["secret"]), "")
            if value:
                env[name] = value
        elif "value" in entry:
            env[name] = str(entry["value"])
    return env


def _spawn_headers(row: Mapping[str, Any],
                   secret_values: Mapping[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for entry in (row.get("mcp") or {}).get("headers") or []:
        if not isinstance(entry, Mapping) or not entry.get("name"):
            continue
        value = secret_values.get(str(entry.get("secret") or ""), "")
        if value:
            out[str(entry["name"])] = value
    return out


# ── the verdict store: machine-local, never the vault ────────────────────

_local_lock = threading.RLock()


def _local_path():
    return storage_paths.local_json()


def _local() -> dict[str, Any]:
    try:
        with open(_local_path(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_local(d: dict[str, Any]) -> None:
    from ..state.disk import write_json_atomic

    os.makedirs(os.path.dirname(_local_path()), exist_ok=True)
    write_json_atomic(str(_local_path()), d)


def _records() -> dict[str, Any]:
    recs = _local().get(LOCAL_KEY)
    return dict(recs) if isinstance(recs, dict) else {}


def _write_record(slug: str, rec: dict[str, Any] | None) -> None:
    with _local_lock:
        d = _local()
        recs = dict(d.get(LOCAL_KEY) or {})
        if rec is None:
            recs.pop(slug, None)
        else:
            recs[slug] = rec
        d[LOCAL_KEY] = recs
        _save_local(d)


def _record(result: Result, slug: str, reason: str) -> dict[str, Any]:
    """Fold one verdict into the stored history. Two counters and nothing
    else: `ever_ok`, which is what makes a regression tellable from a thing
    that never worked, and `strikes`, which only an unattended probe moves."""
    with _local_lock:
        prev = _records().get(slug) or {}
        strikes = int(prev.get("strikes") or 0)
        if result.status == OK:
            strikes = 0
        elif reason in UNATTENDED_REASONS:
            strikes += 1
        rec = {
            "status": result.status,
            "reason": result.reason,
            "checked_at": time.time(),
            "checked_for": reason,
            "tools": list(result.tools),
            "server_version": result.server_version,
            "ever_ok": bool(prev.get("ever_ok")) or result.status == OK,
            "strikes": strikes,
        }
        _write_record(slug, rec)
    return status_of(slug)


def forget(slug: str) -> None:
    """Drop one integration's verdict — it was deleted, and a status for a
    definition that no longer exists is a fact about nothing."""
    _write_record(slug, None)


def status_of(slug: str) -> dict[str, Any]:
    """One integration's last verdict, `pending` when nothing has ever been
    checked. `flagged` is computed here on every read (design §3.3.1): an
    ever-ok item that is now not ok, or two consecutive unattended strikes."""
    rec = _records().get(slug)
    if not isinstance(rec, dict):
        return {"slug": slug, "status": PENDING, "flagged": False, "reason": "",
                "checked_at": 0.0, "checked_for": "", "tools": [],
                "server_version": "", "strikes": 0, "ever_ok": False,
                "probing": slug in _probing}
    status = str(rec.get("status") or PENDING)
    strikes = int(rec.get("strikes") or 0)
    ever_ok = bool(rec.get("ever_ok"))
    return {
        "slug": slug,
        "status": status,
        "flagged": bool(status in NOT_OK and (ever_ok or strikes >= STRIKES_TO_FLAG)),
        "reason": str(rec.get("reason") or ""),
        "checked_at": float(rec.get("checked_at") or 0.0),
        "checked_for": str(rec.get("checked_for") or ""),
        "tools": list(rec.get("tools") or []),
        "server_version": str(rec.get("server_version") or ""),
        "strikes": strikes,
        "ever_ok": ever_ok,
        "probing": slug in _probing,
    }


def all_statuses() -> dict[str, dict[str, Any]]:
    """Every known integration's verdict, `pending` included — keyed by slug
    so a screen can join it onto the definition rows it already has."""
    return {str(row["slug"]): status_of(str(row["slug"]))
            for row in integrations.list_integrations()}


# ── classification ───────────────────────────────────────────────────────

def _classify_command(done: Completed, probe: Mapping[str, Any],
                      secret_values: Iterable[str]) -> Result:
    """The `command` kind's three-way split.
    Ran and answered as asked → `ok`. Ran and said no → `failing`, which is
    the state a repair exists to fix. Never ran, or ran into something that
    is not about the integration → `unreachable`. `126`/`127` and a signal
    are in the last group on purpose: "command not found" is a fact about
    this machine's PATH, not about whether the user is signed in.
    """
    def clean(text: str) -> str:
        return _short(_redact(text, secret_values))

    if done.timed_out:
        timeout = probe.get("timeout_s", integrations.DEFAULT_PROBE_TIMEOUT_S)
        return Result(UNREACHABLE, f"it did not answer within {timeout}s")
    if done.spawn_error:
        return Result(UNREACHABLE, f"could not run it: {clean(done.spawn_error)}")
    if done.rc in (126, 127):
        return Result(UNREACHABLE,
                      f"could not run it: {clean(done.err) or f'exit {done.rc}'}")
    if done.rc < 0:
        return Result(UNREACHABLE, f"it was killed by signal {-done.rc}")

    low = f"{done.out} {done.err}".lower()
    if any(word in low for word in NETWORK_WORDS):
        return Result(UNREACHABLE, f"could not reach it: {clean(done.err or done.out)}")

    expect = probe.get("expect_exit", 0)
    expect = expect if isinstance(expect, int) and not isinstance(expect, bool) else 0
    ok_when = str(probe.get("ok_when") or "")
    if done.rc != expect:
        detail = clean(done.err or done.out)
        return Result(FAILING, f"it exited {done.rc}" + (f": {detail}" if detail else ""))
    if ok_when and ok_when not in done.out:
        return Result(FAILING, f"it ran, but did not say {ok_when!r}")
    return Result(OK, "it answered")


def _classify_handshake(shake: Handshake) -> Result:
    if shake.ok:
        return Result(OK, "it shook hands", shake.tools, shake.server_version)
    if shake.said_no:
        return Result(FAILING, f"the server refused: {_short(shake.said_no)}")
    return Result(UNREACHABLE, _short(shake.error) or "no answer")


# ── probing ──────────────────────────────────────────────────────────────

#: Slugs with a probe in flight — runtime only, so "checking…" is tellable
#: from "never checked". This is what `ext_activity.probing` holds.
_probing: set[str] = set()
_probing_lock = threading.RLock()


def probing() -> list[str]:
    with _probing_lock:
        return sorted(_probing)


def _mark(slug: str, on: bool) -> None:
    with _probing_lock:
        if on:
            _probing.add(slug)
        else:
            _probing.discard(slug)
    _refresh_activity()


def _refresh_activity() -> None:
    from . import refresh

    try:
        refresh("ext_activity")
    except Exception:
        pass        # a slice that will not write must never fail a probe


def _check_reason(reason: str) -> None:
    if reason not in PROBE_REASONS:
        raise HandlerError(
            "invalid",
            f"{reason!r} is not a reason to probe; probes run on "
            f"{', '.join(PROBE_REASONS)} — never on a page load and never "
            f"on a poll")


def probe(slug: str, *, reason: str, runner: Runner | None = None) -> dict[str, Any]:
    """Run one integration's probe and store what it found.

    `reason` is required and checked: there is no way to probe without
    naming one of the five occasions the design allows, which is how "never
    on a page load, never on a poll" is a property of the code rather than a
    line in a document.
    """
    _check_reason(reason)
    row = integrations.get_integration(slug)
    if row is None:
        raise HandlerError("not_found", f"no integration:{slug}")

    _mark(slug, True)
    try:
        result = _run_probe(row, runner)
    finally:
        _mark(slug, False)
    return _record(result, slug, reason)


def _run_probe(row: Mapping[str, Any], runner: Runner | None) -> Result:
    slug = str(row["slug"])
    secret_values, env_vars, blocked = _credentials(slug)
    if blocked:
        # The probe is NOT run. Saying `failing` here would blame the far end
        # for a value that never left this machine.
        return Result(NEEDS_CREDENTIALS, blocked)

    r = _R(runner)
    if row.get("integration_kind") == integrations.MCP:
        spec = row.get("mcp") or {}
        return _classify_handshake(r.handshake(
            spec, MCP_PROBE_TIMEOUT_S,
            _spawn_env(row, secret_values, env_vars),
            _spawn_headers(row, secret_values)))

    probe_spec = row.get("probe") or {}
    run = str(probe_spec.get("run") or "")
    if not run:
        # A definition with no probe cannot be checked, and inventing one
        # would be worse than saying so.
        return Result(UNREACHABLE, "it declares no probe to run")
    done = r.command(
        run, int(probe_spec.get("timeout_s") or integrations.DEFAULT_PROBE_TIMEOUT_S),
        _spawn_env(row, secret_values, env_vars))
    return _classify_command(done, probe_spec, secret_values.values())


def probe_all(*, reason: str, runner: Runner | None = None) -> list[dict[str, Any]]:
    """Every enabled integration, one after another. A disabled one is
    skipped rather than probed and marked — it was turned off on purpose,
    and a red chip on it would be reporting the setting back as a fault."""
    _check_reason(reason)
    out: list[dict[str, Any]] = []
    for row in integrations.list_integrations():
        if not row.get("enabled", True):
            continue
        slug = str(row["slug"])
        try:
            out.append(probe(slug, reason=reason, runner=runner))
        except HandlerError as e:
            # It was listed a moment ago and is not here now — deleted
            # mid-sweep. Not a verdict about anything, so the row says what
            # happened and the sweep carries on.
            out.append({**status_of(slug), "status": UNREACHABLE,
                        "reason": e.message, "flagged": False})
    return out


def session_start(runner: Runner | None = None) -> list[dict[str, Any]]:
    """One of the five occasions (design §3.3.1). Called once, at the top of
    a session, before the first worker spawns."""
    return probe_all(reason=SESSION_START, runner=runner)


def dreamer_pass(runner: Runner | None = None) -> list[dict[str, Any]]:
    """The other unattended occasion. Two of these failing in a row is what
    `flagged` is counting."""
    return probe_all(reason=DREAMER, runner=runner)


# ── which edits change how a thing is reached ────────────────────────────

#: The fields a probe's answer actually depends on. A rename, a `use_when`,
#: a note or a product tag changes nothing about reachability, and probing
#: on those would turn every tidy-up into a spawned process.
REACHABILITY_FIELDS: tuple[str, ...] = (
    "integration_kind", "mcp", "probe", "secrets", "enabled",
)


def reachability_changed(before: Mapping[str, Any] | None,
                         after: Mapping[str, Any]) -> bool:
    """Did this edit change how the thing is reached? `repair` is
    deliberately not in the list: changing how something is fixed does not
    change whether it is currently broken."""
    if before is None:
        return True
    for f in REACHABILITY_FIELDS:
        if _reach(before, f) != _reach(after, f):
            return True
    return False


def _reach(env: Mapping[str, Any], f: str) -> Any:
    value = env.get(f)
    if f == "secrets":
        # Only the shape that decides `needs_credentials`. A reworded hint
        # is not a reachability change.
        return sorted((str(s.get("key") or ""), bool(s.get("required", True)),
                       str(s.get("env_var") or ""))
                      for s in value or [] if isinstance(s, Mapping))
    if f == "enabled":
        return bool(True if value is None else value)
    return value


# ── IN-16: whose process is that ─────────────────────────────────────────

@dataclass(frozen=True)
class Owner:
    """Who a matched process belongs to, and how sure we are.

    Three answers, the same discipline as everywhere else in this module.
    A named task. A live Claude process we could see but could not name —
    still protected, because "I do not know whose this is" has never been a
    reason to kill something. And `known=False`: the ancestry walk broke
    (the table moved under us, a chain went nowhere), which is also
    protected, because the expensive mistake is killing a worker mid-task.
    """
    pid: int
    label: str = ""
    known: bool = True

    def sentence(self) -> str:
        if self.label:
            return (f"that server is running inside task {self.label!r}; "
                    f"cancel the task to take it down")
        if self.known:
            return ("that server is running inside a live Claude session; it "
                    "is not Ginu's to kill")
        return (f"Ginu could not follow process {self.pid} back to whoever "
                f"started it, so it did not take anything down — ask again "
                f"and it will look afresh")


def _live_task_pids() -> dict[int, str]:
    """`{pid: label}` for every task that is expected to have a process.
    A store we cannot read gives `{}` — and an unnamed owner is still an
    owner, because the ancestry walk protects on the process, not the name."""
    try:
        store = tasks.TaskStore()
        return {int(rec.pid): rec.label for rec in store.live_tasks() if rec.pid}
    except Exception:
        return {}


def _is_claude(command: str) -> bool:
    head = (command.split(None, 1) or [""])[0]
    return os.path.basename(head).lower() == os.path.basename(CFG.CLAUDE_BIN).lower()


def _owner_of(pid: int, table: Sequence[Mapping[str, Any]],
              live: Mapping[int, str]) -> Owner | None:
    """Walk up from `pid` looking for a live Claude process.

    `None` — nobody owns it — is said in exactly one case: the walk reached
    the top of the tree without meeting one. A server whose parent is gone
    has been reparented to init, and that is the orphan a reconnect exists
    to clear. Every other ending (a pid missing from the table, a chain that
    loops, a tree deeper than any real one) returns an **unknown owner**,
    which refuses.
    """
    by_pid = {int(p["pid"]): p for p in table}
    seen: set[int] = set()
    at = pid
    for _ in range(64):
        if at <= 1:
            return None                     # reparented to init: an orphan
        if at in seen:
            return Owner(pid, known=False)  # a cycle: unreadable, so refuse
        seen.add(at)
        if at in live:
            return Owner(at, live[at])
        proc = by_pid.get(at)
        if proc is None:
            return Owner(pid, known=False)  # it moved while we were reading
        if at != pid and _is_claude(str(proc.get("command") or "")):
            return Owner(at, live.get(at, ""))
        at = int(proc.get("ppid") or 0)
    return Owner(pid, known=False)


def _matches(command_line: str, command: str, args: Sequence[str]) -> bool:
    """Is this process the server this definition describes?

    Both halves matter. The args alone would match a grep for them; the
    command alone would match every `npx` on the machine. A definition with
    no distinguishing args therefore matches on the command's basename, and
    one with args must match all of them — an `npx` wrapper execs `node`, so
    the args are usually the part that survives.
    """
    if not command_line.strip():
        return False
    toks = command_line.split()
    base = os.path.basename(command).lower() if command else ""
    named = bool(base) and any(os.path.basename(t).lower() == base for t in toks)
    needles = [str(a) for a in args if len(str(a)) >= 2 and not str(a).startswith("-")]
    if needles:
        return all(n in command_line for n in needles)
    return named


def matching_processes(row: Mapping[str, Any],
                       table: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    spec = row.get("mcp") or {}
    command = str(spec.get("command") or "")
    args = [str(a) for a in spec.get("args") or []]
    if not command and not args:
        return []
    mine = os.getpid()
    return [dict(p) for p in table
            if int(p.get("pid") or 0) != mine
            and _matches(str(p.get("command") or ""), command, args)]


# ── repair ───────────────────────────────────────────────────────────────

def reconnect(slug: str, *, runner: Runner | None = None) -> dict[str, Any]:
    """An `mcp` integration's repair: kill the orphaned servers, then probe.

    **IN-16.** If any matching process sits under a live Claude process the
    whole reconnect refuses and names the task. Not "kill the others and
    warn": a partial reconnect is a worse answer than a refusal, because the
    caller would read the success and assume the restart happened.
    """
    row = integrations.get_integration(slug)
    if row is None:
        raise HandlerError("not_found", f"no integration:{slug}")
    if row.get("integration_kind") != integrations.MCP:
        raise HandlerError(
            "invalid",
            f"integration:{slug} is a command integration — its repair is "
            f"its repair command, not a reconnect")

    r = _R(runner)
    table = r.processes()
    matches = matching_processes(row, table)
    live = _live_task_pids()

    for proc in matches:
        owner = _owner_of(int(proc["pid"]), table, live)
        if owner is not None:
            raise HandlerError("conflict", owner.sentence())

    killed = [int(p["pid"]) for p in matches if r.kill(int(p["pid"]))]
    status = probe(slug, reason=RETRY, runner=runner)
    return {**status, "killed": killed,
            "said": (f"restarted it — {len(killed)} process"
                     f"{'' if len(killed) == 1 else 'es'} taken down"
                     if killed else "nothing of it was running")}


#: Interactive repairs started in this process, by slug. Runtime only: a
#: browser tab does not survive a restart either.
_waiting: dict[str, dict[str, Any]] = {}


def waiting_on(slug: str) -> bool:
    return slug in _waiting


def repair(slug: str, *, runner: Runner | None = None, attended: bool = True,
           act_now: bool = False) -> dict[str, Any]:
    """Fix it, then find out — never the other way round.

    Three shapes. An `mcp` integration reconnects. A `command` integration
    runs its repair and is **re-probed**, and the probe's verdict is the
    answer. An interactive one is started, said once, and left — the caller
    comes back through `finish_interactive` and gets whatever the probe then
    finds (IN-9).

    `attended=False` is a trigger firing this while nobody is watching, and
    it needs both halves of the design's gate: the trigger marked *act now*
    and the integration setting `repair.unattended: true`.
    """
    row = integrations.get_integration(slug)
    if row is None:
        raise HandlerError("not_found", f"no integration:{slug}")
    if row.get("integration_kind") == integrations.MCP:
        if not attended:
            raise HandlerError(
                "invalid",
                f"a reconnect takes processes down and is never unattended; "
                f"ask for it and Ginu will do it")
        return reconnect(slug, runner=runner)

    spec = row.get("repair") or {}
    run = str(spec.get("run") or "")
    if not run:
        raise HandlerError(
            "invalid",
            f"integration:{slug} declares no repair — there is nothing to run")

    interactive = bool(spec.get("interactive"))
    if not attended:
        if not act_now:
            raise HandlerError(
                "invalid",
                f"a repair only runs unattended from a trigger marked act now")
        if not spec.get("unattended"):
            raise HandlerError(
                "invalid",
                f"integration:{slug} does not allow an unattended repair"
                + (" — its repair is interactive" if interactive else ""))

    secret_values, env_vars, blocked = _credentials(slug)
    if blocked:
        return _record(Result(NEEDS_CREDENTIALS, blocked), slug, RETRY)
    env = _spawn_env(row, secret_values, env_vars)
    timeout = int(spec.get("timeout_s") or integrations.DEFAULT_REPAIR_TIMEOUT_S)

    if interactive:
        return _start_interactive(slug, run, env, timeout, runner)

    _R(runner).command(run, timeout, env)
    # The repair's own exit code is not evidence. Only the probe is.
    return probe(slug, reason=RETRY, runner=runner)


def _start_interactive(slug: str, run: str, env: Mapping[str, str],
                       timeout: int, runner: Runner | None) -> dict[str, Any]:
    """Start it, say it once, claim nothing. The status in the reply is the
    one already stored — this call did not observe a new one."""
    already = _waiting.get(slug)
    if already is not None:
        return {**status_of(slug), "waiting": True, "said": ""}

    handle = _R(runner).start(run, env)
    _waiting[slug] = {"handle": handle, "started_at": time.time(),
                      "timeout_s": timeout}
    return {**status_of(slug), "waiting": True,
            "said": "I've started that — finish it in the browser and tell me "
                    "when you're done, and I'll check."}


def finish_interactive(slug: str, *, runner: Runner | None = None) -> dict[str, Any]:
    """The user says they are done. Wait briefly for the command to land, then probe,
    and report exactly what the probe found — including that it is still
    failing, which is the honest answer to a login that did not take."""
    pending = _waiting.pop(slug, None)
    if pending is not None:
        remaining = max(1, int(pending["timeout_s"]
                               - (time.time() - pending["started_at"])))
        _R(runner).wait(pending["handle"], remaining)
    return probe(slug, reason=RETRY, runner=runner)


# ── the seams: created, edited, deleted ──────────────────────────────────

#: How a probe fired by a create or an edit gets off the calling thread. A
#: verb must not wait twenty seconds on a spawned server to answer "made
#: it". Tests replace this with a straight call.
_async_threads: list[threading.Thread] = []
_async_lock = threading.Lock()


def _spawn(fn: Callable[[], None]) -> None:
    t = threading.Thread(target=fn, name="integration-probe", daemon=True)
    with _async_lock:
        _async_threads[:] = [x for x in _async_threads if x.is_alive()]
        _async_threads.append(t)
    t.start()


def wait_idle(timeout: float = 10.0) -> bool:
    """Shutdown: join the probes `run_async` put in flight, waiting at most
    `timeout` seconds in all — a probe stuck on a hung server is abandoned
    (daemon), never waited on forever. Probes write `local.json`, so one
    must not outlive the home it writes into. True when none is left."""
    import time
    end = time.monotonic() + timeout
    with _async_lock:
        live = list(_async_threads)
    for t in live:
        t.join(max(0.0, end - time.monotonic()))
    return not any(t.is_alive() for t in live)


run_async: Callable[[Callable[[], None]], None] = _spawn


def on_integration_change(event: str, slug: str, before: dict[str, Any] | None,
                          after: dict[str, Any] | None) -> None:
    """`integrations.register_observer`'s callback — two of the five
    occasions, wired where the change actually happens.

    A create always probes. An edit probes only when it changed how the
    thing is reached, so renaming one does not spawn its server. A delete
    forgets the verdict, because a status for a definition that is gone is a
    fact about nothing.
    """
    if event == "delete":
        forget(slug)
        return
    if event == "create":
        reason = CREATE
    elif event == "update":
        if not reachability_changed(before, after or {}):
            return
        reason = EDIT
    else:
        return
    if not (after or {}).get("enabled", True):
        return

    def go() -> None:
        try:
            probe(slug, reason=reason)
        except Exception:
            pass    # a probe that cannot run must not fail the write

    run_async(go)


# ── registration ─────────────────────────────────────────────────────────

def view() -> dict[str, Any]:
    """This module's contribution to the activity slice: which integrations
    are being probed **right now**. The verdicts themselves are not here —
    they go on the definition rows, and they change when a probe runs rather
    than on their own."""
    return {"ext_activity": {"probing": probing()}}


def register() -> None:
    """Wire the probe into the areas that need it. Not called at import: a
    module reaching in here for `status_of` must not thereby install an
    observer on someone else's writes."""
    integrations.register_observer(on_integration_change)
    ext_index.register_verb(
        "integration probe",
        "ext integration probe|reconnect|repair <slug> — check one, or fix "
        "it and check again; a reconnect needs confirm and never takes down "
        "a live task's server")
    register_area("integration_probe", view)
