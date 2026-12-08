"""The merge into a checkout a VS Code chat is working in (vscode design
§4.3, T15).

Lanes write in their own worktrees, so they never collide with a VS Code
chat. The one moment they can is the merge: the main brain runs `git merge
task/x` in the folder a chat has open, and the files change under it. So
the merge refuses while that chat is mid-turn, or while any file it is
holding a lease on is one the merge would change.

The main brain's lease hook forwards a `Bash` call that could be a merge
(`lease_hook.py`); this module reads the command, finds each `git merge` or
`git pull` in it and the folder it would run in, and decides. It cannot
read every shell — a merge spelled through a script or an alias passes —
and it says nothing about the other branch-changing commands, which are a
prompt rule (design §4.3). Cooperative, like the leases: anything it can't
work out is allowed.
"""

from __future__ import annotations

import os
import shlex
import subprocess

# `git merge` options that take the next word as their value.
_MERGE_VALUE_OPTS = {"-m", "-F", "-s", "-X", "--file", "--strategy",
                     "--strategy-option", "--into-name", "--cleanup"}
_NOT_A_MERGE = {"--abort", "--quit", "--continue"}


def merges_in(command: str, cwd: str) -> list[tuple[str, list[str]]]:
    """Each `git merge`/`git pull` in `command` as (folder, refs). A `cd`
    earlier in the same command moves the folder; `git -C <dir>` does too.
    A pull, or a merge naming nothing, merges the upstream (`@{u}`)."""
    try:
        lex = shlex.shlex(command.replace("\n", " ; "), posix=True,
                          punctuation_chars=";&|")
        lex.whitespace_split = True
        lex.commenters = ""
        tokens = list(lex)
    except ValueError:
        return []
    segments, cur = [], []
    for t in tokens:
        if set(t) <= set(";&|"):
            segments.append(cur)
            cur = []
        else:
            cur.append(t)
    segments.append(cur)

    found = []
    here = cwd
    for seg in segments:
        while seg and "=" in seg[0] and not seg[0].startswith("-"):
            seg = seg[1:]       # FOO=bar git merge …
        if not seg:
            continue
        if seg[0] == "cd" and len(seg) > 1:
            here = os.path.normpath(os.path.join(here, os.path.expanduser(seg[1])))
            continue
        if os.path.basename(seg[0]) != "git":
            continue
        folder, i = here, 1
        while i < len(seg) and seg[i].startswith("-"):
            if seg[i] == "-C" and i + 1 < len(seg):
                folder = os.path.normpath(
                    os.path.join(folder, os.path.expanduser(seg[i + 1])))
                i += 2
            elif seg[i] == "-c" and i + 1 < len(seg):
                i += 2
            else:
                i += 1
        if i >= len(seg) or seg[i] not in ("merge", "pull"):
            continue
        sub, args = seg[i], seg[i + 1:]
        if _NOT_A_MERGE & set(args):
            continue
        refs: list[str] = []
        if sub == "merge":
            j = 0
            while j < len(args):
                a = args[j]
                if a in _MERGE_VALUE_OPTS:
                    j += 2
                    continue
                if not a.startswith("-"):
                    refs.append(a)
                j += 1
        found.append((folder, refs or ["@{u}"]))
    return found


def _git(folder: str, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", folder, *args], capture_output=True,
                             text=True, timeout=5)
    except Exception:
        return None
    return out.stdout if out.returncode == 0 else None


def toplevel(folder: str) -> str:
    """The repo a folder is in, real path; "" when it is not one."""
    out = _git(folder, "rev-parse", "--show-toplevel")
    return os.path.realpath(out.strip()) if out and out.strip() else ""


def changed_by(top: str, ref: str) -> set[str] | None:
    """Real paths the merge of `ref` into `top`'s HEAD would change, or None
    when git can't say (an unknown ref fails in git itself anyway)."""
    out = _git(top, "diff", "--name-only", f"HEAD...{ref}")
    if out is None:
        return None
    return {os.path.realpath(os.path.join(top, ln.strip()))
            for ln in out.splitlines() if ln.strip()}


def refusal(command: str, cwd: str, tabs: list[dict]) -> str:
    """Why this command must not run, or "". `tabs` are the open VS Code
    chats: {"label", "title", "folder", "busy", "paths"}."""
    merges = merges_in(command, cwd)
    if not merges or not tabs:
        return ""
    tops: dict[str, str] = {}

    def top_of(folder: str) -> str:
        if folder not in tops:
            tops[folder] = toplevel(folder)
        return tops[folder]

    for folder, refs in merges:
        top = top_of(folder)
        if not top:
            continue
        here = [t for t in tabs if t.get("folder") and top_of(t["folder"]) == top]
        for t in here:
            name = f'VS Code chat "{t.get("title") or t["label"]}" ({t["label"]})'
            if t.get("busy"):
                return (f"{name} is mid-turn in {top}. Don't merge into that "
                        f"checkout while it works — wait for it to finish, "
                        f"and tell the user why.")
        held = {p: t for t in here for p in (t.get("paths") or [])}
        if not held:
            continue
        for ref in refs:
            changed = changed_by(top, ref)
            if not changed:
                continue
            clash = sorted(p for p in changed if p in held)
            if clash:
                t = held[clash[0]]
                files = ", ".join(os.path.relpath(p, top) for p in clash[:3])
                more = f" and {len(clash) - 3} more" if len(clash) > 3 else ""
                return (f'VS Code chat "{t.get("title") or t["label"]}" '
                        f'({t["label"]}) is editing {files}{more}, which this '
                        f"merge changes. Don't merge into {top} until it has "
                        f"let go of them — tell the user why.")
    return ""
