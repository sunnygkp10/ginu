"""Shell step 10 — a real backend for `LiveTerm.tsx` to attach to.

Not a fixture and not a second implementation of the wire protocol: this
boots the REAL `vori/shell/manager.py`, `registry.py` and `tmux.py` behind
the REAL `state/server.py` binary transport (steps 5-7, already merged),
and wires the three client acts step 8 will register from `session.py`
once it lands. `session.py` itself is untouched — step 10 is frontend-only,
so this script is the stand-in for the wiring that step 8 owns, exactly the
way `test_shell_manager.py`'s `FakeClient` stands in for the browser end.

One shell is seeded at the fixed id `demo`, matching
`src/screens/shell/LiveTermScratch.tsx`'s hardcoded id, running the login
shell — `claude` is launched by typing it in, same as the spike.

Listens on 8765 by default so vite's dev-server proxy
(`vori-web/vite.config.ts`) reaches it from
http://localhost:5173/shell-live-scratch unchanged. Pass a different port
(and point a vite instance's proxy at it) to run alongside a real vori
session already holding 8765.

    python scripts/shell_live_verify.py [port]
"""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori.state import runtime  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402
from vori.shell import registry as reg_mod  # noqa: E402
from vori.shell import tmux  # noqa: E402
from vori.shell.manager import ShellManager  # noqa: E402

SHELL_ID = "demo"
SLUG = "demo"


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    pre = tmux.preflight()
    if not pre.ok:
        print(f"tmux unavailable: {pre.hint}")
        return 1
    print(f"tmux {pre.version}")

    runtime.reset()
    rt = runtime.get()
    relay = Relay(rt)

    reg_path = os.path.join(tempfile.gettempdir(), "vori-shell-verify.json")
    reg = reg_mod.Registry(path=reg_path)
    reg.shells = [r for r in reg.shells if r.id != SHELL_ID]  # rerun-clean

    if not tmux.has_session(SLUG):
        tmux.new_session(SLUG, cols=100, rows=30, cwd=os.path.expanduser("~"))
    rec = reg_mod.ShellRecord(
        id=SHELL_ID, name="demo", tmux_session=tmux.session_name(SLUG),
        cwd=os.path.expanduser("~"),
    )
    reg.shells.append(rec)
    reg._save()  # noqa: SLF001 — this script owns the file, nothing else does

    mgr = ShellManager(registry=reg, complain=lambda m: print(f"[shell] {m}"))
    mgr.sync()

    with tempfile.TemporaryDirectory() as web:
        with open(os.path.join(web, "index.html"), "w") as f:
            f.write("<title>shell verify — not the real app</title>")
        srv = StateServer(rt, relay, port=port, web_root=web,
                          complain=lambda m: print(f"[state] {m}"))

        srv.register_client_act(
            "shell.attach",
            lambda client, p: mgr.attach(client, p.get("id"), p.get("cols"), p.get("rows")))
        srv.register_client_act(
            "shell.detach",
            lambda client, p: mgr.detach(client, p.get("id")))
        srv.register_client_act(
            "shell.resize",
            lambda client, p: mgr.resize(client, p.get("id"), p.get("cols"), p.get("rows")))
        srv.register_binary_handler(
            lambda client, kind, shell_id, payload: mgr.on_binary(client, kind, shell_id, payload))
        srv.register_client_gone(lambda client: mgr.detach_all(client))

        print(f"shell {SHELL_ID!r} is tmux session {tmux.session_name(SLUG)!r}")
        print(f"serving on http://127.0.0.1:{srv.port}/  (vite proxies /ws here)")
        print("open http://localhost:5173/shell-live-scratch — Ctrl+C to stop")
        try:
            srv._thread.join()  # noqa: SLF001 — this script's whole job is to block
        except KeyboardInterrupt:
            pass
        finally:
            mgr.shutdown()
            srv.stop()
            relay.stop()

    return 0


if __name__ == "__main__":
    sys.exit(main())
