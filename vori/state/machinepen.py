"""The machine slice's pen: devices, coupling, audio health, wake locks.

The slice the design missed and Phase 0 named: "which devices are we
actually on, is the audio path alive, what keeps the machine awake" —
neither settings (user intent) nor session (conversation shape). Reporters
call note_*; the pen is claimed lazily, same contract as settingspen.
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
            _writer = rt.claim("machine", by="machine")
            _rt = rt
            _writer.update(lambda d: d.update(
                input_device=CFG.INPUT_DEVICE or "system default",
                output_device=CFG.OUTPUT_DEVICE or "system default"))
        return _writer


def note_devices(input_device: str = "", output_device: str = "") -> None:
    w = _pen()
    if w is None:
        return

    def _apply(d):
        if input_device:
            d["input_device"] = input_device
        if output_device:
            d["output_device"] = output_device
    w.update(_apply, kind="machine_changed", payload={"devices": True})


def note_coupling(pair: str, coupled: bool) -> None:
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(device_pair=pair, coupled=coupled),
                 kind="machine_changed",
                 payload={"pair": pair, "coupled": coupled})


def note_audio_health(component: str, verdict: str) -> None:
    """component: 'watchdog' (verdict: ok/stalled/silent/restarted/
    gave-up), 'aec' (a browser transport's own diagnosis,
    `browser_audio.py`), the local audio implementation's id — e.g.
    'coreaudio_vpio' — once T2.9's `cancellation()` verdict is known, or
    'audio' when nothing verified and only the declared fallback state
    (`platform.audio.FALLBACK_MESSAGE`) applies. `verdict` for the last two
    is `str(Cancellation(...))` or `FALLBACK_MESSAGE` — never a boolean."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d["audio_health"].update({component: verdict}),
                 kind="machine_changed",
                 payload={component: verdict})


MIC_DENIED_HINT = ("Open System Settings › Privacy & Security › Microphone "
                   "and allow Ginu")


def note_mic_permission(state: str, hint: str = "") -> None:
    """The microphone permission as a named state (onboarding design §7.2).

    `state` is one of unknown | granted | denied | undetermined | no_prompt.
    Today only the first three are ever written, and only from what the audio
    page reports about its own `getUserMedia`: the session cannot ask macOS
    directly, so "the page got a track" is the whole of what it knows.
    Distinguishing "never asked" from "asked and the OS refused to prompt"
    needs an OS query, which is platform-independence's to add behind this
    same field.
    """
    w = _pen()
    if w is not None:
        body = {"state": state, "hint": hint}
        w.update(lambda d: d.update(mic_permission=body),
                 kind="machine_changed", payload={"mic_permission": state})


def note_report(roles: dict, services: dict) -> None:
    """The platform-independence report's engine facts (design §2.10,
    T1.9/T2.10) — `vori/inference/report.py`'s `Report.roles_as_dict()` and
    `.services`, called once at boot from `session.py`. Written through
    unchanged rather than assumed, so this pen never has an opinion about
    what belongs in either — `report.py` is the one seam that knows how a
    selection becomes a reportable value."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(roles=roles, services=services),
                 kind="machine_changed", payload={"roles": True})


def note_model_tier(state: dict) -> None:
    """T3.7's decision (`vori/inference/tier.py`'s `TierState.as_dict()`),
    written whenever `run()` produces one — on boot and after an explicit
    Settings › Engine › *Re-measure* — never on a boot that read the
    persisted tier back unchanged, the same "only report what actually
    happened" rule `note_report` follows for the roles it's a sibling of."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(model_tier=state),
                 kind="machine_changed", payload={"model_tier": True})


def note_audio_devices(body: dict) -> None:
    """Settings › Voice › Audio devices: `audio_devices.rows()`'s body, whole.
    Written at startup, after every re-probe (a device change, a wake, a
    check from Settings) and after a forget — the table is small and every
    row's `checking`/`error` is live state, so it is replaced, not patched."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(audio_devices=body),
                 kind="machine_changed", payload={"audio_devices": True})


def note_echo_recheck(body: dict | None) -> None:
    """The echo re-check offer (`session._echo_publish`): `{state: "asking" |
    "checking", pair}` while one is open, None when there is nothing to show.
    Replaced whole — it is the banner's only input."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(echo_recheck=body),
                 kind="machine_changed", payload={"echo_recheck": True})


def note_audio_choice(body: dict) -> None:
    """The device picker's slice (`audio_choice.slice_body()`), whole — small,
    and `switching`/`audio_home` are live state, so replaced, not patched."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(audio_choice=body),
                 kind="machine_changed", payload={"audio_choice": True})


def note_wakelock(reasons: list[str]) -> None:
    w = _pen()
    if w is not None:
        held = sorted(reasons)
        w.update(lambda d: d.update(wakelock_reasons=held),
                 kind="machine_changed", payload={"wakelock": held})


def reset_for_tests() -> None:
    global _writer, _rt
    with _lock:
        _writer = None
        _rt = None
