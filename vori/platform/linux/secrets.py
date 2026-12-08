"""Secrets — Linux, `keyring` backed by the Secret Service (§1.2).

Same shape as `windows/secrets.py`: `keyring` itself is safe to import
anywhere, and what needs faking for a test is the backend, not the import.
A Linux box with no `gnome-keyring` or `KWallet` running answers
`KeychainUnavailable` here exactly the way a locked login keychain does on
macOS — "no secret service running (install gnome-keyring or KWallet)" is
the report's §2.10 wording for that case.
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
    if sys.platform != "linux":
        return Availability.no(
            f"linux.secrets only runs on Linux (this is {sys.platform})")
    try:
        _probe()
    except Exception as e:
        return Availability.no(
            f"no secret service running (install gnome-keyring or KWallet): {e!r}")
    return Availability.yes()


def build() -> "LinuxSecrets":
    return LinuxSecrets(_real_api())


class LinuxSecrets:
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


def _probe():
    import keyring
    from keyring.backends.fail import Keyring as _FailBackend

    backend = keyring.get_keyring()
    if isinstance(backend, _FailBackend):
        raise KeychainUnavailable("keyring found no usable Secret Service backend")
    return backend


def _real_api() -> _KeyringApi:
    import keyring
    from keyring.errors import NoKeyringError

    backend = _probe()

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
