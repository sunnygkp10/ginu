"""state/18 — the relay: coalescing, urgency, versioned catch-up.

    python scripts/test_state_relay.py
"""

from __future__ import annotations

import json
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime  # noqa: E402
from vori.state.bus import Event, STREAM  # noqa: E402
from vori.state.relay import Relay  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


#: How many checks `_diff_relay` contributes to the tally below.
DIFF_CHECKS = 13

#: How many checks `_list_parts` contributes to the tally below.
LIST_CHECKS = 6

#: How many checks `_lazy_attach` contributes to the tally below.
LAZY_CHECKS = 10


#: How many checks `_oversize_diff` contributes to the tally below.
OVERSIZE_CHECKS = 9


def _oversize_diff() -> None:
    """F4 (C6): no frame over PART_MAX on
    a remote client's channel, diffs included. A ring diff cannot be cut
    along its ops without breaking the version chain, so for a client
    behind a `PeerSender` it is replaced by the slice in parts.

    Real relay, real `PeerSender`, a recording `send_bulk` as the wire:
    what is asserted is what reaches it.
    """
    print("\n\033[1mno frame over PART_MAX, diffs included (F4)\033[0m\n")
    from vori.remote.sender import PeerSender  # noqa: PLC0415
    from vori.state.diff import apply as apply_diff  # noqa: PLC0415
    from vori.state.parts import PART_MAX  # noqa: PLC0415

    rt = runtime.Runtime()
    w = rt.claim("agents")

    def _record(label: str, tag: str = "a") -> dict:
        return {"label": label, "status": "queued", "task": tag * 1500}

    for i in range(30):
        w.update(lambda d, i=i: d["agents"].__setitem__(f"t{i}", _record(f"t{i}")),
                 kind="agent_update")
    relay = Relay(rt)
    wire: list[dict] = []
    sender = PeerSender(send_bulk=lambda f: wire.append(f) or True)
    handle, state, follows, catchup = relay.attach_for_hello(
        sender.submit, {}, proto=3, max_frame=PART_MAX)
    sender.set_resolver(lambda name, have, entity=None:
                        relay.frames_for(handle, name, have, entity=entity))
    for f in catchup:
        sender.submit(f)

    def _settle() -> None:
        """The phone acking everything it was sent, until the queue is dry
        — the window is an ack clock and nothing here is a phone."""
        for _ in range(60):
            sender.ack(sender._sent)
            if not sender._bulk:
                break

    _settle()
    held_v = rt.store.version("agents")

    def _held() -> dict:
        """What the phone would hold: parts stitched, diffs applied."""
        data: dict = {}
        for f in wire:
            if f.get("slice") != "agents":
                continue
            if f.get("from") is not None:
                data = apply_diff(data, f)
            elif f.get("part", 1) == 1:
                data = dict(f["data"])
            else:
                for field, value in f["data"].items():
                    data[field] = {**data.get(field, {}), **value}
        return data

    # Twenty records change at once: one ~32 KB diff, five times PART_MAX.
    wire.clear()
    w.update(lambda d: [d["agents"].__setitem__(f"t{i}", _record(f"t{i}", "b"))
                        for i in range(20)], kind="agent_update")
    time.sleep(0.3)
    _settle()
    sizes = [len(json.dumps(f)) for f in wire]
    check(bool(wire) and max(sizes) <= PART_MAX,
          f"an oversized diff never reaches the wire as one frame "
          f"({len(sizes)} frames, largest {max(sizes) if sizes else 0} B)")
    check(any("part" in f for f in wire) and not any(
              f.get("from") is not None for f in wire),
          "...it went as the slice in parts")
    check(relay.oversize_replaced >= 1,
          "...and the replacement is counted")

    # The same through the sender-less path a mark resolves by.
    expected_agents = rt.snapshot("agents")[0]["agents"]
    check(all(_held().get("agents", {}).get(k) == v
              for k, v in expected_agents.items()),
          "...and what the phone stitches together is the Mac's slice")

    # A small diff after it is still a diff: the net is not a new default.
    wire.clear()
    w.update(lambda d: d["agents"]["t3"].update(status="running"),
             kind="agent_update")
    time.sleep(0.3)
    _settle()
    small = [f for f in wire if f.get("slice") == "agents"]
    check(len(small) == 1 and small[0].get("from") is not None
          and "part" not in small[0],
          "a small diff after it is still one diff")

    # A client WITHOUT a ceiling (the local socket) keeps the diff whole.
    local: list[dict] = []
    relay.attach(local.append, versions={"agents": held_v}, proto=3)
    local.clear()
    w.update(lambda d: [d["agents"].__setitem__(f"t{i}", _record(f"t{i}", "c"))
                        for i in range(20)], kind="agent_update")
    time.sleep(0.3)
    big = [f for f in local if f.get("slice") == "agents"]
    check(len(big) == 1 and big[0].get("from") is not None
          and len(json.dumps(big[0])) > PART_MAX,
          "a client with no ceiling still gets the one diff")

    # A reconnect whose claim the ring covers: the replay is oversized too.
    wire2: list[dict] = []
    s2 = PeerSender(send_bulk=lambda f: wire2.append(f) or True)
    behind = held_v      # two oversized diffs ago
    _h2, _st2, _fo2, catchup2 = relay.attach_for_hello(
        s2.submit, {"agents": behind}, proto=3, max_frame=PART_MAX)
    check(all(len(json.dumps(f)) <= PART_MAX for f in catchup2) and catchup2
          and not any(f.get("from") is not None for f in catchup2),
          "a reconnect's ring replay is bounded the same way")

    # sync of a claim the ring covers.
    rt2 = relay.frames_for(handle, "agents", held_v)
    check(all(len(json.dumps(f)) <= PART_MAX for f in rt2),
          "a resolved mark is bounded the same way")

    # Red-proof of the premise: without a ceiling the same change IS one
    # frame over the limit.
    check(len(json.dumps(big[0])) > 3 * PART_MAX,
          f"the premise: the unbounded diff weighs {len(json.dumps(big[0]))} B")
    relay.stop()


def _diff_relay() -> None:
    """state-sync T5 — the relay emits diffs, keeps a ring, answers `sync`,
    and splits anything large into parts.

    Its own runtime and its own relay: the cases here are about what one
    mutation produces on two differently-capable clients, and sharing the
    store with the coalescing tests above would make every assertion about
    frame counts depend on what ran before it.
    """
    print("\n\033[1mdiff patches, the ring and parts (state-sync T5)\033[0m\n")
    from vori.state.diff import apply as apply_diff  # noqa: PLC0415
    from vori.state.parts import PART_MAX  # noqa: PLC0415

    rt = runtime.Runtime()
    w_agents = rt.claim("agents")
    w_sess = rt.claim("session")
    # Records the size of real ones (~1.5 KB median), because two of the
    # rules under test are about RELATIVE cost — a replay is only worth
    # sending when it weighs less than the slice, and three two-field
    # records make that comparison meaningless.
    def _record(label: str, status: str = "queued") -> dict:
        return {"label": label, "status": status, "title": label * 4,
                "task": "build the relay diff " * 40,
                "result": "one record on the wire " * 20}

    for i in range(3):
        w_agents.update(
            lambda d, i=i: d["agents"].__setitem__(f"t{i}", _record(f"t{i}")),
            kind="agent_update")
    relay = Relay(rt)

    modern: list[dict] = []
    legacy: list[dict] = []
    h_modern = relay.attach(modern.append, versions={}, proto=2)
    relay.attach(legacy.append, versions={}, proto=1)
    held = {f["slice"]: f["data"] for f in modern if f["type"] == "patch"}
    check("agents" in held and len(held["agents"]["agents"]) == 3,
          "a first connect is a full slice on either protocol")

    modern.clear()
    legacy.clear()
    w_agents.update(
        lambda d: d["agents"]["t1"].update(status="running"),
        kind="agent_update")
    time.sleep(0.3)
    m = [f for f in modern if f.get("slice") == "agents"]
    lg = [f for f in legacy if f.get("slice") == "agents"]
    check(len(m) == 1 and m[0].get("from") is not None
          and m[0].get("set", {}).get("agents", {}).get("t1", {}).get("status")
          == "running"
          and "data" not in m[0],
          "a proto-2 client gets one record, not the registry")
    check(len(lg) == 1 and "from" not in lg[0] and "data" in lg[0]
          and len(lg[0]["data"]["agents"]) == 3,
          "a legacy client gets the whole slice, exactly as before")
    # The scale claim is measured on 462 real-sized records in
    # scripts/test_state_diff.py; three toy records make a poor ratio and
    # a perfect statement of the property that produces it — the records
    # nobody touched are not on the wire at all.
    wire = json.dumps(m[0])
    check("t0" not in wire and "t2" not in wire and "t1" in wire,
          "only the record that changed is on the wire")

    # the diff applies onto what the client held, and lands on the truth
    rebuilt = apply_diff(held["agents"], {k: v for k, v in m[0].items()
                                          if k in ("set", "del", "replace",
                                                   "drop", "list")})
    truth, _ = rt.snapshot("agents")
    check(rebuilt == truth, "applying the diff reproduces the server's slice")

    # a write that changes nothing emits nothing. `vitals` does this to
    # `session` every two seconds, and every one of them used to be a frame.
    modern.clear()
    w_sess.update(lambda d: d.update(cpu_pct=11.0), kind="vitals")
    time.sleep(0.25)
    first = len([f for f in modern if f.get("slice") == "session"])
    modern.clear()
    w_sess.update(lambda d: d.update(cpu_pct=11.0), kind="vitals")
    time.sleep(0.25)
    again = len([f for f in modern if f.get("slice") == "session"])
    check(first == 1 and again == 0,
          "a write with unchanged content emits no frame at all")

    # a client attached LATE holds a version newer than the shared base;
    # the next diff must still name a version it holds
    late: list[dict] = []
    h_late = relay.attach(late.append, versions={}, proto=2)
    late_version = next(f["version"] for f in late
                        if f.get("slice") == "agents")
    late.clear()
    w_agents.update(
        lambda d: d["agents"].__setitem__("t9", _record("t9")),
        kind="agent_update")
    time.sleep(0.3)
    m2 = [f for f in late if f.get("slice") == "agents"]
    check(len(m2) == 1 and m2[0].get("from") == late_version,
          "a late client's next diff is computed from the version it holds")

    # the ring: a client that asks for a slice it is behind on gets the
    # frames it missed, in order — not the slice.
    #
    # `Relay.sync` still answers directly here — a plain list-append fake,
    # like the desktop socket path (design §13). The sender-mediated
    # `sync`-as-mark route (design §7, build L9) is `_sync_as_mark`,
    # below: `server.py`'s handler only takes it for a client that has a
    # `PeerSender` in front of it, which this fake does not simulate.
    missed: list[dict] = []
    relay._clients[h_modern]["send"] = missed.append
    behind = m[0]["from"]
    relay.sync(h_modern, "agents", behind)
    check(missed and all(f.get("from") is not None for f in missed)
          and [f["from"] for f in missed] == sorted(f["from"] for f in missed)
          and missed[0]["from"] == behind,
          f"sync from inside the ring replays {len(missed)} missed frames in order")
    check(all("data" not in f for f in missed),
          "a covered sync never sends the slice")

    missed.clear()
    relay.sync(h_modern, "agents", 0)
    check(missed and "data" in missed[0] and missed[0].get("from") is None,
          "sync from below the ring falls back to the slice itself")

    # The urgent stamp goes on at CONSTRUCTION, before the ring takes the
    # frame — and the ring holds it by reference, so a client served later
    # out of the ring still sees it. A stamp applied on the way out to one
    # client would vanish here, silently, for exactly the client that most
    # needs it: the one that was behind when the permission ask fired.
    urgent_from = relay._last_sent["agents"][0]
    w_agents.update(lambda d: d["agents"]["t1"].update(status="blocked"),
                    kind="error")
    time.sleep(0.25)
    missed.clear()
    relay.sync(h_modern, "agents", urgent_from)
    stamped = [f for f in missed if f.get("from") == urgent_from]
    check(bool(stamped) and all(f.get("urgent") for f in stamped),
          "an urgent diff replayed from the ring still says urgent")

    # parts: a slice too big for one frame arrives as several, none of
    # them over the limit, and they reassemble exactly
    big = {f"task{i:04d}": {"label": f"task{i:04d}", "task": "x" * 900,
                            "status": "finished"} for i in range(1200)}
    w_agents.update(lambda d: d["agents"].update(big), kind="agent_update")
    fresh: list[dict] = []
    relay.attach(fresh.append, versions={}, proto=2)
    pieces = [f for f in fresh if f.get("slice") == "agents"]
    check(len(pieces) >= 3 and all(p.get("parts") == len(pieces) for p in pieces)
          and [p["part"] for p in pieces] == list(range(1, len(pieces) + 1)),
          f"a 1 MB slice arrives as {len(pieces)} numbered parts")
    over = [len(json.dumps(p)) for p in pieces if len(json.dumps(p)) > PART_MAX]
    check(not over, f"no part exceeds {PART_MAX} bytes (largest "
                    f"{max(len(json.dumps(p)) for p in pieces)})")
    merged: dict = {}
    for p in pieces:
        for field, value in p["data"].items():
            if isinstance(value, dict) and isinstance(merged.get(field), dict):
                merged[field].update(value)
            else:
                merged[field] = value
    truth, _ = rt.snapshot("agents")
    check(merged == truth, "the parts reassemble into the slice exactly")

    relay.detach(h_late)
    relay.stop()
    rt.stop()


def _list_parts() -> None:
    """projsplit: `ProjectsSlice.projects` is
    a LIST, not a dict, so before this it went whole into one frame —
    185,743 bytes measured live, an unpaced `channel.send()` that starved
    audio. `split()` now chunks a list by position the same way it chunks
    a dict by key, tagging each chunk with the index range it covers so
    the client concatenates instead of merging or replacing.

    Its own runtime and relay, for the same reason `_diff_relay` gets its
    own: frame counts here must not depend on what another test already
    sent this slice.
    """
    print("\n\033[1ma list-shaped slice splits and reassembles (projsplit)\033[0m\n")
    from vori.state.parts import PART_MAX  # noqa: PLC0415

    rt = runtime.Runtime()
    w_proj = rt.claim("projects")

    def _project(i: int) -> dict:
        return {"slug": f"proj{i:04d}", "name": f"Project {i}", "product": "p",
                "status": "active", "problem": "building the list-split test " * 8,
                "stage": "build", "stage_label": "Build"}

    big = [_project(i) for i in range(1500)]
    w_proj.update(lambda d: d.update(projects=big, active="proj0001"),
                  kind="project_update")

    relay = Relay(rt)
    # A proto-1 (legacy) client never reads the ring (`_flush_locked`:
    # `c["proto"] >= 2` fails), so it always takes the full-slice fallback
    # branch — exactly the branch that stamps `urgent` on parts it builds
    # (relay.py:472-479) and exactly the branch state-sync's live bug came
    # through.
    legacy: list[dict] = []
    relay.attach(legacy.append, versions={}, proto=1)
    legacy.clear()

    # An URGENT_KINDS write on `projects` forces the next flush through
    # the fallback branch with `name in urgent` true, so this exercises
    # the urgent stamp and the list split together — the thing the task
    # explicitly asks to check: split()'s new return shape must not break
    # relay.py's "stamp every part urgent" loop.
    w_proj.update(lambda d: d["projects"][0].update(status="blocked"),
                  kind="error")
    time.sleep(0.25)

    pieces = [f for f in legacy if f.get("slice") == "projects"]
    check(len(pieces) >= 3 and all(p.get("parts") == len(pieces) for p in pieces)
          and [p["part"] for p in pieces] == list(range(1, len(pieces) + 1)),
          f"a 185-KB-class `projects` list arrives as {len(pieces)} numbered parts")
    over = [len(json.dumps(p)) for p in pieces if len(json.dumps(p)) > PART_MAX]
    check(not over, f"no part exceeds {PART_MAX} bytes (largest "
                    f"{max(len(json.dumps(p)) for p in pieces)})")
    check(all(p.get("urgent") for p in pieces),
          "every part of the urgent fallback still carries the urgent stamp")

    list_parts = [p for p in pieces if "lists" in p]
    check(bool(list_parts) and any("projects" in p["lists"] for p in list_parts),
          "the chunked field is tagged with its index range on the wire")

    # Reassembly as connection.ts's stagePart now does it: concatenate a
    # `lists`-tagged field's ranges in part order, merge a dict field
    # key-wise, replace anything else.
    merged: dict = {}
    for p in pieces:
        lists_meta = p.get("lists") or {}
        for field, value in p["data"].items():
            span = lists_meta.get(field)
            if span is not None:
                base = merged.get(field) if span["from"] > 0 else []
                merged[field] = list(base or []) + list(value)
            elif isinstance(value, dict) and isinstance(merged.get(field), dict):
                merged[field].update(value)
            else:
                merged[field] = value
    truth, _ = rt.snapshot("projects")
    check(merged == truth,
          "the parts reassemble into the slice exactly, list order preserved")

    # RED PROOF for why `lists` and the range-aware reassembly are needed
    # at all: the OLD client rule ("for anything that isn't an object,
    # replace") applied to a chunked list would keep only the LAST part's
    # slice of the array — a corrupted, truncated screen, not merely a
    # stale one.
    naive: dict = {}
    for p in pieces:
        for field, value in p["data"].items():
            naive[field] = value
    check(naive.get("projects") != truth["projects"]
          and len(naive.get("projects") or []) < len(truth["projects"]),
          "proof: a plain-replace merge of these same parts would corrupt "
          "`projects` to its last chunk, which is why `lists` exists")

    relay.stop()
    rt.stop()


def _lazy_attach() -> None:
    """Lazy attach (remote-state-transport design §9.2, build L6): the
    hello inlines tier 1 and the declared view's own slices; a slice
    that is neither and has never been held is named in `root` (computed
    elsewhere, untouched by any of this) and nothing more — its cursor
    stays -1 until a `view` names it, at which point the first resolve is
    the whole slice, focused entity first.

    Its own runtime and relay, for the same reason `_diff_relay` and
    `_list_parts` get their own: the "never sent" claim this test makes
    would be false if another test's client had already attached here.
    """
    print("\n\033[1mlazy attach: the hello is scoped to the view "
          "(build L6)\033[0m\n")
    from vori.state import parts as partsmod  # noqa: PLC0415

    rt = runtime.Runtime()
    w_agents = rt.claim("agents")
    w_proj = rt.claim("projects")
    w_agents.update(
        lambda d: d["agents"].__setitem__("t1", {"label": "t1", "status": "queued"}),
        kind="agent_update")

    def _project(i: int) -> dict:
        return {"slug": f"proj{i:04d}", "name": f"Project {i}", "product": "p",
                "status": "active", "problem": "lazy attach test " * 8,
                "stage": "build", "stage_label": "Build"}

    projects = [_project(i) for i in range(1500)]
    w_proj.update(lambda d: d.update(projects=projects), kind="project_update")

    relay = Relay(rt)

    # A fresh client whose `have` declared it is on the `agents` surface.
    handle, state, follows, frames = relay.attach_for_hello(
        lambda f: None, {}, proto=2, view={"surface": "agents"})

    check("agents" in state,
          "the declared view's own slice rides inline in the hello")
    check("session" in state,
          "a tier-1 slice rides the hello regardless of the view")
    check("projects" not in state and "projects" not in follows
          and not any(f.get("slice") == "projects" for f in frames),
          "a slice outside tier 1 and the view is named in `root` only — "
          "no state, no follows, no parts")

    check(relay.unheld(handle, ("projects",)) == ["projects"],
          "the relay records `projects`'s cursor as -1 for this client")
    check(relay.unheld(handle, ("agents", "session")) == [],
          "…but not for what the hello already sent")

    # The other half: a later `view` (here, `PeerSender.pull`'s own call
    # shape) names `projects` with a focused slug — a surface switch onto
    # a slice this client has never held.
    focus = "proj0777"
    pieces = relay.frames_for(handle, "projects", -1, entity=focus)
    check(len(pieces) >= 3 and all(p.get("parts") == len(pieces) for p in pieces)
          and [p["part"] for p in pieces] == list(range(1, len(pieces) + 1)),
          f"the first `view` for an unheld slice resolves it whole, as "
          f"{len(pieces)} numbered parts")
    check(pieces[-1]["part"] == pieces[-1]["parts"],
          "the last-numbered part is the one assembled last")
    first_slugs = [p["slug"] for p in pieces[0]["data"].get("projects", [])]
    check(bool(first_slugs) and first_slugs[0] == focus,
          f"the focused slug leads part 1 ({first_slugs[:3]})")

    check(relay.unheld(handle, ("projects",)) == [],
          "the pull claims the slice: its cursor is no longer -1")

    relay.detach(handle)
    relay.stop()
    rt.stop()

    # `parts.split`'s entity focus also covers a level-1 DICT (the
    # agent-label case), not just a list — `_focus` in `vori/state/parts.py`.
    big_agents = {"agents": {f"agent{i:04d}": {"label": f"agent{i:04d}",
                                                "task": "x" * 300}
                              for i in range(60)}}
    dict_pieces = partsmod.split("agents", 1, big_agents, entity="agent0033")
    check(bool(dict_pieces[0]["data"].get("agents"))
          and next(iter(dict_pieces[0]["data"]["agents"])) == "agent0033",
          "a dict-shaped slice focuses the entity into part 1 too")


#: How many checks `_sync_as_mark` contributes to the tally below.
SYNC_CHECKS = 7


def _sync_as_mark() -> None:
    """`sync`-as-mark (remote-state-transport design §7, build L9): for a
    client with a `PeerSender` in front of it, `server.py`'s `sync`
    handler no longer calls `Relay.sync` (which still computes the
    catch-up frames itself and sends them straight onto the wire — the
    right answer for the desktop socket path, design §13, and exercised
    directly against a bare recorder in `_diff_relay`, above). Instead it
    submits a `{"type": "sync", ...}` want to the sender, which turns it
    into a mark. Two of those for one slice would otherwise queue two
    full copies whenever the ring doesn't cover the claim — the common
    case, since a full-slice `partsmod.split()` frame carries no `from`
    for `PeerSender.submit` to collapse on. Now a second one before the
    first resolves is a no-op, and the resolve itself — the relay's
    cursor actually moving — happens once, at dequeue.

    Its own runtime, relay and sender: the "one resolve" count this test
    makes would be wrong if another test's traffic shared the queue.
    """
    print("\n\033[1msync-as-mark (build L9)\033[0m\n")
    from vori.remote.sender import PeerSender  # noqa: PLC0415

    rt = runtime.Runtime()
    # A BULK slice: `conversation` and `session` ride the live lane, which
    # ignores the window, so they could never queue behind a shut one.
    w_conv = rt.claim("agents")
    w_conv.update(lambda d: d.update(turn_count=1), kind="turn_open")
    relay = Relay(rt)

    sent: list[dict] = []

    def _send_bulk(f: dict) -> bool:
        sent.append(f)
        return True

    sender = PeerSender(send_bulk=_send_bulk)
    # `attach_for_hello` alone, its own catch-up never sent: registers the
    # client with the relay without flooding the sender's queue with
    # every OTHER slice's catch-up too, which the counts below have to be
    # exact about.
    handle, _state, _follows, _frames = relay.attach_for_hello(
        sender.submit, {}, proto=1)

    resolve_calls: list[tuple] = []

    def _resolve(name: str, have: int, entity: str | None = None) -> list[dict]:
        resolve_calls.append((name, have))
        return relay.frames_for(handle, name, have, entity=entity)

    sender.set_resolver(_resolve)

    # Shut the window with an ordinary oversized bulk frame first, so the
    # mark below queues instead of resolving inside the very first `sync`
    # — otherwise the two calls could never overlap in the queue at all,
    # and the test would prove nothing.
    sender.submit({"type": "patch", "slice": "session", "version": 1,
                   "data": {"session": {
                       "t": "w" * (CFG.REMOTE_BULK_WINDOW_BYTES + 4000)}}})

    # What server.py's `sync` handler does for a client that has a
    # sender — see the module docstring above.
    sender.submit({"type": "sync", "slice": "agents", "have": 0})
    sender.submit({"type": "sync", "slice": "agents", "have": 0})
    check(not resolve_calls,
          "both syncs queue without resolving while the window is shut")
    check(len(sender._bulk) == 1,
          f"two syncs for one slice queue one item, not two ({len(sender._bulk)})")

    # The phone reports full receipt: the window opens and the queue
    # drains.
    sender.ack(sender._sent)
    check(resolve_calls == [("agents", 0)],
          f"two syncs for one slice yield one resolve ({resolve_calls})")
    check(any(f.get("type") == "patch" and f.get("slice") == "agents"
              for f in sent),
          "…and the resolved catch-up reaches the wire")

    relay.detach(handle)
    relay.stop()
    rt.stop()


def _sync_live_slice() -> None:
    """The live lane's side of `sync`-as-mark (fix F1): a `sync` for a live
    slice resolves at once whatever the window, and one whose answer is
    the slice in parts is parked at the head of bulk — where a second
    `sync` must collapse onto it, not resolve and send the catch-up twice.
    """
    from vori.remote.sender import PeerSender  # noqa: PLC0415
    from vori.state.parts import PART_MAX  # noqa: PLC0415

    rt = runtime.Runtime()
    w_conv = rt.claim("conversation")
    w_conv.update(lambda d: d.update(turn_count=1), kind="turn_open")
    relay = Relay(rt)
    sent: list[dict] = []
    sender = PeerSender(send_bulk=lambda f: sent.append(f) or True)
    handle, _s, _f, _fr = relay.attach_for_hello(sender.submit, {}, proto=1)
    calls: list[tuple] = []

    def _resolve(name, have, entity=None):
        calls.append((name, have))
        return relay.frames_for(handle, name, have, entity=entity)

    sender.set_resolver(_resolve)

    # Window shut: a live slice still resolves and sends immediately.
    sender.submit({"type": "patch", "slice": "session", "version": 1,
                   "data": {"session": {
                       "t": "w" * (CFG.REMOTE_BULK_WINDOW_BYTES + 4000)}}})
    sender.submit({"type": "sync", "slice": "conversation", "have": 0})
    check(calls == [("conversation", 0)],
          f"a live-slice sync resolves at once with the window shut ({calls})")
    check(any(f.get("slice") == "conversation" for f in sent),
          "…and its catch-up reaches the wire without the window")

    # Oversized answer: parked at the head of bulk, still unsent.
    def _big(name, have, entity=None):
        calls.append((name, have))
        return [{"type": "patch", "slice": name, "version": 1,
                 "data": {"x": "w" * (PART_MAX + 100)}}]

    sender.set_resolver(_big)
    calls.clear()
    sent.clear()
    sender.submit({"type": "sync", "slice": "session", "have": 0})
    parked = len(sender._bulk) > 0 and not sent
    sender.submit({"type": "sync", "slice": "session", "have": 0})
    check(parked and calls == [("session", 0)],
          f"a second sync collapses onto the parked catch-up ({calls})")

    relay.detach(handle)
    relay.stop()
    rt.stop()


def main() -> int:
    print("\n\033[1mthe relay (state/18)\033[0m\n")
    runtime.reset()
    rt = runtime.get()
    w_conv = rt.claim("conversation")
    w_perm = rt.claim("permissions")
    relay = Relay(rt)

    frames: list[dict] = []
    handle = relay.attach(frames.append, versions={})
    n_catchup = len(frames)
    check(n_catchup == len(rt.store.names())
          and all(f["type"] == "patch" for f in frames),
          f"attach catches a fresh client up on every slice ({n_catchup})")

    # a second client claiming current versions gets nothing
    frames2: list[dict] = []
    relay.attach(frames2.append,
                 versions={f["slice"]: f["version"] for f in frames})
    check(frames2 == [], "a client already at version gets no catch-up")

    # stream flood coalesces into batches
    frames.clear()
    t0 = time.monotonic()
    for i in range(200):
        rt.bus.publish(Event("line", STREAM, "conversation", {"i": i}))
        time.sleep(0.002)       # ~400 ms of flood
    time.sleep(0.3)
    got = [f for f in frames if f["type"] == "stream"]
    check(len(got) == 200, "every stream event is delivered")
    # delivery happened in a handful of flushes, not 200: measure by patch
    # interleavings — instead check arrival clumping via timestamps is not
    # available; assert the relay didn't also spam patches
    check(not [f for f in frames if f["type"] == "patch"],
          "a pure stream flood produces no patches")

    # milestone patch carries the new slice data
    frames.clear()
    w_conv.update(lambda d: d.update(turn_count=7), kind="turn_open")
    time.sleep(0.25)
    patches = [f for f in frames if f["type"] == "patch"
               and f["slice"] == "conversation"]
    check(len(patches) == 1 and patches[0]["data"]["turn_count"] == 7,
          "a milestone becomes one full-slice patch")

    # urgent jumps the window
    frames.clear()
    for i in range(50):
        rt.bus.publish(Event("line", STREAM, "conversation", {"i": i}))
    t0 = time.monotonic()
    w_perm.update(lambda d: d["pending"].append({"obj": "push"}),
                  kind="permission_ask")
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if any(f["type"] == "patch" and f["slice"] == "permissions"
               for f in frames):
            break
        time.sleep(0.005)
    latency = time.monotonic() - t0
    check(latency < 0.09,
          f"permission_ask jumps the 100 ms window ({latency*1000:.0f} ms)")

    # ...and says so ON THE FRAME. Jumping the relay's own window is only
    # half the trip: `PeerSender.submit` (remote/sender.py:272) routes into
    # the control class on `frame["urgent"]` and has no other way to tell a
    # permission ask from a settings change. Nothing set that key until
    # now, so over a congested phone link a consent prompt queued as
    # ordinary bulk behind whatever was already there.
    perm_patches = [f for f in frames if f["type"] == "patch"
                    and f["slice"] == "permissions"]
    check(bool(perm_patches) and all(f.get("urgent") for f in perm_patches),
          "a permission_ask patch is stamped urgent for the sender")

    # The tier is only worth anything if it stays narrow. An ordinary
    # milestone on a different slice must NOT be stamped, or everything is
    # urgent and the control queue is just the queue again.
    frames.clear()
    w_conv.update(lambda d: d.update(turn_count=9), kind="turn_open")
    time.sleep(0.25)
    ordinary = [f for f in frames if f["type"] == "patch"
                and f["slice"] == "conversation"]
    check(bool(ordinary) and not any(f.get("urgent") for f in ordinary),
          "an ordinary milestone patch is not stamped")

    relay.detach(handle)
    frames.clear()
    w_conv.update(lambda d: d.update(turn_count=8), kind="turn_open")
    time.sleep(0.25)
    check(frames == [], "a detached client hears nothing")

    relay.stop()
    _diff_relay()
    _list_parts()
    _oversize_diff()
    _lazy_attach()
    _sync_as_mark()
    _sync_live_slice()

    CFG.STATE_STORE = False
    runtime.reset()
    n = 9 + DIFF_CHECKS + LIST_CHECKS + OVERSIZE_CHECKS + LAZY_CHECKS + SYNC_CHECKS
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
