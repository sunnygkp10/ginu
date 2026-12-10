"""Read a shell command line the way the shell will, closely enough to classify it.

Security fix plan H4, step 1. The permission classifier used to cut a command
on `&& || ; |` with a regex — inside quotes too, and never on a newline or a
single `&` — and then `shlex.split` each piece. So `echo hi⏎git push` was one
harmless `echo`, `python -c 'a; b'` was two unparseable halves, and every
Codex command (`/bin/zsh -lc "…"`) was judged by its wrapper.

This is not a shell parser and does not try to be one. It does the few things
classification needs, and refuses (`Unparseable`) rather than guesses:

  - splits commands on `&& || ; ;; | |& &`, newline, and `( )`, but only
    outside quotes;
  - removes quotes, honours backslash escapes and line continuations;
  - separates redirections (`> >> >| &> &>> 2> < << <<< …`) from words and
    keeps their targets; skips here-document bodies, which are data;
  - records every `$( )`, backtick, `<( )` and `>( )` body, because those run;
  - fills in $HOME and $TMPDIR (the two spellings lanes use for real paths),
    and marks any other expansion, so a caller can tell "a word" from "a word
    only known at run time".

Nothing here executes anything or touches the filesystem.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is open source under the Apache License "
    "2.0 (Apache-2.0; see LICENSE and NOTICE). The licence gives no right to "
    "the Ginu name or logo. To work on Ginu, use a source checkout, not the "
    "installed app."
)

# Variables filled in from the environment instead of being treated as
# unknowable. Kept to the two that name real places lanes write to.
KNOWN_VARS = ("HOME", "TMPDIR")

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_REDIR_OPS = ("&>>", "&>", "<<<", "<<-", ">>", ">|", ">&", "<<", "<>", "<&",
              ">", "<")
# Output redirections — the ones that write their target.
WRITE_OPS = frozenset({">", ">>", ">|", "&>", "&>>", ">&", "<>"})


class Unparseable(ValueError):
    """Quoting or nesting this reader cannot close. Never guess past it."""


@dataclass
class Word:
    text: str                  # quotes removed, known variables filled in
    expands: bool = False      # something in it is only known at run time
    quoted: bool = False       # any part of it was quoted or escaped
    substituted: bool = False  # a known variable was filled in
    globs: bool = False        # the shell may expand it into other words


@dataclass
class Command:
    words: list[Word] = field(default_factory=list)
    # (operator, target). Descriptor duplications (`2>&1`, `>&-`) are dropped.
    redirects: list[tuple[str, Word]] = field(default_factory=list)
    # Bodies of $( ), backticks, <( ) and >( ) — commands that also run.
    subs: list[str] = field(default_factory=list)


class _Builder:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.expands = False
        self.quoted = False
        self.substituted = False
        self.globs = False

    def word(self) -> Word:
        return Word("".join(self.parts), self.expands, self.quoted,
                    self.substituted, self.globs)


_HEREDOC_START = re.compile(r"<<(-?)\s*(['\"]?)([A-Za-z0-9_.-]+)\2")


def _skip_bodies(src: str, i: int, pending: list[tuple[str, bool]]) -> int:
    """`src[i]` starts the line after one or more `<<DELIM`s: the index just
    past the last body's terminator line."""
    for delim, strip in pending:
        while i < len(src):
            e = src.find("\n", i)
            line = src[i:] if e < 0 else src[i:e]
            i = len(src) if e < 0 else e + 1
            if (line.lstrip("\t") if strip else line) == delim:
                break
    return i


def _close_paren(src: str, j: int) -> int:
    """Index of the `)` closing an already-open `(` that began before `j`.

    Here-document bodies are stepped over unread: the standard
    `git commit -m "$(cat <<'EOF' … EOF)"` message is prose, full of
    apostrophes and parentheses that are not syntax."""
    depth = 1
    n = len(src)
    pending: list[tuple[str, bool]] = []
    while j < n:
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == "\n" and pending:
            j = _skip_bodies(src, j + 1, pending)
            pending = []
            continue
        if src.startswith("<<", j) and not src.startswith("<<<", j):
            m = _HEREDOC_START.match(src, j)
            if m:
                pending.append((m.group(3), m.group(1) == "-"))
                j = m.end()
                continue
        if c == "'":
            k = src.find("'", j + 1)
            if k < 0:
                raise Unparseable("unclosed ' inside $( )")
            j = k + 1
            continue
        if c == '"':
            j = _close_dquote(src, j + 1) + 1
            continue
        if c == "`":
            k = _close_backtick(src, j + 1)
            j = k + 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    raise Unparseable("unclosed (")


def _close_dquote(src: str, j: int) -> int:
    n = len(src)
    while j < n:
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == '"':
            return j
        if c == "$" and src.startswith("$(", j):
            j = _close_paren(src, j + 2) + 1
            continue
        if c == "`":
            j = _close_backtick(src, j + 1) + 1
            continue
        j += 1
    raise Unparseable('unclosed "')


def _close_backtick(src: str, j: int) -> int:
    n = len(src)
    while j < n:
        if src[j] == "\\":
            j += 2
            continue
        if src[j] == "`":
            return j
        j += 1
    raise Unparseable("unclosed `")


def _close_brace(src: str, j: int) -> int:
    depth = 1
    n = len(src)
    while j < n:
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    raise Unparseable("unclosed ${")


def _dollar(src: str, i: int, b: _Builder, cmd: Command,
            in_dquote: bool) -> int:
    """Consume an expansion starting at src[i] == '$'. Returns the new index."""
    n = len(src)
    nxt = src[i + 1] if i + 1 < n else ""
    if src.startswith("$((", i):
        # Arithmetic. It cannot run a command unless it nests one, which
        # `_close_paren` would still find as text — so record it as unknown.
        j = _close_paren(src, i + 3)            # closes the inner (
        end = j + 2 if src.startswith("))", j) else j + 1
        b.parts.append(src[i:end])
        b.expands = True
        return end
    if nxt == "(":
        j = _close_paren(src, i + 2)
        cmd.subs.append(src[i + 2:j])
        b.parts.append(src[i:j + 1])
        b.expands = True
        return j + 1
    if nxt == "{":
        j = _close_brace(src, i + 2)
        inner = src[i + 2:j]
        val = os.environ.get(inner) if inner in KNOWN_VARS else None
        if val:
            b.parts.append(val)
            b.substituted = True
        else:
            b.parts.append(src[i:j + 1])
            b.expands = True
            for m in re.finditer(r"\$\(", inner):
                try:
                    k = _close_paren(inner, m.end())
                    cmd.subs.append(inner[m.end():k])
                except Unparseable:
                    pass
        return j + 1
    if nxt == "'" and not in_dquote:
        # $'…' — ANSI-C quoting. Escapes are kept as written, so a word that
        # has one is not the word the shell will see.
        j = i + 2
        while j < n and src[j] != "'":
            j += 2 if src[j] == "\\" else 1
        if j >= n:
            raise Unparseable("unclosed $'")
        b.parts.append(src[i + 2:j])
        b.quoted = True
        b.expands = b.expands or "\\" in src[i + 2:j]
        return j + 1
    m = _NAME.match(src, i + 1)
    if m:
        name = m.group(0)
        val = os.environ.get(name) if name in KNOWN_VARS else None
        if val:
            b.parts.append(val)
            b.substituted = True
        else:
            b.parts.append(src[i:m.end()])
            b.expands = True
        return m.end()
    if nxt and nxt in "?$!@*#-0123456789":
        b.parts.append(src[i:i + 2])
        b.expands = True
        return i + 2
    b.parts.append("$")
    return i + 1


def _heredoc_subs(body: str) -> list[str]:
    """Command substitutions in an unquoted here-document body — they run."""
    out: list[str] = []
    for m in re.finditer(r"\$\(|`", body):
        try:
            if m.group(0) == "`":
                k = _close_backtick(body, m.end())
            else:
                k = _close_paren(body, m.end())
            out.append(body[m.end():k])
        except Unparseable:
            pass
    return out


def lex(src: str) -> list[Command]:
    """Every simple command in `src`, in order. Raises Unparseable."""
    cmds: list[Command] = []
    cur = Command()
    b: _Builder | None = None
    pending: str | None = None              # a redirect waiting for its target
    heredocs: list[tuple[str, bool, bool]] = []   # (delimiter, strip tabs, quoted)
    i, n = 0, len(src)

    def flush() -> None:
        nonlocal b, pending
        if b is None:
            return
        w = b.word()
        b = None
        if pending is None:
            cur.words.append(w)
            return
        op, pending = pending, None
        if op in ("<<", "<<-"):
            heredocs.append((w.text, op == "<<-", w.quoted))
        elif op in (">&", "<&") and (w.text.isdigit() or w.text == "-"):
            pass                                # 2>&1, >&- : not a file
        else:
            cur.redirects.append((op, w))

    def end() -> None:
        nonlocal cur
        flush()
        if pending is not None:
            raise Unparseable(f"{pending} with no target")
        if cur.words or cur.redirects or cur.subs:
            cmds.append(cur)
        cur = Command()

    def in_test() -> bool:
        # Inside `[[ … ]]`, < and > compare strings; they redirect nothing.
        return bool(cur.words) and cur.words[0].text == "[[" and \
            not any(w.text == "]]" for w in cur.words)

    while i < n:
        c = src[i]
        if c in " \t\r":
            flush()
            i += 1
            continue
        if c == "\\":
            if src.startswith("\\\n", i):
                i += 2
                continue
            b = b or _Builder()
            b.parts.append(src[i + 1] if i + 1 < n else "\\")
            b.quoted = True
            i += 2
            continue
        if c == "\n":
            end()
            i += 1
            for delim, strip, quoted in heredocs:
                body: list[str] = []
                while i < n:
                    k = src.find("\n", i)
                    line = src[i:] if k < 0 else src[i:k]
                    i = n if k < 0 else k + 1
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
                    body.append(line)
                if not quoted and cmds:
                    cmds[-1].subs.extend(_heredoc_subs("\n".join(body)))
            heredocs = []
            continue
        if c == "#" and b is None:
            k = src.find("\n", i)
            i = n if k < 0 else k
            continue
        if c == "'":
            k = src.find("'", i + 1)
            if k < 0:
                raise Unparseable("unclosed '")
            b = b or _Builder()
            b.parts.append(src[i + 1:k])
            b.quoted = True
            i = k + 1
            continue
        if c == '"':
            b = b or _Builder()
            b.quoted = True
            j = i + 1
            while True:
                if j >= n:
                    raise Unparseable('unclosed "')
                ch = src[j]
                if ch == '"':
                    break
                if ch == "\\" and j + 1 < n and src[j + 1] in '$`"\\\n':
                    if src[j + 1] != "\n":
                        b.parts.append(src[j + 1])
                    j += 2
                    continue
                if ch == "$":
                    j = _dollar(src, j, b, cur, True)
                    continue
                if ch == "`":
                    k = _close_backtick(src, j + 1)
                    cur.subs.append(src[j + 1:k])
                    b.parts.append(src[j:k + 1])
                    b.expands = True
                    j = k + 1
                    continue
                b.parts.append(ch)
                j += 1
            i = j + 1
            continue
        if c == "$":
            b = b or _Builder()
            i = _dollar(src, i, b, cur, False)
            continue
        if c == "`":
            k = _close_backtick(src, i + 1)
            b = b or _Builder()
            cur.subs.append(src[i + 1:k])
            b.parts.append(src[i:k + 1])
            b.expands = True
            i = k + 1
            continue
        if c in "<>" and src.startswith("(", i + 1) and b is None:
            # Process substitution: the body runs; the word is a /dev/fd path.
            j = _close_paren(src, i + 2)
            cur.subs.append(src[i + 2:j])
            b = _Builder()
            b.parts.append(src[i:j + 1])
            b.expands = True
            i = j + 1
            continue
        if c in "<>&|()" and in_test():
            # Inside `[[ … ]]` these compare and combine; they are words.
            flush()
            op = src[i:i + 2] if src[i:i + 2] in ("&&", "||") else c
            cur.words.append(Word(op))
            i += len(op)
            continue
        if c in "<>":
            if b is not None and not b.quoted and b.parts and \
                    "".join(b.parts).isdigit():
                b = None                        # the fd number of `2>`
            else:
                flush()
            if pending is not None:
                raise Unparseable("two redirections in a row")
            op = next(o for o in _REDIR_OPS if src.startswith(o, i))
            pending = op
            i += len(op)
            continue
        if c == "&":
            if src.startswith("&&", i):
                end()
                i += 2
                continue
            if src.startswith("&>", i):
                flush()
                op = "&>>" if src.startswith("&>>", i) else "&>"
                pending = op
                i += len(op)
                continue
            end()
            i += 1
            continue
        if c == "|":
            end()
            i += 2 if src.startswith(("||", "|&"), i) else 1
            continue
        if c == ";":
            end()
            i += 2 if src.startswith((";;", ";&"), i) else 1
            continue
        if c == "(" and b is not None and "".join(b.parts).endswith("=") \
                and _NAME.fullmatch("".join(b.parts)[:-1].rstrip("+")):
            # NAME=( … ) — an array assignment, one word, not a subshell.
            j = _close_paren(src, i + 1)
            cur.subs.extend(_heredoc_subs(src[i + 1:j]))
            b.parts.append(src[i:j + 1])
            b.expands = True
            i = j + 1
            continue
        if c in "()":
            end()
            i += 1
            continue
        b = b or _Builder()
        b.parts.append(c)
        b.globs = b.globs or c in "*?[{"
        i += 1
    end()
    return cmds
