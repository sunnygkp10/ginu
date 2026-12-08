#!/usr/bin/env python3
"""Does the team-lane shell classifier read the line the shell will run?

Security fix plan H4. The audit showed the classifier could be talked past
by spelling: `git -C . push`, `env git push`, a newline before the push, a
Codex `/bin/zsh -lc "…"` wrapper. Every row in scripts/permission_corpus.py
is asserted here, and the refusal side is checked through a real
PermissionGate — that the ask parks, and that the owner's standing `shell`
and `outside` grants do not absorb a command whose name is only known at
run time.

    python scripts/test_permission_corpus.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from vori import permissions as P  # noqa: E402
from vori.config import CFG  # noqa: E402
import permission_corpus as corpus  # noqa: E402

FAILS: list[str] = []
# Not under a scratch root: `_throwaway` treats a workspace inside /tmp as
# real work, which would make every /tmp write in the corpus "outside".
WS = os.path.expanduser("~/.vori/worktrees/corpus-ws-does-not-exist")


def check(ok: bool, label: str) -> None:
    print(f"  {'\033[32m✓\033[0m' if ok else '\033[31m✗\033[0m'} {label}")
    if not ok:
        FAILS.append(label)


def rows(table, title):
    print(f"\n\033[1m{title}\033[0m\n")
    for cmd, want, cls, why in table:
        cmd = cmd.replace("{WS}", WS)
        d = P.classify("Bash", {"command": cmd}, WS)
        ok = d.tier == want and (cls is None or d.action_class == cls)
        shown = cmd.replace("\n", "⏎")[:48]
        check(ok, f"{want:>6} {str(cls):<15} {shown}"
              + (f"  — {why}" if why and ok else "")
              + ("" if ok else f"  (got {d.tier}/{d.action_class})"))


def gate_checks() -> None:
    print("\n\033[1mthe gate: opaque parks, and no grant absorbs it\033[0m\n")
    responses: list = []

    def respond(rid, allow, msg, inp):
        responses.append((rid, allow, msg, inp))

    with tempfile.TemporaryDirectory() as td:
        old_log = CFG.PERMISSIONS_LOG_PATH
        CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
        try:
            grants = P.Grants(path=os.path.join(td, "grants.toml"))
            for g in ("shell", "outside", "workspace-write", "commit"):
                grants.add(g)
            gate = P.PermissionGate(respond, WS, label="corpus", grants=grants)

            gate.handle("o1", "Bash", {"command": "$CMD push"})
            check(gate.pending is not None and not responses,
                  "an opaque command parks even with shell+outside granted")
            gate.resolve(False)

            check(not grants.add("opaque") and "opaque" in P.NON_GRANTABLE,
                  "opaque cannot be granted")
            with open(grants.path, "a") as fh:
                fh.write('\n')
            with open(grants.path) as fh:
                body = fh.read()
            with open(grants.path, "w") as fh:
                fh.write(body.replace('grants = [', 'grants = ["opaque", ', 1))
            check("opaque" in grants.active() and not grants.allows("opaque"),
                  "...and one typed into the file by hand is inert")
            gate.handle("o2", "Bash", {"command": '"$(echo git)" push'})
            check(gate.pending is not None,
                  "...so it still parks with that line in the file")
            gate.resolve(False)

            gate.handle("p1", "Bash",
                        {"command": '/bin/zsh -lc "git push origin main"',
                         "cwd": WS})
            check(gate.pending is not None
                  and gate.pending.decision.action_class == "push",
                  "a Codex-shaped push parks as a push")
            gate.resolve(False)

            gate.handle("s1", "Bash", {"command": "pnpm test"})
            check(responses[-1][:2] == ("s1", True) and gate.pending is None,
                  "ordinary work still answers inline under the grants")
        finally:
            CFG.PERMISSIONS_LOG_PATH = old_log


def path_checks() -> None:
    print("\n\033[1mstep 2: paths resolve where the command runs\033[0m\n")
    with tempfile.TemporaryDirectory() as td:
        ws = os.path.join(td, "ws")
        out = os.path.join(td, "out")
        os.makedirs(os.path.join(ws, "sub"))
        os.makedirs(out)
        os.symlink(out, os.path.join(ws, "link"))

        def c(cmd, cwd=None):
            inp = {"command": cmd}
            if cwd:
                inp["cwd"] = cwd
            d = P.classify("Bash", inp, ws)
            return d.tier, d.action_class

        check(c("printf x > link/f") == ("ask", "outside"),
              "a redirect through a symlink out of the worktree asks")
        check(c("rm link/f") == ("ask", "delete"),
              "rm under a symlinked parent outside asks as a delete")
        check(c("rm link") == ("notify", "workspace-write"),
              "...but rm of the link itself is in the worktree")
        check(c("echo x > ../escape.txt") == ("ask", "outside"),
              "`..` out of the worktree asks")
        check(c("echo x > sub/../ok.txt") == ("notify", "workspace-write"),
              "`..` that stays inside does not")
        check(c("rm x", cwd=out) == ("ask", "delete"),
              "a Codex cwd outside the worktree is where `rm x` lands")
        check(c("rm x", cwd=os.path.join(ws, "sub"))
              == ("notify", "workspace-write"),
              "...and a cwd inside it is fine")
        check(c("cd ../out && rm x") == ("ask", "delete"),
              "`cd` earlier on the line moves where `rm x` lands")
        check(c("cd sub && rm x")[0] == "notify",
              "...and a cd that stays inside does not ask")


def vault_checks() -> None:
    print("\n\033[1mstep 2: the vault refusal reads the same line\033[0m\n")
    vault = P._vault_roots()[0]
    vrel = os.path.relpath(vault, os.path.expanduser("~"))
    for cmd in corpus.VAULT:
        cmd = cmd.replace("{VREL}", vrel)
        check(P.vault_refusal("Bash", {"command": cmd}, WS) is not None,
              f"refused: {cmd[:60]}")
    for cmd in (f"cat ~/{vrel}/x", f"cp ~/{vrel}/x ./y",
                f"git -C ~/{vrel} log -1", f"grep -r x $HOME/{vrel}"):
        check(P.vault_refusal("Bash", {"command": cmd}, WS) is None,
              f"reading still passes: {cmd[:50]}")
    check(P.vault_refusal("Bash", {"command": "git commit -am x",
                                   "cwd": vault}, WS) is not None,
          "a commit whose cwd is the vault is refused")
    check(P.vault_refusal("Bash", {"command": f"cd {vault} && touch x"},
                          WS) is not None,
          "...and a relative write after cd into it")


def read_only_checks() -> None:
    print("\n\033[1mstep 3: a read-only role's shell only reads\033[0m\n")
    responses: list = []
    asks: list = []

    def respond(rid, allow, msg, inp):
        responses.append((rid, allow, msg, inp))

    with tempfile.TemporaryDirectory() as td:
        old_log = CFG.PERMISSIONS_LOG_PATH
        CFG.PERMISSIONS_LOG_PATH = os.path.join(td, "log.jsonl")
        try:
            grants = P.Grants(path=os.path.join(td, "grants.toml"))
            # Every grant the owner holds: a mandate is not a permission, so
            # none of them may let a read-only role write.
            for g in ("shell", "outside", "workspace-write", "commit",
                      "install"):
                grants.add(g)
            ro = P.PermissionGate(respond, WS, on_ask=asks.append,
                                  label="ro", grants=grants, read_only=True)
            for i, cmd in enumerate(corpus.READ_ONLY_ALLOWED):
                ro.handle(f"a{i}", "Bash", {"command": cmd})
                check(responses[-1][:2] == (f"a{i}", True)
                      and ro.pending is None,
                      f"reads: {cmd.replace(chr(10), '⏎')[:52]}")
            for i, cmd in enumerate(corpus.READ_ONLY_DENIED):
                ro.handle(f"d{i}", "Bash", {"command": cmd})
                last = responses[-1]
                check(last[:2] == (f"d{i}", False) and ro.pending is None
                      and not asks and "handover" in last[2],
                      f"denied, not asked: {cmd.replace(chr(10), '⏎')[:44]}")
            ro.handle("c1", "Bash", {"command": "touch x",
                                     "cwd": os.path.join(WS, "notes")})
            check(responses[-1][:2] == ("c1", False),
                  "a Codex cwd does not turn a write into a read")
            code = P.PermissionGate(respond, WS, label="code", grants=grants)
            code.handle("k1", "Bash", {"command": "python -m pytest -q"})
            check(responses[-1][:2] == ("k1", True),
                  "a code role's shell is untouched by the mandate")
        finally:
            CFG.PERMISSIONS_LOG_PATH = old_log


def main() -> int:
    rows(corpus.HOLES_STEP1, "step 1: the line is read the way the shell "
         "reads it")
    rows(corpus.HOLES_STEP2, "step 2: redirects, paths, find and curl")
    rows(corpus.SILENT, "ordinary lane work does not move")
    path_checks()
    vault_checks()
    read_only_checks()
    gate_checks()
    print(f"\n  {'all passed' if not FAILS else f'{len(FAILS)} FAILED'}\n")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
