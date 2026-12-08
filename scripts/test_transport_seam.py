#!/usr/bin/env python3
"""remote/1 — the transport seam is real, and behaviour is unchanged.

`FrameSource` and `PlaybackSink` (vori/transport.py) name a seam that
already existed, built for speaker mode. This is the guard that naming it
didn't quietly change it: a source that isn't the Mac's duplex unit still
drives a real `Ears` all the way to `on_utterance`, a sink that isn't it
still receives everything a real `Mouth.say()` produces, and both
`rebind_source`/`switch_sink` still round-trip back to the plain,
un-injected path.

It also holds T2.5's §2.11.1 structural claim, now against a real
implementation as well as a stub: `vori/platform/darwin/audio.py`'s
`coreaudio_vpio` is an `AudioDevice`, and an `AudioDevice` is a
`FrameSource` and a `PlaybackSink` (FR-25).

Loads the real Silero VAD (no network needed — the `silero-vad` package
ships its weights) and stubs Whisper, per the task's verify line. Kokoro is
stubbed the same way scripts/test_karaoke.py stubs it: this file is about
the transport seam's wiring, not synthesis quality, and loading Kokoro's
weights here would just make the suite slower for no extra coverage.

Run:  .venv/bin/python scripts/test_transport_seam.py
"""
from __future__ import annotations

import base64
import json
import os
import queue
import socket
import sys
import tempfile
import threading
import time
from typing import Callable

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.inference.backends.tts_kokoro_torch import KokoroTorchTTS  # noqa: E402
from vori.mouth import Mouth  # noqa: E402
from vori.platform.audio import (  # noqa: E402
    AudioCapabilities, AudioDevice, AudioLatency, Cancellation,
)
from vori.platform.darwin.audio import coreaudio_vpio  # noqa: E402
from vori.transport import FrameSource, PlaybackSink  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


class FakeSource:
    """A FrameSource that is neither the plain stream nor the AEC helper —
    stands in for a future WebRTC track, the way remote/1's audit says a
    third caller of this seam should be able to."""

    def __init__(self) -> None:
        self.on_audio: Callable[[np.ndarray], None] = lambda a: None
        self.stopped = False

    def stop(self) -> None:
        self.stopped = True


class FakeSink:
    """A PlaybackSink that is neither the plain stream nor the AEC helper."""

    def __init__(self) -> None:
        self.played: list[np.ndarray] = []
        self.flushed = False

    def play(self, block: np.ndarray) -> None:
        self.played.append(np.asarray(block))

    def flush(self) -> None:
        self.flushed = True


def wait_for(cond, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


print("\n  the transport seam\n")

# -- the Mac's duplex unit satisfies both protocols, structurally ---------

from vori import browser_audio  # noqa: E402
from vori.state import runtime, ws  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import (  # noqa: E402
    AUDIO_KIND_MIC, StateServer, pack_audio_frame, unpack_audio_frame,
)

# Constructed, not started: every assertion below is structural, and
# `coreaudio_vpio()` spawns nothing until `start()`. That is what lets this
# run on a machine with no built helper and no microphone grant.
aec = coreaudio_vpio()
check("coreaudio_vpio satisfies FrameSource", isinstance(aec, FrameSource))
check("coreaudio_vpio satisfies PlaybackSink", isinstance(aec, PlaybackSink))
check("...and is an AudioDevice — every member §2.11.1 names (T2.6)",
      isinstance(aec, AudioDevice))
check("...filed under its own name, which is what select.CANDIDATES "
      "reaches it by",
      aec.id == "coreaudio_vpio")
check("...declaring capabilities rather than leaving a call site to "
      "discover them (FR-26)",
      isinstance(aec.capabilities, AudioCapabilities)
      and aec.capabilities.duplex and aec.capabilities.cancels)
check("...and a cancellation() verdict, never a boolean",
      isinstance(aec.cancellation(), Cancellation))
check("...which on a unit that was never started is 'absent' with a "
      "reason, not 'active' (failure path)",
      aec.cancellation().state == "absent" and bool(aec.cancellation().reason))
check("...and a latency() report for §2.12's budget",
      isinstance(aec.latency(), AudioLatency))

# -- and an AudioDevice (§2.11.1, T2.5) is required to be both, too --------


class StubAudioDevice:
    """The members §2.11.1 requires and nothing else — proves an
    `AudioDevice` implementation satisfies `FrameSource`/`PlaybackSink` by
    having their members, the same structural claim `coreaudio_vpio` makes
    above, not by declaring it (FR-25)."""

    id = "stub"
    capabilities = AudioCapabilities(
        duplex=True, cancels=True, can_bypass=True,
        half_duplex_while_rendering=False,
    )

    def __init__(self) -> None:
        self.on_audio: Callable[[np.ndarray], None] = lambda a: None

    def stop(self) -> None: ...
    def play(self, block: np.ndarray) -> None: ...
    def flush(self) -> None: ...
    def start(self, input=None, output=None) -> None: ...
    def opened(self) -> tuple[str, str]: return ("in", "out")
    def cancellation(self) -> Cancellation: return Cancellation("active")
    def self_check(self, seconds: float = 1.2) -> tuple[bool, str]: return True, ""
    def bypassed(self): ...
    def latency(self) -> AudioLatency: return AudioLatency(0.0, 0.0)


stub_audio_device = StubAudioDevice()
check("a stub AudioDevice satisfies FrameSource",
      isinstance(stub_audio_device, FrameSource))
check("...and satisfies PlaybackSink",
      isinstance(stub_audio_device, PlaybackSink))


class _StubMissingFlush:
    """The same stub with `flush()` removed — a structural assertion that
    can only ever pass is worth nothing, so this is the negative case: a
    duplex unit missing one required member must NOT read as a
    PlaybackSink."""

    def __init__(self) -> None:
        self.on_audio: Callable[[np.ndarray], None] = lambda a: None

    def stop(self) -> None: ...
    def play(self, block: np.ndarray) -> None: ...


check("...and a stub missing flush() does NOT satisfy PlaybackSink",
      not isinstance(_StubMissingFlush(), PlaybackSink))

# -- so does the browser pair (F7, browser-audio Step 3) — structurally, ---
# -- with no /audio client attached yet ------------------------------------

_browser_standalone = browser_audio.BrowserAudio(None)
check("BrowserFrameSource satisfies FrameSource",
      isinstance(_browser_standalone.source, FrameSource))
check("BrowserSink satisfies PlaybackSink",
      isinstance(_browser_standalone.sink, PlaybackSink))

# -- a FakeSource drives a real Ears (real VAD, stubbed Whisper) ----------

CFG.SEMANTIC_ENDPOINT = False   # flat acoustic floor: deterministic, no ASR text needed
CFG.SMART_TURN = False          # the prosody veto judges words; irrelevant to the
                                 # transport seam and this utterance never has any
CFG.MIN_UTTERANCE_MS = 200      # a real voice sustains "speech-shaped" for as long
                                 # as it keeps varying; a held sine tone is static
                                 # and Silero reads it as speech only on the onset
                                 # transient (measured: ~9 frames, ~290ms, before
                                 # decaying under threshold) — lowered so this
                                 # synthetic fixture clears the same gate a real
                                 # utterance would, without chasing real speech
                                 # acoustics out of a sine wave

fake_source = FakeSource()
utterances: list[np.ndarray] = []


def on_utterance(audio, during_output=False, ended_at=0.0, futs=(), token=0,
                  voice=None, retain=None) -> None:
    utterances.append(audio)


ears = Ears(
    on_utterance=on_utterance,
    is_output_active=lambda: False,
    is_busy=lambda: False,
    source=fake_source,
    coupled=False,
)
ears.transcribe = lambda audio: ("stub", 0.9)   # stubbed before load() so
                                                 # _warm() never touches mlx_whisper

t0 = time.time()
ears.load()      # real Silero VAD
print(f"        (Ears.load: {time.time() - t0:.1f}s)")

ears.start()
check("start() with a source wires on_audio to _feed, not a real stream",
      fake_source.on_audio == ears._feed)
check("...and opens no PortAudio input stream", ears._stream is None)

sine = (0.3 * np.sin(
    2 * np.pi * 220 * np.arange(CFG.VAD_FRAME) / CFG.SAMPLE_RATE
)).astype(np.float32)
silence = np.zeros(CFG.VAD_FRAME, dtype=np.float32)

lead_in = 20                                    # settle the noise floor
voiced = CFG.frames_for_ms(1000)                # well past MIN_UTTERANCE_MS
tail = CFG.frames_for_ms(4000)                  # well past any end-of-turn floor
script = [silence] * lead_in + [sine] * voiced + [silence] * tail

for frame in script:
    fake_source.on_audio(frame)

check("the utterance callback fired from FakeSource-delivered frames",
      wait_for(lambda: len(utterances) == 1))
if utterances:
    check("...and the captured audio actually has content",
          len(utterances[0]) > 0)

ears.stop()

# -- rebind_source round-trips back to the plain path ----------------------

ears2 = Ears(on_utterance=lambda *a, **k: None)
ears2._open_plain_stream = lambda *_: True   # the plain leg needs real hardware;
                                           # only the round-trip itself is under test here
fake_source2 = FakeSource()

check("rebind_source(fake) attaches the injected source",
      ears2.rebind_source(fake_source2))
check("...and wires on_audio to _feed",
      fake_source2.on_audio == ears2._feed)

check("rebind_source(None) rebinds to the plain path",
      ears2.rebind_source(None))
check("...detaching the old source's on_audio",
      fake_source2.on_audio != ears2._feed)
check("...and Ears.source is cleared", ears2.source is None)

# -- a FakeSink collects everything a real Mouth.say() produces ------------


class _Token:
    def __init__(self, text: str) -> None:
        self.text, self.start_ts, self.end_ts = text, None, None
        self.whitespace = " "


class _Result:
    """The two attributes the TTS backend reads off a KPipeline result."""

    def __init__(self, seconds: float) -> None:
        self.audio = np.zeros(int(seconds * CFG.TTS_SAMPLE_RATE), dtype=np.float32)
        self.tokens: list[_Token] = []


def _fake_tts(*results):
    """A real `KokoroTorchTTS` with a fake pipeline inside it.

    `Mouth` holds a `roles.TextToSpeech` since T1.3, so a bare lambda at
    `Mouth._tts` would skip the backend's own result-to-`Synthesis`
    conversion — and a `Mouth` whose `_tts` is still None loads the REAL
    Kokoro on `start()`, which is how the sample-count check below caught
    this in the first place.
    """
    backend = KokoroTorchTTS()
    backend._pipeline = lambda *a, **kw: iter(results)
    return backend


CFG.DUCK_IN_SPEAKER_MODE = False   # default; explicit so a local env override
                                    # can't turn this into the chunked-push path

fake_sink = FakeSink()
mouth = Mouth(sink=fake_sink)
SECONDS = 0.3
# Stub Kokoro, not the sink — and since T1.3 Kokoro sits one level lower,
# behind the TTS backend. The fake goes at the backend's own `_pipeline`,
# which `_load()` returns as-is, so the result-to-Synthesis conversion is
# the real one and only the model is faked (same shape as test_karaoke.py).
mouth._tts = _fake_tts(_Result(SECONDS))
mouth.start()

mouth.say("Testing the transport seam.")
expected_samples = int(SECONDS * CFG.TTS_SAMPLE_RATE)
check("say() reaches a real Mouth.say() → FakeSink.play() end to end",
      wait_for(lambda: sum(len(b) for b in fake_sink.played) >= expected_samples))
check("...with the full sample count, nothing dropped",
      sum(len(b) for b in fake_sink.played) == expected_samples)

mouth.close()

# -- switch_sink round-trips back to the plain path -------------------------

def make_mouth_with_stub_plain(sink) -> tuple[Mouth, list[np.ndarray], threading.Thread]:
    """A Mouth whose plain leg is a stub honouring the real contract —
    same shape as scripts/test_posture.py's helper, so this doesn't need a
    real output device either. `_mode_ready` beside `_stream_open` is the
    change: the leg declares itself up, the dispatcher no longer declares it for them."""
    m = Mouth(sink=sink)
    plain_played: list[np.ndarray] = []

    def fake_stream() -> None:
        m._stream_open.set()
        m._mode_ready.set()
        while (not m._closed and not m._reopen.is_set()
               and not m._mode_switch.is_set()):
            try:
                item = m._audio_q.get(timeout=0.05)
            except queue.Empty:
                continue
            if item is None:
                m._closed = True
                break
            plain_played.append(item)

    m._run_output_stream = fake_stream  # type: ignore[assignment]
    thread = threading.Thread(target=m._play_loop, daemon=True)
    thread.start()
    return m, plain_played, thread


m2, plain_played, play_thread = make_mouth_with_stub_plain(sink=None)
burst = np.zeros(64, dtype=np.float32)
m2._audio_q.put(burst)
check("plain leg plays while sink is None", wait_for(lambda: len(plain_played) == 1))

fake_sink2 = FakeSink()
check("switch_sink(fake) returns once the injected sink is up",
      m2.switch_sink(fake_sink2))
m2._audio_q.put(burst)
check("audio queued after switch_sink comes out of the injected sink",
      wait_for(lambda: len(fake_sink2.played) == 1) and len(plain_played) == 1)

check("switch_sink(None) round-trips back to the plain path",
      m2.switch_sink(None))
m2._audio_q.put(burst)
check("audio follows back to the plain leg",
      wait_for(lambda: len(plain_played) == 2) and len(fake_sink2.played) == 1)

m2.close()

# -- F7: the real BrowserFrameSource/BrowserSink pair, driven over a real --
# -- loopback /audio socket, not called in-process like FakeSource/FakeSink


class LoopbackPageClient:
    """A raw `/audio` connection standing in for `audio.html` — just
    enough of the wire (design.md §1.2/§1.6) to send a hello and mic
    frames up, and decode whatever speech/flush comes down. Modelled on
    scripts/test_audio_socket.py's `AudioTestClient`."""

    def __init__(self, port: int) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (f"GET /audio HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
             f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {key}\r\n"
             f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self.rfile = self.sock.makefile("rb")
        status = self.rfile.readline()
        assert b"101" in status, status
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        self.sock.settimeout(None)
        self._messages: "queue.SimpleQueue" = queue.SimpleQueue()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        try:
            for opcode, payload in ws.FrameReader(self.rfile).messages():
                if opcode == ws.BINARY:
                    parsed = unpack_audio_frame(payload)
                    if parsed is not None:
                        self._messages.put(("binary", parsed))
                elif opcode == ws.TEXT:
                    try:
                        self._messages.put(("text", json.loads(payload.decode())))
                    except Exception:
                        pass
        except OSError:
            pass

    def send_hello(self) -> None:
        msg = {"kind": "hello", "engine": "webkit", "posture": "unknown",
               "devices": {"input": {"label": "loopback mic", "groupId": "in-1"},
                          "output": {"label": "loopback speaker", "groupId": "out-1"}}}
        self.sock.sendall(ws.encode_text(json.dumps(msg), mask=True))

    def send_mic_frame(self, seq: int, samples: np.ndarray) -> None:
        payload = np.asarray(samples * 32767.0, dtype="<i2").tobytes()
        raw = pack_audio_frame(AUDIO_KIND_MIC, 0, seq, payload)
        self.sock.sendall(ws.encode_frame(raw, ws.BINARY, mask=True))

    def recv(self, timeout: float = 5.0):
        try:
            return self._messages.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


CFG.STATE_STORE = True
runtime.reset()
rt = runtime.get()
relay = Relay(rt)
with tempfile.TemporaryDirectory() as _web:
    with open(os.path.join(_web, "index.html"), "w") as _f:
        _f.write("<title>vori</title>")
    srv = StateServer(rt, relay, port=0, web_root=_web)
    browser = browser_audio.BrowserAudio(srv)

    # -- the browser source drives a real Ears over the real socket -------

    browser_utterances: list[np.ndarray] = []

    def _on_browser_utterance(audio, during_output=False, ended_at=0.0,
                              futs=(), token=0, voice=None,
                              retain=None) -> None:
        browser_utterances.append(audio)

    browser_ears = Ears(
        on_utterance=_on_browser_utterance,
        is_output_active=lambda: False,
        is_busy=lambda: False,
        source=browser.source,
        coupled=False,
    )
    browser_ears.transcribe = lambda audio: ("stub", 0.9)
    browser_ears.load()
    browser_ears.start()

    client = LoopbackPageClient(srv.port)
    client.send_hello()

    time.sleep(0.1)
    for frame in script:      # the same lead-in/voiced/tail script as above
        client.send_mic_frame(0, frame)

    check("the /audio-driven browser source reaches a real Ears' utterance "
          "callback", wait_for(lambda: len(browser_utterances) == 1))
    browser_ears.stop()

    # -- the browser sink drives a real Mouth over the same real socket ----

    browser_mouth = Mouth(sink=browser.sink)
    BROWSER_SECONDS = 0.3
    browser_mouth._tts = _fake_tts(_Result(BROWSER_SECONDS))
    browser_mouth.start()
    browser_mouth.say("Testing the browser transport pair.")

    down_frames = []
    deadline = time.monotonic() + 5.0
    expected_samples = int(BROWSER_SECONDS * CFG.TTS_SAMPLE_RATE)
    got_samples = 0
    while got_samples < expected_samples and time.monotonic() < deadline:
        msg = client.recv(timeout=0.5)
        if msg is not None and msg[0] == "binary":
            kind, epoch, seq, payload = msg[1]
            down_frames.append((kind, epoch, seq, payload))
            got_samples += len(payload) // 2   # int16 LE

    check("say() reaches a real Mouth.say() -> BrowserSink.play() -> the "
          "/audio socket end to end",
          got_samples >= expected_samples)
    check("...as speech-kind frames", bool(down_frames) and
          all(f[0] == 0x02 for f in down_frames))
    check("...at 100 ms / 4800-byte frames (save a final remainder)",
          all(len(f[3]) == 4800 for f in down_frames[:-1]))
    check("...all at epoch 0 (no flush has happened yet)",
          all(f[1] == 0 for f in down_frames))

    browser_mouth.close()

    # -- flush bumps the epoch and reaches the page as a control message ---

    flush_seen: list[dict] = []
    browser.sink.play(np.zeros(4800, dtype=np.float32))
    browser.sink.flush()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not flush_seen:
        msg = client.recv(timeout=0.3)
        if msg is not None and msg[0] == "text" and msg[1].get("kind") == "flush":
            flush_seen.append(msg[1])

    check("flush() reaches the page as a flush control", bool(flush_seen))
    check("...carrying the bumped epoch",
          bool(flush_seen) and flush_seen[0].get("epoch") == 1)

    client.close()
    srv.stop()

relay.stop()
CFG.STATE_STORE = False
runtime.reset()

print()
if all(_results):
    print(f"  \033[1mthe transport seam holds: {len(_results)} checks\033[0m\n")
    sys.exit(0)
print(f"  \033[31m{_results.count(False)} of {len(_results)} checks failed\033[0m\n")
sys.exit(1)
