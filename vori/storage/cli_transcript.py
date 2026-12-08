"""Reading the Claude CLI's own JSONL transcripts ("what the dreamer reads",
the receipt behind a session's summary: "The summary is the product, the full
log is the receipt.").

`ClaudeBridge` (vori/cli_bridge.py) is one long-lived `claude` subprocess
per voice session, talked to over stream-json. The CLI keeps its OWN
record of that conversation — every user and assistant turn, every tool
call, every system/attachment event — one JSON object per line, at
`~/.claude/projects/<munged cwd>/<cli session id>.jsonl`. The munging is
the CLI's own convention (`cwd.replace("/", "-").replace(".", "-")`),
matched here against the same algorithm `workers.py:_transcript_path`
already uses for crash forensics on task workers — this is the same
mechanism, read for a different kind of session.

These files are not small. Measured: 219MB and 56MB for two
single sessions. Nothing here may read one whole, and nothing here may
hand a whole session back to a caller:

- **streamed** — `_turns` reads one line at a time and never holds more
  than the current line and the page being built
- **capped**, on both turn count (`MAX_LIMIT`) and total text bytes
  (`MAX_PAGE_CHARS`), and a caller asking for more than either gets
  CLAMPED down rather than refused — this endpoint's whole job is putting
  a ceiling under an unbounded file, so silently doing less is the
  correct behaviour, not a compromise
- **conversation only** — who spoke and what they said. Tool calls, tool
  results, thinking blocks, system/attachment events and queue-operation
  lines are dropped entirely rather than surfaced as noise; a turn with
  nothing conversational in it (a pure tool call) does not become an
  empty row, it is simply not a turn.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from . import paths

#: Absolute ceiling on turns in one page, regardless of what a caller's
#: `limit` asks for. A person reading back a conversation asks for tens of
#: turns at a time, not hundreds — past this they should be asking for
#: another page, not a bigger one.
MAX_LIMIT = 50

#: Absolute ceiling on the total chars of TEXT (not JSON, not envelope)
#: returned in one page. `MAX_LIMIT` turns of long replies could still be
#: a lot of prose, so this is the real backstop — whichever cap bites
#: first is the one that decides the page's size.
MAX_PAGE_CHARS = 60_000

#: One turn is truncated here before it counts against the page budget —
#: a single giant paste must not be able to eat the whole page on its own.
MAX_TURN_CHARS = 4_000

#: The CLI's own event `type` for a conversational turn, mapped to the
#: vocabulary the rest of the product uses (`storage/sessions.py`'s `WHO`).
#: Everything else — `attachment`, `system`, `queue-operation`, and
#: whatever the CLI adds next — is not a turn and is skipped by absence
#: from this dict, not by an ever-growing exclude list.
_WHO = {"user": "user", "assistant": "vori"}


def _munge(workdir: str) -> str:
    return workdir.replace("/", "-").replace(".", "-")


def transcript_path(cli_session: str, cli_workdir: str) -> Path:
    """Where the CLI wrote this session's own transcript."""
    return paths.claude_projects() / _munge(cli_workdir) / f"{cli_session}.jsonl"


def _text_of(message: dict[str, Any]) -> str:
    """The spoken content of one message's blocks — text joined, tool_use/
    tool_result/thinking dropped. `""` when there is nothing conversational
    at all (a pure tool call, or a tool result riding in as a `user` turn
    — the Messages API shape both use)."""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts = [b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(p for p in parts if p).strip()


def _turns(path: Path) -> Iterator[dict[str, Any]]:
    """Every conversational turn in the file, oldest first, one line read
    at a time — nothing here ever holds more than the current line."""
    with open(path, "r", errors="replace", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            who = _WHO.get(row.get("type"))
            if who is None:
                continue                      # attachment, system, queue-op…
            message = row.get("message")
            if not isinstance(message, dict):
                continue
            text = _text_of(message)
            if not text:
                continue                      # a pure tool call/result turn
            if len(text) > MAX_TURN_CHARS:
                text = text[:MAX_TURN_CHARS - 3].rstrip() + "..."
            yield {"who": who, "at": str(row.get("timestamp") or ""),
                  "text": text}


def read_page(cli_session: str, cli_workdir: str, *,
             offset: int = 0, limit: int = 20) -> dict[str, Any]:
    """One bounded page of a session's conversation, oldest first.

    Streams the file exactly once: skips `offset` qualifying turns without
    collecting them, then collects up to `limit` (clamped to `MAX_LIMIT`,
    floored at 1) more, stopping early if `MAX_PAGE_CHARS` is reached
    first. `truncated` is true only when the byte cap is what cut the page
    short — plain pagination via `has_more` is not truncation, it is the
    next page waiting.

    Raises `FileNotFoundError` when there is no transcript to read. The
    caller (`memory/handlers.py`) turns that into a clean `HandlerError`;
    this module raises the plain, precise exception and stays ignorant of
    the wire protocol on top of it.
    """
    offset = max(0, int(offset))
    limit = max(1, min(int(limit), MAX_LIMIT))
    path = transcript_path(cli_session, cli_workdir)
    if not path.is_file():
        raise FileNotFoundError(str(path))

    turns: list[dict[str, Any]] = []
    chars = 0
    truncated = False
    has_more = False
    seen = 0
    for turn in _turns(path):
        if seen < offset:
            seen += 1
            continue
        seen += 1
        if len(turns) >= limit:
            has_more = True
            break
        if turns and chars + len(turn["text"]) > MAX_PAGE_CHARS:
            has_more = True
            truncated = True
            break
        turns.append(turn)
        chars += len(turn["text"])

    return {"turns": turns, "offset": offset, "limit": limit,
           "has_more": has_more, "truncated": truncated}
