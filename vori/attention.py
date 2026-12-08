"""Attention items: an action only the user can take, written as that action.
 An item is one JSON file under
`~/.vori/attention/<id>.json`, written atomically the way `TaskStore.save`
writes task records. This module is the store; the door (`raise_item`) that
decides what may enter is added on top of it.

Identity follows decision 0035. An item lives only inside local state, so it
takes the opaque tier: `att_` plus 12 hex characters, minted once by
`new_item`, never reused, never writable by the user. `goal_id` and
`source_id` are ids (a stream or project slug, a run id, a trigger slug),
never display names.

This is NOT the disk queue `taskctl attention list/close` reads (a finished
lane nobody has closed, `closed_at` on the task record). That one stays; see
§4.8.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field, fields

from .state import disk
from .storage import paths

KINDS = ("approve", "answer", "do", "review", "acknowledge")
STATES = ("open", "done", "dropped", "expired", "superseded")
CLOSED_BY = ("user", "conversation", "auto", "janitor")
GOAL_KINDS = ("", "stream", "project")
SOURCE_KINDS = ("lane", "conversation", "reminder", "trigger", "work",
                "janitor", "migration")

_ID_RE = re.compile(r"^att_[0-9a-f]{12}$")


def is_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID_RE.match(value))


def mint_id() -> str:
    return "att_" + uuid.uuid4().hex[:12]


@dataclass
class Item:
    id: str
    action: str = ""
    kind: str = "do"
    why: str = ""
    ref: str = ""
    goal_kind: str = ""
    goal_id: str = ""
    source_kind: str = ""
    source_id: str = ""
    # contributions folded into this item:
    # {source_id, action, why, ref, at}
    parts: list = field(default_factory=list)
    done_when: str = "manual"
    due_at: float = 0.0
    not_before: float = 0.0
    # what priority is computed from: blocking (lanes waiting on it),
    # irreversible, unmerged_work
    facts: dict = field(default_factory=dict)
    state: str = "open"
    raised_at: float = 0.0
    seen_at: float = 0.0
    closed_at: float = 0.0
    closed_by: str = ""
    closed_note: str = ""


_KNOWN = {f.name for f in fields(Item)}


def new_item(**kw) -> Item:
    """The one place an id is minted. A caller cannot supply one."""
    kw.pop("id", None)
    kw.setdefault("raised_at", time.time())
    return Item(id=mint_id(), **kw)


def from_dict(data: dict) -> Item:
    """Tolerates unknown keys (written by a newer vori) and missing ones
    (older vori: dataclass defaults)."""
    return Item(**{k: v for k, v in data.items() if k in _KNOWN})


class AttentionStore:
    """One file per item. Every mutation lands on disk before it returns."""

    def __init__(self, root: str | None = None) -> None:
        # resolved at construction so VORI_HOME set after import is honoured
        self.root = root or str(paths.home() / "attention")
        os.makedirs(self.root, exist_ok=True)

    def _path(self, item_id: str) -> str:
        # The id shape is checked so an id can never name a path elsewhere.
        if not is_id(item_id):
            raise ValueError(f"not an attention item id: {item_id!r}")
        return os.path.join(self.root, f"{item_id}.json")

    def save(self, item: Item) -> None:
        disk.write_json_atomic(self._path(item.id), asdict(item))

    def load(self, item_id: str) -> Item | None:
        """None for an id that names no readable item (including a malformed
        one). Never defaults to some other item."""
        if not is_id(item_id):
            return None
        try:
            with open(self._path(item_id), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        return from_dict(data) if isinstance(data, dict) else None

    def list(self, *, state: str | None = None,
             changed_within: float | None = None) -> list[Item]:
        """Every readable item, oldest raised first. A corrupt file is
        skipped, not fatal. `changed_within` (seconds) skips files not
        written in that window without opening them."""
        out: list[Item] = []
        try:
            names = sorted(os.listdir(self.root))
        except OSError:
            return out
        for name in names:
            if not name.endswith(".json") or not is_id(name[:-5]):
                continue
            if changed_within is not None:
                try:
                    if (time.time() - os.path.getmtime(
                            os.path.join(self.root, name))) > changed_within:
                        continue
                except OSError:
                    continue
            item = self.load(name[:-5])
            if item is not None and (state is None or item.state == state):
                out.append(item)
        out.sort(key=lambda i: (i.raised_at, i.id))
        return out


# ── the door (§4.2) ────────────────────────────────────────────────────

MAX_ACTION = 90
#: Kinds whose raises for one goal fold into a single open item (§4.4).
#: do / answer / approve are separate actions and never fold.
FOLDING = ("review", "acknowledge")
#: Roles that may never raise to the user (§4.3): they hand the line upward.
NO_RAISE_ROLES = ("mechanical", "verify")

#: First word -> kind. Anything not listed here but accepted as a verb is `do`.
_KIND_OF = {
    "approve": "approve", "authorize": "approve", "authorise": "approve",
    "allow": "approve", "grant": "approve",
    "answer": "answer", "reply": "answer", "decide": "answer",
    "choose": "answer", "confirm": "answer", "pick": "answer",
    "review": "review", "read": "review", "check": "review",
    "inspect": "review", "watch": "review", "look": "review",
    "acknowledge": "acknowledge", "note": "acknowledge",
}
_DO_VERBS = (
    "apply", "send", "call", "pay", "sign", "book", "fix", "restart",
    "install", "test", "decline", "open", "merge", "run", "update", "ask",
    "tell", "set", "enable", "renew", "cancel", "schedule", "try",
    "upgrade", "share", "delete", "remove", "retry", "submit", "finish",
    "write", "add", "create", "move", "rotate", "buy", "order", "register",
    "upload", "download", "log", "drop", "rebuild", "email", "post",
    "publish", "reset", "pause", "resume", "sort", "plan", "start", "stop",
)
VERBS = tuple(sorted(set(_KIND_OF) | set(_DO_VERBS)))
#: A last word like these says what happened, not what to do.
_REPORT_ENDS = ("finished", "completed", "complete", "done", "merged",
                "failed", "ready", "succeeded", "cancelled", "canceled")


@dataclass
class Resolver:
    """How the door checks ids (decision 0035: an id that fails to resolve
    refuses). `goal(slug)` returns "stream" / "project" or "" for a miss;
    `lane(run_id)` is True when that run exists."""
    goal: object = None
    lane: object = None


def default_resolver(task_store=None) -> Resolver:
    """Streams from the vault, projects from Work, lanes from the task store."""
    def goal(slug: str) -> str:
        from . import streams
        if any(s.slug == slug for s in streams.all()):
            return "stream"
        try:
            from . import work as work_mod
            w = work_mod.current()
            if w is not None and slug in w.project_slugs():
                return "project"
        except Exception:
            pass
        return ""

    def lane(run_id: str) -> bool:
        if task_store is None:
            return False
        if any(r.run_id == run_id for r in task_store.all()):
            return True
        return task_store.find_closed(run_id) is not None

    return Resolver(goal=goal, lane=lane)


@dataclass
class Result:
    ok: bool
    item: Item | None = None
    reason: str = ""
    folded: bool = False


def _refuse(reason: str) -> Result:
    return Result(False, None, reason)


def kind_of(action: str) -> str:
    return _KIND_OF.get(_first_word(action), "do")


def _first_word(text: str) -> str:
    words = re.findall(r"[a-z']+", text.lower())
    return words[0] if words else ""


def check_shape(action: str) -> str:
    """"" when `action` reads as an action; otherwise the plain reason."""
    text = " ".join((action or "").split())
    if not text:
        return "an item needs an action sentence"
    if len(text) > MAX_ACTION:
        return f"action is {len(text)} characters; the limit is {MAX_ACTION}"
    words = re.findall(r"[A-Za-z']+", text)
    if words and words[-1].lower() in _REPORT_ENDS:
        return (f"{text!r} reports what happened ('{words[-1].lower()}'); "
                "write the action the user must take")
    first = _first_word(text)
    if first not in VERBS:
        return (f"{text!r} does not start with an action verb "
                f"(got {first!r}); write it as 'Review …', 'Approve …'")
    return ""


def _headline(kind: str, goal_id: str, n: int) -> str:
    return f"{kind.capitalize()} {goal_id}: {n} results"


def raise_item(store: AttentionStore, *, action: str, why: str = "",
               ref: str = "", goal: str = "", source_kind: str = "",
               source_id: str = "", role: str = "", due_at: float = 0.0,
               not_before: float = 0.0, done_when: str = "manual",
               facts: dict | None = None, headline_manual: bool = False,
               resolver: Resolver | None = None) -> Result:
    """The only constructor of a durable item. Refuses with a plain reason
    on the first failed check; nothing falls back to a wider default."""
    # 1. action shape
    action = " ".join((action or "").split())
    reason = check_shape(action)
    if reason:
        return _refuse(reason)
    kind = kind_of(action)
    # 2. who may raise
    if source_kind not in SOURCE_KINDS:
        return _refuse(f"unknown source kind {source_kind!r}")
    if source_kind == "lane" and role in NO_RAISE_ROLES:
        return _refuse(f"a {role} lane cannot raise to the user; its line goes "
                       "to its parent or the conversation")
    # 3. ids resolve
    res = resolver or Resolver()
    goal_kind = ""
    if goal:
        got = res.goal(goal) if res.goal else ""
        if got not in ("stream", "project"):
            return _refuse(f"goal {goal!r} is not a known stream or project")
        goal_kind = got
    if source_kind in ("lane", "trigger", "work") and not source_id:
        return _refuse(f"a {source_kind} source needs its id")
    if source_kind == "lane" and not (res.lane and res.lane(source_id)):
        return _refuse(f"source lane {source_id!r} does not exist")
    now = time.time()
    part = {"source_id": source_id, "action": action, "why": why,
            "ref": ref, "at": now}
    # 4. fold or create
    if goal and kind in FOLDING:
        for it in store.list(state="open"):
            if (it.kind == kind and it.goal_kind == goal_kind
                    and it.goal_id == goal):
                it.parts.append(part)
                if not it.facts.get("headline_manual"):
                    it.action = _headline(kind, goal, len(it.parts))
                store.save(it)
                return Result(True, it, folded=True)
    item = new_item(action=action, kind=kind, why=why, ref=ref,
                    goal_kind=goal_kind, goal_id=goal,
                    source_kind=source_kind, source_id=source_id,
                    parts=[part], done_when=done_when, due_at=due_at,
                    not_before=not_before, raised_at=now,
                    facts=dict(facts or {}))
    if headline_manual:
        item.facts["headline_manual"] = True
    store.save(item)
    return Result(True, item)


def merge(store: AttentionStore, item_id: str, into_id: str,
          note: str = "") -> Result:
    """Fold one open item into another by hand (`attention merge`). The
    source keeps its file, marked superseded, so nothing vanishes."""
    if item_id == into_id:
        return _refuse("cannot merge an item into itself")
    src, dst = store.load(item_id), store.load(into_id)
    if src is None or dst is None:
        return _refuse(f"no such item: {item_id if src is None else into_id}")
    if src.state != "open" or dst.state != "open":
        return _refuse("both items must be open")
    dst.parts.extend(src.parts)
    if dst.kind in FOLDING and dst.goal_id and not dst.facts.get("headline_manual"):
        dst.action = _headline(dst.kind, dst.goal_id, len(dst.parts))
    store.save(dst)
    close_item(store, src, "superseded", "conversation",
               note or f"merged into {into_id}")
    return Result(True, dst, folded=True)


def ranked(items: list[Item], now: float | None = None) -> list[Item]:
    """What the user sees: open items that are not snoozed, in priority order."""
    from . import policy
    now = time.time() if now is None else now
    live = [i for i in items if i.state == "open" and i.not_before <= now]
    return sorted(live, key=lambda i: policy.attention_priority(
        kind=i.kind, irreversible=bool(i.facts.get("irreversible")),
        blocking=int(i.facts.get("blocking") or 0),
        unmerged_work=bool(i.facts.get("unmerged_work")),
        due_at=i.due_at, raised_at=i.raised_at, now=now))


# ── lanes raise from an ACTION line (§4.3, task 2.2) ───────────────────

@dataclass
class LaneOutcome:
    """What a finishing lane's ACTION line came to. `handed` is the line the
    conversation should hear as context because the lane may not raise (or
    wrote something that is not an action); it never reaches the panel."""
    raised: Item | None = None
    handed: str = ""
    reason: str = ""


def lane_may_raise(*, slot: str = "", mandate: str = "",
                   origin: str = "") -> str:
    """"" when a lane in this role may raise to the user; otherwise why not.
    Mechanical and tests roles, and any lane another lane spawned, hand
    their line upward instead (§4.3)."""
    if slot in NO_RAISE_ROLES or mandate == "tests":
        return f"a {slot or mandate} lane cannot raise to the user"
    if (origin or "").startswith("lane:"):
        return "a lane spawned by another lane cannot raise to the user"
    return ""


def goal_for(rec, work=None) -> str:
    """The goal a lane's item belongs to (§4.4): its stream when that was
    named with `--stream`, else the project its task line lives in, else
    none. A stream assigned by default is ignored on purpose: that field is
    wrong today (§2.3), and a wrong goal folds unrelated work together."""
    if getattr(rec, "stream_source", "") == "explicit" and getattr(rec, "stream", ""):
        return rec.stream
    line = getattr(rec, "task_line_id", "")
    if line and work is not None:
        try:
            return work.project_of_line(line) or ""
        except Exception:
            return ""
    return ""


def finish_context(goal: str, outcome: LaneOutcome | None) -> str:
    """What the conversation is told, beside a lane's finish news, so it can
    apply the must / must-not-raise rule (§4.3.1) without guessing: the goal
    the lane worked under (so a raise folds into the open item), and what
    became of any ACTION line. Empty when there is nothing to add."""
    bits = []
    if goal:
        bits.append(f"Goal: {goal}.")
    if outcome is not None and outcome.raised is not None:
        bits.append(f"It already raised this for the user: {outcome.raised.action}.")
    elif outcome is not None and outcome.handed:
        bits.append(f"Its ACTION line was not raised ({outcome.reason}): "
                    f"{outcome.handed}.")
    return (" " + " ".join(bits)) if bits else ""


def from_lane(store: AttentionStore, *, handover: str, run_id: str,
              slot: str = "", mandate: str = "", origin: str = "",
              goal: str = "", resolver: Resolver | None = None) -> LaneOutcome:
    """A finished lane's handover -> at most one raise through the door.
    No ACTION line, no item: finishing, failing and being reaped create
    nothing by themselves (R2)."""
    from . import summarize
    line = summarize.action_line(handover)
    if not line:
        return LaneOutcome()
    why_not = lane_may_raise(slot=slot, mandate=mandate, origin=origin)
    if why_not:
        return LaneOutcome(handed=line, reason=why_not)
    r = raise_item(store, action=line, source_kind="lane", source_id=run_id,
                   goal=goal, role=slot, resolver=resolver)
    if not r.ok:
        return LaneOutcome(handed=line, reason=r.reason)
    return LaneOutcome(raised=r.item)


#: A goal's review item waits for its lanes to stop, up to this long (D3).
HOLD_S = 4 * 3600.0


def held_back(items: list[Item], running_goals, now: float | None = None
              ) -> list[Item]:
    """Drop review items whose goal still has lanes running, for up to
    `HOLD_S` from the item's first raise, so the user gets one item when the work
    settles and not a growing one mid-flight (§4.4). Blocking kinds
    (approve, answer) and goalless items are never held."""
    now = time.time() if now is None else now
    running = set(running_goals or ())
    return [i for i in items
            if not (i.kind == "review" and i.goal_id and i.goal_id in running
                    and now - i.raised_at < HOLD_S)]


def visible(items: list[Item], *, running_goals=(), now: float | None = None
            ) -> list[Item]:
    """What the user sees, ranked: open, not snoozed, not held back."""
    now = time.time() if now is None else now
    return ranked(held_back(items, running_goals, now), now)


def rows(items: list[Item]) -> list[dict]:
    """The published shape of each item (the `items` field of the attention
    slice). Stored and adapted items look the same to the browser."""
    return [_view(i) for i in items]


#: How long an item closed without the user stays listed, so they can audit it (D6).
CLOSED_FOR_YOU_S = 24 * 3600.0
#: Who closes an item on the user's behalf. The user's own close (`user`) is not listed.
_FOR_HIM = ("conversation", "auto", "janitor")


def closed_for_you(items: list[Item], now: float | None = None) -> list[dict]:
    """Items Ginu closed for the user in the last 24 hours, newest first: done,
    dropped, expired or superseded, by the conversation, the sweep or the
    janitor. What the user closed themselves is not listed. Each row says what was
    closed, by whom and the note that says how it was known."""
    now = time.time() if now is None else now
    out = [i for i in items
           if i.state != "open" and i.closed_by in _FOR_HIM
           and now - i.closed_at < CLOSED_FOR_YOU_S]
    out.sort(key=lambda i: (-i.closed_at, i.id))
    return [{"id": i.id, "action": i.action, "state": i.state,
             "closed_by": i.closed_by, "closed_note": i.closed_note,
             "closed_at": i.closed_at} for i in out]


# ── the janitor's safety net (§4.3, R11) ───────────────────────────────

#: How long a terminal lane's unmerged branch may sit unnoticed before the
#: janitor raises it.
STRANDED_GRACE_S = 24 * 3600.0


def _stranded_headline(n: int, goal: str) -> str:
    base = f"Decide: merge or drop {n} unmerged branch{'' if n == 1 else 'es'}"
    text = f"{base} for {goal}" if goal else base
    return text if len(text) <= MAX_ACTION else text[: MAX_ACTION - 1] + "…"


def raise_stranded(store: AttentionStore, recs, *, goal_of, live_states,
                   resolver: Resolver | None = None,
                   now: float | None = None,
                   grace_s: float = STRANDED_GRACE_S) -> list[Item]:
    """The one case the janitor may raise: terminal lanes whose branch is
    proven unmerged (`rec.delivery == "unmerged"`, the verdict nightwatch
    already trusts), older than the grace window, with no successor, no
    live sibling on the same goal and no open item already covering them.
    One item per goal; later strays on a goal that already has the
    janitor's item are folded into it as parts. Returns the items touched.

    A goal that no longer resolves falls back to "no goal" rather than
    dropping the lane: this is a safety net, and a stranded branch that
    nobody can see is the failure it exists for."""
    now = time.time() if now is None else now
    recs = list(recs)
    res = resolver or Resolver()
    open_items = store.list(state="open")
    covered = {p.get("source_id") for it in open_items for p in it.parts}

    def live_in(goal: str) -> bool:
        return any(r.status in live_states and goal_of(r) == goal
                   for r in recs)

    def has_successor(r) -> bool:
        goal = goal_of(r)
        for o in recs:
            if o is r or o.spawned_at <= r.spawned_at:
                continue
            if not (o.label == r.label or (goal and goal_of(o) == goal)):
                continue
            if o.status in live_states or o.delivery == "merged":
                return True
        return False

    groups: dict[str, list] = {}
    for r in recs:
        if (r.delivery != "unmerged" or getattr(r, "kind", "") == "ide"
                or getattr(r, "closed_at", 0) or not r.run_id
                or r.run_id in covered):
            continue
        ended = r.terminal_at or r.done_at or r.updated_at or 0.0
        if not ended or now - ended < grace_s:
            continue
        if has_successor(r):
            continue
        goal = goal_of(r)
        if goal and not (res.goal and res.goal(goal)):
            goal = ""
        if live_in(goal) if goal else False:
            continue
        groups.setdefault(goal, []).append(r)

    touched: list[Item] = []
    for goal, lanes in groups.items():
        parts = [{"source_id": r.run_id,
                  "action": f"Decide on {r.label}'s unmerged branch",
                  "why": (r.delivery_note or "")[:200],
                  "ref": r.label, "at": now} for r in lanes]
        existing = next((i for i in open_items
                         if i.source_kind == "janitor" and i.goal_id == goal),
                        None)
        if existing is not None:
            existing.parts.extend(parts)
            existing.action = _stranded_headline(len(existing.parts), goal)
            store.save(existing)
            touched.append(existing)
            continue
        goal_kind = res.goal(goal) if goal and res.goal else ""
        item = new_item(
            action=_stranded_headline(len(parts), goal), kind="answer",
            why="finished work that never reached the integration branch",
            ref=lanes[0].label, goal_kind=goal_kind, goal_id=goal,
            source_kind="janitor", source_id="janitor", parts=parts,
            facts={"unmerged_work": True}, raised_at=now)
        store.save(item)
        touched.append(item)
    return touched


# ── closing (§4.5): condition checkers and the sweep ───────────────────

#: Acknowledgements are the only kind that expires (D7, R9).
ACK_EXPIRY_S = 7 * 24 * 3600.0


@dataclass
class Evidence:
    """Where the checkers look. Each callable is optional; a missing one
    means "cannot tell", and an item whose evidence cannot be read stays
    open. Nothing closes on a guess.

    lane(label)        -> object with .status / .delivery / .spawned_at, or None
    gate_pending(req)  -> True while that permission gate is still parked
    stream_state(slug) -> the stream's `state`, "" for unknown
    check_ok(key)      -> True when that Work / trigger check passes again
    """
    lane: object = None
    gate_pending: object = None
    stream_state: object = None
    check_ok: object = None


def effective_done_when(item: Item) -> str:
    """An acknowledge item with no stated condition closes when the user opens
    what it points to (§4.5 default); every other kind keeps what it says."""
    if item.kind == "acknowledge" and item.done_when in ("", "manual"):
        return "opened"
    return item.done_when or "manual"


def _lane(ev: Evidence, label: str):
    if not label or not callable(ev.lane):
        return None
    try:
        return ev.lane(label)
    except Exception:
        return None


def check_condition(item: Item, ev: Evidence, now: float) -> tuple[str, str]:
    """(new_state, observed) when the item's condition is evidently met,
    else ("", ""). `observed` is what was seen, for the close note."""
    cond = effective_done_when(item)
    head, _, arg = cond.partition(":")
    if head == "opened":
        # D5: opening closes an acknowledge, and nothing else. A review
        # that was opened is only marked seen.
        if item.kind == "acknowledge" and item.seen_at:
            return "done", "the user opened what it points to"
        return "", ""
    if head == "merged":
        r = _lane(ev, arg)
        if r is not None and getattr(r, "delivery", "") == "merged":
            return "done", f"{arg} delivery is merged"
        return "", ""
    if head == "answered":
        r = _lane(ev, arg)
        if r is not None and getattr(r, "status", "") != "blocked":
            return "done", f"{arg} is {r.status}, no longer blocked"
        return "", ""
    if head == "gate":
        if callable(ev.gate_pending):
            try:
                if not ev.gate_pending(arg):
                    return "done", f"gate {arg} resolved"
            except Exception:
                pass
        return "", ""
    if head == "task_done":
        r = _lane(ev, arg)
        if r is not None and getattr(r, "status", "") == "done":
            return "done", f"{arg} was ticked off"
        return "", ""
    if head == "stream_done":
        if callable(ev.stream_state):
            try:
                if ev.stream_state(arg) == "done":
                    return "done", f"stream {arg} is marked done"
            except Exception:
                pass
        return "", ""
    if head == "superseded":
        r = _lane(ev, arg)
        if (r is not None and getattr(r, "status", "") == "finished"
                and getattr(r, "spawned_at", 0.0) > item.raised_at):
            return "superseded", f"a later run of {arg} finished well"
        return "", ""
    if head == "check_ok":
        if callable(ev.check_ok):
            try:
                if ev.check_ok(arg):
                    return "done", f"check {arg} passes again"
            except Exception:
                pass
        return "", ""
    if head == "expires":
        try:
            when = float(arg)
        except ValueError:
            return "", ""
        if now >= when:
            return "expired", f"passed its expiry time ({arg})"
        return "", ""
    return "", ""   # manual, or a head this vori does not know


def _log_close(item: Item) -> None:
    """Every close, drop and expiry leaves a row saying who and why (R9)."""
    try:
        from . import tasklog
        tasklog.write({"ts": round(item.closed_at, 3), "label": item.id,
                       "to": "attention_item_" + item.state,
                       "by": item.closed_by, "reason": item.closed_note,
                       "source": item.source_kind})
    except Exception:
        pass


def close_item(store: AttentionStore, item: Item, state: str, by: str,
               note: str, now: float | None = None) -> None:
    item.state = state
    item.closed_at = time.time() if now is None else now
    item.closed_by, item.closed_note = by, note
    store.save(item)
    _log_close(item)


def _settle_stranded(store: AttentionStore, item: Item, ev: Evidence) -> bool:
    """The janitor's stranded-branch item has no `done_when` of its own, so
    it closes itself: drop each part whose lane has since been closed by the
    conversation or merged, refresh the headline, and report True when no
    parts remain. A lane that cannot be read keeps its part."""
    keep = []
    for p in item.parts:
        r = _lane(ev, p.get("ref", ""))
        if r is not None and (getattr(r, "closed_at", 0)
                              or getattr(r, "delivery", "") == "merged"):
            continue
        keep.append(p)
    if len(keep) != len(item.parts):
        item.parts = keep
        if keep:
            item.action = _stranded_headline(len(keep), item.goal_id)
            store.save(item)
    return not keep


def sweep(store: AttentionStore, ev: Evidence | None = None,
          now: float | None = None) -> list[Item]:
    """Close every open item whose condition is evidently met, and expire
    acknowledgements older than a week. Returns what it closed. Closes are
    `auto`, carry what was observed, and are never spoken."""
    ev = ev or Evidence()
    now = time.time() if now is None else now
    closed: list[Item] = []
    for item in store.list(state="open"):
        if item.facts.get("live"):
            continue
        if item.source_kind == "janitor" and _settle_stranded(store, item, ev):
            close_item(store, item, "done", "auto",
                       "every stranded branch was merged or closed", now)
            closed.append(item)
            continue
        state, seen = check_condition(item, ev, now)
        if (not state and item.kind == "acknowledge"
                and now - item.raised_at >= ACK_EXPIRY_S):
            state, seen = "expired", "an acknowledgement unopened for 7 days"
        if not state:
            continue
        close_item(store, item, state, "auto", seen, now)
        closed.append(item)
    return closed


def evidence_for(task_store, *, gate_pending=None, check_ok=None) -> Evidence:
    """The real evidence: lanes from the task store, streams from the vault."""
    def lane(label: str):
        try:
            return task_store.load(label)
        except Exception:
            return None

    def stream_state(slug: str) -> str:
        from . import streams
        for s in streams.all():
            if s.slug == slug:
                return s.state
        return ""

    return Evidence(lane=lane, gate_pending=gate_pending,
                    stream_state=stream_state, check_ok=check_ok)


# ── the verb surface (§4.2): `taskctl attention raise/items/…` ─────────

DONE_WHEN_HEADS = ("manual", "opened", "merged", "answered", "gate",
                   "task_done", "stream_done", "superseded", "check_ok",
                   "expires")
VERBS_NEW = ("raise", "items", "resolve", "drop", "snooze", "merge", "stats")


def _parse_time(text: str) -> float | None:
    from datetime import datetime
    try:
        return datetime.fromisoformat(text.strip()).timestamp()
    except (ValueError, AttributeError):
        return None


def _view(i: Item) -> dict:
    d = asdict(i)
    d["n_parts"] = len(i.parts)
    return d


def _close(store: AttentionStore, item_id: str, state: str, note: str,
           by: str) -> dict:
    note = " ".join((note or "").split())
    if not note:
        return {"ok": False, "error": f"attention {'resolve' if state == 'done' else 'drop'} "
                                      "wants a note saying how you know"}
    item = store.load(item_id)
    if item is None:
        return {"ok": False, "error": f"no attention item {item_id!r}"}
    if item.state != "open":
        return {"ok": False, "error": f"{item_id} is already {item.state}"}
    close_item(store, item, state, by, note)
    return {"ok": True, "status": f"{state}: {item_id}"}


# ── acts from the browser (§4.5, way 1: the user acts in the panel) ──────────

def _epoch(value) -> float:
    """Epoch seconds from a number, or an ISO string; 0.0 when neither."""
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return _parse_time(value) or 0.0
    return 0.0


def act(store: AttentionStore, name: str, params: dict | None,
        now: float | None = None) -> tuple[bool, str]:
    """One panel act on a stored item: resolve, drop, snooze, acknowledge.
    Returns the (ok, detail) pair the act server wants. Closes are `user`.
    A live gate (`perm:…`, `consent:…`) is not stored here and is refused:
    it is settled at its own gate, never by clicking the copy."""
    p = params or {}
    item_id = str(p.get("id") or "")
    if not is_id(item_id):
        return False, "that is not a stored attention item; settle it at its own gate"
    now = time.time() if now is None else now
    if name in ("resolve", "drop"):
        state = "done" if name == "resolve" else "dropped"
        default = ("marked done in the panel" if name == "resolve"
                   else "not needed, said in the panel")
        r = _close(store, item_id, state,
                   str(p.get("note") or "") or default, "user")
        return (True, r["status"]) if r["ok"] else (False, r["error"])
    item = store.load(item_id)
    if item is None:
        return False, f"no attention item {item_id!r}"
    if item.state != "open":
        return False, f"{item_id} is already {item.state}"
    if name == "snooze":
        until = _epoch(p.get("until"))
        if until <= now:
            return False, "snooze wants a time in the future"
        item.not_before = until
        store.save(item)
        return True, f"snoozed {item_id}"
    if name == "acknowledge":
        if item.kind != "acknowledge":
            return False, (f"{item_id} is a {item.kind} item, not an "
                           "acknowledgement; resolve it instead")
        close_item(store, item, "done", "user", "acknowledged in the panel", now)
        return True, f"acknowledged: {item_id}"
    return False, f"unknown attention act {name!r}"


def mark_seen_ref(store: AttentionStore, ref: str,
                  now: float | None = None) -> int:
    """The user opened what `ref` points to: stamp `seen_at` on every open item
    that points there. Returns how many. Closing on that is the sweep's job
    and only an acknowledge item closes (D5)."""
    if not ref:
        return 0
    now = time.time() if now is None else now
    n = 0
    for it in store.list(state="open"):
        if it.ref == ref and not it.seen_at:
            it.seen_at = now
            store.save(it)
            n += 1
    return n


# ── stats (R12): is the panel worth opening? ───────────────────────────

#: R12's two bars, over the window.
OWN_ACTION_MIN = 0.80
NOT_NEEDED_MAX = 0.20


def _own_action(state: str, by: str) -> bool:
    """Closed by the user's act, or by evidence of it: the user pressed something, the
    conversation recorded that they did it, or the evidence checker saw it."""
    return state in ("done", "superseded") or by == "user"


def _not_needed(state: str, by: str) -> bool:
    """Closed by Ginu as not needed: dropped or expired without the user."""
    return by != "user" and state in ("dropped", "expired")


def stats(rows: list[dict], *, now: float | None = None,
          days: float = 7.0) -> dict:
    """Close counts from the task log's `attention_item_*` rows inside the
    window, split by who closed (`closed_by`), by source and by final
    state, with R12's two ratios. `ok` is None when nothing closed yet:
    no data is not a pass."""
    now = time.time() if now is None else now
    cutoff = now - days * 86400.0
    by_closed_by: dict = {}
    by_source: dict = {}
    by_state: dict = {}
    own = not_needed = total = 0
    for r in rows:
        to = str(r.get("to", ""))
        if not to.startswith("attention_item_"):
            continue
        if float(r.get("ts") or 0) < cutoff:
            continue
        state, by = to[len("attention_item_"):], str(r.get("by") or "unknown")
        src = str(r.get("source") or "unknown")
        total += 1
        by_closed_by[by] = by_closed_by.get(by, 0) + 1
        by_source[src] = by_source.get(src, 0) + 1
        by_state[state] = by_state.get(state, 0) + 1
        own += _own_action(state, by)
        not_needed += _not_needed(state, by)
    own_share = own / total if total else 0.0
    nn_share = not_needed / total if total else 0.0
    return {"window_days": days, "closed": total,
            "by_closed_by": by_closed_by, "by_source": by_source,
            "by_state": by_state,
            "own_action_share": round(own_share, 3),
            "not_needed_share": round(nn_share, 3),
            "ok": (own_share >= OWN_ACTION_MIN and nn_share < NOT_NEEDED_MAX)
            if total else None}


def handle(req: dict, store: AttentionStore,
           resolver: Resolver | None = None, now: float | None = None) -> dict:
    """Serve one `attention` request that targets the new items. The old
    list / close / count verbs never come here."""
    action = req.get("action", "")
    if action == "raise":
        done_when = (req.get("done_when") or "manual").strip()
        if done_when.split(":", 1)[0] not in DONE_WHEN_HEADS:
            return {"ok": False, "error": f"unknown done-when {done_when!r}; "
                    f"one of {', '.join(DONE_WHEN_HEADS)}"}
        due_at = 0.0
        if req.get("due"):
            due_at = _parse_time(req["due"]) or 0.0
            if not due_at:
                return {"ok": False,
                        "error": f"--due wants an ISO time, got {req['due']!r}"}
        # A reminder the user asked for (D4): only one with a time enters, and it
        # stays hidden until that time arrives (R10). `ranked` reads the
        # clock on every call, so it appears with no restart.
        now = time.time() if now is None else now
        r = raise_item(store, action=req.get("text", ""),
                       why=req.get("why", ""), ref=req.get("ref", ""),
                       goal=req.get("goal", ""),
                       source_kind="reminder" if due_at else "conversation",
                       due_at=due_at,
                       not_before=due_at if due_at > now else 0.0,
                       done_when=done_when, resolver=resolver)
        if not r.ok:
            return {"ok": False, "error": r.reason}
        return {"ok": True, "id": r.item.id, "kind": r.item.kind,
                "folded": r.folded, "action": r.item.action}
    if action == "items":
        return {"ok": True,
                "items": [_view(i) for i in ranked(store.list())]}
    if action == "stats":
        from . import tasklog
        return {"ok": True, **stats(tasklog.read(), now=now)}
    if action == "resolve":
        return _close(store, req.get("id", ""), "done", req.get("note", ""),
                      "conversation")
    if action == "drop":
        return _close(store, req.get("id", ""), "dropped", req.get("note", ""),
                      "conversation")
    if action == "snooze":
        item = store.load(req.get("id", ""))
        when = _parse_time(req.get("until", ""))
        if item is None:
            return {"ok": False, "error": f"no attention item {req.get('id')!r}"}
        if item.state != "open":
            return {"ok": False, "error": f"{item.id} is already {item.state}"}
        if not when:
            return {"ok": False, "error": "attention snooze wants an ISO time"}
        item.not_before = when
        store.save(item)
        return {"ok": True, "status": f"snoozed {item.id}"}
    if action == "merge":
        r = merge(store, req.get("id", ""), req.get("into", ""))
        return ({"ok": True, "id": r.item.id, "parts": len(r.item.parts)}
                if r.ok else {"ok": False, "error": r.reason})
    return {"ok": False, "error": "unknown attention action"}
