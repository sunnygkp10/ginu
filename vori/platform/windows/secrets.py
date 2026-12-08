"""Secrets — Windows, `keyring` backed by the Windows Credential Vault (§1.2).

`keyring` is a declared dependency and importable on every target
(the backend it picks is resolved lazily, inside the library, the first
time it is actually asked to do something) — so unlike `winreg` or
`msvcrt` this module's real backend is safe to import at module scope.
What still needs injecting for a test is *which* backend answers, since
the unit tests must never touch a real credential store.

`id` on the built object is the backend `keyring.get_keyring()` actually
found — `keyring.Windows.WinVaultKeyring` — because "secrets work here"
and "secrets are in the login vault" are different answers to a bug
report (§2.10).
"""
from __future__ import annotations

import sys
from typing import Protocol

from ...capability import Availability
from .. import services as S
from ..services import KeychainUnavailable

id = "keyring"
service = S.SECRETS

#: The keyring *service* every vori secret is stored under; the ref is the
#: username within it. The same "ginu" as `darwin/secrets.py` -- the service
#: id above names the seam role ("secrets"), which is not a keyring service
#: name, and the two are not the same string.
_SERVICE = "ginu"

#: What Windows and Linux stored secrets under before they matched the Mac.
#: Read only to migrate; nothing writes here.
_LEGACY_SERVICE = "secrets"


class _KeyringApi(Protocol):
    def backend_id(self) -> str: ...
    def get(self, service: str, ref: str) -> str | None: ...
    def set(self, service: str, ref: str, value: str) -> None: ...
    def delete(self, service: str, ref: str) -> None: ...


def available() -> Availability:
    if sys.platform != "win32":
        return Availability.no(
            f"windows.secrets only runs on Windows (this is {sys.platform})")
    try:
        _real_api()
    except Exception as e:
        return Availability.no(f"no usable credential store: {e!r}")
    return Availability.yes()


def build() -> "WindowsSecrets":
    return WindowsSecrets(_real_api())


class WindowsSecrets:
    def __init__(self, api: _KeyringApi):
        self._api = api
        self.id = api.backend_id()

    def get(self, ref: str) -> str | None:
        try:
            value = self._api.get(_SERVICE, ref)
            if value is not None:
                return value
            value = self._api.get(_LEGACY_SERVICE, ref)
        except Exception as e:
            raise KeychainUnavailable(str(e))
        if value is not None:
            # Move it under the current service. Best effort, and the legacy
            # entry goes only after the copy is written, so a failure here
            # never loses the value -- it is returned either way.
            try:
                self._api.set(_SERVICE, ref, value)
                self._api.delete(_LEGACY_SERVICE, ref)
            except Exception:
                pass
        return value

    def set(self, ref: str, value: str) -> None:
        try:
            self._api.set(_SERVICE, ref, value)
        except Exception as e:
            raise KeychainUnavailable(str(e))

    def delete(self, ref: str) -> None:
        for service in (_SERVICE, _LEGACY_SERVICE):
            try:
                self._api.delete(service, ref)
            except Exception:
                pass  # deleting an absent secret is not an error


def _real_api() -> _KeyringApi:
    import keyring
    from keyring.errors import NoKeyringError

    backend = keyring.get_keyring()

    class _Real:
        def backend_id(self) -> str:
            return f"{type(backend).__module__}.{type(backend).__name__}"

        def get(self, service: str, ref: str) -> str | None:
            try:
                return keyring.get_password(service, ref)
            except NoKeyringError as e:
                raise KeychainUnavailable(str(e))

        def set(self, service: str, ref: str, value: str) -> None:
            try:
                keyring.set_password(service, ref, value)
            except NoKeyringError as e:
                raise KeychainUnavailable(str(e))

        def delete(self, service: str, ref: str) -> None:
            try:
                keyring.delete_password(service, ref)
            except NoKeyringError as e:
                raise KeychainUnavailable(str(e))

    return _Real()
