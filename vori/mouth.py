"""Kokoro-82M, speaking. Interruptibly.

Two threads behind a small API:

  synth thread  — pulls text off a queue, runs Kokoro, pushes audio
  play  thread  — writes audio to the device in small blocks

The block-by-block write is the point. `stop()` has to cut the audio off mid-word
the instant you start talking over it (Phase 4), so playback can never be one
long blocking call.

The synthesiser itself is no longer here. Since T1.3 (platform-independence
design §1.1, §2.2) it is an inference backend —
`vori/inference/backends/tts_kokoro_torch.py` — and this module holds a
`roles.TextToSpeech` in `self._tts` where it used to hold a `KPipeline`.
Everything that is about the *sentence* rather than the model stayed: the
vocabulary respelling, the cue walk that turns word timings into character
offsets, the chunk offset accumulation, the epochs, the queues and the
three threads. `mouth.py` names no runtime.
"""
from __future__ import annotations

from . import clock, cuemarks, threadguard, ui
import os
import queue
import threading
import time
from typing import Callable, Optional

import numpy as np

from .audio_dsp import MAX_OUTPUT_GAIN, NORMALIZE_VERSION, normalize_sentence
from .config import CFG, resolve_device
from .inference import roles, select
from .speech_filter import sentences
from .storage import audio_events, paths

_BLOCK = 1024  # ~43 ms at 24 kHz — the granularity of an interruption

# How far `_push_chunked` runs ahead of real time on the chunked speaker leg.
# Its own constant, not a literal inside that loop, because it is also how far
# `played` can be ahead of what was actually heard on that leg — and
# `Mouth.cut_overrun_s` reports it to whoever resumes from `played`. Two
# copies of the number would drift.
_CHUNK_LEAD_S = 0.25


def _capped_volume() -> float:
    """CFG.OUTPUT_VOLUME, capped at MAX_OUTPUT_GAIN.

    Every place OUTPUT_VOLUME turns into an actual multiply on
    already-normalised audio (`_apply_gain`, the two `_played_gain`
    landings in `stop()`/`resume()`, and the AEC leg's whole-item path in
    `_play_loop_aec`) must use this instead of `CFG.OUTPUT_VOLUME` directly
    — a normalised block's peak never exceeds `audio_dsp.PEAK_CEILING`, and
    above `MAX_OUTPUT_GAIN` a flat multiply would push that peak past 1.0
    and hard-clip. See `audio_dsp.MAX_OUTPUT_GAIN` for why this caps rather
    than runs a second limiter."""
    return min(CFG.OUTPUT_VOLUME, MAX_OUTPUT_GAIN)

# `_plain_play_loop`'s retry cadence on a failed open. Fast at
# first — most device losses are transient (sleep, a Bluetooth
# renegotiation) and come back within a second or two — then backed off,
# because past `_OUTPUT_OPEN_BOUND` in a row it is not transient: the finding
# was a headless box with no output device at all, retried 749 times in eleven
# minutes at the fast cadence and never backing off. `_backoff_wait` still
# wakes early for a device-change notification (`reopen_output()`), so backing
# off never costs more than one missed device arrival at the fast cadence's expense.
_OUTPUT_OPEN_RETRY_S = 0.4
_OUTPUT_OPEN_BOUND = 8
_OUTPUT_OPEN_BACKOFF_S = 30.0


class _LocalAudioDisabled(RuntimeError):
    """`_run_output_stream` refuses with this when `CFG.LOCAL_AUDIO` is
    False — a declared absence of hardware, not a failed device open, so
    `_plain_play_loop` must not report or count it the way it does
    `output_open_failed`."""


class _PortAudioLoadFailed(RuntimeError):
    """`_run_output_stream` refuses with this when PortAudio itself would
    not load — a missing or wrong-architecture DLL, not a transient "no
    device right now". Like `_LocalAudioDisabled`, `_plain_play_loop` must
    not run its fast 0.4 s open-and-retry cadence against this: the device
    table isn't the problem, and hammering `import_sounddevice()` eight
    times a second waiting for a DLL to relink itself is no more useful
    than the pre-fix 749-attempt hot loop it replaces (G4)."""


class Mouth:
    def __init__(self, sink=None) -> None:
        # `sink` is the Mac's duplex unit in speaker mode. Playback must go through the
        # same process that captures, or the canceller has no reference signal
        # to subtract and speaker mode doesn't work at all.
        self.sink = sink
        #: The chosen `roles.TextToSpeech`, or None until `load()`. It is
        #: also this class's "have I loaded yet" flag, exactly as
        #: `_pipeline` was.
        self._tts = None
        self._text_q: queue.Queue[Optional[str]] = queue.Queue()
        self._audio_q: queue.Queue[Optional[np.ndarray]] = queue.Queue()
        self._stop = threading.Event()
        # Set by a play loop once it has seen `_stop` and let go of the item
        # it was playing (`_cut_sentence` written, the sink flushed). `stop()`
        # waits on this instead of a fixed sleep — see there.
        self._stop_seen = threading.Event()
        # Set = synthesis may run. Cleared by `duck()` for as long as a barge
        # confirm is in flight: the confirm's Whisper pass shares the cores
        # with Kokoro, and anything synthesised meanwhile is about to be
        # cancelled or is already queued far enough ahead.
        self._synth_go = threading.Event()
        self._synth_go.set()
        self._speaking = threading.Event()
        self._cache: dict[str, np.ndarray] = {}
        self._threads: list[threading.Thread] = []
        self._closed = False
        # Bumped on every stop() so in-flight work from before the interruption
        # can identify itself as stale and drop out.
        self._epoch = 0
        self._epoch_lock = threading.Lock()
        # Output gain, read fresh per block so a duck lands within ~43 ms
        # without stopping anything. A plain float is fine here: single
        # assignment, and a torn read isn't possible for a Python attribute.
        self._gain = 1.0
        # state/26 (R1): the speaker mute — the browser's button and the
        # phone's flip the same flag. Silence, not skip: playback timing is
        # untouched so callbacks, karaoke and salvage behave identically.
        self.muted = False
        # What the output has actually reached, which is not the same as what
        # was asked for while a ramp is in flight. Carrying it across blocks is
        # what lets a ramp longer than one block finish instead of moving the
        # click to the block boundary. See `_apply_gain`.
        self._played_gain = 1.0
        # Real, post-gain RMS of the block most recently handed to the device —
        # read by ui.py to drive the mouth of the inline face while `speaking`.
        # Post-gain deliberately: a duck should show up in the meter as
        # quieter, the same way it sounds, not vanish from the reading. Reset
        # to 0.0 the moment the queue empties or `stop()` cuts in, so the face
        # goes flat exactly when the room does.
        self.output_level = 0.0
        # What the last stop() took away, kept so a stop that turns out to have
        # been wrong can be undone. None means there is nothing to go back to.
        self._salvage: tuple[list[np.ndarray], list[str]] | None = None
        # The WHOLE sentence the player was part-way through when the stop
        # landed. Written by the play thread, read by stop() after it has
        # waited for that thread to notice. The whole sentence and not the
        # unplayed remainder, deliberately: a resume that picks up mid-word is
        # uninterpretable — you stopped listening the moment you turned away,
        # and it was already mid-sentence by the time it stopped — so resume
        # backs up to the start of the interrupted sentence and says it again.
        self._cut_sentence: np.ndarray | None = None
        # How much of the sentence being spoken was still unplayed when you cut
        # in: 1.0 means you came in on the first word, ~0.0 means you waited for
        # the full stop. Where the cut lands says something the words cannot.
        # Talking over the middle of a clause costs you something socially, so
        # you only do it holding a thought you mean to say. Waiting for the end
        # of a sentence is the shape of agreement — "yeah", "okay", "got it".
        self._cut_remaining = 0.0
        # When the last sample was handed to the device (start of the hangover).
        self._quiet_at = 0.0
        # When the first block of the current reply reached the device. This is
        # the only moment you can actually hear anything, so it's the endpoint
        # every latency measurement should be taken against.
        self._first_audio_at: float | None = None
        # When the first speakable text of the current reply was handed over for
        # synthesis. Splits the gap between the model's first token and first
        # sound into its two halves — waiting for a whole sentence to arrive,
        # and Kokoro turning that sentence into audio. They have opposite fixes
        # (release earlier vs. synthesise a smaller first chunk), so a single
        # combined number can't tell you which one to go after.
        self._first_text_queued_at: float | None = None
        # Which sentence a queued audio buffer came from, so the UI can move a
        # line from "about to be said" to "said" at the moment it becomes
        # audible. Keyed by id() rather than threading a tuple through both
        # queues, which would ripple into the salvage and ambient-bed paths for
        # a purely presentational gain.
        self._labels: dict[int, str] = {}
        # And the word clock for that sentence — (seconds, characters said by
        # then) — kept beside the label and for the same reason. See `_synth`.
        self._cues: dict[int, list[tuple[float, int]]] = {}
        # And its cue marks — (seconds, anchor id), where the page should move
        # (htmlpad §4.3) — for the few sentences that carry any. Same key,
        # same reason. `_playing_marks` is the playing item's, so its end can
        # be reported with them.
        self._marks: dict[int, list[tuple[float, str]]] = {}
        self._playing_marks: list[tuple[float, str]] | None = None
        # The sentence being played and when its first block was handed over,
        # so `playback_position` can say how far into it the voice is. None
        # between sentences, and for anything wordless (the pulse, the earcon).
        self._playing: tuple[str, float] | None = None
        # Called with the sentence, and its word clock, when its audio starts
        # playing; then with how many seconds of it were actually said. A
        # sentence carrying cue marks gets them as a third argument to both
        # (`on_item_start(text, cues, marks)`, `on_item_end(text, played,
        # marks)`); every other sentence is announced exactly as before. The
        # second half is what lets an interrupted line render as half-spoken
        # instead of whole . Ordinary
        # playback only — the ambient pulse and the earcon carry no label.
        self.on_item_start: Callable[[str, list | None], None] = \
            lambda text, cues=None: None
        self.on_item_end: Callable[[str, float], None] = lambda text, played: None
        # The bed: a slow pulse under long silences, for when there is genuinely
        # nothing left to say. It goes through the same queue as speech rather
        # than its own stream, because in speaker mode anything played outside
        # the AEC helper is a sound the canceller has no reference for — the mic
        # would hear each pulse as unexplained room audio and eventually call it
        # a barge-in. Same path as speech means it's cancelled like speech.
        self._bed_on = threading.Event()
        self._pulse: np.ndarray | None = None
        # Set to ask the play loop to drop its stream and open a new one. Used
        # when the default output device changes underneath us.
        self._reopen = threading.Event()
        self._stream_open = threading.Event()
        # Set to keep the stream down after it drops, instead of reopening
        # straight away. PortAudio's device list can only be refreshed with
        # every stream closed, so the caller needs a way to get there and stay
        # there for as long as the refresh takes.
        self._hold = threading.Event()
        self._stream_closed = threading.Event()
        self._stream_closed.set()
        # `sink` was picked once when the play thread started and never
        # rechecked, so a posture change had nothing to tell the thread that
        # matters. `switch_sink()` sets `sink` and this; whichever leg is
        # currently running (`_play_loop_aec` or the plain output loop) checks
        # it the same way it already checks `_closed`, hands off, and the
        # outer dispatcher in `_play_loop` re-reads `sink` to pick the other
        # one. `_mode_ready` is switch_sink()'s way of waiting for that
        # hand-off to actually happen rather than returning the instant it's
        # requested.
        self._mode_switch = threading.Event()
        self._mode_ready = threading.Event()
        # Set once `_plain_play_loop` has logged CFG.LOCAL_AUDIO's refusal —
        # a declared, permanent state, not a transient failure, so it is
        # told once rather than every ten seconds like `output_open_failed`.
        self._local_audio_refused_logged = False
        # Same idea, for a PortAudio load failure (G4) — logged once, not
        # on every backed-off retry.
        self._portaudio_load_error_logged = False
        # When the item now at the head of `_audio_q` started waiting, and how
        # long the item currently being played lasts. Together they answer "has
        # the queue stopped moving" without knowing why it stopped — see
        # `delivery_fault`, which is the whole reason both exist.
        self._head_since: float | None = None
        self._playing_secs = 0.0
        # The length of the item whose end `on_item_end` is reporting — read
        # it inside that call: `played` short of it means the item was cut.
        self.finished_secs: float | None = None
        # "Has the audio watchdog given up?" — wired to `AudioWatchdog.dead` by
        # the session. A hook rather than a reference because the mouth is
        # built before the watchdog is, and is used without one in tests.
        self.audio_dead: Callable[[], bool] = lambda: False

    # -- lifecycle ----------------------------------------------------------

    def load(self) -> None:
        """Pick the voice this session speaks with, then touch it.

        `require()` rather than a quiet fallback: this call refuses loudly,
        with the seam's own sentence, the moment TTS is `Absent` (ADR 0035)
        — a mouth that pretended to work would be the "proceeded with less
        than asked for" failure the whole vocabulary exists to prevent.
        The degrade lives one layer up: `VoiceSession._handle_voice_failure`
        catches exactly this refusal so the *session* still starts, text
        and all, on a machine with no speech synthesiser — this method
        itself never soft-fails.

        The touch is the same touch it always was — one short sentence,
        synthesised and thrown away, so the first real one isn't paying for
        a cold model load while you're waiting in silence. §1.1 has it
        becoming `budget.warm()`'s timed pass against a committed fixture
        clip; that is T1.6's, and until then removing it here would simply
        move a second and a half onto the first thing vori says.
        """
        self._tts = roles.require(select.use(roles.TTS), door="Mouth.load()")
        list(self._tts.synthesise("Ready.", CFG.KOKORO_VOICE, CFG.SPEECH_SPEED))

    def start(self) -> None:
        if self._tts is None:
            self.load()
        self._threads = [
            # Guarded (graceful-failure audit G7): if this loop dies
            # unhandled, `_text_q` never drains again and nothing else
            # notices — `delivery_fault()` only ever looked at `_audio_q`.
            # `threadguard.guarded` at least puts the cause on record
            # instead of the thread silently ceasing to exist.
            threading.Thread(
                target=lambda: threadguard.guarded(
                    self._synth_loop, label="mouth's synth loop"),
                daemon=True, name="mouth-synth"),
            threading.Thread(target=self._play_loop, daemon=True),
            threading.Thread(target=self._bed_loop, daemon=True),
        ]
        for t in self._threads:
            t.start()

    def close(self) -> None:
        """Stop the daemon threads and wait for them to actually exit.

        The `_closed` flag alone isn't enough: `_plain_play_loop` only checks
        it between stream opens, so a thread already inside `Pa_OpenStream`
        won't see it. If this returns before that thread has actually left
        the stream-open window, the interpreter can start finalising (and
        sounddevice's atexit handler can call `Pa_Terminate()`) while that
        thread is still mid-open, freeing PortAudio's host-API state out from
        under it — a NULL-deref segfault, not a signal we can catch. Threads
        stay daemon so a hang here can never wedge process exit; the timeout
        just bounds how long close() itself waits.
        """
        self._closed = True
        self._text_q.put(None)
        self._audio_q.put(None)
        for t in self._threads:
            t.join(timeout=2.0)

    # -- speaking -----------------------------------------------------------

    def expect_marks(self, group_text: str,
                     marks: list[tuple[int, str]]) -> "cuemarks.MarkGroup":
        """The cue marks of `group_text`, ready to ride the `say()` calls
        that speak it (htmlpad §4.2 step 4).

        `marks` are `cuemarks.take`'s (offset, id) pairs into `group_text`.
        Pass the result to every `say(part, marks=…)` that speaks a piece of
        that text, in order; each sentence the split produces takes the marks
        that fall inside it, re-based to the sentence, and `_synth_loop`
        turns those into seconds once the sentence has a word clock.

        A handle rather than a queue inside the mouth: the session is not the
        only thing that calls `say()`, and a sentence from someone else's
        text must never be searched for in this group (it would be missed,
        and the group's marks would fire on a stranger's sentence). Re-based
        at queue time, where the split happens, so nothing here waits or can
        fall out of step with the synth thread.
        """
        return cuemarks.MarkGroup(group_text, marks)

    def say(self, text: str, marks: "cuemarks.MarkGroup | None" = None) -> None:
        """Queue text. Split into sentences so audio starts sooner and an
        interruption lands on a clean boundary.

        `marks` (from `expect_marks`) gives each sentence its share of the
        group's cue marks. A sentence that cannot be found in the group gets
        all its remaining marks at its start and `page_cue_rebase_failed` is
        logged: a mark is never lost and never delays anything.

        There is deliberately no mute check here, and there still isn't one
        now that `muted` is a real output gate (state/26) and, since
        modefix2, the mode itself. Muting happens at the gain stage
        (`_apply_gain`), per block, so a mute landing mid-sentence lands
        mid-sentence and an unmute mid-sentence is audible from the next
        block on. Checking here instead would make it a queue-time
        decision, which is exactly the stale answer.
        """
        for s in sentences(text):
            if s.strip():
                if self._first_text_queued_at is None:
                    self._first_text_queued_at = clock.now()
                if marks is not None and not marks.done:
                    placed = marks.place(s)
                    if placed is None:
                        placed = marks.fail()
                        audio_events.record(
                            "page_cue_rebase_failed", chars=len(s),
                            marks=[a for _, a in placed])
                    if placed:
                        s = _Marked(s, placed)
                self._text_q.put(s)

    def say_now(self, text: str) -> None:
        """Speak a short pre-cached phrase immediately (the no-dead-air ack)."""
        audio = self._cache.get(text)
        if audio is None:
            self.say(text)
            return
        # Pre-cached, so synthesis is free — but it still has to be attributed,
        # or the split would credit the saving to the wrong stage.
        if self._first_text_queued_at is None:
            self._first_text_queued_at = clock.now()
        self._enqueue_audio(audio)

    def say_rendered(self, text: str, audio: np.ndarray,
                     cues: list[tuple[float, int]] | None = None,
                     marks: list[tuple[float, str]] | None = None) -> None:
        """Speak a sentence that was synthesised earlier (a recorded
        explainer's narration, htmlpad-design §14), through exactly the path
        a live sentence takes once `_synth_loop` is done with it.

        `audio` must already be what `render_sentence` returns — normalised,
        at CFG.TTS_SAMPLE_RATE — and `cues` that sentence's word clock.
        `marks` are the page cues already timed, (seconds into this buffer,
        anchor id), as `_synth_loop` leaves them for a live sentence; the
        recording player passes them so the page follows the narration. This
        is the tail of `_synth_loop` and nothing more: no synthesis, no
        `normalize_sentence`, no queue of its own. So the item is announced
        (`on_item_start(text, cues)`), finished (`on_item_end(text, played)`),
        ducked, stopped, salvaged and echo-referenced like any other sentence,
        and a `say()` queued after it plays after it.

        Queued as a fresh view of the buffer, never the caller's object:
        labels are keyed by `id()`, so the same array handed in twice (a
        replayed sentence) would otherwise share one label and the second
        play would go out unannounced.
        """
        buf = np.asarray(audio, dtype=np.float32).reshape(-1)
        if self._first_text_queued_at is None:
            self._first_text_queued_at = clock.now()
        self._labels[id(buf)] = text
        if cues:
            self._cues[id(buf)] = cues
        if marks:
            self._marks[id(buf)] = [(float(t), str(a)) for t, a in marks]
        self._enqueue_audio(buf)

    def play_audio(self, audio: np.ndarray) -> None:
        """Queue raw audio, bypassing synthesis (used for the earcon)."""
        self._enqueue_audio(audio)

    def _enqueue_audio(self, audio: np.ndarray) -> None:
        """Put a buffer on the play queue, and start its waiting clock.

        Every path that queues audio comes through here so `delivery_fault`
        can ask how long the head of the queue has been sitting there. Only
        the first item of a run stamps the clock: the ones behind it are not
        waiting on the device yet, they are waiting on each other, and their
        own turn at the head is stamped as they reach it (`_announce`).
        """
        if self._head_since is None:
            self._head_since = clock.now()
        self._audio_q.put(audio)

    def cached(self, text: str) -> bool:
        """Is this phrase pre-synthesised — i.e. will `say_now` be instant?

        A caller sequencing a phrase IN FRONT of already-synthesised audio
        (the resume lead-in) has to know: an uncached phrase falls back to the
        synth queue and would come out BEHIND the audio it was meant to
        introduce."""
        return text in self._cache

    def sample(self, text: str) -> np.ndarray | None:
        """Synthesise without speaking. Used to measure our own voice.

        We don't have to guess what the configured Kokoro voice sounds like —
        we can generate a sentence of it and take its pitch directly. That makes
        the voice check work with any KOKORO_VOICE, including one nobody has
        tried, without a table of hardcoded numbers to fall out of date.
        """
        if self._tts is None:
            self.load()
        return self._synth(text)[0]      # measuring pitch; the word clock is idle here

    # Synthesised phrases that survive the session, so the acknowledgements a
    # conversation leans on ("Still searching.", the reorientation openers)
    # cost zero TTS latency from the first turn of every session, not just
    # this one. Keyed by backend, then by voice — a phrase synthesised by one
    # backend must never be served once a different one is active (§2.7,
    # FR-6; decision 0010's amending line), the same way a phrase in af_heart
    # is useless the day the voice changes — and by speed inside the
    # filename, because the same text at 1.0 and 1.25 is different audio.
    _DISK_CACHE = str(paths.home() / "tts-cache")

    def _disk_path(self, text: str) -> str:
        import hashlib

        from .extensions import vocab_outbound

        # The vocabulary revision is in the key because this cache outlives
        # the session: `_synth` respells the text before Kokoro sees it, so
        # editing an entry's `spoken` changes the audio for the same text
        # at the same voice and speed. Without it, a corrected pronunciation
        # would keep playing the old clip forever — see
        # `vocab_outbound.revision`. `NORMALIZE_VERSION` is here for the
        # identical reason: a clip cached before a change to
        # `audio_dsp.normalize_sentence`'s target would otherwise keep
        # playing at the old level forever too.
        key = hashlib.sha1(
            f"{text}|{CFG.SPEECH_SPEED}|{vocab_outbound.revision()}"
            f"|n{NORMALIZE_VERSION}"
            .encode()).hexdigest()[:16]
        return os.path.join(
            self._DISK_CACHE, CFG.TTS_BACKEND, CFG.KOKORO_VOICE, f"{key}.npy")

    def prime(self, phrases: list[str]) -> None:
        """Pre-load fixed phrases so they cost nothing later.

        Disk first, synthesis as the fallback — and anything synthesised is
        written back, so each phrase is paid for once per (voice, speed) ever
        rather than once per session. Cache trouble must never cost a start:
        any failure here falls through to plain synthesis.

        The word clock is deliberately not cached alongside the audio. These
        phrases exist to cost nothing, they are two or three words long, and
        they reach the ear through `say_now`, which carries no label and so
        prints no conversation line to highlight in the first place. Storing
        a second file per phrase would buy a karaoke effect for text that
        never appears on screen, and would make a phrase behave differently
        on its first session than on every one after — see `mark_spoken`,
        which lights an unclocked line whole.
        """
        if self._tts is None:
            self.load()
        for p in phrases:
            path = self._disk_path(p)
            try:
                self._cache[p] = np.load(path)
                continue
            except Exception:
                pass                      # not cached yet, or unreadable
            audio, _ = self._synth(p)
            if audio is None:
                continue
            audio, _ = normalize_sentence(audio, CFG.TTS_SAMPLE_RATE)
            self._cache[p] = audio
            if CFG.INCOGNITO:
                continue        # state/16: warm in memory, write nothing
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                # Through a file handle, or np.save quietly appends .npy to
                # the temp name and the rename misses.
                tmp = f"{path}.tmp"
                with open(tmp, "wb") as f:
                    np.save(f, audio)
                os.replace(tmp, path)
            except Exception:
                pass                      # a read-only disk is not our problem

    def reopen_output(self, wait: float = 2.0) -> bool:
        """Drop the current output stream and open one on the new default.

        Returns once the new stream is up, so the caller can sequence this
        against the input side — PortAudio's device list is refreshed globally,
        and doing that while any stream is open is asking for trouble.
        """
        if self.sink is not None:
            return False        # an injected sink owns playback
        self._stream_open.clear()
        self._hold.clear()
        self._reopen.set()
        return self._stream_open.wait(timeout=wait)

    def close_output(self, wait: float = 2.0) -> bool:
        """Drop the current output stream and leave it down.

        The other half of reopen_output(). Refreshing PortAudio's device list
        tears down and rebuilds the library, and doing that with a stream still
        open leaves every later stream — on either side — bound to an instance
        that no longer exists. The symptom is dead air with nothing raised, so
        it has to be closed properly rather than merely reopened first.

        Returns once the stream is actually closed, not once the request is in.
        """
        if self.sink is not None:
            return False        # an injected sink owns playback
        self._hold.set()
        self._stream_closed.clear()
        self._reopen.set()
        return self._stream_closed.wait(timeout=wait)

    @property
    def output_held(self) -> bool:
        """Is the plain output leg parked by a `close_output()` nobody undid?
        The one question the wedge could not be asked. `_hold` is
        set by `close_output()` and cleared by exactly two calls, both of
        which live at the END of a rebuild — so a rebuild that dies in the
        middle leaves the speaker down for the life of the process with the
        state invisible from outside. Readable now, so a caller's `finally`
        can check what it left behind instead of assuming.
        """
        return self._hold.is_set()

    @property
    def output_live(self) -> bool:
        """Is the plain output leg's device open right now — can it be heard?
        The question nothing asked. A homecoming pointed
        `sink` at `None` — the plain leg — while that leg had never come up,
        and every check between there and the log row was a pointer
        comparison, so minutes of silence were written down as a
        successful hand-off. `_stream_open` is set ONLY after
        `open_output_stream` returns (`_run_output_stream`) and cleared the
        moment the stream is gone, so this is evidence rather than intent,
        and it costs one event read.

        False whenever a sink is injected: in that posture there is no
        PortAudio stream of ours for the flag to describe, and the sink's own
        `alive` is the question instead. `delivery_fault` reads the same pair
        the same way.
        """
        return self.sink is None and self._stream_open.is_set()

    def unhold_output(self) -> bool:
        """Release a hold that nothing else is going to release.

        The key to `close_output()` for a caller that has failed. It does not
        decide which leg should run or which device it belongs on — the
        binding already says that, and a recovery that guesses at posture is
        how a dead speaker becomes a wrong one. All this guarantees is that
        "held" is never the state a failure leaves behind.

        Returns whether there was actually a hold to release, so the caller
        can report the difference between "I repaired this" and "nothing was
        wrong".
        """
        if not self._hold.is_set():
            return False
        self._hold.clear()
        self._reopen.set()
        return True

    def switch_sink(self, sink, wait: float = 2.0) -> bool:
        """Move playback between an injected sink and a plain PortAudio stream.

        The output-side counterpart of `Ears.rebind_source` — a posture change
        needs both, and for the same reason: `reopen_output` only ever pointed
        the same *kind* of sink at a new device, because nothing needed the
        other axis before. `sink` is the new PlaybackSink (transport.py) to
        speak through — the AEC helper for a posture change, something else
        for a transport swap — or None for a plain stream on CFG.OUTPUT_DEVICE.

        The caller owns the old sink's lifecycle (stopping the duplex unit
        process, if that's what we're leaving) — this only detaches from it.
        Returns once the other leg is actually running, not once the request
        is in, so the caller can sequence this against `Ears.rebind_source`
        without a window where one side has moved and the other hasn't.
        "Actually running" is literal and was not before:
        `_mode_ready` used to be set by the dispatcher an instant before it
        called the leg, so this returned True the moment `_play_loop`
        reached the top of its `while` — whatever happened next. What
        happened next, on the day, was a PortAudio stream that would not
        open, retried every 0.4 s forever with the exception logged at a
        verbosity that was switched off. A False here now means a device
        that did not come up, and `_audio_step`'s settle-and-retry is
        waiting for exactly that.
        """
        self.sink = sink
        self._mode_ready.clear()
        self._mode_switch.set()
        # A leg parked by `close_output` sits in its hold-wait loop, which
        # checks `_hold` and `_closed` but not `_mode_switch` — so a held
        # output would never reach the hand-off and this wait would time out.
        # Switching sinks supersedes the hold: the stream being held down
        # belonged to the posture we are leaving.
        self._hold.clear()
        return self._mode_ready.wait(timeout=wait)

    def sink_settled(self, sink) -> bool:
        """Is `sink` the leg actually running right now — read without
        waiting for it.

        The same question `switch_sink()`'s return answers, for a caller
        that gave up on the wait early. A timed-out `switch_sink()` only
        means the hand-off hadn't landed by then, not that it never will —
        `_mode_ready` still gets set the moment the leg `sink` names has its
        device up, however long after the caller stopped waiting for it. A
        plain leg that loses its stream clears it again, so this stays an
        answer about now rather than a latch on the last good news.
        """
        return self.sink is sink and self._mode_ready.is_set()

    # -- the bed ------------------------------------------------------------

    def start_bed(self) -> None:
        """Begin pulsing under the silence. Idempotent."""
        if CFG.BED:
            self._bed_on.set()

    def stop_bed(self) -> None:
        """Stop pulsing. Called the instant there's anything real to say."""
        self._bed_on.clear()

    @property
    def bed_running(self) -> bool:
        return self._bed_on.is_set()

    def _make_pulse(self) -> np.ndarray:
        """A soft low swell: a single sine that fades in and back out.

        The predecessor was a percussive tick — fast decay, sharp onset — and
        however quiet it was, the transient is what the ear locks onto; it got
        described as being tapped on the head. So the design constraint here is
        no transient at all: a raised-cosine attack over the front of the pulse,
        then an exponential decay shaped to land exactly at zero, on one pure
        low tone. There is no instant at which it starts.
        """
        n = max(2, int(CFG.TTS_SAMPLE_RATE * CFG.BED_PULSE_MS / 1000))
        t = np.arange(n, dtype=np.float32) / CFG.TTS_SAMPLE_RATE
        tone = np.sin(2 * np.pi * CFG.BED_TONE_HZ * t).astype(np.float32)
        # Swell over the first 40% of the pulse, fade over the remaining 60%,
        # so the shape holds at any BED_PULSE_MS rather than only at the default.
        na = max(1, int(n * 0.4))
        nd = n - na
        env = np.empty(n, dtype=np.float32)
        env[:na] = np.sin(0.5 * np.pi * np.arange(na, dtype=np.float32) / na) ** 2
        x = np.arange(nd, dtype=np.float32) / max(nd, 1)
        # The exponential is the audible decay; the cosine term only exists to
        # take the tail to exactly zero instead of a truncated e^-3.
        env[na:] = np.exp(-3.0 * x) * (0.5 + 0.5 * np.cos(np.pi * x))
        return (tone * env * CFG.BED_GAIN).astype(np.float32)

    def _bed_loop(self) -> None:
        """One pulse per interval, but only into actual silence.

        Deliberately queue-based rather than a continuous stream: the pulse is
        short, so the worst it can ever do to a real sentence is delay it by
        one pulse length, and there is no second device, no second gain, and
        nothing to keep in sync with the ducking logic.
        """
        while not self._closed:
            if not self._bed_on.wait(timeout=0.2):
                continue
            if self._closed:
                break
            # Never pulse over speech, or into a queue that's about to speak.
            if self.is_speaking or not self._audio_q.empty():
                time.sleep(0.1)
                continue
            if self._pulse is None:
                self._pulse = self._make_pulse()
            self._enqueue_audio(self._pulse)
            # Sleep in slices so stop_bed() lands promptly rather than at the
            # end of a full interval — the bed has to disappear the moment a
            # token arrives, not a second later.
            waited = 0.0
            while waited < CFG.BED_INTERVAL_MS / 1000 and self._bed_on.is_set():
                time.sleep(0.05)
                waited += 0.05

    def _apply_gain(self, block: np.ndarray) -> np.ndarray:
        """Scale one block of output, sliding into the gain rather than jumping.

        The gain used to be read per block and multiplied flat, which means a
        duck was a step discontinuity in the waveform — 0.15 of a sample
        followed immediately by 1.0 of the next one. A step is a click. That
        was survivable while ducks were rare and deliberate; the acoustic
        trigger is now set low enough that a syllable earns one, so ducks are
        frequent and most of them are wrong, and a click on each would be a far
        worse artefact than the dip it announces. Ramping over DUCK_RAMP_MS
        makes the wrong ones inaudible, which is the whole premise of letting
        the cheap stage be twitchy.

        The ramp is carried ACROSS blocks by `_played_gain`, so a ramp longer
        than one block still completes — otherwise the discontinuity would just
        move to the block boundary.

        The target is `_capped_volume() * self._gain` — volume.py's
        instructed level, capped at `audio_dsp.MAX_OUTPUT_GAIN` (see that
        constant and `_capped_volume`), and `self._gain` carrying ONLY the
        duck (1.0 unducked, CFG.DUCK_GAIN ducked). Composing them by
        multiplication rather than letting a duck overwrite the level
        outright is the whole point: a duck is a proportional dip off
        whatever you've set volume to, not a jump to an absolute floor that
        would ignore it. Turn volume down to 0.5 and a duck lands at 0.5 *
        DUCK_GAIN, still a 6.5× drop from where you were, exactly as steep
        as it is at volume 1.0.
        """
        # state/26 (ruling R1): the real output mute. One boolean beside the
        # duck gain, same cost class; timing, karaoke callbacks and
        # stop/salvage semantics all still run — the sentence plays, silently,
        # so nothing downstream starves and unmuting mid-reply just works.
        if self.muted:
            self._played_gain = 0.0
            return np.zeros_like(block)
        target = _capped_volume() * self._gain
        start = self._played_gain
        if start == target == 1.0:
            return block
        n = len(block)
        steps = max(1, int(CFG.TTS_SAMPLE_RATE * CFG.DUCK_RAMP_MS / 1000))
        if start == target:
            self._played_gain = target
            # `np.clip` here is the same never-fires safety net it is in
            # `normalize_sentence` — `target` is already capped so that
            # `block`'s worst case (peak == PEAK_CEILING, ducked, and
            # volume at its max) lands at or just under 1.0; this only
            # catches float rounding, not a real overshoot.
            return np.clip(block * target, -1.0, 1.0)
        # How far the ramp gets within this block. A block shorter than the
        # remaining ramp lands partway and the next one carries on from there.
        span = min(n, steps)
        ramp = np.linspace(start, target, span, endpoint=True, dtype=np.float32)
        if span < n:
            ramp = np.concatenate([ramp, np.full(n - span, target, np.float32)])
        self._played_gain = target if span >= steps else float(ramp[-1])
        return np.clip(block * ramp, -1.0, 1.0)

    # `_apply_local_reply_gain` (CFG.LOCAL_REPLY_GAIN_DB) used to live here —
    # a flat per-block gain, gated on locality so `RemoteSink`'s own
    # REMOTE_REPLY_GAIN_DB never stacked with it. Both are gone: loudness is
    # now set once, per sentence, in `_synth_loop`, before the queue this
    # block came off of even exists — see `audio_dsp.normalize_sentence` and
    # its constants.

    def duck(self) -> None:
        """Drop the volume without stopping. The reversible half of barge-in.

        Called the moment the acoustic trigger fires, before we know whether you
        actually want the floor. It buys three things at once: you hear
        immediately that something registered, the reply is still recoverable if
        it was a false alarm, and the mic's echo floor falls — which makes the
        very audio we're about to transcribe cleaner.

        Logged on the actual edge only (not every redundant call while
        already ducked) through `ui.event` — the same route `_record_pause_edge`
        uses to land a durable row in `logs/machine/<day>.jsonl` — and, since
        also, a structured row in
        `logs/audio/<day>.jsonl` (`vori/storage/audio_events.py`) with the
        gain values as fields rather than folded into a sentence, so "was it
        ducked" is a query, not a re-read of the printed text. Before either
        of these, ducking left no trace anywhere: a stuck duck and a
        healthy, frequent one were indistinguishable from the outside.
        """
        if self._gain != CFG.DUCK_GAIN:
            # Said as it is: on a speaker-mode sink that takes whole
            # sentences the gain is set but nothing playing reads it, and a
            # log line claiming a dip nobody heard is how a barge-in that
            # "ducked" at five still played six and seven at full volume.
            heard = self.duck_lands
            ui.event(ui.KIND_NOTICE,
                     f"   [duck] gain {self._gain:.2g} -> {CFG.DUCK_GAIN:.2g} "
                     f"(volume {CFG.OUTPUT_VOLUME:.2g})"
                     + ("" if heard else
                        " — not applied: this sink plays whole sentences"),
                     ui.QUIET)
            audio_events.record("duck", gain_from=self._gain,
                                gain_to=CFG.DUCK_GAIN, volume=CFG.OUTPUT_VOLUME,
                                applied=heard)
        self._gain = CFG.DUCK_GAIN
        # The duck is the barge confirm being in flight; synthesis waits it
        # out (see `_synth_go`). `unduck` and `stop` release it.
        if CFG.BARGE_HOLD_SYNTH:
            self._synth_go.clear()

    def unduck(self) -> None:
        """False alarm, or you were only nodding along. Carry on at full volume.

        Logged on the edge, same as `duck()` — see there for why."""
        if self._gain != 1.0:
            ui.event(ui.KIND_NOTICE,
                     f"   [unduck] gain {self._gain:.2g} -> 1.0 "
                     f"(volume {CFG.OUTPUT_VOLUME:.2g})", ui.QUIET)
            audio_events.record("unduck", gain_from=self._gain,
                                gain_to=1.0, volume=CFG.OUTPUT_VOLUME)
        self._gain = 1.0
        self._synth_go.set()

    @property
    def is_ducked(self) -> bool:
        return self._gain < 1.0

    @property
    def _chunked_speaker_leg(self) -> bool:
        """Does the speaker-mode leg push in gain-reading chunks rather than
        whole sentences? Muted always does (see `_play_loop_aec`). Otherwise
        only with ducking on and a sink it is known to be safe on: any sink
        with DUCK_IN_SPEAKER_MODE, or one that declares `chunked_duck` — the
        Windows duplex stream, whose queue is ours and whose `flush()` is
        exact (CFG.DUCK_ON_WASAPI)."""
        if self.muted:
            return True
        if not CFG.DUCK_ON_BARGE_IN:
            return False
        return CFG.DUCK_IN_SPEAKER_MODE or (
            CFG.DUCK_ON_WASAPI and bool(getattr(self.sink, "chunked_duck", False)))

    @property
    def duck_lands(self) -> bool:
        """Will a `duck()` now actually lower what is heard? The plain leg
        reads the gain every block; the speaker leg only when chunked."""
        return self.sink is None or self._chunked_speaker_leg

    @property
    def cut_overrun_s(self) -> float:
        """How far `played` (in `on_item_end`) can run ahead of what was
        actually heard, on the leg in use right now.

        0.0 on the plain leg (it counts blocks written, one block of slop)
        and on the whole-sentence speaker leg (it counts wall clock against
        the item). The chunked speaker leg reports what it has pushed, which
        is up to `_CHUNK_LEAD_S` ahead of the room. Someone resuming a cut
        item from `played` backs up by this much so nothing is skipped
        (htmlpad-design §14.6, D5). Read-only; changes nothing.
        """
        if self.sink is not None and self._chunked_speaker_leg:
            return _CHUNK_LEAD_S
        return 0.0

    @property
    def cut_remaining(self) -> float:
        """Fraction of the last-spoken sentence that you talked over.

        Only meaningful straight after a `stop()`. Read it there rather than
        holding on to it — the next reply overwrites it.
        """
        return self._cut_remaining

    def stop(self, salvage: bool = False) -> None:
        """Cut playback dead and bin everything queued. Called on barge-in.

        With `salvage`, "bin" becomes "set aside": the queues and the whole
        sentence being played are kept so `resume()` can put them back if the
        interruption turns out not to have been one. The stop itself is
        identical either way — you hear it stop instantly, as you should.
        """
        # You're talking, so nothing is waiting on us any more — and a pulse
        # that arrived after the stop would be the last thing heard, reading as
        # the system carrying on regardless.
        self._bed_on.clear()
        self._cut_sentence = None
        # Cleared, not preserved: if the play loop sets nothing in the next
        # 60 ms then nothing was mid-flight, which is itself the answer — you
        # came in on a gap between sentences.
        self._cut_remaining = 0.0
        with self._epoch_lock:
            self._epoch += 1
        self._stop_seen.clear()
        self._stop.set()
        # Pulses are not part of the reply, so they must not come back with it.
        audio_left = [a for a in _drain(self._audio_q) if a is not self._pulse]
        # Anything dropped here is never going to be spoken, so its label is
        # dead weight — and left behind it would leak for the whole session.
        for a in audio_left:
            self._labels.pop(id(a), None)
            self._cues.pop(id(a), None)
            self._marks.pop(id(a), None)
        text_left = _drain(self._text_q)
        # Drained behind the play loop's back, so nothing will reach
        # `_announce` to clear this. A stale stamp left here would make the
        # next sentence queued look as though it had already been waiting for
        # however long ago the stop was.
        self._head_since = None
        # Let the play loop observe the flag and abandon its current block.
        # It says when it has (`_stop_seen`), which mid-sentence is one block
        # or one wait-step, not the 60 ms this used to sleep every time. The
        # 60 ms stays as the ceiling: between sentences nothing acknowledges,
        # and a loop that took an item off the queue just before the drain
        # above needs that long to reach its first `_stop` check.
        self._stop_seen.wait(0.06)
        self._stop.clear()
        if salvage:
            cut = self._cut_sentence
            if cut is not None and len(cut):
                audio_left.insert(0, cut)
            self._salvage = (audio_left, text_left) if (audio_left or text_left) else None
        else:
            self._salvage = None
        self._cut_sentence = None
        self._quiet_at = clock.now()
        self._speaking.clear()
        self.output_level = 0.0
        # The next reply starts unducked at whatever CFG.OUTPUT_VOLUME
        # currently is, whatever happened to this one — and starts there
        # outright rather than ramping into it, since nothing is playing to
        # ramp from. `_played_gain` has to land on the same value `_gain`
        # will target next block (`_capped_volume() * 1.0` — `_apply_gain`
        # computes the same capped value, not raw OUTPUT_VOLUME), or the
        # first block of the next reply would audibly ramp from 1.0 to a
        # volume you'd turned down (or, above MAX_OUTPUT_GAIN, ramp DOWN
        # from an uncapped value _apply_gain would never actually target,
        # clipping for the length of that spurious ramp).
        self._gain = 1.0
        self._played_gain = _capped_volume()
        self._synth_go.set()

    def resume(self) -> bool:
        """Undo the last salvaged stop. True if there was anything to say.

        Order matters: the audio queue holds sentences already synthesised, which
        came before the text still waiting for synthesis. Requeue audio first or
        the reply comes back with its sentences swapped.

        The synth thread's in-flight item is not recovered — it saw the epoch
        bump and dropped out. That loses at most the one sentence that was being
        synthesised when you cut in.
        """
        saved = self._salvage
        self._salvage = None
        if not saved:
            return False
        audio_left, text_left = saved
        for a in audio_left:
            self._enqueue_audio(a)
        for t in text_left:
            self._text_q.put(t)
        # Same reasoning as stop()'s reset: unducked, at whatever volume is
        # currently set, landed on directly rather than ramped into.
        self._gain = 1.0
        self._played_gain = _capped_volume()
        return True

    def drop_salvage(self) -> None:
        """The interruption was real. Nothing to go back to."""
        self._salvage = None

    @property
    def has_salvage(self) -> bool:
        return self._salvage is not None

    @property
    def is_speaking(self) -> bool:
        """True from the moment text is queued until the room is actually quiet.

        Deliberately includes the queues, not just the device. Between two
        sentences the player is momentarily idle while the synth thread works —
        if that gap read as "not speaking", the barge-in gate would drop back to
        the low threshold mid-reply and room noise could trip it.

        It also holds for OUTPUT_HANGOVER_MS after the last block is written.
        Handing the final block to the device is not the same as the sound
        stopping: the device has it buffered and the room has a tail. On
        speakers, that gap is exactly long enough to record the end of its own
        sentence and feed it back as your next turn.
        """
        if (
            self._speaking.is_set()
            or not self._audio_q.empty()
            or not self._text_q.empty()
        ):
            return True
        return (clock.now() - self._quiet_at) < (CFG.OUTPUT_HANGOVER_MS / 1000)

    # How much slop to allow on top of the playing item's own duration before
    # calling the queue stalled. The head of the queue is legitimately waiting
    # out whatever is in front of it, and that is already in the budget, so
    # this only covers scheduling: the 0.2 s queue poll, the chunked leg's
    # 0.25 s lead, a block of device buffer, the 60 ms a stop takes to settle.
    # Under a second, all told. Three is picked to be embarrassingly safe
    # against an ordinary hiccup — a device settling, a first block that takes
    # its time — because a false positive costs one reply printed instead of
    # spoken, while the failure this exists to catch costs many replies and
    # minutes of silence. Late and certain beats early and twitchy.
    _STALL_MARGIN_S = 3.0

    def is_delivering(self) -> bool:
        """Is anything said now actually going to be heard?
        The question the transcript has to ask before it forecasts a sentence
        instead of committing it. In voice mode a reply only reaches the
        screen when the play loop announces it (`_announce`), so a mouth that
        never plays is a mouth that never renders the output
        leg was parked by a `close_output()` whose matching reopen never ran,
        twenty-five replies queued invisibly, and vori had no way to say so
        because saying it was itself a spoken sentence.

        False is not a claim that the speaker is broken; it is a refusal to
        assume it is working. Being wrong costs a reply printed rather than
        spoken, which is the cheap direction.
        """
        return not self.delivery_fault()

    def delivery_fault(self) -> str:
        """Why speech would not be heard right now — "" when it would be.

        Four symptoms, cheapest first. The first three are specific states we
        know are fatal to playback; the fourth is the general one, and the
        only one that would have caught a wedged queue on its own: whatever the
        reason, the queue has stopped moving. Deliberately says nothing about
        `muted` — a muted speaker is silent because it was asked to be, and
        the sentence still travels the whole pipeline and announces itself.
        The string is a reason for the machine channel, not for the user: the line
        the user sees says one thing in plain words. Never raises — a mouth that
        cannot answer this question must not be the reason a reply is lost.
        """
        if self._closed:
            return "the mouth is closed"
        if self._hold.is_set():
            # Exactly: `close_output()` sets this and only
            # `reopen_output()` / `switch_sink()` clear it, both of which live
            # downstream of wherever that rebuild stopped.
            return "the output stream is held down"
        if self.sink is None and not self._stream_open.is_set():
            # Plain leg only. With a sink injected (speaker mode, a remote
            # transport, the browser) there is no PortAudio stream of ours to
            # be open, and this flag is never set in the first place.
            return "no output stream is open"
        try:
            if self.audio_dead():
                return "the audio watchdog gave up"
        except Exception:
            pass
        # Corroboration, never the whole answer. A wedged process can have no
        # watchdog thread in it at all: an object
        # nobody is ticking reads healthy forever, which is exactly why the
        # check below has to stand on its own evidence rather than on anyone
        # else's flag.
        waited = self._head_wait()
        if waited > self._playing_secs + self._STALL_MARGIN_S:
            return f"the play queue has not moved for {waited:.0f}s"
        return ""

    def _head_wait(self) -> float:
        """How long the item at the head of the play queue has been waiting.

        The age of the head rather than the time since the last dequeue: an
        idle mouth has not dequeued anything for minutes and is perfectly
        healthy, and the sentence handed to it a moment ago deserves the
        0.2 s the loop takes to notice it, not a verdict.
        """
        if self._audio_q.empty():
            self._head_since = None
            return 0.0
        since = self._head_since
        if since is None:
            # A put that raced a dequeue, or a queue refilled by a path that
            # went round `_enqueue_audio`. Start the clock here rather than
            # inheriting a stale one: an unknown age is not an old age.
            self._head_since = since = clock.now()
        return clock.now() - since

    @property
    def silent_for(self) -> float:
        """Seconds since our own audio left the room. `inf` if it never has.

        The companion to `is_speaking`, and the number the echo gate needs.
        `is_speaking` answers "are we audible right now", which is a yes/no
        that expires at OUTPUT_HANGOVER_MS; past that it says "no" with equal
        confidence a hundred milliseconds later and an hour later. Those are
        not the same claim to the gate deciding whether a captured clip could
        be an echo of ours — one is a reverb tail, the other is a room in
        which we have not made a sound since lunch.

        `inf` rather than a large number when nothing has ever played, because
        a caller comparing this against a window should get the honest answer
        (there is no echo of a thing we never said) rather than one that
        depends on how long the process has been up.
        """
        if self.is_speaking:
            return 0.0
        if self._quiet_at <= 0.0:
            return float("inf")
        return clock.now() - self._quiet_at

    def mark_turn_start(self) -> None:
        """Start timing a new reply. The next block to reach the device is the
        first sound of it."""
        self._first_audio_at = None
        self._first_text_queued_at = None

    @property
    def first_audio_at(self) -> float | None:
        """Wall-clock time the current reply first became audible, or None."""
        return self._first_audio_at

    @property
    def first_text_queued_at(self) -> float | None:
        """Wall-clock time the current reply's first sentence went to synthesis."""
        return self._first_text_queued_at

    def wait_until_quiet(self, timeout: float = 300.0) -> bool:
        """Block until everything queued has been spoken."""
        deadline = clock.now() + timeout
        while clock.now() < deadline:
            if not self.is_speaking:
                return True
            time.sleep(0.05)
        return False

    # -- internals ----------------------------------------------------------

    def _current_epoch(self) -> int:
        with self._epoch_lock:
            return self._epoch

    # Past this, a single token is being spelled out rather than said, and the
    # highlight crawls it character by character instead of lighting it whole
    # — see `_synth`. Picked off what the predictor actually reports rather
    # than guessed: at SPEECH_SPEED 1.2 the longest ordinary words measured
    # ~0.6 s (a word ending a sentence carries its trailing fall), while
    # `session.py:1446` and `~/.vori/tts-cache` came back as single tokens of
    # 2.6 s and 2.3 s. One second sits clear of the first group with room for
    # a slower speech speed and well under the second.
    _SPELLED_OUT_S = 1.0

    def render_sample(self, text: str, voice: str) -> np.ndarray | None:
        """The finished, normalised clip for `text` in a named voice — nothing
        is queued or played. None when the voice isn't loaded, or on failure.
        Blocking: the caller caches (vori/voice_samples.py)."""
        if self._tts is None or self._closed:
            return None
        try:
            parts = [chunk.audio for chunk in self._tts.synthesise(
                text, voice, CFG.SPEECH_SPEED)]
            if not parts:
                return None
            audio, _ = normalize_sentence(
                np.concatenate(parts), CFG.TTS_SAMPLE_RATE)
            return audio
        except Exception:
            return None

    def render_sentence(
        self, text: str,
    ) -> tuple[np.ndarray, list[tuple[float, int]]] | None:
        """One sentence, synthesised and normalised exactly as `_synth_loop`
        would before queueing it — same voice, speed, respelling and word
        clock — but queued nowhere. The pair is what `say_rendered` takes
        back later, so a recording renders ahead of time and still plays as
        Ginu speaking (htmlpad-design §14, D2: the configured voice).

        Safe on a thread other than the synth thread, on `say_sample`'s
        precedent: `_synth` touches no mouth state but the backend. Not
        epoch-checked, because nothing here is about to be played. None when
        the mouth is closed, has no backend, or the backend produced no
        audio; a backend exception propagates, so the render job that called
        this can say why rather than ship a silent gap.
        """
        if self._tts is None or self._closed:
            return None
        audio, cues = self._synth(text)
        if audio is None:
            return None
        audio, _ = normalize_sentence(audio, CFG.TTS_SAMPLE_RATE)
        return audio, cues

    def say_sample(self, text: str, voice: str) -> bool:
        """One sentence in a NAMED voice, for the settings screen's play
        buttons (state/33) — a preview, never a commitment: CFG.KOKORO_VOICE
        is untouched. Synthesised on its own short-lived thread, queued as
        raw audio like the bed and the earcon, so no label bookkeeping and
        no race with the live voice's per-sentence CFG read."""
        if self._tts is None or self._closed:
            return False

        def _go() -> None:
            try:
                parts = [chunk.audio for chunk in self._tts.synthesise(
                    text, voice, CFG.SPEECH_SPEED)]
                if parts:
                    audio, _ = normalize_sentence(
                        np.concatenate(parts), CFG.TTS_SAMPLE_RATE)
                    self._enqueue_audio(audio)
            except Exception:
                pass    # an unpronounceable sample is a shrug, not a fault

        threading.Thread(target=_go, name="voice-sample", daemon=True).start()
        return True

    def _synth(self, text: str) -> tuple[np.ndarray | None, list[tuple[float, int]]]:
        """Synthesise one sentence, and keep the word clock the backend
        throws in.

        Each `Synthesis` carries the words it said alongside the audio,
        chunk-relative, with the times the model's own duration predictor
        produced — real timings, not an estimate from word length. This loop
        used to unpack `(_, _, audio)` and drop them on the floor; the
        karaoke highlight is built out of nothing but what was being
        dropped. A backend with no clock at all yields `words=None` (FR-5)
        and this loop falls straight through to the whole-line fallback
        below, which is the degrade it already implemented.

        They come back as cues — (seconds, characters of `text` said by
        then) — so the renderer slices a string and never has to know what a
        phoneme is. Offsets are found by walking `text` forward: Kokoro
        normalises its graphemes, so a token that can't be located is
        skipped rather than allowed to move the cursor backwards. An empty
        list means no clock came back, and the caller falls back to lighting
        the whole line at once.

        The vocabulary's pronunciation respelling (task 49) is applied HERE
        and only here, to `spoken` — the copy the pipeline is handed. `text`
        stays exactly as the caller wrote it, because it is simultaneously
        the string on screen and the string these cues index into; putting
        "vor-ee" into it would show the user a misspelling and light the
        wrong characters. A respelled token then fails to match during the
        forward walk, which needs no new handling: it lands in `pending`
        and `_flush_pending` crawls its measured span across the characters
        of the original word.
        """
        assert self._tts is not None
        from .extensions import vocab_outbound

        spoken = vocab_outbound.respell(text)
        chunks: list[np.ndarray] = []
        cues: list[tuple[float, int]] = []
        cursor = 0          # how far into `text` the tokens have been matched
        offset = 0.0        # seconds of audio already concatenated ahead of this
        lower = text.lower()
        # Tokens Kokoro normalised past recognition ("18.00" spoken as
        # "eighteen", units, abbreviations) used to be skipped outright —
        # the highlight stood still through them, then leapt at the next
        # matchable word (drift report, heavy in this app's
        # diction). Their TIMINGS are still real even when their text is
        # unmappable, so unmatched tokens accumulate here and the next
        # anchor spreads the skipped characters across their measured span.
        pending: list[tuple[float, float]] = []

        def _flush_pending(upto: int, anchor_s: float) -> None:
            nonlocal cursor
            if upto <= cursor:
                pending.clear()
                return
            n = upto - cursor
            if pending:
                t0 = pending[0][0]
                t1 = max(anchor_s, pending[-1][1], t0 + 1e-3)
                for k in range(n):
                    cues.append((t0 + (t1 - t0) * k / n, cursor + k + 1))
            # no pending timings (plain whitespace between two matched
            # words): advance silently — the next word's own cue covers
            # the gap, and an extra cue here is just noise
            cursor = upto
            pending.clear()

        for chunk in self._tts.synthesise(
            spoken, CFG.KOKORO_VOICE, CFG.SPEECH_SPEED
        ):
            arr = chunk.audio
            for timing in chunk.words or ():
                start, word = timing.start_s, timing.text
                abs_start = offset + float(start)
                # `end_s or start` — a backend that timed the start but not
                # the end says so with None (and Kokoro sometimes with 0.0);
                # both mean "light it at its start". §2.2 keeps the raw
                # value below the seam so this line stays the one that
                # decides what it means.
                abs_end = offset + float(timing.end_s or start)
                at = text.find(word, cursor)
                if at < 0:      # case drift ("Vori" ↔ "vori")
                    at = lower.find(word.lower(), cursor)
                if at < 0:      # punctuation grown or shed by normalisation
                    bare = word.strip(".,;:!?—-()[]'\"")
                    if len(bare) >= 2:
                        at = lower.find(bare.lower(), cursor)
                        if at >= 0:
                            word = bare
                if at < 0:
                    pending.append((abs_start, abs_end))
                    continue
                # everything between the last anchor and this word was said
                # during the pending (unmappable) tokens — crawl it through
                # their span instead of jumping over it
                _flush_pending(at, abs_start)
                cursor = at + len(word)
                span = abs_end - abs_start
                if span <= self._SPELLED_OUT_S or len(word) < 2:
                    # Timed against the start of the word, not its end: a word
                    # lights as it begins to be said, which is what makes the
                    # colour track the voice rather than trail it.
                    cues.append((abs_start, cursor))
                    continue
                # A token this long isn't a word, it's `session.py:1446` or a
                # date — one token to Kokoro, several seconds out loud. Lighting
                # it whole on its first syllable and then standing still for the
                # rest is the one place word granularity visibly lies, so the
                # highlight crawls it instead, across the span the model itself
                # predicted for it.
                for k in range(len(word)):
                    cues.append((abs_start + span * k / len(word),
                                 at + k + 1))
            chunks.append(arr)
            offset += len(arr) / CFG.TTS_SAMPLE_RATE
        if not chunks:
            return None, []
        # a tail the anchors never reached (trailing normalised tokens)
        # still finishes with the audio, so the line completes instead of
        # freezing partial. With no clock at all (no cues, no timed
        # tokens) return empty and let the caller light the whole line —
        # one cue at the very end would keep it faint until the last
        # instant, which is worse than the honest fallback.
        if cues or pending:
            _flush_pending(len(text), offset)
        return np.concatenate(chunks), cues

    def _announce(self, item) -> None:
        """Tell whoever is listening that this sentence just became audible."""
        # The queue just advanced, which is the one event `delivery_fault`
        # watches for. Whatever is behind this item starts waiting now — it is
        # waiting on this item's playback, which is why its duration is kept
        # here as the budget that wait is allowed.
        self._head_since = None if self._audio_q.empty() else clock.now()
        try:
            self._playing_secs = len(item) / CFG.TTS_SAMPLE_RATE
        except TypeError:
            self._playing_secs = 0.0
        text = self._labels.pop(id(item), None)
        cues = self._cues.pop(id(item), None)
        marks = self._marks.pop(id(item), None)
        self._playing_marks = marks if text is not None else None
        if text is None:
            # A bed pulse or an earcon. Cleared rather than left alone, or the
            # position of the last real sentence would keep being reported
            # while something wordless is playing over it.
            self._playing = None
            return
        self._playing = (text, clock.now())
        try:
            if marks:
                self.on_item_start(text, cues, marks)
            else:
                self.on_item_start(text, cues)
        except Exception:
            pass                         # a listener must never stop playback

    def _finish(self, played: float) -> None:
        """...and that it is over, with how much of it was actually said.

        `played` is seconds handed to the device, so an interruption reports
        where it landed rather than the length of the sentence. Fires exactly
        once per announced item — from the play loop's `finally`, so a stop,
        an exception and a clean end all close the line out.
        """
        # Nothing is playing now, so nothing behind it is entitled to wait on
        # a playing item's duration any more (`delivery_fault`). Reset above
        # the wordless early-return below: a bed pulse ends too. Its length
        # stays readable as `finished_secs` while the end is reported, so a
        # listener can tell a sentence played out from one cut short.
        self.finished_secs = self._playing_secs
        self._playing_secs = 0.0
        playing, self._playing = self._playing, None
        marks, self._playing_marks = self._playing_marks, None
        if playing is None:
            return
        try:
            if marks:
                self.on_item_end(playing[0], played, marks)
            else:
                self.on_item_end(playing[0], played)
        except Exception:
            pass

    @property
    def playback_position(self) -> float | None:
        """Seconds into the sentence currently being spoken, or None.

        Wall clock from the moment its first block was handed over, not a
        count of samples the device has actually converted: playback is a
        blocking write into a small buffer, so the two differ by that buffer
        and nothing else. What this drives is a highlight one word wide; the
        buffer is one block.
        """
        playing = self._playing
        return None if playing is None else clock.now() - playing[1]

    def _synth_loop(self) -> None:
        while not self._closed:
            item = self._text_q.get()
            if item is None:
                break
            # Held while a barge confirm is in flight (`duck`), bounded so a
            # duck nobody released can never silence the voice for good.
            if not self._synth_go.is_set():
                self._synth_go.wait(CFG.BARGE_SYNTH_HOLD_MAX_MS / 1000)
            epoch = self._current_epoch()
            try:
                audio, cues = self._synth(item)
            except Exception as e:
                if CFG.DEBUG:
                    ui.event("error", f"[mouth] synth failed: {e}", ui.DEBUG)
                continue
            # If we were interrupted while synthesising, this audio is stale.
            if audio is None or epoch != self._current_epoch():
                continue
            # The one place loudness gets set (fix 3) — upstream of every sink,
            # per whole sentence, replacing REMOTE_REPLY_GAIN_DB and LOCAL_REPLY_GAIN_DB
            # so the two can never stack again. `/volume` (CFG.OUTPUT_VOLUME)
            # is untouched here: it's applied later, per block, in
            # `_apply_gain` — the listener's knob, after normalisation.
            audio, level = normalize_sentence(audio, CFG.TTS_SAMPLE_RATE)
            audio_events.record(
                "utterance_level", chars=len(item),
                pre_peak=level["pre_peak"], pre_rms=level["pre_rms"],
                post_peak=level["post_peak"], post_rms=level["post_rms"],
                reduction_db=level["reduction_db"])
            placed = getattr(item, "marks", None)
            self._labels[id(audio)] = str(item)
            if cues:
                self._cues[id(audio)] = cues
            if placed:
                # §4.3: each mark at the cue of the first character after
                # it; a mark after the last word at the sentence's end.
                self._marks[id(audio)] = cuemarks.mark_times(
                    cues, placed, len(audio) / CFG.TTS_SAMPLE_RATE)
            self._enqueue_audio(audio)

    def _play_loop(self) -> None:
        """Dispatch to whichever leg `sink` currently names, and hand off
        between them when `switch_sink()` asks.

        Each leg (`_play_loop_aec`, `_plain_play_loop`) runs until the session
        closes or `_mode_switch` fires, then returns here. `_mode_ready` is
        NOT set here: each leg sets it once its own device is actually up.
        It used to be set on this line, before dispatching — and the
        docstring said, candidly, "the leg it names is about to run, not
        merely about to be asked to". But "about to run" is not "its device
        opened", and that difference was a `switch_sink(None)`
        that returned True in 0.176 s onto a PortAudio stream which never
        opened at all, and a homecoming that reported success. Moving it into
        the
        legs is what makes `switch_sink`'s bool and `sink_settled()` mean
        "the leg is running", and it hands `_audio_step`'s existing
        settle-and-retry machinery a failure it could never see before.
        """
        while not self._closed:
            self._mode_switch.clear()
            if self.sink is not None:
                self._play_loop_aec()
            else:
                self._plain_play_loop()

    def _plain_play_loop(self) -> None:
        """Own the plain PortAudio output leg until closed, told to reopen
        onto a new device, or told by `switch_sink()` to hand off to the AEC
        helper instead.

        Reopened rather than held for the process lifetime. A stream survives
        its device disappearing — it keeps accepting writes and plays them
        nowhere — so the only way back is to open a new one against whatever
        the default is now.

        This leg, and not `_play_loop`, is what declares itself ready — see
        `_run_output_stream`. A loop spent failing to open a device is a
        `switch_sink` that has not landed, and must read as one.
        """
        fails = 0
        told_at = 0.0
        while not self._closed and self.sink is None and not self._mode_switch.is_set():
            try:
                self._run_output_stream()
                fails = 0
            except _LocalAudioDisabled:
                if not self._local_audio_refused_logged:
                    self._local_audio_refused_logged = True
                    try:
                        from .platform.audio import NO_LOCAL_AUDIO_REASON
                        from .remote import log as remote_log
                        remote_log.event("local_audio_disabled", side="output",
                                         reason=NO_LOCAL_AUDIO_REASON)
                    except Exception:
                        pass    # reporting the declared absence must not be
                                # what stops this leg noticing a mode switch
                time.sleep(0.4)
            except _PortAudioLoadFailed as e:
                # A load failure is not a device that might reappear next
                # tick — retrying it at `_OUTPUT_OPEN_RETRY_S` (0.4 s) is
                # the exact hot loop G4 exists to stop. Told once, on disk,
                # then this leg idles at the same backed-off cadence a
                # persistently missing device already uses, rather than a
                # cadence built for a transient loss.
                if not self._portaudio_load_error_logged:
                    self._portaudio_load_error_logged = True
                    ui.event(ui.KIND_NOTICE, f"   {e}", ui.QUIET)
                    try:
                        from .remote import log as remote_log
                        remote_log.event("portaudio_load_failed",
                                         side="output", reason=str(e))
                    except Exception:
                        pass    # reporting the load failure must not be
                                # what stops this leg noticing a mode switch
                self._backoff_wait(_OUTPUT_OPEN_BACKOFF_S)
            except Exception as e:
                # ON DISK, not at DEBUG behind a flag that is off. This is
                # the single line that would have explained a dead speaker in
                # ten seconds and it did not exist anywhere:
                # `grep -c "output stream failed"` over both of the
                # logs returned 0 while the speaker was dead for several
                # minutes. Rate-limited rather than written
                # on every retry, because the retry is every 0.4 s and
                # forever — the first failure is the interesting one, and a
                # continuing failure needs a heartbeat, not a flood.
                fails += 1
                now = clock.now()
                if fails == 1 or now - told_at >= 10.0:
                    told_at = now
                    try:
                        from .remote import log as remote_log
                        remote_log.event(
                            "output_open_failed", consecutive=fails,
                            device=getattr(self, "_out_attempted",
                                           str(CFG.OUTPUT_DEVICE)),
                            error=f"{type(e).__name__}: {e}")
                    except Exception:
                        pass    # reporting a dead speaker must not be what
                                # kills the thread trying to revive it
                if fails == _OUTPUT_OPEN_BOUND:
                    # Said once, crossing into the backed-off cadence — not
                    # every retry from here on, which is exactly the flood
                    # the rate limit above already exists to avoid.
                    try:
                        from .remote import log as remote_log
                        remote_log.event(
                            "output_open_backoff", after=fails,
                            backoff_s=_OUTPUT_OPEN_BACKOFF_S)
                    except Exception:
                        pass
                    ui.event(
                        ui.KIND_NOTICE,
                        f"   no output device after {fails} attempts — "
                        f"backing off; will retry when one appears", ui.QUIET)
                if CFG.DEBUG:
                    ui.event("error", f"[mouth] output stream failed: {e}", ui.DEBUG)
                self._backoff_wait(_OUTPUT_OPEN_BACKOFF_S
                                   if fails >= _OUTPUT_OPEN_BOUND
                                   else _OUTPUT_OPEN_RETRY_S)
            # The stream is closed by here either way — the `with` in
            # _run_output_stream has exited, or opening it never succeeded.
            # `_mode_ready` goes with it: from here the leg is between
            # streams, and `sink_settled()` must not say otherwise.
            self._stream_open.clear()
            self._mode_ready.clear()
            self._stream_closed.set()
            while self._hold.is_set() and not self._closed:
                time.sleep(0.02)
            if self._closed or self.sink is not None or self._mode_switch.is_set():
                break
            if self._reopen.is_set():
                self._reopen.clear()
                continue
            time.sleep(0.2)

    def _backoff_wait(self, seconds: float) -> None:
        """`time.sleep(seconds)`, but checked in short ticks against exactly
        what `_plain_play_loop`'s own while-condition and reopen check
        already watch for — closing, a `switch_sink()` mode change, or
        `_reopen` (a device-change notification, or `reopen_output()`) — so
        backing off all the way to `_OUTPUT_OPEN_BACKOFF_S` never costs a
        30 s delay closing the session, or noticing a device that just
        came back.
        """
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._closed or self._mode_switch.is_set() or self._reopen.is_set():
                return
            time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))

    def _run_output_stream(self) -> None:
        if not CFG.LOCAL_AUDIO:
            # ADR 0035's refusal shape, not §2.3's retry-forever one: a box
            # declared to have no local audio hardware refuses immediately,
            # without ever importing `legacy_audio_index` or touching
            # PortAudio (bullet 2).
            from .platform.audio import NO_LOCAL_AUDIO_REASON
            raise _LocalAudioDisabled(NO_LOCAL_AUDIO_REASON)

        from .platform import legacy_audio_index

        # Known ahead of time, on machines that can even answer the
        # question, rather than found out from whatever `sd.OutputStream`
        # throws when there is nothing to open — the finding was
        # a plain `PortAudioError: Error querying device -1`, retried 749
        # times in eleven minutes with no bound on this leg at all.
        out_spec, self._out_attempted = legacy_audio_index.leg_spec(
            CFG.OUTPUT_DEVICE, want_input=False)
        if not legacy_audio_index.has_output_device(out_spec):
            # Same two-reasons-behind-one-`False` split ears.py's `start()`
            # already makes (G4): PortAudio itself never loaded, or it
            # loaded fine and there just isn't a device.
            load_err = legacy_audio_index.load_error()
            if load_err is not None:
                raise _PortAudioLoadFailed(
                    f"PortAudio could not load: {load_err}")
            raise RuntimeError("no default output device")

        with legacy_audio_index.open_output_stream(
            samplerate=CFG.TTS_SAMPLE_RATE, blocksize=_BLOCK,
            device=resolve_device(out_spec, want_input=False,
                                  fallback=True),
        ) as stream:
            # The device is open. THIS is the moment the plain leg is
            # running, and both flags say so from here: `_stream_open` for
            # `output_live` and the delivery-fault check, `_mode_ready` for
            # `switch_sink()`'s return and `sink_settled()`. Anything set
            # earlier is a promise about a device nobody has asked yet.
            self._stream_open.set()
            self._mode_ready.set()
            while (
                not self._closed
                and not self._reopen.is_set()
                and not self._mode_switch.is_set()
            ):
                try:
                    item = self._audio_q.get(timeout=0.2)
                except queue.Empty:
                    continue
                if item is None:
                    self._closed = True
                    break
                self._speaking.set()
                self._announce(item)
                # A bed pulse is not the reply becoming audible. Letting it set
                # this would report first-audio latency as ~0 on exactly the
                # slow turns the bed exists for, the opposite of useful.
                if self._first_audio_at is None and item is not self._pulse:
                    self._first_audio_at = clock.now()
                played = len(item) / CFG.TTS_SAMPLE_RATE
                try:
                    for i in range(0, len(item), _BLOCK):
                        if self._stop.is_set():
                            # Hand the WHOLE sentence to stop(), which is
                            # waiting out its 60 ms for exactly this — a
                            # resume replays it from the start, never from
                            # the word the cut happened to land inside.
                            self._cut_sentence = item
                            self._cut_remaining = (len(item) - i) / max(1, len(item))
                            # Where the highlight has to freeze. Measured in
                            # samples already written rather than wall clock,
                            # because this is the number that answers "how
                            # much did the user actually hear".
                            played = i / CFG.TTS_SAMPLE_RATE
                            self._stop_seen.set()
                            break
                        block = item[i:i + _BLOCK]
                        if len(block) < _BLOCK:
                            block = np.pad(block, (0, _BLOCK - len(block)))
                        # Read the gain per block, not per item — a duck has to
                        # land mid-sentence to be worth anything.
                        block = self._apply_gain(block)
                        self.output_level = float(np.sqrt(np.mean(block.astype(np.float32) ** 2)))
                        stream.write(block.reshape(-1, 1))
                except Exception as e:
                    if CFG.DEBUG:
                        ui.event("error", f"[mouth] playback error: {e}", ui.DEBUG)
                finally:
                    if self._stop.is_set():
                        self._stop_seen.set()
                    self._finish(played)
                    if self._audio_q.empty():
                        self._quiet_at = clock.now()
                        self._speaking.clear()
                        self.output_level = 0.0


    def _play_loop_aec(self) -> None:
        """Speaker mode. The helper owns the device, so we hand it audio and it
        tells us nothing back — we time the playback ourselves to keep
        is_speaking honest for the barge-in gate.

        Polls the queue rather than blocking on it, purely so an idle leg
        still notices `_mode_switch` — `switch_sink()` can be called between
        replies, when there is nothing to `get()`.

        Declares itself ready here, which is this leg's equivalent of the
        plain leg's open device: there is no PortAudio stream of ours to
        wait for, because the sink was opened by whoever handed it to us.
        Whether THAT is alive is a question about the sink and is asked of
        the sink — `Session._local_audio_live` reads `aec.alive`, and every
        `play()` into a dead helper is discarded in silence, which is why
        nobody may infer it from here."""
        self._mode_ready.set()
        while not self._closed and self.sink is not None and not self._mode_switch.is_set():
            try:
                item = self._audio_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                self._closed = True
                break
            self._speaking.set()
            self._announce(item)
            if self._first_audio_at is None and item is not self._pulse:
                self._first_audio_at = clock.now()
            played = len(item) / CFG.TTS_SAMPLE_RATE
            try:
                if self._chunked_speaker_leg:
                    # Muted routes down the chunked leg too: it's the only AEC
                    # path that re-reads the gain (`_apply_gain`, per ~100 ms
                    # chunk) so a mute pressed mid-sentence lands within one
                    # chunk instead of waiting for the next queued item. The
                    # duck-in-speaker-mode risk this branch was guarded against
                    # doesn't transfer here — while muted the chunks are
                    # silence by construction, so there is no reply to eat.
                    # And the Windows duplex sink always takes this leg (its
                    # `chunked_duck`): there the duck is real, not a log line.
                    played = self._push_chunked(item)
                else:
                    # This leg hands the helper the whole item in one shot and
                    # deliberately skips `_apply_gain` — DUCK_IN_SPEAKER_MODE
                    # off means an untested duck must never reach a coupled
                    # built-in speaker/mic pair (see the branch above and
                    # config.py's DUCK_IN_SPEAKER_MODE), and `duck()` says so
                    # in its log line. But CFG.OUTPUT_VOLUME
                    # is not a duck: it is the level you set, and skipping it
                    # here would make `/volume` silently do nothing on
                    # exactly the speaker this leg exists for — and this is
                    # also the leg the remote phone sink rides (RemoteSink,
                    # switch_sink()), so this is the flat multiply that was
                    # hard-clipping at OUTPUT_VOLUME 2.0. So volume alone
                    # applies, flat, capped the same way `_apply_gain` caps it
                    # (`_capped_volume`, `audio_dsp.MAX_OUTPUT_GAIN`) — no
                    # ramp, since a whole-item level change only ever lands on
                    # a sentence boundary, where there's nothing playing to
                    # click against.
                    vol = _capped_volume()
                    to_play = item if vol == 1.0 else np.clip(
                        item * vol, -1.0, 1.0).astype(np.float32)
                    self.sink.play(to_play)
                    # Hold `is_speaking` for as long as the audio actually lasts,
                    # checking often so stop() still cuts in fast. This leg hands
                    # the helper the whole item in one call, unlike `_push_chunked`,
                    # so it never gets a per-chunk write to read a level from —
                    # `output_level` sat wherever the last item left it, which is
                    # why the ambient meter (and the terminal's inline face) went
                    # flat while speaking with duck-in-speaker-mode off. Sampling
                    # the slice of `to_play` (post-volume, same reason
                    # `output_level` is always post-gain) under the elapsed
                    # position each wait-step gives it a real reading without
                    # touching playback timing.
                    rate = CFG.TTS_SAMPLE_RATE
                    total = len(item) / rate
                    remaining = total
                    while remaining > 0 and not self._stop.is_set():
                        if self.muted:
                            # Mute landed while this item was already past the
                            # gain check (unmuted at the top of the loop) —
                            # silence it now rather than finishing aloud.
                            self.sink.flush()
                            break
                        step = min(0.05, remaining)
                        pos = int((total - remaining) * rate)
                        window = to_play[pos:pos + int(rate * step)]
                        if len(window):
                            self.output_level = float(
                                np.sqrt(np.mean(window.astype(np.float32) ** 2)))
                        time.sleep(step)
                        remaining -= step
                    # Whatever is left unplayed is what the user didn't hear — the
                    # same freeze the plain leg takes from its block index.
                    played = len(item) / CFG.TTS_SAMPLE_RATE - max(0.0, remaining)
                if self._stop.is_set():
                    self.sink.flush()
                    self._stop_seen.set()
            except Exception as e:
                if CFG.DEBUG:
                    ui.event("error", f"[mouth] aec playback error: {e}", ui.DEBUG)
            finally:
                self._finish(played)
                if self._audio_q.empty():
                    self._quiet_at = clock.now()
                    self._speaking.clear()
                    self.output_level = 0.0


    def _push_chunked(self, item: np.ndarray) -> float:
        """Speaker mode, ducking enabled: hand the helper small chunks instead
        of the whole item. Returns the seconds of it actually pushed.

        The helper owns the device and takes whatever we give it, so pushing a
        whole sentence at once means the gain is fixed for that sentence and a
        duck can't land until the next one. Pushing in chunks fixes that, but
        only if we also pace the pushes — otherwise they all arrive instantly
        and we're back where we started.

        So we stay a fixed `lead` ahead of real time: far enough that the helper
        never starves and you hear no gaps, close enough that a duck is audible
        within that lead. It also keeps the same wall-clock timing the previous
        version relied on, so `is_speaking` stays honest for the barge-in gate.
        """
        rate = CFG.TTS_SAMPLE_RATE
        chunk = max(_BLOCK, int(rate * 0.1))   # ~100 ms per push
        lead = _CHUNK_LEAD_S                    # seconds of audio to stay ahead
        started = clock.now()
        pushed = 0.0

        for i in range(0, len(item), chunk):
            if self._stop.is_set():
                # What we've pushed is already inside the helper and gets
                # flushed; the salvage is the whole sentence, replayed from
                # its start if the stop turns out to have been wrong.
                self._cut_sentence = item
                self._cut_remaining = (len(item) - i) / max(1, len(item))
                return i / rate
            part = self._apply_gain(item[i:i + chunk])
            self.output_level = float(np.sqrt(np.mean(part.astype(np.float32) ** 2))) if len(part) else 0.0
            self.sink.play(part)
            pushed += len(part) / rate
            # Don't run further ahead than `lead`, or the gain we just read
            # would be stale by the time this audio is actually audible.
            while not self._stop.is_set() and (pushed - (clock.now() - started)) > lead:
                time.sleep(0.02)

        # Everything is handed over; hold `is_speaking` until it has actually
        # finished playing out.
        while not self._stop.is_set():
            left = pushed - (clock.now() - started)
            if left <= 0:
                break
            time.sleep(min(0.05, left))
        return pushed


class _Marked(str):
    """A queued sentence that carries cue marks: (offset, id) pairs into
    itself. A `str` in every other respect, so the synth queue, the salvage
    and `resume()` move it unchanged; only `_synth_loop` asks for `marks`.
    Built only for the rare sentence with a mark, so an ordinary reply's
    queue holds the same plain strings it always did."""

    marks: list[tuple[int, str]]

    def __new__(cls, text: str, marks: list[tuple[int, str]]) -> "_Marked":
        obj = super().__new__(cls, text)
        obj.marks = list(marks)
        return obj


def _drain(q: queue.Queue) -> list:
    """Empty the queue and hand back what was in it, in order, so a stop can be
    undone. `None` sentinels are shutdown markers and are not returned."""
    items = []
    try:
        while True:
            item = q.get_nowait()
            if item is None:
                # Shutdown marker. Put it back or the loop waiting on this queue
                # never learns it should exit.
                q.put(None)
                break
            items.append(item)
    except queue.Empty:
        pass
    return items
