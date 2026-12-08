"""Keyboard-shortcut overrides: the server's half of Settings > Shortcuts.

The action table, the conflict rules and the dispatcher live in the web app
(`vori-web/src/keys`). This module stores what a person changed and refuses
what cannot be a shortcut. It is deliberately dumb about conflicts — those
need the scope tree and the OS tables, which the client owns — but it is not
trusting about identity:

  * An action id that is not in `ACTION_IDS` is refused at the door, and an
    override already on disk for an id that no longer exists is dropped and
    reported, never applied to something else (ADR 0035: an id that fails to
    resolve refuses rather than defaulting wider).
  * A fixed row (quit, Escape-closes-the-open-panel ...) cannot be rebound.
  * A restricted row only takes a chord from its guard list.
  * A chord must parse: modifiers from a closed set, then one physical
    `KeyboardEvent.code`. `None` means "explicitly unbound".

`ACTION_IDS`, `FIXED` and `GUARDS` are a second copy of what
`vori-web/src/keys/registry.ts` declares, on purpose (design D2): the server
must be able to refuse a forged id without trusting the client's list.
`scripts/test_keybindings.py` fails the moment the two copies disagree.

Persistence: `keybindings.json` next to the other small preference files.
Per-platform on purpose — one Mac and one Windows box on the same account each
keep their own muscle memory.
"""

from __future__ import annotations

import json
import re
import threading

from .state import disk as state_disk
from .state import settingspen
from .storage import paths as storage_paths

VERSION = 1
PLATFORMS = ("mac", "win", "linux")

ACTION_IDS = frozenset({
    "app.mute", "app.settings", "app.restart", "app.quit",
    "ide.rename-tab",
    "overlay.close",
    "conversation.send", "conversation.newline", "conversation.clear",
    "terminal.maximise",
    "terminal.newline", "terminal.copy", "terminal.copy-selection",
    "terminal.paste", "terminal.paste-shifted",
    "search.global", "search.panel", "search.next", "search.prev", "search.close",
    "player.play-pause", "player.previous-chapter", "player.next-chapter",
    "player.fullscreen", "player.captions",
})

#: rows that can never be rebound
FIXED = frozenset({
    "app.settings", "app.restart", "app.quit", "overlay.close",
    "conversation.clear", "search.close",
})

_SEND_GUARD = ("Enter", "Shift+Enter", "Mod+Enter", "Alt+Enter")
#: rows rebindable only to one of these chords
GUARDS = {
    "conversation.send": _SEND_GUARD,
    "conversation.newline": _SEND_GUARD,
}

_MODIFIERS = ("Mod", "Ctrl", "Alt", "Shift", "Meta")
_NAMED_CODES = frozenset({
    "Escape", "Enter", "Space", "Tab", "Backspace", "Delete", "Insert",
    "Home", "End", "PageUp", "PageDown",
    "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
    "Comma", "Period", "Slash", "Backslash", "Semicolon", "Quote",
    "BracketLeft", "BracketRight", "Minus", "Equal", "Backquote",
})
_CODE = re.compile(r"^(Key[A-Z]|Digit[0-9]|F([1-9]|1[0-9]|2[0-4]))$")

_lock = threading.Lock()


def normalize_chord(text) -> str | None:
    """Canonical chord (modifiers in a fixed order, then the code) or None.

    Mirrors `vori-web/src/keys/chord.ts`'s `normalizeChord`: `Mod` may not be
    combined with `Ctrl` or `Meta`, a modifier may not repeat, the last part
    must be a known physical key code.
    """
    if not isinstance(text, str) or not text:
        return None
    *mods, code = text.split("+")
    if code not in _NAMED_CODES and not _CODE.match(code):
        return None
    if len(set(mods)) != len(mods) or any(m not in _MODIFIERS for m in mods):
        return None
    if "Mod" in mods and ("Ctrl" in mods or "Meta" in mods):
        return None
    return "+".join([m for m in _MODIFIERS if m in mods] + [code])


def _path() -> str:
    return str(storage_paths.home() / "keybindings.json")


def _clean(raw) -> tuple[dict, list[str]]:
    """Overrides worth keeping from whatever is on disk, and the ids dropped.

    Anything that is not a well-formed override for a known, rebindable id is
    dropped — a hand-edited or older file can never smuggle a binding in.
    """
    overrides: dict[str, dict] = {}
    dropped: list[str] = []
    table = raw.get("overrides") if isinstance(raw, dict) else None
    if not isinstance(table, dict):
        return overrides, dropped
    for aid, by_platform in table.items():
        if aid not in ACTION_IDS or aid in FIXED or not isinstance(by_platform, dict):
            dropped.append(str(aid))
            continue
        kept: dict[str, str | None] = {}
        for platform, chord in by_platform.items():
            if platform not in PLATFORMS:
                continue
            if chord is None:
                kept[platform] = None
                continue
            norm = normalize_chord(chord)
            if norm is not None and (aid not in GUARDS or norm in GUARDS[aid]):
                kept[platform] = norm
        if kept:
            overrides[aid] = kept
        else:
            dropped.append(aid)
    return overrides, sorted(dropped)


def _load() -> tuple[dict, list[str]]:
    try:
        with open(_path(), encoding="utf-8") as fh:
            return _clean(json.load(fh))
    except (OSError, ValueError):
        return {}, []      # first run, or a file we cannot read: defaults


def _save(overrides: dict) -> None:
    state_disk.write_json_atomic(
        _path(), {"version": VERSION, "overrides": overrides}, indent=2, sort_keys=True)


def view() -> dict:
    """The `settings.keybindings` slice value, read from disk."""
    overrides, dropped = _load()
    return {"version": VERSION, "overrides": overrides, "dropped": dropped}


def set_binding(action_id, platform, chord) -> tuple[bool, str]:
    """Bind `action_id` on `platform` to `chord`; `chord=None` unbinds it."""
    if not isinstance(action_id, str) or action_id not in ACTION_IDS:
        return False, "that shortcut does not exist"
    if action_id in FIXED:
        return False, "that shortcut is fixed"
    if platform not in PLATFORMS:
        return False, "platform must be mac, win or linux"
    norm = None
    if chord is not None:
        norm = normalize_chord(chord)
        if norm is None:
            return False, "that is not a valid key combination"
        if action_id in GUARDS and norm not in GUARDS[action_id]:
            return False, "that shortcut can only use: " + ", ".join(GUARDS[action_id])
    with _lock:
        overrides, _dropped = _load()
        overrides.setdefault(action_id, {})[platform] = norm
        _save(overrides)
    settingspen.note_keybindings(view())
    return True, "shortcut removed" if norm is None else "shortcut saved"


def reset_binding(action_id) -> tuple[bool, str]:
    """Drop every override for one action."""
    if not isinstance(action_id, str) or action_id not in ACTION_IDS:
        return False, "that shortcut does not exist"
    with _lock:
        overrides, _dropped = _load()
        overrides.pop(action_id, None)
        _save(overrides)
    settingspen.note_keybindings(view())
    return True, "shortcut reset"


def reset_all() -> tuple[bool, str]:
    with _lock:
        _save({})
    settingspen.note_keybindings(view())
    return True, "all shortcuts reset"


def register(server) -> None:
    """Register the three acts behind the shortcut editor."""

    def set_keybinding(p):
        if "chord" not in p:
            return False, "chord is required (null unbinds)"
        return set_binding(p.get("id"), p.get("platform"), p.get("chord"))

    server.register_act("set_keybinding", set_keybinding)
    server.register_act("reset_keybinding", lambda p: reset_binding(p.get("id")))
    server.register_act("reset_all_keybindings", lambda _p: reset_all())
