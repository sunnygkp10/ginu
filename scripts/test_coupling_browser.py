#!/usr/bin/env python3
"""`coupling.measure_over_seam`/`detect_over_seam` — the seam-level
coupling measurement, over any `(sink, source)` pair (design.md §4.3/§4.4).

Three things this file pins down, against fakes standing in for
`BrowserAudio` (never a real `/audio` socket — the wire itself is
`test_browser_audio.py`'s job):
  1. `measure_over_seam` plays through `.sink`, listens through
     `.source.on_audio` for the measurement window, restores whatever was
     attached before it, and reaches the same coupled/uncoupled decision
     `measure()` does from the same shape of evidence.
  2. `cached_for`/`detect_over_seam` — the seam path's cache is the same
     `coupling.json`, keyed by a string the caller supplies, and a cache
     hit costs no probe.
  3. The room floor: a probe whose baseline is too low to have
     come from a microphone at all answers "unknown" and writes nothing,
     instead of reporting a confident "uncoupled" that then lives in the
     cache forever. `phase_room_floor` carries its own red-proof.
  4. `self_check` — the seam analogue of the Mac unit's `self_check`'s
     passthrough half, over the same `(sink, source)` pair.
The session-side posture dance that used to drive these (`_reprobe_browser_posture`,
`_on_browser_hello`, `_device_key`'s browser branch, `/remeasure`'s browser
branch) was the LOCAL DESKTOP browser backend and was removed with it
(decision 0036). The helpers here stay: `BrowserFrameSource`/
`BrowserSink` remain valid transports for the remote/phone path, and a
`FrameSource`/`PlaybackSink` pair is what these functions take.

Run:  python scripts/test_coupling_browser.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_tmp = tempfile.mkdtemp(prefix="vori-coupling-browser-")
# Set before any `vori` import: `coupling._CACHE_PATH` is a module-level
# constant computed from `paths.home()` at import time (test_addressing.py's
# pattern for the same reason).
os.environ["VORI_HOME"] = os.path.join(_tmp, "home")

import numpy as np  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.state.server import AUDIO_KIND_PROBE, AUDIO_KIND_SPEECH  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


class FakeSource:
    def __init__(self) -> None:
        self.on_audio = lambda frame: None


class FakeRoom:
    """A room's own noise floor, arriving on `source` whether or not
    anything is playing.
    Not decoration. Every fixture here used to model "uncoupled" as a
    source that delivered *no frames at all*, which is the one thing a real
    microphone never does — and that is precisely the reading a dead
    capture path produces, which `coupling.RoomUnmeasurable` now refuses to
    turn into a verdict (`coupling.py`'s module docstring, entries in
    `coupling.json`). So a fixture that wants to be a quiet room has to hiss
    like one, and a fixture that wants to be a dead capture asks for `rms=0.0`
    and gets refused.

    Constant frames, so the RMS is exactly `rms` and the thresholds under
    test are compared against a number the fixture states rather than one
    it happens to generate.
    """

    def __init__(self, source: FakeSource, rms: float) -> None:
        self._source = source
        self._rms = rms
        self._stop = threading.Event()
        if rms > 0.0:
            threading.Thread(target=self._hiss, daemon=True).start()

    def _hiss(self) -> None:
        frame = np.full(CFG.VAD_FRAME, self._rms, dtype=np.float32)
        while not self._stop.is_set():
            self._source.on_audio(frame)
            time.sleep(0.01)

    def stop(self) -> None:
        self._stop.set()


class FakeSink:
    """Plays the probe by, if `coupled`, feeding loud frames back into
    whatever `on_audio` the measurement swapped in — a room that returns
    its own output. If not `coupled`, plays and sends nothing back — an
    earbud in an ear, or a quiet room. (The room's own floor comes from
    `FakeRoom` either way; this is only the *return*.)

    Also stands in for a leaky/uncancelled `self_check` probe: the same
    "feed it straight back" behaviour that reads as physical coupling to
    `measure_over_seam` reads as a canceller not engaging to `self_check`,
    which is exactly the point — both consumers apply the same ratio maths
    to the same shape of evidence."""

    def __init__(self, source: FakeSource, coupled: bool) -> None:
        self._source = source
        self._coupled = coupled
        self.plays = 0
        self.last_burst: np.ndarray | None = None
        self.last_kind: int | None = None

    def play(self, burst: np.ndarray, kind: int = AUDIO_KIND_SPEECH) -> None:
        self.plays += 1
        self.last_burst = burst
        self.last_kind = kind
        if not self._coupled:
            return

        def feed() -> None:
            loud = np.full(CFG.VAD_FRAME, 0.5, dtype=np.float32)
            time.sleep(0.05)
            for _ in range(10):
                self._source.on_audio(loud)
                time.sleep(0.02)

        threading.Thread(target=feed, daemon=True).start()

    def flush(self) -> None:
        pass


class FakeBrowser:
    """`room` is the floor the microphone reads with nothing playing. The
    default is a plausibly quiet room — an order of magnitude over
    `CFG.COUPLING_MIN_ROOM_RMS` and well under `BARGE_IN_MIN_RMS`, so it
    decides nothing by itself. `room=0.0` is a dead capture."""

    def __init__(self, coupled: bool, room: float = 2e-4) -> None:
        self.source = FakeSource()
        self.sink = FakeSink(self.source, coupled)
        self.room = FakeRoom(self.source, room)
        self.hello: dict = {}
        self.control_calls: list[dict] = []

    def control(self, msg: dict) -> None:
        self.control_calls.append(msg)


def phase_measure_over_seam() -> None:
    from vori import coupling

    browser = FakeBrowser(coupled=True)
    prev_cb = lambda frame: None  # noqa: E731
    browser.source.on_audio = prev_cb

    coupled, ratio, detail, room = coupling.measure_over_seam(browser)
    check("measure_over_seam: a simulated coupled seam reports coupled",
          coupled, True)
    check("...and reports the room floor it divided by, for the cache to keep",
          room > 0.0)
    check("...ratio clears COUPLING_PROBE_SNR", ratio >= CFG.COUPLING_PROBE_SNR)
    check("...and tags the detail string as browser-sourced",
          "[browser]" in detail)
    check("...restores the prior on_audio callback once done",
          browser.source.on_audio is prev_cb)
    want_len = round(CFG.COUPLING_PROBE_MS / 1000.0 * CFG.TTS_SAMPLE_RATE)
    check("...renders the probe at CFG.TTS_SAMPLE_RATE (PlaybackSink's rate)",
          browser.sink.last_burst is not None and browser.sink.last_burst.size, want_len)
    check("...and sends it tagged as a probe, not speech (Step 4b residual)",
          browser.sink.last_kind, AUDIO_KIND_PROBE)

    # A quiet room that returns nothing — earphones. The room still hisses;
    # that is what makes this a measurement rather than a dead capture.
    silent = FakeBrowser(coupled=False)
    coupled2, ratio2, _, room2 = coupling.measure_over_seam(silent)
    check("measure_over_seam: a real room returning nothing reports uncoupled",
          coupled2, False)
    check("...with a near-zero ratio", ratio2 < CFG.COUPLING_PROBE_SNR)
    check("...off a room floor that was plausibly a room",
          coupling.room_was_measurable(room2), True)


def phase_cache() -> None:
    from vori import coupling

    key = "Fixture Speaker#gid-out → Fixture Mic#gid-in"
    check("cached_for: a never-seen key has no cached entry",
          coupling.cached_for(key), None)

    browser = FakeBrowser(coupled=True)
    result = coupling.detect_over_seam(browser, key)
    check("detect_over_seam: a cache miss measures and returns the verdict",
          result, True)
    check("...having actually played the probe once", browser.sink.plays, 1)

    entry = coupling.cached_for(key)
    check("...and the verdict is now cached under that exact key",
          bool(entry) and entry["coupled"], True)

    would_be_uncoupled = FakeBrowser(coupled=False)
    result2 = coupling.detect_over_seam(would_be_uncoupled, key)
    check("detect_over_seam: a cache hit returns the stored verdict "
          "without measuring", result2, True)
    check("...and does not touch the sink at all",
          would_be_uncoupled.sink.plays, 0)

    result3 = coupling.detect_over_seam(would_be_uncoupled, key, force=True)
    check("detect_over_seam: force bypasses the cache and re-measures",
          result3, False)
    check("...playing the probe exactly once under force",
          would_be_uncoupled.sink.plays, 1)


def phase_room_floor() -> None:
    """The guard: a probe that heard nothing is not a verdict.

    Red-proof for the whole phase, no code edits needed — run the file with
    `VORI_COUPLING_MIN_ROOM_RMS=0`, which disarms the floor while leaving
    everything else identical. Every check below goes red and every other
    check in this file stays green, which is also a statement that the
    guard is the only thing holding them up.

    The *read* half of the same guard — an entry already on disk whose
    recorded floor is impossible — is `test_coupling.py` §3's, where the
    cache's own semantics live.
    """
    from vori import coupling

    # -- the measure path: unknown, and never written down ------------------
    capture_is_dead = FakeBrowser(coupled=False, room=0.0)
    raised = None
    try:
        coupling.measure_over_seam(capture_is_dead)
    except coupling.RoomUnmeasurable as e:
        raised = e
    check("measure_over_seam: a capture that delivers nothing refuses to "
          "answer rather than reporting uncoupled",
          isinstance(raised, coupling.RoomUnmeasurable), True)

    fresh = "Silent Probe#gid-out → Silent Probe#gid-in"
    verdict = coupling.detect_over_seam(FakeBrowser(coupled=False, room=0.0),
                                        fresh)
    check("detect_over_seam: that is unknown (None), which the session "
          "resolves to 'assume speakers'", verdict, None)
    check("...and is NOT cached — the thing that made this permanent",
          coupling.cached_for(fresh), None)
    check("...so the next launch re-probes rather than reading it back",
          fresh in coupling._load_cache(), False)

    # ...and the control: a real room still caches, both ways round.
    quiet = "Quiet Room#gid-out → Quiet Room#gid-in"
    check("detect_over_seam: a real quiet room still answers uncoupled",
          coupling.detect_over_seam(FakeBrowser(coupled=False, room=2e-4),
                                    quiet), False)
    entry = coupling.cached_for(quiet)
    check("...and is cached, with the floor it was measured from",
          bool(entry) and entry["room"] >= CFG.COUPLING_MIN_ROOM_RMS, True)

    loud = "Loud Room#gid-out → Loud Room#gid-in"
    check("...and a real coupled room still answers coupled",
          coupling.detect_over_seam(FakeBrowser(coupled=True, room=2e-4),
                                    loud), True)
    check("...cached too", bool(coupling.cached_for(loud)), True)


def phase_self_check() -> None:
    """Step 5: `coupling.self_check` — the browser-seam analogue of
    `coreaudio_vpio.self_check`'s passthrough half (darwin/audio.py), over a
    `(sink, source)` pair rather than a helper's own callback."""
    from vori import coupling

    leaky = FakeBrowser(coupled=True)
    prev_cb = leaky.source.on_audio
    ok, detail = coupling.self_check(leaky.sink, leaky.source, seconds=0.05)
    check("self_check: an uncancelled probe (fed straight back) fails",
          ok, False)
    check("...names the native-placeholder threshold in the detail",
          "placeholder" in detail)
    check("...plays through the sink tagged as a probe, not speech",
          leaky.sink.last_kind, AUDIO_KIND_PROBE)
    check("...restores the prior on_audio callback once done",
          leaky.source.on_audio is prev_cb)

    clean = FakeBrowser(coupled=False)
    ok2, detail2 = coupling.self_check(clean.sink, clean.source, seconds=0.05)
    check("self_check: a cancelled probe (nothing returned) passes", ok2, True)
    check("...and the detail is tagged [browser]", "[browser]" in detail2)


def main() -> int:
    print("\n\033[1mcoupling over the seam: measure, cache, self_check"
          "\033[0m\n")

    phase_measure_over_seam()
    phase_cache()
    phase_room_floor()
    phase_self_check()

    n = sum(1 for r in _results if not r)
    print(f"\n  {'no checks failed' if n == 0 else f'{n} FAILED'}\n")
    return 1 if n else 0


if __name__ == "__main__":
    sys.exit(main())
