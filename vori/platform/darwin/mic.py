"""Microphone permission — macOS, asked of the AEC helper (§1.2, §2.11.6).

On macOS the permission belongs to the binary that opens the device, and
that is the helper (`audio.py`'s `aec_io`), not this Python process
(`audio.py`'s `HELPER_ID` comment: TCC only prompts for a binary that can
quote a usage string from an `Info.plist` bound into its `__TEXT`
segment). So this module launches the helper in its `--check-mic` mode
(`native/aec_io.swift`), which answers
`AVCaptureDevice.authorizationStatus(for: .audio)` over the pipe as one
framed `TAG_MIC_PERMISSION` message (`audio.TAG_MIC_PERMISSION`) and exits
— the audio graph is never touched and the microphone is never opened just
to answer this.

Reading this must never prompt (`MicPermission`'s docstring): `--check-mic`
calls only `authorizationStatus`, never `requestAccess`.
"""
from __future__ import annotations

import struct
import subprocess
import sys
from typing import Callable

from ...capability import Availability
from .. import services as S
from ..services import MIC_DENIED, MIC_GRANTED, MIC_UNDETERMINED, MicState

id = "tcc_helper"
service = S.MIC_PERMISSION

#: How long `--check-mic` gets before it is treated as wedged. It does no
#: hardware work — just one enum read and one pipe write — so this is
#: generous, not tuned.
_QUERY_TIMEOUT = 5.0


def available() -> Availability:
    if sys.platform != "darwin":
        return Availability.no(
            f"darwin.mic only runs on macOS (this is {sys.platform})")
    return Availability.yes()


def build() -> "DarwinMicPermission":
    from .audio import ensure_helper
    # Resolved lazily in `state()` rather than here: `ensure_helper` refuses
    # when the helper is not built (T2.6 took its compiling branch out), and
    # `select.choose_all()` selecting this candidate must not turn that into
    # a MicPermission that could not be selected at all — "we could not ask"
    # is an answer this service has (`MIC_UNDETERMINED`) and a missing
    # implementation is not.
    return DarwinMicPermission(ensure_helper)


class DarwinMicPermission:
    id = id
    settings_hint = ""

    def __init__(self, resolve_helper: Callable[[], str]) -> None:
        self._resolve_helper = resolve_helper
        from ...state.machinepen import MIC_DENIED_HINT
        self.settings_hint = MIC_DENIED_HINT

    def state(self) -> MicState:
        try:
            helper = self._resolve_helper()
            payload = _query_helper(helper)
        except Exception as e:
            return MicState(MIC_UNDETERMINED,
                             detail=f"could not ask the helper: {e!r}")

        if payload == "granted":
            return MicState(MIC_GRANTED, detail="AVCaptureDevice: authorized")
        if payload == "denied":
            return MicState(MIC_DENIED, hint=self.settings_hint,
                             detail="AVCaptureDevice: denied/restricted")
        if payload == "undetermined":
            return MicState(MIC_UNDETERMINED, detail="AVCaptureDevice: not determined")
        return MicState(MIC_UNDETERMINED,
                         detail=f"helper answered with an unrecognised state: {payload!r}")


def _query_helper(helper_path: str, timeout: float = _QUERY_TIMEOUT) -> str:
    """Run `helper_path --check-mic` and decode its one framed message.

    Raises on anything that is not a clean, well-formed answer — a helper
    that exits some other way, a short read, a tag other than
    `TAG_MIC_PERMISSION` — so `state()`'s `except` is the one place that
    turns "could not tell" into `MIC_UNDETERMINED` rather than a crash.
    """
    from .audio import TAG_MIC_PERMISSION

    proc = subprocess.run([helper_path, "--check-mic"],
                          capture_output=True, timeout=timeout)
    out = proc.stdout
    if len(out) < 8:
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(
            f"--check-mic returned {len(out)} bytes (exit {proc.returncode})"
            + (f": {stderr[-300:]}" if stderr else ""))
    tag, length = struct.unpack("<II", out[:8])
    if tag != TAG_MIC_PERMISSION:
        raise RuntimeError(f"--check-mic answered with tag {tag}, not "
                           f"TAG_MIC_PERMISSION ({TAG_MIC_PERMISSION})")
    if len(out) < 8 + length:
        raise RuntimeError(
            f"--check-mic's frame claims {length} payload bytes but only "
            f"{len(out) - 8} arrived")
    return out[8:8 + length].decode("utf-8", "replace")
