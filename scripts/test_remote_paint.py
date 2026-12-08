#!/usr/bin/env python3
"""remote-build-plan.md remote/20: gestures, text, and event-driven frames
on the wire.

The `test_remote_takeover.py` rig (fake server + fake phone + the real
unbound session wiring), driving the frame path end to end. The plan's
Verify clause, verbatim:

- the fake phone swipes left and receives a frame with the next `view.id`;
- scrolls and receives a moved `scroll.offset`;
- types a line and it lands as a typed turn (the stub's hook asserts) —
  and, with a worker's view showing, on the panel-input path instead;
- a burst of 50 tap appends produces at most a handful of frames (the
  ~4 Hz debounce), and the last one contains the final line.

Plus the pieces those rest on: the first frame arrives on connect right
after the hello burst, and a re-hello with new columns re-renders at the
new width.

Run:  uv run scripts/test_remote_paint.py
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_phone import FakePhone  # noqa: E402
from fake_remote_server import FakeServer  # noqa: E402

import test_remote_takeover as rig_mod  # noqa: E402  (the shared rig)
from test_remote_takeover import (  # noqa: E402
    PhoneLoop, _write_secret, check, rig, wait_for, _fails)

from vori.screen import LineBuffer  # noqa: E402

BOLD, OFF = "\033[1m", "\033[0m"


def frames_of(fp: FakePhone) -> list[dict]:
    return [m for m in fp.received if m.get("type") == "frame"]


def frame_text(frame: dict) -> str:
    return "\n".join(
        "".join(frag.get("text", "") for frag in row)
        for row in frame.get("lines", []))


def main() -> int:
    SECRET = "paint-secret"
    with tempfile.TemporaryDirectory() as td, \
            FakeServer(secret=SECRET).start() as srv:
        secret_path = _write_secret(td, SECRET)
        session, controller, _lock = rig(srv.base_url, secret_path)

        # Seed the conversation tap the way ui._record encodes it.
        for i in range(150):
            session.ui.tap.append(f"claude\x1fline number {i}")
        # One open worker panel, with its own tail.
        tail = LineBuffer(200)
        tail.append("worker says hi")
        session.screen.panels["build"] = type(
            "P", (), {"label": "build", "buffer": tail})()

        result = controller.open(2700)
        phone = PhoneLoop()
        fp = FakePhone(srv.base_url, columns=40)
        phone.run(fp.connect(
            token=result.pairing.token, passcode=result.pairing.passcode,
            silence=True, answer_poll_interval_s=0.2, answer_giveup_s=15.0))

        # -- the first frame, on connect ------------------------------------
        print(f"\n{BOLD}the first frame arrives on connect{OFF}\n")
        check(wait_for(lambda: frames_of(fp)),
              "a frame arrived without being asked for",
              "no frame after connect")
        first = frames_of(fp)[0]
        session_kinds = [m.get("kind") for m in fp.received
                        if m.get("type") == "session"]
        check(len(session_kinds) >= 3,
              "...after the hello burst",
              f"burst incomplete before the frame: {session_kinds}")
        check(first["view"]["id"] == "conversation"
              and first["view"]["index"] == 0
              and first["view"]["count"] == 2,
              "...showing the conversation, 1 of 2 views",
              f"first frame view was {first['view']}")
        check(first["columns"] == 40,
              "...painted at the phone's declared width",
              f"first frame columns = {first['columns']}")
        check("line number 149" in frame_text(first),
              "...with the newest conversation content",
              "the newest tap line is missing from the first frame")
        check(first["status_line"] == "vori listening",
              "...and the composed status line",
              f"status_line = {first['status_line']!r}")

        # -- swipe: the next view, immediately ------------------------------
        print(f"\n{BOLD}gestures round-trip{OFF}\n")
        n = len(frames_of(fp))
        phone.run(_send(phone, fp, {"type": "gesture", "kind": "swipe",
                                    "direction": "left"}))
        check(wait_for(lambda: len(frames_of(fp)) > n),
              "a swipe got a frame back",
              "no frame answered the swipe")
        swiped = frames_of(fp)[-1]
        check(swiped["view"]["id"] == "build"
              and swiped["view"]["kind"] == "worker",
              "...showing the next view — the worker panel",
              f"after the swipe the view was {swiped['view']}")
        check("worker says hi" in frame_text(swiped),
              "...with the worker's own tail content",
              "the worker tail is missing from its view")

        # -- text routes by the current view --------------------------------
        print(f"\n{BOLD}text routes by the showing view{OFF}\n")
        phone.run(_send(phone, fp, {"type": "text", "text": "status?"}))
        check(wait_for(lambda: session.panel_inputs == [("build", "status?")]),
              "typing while a worker view shows goes to that worker",
              f"panel_inputs = {session.panel_inputs}")
        check(session.typed == [],
              "...and not to the conversation",
              f"typed = {session.typed}")

        # back to the conversation view
        n = len(frames_of(fp))
        phone.run(_send(phone, fp, {"type": "gesture", "kind": "swipe",
                                    "direction": "right"}))
        wait_for(lambda: len(frames_of(fp)) > n)
        phone.run(_send(phone, fp, {"type": "text",
                                    "text": "how's the migration going"}))
        check(wait_for(lambda: session.typed == ["how's the migration going"]),
              "typing on the conversation view lands as a typed turn",
              f"typed = {session.typed}")

        # -- the debounce: 50 appends, a handful of frames -------------------
        print(f"\n{BOLD}new content is event-driven, capped{OFF}\n")
        n = len(frames_of(fp))
        for i in range(50):
            session.ui.tap.append(f"claude\x1fburst line {i}")
            time.sleep(0.01)
        time.sleep(1.5)         # let the painter drain
        burst_frames = len(frames_of(fp)) - n
        check(0 < burst_frames <= 6,
              f"a 50-line burst produced {burst_frames} frame(s), not 50",
              f"the burst produced {burst_frames} frames")
        check("burst line 49" in frame_text(frames_of(fp)[-1]),
              "...and the last frame carries the final line",
              "the final burst line never reached the phone")

        # -- scroll: a moved offset (after the burst, so the window is
        # genuinely deep and a never-scrolled view was following the tail) --
        n = len(frames_of(fp))
        base_offset = frames_of(fp)[-1]["scroll"]["offset"]
        phone.run(_send(phone, fp, {"type": "gesture", "kind": "scroll",
                                    "delta": -10}))
        check(wait_for(lambda: len(frames_of(fp)) > n),
              "a scroll got a frame back",
              "no frame answered the scroll")
        scrolled = frames_of(fp)[-1]
        check(base_offset > 0
              and scrolled["scroll"]["offset"] == max(0, base_offset - 10),
              f"...with the offset moved by the delta "
              f"({base_offset} → {scrolled['scroll']['offset']})",
              f"scroll.offset = {scrolled['scroll']} from base {base_offset}")

        # -- rotation: a re-hello with new columns ---------------------------
        print(f"\n{BOLD}rotation re-renders at the new width{OFF}\n")
        n = len(frames_of(fp))
        phone.run(_send(phone, fp, {
            "type": "hello", "role": "phone", "protocol_version": 1,
            "columns": 60, "capability": {"display": True}}))
        check(wait_for(lambda: len(frames_of(fp)) > n),
              "a re-hello got a fresh frame",
              "no frame answered the rotation")
        check(frames_of(fp)[-1]["columns"] == 60,
              "...painted at the new width",
              f"columns = {frames_of(fp)[-1]['columns']}")

        controller.off()
        controller.stop()
        phone.run(fp.close())
        phone.stop()

    print(f"\n{BOLD}summary{OFF}")
    if _fails:
        print()
        for f in _fails:
            print(f"  \033[31m✗{OFF} {f}")
        return 1
    print(f"  {BOLD}the phone sees what the Mac painted, exactly when "
          f"something happened{OFF}")
    return 0


async def _send(phone: PhoneLoop, fp: FakePhone, obj: dict):
    fp.send(obj)


if __name__ == "__main__":
    sys.exit(main())
