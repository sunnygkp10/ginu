"""Autostart — Linux, an XDG desktop autostart entry (§1.2).

`~/.config/autostart/ginu.desktop`, `X-GNOME-Autostart-enabled=true`. Like
the Run key, a `.desktop` file has no separate "loaded" state — the
session reads it at login, and either the file is there or it is not — so
`status()` reports `enabled` and `loaded` equal, the same rule Windows'
implementation follows.

`_dir` is a constructor parameter so the unit tests write into a temp
directory rather than the developer's real `~/.config/autostart`.
"""
from __future__ import annotations

import os
import sys

from ...capability import Availability
from .. import services as S
from ..services import AutostartStatus

id = "xdg_autostart"
service = S.AUTOSTART

_FILENAME = "ginu.desktop"
#: The file an install from before the rename to Ginu left behind; enable and
#: disable remove it so two sessions never start at login.
_LEGACY_FILENAME = "vori.desktop"

_TEMPLATE = """[Desktop Entry]
Type=Application
Name=Ginu
Exec={exec_line}
{path_line}X-GNOME-Autostart-enabled=true
"""


def available() -> Availability:
    if sys.platform != "linux":
        return Availability.no(
            f"linux.autostart only runs on Linux (this is {sys.platform})")
    return Availability.yes()


def build() -> "LinuxAutostart":
    return LinuxAutostart(os.path.expanduser("~/.config/autostart"))


def _quote(part: str) -> str:
    return part.replace(" ", r"\ ") if " " in part else part


class LinuxAutostart:
    id = id

    def __init__(self, autostart_dir: str):
        self._dir = autostart_dir

    @property
    def _path(self) -> str:
        return os.path.join(self._dir, _FILENAME)

    def _evict_legacy(self) -> None:
        try:
            os.remove(os.path.join(self._dir, _LEGACY_FILENAME))
        except OSError:
            pass

    def enable(self, command: list[str], workdir: str | None = None) -> AutostartStatus:
        os.makedirs(self._dir, exist_ok=True)
        self._evict_legacy()
        exec_line = " ".join(_quote(c) for c in command)
        path_line = f"Path={workdir}\n" if workdir else ""
        with open(self._path, "w", encoding="utf-8") as f:
            f.write(_TEMPLATE.format(exec_line=exec_line, path_line=path_line))
        return self.status()

    def disable(self) -> AutostartStatus:
        self._evict_legacy()
        try:
            os.remove(self._path)
        except FileNotFoundError:
            pass  # already gone — disable() is idempotent
        return self.status()

    def status(self) -> AutostartStatus:
        try:
            with open(self._path, encoding="utf-8") as f:
                content = f.read()
        except FileNotFoundError:
            return AutostartStatus(enabled=False, loaded=False)
        exe = ""
        for line in content.splitlines():
            if line.startswith("Exec="):
                exe = line[len("Exec="):].split(" ", 1)[0].replace(r"\ ", " ")
                break
        broken = "" if not exe or os.path.exists(exe) else (
            f"the recorded interpreter no longer exists at {exe}")
        return AutostartStatus(enabled=True, loaded=True, broken_reason=broken)
