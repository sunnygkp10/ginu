"""The Mac's WebRTC peer: answer, data channel, hello.

remote-build-plan.md remote/13 (Phase C). One `MacPeer` per phone
connection, living entirely on the remote thread's asyncio loop — created
there, driven there, closed there. Nothing in this module touches audio or
the session; it ends at "two peers connected, hello exchanged, messages
round-trip", exactly where the task's own scope line draws it. The audio
tracks (remote/14/15) and the takeover (remote/16) attach to the hooks this
module exposes rather than reaching inside it.

The signalling that *produces* the offer this module answers is the
controller's poll loop (`controller.py`), against `client.py` — this module
never makes an HTTP call. Per ADR 0001/0004 (vori-server repo) the exchange
is non-trickle both ways: the phone's offer arrives with every candidate
already in it, and aiortc's own `setLocalDescription` blocks until ICE
gathering completes, so the answer this module hands back is complete by
construction — there is no separate wait-for-gathering step to get wrong.

Two dialects, one chosen per connection (remote-web-ui R1, `state_mode`):
the frame protocol below, or the state protocol vori-web speaks over the
localhost socket — in which case this peer sends nothing on open (that
handshake is client-initiated: the phone's `have` comes first) and hands
every inbound frame, text or binary, to `on_state_message` untouched. The
frame-mode gating below never runs in that dialect, and nothing in it
changes for the connections that still use it.

wire-protocol.md §3 and §7 govern the frame-mode handshake: both sides send
exactly one `hello` the moment the data channel opens; `protocol_version` is an integer
under exact-match; a mismatch gets the real `session`/`error`
(`"version_mismatch"`) — not the bland refusal, because a legitimately
paired phone deserves a reason — and a closed channel. A re-`hello` is
"re-check the version, note new columns", never a re-negotiation.

Inbound parsing holds wire §1's forward-compatibility line: unknown fields
are ignored (dict access does that for free), unknown *types* are dropped
with a debug line, and nothing a phone sends can raise past `_on_message` —
the remote thread is sheddable, but not from inside a message handler.
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Callable

from aiortc import (
    RTCConfiguration,
    RTCIceServer,
    RTCPeerConnection,
    RTCSessionDescription,
)

from . import log

# wire-protocol.md §7: the one legitimately-paired-but-incompatible failure,
# with a real message — there's nothing to hide from a phone that already
# holds the credential.
VERSION_MISMATCH = {
    "type": "session",
    "kind": "error",
    "code": "version_mismatch",
    "message": "Update the app on both ends to reconnect.",
}

# The inbound vocabulary this peer dispatches (wire §4.3-4.5 plus the
# handshake). `frame`/`session` are Mac->phone and never valid inbound;
# they fall through to the unknown-type debug drop like anything else.
_INBOUND_TYPES = frozenset({"hello", "gesture", "text", "control"})


def _ice_servers(turn: dict | None) -> list[RTCIceServer]:
    # wire §2.5: `turn` is None when the server has no TURN configured —
    # local dev's correct state (ADR 0008); host candidates carry it.
    if not turn:
        return []
    return [RTCIceServer(urls=turn["urls"],
                         username=turn.get("username"),
                         credential=turn.get("password"))]


# -- the answer's candidate set (the 39.75 s cellular drop) -------------------
# Measured over cellular: the phone's connection died at 39.76 s
# of uptime, sixty times, while the candidate pair carrying the audio was
# answering every consent check it got (18 sent, 18 received on the last
# sample before death). Anchored at the start of connectivity checks, never
# reset by traffic, identical at a desk and at 70 mph.
#
# 39 750 ms is libwebrtc's STUN_TOTAL_TIMEOUT to the millisecond: RTO 250 ms
# doubling to an 8 000 ms cap, nine sends at 0/250/750/1750/3750/7750/15750/
# 23750/31750, then one last RTO. Measured minimum across 60 failures:
# 39.754 s. That is a STUN transaction that never received a single answer.
#
# The transaction is a TURN CreatePermission. Off the LAN the phone's only
# usable local candidate is its TURN relay, and before it may send to any of
# OUR candidates it must ask its TURN server for permission naming that
# address. This Mac advertises four global IPv6 addresses on en0 — aioice's
# `get_host_addresses` drops only loopback and scoped link-local, so every
# global v6 goes into the answer — and the phone's allocation is IPv4. A
# CreatePermission naming an IPv6 peer against an IPv4 allocation goes
# unanswered, runs the full schedule, and when it finally expires it takes
# the whole TURN port down with it, nominated pair and all.
#
# Wi-Fi escapes because there the nominated pair is host<->host on the
# phone's plain UDP port rather than on its TURN port, so the same doomed
# permission expires and kills nothing. The log says exactly that and it is
# the reconciliation: every session that died at 39.76 s sampled
# `relay->relay`; the two that ran 5.8 and 9.8 minutes sampled `host->host`.
#
# So: when the phone is leaning on a relay, stop handing it addresses that
# relay can never be given permission for. Nothing here is a timeout to
# tune — the clock is WebKit's, and this removes the thing it is counting.

_PRIVATE_V4_PREFIXES = ("10.", "192.168.")


def _is_private_v4(address: str) -> bool:
    """RFC 1918, hand-rolled — the 172.16/12 block needs the second octet."""
    if address.startswith(_PRIVATE_V4_PREFIXES):
        return True
    parts = address.split(".")
    if len(parts) == 4 and parts[0] == "172":
        try:
            return 16 <= int(parts[1]) <= 31
        except ValueError:
            return False
    return False


def _candidate_fields(line: str) -> tuple[str, str] | None:
    """`(address, type)` of an `a=candidate:` line, or None if it is not one.

    The line is `a=candidate:<foundation> <component> <transport> <priority>
    <address> <port> typ <type> ...` (RFC 8839 §5.1). Anything that does not
    parse is left alone rather than guessed at.
    """
    if not line.startswith("a=candidate:"):
        return None
    parts = line.split()
    if len(parts) < 8 or parts[6] != "typ":
        return None
    return parts[4], parts[7]


def _offer_addresses(offer_sdp: str) -> list[tuple[str, str]]:
    """`(address, type)` of every candidate the phone offered, in order."""
    out = []
    for line in offer_sdp.replace("\r", "").split("\n"):
        fields = _candidate_fields(line)
        if fields is not None:
            out.append(fields)
    return out


def _subnet_relation(ours: str, theirs: str) -> str:
    """"same" / "different" / "unknown" — same IPv4 /24, coarse on purpose:
    the question is only ever "is this phone on the network this LAN
    address belongs to".

    A third answer, not a boolean, because a boolean has nowhere to put
    "cannot tell". Safari obfuscates its own host candidates as
    `<uuid>.local`; that never parses as four dotted octets, and it is not
    evidence the phone is elsewhere — it is an address the trim cannot
    read. Only a real address that fails to match is "different"."""
    a, b = ours.split("."), theirs.split(".")
    if len(a) != 4 or len(b) != 4:
        return "unknown"
    return "same" if a[:3] == b[:3] else "different"


def _is_mdns_host(address: str, kind: str) -> bool:
    """A host candidate whose address is a name rather than an address — in
    practice Safari's `<uuid>.local` obfuscation (RFC 8828).

    IPv6 is explicitly not this. An IPv6 host candidate also fails to parse
    as four dotted octets, but it is an address we can read perfectly well
    and there is nothing obfuscated about it; folding it in here reported
    `mdns: 4` against a phone that sent one `.local` name and three IPv6
    hosts. The whole point of this count is to tell "the phone's host
    candidate was obfuscated" apart from every other shape, so a bucket
    that also catches IPv6 answers the question wrong."""
    return kind == "host" and ":" not in address and len(address.split(".")) != 4


def _offer_tally(offer: list[tuple[str, str]]) -> dict:
    """Counts only, never addresses — the row this feeds already follows
    that rule. `mdns` is carved out of `host` rather than left folded into
    it, because "the phone offered no relay candidate" and "the phone's
    host candidate was obfuscated" are different failures to read off."""
    tally = {"host": 0, "srflx": 0, "relay": 0, "mdns": 0}
    for address, kind in offer:
        if _is_mdns_host(address, kind):
            tally["mdns"] += 1
        elif kind in tally:
            tally[kind] += 1
    return tally


def trim_unreachable_candidates(answer_sdp: str, offer_sdp: str) -> tuple[str, dict]:
    """Drop candidates from our answer that the phone's relay cannot use.

    Two rules, and both only ever remove a candidate the evidence says is
    dead weight:

    1. **Every IPv6 candidate goes.** This is the proven cause above. It
       cannot cost a same-LAN phone anything, because the pair that actually
       wins on the LAN today is IPv4 host<->host and that candidate stays.
    2. **A private-IPv4 host candidate goes only when the offer proves the
       phone is somewhere else** — i.e. every candidate in the offer either
       shares a different /24 or cannot be read as an IPv4 address at all.
       An offer candidate that does not parse (Safari's `<uuid>.local`
       mDNS obfuscation, RFC 8828) is a THIRD answer, "cannot tell", not a
       vote for "different" — see `_subnet_relation`. coTURN logged `A peer
       IP 192.168.1.76 denied in the range: 192.168.0.0-192.168.255.255`
       while this Mac's own tally read `lan=2`: aioice had mDNS-resolved
       the phone to that LAN address after the trim had already thrown the
       Mac's matching host candidate away, on the strength of a `.local`
       name it could not parse as "same subnet" or "different subnet" and
       silently read as "different". A phone genuinely on this LAN always
       has *some* offer candidate that is a literal match or a `.local`
       unknown, so this can never take the fast path away from the case it
       is fast for.

    A media section that would be left with nothing does NOT keep everything
    it had. That was the original rule — "an answer with no path at all is
    worse than a slow one" — and it was costly. The reasoning is kept
    because the error is in it: the candidates it hands over are not slow,
    they are refused. coTURN logged `A peer IP 192.168.1.60 denied in the
    range: 192.168.0.0-192.168.255.255` against the Mac's own `answer_trimmed
    ipv6=0 lan=0 kept=8` rows (that tally IS the valve firing — it
    short-circuits before counting). ICE then burned 60-63 s per attempt
    looking exactly like a connection coming up, and failed.

    So the fallback is graded rather than all-or-nothing, cheapest doomed
    candidate first:
    - The IPv6 rule relaxes. An IPv6 candidate is doomed against an IPv4
      TURN allocation, but a phone with IPv6 of its own reaches it directly
      — one did, on an answer this valve had
      fired for, and it carried audio for two and a half minutes.
    - The LAN rule does not. A private address the phone is provably not on
      is the one its relay answers with an ERROR. Handing it over buys
      nothing and costs a minute.
    - If a section is left with nothing even then — a Mac with no address
      but a LAN one — it keeps them. That is the original argument, in the
      one case where it is still true: nothing else exists to offer.

    Returns the rewritten SDP and a small tally for the log — including,
    under `offer_tally`, what the *phone* offered (B3): without it, "the
    phone offered no relay candidate" and "both sides offered a relay and
    it still failed" are indistinguishable from this row alone.
    """
    theirs = _offer_addresses(offer_sdp)
    tally = {"ipv6": 0, "lan": 0, "kept": 0, "fallback": 0, "reflexive": 0,
             "offer_tally": _offer_tally(theirs)}

    # Group by media section so "would this leave nothing" is asked per
    # m-line, which is the level at which a missing candidate set bites.
    lines = answer_sdp.split("\n")
    sections: list[list[int]] = [[]]
    for i, line in enumerate(lines):
        if line.startswith("m="):
            sections.append([])
        sections[-1].append(i)

    drop: set[int] = set()
    for section in sections:
        cand = [i for i in section if _candidate_fields(lines[i].rstrip("\r"))]
        if not cand:
            continue
        doomed = []
        for i in cand:
            address, kind = _candidate_fields(lines[i].rstrip("\r"))  # type: ignore[misc]
            if ":" in address:  # an IPv4 address or an FQDN never has one
                doomed.append((i, "ipv6"))
            elif kind == "host" and _is_private_v4(address):
                relations = [_subnet_relation(address, other)
                             for other, _ in theirs]
                # Three answers, not two: "same" keeps it, "unknown" (an
                # mDNS name the trim cannot read) also keeps it, and only
                # an offer that is ALL "different" — provably elsewhere,
                # never merely unreadable — drops it.
                if all(r == "different" for r in relations):
                    doomed.append((i, "lan"))
            elif kind in ("srflx", "relay"):
                # Counted, never dropped. This is the number that says
                # whether this Mac reached its own STUN/TURN server at all
                # — a zero here with `fallback` set is the shape of the
                # failure, and it was invisible until now.
                tally["reflexive"] += 1
        if len(doomed) == len(cand):
            # Everything is doomed by the strict rules, so fall back by
            # degree rather than by abandoning them (see the docstring).
            tally["fallback"] += 1
            survivors = [(i, why) for i, why in doomed if why == "lan"]
            if len(survivors) == len(cand):
                # Nothing but LAN addresses. Keeping them is the one case
                # where the original all-or-nothing argument still holds:
                # there is no second-best, only nothing.
                tally["kept"] += len(cand)
                continue
            for i, why in survivors:
                drop.add(i)
                tally[why] += 1
            tally["kept"] += len(cand) - len(survivors)
            continue
        for i, why in doomed:
            drop.add(i)
            tally[why] += 1
        tally["kept"] += len(cand) - len(doomed)

    if not drop:
        return answer_sdp, tally
    return "\n".join(l for i, l in enumerate(lines) if i not in drop), tally


class MacPeer:
    """One connection's worth of WebRTC state.

    Hooks, all optional, all called on the remote thread's loop:

    - `on(type, cb)` — one callback per inbound message type
      (`"gesture"`, `"text"`, `"control"`); called with the parsed dict.
    - `on_connected` — fired once, after the channel is open AND the
      phone's `hello` has passed the version check. This is the moment
      remote/16 adopts the transport.
    - `on_closed` — the peer connection left `connected` for good
      (`failed`/`closed`) or the channel died. Fired at most once.
    - `on_track` — an inbound media track arrived (remote/15 attaches the
      frame source here).
    - `on_columns` — a re-`hello` changed the phone's width (wire §3);
      remote/20 re-renders the showing view on it.
    """

    def __init__(self, *, protocol_version: int, turn: dict | None = None,
                 debug: Callable[[str], None] | None = None,
                 state_mode: bool = False) -> None:
        self._protocol_version = protocol_version
        self._debug = debug or (lambda line: None)
        # Whether the phone has a relay to fall back on. The candidate trim
        # in `answer` runs only when it does: with no TURN configured
        # (local dev, ADR 0008) host candidates are the ONLY path, and
        # trimming them would take the connection away rather than fix it.
        self._has_turn = bool(turn)
        # Kept so a retried gather (see `answer`) can rebuild the
        # RTCPeerConnection with the exact same ICE server config.
        self._turn = turn
        # The dialect, fixed for the life of this peer (CFG.REMOTE_STATE_CLIENT
        # at construction, in the controller): never a silent switch.
        self.state_mode = state_mode
        # State mode's one hook: `(opcode, payload)` per inbound frame, in
        # the state server's own vocabulary (ws.TEXT / ws.BINARY), so the
        # bytes a phone sends reach StateServer.handle_message unparsed.
        self.on_state_message: Callable[[int, bytes], None] = lambda op, b: None
        # Tracks added via `add_track` before an offer arrives — replayed
        # onto a rebuilt pc so a retried gather doesn't lose outbound audio.
        self._added_tracks: list = []
        self._pc = self._new_pc()
        self._channel: Any = None
        #: The phone's SECOND channel, `vori-ctl` (state-sync T8):
        #: unordered, no retransmits, for the traffic that is naturally
        #: idempotent and time-sensitive — pongs, the phone's `rx` and
        #: `link` reports, the 12 Hz level and pairing streams. None when
        #: the phone never opened one, which is what an old bundle looks
        #: like and which sends everything down the bulk channel exactly
        #: as before.
        self._ctl: Any = None
        #: While a bulk channel has closed and a replacement is still
        #: allowed (state-sync T11). The monotonic deadline doubles as the
        #: identity of the wait, so a second close supersedes the first
        #: one's timer rather than racing it.
        self._reopen_deadline: float | None = None
        self._reopen_task: Any = None
        self._closed_fired = False
        # When the phone last said anything at all (monotonic), or None
        # before its first frame. The Mac's only OTHER liveness signal is
        # aioice's consent freshness, which is CONSENT_INTERVAL(5) *
        # CONSENT_FAILURES(6) ≈ 30 s wide — measured at 29.8 s and 29.1 s
        # in the drops, during which the Mac held a dead peer,
        # kept the mic and speaker pointed at it, and refused to answer the
        # phone's waiting offer. The state dialect pings every 10 s
        # (vori-web `Connection.startPing`), so silence is readable long
        # before that; the controller does the reading.
        self._last_inbound: float | None = None
        #: Same idea as `_last_inbound` above, but CTL-only (state-sync
        #: T13). The generic one answers "is the phone there at all"; the
        #: stuck-bulk detector needs the narrower "is the phone's `ctl`
        #: channel specifically still delivering pings", because a bulk
        #: stream can wedge while `ctl` — a separate SCTP channel — keeps
        #: working. None before the phone's first `ctl` message, or
        #: forever on an old bundle that never opens one.
        self._last_ctl_inbound: float | None = None
        # Diagnostic only — `connected` below is the property callers gate
        # on. This is what lets the controller tell "the transport came up
        # and the app-level handshake just never finished" apart from "the
        # transport never came up at all" when a session dies of the
        # unclaimed timeout with no `peer_connected` in between.
        self.transport_state: str = "new"

        # When this peer was built (monotonic), for `age_s` below. It exists
        # because of the icestorm: ten consecutive peers were
        # superseded while still `connecting`, and the one fact that decides
        # whether a retry cut a handshake short or merely followed a dead
        # one — how long that peer had been trying — had to be reconstructed
        # by subtracting timestamps between log rows. `idle_s` cannot answer
        # it: that is None for a peer that never spoke, which is exactly the
        # peer in question, so a superseded peer had no recorded age at all.
        self._built_at = time.monotonic()

        # The phone's declared facts, populated by its hello (wire §3).
        self.hello: dict | None = None
        self.columns: int | None = None
        self.capability: dict = {}

        self._handlers: dict[str, Callable[[dict], None]] = {}
        self.on_connected: Callable[[], None] = lambda: None
        self.on_closed: Callable[[], None] = lambda: None
        self.on_track: Callable[[Any], None] = lambda track: None
        self.on_columns: Callable[[int], None] = lambda columns: None
        #: The control channel opened (True) or went away (False). The
        #: state server uses it to tell its `PeerSender` where pongs and
        #: streams may go; nothing else depends on it.
        self.on_ctl: Callable[[bool], None] = lambda open_: None

    def _new_pc(self) -> RTCPeerConnection:
        """A fresh, identically-configured RTCPeerConnection. aiortc has no
        "gather again" call on a pc that already finished gathering, so a
        retried attempt (see `answer`) needs a whole new one — wired the
        same way as the one `__init__` builds, with any tracks already
        attached via `add_track` replayed onto it."""
        pc = RTCPeerConnection(
            configuration=RTCConfiguration(iceServers=_ice_servers(self._turn)))
        pc.on("datachannel", self._on_datachannel)
        pc.on("connectionstatechange", self._on_state_change)
        pc.on("track", self._on_media_track)
        for track in self._added_tracks:
            pc.addTrack(track)
        return pc

    # -- the answer (wire §2.5, non-trickle) ----------------------------------

    # A wedged TURN credential (refused as expired) never
    # recovers no matter how many times gathering is retried, and this
    # method sits on the hot path of a phone waiting for its answer — so
    # the retry count is small and fixed, not a loop that waits it out.
    _GATHER_RETRIES = 2

    async def answer(self, offer_sdp: str) -> str:
        """Consume the phone's complete offer, return the Mac's complete
        answer. By the time this returns, the SDP carries every candidate —
        see the module docstring on why gathering needs no separate wait.

        If this Mac gathers zero srflx/relay candidates of its own, the
        answer it just produced is one a phone off the LAN can never reach
        (see the module comment above `trim_unreachable_candidates`). That
        is sometimes a transient gather rather than a wedged credential, so
        this rebuilds the peer connection and tries again, up to
        `_GATHER_RETRIES` extra times, keeping the first attempt that comes
        back with a reflexive/relay candidate."""
        tally: dict = {}
        sdp = ""
        attempts = self._GATHER_RETRIES + 1
        for attempt in range(1, attempts + 1):
            if attempt > 1:
                stale = self._pc
                self._pc = self._new_pc()
                await stale.close()
            await self._pc.setRemoteDescription(
                RTCSessionDescription(sdp=offer_sdp, type="offer"))
            answer = await self._pc.createAnswer()
            await self._pc.setLocalDescription(answer)
            assert self._pc.iceGatheringState == "complete"
            sdp = self._pc.localDescription.sdp
            if not self._has_turn:
                return sdp
            sdp, tally = trim_unreachable_candidates(sdp, offer_sdp)
            if tally["reflexive"]:
                if attempt > 1:
                    # The recovery half of the story: a retry that worked.
                    # Without this row, "reflexive on attempt 2" and
                    # "reflexive on attempt 1" are indistinguishable in the
                    # log — this is what makes "failed once, recovered"
                    # legible without also greping for the absence of the
                    # row below.
                    log.event("answer_gather_recovered", attempt=attempt,
                              reflexive=tally["reflexive"])
                break
        # Counts, never addresses: this is the line that says whether the
        # trim reached a given session, which is how the 39.75 s fix is
        # verified from a phone at all.
        log.event("answer_trimmed", **tally)
        if not tally["reflexive"]:
            # THE THING THAT WAS INVISIBLE. TURN is configured for this
            # session and `setLocalDescription` reported gathering complete,
            # and yet this Mac produced not one srflx and not one relay
            # candidate of its own — so off the LAN there is nothing here a
            # phone can reach except by IPv6. That state
            # persisted across four rebuilds in twelve minutes and every one
            # of them burned a minute of ICE before failing, with nothing in
            # any log naming it. The cause is still open (the relay's own
            # log shows time-limited TURN credentials being refused as
            # expired on other days); this row is so the next occurrence is
            # a grep rather than a day.
            #
            # `attempts` is what turns this into "failed every time" rather
            # than "failed once" — the row above only fires on a recovery,
            # so its absence plus this row's `attempts` count is the whole
            # story from the log alone.
            log.event("answer_no_reflexive", kept=tally["kept"],
                      fallback=tally["fallback"], attempts=attempts)
            self._debug("remote: this Mac gathered no STUN/TURN candidate "
                        "of its own after " + str(attempts) +
                        " attempt(s) — a phone off this LAN may not be "
                        "able to reach it")
        return sdp

    def add_track(self, track: Any) -> None:
        """Attach an outbound media track (remote/14's sink track). Must be
        called before `answer()` — aiortc negotiates tracks at SDP time.
        Recorded so a gather retry's rebuilt pc still carries it."""
        self._added_tracks.append(track)
        self._pc.addTrack(track)

    # -- the data channel ------------------------------------------------------

    def on(self, msg_type: str, callback: Callable[[dict], None]) -> None:
        self._handlers[msg_type] = callback

    def send(self, obj: dict) -> bool:
        """Queue one message. False (never a raise) when the channel isn't
        open — a caller mid-drop just doesn't get through, same as a phone
        mid-drop doesn't."""
        ch = self._channel
        if ch is None or ch.readyState != "open":
            return False
        try:
            ch.send(json.dumps(obj))
            return True
        except Exception as e:
            self._debug(f"remote send failed: {e}")
            return False

    @property
    def connected(self) -> bool:
        """Channel open and hello verified — the definition `on_connected`
        already fired under. In state mode there is no hello to verify (the
        state protocol's version story is the hello's capability lists,
        R5), so an open channel is the whole definition."""
        if self.state_mode:
            return self._channel is not None and self._channel.readyState == "open"
        return (self.hello is not None and self._channel is not None
                and self._channel.readyState == "open")

    @property
    def idle_s(self) -> float | None:
        """Seconds since the phone last sent anything, or None before its
        first frame. None means "never armed" on purpose: a peer that has
        not spoken once has not gone quiet, it has not started."""
        if self._last_inbound is None:
            return None
        return time.monotonic() - self._last_inbound

    @property
    def ctl_idle_s(self) -> float | None:
        """Seconds since a message last arrived specifically on
        `vori-ctl`, or None before the phone's first one (including an old
        bundle that never opens the channel at all). Used only by the
        stuck-bulk detector (state-sync T13) — see `_last_ctl_inbound`."""
        if self._last_ctl_inbound is None:
            return None
        return time.monotonic() - self._last_ctl_inbound

    @property
    def age_s(self) -> float:
        """Seconds since this peer was built. Diagnostic only, same as
        `transport_state` and `channel_state` — read it against
        `transport_state`: a peer superseded at 18 s still `connecting` is a
        retry that killed a handshake in progress, and one superseded at 18 s
        and `failed` is a retry that followed a dead peer. The storm was ten of
        the first kind."""
        return time.monotonic() - self._built_at

    @property
    def channel_state(self) -> str | None:
        """The data channel's `readyState`, or None before `_on_datachannel`
        fires. Diagnostic only, same as `transport_state` — `connected` is
        what a caller gates behaviour on."""
        return self._channel.readyState if self._channel is not None else None

    @property
    def chunks(self) -> int | None:
        """How many SCTP chunks aiortc is still holding for this
        association, or None before `_pc.sctp` exists. A private aiortc
        attribute read through `getattr` (remote-state-transport design
        §1.1/§9.3), same posture as `_log_peer_backlog`'s read of the same
        field: an upgrade that renames it costs a `None` here and nothing
        else. This is what tells `PeerSender._check_stuck` (state-sync
        T13) a wedged `inflight` apart from a stream that is provably busy
        — a peer with chunks still in flight is draining, not stuck, even
        while nothing has been acked in `REMOTE_BULK_STUCK_S`."""
        outbound = getattr(getattr(self._pc, "sctp", None),
                           "_outbound_queue", None)
        return len(outbound) if outbound is not None else None

    @property
    def sctp_state(self) -> tuple | None:
        """`(cwnd, flight, chunks)` from the SCTP association, private
        aiortc fields read through `getattr`, or None before it exists.
        What `PeerSender._check_wedged` reads."""
        sctp = getattr(self._pc, "sctp", None)
        if sctp is None:
            return None
        return (getattr(sctp, "_cwnd", None),
                getattr(sctp, "_flight_size", None), self.chunks)

    def drop_wedged(self) -> None:
        """The association is wedged and a channel close cannot cross it:
        report the peer closed so the session re-pairs now."""
        self._fire_closed()

    async def close(self) -> None:
        await self._pc.close()

    # -- internal: channel + message plumbing ---------------------------------

    #: The phone's control channel, by label. Anything else is the bulk
    #: channel whatever it calls itself — the first channel a phone opens
    #: has been `vori` since the dialect existed, and a rename must not
    #: silently become a second control channel.
    CTL_LABEL = "vori-ctl"

    def _on_datachannel(self, channel: Any) -> None:
        if getattr(channel, "label", "") == self.CTL_LABEL:
            # A second channel on the same association (state-sync T8).
            # Its close is NOT a drop: it carries only traffic that is
            # idempotent or re-published, and losing it costs a fallback
            # to bulk, not a session.
            self._ctl = channel
            channel.on("message", self._on_ctl_message)
            channel.on("close", self._on_ctl_closed)
            self._debug("remote: control channel open")
            log.event("ctl_open")
            try:
                self.on_ctl(True)
            except Exception as e:      # noqa: BLE001 — shed to nothing
                self._debug(f"remote: on_ctl failed: {e}")
            return
        # A replacement is either a channel arriving beside one that is
        # still there, or one arriving while a re-open window is open —
        # `_on_bulk_closed` nulls `_channel` before starting that wait, so
        # both halves of the test are needed and neither is redundant.
        replacement = self._channel is not None or self._reopen_deadline is not None
        self._channel = channel
        channel.on("message", self._on_message)
        channel.on("close", self._on_bulk_closed)
        if replacement:
            # A REPLACEMENT bulk channel on a peer whose ICE never went
            # anywhere (state-sync T11). DCEP opens one with no SDP
            # renegotiation, so the cost is a round trip against the ~37 s
            # a full rebuild measured — and the TURN allocation, the audio
            # tracks and the ICE pair are all untouched.
            #
            # `on_connected` deliberately does NOT re-fire. In state mode
            # that hook is the session's audio hand-off, and the audio
            # never stopped; re-running it would move the mic and speaker
            # for a channel hiccup, which is the whole thing this avoids.
            # The phone's `have` on the new channel re-attaches the relay
            # handle through the ordinary resync path.
            self._reopen_deadline = None
            task, self._reopen_task = self._reopen_task, None
            if task is not None:
                task.cancel()
            self._debug("remote: bulk channel replaced on a live peer")
            log.event("channel_replaced", state=self._pc.connectionState)
            return
        if self.state_mode:
            # The state protocol is client-initiated: a Mac `hello` first
            # would be the wrong protocol on the wire before the phone got
            # a word in. An open channel is "connected" here — the moment
            # the controller adopts the transport.
            self.on_connected()
            return
        # wire §3: the Mac's hello goes out the moment the channel opens —
        # and "datachannel" fires on the answering side when the channel is
        # already open, so this is that moment. No columns/capability: those
        # describe the remote party's screen, and the Mac is the producer.
        self.send({"type": "hello", "role": "mac",
                   "protocol_version": self._protocol_version})

    def send_bytes(self, payload: bytes) -> bool:
        """A BINARY frame out (the shell byte stream in state mode). Same
        contract as `send`: False when the channel isn't open, never a
        raise."""
        ch = self._channel
        if ch is None or ch.readyState != "open":
            return False
        try:
            ch.send(bytes(payload))
            return True
        except Exception as e:
            self._debug(f"remote send failed: {e}")
            return False

    def send_ctl(self, obj: dict) -> bool:
        """One message down the unreliable control channel, or False when
        the phone never opened one. False is not a failure — the caller's
        fallback is the bulk channel, which is what every phone had before
        this existed."""
        ch = self._ctl
        if ch is None or ch.readyState != "open":
            return False
        try:
            ch.send(json.dumps(obj))
            return True
        except Exception as e:
            self._debug(f"remote ctl send failed: {e}")
            return False

    def _on_ctl_message(self, raw: Any) -> None:
        """Same delivery as `_on_message`, plus the CTL-only timestamp
        `ctl_idle_s` reads (state-sync T13). A separate wrapper rather than
        teeing inside `_on_message` itself, because bulk messages must
        never count as ctl traffic — that would defeat the whole point of
        telling a wedged bulk stream apart from a live one."""
        self._last_ctl_inbound = time.monotonic()
        self._on_message(raw)

    def reopen_bulk_channel(self) -> None:
        """state-sync T13: the stuck-bulk detector fired — `inflight` has
        not shrunk in `REMOTE_BULK_STUCK_S` while bulk was queued and
        `ctl` pings kept arriving. Close this end of the bulk channel and
        stop.

        Deliberately NOT `self._pc.createDataChannel(...)`: the browser
        side never listens for a channel the *other* end opens —
        `PairGate.tsx` only ever calls `createDataChannel` itself, both
        for the initial connection and for its own T11 reopen, and there
        is no `pc.ondatachannel` handler in vori-web at all. A channel the
        Mac opened unilaterally would sit on the wire and nothing on the
        phone would ever bind it.

        Closing needs no phone-side change: it fires `_on_bulk_closed`
        below exactly as a self-inflicted ping-miss close always has,
        which arms the existing `REMOTE_CHANNEL_REOPEN_S` wait. The close
        propagates to the phone's own channel object, which drives its
        `onTransportClosed` → `tryChannelReopen` (T11, PairGate.tsx) —
        the SAME exchange, just started from this side instead of the
        phone's ping timer.
        """
        ch = self._channel
        if ch is None:
            return
        try:
            ch.close()
        except Exception as e:      # noqa: BLE001 — shed to nothing
            self._debug(f"remote: bulk channel close (stuck) failed: {e}")

    def _on_bulk_closed(self) -> None:
        """The bulk channel died. Not, by itself, a dropped session
        (state-sync T11).

        Before this, a channel close went straight to `_fire_closed` —
        DROPPED, the audio revert, and a phone spending ~37 s rebuilding
        ICE, a TURN allocation and two audio tracks for something one DCEP
        round trip fixes. Worse, the close was usually SELF-INFLICTED: the
        phone's own ping timer closed the channel after two missed pongs,
        and the pongs were missing because a megabyte was chunked ahead of
        them.

        So a close on a connected peer is given `REMOTE_CHANNEL_REOPEN_S`
        to produce a replacement. A close on a peer whose ICE has already
        gone is what it has always been, immediately.
        """
        from ..config import CFG

        window = CFG.REMOTE_CHANNEL_REOPEN_S
        if window <= 0 or self._pc.connectionState != "connected":
            self._fire_closed()
            return
        self._channel = None
        deadline = time.monotonic() + window
        self._reopen_deadline = deadline
        self._debug(f"remote: bulk channel closed — {window:g}s to re-open")
        log.event("channel_reopen_wait", window_s=window)

        async def _expire() -> None:
            await asyncio.sleep(window)
            if self._reopen_deadline != deadline:
                return              # a replacement arrived, or a newer wait
            self._reopen_deadline = None
            if self._channel is not None:
                return
            log.event("channel_reopen_timeout", window_s=window)
            self._fire_closed()

        try:
            self._reopen_task = asyncio.ensure_future(_expire())
        except RuntimeError:
            # No running loop to wait on — the old behaviour is the safe
            # one, and losing the session is better than never noticing.
            self._fire_closed()

    def _on_ctl_closed(self) -> None:
        self._ctl = None
        self._debug("remote: control channel closed")
        log.event("ctl_closed")
        try:
            self.on_ctl(False)
        except Exception as e:          # noqa: BLE001 — shed to nothing
            self._debug(f"remote: on_ctl failed: {e}")

    def _on_message(self, raw: Any) -> None:
        # From EITHER channel. Without this the Mac's idle check would
        # read a phone that pings on `ctl` as having gone silent, and
        # close a perfectly live peer after REMOTE_PEER_IDLE_S.
        self._last_inbound = time.monotonic()
        if self.state_mode:
            # Text or binary, straight through in the state server's own
            # opcode vocabulary; nothing here parses it. A handler bug still
            # must not kill the pump.
            from ..state import ws
            try:
                if isinstance(raw, (bytes, bytearray, memoryview)):
                    self.on_state_message(ws.BINARY, bytes(raw))
                else:
                    self.on_state_message(ws.TEXT, str(raw).encode("utf-8"))
            except Exception as e:
                self._debug(f"remote: state message handler failed: {e}")
            return
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            self._debug("remote: undecodable message dropped")
            return
        if not isinstance(msg, dict):
            self._debug("remote: non-object message dropped")
            return
        msg_type = msg.get("type")
        if msg_type == "hello":
            self._handle_hello(msg)
            return
        if msg_type not in _INBOUND_TYPES:
            self._debug(f"remote: unknown message type {msg_type!r} dropped")
            return
        if self.hello is None:
            # wire §3: hello comes first. A phone that speaks before its
            # hello is out of order, not fatal — drop and say so.
            self._debug(f"remote: {msg_type!r} before hello dropped")
            return
        handler = self._handlers.get(msg_type)
        if handler is None:
            self._debug(f"remote: no handler for {msg_type!r}")
            return
        try:
            handler(msg)
        except Exception as e:
            # A handler bug must not kill the message pump — shed, note,
            # keep listening. "Every failure sheds to local."
            self._debug(f"remote: {msg_type!r} handler failed: {e}")

    def _handle_hello(self, msg: dict) -> None:
        version = msg.get("protocol_version")
        if version != self._protocol_version:
            # §7: the side that notices sends the real error and closes.
            self.send(VERSION_MISMATCH)
            self._debug(
                f"remote: protocol version {version!r} != "
                f"{self._protocol_version} — closing")

            async def _close_after_flush() -> None:
                # The error is queued on SCTP; give the transport a beat to
                # actually deliver it before the close tears the association
                # down — a mismatch message that never arrives is
                # indistinguishable from a silent drop, which is exactly
                # what §7 says this failure must not look like.
                await asyncio.sleep(0.2)
                await self.close()

            asyncio.ensure_future(_close_after_flush())
            return
        first = self.hello is None
        self.hello = msg
        old_columns = self.columns
        if isinstance(msg.get("columns"), int):
            self.columns = msg["columns"]
        if isinstance(msg.get("capability"), dict):
            if first:
                # Ruling 5: capability is fixed per session as declared in
                # the FIRST hello. A re-hello is "re-check version, note new
                # columns" (wire §3) — a changed capability in one is
                # ignored, not adopted.
                self.capability = msg["capability"]
        if first:
            self.on_connected()
        elif self.columns != old_columns and self.columns is not None:
            self.on_columns(self.columns)

    def _on_state_change(self) -> None:
        state = self._pc.connectionState
        self.transport_state = state
        self._debug(f"remote: connection {state}")
        # Durably, with a timestamp. The gap this line was added to measure
        # has now been measured, against the server's signalling log: 29.8 s
        # and 29.1 s between the phone giving up and the Mac
        # noticing. And the reason it is that wide is settled — `disconnected`
        # is NOT missing from the close set below by choice, it is
        # unreachable: aiortc's `__updateConnectionState` says in its own
        # comment "we do not have a 'disconnected' state", so this peer only
        # ever sees new/connecting/connected/failed/closed. The Mac's only
        # network-level liveness signal is aioice's consent freshness
        # (CONSENT_INTERVAL 5 s x CONSENT_FAILURES 6 = ~30 s), which is why
        # `idle_s` above exists and why the controller watches it.
        log.event("peer_state", state=state)
        if state in ("failed", "closed"):
            self._fire_closed()

    def _on_media_track(self, track: Any) -> None:
        self.on_track(track)

    def _fire_closed(self) -> None:
        if self._closed_fired:
            return
        self._closed_fired = True
        # Whatever the re-open wait was still hoping for, this peer is over.
        # Cancelled rather than left to expire: an interpreter shutting down
        # with a pending sleep prints a "Task was destroyed" traceback that
        # is nothing but noise in the next investigation's log.
        self._reopen_deadline = None
        task, self._reopen_task = self._reopen_task, None
        if task is not None:
            task.cancel()
        try:
            self.on_closed()
        except Exception as e:
            self._debug(f"remote: on_closed failed: {e}")
