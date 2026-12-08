"""`run/engine.json` (VS Code design §2.1, T4).

Before this landed, `vm` would reap a headless engine that had started a
second ago and simply hadn't bound its socket yet — nothing on disk told
`vm` the engine already existed (`vm:94-125` at the design's own citation).
The engine now writes `~/.vori/run/engine.json = {pid, boot, state}` as its
first boot act, before the state server's socket binds, reusing the same
`self._boot` id a client's `hello` sees (never a second, unrelated id), and
removes it on a clean `stop()`. `scripts/test_vm_engine_skip.sh` covers the
`vm` side; this file covers the write/remove/degrade half, entirely inside
`StateServer`.

Run:  python scripts/test_engine_runfile.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
import vori.state.server as server_mod  # noqa: E402
from vori.state.server import StateServer  # noqa: E402
from vori.storage import paths  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def _new_server(web: str, rt, relay, engine_marker: bool = True):
    return StateServer(rt, relay, port=0, web_root=web, engine_marker=engine_marker)


def main() -> int:
    print("\n\033[1mrun/engine.json (design.md §2.1, T4)\033[0m\n")

    home = tempfile.mkdtemp(prefix="vori-engine-runfile-")
    os.environ["VORI_HOME"] = home
    engine_json = paths.engine_json()

    # -- order: the file exists before the state server's socket binds -----
    # (mutation surface: moving _write_engine_file() to after
    # `self._httpd = ThreadingHTTPServer(...)` in StateServer.__init__)

    bind_order: list[bool] = []
    RealHTTPServer = server_mod.ThreadingHTTPServer

    class ProbeHTTPServer(RealHTTPServer):
        def __init__(self, *a, **kw):
            bind_order.append(engine_json.exists())
            super().__init__(*a, **kw)

    rt = runtime.Runtime()
    relay = Relay(rt)
    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")

        check(not engine_json.exists(),
              "no engine.json before any StateServer has ever booted")

        with patch.object(server_mod, "ThreadingHTTPServer", ProbeHTTPServer):
            srv = _new_server(web, rt, relay)
        check(bind_order == [True],
              "engine.json is already on disk the moment the socket binds "
              "(mutation: write it after constructing self._httpd instead "
              "of before)")

        # -- content shape ---------------------------------------------------

        with open(engine_json, encoding="utf-8") as f:
            recorded = json.load(f)
        check(recorded.get("pid") == os.getpid(),
              "pid is this process's real pid "
              "(mutation: write a placeholder or wrong pid)")
        check(recorded.get("boot") == srv._boot,
              "boot reuses StateServer's own self._boot — the same id a "
              "client's hello sees — never a second, freshly minted id "
              "(mutation: uuid.uuid4().hex a second time for the file)")
        check(isinstance(recorded.get("state"), str) and recorded["state"],
              "state is a non-empty string "
              "(mutation: drop the state key, or write an empty one)")
        check(set(recorded) == {"pid", "boot", "state"},
              "exactly the three fields the design names, nothing extra "
              "(mutation: leak an unrelated field into the file)")

        # -- removed on clean shutdown ---------------------------------------

        srv.stop()
        check(not engine_json.exists(),
              "stop() removes run/engine.json "
              "(mutation: drop the _remove_engine_file() call from stop())")

    relay.stop()
    rt.stop()

    # -- a stale file (a different pid, a different boot) is overwritten, --
    # -- never merged with or deferred to -----------------------------------

    engine_json.parent.mkdir(parents=True, exist_ok=True)
    with open(engine_json, "w", encoding="utf-8") as f:
        json.dump({"pid": 999999999, "boot": "not-this-process",
                  "state": "stale"}, f)

    rt2 = runtime.Runtime()
    relay2 = Relay(rt2)
    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")
        srv2 = _new_server(web, rt2, relay2)
        with open(engine_json, encoding="utf-8") as f:
            recorded2 = json.load(f)
        check(recorded2.get("pid") == os.getpid()
              and recorded2.get("boot") == srv2._boot,
              "a stale engine.json (someone else's pid and boot) is "
              "unconditionally overwritten on the next boot, never trusted "
              "or merged (mutation: skip the write when the file already "
              "exists)")
        srv2.stop()
    relay2.stop()
    rt2.stop()

    # -- degrade, never crash: a failed write is one log line, boot goes on -

    complaints: list[str] = []
    with patch.object(server_mod, "write_json_atomic",
                      side_effect=OSError("no such directory")):
        rt3 = runtime.Runtime()
        relay3 = Relay(rt3)
        with tempfile.TemporaryDirectory() as web:
            with open(os.path.join(web, "index.html"), "w") as f:
                f.write("<title>vori</title>")
            try:
                srv3 = _new_server(web, rt3, relay3)
                booted = True
            except OSError:
                booted = False
            check(booted,
                  "a failed engine.json write never stops the engine from "
                  "booting, even with no complain sink wired "
                  "(mutation: let the OSError propagate out of __init__ "
                  "instead of catching it)")
            if booted:
                srv3.stop()
        relay3.stop()
        rt3.stop()

    # same failure, this time with complain wired, to check the one-line log
    rt4 = runtime.Runtime()
    relay4 = Relay(rt4)
    with patch.object(server_mod, "write_json_atomic",
                      side_effect=OSError("no such directory")):
        with tempfile.TemporaryDirectory() as web:
            with open(os.path.join(web, "index.html"), "w") as f:
                f.write("<title>vori</title>")
            srv4 = StateServer(rt4, relay4, port=0, web_root=web,
                              complain=lambda m: complaints.append(m),
                              engine_marker=True)
            check(len(complaints) == 1,
                  "the failure reaches complain exactly once "
                  "(mutation: drop the try/except around write_json_atomic, "
                  "or complain more than once)")
            check(bool(complaints) and "engine.json" in complaints[0],
                  "the one line names run/engine.json, so it's "
                  "diagnosable from the log alone "
                  "(mutation: a generic or blank complain message)")
            srv4.stop()
    relay4.stop()
    rt4.stop()

    # -- engine_marker=False (default): test StateServers don't touch the file --

    rt5 = runtime.Runtime()
    relay5 = Relay(rt5)
    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>vori</title>")

        # Pre-populate with a file having a different pid
        engine_json.parent.mkdir(parents=True, exist_ok=True)
        original_content = {"pid": 999999999, "boot": "original-boot",
                           "state": "pre-existing"}
        with open(engine_json, "w", encoding="utf-8") as f:
            json.dump(original_content, f)

        # Create a StateServer with engine_marker=False (the default)
        # Built exactly as a test script would — no engine_marker at all —
        # so this pins the DEFAULT, not just the explicit False.
        srv5 = StateServer(rt5, relay5, port=0, web_root=web)

        # Verify the file wasn't touched
        with open(engine_json, encoding="utf-8") as f:
            after_construct = json.load(f)
        check(after_construct == original_content,
              "StateServer with engine_marker=False doesn't write to "
              "run/engine.json on construct "
              "(mutation: call _write_engine_file() when "
              "engine_marker=False)")

        # Stop and verify the file still wasn't touched
        srv5.stop()
        with open(engine_json, encoding="utf-8") as f:
            after_stop = json.load(f)
        check(after_stop == original_content,
              "StateServer with engine_marker=False doesn't remove "
              "run/engine.json on stop() "
              "(mutation: call _remove_engine_file() when "
              "engine_marker=False)")

    relay5.stop()
    rt5.stop()

    CFG.STATE_STORE = False
    os.environ.pop("VORI_HOME", None)

    n = 15
    print(f"\n  {n - len(FAILS)}/{n} passed"
          + (f" — \033[31m{len(FAILS)} FAILED\033[0m" if FAILS else "") + "\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
