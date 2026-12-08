"""Workflow step kind 6 — `call`: call an integration directly, deterministic,
no agent (Extensions design §2.8 kind 6, §9.6, §12.2; implementation task 61
`workflowcall`).

Fields, exactly the five the design gives it — nothing else:

| field | type | req | default |
|---|---|---|---|
| `integration` | string | opt | `""` — an integration's slug |
| `run` | string | req | — the command, interpolated |
| `capture` | enum | opt | `"text"` (`json` \\| `none`) |
| `cwd` | string | opt | the session workspace |
| `timeout_s` | int | opt | `120` |

**The command is the call** (design §12.2) — `run` is what actually executes;
naming an `integration` only changes what happens *around* it. §9.6 states the
order exactly: **probe → (on failure) repair → probe → the command.**
`repair()` (`vori/extensions/integration_probe.py`, task 26) already ends by
re-probing, so "repair → probe" is one call from here. The command then runs
regardless of what that verdict says — probe and repair are a courtesy
check-and-fix, not a gate; a `call` step that refused to run because the
integration looked unreachable would be less honest than letting the command
itself produce the real, specific failure.

**An `mcp`-kind integration can never be named here.** vori is not the MCP
client — Claude Code is (IN-1) — so there is no probe, no repair and no
"the command" for an `mcp` definition to mean anything here at all; it is
reachable only through an `agent` step. `vori/extensions/workflow_validate.py`
owns the save-time refusal (task 56's eventual home for it — see that
module's docstring for why the check lives there and not here); this module
double-checks defensively at execution time too, because a hand-edited vault
file could carry a `call` step naming one even though nothing that went
through `create_workflow`/`update_workflow` could.

`run` is documented as "interpolated" (design §2.8) — task 57
(`workflowdata`) is what builds that expression layer, and had not landed
when this module was written. `run_call_step` therefore takes an optional
`resolve` callable (identity by default) rather than doing its own
string-substitution: whatever calls this once task 65's runner exists is
expected to resolve `{{...}}` references before, or by passing `resolve`
through — this module does not reimplement task 57's job for one field.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from typing import Any

from ..state.registry import HandlerError
from . import integration_probe
from . import integrations
from . import workflow_validate
from .workflow_validate import MCP_IN_CALL_MESSAGE

STEP_KIND = "call"

CAPTURE_VALUES: tuple[str, ...] = ("text", "json", "none")
DEFAULT_CAPTURE = "text"

#: design §2.8 kind 6's own default — distinct from an integration's own
#: probe/repair timeouts (`integrations.DEFAULT_PROBE_TIMEOUT_S` etc.), which
#: govern the probe/repair calls this step makes, not the command itself.
DEFAULT_TIMEOUT_S = 120


# ── validation (save-time) ───────────────────────────────────────────────

def _is_pos_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def validate_step(step: Mapping[str, Any], *, where: str) -> list[str]:
    """`workflows.py`'s `_validate_steps` calls this for every step whose
    `kind == "call"`. Field-shape problems are prefixed with `where`
    (`"steps[i] (id)"`), the same convention `_validate_named_list` uses
    elsewhere in `workflows.py`. The mcp-refusal from
    `workflow_validate.py` is the one exception: design §2.8/§12.2 requires
    it verbatim ("refused at save time with exactly that sentence"), so it
    is appended unprefixed rather than folded into a `field: reason`
    fragment."""
    problems: list[str] = []

    run = step.get("run")
    if not isinstance(run, str) or not run.strip():
        problems.append(f"{where}.run: required — the command to run")

    integration = step.get("integration")
    if integration is not None and not isinstance(integration, str):
        problems.append(f"{where}.integration: must be text")
    elif isinstance(integration, str) and integration:
        reason = workflow_validate.check_call_integration(integration)
        if reason:
            problems.append(reason)

    capture = step.get("capture", DEFAULT_CAPTURE)
    if capture not in CAPTURE_VALUES:
        problems.append(
            f"{where}.capture: {capture!r} must be one of "
            f"{', '.join(CAPTURE_VALUES)}")

    cwd = step.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        problems.append(f"{where}.cwd: must be text")

    if "timeout_s" in step and step["timeout_s"] is not None \
            and not _is_pos_int(step["timeout_s"]):
        problems.append(
            f"{where}.timeout_s: must be a positive whole number of seconds")

    return problems


# ── execution ─────────────────────────────────────────────────────────────

def _prepare(slug: str, *, runner: integration_probe.Runner | None) -> None:
    """§9.6: probe → (on failure) repair → probe. The repair's own verdict
    is not consulted here — see the module docstring for why the command
    runs regardless. A repair that could not even start (no `repair.run`
    declared, or some other refusal `integration_probe.repair` raises for)
    is not a reason to skip the command either; it is caught and ignored
    for the same reason."""
    status = integration_probe.probe(slug, reason=integration_probe.RETRY,
                                     runner=runner)
    if status["status"] == integration_probe.OK:
        return
    try:
        integration_probe.repair(slug, runner=runner)
    except HandlerError:
        pass


def run_call_step(step: Mapping[str, Any], *, cwd_default: str | None = None,
                  runner: integration_probe.Runner | None = None,
                  resolve: Callable[[str], str] | None = None) -> dict[str, Any]:
    """Run one `call` step. Returns `{"text": str, "exit_code": int | None,
    "json": ...}` — `json` present only when `capture: "json"` and the
    output actually parses (design §2.8 kind 6's own Result line).

    Raises `HandlerError` for a malformed step (no `run`) or an `mcp`-kind
    integration (defensive — see the module docstring); everything the
    *command itself* does, including a nonzero exit or a timeout, comes
    back as a normal result, never an exception, because a step's own
    command failing is the workflow's data, not a bug in running it.
    """
    resolve = resolve or (lambda s: s)
    run_cmd = resolve(str(step.get("run") or ""))
    if not run_cmd.strip():
        raise HandlerError("invalid", "run: required — the command to run")

    integration = str(step.get("integration") or "")
    env = dict(os.environ)
    if integration:
        row = integrations.get_integration(integration)
        if row is None:
            raise HandlerError("not_found", f"no integration:{integration}")
        if row.get("integration_kind") == integrations.MCP:
            raise HandlerError("invalid", MCP_IN_CALL_MESSAGE)
        _prepare(integration, runner=runner)
        env.update(integration_probe.command_env(integration))

    cwd = str(step.get("cwd") or "").strip() or cwd_default
    timeout_s = step.get("timeout_s") or DEFAULT_TIMEOUT_S
    capture = step.get("capture") or DEFAULT_CAPTURE

    r = runner or integration_probe.default_runner()
    done = r.command(run_cmd, int(timeout_s), env, cwd=cwd)
    return _result(done, capture)


def _result(done: integration_probe.Completed, capture: str) -> dict[str, Any]:
    if done.timed_out:
        return {"text": "it did not answer within the step's timeout",
                "exit_code": None}
    if done.spawn_error:
        return {"text": f"could not run it: {done.spawn_error}",
                "exit_code": None}
    out: dict[str, Any] = {"text": done.out, "exit_code": done.rc}
    if capture == "json":
        try:
            out["json"] = json.loads(done.out)
        except ValueError:
            pass    # "when the output parses" (design) — silently absent otherwise
    return out


# ── registration ─────────────────────────────────────────────────────────

def register() -> None:
    """Wire `call` into `workflows.py`'s step-kind registry (its own
    generalisation of task 55's "steps is empty for now" refusal — see
    `workflows.register_step_kind`). Not called at import, the same
    discipline every other area's `register()` in this package follows."""
    from . import workflows

    workflows.register_step_kind(STEP_KIND, validate_step)
