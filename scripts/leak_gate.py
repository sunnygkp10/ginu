"""Find private history in text that is about to be published.

Two layers over every tracked text file:

  generic   -- rules kept here, which name nobody: a calendar date, a gendered
               pronoun or a quoted person in a comment, a pointer into a
               private notes folder, a real home path or mailbox.
  private   -- regexes kept OUTSIDE the repo, one per line, in the file that
               VORI_PRIVATE_TERMS names (default ~/.config/ginu/private-terms.txt).
               A hit is reported by position only; neither the term nor the
               line that matched is ever printed.

    python3 scripts/leak_gate.py                    # both layers
    python3 scripts/leak_gate.py --require-private  # refuse if there is no list
    python3 scripts/leak_gate.py --range main..x    # commit messages as well

Run the second form before publishing. A deliberate exception to a generic rule
goes in build/leak-allow.txt. The one exception to a private term is the
copyright holder's name as NOTICE prints it, in the files that must state it.
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import io
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ALLOW_FILE = Path("build") / "leak-allow.txt"
TERMS_ENV = "VORI_PRIVATE_TERMS"
TERMS_DEFAULT = Path("~/.config/ginu/private-terms.txt")

# Legal text, changelogs, lockfiles and third-party notices carry real dates
# and names on purpose, so the generic rules leave them alone.
GENERIC_SKIP = re.compile(
    r"(^|/)(LICENSE|NOTICE|CHANGELOG|THIRD_PARTY|uv\.lock$|pnpm-lock|Cargo\.lock"
    r"|runtime\.lock$)|(^|/)legal/|(^|/)licen[cs]es/|licence-exceptions|\.svg$")

# Where the copyright holder's name belongs.
COPYRIGHT_FILES = re.compile(
    r"^(?:LICENSE|NOTICE|README\.md|pyproject\.toml|(?:[\w-]+/)*"
    r"(?:package\.json|Cargo\.toml|tauri\.conf\.json))$")

_MON = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|"
        r"Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")

# Applied to comments and docstrings only. Code and test data need dates.
COMMENT_RULES: dict[str, re.Pattern] = {
    "date": re.compile(
        rf"\b20[2-9]\d-[01]\d-[0-3]\d(?![\dT])|\b[0-3]?\d(?:st|nd|rd|th)? {_MON}\b"
        rf"|\b{_MON} [0-3]?\d(?:st|nd|rd|th)?,? 20[2-9]\d\b"),
    "pronoun": re.compile(r"\b(?:he|him|his|himself|she|hers|herself)\b", re.I),
    "quote": re.compile(
        r"\b(?:user|owner|tester|friend)(?:'s)?,? (?:own )?"
        r"(?:said|says|wrote|complained|reported|words|ruling)\b[^.\n]{0,24}[\"“]"
        r"|\bverbatim from (?:the|their|my)\b.{0,20}\b(?:log|transcript)", re.I),
    "person": re.compile(r"\ba friend's\b|\bbeta testers?\b|\bfield report\b", re.I),
    "notes": re.compile(r"(?<![\w/])notes/[\w-]+\.md\b|~/\.vori/notes/[\w-]"),
}

# Applied to every line of every file.
ANY_RULES: dict[str, re.Pattern] = {
    "memory-id": re.compile(r"\bmem_01[0-9A-HJKMNP-TV-Z]{18,}"),
    "home-path": re.compile(
        r"/Users/(?!(?:alex|robin|nobody|reviewer|review|order-user|me|you|x|u|user|someone|example|runner|"
        r"Shared|dev|test|foo|name|admin|a|b)\b)[a-z][\w.-]+/"),
    "mailbox": re.compile(
        r"\b[\w.+-]+@(?:gmail|googlemail|outlook|hotmail|icloud|yahoo|proton|"
        r"protonmail|live)\.[a-z.]+\b", re.I),
}

_SLASH = {"ts", "tsx", "mts", "js", "mjs", "cjs", "jsx", "swift", "kt", "kts",
          "rs", "css", "h", "m", "mm", "c", "cc", "cpp", "astro"}
_HASH = {"sh", "yml", "yaml", "toml", "ps1", "cfg", "txt", ""}


def comment_lines(path: str, text: str) -> list[tuple[int, str]]:
    """The (line, text) pairs of `text` that are comment or docstring."""
    ext = path.rsplit("/", 1)[-1].rpartition(".")[2] if "." in path.rsplit("/", 1)[-1] else ""
    lines = text.split("\n")
    if ext == "py":
        out: dict[int, str] = {}
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT:
                    out[tok.start[0]] = tok.string
            for node in ast.walk(ast.parse(text)):
                body = getattr(node, "body", None)
                for stmt in body if isinstance(body, list) else ():
                    if (isinstance(stmt, ast.Expr)
                            and isinstance(stmt.value, ast.Constant)
                            and isinstance(stmt.value.value, str)):
                        for i in range(stmt.lineno, stmt.end_lineno + 1):
                            out[i] = lines[i - 1]
        except (SyntaxError, tokenize.TokenError):
            return list(enumerate(lines, 1))
        return sorted(out.items())
    found: list[tuple[int, str]] = []
    if ext in _SLASH:
        inside = False
        for i, line in enumerate(lines, 1):
            bare = line.lstrip()
            if inside:
                found.append((i, line))
                inside = "*/" not in line
            elif bare.startswith(("/*", "{/*")):
                found.append((i, line))
                inside = "*/" not in line
            elif bare.startswith("//"):
                found.append((i, line))
            elif m := re.search(r"\s//\s(.*)$", line):
                found.append((i, m.group(1)))
    elif ext in _HASH:
        found = [(i, ln) for i, ln in enumerate(lines, 1)
                 if ln.lstrip().startswith("#")]
    elif ext == "md":
        found = list(enumerate(lines, 1))
    return found


def allowed(repo: Path) -> list[tuple[str, str]]:
    """(glob, rule) pairs from the allow file; a rule of `*` covers all."""
    try:
        raw = (repo / ALLOW_FILE).read_text(encoding="utf-8")
    except OSError:
        return []
    rows = []
    for line in raw.split("\n"):
        parts = line.split("#", 1)[0].split()
        if len(parts) == 2:
            rows.append((parts[0], parts[1]))
    return rows


def tracked(repo: Path) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=repo,
                         capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def private_terms() -> list[re.Pattern] | None:
    """The owner's own list, or None when there isn't one."""
    named = os.environ.get(TERMS_ENV, "").strip()
    path = Path(named or TERMS_DEFAULT).expanduser()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        if named:
            raise SystemExit(f"{TERMS_ENV} names a file that cannot be read")
        return None
    pats = []
    for n, line in enumerate(raw.split("\n"), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            pats.append(re.compile(line, re.I))
        except re.error:
            raise SystemExit(f"private terms list, line {n}: not a valid regex") from None
    return pats


def copyright_name(repo: Path) -> str:
    """The holder's full name from NOTICE's copyright line, or ''."""
    try:
        notice = (repo / "NOTICE").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r"^Copyright \d{4} (\S.*)$", notice, re.M)
    return m.group(1).strip() if m else ""


def without(text: str, name: str) -> str:
    return text.replace(name, "") if name else text


def scan_text(path: str, text: str, *, allow: list[tuple[str, str]] = (),
              terms: list[re.Pattern] | None = None, holder: str = ""
              ) -> list[tuple[str, int | None, str]]:
    hits: list[tuple[str, int | None, str]] = []
    ok = {rule for glob, rule in allow if fnmatch.fnmatch(path, glob)}
    shown = without(text, holder) if COPYRIGHT_FILES.search(path) else text
    for n, pat in enumerate(terms or (), 1):
        if pat.search(path):
            hits.append((path, None, f"private term #{n} in the file name"))
        for i, line in enumerate(shown.split("\n"), 1):
            if pat.search(line):
                hits.append((path, i, f"private term #{n}"))
    if "*" in ok or GENERIC_SKIP.search(path):
        return hits
    rules = [(ANY_RULES, list(enumerate(text.split("\n"), 1))),
             (COMMENT_RULES, comment_lines(path, text))]
    for table, rows in rules:
        for name, pat in table.items():
            if name in ok:
                continue
            hits += [(path, i, f"private history ({name})")
                     for i, line in rows if pat.search(line)]
    return hits


def scan(repo: Path) -> list[tuple[str, int | None, str]]:
    """Both layers over every tracked text file; empty means clean."""
    allow, terms, hits = allowed(repo), private_terms(), []
    holder = copyright_name(repo)
    for rel in tracked(repo):
        try:
            data = (repo / rel).read_bytes()
        except OSError:
            continue
        if b"\0" in data:
            # Bytes still carry names; the prose rules mean nothing here.
            for n, pat in enumerate(terms or (), 1):
                if pat.search(rel) or pat.search(data.decode("latin-1")):
                    hits.append((rel, None, f"private term #{n}"))
            continue
        hits += scan_text(rel, data.decode("utf-8", "replace"),
                          allow=allow, terms=terms, holder=holder)
    return hits


def scan_messages(repo: Path, rev: str) -> list[tuple[str, int | None, str]]:
    """Commit messages, authors and dates-in-prose over a revision range."""
    log = subprocess.run(["git", "log", "--format=%h%x00%an%x00%ae%x00%B%x01", rev],
                         cwd=repo, capture_output=True, text=True, check=True).stdout
    terms, hits = private_terms() or [], []
    holder = copyright_name(repo)
    for entry in filter(None, (e.strip() for e in log.split("\x01"))):
        sha, author, mail, body = entry.split("\0", 3)
        blob = "\n".join((author, mail, without(body, holder)))
        hits += [(f"commit {sha}", None, f"private term #{n}")
                 for n, p in enumerate(terms, 1) if p.search(blob)]
        hits += [(f"commit {sha}", None, f"private history ({name})")
                 for name, p in {**COMMENT_RULES, **ANY_RULES}.items() if p.search(body)]
    return hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Refuse private history in tracked text.")
    ap.add_argument("--repo", type=Path, default=REPO_ROOT)
    ap.add_argument("--require-private", action="store_true",
                    help="fail when there is no private terms list")
    ap.add_argument("--range", default="", help="also scan these commits' messages")
    args = ap.parse_args(argv)
    terms = private_terms()
    if terms is None or (args.require_private and not terms):
        print(f"leak gate: no private terms list ({TERMS_ENV}); generic rules only",
              file=sys.stderr)
        if args.require_private:
            return 2
    hits = scan(args.repo)
    if args.range:
        hits += scan_messages(args.repo, args.range)
    for path, line, why in hits:
        print(f"{path}:{line}: {why}" if line else f"{path}: {why}")
    print(f"leak gate: {len(hits)} hit(s)" if hits else "leak gate: clean")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
