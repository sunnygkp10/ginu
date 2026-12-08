"""Turn a worker's handover into one speakable line, off the main thread.
The worker writes its own line first. WORKER_PROMPT asks every handover to
close with "NEWS: <one spoken sentence>", and parsing that line out is the
whole job when it's there — the worker held the full context, so its own
sentence beats anything a context-free model could write, and it costs
nothing: the token audit measured a ~19k-token floor for ANY
fresh one-shot call, a hundred times the marginal price of the words
(item 2).
The haiku one-shot survives as the fallback for a worker that ignored the
instruction: summarising a result is easier than producing it, so the model
matches the task (the adapter's summary tier). Delta-fed on principle — it
gets the task label and the handover, never conversation history, because a
summariser needs the result, not 13k tokens of context.

Last resort is the handover's own first sentence: a worker that wrote a
clean handover has done most of the summarising, and a missing haiku must
never cost the announcement.
"""

from __future__ import annotations

import os
import re
import subprocess

from .config import CFG
from .storage import paths
from . import winproc

# Run in a bare directory, not the project. The prompt is self-contained, so
# project context (CLAUDE.md, memory, skills) is ~40k tokens of pure cost per
# one-line summary — measured in the token audit. Tools are blocked
# because a summariser that goes reading
# files has misunderstood the job.
_BARE_DIR = str(paths.home() / "oneshot")
_NO_CONTEXT_FLAGS = [
    "--no-session-persistence",
    "--strict-mcp-config",
    "--disallowed-tools", "Bash", "Read", "Write", "Edit", "NotebookEdit",
    "Glob", "Grep", "Task", "Agent", "WebFetch", "WebSearch",
]

_PROMPT = """\
A background task called "{label}" just finished. Its handover is below.
Write ONE short spoken sentence reporting the outcome — plain words, no
markdown, no preamble, under 25 words. State what happened, not that a task
finished.

Handover:
{result}\
"""


# The worker's own closing line, anywhere in the handover but in practice
# last. Multiline so a NEWS line followed by trailing whitespace or a stray
# postscript still parses; the LAST match wins because a worker quoting the
# instruction back early shouldn't shadow the line it actually wrote.
_NEWS_RE = re.compile(r"^[ \t>*-]*NEWS:\s*(.+?)\s*$",
                      re.MULTILINE | re.IGNORECASE)


def news_line(result: str) -> str | None:
    """The worker's self-written announcement, if the handover carries one.

    Validated the same way the one-shot's output is (non-empty, bounded)
    rather than trusted: a worker that dumped a paragraph after "NEWS:"
    should lose to the fallback chain, not be read out in full.
    """
    matches = _NEWS_RE.findall(result or "")
    if not matches:
        return None
    line = " ".join(matches[-1].split())
    return line if 0 < len(line) < 300 else None


# `_NEWS_RE`'s sibling: a second,
# OPTIONAL marker line, present only when the worker judged that something
# is genuinely left for a human to act on.
_FOLLOWUP_RE = re.compile(r"^[ \t>*-]*FOLLOW-UP:\s*(.+?)\s*$",
                          re.MULTILINE | re.IGNORECASE)


def follow_up_line(result: str) -> str | None:
    """The worker's own "there's something to act on" line, if it wrote one.

    Absent is the expected case — `NEWS:` is mandatory, this is not. There
    is deliberately no fallback for a missing line: guessing that a task
    left something unresolved when it didn't say so is exactly the invented
    judgement this marker exists to avoid.
    """
    matches = _FOLLOWUP_RE.findall(result or "")
    if not matches:
        return None
    line = " ".join(matches[-1].split())
    return line if 0 < len(line) < 300 else None


# A third marker line: the one thing
# that cannot move without the user themselves. FOLLOW-UP stays for whoever is
# running the work; ACTION is the only one that can reach the user's panel, and only
# through `attention.raise_item`, which refuses anything that is not an action.
_ACTION_RE = re.compile(r"^[ \t>*-]*ACTION:\s*(.+?)\s*$",
                        re.MULTILINE | re.IGNORECASE)


def action_line(result: str) -> str | None:
    """The worker's "only the user can do this" line, if it wrote one.
    Absent is the common case and there is no fallback: inferring that
    something is owed by the user from the prose is the invented judgement this
    marker exists to avoid. The text is returned as written; whether it
    reads as an action is the door's decision, not the parser's.
    """
    matches = _ACTION_RE.findall(result or "")
    if not matches:
        return None
    line = " ".join(matches[-1].split())
    return line if 0 < len(line) < 300 else None


def first_sentence(text: str, limit: int = 160) -> str:
    t = " ".join((text or "").split())
    m = re.search(r"[.!?]\s", t)
    s = t[: m.end()].strip() if m else t
    # Never "it finished, but left no summary": whether it finished is not
    # something this function knows, and asserting it is how empty text kept
    # being read as a completed task (the false-finish race).
    return s[:limit] or "it left no summary"


def no_result_line(label: str, rec=None) -> str:
    """What to say when there is no handover text: WHY there isn't one.
    "the X task finished, but left no handover" was the old answer, and it
    asserts the one thing nobody checked. It sent us looking for four deaths
    that had not happened and it made a running worker look dead enough that
    its work was declared lost and a duplicate spawned
    (the false-finish race).

    The record already carries the cause, so ask it, in the order the
    evidence is trustworthy — `crash.death_summary` owns that precedence for
    records that actually died. A record that never died gets told the truth
    about itself instead: what state it is in, and that no text came with it.
    """
    from . import crash, tasks

    status = (getattr(rec, "status", "") or "").strip()
    if rec is not None:
        if status in tasks.DEAD_STATES:
            cause = crash.death_summary(rec)
            if cause:
                return f"the {label} task {cause}"
        question = (getattr(rec, "question", "") or "").strip()
        if question:
            return f"the {label} task is waiting on you — {question}"
    if status and status != tasks.FINISHED:
        return (f"the {label} task is recorded as {status} and has written "
                f"no handover")
    return (f"the {label} task has no handover on record — nothing was "
            f"written when its last turn ended")


def summarize(label: str, result: str, timeout: float = 20.0, rec=None) -> str:
    """Blocking — run it on a worker's event thread, never the main one.

    `rec` is the task record, passed so the no-handover case can name a
    cause instead of inventing an ending.
    """
    result = (result or "").strip()
    if not result:
        return no_result_line(label, rec)
    line = news_line(result)
    if line:
        return line
    try:
        os.makedirs(_BARE_DIR, exist_ok=True)
        from . import models

        proc = subprocess.run(
            [CFG.CLAUDE_BIN, "-p",
             _PROMPT.format(label=label, result=result[:4000]),
             "--model", models.resolve(models.SUMMARY),
             *_NO_CONTEXT_FLAGS],
            # stdin=DEVNULL: the exact hazard `oneshot.py`'s own call
            # documents (graceful-failure audit G9) — an inherited stdin
            # that is a pipe (any non-console launch) leaves the CLI
            # parked on a read nobody will ever satisfy, and on Windows
            # every other handle op on that same pipe queues behind it.
            stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout, cwd=_BARE_DIR,
            creationflags=winproc.creationflags(),
        )
        line = " ".join(proc.stdout.split())
        if proc.returncode == 0 and 0 < len(line) < 300:
            return line
    except Exception:
        pass
    return first_sentence(result)
