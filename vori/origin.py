"""Which door a request came through — voice/ASR, or the screen.

There is exactly one rule that needs this, and it is IN-12: **a credential
value is never accepted by voice** (Extensions design §2.7, §3.3). A spoken
token is transcribed and written into the turn log, which is precisely the
leak the whole secrets design exists to prevent, so `ext integration secret
set` has to be able to tell the two apart. Nothing on the verb-dispatch path
distinguished them before this module; the marker is added here rather than
invented per-caller so the next rule that needs it finds one answer.

**The door stamps; the payload never does.** `VerbServer._dispatch`
(`vori/workers.py`) overwrites `origin` on every request it hands on, because
everything arriving on that unix socket came from `taskctl` — which is the
model's door, in the main session and in every worker. A request that carried
`origin: "screen"` in its JSON would otherwise be a one-line bypass of the
rule. The screen's door is the other one: the state registry's acts, where the
handler passes `SCREEN` itself because it knows it is answering the browser.

**Unknown reads as voice.** `of()` defaults to `VOICE`, so a call that forgot
to say where it came from is refused rather than trusted. The screen proves
itself; silence does not.

Not to be confused with an extension item's provenance — who *wrote* a
definition is `source.kind` on the envelope (`repo · file · paste · voice ·
vori`, design-FINAL §2.1.1), a fact about a file on disk. This is a fact
about one live call.
"""
from __future__ import annotations

from typing import Any, Mapping

VOICE = "voice"
SCREEN = "screen"

ORIGINS: tuple[str, ...] = (VOICE, SCREEN)


def stamp(req: Mapping[str, Any], origin: str) -> dict[str, Any]:
    """A copy of `req` with `origin` set to what the door knows it to be.
    Overwrites whatever was in the payload — that is the whole point."""
    out = dict(req)
    out["origin"] = origin if origin in ORIGINS else VOICE
    return out


def of(req: Any) -> str:
    """The origin of a request, `VOICE` when it does not say. Anything that
    is not one of the two known origins reads as voice: the fail-closed
    answer is the one that refuses a credential."""
    if isinstance(req, Mapping):
        value = req.get("origin")
        if value in ORIGINS:
            return str(value)
    return VOICE


def is_screen(req: Any) -> bool:
    return of(req) == SCREEN


# -- WHO is on the other end of the verb socket ------------------------------
# A third question, separate from both of the others: not which door (voice
# or screen) and not where a lane was spawned from, but whether THIS call was
# made by the main session or by a lane (workflow redesign plan §5.3, G1).
#
# The door stamps it, the same way it stamps `origin`: `VerbServer._handle`
# reads the peer's pid from the kernel, walks its parents, and overwrites
# `caller` on the request. The payload never decides it — a lane controls its
# own arguments and environment, not who its parent is.
#
#   session        an ancestor is the main session's own engine process
#   lane:<label>   an ancestor is a process the worker pool started
#   lane:?         anything else: orphaned, reparented, unknown, lookup failed
#
# Unknown is a lane. A request that reached `on_ext` WITHOUT a `caller` did
# not come over the socket at all (a screen act, the trigger engine, a test
# calling in-process) — the socket door always stamps, so absence is not
# something a lane can produce.

CALLER_SESSION = "session"
CALLER_LANE_PREFIX = "lane:"
CALLER_LANE_UNKNOWN = "lane:?"


def lane_caller(label: str) -> str:
    label = str(label or "").strip()
    return f"{CALLER_LANE_PREFIX}{label}" if label else CALLER_LANE_UNKNOWN


def stamp_caller(req: Mapping[str, Any], caller: str) -> dict[str, Any]:
    """A copy of `req` with `caller` set by the door. Overwrites whatever the
    payload said; anything that is not a recognised caller becomes
    `lane:?`."""
    out = dict(req)
    ok = caller == CALLER_SESSION or (
        isinstance(caller, str) and caller.startswith(CALLER_LANE_PREFIX)
        and len(caller) > len(CALLER_LANE_PREFIX))
    out["caller"] = caller if ok else CALLER_LANE_UNKNOWN
    return out


def is_lane_caller(value: Any) -> bool:
    """True when a request (or a bare caller string) was stamped as a lane.
    A request with no stamp is an in-process call and is NOT a lane."""
    if isinstance(value, Mapping):
        value = value.get("caller")
    return isinstance(value, str) and value.startswith(CALLER_LANE_PREFIX)


def caller_label(value: Any) -> str:
    """The task label inside `lane:<label>`; `""` for the session, for an
    unknown lane (`lane:?`) and for anything unstamped."""
    if isinstance(value, Mapping):
        value = value.get("caller")
    if not is_lane_caller(value):
        return ""
    label = value[len(CALLER_LANE_PREFIX):]
    return "" if label == "?" else label


def classify_pid(pid: int, *, lanes: Mapping[int, str], session: set[int] | frozenset[int],
                 parent_of, max_hops: int = 64) -> str:
    """Walk `pid` and its ancestors; the nearest one that is a pool worker's
    engine names the lane, the nearest that is the session's engine makes it
    the session. Falling off the top, a loop, or a failed lookup is
    `lane:?`. `parent_of(pid) -> int` (0 or raise when unknown) is injected
    so this stays pure and testable."""
    seen: set[int] = set()
    cur = int(pid or 0)
    for _ in range(max_hops):
        if cur <= 0 or cur in seen:
            break
        seen.add(cur)
        if cur in lanes:
            return lane_caller(lanes[cur])
        if cur in session:
            return CALLER_SESSION
        if cur == 1:
            break
        try:
            cur = int(parent_of(cur) or 0)
        except Exception:
            break
    return CALLER_LANE_UNKNOWN


# -- where a LANE was asked for from -----------------------------------------
# A different question from the door above (voice vs screen): a lane a VS Code
# chat tab spawned carries `ide:<tab id>` on its record, and its news and asks
# go to that tab instead of the main outbound (VS Code design §3.3, §4.4).

IDE_PREFIX = "ide:"

#: What the app says a closed tab's lane news is (design §13.7).
CLOSED_TAB_LABEL = "from a closed VS Code chat"


def ide_origin(tab_id: str) -> str:
    return f"{IDE_PREFIX}{tab_id}"


LANE_PREFIX = "lane:"


def lane_origin(run_id: str) -> str:
    """`lane:<run id>` — the lane that asked for another lane. Extends the
    field that held only `ide:<tab>`."""
    return f"{LANE_PREFIX}{run_id}"


def lane_parent(value: Any) -> str:
    """The run id inside a `lane:<run id>` origin, `""` for anything else."""
    text = value if isinstance(value, str) else ""
    return text[len(LANE_PREFIX):] if text.startswith(LANE_PREFIX) else ""


def ide_tab(value: Any) -> str:
    """The tab id inside an `ide:<tab id>` origin, `""` for anything else."""
    text = value if isinstance(value, str) else ""
    return text[len(IDE_PREFIX):] if text.startswith(IDE_PREFIX) else ""
