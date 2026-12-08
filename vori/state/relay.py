"""The relay: what connected clients drink from.

The bus's second subscriber (the snapshotter is the first). Batching lives
here and nowhere else (spec §2.5): STREAM events coalesce on a ~100 ms
window; MILESTONEs flush the window immediately, and the urgent kinds
(permission_ask, error, session_drop) additionally jump every queue. That
last clause is carried on the wire by `urgent: True` on the patch frame:
the bus knows the kind and the sender does not, so the relay stamps it. A
`PeerSender` over a congested phone link reads that key and nothing else
(remote/sender.py:272), so an unstamped permission ask queues as ordinary
bulk behind whatever is already there.

Output is client-shaped frames, one callback per attached client:

    {"type": "patch",  "slice": s, "version": v, "data": {...}}   (full slice)
    {"type": "patch",  "slice": s, "from": u, "version": v, "set": {...}}  (diff)
    {"type": "stream", "kind": "tail"|"line"|"level"|..., "payload": {...}}

Patches used to be full-slice replaces, on the argument that "slices are
small, the debounce makes them cheap". That argument expired: `agents` is
1 MB and 462 records, and a burst minute offered 600 copies of it. Since
state-sync T5 the relay diffs each dirty slice ONCE per flush against the
last thing it sent — shared by every attached client, because N clients
would otherwise cost N diffs of a megabyte — and keeps a small ring of
the patches it emitted so a client that missed frames is repaired with
the frames it missed rather than with the slice.

The invariant the whole thing rests on, and the one to preserve when
touching this file:

    every client's cursor for a slice is either `_last_sent`'s version
    or the `version` of some entry in that slice's ring.

That is what makes `from` always equal to what the receiver holds. It
matters because a `list` op is not idempotent — an append replayed onto a
state that already has the appended item appends it twice — so "close
enough" is not a property this protocol has. `attach`, `sync` and the
full-slice fallback all set the cursor to a ring boundary for that
reason.

A flush whose snapshot is byte-identical to the last one sent emits
NOTHING and advances nothing: `vitals` rewrites the same numbers into
`session` every two seconds, and every one of those used to be a frame.

Slice data is serialized through the same redact/mono filter the
snapshotter uses; conversation content DOES flow here (clients show the
conversation — that is the point), it just never touches disk.

Clients attach with the versions they already hold, and with the `proto`
their `have` claimed — a bundle from before the diff protocol says
nothing, and gets whole slices forever. Detach is idempotent. A slow
client's queue overflows oldest-first at the bus layer; the relay itself
never blocks a publisher.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import fields as dc_fields

from .. import threadguard
from ..remote import priority
from . import diff as diffmod
from . import parts as partsmod
from . import schema
from .bus import MILESTONE, STREAM, URGENT_KINDS

COALESCE_S = 0.1

#: The ring, bounded three ways (design §3.5). Sized from the measured
#: reconnect: a same-boot claim is behind by at most 22 `agents` versions,
#: 33 `session` (p90) and 18 `conversation` (p90), so 128 entries covers
#: every reconnect that is not an absence. Past ten minutes away the slice
#: is re-sent whole, which is the right price for having been gone.
RING_MAX_ENTRIES = 128
RING_MAX_BYTES = 256 * 1024
RING_MAX_AGE_S = 600.0


def _size(frame: dict) -> int:
    """What a frame weighs, for the ring's byte bound. A ring that counted
    entries alone would hold 128 copies of a 200 KB `replace` and be a
    26 MB leak per slice."""
    try:
        return len(json.dumps(frame))
    except (TypeError, ValueError):
        return 0


def _clean(slice_name: str, data: dict) -> dict:
    cls = schema.SLICES.get(slice_name)
    if cls is None:
        return dict(data)
    drop = {f.name for f in dc_fields(cls)
            if f.metadata.get("redact") or f.metadata.get("clock") == "mono"}
    return {k: v for k, v in data.items() if k not in drop}


class _Ring:
    """The patches one slice has emitted, newest last, bounded three ways.

    A ring of PATCHES, not of snapshots: 128 snapshots of `agents` would
    be 128 MB, 128 patches of it are a few hundred KB at most and are
    capped anyway. Replay, not fold — folding `list` ops and `replace`s
    into one composite patch is a second algorithm with its own bugs,
    while replaying N small frames in order is the same client code path
    as a live patch and needs nothing new on either side.
    """

    def __init__(self) -> None:
        self._entries: deque = deque()
        self._bytes = 0

    def add(self, frm: int, version: int, frame: dict, nbytes: int) -> None:
        self._entries.append({"from": frm, "version": version,
                              "frame": frame, "bytes": nbytes,
                              "at": time.monotonic()})
        self._bytes += nbytes
        self._evict()

    def _evict(self) -> None:
        cutoff = time.monotonic() - RING_MAX_AGE_S
        while self._entries and (
                len(self._entries) > RING_MAX_ENTRIES
                or self._bytes > RING_MAX_BYTES
                or self._entries[0]["at"] < cutoff):
            self._bytes -= self._entries.popleft()["bytes"]

    def weigh(self, frames: list[dict]) -> int:
        """What a replay costs, from the sizes already recorded — never by
        re-serializing. A burst minute of one record changing six hundred
        times produces a replay heavier than the slice, and the caller
        needs to know that without paying for the answer."""
        wanted = {id(f) for f in frames}
        return sum(e["bytes"] for e in self._entries if id(e["frame"]) in wanted)

    def since(self, have: int) -> list[dict] | None:
        """The frames that take a client from `have` to the head, or None
        when the ring no longer reaches back that far.

        The chain is contiguous by construction (each entry's `from` is
        the previous entry's `version`), so this is a scan for the entry
        whose `from` is exactly `have` and everything after it. An exact
        match and nothing looser: a client at a version that is not a ring
        boundary cannot be repaired from here without guessing, and the
        caller's answer for that is the slice itself."""
        self._evict()
        out: list[dict] = []
        found = False
        for entry in self._entries:
            if not found and entry["from"] == have:
                found = True
            if found:
                out.append(entry["frame"])
        return out if found else None

    def largest(self, frames: list[dict]) -> int:
        """The heaviest single frame of `frames`, from the recorded sizes
        (never re-serialized) — what the per-frame ceiling is judged on."""
        wanted = {id(f) for f in frames}
        return max((e["bytes"] for e in self._entries
                    if id(e["frame"]) in wanted), default=0)

    def clear(self) -> None:
        self._entries.clear()
        self._bytes = 0

    def __len__(self) -> int:
        return len(self._entries)


class Relay:
    def __init__(self, rt) -> None:
        self._rt = rt
        self._clients: dict[object, dict] = {}   # handle -> {send, versions, proto}
        #: Set by the first `attach` of any kind (window, browser, vscode,
        #: phone) and never cleared. `client_count` is instantaneous, so a
        #: surface blinking out mid-reconnect reads as absent; this doesn't.
        self.ever_attached = False
        #: slice -> (version, data) — the base every shared diff is
        #: computed against, and the head every cursor converges on.
        self._last_sent: dict[str, tuple[int, dict]] = {}
        self._rings: dict[str, _Ring] = {}
        #: Ring replays swapped for the slice in parts because a diff
        #: weighed more than a client's `max_frame` (read by the tests).
        self.oversize_replaced = 0
        self._lock = threading.Lock()
        self._dirty: set[str] = set()
        #: The subset of `_dirty` this flush that a URGENT_KINDS event
        #: made dirty. It is what carries "this is a permission ask, not a
        #: settings change" from the bus, where the kind is known, to the
        #: frame, where it is the only thing a sender can see.
        self._urgent_dirty: set[str] = set()
        self._stream_buf: list[dict] = []
        self._cv = threading.Condition()
        self._stop = False
        self._sub = rt.bus.subscribe("relay", {MILESTONE, STREAM},
                                     self._on_event)
        # Guarded (graceful-failure audit G7): an unhandled exception in
        # `_loop` (a diff or split call raising) used to leave every
        # attached browser frozen on its last state with nothing recording
        # why — `threadguard.guarded` at least names it.
        self._thread = threading.Thread(
            target=lambda: threadguard.guarded(self._loop, label="the relay loop"),
            name="relay", daemon=True)
        self._thread.start()

    # -- clients --------------------------------------------------------------

    def attach(self, send, versions: dict | None = None,
               proto: int = 1) -> object:
        """`send(frame: dict)` must be enqueue-cheap and never raise into us.
        Returns the handle for detach. The catch-up patches for anything
        newer than `versions` are sent synchronously here.

        `proto` is what the client's `have` claimed (state-sync design
        §3.9): 2 means it can apply a diff patch, anything else — including
        the default, which is what a bundle from before this change looks
        like — means it gets whole slices forever. Recorded here and acted
        on in `_flush_locked`."""
        handle, state, _follows, frames = self.attach_for_hello(
            send, versions, proto, inline_small=False)
        for name, data in state.items():
            frames.insert(0, {"type": "patch", "slice": name,
                              "version": self._rt.store.version(name),
                              "data": data})
        for frame in frames:
            self._safe_send(send, frame)
        return handle

    def attach_for_hello(self, send, claimed: dict | None = None,
                         proto: int = 1, inline_small: bool = True,
                         view: dict | None = None,
                         defer_background: bool = False,
                         max_frame: int | None = None,
                         interest: "frozenset[str] | None" = None,
                         tails: "frozenset[str] | None" = None):
        """Attach, and say what the `hello` should carry (design §3.6,
        lazy attach design §9.2, build L6).

        Returns `(handle, state, follows, frames)`:

          state    slices small enough to ride inside the hello
          follows  slices too big for it, named with the version they will
                   have reached once `frames` have landed
          frames   patches to send immediately BEHIND the hello, on the
                   same ordered channel — ring replays where the client is
                   only a little behind, parts where it is not

        One lock for the whole decision, because the alternative is a
        window in which the versions the hello claims and the versions the
        relay thinks this client holds are different numbers.

        Attaching happens here rather than after the hello is queued, for
        the reason the `have` handler has always had: `send_frame` only
        enqueues, so a caller reading the reply off a real socket can
        observe it before this returns. By the time any byte of the hello
        can leave, the attachment it promises already exists.

        `view` is what the client's `have` claimed it is showing (§5.1's
        `{"surface", "entity", "visible"}`, or None). When it is given, a
        slice this client has never held (`held < 0`) that is neither
        tier 1 nor the declared view's own is left alone entirely: no
        inline, no `follows`, no parts — its cursor stays -1, named in
        `root` (computed elsewhere, unaffected by any of this) and
        nothing more, until a later `view` asks for it (`unheld`,
        `PeerSender.pull`). `view is None` — a client that has not
        declared one, including every caller that predates this — gets
        exactly today's behaviour: this only changes what an UNHELD
        slice costs once the server knows what to omit, never what a
        client that has said nothing yet gets.

        A view's BACKGROUND slices (`priority.SURFACE_BACKGROUND`, Home's
        `agents` and `projects`) are wanted too — attached, not lazily
        skipped — because something on every screen still reads them.
        `defer_background=True` (a client with a `PeerSender` in front of
        it) leaves them at -1 here instead, for the caller to `pull` as a
        tier-3 mark: a mark resolves when it reaches the front, against
        the view as it is THEN, so a task the phone has opened since
        lands in part 1. The local socket has no sender and no budget to
        spend, so it gets them here, as before.

        `interest` / `tails` (on-demand remote, design §4): a scoped
        client's slice set and tail labels, as `set_interest` takes them.
        A slice outside `interest` is skipped whatever the client holds —
        no inline, no replay, no parts — and its cursor stays where the
        client claimed it. `None` (every unscoped client) is today's
        behaviour, exactly.
        `max_frame` (a client behind a `PeerSender`) is the ceiling for one
        frame on its channel (`parts.PART_MAX`): a ring diff heavier than
        that is replaced for THIS client by the slice in parts, because a
        diff cannot be cut along its ops without breaking the version
        chain, and one `channel.send` of 208 KB walls aiortc's single
        outbound queue for every channel (C6). `None` — the local socket —
        keeps the diff as it is.
        """
        handle = object()
        known = dict(claimed or {})
        proto = int(proto or 1)
        state: dict[str, dict] = {}
        follows: dict[str, int] = {}
        frames: list[dict] = []
        view_slices: frozenset[str] = (
            frozenset(priority.SURFACE_SLICES.get(view.get("surface"), ()))
            if view else frozenset())
        background: frozenset[str] = (
            frozenset(priority.SURFACE_BACKGROUND.get(view.get("surface"), ()))
            if view else frozenset())
        wanted = (priority.TIER1_SLICES | view_slices
                  | (frozenset() if defer_background else background)
                  ) if view and interest is None else None
        view_entity = view.get("entity") if view else None
        with self._lock:
            self._clients[handle] = {"send": send, "versions": known,
                                     "proto": proto, "max_frame": max_frame,
                                     "interest": interest, "tails": tails}
            self.ever_attached = True
            for name in self._rt.store.names():
                held = known.get(name, -1)
                head = self._advance_base_locked(name)
                if interest is not None and name not in interest:
                    known[name] = held      # the cursor stays a boundary
                    continue
                if held >= head:
                    known[name] = held
                    continue
                if wanted is not None and held < 0 and name not in wanted:
                    known[name] = -1
                    continue
                data = self._last_sent[name][1]
                # Behind by a little and the ring reaches back that far:
                # the missed frames, which is typically a few hundred
                # bytes where the slice is a megabyte. This is the whole
                # reconnect win — a same-boot claim is behind by a median
                # of 0 `agents` versions and 5 `session` ones.
                ring = self._rings.get(name)
                replay = (ring.since(held)
                          if proto >= 2 and held >= 0 and ring is not None
                          else None)
                if (replay is not None
                        and ring.weigh(replay) < _size({"data": data})
                        and not self._over(ring, replay, max_frame)):
                    frames.extend(replay)
                elif inline_small and not partsmod.too_big(data):
                    state[name] = data
                else:
                    if inline_small:
                        follows[name] = head
                    frames.extend(partsmod.split(
                        name, head, data,
                        entity=view_entity if name in view_slices else None))
                known[name] = head
        return handle, state, follows, frames

    def _over(self, ring: "_Ring", replay: list[dict],
              max_frame: int | None) -> bool:
        """Does any frame of `replay` exceed the client's per-frame
        ceiling? Counted, so the stat shows how often the safety net fires."""
        if max_frame is None or ring.largest(replay) <= max_frame:
            return False
        self.oversize_replaced += 1
        return True

    def set_interest(self, handle: object,
                     slices: "frozenset[str] | None",
                     tails: "frozenset[str] | None") -> dict[str, int]:
        """Replace this client's interest (on-demand remote, design §2.2).

        `slices` None means every slice; a set means exactly those, the
        caller having unioned in its always-on ones. `tails` likewise for
        `tail` stream frames, by label; other stream kinds are never
        filtered here. Out-of-interest slices are skipped by
        `_flush_locked` WITHOUT moving the cursor, so the cursor invariant
        holds: it stays at a boundary the client really holds, and on
        re-entry `since()` yields the missed diffs while the ring still
        reaches it, the whole slice once it has been evicted.

        Returns `{slice: cursor}` for the slices newly in interest whose
        cursor is behind the head, for the caller to catch up
        (`PeerSender._mark_slice(name, cursor)`); the relay does not send
        them itself, because a sender-fronted client must have them paced
        and tiered. Empty for an unknown handle."""
        with self._lock:
            client = self._clients.get(handle)
            if client is None:
                return []
            before = client.get("interest")
            client["interest"] = slices
            client["tails"] = tails
            behind: dict[str, int] = {}
            for name in sorted(self._rt.store.names()):
                if slices is not None and name not in slices:
                    continue
                if before is None or name in before:
                    continue        # it was already in interest
                head = self._advance_base_locked(name)
                cursor = client["versions"].get(name, -1)
                if cursor < head:
                    behind[name] = cursor
            return behind

    def unheld(self, handle: object, names) -> list[str]:
        """Which of `names` this client has never been sent (lazy attach,
        design §9.2) — read-only, moves nothing. `PeerSender.pull`'s
        belt: a slice whose cursor is a real version, even a stale one,
        is left to the ordinary tier machinery instead of being re-sent
        whole just because a `view` happened to name it."""
        with self._lock:
            client = self._clients.get(handle)
            if client is None:
                return []
            return [n for n in names if client["versions"].get(n, -1) < 0]

    def _advance_base_locked(self, name: str, urgent: bool = False) -> int:
        """Bring `_last_sent[name]` up to the store's current version,
        recording the diff in the ring on the way, and return that
        version. Call with `_lock` held.

        This is what keeps the invariant in the module docstring true. The
        base has to move for a newly-attached client (it must be told the
        CURRENT state, not the last one somebody else was sent), and every
        other client's cursor has to stay reachable from the ring when it
        does — so the step is recorded rather than jumped.
        """
        data, version = self._rt.snapshot(name)
        cleaned = _clean(name, data)
        previous = self._last_sent.get(name)
        if previous is None:
            self._last_sent[name] = (version, cleaned)
            return version
        base_version, base_data = previous
        if version == base_version:
            return base_version
        sections = diffmod.diff(base_data, cleaned)
        if sections is None:
            # The version moved and the content did not. Nothing goes on
            # the wire and NOTHING advances — advancing the base here
            # would leave every attached cursor naming a version no ring
            # entry starts from, which is the one way this protocol
            # corrupts a screen rather than merely lagging.
            return base_version
        if sections == diffmod.FULL:
            self._last_sent[name] = (version, cleaned)
            self._rings.pop(name, None)
            return version
        frame = {"type": "patch", "slice": name,
                 "from": base_version, "version": version, **sections}
        if urgent:
            # Stamped once, at construction, BEFORE the ring takes it: the
            # ring holds this dict by reference, so a replay served later
            # to a reconnecting client still says urgent. `PeerSender`
            # reads exactly this key (remote/sender.py:272) and had no
            # other way to tell a permission ask from a settings change.
            frame["urgent"] = True
        self._rings.setdefault(name, _Ring()).add(
            base_version, version, frame, _size(frame))
        self._last_sent[name] = (version, cleaned)
        return version

    def _catchup_locked(self, name: str, held: int, proto: int,
                        entity: str | None = None,
                        max_frame: int | None = None) -> list[dict]:
        """The frames that take a client from `held` to the head of `name`.

        The ring where it reaches back that far, the slice (in parts) where
        it does not — and the slice ALSO when the replay would weigh more
        than the slice does, which is what a burst minute of one record
        changing six hundred times produces. Call with `_lock` held; the
        caller is responsible for moving the cursor.

        `entity`, when given, only ever reaches a full-slice `split()`
        call (design §5.3, build L6): a ring replay is already the
        record that changed, so there is nothing to focus.
        """
        head = self._advance_base_locked(name)
        data = self._last_sent[name][1]
        if proto < 2 or held < 0 or held >= head:
            return (partsmod.split(name, head, data, entity=entity)
                    if held < head else [])
        ring = self._rings.get(name)
        replay = ring.since(held) if ring is not None else None
        if replay is None:
            return partsmod.split(name, head, data, entity=entity)
        if not replay:
            return []
        if (ring.weigh(replay) >= _size({"data": data})
                or self._over(ring, replay, max_frame)):
            # Repairing from the history costs more than telling the truth
            # once. The design's §4.2 promise — "ten queued changes to
            # `agents` become one diff" — cashes out here, as one slice
            # rather than one diff, because the relay keeps no snapshot
            # older than the head to diff against.
            return partsmod.split(name, head, data, entity=entity)
        return replay

    def frames_for(self, handle: object, name: str, have: int,
                   entity: str | None = None) -> list[dict]:
        """Resolve a sender's collapsed dirty mark (design §4.2), or a
        `PeerSender.pull` for an unheld slice (design §9.2, `have` is -1).

        The one seam between the relay and `vori/remote/sender.py`: the
        sender holds frames back when the link is behind, and when it
        finally has budget it asks here — so what goes out is what the
        client needs NOW, not the history of how the slice got here. The
        cursor moves on the way out, so this is not idempotent and is only
        ever called by the sender that holds the queue.
        """
        with self._lock:
            client = self._clients.get(handle)
            if client is None or name not in self._rt.store.names():
                return []
            if have < 0:
                # A pull (have -1) that waited in the queue while the
                # slice changed: `_flush_locked` already sent this client
                # the whole slice and moved its cursor. Catch up from
                # there — answering -1 again would send the whole slice a
                # second time (Home's deferred `agents`, ~800 KB).
                have = client["versions"].get(name, -1)
            frames = self._catchup_locked(name, have, client["proto"],
                                          entity=entity,
                                          max_frame=client.get("max_frame"))
            if frames:
                client["versions"][name] = self._last_sent[name][0]
            return frames

    def sync(self, handle: object, name: str, have: int) -> None:
        """"I am behind on exactly this slice" (design §3.3).

        Never re-attaches, never touches another slice, never resets
        anything — that is what a second `have` is for, and it is now the
        only path that claims nothing. The answer is the missed frames
        when the ring still covers the claim and the slice itself when it
        does not, which is the correct price for having been away.

        Computes and sends immediately, unconditionally — which is
        exactly right for the desktop socket path (design §13: "no window
        or budget… none of this applies to it") and exactly wrong for a
        remote peer with a `PeerSender` in front of it, where two `sync`s
        for one slice would queue two full copies whenever the ring
        doesn't cover the claim (`partsmod.split()` frames carry no
        `from`, so `PeerSender.submit` could never collapse them). That
        case is `server.py`'s to catch (design §7, build L9): a client
        with a `sender` never reaches this method at all — it submits a
        `sync` frame the sender turns into a mark instead, resolved once
        at dequeue via the resolver already wired by `have`'s handler.
        """
        with self._lock:
            client = self._clients.get(handle)
            if client is None or name not in self._rt.store.names():
                return
            frames = self._catchup_locked(name, have, client["proto"],
                                          max_frame=client.get("max_frame"))
            client["versions"][name] = self._last_sent[name][0]
            send = client["send"]
        for frame in frames:
            self._safe_send(send, frame)

    def detach(self, handle: object) -> None:
        with self._lock:
            self._clients.pop(handle, None)

    def broadcast(self, frame: dict) -> None:
        """One frame to every attached client, outside the diff pipeline —
        for updates that are neither a slice patch nor a stream event.
        `attach_registry` uses this (windows sign-in diagnosis, "Fix
        direction"): a surface wired in after a client's `hello` already
        went out — `account`, `shell`, the avatar block — otherwise stays
        invisible to that client until it reconnects."""
        with self._lock:
            sends = [c["send"] for c in self._clients.values()]
        for send in sends:
            self._safe_send(send, frame)

    def client_count(self) -> int:
        """How many browsers are attached right now. One websocket per open
        page, attached on `have` and dropped in the handler's finally, so
        this is a live count rather than "was one ever here" — which is
        what the screen manager needs to decide whether the scratchpad is a
        surface it can actually put something on."""
        with self._lock:
            return len(self._clients)

    def _safe_send(self, send, frame: dict) -> None:
        try:
            send(frame)
        except Exception:
            pass    # a broken client is the server's cleanup problem

    # -- intake ---------------------------------------------------------------

    def _on_event(self, ev) -> None:
        if ev.cls == STREAM:
            with self._cv:
                self._stream_buf.append({"type": "stream", "kind": ev.kind,
                                         "payload": ev.payload})
                self._cv.notify()
            return
        with self._cv:
            self._dirty.add(ev.slice)
            if ev.kind in URGENT_KINDS:
                self._urgent_dirty.add(ev.slice)
                self._flush_locked()     # jumps the window
            self._cv.notify()

    # -- the pump -------------------------------------------------------------

    def _loop(self) -> None:
        while True:
            with self._cv:
                while not self._dirty and not self._stream_buf and not self._stop:
                    self._cv.wait()
                if self._stop:
                    return
            time.sleep(COALESCE_S)
            with self._cv:
                self._flush_locked()

    def _flush_locked(self) -> None:
        dirty, self._dirty = self._dirty, set()
        urgent, self._urgent_dirty = self._urgent_dirty, set()
        streams, self._stream_buf = self._stream_buf, []
        outbound: list[tuple[object, list[dict]]] = []
        with self._lock:
            if not self._clients:
                return
            # ONE diff per dirty slice, here, shared by everyone attached.
            # Not per client (N × the cost of diffing a megabyte for the
            # same answer) and not by the writers (the store records
            # nothing about what changed, and a writer that touched two
            # records in one `update` would ship one).
            moved: list[tuple[str, int, int]] = []
            for name in sorted(dirty):
                before = self._last_sent.get(name)
                head = self._advance_base_locked(name, name in urgent)
                base_version = before[0] if before is not None else -1
                if head != base_version:
                    moved.append((name, base_version, head))
            for handle, c in list(self._clients.items()):
                frames: list[dict] = []
                interest = c.get("interest")
                for name, base_version, head in moved:
                    if interest is not None and name not in interest:
                        continue            # the cursor stays put
                    cursor = c["versions"].get(name, -1)
                    if cursor >= head:
                        continue
                    ring = self._rings.get(name)
                    replay = (ring.since(cursor)
                              if ring is not None and c["proto"] >= 2
                              and cursor >= 0 else None)
                    if replay is not None and self._over(
                            ring, replay, c.get("max_frame")):
                        replay = None       # the slice in parts, below
                    if replay is not None:
                        frames.extend(replay)
                    else:
                        # A legacy client, or one whose cursor the ring no
                        # longer reaches. Either way it gets the slice, in
                        # parts if it is large — and its cursor lands on
                        # the head, which is a ring boundary, so this is
                        # the LAST full slice it needs.
                        parts = partsmod.split(
                            name, head, self._last_sent[name][1])
                        if name in urgent:
                            # No diff frame existed to stamp: this client
                            # is getting the whole slice instead. It still
                            # has to jump the queue, or the one client too
                            # far behind to repair is the one whose
                            # permission ask waits out a megabyte.
                            for part in parts:
                                part["urgent"] = True
                        frames.extend(parts)
                    c["versions"][name] = head
                tails = c.get("tails")
                if tails is None:
                    frames.extend(streams)
                else:
                    frames.extend(
                        f for f in streams
                        if f.get("kind") != "tail"
                        or (f.get("payload") or {}).get("label") in tails)
                if frames:
                    outbound.append((c["send"], frames))
        for send, frames in outbound:
            for frame in frames:
                self._safe_send(send, frame)

    def publish_stream(self, kind: str, payload: dict) -> None:
        """A relay-local stream channel (the level feed) — same pipe, no bus
        round-trip, still coalesced with everything else."""
        with self._cv:
            self._stream_buf.append({"type": "stream", "kind": kind,
                                     "payload": payload})
            self._cv.notify()

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify()
        self._sub.stop()
