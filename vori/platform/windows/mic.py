"""Microphone permission — Windows, the ConsentStore (§1.2, §2.11.6).

`HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\
CapabilityAccessManager\\ConsentStore\\microphone\\NonPackaged\\<app key>`,
where `<app key>` is the executable's path with `:` and `\\` turned into
`#` — the scheme Windows itself uses to name a non-packaged (Win32) app in
that store. The value is `Allow` or `Deny`; no key at all means Windows
has never been asked, which is `undetermined`, not a fact this module
invents.

Reading this must never prompt (`MicPermission`'s docstring) — a registry
read cannot prompt by construction, which is one of the reasons the
ConsentStore is the right surface to read here.
"""
from __future__ import annotations

import sys
from typing import Protocol

from ...capability import Availability
from .. import services as S
from ..services import MIC_DENIED, MIC_GRANTED, MIC_UNDETERMINED, MicState

id = "consent_store"
service = S.MIC_PERMISSION

_SETTINGS_HINT = (
    "Open Settings › Privacy & security › Microphone and allow Ginu "
    "to access the microphone.")


class _ConsentApi(Protocol):
    def read(self, app_key: str) -> str | None: ...


def available() -> Availability:
    if sys.platform != "win32":
        return Availability.no(
            f"windows.mic only runs on Windows (this is {sys.platform})")
    try:
        _real_api()
    except Exception as e:
        return Availability.no(f"the ConsentStore is not reachable: {e!r}")
    return Availability.yes()


def build() -> "WindowsMicPermission":
    return WindowsMicPermission(_real_api(), sys.executable)


def _app_key(exe_path: str) -> str:
    # The drive colon is dropped rather than turned into its own `#`: real
    # ConsentStore keys read `C#Users#name#app.exe`, one separator per path
    # component, not `C##Users#...`. Unverified against real hardware
    # (Phase 5/7); if it turns out wrong the fix is this one function.
    return exe_path.replace(":", "").replace("\\", "#")


class WindowsMicPermission:
    id = id
    settings_hint = _SETTINGS_HINT

    def __init__(self, api: _ConsentApi, exe_path: str):
        self._api = api
        self._exe_path = exe_path

    def state(self) -> MicState:
        value = self._api.read(_app_key(self._exe_path))
        if value == "Allow":
            return MicState(MIC_GRANTED, detail="ConsentStore: Allow")
        if value == "Deny":
            return MicState(MIC_DENIED, hint=self.settings_hint,
                             detail="ConsentStore: Deny")
        return MicState(MIC_UNDETERMINED, detail="no ConsentStore entry for this app")


def _real_api() -> _ConsentApi:
    import winreg

    class _Real:
        _hive = winreg.HKEY_CURRENT_USER
        _base = (r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager"
                 r"\ConsentStore\microphone\NonPackaged")

        def read(self, app_key: str) -> str | None:
            try:
                with winreg.OpenKey(self._hive, f"{self._base}\\{app_key}") as k:
                    value, _ = winreg.QueryValueEx(k, "Value")
                    return value
            except FileNotFoundError:
                return None

    return _Real()
