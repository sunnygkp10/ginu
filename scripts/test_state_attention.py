"""state/9 — the attention writer, post the shell brief: the
outbound SPEECH queue is deliberately NOT published (holding a line for
the right moment is the mechanism working; surfacing it defeated it).
The slice carries the standing question, the armed consent, and pacing —
`queue` ships empty until a genuine informational source exists.

    python scripts/test_state_attention.py
"""

from __future__ import annotations

import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import outbound, policy  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import runtime  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class Stub:
    def __init__(self, writer, q, pacing):
        self._state_attention = writer
        self._outbound = q
        self._pacing = pacing
        self._await_candidate = False
        self._await_heard = False
        self._pending_consent = None
        self._state_attention_sync = (
            lambda: VoiceSession._state_attention_sync(self))
        self._attention_items_view = (
            lambda queue, consent: VoiceSession._attention_items_view(
                self, queue, consent))
        self._attention_closed_view = (
            lambda: VoiceSession._attention_closed_view(self))


def main() -> int:
    print("\n\033[1mthe attention writer (state/9)\033[0m\n")
    runtime.reset()
    rt = runtime.get()
    writer = rt.claim("attention")
    q = outbound.OutboundQueue()
    pacing = outbound.Pacing()
    s = Stub(writer, q, pacing)
    sync = lambda: VoiceSession._state_attention_sync(s)  # noqa: E731
    q.on_change = sync
    pacing.on_change = sync

    # the canonical items from the survey
    q.push("the 'auth-refactor' task needs permission to force-push to main",
           source=outbound.TASK, priority=policy.GRAVE, tag="auth-refactor",
           ref="permission", ttl=0.0, via_model=True)
    q.push("the 'tickets' task is blocked and needs an answer",
           source=outbound.TASK, priority=32, tag="tickets", ref="blocked",
           ttl=0.0, via_model=True)
    q.push("the 'echo' task finished", source=outbound.TASK, priority=12,
           tag="echo", via_model=True)
    data, _ = rt.snapshot("attention")
    check(data["queue"] == [],
          "three pushes, ZERO slice entries — the speech queue is not attention")

    # queue churn still syncs the slice without ever leaking held lines
    q.take()
    q.drop_ref("tickets", "blocked")
    data, _ = rt.snapshot("attention")
    check(data["queue"] == [], "take/drop churn keeps the queue unpublished")

    # await + consent
    VoiceSession._arm_await(s, True)
    data, _ = rt.snapshot("attention")
    check(data["awaiting_answer"] is True, "arming a question shows in the slice")
    s._pending_consent = ("auth-refactor", "force-push to main")
    sync()
    data, _ = rt.snapshot("attention")
    check(data["pending_consent"]["label"] == "auth-refactor",
          "an armed consent token is visible (as a fact, not a credential)")

    # pacing adapts and stands down
    pacing.spent()
    pacing.spent()
    data, _ = rt.snapshot("attention")
    check(data["pacing"]["unanswered"] == 2 and data["pacing"]["muted"],
          "two unanswered nudges read as muted in the slice")
    pacing.user_spoke()
    data, _ = rt.snapshot("attention")
    check(data["pacing"]["unanswered"] == 0 and not data["pacing"]["muted"],
          "…and speaking resets it")
    pacing.stand_down()
    data, _ = rt.snapshot("attention")
    check(data["pacing"]["muted"] and data["pacing"]["silent_until"] > time.time(),
          "stand_down lands as a wall-clock cooldown")

    # ── the ranked `items` field (attention redesign §4.7, task 2.7) ──
    import tempfile
    from types import SimpleNamespace as NS

    from vori import attention, tasks as taskmod

    data, _ = rt.snapshot("attention")
    check(isinstance(data.get("items"), list),
          "the slice carries an `items` list")

    astore = attention.AttentionStore(
        root=tempfile.mkdtemp() + "/attention")
    now = time.time()
    astore.save(attention.new_item(
        action="Acknowledge the digest", kind="acknowledge", raised_at=now - 5,
        source_kind="conversation"))
    astore.save(attention.new_item(
        action="Review the engine research", kind="review", raised_at=now - 4,
        source_kind="conversation"))
    astore.save(attention.new_item(
        action="Book the piano tuner", kind="do", raised_at=now - 3,
        source_kind="reminder", not_before=now + 3600))
    s._pool = NS(attention_store=lambda: astore,
                 store=NS(all=lambda: []))
    s._pending_consent = None
    perms = rt.claim("permissions", by="permissions")
    perms.update(lambda d: d.update(pending=[{
        "agent": "recwire", "action_class": "shell", "obj": "push to main",
        "irreversible": True, "asked_at": now - 2}]),
        kind="permission_asked", payload={})
    sync()
    data, _ = rt.snapshot("attention")
    got = [r["action"] for r in data["items"]]
    check(got == ["Approve push to main", "Review the engine research",
                  "Acknowledge the digest"],
          f"items are ranked, include the live ask, and hide the future "
          f"reminder: {got}")
    check(all({"id", "goal_id", "source_id"} <= set(r) for r in data["items"]),
          "every row carries id, goal_id and source_id")

    # ── closed for you (§4.4, D6) ──
    data, _ = rt.snapshot("attention")
    check(data.get("closed_for_you") == [],
          "nothing closed yet: the closed-for-you list is empty")
    done = astore.load([i for i in astore.list() if i.action.startswith("Review")][0].id)
    attention.close_item(astore, done, "done", "auto", "branch merged",
                         now=time.time() - 60)
    drop = astore.load([i for i in astore.list() if i.action.startswith("Acknowledge")][0].id)
    attention.close_item(astore, drop, "dropped", "user", "not needed",
                         now=time.time() - 30)
    sync()
    data, _ = rt.snapshot("attention")
    got = [(r["action"], r["closed_by"], r["closed_note"]) for r in data["closed_for_you"]]
    check(got == [("Review the engine research", "auto", "branch merged")],
          f"the slice lists what was closed for the user, not what they closed: {got}")

    old = attention.new_item(action="Review the old thing", kind="review",
                             raised_at=now - 200000, source_kind="conversation")
    astore.save(old)
    attention.close_item(astore, old, "done", "conversation", "the user said so",
                         now=time.time() - 25 * 3600)
    exp = attention.new_item(action="Acknowledge the stale digest", kind="acknowledge",
                             raised_at=now - 700000, source_kind="conversation")
    astore.save(exp)
    attention.close_item(astore, exp, "expired", "auto", "past its 7 days",
                         now=time.time() - 3600)
    sync()
    data, _ = rt.snapshot("attention")
    got = [r["action"] for r in data["closed_for_you"]]
    check(got == ["Review the engine research", "Acknowledge the stale digest"],
          f"newest first, an expiry counts, and a close older than 24h is gone: {got}")

    CFG.STATE_STORE = False
    runtime.reset()
    n = 12
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
