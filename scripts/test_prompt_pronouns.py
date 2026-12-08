"""No gendered pronoun for the user in any model-facing text that ships.
Walks every string constant under vori/ (docstrings excluded -- the build
strips them, so they never ship) and fails on the user/them/their/themselves. The two
allowed survivors are regexes that *recognise* those words rather than say
them: the person-word regex in memory/scope_policy.py, and runtime_prompt.py's
guard, which refuses a rule like "the user's yes is enough" whoever wrote it.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRONOUN = re.compile(r"\b(?:he|him|his|himself)\b", re.I)
ALLOWED = {"vori/memory/scope_policy.py"}
# One pattern, not a file (matched as a fragment, since adjacent literals
# join into one constant): the rest of runtime_prompt.py (the starter rules)
# is model-facing and stays under the check.
ALLOWED_STRINGS = {("vori/runtime_prompt.py", r"|\b(my|a|their|his|her|the user'?s?) yes\b|\bsays? yes\b")}
SKIP_PARTS = {"web", "test", "tests", "docs", "docs_seed"}


def hits() -> list[str]:
    out: list[str] = []
    for path in sorted((ROOT / "vori").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in ALLOWED or SKIP_PARTS & set(path.parts) or path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text())
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and n.body and isinstance(n.body[0], ast.Expr)
                and isinstance(n.body[0].value, ast.Constant)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                if any(rel == f and frag in n.value for f, frag in ALLOWED_STRINGS):
                    continue
                m = PRONOUN.search(n.value)
                if m:
                    out.append(f"{rel}:{n.lineno}: {n.value[max(0, m.start()-30):m.end()+30]!r}")
    return out


def main() -> int:
    found = hits()
    for h in found:
        print("  FAIL", h)
    print("FAILED" if found else "all ok")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
