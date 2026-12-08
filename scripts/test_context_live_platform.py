#!/usr/bin/env python3
"""The meter names the running process's model, not the configured one.
Bug (found on the Gemma engine switch, the bug is any engine switch, so this
uses Codex): clicking Settings > Engine > Codex stores `codex` as the session
platform at once, but the Claude bridge keeps running until the replacement is built.
`ContextMeter._model_key()` and the log row resolved the model with no
platform, so they followed the stored setting: Claude's 1M context window was
persisted under `that engine's model` in context-windows.json, and the log
labelled Claude turns as Codex.

The meter now resolves against the platform of the bridge that produced the
reading (`Reading.platform`).

  §1  stored platform = codex, reading from a Claude bridge reporting
      800k: the window is filed under Claude's model, nothing under Codex's.
  §2  the log row's "model" is Claude's model.
  §3  the threshold for that turn comes from Claude's window, not Codex's.
  §4  a reading from a Codex bridge is filed under Codex's model.

Run: python scripts/test_context_live_platform.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("VORI_CTX_LOG", "0")
_tmp = tempfile.TemporaryDirectory()
os.environ["VORI_HOME"] = _tmp.name

from vori import context, models                    # noqa: E402
from vori.config import CFG                         # noqa: E402

CFG.CTX_LOG = True
CFG.INCOGNITO = False

FAILS: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        FAILS.append(msg)


def main() -> int:
    # The user has just clicked Codex: the stored platform is codex,
    # while the process still talking is Claude's.
    models._resolve_platform = lambda engine: ("codex", False)
    claude_model = models.resolve(models.MAIN, platform="claude")
    codex_model = models.resolve(models.MAIN, platform="codex")
    check(claude_model != codex_model, "the two engines name different models")

    log = Path(_tmp.name) / "ctx.jsonl"
    m = context.ContextMeter(log_path=str(log))
    m.record(context.Reading(tokens=118_000, max_tokens=118_000,
                             context_window=800_000, platform="claude"))
    store = json.loads((Path(_tmp.name) / "context-windows.json").read_text())
    check(store.get(claude_model) == 800_000,
          f"Claude's window is filed under {claude_model!r}")
    check(codex_model not in store,
          f"nothing is filed under Codex's {codex_model!r}")
    row = json.loads(log.read_text().splitlines()[-1])
    check(row["model"] == claude_model, f"log row names {row['model']!r}")
    check(row["threshold"] == int(800_000 * float(CFG.CTXSWAP_SOFT_FRAC)),
          "threshold comes from Claude's window")

    m.record(context.Reading(tokens=5_000, max_tokens=5_000,
                             context_window=20_000, platform="codex"))
    store = json.loads((Path(_tmp.name) / "context-windows.json").read_text())
    check(store.get(codex_model) == 20_000,
          "a Codex bridge's reading is filed under Codex's model")
    check(store.get(claude_model) == 800_000, "Claude's entry is untouched")
    print("FAIL" if FAILS else "ok")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
