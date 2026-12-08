"""One line per session, written when the session ends.

The standing decision this implements: *a session records what it did in
one line, so whatever reads memory back does not have to reverse-engineer
state from logs*. The reader
that needs it is the dreamer, and hundreds of raw turns are
no use to it. It is the first thing to build for
that reason.

**Where the words come from.** `oneshot.run` over this session's own turn
rows: the one prompt→text path in the tree, a bare contextless call with
no tools and no history, the same seam the janitor's continuity note and
the memory classifier already use. Not the live bridge — by the time a
session is ending, the bridge is being torn down, its turn lock may be
held, and a summary is not worth blocking an exit on a process that is
leaving anyway.

**Why it blocks, and for how long.** The call is made on the shutdown
path, which means quitting waits for it. That is a real cost and it is
bounded three ways: `CFG.SESSION_SUMMARY` turns it off entirely,
`CFG.SESSION_SUMMARY_TIMEOUT_S` caps the wait, and a session with fewer
than `MIN_USER_TURNS` turns of the user's own speech never makes the call
at all — there is nothing to summarise in "are you there". Whatever
happens, **a line is still written**: the mechanical fallback needs no
model and cannot fail, so "the session ended" is never something the
history has to infer from a gap.

**Crashes.** A session that is killed never reaches its own writer, so
`backfill_missing` exists: at boot, any recent session that spoke and
never wrote a line gets one composed from its turns, exactly as if it had
ended cleanly. It is capped and it runs off the paint path.

Incognito writes nothing, for the same one reason the transcript and the
turn log write nothing (ruling R8): under incognito there are no turn
rows to read and nothing about the conversation may be persisted.
"""
from __future__ import annotations

import threading
from typing import Any

from .config import CFG
from .storage import sessions as session_log
from .storage.schema import utcnow

#: Below this many turns of the user's own speech, a session is not worth
#: a model call: a wake word and a "never mind" is not a session anybody
#: needs summarised, and the mechanical line already says as much.
MIN_USER_TURNS = 3

#: How much of the conversation the composer shows the model. The tail,
#: not the head: a session's last exchanges are what it ended up being
#: about. Well under `oneshot`'s own practical limits and far under the
#: dreamer's 60k prompt budget, because this is one line, not a pass.
MAX_PROMPT_CHARS = 12_000

#: Per-turn truncation before the budget above is counted, mirroring
#: `memory/model.py`'s `_MAX_LINE_CHARS` rule: one long answer must not
#: eat the whole window.
MAX_TURN_CHARS = 600

_PROMPT = """\
Below is a transcript of one conversation between a user and their voice
assistant, oldest first. Write ONE sentence, under 30 words, saying what
the conversation was about and what came of it. Name the concrete things
— what was decided, built, asked or left open. Plain words, no markdown,
no preamble, no "the user and the assistant". If the conversation reached
no substance at all, write exactly: NOTHING

Transcript:
{transcript}\
"""


def _turn_lines(rows: list[dict[str, Any]]) -> str:
    """The transcript as the model sees it: who, then what. The tail that
    fits the budget, oldest first within it."""
    kept: list[str] = []
    used = 0
    for row in reversed(rows):
        who = str(row.get("who") or "")
        text = " ".join(str(row.get("text") or "").split())[:MAX_TURN_CHARS]
        if not text:
            continue
        line = f"{who}: {text}"
        if used + len(line) + 1 > MAX_PROMPT_CHARS:
            break
        kept.append(line)
        used += len(line) + 1
    kept.reverse()
    return "\n".join(kept)


def mechanical(rec: dict[str, Any]) -> str:
    """The line that needs no model — what the day file already knows.

    Deliberately says only what it can see. It does not claim the session
    "finished" anything, and it does not guess a topic from the first
    turn: a first sentence is usually a greeting, and a summary that
    confidently reports the wrong subject is worse than one that reports
    a count.
    """
    turns = int(rec.get("turns") or 0)
    user_turns = int(rec.get("user_turns") or 0)
    project = str(rec.get("project") or "")
    parts = [f"{turns} turn{'' if turns == 1 else 's'}",
             f"{user_turns} from the user"]
    if project:
        parts.append(f"project {project}")
    return ("no summary was composed for this session — " + ", ".join(parts))


def compose(rec: dict[str, Any], rows: list[dict[str, Any]], *,
            timeout: float | None = None) -> str:
    """One line for one session. Never raises, never returns empty.

    `rec` is what the day file knows about the session (`turns`,
    `user_turns`, `project`); `rows` are its turn records.
    """
    fallback = mechanical(rec)
    if not CFG.SESSION_SUMMARY:
        return fallback
    if int(rec.get("user_turns") or 0) < MIN_USER_TURNS:
        return fallback
    transcript = _turn_lines(rows)
    if not transcript:
        return fallback
    try:
        from . import oneshot

        line = " ".join(oneshot.run(
            _PROMPT.format(transcript=transcript),
            timeout=float(timeout if timeout is not None
                          else CFG.SESSION_SUMMARY_TIMEOUT_S)).split())
    except Exception:
        return fallback
    if not line or line.strip().rstrip(".").upper() == "NOTHING":
        return fallback
    return line


def write_for_session(session: str, *, started: str = "", turns: int = 0,
                      user_turns: int = 0, project: str = "",
                      cli_session: str = "", cli_workdir: str = "",
                      rows: list[dict[str, Any]] | None = None,
                      timeout: float | None = None) -> str:
    """Compose and write one session's line. Returns the text written, or
    `""` when nothing was written (incognito, no session id, an already
    summarised session, or a log that refused the append).

    `cli_session` is the live bridge's `claude` CLI session id, when the
    caller still has one — it is what lets `memory.session.transcript`
    find this session's JSONL transcript later. A backfilled session
    (`backfill_missing`, below) never has one: its process is already
    gone by the time this runs.
    """
    if CFG.INCOGNITO or not session:
        return ""
    if any(str(s.get("session") or "") == session
           for s in session_log.summaries(0, days=3)):
        return ""                       # already has its line — never two
    if rows is None:
        rows = session_log.turns_for(session)
    if not rows and not turns:
        return ""                       # a session that never said anything
    rec = {"turns": turns or len(rows), "user_turns": user_turns,
           "project": project}
    if not user_turns:
        rec["user_turns"] = sum(1 for r in rows if r.get("who") == "user")
    text = compose(rec, rows, timeout=timeout)
    ok = session_log.record_summary(
        session, text, started=started or utcnow(), turns=int(rec["turns"]),
        user_turns=int(rec["user_turns"]), project=project,
        cli_session=cli_session, cli_workdir=cli_workdir)
    return text if ok else ""


#: At most this many dead sessions are summarised at one boot. A machine
#: that was off for a week should not open a session by spending seven
#: model calls before it says hello; the older ones keep their turns and
#: simply have no line, which the history can say honestly.
BACKFILL_MAX = 2


def backfill_missing(*, live_session: str = "", limit: int = BACKFILL_MAX,
                     timeout: float | None = None) -> list[str]:
    """Write the line for recent sessions that ended without one.

    Returns the session ids summarised. Never raises: this runs at boot,
    and a session that cannot summarise its predecessor is still a
    session.

    **The line lands in today's day file, not the dead session's.** That
    looks wrong and is not: pass offsets are a flat line count over the
    kind's files in name order (`storage/sessions.py`), so appending into
    an older file would shift every line written after it and hand the
    next dreamer pass a window it has already read. The row carries
    `session` and `started`, which is what says who it is about — the
    file it sits in never did.
    """
    if CFG.INCOGNITO or not CFG.SESSION_SUMMARY:
        return []
    done: list[str] = []
    try:
        missing = session_log.sessions_missing_summary(exclude=live_session)
    except Exception:
        return []
    for rec in missing[-max(0, limit):]:
        sid = str(rec.get("session") or "")
        try:
            rows = session_log.turns_for(sid)
            if write_for_session(sid, started=str(rec.get("started") or ""),
                                 turns=int(rec.get("turns") or 0),
                                 user_turns=int(rec.get("user_turns") or 0),
                                 rows=rows, timeout=timeout):
                done.append(sid)
        except Exception:
            continue
    return done


def backfill_in_background(live_session: str = "") -> threading.Thread:
    """`backfill_missing` on a daemon thread — the boot caller's shape.
    Nothing waits on it and nothing reports it; the line it writes is for
    a pass that has not run yet."""
    t = threading.Thread(target=lambda: backfill_missing(
        live_session=live_session), name="session-summary", daemon=True)
    t.start()
    return t
