"""Autostart — Windows, the Run key (§1.2).

`HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`, one
`Ginu` value holding the command line. The Run key has no separate
"loaded" state the way a launchd plist does — `status()` reports `enabled`
and `loaded` equal on purpose (`AutostartStatus`'s docstring: "a target
where they cannot differ").

`winreg` only exists on Windows, so every touch of it is behind `_RegKey`,
built lazily by `_real_key()` — never at module scope, never in
`__init__`.
"""
from __future__ import annotations

import os
import sys
from typing import Protocol

from ...capability import Availability
from .. import services as S
from ..services import AutostartStatus

id = "run_key"
service = S.AUTOSTART

_VALUE_NAME = "Ginu"
#: The value an install from before the rename to Ginu left in the Run key;
#: write and delete remove it so two sessions never start at login.
_LEGACY_VALUE_NAME = "vori"


class _RegKey(Protocol):
    def read(self) -> str | None: ...
    def write(self, command_line: str) -> None: ...
    def delete(self) -> None: ...


def available() -> Availability:
    if sys.platform != "win32":
        return Availability.no(
            f"windows.autostart only runs on Windows (this is {sys.platform})")
    try:
        _real_key()
    except Exception as e:
        return Availability.no(f"the Run key is not reachable: {e!r}")
    return Availability.yes()


def build() -> "WindowsAutostart":
    return WindowsAutostart(_real_key())


def _quote(part: str) -> str:
    if not part or any(c in part for c in ' \t"'):
        return '"' + part.replace('"', '\\"') + '"'
    return part


def _command_line(command: list[str], workdir: str | None) -> str:
    joined = " ".join(_quote(c) for c in command)
    if workdir:
        return f'cmd.exe /c "cd /d {_quote(workdir)} && {joined}"'
    return joined


def _first_token(command_line: str) -> str:
    """The executable path out of a stored Run-key value, quoted or not."""
    s = command_line.strip()
    if s.startswith('"'):
        end = s.find('"', 1)
        return s[1:end] if end != -1 else s[1:]
    return s.split(" ", 1)[0]


class WindowsAutostart:
    id = id

    def __init__(self, key: _RegKey):
        self._key = key

    def enable(self, command: list[str], workdir: str | None = None) -> AutostartStatus:
        self._key.write(_command_line(command, workdir))
        return self.status()

    def disable(self) -> AutostartStatus:
        self._key.delete()
        return self.status()

    def status(self) -> AutostartStatus:
        value = self._key.read()
        if value is None:
            return AutostartStatus(enabled=False, loaded=False)
        exe = _first_token(value)
        # A workdir-wrapped command's first token is always `cmd.exe`,
        # resolved off PATH rather than a path this process can stat — that
        # is a fact about every Windows install, not something to verify.
        broken = "" if exe.lower() == "cmd.exe" or os.path.exists(exe) else (
            f"the recorded interpreter no longer exists at {exe}")
        return AutostartStatus(enabled=True, loaded=True, broken_reason=broken)


def _real_key() -> _RegKey:
    import winreg

    class _Real:
        _hive = winreg.HKEY_CURRENT_USER
        _path = r"Software\Microsoft\Windows\CurrentVersion\Run"

        def read(self) -> str | None:
            try:
                with winreg.OpenKey(self._hive, self._path) as k:
                    value, _ = winreg.QueryValueEx(k, _VALUE_NAME)
                    return value
            except FileNotFoundError:
                return None

        def _evict_legacy(self) -> None:
            try:
                with winreg.OpenKey(self._hive, self._path, 0,
                                     winreg.KEY_SET_VALUE) as k:
                    winreg.DeleteValue(k, _LEGACY_VALUE_NAME)
            except OSError:
                pass

        def write(self, command_line: str) -> None:
            self._evict_legacy()
            with winreg.CreateKeyEx(self._hive, self._path) as k:
                winreg.SetValueEx(k, _VALUE_NAME, 0, winreg.REG_SZ, command_line)

        def delete(self) -> None:
            self._evict_legacy()
            try:
                with winreg.OpenKey(self._hive, self._path, 0,
                                     winreg.KEY_SET_VALUE) as k:
                    winreg.DeleteValue(k, _VALUE_NAME)
            except FileNotFoundError:
                pass  # already gone — disable() is idempotent

    return _Real()
