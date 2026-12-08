"""Which microphone and speaker a person picked — a stored preference.

Same shape as volume.py, deliberately: a choice the user made outright,
never inferred. `null` for a leg means "follow the system default", which
is also what a missing, unreadable or wrong-version file means — a machine
that never touches the picker behaves exactly as before.

Identity (ADR 0035): the stored `id` is the OS's own device id (a CoreAudio
UID on the Mac) and is the only thing ever matched; `name` rides beside it
for display and is never a key. Nothing here resolves a device or looks at
what is plugged in — that is `devices.resolve_choice`'s job.

    {"version": 1,
     "input":  null,
     "output": {"id": "<CoreAudio UID>", "name": "Example Earbuds"}}
"""
from __future__ import annotations

import json
import os
import threading

from . import ui
from .config import CFG
from .platform.services import DeviceRef
from .state import disk

VERSION = 1
KINDS = ("input", "output")


class AudioChoice:
    """Owns the stored pick for each leg and the file it survives in.

    `path=None` uses CFG.AUDIO_CHOICE_PATH; tests pass a temp path so they
    never touch ~/.vori. The file is read once, at construction.
    """

    def __init__(self, path: str | None = None) -> None:
        self._lock = threading.Lock()
        self._path = CFG.AUDIO_CHOICE_PATH if path is None else path
        self._legs: dict[str, DeviceRef | None] = {k: None for k in KINDS}
        self._load()

    def get(self) -> tuple[DeviceRef | None, DeviceRef | None]:
        """(input, output); `None` for a leg that follows the system."""
        with self._lock:
            return self._legs["input"], self._legs["output"]

    def set(self, kind: str, ref: DeviceRef | None) -> None:
        """Store a pick for one leg (`None` = follow the system) and save."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}, not {kind!r}")
        with self._lock:
            self._legs[kind] = ref
            self._save()

    # -- persistence, same shape as volume.py's ------------------------------

    @staticmethod
    def _leg(raw: object) -> DeviceRef | None:
        if not isinstance(raw, dict):
            return None
        ident = raw.get("id")
        if not isinstance(ident, str) or not ident:
            return None
        name = raw.get("name")
        return DeviceRef(id=ident, name=name if isinstance(name, str) else "")

    def _load(self) -> None:
        if not self._path:
            return
        path = os.path.expanduser(self._path)
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return                      # first run
        except Exception as e:          # noqa: BLE001 — never fatal
            ui.event("error", f"[audio] choice file unreadable, following the "
                              f"system: {e.__class__.__name__}", ui.QUIET)
            return
        if not isinstance(data, dict) or data.get("version") != VERSION:
            return                      # a newer or older shape: follow the system
        for kind in KINDS:
            self._legs[kind] = self._leg(data.get(kind))

    def _save(self) -> None:
        if not self._path:
            return

        def leg(ref: DeviceRef | None):
            return None if ref is None else {"id": ref.id, "name": ref.name}

        try:
            disk.write_json_atomic(
                os.path.expanduser(self._path),
                {"version": VERSION,
                 **{k: leg(self._legs[k]) for k in KINDS}})
        except Exception:               # noqa: BLE001
            pass    # a pick we can't persist just means next session follows the system


# -- the published slice (`machine.audio_choice`) ----------------------------

def _row(ref: DeviceRef, default: DeviceRef | None, available: bool = True) -> dict:
    return {"id": ref.id, "name": ref.name or ref.id,
            "transport": ref.transport or "",
            "is_default": default is not None and ref.id == default.id,
            "available": available}


def _rows(listed, chosen: DeviceRef | None, default: DeviceRef | None) -> list[dict]:
    rows = [_row(r, default) for r in listed]
    # A chosen device that is not connected stays a row, under its stored name,
    # so the list can still show it selected (never matched to anything by name).
    if chosen is not None and not any(r.id == chosen.id for r in listed):
        rows.append(_row(chosen, default, available=False))
    return rows


def slice_body(choice, listing, default, in_use, *, switching: bool = False,
               blocked: str | None = None, audio_home: str = "local") -> dict:
    """`machine.audio_choice`, built from plain data (no I/O, no raising).

    `choice` is `AudioChoice.get()`; `listing` a `DeviceListing`; `default` the
    system `DevicePair`; `in_use` the `devices.InUse` resolved from them.
    `in_use.*` is the id of the device vori is on (null if none); `fallback.*`
    is the sentence saying why a chosen leg was replaced, present only then.
    """
    chosen_in, chosen_out = choice
    if not listing.supported:
        inputs, outputs = [], []
    else:
        inputs = _rows(listing.inputs, chosen_in, default.input)
        outputs = _rows(listing.outputs, chosen_out, default.output)
    fallback = {}
    if in_use.input_why:
        fallback["input"] = in_use.input_why
    if in_use.output_why:
        fallback["output"] = in_use.output_why
    ident = lambda ref: ref.id if ref is not None else None   # noqa: E731
    return {
        "supported": bool(listing.supported),
        "why": "" if listing.supported else (listing.why or "not supported here"),
        "inputs": inputs, "outputs": outputs,
        "selected": {"input": ident(chosen_in), "output": ident(chosen_out)},
        "in_use": {"input": ident(in_use.pair.input),
                   "output": ident(in_use.pair.output)},
        "fallback": fallback,
        "switching": bool(switching),
        "blocked": blocked,
        "audio_home": audio_home,
    }
