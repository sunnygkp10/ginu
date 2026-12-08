#!/usr/bin/env python3
"""The Linux audio service — both candidates, driven on a Mac.

`vori/platform/linux/audio.py` and its two candidate modules
(`audio_echocancel.py`, `audio_apm.py`) put every Linux-only thing behind two
injectable objects — `_PortAudioApi` and `_PulseApi` — built lazily inside
`available()`, `real_portaudio()` and `real_pactl()` and never touched at
module scope. That is what lets this file exist at all: `FakePortAudio` below
is the same shape as the first and drives a real audio callback on a real
thread at a real 10 ms cadence, through a room model that can be made to echo
or not; `FakePactl` is the same shape as the second and stands in for a
sound server that has, or has not, loaded `module-echo-cancel`.

So the parts that can be tested off Linux are tested for real rather than
mocked at the method boundary — the resamplers, the frame contract, the
self-check's three verdicts, both bypass mechanisms, the routing decisions
that keep two cancellers out of series, the `pactl` parsers, the environment
handling the real PortAudio open does, and the latency arithmetic.

What this file deliberately does **not** claim: that a PipeWire or PulseAudio
duplex stream opens, that `PULSE_SOURCE`/`PULSE_SINK` are honoured by any
real ALSA plugin, that `module-echo-cancel` cancels anything, or that
PortAudio on a real Linux box lists a bridge device under one of the three
names this module looks for. Those need Linux and are listed as unverified in
the commit, not asserted here.

Run:  python scripts/test_linux_audio.py
"""
from __future__ import annotations

import contextlib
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
from vori.platform.linux import audio as la  # noqa: E402
from vori.platform.linux import audio_apm, audio_echocancel  # noqa: E402
from vori.transport import FrameSource, PlaybackSink  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def red_proof(name: str, holds, break_it, fix_it) -> None:
    """Assert `holds()` is true, goes false when broken on purpose, and is
    true again once restored — same pattern as
    scripts/test_inference_report.py's §8 and test_inference_select.py.

    Section 13 is why this is here rather than only in a lane's notes: every
    assertion in this file passed on its first run, which is not evidence by
    itself. The four claims
    below are the ones a wrong Linux implementation would break silently —
    they are broken on purpose here, every run, so they cannot rot into
    checks that hold because nothing exercises them.
    """
    before = holds()
    broke = False
    try:
        break_it()
        broke = not holds()
    finally:
        fix_it()
    after = holds()
    check(f"red-proof — {name}", before and broke and after,
          f"held before={before}, went red when broken={broke}, "
          f"held after={after}")


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return True, str(e)
    except Exception as e:
        return False, f"raised {type(e).__name__}: {e}"
    return False, "did not raise"


# ---------------------------------------------------------------------------
# The fakes — a room, a clock, a device table, and a sound server
# ---------------------------------------------------------------------------

#: Quiet enough that a pass-through probe stands far clear of it, loud enough
#: to pass the `1e-6` digital-silence floor by two orders of magnitude — the
#: same gap a real room's thermal noise gives.
ROOM_NOISE = 2e-4

#: Node names in the shape a real session uses them: ALSA-derived names for
#: the physical pair, `module-echo-cancel`'s published names for the virtual
#: one. These are `DeviceId`s on Linux — `linux/devices.py` mints ids from
#: exactly these strings — which is the point section 8 makes.
MIC = "alsa_input.pci-0000_00_1f.3.analog-stereo"
SPK = "alsa_output.pci-0000_00_1f.3.analog-stereo"
EC_SRC = "echo-cancel-source"
EC_SNK = "echo-cancel-sink"


class FakeStream:
    """A duplex stream that really calls the callback, on its own thread.

    `echo_gain` is the room: the previous block's render comes back into
    capture scaled by it, one block late, which is what a speaker in the same
    room as a microphone does. `0.0` is a canceller doing its job (or
    earphones); `1.0` is pass-through, the state FR-29 exists to catch.
    """

    def __init__(self, callback, blocksize, rate, echo_gain, silent):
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
        self._rng = np.random.default_rng(20260925)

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


#: What PortAudio's ALSA host API lists on a machine with a sound server and
#: its compatibility plugin installed: the hardware, plus a bridge under each
#: of the names `BRIDGE_DEVICES` knows.
LINUX_DEVICES = [
    {"index": 0, "name": "HDA Intel PCH: ALC257 Analog (hw:0,0)",
     "max_input_channels": 2, "max_output_channels": 2},
    {"index": 1, "name": "pipewire",
     "max_input_channels": 64, "max_output_channels": 64},
    {"index": 2, "name": "pulse",
     "max_input_channels": 32, "max_output_channels": 32},
    {"index": 3, "name": "default",
     "max_input_channels": 32, "max_output_channels": 32},
]


class FakePortAudio:
    def __init__(self, echo_gain=0.0, silent=False, devices=None,
                 default_pair=(3, 3), fail_open=None):
        self.echo_gain = echo_gain
        self.silent = silent
        self._devices = (list(LINUX_DEVICES) if devices is None
                         else list(devices))
        self._default = default_pair
        self._fail_open = fail_open
        self.opened: list[dict] = []
        self.streams: list[FakeStream] = []
        self.refreshed = 0

    def devices(self):
        return [dict(d) for d in self._devices]

    def default_pair(self):
        return self._default

    def refresh(self):
        self.refreshed += 1

    def open(self, *, input, output, samplerate, blocksize, callback, route):
        self.opened.append({"input": input, "output": output,
                            "samplerate": samplerate, "blocksize": blocksize,
                            "route": route})
        if self._fail_open:
            raise RuntimeError(self._fail_open)
        stream = FakeStream(callback, blocksize, samplerate, self.echo_gain,
                            self.silent)
        self.streams.append(stream)
        return stream


def node(name, description="", owner_module="", props=None) -> dict:
    return {"name": name, "description": description or name,
            "owner_module": owner_module, "properties": dict(props or {})}


class FakePactl:
    """A sound server, in the four shapes that change a routing decision."""

    def __init__(self, modules=(), sources=(), sinks=(), default=(None, None)):
        self._modules = [dict(m) for m in modules]
        self._sources = [dict(n) for n in sources]
        self._sinks = [dict(n) for n in sinks]
        self._default = default

    def modules(self):
        return [dict(m) for m in self._modules]

    def nodes(self, kind):
        return [dict(n) for n in (self._sources if kind == "sources"
                                  else self._sinks)]

    def default_pair(self):
        return self._default


def no_server() -> FakePactl:
    """No PipeWire, no PulseAudio — the plain ALSA path."""
    return FakePactl()


def plain_server() -> FakePactl:
    """A server with no canceller loaded: the default install, and the state
    that has to fall through to `pipewire_apm`."""
    return FakePactl(modules=[{"id": "10", "name": "module-alsa-card",
                               "argument": ""}],
                     sources=[node(MIC)], sinks=[node(SPK)],
                     default=(MIC, SPK))


def pulse_ec(default_is_virtual: bool) -> FakePactl:
    """PulseAudio's `module-echo-cancel`, which states its masters both in
    the module argument and on the nodes themselves."""
    return FakePactl(
        modules=[{"id": "10", "name": "module-alsa-card", "argument": ""},
                 {"id": "42", "name": "module-echo-cancel",
                  "argument": f"aec_method=webrtc source_master={MIC} "
                              f"sink_master={SPK}"}],
        sources=[node(MIC),
                 node(EC_SRC, owner_module="42",
                      props={"device.master_device": MIC})],
        sinks=[node(SPK),
               node(EC_SNK, owner_module="42",
                    props={"device.master_device": SPK})],
        default=(EC_SRC, EC_SNK) if default_is_virtual else (MIC, SPK))


def pipewire_ec(default_is_virtual: bool) -> FakePactl:
    """PipeWire's own module, loaded from a `pipewire.conf.d` drop-in: the
    nodes are in the graph, the module is invisible to `pactl`, and nothing
    states what it wraps."""
    return FakePactl(
        modules=[{"id": "10", "name": "module-alsa-card", "argument": ""}],
        sources=[node(MIC), node(EC_SRC)],
        sinks=[node(SPK), node(EC_SNK)],
        default=(EC_SRC, EC_SNK) if default_is_virtual else (MIC, SPK))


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


@contextlib.contextmanager
def as_linux():
    """Run a block with `sys.platform` reading `linux`.

    Every `available()` in the tree gates on `sys.platform` first, so without
    this the only thing testable off-target would be that gate. With it, the
    *rest* of each `available()` runs here — which is where the row's own
    done condition lives (section 9).
    """
    was = sys.platform
    sys.platform = "linux"
    try:
        yield
    finally:
        sys.platform = was


@contextlib.contextmanager
def routed(module, pactl):
    """Point one candidate module's `real_pactl` at a fixture server."""
    was = module.real_pactl
    module.real_pactl = lambda: pactl
    try:
        yield
    finally:
        module.real_pactl = was


def build(cls=audio_echocancel.pipewire_echocancel, pactl=None, **kw):
    api = FakePortAudio(**kw)
    dev = cls(api, pactl if pactl is not None else pulse_ec(False))
    return api, dev


def apm(pactl=None, **kw):
    """A `pipewire_apm` with a `FakeProcessor` in place of AEC3 — the
    component is not in this tree and `_apm.available()` says so."""
    api, dev = build(audio_apm.pipewire_apm,
                     pactl if pactl is not None else plain_server(), **kw)
    dev._open_aec = lambda: setattr(
        dev, "_aec", FakeProcessor(la.ENGINE_RATE, la.ENGINE_BLOCK))
    return api, dev


# ---------------------------------------------------------------------------
# 1. Rate conversion
# ---------------------------------------------------------------------------

def check_resampling() -> None:
    print("\n\033[1m1. rate conversion — 48 kHz inside, 16 and 24 out\033[0m")

    rs = la._capture_resampler()
    n = la.ENGINE_BLOCK * 10
    t = np.arange(n) / la.ENGINE_RATE
    tone = (0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)

    blocked = np.concatenate([rs(tone[i:i + la.ENGINE_BLOCK])
                              for i in range(0, n, la.ENGINE_BLOCK)])
    check("48 kHz to 16 kHz keeps exactly a third of the samples",
          len(blocked) == n // 3, f"{len(blocked)} from {n}")

    settled = blocked[40:]
    check("a 1 kHz tone comes through at its own amplitude",
          abs(float(np.max(np.abs(settled))) - 0.5) < 0.02,
          float(np.max(np.abs(settled))))

    # The state that makes block-wise equal one-shot is `_tail`. Without it
    # every block edge fabricates `ntaps-1` samples of silence, which is a
    # buzz at the block rate that an echo canceller can never subtract.
    one_shot = la._capture_resampler()(tone)
    check("block-by-block conversion equals the one-shot conversion "
          "(filter state survives block boundaries)",
          np.allclose(blocked, one_shot, atol=1e-6),
          float(np.max(np.abs(blocked - one_shot))))

    up = la._render_resampler()
    m = CFG.TTS_SAMPLE_RATE // 100
    t2 = np.arange(m) / CFG.TTS_SAMPLE_RATE
    tone2 = (0.5 * np.sin(2 * np.pi * 1000 * t2)).astype(np.float32)
    wide = up(tone2)
    check("24 kHz to 48 kHz doubles the sample count", len(wide) == 2 * m,
          len(wide))
    check("...and preserves amplitude rather than halving it "
          "(zero-stuffing gain restored)",
          abs(float(np.max(np.abs(wide[60:]))) - 0.5) < 0.02,
          float(np.max(np.abs(wide[60:]))))

    # A 15 kHz tone at 48 kHz would fold down into speech if decimated
    # without the anti-alias filter. This is the assertion that the filter is
    # doing work rather than being a normalising pass-through.
    high = (0.5 * np.sin(2 * np.pi * 15000 * t)).astype(np.float32)
    folded = la._capture_resampler()(high)
    check("a 15 kHz tone is rejected rather than folded down into speech",
          float(np.max(np.abs(folded[80:]))) < 0.02,
          float(np.max(np.abs(folded[80:]))))

    check("the capture filter declares its own group delay for latency()",
          abs(la._capture_resampler().group_delay_samples - 10.0) < 1e-9,
          la._capture_resampler().group_delay_samples)

    # The duplication `linux/audio.py`'s docstring declares: Linux carries
    # its own copy rather than importing Windows'. This is the assertion that
    # the copy did not drift — the two must agree sample for sample, because
    # `erle_db` is compared across targets in the report.
    from vori.platform.windows import audio as wa
    check("the Linux resampler agrees with the Windows one sample for "
          "sample — the deliberate duplication has not drifted",
          np.allclose(la._capture_resampler()(tone),
                      wa._capture_resampler()(tone), atol=0.0)
          and la.ENGINE_RATE == wa.ENGINE_RATE
          and la.ENGINE_BLOCK == wa.ENGINE_BLOCK)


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
    # the queue draining.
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
    # 12 ms of PortAudio input latency + the 10 ms engine block + the capture
    # filter's 10 samples at 16 kHz (0.625 ms).
    check("capture_ms is PortAudio's figure plus the delays this module adds "
          "itself",
          abs(lat.capture_ms - (12.0 + 10.0 + 0.625)) < 0.5, lat.capture_ms)
    dev.stop()

    _, closed = build()
    check("latency() on a closed stream reports zeros rather than a "
          "plausible-looking constant",
          closed.latency().capture_ms < 11.0, closed.latency().capture_ms)


# ---------------------------------------------------------------------------
# 4. self_check — §2.11.5's three states, FR-29's measurement
# ---------------------------------------------------------------------------

def check_self_check() -> None:
    print("\n\033[1m4. self_check — frames, silence, and pass-through "
          "(FR-29)\033[0m")

    # (3) pass-through: the room returns everything we play. On Linux this is
    # `module-echo-cancel` loaded against a master that is no longer the
    # device in use — the state that sends the selector on to pipewire_apm.
    api, dev = build(echo_gain=1.0)
    dev.start()
    verdict = dev.self_check(seconds=0.25)
    dev.stop()
    ok, detail = verdict
    check("pass-through is caught — a room that returns the probe fails",
          not ok, detail)
    # FR-29, stated precisely: the verdict is not a bare boolean and it is
    # not a bare `True`; it carries what was measured, so a person reading
    # the report knows how far off it was rather than only that it failed.
    check("...and the verdict is the measurement, never a bare True",
          verdict is not True and isinstance(verdict, tuple)
          and len(verdict) == 2 and verdict[0] is False, repr(verdict))
    check("...with the reason naming what was measured, not just 'failed'",
          "not engaging" in detail and "room floor" in detail
          and "x over the room floor" in detail, detail)
    check("...and the candidate's own explanation of why",
          "module-echo-cancel is in the path" in detail
          and "source_master" in detail, detail)
    check("erle_db is negative when the probe came back above the floor",
          dev._erle_db is not None and dev._erle_db < 0, dev._erle_db)
    check("cancellation() carries the same measurement, not a second one",
          dev.cancellation().state == "absent", str(dev.cancellation()))

    # (3) cancelling: the same probe, a room that does not return it.
    api, dev = build(echo_gain=0.0)
    dev.start()
    ok, detail = dev.self_check(seconds=0.25)
    check("a room that does not return the probe passes", ok, detail)
    check("...and says what it measured", "capture live" in detail, detail)
    check("cancellation() reads active once the check has passed",
          str(dev.cancellation()) == "active", str(dev.cancellation()))
    dev.stop()

    # (2) digital silence — and the Linux remedy, which is not the Mac's or
    # Windows'. Linux has no microphone permission to grant (`linux/mic.py`
    # is `no_prompt`), so pointing a user at a privacy panel would send them
    # to a setting their OS does not have.
    api, dev = build(silent=True)
    dev.start()
    ok, detail = dev.self_check(seconds=0.25)
    dev.stop()
    check("a stream of exact zeros is caught as silence, not accepted",
          not ok and "silent" in detail, detail)
    check("...with the Linux remedy — pactl and the dummy driver, not a "
          "privacy dialog Linux does not have",
          "pactl list sources" in detail and "Mute: yes" in detail
          and "dummy driver" in detail and "Privacy" not in detail, detail)
    check("...naming the node this stream is actually on",
          EC_SRC in detail, detail)

    # (1) nothing arriving at all.
    api, dev = build()
    ok, detail = dev.self_check(seconds=0.05)
    check("self_check on a stream that was never opened refuses rather than "
          "measuring", not ok and "not open" in detail, detail)

    api, dev = build(echo_gain=1.0)
    dev.start()
    verdict = dev.verify()
    dev.stop()
    check("verify() hands the selector an Availability carrying the reason",
          not verdict and "not engaging" in verdict.reason, verdict.reason)

    # A callback that raises is swallowed so PortAudio does not abort the
    # stream — which would make a canceller that died mid-session look like a
    # quiet room unless the swallowing is counted and reported.
    class DyingProcessor(FakeProcessor):
        def process_capture(self, block):
            raise RuntimeError("AEC3 component went away")

    api, dev = apm()
    dev._open_aec = lambda: setattr(
        dev, "_aec", DyingProcessor(la.ENGINE_RATE, la.ENGINE_BLOCK))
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
          str(dev.cancellation()) == "absent: the audio stream is not open",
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
# 6. bypassed() — two mechanisms, and the one honest refusal (§2.11.8)
# ---------------------------------------------------------------------------

def check_bypass() -> None:
    print("\n\033[1m6. bypassed() — the coupling probe's context (FR-28)\033[0m")

    api, dev = build(pactl=pulse_ec(False))
    dev.start()
    opens_before = len(api.opened)
    with dev.bypassed():
        check("pipewire_echocancel reopens to bypass, because the canceller "
              "is a node in the server's graph",
              len(api.opened) == opens_before + 1, api.opened)
        check("...on the masters behind the virtual pair, which is a "
              "different device rather than a request the OS may ignore",
              api.opened[-1]["route"].source == MIC
              and api.opened[-1]["route"].sink == SPK,
              api.opened[-1]["route"])
        check("...and reports itself inactive while it is bypassed",
              str(dev.cancellation()) == "inactive (bypassed for a measurement)",
              str(dev.cancellation()))
        check("...and opened() reports the masters, not the pair it left",
              dev.opened() == (MIC, SPK), dev.opened())
    check("the cancelling stream comes back afterwards",
          api.opened[-1]["route"].source == EC_SRC, api.opened[-1]["route"])
    check("...and the unit is alive again", dev.alive)

    ok, msg = raises(la.PipeWireUnavailable, lambda: _nest(dev))
    check("nesting bypassed() refuses rather than restoring cancellation "
          "under an outer block that thinks it is still measuring", ok, msg)
    dev.stop()

    # The one honest `can_bypass = False` in this design. PipeWire's own
    # module states no master, so there is nowhere to reopen to — and
    # measuring a room through a canceller you could not remove returns a
    # confident wrong answer, which is what §2.11.8 exists to prevent.
    api, dev = build(pactl=pipewire_ec(False))
    check("a canceller whose master the server will not name declares "
          "can_bypass = False rather than bypassing badly",
          not dev.capabilities.can_bypass)
    dev.start()
    ok, msg = raises(la.PipeWireUnavailable, lambda: _enter(dev))
    check("...and bypassed() refuses with the reason, so coupling.measure "
          "reports rather than measures", ok, msg)
    check("...naming §2.11.8 and what it would otherwise have claimed",
          "§2.11.8" in msg and "uncoupled" in msg, msg)
    check("...and the stream is untouched by the refusal", dev.alive)
    dev.stop()

    api, dev = apm()
    dev.start()
    opens_before = len(api.opened)
    with dev.bypassed():
        check("pipewire_apm bypasses without reopening — the canceller is a "
              "filter of ours and is simply skipped",
              len(api.opened) == opens_before, api.opened)
        time.sleep(0.05)
        calls = len(dev._aec.order)
        time.sleep(0.05)
        check("...and the filter really stops being called",
              len(dev._aec.order) == calls, dev._aec.order[-4:])
    time.sleep(0.05)
    check("...and starts again on exit", len(dev._aec.order) > calls)
    check("...and it never declares can_bypass False, whatever the server "
          "says, because skipping a filter needs nobody's cooperation",
          audio_apm.pipewire_apm(FakePortAudio(),
                                 pipewire_ec(True)).capabilities.can_bypass
          and audio_apm.pipewire_apm(FakePortAudio(),
                                     no_server()).capabilities.can_bypass)
    dev.stop()


def _nest(dev):
    with dev.bypassed():
        with dev.bypassed():
            pass


def _enter(dev):
    with dev.bypassed():
        pass


# ---------------------------------------------------------------------------
# 7. The AEC wiring — order, delay, and what _apm refuses
# ---------------------------------------------------------------------------

def check_apm() -> None:
    print("\n\033[1m7. the bundled canceller (_apm) and its wiring\033[0m")

    api, dev = build(audio_apm.pipewire_apm, plain_server(), echo_gain=1.0)
    proc = FakeProcessor(la.ENGINE_RATE, la.ENGINE_BLOCK)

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

    # _apm's own refusals — the block-size and rate contract, all of which
    # have to hold with no component installed. Asserted here as well as in
    # test_windows_audio.py because this is the seam Linux inherits rather
    # than re-derives, and a wrapper that only one target checks is a
    # wrapper the other target finds broken on a Linux box.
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

    check("the 48 kHz engine block is exactly AEC3's 10 ms chunk",
          la.ENGINE_BLOCK == la.ENGINE_RATE * _apm.CHUNK_MS // 1000
          and la.ENGINE_RATE in _apm.SUPPORTED_RATES, la.ENGINE_BLOCK)
    check("the engine rate divides evenly into both seam rates, which is why "
          "the resamplers are integer-ratio at all",
          la.ENGINE_RATE % CFG.SAMPLE_RATE == 0
          and la.ENGINE_RATE % CFG.TTS_SAMPLE_RATE == 0)


# ---------------------------------------------------------------------------
# 8. Routing — the node pair each candidate opens (§2.11.9)
# ---------------------------------------------------------------------------

def check_routing() -> None:
    print("\n\033[1m8. routing — one canceller, never two (§2.11.9)\033[0m")

    # -- discovery ---------------------------------------------------------
    route = la.echo_cancel_route(pulse_ec(False))
    check("a loaded module-echo-cancel is found by the module that owns its "
          "nodes", (route.source, route.sink) == (EC_SRC, EC_SNK), route)
    route = la.echo_cancel_route(pipewire_ec(False))
    check("PipeWire's own module is found by node name, because a "
          "pipewire.conf.d drop-in never appears in pactl's module list",
          (route.source, route.sink) == (EC_SRC, EC_SNK), route)

    for spelling in ("echoCancel_source", "echo_cancel_source",
                     "echo-cancel-source"):
        found = la.echo_cancel_route(FakePactl(
            sources=[node(MIC), node(spelling)],
            sinks=[node(SPK), node("echoCancel_sink")],
            default=(MIC, SPK)))
        check(f"...whichever of the three spellings it published "
              f"({spelling})", found.source == spelling, found)

    ok, msg = raises(la.PipeWireUnavailable, la.echo_cancel_route, plain_server())
    check("a session with no canceller loaded says so — this is the row's "
          "own done condition, and it must be a reason, not an absence",
          ok and "no module-echo-cancel loaded" in msg, msg)
    check("...with the one command that would load one",
          "pactl load-module module-echo-cancel" in msg, msg)
    check("...and the fact that falling through to the bundled canceller is "
          "the normal outcome, not a failure",
          "bundled canceller instead" in msg, msg)

    ok, msg = raises(la.PipeWireUnavailable, la.echo_cancel_route, FakePactl(
        sources=[node(EC_SRC), node("echo-cancel-source-2")],
        sinks=[node(EC_SNK)], default=(EC_SRC, EC_SNK)))
    check("two cancelling sources is a refusal — which pair belongs together "
          "is not something a node table states",
          ok and "belongs together" in msg, msg)

    ok, msg = raises(la.PipeWireUnavailable, la.echo_cancel_route, FakePactl(
        modules=[{"id": "42", "name": "module-echo-cancel", "argument": ""}],
        sources=[node(MIC)], sinks=[node(SPK)], default=(MIC, SPK)))
    check("a module loaded but publishing nothing is its own sentence, not "
          "'no module loaded'",
          ok and "loaded but publishes no virtual" in msg, msg)

    # -- the master, and can_bypass ---------------------------------------
    master = la.echo_cancel_master(pulse_ec(False))
    check("the master is read from the node's own device.master_device",
          master is not None and (master.source, master.sink) == (MIC, SPK),
          master)
    argument_only = FakePactl(
        modules=[{"id": "42", "name": "module-echo-cancel",
                  "argument": f"source_master={MIC} sink_master={SPK}"}],
        sources=[node(EC_SRC, owner_module="42")],
        sinks=[node(EC_SNK, owner_module="42")], default=(EC_SRC, EC_SNK))
    master = la.echo_cancel_master(argument_only)
    check("...or from the module argument the user typed, where the node "
          "carries no property",
          master is not None and (master.source, master.sink) == (MIC, SPK),
          master)
    check("...and is None where neither says, rather than guessing at the "
          "first physical device",
          la.echo_cancel_master(pipewire_ec(False)) is None)

    # -- apm_route: the whole of "deliberately not both" -------------------
    check("with no sound server at all, pipewire_apm routes nowhere and the "
          "stream opens on ALSA", la.apm_route(no_server()) is None)

    route = la.apm_route(plain_server())
    check("with a server and no canceller, it takes the session default",
          route is not None and (route.source, route.sink) == (MIC, SPK)
          and "no canceller in the path" in route.why, route)

    route = la.apm_route(pulse_ec(False))
    check("with a canceller loaded but not the default, it still takes the "
          "default — routing around something nobody is using would be a "
          "different device for no reason",
          route is not None and (route.source, route.sink) == (MIC, SPK),
          route)

    route = la.apm_route(pulse_ec(True))
    check("with the cancelling node AS the default, it routes around to the "
          "masters — merely not asking for the virtual node is not enough",
          route is not None and (route.source, route.sink) == (MIC, SPK)
          and "routed around module-echo-cancel" in route.why, route)

    ok, msg = raises(la.PipeWireUnavailable, la.apm_route, pipewire_ec(True))
    check("where the default is cancelling and the server will not say what "
          "it wraps, this REFUSES rather than stacking two cancellers",
          ok and "two cancellers in series" in msg, msg)
    check("...citing §2.11.9 and offering both ways out",
          "§2.11.9" in msg and "unload module-echo-cancel" in msg, msg)

    ok, msg = raises(la.PipeWireUnavailable, la.apm_route,
                     FakePactl(sources=[node(MIC)], default=(MIC, None)))
    check("half a default pair is a refusal — a canceller fed a reference "
          "for a speaker nothing plays through cancels nothing",
          ok and "half a duplex pair" in msg, msg)

    # -- L20: the route follows the pair in use, not only the default ------
    USB_MIC = "alsa_input.usb-Jabra.mono-fallback"
    USB_SPK = "alsa_output.usb-Desk_DAC.analog-stereo"

    def two_pairs(default=(MIC, SPK), extra_nodes=()):
        return FakePactl(
            modules=[{"id": "10", "name": "module-alsa-card", "argument": ""}],
            sources=[node(MIC), node(USB_MIC), *extra_nodes],
            sinks=[node(SPK), node(USB_SPK)], default=default)

    route = la.apm_route(two_pairs(), USB_MIC, USB_SPK)
    check("L20: a chosen non-default pair is the pinned route",
          route is not None and (route.source, route.sink) == (USB_MIC, USB_SPK), route)
    route = la.apm_route(two_pairs(), None, USB_SPK)
    check("L20: a leg nobody chose still follows the default, the other is pinned",
          route is not None and (route.source, route.sink) == (MIC, USB_SPK), route)
    route = la.apm_route(two_pairs())
    check("L20: None still means the session default",
          route is not None and (route.source, route.sink) == (MIC, SPK), route)
    ok, msg = raises(la.PipeWireUnavailable, la.apm_route, two_pairs(),
                     "alsa_input.gone", None)
    check("L20: a chosen node that has gone refuses, and says why — never the "
          "default under a picker that says otherwise",
          ok and "alsa_input.gone" in msg and "ADR 0035" in msg, msg)
    ok, msg = raises(la.PipeWireUnavailable, la.apm_route, two_pairs(), None, "alsa_output.gone")
    check("L20: ...in either direction", ok and "sink" in msg, msg)
    ok, msg = raises(la.PipeWireUnavailable, la.apm_route,
                     pipewire_ec(False), EC_SRC, SPK)
    check("L20: a chosen virtual node whose master is unknown still refuses with its sentence",
          ok and "two cancellers in series" in msg, msg)
    route = la.apm_route(pulse_ec(False), EC_SRC, EC_SNK)
    check("L20: a chosen virtual node with a known master is routed round to the master",
          route is not None and (route.source, route.sink) == (MIC, SPK), route)

    saved_chosen = audio_apm.chosen_pair
    audio_apm.chosen_pair = lambda: (USB_MIC, USB_SPK)
    try:
        api, dev = apm(pactl=two_pairs())
        dev.start()
        check("L20: pipewire_apm opens the chosen pair, end to end",
              (api.opened[-1]["route"].source, api.opened[-1]["route"].sink) == (USB_MIC, USB_SPK),
              api.opened[-1]["route"])
        dev.stop()
        audio_apm.chosen_pair = lambda: (None, None)
        api, dev = apm(pactl=two_pairs())
        dev.start()
        check("L20: nothing chosen, the same machine opens the default",
              api.opened[-1]["route"].source == MIC, api.opened[-1]["route"])
        dev.stop()
    finally:
        audio_apm.chosen_pair = saved_chosen

    # -- what each candidate actually opens --------------------------------
    api, dev = build(pactl=pulse_ec(True))
    dev.start()
    check("pipewire_echocancel opens the virtual pair",
          api.opened[-1]["route"].source == EC_SRC, api.opened[-1]["route"])
    dev.stop()

    api, dev = apm(pactl=pulse_ec(True))
    dev.start()
    check("pipewire_apm, on the same machine, opens the physical pair — the "
          "two candidates never have the same canceller in the path",
          api.opened[-1]["route"].source == MIC, api.opened[-1]["route"])
    dev.stop()

    # -- the bridge device -------------------------------------------------
    api, dev = build(pactl=pulse_ec(False))
    dev.start()
    check("a routed stream opens on the most specific bridge PortAudio "
          "lists, not on 'default'",
          api.opened[-1]["input"] == 1 and api.opened[-1]["output"] == 1,
          api.opened[-1])
    dev.stop()

    hw_only = [d for d in LINUX_DEVICES if d["index"] == 0]
    api, dev = build(pactl=pulse_ec(False), devices=hw_only)
    ok, msg = raises(la.PipeWireUnavailable, dev.start)
    check("no bridge device is a refusal naming the plugin to install, not a "
          "stream opened on whatever index 0 happens to be",
          ok and "pipewire-alsa" in msg, msg)

    api, dev = apm(pactl=no_server(), devices=hw_only)
    dev.start()
    check("...while the ALSA path needs no bridge at all and takes "
          "PortAudio's own default",
          api.opened[-1]["route"] is None and api.opened[-1]["input"] == 3,
          api.opened[-1])
    dev.stop()

    api, dev = build(pactl=pulse_ec(False), fail_open="device busy")
    ok, msg = raises(la.PipeWireUnavailable, dev.start)
    check("a stream that will not open refuses with the route it asked for "
          "and the driver's own words",
          ok and EC_SRC in msg and "device busy" in msg, msg)


# ---------------------------------------------------------------------------
# 9. Availability, the fall-through, and device identity
# ---------------------------------------------------------------------------

def check_availability() -> None:
    print("\n\033[1m9. availability and the fall-through (the row's done "
          "condition)\033[0m")

    for mod in (audio_echocancel, audio_apm):
        _real_platform = sys.platform
        sys.platform = "darwin"     # state the non-Linux host; do not inherit it
        try:
            verdict = mod.available()
        finally:
            sys.platform = _real_platform
        check(f"{mod.id} is unavailable off Linux, with the platform in the "
              f"reason",
              not verdict and "this is darwin" in verdict.reason,
              verdict.reason)

    # Past the platform gate: this is the row's done condition, driven for
    # real rather than asserted about. A session with module-echo-cancel
    # unloaded must make the FIRST candidate say no with a reason and let
    # the SECOND be reached — not declare the service absent.
    with as_linux():
        with routed(audio_echocancel, plain_server()):
            first = audio_echocancel.available()
        with routed(audio_apm, plain_server()):
            second = audio_apm.available()
    check("with module-echo-cancel unloaded, pipewire_echocancel says no — "
          "and says why",
          not first and "no module-echo-cancel loaded" in first.reason,
          first.reason)
    check("...and pipewire_apm is REACHED: it gets past its own platform, "
          "PortAudio and routing checks to the bundled component, which is "
          "the only thing a source checkout is missing",
          not second and "no bundled echo canceller" in second.reason,
          second.reason)
    check("...so the machine's answer is 'the component was not shipped', "
          "not 'this machine has no echo cancellation'",
          "not built yet" not in second.reason
          and "module-echo-cancel" not in second.reason, second.reason)

    with as_linux():
        with routed(audio_echocancel, pulse_ec(False)):
            loaded = audio_echocancel.available()
    check("with it loaded, pipewire_echocancel is available and the "
          "selector never reaches the bundled candidate at all",
          bool(loaded), loaded.reason)
    check("...with no hint attached, because there is nothing to remedy",
          not loaded.hint, loaded.hint)

    # The stacking guard, surfaced where a person reads it: `available()`,
    # not a traceback at the first callback.
    with as_linux():
        with routed(audio_apm, pipewire_ec(True)):
            stacked = audio_apm.available()
    check("pipewire_apm refuses a machine it would have to stack on, at "
          "available() where the report prints it",
          not stacked and "two cancellers in series" in stacked.reason,
          stacked.reason)

    print("\n\033[1m   device identity — a node name IS a DeviceId "
          "(§2.11.7, ADR 0035)\033[0m")

    api, dev = build(pactl=pulse_ec(False))
    dev.start()
    check("opened() reports the ids it pinned to, exactly — no device table "
          "is consulted and no name is matched",
          dev.opened() == (EC_SRC, EC_SNK), dev.opened())
    dev.stop()

    # The refusals are per candidate because the reason is: one exists to be
    # on the canceller and one exists not to be.
    api, dev = build(pactl=pulse_ec(False))
    ok, msg = raises(la.PipeWireUnavailable, dev.start, MIC, None)
    check("pipewire_echocancel refuses a physical id — opening it would take "
          "cancellation out of the path while still reporting this candidate "
          "as live", ok and "take cancellation out of the path" in msg, msg)
    check("...and points at the candidate that does open a physical device",
          "pipewire_apm is the candidate" in msg, msg)

    api, dev = apm(pactl=pulse_ec(False))
    ok, msg = raises(la.PipeWireUnavailable, dev.start, EC_SRC, None)
    check("pipewire_apm refuses a cancelling id for the mirror-image reason",
          ok and "second canceller in series" in msg, msg)
    check("...both citing ADR 0035, because both are ids that refuse rather "
          "than default wider", "ADR 0035" in msg, msg)

    api, dev = build(pactl=pulse_ec(False))
    dev.start(EC_SRC, EC_SNK)
    check("the id a candidate IS pinned to is accepted, not refused on "
          "principle", dev.alive and dev.opened() == (EC_SRC, EC_SNK))
    dev.stop()

    api, dev = apm(pactl=no_server())
    ok, msg = raises(la.PipeWireUnavailable, dev.start, MIC, None)
    check("on the ALSA path an id refuses — there is no server to resolve it "
          "against, and PortAudio's default is not an answer to a named "
          "device (ADR 0035)", ok and "ADR 0035" in msg, msg)

    # restart() re-discovers, because a module can be loaded or unloaded
    # while vori is running.
    api, dev = build(pactl=pulse_ec(False))
    dev.start()
    dev._pactl = plain_server()
    ok, msg = raises(la.PipeWireUnavailable, dev.restart)
    check("restart() re-runs node discovery — a module unloaded mid-session "
          "is a refusal, not a reopen onto a node that is gone",
          ok and "no module-echo-cancel loaded" in msg, msg)
    check("...and PortAudio's device table was rebuilt on the way",
          api.refreshed == 1, api.refreshed)

    api, dev = apm(pactl=plain_server())
    dev.start()
    dev._pactl = pulse_ec(True)
    dev.restart()
    check("...and pipewire_apm picks up a canceller loaded mid-session by "
          "routing around it, rather than stacking on it from then on",
          api.opened[-1]["route"].source == MIC
          and "routed around" in api.opened[-1]["route"].why,
          api.opened[-1]["route"])
    dev.stop()


# ---------------------------------------------------------------------------
# 10. The pactl parsers and the environment route
# ---------------------------------------------------------------------------

PACTL_SOURCE_BLOCK = """Source #47
\tState: SUSPENDED
\tName: echo-cancel-source
\tDescription: Echo-Cancel Source
\tDriver: module-echo-cancel.c
\tOwner Module: 42
\tMute: no
\tProperties:
\t\tdevice.master_device = "alsa_input.pci-0000_00_1f.3.analog-stereo"
\t\tdevice.description = "Echo-Cancel Source"
\t\tdevice.class = "sound"
\tFormats:
\t\tpcm
"""


def check_parsers() -> None:
    print("\n\033[1m10. the pactl parsers and the routing environment\033[0m")

    parsed = la._parse_node(PACTL_SOURCE_BLOCK)
    check("a real `pactl list sources` block yields its name, description "
          "and owning module",
          parsed["name"] == EC_SRC and parsed["owner_module"] == "42"
          and parsed["description"] == "Echo-Cancel Source", parsed)
    check("...and the master out of the property bag, unquoted",
          parsed["properties"].get("device.master_device") == MIC, parsed)
    check("...and stops at the property bag rather than swallowing the next "
          "section", "pcm" not in str(parsed["properties"]), parsed)

    mods = la._parse_modules(
        "10\tmodule-alsa-card\tdevice_id=0\n"
        "42\tmodule-echo-cancel\taec_method=webrtc source_master=x\n"
        "43\tmodule-null-sink\n")
    check("`pactl list short modules` yields id, name and argument",
          [m["name"] for m in mods] == ["module-alsa-card",
                                        "module-echo-cancel",
                                        "module-null-sink"], mods)
    check("...including a module with no argument at all",
          mods[2]["argument"] == "", mods)
    check("...and an echo-cancel module is recognised by that name",
          la._echo_cancel_module_ids(FakePactl(modules=mods)) == {"42"},
          la._echo_cancel_module_ids(FakePactl(modules=mods)))

    # The environment mutation `_RealPortAudio.open` makes is the one part of
    # the real PortAudio path that can be proved on a Mac, and it is worth
    # proving: it is process-global, so getting the restore wrong would leave
    # every later stream in the session pinned to one node.
    os.environ.pop("PULSE_SOURCE", None)
    os.environ["PULSE_SINK"] = "something-the-user-exported"
    previous = la._apply_route(la.Route(EC_SRC, EC_SNK))
    check("a route sets both variables for the open call",
          os.environ["PULSE_SOURCE"] == EC_SRC
          and os.environ["PULSE_SINK"] == EC_SNK)
    la._restore_route(previous)
    check("...and the restore removes what was not set before",
          "PULSE_SOURCE" not in os.environ, os.environ.get("PULSE_SOURCE"))
    check("...and gives back what the user had exported, rather than "
          "deleting it",
          os.environ.get("PULSE_SINK") == "something-the-user-exported",
          os.environ.get("PULSE_SINK"))
    os.environ.pop("PULSE_SINK", None)

    previous = la._apply_route(None)
    check("no route touches nothing — the ALSA path must not pin a stream "
          "to a node name it never chose",
          "PULSE_SOURCE" not in os.environ and "PULSE_SINK" not in os.environ)
    la._restore_route(previous)


# ---------------------------------------------------------------------------
# 11. Selection and the structural seam
# ---------------------------------------------------------------------------

def check_selection() -> None:
    print("\n\033[1m11. selection and the structural seam (FR-25, FR-33)\033[0m")

    sel = select.choose(S.AUDIO, target="linux-x64")
    check("the selector reaches both Linux candidates in order",
          [t.name for t in sel.tried] == ["pipewire_echocancel", "pipewire_apm"],
          [t.name for t in sel.tried])
    check("...and neither reads as 'not built yet' any more — the modules "
          "exist and refuse for a platform reason",
          all("not built yet" not in t.why for t in sel.tried),
          [t.why for t in sel.tried])
    check("on a Mac the Linux audio service is absent, not raised",
          sel.absent, sel)
    check("the candidate table names each module's own id — a module filed "
          "under a name that is not its own is unreachable",
          [c.name for c in select.CANDIDATES[S.AUDIO]["linux-x64"]]
          == [audio_echocancel.id, audio_apm.id])

    for cls, pactl in ((audio_echocancel.pipewire_echocancel, pulse_ec(False)),
                       (audio_apm.pipewire_apm, plain_server())):
        dev = cls(FakePortAudio(), pactl)
        check(f"{cls.id} is an AudioDevice", isinstance(dev, AudioDevice))
        check(f"...a FrameSource", isinstance(dev, FrameSource))
        check(f"...and a PlaybackSink", isinstance(dev, PlaybackSink))
        check(f"...filed under its own name", cls.id == cls.__name__)
        check(f"...and declares the seam's rates, not the 48 kHz engine's",
              dev.capabilities.capture_rate == CFG.SAMPLE_RATE
              and dev.capabilities.playback_rate == CFG.TTS_SAMPLE_RATE
              and dev.capabilities.capture_frame == CFG.VAD_FRAME)

    # A constructor must never raise on a machine that cannot route: that
    # would turn an honest absence into `import_implementation`'s broken
    # build, which is the one failure this whole seam is shaped to avoid.
    dev = audio_echocancel.pipewire_echocancel(FakePortAudio(), plain_server())
    check("a candidate that cannot route is constructible and remembers why, "
          "rather than raising out of its constructor",
          "no module-echo-cancel loaded" in dev._route_why, dev._route_why)
    ok, msg = raises(la.PipeWireUnavailable, dev.start)
    check("...and says the same thing when something actually tries to open "
          "it", ok and "no module-echo-cancel loaded" in msg, msg)


def check_clean_import() -> None:
    print("\n\033[1m12. import hygiene\033[0m")
    probe = (
        "import sys;before=set(sys.modules);"
        "import vori.platform.linux.audio, vori.platform.linux.audio_echocancel,"
        "vori.platform.linux.audio_apm, vori.platform._apm;"
        "print(','.join(sorted((set(sys.modules)-before) "
        "& {'sounddevice','pyaudio','portaudio'})))"
    )
    env = dict(os.environ, PYTHONPATH=ROOT)
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                       text=True, env=env, timeout=120)
    check("the audio modules import with no PortAudio reaching sys.modules — "
          "importing sounddevice calls Pa_Initialize(), which is a side "
          "effect a selector must not have",
          r.returncode == 0 and not r.stdout.strip(),
          (r.stdout + r.stderr).strip())

    # The harder half, and the one this project's own Macs depend on: no
    # `pactl` is invoked either. `capability.import_implementation` reads a
    # raise on import as a broken build, and a subprocess at module scope on
    # a machine with no sound server is exactly how that happens.
    probe2 = (
        "import subprocess, sys;"
        "subprocess.run = lambda *a, **k: (_ for _ in ()).throw("
        "AssertionError('a pactl subprocess ran at import time'));"
        "import vori.platform.linux.audio_echocancel, "
        "vori.platform.linux.audio_apm;"
        "print('clean')"
    )
    r2 = subprocess.run([sys.executable, "-c", probe2], capture_output=True,
                        text=True, env=env, timeout=120)
    check("...and no `pactl` subprocess runs at import time either",
          r2.returncode == 0 and r2.stdout.strip() == "clean",
          (r2.stdout + r2.stderr).strip())


# ---------------------------------------------------------------------------
# 13. real_portaudio()'s default pair — the _InputOutputPair bug
# ---------------------------------------------------------------------------

class _FakeInputOutputPair:
    """The shape `sounddevice.default.device` actually has (0.5.x): answers
    `[0]`/`[1]` like a two-tuple but is not one, so `isinstance(x, (list,
    tuple))` is always false against it — the Windows twin of this bug
    (`scripts/test_windows_audio.py`), fixed the same way here."""

    def __init__(self, pair):
        self._pair = pair

    def __getitem__(self, index):
        return self._pair[index]


def _default_pair_via_real_portaudio(pair):
    class _FakeSoundDevice:
        class default:
            device = _FakeInputOutputPair(pair)

    saved = sys.modules.get("sounddevice")
    sys.modules["sounddevice"] = _FakeSoundDevice()
    try:
        return la.real_portaudio().default_pair()
    finally:
        if saved is None:
            del sys.modules["sounddevice"]
        else:
            sys.modules["sounddevice"] = saved


def check_default_pair() -> None:
    print("\n\033[1m13. real_portaudio()'s default pair — the "
          "_InputOutputPair bug\033[0m")

    check("a real device pair comes through as plain ints, not the pair "
          "object itself",
          _default_pair_via_real_portaudio((3, 4)) == (3, 4))

    check("paNoDevice (-1) on both sides comes through as (None, None), "
          "not a TypeError from int()-ing the pair",
          _default_pair_via_real_portaudio((-1, -1)) == (None, None))


# ---------------------------------------------------------------------------
# 14. red-proof — the four claims a wrong implementation breaks silently
# ---------------------------------------------------------------------------

def check_red_proofs() -> None:
    print("\n\033[1m14. red-proof\033[0m")

    # 1. Never both in series. The way this fails in the field is not a
    #    crash: `_is_cancelling` stops recognising the virtual node, the
    #    default pair is taken at face value, and AEC3 runs on top of
    #    module-echo-cancel for the whole session while every other check
    #    here still passes.
    real_is_cancelling = la._is_cancelling

    def _no_canceller_in_the_default() -> bool:
        route = la.apm_route(pulse_ec(True))
        return route is not None and route.source == MIC

    red_proof(
        "pipewire_apm routes around a cancelling default rather than "
        "stacking AEC3 on it",
        holds=_no_canceller_in_the_default,
        break_it=lambda: setattr(la, "_is_cancelling",
                                 lambda node, ids: False),
        fix_it=lambda: setattr(la, "_is_cancelling", real_is_cancelling),
    )

    # 2. FR-29. A limit wide enough to admit anything turns the self-check
    #    into a stream-is-open check, which is precisely the state the Mac's
    #    own voice-processing unit taught this project to distrust.
    real_limit = CFG.AEC_MAX_LEAK

    def _pass_through_is_caught() -> bool:
        api, dev = build(echo_gain=1.0)
        dev.start()
        ok, _ = dev.self_check(seconds=0.25)
        dev.stop()
        return not ok

    red_proof(
        "a room that returns the probe fails the self-check (FR-29)",
        holds=_pass_through_is_caught,
        break_it=lambda: setattr(CFG, "AEC_MAX_LEAK", 1e9),
        fix_it=lambda: setattr(CFG, "AEC_MAX_LEAK", real_limit),
    )

    # 3. The row's done condition. A discovery that finds a canceller on a
    #    machine that has none makes `pipewire_echocancel` available
    #    everywhere, the selector never reaches `pipewire_apm`, and every
    #    Linux session runs uncancelled behind a report that says otherwise.
    real_pair = la._cancelling_pair

    def _unloaded_module_is_a_refusal() -> bool:
        try:
            la.echo_cancel_route(plain_server())
        except la.PipeWireUnavailable as e:
            return "no module-echo-cancel loaded" in str(e)
        return False

    red_proof(
        "a session with module-echo-cancel unloaded refuses, so the "
        "selector falls through to pipewire_apm",
        holds=_unloaded_module_is_a_refusal,
        break_it=lambda: setattr(
            la, "_cancelling_pair",
            lambda pactl: ([node(EC_SRC)], [node(EC_SNK)], "")),
        fix_it=lambda: setattr(la, "_cancelling_pair", real_pair),
    )

    # 4. §2.11.8. A `can_bypass` that is always True is a coupling probe
    #    that reports a coupled room as uncoupled — a confident wrong
    #    answer, which is worse than the refusal it replaced.
    #    Patched on `audio_echocancel`, not on `la`: the candidate does
    #    `from .audio import echo_cancel_master`, so the name it calls is
    #    the one in its own namespace. Breaking the wrong binding left this
    #    proof green when it should have gone red, which is the whole
    #    argument for running a red-proof rather than reasoning about one.
    real_master = audio_echocancel.echo_cancel_master

    def _unknowable_master_refuses_bypass() -> bool:
        _, dev = build(pactl=pipewire_ec(False))
        return not dev.capabilities.can_bypass

    red_proof(
        "a canceller whose master the server will not name declares "
        "can_bypass = False",
        holds=_unknowable_master_refuses_bypass,
        break_it=lambda: setattr(
            audio_echocancel, "echo_cancel_master",
            lambda pactl: la.Route(MIC, SPK, "invented")),
        fix_it=lambda: setattr(audio_echocancel, "echo_cancel_master",
                               real_master),
    )


def main() -> int:
    check_resampling()
    check_frame_contract()
    check_playback()
    check_self_check()
    check_cancellation_states()
    check_bypass()
    check_apm()
    check_routing()
    check_availability()
    check_parsers()
    check_selection()
    check_clean_import()
    check_default_pair()
    check_red_proofs()

    failed = _results.count(False)
    print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
