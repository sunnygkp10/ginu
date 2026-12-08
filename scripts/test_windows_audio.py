#!/usr/bin/env python3
"""The Windows audio service — both candidates, driven on a Mac.

`vori/platform/windows/audio.py` and its two candidate modules
(`audio_comms.py`, `audio_apm.py`) put every Windows-only thing behind one
injectable object, `_PortAudioApi`, built lazily inside `available()` and
`real_portaudio()` and never touched at module scope. That is what lets this
file exist at all: `FakePortAudio` below is the same shape, and it drives a
real audio callback on a real thread at a real 10 ms cadence, through a room
model that can be made to echo or not. So the parts that can be tested off
Windows are tested for real rather than mocked at the method boundary —
the resamplers, the frame contract, the self-check's three verdicts,
bypass, the device-id refusals, the latency arithmetic.

What this file deliberately does **not** claim: that a WASAPI stream opens,
that `eStreamOptionRaw` is honoured by any driver, or that a driver-supplied
AEC engages. Those need Windows and are listed as unverified in the task
report, not asserted here.

Run:  python scripts/test_windows_audio.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.platform import _apm, select, services as S  # noqa: E402
from vori.platform.audio import AudioDevice  # noqa: E402
from vori.platform.services import DevicePair, DeviceRef  # noqa: E402
from vori.platform.windows import audio as wa  # noqa: E402
from vori.platform.windows import audio_apm, audio_comms  # noqa: E402
from vori.transport import FrameSource, PlaybackSink  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return True, str(e)
    except Exception as e:
        return False, f"raised {type(e).__name__}: {e}"
    return False, "did not raise"


# ---------------------------------------------------------------------------
# The fake PortAudio — a room, a clock, and a device table
# ---------------------------------------------------------------------------

#: Quiet enough that a pass-through probe stands far clear of it, loud
#: enough to pass the `1e-6` digital-silence floor by two orders of
#: magnitude — the same gap a real room's thermal noise gives.
ROOM_NOISE = 2e-4


class FakeStream:
    """A duplex stream that really calls the callback, on its own thread.

    `echo_gain` is the room: the previous block's render comes back into
    capture scaled by it, one block late, which is what a speaker in the
    same room as a microphone does. `0.0` is a canceller doing its job (or
    earphones); `1.0` is pass-through, the state FR-29 exists to catch.
    """

    def __init__(self, api, callback, blocksize, rate, echo_gain, silent):
        self._api = api
        self._callback = callback
        self.blocksize = blocksize
        self.rate = rate
        self.echo_gain = echo_gain
        self.silent = silent
        self.latency = (0.012, 0.024)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_out = np.zeros(blocksize, dtype=np.float32)
        self.closed = False
        self._rng = np.random.default_rng(20260924)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def close(self) -> None:
        self.stop()
        self.closed = True

    def _pump(self) -> None:
        interval = self.blocksize / self.rate
        due = time.monotonic()
        while not self._stop.is_set():
            room = (np.zeros(self.blocksize, dtype=np.float32) if self.silent
                    else self._rng.uniform(-ROOM_NOISE, ROOM_NOISE,
                                           self.blocksize).astype(np.float32))
            indata = (room + self.echo_gain * self._last_out).reshape(-1, 1)
            outdata = np.zeros((self.blocksize, 1), dtype=np.float32)
            self._callback(indata, outdata, self.blocksize, None, None)
            self._last_out = outdata[:, 0].copy()
            due += interval
            time.sleep(max(0.0, due - time.monotonic()))


class FakePortAudio:
    def __init__(self, echo_gain=0.0, silent=False, devices=None,
                 default_pair=(1, 2), fail_open=None):
        self.echo_gain = echo_gain
        self.silent = silent
        self._devices = devices if devices is not None else [
            {"index": 0, "name": "Microsoft Sound Mapper",
             "max_input_channels": 2, "max_output_channels": 0},
            {"index": 1, "name": "Microphone (Realtek(R) Audio)",
             "max_input_channels": 2, "max_output_channels": 0},
            {"index": 2, "name": "Speakers (Realtek(R) Audio)",
             "max_input_channels": 0, "max_output_channels": 2},
        ]
        self._default = default_pair
        self._fail_open = fail_open
        self.opened: list[dict] = []
        self.streams: list[FakeStream] = []
        self.refreshed = 0

    def devices(self):
        return list(self._devices)

    def default_pair(self):
        return self._default

    def refresh(self):
        self.refreshed += 1

    def stream_info(self, category, option):
        return wa._StreamInfo(object(), category, option)

    def open(self, *, input, output, samplerate, blocksize, callback,
             extra_settings):
        self.opened.append({"input": input, "output": output,
                            "samplerate": samplerate, "blocksize": blocksize,
                            "category": extra_settings.category,
                            "option": extra_settings.option})
        if self._fail_open:
            raise RuntimeError(self._fail_open)
        stream = FakeStream(self, callback, blocksize, samplerate,
                            self.echo_gain, self.silent)
        self.streams.append(stream)
        return stream


class FakeProcessor:
    """An `_apm.Processor` that actually cancels, by remembering what it was
    handed as the reference and subtracting it one block later — the same
    one-block room delay `FakeStream` applies. Enough to prove the callback
    wires render-before-capture in the right order, which is the only thing
    about AEC3 this machine can check."""

    def __init__(self, rate, frame):
        self.rate, self.frame = rate, frame
        self.order: list[str] = []
        self.delay_ms: int | None = None
        self._previous = np.zeros(frame, dtype=np.float32)
        self._pending = np.zeros(frame, dtype=np.float32)
        self.closed = False

    def process_render(self, block):
        self.order.append("render")
        self._pending = np.asarray(block, dtype=np.float32).copy()

    def process_capture(self, block):
        self.order.append("capture")
        cleaned = np.asarray(block, dtype=np.float32) - self._previous
        self._previous = self._pending
        return cleaned.astype(np.float32)

    def set_stream_delay_ms(self, ms):
        self.delay_ms = ms

    def erle_db(self):
        return 30.0

    def close(self):
        self.closed = True


class _WithDeviceChanges:
    """Point `select.use(DEVICE_CHANGES)` at a fixture pair for one block.

    Patches the selector rather than the unit's own `_current_pair`, so the
    call the unit really makes — FR-32's "ask the service that owns device
    identity" — is the one under test."""

    def __init__(self, pair):
        self._pair = pair

    def __enter__(self):
        class _Changes:
            id = "fixture"

            def current(_self):
                return self._pair

        self._orig = select.use
        select.use = lambda service, **kw: (
            _Changes() if service == S.DEVICE_CHANGES else self._orig(service, **kw))
        return self

    def __exit__(self, *a):
        select.use = self._orig


def build(cls=audio_comms.wasapi_comms, **kw):
    api = FakePortAudio(**kw)
    dev = cls(api)
    return api, dev


# ---------------------------------------------------------------------------
# 1. Rate conversion
# ---------------------------------------------------------------------------

def check_resampling() -> None:
    print("\n\033[1m1. rate conversion — 48 kHz inside, 16 and 24 out\033[0m")

    rs = wa._capture_resampler()
    n = wa.ENGINE_BLOCK * 10
    t = np.arange(n) / wa.ENGINE_RATE
    tone = (0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)

    blocked = np.concatenate([rs(tone[i:i + wa.ENGINE_BLOCK])
                              for i in range(0, n, wa.ENGINE_BLOCK)])
    check("48 kHz to 16 kHz keeps exactly a third of the samples",
          len(blocked) == n // 3, f"{len(blocked)} from {n}")

    # Amplitude survives the filter, past the settling edge.
    settled = blocked[40:]
    check("a 1 kHz tone comes through at its own amplitude",
          abs(float(np.max(np.abs(settled))) - 0.5) < 0.02,
          float(np.max(np.abs(settled))))

    # The state that makes block-wise equal one-shot is `_tail`. Without it
    # every block edge fabricates `ntaps-1` samples of silence, which is a
    # buzz at the block rate that an echo canceller can never subtract.
    one_shot = wa._capture_resampler()(tone)
    check("block-by-block conversion equals the one-shot conversion "
          "(filter state survives block boundaries)",
          np.allclose(blocked, one_shot, atol=1e-6),
          float(np.max(np.abs(blocked - one_shot))))

    up = wa._render_resampler()
    m = CFG.TTS_SAMPLE_RATE // 100
    t2 = np.arange(m) / CFG.TTS_SAMPLE_RATE
    tone2 = (0.5 * np.sin(2 * np.pi * 1000 * t2)).astype(np.float32)
    wide = up(tone2)
    check("24 kHz to 48 kHz doubles the sample count",
          len(wide) == 2 * m, len(wide))
    check("...and preserves amplitude rather than halving it "
          "(zero-stuffing gain restored)",
          abs(float(np.max(np.abs(wide[60:]))) - 0.5) < 0.02,
          float(np.max(np.abs(wide[60:]))))

    # A 7 kHz tone at 48 kHz would alias to 1 kHz if decimated without the
    # anti-alias filter. This is the assertion that the filter is doing work
    # rather than being a normalising pass-through.
    t3 = np.arange(n) / wa.ENGINE_RATE
    high = (0.5 * np.sin(2 * np.pi * 15000 * t3)).astype(np.float32)
    folded = wa._capture_resampler()(high)
    check("a 15 kHz tone is rejected rather than folded down to 1 kHz",
          float(np.max(np.abs(folded[80:]))) < 0.02,
          float(np.max(np.abs(folded[80:]))))

    check("the capture filter declares its own group delay for latency()",
          abs(wa._capture_resampler().group_delay_samples - 10.0) < 1e-9,
          wa._capture_resampler().group_delay_samples)


# ---------------------------------------------------------------------------
# 2. The frame contract (§2.11.3, FR-25)
# ---------------------------------------------------------------------------

def check_frame_contract() -> None:
    print("\n\033[1m2. the frame contract — 16 kHz, float32, exactly "
          "CFG.VAD_FRAME, no gaps\033[0m")

    api, dev = build()
    frames: list[np.ndarray] = []
    dev.on_audio = frames.append
    dev.start()
    time.sleep(0.4)
    dev.stop()

    check("frames arrived at all", len(frames) > 5, len(frames))
    check("every frame is exactly CFG.VAD_FRAME samples",
          all(len(f) == CFG.VAD_FRAME for f in frames),
          sorted({len(f) for f in frames}))
    check("every frame is float32 mono",
          all(f.dtype == np.float32 and f.ndim == 1 for f in frames),
          sorted({str(f.dtype) for f in frames}))

    # The engine block is 480 at 48 kHz — 160 at 16 kHz — and a VAD frame is
    # 512, so no device block ever lines up with a frame. Frames arriving at
    # roughly the wall-clock rate is what says the remainder is carried
    # rather than dropped.
    delivered = len(frames) * CFG.VAD_FRAME
    check("frames keep up with the clock (the 160-into-512 remainder is "
          "carried, not dropped)",
          delivered > 0.4 * CFG.SAMPLE_RATE * 0.75,
          f"{delivered} samples in ~0.4 s")

    api2, dev2 = build(silent=True)
    quiet: list[np.ndarray] = []
    dev2.on_audio = quiet.append
    dev2.start()
    time.sleep(0.25)
    dev2.stop()
    check("a silent room still delivers frames — silence is zeros, never a gap",
          len(quiet) > 2 and all(not np.any(f) for f in quiet), len(quiet))


# ---------------------------------------------------------------------------
# 3. Playback, flush and the queue
# ---------------------------------------------------------------------------

def check_playback() -> None:
    print("\n\033[1m3. playback — queued without blocking, cut on flush\033[0m")

    api, dev = build()
    dev.start()
    block = np.full(CFG.TTS_SAMPLE_RATE // 10, 0.3, dtype=np.float32)

    started = time.monotonic()
    dev.play(block)
    elapsed = time.monotonic() - started
    check("play() returns immediately rather than blocking for the chunk",
          elapsed < 0.02, f"{elapsed * 1000:.1f} ms for a 100 ms chunk")

    # A full second, so "has it reached the output yet" is not a race with
    # the queue draining: the 100 ms chunk above would be gone by the time
    # the check ran on a loaded machine.
    dev.play(np.full(CFG.TTS_SAMPLE_RATE, 0.3, dtype=np.float32))
    time.sleep(0.12)
    rendered = api.streams[0]._last_out
    check("what was played reaches the device's output buffer",
          float(np.max(np.abs(rendered))) > 0.2,
          float(np.max(np.abs(rendered))))

    queued_ms = dev.latency().playback_queue_ms
    check("latency() reports the real queue depth, counted not modelled",
          400.0 < queued_ms < 1100.0, queued_ms)
    dev.flush()
    check("flush() drops the queue outright",
          dev.latency().playback_queue_ms < 40.0,
          dev.latency().playback_queue_ms)

    time.sleep(0.08)
    check("...and the device goes silent on the next block",
          float(np.max(np.abs(api.streams[0]._last_out))) < 0.05,
          float(np.max(np.abs(api.streams[0]._last_out))))

    lat = dev.latency()
    # 12 ms of PortAudio input latency + the 10 ms engine block + the
    # capture filter's 10 samples at 16 kHz (0.625 ms).
    check("capture_ms is PortAudio's figure plus the delays this module "
          "adds itself",
          abs(lat.capture_ms - (12.0 + 10.0 + 0.625)) < 0.5, lat.capture_ms)
    dev.stop()

    _, closed = build()
    check("latency() on a closed stream reports zeros rather than a "
          "plausible-looking constant",
          closed.latency().capture_ms < 11.0, closed.latency().capture_ms)


# ---------------------------------------------------------------------------
# 4. self_check — §2.11.5's three states
# ---------------------------------------------------------------------------

def check_self_check() -> None:
    print("\n\033[1m4. self_check — frames, silence, and pass-through\033[0m")

    # (3) pass-through: the room returns everything we play. This is the
    # normal state of a Windows machine whose driver ships no AEC, and the
    # verdict that sends the selector on to wasapi_apm.
    api, dev = build(echo_gain=1.0)
    dev.start()
    ok, detail = dev.self_check(seconds=0.25)
    dev.stop()
    check("pass-through is caught — a room that returns the probe fails",
          not ok, detail)
    check("...with the reason naming what was measured, not just 'failed'",
          "not engaging" in detail and "room floor" in detail, detail)
    check("...and the candidate's own explanation of why",
          "audio driver supplies no echo-cancellation" in detail, detail)
    check("erle_db is negative when the probe came back above the floor",
          dev._erle_db is not None and dev._erle_db < 0, dev._erle_db)

    # (3) cancelling: the same probe, a room that does not return it.
    api, dev = build(echo_gain=0.0)
    dev.start()
    ok, detail = dev.self_check(seconds=0.25)
    check("a room that does not return the probe passes",
          ok, detail)
    check("...and says what it measured", "capture live" in detail, detail)
    check("cancellation() reads active once the check has passed",
          str(dev.cancellation()) == "active", str(dev.cancellation()))
    dev.stop()

    # The Surface case: raw
    # pass-through reads 23.9x the floor, the "cancelled" probe 20.6x. Under
    # the old absolute 60x limit that passed; against the raw reading it is
    # 1.3 dB and does not.
    from vori.platform.windows.audio import judge_against_raw
    from vori import coupling
    got, rel = judge_against_raw(20.6, 23.9, -26.3)
    check("a probe 1.3 dB under its own raw reading is pass-through",
          not got and 1.0 < rel < 1.6, (got, rel))
    got, rel = judge_against_raw(5.0, 23.9, -14.0)
    check("a probe >= 10 dB under raw passes", got and rel >= 10, (got, rel))
    got, _ = judge_against_raw(0.9, 1.2, 0.9)
    check("a probe back under the room floor passes on erle_db > 0", got, got)
    check("the verify cache key carries a version, so old passes are dead",
          "|v=" in coupling.verify_cache_key("wasapi_comms"),
          coupling.verify_cache_key("wasapi_comms"))

    # (2) digital silence: Windows can hand a denied process a stream of
    # exact zeros rather than an error.
    api, dev = build(silent=True)
    dev.start()
    ok, detail = dev.self_check(seconds=0.25)
    dev.stop()
    check("a stream of exact zeros is caught as silence, not accepted",
          not ok and "silent" in detail, detail)
    check("...with the Windows remedy, not the Mac's",
          "Privacy & security" in detail, detail)

    # (1) nothing arriving at all.
    api, dev = build()
    ok, detail = dev.self_check(seconds=0.05)
    check("self_check on a stream that was never opened refuses rather "
          "than measuring", not ok and "not open" in detail, detail)

    api, dev = build(echo_gain=1.0)
    dev.start()
    verdict = dev.verify()
    dev.stop()
    check("verify() hands the selector an Availability carrying the reason",
          not verdict and "not engaging" in verdict.reason, verdict.reason)

    # A callback that raises is swallowed so PortAudio does not abort the
    # stream — which would make a canceller that died mid-session look like
    # a quiet room unless the swallowing is counted and reported. The
    # subscriber's own exceptions are deliberately *not* this: `_measure`
    # holds `on_audio` itself for the duration, so what this counts is a
    # fault inside the unit — the canceller, the resampler, the render path.
    class DyingProcessor(FakeProcessor):
        def process_capture(self, block):
            raise RuntimeError("AEC3 component went away")

    api, dev = build(cls=audio_apm.wasapi_apm)
    dev._open_aec = lambda: setattr(
        dev, "_aec", DyingProcessor(wa.ENGINE_RATE, wa.ENGINE_BLOCK))
    dev.start()
    ok, detail = dev.self_check(seconds=0.25)
    dev.stop()
    check("callbacks that raised are counted and reported, not silently "
          "swallowed into a passing check",
          not ok and "swallowed" in detail
          and "AEC3 component went away" in detail, detail)


# ---------------------------------------------------------------------------
# 5. cancellation() — the four states, in the right order
# ---------------------------------------------------------------------------

def check_cancellation_states() -> None:
    print("\n\033[1m5. cancellation() — four states (FR-27, T2.9)\033[0m")

    api, dev = build()
    check("a closed stream is absent, with the reason",
          str(dev.cancellation()) == "absent: the WASAPI stream is not open",
          str(dev.cancellation()))

    dev.start()
    check("an open, unchecked stream is unverified — never assumed active",
          dev.cancellation().state == "unverified", str(dev.cancellation()))

    # The ordering assertion: a remote sink makes the local verdict
    # meaningless, not false, and that has to win over every other state
    # including a stream that is not even open.
    dev.note_sink_adopted(True)
    check("an adopted remote sink reads inactive (remote sink adopted)",
          str(dev.cancellation()) == "inactive (remote sink adopted)",
          str(dev.cancellation()))
    dev.stop()
    check("...and still does with the stream torn down, because the sink "
          "fact outranks 'absent'",
          str(dev.cancellation()) == "inactive (remote sink adopted)",
          str(dev.cancellation()))
    dev.note_sink_adopted(False)
    check("releasing the sink hands the verdict back to the stream",
          dev.cancellation().state == "absent", str(dev.cancellation()))


# ---------------------------------------------------------------------------
# 6. bypassed() — two mechanisms, one contract (§2.11.8)
# ---------------------------------------------------------------------------

def check_bypass() -> None:
    print("\n\033[1m6. bypassed() — the coupling probe's context (FR-28)\033[0m")

    api, dev = build()
    dev.start()
    opens_before = len(api.opened)
    with dev.bypassed():
        check("wasapi_comms reopens the stream to bypass, because the OS "
              "effect is a property of the open stream",
              len(api.opened) == opens_before + 1, api.opened)
        check("...asking for eStreamOptionRaw rather than communications",
              api.opened[-1]["category"] == wa.CATEGORY_OTHER
              and api.opened[-1]["option"] == wa.OPTION_RAW,
              api.opened[-1])
        check("...and reports itself inactive while it is bypassed",
              str(dev.cancellation()) == "inactive (bypassed for a measurement)",
              str(dev.cancellation()))
    check("the communications stream comes back afterwards",
          api.opened[-1]["category"] == wa.CATEGORY_COMMUNICATIONS,
          api.opened[-1])
    check("...and the unit is alive again", dev.alive)

    ok, msg = raises(wa.WasapiUnavailable, lambda: _nest(dev))
    check("nesting bypassed() refuses rather than restoring cancellation "
          "under an outer block that thinks it is still measuring", ok, msg)
    dev.stop()

    api, dev = build(cls=audio_apm.wasapi_apm)
    dev._open_aec = lambda: setattr(dev, "_aec",
                                    FakeProcessor(wa.ENGINE_RATE, wa.ENGINE_BLOCK))
    dev.start()
    opens_before = len(api.opened)
    with dev.bypassed():
        check("wasapi_apm bypasses without reopening — the canceller is a "
              "filter of ours and is simply skipped",
              len(api.opened) == opens_before, api.opened)
        time.sleep(0.05)
        calls = len(dev._aec.order)
        time.sleep(0.05)
        check("...and the filter really stops being called",
              len(dev._aec.order) == calls, dev._aec.order[-4:])
    time.sleep(0.05)
    check("...and starts again on exit", len(dev._aec.order) > calls)
    dev.stop()

    check("both candidates declare they can bypass, so the coupling probe "
          "is never refused on Windows",
          audio_comms.wasapi_comms(FakePortAudio()).capabilities.can_bypass
          and audio_apm.wasapi_apm(FakePortAudio()).capabilities.can_bypass)


def _nest(dev):
    with dev.bypassed():
        with dev.bypassed():
            pass


# ---------------------------------------------------------------------------
# 7. The AEC wiring — order, delay, and what _apm refuses
# ---------------------------------------------------------------------------

def check_apm() -> None:
    print("\n\033[1m7. the bundled canceller (_apm) and its wiring\033[0m")

    api, dev = build(cls=audio_apm.wasapi_apm, echo_gain=1.0)
    proc = FakeProcessor(wa.ENGINE_RATE, wa.ENGINE_BLOCK)

    def _open():
        here, there = dev._stream_latency()
        dev._aec = proc
        proc.set_stream_delay_ms(int(round((here + there) * 1000.0)))

    dev._open_aec = _open
    dev.start()
    time.sleep(0.15)
    dev.stop()

    check("the far-end reference goes in before the near-end block, every "
          "block, without exception",
          len(proc.order) >= 8
          and all(proc.order[i:i + 2] == ["render", "capture"]
                  for i in range(0, len(proc.order) - 1, 2)),
          proc.order[:8])
    check("AEC3 is told the stream delay PortAudio measured (12 + 24 ms)",
          proc.delay_ms == 36, proc.delay_ms)

    # _apm's own refusals — the block-size and rate contract, and the
    # licence gate, all of which have to hold with no component installed.
    ok, msg = raises(_apm.APMUnavailable, _apm.open, 44_100, 441)
    check("_apm refuses a rate AEC3 does not run at", ok, msg)
    ok, msg = raises(_apm.APMUnavailable, _apm.open, 48_000, 512)
    check("_apm refuses a block that is not a 10 ms chunk, rather than "
          "re-chunking around the canceller", ok, msg)
    check("...naming the size it wanted", "480" in msg, msg)

    verdict = _apm.available()
    check("with no component in the tree _apm is unavailable, with the "
          "reason and FR-34's remedy",
          not verdict and "no bundled echo canceller" in verdict.reason
          and "release time" in (verdict.hint or ""),
          f"{verdict.reason} / {verdict.hint}")

    check("every declared binding is permissively licensed — the allow-list "
          "is fail-closed, so a GPL component would be refused for want of "
          "being on it",
          all(b.permissive for b in _apm.BINDINGS),
          [(b.module, b.spdx) for b in _apm.BINDINGS])
    check("a GPL binding is not permissive by this module's own reckoning",
          not _apm.Binding("x", "GPL-3.0-or-later", "x").permissive)
    check("licence_of() answers for a declared binding and is empty for "
          "anything else",
          _apm.licence_of("webrtc_audio_processing") == "BSD-3-Clause"
          and _apm.licence_of("something-else") == "")

    saved = _apm.BINDINGS
    try:
        _apm.BINDINGS = (_apm.Binding("json", "GPL-3.0-or-later",
                                      "importable, but unshippable"),)
        verdict = _apm.available()
        check("a loadable but non-permissive binding is refused by licence, "
              "not loaded and mentioned in a manifest afterwards",
              not verdict and "GPL-3.0-or-later" in verdict.reason,
              verdict.reason)
    finally:
        _apm.BINDINGS = saved


# ---------------------------------------------------------------------------
# 8. Device identity — ADR 0035 applied to PortAudio's index table
# ---------------------------------------------------------------------------

def check_device_identity() -> None:
    print("\n\033[1m8. device identity — resolve or refuse (§2.11.7, "
          "ADR 0035)\033[0m")

    api, dev = build()
    check("no device asked for takes PortAudio's default pair",
          (dev._resolve(None, "input"), dev._resolve(None, "output")) == (1, 2))

    pair = DevicePair(
        input=DeviceRef(id="{0.0.1.00000000}.{aaa}",
                        name="Microphone (Realtek(R) Audio)"),
        output=DeviceRef(id="{0.0.0.00000000}.{bbb}",
                         name="Speakers (Realtek(R) Audio)"))
    with _WithDeviceChanges(pair):
        check("an id the device service knows resolves through its name to "
              "a PortAudio index",
              dev._resolve("{0.0.1.00000000}.{aaa}", "input") == 1)
        ok, msg = raises(wa.WasapiUnavailable, dev._resolve,
                         "{0.0.1.00000000}.{gone}", "input")
        check("an id that no longer resolves refuses rather than opening "
              "whatever holds the slot", ok, msg)
        check("...and says so in ADR 0035's terms", "ADR 0035" in msg, msg)

        # The name is a lookup, never a key — so two devices sharing one is
        # a refusal, not a coin toss.
        api._devices.append({"index": 3, "name": "Microphone (Realtek(R) Audio)",
                             "max_input_channels": 2, "max_output_channels": 0})
        ok, msg = raises(wa.WasapiUnavailable, dev._resolve,
                         "{0.0.1.00000000}.{aaa}", "input")
        check("two PortAudio devices under one name is a refusal", ok, msg)
        api._devices.pop()

        nameless = DevicePair(input=DeviceRef(id="{x}", name=""))
        with _WithDeviceChanges(nameless):
            ok, msg = raises(wa.WasapiUnavailable, dev._resolve, "{x}", "input")
            check("an id with no name behind it refuses — a name is the "
                  "only handle PortAudio offers", ok, msg)

        missing = DevicePair(input=DeviceRef(id="{y}", name="Some USB Headset"))
        with _WithDeviceChanges(missing):
            ok, msg = raises(wa.WasapiUnavailable, dev._resolve, "{y}", "input")
            check("a name PortAudio's table does not list refuses", ok, msg)

        dev.start()
        check("opened() reports the pair in DeviceChanges' vocabulary, "
              "never a PortAudio index",
              dev.opened() == ("{0.0.1.00000000}.{aaa}",
                               "{0.0.0.00000000}.{bbb}"), dev.opened())
        dev.stop()

    api, dev = build(fail_open="device unplugged")
    ok, msg = raises(wa.WasapiUnavailable, dev.start)
    check("a stream that will not open refuses with the category it asked "
          "for and the driver's own words",
          ok and "eAudioCategoryCommunications" in msg
          and "device unplugged" in msg, msg)

    api, dev = build()
    dev.start()
    dev.restart()
    check("restart() rebuilds PortAudio's device table before reopening, so "
          "a departed device is not reopened from a stale one",
          api.refreshed == 1 and dev.alive, api.refreshed)
    dev.stop()


# ---------------------------------------------------------------------------
# 9. `real_portaudio()` against a PortAudio with an MME default and a WASAPI
#    host API — the -9984 bug
# ---------------------------------------------------------------------------

PA_MME, PA_WASAPI = 0, 2


class _FakeLib:
    paWASAPI = 13

    def __init__(self, wasapi_index):
        self._wasapi = wasapi_index

    def Pa_HostApiTypeIdToHostApiIndex(self, type_id):
        return self._wasapi if type_id == self.paWASAPI else -1


class _FakeSoundDevice:
    """Enough of `sounddevice` for `real_portaudio()`, with PortAudio's real
    Windows shape: MME is host API 0 and owns `sd.default.device`; WASAPI is
    its own host API with its own, different, defaults. `Stream()` enforces
    pa_front.c's rule — a stream info naming a host API other than the
    device's is refused with -9984."""

    class default:
        device = (0, 1)   # MME's pair, as `Pa_GetDefaultInputDevice` gives

    def __init__(self, with_wasapi=True):
        self.devs = [
            {"name": "Microphone (Realtek(R) Audio)", "hostapi": 0,
             "max_input_channels": 2, "max_output_channels": 0},
            {"name": "Speakers (Realtek(R) Audio)", "hostapi": 0,
             "max_input_channels": 0, "max_output_channels": 2},
            {"name": "Microphone (Realtek(R) Audio)", "hostapi": 1,
             "max_input_channels": 2, "max_output_channels": 0},
            {"name": "Speakers (Realtek(R) Audio)", "hostapi": 1,
             "max_input_channels": 0, "max_output_channels": 2},
            {"name": "Microphone (Realtek(R) Audio)", "hostapi": 1,
             "max_input_channels": 2, "max_output_channels": 0},
            {"name": "Speakers (Realtek(R) Audio)", "hostapi": 1,
             "max_input_channels": 0, "max_output_channels": 2},
        ]
        # host API 1 is WASAPI here; its defaults are devices 4 and 3.
        self.apis = [
            {"name": "MME", "default_input_device": 0,
             "default_output_device": 1},
            {"name": "Windows WASAPI", "default_input_device": 4,
             "default_output_device": 3},
        ]
        if not with_wasapi:
            self.devs = self.devs[:2]
            self.apis = self.apis[:1]
        self._lib = _FakeLib(1 if with_wasapi else -1)
        self.streams: list[tuple] = []

    def query_devices(self, device=None):
        return self.devs[device] if device is not None else list(self.devs)

    def query_hostapis(self, index=None):
        return self.apis[index] if index is not None else tuple(self.apis)

    def Stream(self, *, device, extra_settings, **_kw):
        for idx in device:
            if idx is None:
                continue
            if extra_settings.host_api != self.devs[idx]["hostapi"]:
                raise RuntimeError("PortAudioError: Error opening Stream: "
                                   "Incompatible host API specific stream "
                                   "info [PaErrorCode -9984]")
        self.streams.append(tuple(device))
        return FakeStream(None, lambda *a: None, 480, 48000, 0.0, True)


class _HostInfo:
    """A stream info that names WASAPI's host API, as `PaWasapiStreamInfo`
    with `hostApiType=paWASAPI` does."""

    def __init__(self, category, option):
        self.host_api = 1
        self.category, self.option = category, option


def _with_fake_sd(fake, fn):
    saved = sys.modules.get("sounddevice")
    sys.modules["sounddevice"] = fake
    try:
        return fn(wa.real_portaudio())
    finally:
        if saved is None:
            del sys.modules["sounddevice"]
        else:
            sys.modules["sounddevice"] = saved


def check_default_pair() -> None:
    print("\n\033[1m9. real_portaudio() on a machine whose default host API "
          "is MME — the -9984 bug\033[0m")

    fake = _FakeSoundDevice()
    check("default_pair() is WASAPI's pair (4, 3), not the MME pair "
          "sd.default.device holds (0, 1)",
          _with_fake_sd(fake, lambda a: a.default_pair()) == (4, 3))

    fake = _FakeSoundDevice()
    got = _with_fake_sd(fake, lambda a: [d["index"] for d in a.devices()])
    check("devices() lists only WASAPI's entries, so a name is unambiguous",
          got == [2, 3, 4, 5], got)

    fake = _FakeSoundDevice()
    fake.apis[1]["default_input_device"] = -1
    check("a WASAPI host API with no default input gives (None, 3)",
          _with_fake_sd(fake, lambda a: a.default_pair()) == (None, 3))

    def open_defaults(api):
        here, there = api.default_pair()
        return api.open(input=here, output=there, samplerate=48000,
                        blocksize=480, callback=None,
                        extra_settings=_HostInfo("Communications", "None"))

    fake = _FakeSoundDevice()
    _with_fake_sd(fake, open_defaults)
    check("opening the defaults succeeds and lands on WASAPI indices "
          "(the old code sent MME's (0, 1) and got -9984)",
          fake.streams == [(4, 3)], fake.streams)

    fake = _FakeSoundDevice()
    ok, msg = raises(wa.WasapiUnavailable, lambda: _with_fake_sd(
        fake, lambda a: a.open(
            input=0, output=1, samplerate=48000, blocksize=480,
            callback=None, extra_settings=_HostInfo("Communications",
                                                    "None"))))
    check("an MME index is refused with our own sentence before PortAudio "
          "is asked, not an opaque -9984",
          ok and "not WASAPI" in msg and "9984" not in msg
          and not fake.streams, msg)

    fake = _FakeSoundDevice(with_wasapi=False)
    for name, fn in (("default_pair", lambda a: a.default_pair()),
                     ("devices", lambda a: a.devices())):
        ok, msg = raises(wa.WasapiUnavailable,
                         lambda fn=fn: _with_fake_sd(fake, fn))
        check(f"no WASAPI host API: {name}() raises WasapiUnavailable with "
              f"a plain sentence", ok and "no WASAPI host API" in msg, msg)

    fake = _FakeSoundDevice()
    fake._lib = _FakeLib(-1)
    check("the type-id lookup failing falls back to the name "
          "'Windows WASAPI'",
          _with_fake_sd(fake, lambda a: a.default_pair()) == (4, 3))

    api, dev = build(default_pair=(None, None))
    ok, msg = raises(wa.WasapiUnavailable, dev.start)
    check("no default device of either kind refuses with a plain reason, "
          "not a TypeError or a bare PortAudio error code",
          ok and "no default" in msg and "device" in msg, msg)


# ---------------------------------------------------------------------------
# 10. Selection, availability, and the seam's own assertions
# ---------------------------------------------------------------------------

def check_selection() -> None:
    print("\n\033[1m10. selection and the structural seam (FR-25, FR-33)\033[0m")

    for mod in (audio_comms, audio_apm):
        _real_platform = sys.platform
        sys.platform = "darwin"     # state the non-Windows host; do not inherit it
        try:
            verdict = mod.available()
        finally:
            sys.platform = _real_platform
        check(f"{mod.id} is unavailable off Windows, with the platform in "
              f"the reason",
              not verdict and "this is darwin" in verdict.reason, verdict.reason)

    sel = select.choose(S.AUDIO, target="windows-x64")
    check("the selector reaches both Windows candidates in order",
          [t.name for t in sel.tried] == ["wasapi_comms", "wasapi_apm"],
          [t.name for t in sel.tried])
    check("...and neither reads as 'not built yet' any more — the modules "
          "exist and refuse for a platform reason",
          all("not built yet" not in t.why for t in sel.tried),
          [t.why for t in sel.tried])
    check("on a Mac the Windows audio service is absent, not raised",
          sel.absent, sel)

    for cls in (audio_comms.wasapi_comms, audio_apm.wasapi_apm):
        dev = cls(FakePortAudio())
        check(f"{cls.id} is an AudioDevice", isinstance(dev, AudioDevice))
        check(f"...a FrameSource", isinstance(dev, FrameSource))
        check(f"...and a PlaybackSink", isinstance(dev, PlaybackSink))
        check(f"...filed under its own name", cls.id == cls.__name__)

    check("both candidates report the seam's rates, not the 48 kHz engine's",
          all(c.capture_rate == CFG.SAMPLE_RATE
              and c.playback_rate == CFG.TTS_SAMPLE_RATE
              and c.capture_frame == CFG.VAD_FRAME
              for c in (audio_comms.wasapi_comms(FakePortAudio()).capabilities,
                        audio_apm.wasapi_apm(FakePortAudio()).capabilities)))
    check("the 48 kHz engine block is exactly AEC3's 10 ms chunk",
          wa.ENGINE_BLOCK == wa.ENGINE_RATE * _apm.CHUNK_MS // 1000
          and wa.ENGINE_RATE in _apm.SUPPORTED_RATES,
          wa.ENGINE_BLOCK)
    check("the engine rate divides evenly into both seam rates, which is "
          "why the resamplers are integer-ratio at all",
          wa.ENGINE_RATE % CFG.SAMPLE_RATE == 0
          and wa.ENGINE_RATE % CFG.TTS_SAMPLE_RATE == 0)


def check_clean_import() -> None:
    print("\n\033[1m11. import hygiene\033[0m")
    probe = (
        "import sys;before=set(sys.modules);"
        "import vori.platform.windows.audio, vori.platform.windows.audio_comms,"
        "vori.platform.windows.audio_apm, vori.platform._apm;"
        "print(','.join(sorted((set(sys.modules)-before) "
        "& {'sounddevice','comtypes','winreg','msvcrt'})))"
    )
    env = dict(os.environ, PYTHONPATH=ROOT)
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                       text=True, env=env, timeout=120)
    check("the audio modules import with no PortAudio and no Windows "
          "library reaching sys.modules — importing sounddevice calls "
          "Pa_Initialize(), which is a side effect a selector must not have",
          r.returncode == 0 and not r.stdout.strip(),
          (r.stdout + r.stderr).strip())


def main() -> int:
    check_resampling()
    check_frame_contract()
    check_playback()
    check_self_check()
    check_cancellation_states()
    check_bypass()
    check_apm()
    check_device_identity()
    check_default_pair()
    check_selection()
    check_clean_import()

    failed = _results.count(False)
    print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
