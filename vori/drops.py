"""Nothing the microphone captured disappears without saying why.
A turn could be committed by the endpointer and logged as `commit` in
`turn-log.jsonl`, and still never reach the model. There was nothing on disk
utterance with, at most, a `ui.DEBUG` line that goes to a terminal nobody was
watching and is gone the moment it scrolls.

That is the whole reason this module exists, and the rule it enforces is
deliberately unconditional:

    A committed utterance is never discarded without a row here.

Including by the gates that are RIGHT. A drop log that only records suspected
faults cannot answer "which gate fired just now" — the answer might be "the
echo gate, correctly, twice", and that is a different investigation from "the
echo gate, wrongly". So the noise rejections and the backchannels write rows
too. They are cheap; a session is a few hundred lines.

Two destinations, on purpose:
- **`~/.vori/drop-log.jsonl`** — everything, machine-readable, append-only.
  This is the file you cross-reference against `turn-log.jsonl` by timestamp.
- **the session transcript** — only drops that had WORDS in them. A drop with
  a transcript is a sentence of the user's that vanished, and it belongs beside the
  turns that survived, in the file the user reads. A drop with no words is a door
  closing; it stays in the JSONL.

Never fatal, never blocking, no exceptions escape. A logger that can take the
session down with it would be worse than the silence it replaces.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

from .config import CFG

_lock = threading.Lock()

# What the words were, at most. Long enough to recognise the turn the user lost,
# short enough that the log stays readable.
_MAX_TEXT = 400


def record(
    where: str,
    reason: str,
    text: str = "",
    *,
    log: object = None,
    **fields,
) -> None:
    """One discarded utterance, with the reason and whatever it said.

    `where` is the drop site — the function that made the call, as a stable
    slug, so a row can be traced to one place in the code without guessing:
    "session._process_utterance", "ears._listen_loop". `reason` is the gate's
    own verdict, in the vocabulary of that gate ("own echo", "not the owner",
    "no words", "named-only — not for us").

    `log` is the session's transcript writer (`VoiceSession._log`) when there
    is one. Passed in rather than imported, because this module sits below the
    session and must stay callable from `ears.py`, from a script, and from a
    test with no session at all.
    """
    text = (text or "").strip()
    _write(where, reason, text, fields)
    if text and log is not None and CFG.DROP_LOG_TRANSCRIPT:
        try:
            log(f"*dropped* ({reason}, {where}): {text[:_MAX_TEXT]!r}")
        except Exception:
            pass


# A test script that drives `Ears` or `VoiceSession` produces real drops, and
# they are real events — but they are not the user's session, and mixing them into
# the file the next investigation reads is how a log stops being trusted. One
# run of the suite put ten rows in it. So anything launched out of `scripts/`
# writes beside the real log instead of into it, unless it names its own path.
def _default_path() -> str:
    path = os.path.expanduser(CFG.DROP_LOG_PATH)
    if os.environ.get("VORI_DROP_LOG_PATH"):
        return path             # named on purpose; nobody gets to second-guess
    try:
        argv0 = os.path.abspath(sys.argv[0] or "")
    except Exception:
        return path
    if os.path.basename(os.path.dirname(argv0)) != "scripts":
        return path
    root, ext = os.path.splitext(path)
    return f"{root}.scripts{ext}"


def _write(where: str, reason: str, text: str, fields: dict) -> None:
    if not CFG.DROP_LOG or CFG.INCOGNITO:
        return
    row = {
        "ts": round(time.time(), 3),
        "where": where,
        "reason": reason,
        "text": text[:_MAX_TEXT],
        "words": len(text.split()),
    }
    for k, v in fields.items():
        row[k] = round(v, 4) if isinstance(v, float) else v
    try:
        path = _default_path()
        with _lock:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass                    # a log that can't be written is not a fault


def trace_path() -> str:
    """Where `trace` writes (beside the drop log)."""
    root, ext = os.path.splitext(_default_path())
    return f"{root}.trace{ext}"


def trace(kind: str, **fields) -> None:
    """One timing or gate observation that is not a discarded utterance.

    Written beside the drop log (`drop-log.jsonl` → `drop-log.trace.jsonl`)
    rather than in it, because every row there is a drop and readers count
    them. Exists so self-echo can be proven or ruled out after the fact: a
    row for every Whisper pass and every VAD reject, each carrying
    `far_end_playing` (our own voice was coming out of the speakers).
    Same contract as `record`: never fatal, never blocking.
    """
    if not CFG.DROP_LOG or CFG.INCOGNITO:
        return
    row = {"ts": round(time.time(), 3), "kind": kind}
    for k, v in fields.items():
        row[k] = round(v, 4) if isinstance(v, float) else v
    try:
        root, ext = os.path.splitext(_default_path())
        path = f"{root}.trace{ext}"
        with _lock:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass
