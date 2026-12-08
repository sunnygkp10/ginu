#!/usr/bin/env python3
"""The statistics act module: one consent field, and the identifier reset.

    python scripts/test_statistics_act.py
"""

from __future__ import annotations

import pathlib
import os
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime, settingspen, statistics  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"  {'ok' if ok else 'FAIL'}  {what}")
    if not ok:
        FAILS.append(what)


class FakeServer:
    def __init__(self) -> None:
        self.acts: dict = {}

    def register_act(self, name, handler) -> None:
        self.acts[name] = handler


def main() -> int:
    runtime.reset()
    settingspen.reset_for_tests()
    runtime.get()

    server = FakeServer()
    statistics.register(server)
    check("set_statistics" not in server.acts,
          "there is no second statistics switch")
    check("reset_installation" in server.acts,
          "reset_installation is registered")
    data, _version = runtime.get().snapshot("settings")
    check("statistics" not in data, "no statistics slice field remains")
    check(data["reporting"]["enabled"] is False and not data["reporting"]["decided_at"],
          "reporting defaults off and unanswered")

    try:
        old_home = os.environ.get("VORI_HOME")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["VORI_HOME"] = tmp
            install = pathlib.Path(tmp) / "install.json"
            install.write_text('{"install_id":"i_test"}', encoding="utf-8")
            reset = server.acts["reset_installation"]
            ok, why = reset({})
            check(ok and not install.exists(),
                  f"reset removes install.json ({why})")
            ok, why = reset({})
            check(ok and not install.exists(),
                  f"reset quietly accepts an absent install.json ({why})")
        if old_home is None:
            os.environ.pop("VORI_HOME", None)
        else:
            os.environ["VORI_HOME"] = old_home
    finally:
        settingspen.reset_for_tests()
        runtime.reset()
        CFG.STATE_STORE = False

    total = 6
    print(f"\n{total - len(FAILS)}/{total} passed\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
