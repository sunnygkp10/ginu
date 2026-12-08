#!/usr/bin/env python3
"""An aiortc peer playing the phone's role, end to end.

remote-build-plan.md remote/12: the fake-Mac harness's other half. Where
`fake_remote_server.py` (remote/4) stands in for the EC2 server, this stands
in for the phone — the only member of the harness that has to speak real
WebRTC, because ICE/DTLS/SCTP aren't a JSON stub away. It exists so the whole
Mac side (pairing, audio both ways, gestures, reconnect) is developable
against a real peer with zero phone, zero browser, and it doubles as the
proof, on this machine, that decision 2's call — aiortc, on its own thread —
actually installs and actually gathers a connection before anything
load-bearing (remote/13 onward) depends on it.

Deliberately dependency-free of `vori` itself: the real phone is a browser
running JS served by the server repo and has never heard of this package;
this fixture keeps that boundary honest the same way `fake_remote_server.py`
stays stdlib-only. `DEFAULT_PROTOCOL_VERSION` below is a plain constant that
happens to match `vori.config.CFG.REMOTE_PROTOCOL_VERSION` — not imported
from it.

wire-protocol.md §2 is the phone's side of signalling: pair (fresh or
resumed), post one complete non-trickle offer (ADR 0001), poll for the
answer every 1s up to 30s. aiortc makes the non-trickle half free —
`RTCPeerConnection.setLocalDescription()` already blocks until ICE gathering
is complete before returning (see its source: `await self.__gather()` runs
inline), so there is no separate "wait for gathering" step to get wrong; the
SDP handed to `post_offer()` already carries every candidate.

wire-protocol.md §3 is the data-channel handshake once the peer connection
is up: the phone's `hello` (role, protocol_version, columns, capability).
§4.3-4.5 are the phone->Mac messages (`gesture`, `text`, `control`) exposed
here as thin `send_*` helpers over the wire's exact JSON shapes.

Importable by tests:

    from fake_phone import FakePhone, PhoneRefused, AnswerTimeout
    phone = FakePhone(srv.base_url)
    phone.pair(token, passcode)
    ...

Runnable standalone for manual poking against a real fake server:

    uv run scripts/fake_phone.py --url http://127.0.0.1:8765 \\
        --token 3f9a1c --passcode 048213 [--wav clip.wav]

Verify:

    uv run scripts/test_fake_phone.py
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

import numpy as np
from aiortc import (
    RTCConfiguration,
    RTCIceServer,
    RTCPeerConnection,
    RTCSessionDescription,
)
from aiortc.contrib.media import MediaPlayer
from aiortc.mediastreams import MediaStreamError

# wire-protocol.md §2.5: the phone's own polling cadence for the answer —
# this is the caller's loop, same as remote/5's client.py holds none of its
# own cadence either.
ANSWER_POLL_INTERVAL_S = 1.0
ANSWER_POLL_GIVEUP_S = 30.0

# wire-protocol.md §3 / §7 — see the module docstring on why this is a plain
# constant rather than an import of vori.config.CFG.REMOTE_PROTOCOL_VERSION.
DEFAULT_PROTOCOL_VERSION = 1

_TIMEOUT_S = 5.0


class PhoneRefused(Exception):
    """wire §2.4: the byte-identical bland refusal came back. Carries
    whatever message the server sent (real for schema errors, bland for
    everything else) — this fixture doesn't need to hide it from itself."""


class AnswerTimeout(Exception):
    """wire §2.5: no answer within the phone's own give-up window. A real
    phone hands this to its reconnect logic; here it's just raised."""


@dataclass(frozen=True)
class PairResult:
    credential: str
    duration_seconds: int
    turn: dict | None


def _post(base_url: str, path: str, payload: dict) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        base_url + path,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw else {})


def _refusal_message(body: dict) -> str:
    return body.get("message") or body.get("error") or "refused"


def _ice_servers(turn: dict | None) -> list[RTCIceServer]:
    # wire-protocol.md §2.2: `turn` is null when the server has no TURN
    # configured (ADR 0008) — local dev's correct state.
    if not turn:
        return []
    return [
        RTCIceServer(
            urls=turn["urls"], username=turn.get("username"), credential=turn.get("password")
        )
    ]


class FakePhone:
    """One phone's worth of state: base URL, credential, peer connection,
    data channel. Not thread-safe and not meant to be — one asyncio loop
    drives it, the same as `RTCPeerConnection` itself expects."""

    def __init__(
        self,
        base_url: str,
        *,
        columns: int = 40,
        capability_display: bool = True,
        protocol_version: int = DEFAULT_PROTOCOL_VERSION,
        verbose: bool = False,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._columns = columns
        self._capability_display = capability_display
        self._protocol_version = protocol_version
        self._verbose = verbose

        self._credential: str | None = None
        self._ice_servers: list[RTCIceServer] = []
        self._pc: RTCPeerConnection | None = None
        self._dc: Any = None
        self._dc_open = asyncio.Event()
        self._player: MediaPlayer | None = None  # keeps the wav track alive

        self.received: list[dict] = []  # every inbound `frame`/`session` message, in order
        self.rms_log: list[float] = []  # one entry per received audio frame
        # The same readings with their arrival clock, for tests that time
        # the *stop* of audio (remote/14's flush check) rather than its
        # amount — (time.monotonic(), rms, samples-in-frame).
        self.rms_timed: list[tuple[float, float, int]] = []

    # -- wire §2.2/§2.3: pairing, fresh or resumed --------------------------

    def pair(self, token: str, passcode: str) -> PairResult:
        status, body = _post(self._base_url, "/api/pair", {"token": token, "passcode": passcode})
        if status != 200:
            raise PhoneRefused(_refusal_message(body))
        return self._hold(body)

    def resume(self, credential: str) -> PairResult:
        status, body = _post(self._base_url, "/api/pair", {"credential": credential})
        if status != 200:
            raise PhoneRefused(_refusal_message(body))
        return self._hold(body)

    def _hold(self, body: dict) -> PairResult:
        self._credential = body["credential"]
        self._ice_servers = _ice_servers(body.get("turn"))
        return PairResult(
            credential=body["credential"],
            duration_seconds=body["duration_seconds"],
            turn=body.get("turn"),
        )

    def session_disconnect(self) -> None:
        """wire §2.3: the phone's deliberate end, even with no data channel
        up to say goodbye on."""
        if self._credential is None:
            raise RuntimeError("session_disconnect requires a paired credential")
        status, body = _post(
            self._base_url, "/api/session/disconnect", {"credential": self._credential}
        )
        if status != 200:
            raise PhoneRefused(_refusal_message(body))

    # -- wire §2.5: the non-trickle offer / answer exchange ------------------

    async def open_peer(self) -> None:
        """Create the peer connection and its one data channel. Call before
        `attach_wav()` or `gather_offer()`."""
        config = RTCConfiguration(iceServers=self._ice_servers)
        self._pc = RTCPeerConnection(configuration=config)
        self._pc.on("track", self._on_track)
        self._dc = self._pc.createDataChannel("data")  # ordered, reliable — wire §1's defaults
        self._dc.on("open", self._on_open)
        self._dc.on("message", self._on_message)

    def attach_silence(self) -> None:
        """Send a silence-generating audio track (aiortc's own). Two jobs:
        it stands in for a real phone's always-on mic track when a test has
        nothing to say, and — because answers cannot add m-lines — it is
        what makes the offer carry an audio section the Mac's sink track
        (remote/14) can ride back on. Same ordering rule as `attach_wav`:
        after `open_peer()`, before `gather_offer()`."""
        if self._pc is None:
            raise RuntimeError("attach_silence requires open_peer() first")
        from aiortc.mediastreams import AudioStreamTrack

        self._pc.addTrack(AudioStreamTrack())

    def attach_wav(self, path: str) -> None:
        """Feed a wav file as this phone's outbound audio track. Must be
        called after `open_peer()` and before `gather_offer()` — aiortc
        negotiates tracks into the SDP at offer time, not after."""
        if self._pc is None:
            raise RuntimeError("attach_wav requires open_peer() first")
        player = MediaPlayer(path)
        if player.audio is None:
            raise ValueError(f"{path} has no audio track")
        self._pc.addTrack(player.audio)
        self._player = player

    async def gather_offer(self) -> str:
        """ADR 0001: gather the complete candidate set before returning
        anything. `setLocalDescription` already blocks on gathering — see
        the module docstring — so by the time this returns, the SDP is the
        one complete non-trickle offer the wire doc asks for."""
        if self._pc is None:
            await self.open_peer()
        offer = await self._pc.createOffer()
        await self._pc.setLocalDescription(offer)
        assert self._pc.iceGatheringState == "complete"
        return self._pc.localDescription.sdp

    def post_offer(self, sdp: str) -> None:
        if self._credential is None:
            raise RuntimeError("post_offer requires a paired credential")
        status, body = _post(
            self._base_url, "/api/signal/offer", {"credential": self._credential, "sdp": sdp}
        )
        if status != 200:
            raise PhoneRefused(_refusal_message(body))

    def poll_answer(
        self,
        interval_s: float = ANSWER_POLL_INTERVAL_S,
        giveup_s: float = ANSWER_POLL_GIVEUP_S,
    ) -> str:
        """wire §2.5: poll every `interval_s`, give up after `giveup_s`."""
        if self._credential is None:
            raise RuntimeError("poll_answer requires a paired credential")
        deadline = time.monotonic() + giveup_s
        while True:
            status, body = _post(
                self._base_url, "/api/signal/answer/poll", {"credential": self._credential}
            )
            if status != 200:
                raise PhoneRefused(_refusal_message(body))
            sdp = body.get("sdp")
            if sdp is not None:
                return sdp
            if time.monotonic() >= deadline:
                raise AnswerTimeout(f"no answer within {giveup_s}s")
            time.sleep(interval_s)

    # -- wire §3: the data-channel handshake ----------------------------------

    async def connect(
        self,
        *,
        token: str | None = None,
        passcode: str | None = None,
        credential: str | None = None,
        wav_path: str | None = None,
        silence: bool = False,
        answer_poll_interval_s: float = ANSWER_POLL_INTERVAL_S,
        answer_giveup_s: float = ANSWER_POLL_GIVEUP_S,
        open_timeout_s: float = 10.0,
    ) -> None:
        """Full round trip: pair, gather and post the offer, poll for the
        answer, open the data channel, send `hello`."""
        if credential is not None:
            self.resume(credential)
        else:
            if token is None or passcode is None:
                raise ValueError("connect() needs either credential= or token=+passcode=")
            self.pair(token, passcode)

        await self.open_peer()
        if wav_path is not None:
            self.attach_wav(wav_path)
        elif silence:
            self.attach_silence()

        sdp = await self.gather_offer()
        self.post_offer(sdp)

        answer_sdp = await asyncio.to_thread(
            self.poll_answer, answer_poll_interval_s, answer_giveup_s
        )
        await self._pc.setRemoteDescription(RTCSessionDescription(sdp=answer_sdp, type="answer"))

        await asyncio.wait_for(self._dc_open.wait(), timeout=open_timeout_s)
        self.send_hello()

    def send_hello(self) -> None:
        # wire §3: the phone's half of the handshake — role, version, and
        # the two facts only the phone knows about its own screen.
        self.send(
            {
                "type": "hello",
                "role": "phone",
                "protocol_version": self._protocol_version,
                "columns": self._columns,
                "capability": {"display": self._capability_display},
            }
        )

    # -- once the channel is open: send / receive -----------------------------

    def send(self, obj: dict) -> None:
        if self._dc is None or self._dc.readyState != "open":
            raise RuntimeError("data channel is not open")
        self._dc.send(json.dumps(obj))

    def send_swipe(self, direction: str) -> None:
        self.send({"type": "gesture", "kind": "swipe", "direction": direction})  # wire §4.3

    def send_scroll(self, delta: int) -> None:
        self.send({"type": "gesture", "kind": "scroll", "delta": delta})  # wire §4.3

    def send_text(self, text: str) -> None:
        self.send({"type": "text", "text": text})  # wire §4.4

    def send_control(self, kind: str, **fields: Any) -> None:
        self.send({"type": "control", "kind": kind, **fields})  # wire §4.5

    def _on_open(self) -> None:
        self._dc_open.set()

    def _on_message(self, raw: Any) -> None:
        try:
            msg = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return  # not this fixture's job to validate the Mac's output
        self.received.append(msg)
        if self._verbose and msg.get("type") in ("frame", "session"):
            print(json.dumps(msg))

    async def _on_track(self, track: Any) -> None:
        if track.kind != "audio":
            return
        while True:
            try:
                frame = await track.recv()
            except MediaStreamError:
                return
            raw = frame.to_ndarray()
            pcm = raw.astype(np.float32)
            if pcm.size and np.issubdtype(raw.dtype, np.integer):
                pcm /= 32768.0
            rms = float(np.sqrt(np.mean(np.square(pcm)))) if pcm.size else 0.0
            self.rms_log.append(rms)
            # Samples per channel: `frame.samples` is the per-channel count
            # whatever the layout, which is what a duration sum wants.
            self.rms_timed.append((time.monotonic(), rms, int(frame.samples)))
            if self._verbose:
                print(f"# audio rms={rms:.4f}")

    @property
    def ice_gathering_state(self) -> str | None:
        return self._pc.iceGatheringState if self._pc is not None else None

    async def close(self) -> None:
        if self._pc is not None:
            await self._pc.close()


async def _run_cli(args: argparse.Namespace) -> None:
    phone = FakePhone(args.url, columns=args.columns, verbose=True)
    await phone.connect(
        token=args.token,
        passcode=args.passcode,
        credential=args.credential,
        wav_path=args.wav,
    )
    print("# connected — hello sent, listening (ctrl-c to quit)")
    try:
        while True:
            await asyncio.sleep(3600)
    except asyncio.CancelledError:
        pass
    finally:
        await phone.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--url", required=True, help="the fake or real server's base URL")
    ap.add_argument("--token")
    ap.add_argument("--passcode")
    ap.add_argument("--credential", help="resume with a stored credential instead of pairing")
    ap.add_argument("--columns", type=int, default=40)
    ap.add_argument("--wav", help="a wav file to send as this phone's audio track")
    args = ap.parse_args()

    if not args.credential and not (args.token and args.passcode):
        ap.error("need --credential, or both --token and --passcode")

    try:
        asyncio.run(_run_cli(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
