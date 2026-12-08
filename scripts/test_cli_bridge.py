#!/usr/bin/env python3
"""A missing engine CLI must refuse by name, not crash (cloud install test, finding 3).

On a fresh machine — the cloud install test's own Linux box, and any
Windows box the same way — `claude` (or whichever CLI a bridge shells out
to) genuinely isn't installed yet. Before this fix, `ClaudeBridge.start()`'s
`subprocess.Popen` raised a bare `FileNotFoundError` straight through
`session.run()` to the top of the process: a raw traceback with no mention
of what's missing or how to install it. `start()` now catches exactly that
and raises `EngineNotFound`, carrying a sentence naming the binary and (for
a CLI `vori/cli_discovery.py` knows) the install command — the same one the
onboarding screen already shows.

Run:  .venv/bin/python scripts/test_cli_bridge.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import cli_bridge  # noqa: E402
from vori.config import CFG  # noqa: E402

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def raises(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc as e:
        return True, str(e)
    except Exception as e:
        return False, f"raised {type(e).__name__}: {e}"
    return False, "did not raise"


# -- the message, standalone: a known CLI gets its install hint --------------

known = cli_bridge._missing_engine_message(CFG.CLAUDE_BIN)
check("names the missing binary", CFG.CLAUDE_BIN in known, known)
check("carries the same install command the onboarding screen shows",
      "https://claude.ai/install" in known, known)

unknown = cli_bridge._missing_engine_message("some-binary-nobody-registered")
check("an unrecognised binary still gets a plain sentence, not a crash",
      "some-binary-nobody-registered" in unknown, unknown)
check("...with no install hint invented for a CLI vori doesn't know",
      "Install it with" not in unknown, unknown)

# -- the real path: start() on a bridge whose CLI isn't on this machine ------

_orig_bin = CFG.CLAUDE_BIN
try:
    CFG.CLAUDE_BIN = "vori-test-nonexistent-cli-xyz"
    bridge = cli_bridge.ClaudeBridge(on_text=lambda t: None)
    ok, msg = raises(cli_bridge.EngineNotFound, bridge.start)
    check("start() raises EngineNotFound instead of a bare FileNotFoundError "
          "(failure path)", ok, msg)
    check("...naming the binary it tried to launch",
          "vori-test-nonexistent-cli-xyz" in msg, msg)
    check("...and the install command for it",
          "https://claude.ai/install" in msg, msg)
    check("...and the process never actually spawned", bridge.proc is None)
finally:
    CFG.CLAUDE_BIN = _orig_bin

# A real, resolvable command must start clean — this only catches the
# specific case of a missing executable, never a legitimate spawn.
_orig_bin = CFG.CLAUDE_BIN
try:
    CFG.CLAUDE_BIN = sys.executable  # always exists; never "claude" itself
    bridge2 = cli_bridge.ClaudeBridge(on_text=lambda t: None)
    try:
        bridge2.start()
        check("a resolvable binary starts without EngineNotFound",
              bridge2.proc is not None)
    finally:
        bridge2.stop(grace=1.0)
finally:
    CFG.CLAUDE_BIN = _orig_bin


def main() -> int:
    failed = _results.count(False)
    print(f"\n{len(_results) - failed}/{len(_results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
