"""The conversation, written where the dreamer can read it (§11 + memory §8.3).
`logs.py` has declared a `sessions` kind with a 90-day retention since the
storage layer landed, and `dreamer/scope.py` has read that kind on every
pass — but nothing ever wrote a line into it. Extraction was handed an
empty dict every time (two passes, `extracted: 0`, every log
offset zero), which is why the memory store never filled from conversation.
The session's own record of a turn is the markdown transcript, and a
markdown file interleaved with barge decisions and tool rules is not
something a pass can read a fact out of.

This is the missing writer. It holds the three things the extractor needs
to judge whether something is worth keeping — **who said it, when, and the
words** — and nothing else. The acoustic side of a turn (levels, gate
verdicts, Smart Turn p, durations) already has a home in `turn-log.jsonl`
and stays there: it would cost prompt characters against a real budget
(`memory/model.py` windows the pass down to 60k) and tell the extractor
nothing about what was decided.

One JSON line per turn:

    {"at": "2026-09-04T09:12:33Z", "session": "20260904-091210",
     "who": "user", "text": "..."}

`who` is `user`, `vori`, or `system` (a nudge or a task update — the
machine talking to itself, labelled so the extractor cannot mistake it for
either of us). `cut: true` rides on a reply the user interrupted, so a
half-finished sentence is not read as a completed thought. `mixed_mode:
true` rides on a `vori` reply that started spoken and finished as text
after the speaker was switched off mid-turn, so the extractor doesn't read
a split-register reply as an ordinary one (response-modes spec §2.3.3).
The reverse switch (text → voice mid-turn) never produces this flag: that
turn keeps rendering as text throughout by design (§2.3.4), so nothing
about its register actually mixed. Nothing in this codebase parses either
flag back out — both exist for a reader of the JSON itself.

**One file per UTC day** (`sessions/2026-09-04.jsonl`), which is
load-bearing twice over:

- Retention deletes whole files by age (§11). A day file ages out 90 days
  after its last line; a single ever-growing file would never age out at
  all and the declared policy would be decoration.
- Pass offsets (memory §8.3) are a flat line count per kind, taken over
  that kind's files in name order. Date names sort chronologically, so
  today's file is always last and appended lines only ever arrive at the
  *end* of the concatenation — exactly what `collected[start:]` assumes.
  A naming scheme that could sort a new file ahead of an existing one
  would silently hand the next pass the wrong window.

A session also writes **one line about itself** when it ends
(`record_summary`), into the same day file. That is the other half of
what the dreamer needs: the turns say what was said, the summary says
what the session *was*, and a pass reading three months of history can
read the summaries alone. `vori/session_summary.py` composes the text;
this module only stores it.

Privacy is the caller's: this module has no opinion and no config import
(nothing under `storage/` reads CFG). The session gates it on
`CFG.INCOGNITO` in the same branch that gates the transcript — ruling R8,
one decision, both sinks.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import logs, paths

#: One turn is truncated here. The extractor truncates any single line at
#: 2000 chars before it counts against the prompt budget, so a record
#: above that is paying for characters the model will never see; below it
#: there is no gain in cutting a long answer off mid-thought.
MAX_TEXT_CHARS = 1800

WHO = ("user", "vori", "system")

#: The marker on the one line a session writes about ITSELF ("what the dreamer
#: reads"). A turn row has no `kind` key at all, so presence is the
#: discriminator and no reader has to guess from shape.
SUMMARY_KIND = "session-summary"

#: A summary line is truncated here. It is meant to be one sentence; this
#: is the ceiling that keeps a model that ignored the instruction from
#: spending a whole kind's prompt share on one row.
MAX_SUMMARY_CHARS = 400


def path_for(when: datetime | None = None) -> str:
    """`sessions/<UTC day>.jsonl` — the rel path `logs.append` takes."""
    when = when or datetime.now(timezone.utc)
    return f"sessions/{when.astimezone(timezone.utc):%Y-%m-%d}.jsonl"


def record_turn(who: str, text: str, *, session: str = "",
                cut: bool = False, mixed_mode: bool = False,
                conv: str = "", seq: int | None = None, via: str = "",
                engine: str = "", silent: bool = False,
                note: bool = False, when: datetime | None = None) -> bool:
    """Write one turn. True if a line was written.

    Never raises: this sits in the hot path of every reply, and a log that
    cannot be written is not a fault (same rule as `turn_model.log` and
    the session's own transcript write).

    `conv`/`seq` (resume design §7.4, T5) are the conversation id and this
    turn's 0-based index within it — both optional, both the caller's to
    compute (`seq` in particular: this module has no state to derive it
    from, see `next_seq`). Left off the row when either is falsy, exactly
    like every other optional field here, so a row written before this
    change and a row written with continuity turned off both look the
    same: a turn with no conversation of its own, which `conversation_rows`
    knows how to page anyway (§7.4's "still page" promise).
    """
    text = " ".join((text or "").split())
    if not text or who not in WHO:
        return False
    if len(text) > MAX_TEXT_CHARS:
        # ASCII, not an ellipsis character: `logs.append` writes with
        # `ensure_ascii`, so a "…" reaches the extractor as the six
        # characters `…` — paid for, and read as noise.
        text = text[:MAX_TEXT_CHARS].rstrip() + "..."
    when = when or datetime.now(timezone.utc)
    row: dict[str, object] = {
        "at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if session:
        row["session"] = session
    row["who"] = who
    row["text"] = text
    if cut:
        row["cut"] = True
    if mixed_mode:
        row["mixed_mode"] = True
    if silent:
        # A silent turn (machine-channel.md §6.3): run while nobody was
        # listening. Kept for the dreamer; `conversation.history` skips it,
        # so a reload never shows the user a turn that was never said to them.
        row["silent"] = True
    if note:
        # A harness note to the assistant (background update, nudge,
        # continuity, resume digest, Work Run request...). Kept for the
        # dreamer and handovers; `conversation.history` skips it.
        row["note"] = True
    if via:
        row["via"] = str(via)   # which surface wrote it; absent = the app
    if engine:
        # the brain's platform at the time (claude, codex…): the dreamer
        # scopes a behaviour correction to it
        row["engine"] = str(engine)
    if conv:
        row["conv"] = conv
        if seq is not None:
            row["seq"] = int(seq)
    try:
        logs.append(path_for(when), row)
    except Exception:
        return False
    return True


# ── the one line a session writes about itself ───────────────────────────
#
# The standing decision: a
# session records what it did in one line, so whatever reads memory back
# does not have to reverse-engineer state from logs. The dreamer is the
# reader that needs it; raw turns are no use to it.
#
# **Same file as the turns, deliberately.** A `sessions/summaries.jsonl`
# would sort after every dated file forever, so lines appended to today's
# day file would keep shifting the summaries' position in the flat
# per-kind concatenation the pass offsets count against (see the module
# docstring above) — every pass would re-read every old summary. Written
# into the session's own day file, a summary is just the last line of that
# session, in the order it happened.

def record_summary(session: str, text: str, *, started: str = "",
                   turns: int = 0, user_turns: int = 0, project: str = "",
                   cli_session: str = "", cli_workdir: str = "",
                   when: datetime | None = None) -> bool:
    """Write a session's single summary line. True if a line was written.

    Never raises, for `record_turn`'s reason and one more: this runs while
    a session is shutting down, and a log that cannot be written must not
    be the thing that stops vori exiting.

    `cli_session`/`cli_workdir` are the id and cwd the underlying `claude`
    CLI process resolved for itself (`ClaudeBridge.session_id`/`.workdir`)
    — together they name this session's own JSONL transcript under
    `~/.claude/projects/<munged cli_workdir>/<cli_session>.jsonl`. Recorded
    here, not returned to callers of `summaries()`: it is plumbing for
    `memory.session.transcript` to resolve internally, not something a
    client needs to know exists.
    """
    text = " ".join((text or "").split())
    session = str(session or "")
    if not text or not session:
        return False
    if len(text) > MAX_SUMMARY_CHARS:
        text = text[:MAX_SUMMARY_CHARS].rstrip() + "..."
    when = when or datetime.now(timezone.utc)
    row: dict[str, object] = {
        "at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kind": SUMMARY_KIND,
        "session": session,
    }
    if started:
        row["started"] = started
    if turns:
        row["turns"] = int(turns)
    if user_turns:
        row["user_turns"] = int(user_turns)
    if project:
        row["project"] = project
    if cli_session:
        row["cli_session"] = str(cli_session)
    if cli_workdir:
        row["cli_workdir"] = str(cli_workdir)
    row["text"] = text
    try:
        logs.append(path_for(when), row)
    except Exception:
        return False
    return True


# ── the handover note (ctxswap decision 0022) ──
#
# `ctxswap.SwapController` has a separate summariser write a prose handover
# from the transcript before a replacement process is seeded with it — three
# tiers, verbatim/compressed/dropped (`prompts.HANDOVER_REQUEST`). Until now that
# text lived only in the message sent to the replacement's `claude`
# subprocess, which the CLI logs into its own JSONL transcript under a CLI
# session id vori never recorded — nothing addressable by OUR session id.
# This is the writer that fixes that: same file as the turns and the
# summary, its own `kind`, so it is just another line in the session's day
# file, in the order it happened.

HANDOVER_KIND = "session-handover"

#: A handover is meant to be a real note — three tiers of a working
#: conversation, headings and prose (`prompts.HANDOVER_REQUEST`) — so the
#: cap here is far above the one-line summary's, but it is still a cap:
#: this sits in a per-session log line, not an unbounded blob.
MAX_HANDOVER_CHARS = 8000


def record_handover(session: str, text: str, *,
                    when: datetime | None = None) -> bool:
    """Write a session's handover note. True if a line was written.

    Never raises, for `record_summary`'s reason: written from `ctxswap`,
    on a background thread that must not be brought down by a log that
    cannot be appended.

    Whitespace is trimmed but NOT collapsed — unlike a turn or a one-line
    summary, this text is prose with headings and paragraph breaks, and
    flattening it to one line would defeat the reason it exists.
    """
    text = (text or "").strip()
    session = str(session or "")
    if not text or not session:
        return False
    if len(text) > MAX_HANDOVER_CHARS:
        text = text[:MAX_HANDOVER_CHARS - 3].rstrip() + "..."
    when = when or datetime.now(timezone.utc)
    row: dict[str, object] = {
        "at": when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kind": HANDOVER_KIND,
        "session": session,
        "text": text,
    }
    try:
        logs.append(path_for(when), row)
    except Exception:
        return False
    return True


def _day_files() -> list[Path]:
    d = logs_dir() / "sessions"
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.jsonl") if p.is_file())


def logs_dir() -> Path:
    """`paths.logs()`, resolved per call — the storage rule, so a test's
    `VORI_HOME` is honoured after import."""
    return paths.logs()


def read_day(day: Path) -> list[dict[str, Any]]:
    """One day file's rows, malformed lines skipped."""
    out: list[dict[str, Any]] = []
    try:
        text = day.read_text(errors="replace", encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def summaries(n: int = 20, *, days: int = 7) -> list[dict[str, Any]]:
    """The last `n` session summary lines, oldest first.

    Reads at most the newest `days` day files rather than the whole kind:
    the caller wants recent history, and 90 days of retention is a lot of
    file to walk for the last handful of sessions.
    """
    out: list[dict[str, Any]] = []
    for day in _day_files()[-max(1, days):]:
        out.extend(r for r in read_day(day) if r.get("kind") == SUMMARY_KIND)
    return out[-n:] if n else out


def sessions_with_handover(*, days: int = 7) -> set[str]:
    """Session ids that have a handover note, within the same window
    `summaries()` would read — so a list built from both agrees about
    which day files it looked at."""
    out: set[str] = set()
    for day in _day_files()[-max(1, days):]:
        out.update(str(r.get("session") or "") for r in read_day(day)
                  if r.get("kind") == HANDOVER_KIND)
    out.discard("")
    return out


def handover_for(session: str, *, days: int = 90) -> dict[str, Any] | None:
    """The most recent handover note for one session, or `None`.

    `days` defaults wide — a handover is looked up by an id already picked
    off a list, not browsed by recency, so the window should not be the
    reason it comes back empty.
    """
    found: dict[str, Any] | None = None
    for day in _day_files()[-max(1, days):]:
        for r in read_day(day):
            if r.get("kind") == HANDOVER_KIND and \
                    str(r.get("session") or "") == session:
                found = r
    return found


def cli_transcript_ref(session: str, *, days: int = 90) -> tuple[str, str]:
    """`(cli_session, cli_workdir)` recorded on this session's summary
    line — together, `~/.claude/projects/<munged cli_workdir>/
    <cli_session>.jsonl`. Either or both come back `""` when nothing was
    captured (incognito, a crash-backfilled summary, or a summary written
    before this field existed)."""
    for day in _day_files()[-max(1, days):]:
        for r in read_day(day):
            if r.get("kind") == SUMMARY_KIND and \
                    str(r.get("session") or "") == session:
                return (str(r.get("cli_session") or ""),
                       str(r.get("cli_workdir") or ""))
    return ("", "")


def sessions_missing_summary(*, days: int = 3,
                             exclude: str = "") -> list[dict[str, Any]]:
    """Sessions that spoke but never wrote their line, oldest first.

    A session that crashed, was killed, or lost its machine never reaches
    the writer — so "no summary" is the normal aftermath of an unclean
    exit, not an error. Each entry carries what the day file knows:
    `session`, `started`, `ended`, `turns`, `user_turns`, and the rel path
    of the file the turns are in, which is all the composer needs to write
    the missing line later.

    `exclude` drops one session id — the live one, which has not ended and
    is not missing anything yet.
    """
    seen: dict[str, dict[str, Any]] = {}
    done: set[str] = set()
    for day in _day_files()[-max(1, days):]:
        rel = f"sessions/{day.name}"
        for row in read_day(day):
            sid = str(row.get("session") or "")
            if not sid:
                continue
            if row.get("kind") == SUMMARY_KIND:
                done.add(sid)
                continue
            who = str(row.get("who") or "")
            if who not in WHO:
                continue
            at = str(row.get("at") or "")
            rec = seen.setdefault(sid, {"session": sid, "started": at,
                                        "ended": at, "turns": 0,
                                        "user_turns": 0, "file": rel})
            rec["ended"] = at or rec["ended"]
            rec["file"] = rel
            rec["turns"] = int(rec["turns"]) + 1
            if who == "user":
                rec["user_turns"] = int(rec["user_turns"]) + 1
    return [rec for sid, rec in seen.items()
            if sid not in done and sid != exclude]


def turns_for(session: str, *, days: int = 3) -> list[dict[str, Any]]:
    """Every turn row belonging to one session, oldest first."""
    out: list[dict[str, Any]] = []
    for day in _day_files()[-max(1, days):]:
        out.extend(r for r in read_day(day)
                   if str(r.get("session") or "") == session
                   and str(r.get("who") or "") in WHO)
    return out


# ── the conversation, by id (resume design §7.4/§7.5, T5) ────────────────
#
# A turn row written after this change carries `conv` (§7.1's minted id)
# and `seq` (0-based, assigned by the caller — `record_turn` has no state
# to derive one from itself). A row written before it carries neither, and
# the design's answer is that it "belongs to a synthetic conversation named
# after their vori session id" — so a plain session id, handed in here as
# `conv`, matches those old rows on `session` instead of `conv`. The two
# id spaces never collide: `continuity.mint_conversation_id` always starts
# with `conv_`, and a vori session id never does.

def _matches(row: dict[str, Any], conv: str) -> bool:
    row_conv = row.get("conv")
    if row_conv:
        return str(row_conv) == conv
    return str(row.get("session") or "") == conv


def next_seq(conv: str, *, days: int = 3) -> int:
    """The seq a session should hand `record_turn` for its very next turn:
    one past the highest seq this conversation has already written.

    Bounded to a `days`-file lookback rather than the whole retention
    window: called only as a fallback (`session.py:_seed_conv_seq`) when
    the continuity ref itself has nothing usable, and every real
    conversation is younger than `CFG.RESUME_WINDOW_S` — a handful of
    hours, never close to `days` UTC-day boundaries.

    `max(seq) + 1`, not a row count: a row count undercounts the moment
    any row in the window is missing (retention pruning a day file out
    from under a still-open conversation, a hand-edited log) and hands
    out a seq that already exists, which is a silent duplicate rather
    than a loud one. A legacy row (matched by `session`, carrying no
    `seq` of its own) is scored by the same positional count
    `conversation_rows` would assign it, so a synthetic conversation made
    entirely of pre-T5 rows still gets a correct next seq rather than 0.
    """
    best = -1
    legacy_seq = 0
    for day in _day_files()[-max(1, days):]:
        for r in read_day(day):
            if str(r.get("who") or "") not in WHO or not _matches(r, conv):
                continue
            if r.get("conv"):
                seq = r.get("seq")
                if isinstance(seq, int) and seq > best:
                    best = seq
            else:
                if legacy_seq > best:
                    best = legacy_seq
                legacy_seq += 1
    return best + 1


def conversation_rows(conv: str, *, days: int = 30) -> list[dict[str, Any]]:
    """Every turn belonging to one conversation, oldest first, each row
    guaranteed to carry `seq`.

    Real conversations already have one, written at `record_turn` time.
    Legacy rows (no `conv` on the row at all) never do, so one is assigned
    here, positionally, in the log's own order — safe only because that
    history is closed: nothing still writes into a synthetic conversation
    once the vori session that produced it has ended, so its rows and
    therefore its seq numbers never change between two calls.

    §7.5: history reads at most the newest 30 day files.
    """
    out: list[dict[str, Any]] = []
    legacy_seq = 0
    for day in _day_files()[-max(1, days):]:
        for r in read_day(day):
            if str(r.get("who") or "") not in WHO or not _matches(r, conv):
                continue
            if r.get("conv"):
                out.append(r)
            else:
                r = dict(r)
                r["seq"] = legacy_seq
                legacy_seq += 1
                out.append(r)
    return out
