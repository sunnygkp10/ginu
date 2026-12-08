#!/usr/bin/env python3
"""remote-build-plan.md remote/14 (+15): audio over the wire, both directions.

Half one — the sink (remote/14): a bare, real `Mouth` with
`switch_sink(RemoteSink())` drives a canned waveform through `play_audio`,
over a real WebRTC connection (fake server + fake phone), and the phone's
received-audio log proves it: RMS above the floor while the tone plays, the
loud duration within tolerance of the source clip, and a `flush()`
mid-stream (via `mouth.stop()`, the barge-in path) going quiet at the phone
within the lead the chunked pacing keeps plus wire transit — the kill-time
budget the sink contract exists to protect.

Half two — the source (remote/15): a fake phone streams a spoken-word wav
(synthesised by macOS `say`, padded with real silence) over the same real
connection; a real `Ears` — Silero VAD and Whisper both live, exactly as the
plan's verify line asks — bound to a `RemoteFrameSource` produces a
transcript containing the known words. Before that, a silence-only session
proves the cadence half of the `FrameSource` contract: the browser's
always-on track means zero-frames keep arriving on schedule, so
`Ears.last_frame_at` (what the audio watchdog reads) keeps advancing through
a session where nobody says anything.

Run:  uv run scripts/test_remote_audio.py
"""
from __future__ import annotations

import asyncio
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402

from fake_phone import FakePhone  # noqa: E402
from fake_remote_server import FakeServer  # noqa: E402

from vori.config import CFG  # noqa: E402
from vori.mouth import Mouth  # noqa: E402
from vori.remote.audio import RemoteSink  # noqa: E402
from vori.remote.controller import RemoteController  # noqa: E402

# This file's FakePhone speaks the frame dialect (a `hello`, never `have`) —
# pin it explicitly now that REMOTE_STATE_CLIENT defaults on
# (config.py). Without this the Mac would wait for a `have` that never
# arrives and every check below would time out.
CFG.REMOTE_STATE_CLIENT = False

GREEN, RED, BOLD, OFF = "\033[32m", "\033[31m", "\033[1m", "\033[0m"

LOUD = 0.05     # received-frame RMS above this counts as "the tone"


def check(fails: list, cond: bool, good: str, wrong: str) -> bool:
    if cond:
        print(f"  {GREEN}✓{OFF} {good}")
    else:
        fails.append(wrong)
        print(f"  {RED}✗{OFF} {wrong}")
    return cond


def wait_for(cond, timeout: float = 20.0, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(step)
    return cond()


class PhoneLoop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self.loop.run_forever, name="fake-phone", daemon=True)
        self._thread.start()

    def run(self, coro, timeout: float = 25.0):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


def _write_secret(td: str, value: str) -> str:
    path = os.path.join(td, "remote-secret")
    with open(path, "w") as fh:
        fh.write(value)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return path


def _loud_seconds(fp: FakePhone, since: float = 0.0) -> float:
    return sum(n / 48_000 for (t, rms, n) in fp.rms_timed
               if rms > LOUD and t >= since)


def _sine(seconds: float) -> np.ndarray:
    n = int(seconds * CFG.TTS_SAMPLE_RATE)
    return (0.3 * np.sin(
        2 * np.pi * 220 * np.arange(n) / CFG.TTS_SAMPLE_RATE)
    ).astype(np.float32)


def test_sink(fails: list) -> None:
    print(f"\n{BOLD}half one — the mouth plays into the phone{OFF}\n")
    SECRET = "audio-test-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        sink = RemoteSink()
        connected = threading.Event()

        controller = RemoteController(
            base_url=srv.base_url, secret_path=secret_path, offer_poll_s=0.2)
        # The remote/16 wiring in miniature: the sink's track joins the SDP
        # in the only window it can — after the peer exists, before it
        # answers.
        controller.on_peer_built = lambda peer: peer.add_track(sink.track)
        controller.on_peer_connected = lambda peer: connected.set()

        result = controller.open(2700)
        check(fails, result.ok, "session opens", f"open() failed: {result.message}")

        phone = PhoneLoop()
        fp = FakePhone(srv.base_url)
        phone.run(fp.connect(
            token=result.pairing.token, passcode=result.pairing.passcode,
            silence=True,               # a real phone's mic track is always on;
                                        # it is also the audio m-line the sink
                                        # track rides back on
            answer_poll_interval_s=0.2, answer_giveup_s=15.0))
        check(fails, wait_for(connected.is_set),
              "peer connected with the sink track in the SDP",
              "the peer never connected")

        # A bare Mouth: no Kokoro (play_audio bypasses synthesis), just the
        # real play loop driving the real sink contract. The chunked pacing
        # path is forced on — it is the pacing the RemoteSink is specified
        # against, and the flush test below measures its lead.
        duck_speaker = CFG.DUCK_IN_SPEAKER_MODE
        CFG.DUCK_IN_SPEAKER_MODE = True
        mouth = Mouth(sink=sink)
        threading.Thread(target=mouth._play_loop, daemon=True).start()
        try:
            # -- duration: a 3 s tone arrives as ~3 s of loud audio --------
            clip = _sine(3.0)
            t0 = time.monotonic()
            mouth.play_audio(clip)
            wait_for(lambda: not mouth.is_speaking and
                     time.monotonic() - t0 > 3.0, timeout=15.0)
            time.sleep(1.0)             # let the tail cross the wire
            loud = _loud_seconds(fp)
            check(fails, loud > 0,
                  f"the phone heard the tone (loud audio: {loud:.2f}s)",
                  "the phone received no loud audio at all")
            check(fails, abs(loud - 3.0) <= 0.45,
                  f"...for the clip's own duration ({loud:.2f}s vs 3.00s, "
                  "within 15%)",
                  f"loud duration {loud:.2f}s vs expected 3.00s")

            # -- flush: stop() mid-stream goes quiet at the phone fast -----
            base = time.monotonic()
            mouth.play_audio(_sine(6.0))
            time.sleep(1.2)
            t_stop = time.monotonic()
            mouth.stop()                # the barge-in path: _stop -> sink.flush()
            time.sleep(1.5)             # watch for any late audio
            late = _loud_seconds(fp, since=t_stop + 0.45)
            played = _loud_seconds(fp, since=base)
            check(fails, played > 0.8,
                  f"the second clip was audibly under way before the stop "
                  f"({played:.2f}s heard)",
                  f"only {played:.2f}s heard before the stop — nothing to flush")
            check(fails, late == 0.0,
                  "flush(): no loud audio at the phone past the pacing lead "
                  "+ transit (~450 ms) after stop()",
                  f"{late:.2f}s of loud audio arrived after the flush window")
        finally:
            CFG.DUCK_IN_SPEAKER_MODE = duck_speaker
            mouth._closed = True
            controller.off()
            controller.stop()
            controller.wait_stopped()
            phone.run(fp.close())
            phone.stop()


SPOKEN = "the migration finished and every single test passed"
EXPECT_WORDS = ("migration", "test")


def _make_speech_wav(td: str) -> str:
    """A known spoken phrase via macOS `say`, with a second of lead-in and
    five of tail silence so the ears' noise floor settles and the endpoint
    gate has a real gap to close the turn on."""
    import subprocess
    import wave

    global SPOKEN, EXPECT_WORDS
    if shutil.which("say"):
        raw = os.path.join(td, "speech-raw.wav")
        subprocess.run(
            ["say", "-o", raw, "--data-format=LEI16@22050", SPOKEN], check=True)
    else:
        # No macOS synthesiser (Linux, Windows): a real recorded clip from
        # the committed corpus stands in, with its own transcript as the
        # known words. Same path under test either way -- phone to VAD to
        # Whisper -- only the voice differs.
        raw = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "fixtures", "audio", "a47f6c14cc0e.wav")
        SPOKEN, EXPECT_WORDS = "let me try the text mode", ("text", "mode")
    with wave.open(raw, "rb") as r:
        rate = r.getframerate()
        pcm = np.frombuffer(r.readframes(r.getnframes()), dtype=np.int16)
    lead = np.zeros(rate, dtype=np.int16)
    tail = np.zeros(rate * 5, dtype=np.int16)
    padded = os.path.join(td, "speech.wav")
    with wave.open(padded, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.concatenate([lead, pcm, tail]).tobytes())
    return padded


def test_source(fails: list) -> None:
    print(f"\n{BOLD}half two — the phone speaks into the ears{OFF}\n")
    from vori.ears import Ears
    from vori.remote.audio import RemoteFrameSource

    SECRET = "audio-source-secret"
    with tempfile.TemporaryDirectory() as td, FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        wav_path = _make_speech_wav(td)

        utterances: list[tuple[np.ndarray, tuple]] = []

        def on_utterance(audio, during_output=False, ended_at=0.0, futs=(),
                         token=0, voice=None, retain=None) -> None:
            # `audio` is only the TAIL on a chunked turn — the speech itself
            # rides the chunk futures, exactly as `_process_utterance`
            # resolves them. Keep both.
            utterances.append((audio, tuple(futs)))

        source = RemoteFrameSource()
        ears = Ears(
            on_utterance=on_utterance,
            is_output_active=lambda: False,
            is_busy=lambda: False,
            source=source,
            coupled=False,
        )
        t0 = time.monotonic()
        ears.load()                     # real Silero, real (warmed) Whisper
        print(f"        (Ears.load: {time.monotonic() - t0:.1f}s)")
        ears.start()

        controller = RemoteController(
            base_url=srv.base_url, secret_path=secret_path, offer_poll_s=0.2)
        # The remote/16 wiring in miniature, inbound half: the arriving
        # track starts the source's pump on the remote loop.
        controller.on_peer_built = \
            lambda peer: setattr(peer, "on_track", source.start)

        # -- silence first: the cadence half of the contract ---------------
        result = controller.open(2700)
        check(fails, result.ok, "session opens", f"open() failed: {result.message}")
        phone = PhoneLoop()
        fp = FakePhone(srv.base_url)
        phone.run(fp.connect(
            token=result.pairing.token, passcode=result.pairing.passcode,
            silence=True, answer_poll_interval_s=0.2, answer_giveup_s=15.0))

        check(fails, wait_for(lambda: ears.last_frame_at > 0, timeout=10.0),
              "frames reach Ears._feed from the remote source",
              "no frame ever reached the ears")
        mark = ears.last_frame_at
        time.sleep(1.0)
        advanced = ears.last_frame_at - mark
        check(fails, advanced > 0.5,
              f"a silent phone still advances last_frame_at "
              f"({advanced:.2f}s of cadence in 1s) — the watchdog reads a "
              "live path",
              f"last_frame_at advanced only {advanced:.2f}s over a 1s silence")
        check(fails, not utterances,
              "...and silence produced no utterance",
              f"silence produced {len(utterances)} utterance(s)")

        controller.off()
        phone.run(fp.close())
        phone.stop()

        # -- then the spoken wav, through a fresh session -------------------
        source2 = RemoteFrameSource()
        controller2 = RemoteController(
            base_url=srv.base_url, secret_path=secret_path, offer_poll_s=0.2)
        controller2.on_peer_built = \
            lambda peer: setattr(peer, "on_track", source2.start)
        check(fails, ears.rebind_source(source2),
              "the ears rebind to the new session's source",
              "rebind_source refused the second remote source")

        result = controller2.open(2700)
        check(fails, result.ok, "a second session opens after the first ended",
              f"open() failed: {result.message}")
        phone2 = PhoneLoop()
        fp2 = FakePhone(srv.base_url)
        phone2.run(fp2.connect(
            token=result.pairing.token, passcode=result.pairing.passcode,
            wav_path=wav_path, answer_poll_interval_s=0.2, answer_giveup_s=15.0))

        check(fails, wait_for(lambda: utterances, timeout=30.0),
              "the spoken wav produced an utterance through the real VAD",
              "no utterance closed within 30s of the wav streaming")
        if utterances:
            # The same combination `_process_utterance` performs: chunk
            # prefixes first, then the tail.
            audio, futs = utterances[0]
            prefix, _took, _samples = ears.resolve_chunks(list(futs))
            tail, _ = ears.transcribe(audio)
            words = f"{prefix} {tail}".strip().lower()
            check(fails, all(w in words for w in EXPECT_WORDS),
                  f"Whisper heard the known words back ({words!r})",
                  f"transcript {words!r} does not contain the "
                  f"known words of {SPOKEN!r}")

        ears.stop()
        controller2.off()
        controller2.stop()
        controller.stop()
        controller2.wait_stopped()
        controller.wait_stopped()
        phone2.run(fp2.close())
        phone2.stop()


def main() -> int:
    fails: list = []
    test_sink(fails)
    test_source(fails)

    print(f"\n{BOLD}summary{OFF}")
    if fails:
        print()
        for f in fails:
            print(f"  {RED}✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the mouth's audio crosses the wire, and dies when told to{OFF}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
