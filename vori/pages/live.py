"""Where a talked-over page is, held by the Mac (htmlpad §4.4, §7.2, §8.1).

While Ginu talks over a page on screen, its cue marks ride the spoken
sentences to the client. This keeps the Mac's own account of the same
thing — the anchor the explanation has reached, its step, and whether the
reply is still going, was cut off, or reached the last step — so the next
turn can be told where it stopped (`scratchpad.page`, then the `page:`
field of the turn marker) without asking the client anything.

Pure: the session hands it the manifest of the page on screen, the marks
of each sentence as the mouth reports it, and how far each sentence was
played. Nothing here waits on, reads from or is acknowledged by a client.
"""
from __future__ import annotations

import time
from typing import Callable

#: `scratchpad.page.status` values (§4.4).
IDLE, LIVE, FROZEN, DONE = "idle", "live", "frozen", "done"


class LivePage:
    """The page on screen and how far the voice has taken it.

    `publish(state)` is called with the new `scratchpad.page` dict whenever
    it changes, and with None when no page is on screen any more.
    """

    def __init__(self, publish: Callable[[dict | None], None] = lambda s: None) -> None:
        self._publish = publish
        self._man: dict | None = None
        self._steps_of: dict[str, int] = {}
        self._state: dict | None = None
        # Pointing back (§6.5, §8.6): the anchor the user tapped or selected in,
        # until a turn of their carries it. An id of this page only. Where the user
        # has scrolled is not kept here: it rides the `browser:` marker.
        self._pointed: tuple[str, str] | None = None
        self._points: list[float] = []

    # -- which page --------------------------------------------------------

    @property
    def id(self) -> str | None:
        return self._man.get("id") if self._man else None

    def show(self, man: dict | None) -> None:
        """The page now on screen (its manifest), or None. Same id and
        version again is a no-op, so a caller may sync on every sentence;
        anything else starts the page over, not started."""
        if man is None:
            if self._man is not None:
                self._man, self._steps_of, self._state = None, {}, None
                self._pointed = None
                self._publish(None)
            return
        if (self._man is not None and man.get("id") == self._man.get("id")
                and man.get("version") == self._man.get("version")):
            return
        self._man = man
        self._pointed = None
        self._steps_of = {
            str(a.get("id")): int(a.get("step") or 0)
            for a in man.get("anchors") or () if a.get("id")}
        self._state = {
            "id": man.get("id"), "version": man.get("version", 1),
            "title": man.get("title", ""), "at": None, "step": 0,
            "steps": int(man.get("steps") or 0), "status": IDLE,
            "pointed": None,
        }
        self._publish(dict(self._state))

    def snapshot(self) -> dict | None:
        return dict(self._state) if self._state else None

    def anchors(self) -> list[str]:
        return list(self._steps_of)

    def label(self, anchor: str) -> str:
        for a in (self._man or {}).get("anchors") or ():
            if a.get("id") == anchor:
                return str(a.get("label") or "")
        return ""

    # -- marks -------------------------------------------------------------

    def known(self, marks: list[tuple]) -> tuple[list[tuple], list[str]]:
        """Split a group's marks into those naming an anchor of the page on
        screen and the ids of those that do not (§7.2). With no page on
        screen every mark is a no-op (§4.1) and none is called unknown."""
        if self._man is None:
            return [], []
        kept = [m for m in marks if m[1] in self._steps_of]
        unknown = [m[1] for m in marks if m[1] not in self._steps_of]
        return kept, unknown

    def on_item_start(self, marks: list[tuple[float, str]] | None) -> None:
        """A sentence carrying marks has become audible: the explanation is
        live again, even after a cut. Position moves only at its end."""
        if self._state is None or not marks:
            return
        self._set(status=DONE if self._state["status"] == DONE else LIVE)

    def on_item_end(self, marks: list[tuple[float, str]] | None, played: float,
                    cut: bool, remote_lag: float = 0.0) -> None:
        """A sentence finished, `played` seconds of it handed to the device.

        A sentence played to its end reaches every mark it carries. A cut one
        reaches only the marks the listener has heard by now (§8.1):
        `played - remote_lag`, the lag being the phone's playout delay the
        Mac's clock does not see (0 at the desk). The last mark reached
        across the reply is where the page is; a cut freezes it there.
        """
        if self._state is None:
            return
        heard = (played - max(0.0, remote_lag)) if cut else float("inf")
        reached = [a for s, a in (marks or ()) if s <= heard and a in self._steps_of]
        changes: dict = {}
        if reached:
            changes.update(at=reached[-1], step=self._steps_of[reached[-1]])
        if cut:
            if self._state["status"] != IDLE or reached:
                changes["status"] = FROZEN
        elif reached:
            changes["status"] = self._finished_or_live(changes["step"])
        if changes:
            self._set(**changes)

    def reach_now(self, marks: list[tuple]) -> None:
        """Text mode (§4.2 step 5): no clock, so the marks of a committed
        group all take effect at once, the last one winning."""
        if self._state is None:
            return
        reached = [m[1] for m in marks if m[1] in self._steps_of]
        if not reached:
            return
        at = reached[-1]
        step = self._steps_of[at]
        self._set(at=at, step=step, status=self._finished_or_live(step))

    # -- pointing back ---------------------------------------------------------

    #: Most points taken in one second, the browser's own limit again.
    MAX_POINTS_PER_S = 4

    def point(self, anchor: str, how: str, now: float | None = None) -> bool:
        """The user tapped or selected inside `anchor`. Taken only for an anchor in
        this page's manifest, `how` of `tap` or `select`, and no more than
        four a second; the label comes from the manifest, never the frame."""
        if self._man is None or anchor not in self._steps_of or how not in ("tap", "select"):
            return False
        t = time.monotonic() if now is None else now
        self._points = [p for p in self._points if t - p < 1.0]
        if len(self._points) >= self.MAX_POINTS_PER_S:
            return False
        self._points.append(t)
        self._pointed = (anchor, self.label(anchor))
        # published, so the page keeps its outline exactly as long as the
        # Mac holds the pointing (§6.5)
        self._set(pointed=anchor)
        return True

    def pointing(self, consume: bool = False) -> tuple[str, str] | None:
        """(id, label) the user last pointed at; `consume` clears it — the user's turn
        that carries it is the one it was for — and publishes `pointed:
        null`, which is the page's cue to drop the outline."""
        out = self._pointed
        if consume and out is not None:
            self._pointed = None
            self._set(pointed=None)
        return out

    # -- internals ----------------------------------------------------------

    def _finished_or_live(self, step: int) -> str:
        steps = self._state["steps"]
        return DONE if steps and step >= steps else LIVE

    def _set(self, **changes) -> None:
        if all(self._state.get(k) == v for k, v in changes.items()):
            return
        self._state.update(changes)
        self._publish(dict(self._state))


def unknown_note(unknown: list[str], valid: list[str]) -> str:
    """The quiet notice for the next turn when a reply named anchors the page
    on screen does not have (§7.2): which ids were wrong and which exist, so
    the model corrects itself. First person, in brackets, like the other
    harness notes that ride in front of a turn."""
    bad = ", ".join(dict.fromkeys(unknown))
    ok = ", ".join(valid) if valid else "none"
    return (f"[The page on screen has no anchor named {bad}, so those page "
            f"markers did nothing. Its anchors are: {ok}.]")


def describe(state: dict | None, pointing: tuple[str, str] | None = None) -> str:
    """The turn marker's `page:` field for a talked-over page (§8.3), from
    `scratchpad.page`. The marker adds the `page:` itself:

      "<title>" · 5 steps, not started
      "<title>" · step 2 of 5 (risks)
      "<title>" · step 2 of 5 (risks), interrupted
      "<title>" · finished

    "" with no page on screen, so the field is absent. Pointing adds the
    marker's `pointing:` field after it, ` · pointing: page › <id> "<label>"`
    (§8.3), the label from the manifest. A hand scroll is not told here: it
    is the `viewing <id>` facet of the `browser:` marker (§8.6)."""
    if not state or not state.get("id"):
        return ""
    base = _place(state)
    if pointing:
        label = pointing[1].replace('"', "'")
        base += f' · pointing: page › {pointing[0]}' + (f' "{label}"' if label else "")
    return base


def _place(state: dict) -> str:
    title = str(state.get("title") or "").replace('"', "'")
    head = f'"{title}" · ' if title else ""
    steps = int(state.get("steps") or 0)
    status = state.get("status")
    at = state.get("at")
    if status == DONE:
        return f"{head}finished"
    if status == IDLE or not at:
        plural = "step" if steps == 1 else "steps"
        return f"{head}{steps} {plural}, not started"
    out = f"{head}step {int(state.get('step') or 0)} of {steps} ({at})"
    if status == FROZEN:
        out += ", interrupted"
    return out
