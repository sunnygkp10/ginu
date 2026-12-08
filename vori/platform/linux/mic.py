"""Microphone permission — Linux, `no_prompt` (§1.2, §2.11.6).

Not a missing implementation: desktop Linux has no OS-level microphone
authorization to read at all, so `no_prompt` is our own honest answer,
given by our own implementation, every time. What this module *can* say
is whether there is a capture device to use in the first place — where
PipeWire/PulseAudio lists none, that is reported as the detail, because
`no capture device visible` and `there is no permission concept here` are
two different problems wearing the same `no_prompt` state.

`_list_sources` is injected so the unit tests never shell out to `pactl`.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from typing import Callable

from ...capability import Availability
from .. import services as S
from ..services import MIC_NO_PROMPT, MicState

id = "no_prompt"
service = S.MIC_PERMISSION

_NO_DEVICE_DETAIL = (
    "no capture device visible — check that PipeWire or PulseAudio is running")


def available() -> Availability:
    if sys.platform != "linux":
        return Availability.no(
            f"linux.mic only runs on Linux (this is {sys.platform})")
    return Availability.yes()


def build() -> "LinuxMicPermission":
    return LinuxMicPermission(_list_sources)


class LinuxMicPermission:
    id = id
    settings_hint = ""

    def __init__(self, list_sources: Callable[[], list[str]]):
        self._list_sources = list_sources

    def state(self) -> MicState:
        sources = self._list_sources()
        if not sources:
            return MicState(MIC_NO_PROMPT, detail=_NO_DEVICE_DETAIL)
        return MicState(MIC_NO_PROMPT, detail="")


def _list_sources() -> list[str]:
    if shutil.which("pactl") is None:
        return []
    try:
        out = subprocess.run(["pactl", "list", "short", "sources"],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if out.returncode != 0:
        return []
    return [line for line in out.stdout.splitlines() if line.strip()]
