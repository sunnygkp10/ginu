"""The profile-ask register: when, if ever, Ginu asks who the user is.
Replaces the one-shot boot push that spent its note on a landing page and
then wrote a marker saying "asked".
The register is a small persisted record plus one pure decision; it never
speaks. The session's outbound loop consults it at a quiet moment and, on
"ask", queues one note (`ref="profile_ask"`). Whether that note is heard
stays with the loop, the queue and the pacing.

What is recorded, and when:

- `asks` / `asked_at` — stamped when the note REACHED a live turn
  (`delivered`), never when it was queued.
- `deferred_until` — set by "later" (`defer`) or by an ask that got no
  answer; nothing fires before it.
- `declined` — "don't ask": permanent until the user re-arms it.
- `unanswered` — consecutive asks that produced no new profile field. The
  retry spacing grows with it: 1, 3, 7 days, then stop.

Lives beside the first-run record (`~/.vori/profile-ask.json`), not in
`state/`: a privacy purge must not turn a decision back into a question.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field

from . import clock, tasklog
from .storage import paths

DAY = 86400.0
#: Spacing after a non-answer: one day, three, seven. A fourth non-answer
#: stops the asking; Settings is the way back in.
RETRY_DAYS = (1, 3, 7)
#: Ever, across all sessions. A user who never answers is not asked a
#: sixth time.
MAX_ASKS = 5
#: Quiet needed before an ask. The first ask after install is eager (the
#: user should be asked in the first session they actually talk in); a
#: retry waits the dreamer's longer definition of quiet.
FIRST_QUIET_S = 20.0

#: Basics asked once a name is known, in order, one per quiet stretch.
BASICS = ("role", "current_work", "timezone")
_NAME_KEYS = ("name", "call_me")


def path() -> str:
    return str(paths.home() / "profile-ask.json")


@dataclass
class State:
    asks: int = 0
    asked_at: float = 0.0
    deferred_until: float = 0.0
    declined: bool = False
    unanswered: int = 0
    laters: int = 0
    pending: bool = False       # an ask was delivered and not yet judged
    fields_at_ask: int = 0
    last_field: str = ""

    def to_json(self) -> dict:
        return asdict(self)


def load() -> State:
    try:
        with open(path(), encoding="utf-8") as fh:
            raw = json.load(fh)
        known = {k: raw[k] for k in State.__dataclass_fields__ if k in raw}
        return State(**known)
    except (OSError, ValueError, TypeError):
        return State()


def save(st: State) -> None:
    try:
        from .state.disk import write_json_atomic
        write_json_atomic(path(), st.to_json(), mode=0o600)
    except Exception:       # noqa: BLE001 — bookkeeping never breaks a session
        pass


def log(event: str, **extra) -> None:
    """One task-log row per decision, so the next bug report can be read
    off the log. `grep profile_ask task-log.jsonl` tells the whole story."""
    tasklog.write({"ts": clock.wall(), "label": "profile_ask",
                   "event": event, **extra})


def missing(fields: list[dict]) -> str:
    """The next thing worth asking for, or "" when the basics are in."""
    have = {f.get("key") for f in fields}
    if not any(k in have for k in _NAME_KEYS):
        return "name"
    for key in BASICS:
        if key not in have:
            return key
    return ""


@dataclass
class Room:
    """Everything the decision needs from the session, as plain values."""
    invited: bool = True            # first run finished and not skipped
    landing: bool = False
    paused: bool = False
    reports_paused: bool = False
    turn_active: bool = False
    voice_ready: bool = True        # mic open in voice mode, or text mode
    worker_awaited: bool = False
    blocked_on_user: bool = False
    tour_in_stretch: bool = False   # the tour offer owns this silence
    asked_this_session: bool = False
    quiet_s: float = 0.0            # `_conversation_idle_s()`
    retry_quiet_s: float = 900.0    # the dreamer's idle definition


@dataclass
class Decision:
    action: str                     # "ask" | "suppressed"
    reason: str = ""
    field: str = ""


def _settle(st: State, fields: list[dict], now: float) -> None:
    """Judge an ask that was delivered earlier: did it produce a field?"""
    if not st.pending:
        return
    st.pending = False
    if len(fields) > st.fields_at_ask:
        st.unanswered = 0
        st.laters = 0
        return
    st.unanswered += 1
    gap = RETRY_DAYS[min(st.unanswered - 1, len(RETRY_DAYS) - 1)] * DAY
    st.deferred_until = max(st.deferred_until, st.asked_at + gap)


def decide(st: State, fields: list[dict], room: Room, now: float) -> Decision:
    """Pure: ask now, or say why not. Mutates `st` only to settle the
    previous ask (the caller saves)."""
    want = missing(fields)
    if not want:
        return Decision("suppressed", "complete")
    if st.declined:
        return Decision("suppressed", "declined")
    if not room.invited:
        return Decision("suppressed", "not-invited")
    _settle(st, fields, now)
    if st.asks >= MAX_ASKS:
        return Decision("suppressed", "cap")
    if st.unanswered > len(RETRY_DAYS):
        return Decision("suppressed", "gave-up")
    if room.asked_this_session:
        return Decision("suppressed", "asked-this-session")
    if now < st.deferred_until:
        return Decision("suppressed", "deferred")
    if room.landing:
        return Decision("suppressed", "landing")
    if room.paused or room.reports_paused:
        return Decision("suppressed", "paused")
    if room.turn_active:
        return Decision("suppressed", "turn-active")
    if not room.voice_ready:
        return Decision("suppressed", "mic-closed")
    if room.worker_awaited:
        return Decision("suppressed", "worker-running")
    if room.blocked_on_user:
        return Decision("suppressed", "task-blocked")
    if room.tour_in_stretch:
        return Decision("suppressed", "tour-offer")
    need = FIRST_QUIET_S if st.asks == 0 else room.retry_quiet_s
    if room.quiet_s < need:
        return Decision("suppressed", "not-quiet")
    return Decision("ask", field=want)


def note(want: str, interpreter: str) -> str:
    """The text of one ask. Carries its own instruction (it is delivered in
    its own bracket, not as news) and asks for ONE thing."""
    verb = f"{interpreter} -m vori.taskctl profile"
    if want == "name":
        return (
            "profile: no name is known. When it fits, ask one short "
            "question — what should I call you — and record the answer "
            f"with `{verb} set name <value>` (and `call_me` if they give "
            f"a shorter one). If they say later or not now, run `{verb} "
            f"defer` and drop it. If they say don't ask, run `{verb} "
            "decline`. One question, then carry on. Never guess a name.")
    label = {"role": "what they do (their role)",
             "current_work": "what they are working on at the moment",
             "timezone": "their timezone"}[want]
    return (
        f"profile: when it fits, ask one short question about {label} and "
        f"record the answer with `{verb} set {want} <value>`. If they say "
        f"later or not now, run `{verb} defer` and drop it. If they say "
        f"don't ask, run `{verb} decline`. One question, then carry on.")


# ── what the verb and the delivery door do to the record ────────────────

def delivered(st: State, fields: list[dict], want: str, now: float) -> None:
    st.asks += 1
    st.asked_at = now
    st.pending = True
    st.fields_at_ask = len(fields)
    st.last_field = want


def defer(st: State, now: float) -> float:
    """"Later": respected, retried after the next interval. Not counted as
    an ignored ask."""
    gap = RETRY_DAYS[min(st.laters, len(RETRY_DAYS) - 1)] * DAY
    st.laters += 1
    st.pending = False
    st.deferred_until = now + gap
    return st.deferred_until


def decline(st: State) -> None:
    st.declined = True
    st.pending = False


def rearm(st: State) -> None:
    """Settings › Profile › "Ask me by voice: on" — a fresh start."""
    st.declined = False
    st.deferred_until = 0.0
    st.unanswered = 0
    st.laters = 0
    st.asks = min(st.asks, MAX_ASKS - 1)
    st.pending = False


def status(st: State, fields: list[dict], now: float) -> dict:
    return {"asks": st.asks, "declined": st.declined,
            "deferred_until": st.deferred_until,
            "deferred": now < st.deferred_until,
            "unanswered": st.unanswered, "next": missing(fields)}


def mode(st: State, now: float) -> str:
    """The Settings row's three states: `on`, `later` (deferred), `never`."""
    if st.declined:
        return "never"
    return "later" if now < st.deferred_until else "on"


def ask_slice(st: State, now: float) -> dict:
    return {"mode": mode(st, now), "deferred_until": st.deferred_until}


def apply(action: str, now: float | None = None) -> tuple[bool, str, dict]:
    """The one door the verb and the browser act both use.

    `defer` (the user said later), `decline` (said don't ask / "never"),
    `on` (Settings re-arm), `status`. Records, logs, and mirrors the result
    into the profile slice so Settings shows it.
    """
    from .state import profile as state_profile
    now = clock.wall() if now is None else now
    st = load()
    if action == "status":
        return True, "status", status(st, state_profile.fields(), now)
    if action == "defer":
        until = defer(st, now)
        log("deferred", until=until)
    elif action == "decline":
        decline(st)
        log("declined")
    elif action in ("on", "ask"):
        rearm(st)
        log("rearmed")
    else:
        return False, ("profile ask wants defer, decline, on or status; "
                       f"not {action!r}"), {}
    save(st)
    state_profile.set_ask(ask_slice(st, now))
    return True, action, status(st, state_profile.fields(), now)
