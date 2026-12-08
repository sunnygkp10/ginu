"""Pair captured audio with the decision vori already logged about it.
ADR 0004 recorded, that vori keeps transcripts and not
audio, and named the one deliberate exception in advance: "a `--record`
debug flag is deferred, opt-in, post-v1." This is that flag, arriving because
of a specific need — the T0.2
fixture corpus is the yardstick every future platform's audio path gets
measured against for the life of the project, and read-aloud prosody is not
conversation prosody. Twenty scripted clips would be judging the wrong thing.
So instead of scripting a corpus, this harvests the ground truth a real
session already produces and lets a later human curation pass pick twenty
clips from it with the transcript, the endpoint timestamp and the far-end
state already attached.

Off by default, same as `SAVE_AUDIO`: recording a session's own voice is
never a silent default, only a decision someone made and can point at.

Wired into exactly two seams — `VoiceSession._drop` (every discarded
utterance, drops.py's own "unconditional, including the gates that are
right" rule) and the addressing verdict, plus the accept path beside the
existing `SAVE_AUDIO` write — because those are where the endpoint's verdict
is already final and already on its way to a JSONL row. Decision 0035
applies: the binding between a wav and its log row is a minted id, carried
into both, never a filename or a timestamp match.

## What gets written, and what does not
The audio this module receives is NOT the buffer the session hands Whisper.
On any turn long enough to be chunked, that buffer is the closing pause and
nothing else — incremental ASR deletes each transcribed piece out of it as it
goes, so a 17.9 s sentence arrived here as 4000 samples with its full
transcript attached. Clips harvested that way had a median length of a quarter
of a second. The writer was innocent: it was asked to write
4000 samples and it wrote them.

The fix is `Retained` below — a separate buffer the ears accumulate for the
length of the utterance and never cut, carried to both call sites beside
`audio` rather than instead of it. `capped` on it is the other half of that
lesson: a clip that is short because the recording ceiling stopped it says
so in its own row. Silent shortness is the failure this module has already
had once.
"""
from __future__ import annotations

import dataclasses
import json
import os
import queue
import threading
import time
import uuid

from . import clock
from .config import CFG


def new_id() -> str:
    """One id per captured utterance — decision 0035: mint once, bind by id."""
    return uuid.uuid4().hex[:12]


@dataclasses.dataclass
class Retained:
    """The whole utterance, kept for the corpus and for nothing else.

    Minted by `Ears._take_retained` at end of turn and carried through
    `on_utterance` → `_process_utterance` → `_capture_ctx` as a value
    distinct from `audio` — the same shape `voice` already established for
    the acoustic gates in August, and for the same reason: two consumers
    want two different cuts of one turn, and collapsing them into one
    buffer is what broke both times.
    `capped` means `CORPUS_RETAIN_MAX_MS` stopped the recording before the user
    stopped talking, so this clip is genuinely short and the row says so.
    """

    audio: "object"          # np.ndarray; typed loosely to keep this module
                             # importable without numpy in its own right
    capped: bool = False

    def extend(self, other: "Retained | None") -> "Retained":
        """Merge a continuation's audio onto this one, in spoken order.

        `_await_continuation` merges a follow-on utterance's text and
        seconds into the turn in flight; without this the clip keeps only
        the first segment while the transcript claims all of them, which is
        the original bug in a second location.
        """
        if other is None:
            return self
        import numpy as np

        parts = [p for p in (self.audio, other.audio) if p is not None and len(p)]
        self.audio = (np.concatenate(parts) if parts
                      else np.zeros(0, np.float32))
        self.capped = self.capped or other.capped
        return self


class _Writer:
    """A single background thread. Nothing on the audio path may wait on a
    disk write, so `capture()` only ever does a `queue.put` — the wav
    encode, the jsonl append and the prune all happen here, off-thread.

    The thread is started lazily on first use and exits when idle, rather
    than living for the session's whole lifetime doing nothing: this module
    is loaded even when the flag is off, and an idle thread is still a
    thread.
    """

    def __init__(self) -> None:
        self._q: "queue.Queue[object]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()

    def submit(self, job) -> None:
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="corpus-retain", daemon=True)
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
                pass  # a corpus writer that can wedge a session is worse
                       # than the clip it would have saved


_writer = _Writer()


def capture(
    audio,
    *,
    id: str,
    text: str,
    dropped: bool,
    reason: str,
    endpoint_ts: float,
    far_end_playing: bool,
    capped: bool = False,
) -> None:
    """Queue one segment for an off-thread wav write, paired to its log row
    by `id`. Every argument is what the endpoint path already knows at the
    moment it decides an utterance's fate — nothing here re-derives it.

    `audio` must be the WHOLE utterance — `Retained.audio`, not the tail
    buffer Whisper was handed. See the module docstring.

    Returns immediately. `audio` is handed to the writer by reference, not
    copied: nothing downstream of a finished utterance mutates its buffer in
    place, so the copy the wav encode needs happens off-thread instead of on
    the caller's.
    """
    if not CFG.CORPUS_RETAIN or CFG.INCOGNITO:
        return
    if audio is None or not len(audio):
        return
    sample_rate = CFG.SAMPLE_RATE
    directory = os.path.expanduser(CFG.CORPUS_RETAIN_DIR)
    max_bytes = max(0, CFG.CORPUS_RETAIN_MAX_MB) * 1024 * 1024
    # §7 of. `endpoint_ts` arrives on the
    # DURATION clock — it traces back to `clock.now()`, which is
    # `time.monotonic()` — and used to be written into the row straight
    # beside `ts`, which is the epoch. The two sat in one row reading
    # 191569.856 against 1790101565.409, were never comparable, and the
    # monotonic one restarts at every boot, so clips could not be ordered
    # across sessions at all. clock.py's own rule settles it: a number that
    # still means the same thing after a restart is a timestamp.
    #
    # Converted here, on the caller's thread, because this is the last point
    # where both clocks can be read close enough together for their
    # difference to be the endpoint's age and nothing else — the writer
    # thread may be seconds behind. The raw reading is kept as
    # `endpoint_mono` for anything measuring within one session.
    endpoint_wall = (clock.wall() - max(0.0, clock.now() - endpoint_ts)
                     if endpoint_ts else 0.0)

    def _job() -> None:
        _write(audio, sample_rate, directory, max_bytes,
               id=id, text=text, dropped=dropped, reason=reason,
               endpoint_ts=endpoint_wall, endpoint_mono=endpoint_ts,
               far_end_playing=far_end_playing, capped=capped)

    _writer.submit(_job)


def _dated_dir(base: str) -> str:
    return os.path.join(base, time.strftime("%Y-%m-%d"))


def _write(audio, sample_rate: int, base: str, max_bytes: int, *,
           id: str, text: str, dropped: bool, reason: str,
           endpoint_ts: float, endpoint_mono: float, far_end_playing: bool,
           capped: bool = False) -> None:
    import soundfile as sf

    day_dir = _dated_dir(base)
    os.makedirs(day_dir, exist_ok=True)
    wav_path = os.path.join(day_dir, f"{id}.wav")
    sf.write(wav_path, audio, sample_rate)

    row = {
        "id": id,
        "ts": round(time.time(), 3),
        "wav": wav_path,
        "text": text,
        "dropped": bool(dropped),
        "reason": reason,
        # Wall clock, and comparable with `ts` beside it. Rows written before
        # this change carry a monotonic value in this field instead — they are
        # the 218 stubs, and they are not orderable against these.
        "endpoint_ts": round(endpoint_ts, 3) if endpoint_ts else None,
        "endpoint_mono": round(endpoint_mono, 3) if endpoint_mono else None,
        "far_end_playing": bool(far_end_playing),
        "seconds": round(len(audio) / sample_rate, 3) if sample_rate else None,
        # True means the recording ceiling ended this clip, not the speaker.
        # A curator reading `seconds` needs to know which of the two it was.
        "capped": bool(capped),
    }
    index_path = os.path.join(base, "capture-log.jsonl")
    try:
        with open(index_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except Exception:
        pass  # the wav landed either way; a missing index row is recoverable
               # by re-scanning the directory, a missing wav is not

    _prune(base, max_bytes)


def _prune(base: str, max_bytes: int) -> None:
    """Oldest wav first, until the directory is back under the ceiling. Runs
    after every write, on the writer thread — cheap next to the encode it
    follows, and it is what keeps a week of "leave it on" from filling the
    disk.
    """
    if max_bytes <= 0 or not os.path.isdir(base):
        return
    clips = []
    total = 0
    for root, _dirs, files in os.walk(base):
        for name in files:
            if not name.endswith(".wav"):
                continue
            path = os.path.join(root, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            clips.append((st.st_mtime, st.st_size, path))
            total += st.st_size
    if total <= max_bytes:
        return
    for _mtime, size, path in sorted(clips):
        if total <= max_bytes:
            break
        try:
            os.remove(path)
            total -= size
        except OSError:
            pass
