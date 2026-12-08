#!/usr/bin/env python3
"""The Stop hook that will not let a worker end a turn it has not finished.
Second line behind `workers._judge_turn`, and the
only mechanism in this architecture that reaches a lane BEFORE the harness
sees its `result` — which is what makes the answer to "can a lane know it is
about to be killed?" stop being *no*. `_judge_turn` still owns the verdict;
this only owns how early the lane hears about it. If this file never runs,
nothing is broken: the turn ends, the harness reads it as a yield, and the
lane gets the same words one round-trip later.

Runs inside a Claude Code CLI process vori spawned — any workdir, any Python,
NO vori imports: stdlib only, fail-open everywhere, exactly like its sibling
`lease_hook`. A hook that cannot work out what is going on must let the turn
end; blocking on a guess would strand a worker that had genuinely finished.

Contract:
- stdin: the hook input JSON. `transcript_path` is the JSONL transcript,
  `cwd` the worker's directory, `stop_hook_active` true when THIS hook
  already blocked once and the model is continuing because of it.
- On block: print `{"decision": "block", "reason": ...}`; the reason is what
  the model reads next.
- On allow: print nothing.

`stop_hook_active` is load-bearing. Without honouring it, "no NEWS line" is a
condition the model can fail to fix twice in a row and the hook loops forever
— so one block per stop, then get out of the way and let `_judge_turn`'s
counted, capped nudge take over. The harness's cap is the real backstop; this
is a doorbell, not a lock.
"""

import json
import os
import re
import subprocess
import sys

# Inlined rather than `from .. import winproc` — this file imports nothing
# from vori (module docstring above), so its own copy of the one flag that
# keeps `git` from flashing a console on Windows lives here too.
_CREATIONFLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

# `summarize._NEWS_RE`, copied rather than imported — this process cannot see
# vori. Kept deliberately more lenient than that one (no length ceiling): a
# hook is a nudge, and nudging a worker that DID write a finish line, over
# its length, would be the one way this file could do harm.
_NEWS_RE = re.compile(r"^[ \t>*-]*NEWS:\s*(.+?)\s*$",
                      re.MULTILINE | re.IGNORECASE)

_NO_FINISH = """\
Your turn is ending with no NEWS: line, so nothing is finished and this task
is still open.

Background task notifications do not reach you in this harness — nothing will
ever wake you, and a turn you end to wait is a turn you never come back from.
If you are waiting on a command you backgrounded, run it again in the
foreground and wait for it, or poll its output file yourself, now.

If the work is genuinely done: commit it, then write the handover, ending
with one line beginning exactly "NEWS: ". If you are blocked on something
only the user can decide, ask ONE question and make the last line of that
turn end in a question mark.\
"""

_DIRTY = """\
Your handover says the task is done, but {n} file(s) are still uncommitted in
your worktree. Commit them with a real message saying what changed — the
harness will otherwise commit them for you under a generic one, which is
strictly worse than yours — then re-issue the handover with its NEWS: line.\
"""


def last_assistant_text(transcript_path: str) -> str:
    """The text of the final assistant message in a CLI transcript.

    Returns "" for anything unreadable, which the caller treats as "cannot
    tell" and allows. The transcript is JSONL, one event per line, and a
    malformed line is skipped rather than fatal — a half-flushed last line is
    normal at exactly the moment this hook runs.
    """
    try:
        with open(transcript_path, errors="replace", encoding="utf-8") as f:
            lines = f.readlines()
    except Exception:
        return ""
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except Exception:
            continue
        msg = row.get("message") or {}
        if row.get("type") != "assistant" and msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [c.get("text", "") for c in content
                     if isinstance(c, dict) and c.get("type") == "text"]
            text = "\n".join(p for p in parts if p).strip()
            if text:
                return text
            # A tool-call-only block is not the model's last WORDS; keep
            # walking back for the message that actually said something.
    return ""


def dirty_count(cwd: str) -> int:
    """How many paths are uncommitted. -1 when unknowable — not a repo, no
    git, a timeout — which is never allowed to become a block."""
    try:
        r = subprocess.run(["git", "-C", cwd, "status", "--porcelain"],
                           capture_output=True, text=True, timeout=10,
                           creationflags=_CREATIONFLAGS)
    except Exception:
        return -1
    if r.returncode != 0:
        return -1
    return len([ln for ln in r.stdout.splitlines() if ln.strip()])


def verdict(payload: dict) -> str:
    """The reason to block on, or "" to let the turn end."""
    if payload.get("stop_hook_active"):
        return ""           # already nudged once; the harness owns it now
    text = last_assistant_text(payload.get("transcript_path") or "")
    if not text:
        return ""           # cannot tell: never block on a guess
    if not _NEWS_RE.search(text):
        return _NO_FINISH
    n = dirty_count(payload.get("cwd") or os.getcwd())
    if n > 0:
        return _DIRTY.format(n=n)
    return ""


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0
    try:
        reason = verdict(payload)
    except Exception:
        return 0            # any surprise at all → let the turn end
    if reason:
        print(json.dumps({"decision": "block", "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
