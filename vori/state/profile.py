"""The profile: durable facts about the user, filtered at the door.

One store, two views (spec §8.2) — this is the durable slice of memory
rendered as fields. Seeded at first run by asking aloud (state/36), grown
from conversation via an explicit verb, every field visible, editable,
deletable in the browser.

The write-path filter is ruling R10 made mechanical: health, medications,
religion, politics, sexuality, and finances beyond work context do not
land in profile even if stated. Keep intake to what makes vori work
better; the rest accumulates naturally in conversation, not by
interrogation (spec §8.3). Refusals are returned, never silent.

Persistence rides the snapshotter like every slice; on claim, the pen
re-seeds the slice from the last snapshot so profile survives restarts
without its own bespoke file.
"""

from __future__ import annotations

import json
import os
import threading
import time

from ..config import CFG
from . import runtime

_lock = threading.Lock()
_writer = None
_rt = None

# R10's deny-list. Substring match over key and value, lowercased — crude
# on purpose: a false refusal costs a shrug, a false accept costs trust.
_FILTERED = (
    "health", "medical", "medication", "diagnos", "therap", "illness",
    "disease", "religio", "faith", "politic", "vote", "sexual", "gender",
    "orientation", "salary", "income", "net worth", "bank", "debt", "loan",
)

_ALLOWED_LEARNED = {"first run", "conversation", "default", "edited"}


def _filtered(key: str, value: str) -> str | None:
    probe = f"{key} {value}".lower()
    for word in _FILTERED:
        if word in probe:
            return word
    return None


def _pen():
    rt = runtime.get()
    if rt is None:
        return None
    global _writer, _rt
    with _lock:
        if _writer is None or _rt is not rt:
            _writer = rt.claim("profile", by="profile")
            _rt = rt
            _seed(_writer)
        return _writer


def _seed(w) -> None:
    """Load durable fields and the current local usage projection."""
    state_dir = os.path.expanduser(CFG.STATE_DIR)
    try:
        with open(os.path.join(state_dir, "profile.json"), encoding="utf-8") as f:
            fields = json.load(f).get("fields") or []
    except Exception:
        fields = []
    try:
        with open(os.path.join(state_dir, "usage.json"), encoding="utf-8") as f:
            usage = json.load(f)
        if not isinstance(usage, list):
            usage = []
    except Exception:
        usage = []
    # Always replace both values. In particular, a missing usage.json must
    # clear any projection left in an older profile snapshot, never show it
    # as current local history.
    try:
        from .. import clock, profile_ask
        ask = profile_ask.ask_slice(profile_ask.load(), clock.wall())
    except Exception:
        ask = {}
    w.update(lambda d: d.update(fields=fields, usage=usage, ask=ask))


def set_ask(ask: dict) -> None:
    """Mirror the profile-ask register into the slice for Settings. The
    register's file stays the source of truth."""
    w = _pen()
    if w is not None:
        w.update(lambda d: d.update(ask=ask), kind="profile_changed",
                 payload={"key": "ask"})


def fields() -> list[dict]:
    rt = runtime.get()
    if rt is None:
        return []
    _pen()
    return rt.snapshot("profile")[0].get("fields", [])


def known_name() -> str:
    """What to call the user, or "" — `call_me` first, then `name`.

    The one place a name comes from. Nothing else (a folder, an account, a
    login) may stand in: an unnamed user is addressed as "you".
    """
    by_key = {f.get("key"): str(f.get("value", "")).strip()
              for f in fields()}
    return by_key.get("call_me") or by_key.get("name") or ""


def set_field(key: str, value: str,
              learned: str = "conversation") -> tuple[bool, str]:
    key = " ".join((key or "").split()).lower().replace(" ", "_")[:40]
    value = " ".join((value or "").split())[:200]
    if not key or not value:
        return False, "a field needs a key and a value"
    hit = _filtered(key, value)
    if hit is not None:
        return False, (f"not stored — {hit!r} reads as a filtered category "
                       "(the profile keeps what makes Ginu work better; "
                       "sensitive facts stay out by rule)")
    if learned not in _ALLOWED_LEARNED:
        learned = "conversation"
    w = _pen()
    if w is None:
        return False, "the state layer is off"
    entry = {"key": key, "value": value, "learned": learned,
             "updated_at": time.time()}

    def _apply(d):
        d["fields"] = [f for f in d["fields"] if f.get("key") != key]
        d["fields"].append(entry)
    w.update(_apply, kind="profile_changed", payload={"key": key})
    return True, f"{key} = {value}"


def delete_field(key: str) -> tuple[bool, str]:
    key = " ".join((key or "").split()).lower().replace(" ", "_")
    w = _pen()
    if w is None:
        return False, "the state layer is off"
    found = any(f.get("key") == key for f in fields())
    if not found:
        return False, f"no profile field {key!r}"
    w.update(lambda d: d.update(
        fields=[f for f in d["fields"] if f.get("key") != key]),
        kind="profile_changed", payload={"key": key, "deleted": True})
    return True, f"forgot {key}"


def reset_for_tests() -> None:
    global _writer, _rt
    with _lock:
        _writer = None
        _rt = None
