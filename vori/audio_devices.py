"""Settings › Voice › Audio devices — the device list, read off the caches
that already exist.

There is no second store here. What vori has "seen" is the set of device
pairs `coupling.json` holds a verdict for, plus the pair in use right now;
what each row says about it is that entry; "Check again" is `/remeasure`
(`session._remeasure_device`), and "Forget" is `coupling.forget_pair`. The
unit is the **pair** (output → input), not a single device, because that is
what the echo check is a fact about — the same speaker is coupled to the
built-in mic and uncoupled to a headset mic on someone's head
(`coupling.device_key`). Keys are ids, never names (ADR 0035); a name is
only ever shown.

Row states:

- `checked`    a stored measurement of this pair (`coupled` says what it found)
- `unchecked`  nothing stored, or what was stored cannot be trusted
               (`coupling.entry_is_measurement`) — it will be measured on use
- `earphones`  the OS says the output is worn in or on the ear: no echo
               path, nothing to check, nothing to cancel
- `speakers`   the OS says the output radiates into the room: an echo path
               exists, so the canceller always runs and a measurement cannot
               improve on that (`coupling.answer_without_measuring`)

The last two are only knowable for the pair in use — the OS is asked about
the current default output and about nothing else.
"""

from __future__ import annotations

import threading

from . import coupling, devices
from .config import CFG

_SEP = " → "

_lock = threading.Lock()
_checking: str | None = None
_errors: dict[str, str] = {}


def _split(key: str) -> tuple[str, str] | None:
    out, sep, inp = key.partition(_SEP)
    return (out, inp) if sep and out and inp else None


def _plain_pair(key: str) -> str:
    """`key` without a older `"<audio id>|"` prefix."""
    head, bar, rest = key.partition("|")
    if (bar and head not in coupling._NOT_AN_IMPLEMENTATION
            and _SEP in rest and "|" not in rest):
        return rest
    return key


def _stored(cache: dict) -> dict[str, dict]:
    """Trustworthy entries by plain pair. A plain key wins over a legacy one
    for the same pair, the way `coupling.cached()` reads them."""
    found: dict[str, dict] = {}
    for key in sorted(cache, key=lambda k: (k != _plain_pair(k), k)):
        entry = cache[key]
        pair = _plain_pair(key)
        if (pair in found or _split(pair) is None
                or not coupling.pair_is_resolved(pair)
                or not isinstance(entry, dict)
                or not isinstance(entry.get("coupled"), bool)
                or not coupling.entry_is_measurement(entry)):
            continue
        found[pair] = entry
    return found


def checking() -> str | None:
    with _lock:
        return _checking


def begin_check(key: str) -> bool:
    """Claim the single check slot for `key`; False if one is running."""
    global _checking
    with _lock:
        if _checking is not None:
            return False
        _checking = key
        _errors.pop(key, None)
        return True


def end_check(key: str, error: str | None) -> None:
    global _checking
    with _lock:
        if _checking == key:
            _checking = None
        if error:
            _errors[key] = error
        else:
            _errors.pop(key, None)


def reset_for_tests() -> None:
    global _checking
    with _lock:
        _checking = None
        _errors.clear()


def rows(pair: "devices.DevicePair | None" = None,
         blocked: str | None = None) -> dict:
    """The slice body: `{"enabled": bool, "rows": [...]}`.

    `pair` is the device pair in use (read from `devices.in_use()` when not
    given). `blocked` is why the pair in use cannot be measured right now
    (text mode, a phone holding the audio path, speaker mode off), or None.
    Never raises — a table that cannot be built is an empty one, not a
    crashed Settings page.
    """
    if not CFG.COUPLING_PROBE:
        return {"enabled": False, "rows": []}
    try:
        if pair is None:
            pair = devices.in_use().pair
        stored = _stored(coupling._load_cache())
    except Exception:                           # noqa: BLE001
        return {"enabled": True, "rows": []}

    names: dict[str, str] = {}
    for ref in (pair.output, pair.input):
        if ref is not None and ref.name:
            names[ref.id] = ref.name

    current = None
    if pair.output is not None and pair.input is not None:
        current = f"{pair.output.id}{_SEP}{pair.input.id}"
        if not coupling.pair_is_resolved(current):
            current = None

    with _lock:
        busy, errors = _checking, dict(_errors)

    keys = list(stored)
    if current is not None and current not in stored:
        keys.append(current)
    keys.sort(key=lambda k: (k != current, k))

    out = []
    for key in keys:
        o_id, i_id = _split(key)
        entry = stored.get(key)
        is_current = key == current
        state, coupled, detail = "unchecked", None, ""
        if entry is not None:
            state, coupled = "checked", entry["coupled"]
            detail = str(entry.get("detail") or "")
        if is_current and pair.output is not None:
            if pair.output.loudspeaker is False:
                state, coupled = "earphones", False
            elif pair.output.loudspeaker is True:
                state, coupled = "speakers", True
        if not is_current:
            why_not = "switch to this device to check it"
        elif state in ("earphones", "speakers"):
            why_not = "no check needed"
        else:
            why_not = blocked or ""
        out.append({
            "key": key,
            "output": {"id": o_id, "name": names.get(o_id, o_id)},
            "input": {"id": i_id, "name": names.get(i_id, i_id)},
            "state": state,
            "coupled": coupled,
            "detail": detail,
            "current": is_current,
            "checking": busy == key,
            "error": errors.get(key, ""),
            "can_check": not why_not and busy is None,
            "why_not": why_not,
            # Forget is a cache edit, not an audio operation: allowed
            # whenever there is something stored and nothing is measuring.
            "can_forget": entry is not None and busy is None,
        })
    return {"enabled": True, "rows": out}
