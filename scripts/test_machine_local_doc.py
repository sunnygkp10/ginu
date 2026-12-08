#!/usr/bin/env python3
"""ON-30 — `docs/machine-local-state.md` cannot drift behind the code.

The doc claims to hold one row per file vori writes under the vori home
outside the vault. A claim like that decays the first time someone adds a
path and forgets the table, and a stale answer to "what is on my machine"
is worse than none — so this walks the two places a machine-local path can
come from and fails when the table has not heard of one:

  1. every function in `vori/storage/paths.py`, called with a placeholder
     for any required argument;
  2. every `CFG.*_PATH` / `CFG.*_DIR` default that lands under the home.

It does **not** check the other direction. Several legitimate rows
(`voice.json`, `worker_cap.json`, `runtime.json`, `tts-cache/`) are
written by modules that build their path inline, so a row with no
generator is not evidence of a stale row.

    python scripts/test_machine_local_doc.py
"""
from __future__ import annotations

import inspect
import os
import pathlib
import re
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DOC = ROOT / "docs" / "machine-local-state.md"

FAILS: list[str] = []


def check(ok: bool, what: str) -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}")
    if not ok:
        FAILS.append(what)


def _doc_paths(text: str) -> set[str]:
    """The first column of every table row, as a bare relative path.

    A cell may name the CFG setting beside the path — ``` `state/`
    (`CFG.STATE_DIR`) ``` — so only the first backticked token counts.
    """
    out: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|") or line.startswith("|---"):
            continue
        cell = line.split("|")[1].strip()
        m = re.search(r"`([^`]+)`", cell)
        if not m:
            continue
        out.add(m.group(1).strip().rstrip("/"))
    return out


def _normalise(p: str, home: str) -> str | None:
    """A path under `home` as a home-relative string, else None."""
    p = os.path.abspath(os.path.expanduser(p))
    home = os.path.abspath(home)
    if p == home:
        return None                      # the home itself is not a row
    if not p.startswith(home + os.sep):
        return None                      # outside the home: not ours to list
    rel = p[len(home) + 1:]
    # The parameterised paths (`workflow_vars_json(slug)`) are documented
    # with a placeholder segment, not with whatever the probe passed in.
    return rel.replace("__PROBE__", "<slug>") if "__PROBE__" in rel else rel


def _from_paths_module(home: str) -> dict[str, str]:
    from vori.storage import paths

    found: dict[str, str] = {}
    for name, fn in inspect.getmembers(paths, inspect.isfunction):
        if name.startswith("_"):
            continue
        sig = inspect.signature(fn)
        args = ["__PROBE__" for p in sig.parameters.values()
                if p.default is inspect.Parameter.empty]
        try:
            value = fn(*args)
        except Exception:                # noqa: BLE001 — a probe, not a call site
            continue
        rel = _normalise(str(value), home)
        if rel:
            found[rel] = f"paths.{name}()"
    return found


def _from_config(home: str) -> dict[str, str]:
    from vori.config import CFG

    found: dict[str, str] = {}
    for name in dir(CFG):
        if not (name.endswith("_PATH") or name.endswith("_DIR")):
            continue
        value = getattr(CFG, name, None)
        if not isinstance(value, str) or not value:
            continue
        rel = _normalise(value, home)
        if rel:
            found[rel] = f"CFG.{name}"
    return found


def _covered(rel: str, documented: set[str]) -> bool:
    """A row covers a path when it names the path, or names a directory the
    path sits under — `workflows/runs/<x>.json` is covered by a row for
    `workflows/runs/<run_id>.json` only if the placeholders match, but
    `cache/embeddings` is covered by the `cache/` row."""
    rel = rel.rstrip("/")
    if rel in documented:
        return True
    # placeholder-insensitive: <slug>, <run_id>, <name> all stand for "one
    # of these per thing", and the doc picks whichever word reads best.
    blurred = re.sub(r"<[^>]+>", "<>", rel)
    if any(re.sub(r"<[^>]+>", "<>", d) == blurred for d in documented):
        return True
    parts = rel.split(os.sep)
    return any(os.sep.join(parts[:i]) in documented
               for i in range(1, len(parts)))


def main() -> int:
    print("\n\033[1mthe machine-local table (ON-30)\033[0m\n")

    check(DOC.exists(), f"{DOC.relative_to(ROOT)} exists")
    if not DOC.exists():
        return 1
    text = DOC.read_text()
    documented = _doc_paths(text)
    check(len(documented) >= 20,
          f"the table has rows ({len(documented)} paths)")
    for column in ("owner module", "absence means", "purge class"):
        check(column in text, f"the table declares its {column!r} column")

    # A scratch home, so the probe describes the code rather than whatever
    # this developer's real ~/.vori happens to contain.
    with tempfile.TemporaryDirectory() as home:
        os.environ["VORI_HOME"] = home
        for mod in [m for m in list(sys.modules) if m.startswith("vori")]:
            del sys.modules[mod]
        generated = {**_from_paths_module(home), **_from_config(home)}

    check(bool(generated), "the probe found machine-local paths at all")
    missing = sorted((rel, src) for rel, src in generated.items()
                     if not _covered(rel, documented))
    for rel, src in missing:
        check(False, f"{rel} ({src}) is not in the table")
    if missing:
        # Naming the path is not enough on its own: the next person still
        # has to work out where the row goes and what belongs in it, and
        # that guess is how a row lands with a made-up purge class. Print
        # the row instead, one per miss, ready to be filled in.
        print(f"\n  add one row per path above to {DOC.relative_to(ROOT)}, "
              f"under whichever section it belongs to:\n")
        for rel, _src in missing:
            print(f"    | `{rel}` | `<owner module>` | <what it means when "
                  f"the file is not there> | <its class in vori/purge.py, "
                  f"or `undeclared`> |")
        print("\n  A trailing `/` marks a directory and is ignored when "
              "matching; a row\n  for a directory also covers everything "
              "under it.")
    if not missing:
        check(True, f"every generated path is documented "
                    f"({len(generated)} checked)")

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
