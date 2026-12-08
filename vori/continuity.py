"""The conversation ref, and the pure boot-time resume/fresh decision.
(Design §7.1, §9 step 3, §12.)
Answers override the design where they differ: the
six-hour clock runs from the user's last turn, not from when vori was last
running; a fresh start carries nothing; lanes older than the window wait
for an explicit yes (that's T9, not here).

Two halves, kept apart on purpose:
  - `read()` / `write()` / `rotate()` touch disk. They trust nothing: a
    missing file, bad JSON, an unknown schema version or a `cli_session`
    that isn't a UUID all read back as `{}` and quarantine the offending
    file rather than raise.
  - `decide()` touches nothing. It is a pure function of the ref and the
    boot-time facts (§9 step 3: "no threads and no disk"), so the whole
    resume/fresh call can be unit-tested without a filesystem, a bridge or
    a clock. Wiring it into boot and the bridge is T3.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from .config import CFG
from .state.disk import write_json_atomic

SCHEMA_VERSION = 1


def _path() -> str:
    """~/.vori/state/conversation_ref.json."""
    return os.path.join(os.path.expanduser(CFG.STATE_DIR), "conversation_ref.json")


def _is_uuid(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


def _quarantine(path: str) -> None:
    """Move an unreadable ref aside so the next write doesn't collide with it.

    `conversation_ref.json` -> `conversation_ref.bad-<ts>.json`, beside the
    original (§7.3). Best-effort: a failure here must not become a second
    reason to raise on top of the corruption that triggered it.
    """
    if not os.path.exists(path):
        return
    root, ext = os.path.splitext(path)
    bad = f"{root}.bad-{int(time.time())}{ext}"
    try:
        os.replace(path, bad)
    except OSError:
        pass


def read() -> dict:
    """The current ref, or `{}` if there isn't one or it can't be trusted.

    Never raises. A file that fails any check is quarantined (moved aside,
    not deleted) so `Memory -> Sessions` and a human debugging later can
    still find it.
    """
    path = _path()
    try:
        with open(path, encoding="utf-8") as f:
            ref = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        _quarantine(path)
        return {}

    if not isinstance(ref, dict) or ref.get("schema_version") != SCHEMA_VERSION:
        _quarantine(path)
        return {}

    cli_session = ref.get("cli_session")
    if cli_session and not _is_uuid(cli_session):
        _quarantine(path)
        return {}

    return ref


def write(ref: dict) -> None:
    """Atomic, durable — a crash mid-write must never leave a torn ref
    (§7.3: on the same list as `tasks/*.json` and `sessions.json`)."""
    write_json_atomic(_path(), ref, durable=True)


def mint_conversation_id(now: float) -> str:
    """`conv_20260928T083012Z_3f9a` — minted once per user-visible
    conversation (0035: mint once, bind by id), never reused."""
    stamp = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"conv_{stamp}_{uuid.uuid4().hex[:4]}"


def rotate(ref: dict, *, ended_how: str, new_conversation_id: str, now: float) -> dict:
    """The old `current` becomes `previous`; a fresh, empty `current` takes
    its place. Pure transform — the caller reads, rotates, then writes.

    `ref={}` (first run, or a ref that `read()` already gave up on) rotates
    into an empty `previous` rather than raising.
    """
    ref = ref or {}
    previous: dict = {}
    if ref.get("conversation_id"):
        previous = {
            "conversation_id": ref.get("conversation_id"),
            "cli_session": ref.get("cli_session", ""),
            "cli_workdir": ref.get("cli_workdir", ""),
            # T5, §7.5: `ConversationSlice.conversation.previous` wants its
            # own `started_at`, not just when it ended — carried forward
            # from the ref that is about to become this one.
            "started_at": ref.get("started_at", now),
            "ended_at": now,
            "ended_how": ended_how,
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "conversation_id": new_conversation_id,
        "platform": "",
        "cli_session": "",
        "cli_workdir": "",
        "model": "",
        "started_at": now,
        "last_user_turn_at": now,
        "ctx_tokens": 0,
        "vori_sessions": [],
        "previous": previous,
    }


@dataclass(frozen=True)
class Decision:
    """What boot should do, and why. `reason` mirrors the ref's own
    `ended_how` vocabulary (§7.1) so a caller can pass it straight to
    `rotate()` — except `"incognito"` and `"resumed"`, which never rotate
    anything (§12: incognito leaves the ref untouched; a resume has
    nothing to rotate)."""

    resume: bool
    cli_session: str | None
    conversation_id: str
    reason: str
    gap_s: float | None = None


def decide(
    ref: dict,
    *,
    now: float,
    workdir: str,
    platform: str,
    incognito: bool,
    window_s: float,
    jsonl_ok: bool,
) -> Decision:
    """`(ref, now, workdir, platform, incognito, window_s, jsonl_ok) ->
    Decision` (§9 step 3). No threads, no disk, no clock of its own — every
    fact it needs is a parameter, so it never has a reason to raise.

    Order matters: incognito short-circuits everything else (the ref is
    not even consulted for the decision, matching §12's "neither written
    nor rotated"); then a ref that doesn't stand up to §7.3's checks; then
    platform, workdir, the JSONL pre-check, and last the window. Model and
    permission-mode are deliberately absent — the design resumes through
    both (§12) — as is a live-pid "already in use" check, which needs a
    process table, not a pure decision.
    """

    def fresh(reason: str) -> Decision:
        return Decision(
            resume=False,
            cli_session=None,
            conversation_id=mint_conversation_id(now),
            reason=reason,
        )

    if incognito:
        return fresh("incognito")

    ref = ref if isinstance(ref, dict) else {}
    if not ref:
        return fresh("missing")

    cli_session = ref.get("cli_session") or None
    conversation_id = ref.get("conversation_id") or None
    if not cli_session or not conversation_id:
        return fresh("missing")

    if ref.get("platform") != platform:
        return fresh("platform")
    if ref.get("cli_workdir") != workdir:
        return fresh("workdir")
    if not jsonl_ok:
        return fresh("missing")

    last_turn = ref.get("last_user_turn_at")
    if not isinstance(last_turn, (int, float)):
        return fresh("missing")

    gap = max(0.0, now - last_turn)
    if gap > window_s:
        return fresh("window")

    return Decision(
        resume=True,
        cli_session=cli_session,
        conversation_id=conversation_id,
        reason="resumed",
        gap_s=gap,
    )


def jsonl_ok(cli_session: str, cli_workdir: str) -> bool:
    """§9 step 4: does this id's own CLI transcript stand up well enough to
    resume against? Exists, non-empty, and its last non-blank line parses
    as JSON. Bounded at one read of the last 64 KB, so a 219 MB transcript
    (`storage/cli_transcript.py`'s docstring) costs nothing to check.
    Never raises — any I/O trouble reads as "no", the same as a missing
    file.
    """
    from .storage.cli_transcript import transcript_path

    path = transcript_path(cli_session, cli_workdir)
    try:
        size = path.stat().st_size
        if size == 0:
            return False
        with open(path, "rb") as f:
            f.seek(max(0, size - 65536))
            tail = f.read()
    except OSError:
        return False
    for line in reversed(tail.decode("utf-8", errors="replace").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            json.loads(line)
        except json.JSONDecodeError:
            return False
        return True
    return False


def note_session_id(*, cli_session: str, cli_workdir: str, model: str,
                    platform: str, vori_session_id: str, now: float) -> None:
    """§7.2 rows 1-3: the CLI's own session id, the moment it is known — at
    construction when a bridge resumes or reattaches, on the first `init`
    event when it is fresh, and again whenever a restart (a wake, `/model`,
    `/permission`) respawns the process on the same id. Idempotent: writing
    back a value that hasn't changed costs a ~1 KB atomic replace and
    settles nothing that wasn't already settled.

    Never called during incognito (§12): the ref is left exactly as it was
    so the pre-incognito conversation is still there to resume once it
    ends.
    """
    if CFG.INCOGNITO:
        return
    ref = read()
    if not ref:
        # No ref to update — either the very first run, or `decide()`'s
        # boot-time rotate somehow never landed. Either way, an id worth
        # keeping must not be dropped for want of a skeleton to hold it.
        ref = rotate({}, ended_how="missing",
                     new_conversation_id=mint_conversation_id(now), now=now)
    ref["cli_session"] = cli_session
    ref["cli_workdir"] = cli_workdir
    ref["model"] = model
    ref["platform"] = platform
    sessions = ref.get("vori_sessions")
    if not isinstance(sessions, list):
        sessions = []
    if not sessions or sessions[-1] != vori_session_id:
        sessions.append(vori_session_id)
    ref["vori_sessions"] = sessions
    ref.setdefault("started_at", now)
    ref.setdefault("last_user_turn_at", now)
    ref.setdefault("ctx_tokens", 0)
    ref.setdefault("previous", {})
    write(ref)


def note_turn(*, last_user_turn_at: float, ctx_tokens: int,
              seq: int | None = None) -> None:
    """§7.2 row 5: each user turn's `result` event moves the six-hour
    window's anchor forward and records the context size ctxswap (T4) and
    a future resume both need.

    `seq` (T5 follow-up) is the highest turn-log seq this conversation has
    written so far, when the caller has one to give — a session reseeding
    its own counter (`session.py:_seed_conv_seq`) reads it straight back
    rather than re-deriving it from a day-file lookback that a
    long-resumed conversation can outlive. Left off the ref (via `None`)
    whenever the caller has nothing yet, same as every other optional
    field here; `read()` never requires it.

    A missing ref (nothing has minted a conversation yet) or incognito
    (§12, ref untouched) both do nothing rather than raise — this sits in
    the hot path of every reply, and instrumentation must never cost a
    turn.
    """
    if CFG.INCOGNITO:
        return
    ref = read()
    if not ref:
        return
    ref["last_user_turn_at"] = last_user_turn_at
    ref["ctx_tokens"] = ctx_tokens
    if seq is not None:
        ref["seq"] = seq
    write(ref)
