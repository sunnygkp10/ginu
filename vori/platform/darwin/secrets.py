"""The macOS login keychain, reached through `keyring`.

One library and one service name on all three targets — `keyring` is the
portable door, and which backend it found behind that door is the
*implementation's* identity rather than the candidate's. So `id` is
discovered at build time (`keyring.macOS.Keyring`) and the start-up report
prints what the object says about itself, because "secrets work here" and
"secrets are in the login keychain" are different answers to a bug report.

`keyring` is called through its module-level functions, never through a
backend object captured once: `keyring.set_keyring()` is how a caller
swaps the store underneath us — which is what `scripts/test_storage_secrets.py`
does to prove a dead backend surfaces as `KeychainUnavailable` rather than
as a plaintext fallback — and a cached backend would quietly ignore it.

The reference format (`ginu/<integration>/<key-name>`) is vori's
convention, not the OS's, and stays above the seam in
`vori/storage/secrets.py` with the token lint. What is here is the round
trip and the one failure: a missing or locked backend raises
`services.KeychainUnavailable` with a reason a person can act on, and
deleting an absent secret is not an error.
"""
from __future__ import annotations

from ...capability import Availability
from .. import services

id = "keyring"
service = services.SECRETS

#: The keyring *service* every vori secret is stored under; the ref is the
#: username within it. Unchanged from `storage/secrets.py`, and the reason
#: an existing keychain keeps answering after this move.
_SERVICE = "ginu"


def available() -> Availability:
    try:
        import keyring  # noqa: F401
        from keyring.errors import NoKeyringError  # noqa: F401
    except Exception as e:
        return Availability.no(
            f"the keyring package is not importable: {e}",
            hint="it is a declared dependency; a runtime missing it is a "
                 "broken install rather than a machine without a keychain")
    return Availability.yes()


def build() -> "Keychain":
    return Keychain()


def _backend_id(keyring) -> str:
    """`keyring.macOS.Keyring` — the backend that was actually found.

    Read once, at build, and only for the report. Everything that moves a
    value goes through the module-level functions, so a keychain swapped
    after selection is still honoured; only this label goes stale, and a
    stale label on a store nobody swapped in production is a trade worth
    making for not caching the backend itself.
    """
    try:
        found = type(keyring.get_keyring())
    except Exception:
        return "keyring"
    where = (found.__module__ or "").rsplit(".", 1)[-1]
    return f"keyring.{where}.{found.__name__}" if where else f"keyring.{found.__name__}"


class Keychain:
    """`get` / `set` / `delete` over the login keychain."""

    def __init__(self) -> None:
        import keyring
        from keyring.errors import KeyringError

        self._keyring = keyring
        # NoKeyringError is a KeyringError; so are a denied or cancelled
        # access prompt and the OSStatus failures (-60008, -128 ...).
        self._no_keyring = KeyringError
        self.id = _backend_id(keyring)

    def get(self, ref: str) -> str | None:
        try:
            return self._keyring.get_password(_SERVICE, ref)
        except self._no_keyring as e:
            raise services.KeychainUnavailable(str(e)) from e

    def set(self, ref: str, value: str) -> None:
        try:
            self._keyring.set_password(_SERVICE, ref, value)
        except self._no_keyring as e:
            raise services.KeychainUnavailable(str(e)) from e

    def delete(self, ref: str) -> None:
        try:
            self._keyring.delete_password(_SERVICE, ref)
        except self._no_keyring as e:
            raise services.KeychainUnavailable(str(e)) from e
        except Exception:
            pass  # deleting an absent secret is not an error
