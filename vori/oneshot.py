"""The one prompt→text path in the tree: a bare, contextless model call.

One `subprocess.run` of the *selected platform's* CLI in a directory with
no project, no tools, and no conversation history — cheap, stateless, and
the only model seam that exists outside a live session. The two CLIs spell
that call differently (Claude: `-p <prompt> --system-prompt …`; Codex:
`exec <prompt>` positionally, with no system-prompt flag at all), so the
argv is built per platform and only the contract above is shared.
Two callers today: the janitor's summarising calls (continuity, greeting)
and the memory model seam (`vori/memory/model.py`'s classifier and
extractor).

Failure returns `""`, never `None`, never raises. That distinction is not
cosmetic: `None` reaching a caller's own parser (`_extract_json`,
`_extract_json_array`) raises `AttributeError`, a type most retry loops
don't catch, which turns one bad model call into a whole failed pass. An
empty string degrades through those same parsers as ordinary "found
nothing" input instead.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass

from . import cli_discovery, models, ui, winproc
from .storage import paths
from .storage import secrets as secrets_store

#: a bare cwd with no project context — the call sees only the prompt
BARE_DIR = str(paths.home() / "oneshot")
NO_CONTEXT_FLAGS = [
    "--no-session-persistence",
    "--strict-mcp-config",
    "--disallowed-tools", "Bash", "Read", "Write", "Edit", "NotebookEdit",
    "Glob", "Grep", "Task", "Agent", "WebFetch", "WebSearch",
]

#: the default `--system-prompt`. Measured against the real CLI
#: (scripts/dreamer_smoke.py, memory design §7.1): a prompt that opens
#: with role-framing text like "You are vori's nightly memory pass" —
#: exactly the shape the dreamer's own prompt and classify's prompt
#: both use — read as a persona description inside a plain `-p` user turn
#: rather than as an instruction, and the CLI answers with clarifying
#: questions instead of doing the task. Every current caller already
#: writes second-person imperative prompts (do this, output that); this
#: makes that the *enforced* contract for a call with no conversation to
#: clarify anything in, rather than a convention callers have to know
#: about.
_SYSTEM_PROMPT = (
    "You are answering exactly one prompt with no conversation before or "
    "after it, and no ability to ask a follow-up. Do exactly what the "
    "prompt instructs and output only what it asks for — never a "
    "clarifying question, never commentary, never a preamble."
)


#: Cap on the diagnostic text folded into a logged failure line — long
#: enough for a real error body, short enough that a call that somehow
#: echoed its own prompt back cannot write an unbounded blob into the
#: machine feed.
_FAILURE_DETAIL_CHARS = 800


def _log_call_failure(platform: str, detail: str, caller: str = "") -> None:
    """The real reason a one-shot call produced nothing, onto the machine
    feed. Every caller here (`run`/`_run_codex`) degrades to `""` on
    failure by contract — the classifier and extractor read that as
    ordinary "found nothing" input — so without this the only trace of a
    dead credential, an exhausted account or a missing binary was a
    downstream `reasons.append("call-failed")`/`"parse-failed")` with
    nothing behind it (`memory/model.py`'s dreamer passes, same blind spot
    as a live session's turns). `detail` is the CLI's own stderr/stdout or
    exception text — the one place here something token-shaped could
    actually appear — so it is redacted and truncated before logging,
    never the prompt itself.
    """
    detail = (detail or "").strip()
    if not detail:
        return
    # `caller` is the only way to tell one timeout from another in the
    # feed: the dreamer's classifier, its extractor and the janitor all
    # fail with the same words otherwise (oneshot-timeouts diagnosis)
    who = f" ({caller})" if caller else ""
    ui.event("error", f"[oneshot] {platform} call failed{who}: "
             f"{secrets_store.redact(detail)[:_FAILURE_DETAIL_CHARS]}",
             ui.QUIET)


@dataclass
class Reply:
    """What `call()` got back. `failure` is `""` on success, otherwise
    `"timed-out"` or `"call-failed"` — the distinction `run()`'s bare `""`
    throws away, and the one a caller needs to log a failure as what it
    is rather than as an unparseable reply."""
    text: str
    failure: str = ""


def run(prompt: str, *, role: str = models.SUMMARY,
        timeout: float = 20.0, system: str = _SYSTEM_PROMPT,
        caller: str = "") -> str:
    """One cheap model call: bare directory, no tools, no context.

    Returns `""` on any failure — never `None`, never raises. Does not
    flatten whitespace (unlike janitor's own wrapper): a classifier's
    `merged_body` depends on its line breaks surviving the call.
    """
    return call(prompt, role=role, timeout=timeout, system=system,
                caller=caller).text


def call(prompt: str, *, role: str = models.SUMMARY,
         timeout: float = 20.0, system: str = _SYSTEM_PROMPT,
         caller: str = "", json_schema: dict | None = None) -> Reply:
    """`run()`, keeping the reason. Same contract: never raises.
    `json_schema` asks the Claude CLI for structured output
    (`--json-schema`, verified that `-p` then prints the bare
    JSON object). Codex has no equivalent flag here — the prompt states the
    shape, and the caller parses."""
    platform = "claude"
    try:
        os.makedirs(BARE_DIR, exist_ok=True)
        platform = models.engine_status()["platform"]
        model = models.resolve(role)
        if platform == "codex":
            return _run_codex(prompt, model, system, timeout,
                              models.resolve_effort(role), caller)
        binary = models.REGISTRY[platform].binary
        exe = cli_discovery.resolve_binary(binary) or binary
        if platform == "gemini":
            cmd = gemini_argv(exe, model, system)
        else:
            cmd = [exe, "-p", "--model", model]
            if system:
                cmd += ["--system-prompt", system]
            if json_schema and platform == "claude":
                import json as _json
                cmd += ["--json-schema", _json.dumps(json_schema)]
            cmd += NO_CONTEXT_FLAGS
        # The prompt goes in on stdin, never argv: Windows CreateProcess caps
        # a command line at 32767 chars and a dreamer transcript is far past
        # that (WinError 206). `input=` also keeps vori's own stdin out of
        # the child: an inherited pipe stdin parks a CLI read that, on
        # Windows, queues every other handle op on that pipe behind it —
        # the "warming up" hang (cloud install test, run 3).
        proc = subprocess.run(cmd, input=prompt, encoding="utf-8",
                              errors="replace", capture_output=True,
                              timeout=timeout, cwd=BARE_DIR,
                              creationflags=winproc.creationflags())
        if proc.returncode == 0:
            return Reply(proc.stdout.strip())
        _log_call_failure(platform, f"exit {proc.returncode}: "
                          f"{getattr(proc, 'stderr', '') or proc.stdout}",
                          caller)
    except subprocess.TimeoutExpired:
        _log_call_failure(platform, f"timed out after {timeout:g}s", caller)
        return Reply("", "timed-out")
    except Exception as e:
        _log_call_failure(platform, f"{type(e).__name__}: {e}", caller)
    return Reply("", "call-failed")


#: what `-p` carries when a Gemini call has no system text. Gemini's `-p` is
#: a string option, so a bare `-p` dies in argument parsing ("Not enough
#: arguments following: p", exit 1) and the value must never be empty.
_GEMINI_DEFAULT_INSTRUCTION = "Follow the instructions given on stdin."


def gemini_argv(exe: str, model: str, system: str = "") -> list[str]:
    """The Gemini CLI's spelling of the one-shot call.

    Unlike Claude's, Gemini's `-p/--prompt` requires a value, and it has
    none of Claude's `--system-prompt`, `--no-session-persistence`,
    `--strict-mcp-config` or `--disallowed-tools` (unknown flags are
    rejected). The short, fixed instruction goes in `-p`; the real prompt
    — which can be a whole dreamer transcript, far past argv limits —
    goes on stdin, which the CLI appends to the `-p` text.
    """
    return [exe, "-p", (system or "").strip() or _GEMINI_DEFAULT_INSTRUCTION,
            "--model", model]


#: `codex exec`'s equivalent of NO_CONTEXT_FLAGS. There is no
#: `--disallowed-tools`; the sandbox plus a disabled shell tool is how Codex
#: says the same thing, and `--ignore-rules` is what keeps a stray AGENTS.md
#: out of a call that is supposed to see only the prompt.
CODEX_NO_CONTEXT_FLAGS = [
    "--sandbox", "read-only",
    "--skip-git-repo-check",
    "--ephemeral",
    "--ignore-rules",
    "--color", "never",
    "--disable", "shell_tool",
]


def codex_prompt(prompt: str, system: str) -> str:
    return f"{system}\n\n{prompt}" if system else prompt


def codex_argv(model: str, out_path: str, effort: str = "") -> list[str]:
    """`codex exec`'s spelling of the same one-shot call.

    Two differences from Claude's that are easy to get wrong: Codex's `-p`
    is `--profile`, so the prompt is never passed that way (it is the stdin
    text, see `codex_prompt`), and there is no system-prompt flag, so the
    one-shot contract is prepended to the prompt.
    `-o` is what makes the result parseable — it writes the last agent
    message alone, without the CLI's own progress chrome that stdout carries.
    """
    binary = models.REGISTRY["codex"].binary
    # No positional prompt: `codex exec` reads its instructions from stdin
    # when none is given, which keeps the text out of the command line.
    argv = [cli_discovery.resolve_binary(binary) or binary, "exec", "-m", model]
    # `exec` has no effort flag, so it goes through the config override. A
    # summarising call has no business thinking hard, and without this it
    # would inherit `model_reasoning_effort` from the user's config.toml.
    if effort:
        argv += ["-c", f"model_reasoning_effort={effort}"]
    return argv + [*CODEX_NO_CONTEXT_FLAGS, "-o", out_path]


def _run_codex(prompt: str, model: str, system: str, timeout: float,
               effort: str = "", caller: str = "") -> Reply:
    with tempfile.TemporaryDirectory() as tmp:
        out_path = os.path.join(tmp, "last.txt")
        proc = subprocess.run(codex_argv(model, out_path, effort),
                              input=codex_prompt(prompt, system),  # see call()
                              encoding="utf-8", errors="replace",
                              capture_output=True,
                              timeout=timeout, cwd=BARE_DIR,
                              creationflags=winproc.creationflags())
        if proc.returncode != 0:
            _log_call_failure("codex", f"exit {proc.returncode}: "
                              f"{getattr(proc, 'stderr', '') or proc.stdout}",
                              caller)
            return Reply("", "call-failed")
        try:
            with open(out_path, encoding="utf-8") as handle:
                return Reply(handle.read().strip())
        except OSError as e:
            _log_call_failure("codex", f"could not read output: {e}", caller)
            return Reply("", "call-failed")
