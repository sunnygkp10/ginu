"""The browser as a real (earphones-only, capture-only) audio source.

design.md §2.2, browser-audio Step 2. `BrowserAudio` owns the `/audio`
client the same way `coreaudio_vpio` owns its Swift helper's pipes: registered
once, at construction, with the `StateServer` (`register_audio_client`,
`vori/state/server.py`), and everything downstream reads its `.source` /
`.sink` / `.hello` rather than reaching for the socket itself.

`BrowserFrameSource` and `BrowserSink` are the third caller of the seam
`vori/transport.py` names (`FrameSource` / `PlaybackSink`) — `coreaudio_vpio`
and `RemoteFrameSource`/`RemoteSink` are the first two. `BrowserSink` plays
for real as of Step 3 (design.md §2.2, §1.3, §1.4): float32 -> int16, cut
into 100 ms frames, stamped with a Python-side epoch and enqueued on
whichever `/audio` client is currently attached; `flush()` bumps the epoch
and clears the client's outbound queue of unsent speech, the same shape
`_AudioClient.flush` already gives `/audio` writers directly.

No import from `session.py` (§2.2): this module knows nothing about turns,
barge-in or coupling, only frames and the wire.
"""
from __future__ import annotations

import socket
import threading
from typing import Callable

import numpy as np

from . import clock, ui
from .config import CFG
from .state.server import AUDIO_KIND_MIC, AUDIO_KIND_SPEECH

# design.md §1.2: 100 ms down-direction frames (2 400 samples / 4 800 bytes
# at the 24 kHz Kokoro renders — nowhere near ws.FrameReader's 4 MiB cap).
# Cutting at a fixed sample count rather than a fixed byte count keeps this
# correct however CFG.TTS_SAMPLE_RATE is set; the contract that constant
# carries — the rate every sink cuts frames at — is stated once, at
# `vori/platform/audio.py`'s `AudioCapabilities.playback_rate` (§2.2), not
# here.
_DOWN_FRAME_SAMPLES = round(CFG.TTS_SAMPLE_RATE * 0.1)

# design.md §1.6: "the session treats the source as live from the first mic
# frame after a hello, not from the hello" — and dead once neither has been
# seen for a while. This is the one signal a browser path has, so `.alive`
# asks the same "is this fresh" question the audio watchdog's `stall_after`
# asks of a native stream (`watchdog.py`), not a value read from it: this
# module knows nothing about the watchdog.
_ALIVE_WINDOW_S = 4.0


class BrowserFrameSource:
    """A `FrameSource` (transport.py) whose microphone is the page's
    `getUserMedia` track, delivered as int16 mic frames over `/audio`.

    `on_audio` is wired by `Ears.start()` / `rebind_source()`, exactly as
    for `coreaudio_vpio` or `RemoteFrameSource` — this class never calls it
    itself, except to detach in `stop()`.
    """

    def __init__(self) -> None:
        self.on_audio: Callable[[np.ndarray], None] = lambda frame: None

    def push(self, payload: bytes) -> None:
        """One `/audio` mic frame's payload -> float32 in [-1, 1) -> `on_audio`,
        on the `/audio` connection's own reader thread (design.md §1.2) —
        the same thread discipline `coreaudio_vpio._read_audio` and
        `RemoteFrameSource._push` already keep.

        A frame that isn't exactly `CFG.VAD_FRAME` samples is dropped, not
        reshaped: the page's worklet promises that size by construction
        (§1.4), so a mismatch means a stale build or a malformed frame, and
        `Ears._feed` was never built to re-chunk what it's handed.
        """
        pcm = np.frombuffer(payload, dtype="<i2").astype(np.float32) / 32768.0
        if pcm.size != CFG.VAD_FRAME:
            return
        self.on_audio(pcm)

    def stop(self) -> None:
        # The contract's whole ask (transport.py): stop calling on_audio.
        # The `/audio` socket is the page's connection, not this binding's,
        # and may outlive a rebind away and back (design.md §2.2).
        self.on_audio = lambda frame: None


class BrowserSink:
    """A `PlaybackSink` (transport.py) whose speaker is the page's
    playback worklet, reached over the same `/audio` connection
    `BrowserFrameSource` reads from.

    `get_client` is a callable rather than a stored reference (design.md
    §2.2's `BrowserAudio` owns the actual client and swaps it under
    reconnects/latest-wins) — the same indirection `control()` already
    uses, so a sink built once at session boot always plays through
    whichever connection is live *now*.

    `play()` never blocks: converting and slicing a chunk is a bounded
    numpy pass, and handing a slice to `_AudioClient.send_audio` only ever
    enqueues (`vori/state/server.py`). With no client attached, every
    would-be frame is dropped and counted rather than buffered — there is
    nowhere to buffer it that keeps `play()`'s non-blocking promise, and a
    reconnecting page gets fresh audio, not a backlog.

    `flush()` bumps the epoch the wire header carries (design.md §1.3)
    before anything else, so the very next `play()` — even one already
    racing this call — cannot carry the old epoch, and tells the current
    client to drop its unsent queue and learn the new epoch.
    """

    def __init__(self, get_client: Callable[[], object | None]) -> None:
        self._get_client = get_client
        self._epoch = 0
        self._seq = 0
        self.drops = 0

    def play(self, block: np.ndarray, kind: int = AUDIO_KIND_SPEECH) -> None:
        # `kind` defaults to speech (the ordinary TTS path, unchanged) —
        # `coupling.measure_over_seam` and `self_check` pass
        # `AUDIO_KIND_PROBE` instead, so a log can tell a chime from a
        # sentence (design.md, browser-audio Step 4b's residual).
        pcm = np.asarray(block, dtype=np.float32).reshape(-1)
        if pcm.size == 0:
            return
        payload = np.clip(pcm * 32767.0, -32768, 32767).astype("<i2")
        client = self._get_client()
        for i in range(0, payload.size, _DOWN_FRAME_SAMPLES):
            chunk = payload[i:i + _DOWN_FRAME_SAMPLES]
            if client is None:
                self.drops += 1
                continue
            client.send_audio(kind, self._epoch, self._seq, chunk.tobytes())
            self._seq = (self._seq + 1) & 0xFFFFFFFF

    def flush(self) -> None:
        self._epoch = (self._epoch + 1) & 0xFFFF
        client = self._get_client()
        if client is not None:
            client.flush(self._epoch)


class BrowserAudio:
    """Owns the `/audio` client end to end: registers with the
    `StateServer`, turns inbound mic frames into `BrowserFrameSource`
    calls, and remembers the page's `hello`.

    `state_server` may be `None` (state server off, F11, or simply not
    built when a caller constructs this) — nothing here reaches for the
    socket itself, so a missing server just means no client ever arrives,
    the same failure shape as a page that never opened one.
    """

    def __init__(self, state_server) -> None:
        self.source = BrowserFrameSource()
        self.sink = BrowserSink(lambda: self._client)
        self.hello: dict = {}
        # design.md §3.3, Step 4a: the page's own self-reported readiness —
        # "loading" | "mic-denied" | "mic-silent" | "ready" (never
        # "no-session": that state means the page never reached a socket
        # to say so over). Starts "loading" so a session that boots before
        # any page has ever connected reads the honest default rather than
        # a stale "ready" left over from nothing.
        self.state: str = "loading"
        # Step 4b (design.md §4.3/§4.4): the session's hook onto "a hello
        # just arrived" — posture and device-change reprobing both start
        # here. A plain callable, same shape as `on_audio`, so this module
        # still imports nothing from `session.py`; it knows a hello landed,
        # not what a posture decision is for.
        self.on_hello: Callable[[dict], None] = lambda hello: None
        self._client = None
        self._last_mic_frame_at = 0.0
        self._lock = threading.Lock()
        if state_server is not None:
            state_server.register_audio_client(self._on_client)

    def _on_client(self, client) -> None:
        """`register_audio_client`'s hook (design.md §1.6): latest wins — a
        second `/audio` connection is the same page reloaded, and the only
        rule that cannot leave two pages both believing they own the
        microphone is to end the first one."""
        with self._lock:
            old, self._client = self._client, client
        # A reload is a new page instance — its readiness starts over,
        # rather than reading whatever the old connection last reported
        # (design.md §1.6's "latest wins" applied to §3.3's states too).
        self.state = "loading"
        if old is not None and old is not client:
            # `old.close()` alone closes the fd from THIS thread while the
            # old connection's own `_serve_audio` thread is (ordinarily)
            # blocked reading it — and on macOS/BSD, closing a socket out
            # from under a concurrent blocking read does not reliably wake
            # it (measured: the old client sat "open" for the reader,
            # `recv()` still blocking, no FIN ever seen). `shutdown()`
            # operates on the live connection rather than the local fd
            # table, so it wakes the blocked read immediately regardless of
            # which thread called it — the standard fix for exactly this,
            # and cheap insurance even on platforms where plain close()
            # would have been enough.
            try:
                old.conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            old.close()
        client.on_binary = self._on_binary
        client.on_text = self._on_text

    def _on_binary(self, kind: int, epoch: int, seq: int, payload: bytes) -> None:
        del epoch, seq  # diagnostic only on the way up (design.md §1.3)
        if kind != AUDIO_KIND_MIC:
            return
        self._last_mic_frame_at = clock.now()
        self.source.push(payload)

    def _on_text(self, msg: dict) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("kind")
        if kind == "hello":
            self.hello = msg
            # design.md §3.3: hello can only ever carry a state the page
            # reaches with a live track already in hand (mic-silent,
            # ready) — the earlier states (loading, mic-denied, no-session)
            # arrive as their own "state" message below instead, because
            # hello's other fields (constraints/settings/devices) don't
            # exist before a track resolves.
            state = msg.get("state")
            if state:
                self._set_state(state, "")
            # Called on THIS connection's reader thread (same as
            # `_on_binary`/`self.source.push`, docstring above) — a hook
            # that blocks waiting for more mic frames (the coupling probe)
            # must move itself to another thread or it starves the frames
            # it's waiting to hear.
            self.on_hello(msg)
        elif kind == "state":
            self._set_state(msg.get("state", self.state), msg.get("detail", ""))
        elif kind == "consumed":
            # design.md §1.3: the playback worklet's own count, every
            # ~100 ms. Logged for the record — `Mouth.playback_position`
            # (mouth.py:875-885) stays wall-clock, nothing here feeds it.
            ui.diagnostic(
                "audio",
                f"[browser] consumed epoch={msg.get('epoch')} "
                f"seq={msg.get('seq')} samples={msg.get('samples')} "
                f"underruns={msg.get('underruns')}",
                ui.DEBUG,
            )

    def _set_state(self, state: str, detail: str) -> None:
        """design.md §3.3: the page's own readiness word, on change only —
        `machinepen.note_audio_health`'s "aec" slot already carries F1's
        `"browser: no client"` (session.py's watchdog `restart()`), so this
        writes the same slot with what the page itself is seeing, which is
        the more specific of the two whenever a page is actually attached.

        This is a **transport**'s state, not the desktop's (ADR 0036,
        platform-independence T2.4): `machine.mic_permission` now has a real
        writer in `vori/mic.py`, asking the OS through
        `platform.services.MicPermission` directly. `mic-denied` used to be
        written there too, back when the page's own `getUserMedia` result was
        the only signal the session had — conflating a phone's browser
        permission with the Mac's TCC grant. It stays here, in
        `audio_health`, which is what it always was: a diagnosis for this
        transport, not a permission for this machine.
        """
        if state == self.state:
            return
        self.state = state
        from .state import machinepen
        verdict = f"browser: {state}" + (f" ({detail})" if detail else "")
        machinepen.note_audio_health("aec", verdict)

    @property
    def alive(self) -> bool:
        """A client has sent a hello and a mic frame within the last
        `_ALIVE_WINDOW_S` (design.md §2.2)."""
        return (self._client is not None and bool(self.hello)
                and clock.now() - self._last_mic_frame_at <= _ALIVE_WINDOW_S)

    def control(self, msg: dict) -> None:
        """Send a text control message to the current client, if any —
        `probe`/`posture` (§4) and `/remeasure`'s `force`, from Step 4b on.
        A no-op with nothing attached, the same posture every other control
        path on this seam takes."""
        client = self._client
        if client is not None:
            client.send_text(msg)
