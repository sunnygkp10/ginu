"""state-sync T7/T9 — the Mac's outbound sender: window, classes, budget.

A unit test with a fake clock and two lists for channels. The thing under
test is an ordering and a rate, and both are decided synchronously inside
`PeerSender`; putting a real peer connection underneath would only add
ICE to the list of reasons a failure could be anything.

    python scripts/test_remote_sender.py
"""

from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori.remote.sender import PeerSender  # noqa: E402

FAILS: list[str] = []
#: Every check that ran — the denominator, counted rather than hand-kept
#: (the hand-kept one had already drifted by one).
RAN: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    RAN.append(what)
    if not ok:
        FAILS.append(what)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class Harness:
    """A sender with both channels, a fake clock and a timer queue that
    only runs when the test says so."""

    def __init__(self, **kw) -> None:
        self.bulk: list[dict] = []
        self.ctl: list[dict] = []
        self.timers: list[tuple[float, object]] = []
        self.clock = Clock()
        self.sender = PeerSender(
            send_bulk=self._bulk, send_ctl=kw.pop("ctl", None) and self._ctl,
            schedule=self._schedule, clock=self.clock, **kw)

    def _bulk(self, frame: dict) -> bool:
        self.bulk.append(frame)
        return True

    def _ctl(self, frame: dict) -> bool:
        self.ctl.append(frame)
        return True

    def _schedule(self, delay: float, fn) -> None:
        self.timers.append((self.clock.t + delay, fn))

    def timers_for_tick(self) -> list:
        return [t for t in self.timers if getattr(t[1], "__name__", "") == "_live_tick"]

    def tick(self, dt: float) -> None:
        self.clock.advance(dt)
        due = [t for t in self.timers if t[0] <= self.clock.t]
        self.timers = [t for t in self.timers if t[0] > self.clock.t]
        for _, fn in due:
            fn()


def _sz(item: dict) -> int:
    frame = item.get("frame")
    return len(json.dumps(frame)) if frame is not None else 0


def _patch(slice_name: str, frm: int, version: int, payload: str = "x") -> dict:
    return {"type": "patch", "slice": slice_name, "from": frm,
            "version": version, "set": {"agents": {"t1": {"body": payload}}}}


def main() -> int:
    print("\n\033[1mthe Mac sender (state-sync T7/T9)\033[0m\n")

    # 1. A pong never waits behind bulk, however much bulk there is.
    h = Harness()
    big = "y" * 40_000
    for i in range(10):
        h.sender.submit({"type": "patch", "slice": "agents", "version": i,
                         "data": {"agents": {"t": big}}})
    h.sender.submit({"type": "pong", "t": 1})
    kinds = [f["type"] for f in h.bulk]
    check(kinds.count("patch") <= 2 and "pong" in kinds,
          f"the window let {kinds.count('patch')} bulk frames out, not ten")
    check(kinds.index("pong") < len(kinds) - 1 or kinds.count("patch") == 1,
          "the pong went out ahead of the bulk still queued behind it")
    check(h.sender.inflight > 0 and h.sender.report()["queued"] >= 8,
          f"the rest is queued, not dropped ({h.sender.report()['queued']})")

    # 2. …and the queue drains once the window opens.
    h.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    # One frame per drain interval, which is what the INTERIM ack rule
    # buys until T8's `rx` report replaces the timer with a measurement.
    check(len([f for f in h.bulk if f["type"] == "patch"]) == 2
          and h.sender.report()["queued"] == 8,
          "one more frame goes out each time the interim window opens")

    # 3. Ten diffs for one slice while the window is full collapse into
    #    ONE ask, resolved against the relay's ring at dequeue time.
    asked: list[tuple[str, int]] = []

    def resolve(name: str, have: int) -> list[dict]:
        asked.append((name, have))
        return [_patch(name, have, 99, "resolved")]

    h2 = Harness(resolve=resolve)
    h2.sender.submit({"type": "patch", "slice": "conversation", "version": 1,
                      "data": {"lines": ["y" * 60_000]}})   # fills the window
    for v in range(10):
        h2.sender.submit(_patch("agents", v, v + 1))
    check(h2.sender.report()["collapsed"] == 9,
          f"nine of ten queued diffs collapsed "
          f"({h2.sender.report()['collapsed']})")
    h2.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    check(asked == [("agents", 0)],
          f"one ask, naming the version the client actually holds ({asked})")
    resolved = [f for f in h2.bulk if f.get("slice") == "agents"]
    check(len(resolved) == 1 and resolved[0]["version"] == 99,
          "and one frame goes out, current rather than historical")

    # 4. Nothing is lost when the mark is the only thing queued.
    h3 = Harness(resolve=resolve)
    asked.clear()
    h3.sender.submit(_patch("agents", 5, 6))
    check([f.get("version") for f in h3.bulk] == [6] and not asked,
          "an uncontested diff goes straight out, unresolved")

    # 5. A level stream is last-write-wins, never a queue of stale meters
    #    — and (F3) it rides its own lane, so a shut window does not hold
    #    it: the first goes at once, then only the latest, one interval on.
    h4 = Harness()
    h4.sender.submit({"type": "patch", "slice": "agents", "version": 1,
                      "data": {"agents": {"t": "y" * 60_000}}})   # fill the window
    for i in range(5):
        h4.sender.submit({"type": "stream", "kind": "level",
                          "payload": {"in": i}})
    h4.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    levels = [f["payload"]["in"] for f in h4.bulk if f.get("kind") == "level"]
    check(levels == [0, 4], f"only the first and the latest level frame left ({levels})")

    # 6. The control channel, when the phone opened one: a pong rides it,
    #    an ack does NOT — losing an ack is an act that never reports.
    h5 = Harness(ctl=True)
    h5.sender.submit({"type": "pong", "t": 2})
    h5.sender.submit({"type": "ack", "act": "say", "ok": True, "why": ""})
    check([f["type"] for f in h5.ctl] == ["pong"],
          "the pong goes out on the unreliable channel")
    check([f["type"] for f in h5.bulk] == ["ack"],
          "the ack stays on the ordered, reliable one")

    # 7. The relay-path budget (T9): a backlog drains at the configured
    #    rate and not faster.
    h6 = Harness()
    h6.sender.set_link("relay")
    frame = {"type": "patch", "slice": "agents", "version": 1,
             "data": {"agents": {"t": "z" * 8_000}}}
    size = len(json.dumps(frame))
    for i in range(12):
        h6.sender.submit(dict(frame, version=i))
    first = len(h6.bulk)
    # one second of tokens at the configured rate, with the window kept
    # open so the only limit under test is the bucket
    for _ in range(10):
        h6.sender.ack(h6.sender._sent)
        h6.tick(0.1)
    drained = (len(h6.bulk) - first) * size
    budget = CFG.REMOTE_BULK_KBPS_RELAY * 1024
    check(0.5 * budget <= drained <= 2.0 * budget,
          f"a relay-path backlog drains at ~{drained / 1024:.0f} KB/s against "
          f"a {CFG.REMOTE_BULK_KBPS_RELAY:g} KB/s budget")

    # 8. …and a direct pair is not rate-limited at all.
    h7 = Harness()
    h7.sender.set_link("direct")
    for i in range(12):
        h7.sender.submit(dict(frame, version=i))
        h7.sender.ack(h7.sender._sent)
    check(len(h7.bulk) == 12,
          f"a direct pair drains the whole backlog at once ({len(h7.bulk)})")

    # 9. Adaptive: concealment above the threshold halves the budget within
    #    one sample after three, and quiet audio grows it back.
    h8 = Harness()
    h8.sender.set_link("relay")
    start = h8.sender.report()["kbps"]
    for _ in range(3):
        h8.sender.note_conceal(0.2)
    halved = h8.sender.report()["kbps"]
    check(halved <= start / 2 + 0.01,
          f"three bad samples halve the budget ({start} → {halved} KB/s)")
    for _ in range(3):
        h8.sender.note_conceal(0.0)
    h8.clock.advance(CFG.REMOTE_CONCEAL_RECOVER_S + 1)
    h8.sender.note_conceal(0.0)
    check(h8.sender.report()["kbps"] > halved,
          f"and ten quiet seconds grow it back ({h8.sender.report()['kbps']})")
    check(h8.sender.report()["kbps"] <= start,
          "never above the configured cap")

    # 10-12. The Mac-side stuck-bulk detector (state-sync T13, optional).
    # THE CONDITION HAS THREE CLAUSES AND ALL THREE MATTER: (a) inflight
    # has not shrunk in REMOTE_BULK_STUCK_S, (b) bulk is actually queued,
    # (c) ctl pings are still arriving. `buffered=lambda: 999_999` pins
    # the interim T7 ack-fallback off — a real stuck channel never
    # reports bufferedAmount==0, and without pinning it, `_try_drain`
    # would fake an ack every REMOTE_BULK_DRAIN_S and the backlog would
    # never actually build a stuck `inflight`.
    stuck_frame = {"type": "patch", "slice": "agents", "version": 0,
                   "data": {"agents": {"t": "s" * 60_000}}}

    def pump_until(h: Harness, fired: list, budget_s: float) -> float:
        elapsed = 0.0
        step = CFG.REMOTE_BULK_DRAIN_S + 0.1
        while elapsed < budget_s and not fired:
            h.tick(step)
            elapsed += step
        return elapsed

    # 10. All three hold: inflight stuck, bulk queued, ctl alive → fires,
    #     within the row's own 10-12 s budget.
    reopened10: list = []
    h9 = Harness(buffered=lambda: 999_999, ctl_alive=lambda: True,
                 reopen=lambda: reopened10.append(True))
    h9.sender.submit(dict(stuck_frame, version=0))
    h9.sender.submit(dict(stuck_frame, version=1))   # stays queued, blocked by the window
    elapsed10 = pump_until(h9, reopened10, CFG.REMOTE_BULK_STUCK_S + 3.0)
    check(reopened10 == [True] and CFG.REMOTE_BULK_STUCK_S <= elapsed10 <= CFG.REMOTE_BULK_STUCK_S + 3.0,
          f"stuck inflight + queued bulk + live ctl pings → the Mac closes and "
          f"re-creates the bulk channel within {elapsed10:.1f}s "
          f"(want {CFG.REMOTE_BULK_STUCK_S:g}-{CFG.REMOTE_BULK_STUCK_S + 2:g}s)")
    check(h9.sender.stats["bulk_stuck"] == 1, "…and it counted as one bulk_stuck event")

    # 11. A QUIET peer must never be torn down — isolated from clause (a):
    #     one small item drains immediately (nothing stays queued) and is
    #     never acked, so `inflight` sits > 0 for the rest of the test
    #     exactly as it would in the stuck case. Only clause (b), an EMPTY
    #     queue, tells the two apart. Asserted explicitly, not by the
    #     absence of a log line.
    reopened11: list = []
    h10 = Harness(buffered=lambda: 999_999, ctl_alive=lambda: True,
                  reopen=lambda: reopened11.append(True))
    h10.sender.submit({"type": "patch", "slice": "session", "version": 1,
                       "data": {"session": {"x": 1}}})
    check(h10.sender.report()["queued"] == 0 and h10.sender.inflight > 0,
          f"the small item drained at once and sits unacked, nothing queued "
          f"(queued={h10.sender.report()['queued']} inflight={h10.sender.inflight})")
    elapsed11 = 0.0
    step = CFG.REMOTE_BULK_DRAIN_S + 0.1
    while elapsed11 < CFG.REMOTE_BULK_STUCK_S + 3.0:
        h10.clock.advance(step)
        h10.sender.pump()          # the stand-in for "time passes and something checks"
        elapsed11 += step
    check(reopened11 == [],
          f"unacked inflight with an EMPTY queue is quiet, not stuck — "
          f"never torn down after {elapsed11:.1f}s (reopened={reopened11!r})")

    # 12. ctl pings have ALSO stopped: a real drop, not a stuck stream.
    #     T12 (the audio-consulted revert) owns this, not this detector.
    reopened12: list = []
    h11 = Harness(buffered=lambda: 999_999, ctl_alive=lambda: False,
                  reopen=lambda: reopened12.append(True))
    h11.sender.submit(dict(stuck_frame, version=0))
    h11.sender.submit(dict(stuck_frame, version=1))
    pump_until(h11, reopened12, CFG.REMOTE_BULK_STUCK_S + 3.0)
    check(reopened12 == [],
          f"stuck inflight + queued bulk but NO ctl pings is a real drop, "
          f"left to the idle timeout (reopened={reopened12!r})")

    # 13-14. B1 (remote audio starvation analysis): bulk emission is PACED,
    # not handed to the channel as one unpaced burst. §1.5 of the analysis
    # traced a 48 KB `part` going out as a single `channel.send()` — ~41
    # SCTP chunks with nothing between them — because `_pump`'s emission
    # loop had no ceiling on how much of an admitted item it sent at once.
    # These two assert the BEHAVIOUR the fix buys, not the config flag: a
    # test that only checked `_Bucket.allows()` would pass against a
    # `_pump` that still dumped every resolved frame in one tight loop.
    def resolve_many(sizes: list[int]):
        def _resolve(name: str, have: int) -> list[dict]:
            return [{"type": "patch", "slice": name, "from": have,
                     "version": have + 1, "set": {"agents": {"t": "z" * n}}}
                    for n in sizes]
        return _resolve

    def _instalments(h: Harness, ticks: int, want: int) -> tuple[dict, int]:
        """Every `send_bulk` call for the `agents` slice — the resolved
        mark under test — grouped by the simulated clock time it went out
        at, so frames the SAME `_pump()` call admitted collapse into one
        group and frames a later timer fire admitted land in another.
        `by_tick` is exactly what "one admitted emission" means: everything
        that left the Mac at one instant. The `conversation`-slice window
        filler (`_collapse_into_mark`) is excluded — it exists to force the
        collapse, not to be measured. Returns `(by_tick, frame_count)`."""
        calls: list[tuple[float, int]] = []
        original = h.sender._send_bulk

        def _record(frame: dict) -> bool:
            if frame.get("slice") == "agents":
                calls.append((h.clock.t, len(json.dumps(frame))))
            return original(frame)

        h.sender._send_bulk = _record
        for _ in range(ticks):
            h.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
            if len(calls) >= want:
                break
        by_tick: dict[float, int] = {}
        for t, size in calls:
            by_tick[t] = by_tick.get(t, 0) + size
        return by_tick, len(calls)

    def _collapse_into_mark(h: Harness) -> None:
        """Force the slice's queued diff into a MARK, the same way a burst
        of changes to one slice does in production (test 3, above) — a
        filler fills the window so the first `agents` patch stalls
        un-resolved, and a second patch for the same slice collapses onto
        it. Only once it is a mark does `resolve` (here, `resolve_many`)
        ever run."""
        window_filler = {"type": "patch", "slice": "conversation",
                         "version": 1,
                         "data": {"lines": ["y" * (CFG.REMOTE_BULK_WINDOW_BYTES
                                                    + 4000)]}}
        h.sender.submit(window_filler)
        h.sender.submit(_patch("agents", 0, 1))
        h.sender.submit(_patch("agents", 0, 1))

    # 13. Forty small, diff-sized frames (~380 B each, ~15 KB total) behind
    # one collapsed mark, on a direct pair (unlimited bucket) so only the
    # burst ceiling — not the token bucket — paces them.
    small_sizes = [300] * 40
    h12 = Harness(resolve=resolve_many(small_sizes))
    h12.sender.set_link("direct")
    _collapse_into_mark(h12)
    by_tick12, sent12 = _instalments(h12, 60, len(small_sizes))
    worst12 = max(by_tick12.values()) if by_tick12 else 0
    check(sent12 == len(small_sizes),
          f"all {len(small_sizes)} small frames eventually left ({sent12})")
    check(worst12 <= CFG.REMOTE_BULK_BURST_BYTES,
          f"no single admitted emission exceeds the "
          f"{CFG.REMOTE_BULK_BURST_BYTES}-byte burst ceiling "
          f"(worst {worst12} bytes in one tick)")
    check(len(by_tick12) > 1,
          f"a ~15 KB backlog of small frames left as {len(by_tick12)} "
          f"paced instalment(s), not one unpaced wall")

    # 14. Six PART_MAX-sized parts — what a ~48 KB full-slice resolve
    # produces post-fix (state/parts.py) — on a relay pair, the exact
    # shape of the traced bug: one item resolving to several near-ceiling
    # frames. None may leave bundled with another in the same tick.
    from vori.state.parts import PART_MAX  # noqa: E402
    n_parts = 6
    part_sizes = [PART_MAX - 200] * n_parts   # room for the frame envelope
    h13 = Harness(resolve=resolve_many(part_sizes))
    h13.sender.set_link("relay")
    _collapse_into_mark(h13)
    by_tick13, sent13 = _instalments(h13, 200, n_parts)
    worst13 = max(by_tick13.values()) if by_tick13 else 0
    check(sent13 == n_parts,
          f"all {n_parts} PART_MAX-sized parts eventually left ({sent13})")
    check(worst13 < 2 * PART_MAX,
          f"no admitted emission ever bundled two PART_MAX-sized parts "
          f"together (worst {worst13} bytes; PART_MAX={PART_MAX})")
    check(len(by_tick13) >= n_parts - 1,
          f"a {n_parts * (PART_MAX - 200) // 1024} KB backlog left as "
          f"{len(by_tick13)} paced instalment(s) over separate timer "
          f"fires, not one unpaced wall (sizes={sorted(by_tick13.values())})")

    # 15. Size discipline (L1):
    #     control is decided by type AND size. An ack over CTL_MAX is
    #     reclassified as bulk — windowed like anything else, still
    #     unsplit (that is L3's job) — so it can no longer wall the
    #     channel the way the 24th's 1.88 MB acks did. A small ack stays
    #     control and never waits behind a queued bulk item.
    def _sized_ack(id_: str, total: int) -> dict:
        frame = {"type": "ack", "act": "x", "ok": True, "id": id_, "why": ""}
        frame["why"] = "w" * max(0, total - len(json.dumps(frame)))
        return frame

    big_ack = _sized_ack("big", 3 * 1024)      # a 3 KB ack
    small_ack = _sized_ack("small", 300)       # a 300 B ack
    check(len(json.dumps(big_ack)) > CFG.CTL_MAX, "the 3 KB ack really is over CTL_MAX")
    check(len(json.dumps(small_ack)) <= CFG.CTL_MAX, "the 300 B ack really is under CTL_MAX")

    h14 = Harness()
    filler = {"type": "patch", "slice": "session", "version": 1,
              "data": {"session": {"t": "w" * (CFG.REMOTE_BULK_WINDOW_BYTES + 4000)}}}
    h14.sender.submit(filler)                          # sent at once, fills the window
    h14.sender.submit(_patch("agents", 0, 1, "queued"))  # window full: stays queued, unsent

    h14.sender.submit(big_ack)
    h14.sender.submit(small_ack)

    acks_out = [f["id"] for f in h14.bulk if f.get("type") == "ack"]
    check(acks_out == ["small"],
          f"the 300 B ack left at once; the 3 KB one did not ({acks_out})")
    check(len(h14.sender._bulk) == 2 and h14.sender._bulk[1]["frame"]["id"] == "big",
          "the 3 KB ack sits in the bulk queue behind the patch already queued there")

    h14.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)   # window opens: the queued patch drains
    h14.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)   # …then the 3 KB ack, in its turn
    acks_out = [f["id"] for f in h14.bulk if f.get("type") == "ack"]
    check(acks_out == ["small", "big"],
          f"the 3 KB ack eventually drains, after the patch queued ahead of it ({acks_out})")

    # 16-20. The view/tier mechanism (build L4, design §12): a declared
    # `view` re-tiers the sender's queue — `vori/remote/priority.py` is
    # the table, `PeerSender._select_bulk_item` is the scheduler. All five
    # use the same window-shutting trick as 13-14 (a big `session` patch
    # drains at once and keeps the window shut) so what is under test is
    # SELECTION ORDER, never the window or the bucket.
    def _resolve_echo(name: str, have: int) -> list[dict]:
        return [{"type": "patch", "slice": name, "from": have,
                 "version": have + 1, "set": {}}]

    def _shut_window(h: Harness) -> None:
        h.sender.submit({"type": "patch", "slice": "session", "version": 1,
                         "data": {"session": {
                             "t": "w" * (CFG.REMOTE_BULK_WINDOW_BYTES + 4000)}}})

    def _order(h: Harness, names: set) -> list[str]:
        return [f["slice"] for f in h.bulk
                if f.get("type") == "patch" and f.get("slice") in names]

    # 16. The declared view's own slice beats an undeclared (background,
    # tier 3) one queued ahead of it.
    h15 = Harness(resolve=_resolve_echo)
    _shut_window(h15)
    h15.sender.submit(_patch("projects", 0, 1))    # stays background
    h15.sender.submit(_patch("agents", 0, 1))      # about to become the view
    h15.sender.set_view("agents", None, True)
    h15.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    order16 = _order(h15, {"agents", "projects"})
    check(order16 == ["agents", "projects"],
          f"the declared view's slice left first ({order16})")

    # 17. A tier-1 slice (small and screen-independent, design §4) beats
    # the declared view's own tier-2 slice. `attention`, not `session` or
    # `conversation`: those two ride the live lane (F1, tests 41-47) and
    # never wait on bulk selection at all.
    h16 = Harness(resolve=_resolve_echo)
    _shut_window(h16)
    h16.sender.submit(_patch("agents", 0, 1))       # the declared view
    h16.sender.submit(_patch("attention", 0, 1))  # tier 1, always
    h16.sender.set_view("agents", None, True)
    h16.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    order17 = _order(h16, {"agents", "attention"})
    check(order17 == ["attention", "agents"],
          f"tier 1 left ahead of the declared view ({order17})")

    # 17b. The four phone hub surfaces (mobile-nav-redesign v2 §3.1, B1):
    # each declared view's own slices are tier 2 and everything else the
    # hub does not draw stays tier 3; `attention` has no tier-2 slices of
    # its own (its slices are tier 1). Red without the SURFACE_SLICES rows.
    from vori.remote import priority as _prio
    for surf, mine in (("live", ("agents", "shells")),
                       ("library", ("projects", "memory_meta")),
                       ("profile", ("settings", "account", "avatar",
                                    "machine", "updates")),
                       ("attention", ())):
        v = {"surface": surf, "entity": None, "visible": True}
        got = {n: _prio.tier_for(n, v)
               for n in ("agents", "shells", "projects", "memory_meta",
                         "settings", "account", "avatar", "machine",
                         "updates", "extensions", "attention")}
        want = {n: (1 if n == "attention" else 2 if n in mine else 3)
                for n in got}
        check(got == want, f"{surf}: slices tiered {got}, wanted {want}")
    check(_prio.tier_for("shells", {"surface": "live"}) == 2
          and _prio.tier_for("shells", {"surface": "agents"}) == 3,
          "shells is tier 2 on /live only")
    h17b = Harness(resolve=_resolve_echo)
    _shut_window(h17b)
    h17b.sender.submit(_patch("projects", 0, 1))
    h17b.sender.submit(_patch("shells", 0, 1))
    h17b.sender.set_view("live", None, True)
    h17b.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    order17b = _order(h17b, {"projects", "shells"})
    check(order17b == ["shells", "projects"],
          f"/live: its shells slice left ahead of a background one ({order17b})")

    # 18. Urgent control frames never wait on the bulk queue at all
    # (already true since L1) — asserted here against a tier-1 ITEM that
    # is being held by a shut window, to show urgent sits above every
    # bulk tier, not just above tier 3.
    h17 = Harness(resolve=_resolve_echo)
    _shut_window(h17)
    h17.sender.submit(_patch("attention", 0, 1))   # tier 1, held by the window
    h17.sender.submit({"type": "permission_ask", "urgent": True, "id": "p1"})
    urgent_out = [f.get("id") for f in h17.bulk if f.get("type") == "permission_ask"]
    check(urgent_out == ["p1"]
          and not any(f.get("slice") == "attention" for f in h17.bulk),
          "the urgent frame left immediately, ahead of the still-queued tier-1 item")

    # 19. A background (tier-3) slice is idle-gated (§5.3: resolved only
    # when tiers 1-2 are idle) until REMOTE_TIER3_STARVE_S has passed, at
    # which point it is PROMOTED — into tier 2 (F3), never ahead of tier 1.
    # Tier 1 is kept non-empty by one `attention` mark whose resolver
    # returns enough PART-sized frames that it is still draining, one
    # paced instalment per tick (test 13's pattern), well past the 20 s
    # mark: the 20 s-old background slice must wait for ALL of it.
    n_conv_frames = 20
    conv_frame_bytes = 2200   # over half REMOTE_BULK_BURST_BYTES: one per instalment

    def _resolve_congested(name: str, have: int) -> list[dict]:
        if name == "attention":
            pad = "z" * conv_frame_bytes
            return [{"type": "patch", "slice": name, "from": have + i,
                     "version": have + i + 1, "set": {"t": pad}}
                    for i in range(n_conv_frames)]
        return _resolve_echo(name, have)

    h18 = Harness(resolve=_resolve_congested)
    h18.sender.set_link("direct")   # unlimited bucket: only burst paces it
    _shut_window(h18)
    h18.sender.submit(_patch("attention", 0, 1))
    # A second update before the first resolves COLLAPSES it into a mark
    # (test 3's pattern) — only a mark calls `_resolve` (`_frames_for`),
    # which is what makes it congest tier 1 for many instalments instead
    # of leaving as the one raw frame just submitted.
    h18.sender.submit(_patch("attention", 0, 1))
    h18.sender.submit(_patch("projects", 0, 1))

    step = CFG.REMOTE_BULK_DRAIN_S + 0.1
    elapsed = 0.0
    while elapsed < CFG.REMOTE_TIER3_STARVE_S - step:
        h18.tick(step)
        elapsed += step
    check(not any(f.get("slice") == "projects" for f in h18.bulk),
          f"the background slice is still blocked just under the "
          f"{CFG.REMOTE_TIER3_STARVE_S:g}s guard, behind continuous tier-1 "
          f"traffic ({elapsed:.1f}s elapsed)")

    while elapsed < 3 * CFG.REMOTE_TIER3_STARVE_S:
        h18.tick(step)
        elapsed += step
        if any(f.get("slice") == "projects" for f in h18.bulk):
            break
    order19 = [f.get("slice") for f in h18.bulk
               if f.get("slice") in ("attention", "projects")]
    first_bg = order19.index("projects") if "projects" in order19 else -1
    check(first_bg == n_conv_frames and "attention" not in order19[first_bg:],
          f"a {CFG.REMOTE_TIER3_STARVE_S:g}s-old tier-3 mark never precedes a "
          f"tier-1 diff: it left only after all {n_conv_frames} attention "
          f"frames ({elapsed:.1f}s, background first at #{first_bg})")

    # 19b. …and promoted INTO tier 2: it goes ahead of tier-2 traffic queued
    # after it. Tier 2 is kept busy by reply parts offered faster than a
    # relay bucket drains them, so before the guard the background slice
    # never finds tiers 1-2 idle.
    h18b = Harness(resolve=_resolve_echo)
    h18b.sender.set_link("relay")
    seq19b = [0]

    def _reply_part() -> None:
        seq19b[0] += 1
        h18b.sender.submit({"type": "result", "id": "r", "part": seq19b[0],
                            "data": {"rows": "r" * (CFG.REMOTE_BULK_BURST_BYTES + 200)}})

    _reply_part()
    _reply_part()
    h18b.sender.submit(_patch("projects", 0, 1))
    queued_at19b = h18b.clock.t
    elapsed = 0.0
    early19b = False
    out19b: list = []
    while elapsed < CFG.REMOTE_TIER3_STARVE_S + 5:
        h18b.sender.ack(h18b.sender._sent)
        _reply_part()
        _reply_part()
        h18b.tick(0.2)
        elapsed += 0.2
        out19b = [f.get("slice") or f.get("part") for f in h18b.bulk]
        if "projects" in out19b:
            early19b = h18b.clock.t - queued_at19b < CFG.REMOTE_TIER3_STARVE_S - 1e-6
            break
    idx19b = out19b.index("projects") if "projects" in out19b else -1
    parts_before = [p for p in out19b[:idx19b] if isinstance(p, int)]
    check(idx19b >= 0 and not early19b
          and len(parts_before) < seq19b[0] - 10,
          f"…and once {CFG.REMOTE_TIER3_STARVE_S:g}s has passed it is promoted "
          f"into tier 2, ahead of the reply parts queued after it "
          f"({elapsed:.1f}s, {len(parts_before)} of {seq19b[0]} parts before it)")

    # 20. `set_view` re-tiers by changing what future selections ANSWER —
    # it must never touch the queue itself: the mark's own object, and
    # its position among whatever else is queued, are exactly what they
    # were before the call.
    h19 = Harness(resolve=_resolve_echo)
    _shut_window(h19)
    h19.sender.submit(_patch("agents", 0, 1))
    mark_before = h19.sender._marks["agents"]
    bulk_before = list(h19.sender._bulk)
    h19.sender.set_view("settings", None, True)   # "agents" is not a settings slice
    check(h19.sender._marks["agents"] is mark_before,
          "set_view left the queued mark's own object alone")
    check(list(h19.sender._bulk) == bulk_before,
          "…and its position in the queue alone")

    # 21-24. `pull()` (lazy attach, design §9.2, build L6): the request
    # for a slice this connection has never held — `server.py`'s `view`
    # handler is the only real caller, once `Relay.unheld` says so.
    pulled: list[tuple] = []

    def _resolve_pull(name: str, have: int, entity: str | None = None) -> list[dict]:
        pulled.append((name, have, entity))
        return [{"type": "patch", "slice": name, "from": have,
                 "version": 1, "data": {"focus": entity}}]

    h20 = Harness(resolve=_resolve_pull)
    h20.sender.pull("projects", "proj0007")
    check(pulled == [("projects", -1, "proj0007")],
          f"pull() asks the resolver for the whole slice at have=-1, "
          f"with the entity ({pulled})")
    got20 = [f for f in h20.bulk if f.get("slice") == "projects"]
    check(bool(got20) and got20[0]["data"]["focus"] == "proj0007",
          "…and the resolved frame carries it out")

    # A pull for a slice already queued — in flight, or already resolved
    # and still draining — is a no-op: it must not reset the item's place
    # in line or ask the resolver again.
    h21 = Harness(resolve=_resolve_pull)
    _shut_window(h21)
    pulled.clear()
    h21.sender.pull("agents", "t1")
    existing = h21.sender._marks["agents"]
    h21.sender.pull("agents", "t9")
    check(h21.sender._marks["agents"] is existing and not pulled,
          "a second pull for a slice already queued is a no-op")

    # A pulled slice is tiered exactly like any other mark — the declared
    # view's own, it beats an undeclared background one queued ahead of
    # it (test 16's pattern, one leg swapped for a pull).
    h22 = Harness(resolve=_resolve_echo)
    _shut_window(h22)
    h22.sender.submit(_patch("projects", 0, 1))   # stays background
    h22.sender.set_view("agents", None, True)
    h22.sender.pull("agents")                      # the declared view
    h22.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    order22 = _order(h22, {"agents", "projects"})
    check(order22 == ["agents", "projects"],
          f"a pulled slice is tiered by the current view like any other "
          f"mark ({order22})")

    # 25-32. Budget rows (design §3.2/§3.4, build L8): `set_row` and
    # `note_rtp_loss` replace one constant relay ceiling with a
    # row-dependent one, and RTP loss becomes the loss loop's primary
    # input.
    def _grow(h: Harness, target_kbps: float) -> float:
        """Feed the loss loop clean RTP samples, one `RECOVER_S` step at a
        time (growth is 1.5x per step, so reaching a ceiling more than
        1.5x the floor away takes several), until the rate stops climbing.
        Returns the resulting kbps."""
        last = h.sender.report()["kbps"]
        for _ in range(20):
            h.sender.note_rtp_loss(0.0)
            h.clock.advance(CFG.REMOTE_CONCEAL_RECOVER_S + 1)
            h.sender.note_rtp_loss(0.0)
            now = h.sender.report()["kbps"]
            if now == last:
                break
            last = now
        return last

    # 25. R1/R2: a quiet, unmuted phone earns above R1's floor first —
    # otherwise test 26 could not tell "cut" apart from "never grew".
    h23 = Harness()
    h23.sender.set_link("relay")
    grown23 = _grow(h23, CFG.REMOTE_ROW_QUIET_KBPS)
    check(abs(grown23 - CFG.REMOTE_ROW_QUIET_KBPS) < 0.01,
          f"a quiet, unmuted phone earns up to R2's "
          f"{CFG.REMOTE_ROW_QUIET_KBPS:g} KB/s ceiling ({grown23})")

    # 26. Speech starting cuts the rate to R1's number on the SAME tick —
    # no `tick()`, no time passing at all — even from an already-earned
    # higher rate.
    h23.sender.set_row(speaking=True, speaker_muted=False, mic_muted=False)
    check(h23.sender.report()["kbps"] == CFG.REMOTE_BULK_KBPS_RELAY,
          f"speech starting cuts the rate to R1's "
          f"{CFG.REMOTE_BULK_KBPS_RELAY:g} KB/s immediately, not AIMD-slow "
          f"({h23.sender.report()['kbps']})")

    # 27. …and it climbs only on clean samples: returning to quiet does
    # not jump the rate back up by itself, and a fresh `RECOVER_S` of
    # clean samples AFTER the row changed is what earns it back — not
    # samples collected under the row that just ended.
    h23.sender.set_row(speaking=False, speaker_muted=False, mic_muted=False)
    check(h23.sender.report()["kbps"] == CFG.REMOTE_BULK_KBPS_RELAY,
          "returning to quiet does not jump the rate up by itself — "
          "growth stays earned, not automatic")
    grown23b = _grow(h23, CFG.REMOTE_ROW_QUIET_KBPS)
    check(abs(grown23b - CFG.REMOTE_ROW_QUIET_KBPS) < 0.01,
          f"…one full recovery window of clean samples after the row "
          f"changed earns it back to R2's ceiling ({grown23b})")

    # 28. R3 "listening only" (speaker on, mic muted) needs no row of its
    # own: "R1 while speaking, else R2" is exactly R1/R2's rule, keyed off
    # `speaking`/`speaker_muted` alone — `mic_muted` does not enter it.
    h24 = Harness()
    h24.sender.set_link("relay")
    h24.sender.set_row(speaking=True, speaker_muted=False, mic_muted=True)
    check(h24.sender.report()["kbps"] == CFG.REMOTE_BULK_KBPS_RELAY,
          f"R3 while speaking forces R1's rate regardless of the muted "
          f"mic ({h24.sender.report()['kbps']})")
    h24.sender.set_row(speaking=False, speaker_muted=False, mic_muted=True)
    grown24 = _grow(h24, CFG.REMOTE_ROW_QUIET_KBPS)
    check(abs(grown24 - CFG.REMOTE_ROW_QUIET_KBPS) < 0.01,
          f"…and R3 while quiet earns up to R2's ceiling, same as R2 "
          f"({grown24})")

    # 29. R4 "text, dictating" (speaker muted, mic open): its own 36 KB/s
    # ceiling, and `speaking` never forces it down — there is no outbound
    # speech to protect once the speaker itself is muted.
    h25 = Harness()
    h25.sender.set_link("relay")
    h25.sender.set_row(speaking=False, speaker_muted=True, mic_muted=False)
    grown25 = _grow(h25, CFG.REMOTE_ROW_QUIET_KBPS)
    check(abs(grown25 - CFG.REMOTE_ROW_QUIET_KBPS) < 0.01,
          f"R4 (text, dictating) earns up to its {CFG.REMOTE_ROW_QUIET_KBPS:g} "
          f"KB/s ceiling ({grown25})")
    h25.sender.set_row(speaking=True, speaker_muted=True, mic_muted=False)
    check(h25.sender.report()["kbps"] == grown25,
          "…and `speaking` alone never forces it down while the speaker "
          "is muted")

    # 30. R5 "text, silent" (both muted): the highest ceiling, since
    # nothing outbound and nothing inbound is being protected.
    h26 = Harness()
    h26.sender.set_link("relay")
    h26.sender.set_row(speaking=False, speaker_muted=True, mic_muted=True)
    grown26 = _grow(h26, CFG.REMOTE_ROW_SILENT_KBPS)
    check(abs(grown26 - CFG.REMOTE_ROW_SILENT_KBPS) < 0.01,
          f"R5 (text, silent) earns up to {CFG.REMOTE_ROW_SILENT_KBPS:g} "
          f"KB/s, higher than every other row's ceiling ({grown26})")

    # 31. A direct pair has no policer to live within — rows never touch
    # its (unlimited) rate.
    h27 = Harness()
    h27.sender.set_link("direct")
    h27.sender.set_row(speaking=True, speaker_muted=False, mic_muted=False)
    check(h27.sender.report()["kbps"] == 0,
          "a direct pair stays unlimited regardless of the row")

    # 32. Design §3.4: once the Mac's own RTP loss has reported a sample
    # for this peer, it is the loss loop's PRIMARY input — the phone's
    # own concealment report stops voting, rather than fighting it every
    # tick it happens to disagree.
    h28 = Harness()
    h28.sender.set_link("relay")
    grown28 = _grow(h28, CFG.REMOTE_ROW_QUIET_KBPS)
    check(grown28 > CFG.REMOTE_BULK_KBPS_RELAY,
          f"an RTP-loss sample grew the budget on its own ({grown28})")
    for _ in range(3):
        h28.sender.note_conceal(0.9)   # would halve it, if it were heard
    check(h28.sender.report()["kbps"] == grown28,
          "…and a bad concealment report afterwards changes nothing — "
          "RTP loss is the primary input once it has reported at all")

    # 33. `stream:tail` per-label cap (remote-state-transport design §4,
    # build L9): a tail is a window, not an archive — the newest
    # REMOTE_TAIL_CAP lines for a label survive the queue, the rest are
    # dropped (the `agents` patch already carries them). The window is
    # shut first (test 13's pattern) so nothing drains mid-flood — what is
    # under test is the CAP, not whether the link kept up.
    h29 = Harness()
    _shut_window(h29)
    for i in range(50):
        h29.sender.submit({"type": "stream", "kind": "tail",
                           "payload": {"label": "pi-t17", "line": f"l{i}"}})
    queued_tail = [it for it in h29.sender._bulk if it.get("tail_label") == "pi-t17"]
    check(len(queued_tail) == CFG.REMOTE_TAIL_CAP,
          f"50 tails for one label leave {len(queued_tail)} queued "
          f"(want {CFG.REMOTE_TAIL_CAP})")
    kept_lines = [it["frame"]["payload"]["line"] for it in queued_tail]
    check(kept_lines == [f"l{i}" for i in range(50 - CFG.REMOTE_TAIL_CAP, 50)],
          f"the newest {CFG.REMOTE_TAIL_CAP} survive in order, the oldest "
          f"ten dropped ({kept_lines[:3]}…)")

    # 34. `stream:line`/`stream:tool` are dropped on the remote path
    # (design §4, build L9): the client ignores both
    # (`connection.ts:802-803`) and the patch already carries what they
    # merely announce.
    h30 = Harness()
    h30.sender.submit({"type": "stream", "kind": "line", "payload": {"text": "hi"}})
    h30.sender.submit({"type": "stream", "kind": "tool", "payload": {"name": "bash"}})
    check(h30.sender.report()["queued"] == 0 and not h30.bulk,
          "stream:line and stream:tool are dropped, never queued or sent")

    # 35. `level`/`pairing` fall back to ordinary bulk, throttled to
    # REMOTE_STREAM_FALLBACK_S, when the phone never opened `vori-ctl`
    # (design §4, build L9): unthrottled 12 Hz would cost twelve resolves
    # a second on the one channel that also carries `conversation`.
    h31 = Harness()   # no ctl channel
    for i in range(20):
        h31.sender.submit({"type": "stream", "kind": "level", "payload": {"in": i}})
        h31.tick(0.01)                      # 20 updates over 200 ms
    levels_out = [f["payload"]["in"] for f in h31.bulk if f.get("kind") == "level"]
    check(levels_out == [0],
          f"only the first level update in 200 ms without ctl was admitted "
          f"({levels_out})")
    h31.tick(CFG.REMOTE_STREAM_FALLBACK_S + 0.05)
    h31.sender.submit({"type": "stream", "kind": "level", "payload": {"in": 99}})
    levels_out2 = [f["payload"]["in"] for f in h31.bulk if f.get("kind") == "level"]
    check(levels_out2 == [0, 19],
          f"…and after the interval the held latest value leaves on its own "
          f"timer, rather than a queue of stale ones ({levels_out2})")
    h31.tick(CFG.REMOTE_STREAM_FALLBACK_S + 0.05)
    levels_out2 = [f["payload"]["in"] for f in h31.bulk if f.get("kind") == "level"]
    check(levels_out2 == [0, 19, 99],
          f"…and the one submitted inside that interval follows one interval "
          f"later ({levels_out2})")

    # 36. With `vori-ctl` present the fallback interval does not apply, but
    # level is still a meter: capped at REMOTE_LEVEL_S, latest value kept.
    h32 = Harness(ctl=True)
    for i in range(20):
        h32.sender.submit({"type": "stream", "kind": "level", "payload": {"in": i}})
    levels_ctl = [f["payload"]["in"] for f in h32.ctl if f.get("kind") == "level"]
    check(levels_ctl == [0],
          f"ctl-path level updates are capped at REMOTE_LEVEL_S ({levels_ctl})")
    h32.tick(CFG.REMOTE_LEVEL_S + 0.05)
    h32.sender.submit({"type": "stream", "kind": "level", "payload": {"in": 99}})
    levels_ctl = [f["payload"]["in"] for f in h32.ctl if f.get("kind") == "level"]
    check(levels_ctl == [0, 19], f"…and the next interval carries the latest ({levels_ctl})")
    h32.tick(CFG.REMOTE_LEVEL_S + 0.05)
    levels_ctl = [f["payload"]["in"] for f in h32.ctl if f.get("kind") == "level"]
    check(levels_ctl == [0, 19, 99], f"…and the one after that, likewise ({levels_ctl})")

    # 37. Empty pairing frames are sent once, not forever; a real one passes.
    h33 = Harness(ctl=True)
    for _ in range(10):
        h33.sender.submit({"type": "stream", "kind": "pairing", "payload": {}})
    pairs = [f for f in h33.ctl if f.get("kind") == "pairing"]
    check(len(pairs) == 1, f"ten empty pairing frames go out once ({len(pairs)})")
    h33.sender.submit({"type": "stream", "kind": "pairing", "payload": {"url": "u"}})
    h33.sender.submit({"type": "stream", "kind": "pairing", "payload": {}})
    pairs = [f.get("payload") for f in h33.ctl if f.get("kind") == "pairing"]
    check(pairs == [{}, {"url": "u"}, {}],
          f"a real pairing and the clearing empty after it both go out ({pairs})")

    # 38. SCTP wedge: cwnd at one MTU, same chunks in flight, queue EMPTY and
    # no ctl pings (the logged stalls) -> reopen at WEDGE_S, drop after ESCALATE_S.
    state = [(1200, 1200, 3)]
    reopened_w: list = []
    dropped_w: list = []
    hw = Harness(buffered=lambda: 7163, ctl_alive=lambda: False,
                 reopen=lambda: reopened_w.append(True),
                 wedge=lambda: state[0], drop=lambda: dropped_w.append(True))
    t = 0.0
    while t < CFG.REMOTE_SCTP_WEDGE_S - 0.5:
        hw.clock.advance(0.5); t += 0.5
        hw.sender.pump()
    check(reopened_w == [], "wedge not yet declared before REMOTE_SCTP_WEDGE_S")
    while t < CFG.REMOTE_SCTP_WEDGE_S + 1.0 and not reopened_w:
        hw.clock.advance(0.5); t += 0.5
        hw.sender.pump()
    check(reopened_w == [True] and hw.sender.stats["sctp_wedged"] == 1,
          f"wedged association with an empty queue reopens at ~{t:g}s")
    check(dropped_w == [], "…without dropping straight away")
    while t < CFG.REMOTE_SCTP_WEDGE_S + CFG.REMOTE_SCTP_WEDGE_ESCALATE_S + 1.5 and not dropped_w:
        hw.clock.advance(0.5); t += 0.5
        hw.sender.pump()
    check(dropped_w == [True],
          f"a wedge the reopen could not clear is dropped by {t:g}s (before the 10-26s drop)")

    # 39. Busy but moving is not a wedge: flight/chunks change, or cwnd is wide.
    for label, seq in (("moving", lambda i: (1200, 1200 + i, 3)),
                       ("wide cwnd", lambda i: (60000, 1200, 3)),
                       ("nothing in flight", lambda i: (1200, 0, 0))):
        fired: list = []
        idx = [0]
        hm = Harness(wedge=lambda: seq(idx[0]), reopen=lambda: fired.append(1),
                     drop=lambda: fired.append(2))
        for _ in range(60):
            idx[0] += 1
            hm.clock.advance(0.5)
            hm.sender.pump()
        check(fired == [], f"{label} association is never declared wedged")

    # 40. A wedge that clears resets: no escalation afterwards.
    state2 = [(1200, 1200, 3)]
    f2: list = []
    h2w = Harness(wedge=lambda: state2[0], reopen=lambda: f2.append("r"),
                  drop=lambda: f2.append("d"))
    for _ in range(int(CFG.REMOTE_SCTP_WEDGE_S * 2) + 2):
        h2w.clock.advance(0.5); h2w.sender.pump()
        if f2:
            break
    state2[0] = (4000, 0, 0)
    for _ in range(20):
        h2w.clock.advance(0.5); h2w.sender.pump()
    check(f2 == ["r"], f"a recovered association is not dropped ({f2})")

    # 41-47. The live lane (phone UI lag, fix F1): `session`
    # and `conversation` diffs never queue behind bulk. The scene is the
    # one measured on the phone: a fresh connect's ~1 MB of `follows`
    # parts queued, the window shut by the first of them, a relay bucket.
    def _follows(h: Harness, total: int = 1024 * 1024) -> int:
        n_parts = total // (PART_MAX - 200)
        pad = "f" * (PART_MAX - 400)
        for i in range(n_parts):
            h.sender.submit({"type": "patch", "slice": "agents", "version": 7,
                             "part": i + 1, "parts": n_parts,
                             "data": {"agents": {f"t{i}": pad}}})
        return n_parts

    def _live_scene(slice_name: str) -> tuple[Harness, int]:
        h = Harness(resolve=_resolve_echo)
        # Shut the window first (a direct pair sends the filler at once),
        # then go relay: the bucket restarts empty, so both are closed.
        h.sender.submit({"type": "patch", "slice": "projects", "version": 1,
                         "data": {"t": "w" * (CFG.REMOTE_BULK_WINDOW_BYTES + 4000)}})
        h.sender.set_link("relay")
        n_parts = _follows(h)
        return h, n_parts

    # 41. A `session` diff (the mute echo) leaves on the same pump.
    h41, parts41 = _live_scene("session")
    queued41 = len(h41.sender._bulk)
    shut41 = h41.sender.inflight >= CFG.REMOTE_BULK_WINDOW_BYTES
    check(shut41 and queued41 >= parts41 - 2,
          f"setup: ~1 MB of follows parts queued ({queued41}) and the window "
          f"shut (inflight {h41.sender.inflight})")
    before41 = len(h41.bulk)
    h41.sender.submit({"type": "patch", "slice": "session", "from": 3,
                       "version": 4, "replace": {"mic_muted": True}})
    new41 = h41.bulk[before41:]
    check([f.get("slice") for f in new41] == ["session"],
          f"a session diff went out on the same pump, nothing else with it "
          f"({[f.get('slice') for f in new41]})")
    check(len(h41.sender._bulk) == queued41,
          "…and the follows parts are still queued, untouched")

    # 42. The same for `conversation` (partial words, the reply text).
    h42, _ = _live_scene("conversation")
    before42 = len(h42.bulk)
    h42.sender.submit({"type": "patch", "slice": "conversation", "from": 10,
                       "version": 11, "replace": {"partial": "hello th"}})
    check([f.get("slice") for f in h42.bulk[before42:]] == ["conversation"],
          "a conversation diff went out on the same pump, past the shut window")

    # 43. It did not wait on the bucket — but it was charged to it, as
    # debt, and its bytes count toward the window like any bulk-channel
    # byte the phone's `rx` will report.
    tokens43 = h41.sender._bucket._tokens
    check(tokens43 < 0,
          f"the live bytes left the relay bucket in debt ({tokens43:.0f} tokens)")
    check(h41.sender._bucket.wait_s(CFG.REMOTE_BULK_BURST_BYTES) > 0,
          "…so the next bulk instalment waits to pay it back")
    check(h41.sender.stats["live"] == 1,
          f"the live counter saw one frame ({h41.sender.stats['live']})")

    # 44. A live frame over PART_MAX falls back to bulk — to its HEAD,
    # windowed and paced — rather than walling the channel.
    h44, _ = _live_scene("session")
    before44 = len(h44.bulk)
    big44 = {"type": "patch", "slice": "session", "from": 3, "version": 4,
             "replace": {"blob": "b" * (PART_MAX + 500)}}
    h44.sender.submit(big44)
    check(not any(f.get("slice") == "session" for f in h44.bulk[before44:]),
          "an oversized session diff did NOT go out past the shut window")
    head44 = h44.sender._bulk[0] if h44.sender._bulk else {}
    check(head44.get("slice") == "session" and head44.get("resolved") == [big44]
          and h44.sender.stats["live_to_bulk"] == 1 and not h44.sender._live,
          "…it went to the head of bulk instead")
    for _ in range(40):
        h44.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
        if any(f.get("slice") == "session" for f in h44.bulk):
            break
    out44 = [f.get("slice") for f in h44.bulk[before44:]]
    check(out44[:1] == ["session"],
          f"…and leaves ahead of the follows once the window opens ({out44[:3]})")

    # 45. Order before speed: a live diff never overtakes an earlier frame
    # for its own slice still in bulk — here the oversized one from 44's
    # shape — nor a hello too big for control class.
    h45, _ = _live_scene("session")
    h45.sender.submit(dict(big44))
    h45.sender.submit({"type": "patch", "slice": "session", "from": 4,
                       "version": 5, "replace": {"mic_muted": False}})
    sess45 = [f["version"] for f in h45.bulk if f.get("slice") == "session"]
    check(sess45 == [] and len(h45.sender._live) == 1,
          f"a diff behind an oversized one for the same slice waits ({sess45})")
    for _ in range(40):
        h45.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
        sess45 = [f["version"] for f in h45.bulk if f.get("slice") == "session"]
        if len(sess45) == 2:
            break
    check(sess45 == [4, 5],
          f"…and follows it out the moment it has gone, in order ({sess45})")

    h45b = Harness(resolve=_resolve_echo)
    h45b.sender.set_link("relay")
    h45b.sender.submit({"type": "patch", "slice": "agents", "version": 1,
                        "data": {"agents": {"t": "w" * (PART_MAX - 400)}}})
    hello = {"type": "hello", "state": {"x": "h" * (CFG.CTL_MAX + 100)}}
    h45b.sender.submit(hello)          # over CTL_MAX: bulk, behind the window
    h45b.sender.submit({"type": "patch", "slice": "session", "from": 1,
                        "version": 2, "replace": {"paused": True}})
    check(not any(f.get("slice") == "session" for f in h45b.bulk),
          "a session diff waits for a hello still queued in bulk")
    for _ in range(40):
        h45b.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
        if any(f.get("slice") == "session" for f in h45b.bulk):
            break
    kinds45 = [f.get("type") if f.get("type") == "hello" else f.get("slice")
               for f in h45b.bulk]
    check("session" in kinds45 and "hello" in kinds45
          and kinds45.index("hello") < kinds45.index("session"),
          f"…and leaves right after it ({kinds45})")

    # 46. Live outranks a PROMOTED background slice mid-drain (C3) —
    # test 19's scene: tier 1 kept busy by a congested `attention` mark
    # until `projects` starves into promotion and starts draining.
    def _resolve_heavy(name: str, have: int) -> list[dict]:
        if name in ("attention", "projects"):
            return [{"type": "patch", "slice": name, "from": have + i,
                     "version": have + i + 1, "set": {"t": "p" * 2200}}
                    for i in range(40)]
        return _resolve_echo(name, have)

    h46 = Harness(resolve=_resolve_heavy)
    h46.sender.set_link("direct")
    _shut_window(h46)
    h46.sender.submit(_patch("attention", 0, 1))
    h46.sender.submit(_patch("attention", 0, 1))     # collapse: a mark
    h46.sender.submit(_patch("projects", 0, 1))
    h46.sender.submit(_patch("projects", 0, 1))      # a mark: drains in instalments
    for _ in range(40):
        h46.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
        if any(f.get("slice") == "projects" for f in h46.bulk):
            break
    item46 = h46.sender._marks.get("projects") or {}
    promoted46 = bool(item46.get("promoted")) and bool(item46.get("resolved"))
    before46 = len(h46.bulk)
    h46.sender.submit({"type": "patch", "slice": "conversation", "from": 0,
                       "version": 1, "replace": {"partial": "go"}})
    out46 = [f.get("slice") for f in h46.bulk[before46:]]
    check(promoted46 and out46[:1] == ["conversation"],
          f"a conversation diff leaves first, at once, past a promoted tier-3 "
          f"slice still draining (promoted={promoted46}, {out46})")

    # 47. Live items collapse per slice exactly like marks: two diffs held
    # behind the same blocker become ONE resolve.
    asked47: list = []

    def _resolve47(name: str, have: int) -> list[dict]:
        asked47.append((name, have))
        return _resolve_echo(name, have)

    h47 = Harness(resolve=_resolve47)
    for i in range(CFG.REMOTE_BULK_WINDOW_BYTES // (PART_MAX - 400) + 1):
        h47.sender.submit({"type": "patch", "slice": "agents", "version": 1,
                           "data": {"agents": {f"t{i}": "w" * (PART_MAX - 400)}}})
    h47.sender.submit(dict(hello))
    for v in range(5):
        h47.sender.submit({"type": "patch", "slice": "conversation",
                           "from": v, "version": v + 1, "replace": {"p": v}})
    for _ in range(40):
        h47.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
        if asked47:
            break
    conv47 = [f for f in h47.bulk if f.get("slice") == "conversation"]
    check(asked47 == [("conversation", 0)] and len(conv47) == 1
          and h47.sender.stats["collapsed"] == 4,
          f"five held conversation diffs collapsed into one resolve "
          f"({asked47}, {len(conv47)} frame(s))")

    # 48. F2: the window is an ack clock, not a second limiter. With the
    #     phone's `rx` arriving only once a second (the worst case the
    #     on-receipt report is a backstop for) a relay backlog still drains
    #     at the bucket's rate: window / rx interval must not be below it.
    h48 = Harness()
    h48.sender.set_link("relay")
    frame48 = {"type": "patch", "slice": "agents", "version": 1,
               "data": {"agents": {"t": "z" * 6_000}}}
    size48 = len(json.dumps(frame48))
    for i in range(400):
        h48.sender.submit(dict(frame48, version=i))
    first48 = len(h48.bulk)
    for step in range(100):
        if step % 10 == 0:
            h48.sender.ack(h48.sender._sent)    # a fake instant transport
        h48.tick(0.1)
    drained48 = (len(h48.bulk) - first48) * size48 / 10.0
    budget48 = CFG.REMOTE_BULK_KBPS_RELAY * 1024
    check(0.85 * budget48 <= drained48 <= 1.3 * budget48,
          f"bulk drains at the bucket ({drained48 / 1024:.1f} KB/s vs "
          f"{budget48 / 1024:.0f}), not at window/rx-interval "
          f"({CFG.REMOTE_BULK_WINDOW_BYTES // 1024} KB per 1 s)")
    check(CFG.REMOTE_BULK_WINDOW_BYTES >= 32 * 1024 and PART_MAX <= 8 * 1024
          and CFG.REMOTE_BULK_BURST_BYTES == 4 * 1024,
          "window 32 KB; PART_MAX and the burst untouched")

    # 49-53. F3: tiering by what an item IS, not a tier-1 default. The
    # scene is test 41's: ~1 MB of `agents` follows parts queued behind a
    # shut window on a relay pair.

    # 49. A `follows` part never precedes a later `session` diff — even
    # when the hello's follows also carried `session` itself in parts,
    # which the live diff must not overtake. Those session parts are tier
    # 1 by their slice now; before F3 they were tier 1 by default at the
    # back of the FIFO, behind every agents part.
    h49, _ = _live_scene("session")
    h49.sender.submit({"type": "patch", "slice": "session", "version": 3,
                       "part": 1, "parts": 1, "data": {"mic_muted": False}})
    mark49 = len(h49.bulk)
    h49.sender.submit({"type": "patch", "slice": "session", "from": 3,
                       "version": 4, "replace": {"mic_muted": True}})
    for _ in range(40):
        if any(f.get("version") == 4 for f in h49.bulk[mark49:]):
            break
        h49.sender.ack(h49.sender._sent)
        h49.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    out49 = [f.get("slice") for f in h49.bulk[mark49:]
             if f.get("slice") in ("agents", "session")]
    check(out49[:1] == ["session"] and "session" in out49,
          f"no follows part left before the later session diff ({out49[:4]})")

    # 50. The same for a tier-1 slice that rides bulk (`attention`): the
    # diff submitted after a megabyte of follows parts leaves first.
    h50, _ = _live_scene("attention")
    mark50 = len(h50.bulk)
    h50.sender.submit(_patch("attention", 0, 1))
    for _ in range(40):
        if any(f.get("slice") == "attention" for f in h50.bulk[mark50:]):
            break
        h50.sender.ack(h50.sender._sent)
        h50.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    out50 = [f.get("slice") for f in h50.bulk[mark50:]
             if f.get("slice") in ("agents", "attention")]
    check(out50[:1] == ["attention"],
          f"no follows part left before the later attention diff ({out50[:4]})")

    # 51. Reply parts are tier 2: ahead of background follows queued
    # before them, behind a tier-1 diff queued after them.
    h51, _ = _live_scene("result")
    mark51 = len(h51.bulk)
    h51.sender.submit({"type": "result", "id": "q", "part": 1, "parts": 1,
                       "data": {"rows": "r" * 3000}})
    h51.sender.submit(_patch("attention", 0, 1))
    for _ in range(40):
        if any(f.get("type") == "result" for f in h51.bulk[mark51:]):
            break
        h51.sender.ack(h51.sender._sent)
        h51.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    out51 = [f.get("type") if f.get("type") == "result" else f.get("slice")
             for f in h51.bulk[mark51:]]
    check(out51[:2] == ["attention", "result"],
          f"a reply part is tier 2: after tier 1, before background ({out51[:4]})")

    # 52. A promoted item never precedes a live-lane frame — including one
    # held in the live lane behind an earlier frame for its own slice in
    # bulk. `projects` is promoted and draining; an oversized `session`
    # diff falls back to bulk (tier 1) and a small one waits behind it.
    h52 = Harness(resolve=_resolve_heavy)
    h52.sender.set_link("direct")
    _shut_window(h52)
    for _ in range(2):
        h52.sender.submit(_patch("attention", 0, 1))   # tier 1, busy ~24 s
    for _ in range(2):
        h52.sender.submit(_patch("projects", 0, 1))    # a mark, 40 instalments
    for _ in range(80):
        h52.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
        if any(f.get("slice") == "projects" for f in h52.bulk):
            break
    item52 = h52.sender._marks.get("projects") or {}
    promoted52 = bool(item52.get("promoted")) and bool(item52.get("resolved"))
    mark52 = len(h52.bulk)
    h52.sender.submit({"type": "patch", "slice": "session", "from": 3,
                       "version": 4, "replace": {"blob": "b" * (PART_MAX + 500)}})
    h52.sender.submit({"type": "patch", "slice": "session", "from": 4,
                       "version": 5, "replace": {"mic_muted": True}})
    for _ in range(10):
        if any(f.get("version") == 5 and f.get("slice") == "session"
               for f in h52.bulk[mark52:]):
            break
        h52.tick(CFG.REMOTE_BULK_DRAIN_S + 0.1)
    out52 = [f"{f.get('slice')}" for f in h52.bulk[mark52:]
             if f.get("slice") in ("session", "projects")]
    check(promoted52 and out52[:2] == ["session", "session"],
          f"a promoted slice mid-drain never goes ahead of the live session "
          f"diff held behind its own slice (promoted={promoted52}, {out52[:4]})")

    # 53. Stream marks have their own lane: never in the bulk FIFO, and
    # the meter leaves past a shut window on a relay.
    h53, _ = _live_scene("level")
    mark53 = len(h53.bulk)
    h53.sender.submit({"type": "stream", "kind": "level", "payload": {"in": 7}})
    check(not any("stream" in it or (it.get("frame") or {}).get("type") == "stream"
                  for it in h53.sender._bulk)
          and [f.get("kind") for f in h53.bulk[mark53:]] == ["level"],
          "a level frame leaves past the shut window and is never queued in bulk")

    # 54. F8: a 1 Hz `live` tick on the live lane, direct pair included,
    # with behind_s from the REAL drain rate.
    h54 = Harness()
    h54.sender.start_live_tick()
    h54.sender.start_live_tick()
    check(len(h54.timers) == 1, "start_live_tick arms one timer, not two")
    h54.tick(1.0)
    t54 = [f for f in h54.bulk if f.get("type") == "live"]
    check(len(t54) == 1 and t54[0]["behind_s"] == 0.0 and t54[0]["queued"] == 0,
          f"an idle direct pair ticks 'live' with behind 0 and queue 0 ({t54})")
    h54.tick(1.0)
    h54.tick(1.0)
    check(len([f for f in h54.bulk if f.get("type") == "live"]) == 3,
          "one tick per second, re-armed each time")
    big54 = "z" * 30_000
    h54.sender.set_view("agents", None, True)      # tier 1/2: counts as behind
    for i in range(6):
        h54.sender.submit({"type": "patch", "slice": "agents", "version": i + 1,
                           "from": i, "data": {"agents": {"t": big54 + str(i)}}})
    # Two acks 2 s apart: 20,000 B/s measured, whatever the bucket says.
    base54 = h54.sender._acked
    h54.sender.ack(base54 + 20_000)
    h54.clock.advance(2.0)
    h54.sender.ack(base54 + 60_000)
    check(h54.sender._bucket.rate == 0 and abs(h54.sender._drain_rate() - 20_000) < 1,
          "the drain rate is bytes acked per second, on a pair whose bucket is unlimited")
    b54 = h54.sender._tier12_behind_s()
    check(b54 > 0, f"a direct pair with a backlog is no longer 'never behind' ({b54})")
    expect54 = round((h54.sender.inflight + sum(
        _sz(it) for it in h54.sender._bulk)) / 20_000, 1)
    check(abs(b54 - expect54) <= 0.2,
          f"behind_s is queued+inflight bytes over the measured rate ({b54} vs {expect54})")
    h54.tick(1.0)
    last54 = [f for f in h54.bulk if f.get("type") == "live"][-1]
    check(last54["behind_s"] > 0 and last54["queued"] >= 1,
          f"the tick carries behind_s and the queue depth ({last54})")
    # A closed channel stops the tick instead of leaking a timer forever.
    h54.sender._send_bulk = lambda frame: False
    h54.tick(1.0)
    check(not h54.sender._tick_armed and not h54.timers_for_tick(),
          "a dead channel stops the live tick")

    # 55. F9: wire bytes per stream are counted at `_emit`, not offered at
    # `send_frame`. Three `agents` diffs queued behind a shut window
    # collapse into one mark; the meter must see the ONE frame that left,
    # keyed by slice, with its lane.
    from vori.remote import sender as sender_mod  # noqa: PLC0415
    from vori.state import log as state_log  # noqa: PLC0415

    class FakeMeter:
        def __init__(self) -> None:
            self.rows: list[tuple] = []

        def frame(self, key, nbytes, lane=None, **kw) -> None:
            self.rows.append((key, nbytes, lane, kw.get("via")))

    h55 = Harness(ctl=True)
    h55.sender.wire_meter = FakeMeter()
    h55.sender.set_resolver(lambda name, have, entity=None: [
        _patch(name, have, have + 3, "resolved")])
    h55.sender.submit({"type": "patch", "slice": "session", "version": 1,
                       "data": {"session": {"t": "w" * (CFG.REMOTE_BULK_WINDOW_BYTES + 4000)}}})
    for i in range(3):
        h55.sender.submit(_patch("agents", i, i + 1, "queued"))
    offered55 = 3
    h55.sender.ack(h55.sender._sent)
    h55.tick(2.0)
    rows55 = h55.sender.wire_meter.rows
    agents55 = [r for r in rows55 if r[0] == "agents"]
    check(len(agents55) < offered55,
          f"the wire meter sees collapsed frames once, not as offered "
          f"({len(agents55)} of {offered55})")
    emitted55 = [f for f in h55.bulk + h55.ctl]
    check(len(rows55) == len(emitted55)
          and sum(r[1] for r in rows55) == sum(len(json.dumps(f)) for f in emitted55),
          "every byte the channels received is a byte the meter counted, and no other")
    check({r[2] for r in rows55} <= {"control", "live", "stream", "bulk"}
          and any(r[2] == "bulk" for r in rows55),
          f"each row names its lane ({sorted({r[2] for r in rows55})})")

    # …and the real meter: per-second aggregation into one row per period.
    logged55: list[tuple] = []
    real_event = state_log.event
    state_log.event = lambda what, **f: logged55.append((what, f))
    try:
        m = state_log.ByteMeter("remote-test", remote=True, period_s=3600,
                                prefix="wire", over_limit=8192)
        for _ in range(50):
            m.frame("conversation", 300, lane="live", via="bulk")
        m.frame("agents", 9000, lane="bulk", via="bulk")
        m.flush()
    finally:
        state_log.event = real_event
    tot55 = [f for what, f in logged55 if what == "wire_total"]
    check(len(logged55) == 1 and len(tot55) == 1,
          f"fifty frames are one row, not fifty ({[w for w, _ in logged55]})")
    row = tot55[0] if tot55 else {}
    check(row.get("over_limit") == 1 and row.get("max_frame") == 9000
          and row.get("lanes") == {"bulk": 9000, "live": 15000}
          and row.get("bytes") == {"agents": 9000, "conversation": 15000}
          and row.get("peak_kbps", 0) > 0,
          f"the row carries per-stream bytes, lanes, the frames over PART_MAX "
          f"and the busiest second ({row})")

    # 55b. F9: a starvation promotion is logged once per item, with the
    # slice and its age, and counted — the note could not tell whether one
    # had ever fired.
    promo: list[tuple] = []
    real_promo_event = sender_mod.log.event
    sender_mod.log.event = lambda what, **f: promo.append((what, f))
    try:
        hp = Harness()
        old_item = {"slice": "agents", "frame": {}, "marked_at": hp.clock.t}
        hp.clock.advance(CFG.REMOTE_TIER3_STARVE_S + 1)
        first = hp.sender._starved(old_item, hp.clock.t)
        again = hp.sender._starved(old_item, hp.clock.t)
    finally:
        sender_mod.log.event = real_promo_event
    rows_p = [f for w, f in promo if w == "tier3_promoted"]
    check(first and again and len(rows_p) == 1 and rows_p[0]["slice"] == "agents"
          and rows_p[0]["age_s"] >= CFG.REMOTE_TIER3_STARVE_S
          and hp.sender.stats["promoted"] == 1,
          f"a promotion writes one row with slice and age, however often it is asked ({rows_p})")

    # 56. F9: live-lane latency is logged, aggregated, and only when the
    # lane was used. A diff held behind its own slice's bulk item waits;
    # the row says how long.
    events56: list[tuple] = []
    real_remote_event = sender_mod.log.event
    sender_mod.log.event = lambda what, **f: events56.append((what, f))
    try:
        h56 = Harness()
        h56.sender.start_live_tick()
        h56.tick(31.0)
        check(not [e for e in events56 if e[0] == "live_latency"],
              "a window with no live traffic writes no latency row")
        h56.sender.set_resolver(lambda name, have, entity=None: [
            _patch(name, have, have + 1, "late")])
        h56.sender.submit(_patch("session", 0, 1, "m"))
        h56.sender.submit(_patch("conversation", 0, 1, "p"))
        h56.tick(31.0)
        lat56 = [f for w, f in events56 if w == "live_latency"]
        check(len(lat56) == 1 and lat56[0]["n"] >= 2 and lat56[0]["max_ms"] >= 0
              and {"p50_ms", "p95_ms", "to_bulk", "promoted"} <= set(lat56[0]),
              f"live traffic writes one latency row per window ({lat56})")
        # A diff held behind its slice's own bulk frame reports its real
        # wait: a full `session` frame bigger than the window sits in bulk
        # (and stalls on the shut window); the live diff for the same slice
        # may not overtake it.
        h56.sender._live_waits.clear()
        h56.sender.ack(h56.sender._sent)
        h56.sender.submit({"type": "patch", "slice": "session", "version": 20,
                           "data": {"session": {"t": "w" * (CFG.REMOTE_BULK_WINDOW_BYTES + 4000)}}})
        h56.sender.submit({"type": "patch", "slice": "session", "version": 20,
                           "data": {"session": {"t": "w" * (CFG.REMOTE_BULK_WINDOW_BYTES + 4000)}}})
        h56.sender.submit(_patch("session", 20, 21, "waits"))
        h56.clock.advance(2.5)
        for _ in range(8):
            h56.sender.ack(h56.sender._sent)
        h56.sender.pump()
        waits56 = list(h56.sender._live_waits)
        check(waits56 and max(waits56) >= 2.4,
              f"a diff held behind its slice's bulk frame logs its real wait ({waits56})")
    finally:
        sender_mod.log.event = real_remote_event

    # 57. T1 (on-demand remote): offered bytes per slice and tail, one
    # `remote_bytes_minute` row per key per minute, nothing when silent.
    events57: list[tuple] = []
    real_event57 = sender_mod.log.event
    sender_mod.log.event = lambda what, **f: events57.append((what, f))
    try:
        h57 = Harness()
        h57.sender.start_live_tick()
        h57.sender.submit(_patch("agents", 0, 1, "x"))
        h57.sender.submit(_patch("agents", 1, 2, "y"))
        h57.sender.submit(_patch("projects", 0, 1, "z"))
        h57.sender.submit({"type": "stream", "kind": "tail",
                           "payload": {"label": "w1", "line": "hello"}})
        kb = h57.sender.key_bytes
        want_agents = sum(len(json.dumps(f)) for f in h57.bulk
                          if f.get("slice") == "agents")
        check(kb.get("slice:agents", [0, 0])[0] == want_agents and want_agents > 0
              and kb["slice:agents"][1] == 2 and "slice:projects" in kb
              and "tail:w1" in kb,
              f"bytes are counted per slice and per tail label ({kb})")
        h57.tick(30.0)
        check(not [e for e in events57 if e[0] == "remote_bytes_minute"],
              "no row before the minute is up")
        h57.tick(31.0)
        rows57 = {f["key"]: f for w, f in events57 if w == "remote_bytes_minute"}
        check(rows57.get("slice:agents", {}).get("bytes") == want_agents
              and rows57["tail:w1"]["frames"] == 1 and "slice:projects" in rows57,
              f"the minute row carries key, bytes and frames ({sorted(rows57)})")
        events57.clear()
        h57.tick(61.0)
        keys57 = {f["key"] for w, f in events57 if w == "remote_bytes_minute"}
        check(keys57 == {"live"},
              f"the counters reset: a quiet minute carries only the live tick ({keys57})")
    finally:
        sender_mod.log.event = real_event57

    n = len(RAN)
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
