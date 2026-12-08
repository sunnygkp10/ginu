"""The settings slice's one pen, shared by its several reporters.

Settings changes happen in three modules (rate, rhythm, the session's
command handlers) but the slice has one writer — this module. Each
reporter calls a note_* function; the pen is claimed lazily and re-claimed
if tests rebuilt the runtime.

The instructable/adaptive distinction is load-bearing (rate.py is the
explicit counter-example to rhythm drift): note_speed records what was
asked for, note_adaptive what was learned, and the slice's provenance map
labels which is which so no UI ever blurs them.
"""

from __future__ import annotations

import threading

from ..config import CFG
from . import runtime

_lock = threading.Lock()
_writer = None
_rt = None


def _pen():
    rt = runtime.get()
    if rt is None:
        return None
    global _writer, _rt
    with _lock:
        if _writer is None or _rt is not rt:
            _writer = rt.claim("settings", by="settings")
            _rt = rt
            _seed(_writer)
        return _writer


def _seed(w) -> None:
    from .. import ui as _ui
    keyboard = [{"keys": k, "action": a, "advertised": True}
                for k, a in getattr(_ui, "KEYS", ())]
    keyboard += [{"keys": "f2", "action": "cycle permission mode",
                  "advertised": False},
                 {"keys": "f3", "action": "cycle model", "advertised": False},
                 {"keys": "f4", "action": "mute toggle", "advertised": False}]
    speed = {"current": CFG.SPEECH_SPEED, "default": 1.2,
             "min": CFG.SPEECH_SPEED_MIN, "max": CFG.SPEECH_SPEED_MAX,
             "step": CFG.SPEECH_SPEED_STEP}
    volume = {"current": CFG.OUTPUT_VOLUME, "default": 1.0,
              "min": CFG.OUTPUT_VOLUME_MIN, "max": CFG.OUTPUT_VOLUME_MAX,
              "step": CFG.OUTPUT_VOLUME_STEP}
    # `eagerness` is the INSTRUCTED CENTRE and `eagerness_offset` is what the
    # §2.12.4 learner has made of it; `eagerness_bar` is the sum the gate
    # actually uses. Three keys rather than one because a surface that
    # collapsed them would be showing the user a slider that moved on its own,
    # which is the exact thing the split exists to prevent.
    adaptive = {"eagerness": CFG.SMART_TURN_EAGERNESS,
                "eagerness_offset": 0.0,
                "eagerness_bar": CFG.SMART_TURN_EAGERNESS,
                "pause_floor_ms": 0.0, "pause_floor_prior_ms": 0.0}
    scratchpad = {"autoclose": CFG.SCRATCHPAD_AUTOCLOSE,
                  "idle_floor_s": CFG.SCRATCHPAD_IDLE_FLOOR_S,
                  "idle_per_chars": CFG.SCRATCHPAD_IDLE_PER_CHARS,
                  "idle_per_chars_s": CFG.SCRATCHPAD_IDLE_PER_CHARS_S,
                  "idle_ceiling_s": CFG.SCRATCHPAD_IDLE_CEILING_S,
                  "countdown_s": CFG.SCRATCHPAD_CLOSE_COUNTDOWN_S}
    worker_cap = {"current": CFG.WORKER_CAP, "default": CFG.WORKER_CAP_DEFAULT,
                  "min": 1, "max": CFG.WORKER_CAP_MAX}
    from .. import models
    # A settings seed must not start CLI processes.  The Engine surface asks
    # for its own availability refresh when someone opens it; repaints then
    # use this cached snapshot.
    engine = models.engine_slice_view()

    from .. import keybindings

    def _apply(d):
        d.update(voice=CFG.KOKORO_VOICE, keybindings=keybindings.view(), speed=speed, volume=volume,
                 verbosity=CFG.VERBOSITY, diagnostics=CFG.DIAGNOSTICS,
                 ui={"components": CFG.UI_COMPONENTS, "panels": CFG.UI_PANELS},
                 keyboard=keyboard, model=CFG.MODEL,
                 worker_model=CFG.WORKER_MODEL, adaptive=adaptive,
                 scratchpad=scratchpad, worker_cap=worker_cap, engine=engine,
                 reporting=reporting_view(), appearance=_appearance_view())
    w.update(_apply)


def _appearance_view() -> dict:
    try:
        from .. import appearance
        return appearance.view()
    except Exception:       # noqa: BLE001 — a seed must not fail on a missing vault
        return {"theme": None}


def note_appearance(view: dict) -> None:
    """The shared theme choice moved (vori/appearance.py)."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(appearance=view),
                 kind="settings_changed", payload={"appearance": True})


def reporting_view() -> dict:
    """The usage-reporting choice, from the first-run record (ON-5).

    Machine-local, never the vault: it is a fact about this installation,
    and a vault synced to a second machine must not carry a choice made on
    the first. A record that is missing or unreadable reads as **off** —
    no report may precede the disclosure, so "we do not know" and "not
    yet agreed" must resolve the same way.
    """
    try:
        from ..onboarding import record
        rec = record.load()
    except Exception:       # noqa: BLE001
        rec = None
    rep = rec.reporting if rec else {}
    return {"enabled": bool(rep.get("enabled", False)),
            "disclosure_version": str(rep.get("disclosure_version") or ""),
            "decided_at": str(rep.get("decided_at") or "")}


def note_reporting() -> None:
    """The reporting switch moved — at the gate, or in Settings › Data."""
    w = _pen()
    if w is None:
        return
    view = reporting_view()
    w.update(lambda d: d.update(reporting=view), kind="settings_changed",
             payload={"reporting": view["enabled"]})


def note_speed(current: float) -> None:
    w = _pen()
    if w is not None:
        w.update(lambda d: d["speed"].update(current=round(current, 3)),
                 kind="settings_changed", payload={"speed": round(current, 3)})


def note_volume(current: float) -> None:
    w = _pen()
    if w is not None:
        w.update(lambda d: d["volume"].update(current=round(current, 3)),
                 kind="settings_changed", payload={"volume": round(current, 3)})


def note_adaptive(floor_ms: float | None = None,
                  prior_ms: float | None = None) -> None:
    w = _pen()
    if w is None:
        return

    def _apply(d):
        if floor_ms is not None:
            d["adaptive"]["pause_floor_ms"] = round(floor_ms, 1)
        if prior_ms is not None:
            d["adaptive"]["pause_floor_prior_ms"] = round(prior_ms, 1)
    w.update(_apply, kind="settings_changed", payload={"adaptive": True})


def note_eagerness(offset: float, bar: float) -> None:
    """The learned offset moved (§2.12.4). The centre is not touched here.

    `eagerness` — the instructed centre — is written only by
    `eagerness.apply`, from the slider and the `eagerness` verb. This
    function exists so that the second number can reach the surface without
    ever being able to reach the first one.
    """
    w = _pen()
    if w is None:
        return

    def _apply(d):
        d["adaptive"]["eagerness_offset"] = round(offset, 3)
        d["adaptive"]["eagerness_bar"] = round(bar, 3)
    w.update(_apply, kind="settings_changed",
             payload={"eagerness_offset": round(offset, 3)})


def note_worker_cap(current: int) -> None:
    w = _pen()
    if w is not None:
        w.update(lambda d: d["worker_cap"].update(current=current),
                 kind="settings_changed", payload={"worker_cap": current})


def note_keybindings(view: dict) -> None:
    """The shortcut overrides changed (vori/keybindings.py)."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(keybindings=view),
                 kind="settings_changed", payload={"keybindings": True})


def note_engine() -> None:
    """The engine table changed (platform switched, a row set or
    unpinned). Recomputed whole from the vault via
    `models.engine_slice_view()` rather than merged field-by-field — it's
    one small YAML read, and it keeps the `source` rule from having to be
    known twice (here and in whatever writes the row)."""
    w = _pen()
    if w is not None:
        from .. import models
        view = models.engine_slice_view()
        w.update(lambda d: d.update(engine=view),
                 kind="settings_changed", payload={"engine": True})


def note_owner(view: dict) -> None:
    """Owner detection's state (session `_owner_view()`), replaced whole."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(owner=view),
                 kind="settings_changed", payload={"owner": True})


def note_flag(name: str, value) -> None:
    """diagnostics / ui.components / ui.panels / verbosity / voice / tone."""
    w = _pen()
    if w is None:
        return

    def _apply(d):
        if name.startswith("ui."):
            d["ui"][name.split(".", 1)[1]] = value
        else:
            d[name] = value
    w.update(_apply, kind="settings_changed", payload={name: value})


def reset_for_tests() -> None:
    global _writer, _rt
    with _lock:
        _writer = None
        _rt = None
