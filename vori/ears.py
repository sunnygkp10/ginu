"""Mic in, text out. And the mic never closes.

The stream runs continuously for the whole session — including while Kokoro is
talking. That's what makes barge-in possible; muting the mic during playback is
the classic mistake that kills it.

Turn-end is NOT a silence measurement. It used to be, and that is the single
thing in this file most worth understanding, because two apparently unrelated
faults turned out to be the same bug wearing different clothes:

  - talk slowly, with pauses mid-thought, and it decides you have finished and
    starts replying over you;
  - to interrupt a reply you have to shout, and even then it takes a moment.
One acoustic threshold — loudness plus silence duration — was answering two
different questions: "has the user finished their turn" and "is the user
interrupting me". Tuning it to stop cutting the user off necessarily made it
deaf to barge-in, and tuning it for barge-in cut them off; the config history
is a decade of moving one number back and forth between two settings, both
correct for one case. They were never going to reconcile, because sound cannot
answer either question. The WORDS can, and they are already here — the rolling
tail publishes an agreed partial transcript every ASR_TAIL_MS, while the user
is still talking.

So both halves now read words instead of levels:
  - **End of turn** asks `endpoint.endpoint_state` of the live partial. A
    sentence that reads unfinished holds the turn open well past the ordinary
    floor, bounded by a multiple of it rather than a flat number (so a slow
    evening buys more patience without a fixed ceiling silently becoming too
    short); one that reads finished fires SOONER than the old fixed gate.
    Silence only opens the question — how much silence is the floor, and the
    floor is measured from the user's own speech (`rhythm.py`) rather than picked,
    because how long a person pauses depends on their state in the moment and
    no constant tracks that.
  - **Barge-in** is two stages with very different bars. Crossing the acoustic
    trigger buys a DUCK — reversible, cheap, abandoned within ~200 ms if no
    speech follows — so its bar is low enough for a syllable. Actually stopping
    the reply waits for `classify_barge` to read what was said.
"""
from __future__ import annotations

from . import (asr_artifacts, clock, corpus_retain, drops, endpoint, floor,
               owner, rhythm, session_tap, turn_model, ui)
import collections
import concurrent.futures
import threading
import time
import traceback
from typing import Callable, Optional

import numpy as np

from .config import CFG, resolve_device
from .inference import budget, roles, select
from .wall import Wall


class CaptureUnavailable(RuntimeError):
    """`Ears.start()`'s refusal shape when no capture stream can be opened —
    no default input device, a `WasapiUnavailable`/`PortAudioError` from
    the backend, or anything else `sd.InputStream(...)` can throw.
    Caught by `VoiceSession._start_ears`, which degrades to `no_ears` the
    same way a failed `Ears.load()` already does (ADR 0035) — the
    alternative is an unhandled exception on the main thread, mid
    onboarding, on a box with no working microphone (a headless
    Windows Server with no audio hardware at all).
    `retryable` separates the two shapes. False: the platform says there is
    no input device, or PortAudio never loaded — nothing to try again. True:
    a device was there and opening it failed a PortAudio
    device table gone stale under an AirPods renegotiation (`'!obj'`,
    -9986). The models are fine and the next refreshed table usually opens,
    so the session keeps the `Ears` and retries (`start_unbound`)."""

    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


def _correct_vocab(text: str, site: str) -> str:
    """The vocabulary correction map (task 48), guarded. Imported lazily and
    swallowed whole on failure for the same reason `Ears._initial_prompt`
    does it: a vault that cannot be read is a vocabulary problem, and a
    vocabulary problem must never be able to stop transcription."""
    try:
        from .extensions import vocab_inbound

        return vocab_inbound.correct(text, site=site)
    except Exception:
        return text


def _fast_path_ok(partial: str) -> bool:
    """Does this live partial still look like a short, complete floor bid?

    Both conditions must hold, for `Ears.turn_floor_state`'s INTERRUPT and
    ANSWERING withdrawal clause:

      (a) at most `TURN_AWAIT_MAX_WORDS` words;
      (b) `endpoint.endpoint_state` does not read the words as dangling.
    Word count alone missed the logged failure: "Oh, okay, so" is three
    words, and the old test was `words > 3`, so it stayed on the fast path
    and was cut off 500ms later against a learned floor of 1459ms. A
    DURATION term was tried instead of (b) and killed on the data — the 1-2
    word duration distribution is unimodal, thinking-shaped fillers are
    FASTER than genuine bids at every percentile, and it predicts a cut-off
    at only AUC 0.560 (95% CI [0.451, 0.665], spans 0.5). `endpoint_state`
    clears 0.5 (AUC 0.650) because it is already computed at this exact
    point, on text that had to be transcribed anyway, and was being thrown
    away.

    An empty partial is not evidence either way, the same way
    `_end_of_turn_frames` treats it: ASR has not caught up yet for plenty of
    genuine one-word bids, and treating silence-so-far as "dangling" would
    punish exactly the fast utterances this exists to protect.
    """
    words = partial.split()
    if len(words) > max(1, CFG.TURN_AWAIT_MAX_WORDS):
        return False
    if not (CFG.SEMANTIC_ENDPOINT and CFG.SEMANTIC_ENDPOINT_LIVE):
        return True
    if not partial.strip():
        return True
    return endpoint.endpoint_state(partial) != "dangling"


class Ears:
    def __init__(
        self,
        on_utterance: Callable[..., None],
        on_speech_start: Callable[[], None] | None = None,
        is_output_active: Callable[[], bool] | None = None,
        on_barge_in: Callable[[], None] | None = None,
        is_busy: Callable[[], bool] | None = None,
        source=None,
        on_barge_candidate: Callable[[], None] | None = None,
        on_barge_cancel: Callable[[], None] | None = None,
        classify_barge: Callable[[str], str] | None = None,
        in_continuation: Callable[[], bool] | None = None,
        is_own_voice: Callable[[np.ndarray], bool] | None = None,
        on_chunk: Callable[[str], None] | None = None,
        awaiting_answer: Callable[[], bool] | None = None,
        named_only: Callable[[], bool] | None = None,
        speaker_gate: Callable[[np.ndarray, float],
                               tuple[bool, float, str]] | None = None,
        coupled: bool = False,
        on_spoke_over: Callable[[], None] | None = None,
        may_cut_early: Callable[[], bool] | None = None,
        on_barge_retract: Callable[[str, str], None] | None = None,
    ):
        # `source` is the Mac's duplex unit in speaker mode. When set, we don't open our
        # own input stream — audio arrives from the helper with the echo already
        # removed, so the rest of this class is unchanged.
        self.source = source
        # …with one thing that is not unchanged, and it is the reason `coupled`
        # is a parameter rather than something this class works out for itself.
        # Our own measurement reads the audio AFTER the helper has cancelled the
        # echo, so in speaker mode it sees a clean signal and concludes there is
        # no speaker in the room — the one setup where that answer is most
        # wrong. The caller ran the probe before the canceller existed and knows
        # better, so it says so here.
        #
        # It still matters after cancellation: Apple's canceller leaves residual,
        # which is the whole reason BARGE_IN_VAD_THRESHOLD was raised to 0.78 in
        # the first place. Cancelled is not absent.
        self._coupled_default = coupled
        self.on_utterance = on_utterance
        # Partial transcript of the utterance in progress, published as each
        # piece lands. Accumulated rather than emitted piecewise: a listener
        # wants "what have they said so far", not "what was the last fragment".
        self.on_chunk = on_chunk
        self._heard = ""
        # The same partial, kept as a plain string for the listen thread to
        # read. `on_chunk` is a callback into the UI and may not be attached at
        # all; the end-of-turn gate needs the text on every frame of a silence
        # run, cannot afford a lock there, and must not depend on whether
        # anybody happens to be watching. A str attribute is written and read
        # atomically under the GIL, so the reader sees either the old partial or
        # the new one and never a torn value — which is all the consistency a
        # completeness test needs.
        self._partial_snapshot = ""
        # Words in that partial, when the count last grew, and when the
        # utterance opened — the three readings `live_words` hands the
        # session's reply hold. Stamped on growth only: the partial can shrink
        # by a word when a chunk's real text replaces its bridge, and that is
        # not the user saying anything new.
        self._live_word_count = 0
        self._live_words_at = 0.0
        self._capture_opened_at = 0.0
        # The reply hold's VOICE evidence (`voice_evidence`), which is what
        # lets it tell a wedged capture from a long one. When the listen loop
        # last took a frame at all (0.0 = it never ran); when this capture
        # last carried a voiced frame; how many voiced frames it has carried,
        # and how many of those it had when the word count last grew.
        self._frame_seen_at = 0.0
        self._utt_voiced_at = 0.0
        self._utt_voiced_frames = 0
        self._voiced_at_words = 0
        # Withdrawn by `turn_floor_state` when INTERRUPT/ANSWERING has no
        # partial to judge yet — see there. Read by `floor_frames` and
        # `_prosody_gate` so a direct call (as the tests make) gets the
        # ordinary accelerated floor unless something has said otherwise.
        self._floor_accelerate = True
        # The live estimate of how long the user pauses, which is where the
        # end-of-turn floor comes from. Owned here because this is the layer
        # that can see the raw gaps; settled by the session, which is the layer
        # that knows whether the utterance was really the user's. See rhythm.py.
        self.rhythm = rhythm.Rhythm()
        # The absolute half of the prosody gate's hard wall, measured the
        # same way the floor is (design §2.12.5). Owned here for the same
        # reason `rhythm` is: this is the only layer that can see how much
        # silence a firing actually cost, and the only one that computes
        # both halves of the `max()` the wall is made of. See wall.py.
        self.wall = Wall()
        # Prosodic endpointing: asked once per pause candidate whether the
        # pause SOUNDED finished, and allowed only to veto a commit. Owned
        # here because the ask needs the raw utterance audio, which no other
        # layer holds. See turn_model.py for what it can and cannot do.
        self.turn_model = turn_model.TurnModel()
        # T1.6's adapted ASR cadence — `None` until `load()` runs `budget.warm()`,
        # at which point `_listen_loop` reads it instead of `CFG.ASR_TAIL_MS` /
        # `CFG.ASR_TAIL` / `CFG.ASR_CHUNK_MIN_MS` directly. Never mutated after
        # `load()` sets it, and never written back into `CFG` (design §2.9).
        self._cadence: budget.Cadence | None = None
        self._pass_samples: collections.deque[float] = collections.deque(
            maxlen=self._PASS_SAMPLES)
        self._pass_lock = threading.Lock()
        # The last ~8 s of the utterance in flight, kept for the model. A
        # separate ring rather than `captured` because incremental ASR eats
        # `captured` at every chunk cut, and the model wants the utterance's
        # end regardless of what Whisper has already been handed. ~0.5 MB at
        # full length; cleared with the utterance.
        self._turn_tail: collections.deque[np.ndarray] = collections.deque(
            maxlen=CFG.frames_for_ms(8000))
        # The WHOLE utterance, for the recording flags and for nothing else.
        # The third buffer of the same audio, and it earns the place: none of
        # the other two is the utterance. `captured` is only what Whisper has
        # not been handed yet — incremental ASR deletes each transcribed piece
        # out of it — and `_turn_tail` above is the last eight seconds,
        # trimmed for the voiceprint and cleared at every barge. Writing the
        # corpus from `captured` gave 218 clips with a median length of a
        # quarter of a second, each carrying the full transcript of a sentence
        # that is not in the file.
        #
        # Filled only while `_retain_on`, which `_retain_begin` sets from the
        # recording flags at each speech start. Off — the default, and every
        # ordinary session — this costs one attribute read per frame and no
        # memory at all. See `_retain_frame` for the ceiling.
        self._retain: list[np.ndarray] = []
        self._retain_on = False
        self._retain_n = 0
        self._retain_cap = 0
        self._retain_capped = False
        # The pause in flight has been asked about; cleared by the next voiced
        # frame. `_asked_at_floor` says WHICH question was asked, because a
        # pause can be worth asking about twice — once early, on a clock the
        # words shortened, and once when the silence reaches the real floor.
        # See `_prosody_gate`.
        self._asked_this_pause = False
        self._asked_at_floor = False
        # How far into THIS pause the last veto landed, in frames, or 0 for a
        # pause nothing has vetoed yet. The wall's dead-air measurement is
        # the distance from here to the firing — the part of the silence that
        # produced no evidence — so it has to be a per-pause figure rather
        # than the per-utterance `_first_veto_at` beside it. See wall.py.
        self._last_veto_silence = 0
        #: The resumption offered at this utterance's first voiced frame,
        #: settled when the utterance survives the door. 0 for "not one".
        self._wall_resume_token = 0
        # Vetoes this utterance. At SMART_TURN_VETO_CAP the gate stands down.
        self._veto_streak = 0
        # When this utterance's FIRST veto landed, and the last confident one.
        # The first bounds the hold in wall-clock (the cap counts vetoes and
        # the wall measures one continuous silence — neither of them noticed a
        # 22-second hold made of three separate pauses). The second is the
        # hysteresis memory: a confident "unfinished" seconds ago is evidence
        # against a marginal "finished" now, and throwing it away is what let
        # 0.0164 become 0.5098 in 2.4 s and speak over the user.
        self._first_veto_at = 0.0
        self._confident_veto_at = 0.0
        # Which floor state the utterance in flight is in, recomputed every
        # frame and published for the log lines. See floor.py.
        self._floor_state = floor.LEADING
        self.on_speech_start = on_speech_start or (lambda: None)
        self.is_output_active = is_output_active or (lambda: False)
        # "Busy" is broader than "speaking": it also covers the model working
        # silently through tool calls. Interrupting is a deliberate act either
        # way, so it faces the same strict gate in both cases. Without this,
        # investigation time was a window where nothing could interrupt.
        self.is_busy = is_busy or is_output_active or (lambda: False)
        # Is the mic named-only right now — wake word admitted, everything
        # else discarded? Asked of the session's mic gate, because it is a
        # question about the MICROPHONE. It used to read `CFG.MUTE`, which
        # by the end meant "the speaker is off": with the mic reopened for
        # dictation into a muted speaker, that answered yes and quietly
        # left barge-in disabled for a mic that was fully live (modeone).
        self.named_only = named_only or (lambda: False)
        self.on_barge_in = on_barge_in or (lambda: None)
        # The acoustic trigger no longer decides anything on its own. It ducks
        # (candidate), we transcribe what you said, and the classifier says
        # whether that was noise, you nodding along, or a real interruption.
        self.on_barge_candidate = on_barge_candidate or (lambda: None)
        self.on_barge_cancel = on_barge_cancel or (lambda: None)
        self.classify_barge = classify_barge or (lambda text: "speech")
        # Asked at the trigger, before anything audible happens. The classifier
        # above can only compare words, and words arrive late and mangled; this
        # compares the voice itself, on audio we already hold. It abstains when
        # unsure, so a False here means "not provably us", not "definitely you".
        self.is_own_voice = is_own_voice or (lambda audio: False)
        # A reply became audible over an utterance the user opened in a gap, and they
        # are still talking over it: yield (`_listen_loop`, "spoken over").
        # Falls back to the barge handler, which is the same stop.
        self.on_spoke_over = on_spoke_over or self.on_barge_in
        # Cut on acoustic evidence, and let the words undo it (the barge-lag
        # diagnosis). Asked at the end of the confirm window: may
        # the reply stop NOW, before Whisper has read the clip? The session
        # says yes only where the OS canceller is verified active and the
        # timbre guard had no suspicion of our own voice — everywhere else the
        # stop waits on the words, as it always has. False by default.
        self.may_cut_early = may_cut_early or (lambda: False)
        # ...and the undo: the words came back echo, a nod or noise after the
        # reply was already cut. The provisional utterance has been discarded
        # by the time this is called with (decision, text); the session puts
        # the reply back through its salvage.
        self.on_barge_retract = on_barge_retract or (lambda decision, text: None)
        # The classification in flight for an early cut, if any. Polled by the
        # listen loop on every frame of the provisional utterance it opened.
        self._barge_verdict: concurrent.futures.Future | None = None
        self._barge_pool: concurrent.futures.ThreadPoolExecutor | None = None
        # The STT the barge classification uses, when the backend offers a
        # cheaper one (`barge_variant`); set by `load()` once it is warm.
        self._barge_whisper = None
        self._barge_lock = threading.Lock()
        # True for a moment after a turn is sent — it started answering while you
        # were still talking, so what arrives next is the rest of your sentence
        # rather than an interruption. The session owns the clock; all this class
        # does is drop every bar while the answer is yes.
        self.in_continuation = in_continuation or (lambda: False)
        # Have we asked the user a closed question and not had the answer yet? The
        # third floor state, and deliberately a callback into the session
        # rather than anything this layer could work out: it is a fact about
        # what was ASKED, and the ears have never seen a word we said. False
        # by default, which is the pre-existing behaviour exactly.
        self.awaiting_answer = awaiting_answer or (lambda: False)
        # The pre-ASR speaker gate:
        # (voice, voiced_seconds) -> (accept, score, why), asked once per
        # closed utterance, before any transcription is resolved. A callback
        # because the print and its policy belong to the session; all this
        # layer knows is that a False means the utterance never happened.
        # None — the default — means no gate, behaviour exactly as before.
        self.speaker_gate = speaker_gate

        # The two inference roles this class holds: a VoiceActivity and a
        # SpeechToText, chosen in `load()`. Both are role objects since
        # T1.3, not library modules — `ears.py` names no runtime.
        self._vad = None
        self._whisper = None
        self._stt_name = ""             # the selection _whisper came from

        # Continuously-measured room noise floor, so the barge-in gate adapts to
        # wherever you are instead of trusting a number picked in a quiet room.
        self._noise_floor = self._cold_noise_floor()
        # How loud the mic reads while Kokoro is talking and you are not — i.e.
        # how much of itself it can hear. Learned per session, so it adapts to
        # your speaker volume, your room, and whether you're on earphones.
        self._echo_floor = 0.0
        self._heard_echo = False
        # Whether this microphone can hear this speaker AT ALL — the room's
        # wiring, not this reply's level. `_heard_echo` answers the same
        # question but is deliberately thrown away at the start of every reply,
        # because the level it carries is only valid for the volume and the
        # position it was measured at. Coupling is not like that: speakers
        # remain speakers between sentences, and earphones do not become
        # speakers because Kokoro stopped to breathe. So it is latched once
        # observed and cleared only when the device changes underneath us,
        # which is the one event that can genuinely change the answer.
        #
        # Starts from what the caller measured, and can only ever be latched
        # upward from there: hearing echo proves coupling, hearing none proves
        # nothing, because a canceller or a quiet passage explains it equally
        # well. One-way is what makes it safe to trust.
        self._coupled = self._coupled_default
        # ~3 s window: long enough that a continuous stretch of your speech
        # can't fill it, short enough to follow a real volume change.
        self._echo_window: collections.deque[float] = collections.deque(maxlen=94)
        self._frames: collections.deque[np.ndarray] = collections.deque()
        self._frame_ready = threading.Event()
        self._running = threading.Event()
        self._paused = threading.Event()   # set = ignore audio (not used by default)
        self._stream = None
        self._lock = threading.Lock()
        # Who may write `_stream`. `rebind_source` opens its plain stream on
        # a thread it only waits 0.3 s for, so that opener can land after the
        # binding has moved on — and nothing stopped it
        # overwriting a newer stream (orphaned, still feeding `_feed`) or
        # holding one open across a PortAudio refresh. Every open takes a
        # generation; every close, rebind and reopen bumps it, under
        # `_stream_lock`; an opener whose generation has moved on closes its
        # own stream instead of installing it. Not `_lock`: the stream
        # callback takes that one, and `stop()` waits for the callback.
        self._stream_lock = threading.Lock()
        self._open_gen = 0
        self._openers: list[threading.Thread] = []
        # Rate-limiting state for `_open_plain_stream`'s durable failure row
        # — mirrors `_plain_play_loop`'s `fails`/`told_at` locals on the
        # mouth side, but kept on the instance rather than a loop-local:
        # `_open_plain_stream` has no standing retry loop of its own, it is
        # called anew from `reopen_input` and `rebind_source` each time.
        self._input_open_fails = 0
        self._input_open_told_at = 0.0
        # Set once `_open_plain_stream` has logged CFG.LOCAL_AUDIO's refusal
        # — a declared, permanent state, not a transient failure, so it is
        # told once rather than every ten seconds like `_input_open_fails`.
        self._local_audio_refused_logged = False
        # Live voicing state, published for anyone deciding whether it is safe to
        # start talking. The listen loop's own copies are locals scoped to one
        # utterance; these outlive it, and record sounds that never become an
        # utterance at all — the "uh" you make while assembling a sentence.
        # That noise never reaches Whisper, so a text-level check cannot see it,
        # and it is exactly the moment when speaking over you is worst.
        self._last_voiced_at = 0.0
        # Where the current unbroken run of voiced sound began (gaps up to
        # MUTED_SPEECH_GAP_S allowed) — read by `voiced_run_s`. Level and VAD
        # only: the same per-frame number `_last_voiced_at` already comes
        # from, never a transcript.
        self._voiced_run_from = 0.0
        # Audio-path health, maintained by `_feed`, read by the session's
        # watchdog. Zero until `start()`, so a session that never opens audio
        # (--no-ears, tests) never looks unhealthy.
        self.last_frame_at = 0.0
        self.last_signal_at = 0.0
        # How many frames `_feed` has seen since the capture source was last
        # bound (start / reopen_input / rebind_source). Read by the session's
        # absence detector: "the room is quiet" is only a valid conclusion
        # when audio actually ARRIVED and was quiet. A stream that has never
        # delivered a frame since it was bound is a broken device, not a quiet
        # room — the failure, where a stale handle delivered zero
        # frames and the absence detector read that silence as an absent human.
        self.frames_since_bind = 0
        # Raw RMS of the most recent frame — read by ui.py to drive the mouth
        # of the inline face while `listening`. Deliberately unfiltered by the
        # VAD or the endpoint gate: it has to move the instant a sound reaches
        # the mic, muted or not, so a dead capture path shows up as a face that
        # stopped moving instead of a state label that can't tell you anything
        # is wrong (failure noted above `last_signal_at`).
        self.input_level = 0.0
        # Loudest frame since the device-picker meter last asked. `input_level`
        # is only the latest frame, so a word spoken between two slow ticks
        # would never show; this holds it until `take_level_peak` collects it.
        self._level_peak = 0.0
        self._capturing = False
        # When set, every incoming frame is also copied here — used by enrolment
        # to take raw audio without going through the turn detector.
        self._tap: list[np.ndarray] | None = None
        # The continuous session recorder (session_tap.py) — off by default
        # (CFG.SESSION_TAP), and unlike `_tap` above it lives for this whole
        # Ears instance rather than one enrolment call: it goes around the
        # chunking logic below entirely, so it never inherits the truncation
        # that affects corpus_retain.py.
        self._session_tap = session_tap.SessionTap()
        # Whisper gets called from two threads once INCREMENTAL_ASR is on: the
        # chunk worker while you are still talking, and the utterance worker
        # after you stop. Serialised, because the win is overlapping
        # transcription with your speech — overlapping it with itself is just
        # contention on one model.
        self._whisper_lock = threading.Lock()
        self._chunk_pool: concurrent.futures.ThreadPoolExecutor | None = None
        # Futures for the pieces of the utterance currently being captured.
        # Owned by the listen thread, handed to the worker at the end of the
        # utterance — the listen thread must never wait on them.
        self._chunk_futs: list[concurrent.futures.Future] = []
        # Which utterance the pieces in flight belong to. Bumped every time the
        # chunk list is taken — utterance end and abandonment both go through
        # `_take_chunks` — and captured at submission, so a transcription that
        # lands after its utterance is over gets dropped instead of appended to
        # the next one's transcript. The window is real, not theoretical: a
        # chunk cut at the 400 ms gap can still be inside Whisper when the
        # 800 ms endpoint fires, and before this check its text republished
        # into a partial the session had already cleared.
        #
        # A `_capturing` check would NOT do the same job: it answers "is some
        # utterance being captured", so a straggler from utterance N would be
        # accepted the moment N+1 opens.
        self._utt_gen = 0
        # -- rolling tail (see the comment block above `_submit_tail`) --
        # One lock covers everything the partial transcript is assembled from:
        # `_heard`, the bridge, and the tail's agreement state. Three threads
        # touch them — listen, chunk pool, tail pool — and the partial they
        # publish must be a consistent snapshot, not an interleaving.
        self._tail_lock = threading.Lock()
        self._tail_pool: concurrent.futures.ThreadPoolExecutor | None = None
        self._tail_fut: concurrent.futures.Future | None = None
        # Bumped on every cut and every utterance end: a tail pass is only
        # valid for the exact stretch of audio it was launched against.
        self._tail_epoch = 0
        # The previous pass's hypothesis, and the prefix the last two passes
        # agreed on — the only part that is ever shown.
        self._tail_prev: list[str] | None = None
        self._tail_committed: list[str] = []
        # Text already shown for audio that has been cut and handed to Whisper,
        # kept on screen until the chunk's real transcription replaces it.
        # Without this, every gap-cut made the tail's words vanish for the
        # length of a Whisper pass and reappear — the exact flicker the
        # agreement prefix exists to prevent. One entry per pending chunk.
        self._tail_bridge: collections.deque[str] = collections.deque()

    # -- lifecycle ----------------------------------------------------------

    def load(self, accel_stage=None) -> None:
        """Pick the models this session will hear with, then warm them.

        Since T1.3 the picking is `select.choose()` and the models
        themselves live under `vori/inference/backends/` — but the shape is
        unchanged: one decision per role at start-up, then `_warm()` forces
        the real load before anything is said and times it (T1.6, §2.9).
        `require()` rather than a degrade because there is no such thing as
        ears without a transcriber or a voice detector; a machine missing
        either refuses here, with the seam's own sentence, instead of
        coming up deaf (ADR 0035).

        `accel_stage(label)` is the caller's stage line, as a context
        manager. When choosing STT would first have to probe a graphics card
        (a GPU candidate in the row, no cached verdict: up to a minute, once
        per driver), that probe runs here under "checking the graphics
        card" so the wait is shown, not silent (W16). Never spoken.
        """
        if accel_stage is not None and select.accelerator_probe_pending(roles.STT):
            with accel_stage("checking the graphics card"):
                select.probe_accelerators(roles.STT)
        vad_selection = select.choose(roles.VAD)
        self._vad = roles.require(vad_selection.slot, door="Ears.load()")
        stt_selection = select.choose(roles.STT)
        self._whisper = roles.require(stt_selection.slot, door="Ears.load()")
        self._stt_name = stt_selection.name
        self.turn_model.load()
        self._cadence = self._warm({roles.VAD: vad_selection, roles.STT: stt_selection})
        self.turn_model.set_cadence(self._cadence)
        self._load_barge_whisper()
        # Silero is recurrent, and two things write that hidden state before
        # a session hears anything. Selection is memoised, so a second Ears
        # in one process inherits the first one's state, where before this
        # seam existed it got its own freshly loaded model; and the warm-up
        # above pushes a frame of `budget.FIXTURE_PATH` through the same
        # model in order to time it. Clearing only the first is what T1.6
        # shipped, and it left every session listening through a VAD primed
        # by the warm-up clip. So this is the LAST thing `load()` does to the
        # VAD rather than the first, which is the only ordering that answers
        # both writers.
        #
        # Not theoretical in either direction: `scripts/test_transport_seam.py`
        # builds two Ears, and the onset transient the second has to hear is
        # precisely what a carried-over hidden state smears — measured at 9
        # frames over threshold from a rested model against 3 from a
        # warm-up-primed one, either side of a 7-frame `MIN_UTTERANCE_MS`
        # floor. Resetting restores exactly what `load_silero_vad()` used to
        # give this line, and is the one place §2.3's `reset()` is called from.
        self._vad.reset()

    def _warm(self, selection: dict[str, select.Selection]) -> "budget.Cadence":
        """Force the selected models to actually load, before you say
        anything, and time the pass (T1.6, §2.9).

        Selecting a backend doesn't load it and importing mlx_whisper
        doesn't fetch the weights — the first real transcribe does, and it
        showed up as 3.4-3.5s of ASR on the opening turn of every measured
        session against a 0.51s median afterwards. Same for Silero's first
        forward pass. Running them here, against the committed warm-up
        fixture rather than a silent clip, moves that cost into startup
        (where nobody is waiting on a reply) and gives `budget.warm()`
        something worth timing — silence decodes trivially fast on every
        backend and would never miss a budget, adapted or not.
        A warm-up that raises degrades to the unmeasured default cadence
        (`budget.default_cadence()` — `CFG`'s own numbers, unadapted)
        rather than failing the session: a cold start that stumbles is not
        a reason to come up deaf. But `ImportError`/`OSError` out of here
        is not a stumble — it is `Ct2STT._load()`'s real
        `from faster_whisper import WhisperModel` / `WhisperModel(...)`
        call failing to load at all (a missing wheel, or `0x7e` class:
        `ctranslate2.dll` finding itself but not `VCRUNTIME140_1.dll`).
        Forgiving that here left `Ears` reporting ready over a backend that
        would fail the same way on every following utterance, silently, one at
        a time (§1 #7). Re-raised instead, so it reaches `load()`'s caller —
        `VoiceSession._load_ears` already routes anything out of `Ears.load()` through
        `_handle_ears_failure`, the same door a missing STT/VAD backend
        refuses at.
        """
        stt = selection.get(roles.STT)
        if stt is not None and not stt.absent and roles.is_accelerated(stt.backend):
            return self._warm_accelerated(selection)
        t0 = clock.now()
        try:
            result = budget.warm(selection)
        except budget.ClipUnavailable as e:
            return self._warm_skipped(e)
        except (ImportError, OSError):
            raise
        except Exception as e:  # a cold start is slow, not broken
            if CFG.DEBUG:
                ui.event(ui.KIND_NOTICE, f"[ears] warm-up skipped: {e}", ui.DEBUG)
            return budget.default_cadence()
        if CFG.DEBUG:
            ui.event(ui.KIND_NOTICE, f"[ears] warmed in {clock.now() - t0:.2f}s", ui.DEBUG)
        return result.cadence

    def _warm_skipped(self, why: Exception) -> "budget.Cadence":
        """The warm-up clip is missing or unreadable: a packaging fault, not
        a backend that cannot load. Say so, skip the warm-up and keep the
        ears up on the unmeasured default cadence. The first real utterance
        pays the cold-start cost the warm-up would have."""
        ui.event(ui.KIND_NOTICE,
                 f"[ears] warm-up skipped, clip unavailable ({why}); "
                 "speech recognition continues unwarmed", ui.QUIET)
        return budget.default_cadence()

    def _warm_accelerated(self, selection: dict[str, select.Selection]
                          ) -> "budget.Cadence":
        """`_warm` for an STT backend on a GPU (Windows GPU build tasks W13).

        The GPU's warm-up fails three ways, and each one demotes to the CPU
        candidate rather than refusing the ears (F4): it raises or misses
        its deadline (`budget.warm` turns both into `AcceleratorFailed`,
        W12), its pass is over `ASR_PASS_CEILING_S`, or it is slower than a
        turbo pass this machine has already measured on its CPU (winnext
        D6). The CPU candidate is then warmed exactly as `_warm` always
        warmed one: no deadline, and `ImportError`/`OSError` still re-raised
        — that rule belongs to the CPU candidate's pass, never the GPU's.
        """
        try:
            result = budget.warm(selection)
        except budget.ClipUnavailable as e:
            return self._warm_skipped(e)
        except roles.AcceleratorFailed as e:
            why = e.verdict_reason
        except (ImportError, OSError):
            raise
        except Exception as e:  # a CPU role's cold start is slow, not broken
            if CFG.DEBUG:
                ui.event(ui.KIND_NOTICE, f"[ears] warm-up skipped: {e}", ui.DEBUG)
            return budget.default_cadence()
        else:
            why = self._too_slow_on_gpu(result.measurements.get(roles.STT))
            if why is None:
                return result.cadence
        new = self._demote_stt(why)
        if new is None:                 # an override holds the GPU backend
            return budget.default_cadence()
        return self._warm({roles.STT: new})

    @staticmethod
    def _too_slow_on_gpu(m) -> str | None:
        """Why a measured GPU warm pass is a demotion, or None if it is not."""
        if m is None:
            return None
        if m.measured_s > roles.ASR_PASS_CEILING_S:
            return (f"pass {m.measured_s:.1f} s over the "
                    f"{roles.ASR_PASS_CEILING_S:g} s ceiling")
        try:
            from .inference import tier as tier_mod
            rec = tier_mod.read()
        except Exception:
            rec = None
        if (rec is not None and rec.measured_tier == tier_mod.TURBO
                and isinstance(rec.measured_s, (int, float))
                and m.measured_s > rec.measured_s):
            return (f"pass {m.measured_s:.2f} s, slower than this machine's "
                    f"CPU turbo pass ({rec.measured_s:.2f} s)")
        return None

    def _demote_stt(self, reason: str, door: str = "Ears.load()"
                    ) -> "select.Selection | None":
        """The accelerated STT backend failed: write its failure down, move
        the selection to the next candidate, swap `_whisper`, say so once.

        Returns the new selection, or None when `VORI_BACKENDS` named the
        GPU backend (an override is never demoted; that is logged instead).
        A machine with nothing behind the GPU raises the seam's own
        absence at `require()`, the same door `load()` refuses at.
        """
        old = self._whisper
        note = getattr(old, "record_failure", None)
        if note is not None:
            try:
                note(reason)
            except Exception:  # noqa: BLE001 — bookkeeping, never a fault
                pass
        new = select.demote(roles.STT, reason, failed=self._stt_name)
        if new.overridden:
            ui.event(ui.KIND_NOTICE,
                     f"[ears] stt: GPU failed ({reason}); VORI_BACKENDS holds "
                     f"{new.name}, so it stays", ui.QUIET)
            return None
        self._whisper = roles.require(new.slot, door=door)
        self._stt_name = new.name
        ui.event(ui.KIND_NOTICE,
                 "[ears] " + select.demotion_notice(roles.STT, reason, new.name),
                 ui.QUIET)
        return new

    def _feed(self, frame: np.ndarray) -> None:
        # Health bookkeeping, in the one place every frame passes regardless
        # of mode — the sounddevice callback and the AEC helper both land
        # here. `last_frame_at` answers "is audio arriving at all";
        # `last_signal_at` answers "is it carrying anything" — a stream of
        # exact zeros means a dead capture path wearing a working one's
        # clothes, which is precisely how the failure looked.
        # The watchdog reads both; nothing else does.
        now = clock.now()
        self.last_frame_at = now
        self.frames_since_bind += 1
        if frame.size and float(np.max(np.abs(frame))) > 1e-6:
            self.last_signal_at = now
        level = self._rms(frame) if frame.size else 0.0
        self.input_level = level
        # Muted or not: the meter shows what the mic hears, like input_level.
        if level > self._level_peak:
            self._level_peak = level
        tap = self._tap
        if tap is not None:
            tap.append(frame.copy())
        # The continuous session recorder — same tap point, cheap when off
        # (a config check and nothing else) and never blocking when on (a
        # queue.put; the wav write happens off this thread). Above the mute
        # gate and everything below on purpose: see session_tap.py.
        self._session_tap.feed(frame)
        # Mute used to be a frame drop here, before the VAD saw anything.
        # Named-only changed that: a muted
        # mic still has one thing to listen for — its own name — so frames
        # flow through capture and transcription as normal, and the gate
        # moved to where the WORDS come out: the session's utterance path
        # wake-checks and discards, `is_busy` is forced false below so the
        # barge machinery never runs, and the partial never reaches the
        # screen. The stream stays open in every state — closing and
        # reopening the device is what used to resurrect the sticky-coupling
        # and device-state bugs — and the health bookkeeping above keeps
        # running, so a muted mic never reads as a dead one to the watchdog.
        with self._lock:
            self._frames.append(frame)
        self._frame_ready.set()

    def take_level_peak(self) -> float:
        """Loudest frame RMS since the last call, then reset to zero.

        A single-float swap, deliberately lock-free: a frame that lands
        between the read and the reset costs one frame of one meter tick.
        """
        peak = self._level_peak
        self._level_peak = 0.0
        return peak

    def capture(self, seconds: float) -> Optional[np.ndarray]:
        """Record a fixed stretch of raw microphone audio, bypassing the VAD.

        For enrolment, where we want whatever you actually said for a few
        seconds rather than whatever the turn detector thought was a sentence.
        The listener is paused throughout, so the passage you read doesn't
        arrive as a first turn.
        """
        import time

        was_paused = self._paused.is_set()
        self.pause()
        bucket: list[np.ndarray] = []
        self._tap = bucket
        try:
            time.sleep(seconds)
        finally:
            self._tap = None
            if not was_paused:
                self.resume()
        if not bucket:
            return None
        return np.concatenate(bucket)

    def mark_alive(self) -> None:
        """Date the health clocks from now, without a frame having arrived.

        For the one event that is not evidence about the stream: the machine
        was asleep. Whatever gap the watchdog would read across a lid close
        says nothing about whether the microphone works, and reading it as a
        stall means restarting an audio path that is fine — or, worse,
        restarting one that is already being rebuilt by the wake handler.
        Same reasoning as `start()`'s clock, for the same two fields.
        Deliberately does NOT touch `_last_voiced_at`: that field records the
        last time speech was actually HEARD, and the absence detector compares
        it against `_last_nudge_at` to decide "was someone talking while we
        went unanswered". A reprobe calls this at its start and its end, and
        bumping `_last_voiced_at` here meant a dead device that delivered zero
        frames still read as "someone spoke" — the path where a
        stale handle latched the session named-only over nothing.
        """
        self.last_frame_at = self.last_signal_at = clock.now()

    def start(self) -> None:
        if self._vad is None:
            self.load()
        self._running.set()
        # The clock starts now, not at the first frame: a path that never
        # delivers one is exactly what the watchdog exists to catch.
        self.last_frame_at = self.last_signal_at = clock.now()
        self.frames_since_bind = 0

        if self.source is not None:
            # An injected source owns capture (a FrameSource — transport.py):
            # the AEC helper in speaker mode, or any other implementation
            # feeding frames already at 16 kHz.
            self.source.on_audio = self._feed
            threading.Thread(target=self._guarded_listen_loop,
                             daemon=True, name="ears-listen").start()
            return

        if not CFG.LOCAL_AUDIO:
            # No stream, but a live loop on an empty queue — the shape
            # `close_input` leaves. This used to fall through to the open
            # below, so a `VORI_LOCAL_AUDIO=0` engine on a Mac opened the
            # microphone anyway and lit the indicator (VS Code design §2.3
            # says it must not). A remote source arriving later binds
            # through `rebind_source`; turning voice on in-process
            # (`VoiceSession.start_local_audio`, T35) opens the plain
            # stream then. `_open_plain_stream` logs the refusal once.
            self._open_plain_stream()
            threading.Thread(target=self._guarded_listen_loop,
                             daemon=True, name="ears-listen").start()
            return

        from .platform import legacy_audio_index

        # Known ahead of time, on machines that can even answer the
        # question, rather than found out from whatever `sd.InputStream`
        # throws when there is nothing to open: a plain PortAudioError
        # querying device -1 reads as "no input device", but it is not the
        # only shape that failure can take (WasapiUnavailable on Windows
        # never even reaches PortAudio), so this checks the fact directly
        # instead of pattern-matching an exception. `CFG.LOCAL_AUDIO=False`
        # is a declared absence with its own, cheaper refusal — asking
        # `has_input_device` there would mean importing `sounddevice` on a
        # box that was told never to.
        in_spec = CFG.INPUT_DEVICE
        if CFG.LOCAL_AUDIO:
            in_spec, self._in_attempted = legacy_audio_index.leg_spec(
                CFG.INPUT_DEVICE, want_input=True)
        if CFG.LOCAL_AUDIO and not legacy_audio_index.has_input_device(in_spec):
            self._running.clear()
            # Two different reasons collapse into that one `False`: no
            # device, or PortAudio itself never loaded (a missing/wrong-arch
            # DLL). `load_error()` recovers which one just happened, so the
            # notice names the real cause instead of blaming "speech
            # recognition" for a library that never came up at all (G4).
            load_err = legacy_audio_index.load_error()
            if load_err is not None:
                raise CaptureUnavailable(
                    f"PortAudio could not load: {load_err}")
            raise CaptureUnavailable("no default input device")

        def callback(indata, frames, time_info, status):  # noqa: ARG001
            if status and CFG.DEBUG:
                ui.event(ui.KIND_NOTICE, f"[ears] stream status: {status}", ui.DEBUG)
            self._feed(indata[:, 0].copy())

        try:
            self._stream = legacy_audio_index.open_input_stream(
                samplerate=CFG.SAMPLE_RATE, blocksize=CFG.VAD_FRAME,
                callback=callback,
                device=resolve_device(in_spec, want_input=True),
            )
            self._stream.start()
        except Exception as e:
            # This used to escape straight onto the main thread — the crash: a
            # clean Windows Server box with no default input device got exactly
            # as far as `query_devices(-1)` before the whole process went down
            # mid-onboarding. Converted to one shape `VoiceSession._start_ears`
            # already knows how to degrade from, the same way `Ears.load()`'s
            # refusal already is.
            self._running.clear()
            raise CaptureUnavailable(f"{type(e).__name__}: {e}",
                                     retryable=True) from e

        threading.Thread(target=self._guarded_listen_loop,
                         daemon=True, name="ears-listen").start()

    def start_unbound(self) -> None:
        """Run the listen loop with no capture bound — what `start()` leaves
        behind it when its open failed with a retryable `CaptureUnavailable`.

        The shape `close_input` leaves mid-rebuild, and the one a
        `VORI_LOCAL_AUDIO=0` engine boots into: a live loop on an empty
        queue. Whatever binds capture later — `reopen_input`, or
        `rebind_source` from a rebuild — feeds a loop that is already
        listening, so speech recognition comes back without reloading a model.
        """
        if self._vad is None:
            self.load()
        self._running.set()
        self.last_frame_at = self.last_signal_at = clock.now()
        self.frames_since_bind = 0
        threading.Thread(target=self._guarded_listen_loop,
                         daemon=True, name="ears-listen").start()

    def _guarded_listen_loop(self) -> None:
        """`_listen_loop`, but it can never leave without saying so.
        A paused session in an empty room reads exactly like a dead ears loop
        with no traceback logged. The loop has not stopped — but the reason
        that reading
        could not be ruled out from the logs is a real hole, and this closes
        it: `_listen_loop` is a 470-line thread body started with a bare
        `threading.Thread(target=...)`, so an exception out of it goes to
        `threading.excepthook`, onto a stderr that prompt_toolkit owns, and
        into nothing. The thread dies, the process stays alive at its usual
        CPU, and every surface above keeps saying "listening".

        Same lesson `DeviceWatcher._loop` already learned about its callback
        (devices.py): a handler that throws must leave a trace on disk, or the
        next person to read these logs is reasoning about an event that has no
        record. `ui.event("error", ...)` at QUIET is the machine ledger, which
        is the surface an incident is reconstructed from.

        A *clean* return is reported too, and deliberately: `_listen_loop`'s
        only legitimate exit is `_running` going clear (`stop()`), so a return
        while it is still set is the same silent deafness as a crash, minus
        the exception. The one case that must stay quiet is the ordinary one —
        shutdown — which is why the check is on `_running`, not on arriving
        here at all.

        Catches `BaseException` for the reason `AudioWatchdog._on_stall` does:
        the numpy/PortAudio/Whisper layers underneath can surface things that
        are not `Exception`, and *which* class killed the mic is never a
        reason to lose the fact that it died. `KeyboardInterrupt`/`SystemExit`
        are re-raised — the process is leaving and this is not its business.
        """
        try:
            self._listen_loop()
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as e:      # noqa: BLE001 — see the docstring
            try:
                ui.event(
                    "error",
                    f"  ✗ the listen loop died ({type(e).__name__}: {e}) — "
                    f"nothing spoken will be heard until the session is "
                    f"restarted\n{traceback.format_exc().rstrip()}",
                    ui.QUIET)
            except Exception:
                pass
            return
        if self._running.is_set():
            try:
                ui.event(
                    "error",
                    "  ✗ the listen loop returned while still running — "
                    "nothing spoken will be heard until the session is "
                    "restarted",
                    ui.QUIET)
            except Exception:
                pass

    def stop(self) -> None:
        self._running.clear()
        with self._stream_lock:
            self._open_gen += 1     # a late opener must not reopen after this
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
        # Closed here, not left to the atexit safety net: a valid wav header
        # needs a real close, and this is the one place every shutdown path
        # (VoiceSession.shutdown, a test tearing down its own Ears) already
        # goes through.
        self._session_tap.close()

    @property
    def capture_bound(self) -> bool:
        """Is anything bound to feed `_feed` — an injected source, or an
        open plain stream? Says nothing about whether frames are arriving;
        the watchdog owns that question."""
        return self.source is not None or self._stream is not None

    def close_input(self) -> bool:
        """Close the capture stream but keep listening otherwise.

        Not stop(): that clears `_running`, which ends the listen loop for the
        rest of the session. This is for the window where PortAudio is being
        re-initialised and no stream may be open — the loop stays alive on an
        empty queue and picks straight back up when reopen_input() lands.
        """
        if self.source is not None:
            return False        # an injected source owns capture
        with self._stream_lock:
            self._open_gen += 1
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
        # A `rebind_source` opener still in flight is the stream this
        # close cannot see: it is inside `sd.InputStream(...)`/`.start()`,
        # and the caller is about to refresh PortAudio under it. The bump
        # above makes it close its own stream when it lands; wait for that,
        # bounded, and report False — "a stream may still be open" — if it
        # does not land in time.
        deadline = clock.now() + self._OPENER_DRAIN_S
        for opener in list(self._openers):
            opener.join(timeout=max(0.0, deadline - clock.now()))
            if opener.is_alive():
                return False
        return True

    # How long `close_input` waits for a late opener before giving up on it:
    # the session's own settle budget for a slow hand-off.
    _OPENER_DRAIN_S = 2.0

    def source_settled(self, source) -> bool:
        """Is `source` the capture actually bound right now — the waitless
        second question `_bind_audio`'s settle recheck asks, as
        `Mouth.sink_settled` is for the sink. For None, that means a plain
        stream that has actually landed, not merely an opener started."""
        if source is not None:
            return self.source is source
        return self.source is None and self._stream is not None

    def _open_plain_stream(self, gen: int | None = None) -> bool:
        """Open a fresh PortAudio input stream on CFG.INPUT_DEVICE.

        Shared by `reopen_input` (same kind of source, new device) and
        `rebind_source` (source kind itself changing) — both end up needing
        exactly this once `self.source` is settled as None.

        `gen`, when given, is the `_open_gen` the caller claimed: the stream
        is installed only if nothing has closed, rebound or reopened since,
        and is closed here otherwise. None (startup) installs unconditionally.
        """
        if not CFG.LOCAL_AUDIO:
            # ADR 0035's refusal shape, not §2.3's retry-forever one: a box
            # declared to have no local audio hardware refuses immediately,
            # without ever importing `legacy_audio_index` or touching
            # PortAudio (bullet 2).
            if not self._local_audio_refused_logged:
                self._local_audio_refused_logged = True
                try:
                    from .platform.audio import NO_LOCAL_AUDIO_REASON
                    from .remote import log as remote_log
                    remote_log.event("local_audio_disabled", side="input",
                                     reason=NO_LOCAL_AUDIO_REASON)
                except Exception:
                    pass    # reporting the declared absence must not be
                            # what stops the caller reading `False` back
            return False

        from .platform import legacy_audio_index

        def callback(indata, frames, time_info, status):  # noqa: ARG001
            if gen is not None and gen != self._open_gen:
                return      # superseded: about to be closed by its opener
            if status and CFG.DEBUG:
                ui.event(ui.KIND_NOTICE, f"[ears] stream status: {status}", ui.DEBUG)
            self._feed(indata[:, 0].copy())

        in_spec, self._in_attempted = legacy_audio_index.leg_spec(
            CFG.INPUT_DEVICE, want_input=True)
        stream = None
        try:
            stream = legacy_audio_index.open_input_stream(
                samplerate=CFG.SAMPLE_RATE, blocksize=CFG.VAD_FRAME,
                callback=callback,
                device=resolve_device(in_spec, want_input=True,
                                      fallback=True),
            )
            stream.start()
            self._input_open_fails = 0
        except Exception as e:
            # Never installed, so nothing else will ever close it.
            self._discard_stream(stream)
            # ON DISK, not at DEBUG behind a flag that is off — the mouth's
            # `output_open_failed` twin (`vori/mouth.py:1206-1231`), and the
            # missing half of the trace: `audio_step_failed
            # step=source … waited_s: 0.004` and nothing else about why.
            # Rate-limited rather than written on every call, for the same
            # reason: a device that stays gone comes back through here
            # repeatedly, the first failure is the interesting one, and a
            # continuing one needs a heartbeat, not a flood.
            self._input_open_fails += 1
            now = clock.now()
            if (self._input_open_fails == 1
                    or now - self._input_open_told_at >= 10.0):
                self._input_open_told_at = now
                try:
                    from .remote import log as remote_log
                    remote_log.event(
                        "input_open_failed",
                        consecutive=self._input_open_fails,
                        device=getattr(self, "_in_attempted",
                                       str(CFG.INPUT_DEVICE)),
                        error=f"{type(e).__name__}: {e}")
                except Exception:
                    pass    # reporting a dead microphone must not be what
                            # kills the thing trying to revive it
            if CFG.DEBUG:
                ui.event("error", f"[ears] could not open input: {e}", ui.DEBUG)
            return False
        with self._stream_lock:
            superseded = gen is not None and (gen != self._open_gen
                                              or self.source is not None)
            if not superseded:
                self._stream = stream
        if superseded:
            self._discard_stream(stream)
            try:
                from .remote import log as remote_log
                remote_log.event("input_open_superseded", gen=gen,
                                 now=self._open_gen)
            except Exception:
                pass
            return False
        return True

    @staticmethod
    def _discard_stream(stream) -> None:
        if stream is None:
            return
        try:
            stream.stop()
            stream.close()
        except Exception:
            pass

    def reopen_input(self) -> bool:
        """Point the mic at whatever the default input device is now.

        Same silent failure as the output side: a capture stream whose device
        has left keeps delivering frames, and they are all zeros. Nothing raises,
        the level meter simply reads silence for the rest of the session and you
        appear to have stopped talking.

        Only ever moves a plain stream to a new device — the *kind* of source
        stays the same. Speaker mode's own device change goes through
        `coreaudio_vpio.restart()` instead and never reaches here; a posture change,
        where the kind itself has to switch, goes through `rebind_source`.
        """
        if self.source is not None:
            return False        # an injected source owns capture
        with self._stream_lock:
            self._open_gen += 1
            gen = self._open_gen
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None

        ok = self._open_plain_stream(gen)
        # A fresh binding, so a fresh "has any audio arrived" clock: the
        # absence detector must not judge the new device by frames the old one
        # delivered (or failed to) before it left.
        self.frames_since_bind = 0
        # The old room is gone. Both floors were learned against a device that
        # is no longer there, and carrying them over means gating the new mic
        # against the wrong numbers — usually far too high, so nothing you say
        # clears the bar.
        self._noise_floor = self._cold_noise_floor()
        self.forget_coupling()
        self.reset_echo_estimate()
        with self._lock:
            self._frames.clear()
        return ok

    def rebind_source(self, source, timeout: float = 0.3) -> bool:
        """Move capture between an injected source and a plain PortAudio stream.

        `reopen_input` only ever pointed the same *kind* of source at a new
        device, because until now nothing needed the other axis: the source
        itself changing underneath a live session. Earphones arriving means the
        canceller is no longer needed at all, not just restarted against a new
        device — and a real speaker appearing after earphones needs the exact
        opposite. `source` is the new FrameSource (transport.py) to listen
        through — the AEC helper for a posture change, something else for a
        transport swap — or None for a plain stream on CFG.INPUT_DEVICE.

        The caller owns the old source's lifecycle (stopping the duplex unit
        process, or whatever else it was, if that's what we're leaving) —
        this only detaches from it.
        """
        with self._stream_lock:
            self._open_gen += 1
            gen = self._open_gen
            if self.source is not None:
                self.source.on_audio = lambda a: None
            elif self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None

            self.source = source
            if self.source is not None:
                self.source.on_audio = self._feed
        ok = True
        if source is None:
            # `_open_plain_stream` makes three unbounded blocking calls into
            # CoreAudio (`resolve_device`, `sd.InputStream(...)`, `.start()`)
            # — see its own docstring. This method is reached from
            # `_bind_audio`, called by `come_home` while holding
            # `_come_home_lock` and `_audio_lock`; a block here on the
            # caller's own thread wedges every later homecoming behind it
            # (finding). The mouth avoids the equivalent problem
            # by running its device open on `_plain_play_loop`'s own thread;
            # `Ears` has no such standing thread, so the cheap version is to
            # spin one up here and bound the wait on it with `timeout` — the
            # same parameter this method already used below for the
            # `_frames` lock. `self.source` is already written above, so a
            # timeout still ends the homecoming, at `come_home_done
            # ok=False` rather than a hang.
            result: dict = {}

            def _open() -> None:
                result["ok"] = self._open_plain_stream(gen)

            opener = threading.Thread(target=_open, daemon=True,
                                      name="ears-open-plain-stream")
            self._openers = [t for t in self._openers if t.is_alive()]
            self._openers.append(opener)
            opener.start()
            opener.join(timeout=timeout)
            ok = result.get("ok", False)

        # A fresh binding, so a fresh "has any audio arrived" clock — see
        # `reopen_input` for why the absence detector needs this reset.
        self.frames_since_bind = 0

        # Same reasoning as reopen_input: the room (or its absence) that these
        # were learned against is gone.
        self._noise_floor = self._cold_noise_floor()
        self.forget_coupling()
        self.reset_echo_estimate()
        # `_frames` is held for microseconds by every legitimate user
        # (`_feed`'s append, `_next_frame`'s pop) — a second, independent
        # bound, not the only thing in the tail that can block. The
        # PortAudio open above is bounded too now (the thread join a few
        # lines up); the claim that this lock was "the one thing in the tail
        # that can block" was wrong, and was the exact reason the
        # unbounded open survived the pass unnoticed. Bound the
        # acquisition the way `switch_sink` bounds its own wait: a
        # homecoming that fails loudly is recoverable, one that hangs is not
        # `_bind_audio` already set
        # `self.source` above, so by the time this returns False the
        # caller's `_audio_is_local()` reads True and the homecoming ends
        # `come_home_done ok=False`, not `come_home_failed` — the point is
        # that it ENDS.
        if not self._lock.acquire(timeout=timeout):
            ok = False
        else:
            try:
                self._frames.clear()
            finally:
                self._lock.release()
        return ok

    def set_coupled(self, coupled: bool) -> None:
        """Set what "coupled" means for the device we're on right now.

        Called after a device change re-measures the room (see
        `VoiceSession._reprobe_posture`), replacing both the live estimate and
        the baseline `forget_coupling` falls back to. Coupling used to have a
        single baseline for the whole session — whatever `coupling.py` measured
        at startup — so a later `forget_coupling()` (an echo-floor reset, a
        plain device reopen) always fell back to that one answer even after the
        device it was measured on was long gone. Now that a device change
        re-measures instead of only reconnecting, the baseline has to move with
        it, or the second reprobe of the session would fall back to the first
        one's verdict instead of its own.
        """
        self._coupled_default = coupled
        self._coupled = coupled

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        with self._lock:
            self._frames.clear()
        self._paused.clear()

    # -- the listening state machine ----------------------------------------

    def _next_frame(self) -> Optional[np.ndarray]:
        while self._running.is_set():
            with self._lock:
                if self._frames:
                    return self._frames.popleft()
            self._frame_ready.wait(0.1)
            self._frame_ready.clear()
        return None

    def _speech_prob(self, frame: np.ndarray) -> float:
        # The pad-or-truncate stays this side of the seam (§1.1): it is
        # about what the capture path happens to hand over, not about the
        # model, which requires exactly VAD_FRAME samples and says so.
        assert self._vad is not None
        if len(frame) != CFG.VAD_FRAME:
            frame = np.pad(frame, (0, max(0, CFG.VAD_FRAME - len(frame))))[: CFG.VAD_FRAME]
        return self._vad.probability(frame)

    @staticmethod
    def _rms(frame: np.ndarray) -> float:
        return float(np.sqrt(np.mean(frame.astype(np.float32) ** 2)))

    @staticmethod
    def _cold_noise_floor() -> float:
        """The floor before the room has been measured.

        `interrupt_bar` multiplies the floor by BARGE_IN_SNR and clamps at
        BARGE_IN_MIN_RMS, so a floor that STARTS at MIN_RMS prices the unmeasured
        room as if it had been measured loud: the cold bar is MIN_RMS x SNR —
        above a normal speaking voice — and a session that goes busy immediately
        (it greets you, then runs tools) never idles long enough to learn its
        way down, so the whole opening stretch is deaf to interruption. Start at
        MIN_RMS / SNR instead: the cold bar is exactly MIN_RMS, the permissive
        answer, and a genuinely loud room raises it within a couple of seconds.
        Wrong-but-permissive costs one duck; wrong-but-deaf costs the turn.
        """
        return CFG.BARGE_IN_MIN_RMS / CFG.BARGE_IN_SNR

    def _update_noise_floor(self, rms: float) -> None:
        """Track the room, asymmetrically.

        Rise slowly and fall quickly: a fan switching on should raise the bar
        within a few seconds, but a brief loud noise must not raise it so far
        that your next sentence fails to clear it.
        """
        alpha = 0.02 if rms > self._noise_floor else 0.15
        self._noise_floor = (1 - alpha) * self._noise_floor + alpha * rms

    def forget_coupling(self) -> None:
        """The device moved, so the room's wiring is no longer known.

        Separate from `reset_echo_estimate` precisely because they answer to
        different events — that one fires every reply, this one only when the
        hardware underneath changes. Unplugging earphones puts you on a built-in
        speaker with a live echo path; plugging them in removes it. Carrying the
        old answer across either is wrong in the direction that costs you a
        session, so drop to unmeasured and learn it again.

        Must be called on EVERY device-change path that does not re-measure —
        including speaker mode's --speaker fast path, which restarts the helper
        and returns early without touching the input stream, so it never
        reaches `reopen_input`.

        Drops back to `_coupled_default` — ordinarily the startup answer, but
        see `set_coupled`: once a device change has re-measured the room, that
        becomes the new default too, so this still falls back to the right
        answer for whichever device is actually connected rather than the
        first one the session ever saw. Only when re-measuring is itself
        skipped (the --speaker assertion, or COUPLING_PROBE off) does this
        fall back to a genuinely stale number, and that is the one case where
        being wrong is a deliberate, named trade rather than a limit.
        """
        self._coupled = self._coupled_default

    def reset_echo_estimate(self) -> None:
        """Called when it starts a new reply. Volume and position change, so
        each playback episode is measured fresh.

        `_coupled` deliberately survives this. What resets here is a *level*,
        and a level is only meaningful for the episode it was measured in.
        Whether the mic can hear the speaker at all is a fact about the room,
        and re-deciding it every reply would mean every reply starts by
        believing there is no echo — on speakers, that is the half second in
        which its own first syllable interrupts it.
        """
        self._echo_window.clear()
        self._echo_floor = 0.0
        self._heard_echo = False

    @property
    def echo_floor(self) -> float:
        """How loud the mic reads when only our own output is playing.

        Exposed because it's the honest yardstick for "was that us or you" — our
        voice arrives through a speaker and a room, yours arrives from inches
        away. 0.0 while we've never heard our own output, which is the normal
        case on earphones and means the caller should not lean on it.
        """
        return self._echo_floor if self._heard_echo else 0.0

    @property
    def quiet_for(self) -> float:
        """Seconds since you last made a speech-shaped sound.

        Zero while an utterance is still being captured, so a caller polling
        this can treat "small number" as "do not speak" without a second check.
        Frames heard while it is playing are excluded — that is its own voice
        coming back through the room, and counting it would mean the floor never
        looked quiet.
        """
        if self._capturing:
            return 0.0
        if not self._last_voiced_at:
            return float("inf")
        return clock.now() - self._last_voiced_at

    def voiced_run_s(self) -> float:
        """How long the current run of voiced sound has lasted — 0 once it
        has been quiet for longer than a pause between words. A level/VAD
        reading of frames that already arrive; it neither opens nor keeps
        open anything."""
        if not self._last_voiced_at:
            return 0.0
        if clock.now() - self._last_voiced_at > CFG.MUTED_SPEECH_GAP_S:
            return 0.0
        return self._last_voiced_at - self._voiced_run_from

    @property
    def capturing(self) -> bool:
        """Is an utterance being captured right now?

        For callers that need a safe moment — the device-change reprobe plays
        a sound through the speaker, and doing that over your half-finished
        sentence both ruins the measurement and talks over you.
        """
        return self._capturing

    def live_words(self) -> tuple[int, float, float] | None:
        """(words so far, when the count last grew, when the capture opened)
        for the utterance in flight, or None when no live transcript is being
        made at all.

        The reply hold's evidence (session `_hold_for_open_utterance`). It is
        the same partial the conversation panel shows, already stripped of
        Whisper's caption-corpus tail, so a hallucinated "Thank you." never
        counts. None rather than zeros when INCREMENTAL_ASR is off or nobody
        consumes partials, because then "no words" means "not measured", and
        the hold must fall back to the capture alone rather than read the
        silence of a switched-off transcriber as the room being quiet.
        """
        if not CFG.INCREMENTAL_ASR or self.on_chunk is None:
            return None
        return self._live_word_count, self._live_words_at, self._capture_opened_at

    def voice_evidence(self) -> tuple[float, float, float] | None:
        """(when the listen loop last took a frame, when the open capture
        last carried a voiced frame, seconds of voiced audio in it since its
        word count last grew), or None when no listen loop has ever run here.
        The reply hold's wedge test (session `_hold_lapsed`). Wall time since
        the capture opened says nothing about whether the user is still
        talking: the user may talk for fifteen minutes. These three readings
        do. Frames that stop arriving are a dead stream; a capture with no
        voiced frame for longer than the endpointer could ever hold a pause is
        an endpointer that has stopped deciding; and voiced audio that keeps
        arriving with no word behind it is a VAD latched on the room. The last
        one is counted in VOICED seconds, not wall seconds, so a pause of the
        user's — which adds silence, not voice — cannot run it up while the ASR
        catches up with what they said after it.
        """
        if not self._frame_seen_at:
            return None
        frame_s = CFG.VAD_FRAME / CFG.SAMPLE_RATE
        wordless = max(0, self._utt_voiced_frames - self._voiced_at_words)
        return self._frame_seen_at, self._utt_voiced_at, wordless * frame_s

    @property
    def echo_seeded(self) -> bool:
        """True once we've measured enough to know what the echo level is."""
        return len(self._echo_window) >= 8

    @property
    def coupled(self) -> bool:
        """Can this mic hear this speaker? Measured, never guessed.

        This is the question `SPEAKER_MODE`'s comment gives up on — it says
        detecting earphones means reading a device name that lies, and it is
        right, so it stops there and treats every setup as the worst one. But
        the name was never the only evidence available. Play audio, listen, and
        see whether any of it comes back: a speaker in a room returns its own
        voice to the microphone, an earbud in your ear returns nothing, and no
        dock or display or virtual device can misreport that, because it isn't
        a claim anybody makes — it's a measurement.

        Starts false, which is the permissive answer, and that is the right way
        round for a reason worth stating. Being wrong here in the false
        direction costs one duck: something triggers, the words arrive, the
        echo check throws it away. Being wrong in the true direction costs the
        interruption itself — you speak and nothing listens, and there is no
        later stage that can recover a turn the gate never opened for.
        """
        return self._coupled

    def _update_echo_floor(self, rms: float) -> None:
        """Learn how loud its own voice reads in the mic — and ONLY its voice.

        The trap is circular: if your voice gets into this estimate it raises
        the very bar you have to clear, and the longer you talk the more locked
        out you get. A moving average can't avoid it — each update lets the
        floor grow, and the higher floor then admits louder frames still, so it
        ratchets upward until nothing can interrupt.

        A low percentile of a moving window has no such failure mode. Your voice
        only ever ADDS energy on top of the echo, so the quietest frames in the
        window — the gaps between your syllables, and the pauses between its own
        words — still show the echo level alone. Taking the 15th percentile
        reads the echo through your speech instead of being fooled by it, and
        it cannot ratchet, because a loud frame is one sample among many rather
        than a new baseline.

        That argument only holds once there are enough frames for a low
        percentile to mean anything, and the window is emptied at every reply's
        onset — so the first handful of frames used to be read with a MEDIAN,
        which is the one estimator with no defence at all against a window that
        is entirely your voice. Talk while a reply starts and the seed is your
        voice, not the echo. Two things came out of that, and the second is the
        expensive one:

          - `_echo_floor` was set to your level, so `interrupt_bar` demanded you
            beat yourself. Self-correcting, once the window fills.
          - `_coupled` latched true, and `_coupled` deliberately survives
            `reset_echo_estimate` (it is a fact about the room, not a level).
            So one bad seed moved the session onto the coupled thresholds
            permanently — a higher VAD bar for every interruption thereafter,
            with nothing that could ever measure its way back out.

        So: the pre-seed estimate is the MINIMUM rather than the median. Your
        voice only ever adds energy, so the quietest frame seen so far is the
        closest thing to echo-alone available at any window size, and it cannot
        be inflated by you talking over it. And neither latch is allowed to fire
        until the window is actually seeded — nothing is riding on them before
        then, because the barge trigger already refuses to fire during output
        until `echo_seeded` (see the listen loop), so the only thing the early
        latch ever did was get the answer wrong before anyone asked.
        """
        self._echo_window.append(rms)
        seeded = len(self._echo_window) >= 8   # keep in step with `echo_seeded`
        if seeded:
            measured = float(np.percentile(self._echo_window, 15))
        else:
            measured = float(min(self._echo_window))

        # Above this, the window does not contain echo — it contains you, and
        # believing it would set a bar your own voice cannot clear (see
        # CFG.ECHO_MAX_RATIO). Nothing is learned from such a window: the floor
        # keeps whatever the last credible measurement was, and neither latch
        # fires, so an episode that opens with you already talking simply has
        # no echo estimate rather than a wrong one — and the bar falls back to
        # the room's own noise floor, which is the openable direction.
        #
        # Not a permanent refusal. The frame still went into the window, so as
        # soon as your syllables leave gaps in it the low percentile drops back
        # under the ceiling and measurement resumes by itself.
        if measured > CFG.BARGE_IN_MIN_RMS * CFG.ECHO_MAX_RATIO:
            return

        self._echo_floor = measured
        if seeded and measured > CFG.BARGE_IN_MIN_RMS:
            self._heard_echo = True
            self._coupled = True

    def interrupt_bar(self, while_playing: bool, continuation: bool = False) -> float:
        """The level you have to beat to interrupt."""
        snr = CFG.CONTINUATION_SNR if continuation else CFG.BARGE_IN_SNR
        bar = max(self._noise_floor * snr, CFG.BARGE_IN_MIN_RMS)
        if while_playing and self._heard_echo:
            # It can hear itself. Beating the room is no longer sufficient —
            # you have to beat its own voice.
            bar = max(bar, self._echo_floor * CFG.ECHO_SNR)
        return bar

    def _loud_enough_to_interrupt(
        self, rms: float, while_playing: bool = False, continuation: bool = False
    ) -> bool:
        return rms >= self.interrupt_bar(while_playing, continuation)

    # -- how much silence ends a turn ----------------------------------------

    def _offer_rhythm(
        self, gaps: list[int], voiced: int, total: int, was_barge: bool
    ) -> int:
        """Hand this utterance's rhythm to the estimate, provisionally.

        Returns a token the session settles later, or 0 for a sample that never
        should have been offered at all.
        The barge case is filtered HERE rather than downstream because this is
        the only layer that knows it: by the time the session has a transcript,
        "the user was talking over a live reply" has become "they took a turn". People
        interrupt faster than they converse — an interruption is urgent and
        clipped by construction — so letting one into the baseline teaches the
        estimate that clipped speech is the user's normal rhythm and shortens the
        floor, which makes it cut them off more. Everything else this window
        excludes (echo, a stranger, a noise that transcribed to nothing, a turn
        we cut off) needs the transcript, so it is settled by the session.
        """
        ms_per_frame = CFG.VAD_FRAME / CFG.SAMPLE_RATE * 1000
        if was_barge or not CFG.RHYTHM:
            return 0
        return self.rhythm.offer(rhythm.Sample(
            gaps_ms=[g * ms_per_frame for g in gaps],
            voiced_ms=voiced * ms_per_frame,
            total_ms=total * ms_per_frame,
        ))

    def _rearm_pause_ask(self) -> None:
        """A new pause begins: the gate may ask about it again.
        Its own method because it is three fields that must move together
        and they keep arriving one at a time. Called from the voiced branch
        of the listen loop (the user's voice closed the old pause) and from
        `_reset_turn_gate`.
        """
        self._asked_this_pause = False
        self._asked_at_floor = False
        # The veto belonged to the pause the user's voice just closed, so the dead
        # air of any LATER firing cannot be measured from it.
        self._last_veto_silence = 0

    def _reset_turn_gate(self) -> None:
        """Everything the prosody gate remembers is per-utterance.

        All of it together, in one place, because it is one fact split five
        ways and the hysteresis and hold-wall additions made "did I clear them
        all" a question worth not having to ask at three call sites.
        """
        self._rearm_pause_ask()
        self._veto_streak = 0
        self._first_veto_at = 0.0
        self._confident_veto_at = 0.0

    def turn_floor_state(self, began_as_barge: bool = False,
                         continuation: bool = False) -> str:
        """Who holds the floor for the utterance in flight. See floor.py.

        Asked at the PAUSE, not at the utterance open, and that is the whole
        repair for the 22-second hold: the barge path is only reachable while
        `not in_speech`, so an utterance that opened in a gap and then had a
        reply start over the top of it was stuck in the conversational state
        with no way out except committing.
        `continuation` is the listen loop's answer to "is this the user finishing
        the sentence we started talking over?" — see there for how it is
        computed and why it is latched at the open. It is what keeps the rest
        of a sentence we cut into from being priced as an interruption
        (floor.CONTINUING).
        """
        if not CFG.TURN_FLOOR_STATES:
            self._floor_accelerate = True
            return floor.LEADING
        try:
            awaiting = bool(self.awaiting_answer())
        except Exception:
            awaiting = False    # a broken callback must not change the gate
        provisional = floor.state(
            busy=bool(self.is_busy()),
            began_as_barge=began_as_barge,
            awaiting=awaiting,
            continuation=continuation,
        )
        self._floor_accelerate = True
        # An empty partial is not evidence either way for `_fast_path_ok`
        # below, and never was — but here that used to mean the accelerated
        # 500/900ms floor applied UNCONDITIONALLY, because that floor expires
        # before the rolling tail ever publishes a first word (ASR_CHUNK_MIN_MS
        # / ASR_TAIL_MS). Nearly all logged `skip` rows
        # in production — it was being asked a question it had no evidence to
        # answer, on every single accelerated pause.
        #
        # The fix is not "hand it to LEADING" — that re-arms the prosody veto,
        # which scores a barged one-word fragment as confidently "unfinished"
        # and is exactly what produced a 22-second hold. It is
        # `floor.policy(..., accelerate=False)`: keep the veto off and the
        # hold bounded (both states already do that), just stop shortening the
        # clock while there is nothing yet to judge. Once a word arrives,
        # `_fast_path_ok` takes over exactly as before.
        if (provisional in (floor.INTERRUPT, floor.ANSWERING)
                and not self._partial_snapshot.strip()):
            self._floor_accelerate = False
            return provisional
        # Rule 3, and the clause that makes both accelerated states safe: the
        # short floor is withdrawn the moment the utterance stops looking like
        # a floor bid. Re-asked here, against the live partial, rather than
        # decided when the utterance opened — because you cannot know in
        # advance whether the user is saying "yes" or "yes, but only the first
        # part, because...". Start accelerated, hand straight back to the
        # ordinary floor and the ordinary gate the moment either signal says
        # this is not a short bid.
        # Word count used to be the only test, and only ANSWERING carried it —
        # INTERRUPT had no withdrawal clause at all. That asymmetry is exactly
        # how "Oh, okay, so" (three words, said over a live reply) rode the
        # flat INTERRUPT floor to a cut-off: `words > 3` was False at exactly
        # three words, by one word. Both states now run the same test, and it
        # is two conditions, not one — `_fast_path_ok` — because word count
        # alone missed that case and a DURATION term (tried and killed) does
        # not fix it either. `endpoint_state` does: it is already computed for
        # every partial and was simply being discarded in these two states.
        # Without this, every question we ask (or every reply we give) would
        # put the user on a hair trigger, and a considered answer with a thinking
        # pause in it would get cut off — which is the OTHER failure of
        # the original one, merely moved somewhere new. With it, the only thing ever
        # accelerated is an utterance that still reads as a short, complete
        # bid, so this cannot cut anyone off: by the time there is enough said
        # (or enough hesitation) to look like a real turn, it is gone.
        # It withdraws the ACCELERATION and nothing else. Previously it
        # returned `floor.LEADING`, which is a different and much larger claim:
        # LEADING swaps the whole Policy — `veto` False→True, `bounded_hold`
        # True→False — so a long interruption had the prosody veto re-armed on
        # exactly the utterance shape this file says it is inverted on. The
        # cost: two vetoes and then a wall. The user was talking over a live
        # reply and had to hold 2.7 seconds of silence
        # before the system would accept that they had spoken, while the reply
        # went on over the top of them. Across the whole 11 023-row turn log
        # there is not one `state: "interrupt"` row that ever reached the
        # prosody gate: every interruption longer than two words was
        # relabelled `leading` here first, so this clause was the only path
        # any of them took.
        # Same move as the empty-partial clause above, for the same reason and
        # with the same guarantee: `veto=False` means nothing can hold the turn
        # open, so a hang stays structurally impossible — the turn only starts
        # later, at the user's measured floor instead of a flat 900 ms.
        # What this deliberately gives up, named because it is a real cost: an
        # INTERRUPT-provisional utterance that trails off mid-clause now commits
        # at the learned floor rather than earning LEADING's bounded dangling
        # hold and a veto on top of it (`_end_of_turn_frames`, `bounded_hold`).
        # That is the shape — see scripts/test_interruptions.py §4,
        # where a pair was held to the 2496 ms wall. The
        # patience for a sentence WE talked over comes from floor.CONTINUING,
        # which is untouched here, and a commit that turns out to be early is
        # still stitched by `session._await_continuation`. Patience for a
        # sentence said over us on purpose is what the user asked us to stop paying.
        # `TURN_AWAIT_MAX_WORDS` (2) was re-examined at the same time and left
        # alone. It now decides only which floor applies — flat 900 ms vs the user's
        # learned ~1300 ms — and "no, hang on" waiting one extra pause-length
        # is a far cheaper error than "Oh, okay, so" riding the flat floor into
        # a cut-off, which is the logged failure that set it to 2.
        if provisional in (floor.INTERRUPT, floor.ANSWERING) and not _fast_path_ok(
                self._partial_snapshot):
            self._floor_accelerate = False
            return provisional
        return provisional

    def floor_frames(self, state: str = floor.LEADING) -> int:
        """The minimum silence before end-of-turn is even considered.
        Not the decision — the floor under it. With RHYTHM on this is measured
        from the user's own within-utterance pauses over a rolling window and moves
        with how they are talking right now; with it off it is the flat
        END_OF_TURN_SILENCE_MS this file used to live by.
        The learned floor applies while the user is LEADING or CONTINUING, and also
        while INTERRUPT/ANSWERING has withdrawn its own acceleration for want
        of a partial to judge (`turn_floor_state`, `self._floor_accelerate`) —
        never because they earned it by their rhythm, only because there is
        nothing else to wait on yet. It was measured from the user's conversational
        rhythm, and neither an interruption nor a one-word answer to a
        question we asked is that — rhythm.py already refuses to LEARN from
        interrupting speech for the same reason, and this is the other half
        of that argument.
        """
        policy = floor.policy(state, accelerate=self._floor_accelerate)
        if policy.floor_ms is not None:
            return CFG.frames_for_ms(int(policy.floor_ms))
        if CFG.RHYTHM:
            return self.rhythm.floor_frames
        return CFG.frames_for_ms(CFG.END_OF_TURN_SILENCE_MS)

    def _end_of_turn_frames(self, state: str = floor.LEADING) -> float:
        """How much silence this particular turn needs, given what the user has said.

        Re-asked every frame of a silence run rather than fixed when the run
        opens, and that is deliberate: the partial keeps moving DURING the
        silence. The chunk cut fires at ASR_CHUNK_GAP_MS and its real
        transcription lands a few hundred milliseconds later, so a turn that
        looked finished at 400 ms of silence can be revealed as dangling at
        700 ms and have its window reopened — and the reverse, a hold that
        collapses the moment the words complete. Fixing the window at the top
        of the run would throw all of that away.

        Three answers, and the third is the one that keeps this honest:
        - **unfinished** → hold well past the floor, bounded by a MULTIPLE of
          the learned rhythm floor rather than a flat number
          (END_OF_TURN_INCOMPLETE_FLOOR_MULT, hard-capped by
          END_OF_TURN_INCOMPLETE_MAX_MS) — "Right now what we need is" still
          earns real extra patience, but the hold is finite so the gate is
          guaranteed to be asked again rather than suppressed until
          MAX_UTTERANCE_MS. This used to return `float("inf")` unconditionally
          in LEADING, and that did not merely hold the turn open: it kept
          `_prosody_gate` from being called at all, and the wall AND the
          floor re-ask both live inside that function. 98 of 269 walls were a
          single early veto running unbroken to the wall for exactly this
          reason. Restoring the ability to ask commits nothing early — a
          genuinely unfinished sentence is still free to be vetoed again and
          hold to the wall.
        - **finished** → fire early, at a fraction of the floor. This is where
          the speed comes from, and it is only safe because it is conditional:
          the post-hoc `_await_continuation` net still catches a sentence that
          read complete and wasn't, so being wrong here costs a few hundred
          milliseconds rather than the turn. An early veto that latches breaks
          that promise: it costs the
          2.5 s — and its floor re-ask is what makes it true again.~wall, ~2.5 s — and the floor re-ask is what keeps it true.~2.5 s — and its floor re-ask is what makes it true again.
          Not while the user is CONTINUING (`floor.Policy.may_shorten`): inside the
          continuation window an early commit is wrong 46% of the time, and
          "But this is fundamentally wrong, right?" is a complete question
          that was the middle of the user's sentence. There, finished buys exactly
          the floor — never less.
        - **nothing to judge** → the floor, unchanged. This is not a corner
          case, it is most short turns: below ASR_CHUNK_MIN_MS no chunk is ever
          cut, and the rolling tail needs two agreeing passes before it shows a
          word, so a one-second "yeah, do it" often reaches the gate with an
          empty partial. `endpoint_state("")` is "dangling", so treating an
          absent partial as evidence would silently add the full hold to every
          short answer in the session. Absence of words is not evidence of an
          unfinished sentence.
        """
        base = self.floor_frames(state)
        if not (CFG.SEMANTIC_ENDPOINT and CFG.SEMANTIC_ENDPOINT_LIVE):
            return base
        partial = self._partial_snapshot
        if not partial.strip():
            return base
        policy = floor.policy(state, accelerate=self._floor_accelerate)
        if endpoint.endpoint_state(partial) == "done":
            if policy.may_shorten:
                return max(1.0, base * CFG.END_OF_TURN_COMPLETE_FACTOR)
            return base
        # A fragment said over our reply, or in answer to "may I push to
        # main?", must not get extra patience for reading dangling — that is
        # the case where waiting longer is the failure rather than the
        # courtesy, and Whisper renders a barged one-word "wait" without
        # punctuation, which reads dangling to `endpoint_state`.
        # This line used to be defensive only: `turn_floor_state` handed every
        # dangling INTERRUPT/ANSWERING back to LEADING before it could arrive
        # here. It does not (see there), so this is now the
        # live clause for a long interruption that trails off — the user's 39-word
        # "And basically... Basically, like," ends dangling, and under the old
        # handback the bounded hold plus the veto is what cost the user 2688 ms of
        # enforced silence. Here it costs the user their learned floor and no more.
        if policy.bounded_hold:
            return base
        # The dangling hold: bounded to a multiple of `base` — which, right
        # here, IS the learned rhythm floor (LEADING with RHYTHM on is the
        # only way to reach this line; see `floor_frames`) — rather than a
        # flat millisecond figure, so it moves with how the user is talking now
        # instead of a number guessed once and left. Multiplying `base`
        # rather than reading `self.rhythm.floor_ms` a second time also keeps
        # this honest when RHYTHM is off: `base` is already the flat
        # END_OF_TURN_SILENCE_MS fallback in that case, the same source
        # everything else in this function uses.
        #
        # Hard-clamped well clear of RHYTHM_MAX_FLOOR_MS so a drifted floor
        # cannot bring the old unconditional inf back by the back door.
        bound = min(
            CFG.frames_for_ms(CFG.END_OF_TURN_INCOMPLETE_MAX_MS),
            int(base * CFG.END_OF_TURN_INCOMPLETE_FLOOR_MULT),
        )
        return max(base, bound)

    def _voice_audio(self, ended_silence: int) -> np.ndarray:
        """The last few seconds of the user actually TALKING, for the voice gates.

        Read off `_turn_tail`, the ring that incremental ASR does not eat, so
        it still contains speech on a turn whose `captured` buffer has been
        reduced to the closing pause (see the caller for how that happens and
        what it cost). Trailing silence is trimmed the same way the prosody
        model trims it — a few frames of run-off kept, the rest dropped —
        because a voiceprint averaged over seconds of room tone is a
        fingerprint of the room.
        Empty is a legitimate answer: an utterance made entirely of frames the
        VAD called silence has nothing here to judge, and the callers are
        required to treat that as "no evidence" rather than "not the user".
        """
        frames = list(self._turn_tail)
        if not frames:
            return np.zeros(0, dtype=np.float32)
        drop = min(max(0, ended_silence - 3), max(0, len(frames) - 1))
        if drop:
            frames = frames[:-drop]
        if not frames:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(frames)

    # -- the corpus retain buffer --------------------------------------------
    # Three small methods rather than inline code in the listen loop, because
    # the buffer has to be opened, fed, taken and abandoned from five
    # different places in that loop and getting any one of them wrong is
    # invisible: the clip is simply short, and short clips are what this
    # exists to stop. See `_retain` in `__init__`.

    def _retain_begin(self, frames: list[np.ndarray]) -> None:
        """Open a fresh whole-utterance buffer for the turn starting now.
        Called at BOTH starts — ordinary speech and barge — beside the
        `_turn_tail` seeding it mirrors, and after `_reset_chunks`, which is
        what discards the last utterance's leftovers. Seeded from `captured`
        rather than from the current frame so the preroll (and, on a barge,
        the confirmation window) is in the clip: the user's first syllable is
        usually in there, and a corpus that starts a word late is a corpus
        of clipped onsets.

        The flags are read HERE, once per utterance, rather than per frame:
        a flag flipped mid-sentence would otherwise produce a clip with a
        hole in it, which is a worse artefact than either answer.
        """
        self._retain_on = (
            (CFG.CORPUS_RETAIN or CFG.SAVE_AUDIO) and not CFG.INCOGNITO)
        self._retain, self._retain_n, self._retain_capped = [], 0, False
        self._retain_cap = max(
            0, int(CFG.SAMPLE_RATE * CFG.CORPUS_RETAIN_MAX_MS / 1000))
        if not self._retain_on:
            return
        for f in frames:
            self._retain_frame(f)

    def _retain_frame(self, frame: np.ndarray) -> None:
        """One frame into the corpus buffer, up to the ceiling.

        `MAX_UTTERANCE_MS` is 300 s, so an unbounded buffer is ~19 MB of
        float32 for a single stuck-microphone utterance. `CORPUS_RETAIN_MAX_MS`
        bounds it, and reaching it latches `_retain_capped`, which rides into
        the clip's own jsonl row. A clip that stops early must say it stopped
        early — the whole of this bug was audio that went missing without
        anything on disk disagreeing with it.
        """
        if not self._retain_on or self._retain_capped:
            return
        room = self._retain_cap - self._retain_n
        if room <= 0:
            self._retain_capped = True
            return
        if len(frame) > room:
            frame = frame[:room]
            self._retain_capped = True
        self._retain.append(frame)
        self._retain_n += len(frame)

    def _take_retained(self) -> "corpus_retain.Retained | None":
        """The whole utterance, handed over and cleared in one move.

        `None` when nothing was recording, which is every ordinary session.
        The session falls back to `audio` in that case and behaves exactly as
        it did before this buffer existed, which is also what keeps every
        direct caller — the tests, the text-mode path — working unchanged.

        Taken unconditionally at end of turn, before the accept/reject
        branch, for the same reason `_take_chunks` is: an utterance that gets
        rejected at the door must not leave its audio attached to the next
        one.
        """
        frames, capped, on = self._retain, self._retain_capped, self._retain_on
        self._retain, self._retain_n = [], 0
        self._retain_capped = self._retain_on = False
        if not on:
            return None
        return corpus_retain.Retained(
            np.concatenate(frames) if frames else np.zeros(0, np.float32),
            capped=capped)

    def _retain_discard(self) -> None:
        """Throw the buffer away: this utterance is not going to happen."""
        self._retain, self._retain_n = [], 0
        self._retain_capped = self._retain_on = False

    def _prosody_gate(self, silent_run: int, voiced_count: int,
                      min_voiced: int, state: str = floor.LEADING) -> bool:
        """Smart Turn's look at this pause. True = commit the turn.

        Only ever called at the moment the ordinary gate has already decided
        to commit — so returning True changes nothing, and returning False is
        a veto that holds the turn open.

        At most twice per pause, and only when the two asks are different
        questions. The first can arrive early, on a clock the words cut to
        END_OF_TURN_COMPLETE_FACTOR of the floor, and is asked to OVERRULE the
        clock at the raised bar. If it vetoes, the second is asked when the
        silence actually reaches the floor — nothing is being overruled any
        more, so it is judged at the ordinary bar. An ask that already had the
        floor under it has no second question to ask and latches as before.

        The veto is bounded three ways
        (config: SMART_TURN_WALL_MS/_WALL_FLOORS, SMART_TURN_VETO_CAP,
        SMART_TURN_HOLD_MS), and all three are deterministic
        clock-and-counter checks: no model output can keep the session hung.

        A held pause that then gets CLOSED by more speech is the payoff
        beyond politeness: that gap enters the rhythm window as an observed
        long mid-thought pause — exactly the censored sample rhythm.py says
        it can never normally see — so a correct veto also teaches the floor.
        None of that applies when the user is interrupting us or answering us. This
        model was trained on, and is only meaningful for, the case where the
        speaker holds the floor and might be pausing mid-thought. Asked about
        a one-word "wait" thrown over our reply it answers p≈0.01 "unfinished"
        — correctly, as prosody, and catastrophically, as policy. So in those
        two states it is not consulted at all rather than consulted and
        second-guessed: `floor.policy(state).veto` is the one switch. It is
        consulted again while the user is CONTINUING — the rest of a sentence we
        talked over is the conversational case this model was trained on,
        whatever `busy` says.
        That switch used to fire silently. The whole turn log carried `state`
        with exactly one value —
        `"leading"` — across every row that names one, because this was the
        only permissive return with no log call: it commits 64% of accepted
        utterances with nothing written down, and those hold 74-80% of every
        cut-off in the log. It cannot be tuned blind, so it now writes a `skip`
        row — `reason="policy"` names which of the (currently one) silent paths
        fired, so a later path can log under the same outcome without this one
        changing shape.
        """
        if not (CFG.SMART_TURN and self.turn_model.available):
            return True
        frames_floor = self.floor_frames(state)
        if not floor.policy(state, accelerate=self._floor_accelerate).veto:
            self.turn_model.log(
                "skip", reason="policy", state=state,
                # "fast" is the flat 500/900ms floor; "learned" is
                # `turn_floor_state` withdrawing it for want of a partial to
                # judge — the two used to be
                # indistinguishable in this row, which is exactly why the
                # withdrawal clause's no-op in production went unnoticed.
                floor_src="fast" if self._floor_accelerate else "learned",
                silence_ms=silent_run * CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE,
                floor_ms=self.rhythm.floor_ms,
                voiced_ms=voiced_count * CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE,
                words=len(self._partial_snapshot.split()))
            return True
        # Which of the two questions is on the table right now. Read once, and
        # used for all three of: the latch below, the bar, and the log row.
        floor_met = silent_run >= frames_floor
        # The wall, and the ONE place either half of it is computed.
        #
        # The absolute half is measured (design §2.12.5, vori/wall.py): it
        # started as a flat 2500ms nobody had ever checked against this
        # person or this machine, and it now moves over [1500, 4000] on the
        # dead air its own firings cost. The relative half is
        # `SMART_TURN_WALL_FLOORS` read straight off CFG and it is FIXED —
        # deliberately, and permanently. Two adaptive terms inside one
        # `max()` would make the wall unattributable: the log row says what
        # the wall was, and with both halves moving nothing could say which
        # of them said so. `scripts/test_wall.py` asserts this structurally,
        # here, by name.
        wall_abs = self.wall.frames
        wall_rel = int(frames_floor * CFG.SMART_TURN_WALL_FLOORS)
        wall = max(wall_abs, wall_rel)
        if silent_run >= wall:
            silence_ms = silent_run * CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE
            # Which half fired is the attribution, and it is handed over
            # rather than re-derived, so `wall.py` never has to know that
            # `SMART_TURN_WALL_FLOORS` exists. A firing the relative half
            # caused measures the FLOOR's generosity, not this term's.
            self.wall.observe_firing(
                silence_ms=silence_ms,
                veto_silence_ms=(self._last_veto_silence
                                 * CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE),
                absolute_bound=wall_abs >= wall_rel)
            self.wall.note_wall_fired(clock.now())
            self.turn_model.log(
                "wall", silence_ms=silence_ms,
                floor_ms=self.rhythm.floor_ms, streak=self._veto_streak,
                # The live absolute term, and whether it is what fired. The
                # row used to carry neither, which is why the multiplier sat
                # unexamined for 6415 rows: nothing written down could tell
                # a long wall caused by a stretched floor from a long wall
                # caused by the constant.
                wall_ms=round(self.wall.ms, 1),
                wall_abs=bool(wall_abs >= wall_rel),
                state=state)
            return True
        # The third bound, and the one the hold slipped between:
        # the wall measures ONE continuous silence and the user kept closing it with
        # more speech, while the cap counts vetoes with no clock attached. So
        # three vetoes spread over 22 seconds satisfied neither. This is wall
        # clock since the first veto of this utterance — a backstop, set
        # generously, and only reachable in the state where holding is right.
        if (self._first_veto_at
                and CFG.SMART_TURN_HOLD_MS > 0
                and (clock.now() - self._first_veto_at) * 1000
                >= CFG.SMART_TURN_HOLD_MS):
            self.turn_model.log(
                "hold-wall", streak=self._veto_streak,
                held_ms=(clock.now() - self._first_veto_at) * 1000,
                floor_ms=self.rhythm.floor_ms, state=state)
            return True
        # The latch, and the one place it is allowed to let go.
        # An early ask is a question asked against a clock the words shortened
        # to END_OF_TURN_COMPLETE_FACTOR of the floor, at the raised bar. When
        # it vetoed, this used to hold for the whole rest of the pause — so an
        # early "no" at ~740 ms did not mean "wait for the floor at ~1230 ms",
        # it meant "wait for the wall at ~3700 ms". Measured across 3164 log
        # rows: median
        # 2543 ms of extra silence per early veto that then hit a wall, over
        # 121 of them, against a median 420 ms head start on the 314 early
        # commits. The speed feature, when it failed, made the turn slower than
        # not having it at all.
        #
        # So the early veto now means what the docstring above always claimed
        # it meant: wait for the floor and ask again. Once. The second ask is
        # a genuinely different question — the clock is no longer shortened, so
        # `commit_threshold` puts it at the ordinary SMART_TURN_EAGERNESS
        # rather than the _EARLY bar, and nothing is being overruled. Simulated
        # against the log's own ground truth (a veto followed by a wall = the
        # pause really was the end), holding p fixed: 39 of 121 genuine turn
        # ends released at the floor instead of the wall, 2424 ms sooner each,
        # for 33 of 228 mid-thought pauses committed over — and those are the
        # case `_await_continuation` exists to stitch.
        #
        # Two asks is the ceiling, not a step toward polling. Re-asking every
        # frame is exactly what the hysteresis below exists to defend against:
        # p is noisy across samples of a sliding window, and enough draws will
        # eventually produce a high one.
        if self._asked_this_pause and (self._asked_at_floor or not floor_met):
            return False        # nothing new to ask; the wall or the user's voice
        # The non-speech floor: fed a cough, this model answers "finished"
        # with total confidence, so anything under the utterance minimum is
        # simply not asked about — it commits and gets discarded downstream
        # the way it always did.
        if voiced_count < min_voiced:
            return True
        # True only on the floor re-ask of a pause that was already vetoed
        # early — the latch above is the only way to arrive here twice.
        reask = self._asked_this_pause
        self._asked_this_pause = True
        self._asked_at_floor = floor_met
        if self._veto_streak >= max(1, CFG.SMART_TURN_VETO_CAP):
            self.turn_model.log("cap", streak=self._veto_streak,
                                floor_ms=self.rhythm.floor_ms, state=state)
            return True
        frames = list(self._turn_tail)
        # Trim the pause itself down to what the model saw in training —
        # speech that ends shortly after it ends, not a lengthening void.
        trim = CFG.frames_for_ms(CFG.SMART_TURN_TAIL_TRIM_MS)
        drop = min(max(0, silent_run - trim), max(0, len(frames) - 1))
        if drop:
            frames = frames[:-drop]
        if not frames:
            return True
        p, secs = self.turn_model.predict(np.concatenate(frames))
        # Which question is this model being asked? If the clock is already
        # satisfied it is being asked to CONFIRM; if the semantic gate cut the
        # required silence to a fraction of the floor because the words read
        # finished, it is being asked to sign off on a shortened clock. Those
        # are not the same claim and they do not deserve the same bar both
        # gates passed by the narrowest possible margin on the same pause and
        # their two coin flips multiplied into a confident commit that spoke
        # over the user.
        now = clock.now()
        recent_veto = bool(
            self._confident_veto_at
            and (now - self._confident_veto_at) * 1000
            <= CFG.SMART_TURN_HYSTERESIS_MS)
        bar = floor.commit_threshold(
            floor_met=floor_met, recent_veto=recent_veto)
        commit = p >= bar
        if not commit:
            # The cap counts PAUSES the model has held, not inferences spent
            # on them: its charter (config.py) is "a model that has said 'not
            # done' this many times about one turn has stopped being evidence",
            # and one pause asked twice is still one turn the model held. Let
            # the re-ask increment and a cap of 3 would silently become a cap
            # of 1.5 — the gate standing down a whole pause sooner, which is
            # the commit-over-the user direction, and a bound nobody asked me to
            # loosen. The re-ask is bounded by being at most one per pause; it
            # does not need the cap to bound it as well.
            if not reask:
                self._veto_streak += 1
            if not self._first_veto_at:
                self._first_veto_at = now
            # The LAST veto of this pause, in frames of silence, overwritten
            # by the re-ask if there is one. Everything after this point is
            # silence the gate is no longer allowed to ask about, so it is
            # where the wall's dead air starts being counted (wall.py).
            self._last_veto_silence = silent_run
            # Hysteresis is per-inference, not per-pause, and deliberately so:
            # this is the memory that stops a noisy high sample overturning a
            # confident low one taken seconds ago, and the re-ask is exactly
            # such a second sample. A confident early veto therefore holds the
            # re-ask to the _EARLY bar rather than letting it down to 0.8.
            if p <= CFG.SMART_TURN_VETO_CONFIDENT:
                self._confident_veto_at = now
        self.turn_model.log(
            "commit" if commit else "veto",
            prob=p, eagerness=bar,
            silence_ms=silent_run * CFG.VAD_FRAME * 1000 / CFG.SAMPLE_RATE,
            floor_ms=self.rhythm.floor_ms, infer_ms=secs * 1000,
            streak=self._veto_streak, state=state,
            early=not floor_met, reask=reask, hysteresis=recent_veto)
        if CFG.DEBUG:
            ui.event(
                "system",
                f"[turn] {state} p={p:.2f} {'≥' if commit else '<'} {bar:.2f}"
                f"{' (early)' if not floor_met else ''}"
                f"{' (re-ask at floor)' if reask else ''}"
                f"{' (after veto)' if recent_veto else ''} — "
                f"{'commit' if commit else 'veto'} ({secs * 1000:.0f}ms)",
                ui.DEBUG)
        return commit

    def _confirm_barge_in(
        self, preroll: list[np.ndarray], continuation: bool = False
    ) -> tuple[str, list[np.ndarray], int, int, str]:
        """Duck, buy BARGE_CONFIRM_MS of your voice, and classify it.

        Returns (decision, extra_frames, trailing_silent_frames, voiced_frames,
        text). The text is carried out rather than left behind because the
        caller has to be able to say WHAT it discarded when the decision isn't
        "speech" — a drop with no record of the words is the bug this whole
        path was audited for.
        The frame counts are handed back so that a confirmed interruption
        resumes the normal turn state machine mid-flight rather than restarting
        it — if you said "can I interrupt you" and stopped, the silence at the
        end of this window is already most of the endpoint gate, and re-counting
        it from zero would add a second of latency to every interruption.

        This blocks the listen thread for the length of the window plus one
        transcribe. Nothing is dropped: frames keep arriving into `self._frames`
        from the device callback and are read back in order afterwards.

        Except on an early cut (CFG.BARGE_EARLY_CUT, `may_cut_early`): then it
        returns "speech" with no text the moment the window closes, and the
        transcribe runs on `_barge_verdict` instead — see `_barge_retraction`.
        """
        self.on_barge_candidate()

        want = CFG.frames_for_ms(
            CFG.CONTINUATION_CONFIRM_MS if continuation else CFG.BARGE_CONFIRM_MS
        )
        # How little it takes to conclude nothing is there. Both are measured
        # from the start of the window, not from the trigger, because the
        # trigger's own sustain already established that something happened —
        # the question here is whether it is still happening.
        abandon_after = CFG.frames_for_ms(CFG.BARGE_ABANDON_SILENCE_MS)
        min_voiced = CFG.frames_for_ms(CFG.BARGE_MIN_VOICED_MS)
        edge_after = (CFG.frames_for_ms(CFG.BARGE_CONFIRM_EDGE_MS)
                      if CFG.BARGE_CONFIRM_EDGE_MS > 0 else 0)
        extra: list[np.ndarray] = []
        silent_run = 0
        voiced = 0
        abandoned = False
        for _ in range(want):
            frame = self._next_frame()
            if frame is None:
                break
            extra.append(frame)
            # The bar here is the normal one, not the raised barge-in one. We
            # already know something is happening; this is only counting how the
            # window ends so the endpoint gate can be resumed honestly.
            if self._speech_prob(frame) >= CFG.VAD_THRESHOLD:
                voiced += 1
                silent_run = 0
            else:
                silent_run += 1
            # It stopped. A cough, a chair, a leaked syllable of our own echo —
            # whatever it was is over, and sitting out the rest of the window
            # plus a Whisper pass to establish that is the entire difference
            # between a false duck reading as a breath and reading as a fault.
            # This is what makes the lowered trigger bars affordable: the dip
            # is what you hear, and this is what makes the dip short.
            if silent_run >= abandon_after and voiced < min_voiced:
                abandoned = True
                break
            # The other way the window ends early: enough of a voice, and
            # then it stopped — the word is said ("Stop." is ~300 ms).
            if edge_after and voiced >= min_voiced and silent_run >= edge_after:
                break

        if abandoned:
            if CFG.BARGE_LOG:
                ui.event(
                    "system",
                    f"{'':>3}⤷ barge abandoned — {voiced} voiced frames in "
                    f"{len(extra)}, nothing to transcribe", ui.DEBUG)
            # "noise", not "echo": we genuinely do not know what it was, and
            # only the caller's cancel path depends on it not being "speech".
            return "noise", extra, silent_run, voiced, ""

        audio = np.concatenate(preroll + extra) if (preroll or extra) else np.zeros(0, np.float32)

        # Enough of a voice that kept going, and nothing suggesting it is
        # ours: stop the reply now and read the words afterwards. The Whisper
        # pass below took 0.6 s idle and 2-14 s with Kokoro synthesising on
        # the same cores, and the
        # stop used to wait for it. Here the cut lands at the end of this
        # window; `_barge_verdict` carries the classification, and the listen
        # loop discards the provisional utterance and asks for the reply back
        # if the words say it was echo, a nod or noise.
        if voiced >= min_voiced and len(audio) and self._may_cut_early():
            self._barge_verdict = self._submit_barge_verdict(audio, continuation)
            return "speech", extra, silent_run, voiced, ""

        decision, text = self._classify_barge_audio(audio, continuation)
        return decision, extra, silent_run, voiced, text

    def _may_cut_early(self) -> bool:
        """The session's predicate, never allowed to raise into the loop."""
        try:
            return bool(self.may_cut_early())
        except Exception as e:  # noqa: BLE001 — a predicate failing means "no"
            if CFG.DEBUG:
                ui.event("error", f"[ears] may_cut_early failed: {e}", ui.DEBUG)
            return False

    def _submit_barge_verdict(self, audio: np.ndarray, continuation: bool
                              ) -> concurrent.futures.Future:
        """Classify an early-cut barge off the listen thread. Its own single
        worker, not the chunk pool: the provisional utterance's own chunks
        are about to queue there, and the verdict must not wait behind them.
        """
        if self._barge_pool is None:
            self._barge_pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="barge-verdict")
        return self._barge_pool.submit(
            self._classify_barge_audio, audio, continuation)

    def _classify_barge_audio(self, audio: np.ndarray, continuation: bool
                              ) -> tuple[str, str]:
        """Transcribe a barge clip and classify it: (decision, text)."""
        text = ""
        if len(audio):
            try:
                text, _ = self.transcribe_barge(audio)
            except Exception as e:
                # If we can't hear what you said we can't classify it. Treating
                # that as a real interruption keeps the loud-and-deliberate case
                # working when ASR is the thing that's broken.
                if CFG.DEBUG:
                    ui.event("error", f"[ears] barge transcribe failed: {e}", ui.DEBUG)
                return "speech", ""

        decision = self.classify_barge(text)
        if CFG.BARGE_LOG:
            # The per-decision barge trace: the single noisiest thing on screen,
            # and the evidence every threshold in config.py was moved by. Demoted
            # to debug rather than deleted
            ui.event(
                "system",
                f"{'':>3}⤷ barge {decision}{' (continuation)' if continuation else ''}: "
                f"{text[:60]!r} "
                f"(bar {self.interrupt_bar(True, continuation):.4f}, "
                f"echo {self._echo_floor:.4f})",
                ui.DEBUG,
            )
        return decision, text

    def _barge_retraction(self, wait: float) -> tuple[str, str] | None:
        """Settle the early cut's verdict: (decision, text) when it says the
        cut was wrong, None when it upheld it, has not landed yet (`wait` 0),
        or did not land within `wait`. Clears the pending verdict whenever
        it settles or times out, so it is read at most once."""
        fut = self._barge_verdict
        if fut is None:
            return None
        if wait <= 0 and not fut.done():
            return None
        self._barge_verdict = None
        try:
            decision, text = fut.result(timeout=max(0.0, wait))
        except concurrent.futures.TimeoutError:
            drops.trace("barge_early_cut", decision="pending",
                        waited_s=round(wait, 3))
            return None
        except Exception as e:  # noqa: BLE001 — the cut stands, as on ASR failure
            drops.trace("barge_early_cut", decision="failed", error=repr(e))
            return None
        drops.trace("barge_early_cut", decision=decision, text=text)
        return None if decision == "speech" else (decision, text)

    def transcribe_barge(self, audio: np.ndarray) -> tuple[str, float]:
        """The barge classification's transcribe: the backend's cheap
        variant (`tiny.en` on whisper_onnx) under its own lock, so it waits
        neither for the full tier's price nor behind a chunk pass already
        holding `_whisper_lock`. The ordinary `transcribe` where the backend
        offers no variant."""
        model = getattr(self, "_barge_whisper", None)
        if model is None:
            return self.transcribe(audio)
        return self._transcribe_pass(
            audio, self._barge_lock,
            lambda a: model.transcribe(a, self._initial_prompt() or None),
            model=f"barge-{getattr(model, 'tier', '?')}")

    def _load_barge_whisper(self) -> None:
        """Open the barge variant, if the backend has one, and warm it off
        the boot path. Any failure leaves `_barge_whisper` None — the barge
        pass then uses the main model, as it always did."""
        if not CFG.BARGE_TINY_STT:
            return
        make = getattr(self._whisper, "barge_variant", None)
        if make is None:
            return
        try:
            model = make()
        except Exception as e:  # noqa: BLE001 — optional, never a boot fault
            if CFG.DEBUG:
                ui.event("error", f"[ears] barge model unavailable: {e}", ui.DEBUG)
            return
        if model is None:
            return

        def warm() -> None:
            try:
                with self._barge_lock:
                    model.transcribe(np.zeros(CFG.SAMPLE_RATE, np.float32), None)
            except Exception as e:  # noqa: BLE001
                if CFG.DEBUG:
                    ui.event("error", f"[ears] barge model failed to warm: {e}",
                             ui.DEBUG)
                return
            self._barge_whisper = model

        threading.Thread(target=warm, name="barge-warm", daemon=True).start()

    def _listen_loop(self) -> None:
        preroll_len = CFG.frames_for_ms(CFG.PREROLL_MS)
        # NOT hoisted out of the loop like the rest of these, because it is no
        # longer a constant: the floor tracks the user's rhythm and the window on top
        # of it tracks their words. See `_end_of_turn_frames`.
        min_voiced = CFG.frames_for_ms(CFG.MIN_UTTERANCE_MS)
        max_frames = CFG.frames_for_ms(CFG.MAX_UTTERANCE_MS)
        barge_sustain = CFG.frames_for_ms(CFG.BARGE_IN_SUSTAIN_MS)
        barge_sustain_uncoupled = CFG.frames_for_ms(CFG.BARGE_IN_SUSTAIN_MS_UNCOUPLED)
        grace_sustain = max(1, CFG.frames_for_ms(CFG.CONTINUATION_SUSTAIN_MS))
        chunk_gap = CFG.frames_for_ms(CFG.ASR_CHUNK_GAP_MS)
        # T1.6, §2.9: the three ASR-dependent knobs come from the adapted
        # `Cadence` `load()` measured this session's STT pass into, not from
        # `CFG` directly — `budget.default_cadence()` is `CFG`'s own numbers,
        # unadapted, for a caller (a test stub, mostly) that never ran `load()`.
        # Re-read every iteration: live passes revise it (`_note_pass`).
        # Below half a second Whisper has nothing worth guessing about, and the
        # first agreed words need two passes anyway.
        tail_min = CFG.frames_for_ms(500)
        last_tail_at = 0.0

        preroll: collections.deque[np.ndarray] = collections.deque(maxlen=preroll_len)
        captured: list[np.ndarray] = []
        in_speech = False
        was_output_active = False
        began_during_output = False
        # Whether this utterance opened through the barge path — i.e. the user was
        # talking over a live reply or an active tool call. Tracked separately
        # from `began_during_output`, which only covers the mouth actually
        # making sound: an interruption during a silent tool call is still an
        # interruption, and interrupting speech is clipped and urgent in a way
        # that must never be mistaken for the user's conversational rhythm.
        began_as_barge = False
        # Whether this utterance opened as the user carrying on inside the
        # continuation window — talking over a reply that had started over
        # them. Latched at the open, like `began_as_barge`, and not merely read
        # live at the pause: the moment the barge path confirms the user,
        # `session._on_barge_in` stops the mouth and interrupts the bridge, so
        # `busy` is usually false again by the time their first pause arrives
        # and a live `busy and in_continuation()` would be false with it —
        # exactly the frame the floor state is decided on. The branch fed the
        # live flag; that was verified against the barge handler and would have
        # missed most of the cases it was written for.
        began_as_continuation = False
        # A reply became audible over this utterance after it opened in a gap,
        # and the loop has already yielded to the user once ("spoken over" below).
        yielded = False
        overlap_run = 0
        # The live word count when a reply first became audible over it.
        overlap_words = -1
        overlap_echo = False
        silent_run = 0
        voiced_count = 0
        cut_voiced = 0
        # Every silence run inside this utterance that was CLOSED by more
        # speech, in frames — the raw material for the rhythm estimate. The run
        # that ends the turn is deliberately never added: it is the gate's own
        # decision, and feeding a decision back as evidence for itself is how
        # an adaptive estimate locks up.
        gaps: list[int] = []
        barge_run = 0
        # Everything captured this utterance, including pieces already sent for
        # transcription and removed from `captured`. The hard cap is measured
        # against this, so chunking cannot quietly buy an unbounded recording.
        total_frames = 0
        # When you last made a speech-shaped sound. Everything after this is us
        # waiting to be sure you're finished, and that wait is pure latency —
        # so it has to be measured, not assumed to equal the configured value.
        last_voiced_at = 0.0

        while self._running.is_set():
            frame = self._next_frame()
            if frame is None:
                # The stream ended — shutdown, or the device going away
                # mid-sentence. Whatever was in flight dies here, and a turn
                # lost to a device change looks exactly like a turn lost to a
                # gate unless it is written down as the different thing it is.
                if in_speech and (captured or self._chunk_futs):
                    drops.record(
                        "ears._listen_loop", "audio stream ended mid-utterance",
                        frames=len(captured), chunks=len(self._chunk_futs))
                    self._reset_chunks()    # writes its own row for the pieces
                self._barge_verdict = None
                break
            self._frame_seen_at = clock.now()
            if self._paused.is_set():
                continue

            output_active = self.is_output_active()
            if output_active and not was_output_active:
                # New reply starting: re-measure rather than trust the last one.
                self.reset_echo_estimate()
            was_output_active = output_active
            # Muted (named-only) means interrupting is off: the only thing a
            # muted mic may do with speech is wake-check it, and the barge
            # path's duck is audible — a volume dip triggered by a
            # conversation that isn't with us is exactly the interjecting
            # the addendum's §A forbids. Forcing `busy` false routes every
            # muted sound down the ordinary capture path, where the session
            # discards everything that isn't the name.
            busy = self.is_busy() and not self.named_only()
            # You were talking a moment ago and it started answering over the top
            # of you. Carrying on from there is not an interruption and must not
            # be priced like one.
            # Computed BEFORE the floor state, not after, and that ordering is
            # the fix. This flag had existed
            # all along and was only ever spent on the barge-in ENTRY bars —
            # making sure the user's continuation was heard — while the floor state it
            # should also have been feeding went on calling them an interrupter.
            # So the user was heard perfectly and then cut off anyway, three more
            # times, each on a flat 900 ms floor with the prosody veto off.
            continuation = (
                busy
                and CFG.CONTINUATION_GRACE_MS > 0
                and self.in_continuation()
            )
            # An utterance that opened in a gap — not through the barge path,
            # so we were idle when the user started — is their floor for the whole of
            # its life. Whatever of ours begins while it is open (a reply, a
            # tool call, an unprompted line) began over the user, so the rest of it
            # is CONTINUING, never INTERRUPT. Latched, for the same reason as
            # at the barge open: `busy` and the continuation window both come
            # and go under a long utterance, and the cut was exactly that — the
            # window closed, the hold released, and the next mid-thought pause
            # was priced as an interruption: flat learned floor, Smart Turn
            # never asked, `skip / policy` at 1120 ms.
            if (in_speech and busy and not began_as_barge
                    and CFG.GAP_UTTERANCE_KEEPS_FLOOR):
                began_as_continuation = True
            # Who holds the floor, asked fresh every frame. `began_as_barge`
            # latches at the utterance open and `busy` is live, and it takes
            # both: the user can interrupt and have the audio die under them (barge
            # true, busy now false), or open in a gap and get spoken over
            # (barge false, busy true). The second was the case with no exit.
            # The continuation flag is the latched one OR the live one: latched
            # covers the barge-confirmed continuation whose `busy` has already
            # dropped (see the declaration), live covers an utterance that
            # opened in a gap inside the window and then got spoken over.
            state = self.turn_floor_state(
                began_as_barge, began_as_continuation or continuation)
            self._floor_state = state
            prob = self._speech_prob(frame)
            level = self._rms(frame)

            # Only learn the room while nothing is playing and nobody is
            # talking — otherwise Kokoro's own audio or your voice would be
            # averaged into the "quiet room" estimate and raise the bar. Busy
            # alone is no reason to stop: during a tool call the mouth is
            # silent and the mic hears the plain room, which is exactly the
            # measurement this floor exists to make — refusing it kept the bar
            # at its cold default through a session's whole opening stretch.
            if not output_active and not in_speech and prob < 0.3:
                self._update_noise_floor(level)

            # While it's talking and you aren't, whatever the mic hears IS the
            # echo. Freeze the estimate once a candidate starts building, or
            # your own voice would raise the very bar it has to clear.
            if output_active and not in_speech:
                self._update_echo_floor(level)

            # While Kokoro is talking, both bars go up: more confident VAD, and
            # sustained speech rather than a single blip.
            #
            # How far up depends on what is actually out there. Raising them is
            # how we avoid mistaking our own voice for yours — so where our own
            # voice cannot reach the mic, the raise buys nothing and costs you
            # the start of every interjection. `coupled` is that measurement,
            # and the level gate below has consulted it all along; these two
            # were the holdouts still assuming the worst case.
            #
            # Room noise is not the reason to keep them high. It is rejected by
            # level, against a continuously-measured noise floor, which is the
            # test that actually distinguishes a voice inches from the mic from
            # an airport forty feet away — VAD confidence does not, because
            # distant speech is still speech-shaped.
            threshold = (
                (
                    CFG.BARGE_IN_VAD_THRESHOLD
                    if self._coupled
                    else CFG.BARGE_IN_VAD_THRESHOLD_UNCOUPLED
                )
                if (busy and not continuation)
                else CFG.VAD_THRESHOLD
            )
            voiced = prob >= threshold

            # Published before any of the capture logic, so it counts sounds the
            # state machine goes on to discard: a blip too short to open an
            # utterance, a hesitation between two halves of a sentence. Judged
            # against the ordinary threshold rather than the raised barge-in one
            # — this answers "is a human making noise", not "is this a bid for
            # the floor", and the second question is the one with the high bar.
            if not output_active and prob >= CFG.VAD_THRESHOLD:
                voiced_now = clock.now()
                if voiced_now - self._last_voiced_at > CFG.MUTED_SPEECH_GAP_S:
                    self._voiced_run_from = voiced_now
                self._last_voiced_at = voiced_now

            if busy and not in_speech:
                if not CFG.BARGE_IN:
                    preroll.append(frame)
                    continue
                # Two independent tests, both required. Silero says "speech
                # shaped", the level test says "close to the mic". A ticking
                # clock can pass the first; it will not pass the second.
                interrupting = (
                    voiced
                    and self._loud_enough_to_interrupt(
                        level, while_playing=output_active, continuation=continuation
                    )
                    # While the echo level is still being measured the bar is
                    # meaningless — anything would clear it, including its own
                    # first syllable.
                    and (self.echo_seeded or not output_active)
                )
                # Decay rather than reset. Real speech dips between syllables;
                # demanding an unbroken run means only a shout ever qualifies.
                # Noise that is merely intermittent still nets out downwards.
                barge_run = barge_run + 1 if interrupting else max(0, barge_run - 2)
                preroll.append(frame)
                # Picked per frame, not once before the loop: coupling is
                # measured while running, so the first reply of a session can
                # change the answer partway through.
                sustain_needed = (
                    grace_sustain
                    if continuation
                    else (barge_sustain if self._coupled else barge_sustain_uncoupled)
                )
                if barge_run >= sustain_needed:
                    # Something speech-shaped and close to the mic. That's a
                    # question, not a verdict — duck, listen a beat longer, and
                    # let the words decide.
                    barge_run = 0
                    # Cheapest question first, and asked before anything you can
                    # hear: is this us coming back through the room? Everything
                    # downstream is expensive in a way you notice — the duck is a
                    # volume dip, the confirm window is half a second of waiting,
                    # and the classifier only ever sees words, which arrive late
                    # and mangled enough that our own sentence often fails to
                    # match itself. So an echo that gets past here costs a dip
                    # and sometimes a killed answer, every time we speak.
                    #
                    # Only while we're actually playing: with the speaker silent
                    # there is no echo to attribute, and asking anyway would risk
                    # binning a real turn that happens to sit near our voice.
                    if output_active and preroll and self.is_own_voice(
                        np.concatenate(list(preroll))
                    ):
                        if CFG.BARGE_LOG:
                            ui.event(ui.KIND_NOTICE, f"{'':>3}⤷ barge ignored — our own voice", ui.DEBUG)
                        # No transcript exists yet — this is the pre-words
                        # acoustic guard — so the row carries no text. It is
                        # still written: "the timbre guard fired 40 times in
                        # that minute" is the shape of a deaf session.
                        drops.record(
                            "ears._listen_loop", "barge — our own voice (timbre)",
                            stage="pre-transcript")
                        continue
                    if not CFG.DUCK_ON_BARGE_IN:
                        decision, barge_text = "speech", ""
                        extra, tail_silent, tail_voiced = [], 0, sustain_needed
                    else:
                        (
                            decision, extra, tail_silent, tail_voiced,
                            barge_text,
                        ) = self._confirm_barge_in(list(preroll), continuation)

                    if decision != "speech":
                        # False alarm or you were only nodding along. Restore
                        # the volume and carry on — this cost you a dip, not
                        # the answer, which is the whole point of ducking.
                        #
                        # Correct or not, an utterance ended here. The session
                        # writes `*barge*` into the transcript for the three
                        # decisions it classifies from words, but the ABANDON
                        # path never reaches that — it returns "noise" without
                        # transcribing — so this is the only place the whole
                        # set is recorded in one vocabulary.
                        drops.record(
                            "ears._listen_loop", f"barge — {decision}",
                            text=barge_text,
                            voiced_frames=tail_voiced, frames=len(extra))
                        self.on_barge_cancel()
                        preroll.clear()
                        for f in extra[-preroll_len:]:
                            preroll.append(f)
                        continue

                    # You want the floor. Now it's safe to kill the audio.
                    self.on_barge_in()
                    in_speech = self._capturing = True
                    self._capture_opened_at = clock.now()
                    self._utt_voiced_at = clock.now()
                    self._utt_voiced_frames = self._voiced_at_words = 0
                    began_during_output = output_active
                    began_as_barge = True
                    began_as_continuation = continuation
                    yielded, overlap_run, overlap_words, overlap_echo = False, 0, -1, False
                    gaps = []
                    captured = list(preroll) + extra
                    total_frames = len(captured)
                    self._turn_tail.clear()
                    self._turn_tail.extend(captured)
                    self._reset_turn_gate()
                    self._reset_chunks()
                    # After `_reset_chunks`, which discards whatever the last
                    # utterance left here. Seeding before it would wipe the
                    # preroll and the confirmation window we just collected.
                    self._retain_begin(captured)
                    preroll.clear()
                    voiced_count = sustain_needed + tail_voiced
                    # Where the voicing stood when an early cut landed: what
                    # comes after it is said over a silent speaker, so it can
                    # be neither our echo nor the nod the verdict heard.
                    cut_voiced = voiced_count
                    silent_run = tail_silent
                    last_voiced_at = clock.now() - (tail_silent * CFG.VAD_FRAME / CFG.SAMPLE_RATE)
                    # Timed from the sustained onset, not from this frame:
                    # the barge path has already spent `sustain_needed`
                    # frames deciding, and blaming the wall for a second it
                    # spent in here would be blaming it for our own latency.
                    self._wall_resume_token = self.wall.offer_resumption(
                        last_voiced_at)
                    self.on_speech_start()
                continue

            barge_run = 0

            if not in_speech:
                preroll.append(frame)
                if voiced:
                    in_speech = self._capturing = True
                    self._capture_opened_at = clock.now()
                    self._utt_voiced_at = clock.now()
                    self._utt_voiced_frames, self._voiced_at_words = 1, 0
                    began_during_output = output_active
                    began_as_barge = False
                    began_as_continuation = False
                    yielded, overlap_run, overlap_words, overlap_echo = False, 0, -1, False
                    gaps = []
                    captured = list(preroll)
                    preroll.clear()
                    captured.append(frame)
                    total_frames = len(captured)
                    self._turn_tail.clear()
                    self._turn_tail.extend(captured)
                    self._reset_turn_gate()
                    self._reset_chunks()
                    self._retain_begin(captured)
                    voiced_count = 1
                    silent_run = 0
                    last_voiced_at = clock.now()
                    # The raise signal's front half: if the last turn ended
                    # at the wall and the user is talking again this soon, the
                    # wall cut them off. Provisional until the door agrees it
                    # was the user — see wall.py on why one voiced frame cannot.
                    self._wall_resume_token = self.wall.offer_resumption(
                        last_voiced_at)
                    self.on_speech_start()
                continue

            # -- mid-utterance --
            captured.append(frame)
            self._turn_tail.append(frame)
            # The same frame, into the buffer the chunk cut below is not
            # allowed to touch. This line is the fix: `captured` loses every
            # transcribed piece 25 lines down, `_turn_tail` keeps only the
            # last 8 s, and this keeps the utterance.
            self._retain_frame(frame)
            total_frames += 1
            if voiced:
                # A new pause gets a fresh ask; the last one's veto was
                # settled the moment you kept talking.
                self._rearm_pause_ask()
                # A silence that has just been closed by more speech is, by
                # definition, a pause the user took in the middle of saying
                # something — the exact quantity the end-of-turn floor has to
                # clear. This is the only place in the system where one can be
                # observed uncensored, which is why it is collected here rather
                # than inferred downstream from timestamps.
                if silent_run:
                    gaps.append(silent_run)
                voiced_count += 1
                silent_run = 0
                last_voiced_at = clock.now()
                self._utt_voiced_at = last_voiced_at
                self._utt_voiced_frames += 1
            else:
                silent_run += 1

            # Spoken over. The barge path is only reachable while
            # `not in_speech`, so a reply that becomes audible over an
            # utterance that was ALREADY open had no way to stop: it talked
            # over the user for ~8 s without a single duck. The
            # reply hold exists so this never starts, but if it does — a wedge
            # release that was wrong, a race at the first sound — we yield.
            # Not for a barge (the user opened over us, and that path already
            # stopped the reply) and not for an utterance that opened over
            # output (that is the same case seen from the device). Only once
            # the user has words behind them, so a capture of room noise that the
            # hold correctly released over is not mistaken for them.
            if (output_active and not began_as_barge and not began_during_output
                    and not yielded and CFG.YIELD_TO_OPEN_UTTERANCE):
                # Not the barge path's echo floor: it is reset at every
                # reply's onset and frozen while the user is captured, and feeding
                # it their voice can latch `_coupled` for the session
                # (`_update_echo_floor`). So the level bar here is the room's
                # alone, and where our voice can reach the mic (`coupled`)
                # the words must ALSO have grown since we became audible:
                # sound over a playing reply proves nothing there, the user's new
                # words do. The timbre check below catches our own voice.
                over = (
                    prob >= CFG.VAD_THRESHOLD
                    and self._loud_enough_to_interrupt(
                        level, while_playing=True, continuation=True)
                )
                overlap_run = overlap_run + 1 if over else max(0, overlap_run - 2)
                live = self.live_words()
                if live is not None and overlap_words < 0:
                    overlap_words = live[0]
                confirmed = live is None or (
                    live[0] >= CFG.HOLD_MIN_WORDS
                    and (not self._coupled
                         or live[0] - overlap_words >= CFG.HOLD_MIN_WORDS))
                if overlap_run >= grace_sustain and confirmed:
                    overlap_run = 0
                    recent = list(self._turn_tail)[-grace_sustain:]
                    if recent and self.is_own_voice(np.concatenate(recent)):
                        if not overlap_echo:
                            overlap_echo = True     # one row per utterance
                            drops.record(
                                "ears._listen_loop",
                                "spoken over — our own voice (timbre)",
                                stage="mid-utterance")
                    else:
                        yielded = True
                        ui.event(ui.KIND_NOTICE,
                                 f"{'':>3}⤷ yielded — a reply began over your "
                                 "open sentence", ui.DEBUG)
                        self.on_spoke_over()

            # A gap between words, and long enough to cut on safely. Fires once
            # per gap (== rather than >=), hands the finished part to Whisper,
            # and keeps listening — so when you finally stop, only the tail is
            # left to transcribe instead of the whole thing.
            # Asked against the gate as it stands right now, not a value fixed
            # before the loop: the gate moves, and on a fast, clipped stretch of
            # speech it can drop below the cut point entirely. That is not a
            # problem — it just means the turn ends before there was anything to
            # gain by cutting, and the utterance is transcribed in one pass as
            # it always used to be.
            need = self._end_of_turn_frames(state)
            if (
                CFG.INCREMENTAL_ASR
                and chunk_gap < need
                and silent_run == chunk_gap
                and len(captured) - silent_run >= CFG.frames_for_ms(self._live_cadence().chunk_min_ms)
            ):
                cut = len(captured) - silent_run
                self._submit_chunk(np.concatenate(captured[:cut]))
                del captured[:cut]

            # The rolling tail: a fresh look at the uncommitted audio every
            # ASR_TAIL_MS, so the partial moves while you talk instead of only
            # at gaps. One pass in flight at a time — if the last one hasn't
            # returned (or skipped itself off a busy model), this tick folds
            # into the next.
            if (
                self._tail_wanted()
                and len(captured) >= tail_min
                and clock.now() - last_tail_at >= self._live_cadence().tail_ms / 1000
                and (self._tail_fut is None or self._tail_fut.done())
            ):
                last_tail_at = clock.now()
                self._submit_tail(np.concatenate(captured))

            hit_max = total_frames >= max_frames
            ended = silent_run >= need or hit_max
            # The gate has decided to commit; the prosody model gets one look
            # before it lands. Only then — a pause the floor and the words
            # have not both signed off on is not a candidate, and a stuck
            # microphone (hit_max) is not a pause at all.
            if ended and not hit_max and not self._prosody_gate(
                silent_run, voiced_count, min_voiced, state
            ):
                ended = False
            # An early cut's words, settled when the utterance it opened ends.
            # A verdict of anything but "speech" makes this utterance what the
            # old path would never have opened: echo, a nod, a noise. It is
            # discarded whole and the session asked to put the reply back.
            # The wait is bounded: past it the utterance path, which runs its
            # own echo and owner gates on the whole clip, decides instead.
            # Not settled mid-utterance, even when the verdict is in: the
            # verdict read only the confirm window, and with the window ending
            # on the first voiced→silence edge that can be the first word of
            # "yeah — wait, stop". If the user kept talking after the reply went
            # quiet, that is neither our echo (nothing is playing) nor a nod,
            # and the cut stands whatever the first word was. Settling at the
            # end costs nothing: the resume waits for a quiet room anyway.
            retract = None
            if ended and self._barge_verdict is not None:
                retract = self._barge_retraction(
                    CFG.BARGE_VERDICT_WAIT_MS / 1000)
                after = voiced_count - cut_voiced
                if retract is not None and after >= CFG.frames_for_ms(
                        CFG.BARGE_RETRACT_MAX_VOICED_MS):
                    drops.trace("barge_early_cut", decision="upheld",
                                verdict=retract[0], text=retract[1],
                                why="kept talking after the cut",
                                voiced_after_frames=after)
                    retract = None
            if retract is not None:
                decision, barge_text = retract
                drops.record(
                    "ears._listen_loop", f"barge — {decision} (after an early cut)",
                    text=barge_text, voiced_frames=voiced_count,
                    frames=total_frames)
                in_speech = self._capturing = False
                self.wall.drop_resumption(self._wall_resume_token)
                self._wall_resume_token = 0
                self._take_retained()
                self._turn_tail.clear()
                self._reset_turn_gate()
                self._reset_chunks()
                began_during_output = began_as_barge = False
                began_as_continuation = False
                yielded, overlap_run, overlap_words, overlap_echo = False, 0, -1, False
                gaps = []
                preroll.clear()
                for f in captured[-preroll_len:]:
                    preroll.append(f)
                captured = []
                total_frames = voiced_count = silent_run = 0
                self.on_barge_retract(decision, barge_text)
                continue
            if ended:
                in_speech = self._capturing = False
                audio = np.concatenate(captured) if captured else np.zeros(0, np.float32)
                captured = []
                # How much silence actually ended this turn. It used to be safe
                # to assume the configured value here because there was only
                # one; now the run can be a fraction of the old gate on a clean
                # sentence or many seconds on a dangling one, and the trim below
                # is measured against it.
                ended_silence = silent_run
                # Read before the counters are cleared: the rhythm sample needs
                # both, and the speech-rate figure it reports is meaningless if
                # taken after the reset.
                utt_voiced, utt_total = voiced_count, total_frames
                total_frames = 0
                enough = voiced_count >= min_voiced
                voiced_count, silent_run = 0, 0
                # The audio the ACOUSTIC gates get to judge, which is not the
                # same audio Whisper gets and must never be assumed to be.
                # `captured` above is only what is left after incremental ASR;
                # every chunk cut deletes the speech it submitted. A cut fires
                # at ASR_CHUNK_GAP_MS (400 ms) into a silence, and the
                # end-of-turn floor is measured in seconds — so on EVERY turn
                # with two seconds of speech behind it, the cut lands inside
                # the final pause and `captured` is left holding nothing but
                # that pause. The trim below then cuts it to the 0.25 s
                # minimum. So `audio` is a quarter-second of room tone, and
                # `_is_own_echo`, `_check_owner`, `_is_own_voice`,
                # `observe_yours` and `reverb.roominess` were all ruling on it
                # instead of on the user's voice.
                # The damage isn't only that the verdicts are thin. The echo
                # gate's loudness escape hatch — "believe a MINE verdict only
                # if the level agrees it wasn't the user inches from the mic" —
                # cannot fire on a buffer that is quiet by construction. The
                # one guard against a wrong "that was us" was disarmed by the
                # trim, and a wrong "that was us" silently drops the turn.
                #
                # `_turn_tail` is the buffer that already survives chunking —
                # it exists for the prosody model, for exactly this reason —
                # so the fix is to hand it over rather than to keep a third
                # copy of the same audio.
                voice = self._voice_audio(ended_silence)
                # And the third cut of the same turn: the whole of it, for
                # the recording flags. Taken here, unconditionally and before
                # the branch below, so a turn rejected at the door cannot
                # leave its audio attached to the next one. `None` unless a
                # recording flag is on.
                retained = self._take_retained()
                self._turn_tail.clear()
                self._reset_turn_gate()
                started_during_output = began_during_output
                was_barge = began_as_barge
                began_during_output = began_as_barge = False
                began_as_continuation = False
                yielded, overlap_run, overlap_words, overlap_echo = False, 0, -1, False
                utt_gaps, gaps = gaps, []
                # Taken unconditionally, so an utterance that gets discarded
                # can't leave its pieces attached to the next one.
                chunks = self._take_chunks()
                # Settled here, in one place, for both outcomes: a walled
                # turn "resumed" by our own echo or by a stranger is not
                # evidence that the wall is too short, and the only verdict
                # available this early is the speaker gate's. A token nobody
                # settles expires out of the pending map on its own.
                resume_token, self._wall_resume_token = self._wall_resume_token, 0
                if enough and (len(audio) or chunks) and self._speaker_rejects(
                        voice, utt_voiced, chunks):
                    # Dropped at the door (spec §3): not the owner's voice,
                    # judged on the buffer that actually holds the speech.
                    # Nothing is transcribed — the final pass never runs and
                    # the chunks already spent are cancelled — so the words
                    # in it never exist anywhere. `_speaker_rejects` wrote
                    # the row.
                    self.wall.drop_resumption(resume_token)
                elif enough and (len(audio) or chunks):
                    # The user really did carry on. If that was inside a second of
                    # a wall-terminated turn, the wall is what stopped the user.
                    self.wall.confirm_resumption(resume_token)
                    # Trim most of the trailing silence — Whisper hallucinates
                    # into long empty tails. Against the run that actually
                    # happened: holding a dangling sentence open for several
                    # seconds and then trimming only the old fixed 800 ms would
                    # hand Whisper seconds of empty room to invent words into,
                    # which is precisely the failure the patience was bought to
                    # avoid.
                    keep = len(audio) - int(
                        max(0, ended_silence - 3) * CFG.VAD_FRAME
                    )
                    drops.trace("vad_accept", voiced_frames=utt_voiced,
                                min_voiced=min_voiced,
                                far_end_playing=bool(started_during_output),
                                barge=bool(was_barge), coupled=self._coupled)
                    self.on_utterance(
                        audio[: max(keep, CFG.SAMPLE_RATE // 4)],
                        started_during_output,
                        last_voiced_at,
                        chunks,
                        self._offer_rhythm(utt_gaps, utt_voiced, utt_total,
                                           was_barge),
                        voice,
                        retain=retained,
                    )
                else:
                    # Under MIN_UTTERANCE_MS of voiced audio, or nothing
                    # captured at all. Correct — but `chunks` can hold real
                    # transcribed words here, so it is still a discarded
                    # utterance and still says so on disk. See drops.py.
                    self.wall.drop_resumption(resume_token)
                    self._drop_chunks(chunks)
                    drops.trace("vad_reject", reason="too little voiced audio",
                                voiced_frames=utt_voiced, min_voiced=min_voiced,
                                far_end_playing=bool(started_during_output),
                                coupled=self._coupled)
                    drops.record(
                        "ears._listen_loop", "too little voiced audio",
                        voiced_frames=utt_voiced, min_voiced=min_voiced,
                        samples=int(len(audio)), chunks=len(chunks))

    def _speaker_rejects(self, voice: np.ndarray, utt_voiced: int,
                         chunks) -> bool:
        """The pre-ASR speaker gate (spec §3). True = rejected, and handled.
        Judged on `voice` — the buffer that survives the chunk cuts and
        actually holds the speech; `audio` on a chunked turn is only the
        closing pause, and an embedding of room tone says nothing about who
        talked (the same lesson the post-ASR gates learned).
        The duration handed to the gate is VOICED seconds, not clip length,
        so the short-utterance rule measures what was actually said.

        A rejection is the one drop in the system that leaves no transcript
        anywhere — that is its entire point, and also why it logs loudly:
        one QUIET line on screen, and a row with score and duration (never
        audio) in drop-log.jsonl, which is the data the threshold gets
        tuned from.
        """
        if self.speaker_gate is None:
            return False
        voiced_seconds = utt_voiced * CFG.VAD_FRAME / CFG.SAMPLE_RATE
        try:
            ok, score, why = self.speaker_gate(voice, voiced_seconds)
        except Exception as e:
            # The gate is a filter, not a load-bearing wall: a bug in it
            # must cost nothing — a session that can't ask "who is talking"
            # still listens, exactly like one with the gate off.
            ui.event("error", f"   (speaker gate failed open: {e})", ui.DEBUG)
            return False
        if ok:
            return False
        self._drop_chunks(chunks)
        ui.event(ui.KIND_NOTICE,
                 f"   (ignored at the door — {why}: score {score:.2f}, "
                 f"{voiced_seconds:.1f}s)", ui.QUIET)
        drops.record("ears._listen_loop", f"speaker gate ({why})",
                     score=round(float(score), 3),
                     voiced_seconds=round(voiced_seconds, 2),
                     samples=int(len(voice)))
        return True

    # -- transcription -------------------------------------------------------

    def submit_owner_embed(
        self, voice: np.ndarray
    ) -> concurrent.futures.Future:
        """Start the owner speaker embedding now, off the transcription thread.
        2 task 2. The embed measures
        18-70ms warm, up to ~140ms p90 on a long clip — not the "single-digit
        milliseconds" `Session._check_owner` used to claim, but still small
        next to a Whisper pass. The caller submits this the moment `voice` is
        final, before `transcribe()` runs, and joins it later at whichever
        `_check_owner` call site actually needs the vector; by then the tail
        transcription has usually taken longer, so the join costs nothing.

        Shares the chunk pool with the ASR chunk jobs on purpose rather than
        opening a second pool: by the time an utterance ends, every chunk
        this same utterance produced has long since resolved (they run while
        you're still talking), so this queues behind nothing, and reusing the
        one thread beats holding a second idle worker alive for the life of
        the session.
        """
        if self._chunk_pool is None:
            self._chunk_pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="asr-chunk"
            )
        return self._chunk_pool.submit(owner.embed, voice, CFG.SAMPLE_RATE)

    def transcribe(self, audio: np.ndarray) -> tuple[str, float]:
        """Returns (text, seconds_taken)."""
        return self._transcribe_pass(audio, self._whisper_lock,
                                     self._transcribe_locked)

    def _transcribe_pass(self, audio: np.ndarray, lock, call,
                         **trace) -> tuple[str, float]:
        """One pass through `call` under `lock`, with the hallucination
        defences and the `asr_pass` row every pass gets."""
        # A chunked utterance can end with almost nothing left over. Whisper
        # hallucinates into fragments that short, so there is nothing to gain by
        # asking it — and a hallucinated tail would be appended to a transcript
        # that was otherwise correct.
        if len(audio) < CFG.SAMPLE_RATE // 5:
            return "", 0.0
        t0 = clock.now()
        with lock:
            waited = clock.now() - t0
            text = call(audio)
        took = clock.now() - t0
        audio_s = len(audio) / CFG.SAMPLE_RATE
        if text:
            why = ("prompt_echo"
                   if asr_artifacts.is_prompt_echo(
                       text, self._initial_prompt(), audio_s)
                   else "sparse" if asr_artifacts.is_too_sparse(text, audio_s)
                   else "")
            if why:
                drops.trace("asr_hallucination_drop", reason=why, text=text,
                            audio_s=audio_s,
                            thread=threading.current_thread().name)
                text = ""
        raw_words = len(text.split())
        text = asr_artifacts.collapse_repeats(text)
        # One row per pass, so a queue of passes in front of the user's speech can
        # be told from a slow model, and either from our own voice coming
        # back (`far_end_playing`). `waited` is the time behind the lock.
        # `model` names the backend that answered — read after the call, so
        # a pass a GPU demotion retried on the CPU says which one heard it.
        trace.setdefault("model", getattr(self._whisper, "id", "?"))
        drops.trace("asr_pass", audio_s=len(audio) / CFG.SAMPLE_RATE,
                    waited_s=waited, took_s=took - waited,
                    far_end_playing=self._far_end_playing(),
                    thread=threading.current_thread().name,
                    words=len(text.split()), **trace)
        if len(text.split()) != raw_words:
            drops.trace("asr_repeat_collapsed", raw_words=raw_words,
                        words=len(text.split()),
                        audio_s=len(audio) / CFG.SAMPLE_RATE,
                        thread=threading.current_thread().name)
        return text, took

    def _far_end_playing(self) -> bool:
        try:
            return bool(self.is_output_active())
        except Exception:       # noqa: BLE001 — a log field, never a fault
            return False

    def _transcribe_locked(self, audio: np.ndarray) -> str:
        """The model call itself. Caller holds `_whisper_lock`.

        The decode arguments moved with the call (§2.1); what stayed is the
        prompt. `_initial_prompt()` renders the vocabulary fresh every
        utterance and the backend is handed the result, so an `ext vocab
        add` reaches any transcriber without it knowing what a vocabulary
        is.
        """
        assert self._whisper is not None
        prompt = self._initial_prompt() or None
        t0 = clock.now()
        if roles.is_accelerated(self._whisper):
            try:
                text = self._accelerated_pass(self._whisper, audio, prompt)
            except roles.AcceleratorFailed as e:
                if not self._demote_live(e.verdict_reason):
                    raise
                # Once, on the CPU candidate: this utterance is not lost. A
                # second failure here is today's error path, not a loop.
                t0 = clock.now()
                text = self._whisper.transcribe(audio, prompt)
        else:
            text = self._whisper.transcribe(audio, prompt)
        self._note_pass(len(audio) / CFG.SAMPLE_RATE, clock.now() - t0)
        return text

    @staticmethod
    def _accelerated_pass(backend, audio: np.ndarray, prompt) -> str:
        """One GPU pass under `roles.ACCEL_PASS_DEADLINE_S` (W14, F7, D4).

        A wedged GPU dispatch would otherwise hold `_whisper_lock` forever
        and the session would go deaf without a line. The call runs in a
        daemon thread; expiry is `AcceleratorFailed`, and the abandoned
        thread holds only the old backend object. Any error from the pass is
        `AcceleratorFailed` too, as in `budget.warm` (W12): on an accelerated
        backend every failure means "use the CPU" (F4), whether or not the
        backend wrapped it itself.
        """
        deadline = roles.ACCEL_PASS_DEADLINE_S
        box: dict = {}

        def go() -> None:
            try:
                box["text"] = backend.transcribe(audio, prompt)
            except BaseException as e:                  # noqa: BLE001
                box["e"] = e

        th = threading.Thread(target=go, name="accel-pass", daemon=True)
        th.start()
        th.join(deadline)
        if th.is_alive():
            raise roles.AcceleratorFailed(f"pass timed out after {deadline:g} s")
        err = box.get("e")
        if isinstance(err, roles.AcceleratorFailed):
            raise err
        if err is not None:
            raise roles.AcceleratorFailed(
                f"pass failed: {type(err).__name__}: {err}") from err
        return box["text"]

    def _demote_live(self, reason: str) -> bool:
        """The GPU failed mid-session. Caller holds `_whisper_lock`.

        Demote to the CPU candidate (`_demote_stt`: the failure written down,
        one line), warm it the CPU way, take the cadence from that warm-up
        and drop the live pass samples the GPU contributed, then reopen the
        barge variant — on arm64 the CPU candidate has one and the GPU did
        not. False when an override holds the GPU backend.
        """
        new = self._demote_stt(reason, door="Ears.transcribe()")
        if new is None:
            return False
        fresh = self._warm({roles.STT: new})
        with self._pass_lock:
            self._pass_samples.clear()
            self._cadence = fresh
        self.turn_model.set_cadence(fresh)
        self._barge_whisper = None
        self._load_barge_whisper()
        return True

    # The cadence is measured once at boot, and one contended boot pass used to
    # pin it for the whole session (2.91 s over the 2.0 s ceiling switched the
    # live tail off for 20 hours). Live passes are the better evidence, so the
    # last few re-derive it. Whisper pads to a fixed window, so cost is close to
    # flat in audio length; only audio longer than the warm-up fixture is scaled
    # down, and clips too short to be representative are not sampled at all.
    _PASS_SAMPLES = 5
    _PASS_MIN_SAMPLES = 3
    _PASS_MIN_AUDIO_S = 1.5
    _PASS_REF_AUDIO_S = 3.0

    def _note_pass(self, audio_s: float, elapsed_s: float) -> None:
        """Record one live model pass and re-derive the adapted cadence from the
        median of the recent ones, so a slow boot sample is replaced, not kept."""
        if audio_s < self._PASS_MIN_AUDIO_S or self._cadence is None:
            return
        sample = elapsed_s * min(1.0, self._PASS_REF_AUDIO_S / audio_s)
        with self._pass_lock:
            self._pass_samples.append(sample)
            if len(self._pass_samples) < self._PASS_MIN_SAMPLES:
                return
            ordered = sorted(self._pass_samples)
            median = ordered[len(ordered) // 2]
            fresh = budget.compute_cadence(median)
            if fresh == self._cadence:
                return
            self._cadence = fresh
        self.turn_model.set_cadence(fresh)

    def _live_cadence(self) -> "budget.Cadence":
        c = self._cadence
        return c if c is not None else budget.default_cadence()

    def words_timing(self) -> tuple[float, float]:
        """(seconds from a capture opening to its first live words, seconds
        between live-word updates), for the cadence in force right now.
        The reply hold sizes its timers from this and never under it: words
        reach the partial no sooner than the ASR cadence allows, so a fixed
        window shorter than that reads "no words" while the user is mid-sentence.
        With the tail on, the first agreed words need two tail passes after the
        0.5 s floor; with it off, they wait for a chunk cut. Either way, a
        margin for the pass in flight."""
        c = self._live_cadence()
        if c.pass_s is None:
            return 0.0, 0.0     # never measured: nothing to size from
        pass_s = c.pass_s
        margin = 0.5
        if c.tail_on:
            first = 0.5 + 2 * c.tail_ms / 1000 + pass_s + margin
            gap = c.tail_ms / 1000 + pass_s + margin
        else:
            chunk_s = c.chunk_min_ms / 1000
            first = chunk_s + CFG.ASR_CHUNK_GAP_MS / 1000 + pass_s + margin
            gap = chunk_s + pass_s + margin
        return first, gap

    @staticmethod
    def _initial_prompt() -> str:
        """`CFG.WHISPER_PROMPT` plus the vocabulary words, rendered fresh on
        every utterance so an `ext vocab add` is in force on the next thing
        the user says without a restart (task 48). Falls back to the bare config
        field if the vocabulary layer cannot be read at all — a vault
        problem must never be able to stop transcription."""
        try:
            from .extensions import vocab_inbound

            return vocab_inbound.prompt()
        except Exception:
            return CFG.WHISPER_PROMPT or ""

    # -- incremental transcription -------------------------------------------
    #
    # A long turn used to be transcribed entirely after you stopped, so the
    # wait grew with how much you had to say — and MAX_UTTERANCE_MS existed
    # partly to bound that. Instead, cut the utterance at silences we are
    # already detecting and transcribe each piece while you keep talking.
    #
    # The cut is only ever made on a run of silence, so it cannot land inside a
    # word. It is deliberately NOT an endpoint decision: a 400 ms gap says
    # nothing about whether you have finished, and nothing here touches the
    # gate that does.

    def _submit_chunk(self, audio: np.ndarray) -> None:
        """Start transcribing a finished piece of the utterance in flight."""
        if self._chunk_pool is None:
            self._chunk_pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="asr-chunk"
            )
        gen = self._utt_gen
        fut = self._chunk_pool.submit(self._chunk_job, audio)
        self._chunk_futs.append(fut)
        with self._tail_lock:
            # The audio the tail was watching is now this chunk's. Its agreed
            # words stay on screen as the bridge until the chunk's real
            # transcription arrives, and the tail starts over on what's left.
            self._tail_bridge.append(" ".join(self._tail_committed))
            self._reset_tail_locked()
        # Published the moment Whisper returns, on the pool thread. These
        # futures are otherwise only resolved once you've stopped talking,
        # and the whole value of a partial transcript is that it exists
        # while you're still going. The callback also retires this chunk's
        # bridge entry, so it runs even with no partial consumer attached.
        fut.add_done_callback(lambda f, g=gen: self._chunk_ready(f, g))

    def _chunk_ready(self, fut: concurrent.futures.Future, gen: int) -> None:
        try:
            text, _, _ = fut.result()
        except Exception:
            text = ""       # cancelled with the utterance, or ASR failed
        text = (text or "").strip()
        with self._tail_lock:
            if gen != self._utt_gen:
                return      # its utterance is over; the transcript moved on
            if self._tail_bridge:
                # This chunk's provisional words, superseded by the real text.
                self._tail_bridge.popleft()
            if text:
                self._heard += (" " + text) if self._heard else text
        self._publish_partial()

    def _chunk_job(self, audio: np.ndarray) -> tuple[str, float, int]:
        # Carries its own length back, so the caller can still report how long
        # the whole turn was rather than just the untranscribed tail.
        text, secs = self.transcribe(audio)
        return text, secs, len(audio)

    # -- the rolling tail ------------------------------------------------------
    #
    # Chunks only commit at a silence long enough to cut on, so between gaps
    # the partial transcript used to stand still — on a run-on sentence,
    # for many seconds. The tail fills that: every ASR_TAIL_MS the audio since
    # the last cut is transcribed again, and the words shown are the prefix the
    # last two passes AGREE on (LocalAgreement-2, as in whisper_streaming).
    # Agreement is what makes the display append-mostly: Whisper's guess about
    # the end of an unfinished phrase is unstable, its guess about the start
    # converges, and withholding the unstable suffix means what's shown almost
    # never has to be repainted.
    #
    # Two hard rules protect end-of-turn latency, which a tail pass must never
    # add to. The model is one instance behind `_whisper_lock`, so the tail
    # only ever TRIES the lock — busy means skip this tick entirely, never
    # queue behind a committed chunk or a final transcription. And every result
    # is checked against `_utt_gen` and `_tail_epoch`, so a pass that outlives
    # its stretch of audio is dropped rather than shown.

    def _tail_wanted(self) -> bool:
        """Is a rolling tail pass worth running at all right now.

        Not while muted: a named-only mic wake-checks the finished utterance
        and discards it, so nobody reads the partial words, yet every pass
        re-transcribes the whole stretch so far across every core. On the
        Surface that was the idle-CPU spike: any room speech made Whisper
        re-run every ASR_TAIL_MS for as long as it lasted."""
        return bool(
            CFG.INCREMENTAL_ASR
            and self._live_cadence().tail_on
            and self.on_chunk is not None
            and not self.named_only()
        )

    def _submit_tail(self, audio: np.ndarray) -> None:
        """Start a tail pass. Listen thread; returns immediately."""
        if self._tail_pool is None:
            self._tail_pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="asr-tail"
            )
        gen, epoch = self._utt_gen, self._tail_epoch
        self._tail_fut = self._tail_pool.submit(self._tail_job, audio, gen, epoch)

    def _tail_job(self, audio: np.ndarray, gen: int, epoch: int) -> None:
        if gen != self._utt_gen or epoch != self._tail_epoch or not self._capturing:
            return
        if len(audio) < CFG.SAMPLE_RATE // 5:
            return          # same hallucination guard as `transcribe`
        # Skip, don't wait: whoever holds the model is doing work someone is
        # waiting on — a committed chunk or the end of the turn. The next tick
        # comes soon enough that a missed one is invisible.
        if not self._whisper_lock.acquire(blocking=False):
            return
        try:
            if gen != self._utt_gen or epoch != self._tail_epoch:
                return
            text = self._transcribe_locked(audio)
        except Exception:
            return          # a failed forecast costs nothing
        finally:
            self._whisper_lock.release()
        words = text.split()
        with self._tail_lock:
            if gen != self._utt_gen or epoch != self._tail_epoch:
                return
            prev, self._tail_prev = self._tail_prev, words
            if prev is None:
                return      # first pass over this stretch — nothing to agree with
            agreed = 0
            for a, b in zip(prev, words):
                if a.lower() != b.lower():
                    break
                agreed += 1
            # Longer or nothing: agreement can shrink when Whisper rewrites an
            # early word, but what's shown never does. The rewrite is absorbed
            # by simply not advancing until the passes converge again.
            if agreed <= len(self._tail_committed):
                return
            self._tail_committed = words[:agreed]
        self._publish_partial()

    def _reset_tail_locked(self) -> None:
        """Start the tail over on a new stretch of audio. Caller holds `_tail_lock`."""
        self._tail_epoch += 1
        self._tail_prev = None
        self._tail_committed = []

    def _publish_partial(self) -> None:
        """Assemble and publish what you've said so far, from all three parts:
        committed chunks, bridges awaiting their chunk, and the agreed tail.

        The snapshot is stored before either early return. It has a second
        consumer now — the end-of-turn gate, on the listen thread — and that one
        exists whether or not a UI is attached and whether or not there are yet
        any words. Returning early without storing would have made the gate's
        behaviour depend on whether anybody happened to be watching the status
        line, which is the kind of coupling that only shows up in a session
        nobody is looking at.
        """
        with self._tail_lock:
            parts = [self._heard, *self._tail_bridge, " ".join(self._tail_committed)]
        text = " ".join(p for p in parts if p)
        # Whisper's caption-corpus reflex, removed HERE rather than downstream.
        # The partial's most important consumer is `_end_of_turn_frames`, which
        # SHORTENS the required silence when the words read as a finished
        # sentence — so a hallucinated "Thank you." on the tail of a
        # mid-thought pause turns it into a complete-looking one and fires the
        # gate early. Stripping it at dispatch would be far too late: by then
        # the turn has already been ended by the artifact. See asr_artifacts.py.
        text = asr_artifacts.strip_hallucinated_tail(text)
        # Vocabulary corrections (task 48), the first of two call sites and
        # deliberately AFTER the strip: a substitution that changed the shape
        # of a caption-corpus artifact would stop the strip recognising it.
        # The partial's other consumer is `_end_of_turn_frames`, which reads
        # these words as a sentence — so correcting here also stops a mangled
        # word being weighed as evidence about whether the user has finished.
        text = _correct_vocab(text, "partial")
        self._partial_snapshot = text
        words = len(text.split())
        if words > self._live_word_count:
            self._live_words_at = clock.now()
            self._voiced_at_words = self._utt_voiced_frames
        self._live_word_count = words
        if self.on_chunk is None or not text:
            return
        try:
            self.on_chunk(text)
        except Exception:
            pass            # a listener's problem must not kill transcription

    def _take_chunks(self) -> list[concurrent.futures.Future]:
        """Hand the pending pieces over and stop tracking them.

        Called on the listen thread, which must not wait: whoever takes them
        resolves them. Returning rather than blocking here is the point.
        """
        futs, self._chunk_futs = self._chunk_futs, []
        # The utterance these belonged to is over either way — completed or
        # abandoned — so the running transcript starts again from nothing.
        # The generation bump is what makes that stick: any piece still inside
        # Whisper carries the old number and gets dropped when it surfaces,
        # instead of writing last utterance's words into this one's partial.
        with self._tail_lock:
            self._utt_gen += 1
            self._heard = ""
            self._tail_bridge.clear()
            self._reset_tail_locked()
            # Cleared under the same lock as the rest, and it matters more than
            # the others: a stale partial left here would be read by the NEXT
            # utterance's end-of-turn gate as evidence about a sentence that
            # was never said — holding a turn open, or firing it early, on the
            # strength of the last one's words.
            self._partial_snapshot = ""
            self._live_word_count = 0
            self._live_words_at = 0.0
        return futs

    def _reset_chunks(self) -> None:
        """Abandon pieces belonging to an utterance that never completed.

        Almost always a no-op — an utterance that ends normally has already
        had its pieces taken. When it isn't, real transcribed words are being
        thrown away, so it writes a row.

        The corpus buffer goes with them, and it has to: this is the path a
        turn takes when the stream dies mid-sentence, and audio left here
        would be concatenated onto the front of whatever is said next and
        written to the corpus as one clip under the next utterance's
        transcript.
        """
        self._retain_discard()
        futs = self._take_chunks()
        if futs:
            drops.record(
                "ears._reset_chunks", "utterance abandoned before it ended",
                chunks=len(futs))
        self._drop_chunks(futs)

    @staticmethod
    def _drop_chunks(futs: list[concurrent.futures.Future]) -> None:
        for f in futs:
            f.cancel()

    def resolve_chunks(
        self, futs: list[concurrent.futures.Future]
    ) -> tuple[str, float, int]:
        """Join the pieces, in the order they were spoken. Blocks — worker only.

        Usually returns immediately: each piece was transcribed while you were
        still talking. A piece that fails is skipped rather than allowed to take
        the whole turn with it — a gap in the middle of a transcript is bad, and
        losing the transcript entirely is worse.
        """
        parts, took, samples = [], 0.0, 0
        for f in futs:
            try:
                text, secs, n = f.result(timeout=60)
            except Exception as e:
                if CFG.DEBUG:
                    ui.event("error", f"[ears] chunk failed: {e}", ui.DEBUG)
                continue
            took += secs
            samples += n
            if text:
                parts.append(text)
        return " ".join(parts), took, samples
