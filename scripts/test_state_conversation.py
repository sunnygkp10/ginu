"""state/11 — the conversation writer: lines, pending, partial, turns.

    python scripts/test_state_conversation.py
"""

from __future__ import annotations

import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import clock, ui as uimod  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.bus import STREAM  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


class Stub:
    def __init__(self, writer):
        self._state_conversation = writer
        self._state_partial_at = 0.0
        self._partial = ""


def main() -> int:
    print("\n\033[1mthe conversation writer (state/11)\033[0m\n")
    runtime.reset()
    rt = runtime.get()
    writer = rt.claim("conversation")
    events = []
    sub = rt.bus.subscribe("t", {STREAM}, events.append)
    s = Stub(writer)

    # the UI seam: a real Interface with the callback wired
    iface = uimod.Interface(on_line=lambda t: None)
    iface.on_conversation = lambda what, p: VoiceSession._state_conv_event(s, what, p)

    iface._record("you", "how far along is the auth refactor?")
    iface._record("claude", "  The worker finished the token path.")
    sub.drain()
    data, _ = rt.snapshot("conversation")
    check(len(data["lines"]) == 2 and data["lines"][0]["kind"] == "you",
          "recorded lines land in the slice in order")
    check(sum(1 for e in events if e.kind == "line") == 2,
          "…and ride STREAM for live clients")

    # The input bar mirrors `partial` as the live transcript, and
    # left it stale — visible in both places at once — until the next
    # utterance's chunks happened to overwrite it. The turn's own "you" line
    # has to clear it in the SAME update, not a later one.
    writer.update(lambda d: d.update(partial="so what I want is"))
    iface._record("you", "so what I want is a proper fix")
    data, _ = rt.snapshot("conversation")
    check(data["partial"] == "",
          "a committed turn clears the live partial in the same update")

    # pending + speaking through the real UI methods
    iface.queue_pending("The retry wrapper is next.")
    iface.queue_pending("Then the integration test.")
    data, _ = rt.snapshot("conversation")
    check(data["pending"] == ["The retry wrapper is next.",
                              "Then the integration test."],
          "queued sentences appear as pending")
    iface.mark_spoken("The retry wrapper is next.",
                      cues=[(0.1, 3), (0.5, 26)])
    data, _ = rt.snapshot("conversation")
    check(data["speaking"]["text"] == "The retry wrapper is next."
          and data["pending"] == ["Then the integration test."],
          "speaking moves the sentence out of the forecast")
    iface.finish_spoken(1.0)
    data, _ = rt.snapshot("conversation")
    check(data["speaking"]["text"] == "", "finishing clears the live line")

    # _state_conv_event rebuilt each line from `kind`/`text`
    # only, dropping the `markdown` rider `ui._record` stamps — a text-mode
    # reply always reached the browser as an unflagged line, so it rendered
    # as a spoken paragraph instead of markdown. Drive it from
    # `mark_spoken(markdown=True)`, the real text-mode call site
    # (`_display_reply_sentences`), all the way to the slice and STREAM.
    before = len(events)
    iface.mark_spoken("## Findings", markdown=True)
    sub.drain()
    data, _ = rt.snapshot("conversation")
    check(data["lines"][-1].get("markdown") is True,
          "a text-mode line keeps its markdown flag in the slice the browser reads")
    check(any(e.kind == "line" and (e.payload or {}).get("markdown")
              for e in events[before:]),
          "...and on the STREAM line event")

    iface.mark_spoken("A spoken sentence.", cues=None)
    data, _ = rt.snapshot("conversation")
    check("markdown" not in data["lines"][-1],
          "a spoken line carries no markdown flag")

    # bounded history — a real conversation kind: "system" is a machine
    # kind (channel_of's unknown-is-machine default) and, since D3 stopped
    # machine lines from reaching this pen, would no longer land here at all
    for i in range(250):
        iface._record("claude", f"line {i}")
    data, _ = rt.snapshot("conversation")
    check(len(data["lines"]) == 200, "slice history is bounded at 200")

    # partial throttle — the same guard the wired _on_chunk site uses
    start = clock.now()
    count0 = rt.store.version("conversation")
    i = 0
    while clock.now() - start < 0.35:
        s._partial = f"p{i}"
        w = s._state_conversation
        now = clock.now()
        if now - s._state_partial_at > 0.1:
            s._state_partial_at = now
            w.update(lambda d: d.update(partial=s._partial))
        i += 1
        time.sleep(0.002)
    burst = rt.store.version("conversation") - count0
    check(burst <= 5, f"partial updates throttled (~10 Hz: {burst} in 350 ms)")

    CFG.STATE_STORE = False
    runtime.reset()
    n = 11
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
