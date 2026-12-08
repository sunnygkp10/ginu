"""The outbound sender to one paired phone (state-sync design §4.3).

The problem it exists for, one level below "state crowds out audio":

Audio is an RTP track and the data channel is SCTP, but both are DTLS
payloads on ONE candidate pair, one UDP socket, one TURN allocation. The
Mac's software never queues audio behind state — aiortc writes each RTP
packet straight to the DTLS transport — so priority cannot be expressed
to the network at all. The only control the Mac has over audio quality on
a relay path is HOW MUCH NON-AUDIO IT OFFERS. Enforcement is not sending.

And within the data channel, size is the whole of the fairness problem: a
message is chunked whole into SCTP's outbound queue and
`_data_channel_flush` will not take the next message off any channel
until the previous message's chunks have all been transmitted once. A
1.45 MB hello is 1,210 chunks; at 40 KB/s that is 36 seconds during which
a pong cannot leave the Mac.

So: two classes and a window.

  control   pong, ack, result, hello, the urgent kinds (permission_ask,
            error, session_drop) — but only up to CFG.CTL_MAX bytes.
            Never waits on anything. Goes out on the unreliable
            `vori-ctl` channel when the phone opened one, and on the
            bulk channel when it did not.
  bulk      everything else, PLUS any of the control-shaped frames above
            once they exceed CTL_MAX. Held behind a window of
            CFG.REMOTE_BULK_WINDOW_BYTES and, on a relay pair, a token
            bucket of CFG.REMOTE_BULK_KBPS_RELAY.
And one lane between them (phone UI lag, fix F1):

  live      diffs for `priority.LIVE_SLICES` — `session` (the mic,
            speaker and pause icons) and `conversation` (the transcript,
            partial words). Collapsed per slice exactly as bulk marks
            are. Drains before any bulk item, promoted or not, without
            waiting on the window or the bucket; its bytes are charged to
            the bucket afterwards as DEBT, so a relay pair is still
            budgeted overall. Two guards keep it honest: an item whose
            frames weigh more than `PART_MAX` falls back to the head of
            bulk (the lane must never wall the channel), and an item waits
            while bulk still holds an earlier frame for the same slice (or
            an oversized hello) — overtaking those would hand the phone a
            diff from a version it does not hold yet, which it repairs
            with a `sync` round trip instead of painting.
Before this lane existed a mute echo or a partial word queued in tier 1
behind every `follows` part of a fresh connect, at the ~8 KB/s the window
allows — 98-144 s measured on the phone.

And one lossy lane beside them (fix F3):

  stream    the `level` meter and the `pairing` block. Latest value only,
            per kind, throttled by its own interval and timer. Never in
            the bulk FIFO, never behind the window; charged to the bucket
            as debt like the live lane. Drains after the live lane — the
            meter does not outrank the transcript.

Within bulk every item has a tier (fix F3, `_tier`): a slice's patches —
diffs and full-slice parts alike — take the slice's tier from
`priority.tier_for`; `ack`/`result` parts and other un-sliced replies are
tier 2; only an oversized `hello` or urgent frame is tier 1 by type.
Nothing falls into tier 1 by default any more, and a starved tier-3 item
is promoted INTO tier 2, never above tier 1 or the live lane.

A frame's class is decided by type AND size (remote-state-transport
design §6.1): the 24th's stalls were 1.88 MB `archived_list`/`history_list`
replies going out as `ack`, unsplit and unbudgeted, because "ack" alone
was enough to skip the window. An oversized ack or result is no longer
allowed to walk past the window as if it weighed nothing — and, for a
client whose `have` claimed `proto >= 3`, `vori/state/server.py` splits it
into parts before it ever reaches `submit` (design §6.2, build L3), so
what lands here is ordinary `PART_MAX`-sized bulk, the same as a split
patch. A proto-2-or-earlier client still gets the whole frame in one
piece; this module does not know or care which — it only ever sees
whatever `send_frame` handed it.

Nothing is ever DROPPED once emitted — that would break the diff chain
and create gaps to repair. What happens under pressure is that patches
for the same slice collapse into a MARK, resolved at dequeue time against
the relay's ring, so a client that fell behind gets one current answer
instead of the history of how it got there.

Threading: every method here runs on the peer's event loop thread.
`_RemotePeerClient.send_frame` marshals with `call_soon_threadsafe` from
whatever thread the relay or an act handler is on, exactly as it did when
it called `peer.send` directly. There are no locks here on purpose.
"""

from __future__ import annotations

import json
import time
from collections import deque
from typing import Callable

from ..config import CFG
from ..state.parts import PART_MAX
from ..state import log as state_log
from . import log
from . import priority

#: Frame types that must never WAIT behind bulk — PROVIDED they are also
#: no bigger than `CFG.CTL_MAX` (see `submit`). `hello` is here because
#: the handshake it answers is the client's whole idea of what the server
#: holds, and everything else it will be sent is ordered behind it. A
#: frame of one of these types that is over `CTL_MAX` is bulk instead:
#: an `ack`/`result` for an act like `archived_list` can be well over a
#: megabyte, and nothing that size gets to skip the window.
CONTROL_TYPES = frozenset({"pong", "ack", "result", "hello", "error",
                           "want_ack"})

#: Frame types that may ride the UNRELIABLE `vori-ctl` channel. A much
#: shorter list than the one above and deliberately so: control class is
#: about latency, this is about what survives being lost. A pong lost is
#: one miss out of six; an `ack` lost is an act that never reports, and a
#: `hello` lost is a client that never syncs. Acts, acks, queries, results
#: and shell bytes stay on the ordered, reliable bulk channel.
CTL_TYPES = frozenset({"pong"})

#: Stream kinds that are re-published often enough that a stale one is
#: worth dropping rather than queueing: the level meter and the pairing
#: block both go out every 83 ms, and a late one is a lie about now. They
#: are also the streams that may ride `ctl`.
LOSSY_STREAMS = frozenset({"level", "pairing"})


def _ctl_ok(frame: dict) -> bool:
    if frame.get("type") in CTL_TYPES:
        return True
    return (frame.get("type") == "stream"
            and frame.get("kind") in LOSSY_STREAMS)


def _size(frame: dict) -> int:
    try:
        return len(json.dumps(frame))
    except (TypeError, ValueError):
        return 0


def _offer_key(frame: dict) -> str:
    """`slice:<name>` for a patch, `tail:<label>` for an agent tail line,
    otherwise `state_log.meter_key` (stream kind or frame type)."""
    try:
        kind = frame.get("type")
        if kind == "patch" and frame.get("slice"):
            return f"slice:{frame['slice']}"
        if kind == "stream" and frame.get("kind") == "tail":
            return f"tail:{(frame.get('payload') or {}).get('label', '?')}"
    except Exception:
        pass
    return state_log.meter_key(frame)


class _Bucket:
    """A token bucket in bytes per second. Rate 0 means unlimited, which
    is what a direct candidate pair gets — there is no policer on that
    path and inventing one would only make the good case worse."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self.rate = 0.0
        self._tokens = 0.0
        self._at = clock()

    def set_rate(self, rate: float) -> None:
        self._fill()
        self.rate = max(0.0, float(rate))
        # A bucket that has just been given a rate starts full enough for
        # one frame, so a link that goes quiet and then has one small
        # patch to send does not wait a second for permission.
        self._tokens = min(self._tokens, self.rate) if self.rate else 0.0

    def _fill(self) -> None:
        now = self._clock()
        if self.rate:
            self._tokens = min(self.rate, self._tokens + (now - self._at) * self.rate)
        self._at = now

    def allows(self, nbytes: int) -> bool:
        """Whether `nbytes` may leave right now.

        Clamped at `self.rate`, the bucket's own capacity: an `nbytes`
        above that could never be saved up for, so the gate is "the bucket
        is as full as it will ever get" instead of a permanent stall.
        This clamp used to be the ENTIRE admission rule for a bulk item —
        every part was `PART_MAX`, always bigger than the bucket, so this
        was the only branch that ever fired, and it fires at full capacity
        regardless of how much bigger than capacity `nbytes` is. That is
        what let a 48 KB part leave in one `channel.send()` the instant the
        bucket topped up (remote audio starvation analysis B1). The real
        fix is the caller: `PeerSender._pump` now asks this for at most
        `CFG.REMOTE_BULK_BURST_BYTES` at a time, so `nbytes` is ordinarily
        well under `self.rate` and this clamp is back to being the safety
        valve it reads as, for the one case that cannot be chunked smaller
        — a single frame over the burst ceiling because it is already at
        `PART_MAX`.
        """
        if not self.rate:
            return True
        self._fill()
        return self._tokens >= min(nbytes, self.rate)

    def take(self, nbytes: int) -> None:
        if not self.rate:
            return
        self._fill()
        self._tokens = max(0.0, self._tokens - nbytes)

    def charge(self, nbytes: int) -> None:
        """Bytes that left WITHOUT asking (the live lane), paid for after
        the fact. Unlike `take` this may drive the bucket below zero: the
        debt is what makes bulk wait its turn afterwards, so the pair's
        total stays within the rate even though the live lane never waited
        on it. Unbounded on purpose — a cap would let live traffic exceed
        the budget for free."""
        if not self.rate:
            return
        self._fill()
        self._tokens -= nbytes

    def wait_s(self, nbytes: int) -> float:
        if not self.rate:
            return 0.0
        self._fill()
        deficit = min(nbytes, self.rate) - self._tokens
        return max(0.0, deficit / self.rate) if deficit > 0 else 0.0


class PeerSender:
    """One phone's outbound queue. See the module docstring.

    `send_bulk(frame) -> bool` and `send_ctl(frame) -> bool` put a frame on
    the wire and report whether the channel took it. `resolve(slice, have)
    -> list[frame]` turns a collapsed mark back into frames (the relay's
    ring, or the slice in parts) — `resolve(slice, have, entity)`, the
    three-argument form, only for a `pull()`-created mark (build L6).
    `buffered()` is the bulk channel's
    `bufferedAmount` or None — used ONLY by the interim ack rule below,
    because on aiortc that number is decremented at chunking time and is
    not a backpressure signal.
    """

    def __init__(self, send_bulk, send_ctl=None, resolve=None,
                 schedule=None, clock: Callable[[], float] = time.monotonic,
                 buffered=None, ctl_alive=None, reopen=None,
                 chunks=None, wedge=None, drop=None) -> None:
        self._send_bulk = send_bulk
        self._send_ctl = send_ctl
        self._resolve = resolve
        self._schedule = schedule
        self._clock = clock
        self._buffered = buffered
        #: state-sync T13, both optional. `ctl_alive()` answers whether the
        #: phone's control-channel pings are still arriving — see
        #: `_check_stuck` for why that clause exists. `reopen()` is what
        #: the Mac does about a wedged stream once detected: closing its
        #: own end of the bulk channel, never a direct `createDataChannel`
        #: from this side (see `MacPeer.reopen_bulk_channel`'s docstring
        #: for why). Neither is wired means the detector is off, which is
        #: what every caller before T13 gets.
        self._ctl_alive = ctl_alive
        self._reopen = reopen
        #: design §9.3, build L10: `chunks()` answers how many SCTP chunks
        #: aiortc is still holding (`MacPeer.chunks`, the same number the
        #: controller's `peer_backlog` row logs), or None with nothing
        #: wired. Chunks still in flight is proof the association is
        #: draining, not wedged — on the 24th every `bulk_stuck` row had
        #: chunks in the hundreds, so `_check_stuck` stands down while this
        #: reads positive rather than closing a channel that is busy.
        self._chunks = chunks
        #: SCTP wedge detector (chat freeze). `wedge()` answers
        #: `(cwnd, flight, chunks)` from the association or None; `drop()`
        #: gives up on the peer when `reopen()` could not get through.
        #: Unlike `_check_stuck` this does not need queued bulk or live ctl
        #: pings: a wedged association starves ctl too.
        self._wedge = wedge
        self._drop = drop
        self._wedge_sig: tuple | None = None
        self._wedge_since = 0.0
        self._wedge_reopened_at: float | None = None
        self._last_progress_at = clock()
        self._control: deque = deque()
        #: The live lane (see the module docstring): queue items shaped
        #: exactly like bulk slice items, for `priority.LIVE_SLICES` only.
        self._live: deque = deque()
        self._bulk: deque = deque()
        #: slice -> the queue item currently standing for it, so a second
        #: patch for the same slice collapses onto the first rather than
        #: queueing behind it.
        self._marks: dict[str, dict] = {}
        self._sent = 0
        self._acked = 0
        #: (clock, cumulative acked bytes) at each ack that made progress,
        #: newest last, trimmed to `DRAIN_WINDOW_S`. The REAL drain rate
        #: (fix F8): what the phone actually took, not what the bucket
        #: would have allowed — the bucket is 0 (unlimited) on a direct
        #: pair and 3x too generous on a relay with a full window.
        self._ack_samples: deque = deque()
        self._tick_armed = False
        #: F9: what actually leaves for
        #: the phone, counted per stream at `_emit` — after collapsing,
        #: dropping and splitting, which `send_frame`'s offered-bytes meter
        #: cannot see. A `state.log.ByteMeter` set by `state/server.py`;
        #: None (a bare sender in a unit test) counts nothing.
        self.wire_meter = None
        #: Seconds each live item waited from arriving to leaving, since
        #: the last `live_latency` row (flushed from the 1 Hz tick).
        self._live_waits: list[float] = []
        self._live_wait_since = clock()
        self._last_send_at = 0.0
        self._bucket = _Bucket(clock)
        self._pair = "direct"
        self._armed = False
        self._pumping = False
        #: The client's last declared `view` (design §5.1) — surface,
        #: optional entity, visible — or None before one has arrived
        #: (a proto-2 client, or a proto-3 one that has not sent it yet).
        #: `priority.tier_for` is the only reader; nothing here re-homes a
        #: queued item when it changes (see `set_view`).
        self._view: dict | None = None
        #: A scoped client's tails, `{label: "focus" | "prefetch"}` from its
        #: last `want` (design §2.4) — or None for every other client, whose
        #: tails are tiered off `_view`.entity as before. See `set_want_tails`.
        self._tail_prio: dict[str, str] | None = None
        #: The clock reading the last time a tier-3 (off-screen) mark was
        #: RESOLVED — not merely sent; a mark already in flight keeps
        #: draining its remaining instalments regardless of this. `-inf`
        #: so the very first tier-3 resolve is never held for a rate limit
        #: that has nothing to measure yet.
        self._last_tier3_at = float("-inf")
        #: design §4/§7, build L9: the clock reading the last time a lossy
        #: stream (`level`, `pairing`) was actually admitted to `pump()`,
        #: keyed by `stream:<kind>` — read only while `vori-ctl` is absent,
        #: since that is the only path 12 Hz would otherwise walk straight
        #: onto the FIFO unthrottled.
        self._stream_last_at: dict[str, float] = {}
        #: The lossy stream lane (fix F3): `stream:<kind>` -> the latest
        #: frame not yet sent. Never part of `self._bulk`.
        self._streams: dict[str, dict] = {}
        self._streams_armed = False
        self._pairing_empty_sent = False
        # adaptive state (T9)
        self._conceal: deque = deque(maxlen=3)
        self._low_since: float | None = None
        self._kbps_cap = 0.0
        #: design §3.4: once the Mac's own RTP loss has reported at least
        #: one sample for this peer, it is the loss loop's PRIMARY input
        #: forever after — `note_conceal` (the phone's self-report) drops
        #: back to being the fallback for a peer that never gets one, not
        #: a second vote every tick.
        self._rtp_loss_seen = False
        #: design §3.2: the mouth/mute facts behind the row currently in
        #: force — speaking start/stop and a mute door flipping are the
        #: only writers (`set_row`), so this is never polled. Starts at
        #: "voice, quiet" (R2): the common case, and the safest default
        #: for a peer whose session has not reported anything yet — it
        #: still earns its way up rather than opening at R5's ceiling.
        self._row = {"speaking": False, "speaker_muted": False,
                     "mic_muted": False}
        self.set_link("direct")
        #: Counters for the report a post-mortem reads.
        self.stats = {"control": 0, "live": 0, "live_to_bulk": 0,
                      "stream": 0, "promoted": 0,
                      "bulk": 0, "collapsed": 0, "stalled": 0,
                      "bulk_stuck": 0, "sctp_wedged": 0, "sctp_dropped": 0}
        #: Offered bytes and frames per key since the last minute row:
        #: `slice:<name>`, `tail:<label>`, else the frame's own type. What
        #: this sender put on the wire, not what the phone acked.
        self.key_bytes: dict[str, list[int]] = {}
        self._key_bytes_since = clock()

    def set_resolver(self, resolve) -> None:
        """Installed by the `have` handler once this connection holds a
        relay handle: `(slice, have) -> [frame, …]`. Cleared when the
        connection goes, because a stale handle resolves to nothing and
        would quietly stop repairing anything."""
        self._resolve = resolve

    def set_view(self, surface: str, entity: str | None, visible: bool) -> None:
        """The client just declared what it is showing (design §5.1/§8.2).

        This only changes what `_tier` ANSWERS for a slice from now on —
        it never touches `self._bulk` or `self._marks`. A mark already
        queued keeps its place; the next `_pump()` (called here,
        immediately, so a switch to a surface whose mark is already
        waiting starts leaving on this tick rather than the next timer)
        simply weighs it against the new view when picking what to send
        next. That is what makes "set_view never re-homes an existing
        mark" true by construction rather than by a special case."""
        self._view = {"surface": surface, "entity": entity, "visible": bool(visible)}
        self.pump()

    def set_want_tails(self, tails) -> None:
        """The scoped client's tails changed: `[(label, prio)]`, already
        trimmed to `REMOTE_TAIL_SUBS_MAX` by the caller. `_tier` reads this
        for a tail frame and for an `agent.tail` reply, instead of
        `view.entity`. A tail already queued for a label that fell out of
        the want is dropped — the client stopped asking for it, and the
        relay stops forwarding it from here on."""
        self._tail_prio = {label: prio for label, prio in tails}
        for item in [it for it in self._bulk
                     if it.get("tail_label") is not None
                     and it["tail_label"] not in self._tail_prio]:
            self._remove_bulk(item)
        self.pump()

    def tail_prio(self, label: str) -> str | None:
        """`focus`, `prefetch`, or None (not wanted / unscoped)."""
        return (self._tail_prio or {}).get(label)

    def pull(self, slice_name: str, entity: str | None = None) -> None:
        """Ask for the whole of a slice this connection has never held
        (lazy attach, design §9.2, build L6) — the first `view` that
        names a surface owning a slice the hello left at `-1` (never
        sent). `server.py`'s `view` handler is the only caller, and only
        after checking `Relay.unheld` first, so this only ever queues for
        a slice genuinely never sent to this client.

        `have=-1` is what makes `Relay._catchup_locked` answer the whole
        slice rather than a diff — there is nothing to diff FROM. See
        `_mark_slice` for the no-op-when-already-queued rule this shares
        with `sync` (design §7, build L9).
        """
        self._mark_slice(slice_name, -1, entity)

    def _mark_slice(self, slice_name: str, have: int,
                    entity: str | None = None) -> None:
        """Queue a whole-slice-or-catch-up want as a MARK, resolved later
        against the relay's ring or the slice itself — `pull`'s pattern
        (build L6), generalized to any `have` (design §7's `sync`-as-mark,
        build L9): `server.py`'s `sync` handler, for a client with a
        sender, submits a `{"type": "sync", "slice", "have"}` frame here
        instead of calling `Relay.sync` (which still answers the desktop
        socket path directly — design §13, no sender in front of it).

        A no-op if something is already queued for the slice: a mark
        already in flight (or already resolved and still draining) gets
        there on its own, and replacing it would only reset its place in
        line or re-ask the resolver for an answer already on its way —
        which is what makes two `sync`s for one slice cost one resolve.
        """
        queued = self._marks.get(slice_name)
        if queued is not None:
            # The one thing a repeat may change: which record leads the
            # whole slice when this mark resolves. Home's detail popup
            # names a task after the hello already queued `agents` (build
            # L6). Place in
            # line is untouched, and a mark already resolved is past
            # focusing.
            if entity is not None and "resolved" not in queued \
                    and queued.get("have") == -1 and have == -1:
                queued["entity"] = entity
            return
        item = {"slice": slice_name, "have": have, "frame": None, "mark": True,
                "entity": entity, "marked_at": self._clock()}
        self._marks[slice_name] = item
        # A `sync` for a live slice is the phone reporting a gap in exactly
        # the state it is watching — it rides the live lane too. If the
        # answer turns out to be the slice in parts, `_drain_live` sends
        # it to the head of bulk instead.
        self._lane(slice_name).append(item)
        self.pump()

    def _lane(self, slice_name: str) -> deque:
        return self._live if slice_name in priority.LIVE_SLICES else self._bulk

    def set_ctl(self, send_ctl) -> None:
        """The phone opened (or lost) its `vori-ctl` channel. `None` means
        everything rides bulk, which is exactly what an old bundle gets."""
        self._send_ctl = send_ctl

    # -- link and budget ------------------------------------------------------

    def set_link(self, pair: str) -> None:
        """`relay` or anything else (host/prflx/srflx are all direct for
        this purpose). The phone reports it once a second on `ctl`."""
        pair = "relay" if pair == "relay" else "direct"
        if pair == self._pair and self._kbps_cap:
            return
        self._pair = pair
        if pair == "relay":
            # design §3.2: "`set_link("relay")` should start the bucket at
            # R1's 24 and let the loop climb; R1 is the only row whose
            # number was measured" — the ACTUAL rate always starts there,
            # unconditionally, however quiet the last known row was. The
            # CEILING is `_apply_row`'s to set, from whatever mouth/mute
            # facts `set_row` last reported (or the R2 default, for a
            # link that came up before any of them have).
            self._kbps_cap = CFG.REMOTE_BULK_KBPS_RELAY
            self._bucket.set_rate(self._kbps_cap * 1024)
            self._apply_row()
        else:
            self._kbps_cap = CFG.REMOTE_BULK_KBPS_DIRECT
            self._bucket.set_rate(self._kbps_cap * 1024)
        self._conceal.clear()
        self._low_since = None

    def set_row(self, *, speaking: bool, speaker_muted: bool,
                mic_muted: bool) -> None:
        """Which of the budget rows applies right now (design §3.2), from
        the Mac's own mouth/mute facts — `mouth.is_speaking`,
        `session.speaker_muted`, `session.mic_muted`. Called at the
        moment one of them CHANGES, never polled: "a budget that only
        re-reads the row on the next 1 s tick would let a 36 KB/s
        instalment land on top of the first syllable."

        R3 (listening only — speaker on, mic muted) needs no case of its
        own: its own row is "R1 while speaking, else R2", which is
        exactly what R1/R2's rule already answers from `speaking` and
        `speaker_muted` alone, regardless of `mic_muted`. R6 (phone
        hidden) is a tiering change, not a ceiling change ("as the row
        above") — outside this method; see the module's build notes.
        """
        self._row = {"speaking": bool(speaking),
                     "speaker_muted": bool(speaker_muted),
                     "mic_muted": bool(mic_muted)}
        self._apply_row()

    def _apply_row(self) -> None:
        """Recompute the ceiling from `self._row` and, only on a relay
        pair, act on it. A direct pair has no policer to live within, so
        rows are meaningless there and left untouched (`_kbps_cap` stays
        `REMOTE_BULK_KBPS_DIRECT`, i.e. unlimited)."""
        if self._pair != "relay":
            return
        speaking = self._row["speaking"]
        speaker_muted = self._row["speaker_muted"]
        mic_muted = self._row["mic_muted"]
        # R1: both audio legs live and a syllable is in flight NOW — the
        # only row that forces the bucket down rather than merely capping
        # where the loss loop may grow it, because speech can start any
        # moment and the cut has to be immediate, not AIMD-slow.
        forced = speaking and not speaker_muted
        if forced:
            ceiling = CFG.REMOTE_BULK_KBPS_RELAY
        elif speaker_muted and mic_muted:
            ceiling = CFG.REMOTE_ROW_SILENT_KBPS            # R5
        else:
            ceiling = CFG.REMOTE_ROW_QUIET_KBPS              # R2/R3/R4
        changed = ceiling != self._kbps_cap
        self._kbps_cap = ceiling
        if forced:
            self._bucket.set_rate(ceiling * 1024)
        if changed:
            # A row transition — forced or not — starts the loss loop's
            # recovery clock fresh: growth stays "earned by clean samples
            # AFTER the row changed", not by samples collected under a
            # different row that happened to still be running.
            self._conceal.clear()
            self._low_since = None

    #: The phone's last reported playout lag, seconds (htmlpad §4.5): its
    #: jitter-buffer delay plus output latency. 0 until it reports one.
    playout_lag_s: float = 0.0

    def note_playout_lag(self, seconds: float) -> None:
        """The phone's `J`, once a second on its link report. Clamped to
        [0, 2] s: a value outside it is a broken stat, not a real buffer,
        and the Mac only ever uses it to move a cut point earlier."""
        if seconds != seconds:          # NaN
            return
        self.playout_lag_s = min(2.0, max(0.0, float(seconds)))

    def note_conceal(self, conceal: float) -> None:
        """One concealment sample from the phone (T9's adaptive step,
        design §3.4's fallback path): the phone's own report of audio it
        had to paper over. Only acts while the Mac's own RTP loss has
        never reported a sample for this peer — once it has, RTP loss is
        the primary input and concealment stops voting, per §3.4.
        """
        if self._rtp_loss_seen:
            return
        self._note_loss(conceal)

    def note_rtp_loss(self, fraction: float) -> None:
        """One windowed RTP-loss sample — `Δpackets_lost / Δpackets_sent`
        for the tick just finished (design §3.4), the loss loop's PRIMARY
        input: the Mac's own corroboration of what the phone's
        `concealedSamples` guesses at, from the RTP layer rather than
        NetEq's concealment guess. The caller (`RemoteController`) only
        ever calls this once a sample actually exists; from the first call
        on, `note_conceal` stands down for the life of this peer.
        """
        self._rtp_loss_seen = True
        self._note_loss(fraction)

    def _note_loss(self, value: float) -> None:
        """AIMD on one loss metric — concealment or RTP loss, whichever is
        current per §3.4 — against the ceiling the current row allows.
        Halve the budget when the metric exceeds CONCEAL_HIGH over three
        samples; grow it back by 1.5x after 10 s under CONCEAL_LOW,
        capped at the row's ceiling rather than one constant.
        """
        if not CFG.REMOTE_BULK_ADAPT or not self._kbps_cap:
            return
        try:
            value = float(value)
        except (TypeError, ValueError):
            return
        self._conceal.append(value)
        now = self._clock()
        rate = self._bucket.rate / 1024
        if (len(self._conceal) == self._conceal.maxlen
                and all(c > CFG.REMOTE_CONCEAL_HIGH for c in self._conceal)):
            new = max(CFG.REMOTE_BULK_KBPS_FLOOR, rate / 2)
            if new < rate:
                log.event("bulk_budget", kbps=round(new, 1), was=round(rate, 1),
                          conceal=round(value, 3), reason="conceal_high")
                self._bucket.set_rate(new * 1024)
            self._conceal.clear()
            self._low_since = None
            return
        if value > CFG.REMOTE_CONCEAL_LOW:
            self._low_since = None
            return
        if self._low_since is None:
            self._low_since = now
        elif now - self._low_since >= CFG.REMOTE_CONCEAL_RECOVER_S and rate < self._kbps_cap:
            new = min(self._kbps_cap, rate * 1.5)
            log.event("bulk_budget", kbps=round(new, 1), was=round(rate, 1),
                      conceal=round(value, 3), reason="conceal_low")
            self._bucket.set_rate(new * 1024)
            self._low_since = now

    # -- intake ---------------------------------------------------------------

    def submit(self, frame: dict, tier: int | None = None) -> None:
        """One frame from the relay, an act handler or the controller.
        `tier` is an explicit rank for a frame that would otherwise default
        to 2 — an `agent.tail` reply for a prefetched neighbour (T10)."""
        kind = frame.get("type")
        if (kind in CONTROL_TYPES or frame.get("urgent")) \
                and _size(frame) <= CFG.CTL_MAX:
            self._control.append(frame)
            self.pump()
            return
        if kind == "sync" and frame.get("slice"):
            # `sync`-as-mark (design §7, build L9): `server.py`'s `sync`
            # handler forwards "I am behind on exactly this slice" here as
            # a want, not as pre-computed frames — `_mark_slice` is
            # `pull`'s no-op-if-already-queued rule, so a second `sync`
            # before the first resolves costs nothing extra rather than a
            # second full catch-up.
            have = frame.get("have")
            self._mark_slice(str(frame["slice"]),
                             int(have) if isinstance(have, (int, float)) else -1)
            return
        if kind == "stream" and frame.get("kind") in ("line", "tool"):
            # Dropped on the remote path (design §4, build L9): the client
            # ignores both (`connection.ts:802-803`, "nothing to mirror
            # here") — the `agents`/relevant patch already carries the
            # content these streams merely announce.
            return
        if kind == "stream" and frame.get("kind") in LOSSY_STREAMS:
            key = f"stream:{frame.get('kind')}"
            if frame.get("kind") == "pairing":
                # An empty pairing says "nothing to show"; once the phone
                # has been told so, every further one is 33 KB/min of nothing.
                empty = not frame.get("payload")
                if empty and self._pairing_empty_sent:
                    return
                self._pairing_empty_sent = empty
            # Keep only the latest: these are re-published every 83 ms and
            # a held one is a statement about a moment that has passed.
            # Their own lane (fix F3), not the bulk FIFO: a meter queued
            # behind a resync was tier 1 by default and sat in front of
            # every bulk diff submitted after it.
            self._streams[key] = frame
            self.pump()
            return
        if kind == "stream" and frame.get("kind") == "tail":
            # Ordered per label, capped at the last REMOTE_TAIL_CAP lines
            # (design §4, build L9): a tail is a window, not an archive —
            # older lines are re-carried by the `agents` patch, so the
            # oldest queued one for this label is dropped rather than
            # holding up everything behind it.
            label = (frame.get("payload") or {}).get("label")
            item = {"frame": frame, "tail_label": label}
            if self._tail_prio is not None:
                # Scoped: a prefetch tail is tier 3 and so needs a clock to
                # starve against (§5.3's 20 s promotion). Unscoped tails keep
                # the item exactly as it was.
                item["marked_at"] = self._clock()
            self._bulk.append(item)
            if label is not None:
                same = [it for it in self._bulk if it.get("tail_label") == label]
                while len(same) > CFG.REMOTE_TAIL_CAP:
                    self._remove_bulk(same.pop(0))
            self.pump()
            return
        if kind == "patch" and frame.get("slice") and frame.get("from") is not None \
                and self._resolve is not None:
            # A diff. If one for this slice is already waiting, the two
            # collapse into a mark that will be resolved against the
            # relay's ring when there is budget — which is design §4.2's
            # "compute late", and the reason a slow link costs lag rather
            # than gaps.
            name = str(frame["slice"])
            existing = self._marks.get(name)
            if existing is not None and "resolved" not in existing:
                existing["mark"] = True
                existing["frame"] = None
                self.stats["collapsed"] += 1
                self.pump()
                return
            # An item that has already been RESOLVED cannot absorb this
            # one: the relay's cursor moved past those frames when they
            # were computed, so throwing them away to re-resolve would
            # leave the phone a hole nobody would ever fill. It keeps its
            # place in the queue and this becomes the next item.
            item = {"slice": name, "have": frame["from"], "frame": frame,
                    "mark": False,
                    # design §5.3's 20 s promotion measures from here: how
                    # long THIS pending answer for the slice has been
                    # waiting, not how long ago the slice last changed — a
                    # slice under constant churn still gets promoted,
                    # because collapsing (below) reuses this same item
                    # rather than resetting the clock on every update.
                    "marked_at": self._clock()}
            self._marks[name] = item
            # `session`/`conversation` go to the live lane whatever their
            # size: `_drain_live` applies the PART_MAX guard once the
            # frames are known, so a later diff for the slice collapses
            # onto a live item rather than onto one stuck at bulk's tail.
            self._lane(name).append(item)
            self.pump()
            return
        if kind == "patch" and frame.get("slice"):
            # A full-slice frame or part (`parts.split` carries `slice` but
            # no `from`), or a diff with no resolver to collapse against.
            # Tiered by its slice (fix F3) — before this it fell through to
            # the un-sliced default, tier 1, so a fresh connect's `follows`
            # parts for `agents` sat ahead of every later tier-1 diff.
            # `marked_at` lets a background part starve into promotion like
            # any other tier-3 item.
            self._bulk.append({"frame": frame, "slice": str(frame["slice"]),
                               "marked_at": self._clock()})
            self.pump()
            return
        item = {"frame": frame}
        if tier is not None:
            item["tier"] = tier
            item["marked_at"] = self._clock()
        self._bulk.append(item)
        self.pump()

    def ack(self, received_bytes: int) -> None:
        """The phone's cumulative `rx` report (T8). Cumulative on purpose:
        a lost report is superseded by the next one rather than leaving
        the window permanently short."""
        try:
            received_bytes = int(received_bytes)
        except (TypeError, ValueError):
            return
        if received_bytes > self._acked:
            self._acked = received_bytes
            self._last_progress_at = self._clock()   # inflight just shrank
            self._ack_samples.append((self._last_progress_at, received_bytes))
        self.pump()

    # -- the pump -------------------------------------------------------------

    @property
    def inflight(self) -> int:
        return max(0, self._sent - self._acked)

    def pump(self) -> None:
        """Control first and without limit, then the live lane (no window,
        no bucket wait), then as much bulk as the window and the budget
        allow.

        Re-entrancy is guarded because every door into this class calls it
        — `submit`, `ack`, the timer — and the interim drain below can
        open the window from inside the loop it is running in.
        """
        if self._pumping:
            return
        self._pumping = True
        try:
            self._pump()
        finally:
            self._pumping = False

    def _pump(self) -> None:
        while self._control:
            frame = self._control.popleft()
            self._emit(frame, "control")

        if self._check_wedged() or self._check_stuck():
            return       # a reopen is in flight; don't push more into it

        window = CFG.REMOTE_BULK_WINDOW_BYTES
        burst = CFG.REMOTE_BULK_BURST_BYTES
        emitted = 0        # bulk bytes admitted so far THIS pump() call
        self._drain_live()
        self._drain_streams()
        while self._bulk:
            if self._live:
                # Before EVERY bulk pick, not just the first: the bulk item
                # just sent may have been what a waiting live item was held
                # behind (same slice, earlier frame).
                self._drain_live()
            if burst and emitted >= burst:
                # One admitted emission per tick, capped at the burst
                # ceiling (remote audio starvation analysis B1) — the rest
                # of the queue waits for the next `_arm`, which is what
                # turns "everything the bucket can afford, all at once"
                # into paced instalments. `wait_s(burst)` estimates when
                # one more ceiling's worth will be affordable; peeking at
                # the actual next frame would mean resolving it early,
                # which moves the relay's cursor (see below) before there
                # is room to send the answer.
                self._arm(self._bucket.wait_s(burst))
                return
            item = self._select_bulk_item()
            if item is None:
                # Nothing tier 1 or 2 is ready, and every tier-3 mark is
                # either too young (design §5.3's 5 s pacing) or not the
                # oldest one waiting — come back when the earliest of
                # those deadlines can next fire something.
                self._arm(self._tier3_wait())
                return
            if item.get("mark") and "resolved" not in item:
                # Resolving MOVES the relay's cursor, so it happens once
                # and only when there is room to send the answer. A mark
                # resolved and then left behind a closed window would be a
                # hole in the chain that nothing ever fills — hence the
                # cache, and hence the coarse room check before it rather
                # than a size check that needs the answer first.
                if self.inflight and self.inflight >= window:
                    if not self._try_drain():
                        self.stats["stalled"] += 1
                        self._arm()
                        return
                if self._tier(item) == 3:
                    self._last_tier3_at = self._clock()
                item["resolved"] = self._frames_for(item) or []
            frames = item.get("resolved")
            if frames is None:
                frames = self._frames_for(item)
            if not frames:                      # nothing left to send
                self._remove_bulk(item)
                self._forget(item)
                continue

            # Admit at most one burst ceiling's worth of this item's
            # frames — a large item leaves as instalments, not one
            # unpaced wall. The first frame always goes into the batch
            # even alone over the ceiling: a frame is one `channel.send()`
            # and cannot be cut smaller than that once it exists, and
            # `PART_MAX` (`vori/state/parts.py`) is what keeps a single
            # frame's own worst case bounded.
            room = (burst - emitted) if burst else None
            batch: list[dict] = []
            batch_bytes = 0
            for frame in frames:
                fsize = _size(frame)
                if batch and room is not None and batch_bytes + fsize > room:
                    break
                batch.append(frame)
                batch_bytes += fsize

            if self.inflight and self.inflight + batch_bytes > window:
                if self._try_drain():
                    continue                    # the window just opened
                self.stats["stalled"] += 1
                self._arm()
                return
            if not self._bucket.allows(batch_bytes):
                self.stats["stalled"] += 1
                self._arm(self._bucket.wait_s(batch_bytes))
                return

            self._bucket.take(batch_bytes)
            for frame in batch:
                self._emit(frame, "bulk")
            emitted += batch_bytes

            remainder = frames[len(batch):]
            if remainder:
                # The rest of this item's frames wait for the next
                # instalment — put back at the head of the queue, not
                # re-resolved (a mark's `resolved` cache already holds
                # them; re-asking `_resolve` would move the cursor again).
                item["resolved"] = remainder
                self._arm(self._bucket.wait_s(_size(remainder[0])))
                return
            self._remove_bulk(item)
            self._forget(item)
        if self._live:
            self._drain_live()      # the last bulk item may have freed one

    def _drain_live(self) -> None:
        """Send every live item that may go now (see the module docstring).

        No window, no bucket: the bytes go out and are charged to the
        bucket afterwards (`_Bucket.charge`). They still count toward
        `inflight`, because they ride the bulk channel and the phone's
        cumulative `rx` counts them — leaving them out would let the next
        `rx` open the window by bytes bulk never sent.

        An item waits (stays queued, in order) while `_bulk_holds` says
        bulk has an earlier frame for its slice. An item whose frames weigh
        more than `PART_MAX` together — an oversized diff, or a mark that
        resolved to the slice in parts — goes to the HEAD of bulk with its
        frames cached: still tier 1, now paced like any other bulk.
        """
        for item in list(self._live):
            name = item["slice"]
            if self._bulk_holds(name):
                continue
            self._remove(self._live, item)
            if item.get("mark"):
                # Resolving moves the relay's cursor; whatever comes back
                # is either sent now or cached on the item for bulk.
                item["resolved"] = self._frames_for(item) or []
                frames = item["resolved"]
            else:
                frames = self._frames_for(item) or []
            if not frames:
                self._forget(item)
                continue
            nbytes = sum(_size(f) for f in frames)
            if nbytes > PART_MAX:
                item["resolved"] = frames
                self._bulk.appendleft(item)
                self.stats["live_to_bulk"] += 1
                continue
            for frame in frames:
                self._emit(frame, "live")
            self._bucket.charge(nbytes)
            if "marked_at" in item:
                self._live_waits.append(self._clock() - item["marked_at"])
            self._forget(item)

    def _stream_interval(self, key: str) -> float:
        """How often one lossy stream may leave. With no `vori-ctl` it would
        ride the ordered bulk channel, so both kinds are held to
        REMOTE_STREAM_FALLBACK_S (design §4, build L9); on `ctl` the meter
        is capped at REMOTE_LEVEL_S and `pairing` goes as it changes."""
        if self._send_ctl is None:
            return CFG.REMOTE_STREAM_FALLBACK_S
        return CFG.REMOTE_LEVEL_S if key == "stream:level" else 0.0

    def _drain_streams(self) -> None:
        """Send each held lossy stream that is due (fix F3). No window and
        no bucket wait — the bytes are charged to the bucket afterwards,
        as the live lane's are. One not yet due stays held, overwritten by
        anything newer, and a timer of its own brings it out when it is:
        a meter's last value (silence) is never stranded until the next
        submit, and never waits on bulk's timer."""
        now = self._clock()
        wait = None
        for key, frame in list(self._streams.items()):
            remaining = (self._stream_last_at.get(key, float("-inf"))
                         + self._stream_interval(key) - now)
            if remaining > 0:
                wait = remaining if wait is None else min(wait, remaining)
                continue
            del self._streams[key]
            self._stream_last_at[key] = now
            self._emit(frame, "stream")
            self._bucket.charge(_size(frame))
        if wait is not None and not self._streams_armed \
                and self._schedule is not None:
            self._streams_armed = True

            def fire() -> None:
                self._streams_armed = False
                self.pump()

            self._schedule(wait, fire)

    def _bulk_holds(self, name: str) -> bool:
        """Whether bulk still holds a frame a live item for `name` must not
        overtake: an earlier item for the same slice (a diff that fell back
        for size, a resolved mark still draining, a full-slice part), or a
        hello too big for control class — the version every diff after it
        is built on."""
        for item in self._bulk:
            if item.get("slice") == name:
                return True
            frame = item.get("frame")
            if frame is not None and (frame.get("slice") == name
                                      or frame.get("type") == "hello"):
                return True
        return False

    def _tier(self, item: dict) -> int:
        """1, 2 or 3 for one queued item (design §5, build L4; `stream:tail`
        added build L9, design §4; the un-sliced default fixed by F3).
        Any item with a slice — a diff, a collapsed mark, a full-slice
        frame or part — takes the slice's tier from `priority.tier_for`,
        which depends on the declared view. A `tail` item is 2 while the
        view is the `agents` surface on that exact label, else 3 — the
        design's "2 if the view is that agent, else 3". An oversized
        `hello` or urgent frame is 1: control class by type, here only for
        its size, and every diff after a hello is built on it. Everything
        else — `ack`/`result` parts, a whole reply too big for control
        class, shell bytes — is 2: requested by the screen, never ahead of
        the slices every surface draws from. Nothing lands in tier 1 by
        default (C2)."""
        name = item.get("slice")
        if name is not None:
            return priority.tier_for(name, self._view)
        if item.get("tier") is not None:
            return item["tier"]
        label = item.get("tail_label")
        if label is not None:
            if self._tail_prio is not None:
                return priority.tail_tier(self._tail_prio.get(label))
            view = self._view
            if (view is not None and view.get("surface") == "agents"
                    and view.get("entity") == label):
                return 2
            return 3
        frame = item.get("frame") or {}
        if frame.get("type") in ("hello", "error") or frame.get("urgent"):
            return 1
        return 2

    def _starved(self, item: dict, now: float) -> bool:
        """A tier-3 item promoted by design §5.3's starvation guard: it has
        waited `REMOTE_TIER3_STARVE_S` since it was queued (or collapsed
        onto). Sticky once set, so a promoted item that needs several
        instalments keeps its place in tier 2 until it is fully sent."""
        if item.get("promoted"):
            return True
        if now - item.get("marked_at", now) < CFG.REMOTE_TIER3_STARVE_S:
            return False
        item["promoted"] = True
        self.stats["promoted"] += 1
        log.event("tier3_promoted", slice=item.get("slice"),
                  age_s=round(now - item["marked_at"], 1))
        return True

    def _select_bulk_item(self) -> dict | None:
        """The next item to hand to the resolve/batch/send logic below —
        earliest-queued among whichever tier is both non-empty and
        allowed to go right now. Tiers 1 and 2 are unconditional (design
        §4's "nothing in tier 1 is large" and "the view's slices" bound);
        tier 3 is gated two ways, matching §5.3 exactly: it is resolved
        "at most once per 5 s and only when tiers 1-2 are idle" — so a
        fresh (never-resolved) tier-3 item is picked only when neither
        tier 1 nor tier 2 has anything ready AND `REMOTE_TIER3_INTERVAL_S`
        has passed since the last tier-3 resolve — OR it has been waiting
        `REMOTE_TIER3_STARVE_S`, at which point it is PROMOTED **to tier
        2**, as §3.3 says: it competes with tier 2 by queue position, and
        never goes ahead of tier 1 or the live lane (fix F3; before it
        jumped above both — C3).

        Never mutates `self._bulk` or any item's position — a slice's
        tier is answered fresh every call from `self._view`, which is
        what makes a `set_view` re-tier the queue without re-homing
        anything in it."""
        now = self._clock()
        tier1 = tier2 = resuming3 = fresh3 = None
        for item in self._bulk:
            tier = self._tier(item)
            if tier == 3 and self._starved(item, now):
                tier = 2
            if tier == 1:
                if tier1 is None:
                    tier1 = item
                continue
            if tier == 2:
                if tier2 is None:
                    tier2 = item
                continue
            if "resolved" in item:
                if resuming3 is None:
                    resuming3 = item
            elif fresh3 is None:
                fresh3 = item

        if tier1 is not None:
            return tier1
        if tier2 is not None:
            return tier2
        if resuming3 is not None:
            return resuming3
        if fresh3 is not None and now - self._last_tier3_at >= CFG.REMOTE_TIER3_INTERVAL_S:
            return fresh3
        return None

    def _tier3_wait(self) -> float:
        """How long until `_select_bulk_item` can next return something,
        for a queue that is entirely blocked tier-3 marks not yet due —
        the earlier of the pacing interval and the oldest item's
        starvation deadline."""
        now = self._clock()
        waits = [CFG.REMOTE_TIER3_INTERVAL_S - (now - self._last_tier3_at)]
        for item in self._bulk:
            if self._tier(item) == 3 and "resolved" not in item:
                age = now - item.get("marked_at", now)
                waits.append(CFG.REMOTE_TIER3_STARVE_S - age)
        return max(0.05, min(waits))

    def _remove_bulk(self, item: dict) -> None:
        self._remove(self._bulk, item)

    @staticmethod
    def _remove(queue: deque, item: dict) -> None:
        # By identity: `deque.remove` compares with `==`, and two queued
        # dicts can be equal without being the same item.
        for i, queued in enumerate(queue):
            if queued is item:
                del queue[i]
                return

    def _frames_for(self, item: dict) -> list[dict] | None:
        """What a queue item actually puts on the wire, decided NOW rather
        than when it was queued.

        A collapsed mark asks the relay for the frames between the version
        this client holds and the head. When that replay would weigh more
        than the slice itself — a burst minute of the same record changing
        six hundred times — the relay's answer is the slice, in parts.

        `entity` (build L6) is passed only when the item carries one — a
        `pull()`-created mark — so every resolver written before entity
        focus existed, including every one in `test_remote_sender.py`,
        keeps working unchanged with its original two-argument signature.
        """
        if item.get("mark"):
            if self._resolve is None:
                return None
            entity = item.get("entity")
            frames = (self._resolve(item["slice"], item["have"], entity)
                      if entity is not None
                      else self._resolve(item["slice"], item["have"]))
            return frames or None
        frame = item.get("frame")
        return [frame] if frame is not None else None

    def _forget(self, item: dict) -> None:
        name = item.get("slice") or item.get("stream")
        if name and self._marks.get(name) is item:
            self._marks.pop(name, None)

    def _emit(self, frame: dict, lane: str) -> None:
        """`lane` is "control", "live", "stream" or "bulk" — the stats key."""
        nbytes = _size(frame)
        via_ctl = False
        if self._send_ctl is not None and _ctl_ok(frame):
            via_ctl = bool(self._send_ctl(frame))
        if not via_ctl and not self._send_bulk(frame):
            return                  # channel gone: the connection is over
        self._last_send_at = self._clock()
        self.stats[lane] += 1
        row = self.key_bytes.setdefault(_offer_key(frame), [0, 0])
        row[0] += nbytes
        row[1] += 1
        meter = self.wire_meter
        if meter is not None:
            meter.frame(state_log.meter_key(frame), nbytes, lane=lane,
                        via="ctl" if via_ctl else "bulk")
        if not via_ctl and lane != "control":
            # Only bulk on the bulk channel consumes the window. A control
            # frame is small enough that counting it would make the window
            # stingier for no gain, and anything that went out on `ctl`
            # never touched the bulk stream at all.
            self._sent += nbytes

    def _try_drain(self) -> bool:
        """INTERIM (T7, replaced by T8's `rx`): with no report from the
        phone there is no true ack, so the window is opened on a timer and
        a `bufferedAmount` that is known to be unreliable on this stack.
        It is a timer pretending to be a measurement and it is written
        down as one. True when the window actually opened."""
        if self._acked >= self._sent:
            return False
        buffered = None
        if self._buffered is not None:
            try:
                buffered = self._buffered()
            except Exception:
                buffered = None
        quiet = self._clock() - self._last_send_at >= CFG.REMOTE_BULK_DRAIN_S
        if quiet and (buffered in (None, 0)):
            self._acked = self._sent
            self._last_progress_at = self._clock()   # inflight just shrank
            return True
        return False

    def _check_wedged(self) -> bool:
        """The SCTP association itself has stopped acking: cwnd at one MTU
        with chunks in flight and the very same (flight, chunks) for
        `REMOTE_SCTP_WEDGE_S`. Reopens the bulk channel; if the wedge
        survives `REMOTE_SCTP_WEDGE_ESCALATE_S` more, the close evidently
        could not get through and the peer is dropped so it re-pairs now
        rather than at the idle timeout. Returns True when it acted."""
        if self._wedge is None or not CFG.REMOTE_SCTP_WEDGE_S:
            return False
        try:
            sample = self._wedge()
        except Exception:
            sample = None
        now = self._clock()
        wedged = False
        if sample is not None:
            cwnd, flight, chunks = sample
            wedged = bool(cwnd is not None and flight and chunks
                          and cwnd <= CFG.REMOTE_SCTP_MTU)
        if not wedged:
            self._wedge_sig = None
            self._wedge_reopened_at = None
            return False
        sig = (flight, chunks)
        if sig != self._wedge_sig:
            self._wedge_sig = sig          # moving, however slowly
            self._wedge_since = now
            self._wedge_reopened_at = None
            return False
        if self._wedge_reopened_at is None:
            if now - self._wedge_since < CFG.REMOTE_SCTP_WEDGE_S:
                return False
            self._wedge_reopened_at = now
            self.stats["sctp_wedged"] += 1
            log.event("sctp_wedged", cwnd=cwnd, flight=flight, chunks=chunks,
                      held_s=round(now - self._wedge_since, 1))
            if self._reopen is not None:
                self._reopen()
            return True
        if self._drop is not None \
                and now - self._wedge_reopened_at >= CFG.REMOTE_SCTP_WEDGE_ESCALATE_S:
            self._wedge_reopened_at = now + 1e9     # once
            self.stats["sctp_dropped"] += 1
            log.event("sctp_wedge_drop", cwnd=cwnd, flight=flight, chunks=chunks)
            self._drop()
            return True
        return False

    def _check_stuck(self) -> bool:
        """state-sync T13: a WEDGED bulk stream, told apart from a quiet
        one and from a real drop. All three of design §5.5's clauses
        matter and dropping any one of them re-creates a bug:

          a) `inflight` has not shrunk in `REMOTE_BULK_STUCK_S` — nothing
             is draining, whatever the reason;
          b) `self._bulk` is non-empty — an idle connection with nothing
             queued is quiet, not stuck, and closing its channel for
             that would tear down a healthy peer for being idle;
          c) the phone's `ctl` pings are still arriving — drop this and
             the detector fires on a peer that has simply gone silent,
             which is the exact bug T11 was built to fix one layer up.
             If pings have also stopped this is a real drop, and
             REMOTE_PEER_IDLE_S / T12's audio-consulted revert own it.
          d) design §9.3, build L10: `chunks()` (optional) reads 0 or
             unknown — SCTP still holding chunks for this peer is proof
             the association is draining, not wedged, whatever `inflight`
             says; every one of the 24th's `bulk_stuck` rows fired with
             chunks in the hundreds, and this clause is why that was wrong.

        Returns True when it fired, so `_pump` skips the bulk loop rather
        than hand more bytes to a channel about to close.
        """
        if self._reopen is None or self._ctl_alive is None \
                or not CFG.REMOTE_BULK_STUCK_S:
            return False
        if not self._bulk or self.inflight == 0:
            self._last_progress_at = self._clock()
            return False
        now = self._clock()
        if now - self._last_progress_at < CFG.REMOTE_BULK_STUCK_S:
            return False
        self._last_progress_at = now   # one attempt per window, not a storm
        if not self._ctl_alive():
            return False                # a real drop — not this detector's job
        if self._chunks is not None:
            chunks = self._chunks()
            if chunks:
                return False            # SCTP is busy, not wedged (§9.3)
        self.stats["bulk_stuck"] += 1
        log.event("bulk_stuck", inflight=self.inflight, queued=len(self._bulk))
        self._reopen()
        return True

    def _arm(self, delay: float | None = None) -> None:
        """Come back when the window or the bucket may have room. One
        timer at a time — a queue that is blocked is blocked for one
        reason and re-arming per frame would spin the loop."""
        if self._armed or self._schedule is None:
            return
        self._armed = True

        def fire() -> None:
            self._armed = False
            self.pump()

        self._schedule(max(0.05, delay if delay is not None
                           else CFG.REMOTE_BULK_DRAIN_S), fire)

    # -- diagnostics ----------------------------------------------------------

    #: Seconds of acks the measured drain rate looks back over.
    DRAIN_WINDOW_S = 5.0
    #: Seconds between `live` ticks (fix F8).
    LIVE_TICK_S = 1.0

    def _drain_rate(self) -> float:
        """Bytes per second the phone has actually acked over the last
        `DRAIN_WINDOW_S`, or 0.0 when there is nothing to measure from
        (fewer than two samples in the window — an idle link)."""
        now = self._clock()
        while self._ack_samples and now - self._ack_samples[0][0] > self.DRAIN_WINDOW_S:
            self._ack_samples.popleft()
        if len(self._ack_samples) < 2:
            return 0.0
        (t0, b0), (t1, b1) = self._ack_samples[0], self._ack_samples[-1]
        return (b1 - b0) / (t1 - t0) if t1 > t0 else 0.0

    def start_live_tick(self) -> None:
        """Begin the 1 Hz `live` tick (fix F8). Opt-in so a bare sender in
        a unit test has no timer of its own; `state/server.py` calls it."""
        if self._tick_armed or self._schedule is None:
            return
        self._tick_armed = True
        self._schedule(self.LIVE_TICK_S, self._live_tick)

    def _live_tick(self) -> None:
        """Send the tick on the live lane and re-arm. The phone judges its
        own staleness from this frame's age, so it must go out past a full
        window and a shut bucket: `_emit` directly, like any live item."""
        self._log_live_latency()
        self._log_bytes_minute()
        sent = self.stats["live"]
        self._emit({"type": "live", "behind_s": self._tier12_behind_s(),
                    "queued": len(self._bulk) + len(self._live)}, "live")
        if self.stats["live"] == sent:
            self._tick_armed = False    # the channel is gone: stop ticking
            return
        self._schedule(self.LIVE_TICK_S, self._live_tick)

    #: How often the live lane's wait is written down, when it has any.
    LIVE_LATENCY_LOG_S = 30.0

    def _log_live_latency(self) -> None:
        """One `live_latency` row per `LIVE_LATENCY_LOG_S` while the live
        lane is in use: how long `session`/`conversation` diffs waited from
        reaching the sender to leaving it. The lane is meant to be ~0 — the
        number that says whether F1 holds on a real phone. A window with
        no live item writes nothing."""
        now = self._clock()
        if now - self._live_wait_since < self.LIVE_LATENCY_LOG_S:
            return
        waits, self._live_waits = sorted(self._live_waits), []
        span, self._live_wait_since = now - self._live_wait_since, now
        if not waits:
            return
        log.event("live_latency", n=len(waits), span_s=round(span, 1),
                  p50_ms=round(waits[len(waits) // 2] * 1000),
                  p95_ms=round(waits[min(len(waits) - 1,
                                         int(len(waits) * 0.95))] * 1000),
                  max_ms=round(waits[-1] * 1000),
                  to_bulk=self.stats["live_to_bulk"],
                  promoted=self.stats["promoted"],
                  queued=len(self._bulk) + len(self._live))

    #: How often the per-key offered bytes are written down.
    BYTES_LOG_S = 60.0

    def _log_bytes_minute(self) -> None:
        """One `remote_bytes_minute` row per key that sent anything in the
        last `BYTES_LOG_S`: key, bytes, frames, span. Rows rather than one
        dict because the log clips a value at 200 characters and a busy
        minute has dozens of keys. A silent window writes nothing."""
        now = self._clock()
        if now - self._key_bytes_since < self.BYTES_LOG_S:
            return
        keys, self.key_bytes = self.key_bytes, {}
        span, self._key_bytes_since = now - self._key_bytes_since, now
        for key, (nbytes, frames) in sorted(keys.items(),
                                            key=lambda kv: -kv[1][0]):
            log.event("remote_bytes_minute", key=key, bytes=nbytes,
                      frames=frames, span_s=round(span, 1),
                      pair=self._pair)

    def _tier12_behind_s(self) -> float:
        """design §10: how many seconds of the current rate the queued
        tier-1/2 bytes represent — what `session.remote.link.behind_s`
        publishes (build L10). Tier 3 is excluded on purpose: it is
        background state nobody is looking at, and folding it in would
        report "behind" for a link that is current on everything the
        phone can see.

        An item already resolved (or a plain frame) has a real size; an
        unresolved mark does not — resolving one here just to measure it
        would move the relay's cursor for a diagnostic number, so it costs
        one `PART_MAX` instead, the most any single instalment of it can
        weigh.
        """
        behind_bytes = self.inflight    # sent, not yet acked: still to drain
        for item in self._bulk:
            if self._tier(item) not in (1, 2):
                continue
            resolved = item.get("resolved")
            frame = item.get("frame")
            if resolved:
                behind_bytes += sum(_size(f) for f in resolved)
            elif frame is not None:
                behind_bytes += _size(frame)
            else:
                behind_bytes += PART_MAX
        if not behind_bytes:
            return 0.0
        # Fix F8: the measured drain rate, so a direct pair (bucket rate 0)
        # reports honestly and a relay is not understated. With no
        # measurement the bucket rate stands in; with neither, the only
        # honest figure is how long nothing has been acked.
        rate = self._drain_rate() or self._bucket.rate
        if not rate:
            return round(max(0.0, self._clock() - self._last_progress_at), 1)
        return round(behind_bytes / rate, 1)

    def report(self) -> dict:
        return {"inflight": self.inflight, "queued": len(self._bulk),
                "live_queued": len(self._live),
                "kbps": round(self._bucket.rate / 1024, 1), "pair": self._pair,
                "behind_s": self._tier12_behind_s(),
                **self.stats}
