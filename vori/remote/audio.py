"""Remote audio: the sink the mouth plays into, and the source the ears
hear, over WebRTC.

remote-build-plan.md remote/14 + remote/15 (Phase C). `RemoteSink`
implements `transport.PlaybackSink` — the contract remote/1 wrote down: take
float32 mono at `CFG.TTS_SAMPLE_RATE`, never block longer than the chunk
being handed over lasts, and make `flush()` mean silence *now*, because
barge-in's kill time is measured against it.

The shape is a bounded queue between two clocks. The mouth's play thread
pushes whenever it pushes — ~100 ms chunks when the ducking path paces it
(`_push_chunked`), a whole sentence at once when the plain speaker leg does
— and `SinkTrack.recv()`, on the remote thread's asyncio loop, pulls exactly
one 20 ms Opus-sized frame at a time, paced by the wall clock, synthesising
silence when the queue runs dry so the connection stays warm through pauses.
Between them, `play()` only ever appends under a lock and drops-oldest past
the cap: a stalled network must never back-pressure the mouth's play loop
into blocking — that budget belongs to barge-in, not to WebRTC.

Resampling is 24 kHz float32 -> 48 kHz s16 by linear interpolation — an
exact 2x upsample of already-band-limited Kokoro output, so there is
nothing above 12 kHz for the naive method to fold back down.

`RemoteFrameSource` is the other direction (remote/15): a `FrameSource`
(remote/1's contract) fed by the inbound track. Its pump coroutine lives on
the remote thread's loop — `track.recv()` is that loop's to await — and
pushes 16 kHz float32 mono frames of exactly `CFG.VAD_FRAME` samples into
`on_audio`, from the remote thread, exactly as the AEC helper pushes from
its reader thread today. Silence needs no synthesising here: a live
browser's Opus stream carries its silence as real frames of (near-)zeros at
full cadence, so the pass-through *is* the "zero-frames at frame cadence"
the contract asks for, and the watchdog's `last_frame_at` keeps advancing.
When the connection actually drops, frames stop entirely — per the
remote/15 guard in `session._start_watchdog` that is deliberately *not*
fixed with a PortAudio rebuild: a dropped walk is the reconnect engine's
job.

What frames stopping does NOT mean is that the phone has gone. Measured
: inbound frames stopped dead
while the phone's own `RTCIceCandidatePair.bytesSent` kept climbing at
39-45 kbps and the outbound leg kept pulling 50 frames a second off
`SinkTrack`. One direction of one connection died; the peer was there the
whole time. So this source's job ends at reporting what it can see, and
`session._wire_remote`'s peer tick corroborates against the data channel
before anything acts on it — see the silence rules there.

Downsampling (48 kHz -> 16 kHz is the negotiated-Opus common case) is
grouped-mean decimation when the ratio is integral — a boxcar low-pass and
decimate in one cheap pass — and linear interpolation otherwise.

The phone leg is too quiet at
maximum device volume, and nothing reachable on the phone can fix it — the
PhoneCall volume scale iOS forces on any app using its echo canceller is
already pinned at maximum. `_to_48k_s16` used to apply `CFG.
REMOTE_REPLY_GAIN_DB` here, and only here, to recover it — but that stage
and `Mouth`'s matching `LOCAL_REPLY_GAIN_DB` were each a flat per-leg guess
at Kokoro's headroom, and neither could see the sentence actually being
said. Both were replaced with
one per-sentence loudness stage upstream of every sink
(`vori.mouth.Mouth._synth_loop`, before the play queue this module reads
from even exists) — see `audio_dsp.normalize_sentence`. `RemoteSink`
receives already-normalised audio and does not gain it again; the
`np.clip` in `_to_48k_s16` below is the never-fires int16 safety net, the
same role it always had.
"""
from __future__ import annotations

import asyncio
import fractions
import threading
import time
from typing import Any

import numpy as np

from ..config import CFG

# The track's fixed output format: what Opus wants to be fed.
TRACK_RATE = 48_000
FRAME_20MS = TRACK_RATE // 50          # 960 samples per 20 ms frame

# The queue's cap, in samples at TRACK_RATE. Generous on purpose: with
# DUCK_IN_SPEAKER_MODE off the mouth hands a *whole sentence* to `play()` in
# one call and paces by sleeping, so the queue legitimately holds one full
# sentence. The cap exists for the pathological case — a wedged track task
# accumulating sentence after sentence — where drop-oldest keeps `play()`
# non-blocking and bounded, which is the whole contract.
_MAX_BUFFER_SAMPLES = TRACK_RATE * 60


class _RateLogger:
    """Counts calls on a hot path and writes at most one row a second.

    Neither `RemoteSink.play`
    nor `SinkTrack.recv` counted anything, so "the mouth pushed audio" and
    "frames left the machine" were indistinguishable from the Mac's own
    logs — the second morning lost to that exact blind spot. Cheap enough
    to sit uninstrumented in a per-frame call: the counting is an int
    increment, and the write only happens once a second no matter how hot
    the path runs.
    """

    def __init__(self, event: str) -> None:
        self._event = event
        self._calls = 0
        self._totals: dict[str, int] = {}
        self._last_at = 0.0

    def tick(self, **counts: int) -> None:
        self._calls += 1
        for key, value in counts.items():
            self._totals[key] = self._totals.get(key, 0) + value
        now = time.monotonic()
        if now - self._last_at < 1.0:
            return
        self._last_at = now
        from . import log as remote_log
        remote_log.event(self._event, frames=self._calls, **self._totals)
        self._calls = 0
        self._totals = {}


# `_apply_reply_gain` (CFG.REMOTE_REPLY_GAIN_DB, gain then a memoryless
# tanh knee) used to live here: the audio this module receives is already
# normalised, once, per sentence, upstream of the sink split — see
# `vori.audio_dsp.normalize_sentence` and `vori.mouth.Mouth._synth_loop`.


def _to_48k_s16(block: np.ndarray) -> np.ndarray:
    """float32 mono @ CFG.TTS_SAMPLE_RATE -> int16 mono @ 48 kHz.

    `block` is already loudness-normalised by the time it reaches here
    (`Mouth._synth_loop`); the `np.clip` below is a never-fires int16
    safety net, not a second limiter."""
    pcm = np.asarray(block, dtype=np.float32).reshape(-1)
    if pcm.size == 0:
        return np.empty(0, dtype=np.int16)
    src_rate = CFG.TTS_SAMPLE_RATE
    if src_rate != TRACK_RATE:
        n_out = int(round(pcm.size * TRACK_RATE / src_rate))
        x_out = np.arange(n_out, dtype=np.float64) * (pcm.size / n_out)
        pcm = np.interp(x_out, np.arange(pcm.size, dtype=np.float64), pcm)
    return np.clip(pcm * 32767.0, -32768, 32767).astype(np.int16)


class RemoteSink:
    """A `PlaybackSink` whose speaker is a phone.

    Construct it, hand `sink.track` to the peer (`MacPeer.add_track`,
    before `answer()` — aiortc negotiates tracks at SDP time), and hand the
    sink itself to `mouth.switch_sink()`. The two consumers never meet: the
    mouth thread touches only `play`/`flush`, the track only `_pull`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buffer = np.empty(0, dtype=np.int16)
        self.track = SinkTrack(self)
        # §5's blind spot, the Mac-side half: proves the mouth is actually
        # handing chunks to the sink, independent of whether they ever
        # leave (see `SinkTrack._recv_log`, the other half).
        self._play_log = _RateLogger("sink_play")

    # -- the PlaybackSink contract (transport.py) --------------------------

    def play(self, block: np.ndarray) -> None:
        """Append one chunk. Never blocks: the conversion is a bounded
        numpy pass and the append is drop-oldest under a lock held for
        microseconds."""
        converted = _to_48k_s16(block)
        if converted.size == 0:
            return
        with self._lock:
            self._buffer = np.concatenate([self._buffer, converted])
            if self._buffer.size > _MAX_BUFFER_SAMPLES:
                # Drop-oldest: the freshest audio is the sentence being
                # said now, and that is the one barge-in timing cares about.
                self._buffer = self._buffer[-_MAX_BUFFER_SAMPLES:]
        self._play_log.tick(samples=int(converted.size))

    def flush(self) -> None:
        """The barge-in cut. Everything queued Mac-side dies here; what has
        already crossed the wire (~one frame in flight plus the phone's own
        jitter buffer) is the floor no Mac-side code can lower."""
        with self._lock:
            self._buffer = np.empty(0, dtype=np.int16)

    # -- the track's side --------------------------------------------------

    def _pull(self, n: int) -> np.ndarray:
        """Exactly `n` samples: what's queued, padded with silence — the
        connection stays warm through pauses (FrameSource's twin rule,
        applied outbound)."""
        with self._lock:
            take = self._buffer[:n]
            self._buffer = self._buffer[n:]
        if take.size < n:
            take = np.concatenate(
                [take, np.zeros(n - take.size, dtype=np.int16)])
        return take


class RemoteFrameSource:
    """A `FrameSource` whose microphone is a phone.

    Construct it, then `start(track)` from the remote loop thread when the
    peer's inbound track arrives (`MacPeer.on_track`), and hand the source
    to `ears.rebind_source()` — which sets `on_audio` to `Ears._feed`, the
    same wiring the AEC helper gets. `stop()` (the `FrameSource` contract:
    just stop calling `on_audio`) is idempotent and safe from any thread;
    tearing down the peer behind it stays the caller's job.
    """

    def __init__(self, *, frame_samples: int | None = None) -> None:
        self.on_audio = lambda frame: None
        self._frame_samples = frame_samples or CFG.VAD_FRAME
        self._stopped = False
        self._task: Any = None
        self._pending = np.empty(0, dtype=np.float32)
        # "Has this phone ever actually been audible, and is it still?" —
        # the fact `_wire_remote`'s peer tick decides on. `frames` counts,
        # `last_frame_at` is when the most recent one landed, and both are
        # written from the pump and read from the remote loop, which is the
        # same thread. `_started_at` is the anchor before the first frame,
        # so `silent_for` answers the same way whether the track never
        # arrived or arrived and stopped.
        self._started_at = time.monotonic()
        self.last_frame_at: float = 0.0
        self.frames = 0
        # Why inbound audio stopped, once — see `_exit`. The two counters
        # are rates rather than events: a decode that fails on every frame
        # and a consumer that raises on every frame are both survivable and
        # both need to be visible without writing a row 50 times a second.
        self._exit_logged = False
        self._decode_errors = 0
        self._consumer_errors = 0
        self._fault_logged_at = 0.0
        # The inbound twin of `RemoteSink._play_log` / `SinkTrack._recv_log`
        # (§5 of the same note): this one was already the twin of a blind
        # spot found on the mic-note's side, and stayed unfixed here too.
        self._push_log = _RateLogger("source_push")

    def start(self, track: Any) -> None:
        """Begin pumping `track` into `on_audio`. Must be called on the
        remote thread's loop (it schedules a coroutine there) — which is
        where `MacPeer.on_track` already fires."""
        self._task = asyncio.ensure_future(self._pump(track))

    def stop(self) -> None:
        self._stopped = True
        task = self._task
        if task is not None:
            try:
                task.get_loop().call_soon_threadsafe(task.cancel)
            except Exception:
                pass

    def silent_for(self, now: float | None = None) -> float:
        """Seconds since this phone was last audible.

        Measured from the last frame, or from construction if none has ever
        arrived — a track that never turned up and a track that stopped are
        the same fact to the person talking into it, and the caller should
        not have to tell them apart to decide the mic is in the wrong place.
        """
        now = time.monotonic() if now is None else now
        return now - max(self._started_at, self.last_frame_at)

    def _log_fault(self, event: str, error: Exception, count: int) -> None:
        """A per-frame fault, written at most once a second.

        The first one always lands — a single malformed frame is worth a
        row — and a fault that repeats at frame cadence becomes a rate
        rather than 50 rows a second in a file the whole drop analysis is
        read out of.
        """
        now = time.monotonic()
        if count > 1 and now - self._fault_logged_at < 1.0:
            return
        self._fault_logged_at = now
        from . import log as remote_log
        remote_log.event(event, error=f"{type(error).__name__}: {error}",
                         count=count)

    def _exit(self, why: str, error: str = "") -> None:
        """Say why the pump stopped, durably, exactly once.
        Inbound audio stopped four times in fifteen minutes
        while the phone's own `bytes_sent` kept climbing at 39-45 kbps, and
        the Mac's logs contained NOTHING between the last `source_push` and
        the watchdog hanging up seven seconds later. Both of this
        coroutine's exits were silent — a `return` on `MediaStreamError`
        and a bare `except Exception: return` — so "the track ended", "a
        frame was malformed" and "the consumer raised" were one
        indistinguishable absence of rows, and the only thing left to
        reason from was a watchdog firing. `watchdog-separates-arrived-from-
        discarded`: an absence of audio can never be allowed to mean only
        one thing.
        """
        if self._exit_logged:
            return
        self._exit_logged = True
        from . import log as remote_log
        remote_log.event("source_pump_exit", why=why, error=error,
                         frames=self.frames,
                         silent_s=round(self.silent_for(), 3))

    async def _pump(self, track: Any) -> None:
        from aiortc.mediastreams import MediaStreamError

        try:
            while not self._stopped:
                try:
                    frame = await track.recv()
                except MediaStreamError as e:
                    # The track ended. Frames just stop — the watchdog's cue,
                    # see the module doc — but the cue now arrives with a
                    # reason attached instead of as silence.
                    self._exit("track_ended", str(e))
                    return
                self._push(frame)
            self._exit("stopped")
        except asyncio.CancelledError:
            self._exit("cancelled")
            raise
        except Exception as e:
            # A malformed frame must not kill the pump's thread.
            self._exit("error", f"{type(e).__name__}: {e}")
            return

    def _push(self, frame: Any) -> None:
        try:
            pcm = _frame_to_16k_mono(frame)
        except Exception as e:
            # One bad frame, not the microphone. Counted so a stream of them
            # is visible as a rate rather than as silence.
            self._decode_errors += 1
            self._log_fault("source_frame_dropped", e, self._decode_errors)
            return
        if pcm.size == 0:
            return
        # BEFORE the consumer runs, not after. `last_frame_at` answers "did
        # a frame arrive", and a frame that arrived and then made `on_audio`
        # raise still arrived — recording it afterwards meant a consumer
        # fault read to the watchdog as a dead phone.
        self.frames += 1
        self.last_frame_at = time.monotonic()
        self._push_log.tick(samples=int(pcm.size))
        buf = np.concatenate([self._pending, pcm])
        n = self._frame_samples
        emit, self._pending = buf[: buf.size - buf.size % n], buf[buf.size - buf.size % n:]
        for i in range(0, emit.size, n):
            if self._stopped:
                return
            try:
                self.on_audio(emit[i:i + n])
            except Exception as e:
                # The ears raising must cost one 20 ms frame, never the
                # pump. Before this, a single raise anywhere downstream
                # unwound through `_pump`'s bare `except` and ended inbound
                # audio for the life of the connection — with no row saying
                # so, and a watchdog six seconds behind it ready to read the
                # result as "the phone is gone".
                self._consumer_errors += 1
                self._log_fault("source_consumer_failed", e,
                                self._consumer_errors)


def _frame_to_16k_mono(frame: Any) -> np.ndarray:
    """One av.AudioFrame -> float32 mono @ CFG.SAMPLE_RATE (16 kHz)."""
    raw = frame.to_ndarray().reshape(-1)
    pcm = raw.astype(np.float32)
    if np.issubdtype(raw.dtype, np.integer):
        pcm /= 32768.0
    channels = len(frame.layout.channels)
    if channels > 1:
        pcm = pcm[: pcm.size - pcm.size % channels]
        pcm = pcm.reshape(-1, channels).mean(axis=1)
    src_rate = int(frame.sample_rate)
    dst_rate = CFG.SAMPLE_RATE
    if src_rate == dst_rate or pcm.size == 0:
        return pcm
    if src_rate % dst_rate == 0:
        factor = src_rate // dst_rate
        pcm = pcm[: pcm.size - pcm.size % factor]
        return pcm.reshape(-1, factor).mean(axis=1)
    n_out = int(round(pcm.size * dst_rate / src_rate))
    x_out = np.arange(n_out, dtype=np.float64) * (pcm.size / max(1, n_out))
    return np.interp(
        x_out, np.arange(pcm.size, dtype=np.float64), pcm).astype(np.float32)


try:
    from aiortc.mediastreams import AudioStreamTrack as _TrackBase
except Exception:                       # pragma: no cover - test envs sans aiortc
    _TrackBase = object                 # type: ignore[assignment,misc]


class SinkTrack(_TrackBase):
    """The aiortc audio track fed by a `RemoteSink`.

    Modelled on aiortc's own silence-generating `AudioStreamTrack.recv`:
    a sample counter is the clock, and the coroutine sleeps until the wall
    clock catches up before emitting each 20 ms frame — pull-paced at
    exactly real time, however fast the mouth pushed.
    """

    kind = "audio"

    def __init__(self, sink: RemoteSink) -> None:
        super().__init__()
        self._sink = sink
        self._start: float | None = None
        self._timestamp = 0
        # The other half of §5's blind spot: `RemoteSink._play_log` proves
        # the mouth handed chunks over, this proves aiortc is actually
        # pulling frames off this track at the expected ~50/s cadence —
        # the fact neither end of the connection could previously see.
        self._recv_log = _RateLogger("sink_recv")

    async def recv(self) -> Any:
        from av import AudioFrame

        if self._start is None:
            self._start = time.monotonic()
        else:
            target = self._start + (self._timestamp + FRAME_20MS) / TRACK_RATE
            wait = target - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)

        samples = self._sink._pull(FRAME_20MS)
        self._recv_log.tick()
        frame = AudioFrame(format="s16", layout="mono", samples=FRAME_20MS)
        frame.planes[0].update(samples.tobytes())
        frame.sample_rate = TRACK_RATE
        frame.pts = self._timestamp
        frame.time_base = fractions.Fraction(1, TRACK_RATE)
        self._timestamp += FRAME_20MS
        return frame
