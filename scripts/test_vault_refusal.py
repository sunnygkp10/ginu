#!/usr/bin/env python3
"""No lane writes the vault (workspace-boundaries D3a) — memory is readable
but never writable, and no standing grant reaches it.

    python scripts/test_vault_refusal.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import permissions as P  # noqa: E402
from vori.config import CFG  # noqa: E402
from vori.storage import paths  # noqa: E402

FAILS: list[str] = []


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


def main() -> int:
    td = tempfile.mkdtemp()
    os.environ["VORI_HOME"] = os.path.join(td, "home")
    ws = os.path.join(td, "ws")
    os.makedirs(ws)
    v = str(paths.vault())
    note = f"{v}/memory/a.md"
    CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
    grants = P.Grants(path=os.path.join(td, "grants.toml"))
    for c in ("outside", "workspace-write", "delete", "shell"):
        grants.add(c)

    responses: list[tuple] = []
    gate = P.PermissionGate(lambda rid, allow, msg, inp:
                            responses.append((rid, allow, msg)),
                            ws, on_ask=lambda d: None, label="t",
                            grants=grants)

    print("\n\033[1mwrites under the vault are denied, grants or not\033[0m\n")
    writes = [
        ("Edit", {"file_path": note}),
        ("Write", {"file_path": note}),
        ("NotebookEdit", {"notebook_path": f"{v}/n.ipynb"}),
        ("Bash", {"command": f"echo x > {note}"}),
        ("Bash", {"command": f"echo x >> {note}"}),
        ("Bash", {"command": f"cp {ws}/a {v}/memory/a"}),
        ("Bash", {"command": f"rm {note}"}),
        ("Bash", {"command": f"sed -i s/a/b/ {note}"}),
        ("Bash", {"command": f"cat x | tee {note}"}),
        ("Bash", {"command": f"git -C {v} commit -am x"}),
        ("Bash", {"command": f"python -c \"open('{note}','w').write('x')\""}),
        ("Bash", {"command": f"ls && mv {note} {ws}/"}),
    ]
    for i, (tool, inp) in enumerate(writes):
        label = f"{tool}: {str(list(inp.values())[0])[:55]}"
        gate.handle(f"w{i}", tool, inp)
        r = responses[-1]
        check(r[0] == f"w{i}" and r[1] is False and "memory" in r[2]
              and gate.pending is None, f"denied, names memory — {label}")

    print("\n\033[1mreads stay free\033[0m\n")
    for i, (tool, inp) in enumerate([
        ("Read", {"file_path": note}),
        ("Grep", {"pattern": "x", "path": v}),
        ("Bash", {"command": f"cat {note}"}),
        ("Bash", {"command": f"ls {v} | head"}),
        ("Bash", {"command": f"git -C {v} log --oneline"}),
        ("Bash", {"command": f"grep -r foo {v}"}),
        ("Bash", {"command": f"cp {note} {ws}/copy.md"}),
    ]):
        check(P.vault_refusal(tool, inp, ws) is None,
              f"not refused: {tool} {str(list(inp.values())[0])[:50]}")
        gate.handle(f"r{i}", tool, inp)
        denied = responses[-1][0] == f"r{i}" and responses[-1][1] is False
        check(not denied, f"gate does not deny: {tool}")
        if gate.pending is not None:
            gate.resolve(True)

    print("\n\033[1mthe rest is untouched\033[0m\n")
    check(P.vault_refusal("Write", {"file_path": f"{ws}/x.md"}, ws) is None,
          "a workspace write is not refused")
    check(P.vault_refusal("Write", {"file_path": f"{v}-other/x.md"}, ws)
          is None, "a sibling that only shares the prefix is not refused")

    print("\n\033[1mmemory is not grantable\033[0m\n")
    check("memory" in P.NON_GRANTABLE and "memory" not in P.GRANTABLE,
          "memory is on the not-grantable list, not GRANTABLE")

    print(f"\n  {'FAILED ' + str(len(FAILS)) if FAILS else 'all passed'}\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
