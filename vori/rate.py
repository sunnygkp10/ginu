"""How fast Kokoro talks — instructable, not adaptive.
The user was explicit about the distinction (docs/decisions, the speech-rate
ADR): speaking rate is a preference the user states, never something the
system infers or tunes from behaviour. That's deliberately unlike
rhythm.py's learned pause floor, which drifted on its own and started
cutting the user off mid-sentence — this module is the counter-example. There is
no history read here, no percentile, no EMA of anything observed. Every
value that ends up in CFG.SPEECH_SPEED was asked for outright, by an
absolute setting or a relative nudge, and nothing else ever changes it.

Kokoro's `speed` is read fresh by Mouth._synth() on every sentence
(mouth.py), so mutating CFG.SPEECH_SPEED here takes effect on the very next
thing spoken — no model reload, no restart.
"""
from __future__ import annotations

import json
import os
import threading

from .config import CFG
from .state import disk


class SpeechRate:
    """Owns the live rate, its bounds, and the file it survives a restart in.

    One instance per process, constructed at session start so the persisted
    value is in CFG.SPEECH_SPEED before the first sentence is ever spoken.
    `path=None` uses CFG.SPEECH_RATE_PATH; tests pass a temp path so they
    never touch ~/.vori.

    `default=None` reads CFG.SPEECH_SPEED at construction time — the
    dataclass default, or VORI_SPEECH_SPEED if that env var is set — which
    is correct for the one instance a real session ever creates. Tests pass
    it explicitly instead: CFG.SPEECH_SPEED is one shared mutable field, and
    reading it implicitly would make a second SpeechRate in the same process
    inherit whatever the first one's mutations left behind rather than a
    real baseline.
    """

    def __init__(self, path: str | None = None, default: float | None = None) -> None:
        self._lock = threading.Lock()
        self._path = CFG.SPEECH_RATE_PATH if path is None else path
        # What "reset" returns to. Captured before the persisted value below
        # overwrites the live field, or reset() would have nothing to reset to.
        self.default = CFG.SPEECH_SPEED if default is None else default
        CFG.SPEECH_SPEED = self.clamp(self._load())

    # -- pure ------------------------------------------------------------

    def clamp(self, value: float) -> float:
        return min(CFG.SPEECH_SPEED_MAX, max(CFG.SPEECH_SPEED_MIN, float(value)))

    # -- current value -----------------------------------------------------

    @property
    def current(self) -> float:
        return CFG.SPEECH_SPEED

    @property
    def is_default(self) -> bool:
        return abs(self.current - self.default) < 1e-9

    # -- the two ways a value can be asked for ------------------------------
    # Both funnel through `clamp`, so a settings value and a string of voice
    # nudges can never land on different numbers for the same intent.

    def set_absolute(self, value: float) -> float:
        """A settings value, typed or configured up front."""
        with self._lock:
            value = self.clamp(value)
            CFG.SPEECH_SPEED = value
            self._save(value)
            return value

    def adjust(self, faster: bool) -> float:
        """One step, in one direction. 'A little faster', 'a bit slower' —
        said by the model on your behalf once it recognises the request; see
        prompts.py's <rate> tag. Deliberately no magnitude parameter: the
        model conveys direction, this module owns how big a step is, so a
        request it can't size correctly can't misfire past the clamp either.
        """
        with self._lock:
            step = CFG.SPEECH_SPEED_STEP * (1 if faster else -1)
            value = self.clamp(CFG.SPEECH_SPEED + step)
            CFG.SPEECH_SPEED = value
            self._save(value)
            return value

    def reset(self) -> float:
        """'Normal speed' — the one phrase that always lands on the same
        place, however many nudges came before it."""
        return self.set_absolute(self.default)

    # -- persistence, same shape as rhythm.py's prior and owner.py's print --

    def _load(self) -> float:
        if not self._path:
            return self.default
        try:
            with open(os.path.expanduser(self._path), encoding="utf-8") as fh:
                return float(json.load(fh).get("speed", self.default))
        except Exception:
            return self.default        # first run, or a file we can't read

    def _save(self, value: float) -> None:
        if not self._path:
            return
        try:
            disk.write_json_atomic(self._path, {"speed": round(value, 3)}, indent=None)
        except Exception:
            pass    # a rate we can't persist just means next session starts at default
        from .state import settingspen
        settingspen.note_speed(value)
