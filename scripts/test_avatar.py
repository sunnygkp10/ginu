#!/usr/bin/env python3
"""The avatar picker: a preset, or a photo from this machine (avatar brief).
Pure local file I/O against a scratch `~/.vori` — no keychain, no network, no
flow to hold, unlike `account.py`'s doors.

What is held to account: an unknown preset id is refused; a bad or oversize
photo is refused and nothing is written; a saved photo comes back as the
`data:` URL the picker renders; clearing a custom photo falls back to the
preset underneath it, if any; and the slice this pushes matches what the
query answers, the same "first paint already knows" property `account.py`
tests for its own slice.

Run:  python scripts/test_avatar.py
"""

from __future__ import annotations

import base64
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori import avatar  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.registry import HandlerError, Registry  # noqa: E402

CFG.STATE_STORE = True

# a 1x1 red pixel JPEG, well under MAX_PHOTO_BYTES
TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkI"
    "CQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/2wBDAQMDAwQDBAgEBAgQCwkLEBAQEBAQ"
    "EBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBD/wAARCAABAAEDASIA"
    "AhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAj/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFQEB"
    "AQAAAAAAAAAAAAAAAAAAAAX/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIRAxEAPwCdABmX"
    "/9k=")

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def data_url(raw: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")


def main() -> int:
    print("\n\033[1mthe avatar picker\033[0m\n")

    with tempfile.TemporaryDirectory() as home:
        os.environ["VORI_HOME"] = home
        runtime.reset()
        avatar.reset_for_tests()
        acts = avatar.AvatarActs()

        check(acts.status() == {"choice": None, "preset_id": None, "photo": None},
              "nothing chosen reads as nothing, not a default rendered as a choice")

        try:
            acts.set_preset(avatar.SetPresetParams(preset_id="not-a-real-preset"))
            check(False, "an unknown preset id is refused")
        except HandlerError as e:
            check(e.code == "invalid" and "not-a-real-preset" in e.message,
                  "an unknown preset id is refused, by name")

        report = acts.set_preset(avatar.SetPresetParams(preset_id="fox"))
        check(report["choice"] == "preset" and report["preset_id"] == "fox",
              "a known preset is accepted and echoed back")
        check(acts.status()["preset_id"] == "fox", "…and read back the same way")

        report = acts.set_custom(avatar.SetCustomParams(data_url=data_url(TINY_JPEG)))
        check(report["choice"] == "custom", "a photo switches the choice to custom")
        check(report["photo"] == data_url(TINY_JPEG),
              "the photo comes back as the data URL the picker renders")
        check((pathlib.Path(home) / "avatar" / "photo.jpg").read_bytes() == TINY_JPEG,
              "the photo is on disk under ~/.vori/avatar, not the vault")
        check(not (pathlib.Path(home) / "vault").exists(),
              "nothing here ever touched the vault")

        try:
            acts.set_custom(avatar.SetCustomParams(data_url="not a data url"))
            check(False, "garbage is refused")
        except HandlerError as e:
            check(e.code == "invalid", "garbage is refused, and nothing was written")
        check(acts.status()["choice"] == "custom",
              "…and the refusal did not disturb the photo already saved")

        try:
            acts.set_custom(avatar.SetCustomParams(
                data_url=data_url(b"x" * (avatar.MAX_PHOTO_BYTES + 1))))
            check(False, "an oversize photo is refused")
        except HandlerError as e:
            check(e.code == "invalid", "an oversize photo is refused, and nothing was written")
        check(acts.status()["photo"] == data_url(TINY_JPEG),
              "…the previous photo is still the one on disk")

        report = acts.clear_custom()
        check(report == {"choice": "preset", "preset_id": "fox", "photo": None},
              "clearing the photo falls back to the preset underneath it")
        check(not (pathlib.Path(home) / "avatar" / "photo.jpg").exists(),
              "the file itself is gone, not just the pointer to it")

        acts.clear_custom()
        check(acts.status() == {"choice": "preset", "preset_id": "fox", "photo": None},
              "clearing twice is not an error")

        # ── the slice: first paint already knows ──────────────────────
        # `fox` is still what the earlier clear_custom() left on disk —
        # the point here is that a brand new process reads it without
        # anybody calling a command first, not that it starts from nothing.
        runtime.reset()
        avatar.reset_for_tests()
        avatar.register(Registry(), acts=avatar.AvatarActs())
        data, _version = runtime.get().snapshot("avatar")
        check(data.get("choice") == "preset" and data.get("preset_id") == "fox",
              "a fresh registration seeds the slice from disk on first paint")
        check("photo" not in data,
              "the slice never carries the photo, even seeded")

        runtime.reset()
        avatar.reset_for_tests()

    os.environ.pop("VORI_HOME", None)
    CFG.STATE_STORE = False
    runtime.reset()
    avatar.reset_for_tests()

    n = 17
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
