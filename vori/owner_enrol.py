"""Guided voiceprint recording.

The only way an owner print is ever made. vori speaks one short instruction
per step, waits for its own voice to finish plus a beat, then listens; the
screen shows the phrase, five slots and "n of 5". Every clip is checked —
length, room noise, clipping, vori's own voice, a second speaker — and a good
one gets a tick, a bad one a plain-words reason and another go. After the
fifth, each sample is scored against the mean of the other four; the weakest
is re-asked if any falls short. Only when all of that holds is the print
built, written once, read back and swapped in (`OwnerPrint.install`).
Cancel, a timeout, or any failure saves nothing: there is no partial print
on disk, ever.

Everything the checks need from the outside — the embedder, the own-voice
classifier, speaking, the clock — is passed in, so the tests drive the whole
flow with synthetic clips and stub vectors.
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Callable

import numpy as np

from . import owner
from .config import CFG

# Read aloud at a normal pace, each is three to five seconds — comfortably
# over OWNER_GUIDED_MIN_SECONDS of voiced audio — with a spread of vowels
# and consonants so the five samples cover the voice, not one sound.
PHRASES = (
    "The quick brown fox jumps over the lazy dog and runs back home.",
    "I'm recording my voice so Ginu knows it's me when I speak.",
    "On a clear morning the river looks calm and the hills look close.",
    "Please read every word at your normal speaking pace and volume.",
    "Numbers like seven, twelve and forty are easy to say out loud.",
)

# Reason ids → what the screen shows (and vori says, once).
REASONS = {
    "too_short": "Too short. Read the whole phrase.",
    "clipped": "Too loud or clipped. Move back from the microphone a little.",
    "noisy": "Too noisy. There's too much background sound.",
    "own_voice": "That sounded like Ginu's own voice.",
    "two_speakers": "More than one voice was heard.",
    "no_measure": "That one couldn't be measured. Try again.",
    "inconsistent": "That one didn't match the others. Read it again.",
}

# Shown after three failures in a row on one slot.
TIPS = {
    "too_short": "Read the full phrase at your normal pace, without stopping.",
    "clipped": "Sit a little further from the microphone, or speak a little softer.",
    "noisy": "Move somewhere quieter, or turn off the fan, TV or music.",
    "own_voice": "Turn the speaker volume down, or let Ginu finish speaking before you record.",
    "two_speakers": "Ask the other person to stop talking while you record.",
    "no_measure": "Speak in your normal voice, close to the microphone.",
    "inconsistent": "Speak in your normal voice, the same way each time.",
}

TERMINAL = ("finished", "cancelled", "error")

_FRAME_S = 0.03
_ABS_VOICED_RMS = 0.004     # below this a frame is silence, whatever the room


def _frame_rms(audio: np.ndarray, sr: int) -> np.ndarray:
    hop = max(1, int(sr * _FRAME_S))
    n = len(audio) // hop
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    frames = np.asarray(audio[:n * hop], dtype=np.float32).reshape(n, hop)
    return np.sqrt(np.mean(np.square(frames), axis=1))


def measure(audio: np.ndarray, sr: int) -> dict:
    """voiced_seconds, snr_db, clipped (fraction) — no model, just levels.

    Room noise is the mean level of the quietest tenth of the clip: the
    captured buffer carries the pre-roll before speech and the endpoint
    pause after it, so that tenth is the room, not the voice. Speech is the
    90th-percentile frame. A frame is voiced when it is 10 dB over the room
    and over an absolute floor.
    """
    audio = np.asarray(audio, dtype=np.float32)
    rms = _frame_rms(audio, sr)
    if not rms.size:
        return {"voiced_seconds": 0.0, "snr_db": 0.0, "clipped": 0.0}
    quiet = np.sort(rms)[:max(1, rms.size // 10)]
    noise = max(float(np.mean(quiet)), 1e-6)
    speech = float(np.percentile(rms, 90))
    voiced = rms >= max(noise * 3.162, _ABS_VOICED_RMS)
    clipped = float(np.mean(np.abs(audio) >= 0.99)) if audio.size else 0.0
    return {
        "voiced_seconds": float(np.sum(voiced)) * _FRAME_S,
        "snr_db": 20.0 * float(np.log10(max(speech, 1e-6) / noise)),
        "clipped": clipped,
    }


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def leave_one_out(vecs: list[np.ndarray]) -> list[float]:
    """Each sample's cosine to the mean of the others."""
    out = []
    for i, v in enumerate(vecs):
        rest = [w for j, w in enumerate(vecs) if j != i]
        out.append(owner.similarity(v, _unit(np.mean(rest, axis=0))))
    return out


#: Per-mic plan §5 / §10: the recording is for the mic it started on.
MIC_CHANGED = "The microphone changed while recording. Nothing was saved."


class GuidedEnrolment:
    """One guided recording, start to finish, on its own thread.

    `offer()` is the collector: while `active`, the session hands it every
    captured utterance, ahead of overrides, echo and owner gates, and none
    of it goes anywhere else. Only a clip offered while the screen says
    "listening" is judged; anything earlier (vori's own instruction coming
    back through the mic, someone talking over it) is swallowed unjudged.
    """

    def __init__(
        self,
        print_: owner.OwnerPrint,
        *,
        on_change: Callable[[dict], None],
        say: Callable[[str], None] = lambda text: None,
        wait_quiet: Callable[[], None] = lambda: None,
        embed: Callable | None = None,
        is_own_voice: Callable[[np.ndarray], bool] = lambda audio: False,
        on_saved: Callable[[], None] = lambda: None,
        now: Callable[[], float] = time.monotonic,
        sr: int | None = None,
        total: int | None = None,
        mic_key: str | None = None,
        mic_label: str = "",
        current_key: Callable[[], str | None] | None = None,
    ) -> None:
        # Per-mic plan §5: a print is always for the mic in use when the
        # recording starts. `mic_key` None means this machine can't tell
        # mics apart, and records under the `unknown` key — never a refusal.
        # `current_key` is asked again at save: a different answer means
        # the mic changed under the recording, and nothing is saved.
        self.mic_key = mic_key
        self.mic_label = mic_label or (
            owner.UNKNOWN_LABEL if mic_key is None else mic_key)
        self._current_key = current_key
        self._mic_moved = False
        self._print = print_
        self._on_change = on_change
        self._say = say
        self._wait_quiet = wait_quiet
        self._embed = embed or owner.embed
        self._is_own_voice = is_own_voice
        self._on_saved = on_saved
        self._now = now
        self._sr = sr or CFG.SAMPLE_RATE
        self.total = int(total or CFG.OWNER_GUIDED_SAMPLES)
        self._lock = threading.Lock()
        self._clips: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._vecs: list[np.ndarray | None] = [None] * self.total
        self._armed_at = 0.0
        self.state = "prompting"
        self.step = 1
        self.items = [{"n": i + 1, "ok": None, "reason": None}
                      for i in range(self.total)]
        self.tip: str | None = None
        self.message: str | None = None
        self.loo: list[float] = []
        self.writes = 0

    # -- the outside's view ---------------------------------------------------

    @property
    def active(self) -> bool:
        return self.state not in TERMINAL

    def view(self) -> dict:
        with self._lock:
            return {
                "state": self.state, "step": self.step, "total": self.total,
                "done": sum(1 for it in self.items if it["ok"] is True),
                "prompt": PHRASES[(self.step - 1) % len(PHRASES)],
                "items": [dict(it) for it in self.items],
                "tip": self.tip, "message": self.message,
                "mic_label": self.mic_label,
            }

    def _set(self, **fields) -> None:
        with self._lock:
            for k, v in fields.items():
                setattr(self, k, v)
        try:
            self._on_change(self.view())
        except Exception:
            pass

    # -- control --------------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="owner-enrol", daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        self._stop.set()
        self._clips.put(None)

    def mic_changed(self) -> None:
        """The input moved while recording: stop, save nothing, say why."""
        self._mic_moved = True
        self.cancel()

    def _same_mic(self) -> bool:
        if self._mic_moved:
            return False
        if self._current_key is None:
            return True
        try:
            return self._current_key() == self.mic_key
        except Exception:
            return False        # can't confirm the mic: don't guess

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def offer(self, audio: np.ndarray, onset: float = 0.0) -> bool:
        """Take this utterance. True while enrolment is running — the caller
        must then do nothing else with it."""
        if not self.active:
            return False
        if self.state == "listening" and (
                not onset or onset >= self._armed_at - 0.35):
            self._clips.put(np.asarray(audio, dtype=np.float32))
        return True

    # -- the flow -------------------------------------------------------------

    def _speak(self, text: str) -> bool:
        """Say one line, wait for it to finish and a beat more. False when
        cancelled meanwhile."""
        try:
            self._say(text)
            self._wait_quiet()
        except Exception:
            pass
        return not self._stop.wait(CFG.OWNER_GUIDED_LISTEN_DELAY_S)

    def _deadline_left(self, started: float) -> float:
        return CFG.OWNER_GUIDED_TIMEOUT_S - (self._now() - started)

    def _run(self) -> None:
        started = self._now()
        try:
            self._flow(started)
        except Exception as e:     # never crash the session over this
            self._set(state="error",
                      message=f"Recording stopped: {type(e).__name__}. "
                              "Nothing was saved.")

    def _flow(self, started: float) -> None:
        fails_in_row = 0
        last_reason = None
        intro = ("Let's record your voiceprint. Read each phrase on screen "
                 "when I stop talking.")
        spoken = intro
        while True:
            open_slots = [i for i, v in enumerate(self._vecs) if v is None]
            if not open_slots:
                if self._stop.is_set():
                    return self._cancelled()
                if self._final_check():
                    return self._save()
                fails_in_row, last_reason = 0, None
                spoken = REASONS["inconsistent"]
                continue
            slot = open_slots[0]
            self._set(state="prompting", step=slot + 1)
            if not self._speak(f"{spoken} Phrase {slot + 1} of {self.total}."
                               if spoken else
                               f"Phrase {slot + 1} of {self.total}."):
                return self._cancelled()
            # Anything captured while vori was talking is not a sample.
            while not self._clips.empty():
                try:
                    self._clips.get_nowait()
                except queue.Empty:
                    break
            self._armed_at = self._now()
            self._set(state="listening")
            left = self._deadline_left(started)
            if left <= 0:
                return self._timed_out()
            try:
                clip = self._clips.get(timeout=left)
            except queue.Empty:
                return self._timed_out()
            if clip is None or self._stop.is_set():
                return self._cancelled()
            self._set(state="checking")
            reason, vec = self._check(clip)
            if reason is None:
                fails_in_row, last_reason = 0, None
                self._vecs[slot] = vec
                with self._lock:
                    self.items[slot] = {"n": slot + 1, "ok": True,
                                        "reason": None}
                    self.tip = None
                self._set()
                spoken = "Got it."
                continue
            fails_in_row = fails_in_row + 1 if reason == last_reason else 1
            last_reason = reason
            with self._lock:
                self.items[slot] = {"n": slot + 1, "ok": False,
                                    "reason": REASONS[reason]}
                self.tip = TIPS[reason] if fails_in_row >= 3 else self.tip
            self._set()
            spoken = REASONS[reason]

    def _check(self, clip: np.ndarray) -> tuple[str | None, np.ndarray | None]:
        """(reason id or None, embedding). Cheapest tests first."""
        m = measure(clip, self._sr)
        if m["voiced_seconds"] < CFG.OWNER_GUIDED_MIN_SECONDS:
            return "too_short", None
        if m["clipped"] > CFG.OWNER_GUIDED_MAX_CLIPPED:
            return "clipped", None
        if m["snr_db"] < CFG.OWNER_GUIDED_MIN_SNR_DB:
            return "noisy", None
        try:
            if self._is_own_voice(clip):
                return "own_voice", None
        except Exception:
            pass
        vec = self._embed(clip, self._sr)
        if vec is None:
            return "no_measure", None
        vec = _unit(np.asarray(vec, dtype=np.float32))
        half = len(clip) // 2
        if half >= CFG.OWNER_GUIDED_HALF_SECONDS * self._sr:
            a, b = self._embed(clip[:half], self._sr), self._embed(clip[half:], self._sr)
            if a is not None and b is not None and owner.similarity(
                    _unit(np.asarray(a, dtype=np.float32)),
                    _unit(np.asarray(b, dtype=np.float32))
            ) < CFG.OWNER_GUIDED_SAME_SPEAKER:
                return "two_speakers", None
        taken = [v for v in self._vecs if v is not None]
        if len(taken) >= 2 and owner.similarity(
                vec, _unit(np.mean(taken, axis=0))) < CFG.OWNER_GUIDED_SAME_SPEAKER:
            return "two_speakers", None
        return None, vec

    def _final_check(self) -> bool:
        vecs = [v for v in self._vecs if v is not None]
        self.loo = leave_one_out(vecs)
        worst = int(np.argmin(self.loo))
        if self.loo[worst] >= CFG.OWNER_GUIDED_LOO_MIN:
            return True
        self._vecs[worst] = None
        with self._lock:
            self.items[worst] = {"n": worst + 1, "ok": False,
                                 "reason": REASONS["inconsistent"]}
        self._set()
        return False

    def _save(self) -> None:
        vecs = [v for v in self._vecs if v is not None]
        centroid = _unit(np.mean(vecs, axis=0))
        if not self._same_mic():
            self._set(state="error", tip=None, message=MIC_CHANGED)
            return
        try:
            self.writes += 1
            self._print.install(centroid, n=len(vecs),
                                loo_median=float(np.median(self.loo)),
                                key=self.mic_key or owner.UNKNOWN_KEY,
                                label=self.mic_label)
        except Exception as e:
            owner._note(f"guided voiceprint not saved: {e}")
            self._set(state="error",
                      message="The voiceprint couldn't be saved. Your "
                              "previous setting is unchanged.")
            return
        self._set(state="finished", step=self.total, tip=None,
                  message="Voiceprint saved.")
        try:
            self._on_saved()
        except Exception:
            pass
        try:
            self._say("Saved. That's your voiceprint.")
        except Exception:
            pass

    def _cancelled(self) -> None:
        if self._mic_moved:
            self._set(state="error", tip=None, message=MIC_CHANGED)
            return
        self._set(state="cancelled", message="Cancelled. Nothing was saved.")

    def _timed_out(self) -> None:
        self._set(state="error",
                  message="Recording timed out. Nothing was saved.")
