#!/usr/bin/env python3
"""Does the screen manager decide everything by rule, and shed on any doubt?

`vori/screen.py` is the deterministic half of split mode (UI spec §4): all
of it testable with fake buffers and no Textual, no model, no terminal —
which is itself one of the spec's claims (§2) and this file is the proof.

What's covered: the session-wide refusals (flag, walking, unknown label),
the PLACEMENT MATRIX — each surface deciding for itself, and one accurate
spoken sentence per outcome — the two-panel ceiling with eviction as an
OFFER, engagement-not-liveness as the eviction criterion with blocked
workers pinned, hide-all preserving state, close taking a panel down from
whichever surface has it, auto-close by idleness, the cursor-stable
bounded LineBuffer under trimming, and the status line's honest glyphs.

    .venv/bin/python scripts/test_screen.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402
from vori import clock  # noqa: E402
from vori import screen as S  # noqa: E402

FAILS: list[str] = []
RAN: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    RAN.append(label)
    if not ok:
        FAILS.append(label)


class FakeUI:
    def __init__(self, cols=200, splittable=True, decline_split=False):
        self.cols, self.splittable = cols, splittable
        self.tap = S.LineBuffer(100)
        self.split_requests = 0
        self.decline_split = decline_split

    def can_split(self):
        return self.splittable

    def width(self):
        return self.cols

    def request_split(self, runner):
        self.split_requests += 1
        return not self.decline_split

    def event(self, *a, **k):
        pass


def manager(statuses: dict, cols=200, splittable=True, decline_split=False,
            browser=False):
    m = S.ScreenManager()
    m.ui = FakeUI(cols, splittable, decline_split)
    m.worker_status = lambda label: statuses.get(label)
    m.worker_lookup = lambda label: None
    m.speak = lambda text: None
    m.browser_attached = lambda: browser
    return m


def watched(statuses: dict, **kw):
    """A manager plus the list of labels it has projected to the browser."""
    m = manager(statuses, **kw)
    published: list = []
    m.publish_scratchpad = lambda label: published.append(label)
    return m, published


def main() -> int:
    CFG.UI_PANELS = True

    print("\n\033[1mthe refusal order — every no is a spoken sentence\033[0m\n")
    st = {"auth": "running", "tests": "running", "migr": "running"}
    CFG.UI_PANELS = False
    ok, why = manager(st).request_panel("auth")
    check(not ok and "off" in why, "flag off refuses, and says how to turn on")
    CFG.UI_PANELS = True
    ok, why = manager(st, splittable=False).request_panel("auth")
    check(not ok and "terminal" in why, "headless refuses")
    ok, why = manager(st, cols=90).request_panel("auth")
    check(not ok and "widen" in why,
          "narrow window refuses as screen management, not error")
    ok, why = manager(st).request_panel("nope")
    check(not ok and "nope" in why, "unknown label refuses by name")

    # ---------------------------------------------------------------------
    # Placement is the renderer's decision. The caller says "show auth"; the
    # terminal answers on columns and tty, the browser answers on whether
    # anyone has the page open, and neither can veto the other. Sixteen
    # checks for the four quadrants and, inside each, the reason.
    # ---------------------------------------------------------------------
    print("\n\033[1mplacement: each surface decides for itself\033[0m\n")

    # 1. BOTH. Nothing to report — the user can see it on both screens.
    m, pub = watched(st, browser=True)
    ok, why = m.request_panel("auth")
    check(ok and why == "" and pub == ["auth"] and "auth" in m.panels,
          "wide terminal + attached browser: both take it, and it says nothing")

    # 2. BROWSER ONLY, terminal too narrow. THE BUG: a fullscreen browser at
    # 60/40 does not care that the tty is nine columns short, and the old
    # gate order refused the browser on the terminal's behalf.
    m, pub = watched(st, cols=90, browser=True)
    ok, why = m.request_panel("auth")
    check(ok and pub == ["auth"], "narrow terminal no longer suppresses the "
                                  "browser — the reported bug")
    check("browser" in why and "narrow" in why,
          f"...and the line names both halves: {why!r}")
    check("auth" not in m.panels,
          "...while the terminal panel is genuinely not opened")

    # 3. BROWSER ONLY, no tty at all (a daemon, a pipe, a detached session).
    m, pub = watched(st, splittable=False, browser=True)
    ok, why = m.request_panel("auth")
    check(ok and pub == ["auth"] and "browser" in why and "terminal" in why,
          f"headless + browser: the browser still gets it: {why!r}")

    # 4. BROWSER ONLY, the prompt thread declined the split at the last
    # moment. The terminal half rolls back; the browser half stands.
    m, pub = watched(st, decline_split=True, browser=True)
    ok, why = m.request_panel("auth")
    check(ok and pub == ["auth"] and "auth" not in m.panels,
          "a declined split leaves no half-open panel, and the browser keeps it")
    check("browser" in why and "split" in why,
          f"...and says which surface fell through: {why!r}")

    # 5. BROWSER ONLY, the terminal is full. §4.9 survives the refactor: the
    # eviction is still an OFFER, it just rides on a success now.
    m, pub = watched(st, browser=True)
    m.request_panel("auth")
    m.request_panel("tests")
    m.panels["auth"].engaged_at = clock.now() - 600
    ok, why = m.request_panel("migr")
    check(ok and pub[-1] == "migr", "a full terminal does not hold the browser")
    check("browser" in why and "auth" in why and "alright" in why,
          f"...and the eviction stays an offer, spoken: {why!r}")
    check(len(m.visible()) == 2 and "migr" not in m.panels,
          "...and nothing was evicted while the offer is unanswered")
    ok, why = m.evict_and_open("migr")
    check(ok and why == "" and {p.label for p in m.visible()} == {"tests",
                                                                 "migr"},
          "accepting it afterwards opens the terminal half too, silently")

    # 6. BROWSER ONLY, both terminal panels pinned on the user.
    m, pub = watched({"a": "blocked", "b": "blocked", "c": "running"},
                     browser=True)
    m.request_panel("a")
    m.request_panel("b")
    ok, why = m.request_panel("c")
    check(ok and pub[-1] == "c" and "browser" in why
          and "waiting on you" in why,
          f"two pinned panels: browser yes, terminal explained: {why!r}")

    # 7. TERMINAL ONLY. No browser is attached, so there is no second
    # surface to be honest about — saying so would be narration.
    m, pub = watched(st)
    ok, why = m.request_panel("auth")
    check(ok and why == "" and pub == [] and "auth" in m.panels,
          "no browser attached: the split alone is a plain, silent success")

    # 8. NEITHER — the four refusals, each still a whole sentence offering
    # the thing that does work.
    ok, why = manager(st, cols=90).request_panel("auth")
    check(not ok and "widen" in why and "read you the state" in why,
          f"narrow + no browser: {why!r}")
    ok, why = manager(st, splittable=False).request_panel("auth")
    check(not ok and "terminal" in why and "browser" in why,
          f"no tty + no browser: it names both absences: {why!r}")
    m = manager(st)
    m.request_panel("auth")
    m.request_panel("tests")
    m.panels["auth"].engaged_at = clock.now() - 600
    ok, why = m.request_panel("migr")
    check(not ok and "auth" in why and "alright" in why,
          f"full + no browser: the offer, unchanged: {why!r}")
    m = manager({"a": "blocked", "b": "blocked", "c": "running"})
    m.request_panel("a")
    m.request_panel("b")
    ok, why = m.request_panel("c")
    check(not ok and "waiting on you" in why,
          f"pinned + no browser: nothing evictable, and it says so: {why!r}")

    # 9. The session-wide noes still refuse EVERY surface, browser included.
    m, pub = watched(st, browser=True)
    m.remote_audio_only = lambda: True
    ok, why = m.request_panel("auth")
    check(not ok and pub == [] and "walking" in why,
          "audio-only remote: no screen means no browser either")
    CFG.UI_PANELS = False
    m, pub = watched(st, browser=True)
    ok, _ = m.request_panel("auth")
    check(not ok and pub == [], "panels off holds the browser too")
    CFG.UI_PANELS = True
    m, pub = watched(st, browser=True)
    ok, why = m.request_panel("nope")
    check(not ok and pub == [] and "nope" in why,
          "an unknown label is nobody's surface to render")

    print("\n\033[1mclose is mirrored: it takes it down from wherever\033[0m\n")
    m, pub = watched(st, cols=90, browser=True)
    m.request_panel("auth")          # browser only — no terminal panel exists
    check(m.close_panel("auth") and pub[-1] is None,
          "closing a browser-only panel works, and clears the projection")
    m, pub = watched(st, cols=90, browser=True)
    m.request_panel("auth")
    m.hide_all()
    check(pub[-1] is None, "hide-all clears a browser-only panel too")
    m, pub = watched(st, browser=True)
    check(not m.close_panel("auth"),
          "closing what neither surface holds is still an honest no")

    # §4.4's continuous width check is the same asymmetry as the open path:
    # the window shrinking is a fact about the terminal, so it collapses the
    # terminal and leaves the browser holding the panel.
    m, pub = watched(st, browser=True)
    m.request_panel("auth")
    still = m.collapse_split()
    check(still and pub == ["auth"] and len(m.visible()) == 0,
          "a resize collapse hides the split and leaves the browser alone")
    check(m.panels["auth"].hidden and len(m.panels) == 1,
          "...and it is still a hide, not a close (§4.11)")
    m, pub = watched(st)
    m.request_panel("auth")
    check(not m.collapse_split(),
          "with no browser it answers no, and the caller says 'back to plain'")
    # ...whereas an explicit "hide them" means all of it, both surfaces.
    m, pub = watched(st, browser=True)
    m.request_panel("auth")
    m.hide_all()
    check(pub[-1] is None,
          "an asked-for hide still takes the browser down too")

    print("\n\033[1mtwo panels, then an offer — never a decision\033[0m\n")
    m = manager(st)
    ok1, _ = m.request_panel("auth")
    ok2, _ = m.request_panel("tests")
    check(ok1 and ok2 and len(m.visible()) == 2, "two panels open cleanly")
    check(m.ui.split_requests == 1,
          "split mode entered once, not per panel")
    m.panels["auth"].engaged_at = clock.now() - 600     # stale
    m.note_engagement("tests")
    ok3, why = m.request_panel("migr")
    check(not ok3 and "auth" in why and "alright" in why,
          "the third request is an offer naming the least-engaged panel")
    ok4, _ = m.evict_and_open("migr")
    check(ok4 and {p.label for p in m.visible()} == {"tests", "migr"},
          "accepting the offer evicts exactly that panel")

    print("\n\033[1mblocked workers are pinned (§4.9)\033[0m\n")
    st2 = {"a": "blocked", "b": "blocked", "c": "running"}
    m2 = manager(st2)
    m2.request_panel("a")
    m2.request_panel("b")
    m2.panels["a"].engaged_at = 0     # ancient, but blocked
    ok, why = m2.request_panel("c")
    check(not ok and "waiting on you" in why,
          "two blocked panels: nothing evictable, and it says so")

    print("\n\033[1mhide is not close (§4.11)\033[0m\n")
    m.hide_all()
    check(len(m.visible()) == 0 and len(m.panels) == 2,
          "hide-all empties the screen, keeps the panels")
    ok, _ = m.request_panel("migr")
    check(ok and not m.panels["migr"].hidden, "a hidden panel unhides in place")
    m.reset()
    check(len(m.panels) == 0, "reset (§6.4) actually forgets everything")

    print("\n\033[1mauto-close is idleness, measured\033[0m\n")
    m3 = manager(st)
    m3.request_panel("auth")
    m3.request_panel("tests")
    m3.panels["auth"].engaged_at = clock.now() - CFG.UI_PANEL_IDLE_CLOSE_S - 5
    due = m3.auto_close_due()
    check(due == ["auth"], f"only the idle panel is due (got {due})")

    print("\n\033[1mthe line buffer: bounded, cursor-stable under trim\033[0m\n")
    buf = S.LineBuffer(maxlen=5)
    for i in range(3):
        buf.append(f"line{i}")
    cur, lines = buf.read(0)
    check(lines == ["line0", "line1", "line2"] and cur == 3, "reads from zero")
    for i in range(3, 10):
        buf.append(f"line{i}")
    cur2, lines2 = buf.read(cur)
    check(lines2 == ["line5", "line6", "line7", "line8", "line9"],
          "a trimmed stream yields what survives, never duplicates")
    check(buf.read(cur2) == (10, []), "caught up means empty, same cursor")
    buf.append("a\nb")
    check(buf.read(cur2)[1] == ["a", "b"], "embedded newlines split into lines")

    print("\n\033[1mthe status line (§4.10)\033[0m\n")
    m4 = manager({"auth": "blocked", "tests": "finished"})
    m4.request_panel("auth")
    m4.request_panel("tests")
    line = m4.status_line("listening")
    check(line.startswith("Ginu listening") and "⏸ auth" in line
          and "✔ tests" in line, f"glyphs carry state: {line!r}")

    print("\n\033[1maudio-only remote holds every panel offer (remote/23)\033[0m\n")
    m5 = manager({"auth": "running"})
    m5.remote_audio_only = lambda: True
    ok, why = m5.request_panel("auth")
    check(not ok and "walking" in why and "read you" in why,
          f"request_panel refuses with the walking-mode sentence: {why!r}")
    check("auth" not in m5.panels,
          "...and no panel was opened behind the refusal")
    m5.remote_audio_only = lambda: False
    ok, _ = m5.request_panel("auth")
    check(ok, "the same request succeeds once the session is back local")

    print("\n\033[1mthe scratchpad projection (state/29)\033[0m\n")
    m6, published = watched(st, browser=True)
    ok, _ = m6.request_panel("auth")
    check(ok and published == ["auth"],
          "a successful open publishes the label for the browser to adopt")
    ok, _ = m6.request_panel("tests")
    check(published == ["auth", "tests"],
          "a second panel republishes — single-slot, most recent wins")
    m6.close_panel("tests")
    check(published[-1] is None,
          "closing the published panel clears the browser projection")
    ok, _ = m6.request_panel("auth")
    m6.hide_all()
    check(published[-1] is None, "hide-all clears it too, not just close")

    print("\n\033[1ma decline mid-open is not reported as success\033[0m\n")
    m7, published2 = watched(st, decline_split=True)
    ok, why = m7.request_panel("auth")
    check(not ok and "terminal" in why,
          f"request_split declining is refused, not silently true: {why!r}")
    check("auth" not in m7.panels,
          "...and no orphaned panel is left behind")
    check(published2 == [],
          "...and the browser is never told a panel opened")

    # unhide path: an existing hidden panel, sync declines this time.
    # _split_pending only clears when the real Textual app starts
    # (_run_split); FakeUI never runs it, so reset by hand to simulate
    # "flowing mode again, ready to ask for a fresh split."
    m7.ui.decline_split = False
    m7.request_panel("auth")
    m7.hide_all()
    m7._split_pending = False
    m7.ui.decline_split = True
    ok, why = m7.request_panel("auth")
    check(not ok and m7.panels["auth"].hidden,
          "an unhide that fails to sync stays hidden rather than half-open")

    n = len(RAN)
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
