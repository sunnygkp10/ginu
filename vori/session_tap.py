"""Continuous whole-session microphone capture, tapped at the one point every
frame reaches regardless of source: `Ears._feed`.

WHY THIS EXISTS:
`vori/corpus_retain.py` writes per-utterance stubs, because incremental ASR
deletes each transcribed chunk out of the buffer it hands the writer, so what
lands on disk is only the closing pause — no usable clips. This module does not
fix that path — that is a
separate, un-made decision — it goes around it entirely, recording the raw
stream upstream of every chunking decision, the mute gate and the VAD.

Off by default, same discipline as `CORPUS_RETAIN` and `SAVE_AUDIO`: recording
a room continuously, for a whole session, is never a silent default.

Shape borrowed from `corpus_retain.py`: a queue.Queue plus a single lazily-
started background writer thread, so the audio callback thread — which must
never block on a disk write, an encode, or a lock that can contend — only
ever does a `queue.put`. Unlike `corpus_retain`, the writer here is stateful
across calls: one open wav per `SessionTap` (i.e. per `Ears` instance), kept
open and appended to incrementally so a multi-hour session never holds more
than one frame in memory, and closed explicitly so the wav header is valid
before the process exits. A process-wide atexit hook is the safety net for
the one path that isn't explicit — anything that skips `Ears.stop()` on the
way out.
"""
from __future__ import annotations

import atexit
import json
import os
import queue
import threading
import time
import weakref

from .config import CFG


class _Writer:
    """See `corpus_retain._Writer` — identical shape, its own thread and
    queue so a stall in one never backs up the other."""

    def __init__(self) -> None:
        self._q: "queue.Queue[object]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()

    def submit(self, job) -> None:
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="session-tap", daemon=True)
                self._thread.start()
        self._q.put(job)

    def _run(self) -> None:
        while True:
            try:
                job = self._q.get(timeout=5.0)
            except queue.Empty:
                return  # idle — submit() restarts a fresh thread if needed
            try:
                job()
            except Exception:
                pass  # a session-tap writer that can wedge a session is
                       # worse than the recording it would have made


_writer = _Writer()


def _dated_dir(base: str) -> str:
    return os.path.join(base, time.strftime("%Y-%m-%d"))


class _Recording:
    """One open wav, from its first frame to its close.

    Everything here runs on the writer thread (jobs from one `SessionTap`
    are only ever submitted to the one shared `_writer`, which drains its
    queue one job at a time), so no lock is needed between these methods.
    """

    def __init__(self, directory: str, max_bytes: int) -> None:
        self._directory = directory
        self._max_bytes = max_bytes
        self._sf = None
        self._path: str | None = None
        self._start_ts = 0.0
        self._frames_written = 0
        self._bytes_written = 0
        self._capped = False
        self._closed = False

    def _open(self) -> None:
        import soundfile as sf

        day_dir = _dated_dir(self._directory)
        os.makedirs(day_dir, exist_ok=True)
        self._start_ts = time.time()
        name = time.strftime("session-%Y%m%d-%H%M%S") + ".wav"
        self._path = os.path.join(day_dir, name)
        # FLOAT, matching corpus_retain's `sf.write(wav_path, audio, rate)`
        # on a float32 array — same subtype, so a curator moving a clip
        # between the two capture paths sees identical sample values.
        self._sf = sf.SoundFile(
            self._path, mode="w", samplerate=CFG.SAMPLE_RATE,
            channels=1, subtype="FLOAT")

    def write(self, frame) -> None:
        if self._closed:
            return
        if self._sf is None:
            try:
                self._open()
            except Exception:
                self._closed = True
                return
        if self._capped:
            return
        nbytes = frame.size * frame.itemsize
        if self._max_bytes > 0 and self._bytes_written + nbytes > self._max_bytes:
            # Stop, don't roll: rolling would mean more than one wav for a
            # session that the design (and the index row below) both
            # promise exactly one. The alternative — silently truncating a
            # long session to a short file with no sign anything is wrong —
            # is the exact bug this module exists to route around, so this
            # is loud instead: `close()` logs it, both to the index row and
            # to the screen.
            self._capped = True
            self.close()
            return
        self._sf.write(frame)
        self._frames_written += len(frame)
        self._bytes_written += nbytes

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._sf is not None:
            try:
                self._sf.close()   # writes the final, valid wav header
            except Exception:
                pass
        if self._path is None or self._frames_written == 0:
            return  # nothing was ever actually captured — no row to write
        seconds = (self._frames_written / CFG.SAMPLE_RATE
                   if CFG.SAMPLE_RATE else None)
        row = {
            "ts": round(self._start_ts, 3),
            "wav": self._path,
            "sample_rate": CFG.SAMPLE_RATE,
            "seconds": round(seconds, 3) if seconds is not None else None,
            "capped": self._capped,
        }
        index_path = os.path.join(self._directory, "session-log.jsonl")
        try:
            with open(index_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        except Exception:
            pass  # the wav landed either way; a missing index row is
                   # recoverable by re-scanning the directory
        if self._capped:
            try:
                from . import ui

                mb = self._max_bytes / (1024 * 1024)
                ui.event(
                    ui.KIND_NOTICE,
                    f"[session-tap] recording stopped at the {mb:.0f} MB "
                    f"ceiling ({seconds:.0f}s captured) — {self._path}",
                    ui.QUIET)
            except Exception:
                pass


# Every SessionTap that has ever opened a recording, so a process exit that
# skips `Ears.stop()` (a crash mid-shutdown, an interpreter exit reached some
# other way) still closes every open wav instead of leaving one with a
# header that never got its final sizes written. Weak so a SessionTap whose
# Ears has already been garbage-collected is not kept alive by this alone.
_open_taps: "weakref.WeakSet[SessionTap]" = weakref.WeakSet()


def _atexit_close_all() -> None:
    for tap in list(_open_taps):
        try:
            tap.close()
        except Exception:
            pass


atexit.register(_atexit_close_all)


class SessionTap:
    """One per `Ears` — a session's worth of continuous recording.

    `feed()` is called from `Ears._feed`, on the sounddevice callback thread
    (or the AEC helper's), for every frame regardless of mute, VAD, or
    chunking state — the tap point `corpus_retain` never sees, because it
    only gets what survives the chunker. Device changes and stream rebinds
    (`reopen_input`, `rebind_source`) don't touch this at all: frames keep
    landing here from whatever source is live, so one `SessionTap` is one
    continuous file for the session's whole life, spanning any number of
    device swaps — there is nothing to special-case.
    """

    def __init__(self) -> None:
        self._recording: _Recording | None = None
        _open_taps.add(self)

    def feed(self, frame) -> None:
        if not CFG.SESSION_TAP or CFG.INCOGNITO:
            return
        if frame is None or not frame.size:
            return
        directory = os.path.expanduser(CFG.SESSION_TAP_DIR)
        max_bytes = max(0, CFG.SESSION_TAP_MAX_MB) * 1024 * 1024

        def _job() -> None:
            if self._recording is None:
                self._recording = _Recording(directory, max_bytes)
            self._recording.write(frame)

        _writer.submit(_job)

    def current_path(self) -> str | None:
        """The wav currently open, or `None` if nothing has been written
        since this tap was last (re)started — before `close()`, or after it
        and before the next frame. Read from whatever thread asks (the
        `/recording status` command, ordinarily); at worst it is one job
        behind, the same staleness `feed()` itself tolerates.
        """
        rec = self._recording
        return rec._path if rec is not None else None

    def close(self, timeout: float = 2.0) -> None:
        """Flush and close whatever is open, blocking briefly so the wav
        header is valid before the caller — ordinarily `Ears.stop()`, on the
        session shutdown path — goes on to let the process exit. A quick
        no-op if nothing was ever opened.
        """
        done = threading.Event()

        def _job() -> None:
            if self._recording is not None:
                self._recording.close()
                self._recording = None
            done.set()

        _writer.submit(_job)
        done.wait(timeout)
