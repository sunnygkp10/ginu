#!/usr/bin/env python3
"""The inline face, the startup mark, and the mute escape hatch.
Three things landed together and share one test file because
they share one failure mode: a state you can't tell apart from another state
by looking. The face replaces a dot that could not tell "thinking" from
"hung"; muted has to be visually unmistakable from a silent-but-listening
meter, or the indicator that exists to prevent one kind of silent failure
would just be inventing a new one.

Run:  .venv/bin/python scripts/test_face.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# `VoiceSession.__init__` reads real machine state under `paths.home()`
# (`~/.vori` unless overridden) — scratch it before any vori import can
# resolve a path off of it, same as every other script that builds one.
os.environ["VORI_HOME"] = os.path.join(
    tempfile.mkdtemp(prefix="vori-face-"), "home")

from prompt_toolkit.keys import Keys

from vori import ui
from vori.config import CFG
from vori.session import VoiceSession

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, got, want) -> None:
    ok = got == want
    _results.append(ok)
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok:
        print(f"        got  {got!r}\n        want {want!r}")


print("\n  face / mark / mute\n")

# -- state → face mapping ----------------------------------------------------
# Each activity `session._status()` can report gets one eye and one colour.
# `hearing` and `tool` deliberately alias `listening`/`thinking` rather than
# getting shapes of their own — the mouth (for hearing) and the status bar's
# own detail text (for tool) already carry that finer distinction.
CASES = {
    "listening": ("◉", "state.listening"),
    "hearing": ("◉", "state.listening"),
    "thinking": ("◕", "state.thinking"),
    "tool": ("◕", "state.thinking"),
    "speaking": ("◒", "state.speaking"),
    "muted": ("✕", "state.muted"),
    "idle": ("◉", "system"),
}
i = ui.Interface(on_line=lambda t: None)
for activity, (eye, cls) in CASES.items():
    i.status = lambda a=activity: {"activity": a, "level": 0.0}
    i._face_tick = 0                     # first call after reset never blinks
    frag_cls, frag_text = i._face_fragments()[0]
    check(f"{activity} gets its own eye", eye in frag_text, True)
    check(f"{activity} gets its own colour", frag_cls, f"class:{cls}")

# An activity the table doesn't name (defensive — session._status() only
# emits known values, but the face must not crash on a stranger) falls back
# to `idle` rather than guessing.
i.status = lambda: {"activity": "something-new"}
i._face_tick = 0
check("an unknown activity falls back to idle, not a crash",
      i._face_fragments()[0][0], "class:system")

# -- the mouth is the meter ---------------------------------------------------
# Silence renders as the flat mouth — not a blank, which would be
# indistinguishable from an indicator that had simply stopped updating.
check("silence maps to the flat mouth", i._mouth_glyph(0.0), i._MOUTH_RAMP[0])
check("a loud level maps to the open mouth",
      i._mouth_glyph(10.0), i._MOUTH_RAMP[-1])

levels = [0.0, 0.005, 0.02, 0.05, 0.08, 0.12, 0.3, 1.0]
steps = [i._MOUTH_RAMP.index(i._mouth_glyph(lv)) for lv in levels]
check("the ramp never runs backwards as level rises", steps, sorted(steps))
check("...and it actually uses more than one step across that range",
      len(set(steps)) > 1, True)

# The mouth only reflects real amplitude for listening/speaking — thinking,
# tool and muted have nothing to measure (or, for muted, are deliberately
# not measuring), so a nonzero level handed to `_status` for those must not
# leak into the face at all.
for activity in ("thinking", "tool", "muted", "idle"):
    i.status = lambda a=activity: {"activity": a, "level": 0.9}
    i._face_tick = 0
    check(f"{activity} ignores a level even if one is given",
          i._face_fragments()[0][1][1], i._MOUTH_RAMP[0])

# -- muted vs. a silent room: the ambiguity this exists to remove ------------
i.status = lambda: {"activity": "listening", "level": 0.0}
i._face_tick = 0
silent_room = i._face_fragments()[0]
i.status = lambda: {"activity": "muted"}
i._face_tick = 0
muted = i._face_fragments()[0]

check("a silent room still shows the open, listening eye", "◉" in silent_room[1], True)
check("muted shows the shut-eye glyph instead", "✕" in muted[1], True)
check("muted is a different colour class than listening",
      muted[0] != silent_room[0], True)
check("...specifically its own, unmistakable one", muted[0], "class:state.muted")
check("the flat mic meter and the muted face are not the same string",
      silent_room[1] != muted[1], True)

# -- blink: proof of life, and only where there's life to prove -------------
i.status = lambda: {"activity": "listening", "level": 0.0}
i._face_tick = 0
seen = {i._face_fragments()[0][1] for _ in range(i._BLINK_PERIOD + 2)}
check("listening blinks — both the open and the shut eye appear over time",
      any("◉" in f for f in seen) and any(i._BLINK_EYE in f for f in seen), True)

for still in ("muted", "idle"):
    i.status = lambda a=still: {"activity": a}
    i._face_tick = 0
    seen = {i._face_fragments()[0][1] for _ in range(i._BLINK_PERIOD + 2)}
    check(f"{still} never blinks — it's meant to read as deliberately held",
          any(i._BLINK_EYE in f for f in seen), False)

# -- constant width: the whole reason this can sit beside a caret -----------
i.status = None
widths = set()
for activity in ("listening", "hearing", "thinking", "tool", "speaking", "muted", "idle"):
    for level in (0.0, 0.01, 0.02, 0.05, 0.12, 0.5, 1.0):
        i.status = lambda a=activity, lv=level: {"activity": a, "level": lv}
        for _ in range(i._BLINK_PERIOD + 2):     # covers a full blink cycle too
            widths.add(len(i._face_fragments()[0][1]))
check("the face is exactly one width across every state, level and blink phase",
      widths, {len("XXX ")})

# -- non-TTY / dumb terminal: degrade to a plain label -----------------------
_term = os.environ.get("TERM")
os.environ["TERM"] = "dumb"
try:
    j = ui.Interface(on_line=lambda t: None)
    j.status = lambda: {"activity": "listening"}
    dumb_face = j._face_fragments()
    j.status = lambda: {"activity": "muted"}
    dumb_muted = j._face_fragments()
finally:
    os.environ["TERM"] = _term if _term is not None else "xterm"
check("a dumb terminal gets a plain word, not glyphs",
      dumb_face, [("class:system", "[listening] ")])
check("...and muted still says so in words",
      dumb_muted, [("class:system", "[muted] ")])
check("no block or bracket glyphs leak into the dumb fallback",
      any(c in dumb_face[0][1] for c in "⟨⟩◉◕◒✕‿◡○◯─"), False)

# -- the startup mark: same alphabet, seven columns, checked not eyeballed --
rows = ui._mark_rows()
check("the mark is five rows", len(rows), 5)
widths = {len("".join(t for _, t in row)) for row in rows}
check("every row — frame, face, plinth, wordmark — shares the 7-column width",
      widths, {7})
face_row = "".join(t for _, t in rows[1])
check("the mark's resting eyes match the inline indicator's",
      face_row.count(ui.Interface._EYE["listening"]), 2)

check("the ASCII fallback mark is pure ASCII, for fonts the real one can't trust",
      all(ord(c) < 128 for line in ui.MARK_ASCII for c in line), True)
check("...and is exactly three rows, like the design calls for",
      len(ui.MARK_ASCII), 3)

# -- mute is a one-way door: the escape has to be louder than the entrance --
i = ui.Interface(on_line=lambda t: None)
i.status = lambda: {"activity": "listening"}
open_hint = "".join(t for _, t in i._hints(200))
check("unmuted, the hint bar advertises /mute", "/mute" in open_hint, True)
check("...not /unmute — there's nothing to escape yet",
      "/unmute" in open_hint, False)

i.status = lambda: {"activity": "muted"}
muted_hint = "".join(t for _, t in i._hints(200))
check("muted, the hint bar advertises /unmute instead",
      "/unmute" in muted_hint, True)
check("...and drops the now-stale '/mute — mic off' wording",
      "mic off" in muted_hint, False)
check("...and the F4 label flips to say what it does now",
      "unmute" in muted_hint, True)

narrow_muted = "".join(t for _, t in i._hints(24))
check("the mute escape survives a narrow terminal, same guarantee as EXIT",
      "/unmute" in narrow_muted, True)
check("...and EXIT itself is still there too", ui.EXIT[0] in narrow_muted, True)

i.status = lambda: {"activity": "listening"}
narrow_open = "".join(t for _, t in i._hints(24))
check("unmuted, /mute is an ordinary droppable entry, not pinned",
      "/mute" in narrow_open, False)

# -- the session wiring: /unmute forces off, F4 toggles either way ----------
# `_register_commands` only needs `self.ui` and `CFG` — none of the audio or
# CLI-bridge setup that `start()` would otherwise pay for — so it's called
# directly rather than standing up a full session.
#
# Mute is the speaker's switch and mode is a read of it (modeone), so
# preconditions here move the speaker via `s.ui.set_mode` — there is no
# second flag left to poke, and `s.mode` cannot be assigned at all.
s = VoiceSession(no_ears=True)
s._register_commands()
before_mode = s.mode
try:
    s.ui.set_mode(ui.VOICE, announce=False)
    s._set_mute("on")
    s.ui.commands["unmute"]("")
    check("/unmute forces voice mode from muted", s.mode, ui.VOICE)
    check("...which is the speaker back on", s.mouth.muted, False)

    s.ui.commands["unmute"]("")
    check("/unmute is a no-op (stays open), not a toggle, from already-open",
          s.mode, ui.VOICE)

    toggle = s.ui.key_actions["f4"]
    toggle()
    check("F4 toggles to text mode from voice", s.mode, ui.TEXT)
    check("...speaker off with it", s.mouth.muted, True)
    toggle()
    check("...and back again — a real round trip", s.mode, ui.VOICE)
    check("...speaker back on", s.mouth.muted, False)

    # Nothing about being muted should be able to swallow the key that gets
    # you out of it — the dispatch itself has no mode check at all, only the
    # flip.
    s.ui.set_mode(ui.TEXT, announce=False)
    toggle()
    check("F4 still works while muted", s.mode, ui.VOICE)

    check("/mute on/off keep working alongside /unmute", True,
          "mute" in s.ui.commands and "unmute" in s.ui.commands)
finally:
    s.ui.set_mode(before_mode, announce=False)

# -- the ctrl chords: real key dispatch, not just the action-dict lookup ----
# Every test above calls `key_actions["f4"]()` directly — which proves the
# dict entry does the right thing, but nothing about whether a keypress ever
# reaches it. "F4 still works while muted" has passed on every run on this
# machine, including the ones where a bare F4 press never once reached the
# terminal, because it never asked prompt_toolkit to dispatch anything — it
# tests the binding in isolation. `ctrl-P`/`ctrl-O`/`ctrl-G` exist precisely
# because the bare F-key row is intercepted by macOS before it reaches the
# terminal at all (fn+F2/F3/F4 still work; nothing should depend on the user
# turning on "Use F1, F2, etc. as standard function keys"). So these go
# through `_bindings()` itself: build the real `KeyBindings`, ask it which
# binding wins for the chord, and invoke that handler the way `KeyProcessor`
# would. prompt_toolkit dispatches `matches[-1]` — the *last*-registered
# match, so a later binding can override an earlier one for the same key
# (the same mechanism `ctrl-T` already relies on to beat transpose-chars) —
# so this asks for `matches[-1]` too, not `matches[0]`, which would silently
# pass by matching the `<any>` catch-all instead of the chord's own handler.
kb = s.ui._bindings()

def _dispatch(key) -> None:
    matches = kb.get_bindings_for_keys((key,))
    check(f"a binding exists for {key.value}", len(matches) > 0, True)
    matches[-1].handler(None)   # None: none of these handlers touch `event`

before_perm, before_model, before_mode = (
    CFG.PERMISSION_MODE, CFG.MODEL, s.mode)
try:
    # The switch persists the mode: never let a test write the real file.
    import tempfile as _tf
    _saved_mode_path = CFG.PERMISSION_MODE_PATH
    CFG.PERMISSION_MODE_PATH = os.path.join(_tf.mkdtemp(), "permission-mode.json")
    CFG.PERMISSION_MODE = "edit"
    _dispatch(Keys.ControlP)
    check("ctrl-P reaches the real f2 action (permission mode), not just the dict",
          CFG.PERMISSION_MODE, "full_auto")
    CFG.PERMISSION_MODE_PATH = _saved_mode_path

    # Cycles from the *resolved* model (CFG.MODEL empty means "whatever the
    # adapter would pick"), not from a fixed first entry — so this only
    # checks that the dispatch reached `next_model()` at all, the same thing
    # `/model` already trusts `_next` to get right.
    CFG.MODEL = ""
    _dispatch(Keys.ControlO)
    check("ctrl-O reaches the real f3 action (model cycle), not just the dict",
          CFG.MODEL in s.MODEL_CYCLE, True)

    s.ui.set_mode(ui.VOICE, announce=False)
    _dispatch(Keys.ControlG)
    check("ctrl-G reaches the real f4 action (mute) from open",
          s.mode, ui.TEXT)
    check("...speaker off with it", s.mouth.muted, True)
    _dispatch(Keys.ControlG)
    check("...and back again — a real round trip through key dispatch",
          s.mode, ui.VOICE)

    # The same guarantee "F4 still works while muted" makes for the dict
    # entry, made for the chord that actually reaches the terminal.
    s.ui.set_mode(ui.TEXT, announce=False)
    _dispatch(Keys.ControlG)
    check("ctrl-G still works while muted, through real key dispatch",
          s.mode, ui.VOICE)
finally:
    CFG.PERMISSION_MODE, CFG.MODEL = before_perm, before_model
    s.ui.set_mode(before_mode, announce=False)

print()
ok = sum(_results)
print(f"  {ok}/{len(_results)} passed\n")
sys.exit(0 if ok == len(_results) else 1)
