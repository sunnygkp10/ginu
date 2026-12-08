"""The avatar fallback the account's own picture does not cover (avatar
brief): a preset, or a photo from this machine.

Priority order lives in vori-web, not here — `account.py`'s `picture` wins
when a provider gave one and the image actually loads; this module only
answers what to show otherwise. Nothing here ever reaches the network:
`vori-server` never sees a preset id or a photo, and the photo itself never
leaves this Mac (the brief's "no avatar upload, ever," and CLAUDE.md's
entity-identity rule, from two angles).

The custom photo and the small file recording which preset or photo is
chosen live under `~/.vori/avatar`, never the vault: the vault is a git
repo that syncs, and a photo dropped there would be committed and pushed
the moment vori next touches it — the opposite of the one sentence the
picker promises the person who chooses it.
"""

from __future__ import annotations

import base64
import json
import threading

from pydantic import BaseModel

from .state import runtime
from .state.disk import write_json_atomic
from .state.registry import HandlerError, Registry
from .storage import paths

#: The five animal presets shipped with vori.
#: `vori-web/src/avatar/presets.ts` is the other half of this list — an id
#: unknown to either side is refused rather than rendered as something it
#: is not, so the two must be kept the same by hand.
PRESET_IDS = ("bear", "cat", "dog", "fox", "panda")
DEFAULT_PRESET_ID = PRESET_IDS[0]

#: Decoded bytes. The client downscales to a couple of hundred pixels a side
#: before it ever sends one (the brief's own rule); this is a guard against
#: a payload that skipped that step, not the sizing policy itself.
MAX_PHOTO_BYTES = 512 * 1024

_lock = threading.Lock()
_writer = None
_rt = None


def _prefs_path():
    return paths.avatar_dir() / "prefs.json"


def _load_prefs() -> dict:
    try:
        with open(_prefs_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_prefs(data: dict) -> None:
    paths.avatar_dir().mkdir(parents=True, exist_ok=True)
    write_json_atomic(str(_prefs_path()), data, mode=0o600)


def _photo_data_url() -> str | None:
    """The saved photo, as the `data:` URL the brief's CSP already allows
    inline (`img-src 'self' data:'`) — there is no route that serves bytes
    back out of `~/.vori`, and a photo this small does not need one."""
    try:
        raw = paths.avatar_photo().read_bytes()
    except OSError:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


def _view() -> dict:
    prefs = _load_prefs()
    choice = prefs.get("choice")
    preset_id = prefs.get("preset_id")
    photo = _photo_data_url() if choice == "custom" else None
    if choice == "custom" and photo is None:
        # The file went missing under us (a manual delete, a purge). Do not
        # claim a photo that is not there.
        choice = "preset" if preset_id in PRESET_IDS else None
    return {"choice": choice if choice in ("preset", "custom") else None,
            "preset_id": preset_id if preset_id in PRESET_IDS else None,
            "photo": photo}


def _pen():
    rt = runtime.get()
    if rt is None:
        return None
    global _writer, _rt
    with _lock:
        if _writer is None or _rt is not rt:
            _writer = rt.claim("avatar", by="avatar")
            _rt = rt
        return _writer


def note() -> None:
    """Pushes `choice`/`preset_id` only — never the photo. The slice's job
    is telling an open screen the choice moved so it re-runs the
    `avatar.status` query; the bytes travel on that query alone (see
    `AvatarSlice`'s docstring, `vori/state/schema.py`)."""
    w = _pen()
    if w is None:
        return
    view = _view()
    w.update(lambda d: d.update(choice=view["choice"], preset_id=view["preset_id"]),
             kind="avatar_changed", payload={"choice": view["choice"]})


def reset_for_tests() -> None:
    global _writer, _rt
    with _lock:
        _writer = None
        _rt = None


def _decode_data_url(data_url: str) -> bytes | None:
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        return None
    try:
        _header, b64 = data_url.split(",", 1)
        return base64.b64decode(b64, validate=True)
    except (ValueError, TypeError):
        return None


class SetPresetParams(BaseModel):
    preset_id: str


class SetCustomParams(BaseModel):
    """`data_url` is a `data:image/...;base64,...` string, already
    downscaled to a small square client-side before it ever reaches here;
    this module re-checks the size rather than trusting the browser, and
    never resizes it further."""
    data_url: str


class AvatarActs:
    """The one query and three commands the picker uses. Pure local file
    I/O, so unlike `account.py` there is no flow, no poll and no network
    fake to hold — `scripts/test_avatar.py` drives these directly against a
    scratch `~/.vori`."""

    def status(self, _params: dict | None = None) -> dict:
        return _view()

    def set_preset(self, params: SetPresetParams) -> dict:
        if params.preset_id not in PRESET_IDS:
            raise HandlerError("invalid",
                               f"Ginu has no {params.preset_id!r} preset.")
        _save_prefs({"choice": "preset", "preset_id": params.preset_id})
        note()
        return _view()

    def set_custom(self, params: SetCustomParams) -> dict:
        raw = _decode_data_url(params.data_url)
        if raw is None:
            raise HandlerError("invalid", "That did not look like an image.")
        if len(raw) > MAX_PHOTO_BYTES:
            raise HandlerError("invalid", "That photo is too large.")
        paths.avatar_dir().mkdir(parents=True, exist_ok=True)
        paths.avatar_photo().write_bytes(raw)
        # The preset choice, if any, survives underneath: switching back off
        # a custom photo later should not have forgotten it.
        preset_id = _load_prefs().get("preset_id")
        _save_prefs({"choice": "custom",
                     "preset_id": preset_id if preset_id in PRESET_IDS else None})
        note()
        return _view()

    def clear_custom(self, _params: dict | None = None) -> dict:
        try:
            paths.avatar_photo().unlink()
        except OSError:
            pass
        preset_id = _load_prefs().get("preset_id")
        preset_id = preset_id if preset_id in PRESET_IDS else None
        _save_prefs({"choice": "preset" if preset_id else None,
                     "preset_id": preset_id})
        note()
        return _view()


def register(registry: Registry, acts: AvatarActs | None = None) -> AvatarActs:
    acts = acts if acts is not None else AvatarActs()
    registry.query("avatar.status")(acts.status)
    registry.command("avatar.set_preset", params=SetPresetParams)(acts.set_preset)
    registry.command("avatar.set_custom", params=SetCustomParams)(acts.set_custom)
    registry.command("avatar.clear_custom")(acts.clear_custom)
    # The slice is the file's value from the first paint, matching account.py.
    note()
    return acts
