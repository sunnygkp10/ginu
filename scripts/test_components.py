#!/usr/bin/env python3
"""Is the component vocabulary closed, and does every path out of it work?

`vori/components.py` is the registry from the UI-layer spec §3: the model
names a type and fills fields, code does everything else. What this file
proves is the properties the whole layer leans on:

  - `parse` is STRICT — plain text, near-JSON, and unknown types all come
    back None, so nothing real ever gets eaten by the component branch;
  - every type in the vocabulary renders on all of its renderers: Rich
    (to_ansi), plain (to_plain — the flag-off path and the bottom of the
    degradation ladder), and for choice/permission the spoken form (§3.3:
    one object, voice and terminal as two renderers over it);
  - none of it can raise, whatever garbage arrives (§0).

    .venv/bin/python scripts/test_components.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import components as C  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


SAMPLES = {
    "code": {"type": "code", "language": "python", "title": "fix",
             "text": "def f():\n    return 1"},
    "diff": {"type": "diff", "text": "-a\n+b"},
    "panel": {"type": "panel", "title": "note", "text": "hello"},
    "table": {"type": "table", "columns": ["a", "b"],
              "rows": [["1", "2"], ["3", "4"]]},
    "list": {"type": "list", "numbered": True, "items": ["one", "two"]},
    "diagram": {"type": "diagram", "boxes": ["mic", "vad", "whisper"]},
    "markdown": {"type": "markdown", "title": "notes",
                 "text": "# Head\n\nBody **bold**.\n\n- one\n- two"},
    "status": {"type": "status", "text": "warming up"},
    "choice": {"type": "choice", "question": "which one?",
               "options": [{"key": "1", "label": "the auth fix"},
                           {"key": "2", "label": "the tests"}]},
    "permission": {"type": "permission", "question": "may I push?"},
    "qr": {"type": "qr", "url": "https://vori.example/r/aBc123XyZ9",
           "caption": "scan to pair"},
    # An extension surface, as the push path hands it on (Extensions design
    # §3.6.8): `doc` is browser-only, and `text` is the plain form carried
    # on every push so the terminal and the degradation ladder have
    # something true to print.
    "surface": {"type": "surface", "surface": "ticket-report",
                "title": "Ticket Report", "text": "headline: Overnight",
                "doc": "<h1>Overnight</h1>"},
    # A page, as `page show` hands it on (vori/pages/component.py): the id
    # the frame fetches by, and the plain form every renderer here prints.
    "page": {"type": "page", "page": "p-0123abcd", "version": 1,
             "title": "Review: token refresh",
             "text": "# Review: token refresh\n\n## Summary\n\nOne shared refresh."},
    # An image, as the push path hands it on (vori/scratch_images.py): ids
    # and sizes, plus `text` — the paths and captions the stub shows.
    "image": {"type": "image", "layout": "single",
              "images": [{"id": "a" * 32, "w": 800, "h": 600,
                          "caption": "the login page"}],
              "text": "/tmp/shot.png — the login page"},
    "link": {"type": "link", "title": "release notes",
             "url": "https://vori.example/releases/0.4.1"},
}


def main() -> int:
    import json

    print("\n\033[1mparse is strict — plain text can never be eaten\033[0m\n")
    check(C.parse("just some prose") is None, "prose is not a component")
    check(C.parse('{"broken json') is None, "broken JSON is not a component")
    check(C.parse('{"type": "widget", "x": 1}') is None,
          "an invented type is not a component")
    check(C.parse('[1, 2, 3]') is None, "a JSON array is not a component")
    check(C.parse(json.dumps(SAMPLES["code"])) == SAMPLES["code"],
          "a real component round-trips")

    print("\n\033[1mevery type renders on every renderer\033[0m\n")
    assert set(SAMPLES) == set(C.VOCABULARY), "samples drifted from vocabulary"
    for name, obj in SAMPLES.items():
        ansi = C.to_ansi(obj, width=60)
        plain = C.to_plain(obj)
        check(bool(ansi) and bool(plain.strip()),
              f"{name}: rich and plain both render")

    print("\n\033[1mthe voice renderer (§3.3)\033[0m\n")
    spoken = C.speak_form(SAMPLES["choice"])
    check(spoken is not None and "the auth fix" in spoken
          and "the tests" in spoken,
          f"choice speaks its options: {spoken!r}")
    spoken = C.speak_form(SAMPLES["permission"])
    check(spoken is not None and "yes or no" in spoken.lower(),
          f"permission speaks as a yes/no: {spoken!r}")
    check(C.speak_form(SAMPLES["code"]) is None,
          "screen-only components have no spoken form")
    check(C._options(SAMPLES["permission"]) == [
        {"key": "y", "label": "approve"}, {"key": "n", "label": "deny"}],
        "a bare permission gets its two canonical options")

    print("\n\033[1mthe QR pairing component (remote/7)\033[0m\n")
    qr_obj = SAMPLES["qr"]
    matrix = C._qr_matrix(qr_obj["url"])
    blocks = C._qr_halfblocks(matrix)
    padded = matrix + ([[False] * len(matrix[0])] if len(matrix) % 2 else [])
    check(C._qr_decode(blocks) == padded,
          "half-block render round-trips back to the exact module grid")
    border = 4
    quiet_rows = matrix[:border] + matrix[-border:]
    quiet_cols = [row[:border] + row[-border:] for row in matrix]
    check(not any(any(r) for r in quiet_rows)
          and not any(any(r) for r in quiet_cols),
          "the 4-module quiet zone is all light, top/bottom/left/right")
    check(len(matrix) % 2 == 1 and len(matrix[0]) == len(matrix),
          "matrix is square, odd-sized (quiet zone + odd base size)")
    check(len(blocks.split("\n")) == (len(matrix) + 1) // 2
          and len(blocks.split("\n")[0]) == len(matrix[0]),
          "rendered block grid is half the module height, full width")
    plain = C.to_plain(qr_obj)
    check(qr_obj["url"] in plain and qr_obj["caption"] in plain,
          "to_plain degrades to the caption and the bare URL, not a grid")
    bare = C.to_plain({"type": "qr", "url": qr_obj["url"]})
    check(bare == qr_obj["url"], "no caption -> to_plain is just the URL")
    check(C.speak_form(qr_obj) is None, "qr has no spoken form — screen only")

    print("\n\033[1mgarbage cannot raise\033[0m\n")
    horror = {"type": "table", "columns": None, "rows": [None, [1]],
              "title": object()}
    try:
        C.to_plain(horror)
        C.to_ansi({"type": "diagram", "boxes": [{}] * 9}, width=10)
        C.to_ansi({"type": "qr", "url": ""}, width=40)
        C.to_plain({"type": "qr"})
        ok = True
    except Exception:
        ok = False
    check(ok, "malformed fields degrade instead of raising")
    check("→" not in C._draw_flow([]), "an empty diagram draws nothing")

    print("\n\033[1mthe mobile allowlist and its safety net (remote/21)\033[0m\n")
    check(C.mobile_refusal({"type": "diagram", "boxes": ["a", "b"]}) is not None,
          "a diagram is refused for the phone screen")
    check(C.mobile_refusal({"type": "qr", "url": "https://x"}) is not None,
          "a qr is refused for the phone screen")
    check(C.mobile_refusal({"type": "table",
                            "columns": ["a", "b", "c", "d"]}) is not None,
          "a four-column table is refused")
    check(C.mobile_refusal({"type": "table", "columns": ["a", "b"]}) is None,
          "a two-column table is allowed")
    check(C.mobile_refusal({"type": "code", "text": "x = 1"}) is None,
          "code is allowed")

    print("\n\033[1mdiagram_warning catches the timeline colon\033[0m\n")
    check(C.diagram_warning(SAMPLES["diagram"]) is None,
          "a boxes-only diagram is code-generated — never flagged")
    check(C.diagram_warning({"type": "diagram", "text":
                             "timeline\n  title Ops\n  2002 : LinkedIn"})
          is None,
          "a real timeline entry (spaced colon) is left alone")
    warn = C.diagram_warning({"type": "diagram", "text":
                              "timeline\n  title Ops\n  Standup : 19:43 update"})
    check(warn is not None and "19:43" in warn,
          f"an embedded clock-time colon is caught: {warn!r}")
    check(C.diagram_warning({"type": "code", "text": "x:1"}) is None,
          "the check only ever looks at diagram components")

    print("\n\033[1mdiagram_warning covers the rest of the Mermaid vocabulary\033[0m\n")

    def diag(text: str) -> str | None:
        return C.diagram_warning({"type": "diagram", "text": text})

    check(diag("xychart-beta\nx-axis [jan, feb, mar]\n"
               "y-axis \"Revenue\" 0 --> 1000\nbar [10, 20, 30]") is None,
          "xychart: matching x-axis/bar lengths and a real y-axis range are left alone")
    check(diag("xychart-beta\nx-axis [jan, feb, mar]\n"
               "y-axis \"Growth 2020 to 2024\" 0 --> 1000\nbar [1, 2, 3]") is None,
          "xychart: digits in a quoted y-axis title don't get mistaken for range numbers")
    check(diag("xychart-beta\nx-axis 2018 --> 2022\nbar [1, 2, 3]") is None,
          "xychart: a range-form x-axis has no list to compare, so it's never flagged")
    warn = diag("xychart-beta\nx-axis [jan, feb, mar]\nbar [10, 20]")
    check(warn is not None and "2 data point" in warn and "3" in warn,
          f"xychart: a bar series shorter than the x-axis list is caught: {warn!r}")
    warn = diag("xychart-beta\nx-axis [jan, feb]\ny-axis 0 1000\nbar [1, 2]")
    check(warn is not None and "-->" in warn,
          f"xychart: a y-axis range missing the '-->' form is caught: {warn!r}")

    check(diag("sankey-beta\nA,B,10\nB,\"C, and D\",5.5") is None,
          "sankey: three fields with a quoted comma inside a label are left alone")
    warn = diag("sankey-beta\nA,B,C,10")
    check(warn is not None and "4 field" in warn,
          f"sankey: a row with a fourth column is caught: {warn!r}")
    warn = diag("sankey-beta\nA,B,ten")
    check(warn is not None and "'ten'" in warn,
          f"sankey: a value that isn't a number is caught: {warn!r}")

    check(diag("pie title Pets\n\"Dogs\" : 386\n\"Cats\" : 85") is None,
          "pie: ordinary quoted labels are left alone")
    check(diag("pie title Ops\n\"Standup: 19:43\" : 40") is None,
          "pie: a colon inside a quoted label is left alone — mermaid's string "
          "token is quote-delimited, not colon-split, so it never breaks")
    warn = diag("pie title Pets\n\"He said \"hi\"\" : 40")
    check(warn is not None and "quote" in warn,
          f"pie: an unescaped quote inside a label is caught: {warn!r}")

    check(diag("gantt\ndateFormat YYYY-MM-DD\nsection Design\n"
               "Task1 : done, des1, 2024-01-01, 3d") is None,
          "gantt: an ordinary task line is left alone")
    check(diag("gantt\ndateFormat YYYY-MM-DD HH:mm\nsection Design\n"
               "Task1 : done, des1, 2024-01-01 09:30, 3d") is None,
          "gantt: a custom dateFormat's clock time doesn't get mistaken for a "
          "label colon")
    check(diag("gantt\ntitle My Plan: A gantt chart\ndateFormat YYYY-MM-DD\n"
               "Task1 : done, des1, 2024-01-01, 3d") is None,
          "gantt: a colon in the title line is left alone")
    warn = diag("gantt\ndateFormat YYYY-MM-DD\nsection Design\n"
                "Design: UI review : done, des1, 2024-01-01, 3d")
    check(warn is not None and "second colon" in warn,
          f"gantt: a colon embedded in the task name is caught: {warn!r}")

    check(diag("journey\ntitle My day\nsection Work\nMake tea: 5: Me") is None,
          "journey: an ordinary task line is left alone")
    check(diag("journey\ntitle My day: really\nsection Work: really\n"
               "Make tea: 5: Me") is None,
          "journey: colons in title/section lines are left alone")
    warn = diag("journey\ntitle My day\nsection Work\nMeeting: standup: 5: Me")
    check(warn is not None and "more than the two colons" in warn,
          f"journey: a colon embedded in the task name is caught: {warn!r}")

    check(diag('flowchart TD\nA["Text (with parens)"] --> B[Next]') is None,
          "flowchart: parens inside a QUOTED [] label are left alone")
    check(diag("flowchart TD\nA[(Database)] --> B[Next]") is None,
          "flowchart: the [(...)] cylinder shape is not a stray paren")
    check(diag("flowchart TD\nA[[Subroutine]] --> B[Next]") is None,
          "flowchart: the [[...]] subroutine shape is left alone")
    check(diag("graph LR\nA[Plain label] --> B[Next]") is None,
          "flowchart: the 'graph' alias is checked the same as 'flowchart'")
    warn = diag("flowchart TD\nA[Text (bad)] --> B[Next]")
    check(warn is not None and "parenthesis" in warn,
          f"flowchart: parens inside an UNQUOTED [] label are caught: {warn!r}")
    warn = diag('flowchart TD\nA["He said "hi""] --> B[Next]')
    check(warn is not None and "quote" in warn,
          f"flowchart: a stray quote inside a quoted [] label is caught: {warn!r}")

    check(diag("sequenceDiagram\nparticipant A as Alice: The Great\n"
               "A->>B: hi: there") is None,
          "sequenceDiagram: a colon in an alias or in message text is left alone")
    warn = diag("sequenceDiagram\nparticipant Alice: Assistant\nAlice->>Bob: hi")
    check(warn is not None and "'Alice: Assistant'" in warn,
          f"sequenceDiagram: a colon in a participant name is caught: {warn!r}")

    from vori.config import CFG
    from vori.session import VoiceSession

    class _GuardUI:
        def __init__(self):
            self.events = []
            self.shown = []      # (plain, component) per show_ansi call

        def event(self, kind, text, level=1):
            self.events.append((kind, text))

        def show_ansi(self, ansi, plain, component=None):
            self.shown.append((plain, component))

        def width(self):
            return 100

    class _GuardRemote:
        display_active = True

    class _GuardStub:
        _render_component = VoiceSession._render_component

        def __init__(self):
            self.ui = _GuardUI()
            self._remote = _GuardRemote()

        def _arm_await(self, flag):
            pass

    was_components = CFG.UI_COMPONENTS
    CFG.UI_COMPONENTS = False           # plain path — the guard sits before it
    stub = _GuardStub()
    stub._render_component({"type": "diagram", "boxes": ["mic", "vad"]})
    check(any("not shown" in t for _, t in stub.ui.events)
          and not any("┌" in t for _, t in stub.ui.events),
          "under a remote display, a disallowed component is refused with "
          "a note and never rendered")
    stub2 = _GuardStub()
    stub2._remote.display_active = False
    stub2._render_component({"type": "diagram", "boxes": ["mic", "vad"]})
    check(any("┌" in plain for plain, _ in stub2.ui.shown),
          "with no remote display the plain path is untouched")
    stub3 = _GuardStub()
    stub3._render_component({"type": "list", "items": ["a", "b"]})
    check(any("- a" in plain for plain, _ in stub3.ui.shown),
          "an allowed component still renders under a remote display")

    # the stub contract: however the terminal draws it, the
    # conversation records EXACTLY ONE line with the raw object riding
    # along — the browser's collapsed stub is built from that payload,
    # and the flag-off path must not dump the body line by line
    obj = {"type": "list", "items": ["a", "b"]}
    stub_off = _GuardStub()
    stub_off._remote.display_active = False
    stub_off._render_component(obj)
    check(len(stub_off.ui.shown) == 1 and stub_off.ui.shown[0][1] is obj,
          "UI_COMPONENTS off: one recorded line, payload attached")
    CFG.UI_COMPONENTS = True
    stub_on = _GuardStub()
    stub_on._remote.display_active = False
    stub_on._render_component(obj)
    check(len(stub_on.ui.shown) == 1 and stub_on.ui.shown[0][1] is obj,
          "UI_COMPONENTS on: one recorded line, payload attached")
    check(not stub_off.ui.events and not stub_on.ui.events,
          "…and the body never records line by line")
    CFG.UI_COMPONENTS = was_components

    # padlag: the browser scratchpad must publish before, and regardless
    # of, the terminal-only stub — that stub used to run first, so a slow
    # Rich render or a raised exception there sat ahead of the one surface
    # actually waiting on the push.
    class _VerbScreen:
        def __init__(self):
            self.calls = []

        def show_component(self, obj):
            self.calls.append(obj)
            return True, "showing it"

    class _VerbStub(_GuardStub):
        _screen_component = VoiceSession._screen_component

        def __init__(self, render_raises=False):
            super().__init__()
            self.screen = _VerbScreen()
            self._render_raises = render_raises
            self._render_order = []

        def _render_component(self, obj):
            self._render_order.append("render")
            if self._render_raises:
                raise RuntimeError("boom")

    order_stub = _VerbStub()
    order_stub.screen.show_component = (
        lambda obj: (order_stub._render_order.append("publish") or
                    (True, "showing it")))
    order_stub._screen_component({"type": "panel", "text": "hi"})
    check(order_stub._render_order == ["publish", "render"],
          "the scratchpad publish runs before the terminal stub, not after")

    broken_stub = _VerbStub(render_raises=True)
    ok, why = broken_stub._screen_component({"type": "panel", "text": "hi"})
    check(ok and len(broken_stub.screen.calls) == 1,
          "a broken terminal stub still leaves the browser push standing")

    from vori import prompts
    check("do not" in prompts.REMOTE_MODE.lower()
          or "never use" in prompts.REMOTE_MODE.lower(),
          "the cached prompt carries the allowlist rule")
    check(prompts.MODES == "".join([prompts.MODES_PREAMBLE,
                                    prompts.VOICE_MODE, prompts.TEXT_MODE,
                                    prompts.REMOTE_MODE,
                                    prompts.BROWSER_AND_TONE,
                                    prompts.CONTINUITY,
                                    prompts.SELF_PROTECTION,
                                    prompts.ORIGIN]),
          "MODES is one byte-stable constant — the cache prefix holds "
          "(state/30+33's bump included)")

    # -- non-http(s) urls are refused at the push (security audit H6) --------
    hostile = ["javascript:alert(1)", " JavaScript:alert(1)", "JAVASCRIPT:x",
               "data:text/html,<script>1</script>", "vbscript:msgbox",
               "\tjavascript:x", " https://ok.example", "", "//evil.example"]
    from vori.workers import VerbServer
    pushed: list[dict] = []
    server = VerbServer(None, on_component=lambda o: (pushed.append(o)
                                                      or (True, "shown")))
    for kind in ("qr", "link"):
        for u in hostile:
            obj = {"type": kind, "url": u}
            reply = server._dispatch({"verb": "show-component",
                                      "component": obj})
            check(C.url_refusal(obj) is not None
                  and reply.get("ok") is False and "http" in reply.get("error", ""),
                  f"{kind} url {u!r} is refused loudly at the push")
        good = {"type": kind, "url": "https://vori.example/x"}
        check(C.url_refusal(good) is None
              and server._dispatch({"verb": "show-component",
                                    "component": good}).get("ok") is True,
              f"{kind} with an https url still goes through")
    check(len(pushed) == 2, "only the two https components reached the screen")
    check(C.url_refusal({"type": "panel", "url": "javascript:x"}) is None,
          "other component types are not url-checked")

    print("\n\033[1mlist items and option detail\033[0m\n")
    rich = {"type": "list", "items": ["plain", {"title": "T", "caption": "c"},
                                      {"x": 1}]}
    plain = C.to_plain(rich)
    check("- T — c" in plain and '{"x": 1}' in plain and "plain" in plain
          and "{'" not in plain, f"list items: object shapes read sensibly: {plain!r}")
    check("T — c" in C.to_ansi(rich, width=60) and "{'" not in C.to_ansi(rich, width=60),
          "list items: terminal form takes the same shapes")
    ch = {"type": "choice", "question": "q",
          "options": [{"key": "A", "label": "one", "detail": "what one means"}]}
    check("what one means" in C.to_plain(ch), "choice: option detail reaches the plain form")
    check(C.speak_form(ch) == "q? one?", "choice: detail is not read aloud")
    reply = server._dispatch({"verb": "show-component", "component": rich})
    reply2 = server._dispatch({"verb": "show-component", "component": ch})
    check(reply.get("ok") is True and reply2.get("ok") is True,
          "taskctl show-component accepts object list items and option detail")

    n = 5 + len(SAMPLES) + 4 + 7 + 2 + 10 + 3 + 4 + 2 + 2 * (len(hostile) + 1) + 2 + 5
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
