"""How loud vori's spoken output is — instructable, not adaptive.

Same shape as rate.py, deliberately: a preference the user states, never
something the system infers from behaviour. There is no history read here,
no percentile, no EMA of anything observed. Every value that ends up in
CFG.OUTPUT_VOLUME was asked for outright, by an absolute setting or a
relative nudge, and nothing else ever changes it.

`Mouth._apply_gain` reads CFG.OUTPUT_VOLUME fresh per block, the same way it
already read CFG.SPEECH_SPEED fresh per sentence — mutating it here takes
effect on the very next block written, no restart. It multiplies in
ALONGSIDE the duck gain, not instead of it: a duck is `OUTPUT_VOLUME *
DUCK_GAIN`, a proportional dip off whatever you last set, not a jump to
DUCK_GAIN's absolute floor regardless of how loud "normal" currently is.
"""
from __future__ import annotations

import json
import os
import threading

from .config import CFG
from .state import disk


class OutputVolume:
    """Owns the live output-volume multiplier, its bounds, and the file it
    survives a restart in. One instance per process, constructed at session
    start so the persisted value is in CFG.OUTPUT_VOLUME before the first
    block is ever played.

    `path=None` uses CFG.VOLUME_PATH; tests pass a temp path so they never
    touch ~/.vori. `default=None` reads CFG.OUTPUT_VOLUME at construction
    time, correct for the one instance a real session ever creates — tests
    pass it explicitly instead, for the same reason rate.py's SpeechRate
    does: CFG.OUTPUT_VOLUME is one shared mutable field, and reading it
    implicitly would make a second OutputVolume in the same process inherit
    whatever the first one's mutations left behind.
    """

    def __init__(self, path: str | None = None, default: float | None = None) -> None:
        self._lock = threading.Lock()
        self._path = CFG.VOLUME_PATH if path is None else path
        self.default = CFG.OUTPUT_VOLUME if default is None else default
        CFG.OUTPUT_VOLUME = self.clamp(self._load())

    # -- pure ------------------------------------------------------------

    def clamp(self, value: float) -> float:
        return min(CFG.OUTPUT_VOLUME_MAX, max(CFG.OUTPUT_VOLUME_MIN, float(value)))

    # -- current value -----------------------------------------------------

    @property
    def current(self) -> float:
        return CFG.OUTPUT_VOLUME

    @property
    def is_default(self) -> bool:
        return abs(self.current - self.default) < 1e-9

    # -- the two ways a value can be asked for ------------------------------

    def set_absolute(self, value: float) -> float:
        """A settings value, typed or configured up front."""
        with self._lock:
            value = self.clamp(value)
            CFG.OUTPUT_VOLUME = value
            self._save(value)
            return value

    def adjust(self, louder: bool) -> float:
        """One step, in one direction. 'A little louder', 'a bit quieter'."""
        with self._lock:
            step = CFG.OUTPUT_VOLUME_STEP * (1 if louder else -1)
            value = self.clamp(CFG.OUTPUT_VOLUME + step)
            CFG.OUTPUT_VOLUME = value
            self._save(value)
            return value

    def reset(self) -> float:
        """'Normal volume' — the one phrase that always lands on the same
        place, however many nudges came before it."""
        return self.set_absolute(self.default)

    # -- persistence, same shape as rate.py's ------------------------------

    def _load(self) -> float:
        if not self._path:
            return self.default
        try:
            with open(os.path.expanduser(self._path), encoding="utf-8") as fh:
                return float(json.load(fh).get("volume", self.default))
        except Exception:
            return self.default        # first run, or a file we can't read

    def _save(self, value: float) -> None:
        if not self._path:
            return
        try:
            disk.write_json_atomic(self._path, {"volume": round(value, 3)}, indent=None)
        except Exception:
            pass    # a volume we can't persist just means next session starts at default
        from .state import settingspen
        settingspen.note_volume(value)
