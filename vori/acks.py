"""The "on it" before the answer — perceived latency, not latency.

docs/input-gating-latency-spec.md §7, stage one only. When a work turn
commits, something short and contentless plays IMMEDIATELY, because silence
between your last word and the first of the reply is the thing that reads as
failure; "let me think" followed by four seconds of quiet is fine — the
words promise the pause.

The clips are synthesised once with the session's own Kokoro voice —
`Mouth._synth`, the same pipeline every real sentence takes, so the ack and
the reply are indistinguishably one speaker — and cached under CFG.ACK_DIR
keyed by voice, speed, and text, so a session pays synthesis only for
phrases its voice has never said. Playback is a cache lookup and a
`play_audio` call: zero runtime synthesis, which is the entire reason a bank
beats generating each ack live.

The bank is big (60+) and the picker refuses anything said within the last
CFG.ACK_NO_REPEAT picks — the spec's number, because eight variants across a
two-hour session sounds like a script and makes the whole thing feel dumber
than saying nothing.

The hard constraint, enforced by the list itself: no content, no claims.
Every phrase acknowledges HEARING; none asserts anything about what was
heard. "Sure, the auth router looks fine" before anything has been examined
is a machine that lies confidently — so no phrase here could ever be wrong.

Stage two — generated, contextual acks — is deliberately unbuilt until this
bank has been lived with and actually found canned (the spec's own gate).
"""
from __future__ import annotations

import hashlib
import os
import random
import threading
import collections

import numpy as np

from . import ui
from .audio_dsp import NORMALIZE_VERSION, normalize_sentence
from .config import CFG

# Non-committal by construction. Grouped only for editing sanity; the picker
# sees one flat pool.
PHRASES: tuple[str, ...] = (
    # plain acknowledgement
    "Sure.", "Okay.", "Right.", "Got it.", "On it.", "Okay, sure.",
    "Alright.", "Yep, okay.", "Okay then.", "Right, okay.",
    # let me look
    "Let me look.", "Let me check.", "I'll take a look.", "Taking a look.",
    "Let me see.", "Let's see.", "Let me have a look.", "I'll check.",
    "Having a look.", "Let me find out.", "I'll go look.",
    # thinking
    "Let me think.", "Hmm, let me think.", "Give me a second.",
    "One moment.", "Just a moment.", "Give me a moment.", "Hold on.",
    "Bear with me.", "Just a second.", "One sec.", "Thinking.",
    "Let me work that out.", "Let me figure that out.",
    # reactions — still contentless
    "Hmm.", "Ah, okay.", "Interesting.", "Good question.",
    "Hmm, good question.", "Ah, right.", "Oh, okay.", "Fair enough.",
    "Okay, let's see.", "Right, let me look.", "Hmm, okay.",
    "Ah, let me check.", "Good one.", "Okay, thinking.",
    # working
    "Working on it.", "Starting on that.", "Looking now.", "Checking now.",
    "On that now.", "Digging in.", "Going in.", "Right, on it.",
    "Okay, on it.", "Let me dig into that.", "I'll get into it.",
    "Looking into it.", "Let me get into that.",
)


def _clip_path(text: str) -> str:
    # Voice and speed are part of the identity: a bank recorded for one
    # voice must not answer for another, and a speed change re-records.
    # `NORMALIZE_VERSION` is here too — a clip recorded before a change to
    # `audio_dsp.normalize_sentence`'s target would otherwise keep playing
    # at the old level forever (same reasoning as Mouth._disk_path).
    key = f"{CFG.KOKORO_VOICE}|{CFG.SPEECH_SPEED}|{text}|n{NORMALIZE_VERSION}"
    return os.path.join(
        CFG.ACK_DIR, hashlib.sha1(key.encode()).hexdigest()[:16] + ".npy")


class AckBank:
    """Synthesise once, cache on disk, play from RAM.

    `synth` is `Mouth._synth` (text -> (audio, cues)); injected so tests
    hand in a fake and so this module never imports the mouth. `build`
    runs off-thread at startup and is safe to die mid-way: `play` only
    ever offers what exists, and a bank that is still building simply has
    fewer variants for a while. Every failure is silence — an ack is a
    courtesy, and a courtesy must never cost a turn or a crash.
    """

    def __init__(self, synth) -> None:
        self._synth = synth
        self._clips: dict[str, np.ndarray] = {}
        self._recent: collections.deque[str] = collections.deque(
            maxlen=max(1, CFG.ACK_NO_REPEAT))
        self._lock = threading.Lock()
        self._building = False

    def build_async(self) -> None:
        """Fill the cache in the background; skip whatever already exists."""
        if self._building:
            return
        self._building = True
        threading.Thread(target=self._build, name="ack-bank",
                         daemon=True).start()

    def _build(self) -> None:
        try:
            os.makedirs(CFG.ACK_DIR, exist_ok=True)
        except OSError:
            return
        made = 0
        for text in PHRASES:
            path = _clip_path(text)
            if os.path.exists(path):
                continue
            try:
                audio, _ = self._synth(text)
                if audio is None or not len(audio):
                    continue
                audio, _ = normalize_sentence(audio, CFG.TTS_SAMPLE_RATE)
                np.save(path, audio.astype(np.float32))
                made += 1
            except Exception:
                # One bad phrase must not stop the rest of the bank.
                continue
        if made:
            ui.event(ui.KIND_NOTICE,
                     f"   ack bank: {made} clips recorded "
                     f"({CFG.KOKORO_VOICE})", ui.DEBUG)

    def _load(self, text: str) -> np.ndarray | None:
        clip = self._clips.get(text)
        if clip is not None:
            return clip
        try:
            clip = np.load(_clip_path(text))
        except Exception:
            return None
        self._clips[text] = clip
        return clip

    def pick(self) -> tuple[str, np.ndarray] | None:
        """A clip that exists and hasn't been said recently, or None.

        None whenever the bank can't do its job honestly — nothing built
        yet, or everything available was said within the no-repeat window.
        Silence is always acceptable; repetition is what the spec bans.
        """
        with self._lock:
            fresh = [t for t in PHRASES if t not in self._recent]
            random.shuffle(fresh)
            for text in fresh:
                clip = self._load(text)
                if clip is None:
                    continue
                self._recent.append(text)
                return text, clip
        return None

    def play(self, mouth) -> bool:
        """Play one ack through the mouth. True if anything sounded."""
        picked = self.pick()
        if picked is None:
            return False
        text, clip = picked
        try:
            mouth.play_audio(clip)
        except Exception:
            return False
        return True
