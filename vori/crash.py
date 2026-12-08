"""The crash fallback: what a worker was doing when it died unannounced.
A worker that finishes writes a handover; a worker that dies — session limit
hit, process killed, machine slept — leaves only its transcript. The
registry recorded that path at spawn precisely for this moment: read the tail,
and report the last things the worker actually did and said, so the session can
tell you what was in flight instead of a bare "failed".

Mechanical on principle. The tail is parsed for facts — tool calls made,
words written — and the report quotes them. No model is asked to guess what
the worker meant: confidently wrong narration is worse than silence (§2.2),
and a dead worker can no longer correct us. Its own last sentence, verbatim,
is the most honest summary available — in practice it is often the cause of
death itself ("You've hit your session limit").

Best effort throughout: a missing, foreign, or corrupt transcript yields
None or "", never an exception, because the fallback must not be the second
thing that fails.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

# How far back to read. The tail is dominated by tool RESULTS (user-side
# lines that can carry whole files); a window this size has comfortably held
# the last several assistant messages in every transcript inspected.
_TAIL_BYTES = 256 * 1024
_KEEP = 6              # last few of each kind — describe() uses fewer
_QUOTE_LIMIT = 160     # a spoken line, not a recital


@dataclass
class Tail:
    """The facts at the end of a transcript, oldest first."""

    texts: list[str] = field(default_factory=list)    # assistant prose
    tools: list[str] = field(default_factory=list)    # described tool uses


def read_tail(path: str, tail_bytes: int = _TAIL_BYTES) -> Tail | None:
    """The last assistant messages of a CLI transcript, as facts.

    The CLI writes one JSON object per line; assistant lines carry content
    blocks (text / thinking / tool_use). Thinking is skipped — it was never
    said to anyone — and every unparseable line hides only itself, same rule
    as the registry.
    """
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > tail_bytes:
                f.seek(size - tail_bytes)
            lines = f.read().decode("utf-8", errors="replace").splitlines()
            if size > tail_bytes:
                lines = lines[1:]          # the seek landed mid-line
    except OSError:
        return None

    tail = Tail()
    for line in lines:
        try:
            d = json.loads(line)
            if d.get("type") != "assistant":
                continue
            for block in d.get("message", {}).get("content", []):
                if block.get("type") == "text" and block.get("text", "").strip():
                    tail.texts.append(" ".join(block["text"].split()))
                elif block.get("type") == "tool_use":
                    tail.tools.append(_doing(block.get("name", ""),
                                             block.get("input") or {}))
        except Exception:
            continue
    if not tail.texts and not tail.tools:
        return None
    tail.texts = tail.texts[-_KEEP:]
    tail.tools = tail.tools[-_KEEP:]
    return tail


def _doing(name: str, inp: dict) -> str:
    """A tool call as a spoken activity. Same vocabulary as `narrate_tool`,
    past-tense-friendly and grounded in the call itself."""
    target = os.path.basename(str(inp.get("file_path", "")).rstrip("/"))
    if name in ("Edit", "Write", "NotebookEdit"):
        return f"editing {target}" if target else "editing a file"
    if name == "Read":
        return f"reading {target}" if target else "reading a file"
    if name in ("Grep", "Glob"):
        return "searching the repo"
    if name == "Bash":
        return "running a command"
    if name in ("WebSearch", "WebFetch"):
        return "reading the web"
    return f"using {name}" if name else "using a tool"


def describe(tail: Tail) -> str:
    """One honest clause: what it was last doing, and its last words."""
    doing = ""
    if tail.tools:
        # The last two DISTINCT activities, in the order they happened —
        # five edits to one file are one activity to a listener.
        last: list[str] = []
        for t in reversed(tail.tools):
            if t not in last:
                last.append(t)
            if len(last) == 2:
                break
        doing = ", then ".join(reversed(last))
    said = ""
    if tail.texts:
        said = tail.texts[-1]
        if len(said) > _QUOTE_LIMIT:
            said = said[: _QUOTE_LIMIT - 1].rstrip() + "…"
    if doing and said:
        return f"last seen {doing}; its last words: “{said}”"
    if said:
        return f"its last words: “{said}”"
    if doing:
        return f"last seen {doing}, and it never wrote another word"
    return ""


def partial_state(path: str) -> str:
    """The one-call form: transcript path in, honest clause out, "" when the
    transcript cannot tell us anything."""
    if not path:
        return ""
    tail = read_tail(path)
    return describe(tail) if tail is not None else ""


# The string this module is famous for, kept in one place so there is exactly
# one way to reach it and one thing to grep for.
NO_HANDOVER = "died without a handover"


def death_summary(rec, detail: str = "") -> str:
    """Why this task ended, in the order the evidence is trustworthy.

    Phrased as a clause that follows the task's name — "the 'r9' task " +
    this — so one string serves the spoken line, the stored summary and the
    log without any caller reassembling it and getting the grammar wrong.

    Strict precedence, and the precedence IS the fix:

    1. `question` — it is parked on an ask nobody answered. Not a failure at
       all; saying so is the difference between "it died" and "it is still
       waiting for you".
    2. `result` — the provider's own error line, verbatim. "You've hit your
       session limit · resets 4:15pm" is a complete explanation and no
       reconstruction can improve on it.
    3. `detail` — what the layer that noticed observed: an exit code, a
       stderr tail, "no reply in 3600s".
    4. only then, the transcript reconstruction — a guess about what it was
       *doing*, which is not the same thing as why it stopped.
    Measured before this existed: 8 of 8 dead records were summarised
    "died without a handover"; 7 of them already carried their own cause on
    the record, under one of the first three headings
    (prior finding 2). Step 4 is now
    reachable only when the first three are genuinely empty.
    """
    question = (getattr(rec, "question", "") or "").strip()
    if question:
        blocked_since = getattr(rec, "blocked_since", 0.0) or 0.0
        waited = ""
        if blocked_since:
            import time as _time

            mins = int((_time.time() - blocked_since) // 60)
            if mins >= 1:
                waited = f" ({mins} min so far)"
        return f"is still waiting on you{waited} — {question}"
    result = (getattr(rec, "result", "") or "").strip()
    if result:
        return "failed: " + " ".join(result.split())[:400]
    detail = (detail or "").strip()
    if detail:
        return "failed: " + " ".join(detail.split())[:400]
    state = partial_state(getattr(rec, "transcript_path", "") or "")
    if state:
        return f"{NO_HANDOVER} — {state}"
    return ""
