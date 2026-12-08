#!/usr/bin/env python3
"""The vault writer must never wait on itself.

`write_sync` called ON the writer's loop thread (the ClaudeMCP post-commit
hook -> reconcile -> adopt -> create_integration) used to block until the
30s timeout. Boot with 3 un-adopted MCP servers in a fake claude.json hit it
on any machine with 2+. Guards:
  - boot with 3 un-adopted servers finishes fast and adopts all three
  - write_sync from the loop thread refuses loudly (RuntimeError), no hang

Run:  python scripts/test_vault_writer_reentry.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FAILED = 0


def check(name, ok, detail=""):
    global FAILED
    print(f"  {'ok' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED += 1


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        cj = os.path.join(tmp, "fake-claude.json")
        with open(cj, "w") as f:
            json.dump({"mcpServers": {
                n: {"type": "stdio", "command": "/bin/echo", "args": [n]}
                for n in ("alpha", "bravo", "charlie")}}, f)
        os.environ["VORI_CLAUDE_JSON"] = cj
        for k in ("VORI_CLAUDE_DESKTOP_CONFIG", "VORI_CURSOR_MCP_CONFIG",
                  "VORI_WINDSURF_MCP_CONFIG"):
            os.environ.setdefault(k, os.path.join(tmp, "absent.json"))

        from vori.extensions import integrations
        from vori.memory.system import MemorySystem

        class Enc:
            def encode(self, texts):
                import numpy as np
                return np.ones((len(texts), 4)) / 2.0

        print("boot with 3 un-adopted MCP servers")
        t0 = time.monotonic()
        sys_ = MemorySystem.boot(model=lambda p: "{}", encoder=Enc(),
                                 model_name="fake", skip_lock=True)
        took = time.monotonic() - t0
        check("boot returns promptly", took < 15, f"{took:.1f}s")
        # the deferred pass runs on its own thread; give it a bounded wait
        deadline = time.monotonic() + 15
        names = set()
        while time.monotonic() < deadline:
            names = {r.get("name") or r.get("slug") for r in
                     integrations.list_integrations()
                     if r.get("integration_kind") == integrations.MCP}
            if len(names) >= 3:
                break
            time.sleep(0.1)
        check("all three servers adopted", len(names) >= 3, str(names))
        check("no boot problems", not sys_.claude_mcp.problems,
              str(sys_.claude_mcp.problems))

        print("write_sync on the loop thread")
        w = sys_.writer
        box = {}

        async def on_loop():
            try:
                w.write_sync([("notes/x.md", "x")], actor="t", timeout=3)
                box["r"] = "returned"
            except RuntimeError as e:
                box["r"] = "refused"
            except Exception as e:
                box["r"] = f"other:{type(e).__name__}"

        import asyncio
        fut = asyncio.run_coroutine_threadsafe(on_loop(), w._ensure_loop())
        try:
            fut.result(timeout=8)
        except Exception as e:
            box["r"] = f"hung:{type(e).__name__}"
        check("refuses loudly instead of hanging", box.get("r") == "refused",
              str(box))
    print("FAILED" if FAILED else "ALL PASS")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
