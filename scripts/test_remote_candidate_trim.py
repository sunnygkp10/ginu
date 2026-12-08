#!/usr/bin/env python3
"""A phone off the LAN is never handed an address its relay cannot use.
The cellular drop: sixty connections, every one dead at 39.76 s of
uptime, while the candidate pair carrying the audio answered every consent
check it got. 39 750 ms is libwebrtc's STUN_TOTAL_TIMEOUT exactly — a STUN
transaction that never got a single answer, and the transaction is a TURN
CreatePermission naming one of OUR candidates. This Mac advertises four
global IPv6 addresses; the phone's TURN allocation is IPv4; that permission
is never answered, and when it finally expires it takes the whole TURN port
down, nominated pair and all. Wi-Fi escaped because its winning pair sits on
the phone's plain UDP port instead. See `vori/remote/rtc.py` for the full
derivation and the phone-timer study for the log.

What this file pins is the only thing a phone can observe: **the candidate
lines in the answer SDP it is handed**. Not a flag, not a call count — the
bytes that decide which pairs it will build and therefore whether it dies at
39.76 s. Every assertion below reads the answer the way the phone reads it.

Run:  uv run scripts/test_remote_candidate_trim.py
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aiortc import RTCPeerConnection  # noqa: E402

from vori.remote.rtc import MacPeer, trim_unreachable_candidates  # noqa: E402

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"
_fails: list[str] = []


def check(cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        _fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return bool(cond)


# -- what the phone actually reads -------------------------------------------

def offered_addresses(sdp: str) -> list[str]:
    """Every candidate address in an SDP, in order — the phone's view."""
    out = []
    for line in sdp.replace("\r", "").split("\n"):
        if line.startswith("a=candidate:"):
            parts = line.split()
            if len(parts) >= 8 and parts[6] == "typ":
                out.append(parts[4])
    return out


# A real aiortc answer's shape, with this Mac's real candidate set: one LAN v4
# host, four global v6 hosts, one srflx, one relay.
MAC_ANSWER = "\r\n".join([
    "v=0",
    "o=- 3900000000 3900000000 IN IP4 0.0.0.0",
    "s=-",
    "t=0 0",
    "a=group:BUNDLE 0 1",
    "m=audio 51001 UDP/TLS/RTP/SAVPF 111",
    "c=IN IP4 192.168.1.100",
    "a=mid:0",
    "a=candidate:1 1 udp 2130706431 192.168.1.100 51001 typ host",
    "a=candidate:2 1 udp 2130706431 2a00:23c7:503b:4101:c59:d5a2:87a4:a15 51002 typ host",
    "a=candidate:3 1 udp 2130706431 2a00:23c7:503b:4101::69c 51003 typ host",
    "a=candidate:4 1 udp 2130706431 2a00:23c7:503b:4101:4fb:5130:b171:58be 51004 typ host",
    "a=candidate:5 1 udp 2130706431 2a00:23c7:503b:4101:ed74:e25e:ecf2:262a 51005 typ host",
    "a=candidate:6 1 udp 1694498815 203.0.113.4 51006 typ srflx raddr 192.168.1.100 rport 51001",
    "a=candidate:7 1 udp 16777215 198.51.100.6 51007 typ relay raddr 203.0.113.4 rport 51006",
    "a=end-of-candidates",
    "m=application 51001 UDP/DTLS/SCTP webrtc-datachannel",
    "a=mid:1",
    "a=candidate:1 1 udp 2130706431 192.168.1.100 51001 typ host",
    "a=candidate:7 1 udp 16777215 198.51.100.6 51007 typ relay raddr 203.0.113.4 rport 51006",
    "a=end-of-candidates",
    "",
])

# The phone on cellular: a carrier-NAT host address on 10/8, plus srflx and
# relay. Nothing on the Mac's subnet, because it is nowhere near it.
CELLULAR_OFFER = "\r\n".join([
    "v=0",
    "m=audio 9 UDP/TLS/RTP/SAVPF 111",
    "a=candidate:a 1 udp 2130706431 10.0.0.9 55001 typ host",
    "a=candidate:b 1 udp 1694498815 203.0.113.8 55002 typ srflx raddr 10.0.0.9 rport 55001",
    "a=candidate:c 1 udp 16777215 198.51.100.6 55003 typ relay raddr 203.0.113.8 rport 55002",
    "",
])

# The same phone on the house Wi-Fi, one subnet away from nothing.
WIFI_OFFER = "\r\n".join([
    "v=0",
    "m=audio 9 UDP/TLS/RTP/SAVPF 111",
    "a=candidate:a 1 udp 2130706431 192.168.1.42 55001 typ host",
    "a=candidate:b 1 udp 1694498815 203.0.113.4 55002 typ srflx raddr 192.168.1.42 rport 55001",
    "",
])

# The same phone, same LAN — but Safari obfuscates its own host candidate
# as `<uuid>.local` (RFC 8828 mDNS candidates) instead of a literal
# address. This is the shape coTURN logged `A
# peer IP 192.168.1.76 denied` — proof aioice had mDNS-resolved this
# phone to a LAN address — while the old trim's tally read `lan: 2`,
# having thrown the Mac's own matching host candidate away because it
# could not parse `.local` as same-subnet or different-subnet and
# silently took that as "different".
_MDNS_NAME = "8f14e45f-ceea-467e-bd2f-2113a04e6b0d.local"
MDNS_OFFER = "\r\n".join([
    "v=0",
    "m=audio 9 UDP/TLS/RTP/SAVPF 111",
    f"a=candidate:a 1 udp 2130706431 {_MDNS_NAME} 55001 typ host",
    f"a=candidate:b 1 udp 1694498815 203.0.113.4 55002 typ srflx raddr {_MDNS_NAME} rport 55001",
    "",
])


def test_cellular() -> None:
    print(f"{BOLD}A phone off the LAN gets only addresses its relay can reach{OFF}")
    sdp, tally = trim_unreachable_candidates(MAC_ANSWER, CELLULAR_OFFER)
    addrs = offered_addresses(sdp)

    check(not any(":" in a for a in addrs),
          "no IPv6 candidate is offered — the unanswerable CreatePermission "
          "that ran WebKit's 39 750 ms schedule is gone",
          f"the phone is still offered IPv6: {[a for a in addrs if ':' in a]}")
    check("192.168.1.100" not in addrs,
          "the Mac's LAN address is not offered to a phone that is not on the LAN",
          "a cellular phone is still offered 192.168.1.100")
    check("198.51.100.6" in addrs and "203.0.113.4" in addrs,
          "the relay and reflexive addresses survive — there is still a path",
          f"the working path was trimmed too: {addrs}")
    check(tally == {"ipv6": 4, "lan": 2, "kept": 3,
                    "fallback": 0, "reflexive": 3,
                    "offer_tally": {"host": 1, "srflx": 1, "relay": 1,
                                    "mdns": 0}},
          f"the log line counts what went: {tally}",
          f"tally is wrong: {tally}")


def test_wifi_keeps_the_fast_path() -> None:
    print(f"{BOLD}A phone ON the LAN keeps the direct path it wins on{OFF}")
    sdp, _ = trim_unreachable_candidates(MAC_ANSWER, WIFI_OFFER)
    addrs = offered_addresses(sdp)

    check(addrs.count("192.168.1.100") == 2,
          "192.168.1.100 is still offered on both m-lines — the host<->host "
          "pair that ran 9.8 minutes is untouched",
          f"the LAN candidate was trimmed from a same-LAN phone: {addrs}")
    check(not any(":" in a for a in addrs),
          "IPv6 still goes: the LAN pair that actually wins is IPv4",
          f"IPv6 survived: {[a for a in addrs if ':' in a]}")


def test_mdns_offer_keeps_the_lan_candidate() -> None:
    print(f"{BOLD}An mDNS-obfuscated offer candidate is 'cannot tell', "
          f"not 'the phone is elsewhere'{OFF}")
    sdp, tally = trim_unreachable_candidates(MAC_ANSWER, MDNS_OFFER)
    addrs = offered_addresses(sdp)

    check(addrs.count("192.168.1.100") == 2,
          "the Mac's LAN host candidate is kept on both m-lines even "
          "though the offer's own host candidate is a `.local` name the "
          "trim cannot parse — an unknown must not be read as a vote for "
          "'provably elsewhere'",
          f"the LAN candidate was dropped against an unparseable offer: "
          f"{addrs}")
    check(tally["lan"] == 0,
          "the tally agrees: nothing was dropped for being off-LAN",
          f"lan should be 0 against an mDNS-only offer: {tally['lan']}")


def test_offer_tally_counts_mdns_and_never_leaks_an_address() -> None:
    print(f"{BOLD}The offer tally is counts only, and mDNS is its own "
          f"bucket{OFF}")
    _, tally = trim_unreachable_candidates(MAC_ANSWER, MDNS_OFFER)
    check(tally["offer_tally"] ==
          {"host": 0, "srflx": 1, "relay": 0, "mdns": 1},
          f"the obfuscated host candidate is counted as mdns, not host: "
          f"{tally['offer_tally']}",
          f"offer tally is wrong: {tally['offer_tally']}")
    check(_MDNS_NAME not in repr(tally) and "203.0.113.4" not in repr(tally),
          "no address from the offer appears anywhere in the tally, "
          "counts only — matching the rule the rest of this row follows",
          f"an address leaked into the log row: {tally}")

    _, cellular_tally = trim_unreachable_candidates(MAC_ANSWER, CELLULAR_OFFER)
    check(cellular_tally["offer_tally"] ==
          {"host": 1, "srflx": 1, "relay": 1, "mdns": 0},
          f"a literal-address offer counts host/srflx/relay and no mdns: "
          f"{cellular_tally['offer_tally']}",
          f"offer tally is wrong for a literal offer: "
          f"{cellular_tally['offer_tally']}")

    # An IPv6 host candidate also fails to parse as four dotted octets, and
    # a real Safari offer carries several of them beside the one `.local`
    # name. Folding them into `mdns` made this instrument read `mdns: 4`
    # against a phone that obfuscated exactly one candidate — the precise
    # kind of lying tally that cost a day of reconstruction here already.
    ipv6_offer = "\r\n".join([
        "v=0",
        "m=audio 9 UDP/TLS/RTP/SAVPF 111",
        f"a=candidate:a 1 udp 2130706431 {_MDNS_NAME} 55001 typ host",
        "a=candidate:b 1 udp 2130706430 fe80::1 55002 typ host",
        "a=candidate:c 1 udp 2130706429 2a00:23c7::5 55003 typ host",
        "a=candidate:d 1 udp 2130706428 192.168.1.76 55004 typ host",
        "a=candidate:e 1 udp 1694498815 203.0.113.4 55005 typ srflx",
        "",
    ])
    _, v6_tally = trim_unreachable_candidates(MAC_ANSWER, ipv6_offer)
    check(v6_tally["offer_tally"] ==
          {"host": 3, "srflx": 1, "relay": 0, "mdns": 1},
          f"IPv6 host candidates count as hosts, not as mDNS obfuscation — "
          f"only the `.local` name is mdns: {v6_tally['offer_tally']}",
          f"IPv6 hosts were miscounted as mdns: {v6_tally['offer_tally']}")


def test_never_leaves_a_section_pathless() -> None:
    print(f"{BOLD}A trim that would offer no path at all does not happen{OFF}")
    v6_only = "\r\n".join([
        "v=0",
        "m=audio 9 UDP/TLS/RTP/SAVPF 111",
        "a=candidate:2 1 udp 2130706431 2a00:23c7:503b:4101::69c 51003 typ host",
        "a=candidate:3 1 udp 2130706431 2a00:23c7:503b:4101::6a0 51004 typ host",
        "",
    ])
    sdp, _ = trim_unreachable_candidates(v6_only, CELLULAR_OFFER)
    check(offered_addresses(sdp) == offered_addresses(v6_only),
          "an answer with nothing but IPv6 is handed over whole — a phone "
          "with a doomed path can still try; a phone with no path cannot",
          "the only candidates in the answer were trimmed away")


def test_the_address_the_relay_refuses_never_goes_out() -> None:
    print(f"{BOLD}A Mac with no STUN/TURN of its own still does not hand a "
          f"cellular phone its LAN address{OFF}")
    # The exact shape. The Mac gathered nothing but IPv6 and its
    # own 192.168 host address — no srflx, no relay — and the old
    # all-or-nothing valve handed the lot over. coTURN answered with `A peer IP
    # 192.168.1.60 denied in the range: 192.168.0.0-192.168.255.255` and ICE
    # burned ~63 s before failing,
    # twice. The LAN line is the one that produces that error.
    no_reflexive = "\r\n".join([
        "v=0",
        "m=audio 9 UDP/TLS/RTP/SAVPF 111",
        "a=candidate:1 1 udp 2130706431 192.168.1.60 51001 typ host",
        "a=candidate:2 1 udp 2130706431 2a00:23c7:503b:4101::69c 51002 typ host",
        "a=candidate:3 1 udp 2130706431 2a00:23c7:503b:4101::6a0 51003 typ host",
        "",
    ])
    sdp, tally = trim_unreachable_candidates(no_reflexive, CELLULAR_OFFER)
    addrs = offered_addresses(sdp)

    check("192.168.1.60" not in addrs,
          "the private address its relay answers with an ERROR is not "
          "offered, even when everything else is doomed too",
          f"the phone is still handed 192.168.1.60: {addrs}")
    check(len(addrs) == 2 and all(":" in a for a in addrs),
          "...and the IPv6 candidates stay, because a phone with IPv6 of "
          "its own reaches them",
          f"there is no path left at all: {addrs}")
    check(tally["fallback"] == 1 and tally["reflexive"] == 0,
          "...and the log says both that this Mac had no STUN/TURN "
          "candidate and that the fallback had to run",
          f"the shape of the failure is not in the tally: {tally}")


def test_malformed_lines_are_left_alone() -> None:
    print(f"{BOLD}Anything that does not parse is not guessed at{OFF}")
    odd = "\r\n".join([
        "v=0",
        "m=audio 9 UDP/TLS/RTP/SAVPF 111",
        "a=candidate:9 1 udp 2130706431",
        "a=candidate:1 1 udp 2130706431 192.168.1.100 51001 typ host",
        "a=candidate:7 1 udp 16777215 198.51.100.6 51007 typ relay",
        "",
    ])
    sdp, _ = trim_unreachable_candidates(odd, CELLULAR_OFFER)
    check("a=candidate:9 1 udp 2130706431" in sdp,
          "a truncated candidate line survives the rewrite untouched",
          "a line that could not be parsed was dropped")
    check(offered_addresses(sdp) == ["198.51.100.6"],
          "the parseable ones are still judged on their merits",
          f"parseable candidates were mishandled: {offered_addresses(sdp)}")


def test_no_turn_answers_byte_for_byte() -> None:
    """Local dev (ADR 0008) has no TURN, so host candidates are the ONLY
    path. A real peer, a real offer, real candidates off this machine."""
    print(f"{BOLD}With no TURN configured the answer is untouched{OFF}")

    async def run() -> tuple[str, str]:
        phone = RTCPeerConnection()
        phone.createDataChannel("vori")
        await phone.setLocalDescription(await phone.createOffer())
        peer = MacPeer(protocol_version=1, turn=None, state_mode=True)
        answered = await peer.answer(phone.localDescription.sdp)
        raw = peer._pc.localDescription.sdp
        await peer.close()
        await phone.close()
        return answered, raw

    answered, raw = asyncio.run(run())
    check(answered == raw,
          "the phone is handed exactly what aiortc produced, byte for byte",
          "the no-TURN answer was rewritten")
    check(len(offered_addresses(answered)) > 0,
          f"and it still carries candidates ({len(offered_addresses(answered))})",
          "the no-TURN answer carries no candidates at all — bad fixture")
    return raw


def test_the_premise_is_still_true(real_answer: str) -> None:
    """The bug needs this Mac to advertise addresses a phone's relay cannot
    be given permission for. It does — aioice's `get_host_addresses` drops
    only loopback and scoped link-local, so every global IPv6 on en0 goes
    into the answer. If a future aiortc stops doing that, the trim becomes
    dead weight and this is where that shows up."""
    print(f"{BOLD}This machine really does advertise what the trim removes{OFF}")
    v6 = [a for a in offered_addresses(real_answer) if ":" in a]
    try:
        from aioice.ice import get_host_addresses
        host_has_v6 = bool(get_host_addresses(use_ipv4=False, use_ipv6=True))
    except Exception:            # noqa: BLE001 -- can't tell: assume it has
        host_has_v6 = True
    if not v6 and not host_has_v6:
        # A CI runner (and any IPv4-only box) has no global IPv6 to
        # advertise, so there is nothing for the premise to observe. The
        # trim is still exercised below on a synthesised relay line.
        print("  (this host has no global IPv6 address: the premise cannot "
              "be observed here)")
    else:
        check(len(v6) > 0,
              f"aiortc put {len(v6)} IPv6 host candidate(s) in a real answer",
              "no IPv6 in the real answer — re-check whether the trim is still needed")

    # The same real answer, once a relay exists beside it: the production
    # shape, where the trim is armed and every doomed line must go.
    with_relay = real_answer.replace(
        "a=end-of-candidates",
        "a=candidate:r 1 udp 16777215 198.51.100.6 51007 typ relay "
        "raddr 203.0.113.4 rport 51006\r\na=end-of-candidates", 1)
    trimmed, _ = trim_unreachable_candidates(with_relay, CELLULAR_OFFER)
    check(not any(":" in a for a in offered_addresses(trimmed)),
          "and a cellular phone is offered none of them once a relay exists",
          f"IPv6 survived a real answer: "
          f"{[a for a in offered_addresses(trimmed) if ':' in a]}")
    check("198.51.100.6" in offered_addresses(trimmed),
          "while the relay it can actually use is still there",
          "the relay was trimmed out of a real answer")


def main() -> int:
    test_cellular()
    test_wifi_keeps_the_fast_path()
    test_mdns_offer_keeps_the_lan_candidate()
    test_offer_tally_counts_mdns_and_never_leaks_an_address()
    test_never_leaves_a_section_pathless()
    test_the_address_the_relay_refuses_never_goes_out()
    test_malformed_lines_are_left_alone()
    real_answer = test_no_turn_answers_byte_for_byte()
    test_the_premise_is_still_true(real_answer)
    print()
    if _fails:
        print(f"{RED}{len(_fails)} failed{OFF}")
        for f in _fails:
            print(f"  - {f}")
        return 1
    print(f"{GREEN}all passed{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
