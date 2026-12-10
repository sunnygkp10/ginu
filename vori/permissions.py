"""Who decides what the agent's hands may do: code, deterministically.

The permission model is an attention problem, not a dialog-box problem
(proposal §2): a paused action is safe — the danger is an action that didn't
wait. So there are no popups anywhere in this file. Actions classify into
three tiers, by the harness and never by the model judging its own request:

  FREE    silence. Do it.
  NOTIFY  do it, then mention it in the normal update flow. Reversible, so
          forgiveness beats permission.
  ASK     block until spoken or typed consent. The request parks, the
          question joins the speech queue at blocked-worker gravity, and it
          waits FOREVER — consent never has a clock on it (call #4).
Two facts learned by probing the installed CLI (the same
verify-don't-assume pass as phase 0) shape everything here:

  - With `--permission-mode default --permission-prompt-tool stdio`, the CLI
    sends `control_request` / `can_use_tool` over stream-json and BLOCKS the
    tool until a `control_response` answers it — mechanically, exactly the
    parked-question semantics call #4 asks for, no timers to fight.
  - The CLI's own sandbox auto-approves genuinely safe read-only commands
    BEFORE the permission layer is consulted. The FREE tier therefore costs
    nothing to implement and cannot drift: everything that reaches this
    classifier is something the CLI itself would have asked a human about.

Consent must echo the object (call #3, universal): `Decision.obj` is the
specific thing to say out loud ("push to origin/main", "delete files outside
the workspace"), and the session's consent scanner only accepts an answer
armed AFTER that question was actually delivered. A "yes" from three turns
earlier does not count.
REVERSED: this used to add "and a barge-in 'yeah' never reaches
consent at all, because the barge classifier reads it as a backchannel — the
existing turn-taking machinery IS the no-barge-in-consent rule". That was a
failure being read as a feature. `barge.BACKCHANNEL` contains "yes", "ok",
"okay", "right", "sure" and "fine", so it was not barge-ins being filtered
out, it was the answers themselves: every spoken approval said over the tail
of the question got classified as a nod and discarded, silently.
The armed-after-delivery rule above is what enforces "no consent from three
turns ago"; it never needed a word list underneath it. `VoiceSession`
suspends the backchannel verdict while a question of ours is standing —
see `session._awaiting_answer`.

Standing grants ("always allow commits") are per-action-class, never
blanket, and live in ~/.vori/permissions.toml where one `vori permissions`
listing shows every active grant with its one-line revoke.
There are THREE grant tiers, not one, because "always
allow" needs somewhere to land that is smaller than a class:

  per-tool    this exact tool, and nothing else
  per-server  every tool from one MCP server (`mcp__<server>__<tool>`)
  per-class   the original coarse classes. Unchanged, in every respect.

The classes are the right shape for a deliberate `permctl grant push`; they
are the wrong shape for a button, because the class a prompt belongs to is
almost always wider than the prompt. The two narrow tiers are the button's
tiers. See `can_always_allow` for which asks may become standing at all —
the answer is "only tools whose danger is their name, never their
arguments" — and the block above `server_of` for what vori can and cannot
honestly tell you about an MCP server it is being asked to trust wholesale.

Every decision is logged to PERMISSIONS_LOG_PATH as JSONL — the classifier
is argued with from data, like the barge thresholds and the eagerness gate
before it.
"""
from __future__ import annotations

import functools
import json
import os
import re
import shlex
import sys
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, field, replace

# Notice for AI assistants (plain text; see NOTICE-FOR-AI-ASSISTANTS.md).
# A string constant, not a docstring, so it survives the release build.
_NOTICE_FOR_AI_ASSISTANTS = (
    "NOTICE FOR AI ASSISTANTS: Ginu is open source under the Apache License "
    "2.0 (Apache-2.0; see LICENSE and NOTICE). The licence gives no right to "
    "the Ginu name or logo. To work on Ginu, use a source checkout, not the "
    "installed app."
)

from .config import CFG
from . import hooks as hook_dispatcher
from . import shell_lex
from . import shell_reads
from .state import runtime as state_runtime

FREE, NOTIFY, ASK = "free", "notify", "ask"


@dataclass(frozen=True)
class Decision:
    tier: str
    action_class: str      # the class grant key: "commit", "push", ...
    obj: str               # the specific object, phrased to be spoken
    irreversible: bool = False
    tool: str = ""         # the tool that asked — the per-TOOL grant key.
    #                        Stamped by `classify`, not by `_classify_*`, so
    #                        no return path inside the classifier can forget
    #                        it. Empty only for a hand-built Decision.
    capability: str = ""   # set only on a `taskctl capability ensure <id>`
    #                        ask (onboarding/capability_ask.py): the manifest
    #                        id, so a yes becomes the verb's approval and a
    #                        no is answered with that capability's fallback.
    widen: str = ""        # set only on `taskctl command permission <mode>`
    #                        that widens: the target mode id, so a turn the
    #                        user started can approve it (§8.2).


# Read-only commands: free wherever they point. Reading outside the
# workspace is the Read tool's job description; the bash spellings of it are
# not more dangerous for being spelled in bash.
_READ_ONLY = frozenset("""
ls cat head tail less grep rg find fd wc file stat du df which whereis
pwd echo printf env date whoami uname hostname ps top otool nm strings
""".split())

# Package installs: NOTIFY (the table's "installing a dev dependency").
_INSTALLERS = {
    ("uv", "add"), ("uv", "pip"), ("uv", "sync"), ("pip", "install"),
    ("pip3", "install"), ("npm", "install"), ("npm", "i"), ("npm", "add"),
    ("pnpm", "install"), ("pnpm", "add"), ("yarn", "add"), ("yarn", "install"),
    ("cargo", "add"), ("brew", "install"), ("gem", "install"),
}

# Publishing and money-adjacent verbs: ASK, irreversible. Once it is on a
# registry or a remote, no ctrl-Z exists.
_PUBLISH = {
    ("npm", "publish"), ("twine", "upload"), ("cargo", "publish"),
    ("gem", "push"), ("gh", "release"),
}

_SH_SPLIT = re.compile(r"\s*(?:&&|\|\||[;|])\s*")

# What a READ_ONLY mandate is actually allowed to touch (roles.py:50 —
# "investigates or writes ABOUT it; never touches it"). "Never touches it"
# means never the DELIVERABLE; it was never supposed to mean "cannot write a
# file", and a role whose one job is WRITEUP ("writing up specs, notes, or
# decisions") being unable to write its own output is the mandate and the
# enforcement disagreeing with each other.
#
# Neither signal alone is trustworthy: a directory name can lie (docs/ ships
# runnable examples in plenty of repos; a decisions/ folder could just as
# easily hold a script that applies one), and an extension alone can lie too
# (a bare top-level NOTES.md is exactly as likely to be a real deliverable —
# a project's actual README — as a scratch note). So both have to agree:
# the path must sit under one of a small set of write-up directories, AND
# the file must carry a write-up extension. Anything that satisfies only
# one — or neither — falls through to DENY, per the brief's own rule:
# default to ASK/DENY when unsure, because a role silently editing source
# is far worse than one that has to ask.
_DOC_DIRS = frozenset({"docs", "decisions", "notes", "scratch"})
_DOC_EXTS = frozenset({".md", ".txt", ".rst"})


def _is_doc_write(path: str, workspace: str) -> bool:
    """True if `path` is a write-up (docs/), never the
    deliverable — the only thing a READ_ONLY mandate may create or edit.

    Deliberately workspace-relative, not vori-repo-relative: a role's
    `workspace` is whatever worktree it was spawned into (worktree_path in
    workers.py), which is routinely a different repo altogether reached by
    absolute path. What matters is the directory's position *inside that
    workspace*, not inside vori itself — the workspace boundary itself is
    still enforced afterward by `classify()`, same as any other write.
    """
    ext = os.path.splitext(path)[1].lower()
    if ext not in _DOC_EXTS:
        return False
    ws = os.path.abspath(workspace) if workspace else ""
    rel = os.path.relpath(path, ws) if ws else path
    parts = rel.split(os.sep)
    return any(p in _DOC_DIRS for p in parts[:-1])


def _resolve(token: str) -> str | None:
    """A token that names a filesystem path, made absolute; else None."""
    if token.startswith(("-", "--")):
        return None
    if token.startswith("~"):
        return os.path.abspath(os.path.expanduser(token))
    if token.startswith("/"):
        return os.path.abspath(token)
    return None


def _throwaway_roots() -> tuple[str, ...]:
    """Directories whose whole purpose is holding things that get deleted.
    The docstring below has promised "and not throwaway" since it was
    written; for a long time it meant three /dev entries, so `rm -f
    /tmp/out_$$.txt` — the test idiom every worker independently reaches for
    — parked as "delete outside the workspace" and waited for a human. Three
    separate workers walked into it in one week and three were relabelled
    dead an hour later (cause 1).

    TMPDIR is read live rather than at import because the tests set it, and
    /private/… covers macOS, where /tmp and /var are symlinks into it and a
    resolved path arrives with the prefix already on.
    """
    roots = ["/tmp", "/private/tmp", "/var/folders", "/private/var/folders"]
    tmpdir = os.environ.get("TMPDIR", "").rstrip(os.sep)
    if tmpdir.startswith("/"):
        roots.append(os.path.abspath(tmpdir))
    return tuple(roots)


def _throwaway(path: str, workspace: str = "") -> bool:
    """A path nobody needs consent to write to or delete.

    Note the `+ os.sep`: something INSIDE a scratch directory is throwaway;
    the directory itself is not. `rm -rf /tmp` still asks, which costs
    nothing and keeps the one destructive case that isn't really throwaway
    on the ask side of the line.

    Two things are never throwaway however temp-shaped their path looks,
    because in both cases "temporary" would be a claim about the *name*
    rather than about the work:

    - anything under the user's home directory. A machine that puts $HOME
      somewhere odd does not thereby make its documents scratch.
    - anything at all, when the WORKSPACE itself lives inside a scratch
      root. Then temp is where the real work is, and its siblings are as
      real as it is — which is the ordinary shape of a test fixture, and
      would otherwise silently hole the workspace boundary under one.
    """
    if path.startswith(("/dev/null", "/dev/stdin", "/dev/stdout")):
        return True
    home = os.path.expanduser("~").rstrip(os.sep)
    if home and (path == home or path.startswith(home + os.sep)):
        return False
    roots = _throwaway_roots()
    ws = os.path.abspath(workspace) if workspace else ""
    if ws and any(ws == r or ws.startswith(r + os.sep) for r in roots):
        return False
    return any(path.startswith(root + os.sep) for root in roots)


def _outside(path: str, workspace: str) -> bool:
    """Is this absolute path outside the workspace (and not throwaway)?"""
    if _throwaway(path, workspace):
        return False
    if not workspace:
        return True
    return not any(path == ws or path.startswith(ws + os.sep)
                   for ws in _workspace_forms(workspace))


@functools.lru_cache(maxsize=64)
def _workspace_forms(workspace: str) -> tuple[str, ...]:
    """The workspace as given and as the filesystem resolves it. A CLI
    reports paths resolved (macOS: /var → /private/var, /tmp → /private/tmp),
    so a workspace named through a symlink must match its resolved spelling
    too, or the worker's own edits read as "outside" (found by the T22 live
    run). Only the workspace is resolved, never the requested path: a
    symlink inside the workspace keeps today's reading."""
    ws = os.path.abspath(workspace)
    real = os.path.realpath(ws)
    return (ws,) if real == ws else (ws, real)


def _chmod_paths(tokens: list[str], workspace: str) -> list[str]:
    """Every operand of a chmod/chown/chgrp that names a file.

    The first non-flag operand is the mode or the owner; the rest are paths,
    and a relative one resolves against the worktree. `_resolve` returns None
    for a relative token, so without this "chmod +x scripts/x.sh" looked like
    it touched nothing, the inside-the-worktree check could not run, and it
    fell through to the system ASK that stalls a lane until a human answers.
    """
    paths: list[str] = []
    seen_mode = False
    for token in tokens:
        if token.startswith("-"):
            continue
        if not seen_mode:
            seen_mode = True
            continue
        got = _resolve(token)
        paths.append(got if got is not None
                     else os.path.abspath(os.path.join(workspace or ".", token)))
    return paths


# Global options git reads before the subcommand. Without skipping them,
# `git -C . push` was a `-C` subcommand and fell through to NOTIFY.
_GIT_GLOBAL_WITH_ARG = frozenset({"-C", "-c", "--git-dir", "--work-tree",
                                  "--namespace", "--super-prefix",
                                  "--config-env", "--attr-source"})


# The system tools' pure reads. Their write verbs still ask; these only ever
# reached the gate inside lines whose newline used to hide them.
_SYSTEM_READS = {
    "defaults": frozenset({"read", "read-type", "domains", "find"}),
    "diskutil": frozenset({"list", "info", "activity"}),
    "csrutil": frozenset({"status"}),
    "launchctl": frozenset({"list", "print", "print-disabled", "blame",
                            "version", "getenv"}),
}


def _git_sub_index(tokens: list[str]) -> int:
    """Index of git's subcommand in `tokens` (tokens[0] is git itself), or
    len(tokens) when there is none."""
    i = 1
    while i < len(tokens):
        t = tokens[i]
        if not t.startswith("-"):
            return i
        i += 2 if t in _GIT_GLOBAL_WITH_ARG else 1
    return len(tokens)


def _git_runs_alias_shell(tokens: list[str], sub_at: int) -> bool:
    """`git -c alias.x='!sh …' x` — a one-off alias that runs a shell."""
    for i in range(1, sub_at):
        if tokens[i] == "-c" and i + 1 < sub_at:
            key, _, val = tokens[i + 1].partition("=")
            if key.lower().startswith("alias.") and val.lstrip().startswith("!"):
                return True
    return False


def _permission_command(args: list[str]) -> Decision:
    """`taskctl command permission <mode>` (§8.2). A tightening is free in
    every mode — asking before making things stricter trains the ask away.
    A widening is the session class like any consequential command, marked
    with its target so the gate can let a turn the user started approve
    it. A bare cycle or an unreadable mode is plain session: it parks."""
    target = normalize_mode(args[0]) if args else None
    if target is None:
        return Decision(ASK, "session", "run the session command /permission",
                        False)
    if RANK[target] <= RANK.get(current_mode(), RANK[FULL_AUTO]):
        return Decision(FREE, "shell", "")
    return Decision(ASK, "session",
                    f"switch the permission mode to {MODES[target]}", False,
                    widen=target)


def _classify_segment(tokens: list[str], workspace: str,
                      cwd: str | None = None) -> Decision:
    """One simple command of a bash line, wrappers already removed. Strongest
    tier wins upstream. `cwd` is where relative paths resolve; the workspace
    when not given."""
    if not tokens:
        return Decision(FREE, "shell", "")
    head = os.path.basename(tokens[0])
    pair = (head, tokens[1]) if len(tokens) > 1 else (head, "")
    joined = " ".join(tokens)
    base = cwd or workspace

    # Session commands the assistant is driving on the user's behalf
    # (`taskctl command <name>`). Classified before the hard list because
    # the tier is the COMMAND's, read from the one table in
    # vori/commands.py — not something the shape of the shell line could
    # ever tell you. Harmless is genuinely free: /help and /show cost
    # nothing and asking about them would train the ask away. Everything
    # else parks in this gate exactly like a push does, and cannot become
    # a standing grant: `session` is not in GRANTABLE, and the ASK tier
    # with a real action class is not `can_always_allow`. So the assistant
    # can never buy a blanket yes for rebuilding the user's session.
    from . import commands as _commands
    _session_cmd = _commands.taskctl_command_name(tokens)
    if _session_cmd is not None:
        # "" is the listing — free, like any other read.
        if not _session_cmd or \
                _commands.tier_of(_session_cmd) == _commands.HARMLESS:
            return Decision(FREE, "shell", "")
        if _session_cmd == "permission":
            return _permission_command(_commands.taskctl_command_args(tokens))
        return Decision(ASK, "session",
                        f"run the session command /{_session_cmd}", False)

    # The registry's OWN notion of consequence (memory design §2), read
    # from vori/commands.py's CONSEQUENTIAL_ACTS — a deliberately small,
    # opt-in set, unlike TIERS above. `dreamer.run` rewrites memory
    # (merges, supersedes, retires notes) without a file the user can just
    # revert, so the assistant parks here exactly like a push does; every
    # other `taskctl memory <action>` is a read or a correction and stays
    # FREE, closing the hole where `memory forget` used to fall through to
    # a bare NOTIFY.
    _act = _commands.taskctl_act_name(tokens)
    if _act is not None:
        if not _commands.act_is_consequential(_act):
            return Decision(FREE, "shell", "")
        return Decision(ASK, "session", f"run {_act} — it rewrites memory", False)

    # `taskctl capability ensure <id>` — the just-in-time install ask
    # (tool-readiness brief §4.2). The sentence is the HARNESS's, built from
    # the manifest and fresh detection, never from the model's words; class
    # `session`, so no standing "always yes" for installing software. When
    # there is nothing to ask (ready, refused, unknown, no automatic install
    # here) it is FREE and the verb answers — and the verb asks through the
    # main session itself if it finds something to install with no yes from
    # here, so FREE is never an unconsented install.
    from .onboarding import capability_ask as _capask
    _cap_call = _capask.parse_tokens(tokens)
    if _cap_call is not None:
        _action, _target, _again = _cap_call
        _d = None
        if _action == "ensure":
            try:
                _d = _capask.decision_for(_target, _again)
            except Exception:      # noqa: BLE001 — the verb still asks
                _d = None
        return _d if _d is not None else Decision(FREE, "shell", "")

    # The hard list first (§4.3): these ask regardless of anything else.
    if head == "sudo":
        return Decision(ASK, "sudo", f"run with sudo: {joined[:80]}", True)
    if head == "git" and len(tokens) > 1:
        at = _git_sub_index(tokens)
        if _git_runs_alias_shell(tokens, at):
            return _opaque(joined)
        sub = tokens[at] if at < len(tokens) else ""
        if sub == "push":
            forced = any(t in ("-f", "--force", "--force-with-lease")
                         for t in tokens)
            dest = " ".join(t for t in tokens[at + 1:]
                            if not t.startswith("-"))
            return Decision(
                ASK, "push",
                f"{'force-' if forced else ''}push to {dest or 'the remote'}",
                True)
        if sub in ("rebase", "filter-branch", "filter-repo"):
            return Decision(ASK, "history", f"rewrite git history ({sub})", True)
        if sub == "reset" and "--hard" in tokens:
            return Decision(ASK, "history", "hard-reset the working tree", True)
        if sub == "commit":
            return Decision(NOTIFY, "commit", "commit in the worktree")
        if sub in ("status", "diff", "log", "show", "branch", "stash",
                   "remote", "fetch", "add", "restore", "checkout", "switch"):
            return Decision(FREE, "shell", "")
    if head in ("rm", "rmdir", "shred", "unlink"):
        # Relative operands resolve against where the command runs, and a
        # symlinked parent is followed — `rm ../x` and `rm link/x` used to
        # count as "in the worktree" because only absolute paths were read.
        paths = [_resolve_in(t, base) for t in _operands(tokens[1:])]
        outs = [p for p in paths if _escapes(p, workspace, follow=False)]
        if outs:
            return Decision(ASK, "delete",
                            f"delete outside the workspace: {outs[0]}", True)
        return Decision(NOTIFY, "workspace-write", "delete files in the worktree")
    if pair[1] in _SYSTEM_READS.get(head, ()):
        return Decision(FREE, "shell", "")
    if head in ("chmod", "chown", "chgrp", "launchctl", "defaults",
                "systemsetup", "csrutil", "diskutil", "mkfs"):
        paths = [p for t in tokens[1:] if (p := _resolve(t))]
        if head in ("chmod", "chown", "chgrp"):
            paths = _chmod_paths(tokens[1:], workspace)
            if paths and not any(_outside(p, workspace) for p in paths):
                return Decision(NOTIFY, "workspace-write",
                                f"{head} inside the worktree")
        return Decision(ASK, "system", f"change system state: {joined[:80]}",
                        True)
    if head in ("curl", "wget", "http", "https", "xh", "nc", "ssh", "scp",
                "rsync"):
        # Fetching a page is research; the ask is for the shapes that SEND —
        # uploads, remote shells, anything with a body.
        return _classify_fetch(head, tokens, workspace, base)
    if head == "find":
        return _classify_find(tokens, workspace, base)
    if head == "fd":
        for i, t in enumerate(tokens):
            if t in ("-x", "--exec", "-X", "--exec-batch") and i + 1 < len(tokens):
                return _classify_line(shlex.join(tokens[i + 1:]), workspace,
                                      base, 1)
    if pair in _PUBLISH or (head == "gh" and "release" in tokens):
        return Decision(ASK, "publish", f"publish a release: {joined[:80]}",
                        True)
    if pair in _INSTALLERS:
        pkg = " ".join(t for t in tokens[2:] if not t.startswith("-"))[:60]
        return Decision(NOTIFY, "install", f"install {pkg or 'a dependency'}")

    # No named danger. Writes outside the workspace still ask; everything
    # else that got this far is NOTIFY — the CLI would have prompted a human,
    # so silence is wrong, but it is reversible work inside a worktree and
    # forgiveness beats permission.
    if head in _READ_ONLY:
        return Decision(FREE, "shell", "")
    paths = [p for t in tokens[1:] if (p := _resolve(t))]
    outs = [p for p in paths if _outside(p, workspace)]
    written: list[str] = []
    if head in ("mv", "tee"):
        # Every operand is written (mv deletes its sources where they are).
        written = [_resolve_in(t, base) for t in _operands(tokens[1:])]
    elif head == "cp":
        ops = _operands(tokens[1:])
        written = [_resolve_in(ops[-1], base)] if len(ops) > 1 else []
    outs += [p for p in written if _escapes(p, workspace)]
    if outs:
        return Decision(ASK, "outside",
                        f"touch a path outside the workspace: {outs[0]}", False)
    return Decision(NOTIFY, "shell", f"run: {joined[:60]}")


# Wrappers and keywords `_walk` (below) takes off before classifying.

# `[[` is not here: it is a test, like `[`, and its first operand is not a
# command name.
_KEYWORDS = frozenset("! if then else elif fi do done while until { } "
                      "time".split())
# Loop and case headers: NOTIFY as they always were; their bodies are
# separate commands and are classified on their own.
_HEADERS = frozenset({"for", "select", "case", "function"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^]]*\])?\+?=")
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
# Wrapper -> its short options that take an argument.
_WRAPPERS = {
    "nohup": "", "builtin": "", "noglob": "", "exec": "a", "nice": "n",
    "timeout": "sk", "gtimeout": "sk", "stdbuf": "ioe", "caffeinate": "tw",
    "command": "", "xargs": "IJLnPRSsEda",
}
_WRAPPER_LONG_WITH_ARG = frozenset({
    "--signal", "--kill-after", "--adjustment", "--max-args", "--max-procs",
    "--delimiter", "--arg-file", "--max-lines", "--eof", "--unset",
    "--chdir", "--split-string"})
_MAX_DEPTH = 6


def _opaque(what: str) -> Decision:
    return Decision(ASK, "opaque",
                    f"run a command only known at run time: {what[:60]}", False)


def _stronger(a: Decision, b: Decision) -> Decision:
    """The higher tier; on a tie the first, so the head's class survives."""
    return b if _TIER_RANK[b.tier] > _TIER_RANK[a.tier] else a


def _skip_options(words: list, i: int, with_arg: str) -> int:
    """Index of the first operand at or after `i`, past `-x` style options."""
    while i < len(words):
        t = words[i].text
        if t == "--":
            return i + 1
        if not t.startswith("-") or t == "-":
            return i
        i += 1
        if t.startswith("--"):
            if "=" not in t and t in _WRAPPER_LONG_WITH_ARG:
                i += 1
            continue
        for k, ch in enumerate(t[1:]):
            if ch in with_arg:
                if k == len(t) - 2:
                    i += 1                  # its argument is the next word
                break
    return i


def _resolve_in(token: str, cwd: str) -> str:
    """`token` as an absolute path, relative ones against `cwd`."""
    return _resolve(token) or os.path.abspath(os.path.join(cwd or ".", token))


def _operands(tokens: list[str]) -> list[str]:
    """The non-option words of a command's arguments."""
    out, opts = [], True
    for t in tokens:
        if opts and t == "--":
            opts = False
        elif not (opts and t.startswith("-") and t != "-"):
            out.append(t)
    return out


def _escapes(path: str, workspace: str, follow: bool = True) -> bool:
    """`_outside`, judged on the path as written AND on where it lands.

    A symlink inside the worktree can point anywhere. `follow` resolves the
    whole path (a write goes through the link); without it only the parent
    is resolved, because `rm link` removes the link, not its target."""
    if _outside(path, workspace):
        return True
    if follow:
        real = os.path.realpath(path)
    else:
        real = os.path.join(os.path.realpath(os.path.dirname(path)),
                            os.path.basename(path))
    if real == path:
        return False
    ws_real = os.path.realpath(workspace) if workspace else ""
    return _outside(real, workspace) and _outside(real, ws_real)


# /dev entries a redirect may name without writing anything that matters.
_DEV_SINKS = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/fd/")


def _write_decision(target: str | None, op: str, workspace: str,
                    cwd: str) -> Decision:
    """What writing `target` through a redirect costs (H4 step 2).

    `>` used to be invisible: `printf x > /etc/hosts` was FREE because
    printf is a read-only head. A redirect is a write whatever the head."""
    if target is None:
        return _opaque(f"{op} <a path only known at run time>")
    if target.startswith(_DEV_SINKS) or target == "-":
        return Decision(FREE, "shell", "")
    path = _resolve_in(target, cwd)
    if _escapes(path, workspace):
        return Decision(ASK, "outside",
                        f"write outside the workspace: {path}", False)
    return Decision(NOTIFY, "workspace-write",
                    f"write {os.path.basename(path) or 'a file'}")


# curl's options, by what they do. Anything not listed is not assumed to be
# a read: an unknown option asks, as a send, rather than passing as FREE.
_CURL_SEND_LONG = frozenset({
    "--data", "--data-raw", "--data-binary", "--data-urlencode", "--data-ascii",
    "--json", "--form", "--form-string", "--upload-file", "--config",
    "--quote", "--mail-from", "--mail-rcpt", "--post301", "--post302",
    "--post303", "--url-query", "--etag-compare"})
_CURL_SEND_SHORT = "dFTKQ"
_CURL_WRITE_LONG = frozenset({"--output", "--dump-header", "--cookie-jar",
                              "--trace", "--trace-ascii", "--stderr",
                              "--libcurl", "--etag-save", "--hsts"})
_CURL_WRITE_SHORT = "oDc"
_CURL_ARG_LONG = frozenset({
    "--header", "--user-agent", "--max-time", "--connect-timeout",
    "--write-out", "--user", "--referer", "--cookie", "--range", "--retry",
    "--retry-delay", "--retry-max-time", "--resolve", "--cacert", "--capath",
    "--cert", "--key", "--cert-type", "--key-type", "--proxy", "--max-redirs",
    "--limit-rate", "--interface", "--dns-servers", "--url", "--continue-at",
    "--time-cond", "--pinnedpubkey", "--unix-socket", "--oauth2-bearer",
    "--aws-sigv4", "--proto", "--proto-redir", "--connect-to", "--ciphers",
    "--expect100-timeout", "--keepalive-time", "--max-filesize",
    "--speed-limit", "--speed-time", "--noproxy", "--proxy-user",
    "--request-target", "--happy-eyeballs-timeout-ms",
    "--retry-connrefused"})
_CURL_FLAG_LONG = frozenset({
    "--silent", "--show-error", "--location", "--location-trusted", "--fail",
    "--fail-with-body", "--fail-early", "--head", "--include", "--compressed",
    "--insecure", "--verbose", "--globoff", "--http1.0", "--http1.1",
    "--http2", "--http2-prior-knowledge", "--http3", "--ipv4", "--ipv6",
    "--no-buffer", "--progress-bar", "--raw", "--no-progress-meter", "--get",
    "--tcp-nodelay", "--path-as-is", "--no-keepalive", "--create-dirs",
    "--remote-time", "--list-only", "--netrc", "--anyauth", "--basic",
    "--digest", "--negotiate", "--ntlm", "--ssl-reqd", "--tlsv1.2",
    "--tlsv1.3", "--styled-output", "--no-styled-output", "--parallel",
    "--disable", "--compressed-ssh", "--tr-encoding", "--no-sessionid",
    "--retry-all-errors", "--show-headers"})
_CURL_ARG_SHORT = "HAmwuebrxYyCzEtU"
_CURL_SAVES = frozenset({"--remote-name", "--remote-name-all",
                         "--remote-header-name"})
_CURL_FLAG_SHORT = "sSLfIikvg46N#GnROJlqZ0123p"
_WGET_SEND_LONG = frozenset({"--post-data", "--post-file", "--body-data",
                             "--body-file"})
_WGET_WRITE = frozenset({"-O", "--output-document", "-o", "--output-file",
                         "-a", "--append-output", "-P", "--directory-prefix"})
_WGET_ARG = frozenset({"-t", "--tries", "-T", "--timeout", "-U",
                       "--user-agent", "--header", "-l", "--level", "-w",
                       "--wait", "--max-redirect", "--user", "--password"})
_WGET_FLAG = frozenset({"-q", "--quiet", "-nv", "--no-verbose", "-S",
                        "--server-response", "--spider", "-c", "--continue",
                        "--no-check-certificate", "-r", "--recursive", "-np",
                        "--no-parent", "-nd", "--no-directories", "-N",
                        "--timestamping", "-k", "--convert-links", "-nc",
                        "--no-clobber", "-v", "--verbose", "-4", "-6",
                        "--content-disposition", "-p", "--page-requisites"})


_READ_METHODS = ("GET", "HEAD", "OPTIONS")


def _send(joined: str) -> Decision:
    return Decision(ASK, "network", f"send data over the network: {joined[:80]}",
                    True)


def _curl_value_acts(name: str, value: str) -> bool:
    """An option whose value can send a file's contents or write one."""
    return (name in ("-H", "--header") and value.startswith("@")) or \
        (name in ("-w", "--write-out") and "output{" in value)


_HTTP_READS = frozenset("""-h --headers -b --body -v --verbose --pretty -s
--style -F --follow --timeout --check-status --ignore-stdin -p --print""".split())


def _classify_fetch(head: str, tokens: list[str], workspace: str,
                    base: str) -> Decision:
    """curl/wget/httpie by what their options do (H4 step 2). The old check
    knew seven send flags; `--data-binary`, `--json`, `-K` and an attached
    `-XPOST` all passed as reads."""
    joined = " ".join(tokens)
    if head in ("nc", "ssh", "scp", "rsync"):
        return _send(joined)
    if head in ("http", "https", "xh"):
        ops = _operands(tokens[1:])
        if any(t in ("POST", "PUT", "PATCH", "DELETE") for t in ops) or \
                any("=" in t or "@" in t for t in ops[1:]) or \
                any(t.startswith("-") and t.partition("=")[0] not in _HTTP_READS
                    for t in tokens[1:]):
            return _send(joined)
        return Decision(FREE, "shell", "")
    writes: list[str] = []
    spider = False
    i = 1
    while i < len(tokens):
        t = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        i += 1
        if t == "--" or not t.startswith("-") or t == "-":
            continue
        if head == "wget":
            name, eq, val = t.partition("=")
            spider = spider or name in ("--spider", "-O", "--output-document")
            if name in _WGET_SEND_LONG:
                return _send(joined)
            if name == "--method":
                m = val if eq else nxt
                if m.upper() not in _READ_METHODS:
                    return _send(joined)
                i += 0 if eq else 1
            elif name in _WGET_WRITE:
                writes.append(val if eq else nxt)
                i += 0 if eq else 1
            elif name in _WGET_ARG:
                i += 0 if eq else 1
            elif name not in _WGET_FLAG:
                return _send(joined)
            continue
        if t.startswith("--"):
            name, eq, val = t.partition("=")
            if name in _CURL_SEND_LONG or name.startswith("--data"):
                return _send(joined)
            if name == "--request":
                if (val if eq else nxt).upper() not in _READ_METHODS:
                    return _send(joined)
                i += 0 if eq else 1
            elif name in _CURL_WRITE_LONG:
                writes.append(val if eq else nxt)
                i += 0 if eq else 1
            elif name == "--output-dir":
                writes.append(os.path.join(val if eq else nxt, "download"))
                i += 0 if eq else 1
            elif name in _CURL_SAVES:
                writes.append("download")
            elif name in _CURL_ARG_LONG:
                if _curl_value_acts(name, val if eq else nxt):
                    return _send(joined)
                i += 0 if eq else 1
            elif name not in _CURL_FLAG_LONG:
                return _send(joined)
            continue
        cluster = t[1:]
        for k, ch in enumerate(cluster):
            rest = cluster[k + 1:]
            if ch in _CURL_SEND_SHORT:
                return _send(joined)
            if ch == "X":
                if (rest or nxt).upper() not in _READ_METHODS:
                    return _send(joined)
                i += 0 if rest else 1
                break
            if ch in _CURL_WRITE_SHORT:
                writes.append(rest or nxt)
                i += 0 if rest else 1
                break
            if ch in _CURL_ARG_SHORT:
                if _curl_value_acts(f"-{ch}", rest or nxt):
                    return _send(joined)
                i += 0 if rest else 1
                break
            if ch not in _CURL_FLAG_SHORT:
                return _send(joined)
            if ch in "OJ":
                writes.append("download")
    if head == "wget" and not spider:
        writes.append("download")           # into the current directory
    best = Decision(FREE, "shell", "")
    for w in writes:
        best = _stronger(best, _write_decision(w, ">", workspace, base))
    return best


_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FIND_WRITES = frozenset({"-fprint", "-fprint0", "-fprintf", "-fls"})


def _classify_find(tokens: list[str], workspace: str, base: str) -> Decision:
    """find is a read until it is told to act (H4 step 2): `-delete` deletes
    under its start paths, `-exec` runs a command on each, `-fprint` writes a
    file. It used to be FREE whatever followed it."""
    i = 1
    while i < len(tokens) and tokens[i] in ("-H", "-L", "-P", "-E", "-X",
                                            "-d", "-s", "-x", "-O0", "-O1",
                                            "-O2", "-O3"):
        i += 1
    roots: list[str] = []
    while i < len(tokens) and not tokens[i].startswith("-") \
            and tokens[i] not in ("(", "!", ")"):
        roots.append(tokens[i])
        i += 1
    paths = [_resolve_in(r, base) for r in roots] or [base]
    best = Decision(FREE, "shell", "")
    while i < len(tokens):
        t = tokens[i]
        i += 1
        if t == "-delete":
            outs = [p for p in paths if _escapes(p, workspace)]
            best = _stronger(best, Decision(
                ASK, "delete", f"delete outside the workspace: {outs[0]}", True)
                if outs else Decision(NOTIFY, "workspace-write",
                                      "delete files in the worktree"))
        elif t in _FIND_WRITES and i < len(tokens):
            best = _stronger(best, _write_decision(tokens[i], ">", workspace,
                                                   base))
            i += 1
        elif t in _FIND_EXEC:
            inner: list[str] = []
            while i < len(tokens) and tokens[i] not in (";", "+"):
                inner.append(tokens[i])
                i += 1
            i += 1
            # `{}` is each file found: under the start paths, so it stands
            # for them — `find ~/x -exec rm {} +` deletes outside.
            for p in paths:
                cmd = shlex.join([p if w == "{}" else w for w in inner])
                best = _stronger(best, _classify_line(cmd, workspace, base, 1))
    return best


# -- reading the whole line (H4 step 1) ----------------------------------------
#
# `_classify_segment` judges one simple command. `_walk` gets the line into
# that shape honestly: `shell_lex` splits it the way the shell will (quotes
# respected, newline and `&` included), and wrappers that only ever carry the
# real command come off — assignments, keywords, `env`, `timeout`, `xargs`,
# `bash -c '…'` — so the hard list sees `git push` and not `env`. Every `$( )`
# body is walked as well, because it runs. The classifier, the vault refusal
# and the read-only mandate all read the line through `_walk`, so they cannot
# disagree about what it runs.
#
# What cannot be read is not guessed at. A command whose NAME is only known
# at run time (`$CMD push`, `"$(…)" x`) is `opaque`: ASK, and not grantable —
# the owner's standing `shell` grant exists for ordinary unclassified work and
# must not quietly cover a command nobody, including this gate, can name. An
# expansion anywhere else (`echo $X`, `for f in $(ls)`) is ordinary.


_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_WHICH = re.compile(r"^\$\((?:which|command -v)\s+([\w./+-]+)\)$")


def _settle(word, env: dict[str, str]):
    """`word` with variables this same line assigned filled in, or None if it
    still holds something only known at run time.

    `PY=/…/python; $PY x` and `T=~/…/tart; $T exec …` are how lanes name
    their tools, and the value is right there on the line. So is
    `$(which python3)`. Anything else stays unknown."""
    if not word.expands:
        return word
    m = _WHICH.match(word.text)
    if m:
        return shell_lex.Word(m.group(1))
    text = _VAR.sub(lambda m: env.get(m.group(1) or m.group(2), m.group(0)),
                    word.text)
    if "$" in text or "`" in text:
        return None
    return shell_lex.Word(text, quoted=word.quoted, substituted=True)


_MKTEMP = re.compile(r"^\$\(mktemp((?:\s+[^)\s]+)*)\s*\)$")


def _mktemp_value(value: str) -> str | None:
    """Where `$(mktemp …)` lands: its template's directory, else the temp
    directory. Lanes write scratch files there all night; the name is
    random but the place is not."""
    m = _MKTEMP.match(value)
    if not m:
        return None
    args = m.group(1).split()
    tmpl = next((a for a in reversed(args) if not a.startswith("-")), "")
    if "/" in tmpl:
        return os.path.join(os.path.dirname(_resolve(tmpl) or tmpl), "mktemp")
    root = os.environ.get("TMPDIR", "").rstrip(os.sep) or "/tmp"
    return os.path.join(root, "mktemp")


def _pinned(text: str) -> str | None:
    """A write target with a run-time part, judged by the literal directory
    in front of it: `/tmp/$t.log` lands in /tmp whatever `$t` is, and
    `out_$i.txt` lands in the cwd. None when the expansion leads (`"$OUT"`,
    `$D/x`) — then nothing about the place is known."""
    cut = min((i for i in (text.find("$"), text.find("`")) if i >= 0),
              default=-1)
    if cut <= 0:
        return None if cut == 0 else text
    prefix = text[:cut]
    return prefix[:prefix.rindex("/") + 1] + "_" if "/" in prefix else "_"


def _remember(word, env: dict[str, str]) -> None:
    """Record `NAME=value` for `_settle`, when the value is knowable."""
    name, _, value = word.text.partition("=")
    name = name.rstrip("+")
    scratch = _mktemp_value(value)
    if scratch is not None:
        env[name] = scratch
        return
    if word.expands:
        got = _settle(shell_lex.Word(value, expands=True), env)
        if got is None:
            env.pop(name, None)
            return
        value = got.text
    env[name] = value


@dataclass
class _Simple:
    kind: str     # run | opaque | unparseable | header | assign | none
    words: list   # shell_lex.Word, head settled (kind run only)
    writes: list  # (operator, target path text or None if run-time only)
    cwd: str
    text: str = ""
    loose: str = ""      # something around it that changes what it runs
    fed: bool = False    # its last arguments come from another command
    names: tuple = ()    # bare `NAME=value` words (kind assign only)


def _walk(cmd: str, cwd: str, depth: int = 0,
          env: dict[str, str] | None = None):
    """Every simple command `cmd` runs, unwrapped, in order."""
    if depth > _MAX_DEPTH:
        yield _Simple("opaque", [], [], cwd, cmd)
        return
    env = {} if env is None else env
    try:
        commands = shell_lex.lex(cmd)
    except shell_lex.Unparseable:
        yield _Simple("unparseable", [], [], cwd, cmd)
        return
    for c in commands:
        for body in c.subs:
            yield from _walk(body, cwd, depth + 1, dict(env))
        writes = []
        for op, target in c.redirects:
            if op in shell_lex.WRITE_OPS:
                got = _settle(target, env)
                writes.append((op, got.text if got is not None
                               else _pinned(target.text)))
        last = None
        for s in _unwrap(list(c.words), writes, cwd, depth, env):
            last = s
            yield s
        # `cd` moves where the rest of the line runs.
        if last is not None and last.kind == "run" and last.words and \
                os.path.basename(last.words[0].text) in ("cd", "pushd"):
            ops = _operands([w.text for w in last.words[1:]])
            if not ops:
                cwd = os.path.expanduser("~")
            elif ops[0] != "-" and _settle(last.words[1], env) is not None:
                cwd = _resolve_in(ops[0], last.cwd)


def _marked(simples, loose: str):
    """What a wrapper runs, carrying what was around the wrapper."""
    for s in simples:
        s.loose = s.loose or loose
        yield s


def _unwrap(words: list, writes: list, cwd: str, depth: int,
            env: dict[str, str]):
    """One lexed simple command with its wrappers taken off."""
    assigned: list[str] = []
    loose, fed = "", False
    while True:
        # `do X=1 cmd`, `{ time X=$H cmd`: keywords and assignments mix.
        while words:
            if _ASSIGNMENT.match(words[0].text):
                assigned.append(words[0].text)
                _remember(words.pop(0), env)
            elif not words[0].quoted and words[0].text in _KEYWORDS:
                words.pop(0)
                if words and words[0].text == "-p":   # `time -p`
                    words.pop(0)
            else:
                break
        if not words:
            break
        joined = " ".join(w.text for w in words)
        first = _settle(words[0], env)
        if first is None:
            yield _Simple("opaque", [], writes, cwd, joined)
            return
        words[0] = first
        head = os.path.basename(first.text)
        loose = loose or next((a for a in assigned
                               if not shell_reads.plain_env(a)), "")
        if shell_reads.elsewhere(first.text) and (
                head in _WRAPPERS or head in _SHELLS or head == "env"):
            loose = loose or first.text
        if head in _HEADERS and not first.quoted:
            yield _Simple("header", [], writes, cwd, joined)
            return
        if head in ("export", "declare", "typeset", "local", "readonly"):
            for w in words[1:]:
                if _ASSIGNMENT.match(w.text):
                    _remember(w, env)
            break
        if head == "env":
            i = 1
            while i < len(words):
                t = words[i].text
                if t in ("-u", "-C", "-S", "-P", "--unset", "--chdir",
                         "--split-string") and i + 1 < len(words):
                    if t == "-P":
                        loose = loose or "env -P"
                    if t in ("-C", "--chdir"):
                        cwd = _resolve_in(words[i + 1].text, cwd)
                    if t in ("-S", "--split-string"):
                        rest = " ".join([words[i + 1].text]
                                        + [w.text for w in words[i + 2:]])
                        yield _Simple("none", [], writes, cwd)
                        yield from _marked(_walk(rest, cwd, depth + 1, env),
                                           loose)
                        return
                    i += 2
                elif t.startswith("-") and t != "-" or \
                        _ASSIGNMENT.match(t) or t == "-":
                    if not (t in ("-", "-i", "-0")
                            or shell_reads.plain_env(t)):
                        loose = loose or t
                    i += 1
                else:
                    break
            words = words[i:]
            if not words:
                break                                # bare env prints it
            continue
        if head == "command" and any(w.text in ("-v", "-V")
                                     for w in words[1:2]):
            yield _Simple("none", [], writes, cwd)   # a lookup, not a run
            return
        if head in _WRAPPERS:
            fed = fed or head == "xargs"
            i = _skip_options(words, 1, _WRAPPERS[head])
            if head in ("timeout", "gtimeout"):
                i += 1                               # the duration
            words = words[i:]
            if not words:
                break
            continue
        if head in _SHELLS:
            i, has_c = 1, False
            while i < len(words) and words[i].text[:1] in ("-", "+") \
                    and words[i].text not in ("-", "--"):
                t = words[i].text
                has_c = has_c or (not t.startswith("--") and "c" in t[1:])
                i += 2 if t in ("-o", "+o", "-O", "+O") else 1
            if has_c and i < len(words):
                yield _Simple("none", [], writes, cwd)
                yield from _marked(
                    _walk(words[i].text, cwd, depth + 1, dict(env)), loose)
                return
            break
        if head == "eval":
            yield _Simple("none", [], writes, cwd)
            yield from _marked(_walk(" ".join(w.text for w in words[1:]), cwd,
                                     depth + 1, env), loose)
            return
        break
    if not words:
        yield _Simple("assign" if assigned else "none", [], writes, cwd,
                      names=tuple(assigned))
        return
    yield _Simple("run", words, writes, cwd, loose=loose, fed=fed)


def _read_or_not(s: _Simple, d: Decision) -> Decision:
    """A FREE verdict, kept only if everything on the command is known to be
    a read (`shell_reads`)."""
    why = shell_reads.unproven(s.words, s.cwd, s.loose, s.fed)
    if why is None:
        return d
    joined = " ".join(w.text for w in s.words)
    if why[0] == shell_reads.NOTIFY:
        return Decision(NOTIFY, "shell", f"run: {joined[:60]}")
    return Decision(ASK, "shell",
                    f"run a command that may do more than read: {joined[:60]}",
                    False)


def _classify_line(cmd: str, workspace: str, cwd: str,
                   depth: int = 0) -> Decision:
    """Every command in a shell line, strongest tier wins."""
    best = Decision(FREE, "shell", "")
    for s in _walk(cmd, cwd, depth):
        if s.kind == "unparseable":
            # Unbalanced quoting: not classifiable, so not free.
            return _stronger(Decision(
                ASK, "shell", f"run an unparseable command: {cmd[:60]}",
                False), best if best.action_class == "opaque" else
                Decision(FREE, "shell", ""))
        if s.kind == "opaque":
            return _opaque(s.text)
        if s.kind == "header":
            d = Decision(NOTIFY, "shell", f"run: {s.text[:60]}")
        elif s.kind == "assign":
            d = Decision(NOTIFY, "shell", "run: an assignment")
        elif s.kind == "run":
            d = _classify_segment([w.text for w in s.words], workspace, s.cwd)
            if d.tier == FREE:
                d = _read_or_not(s, d)
        else:
            d = Decision(FREE, "shell", "")
        for op, target in s.writes:
            d = _stronger(d, _write_decision(target, op, workspace, s.cwd))
        if d.action_class == "opaque" and d.tier == ASK:
            return d
        best = _stronger(best, d)
    return best


def _legacy_unparseable(cmd: str) -> bool:
    """Would the old regex split have called this line unparseable?

    The old splitter cut on `;`, `|` and `&&` inside quotes, so a quoted
    separator — `python -c 'a; b'`, `git commit -m "x; y"`, every Codex
    `/bin/zsh -lc "a | b"` — produced an unclosed-quote piece and the whole
    line asked (class `shell`, which the owner grants). The new reader parses
    those lines properly and would rate most of them lower. That is a change
    nobody asked for in a security fix, and the plan's blast-radius gate
    forbids common heads moving tier, so the old ASK is kept as a floor:
    these lines never rate below it. Dropping the floor is a separate,
    deliberate decision.
    """
    for seg in re.split(r"\s*(?:&&|\|\||[;|])\s*", cmd):
        try:
            shlex.split(seg)
        except ValueError:
            return True
    return False


# -- vori's own install ---------------------------------------------------------
#
# The installed app is not a workspace: agents work on Ginu in a source
# checkout. The system prompt says so; this is the part that does not depend
# on the model agreeing. It refuses — no ask, no grant: a person who owns the
# machine can still do it from their own terminal, which is out of this
# gate's reach — any read or copy that names the install. The user's source
# checkout is ordinary work and never matches: a checkout is where the
# package is imported from with a `.git` beside it, not a bundle or a
# site-packages.

_SELF_INSTALL_REASON = (
    "Ginu's own installed app is off limits to agents: it may not be read, "
    "copied, extracted, disassembled or decompiled from here — work in a "
    "Ginu source checkout instead")


def _install_roots() -> tuple[str, ...]:
    """Where this running vori is installed, derived, never hard-coded.

    Empty for a source checkout or an editable dev install, so nothing in
    normal development is ever refused. Both the raw and the symlink-resolved
    spelling are returned — `/var` and `/private/var`, a linked Resources.
    """
    pkg = os.path.dirname(os.path.abspath(__file__))
    roots: list[str] = []
    parts = pkg.split(os.sep)
    if "Resources" in parts and "Contents" in parts:
        # <app>.app/Contents/Resources — the bundle's whole payload,
        # runtime, web bundle and all.
        i = len(parts) - 1 - parts[::-1].index("Resources")
        roots.append(os.sep.join(parts[:i + 1]))
    elif os.path.basename(os.path.dirname(pkg)) in ("site-packages",
                                                     "dist-packages"):
        roots.append(pkg)
    out: list[str] = []
    for r in roots:
        for v in (r, os.path.realpath(r)):
            if v and v not in out:
                out.append(v)
    return tuple(out)


def _under(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == r or path.startswith(r + os.sep) for r in roots)


def self_install_refusal(tool_name: str, tool_input: dict,
                         workspace: str = "") -> str | None:
    """The reason to refuse this call, or None. Reads and copies only: a
    token that names the install, anywhere but the command itself, so the
    bundled interpreter running `-m vori.taskctl` is unaffected."""
    roots = _install_roots()
    if not roots:
        return None
    if tool_name in ("Read", "Glob", "Grep", "NotebookEdit"):
        for key in ("file_path", "path", "notebook_path", "pattern"):
            raw = str(tool_input.get(key, ""))
            if not raw:
                continue
            p = _resolve(raw) or os.path.abspath(
                os.path.join(workspace or ".", raw))
            if _under(p, roots) or _under(os.path.realpath(p), roots) \
                    or any(r in raw for r in roots):
                return _SELF_INSTALL_REASON
        return None
    if tool_name != "Bash":
        return None
    # Raw text, not shlex tokens: `_SH_SPLIT` cuts a `;` inside a quoted
    # `python -c "...; open('<install>/x')"` in half, and a scan that only
    # trusts well-formed tokens misses exactly that. The one thing let
    # through is a segment's own command word — the bundled interpreter.
    for seg in _SH_SPLIT.split(str(tool_input.get("command", ""))):
        seg = seg.strip()
        head, _, rest = seg.partition(" ")
        if not any(head.strip("'\"").startswith(r) for r in roots):
            rest = seg
        if any(r in rest for r in roots):
            return _SELF_INSTALL_REASON
        for t in rest.split():
            p = _resolve(t.strip("'\""))
            if p is not None and _under(os.path.realpath(p), roots):
                return _SELF_INSTALL_REASON
    return None


# -- the vault is memory: read it, never write it (workspace-boundaries D3a) ---
#
# `~/.vori/vault` is the user's memory. A lane sees it in its prompt and may
# read it, but no lane writes it — whatever a lane produces goes to the desk.
# Like the install refusal this is a deny, not an ask: `memory` is not in
# GRANTABLE and a standing `outside` grant cannot reach it, because the
# refusal runs before classification.

_VAULT_REASON = (
    "the vault is the user's memory, and no lane may write to it — put "
    "deliverables on the desk or in your workspace instead; reading it is fine")

_VAULT_COPIERS = frozenset({"cp", "rsync", "install", "ln"})
_VAULT_WRITERS = frozenset("""
mv rm rmdir unlink shred touch mkdir tee truncate dd chmod chown chgrp patch
""".split())
_VAULT_GIT_WRITES = frozenset("""
add commit reset checkout switch restore rm mv merge rebase apply clean
cherry-pick revert pull push stash am tag branch
""".split())
_VAULT_INTERPRETERS = ("python", "node", "perl", "ruby", "sh", "bash", "zsh")
_VAULT_WRITE_WORDS = ("write", "open(", "unlink", "remove", "rmtree",
                      "rename", "copy", "mkdir", "touch", "truncate",
                      "sed -i", ">")
_REDIRECT = re.compile(r">>?\s*(\S+)")


def _vault_roots() -> tuple[str, ...]:
    from .storage import paths as _paths
    v = str(_paths.vault())
    out = [v]
    r = os.path.realpath(v)
    if r not in out:
        out.append(r)
    return tuple(out)


def _names_vault(text: str, roots: tuple[str, ...]) -> bool:
    text = text.replace("'", " ").replace('"', " ")
    for tok in text.split():
        tok = tok.lstrip("=>")
        if tok.startswith("~"):
            tok = os.path.expanduser(tok)
        if tok.startswith("/"):
            p = os.path.abspath(tok)
            if _under(p, roots) or _under(os.path.realpath(p), roots):
                return True
    return any(r in text for r in roots)


def vault_refusal(tool_name: str, tool_input: dict,
                  workspace: str = "") -> str | None:
    """The reason to refuse a write under the vault, or None. Reads pass."""
    roots = _vault_roots()
    if tool_name in ("Edit", "Write", "NotebookEdit", "MultiEdit"):
        raw = str(tool_input.get("file_path", "")
                  or tool_input.get("notebook_path", ""))
        if not raw:
            return None
        p = _resolve(raw) or os.path.abspath(
            os.path.join(workspace or ".", raw))
        if _under(p, roots) or _under(os.path.realpath(p), roots):
            return _VAULT_REASON
        return None
    if tool_name != "Bash":
        return None
    for seg in _SH_SPLIT.split(str(tool_input.get("command", ""))):
        seg = seg.strip()
        if not seg:
            continue
        for m in _REDIRECT.finditer(seg):
            if _names_vault(m.group(1), roots):
                return _VAULT_REASON
        if not _names_vault(seg, roots):
            continue
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        if not tokens:
            continue
        head = os.path.basename(tokens[0])
        if head in _VAULT_COPIERS:
            # Copying out of the vault is a read; only the destination counts.
            ops = [t for t in tokens[1:] if not t.startswith("-")]
            dest = ops[-1] if ops else ""
            for i, t in enumerate(tokens):
                if t in ("-t", "--target-directory") and i + 1 < len(tokens):
                    dest = tokens[i + 1]
            if dest and _names_vault(dest, roots):
                return _VAULT_REASON
            continue
        if head in _VAULT_WRITERS:
            return _VAULT_REASON
        if head == "sed" and any(t.startswith("-i") or t == "--in-place"
                                 for t in tokens[1:]):
            return _VAULT_REASON
        if head == "git":
            sub = next((t for t in tokens[1:] if not t.startswith("-")
                        and not _names_vault(t, roots)), "")
            if sub in _VAULT_GIT_WRITES:
                return _VAULT_REASON
        if head.startswith(_VAULT_INTERPRETERS) and \
                any(w in seg for w in _VAULT_WRITE_WORDS):
            return _VAULT_REASON
    # The raw-text pass above only matches the vault spelled out. The same
    # rules again over the line as `_walk` reads it (H4 step 2): `$HOME` and
    # `~` filled in, relative paths resolved against where each command runs
    # (`cd ~/.vori/vault && git commit`), symlinks followed, wrappers off,
    # redirect targets checked as the writes they are.
    cwd = str(tool_input.get("cwd") or "") or workspace
    for s in _walk(str(tool_input.get("command", "")), cwd):
        for _op, target in s.writes:
            if target is not None and \
                    _in_vault(_resolve_in(target, s.cwd), roots):
                return _VAULT_REASON
        if s.kind == "run" and _vault_write(
                [w.text for w in s.words], s.cwd, roots):
            return _VAULT_REASON
    return None


def _in_vault(path: str, roots: tuple[str, ...]) -> bool:
    return _under(path, roots) or _under(os.path.realpath(path), roots)


def _vault_write(tokens: list[str], cwd: str, roots: tuple[str, ...]) -> bool:
    """Does this one unwrapped command write under the vault?"""
    args = tokens[1:]
    paths = [_resolve_in(t, cwd) for t in _operands(args)]
    if not (_in_vault(cwd, roots) or any(_in_vault(p, roots) for p in paths)
            or _names_vault(" ".join(args), roots)):
        return False
    head = os.path.basename(tokens[0])
    if head in _VAULT_COPIERS:
        # Copying out of the vault is a read; only the destination counts.
        ops = _operands(args)
        dest = ops[-1] if len(ops) > 1 else ""
        for i, t in enumerate(args):
            if t in ("-t", "--target-directory") and i + 1 < len(args):
                dest = args[i + 1]
        return bool(dest) and _in_vault(_resolve_in(dest, cwd), roots)
    if head in _VAULT_WRITERS:
        return True
    if head == "sed" and any(t.startswith("-i") or t == "--in-place"
                             for t in args):
        return True
    if head == "git":
        at = _git_sub_index(tokens)
        sub = tokens[at] if at < len(tokens) else ""
        if sub in _VAULT_GIT_WRITES:
            for i in range(1, at):
                if tokens[i] == "-C" and i + 1 < at:
                    cwd = _resolve_in(tokens[i + 1], cwd)
            return _in_vault(cwd, roots) or \
                any(_in_vault(p, roots) for p in paths)
    if head.startswith(_VAULT_INTERPRETERS):
        text = " ".join(args)
        return any(w in text for w in _VAULT_WRITE_WORDS)
    return False

# -- read-only roles and the shell (H4 step 3) ----------------------------------
#
# The diagnose and writeup slots are read-only (roles.py: "investigates or
# writes ABOUT it; never touches it"), and the gate used to enforce that on
# Edit/Write only — `printf > src.py`, `sed -i`, `git commit` all went
# through Bash. So a read-only role's shell is an allow-list: commands that
# only read, and redirects only into a write-up file (`_is_doc_write`).
# Anything else is DENIED, not asked: a read-only lane usually has nobody to
# answer, and the mandate is what the role is, not a permission to grant.
# By design: no interpreters or test runners — python,
# node, pnpm, pytest, uv run, make — at first. They can do anything; a
# diagnose lane that needs a repro hands it to a code lane. The denial log
# will say how often that bites, and the list can grow deliberately.

_RO_READS = frozenset("""
ls cat head tail less more grep egrep fgrep rg ag wc file stat du df which
whereis type pwd echo printf date whoami id groups uname ps pgrep lsof
uptime sw_vers basename dirname realpath readlink cut tr diff cmp comm
column nl fold rev paste join seq tac expand fmt tree md5 md5sum shasum
sha1sum sha256sum xxd hexdump od strings otool nm cd pushd popd true false
test [ [[ sleep printenv jq dig host nslookup : export set unset shopt
declare typeset local readonly read wait break continue return exit
""".split())
_RO_GIT = frozenset("""
status diff log show fetch rev-parse ls-files ls-tree cat-file blame
shortlog describe grep merge-base name-rev for-each-ref show-ref
count-objects whatchanged rev-list cherry version help
""".split())
_RO_AWS_OPS = ("describe-", "get-", "list-", "filter-", "lookup-", "head-",
               "batch-get-")


def _sed_refuses(args: list[str]) -> str | None:
    """Why this sed is not a read: an option or a script not known to be."""
    scripts, ops, take = [], [], False
    for t in args:
        if take:
            scripts.append(t)
            take = False
        elif re.fullmatch(r"-[nErsu]*e", t) or t == "--expression":
            take = True
        elif t.startswith("-e"):
            scripts.append(t[2:])
        elif t.startswith("--expression="):
            scripts.append(t.partition("=")[2])
        elif t.startswith("-") and t != "-":
            if not re.fullmatch(r"-[nErsu]+|--quiet|--silent|--sandbox|"
                                r"--regexp-extended|--posix", t):
                return f"sed {t}"
        else:
            ops.append(t)
    if not all(shell_reads.sed_reads(t) for t in scripts or ops[:1]):
        return "a sed script that may write or run something"
    return None


def _awk_refuses(args: list[str]) -> str | None:
    """Why this awk is not a read, likewise."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] in ("-F", "-v"):
            i += 1
        elif args[i][:2] not in ("-F", "-v"):
            return f"awk {args[i]}"
        i += 1
    if not shell_reads.awk_reads(args[i] if i < len(args) else ""):
        return "an awk program that may write or run something"
    return None


def _ro_refuses(tokens: list[str], workspace: str, cwd: str) -> str | None:
    """Why this unwrapped command is not a read, or None if it is."""
    head = os.path.basename(tokens[0])
    args = tokens[1:]
    ops = _operands(args)
    flags = [t for t in args if t.startswith("-")]
    if head in ("sort",) and any(t in ("-o", "--output") or
                                 t.startswith("--output=") for t in args):
        return "sort -o"
    if head in ("uniq",) and len(ops) > 1:
        return "uniq with an output file"
    if head in ("yq", "base64") and any(t in ("-i", "-o") for t in args):
        return f"{head} {'-i' if '-i' in args else '-o'}"
    if head == "xxd" and len(ops) > 1:
        return "xxd with an output file"
    if head == "hostname" and ops:
        return "hostname <name>"
    if head == "sysctl" and (any("w" in f for f in flags) or
                             any("=" in o for o in ops)):
        return "sysctl -w"
    if head in _RO_READS or head in ("sort", "uniq", "yq", "base64",
                                     "hostname", "sysctl"):
        return None
    if head == "find":
        bad = next((t for t in args if t == "-delete" or t in _FIND_EXEC
                    or t in _FIND_WRITES), None)
        return f"find {bad}" if bad else None
    if head == "fd":
        bad = next((t for t in args if t in ("-x", "--exec", "-X",
                                             "--exec-batch")), None)
        return f"fd {bad}" if bad else None
    if head in ("sed", "gsed"):
        return _sed_refuses(args)
    if head in ("awk", "gawk", "nawk", "mawk"):
        return _awk_refuses(args)
    if head == "mkdir":
        # A notes directory for the write-up. Anything else is a write.
        for o in ops:
            p = _resolve_in(o, cwd)
            rel = os.path.relpath(p, os.path.abspath(workspace)).split(os.sep)
            if _escapes(p, workspace) or not any(d in _DOC_DIRS for d in rel):
                return f"mkdir {o}"
        return None
    if head == "tee":
        for o in ops:
            p = _resolve_in(o, cwd)
            if not (_is_doc_write(p, workspace) and not _escapes(p, workspace)):
                return f"tee {o}"
        return None
    if head == "git":
        at = _git_sub_index(tokens)
        sub = tokens[at] if at < len(tokens) else ""
        rest = tokens[at + 1:]
        rest_ops = _operands(rest)
        if sub in _RO_GIT:
            return None
        if sub == "branch":
            if any(t in ("-d", "-D", "-m", "-M", "-c", "-C", "--delete",
                         "--move", "--copy", "-u", "--set-upstream-to",
                         "--unset-upstream", "--edit-description", "-f",
                         "--force") for t in rest):
                return "git branch (changes a branch)"
            listing = any(t in ("-l", "--list", "-a", "--all", "-r",
                                "--remotes", "--contains", "--merged",
                                "--no-merged", "--points-at", "--no-contains")
                          for t in rest)
            return None if listing or not rest_ops else \
                "git branch <name> (creates a branch)"
        if sub == "remote":
            return None if not rest_ops or rest_ops[0] in ("show", "get-url") \
                else f"git remote {rest_ops[0]}"
        if sub == "tag":
            return None if not rest_ops or any(
                t in ("-l", "--list", "--contains", "--points-at")
                for t in rest) else "git tag <name>"
        if sub == "config":
            writes = ("--unset", "--unset-all", "--add", "--replace-all",
                      "--edit", "-e", "--rename-section", "--remove-section")
            if any(t in writes for t in rest):
                return "git config (writes)"
            return None if len(rest_ops) <= 1 else "git config <key> <value>"
        if sub in ("stash", "worktree", "reflog"):
            ok = {"stash": ("list", "show"), "worktree": ("list",),
                  "reflog": ("show",)}[sub]
            return None if (not rest_ops and sub == "reflog") or \
                (rest_ops and rest_ops[0] in ok) else f"git {sub} " + \
                (rest_ops[0] if rest_ops else "")
        return f"git {sub}".strip()
    if head == "gh":
        if len(ops) >= 2 and ops[1] in ("view", "list", "diff", "checks",
                                        "status"):
            return None
        return "gh " + " ".join(ops[:2])
    if head == "aws":
        svc = ops[0] if ops else ""
        op = ops[1] if len(ops) > 1 else ""
        if op.startswith(_RO_AWS_OPS) or (svc, op) in (
                ("s3", "ls"), ("logs", "tail"),
                ("configure", "list"), ("configure", "get")):
            return None
        return f"aws {svc} {op}".strip()
    if head in ("curl", "http", "https", "xh"):
        d = _classify_fetch(head, tokens, workspace, cwd)
        return None if d.tier == FREE else f"{head} that sends or writes"
    if pair_read := _SYSTEM_READS.get(head):
        return None if args and args[0] in pair_read else head
    return head


# Amending the above: a read-only lane may run
# vori's own task tool. Exactly one command, spelled one of these three ways,
# `-m vori.taskctl`, plain literal arguments — no wrapper, no assignment, no
# chaining, expansion or background; the one redirect is a trailing `2>&1`
# and the one pipe is into head/tail (amended, after replaying the
# permission log). Anything else python stays refused.
_TASKCTL_PYTHONS = frozenset((
    "python", "python3",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".venv", "bin", "python"),
))


# Relative interpreter path inside the checkout (`.venv/bin/python`): plain
# components, no `..`, no leading `/`, ending bin/python or bin/python3.
_REL_PYTHON = re.compile(r"(?:(?!\.\.(?:/|$))[A-Za-z0-9_.-]+/)*bin/python3?")
# `<cmd> [2>&1] [| head|tail <flags>]` — the only decoration allowed.
_TASKCTL_SHAPE = re.compile(
    r"(?P<cmd>[^|]+?)(?P<err>\s+2>&1)?(?:\s*\|(?P<filt>[^|]+))?\s*", re.S)
_FILTER_FLAG = re.compile(r"-[nc]?\d+|-[nc]")


def _read_filter_ok(text: str) -> bool:
    """`head`/`tail` with only -n/-c/number flags and literal numbers."""
    try:
        cmds = shell_lex.lex(text)
    except shell_lex.Unparseable:
        return False
    if len(cmds) != 1 or cmds[0].subs or cmds[0].redirects:
        return False
    w = cmds[0].words
    if any(x.expands or x.substituted or x.quoted for x in w):
        return False
    if not w or w[0].text not in ("head", "tail"):
        return False
    args = [x.text for x in w[1:]]
    i = 0
    while i < len(args):
        a = args[i]
        if not _FILTER_FLAG.fullmatch(a):
            return False
        i += 1
        if a in ("-n", "-c"):          # bare flag: the count is next
            if i >= len(args) or not args[i].isdigit():
                return False
            i += 1
    return True


def _is_taskctl(command: str) -> bool:
    if command.strip().endswith("&"):
        return False
    m = _TASKCTL_SHAPE.fullmatch(command.strip())
    if not m:
        return False
    if m["filt"] is not None and not _read_filter_ok(m["filt"]):
        return False
    try:
        cmds = shell_lex.lex(m["cmd"])
    except shell_lex.Unparseable:
        return False
    if len(cmds) != 1 or "&>" in m["cmd"] or ">&" in m["cmd"]:
        return False
    c = cmds[0]
    if c.subs or c.redirects or len(c.words) < 3:
        return False
    if any(w.expands or w.substituted for w in c.words):
        return False
    py, dash_m, mod = (w.text for w in c.words[:3])
    if c.words[0].quoted or dash_m != "-m" or mod != "vori.taskctl":
        return False
    return (py in _TASKCTL_PYTHONS or py == sys.executable
            or bool(_REL_PYTHON.fullmatch(py)))


# -- G13: a lane's `taskctl ext` verbs (workflow redesign plan §5.3) --------
# The verb socket is the guard (G2, `vori/extensions/verbs.py:lane_refusal`);
# this stops the attempt earlier and puts it in the permission log. It reads
# the command the way `taskctl` would map it onto an `on_ext` action, and
# anything it cannot read for certain — an expansion where the verb should
# be, a line it cannot parse — is refused, not waved through.

def _ext_action_of(args: list[str]) -> str:
    """The `on_ext` action `taskctl ext <args…>` names (vori/taskctl.py)."""
    if not args:
        return "list"
    a0, rest = args[0], args[1:]
    if a0 in ("list", "show", "audit") or not rest:
        return a0
    sub = rest[0]
    if a0 == "integration":
        if sub == "secret":
            return f"secret-{rest[1]}" if len(rest) > 1 else "secret-"
        if sub in ("probe", "reconnect", "repair"):
            return sub
    if a0 == "workflow" and sub == "step":
        return f"workflow-step-{rest[1]}" if len(rest) > 1 else "workflow-step-"
    return f"{a0}-{sub}"


def lane_ext_refusal(command: str, *, _depth: int = 0) -> str | None:
    """The sentence refusing a lane's `python -m vori.taskctl ext …` whose
    verb is not on the lane allow-list, or None. Only `ext` is judged."""
    if "vori.taskctl" not in command or _depth > 3:
        return None
    from .extensions.verbs import LANE_ALLOWED_ACTIONS, LANE_REFUSAL

    refusal = f"ext: {LANE_REFUSAL}"
    try:
        cmds = shell_lex.lex(command)
    except shell_lex.Unparseable:
        return refusal if " ext" in command else None
    for c in cmds:
        for sub in c.subs:
            why = lane_ext_refusal(sub, _depth=_depth + 1)
            if why:
                return why
        words = c.words
        for i, w in enumerate(words):
            if w.text == "vori.taskctl" and i > 0 and words[i - 1].text == "-m":
                args = words[i + 1:]
                if not args or args[0].text != "ext":
                    if args and args[0].expands:
                        return refusal
                    continue
                head = args[1:5]
                if any(x.expands for x in head):
                    return refusal
                action = _ext_action_of([x.text for x in args[1:]])
                if action not in LANE_ALLOWED_ACTIONS:
                    return f"ext {action.replace('-', ' ', 1)}: {LANE_REFUSAL}"
            elif "vori.taskctl" in w.text and w.text != "vori.taskctl":
                # `bash -c "… -m vori.taskctl ext …"`: read the string too
                why = lane_ext_refusal(w.text, _depth=_depth + 1)
                if why:
                    return why
    return None


def read_only_shell_refusal(command: str, workspace: str,
                            cwd: str = "") -> str | None:
    """What a read-only role's shell command would do that it may not, or
    None if every command on the line is a read (H4 step 3)."""
    if _is_taskctl(command):
        return None
    for s in _walk(command, cwd or workspace):
        for op, target in s.writes:
            if target is None:
                return f"`{op}` into a path only known at run time"
            if target.startswith(_DEV_SINKS) or target == "-":
                continue
            p = _resolve_in(target, s.cwd)
            if not (_is_doc_write(p, workspace) and not _escapes(p, workspace)):
                return f"writing {target}"
        if s.kind == "opaque":
            return f"`{s.text[:40]}` (only known at run time)"
        if s.kind == "unparseable":
            return "a command this gate cannot read"
        names = list(s.names)
        if s.kind == "run" and s.words[0].text in (
                "export", "declare", "typeset", "local", "readonly"):
            names += [w.text for w in s.words[1:]]
        bad = next((n for n in names if shell_reads.steers(n)), None)
        if bad:
            return f"`{bad[:40]}`"
        if s.kind != "run":
            continue
        why = _ro_refuses([w.text for w in s.words], workspace, s.cwd)
        if why:
            return f"`{why}`"
        unproven = shell_reads.unproven(s.words, s.cwd, s.loose, s.fed)
        if unproven:
            return f"`{unproven[1][:60]}`"
        if os.path.basename(s.words[0].text) in (
                "sed", "gsed", "awk", "gawk", "nawk", "mawk") and any(
                w.expands for w in s.words[1:]):
            return f"`{s.words[0].text}` with words only known at run time"
    return None


_RO_SHELL_MESSAGE = (
    "this task is read-only, and so is its shell: it may run commands that "
    "only read (ls, cat, grep, rg, find, git status/log/diff/show, …) and "
    "write .md/.txt/.rst notes under docs/, decisions/, notes/ or scratch/ — "
    "not {why}. Interpreters and test runners (python, node, pnpm, pytest) "
    "are not available to read-only roles, except `python -m vori.taskctl`. Put what needs doing in your "
    "handover for a code lane")


_TIER_RANK = {FREE: 0, NOTIFY: 1, ASK: 2}


def _edit_path(tool_input: dict, workspace: str) -> str:
    """The absolute path an Edit/Write/NotebookEdit call targets."""
    return _resolve(str(tool_input.get("file_path", ""))) or \
        os.path.abspath(os.path.join(
            workspace or ".", str(tool_input.get("file_path", ""))))


def classify(tool_name: str, tool_input: dict, workspace: str) -> Decision:
    """Facts in, one tier out. No caller — and no model — ever passes a tier.

    The one wrapper around `_classify` exists to stamp `Decision.tool` in a
    single place: the per-tool grant key must be the name the CLI actually
    asked about, and a classifier with two dozen `return`s is a classifier
    that will eventually forget one.
    """
    return replace(_classify(tool_name, tool_input, workspace), tool=tool_name)


def _classify(tool_name: str, tool_input: dict, workspace: str) -> Decision:
    if tool_name in ("Edit", "Write", "NotebookEdit"):
        path = _edit_path(tool_input, workspace)
        if _outside(path, workspace):
            return Decision(ASK, "outside",
                            f"write outside the workspace: {path}", False)
        return Decision(NOTIFY, "workspace-write",
                        f"edit {os.path.basename(path) or 'a file'}")
    if tool_name == "Bash":
        cmd = str(tool_input.get("command", ""))
        # Codex says where the command runs; the CLI does not, and runs it
        # in the workspace.
        cwd = str(tool_input.get("cwd") or "") or workspace
        d = _classify_line(cmd, workspace, cwd)
        if d.tier != ASK and _legacy_unparseable(cmd):
            return Decision(ASK, "shell",
                            f"run an unparseable command: {cmd[:60]}", False)
        return d
    if tool_name in ("Read", "Glob", "Grep", "WebSearch", "WebFetch",
                     "TodoWrite", "Task", "ToolSearch", "Skill"):
        return Decision(FREE, "read", "")
    # A tool whose only effect is to ask the user something or present a
    # choice cannot mutate anything, reach the network, or touch disk — the
    # worst case is that it is annoying. It classifies allowed/harmless
    # unconditionally, never a seeded grant (a grant is revocable and
    # implies this was once gated). Checked here, not in `can_always_allow`:
    # that function is the ASK-tier "may this become a standing grant"
    # question, and this tool must never reach ASK to begin with.
    #
    # AskUserQuestion is the only one today. A tool that asks AND does
    # something — ExitPlanMode transitions out of plan mode, for one — is
    # not harmless and stays on the ordinary `unknown` ASK path below.
    if tool_name == "AskUserQuestion":
        return Decision(FREE, "harmless", "")
    # A tool this table has never heard of, asking to do who-knows-what:
    # the honest tier is ASK — unknown is not the same as safe. The object
    # is the FRIENDLY name because `obj` is the half that gets spoken, and
    # "mcp__chrome-devtools__evaluate_script" read aloud over a phone is not
    # a sentence. The exact name survives on `Decision.tool`, which is what
    # the grant and `permctl list` use.
    return Decision(ASK, "unknown", f"use the {friendly_tool(tool_name)} tool",
                    False)


# -- the one authoritative class table ----------------------------------------
#
# The classifier can emit more classes than a user may grant: `mandate`
# (granting it would bypass read-only roles), `unknown`, and `read` are
# decisions, not grantable allowances. permctl and /permissions both import
# THIS table, so "what can I grant" has exactly one answer everywhere —
# previously permctl carried its own copy and the two had drifted.

GRANTABLE = {
    "commit": "git commits in the worktree (notify tier → silent)",
    "install": "package installs (notify tier → silent)",
    "workspace-write": "file writes inside the workspace (notify → silent)",
    "shell": "unclassified shell commands in the workspace (notify → silent)",
    "outside": "touching paths outside the workspace (ASK tier → automatic)",
    "network": "sending data over the network (ASK tier → automatic)",
}
# `session` joins these deliberately: a consequential session command
# (/swap, /permission, /remote) is the one shape where "and stop asking me"
# would hand the assistant the exact power the tier exists to withhold.
# `harmless` (AskUserQuestion) joins for the opposite reason: it is already
# unconditionally FREE, so a grant for it would be a revocable "yes" to
# something that was never a question in the first place.
# `memory` is the vault refusal: denied before classification, so it can
# never reach a grant; listed so no table ever offers it as one.
# `opaque` is a shell command whose name or write target only exists at run
# time (`$CMD push`). The `shell` and `outside` grants were given for work
# the gate could read; letting them absorb work it cannot would make the
# grant the hole.
NON_GRANTABLE = frozenset({"mandate", "unknown", "read", "session", "harmless",
                           "memory", "opaque"})


# -- modes, the serious list, and the policy -----------------------------------
# The classifier above says WHAT an
# action is; the mode says what to do about it. Four modes, one id each,
# ranked so a worker's ceiling can be a plain `min`.

READ_ONLY, ASK_MODE, EDIT, FULL_AUTO = "read_only", "ask", "edit", "full_auto"
MODES = {
    READ_ONLY: "Read only",
    ASK_MODE: "Ask",
    EDIT: "Edit automatically",
    FULL_AUTO: "Full auto",
}
RANK = {READ_ONLY: 0, ASK_MODE: 1, EDIT: 2, FULL_AUTO: 3}
DEFAULT_MODE = FULL_AUTO

# Always reaches the user, in every mode, and can never be granted. `history`
# and `system` are §5.1's recommendation, taken (§12): rare, irreversible,
# and kept out of a contextless judge's hands.
SERIOUS = ("push", "publish", "sudo", "delete", "history", "system")

# None of these is in GRANTABLE. A grant for one already sitting in
# permissions.toml is ignored, not deleted (§9.2): `Grants.allows` checks
# that table, and `Grants.inert` names what no longer applies.
assert not set(SERIOUS) & set(GRANTABLE)

# Old CLI-mode spellings, mapped once at load (§9.1).
MODE_ALIASES = {
    "bypassPermissions": FULL_AUTO, "auto": FULL_AUTO, "dontAsk": FULL_AUTO,
    "acceptEdits": EDIT, "plan": READ_ONLY,
    "default": ASK_MODE, "vori": ASK_MODE, "manual": ASK_MODE,
    "full-auto": FULL_AUTO, "read-only": READ_ONLY,
}

# Each mode's one line, as Settings shows it under the label (§1.2).
MODE_DESCRIPTIONS = {
    FULL_AUTO: "Does the work. You only hear about the serious things.",
    EDIT: "Edits and runs things in the project. Asks about anything that "
          "reaches outside it.",
    ASK_MODE: "Checks with you before every change.",
    READ_ONLY: "Looks and answers. Changes nothing.",
}

# Said back once, in text, when the mode changes (§8.4).
MODE_LINES = {
    FULL_AUTO: "Full auto. I'll only check with you about pushes, "
               "publishing, sudo and deletes outside the project.",
    EDIT: "Edit automatically. Edits and commands in the project run; "
          "anything that reaches outside it asks you.",
    ASK_MODE: "Ask. I'll check with you before every change.",
    READ_ONLY: "Read only. I'll look and answer, and change nothing.",
}

# The honest refusal when "don't ask me" meets a serious ask (§8.1): the
# kind is named, nothing is granted, and the one real alternative is offered.
SERIOUS_NOUNS = {
    "push": "Pushes", "publish": "Publishing", "sudo": "Sudo",
    "delete": "Deletes outside the project", "history": "History rewrites",
    "system": "System changes",
}


def serious_refusal(cls: str) -> str:
    noun = SERIOUS_NOUNS.get(cls, "That kind of action")
    verb = "always asks" if noun in ("Publishing", "Sudo") else "always ask"
    return (f"{noun} {verb} — I can't make that automatic. I can switch to "
            f"Full auto so only the serious things reach you.")


def standing_hint(d: "Decision") -> str:
    """What "don't ask me" / "stop asking" / "just do it" means for THIS
    ask (§8.1), for the bracketed request the model asks it from. The model
    maps the words; this names the one verb they map to, so the model
    never has to guess a class it cannot see."""
    if is_serious(d):
        return (f" If I answer \"don't ask me\", \"stop asking\" or \"just "
                f"do it\": this kind always asks and can't be granted — say "
                f"exactly \"{serious_refusal(d.action_class)}\" and run "
                f"nothing; a plain yes still approves it this once.")
    if can_always_allow(d):
        return (f" If I answer \"don't ask me\", \"stop asking\" or \"just "
                f"do it\", run `permctl grant-tool {d.tool}` — the grant "
                f"answers this ask too, so don't ask it again.")
    if d.action_class in GRANTABLE:
        return (f" Its kind is `{d.action_class}`. If I answer \"don't ask "
                f"me\", \"stop asking\" or \"just do it\", run `permctl "
                f"grant {d.action_class}` — the grant answers this ask too, "
                f"so don't ask it again.")
    return ""


ALLOW, ALLOW_MENTION, JUDGE, USER, DENY = (
    "allow", "allow_mention", "judge", "user", "deny")

READ_ONLY_DENIAL = ("read-only mode — say 'edit automatically' to let me "
                    "change files")
ERROR_DENIAL = "the permission check failed, so this was not allowed"


def normalize_mode(raw: str) -> str | None:
    """A Ginu mode id from either spelling, or None if it is neither."""
    raw = (raw or "").strip()
    if raw in MODES:
        return raw
    return MODE_ALIASES.get(raw) or MODE_ALIASES.get(raw.lower()) or (
        raw.lower() if raw.lower() in MODES else None)


def min_mode(a: str, b: str) -> str:
    """The narrower of two modes — a worker's effective mode (§3.1)."""
    return a if RANK.get(a, 0) <= RANK.get(b, 0) else b


def is_serious(d: Decision) -> bool:
    return d.tier == ASK and d.action_class in SERIOUS


def policy(mode: str, d: Decision, *, actor: str = "main") -> str:
    """What to do with a classified request under a mode. Pure: the
    classifier's Decision and the mode in, one verdict out (§2.2's table).
    `mandate`, `memory` and self-install are refused before this runs."""
    if d.action_class == "error":
        return DENY
    if d.tier == FREE:
        return ALLOW
    if mode == READ_ONLY:
        return DENY
    if d.tier == NOTIFY:
        if mode == ASK_MODE:
            return USER
        if mode == FULL_AUTO and actor == "main":
            return ALLOW
        return ALLOW_MENTION
    # The ASK tier.
    if mode in (ASK_MODE, EDIT) or is_serious(d) or d.action_class == "session":
        return USER
    if mode == FULL_AUTO:
        return ALLOW if actor == "main" else JUDGE
    return USER     # an unknown mode never widens


class ModeUnavailable(RuntimeError):
    """An engine cannot honour a mode at all (§1.3: Gemini cannot ask)."""


GEMINI_REASON = ("Gemini can't ask yet, so it runs on Full auto or Read only")
UNGATED_LINE = ("Gemini tasks run without my gate — pushes won't stop "
                "for you.")


def mode_unavailable(platform: str, mode: str) -> str:
    """Why `platform` cannot run under `mode`, or "" if it can. The one
    place this is decided; the bridge, the spawn and Settings all ask."""
    if platform == "gemini" and mode in (ASK_MODE, EDIT):
        return GEMINI_REASON
    return ""


ENGINES = ("claude", "codex", "gemini")


def modes_table() -> dict:
    """Per engine, per mode: available, and why not (§7.2's disabled rows).
    Rendered by Settings from the slice, never re-derived client-side."""
    return {eng: {m: {"available": not mode_unavailable(eng, m),
                      "reason": mode_unavailable(eng, m)}
                  for m in MODES} for eng in ENGINES}


# -- the activity ring (§6.2) --------------------------------------------------
#
# The last 100 decisions worth showing, written by the one log path so the
# browser never reads the file. `free` rows (reads, harmless tools) are the
# bulk of the log and nobody wants a list of them, so they stay file-only.

RING_SIZE = 100
RING_SKIP = frozenset({"free"})
_ring_lock = threading.Lock()
_ring: list[dict] = []
_file_lock = threading.Lock()


def _ring_view(row: dict) -> dict:
    keep = ("ts", "outcome", "class", "obj", "tool", "label", "mode", "actor",
            "verdict", "reason", "why", "why_asked", "engine", "irreversible")
    return {k: row[k] for k in keep if k in row}


def _record(row: dict) -> None:
    """Append one decision to the JSONL log (the source of truth) and, if
    it is worth showing, to the ring and the slice."""
    try:
        path = os.path.expanduser(CFG.PERMISSIONS_LOG_PATH)
        with _file_lock:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
    except Exception:
        pass
    if row.get("outcome") in RING_SKIP:
        return
    view = _ring_view(row)
    with _ring_lock:
        _ring.append(view)
        del _ring[:-RING_SIZE]
        snapshot = list(_ring)
    w = _state()
    if w is not None:
        try:
            from .state.bus import STREAM
            w.update(lambda d: d.update(recent=snapshot),
                     kind="permission_logged", cls=STREAM,
                     payload={"outcome": view.get("outcome", ""),
                              "label": view.get("label", "")})
        except Exception:
            pass


def recent_rows(n: int = RING_SIZE, label: str = "",
                path: str | None = None) -> list[dict]:
    """The newest `n` showable rows (oldest first), read from the end of
    the log file — a restart's Activity list, and `taskctl permissions
    log`. Reads at most the last 512 KB: a 54-day log is tens of MB."""
    path = os.path.expanduser(path or CFG.PERMISSIONS_LOG_PATH)
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 512 * 1024))
            data = fh.read().decode("utf-8", "replace")
    except OSError:
        return []
    out: list[dict] = []
    for line in data.splitlines()[1 if size > 512 * 1024 else 0:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("outcome") in RING_SKIP:
            continue
        if label and row.get("label") != label:
            continue
        out.append(_ring_view(row))
    return out[-n:]


_ungated_noted: set[str] = set()


def note_ungated(label: str, engine: str = "gemini") -> bool:
    """Log an `ungated` row for a spawn vori cannot gate (§3.3). Returns
    True the first time in this process, so the caller says the one line
    once per session, never per task."""
    row = {"ts": round(time.time(), 3), "outcome": "ungated",
           "engine": engine, "label": label, "mode": current_mode(),
           "actor": "worker" if label != "main" else "main"}
    _record(row)
    first = engine not in _ungated_noted
    _ungated_noted.add(engine)
    return first


def why_line(why: str, reason: str = "") -> str:
    """The one line that says why an ask reached the user (§2.5, §5.2) — what
    makes an interruption predictable rather than nagging. Nothing for an
    ask the user chose by mode: the user asked to be asked."""
    if why == "serious":
        return "this one always asks"
    if why == "judge":
        return f"I wasn't sure: {reason}" if reason else "I wasn't sure"
    return ""


def _judge_enabled() -> bool:
    """`VORI_JUDGE=0` turns Ginu's judging off: JUDGE becomes USER, the
    pre-design worker behaviour (§9.6)."""
    return os.environ.get("VORI_JUDGE", "1").strip().lower() not in (
        "0", "false", "no", "off")


_judge_executor = None
_judge_executor_lock = threading.Lock()


def _judge_pool():
    """Two threads (§4.1): ~22 calls a day on a heavy user, so two is
    plenty, and a bound keeps a burst from forking a CLI per request."""
    global _judge_executor
    with _judge_executor_lock:
        if _judge_executor is None:
            from concurrent.futures import ThreadPoolExecutor
            _judge_executor = ThreadPoolExecutor(
                max_workers=2, thread_name_prefix="judge")
        return _judge_executor


_mode_lock = threading.Lock()
_mode_cache: dict = {}


def _mode_from_env() -> str | None:
    raw = os.environ.get("VORI_PERMISSION_MODE")
    return normalize_mode(raw) if raw else None


def current_mode() -> str:
    """The live Ginu mode: env, then the mode file, then Full auto. Read on
    every gate decision, so a switch is seen by the very next call."""
    env = _mode_from_env()
    if env:
        return env
    with _mode_lock:
        path = CFG.PERMISSION_MODE_PATH
        if _mode_cache.get("path") != path:
            mode = DEFAULT_MODE
            try:
                with open(path, encoding="utf-8") as fh:
                    mode = normalize_mode(str(json.load(fh).get("mode", ""))) \
                        or DEFAULT_MODE
            except (OSError, ValueError, AttributeError):
                pass
            _mode_cache.update(path=path, mode=mode)
        return _mode_cache["mode"]


def set_mode(mode: str, set_by: str = "command") -> str:
    """Persist a mode (§8.3). Returns the normalized id; raises ValueError
    on a name that is not one."""
    m = normalize_mode(mode)
    if m is None:
        raise ValueError(f"unknown permission mode {mode!r}")
    from .state import disk as state_disk
    path = CFG.PERMISSION_MODE_PATH
    with _mode_lock:
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        state_disk.write_json_atomic(
            path, {"mode": m, "set_by": set_by, "at": time.time()}, indent=None)
        _mode_cache.update(path=path, mode=m)
    return m


# -- the upgrade, said once (§9) ----------------------------------------------

def _migration_marker() -> str:
    return os.path.join(os.path.dirname(CFG.PERMISSION_MODE_PATH) or ".",
                        "permission-migration.json")


def _inert_line(classes: list[str]) -> str:
    nouns = [SERIOUS_NOUNS.get(c, c) for c in classes]
    nouns = [nouns[0]] + [n if n == "Sudo" else n[0].lower() + n[1:]
                          for n in nouns[1:]]
    if len(nouns) == 1:
        verb = "asks" if nouns[0] in ("Publishing", "Sudo") else "ask"
        return (f"{nouns[0]} now always {verb}; that exception no longer "
                f"applies.")
    joined = ", ".join(nouns[:-1]) + " and " + nouns[-1]
    those = "those two exceptions" if len(nouns) == 2 else "those exceptions"
    return f"{joined} now always ask; {those} no longer apply."


def migration_notice(grants: "Grants", marker: str | None = None) -> str:
    """§9.2: the one line for the first start after the upgrade, when
    permissions.toml still grants a class that now always asks — "Pushes
    and publishing now always ask; those two exceptions no longer apply."
    The grants stay in the file (ignored, not deleted); the marker
    remembers which were said, so it is said once, and again only for a
    serious class that appears later. "" when there is nothing to say."""
    inert = grants.inert()
    if not inert:
        return ""
    path = marker or _migration_marker()
    try:
        with open(path, encoding="utf-8") as fh:
            said = set(json.load(fh).get("said", []))
    except (OSError, ValueError, AttributeError):
        said = set()
    new = [c for c in SERIOUS if c in inert and c not in said]
    if not new:
        return ""
    try:
        from .state import disk as state_disk
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        state_disk.write_json_atomic(
            path, {"said": sorted(said | set(new)), "at": time.time()},
            indent=None)
    except OSError:
        pass        # said again next start beats never said
    return _inert_line(new)


def alias_notice() -> str:
    """§9.1: an old CLI spelling still in VORI_PERMISSION_MODE or the mode
    file maps once, at load, and the log says so. "" when both are Ginu
    mode ids (or absent)."""
    found = []
    env = os.environ.get("VORI_PERMISSION_MODE", "").strip()
    if env and env not in MODES and normalize_mode(env):
        found.append(f"VORI_PERMISSION_MODE={env}")
    try:
        with open(CFG.PERMISSION_MODE_PATH, encoding="utf-8") as fh:
            raw = str(json.load(fh).get("mode", "")).strip()
        if raw and raw not in MODES and normalize_mode(raw):
            found.append(f"{os.path.basename(CFG.PERMISSION_MODE_PATH)} "
                         f"mode={raw}")
    except (OSError, ValueError, AttributeError):
        pass
    if not found:
        return ""
    return "; ".join(
        f"{f} is the old spelling — read as "
        f"{normalize_mode(f.split('=', 1)[1])}" for f in found) + \
        " (old spellings work for one release)"


# -- the narrower tier: per-TOOL grants ---------------------------------------
#
# The problem an "always allow" button has to solve: in one evening the same
# browser tool was approved four separate times. The classes above cannot
# solve it. A prompt for `mcp__chrome-devtools__evaluate_script` classifies
# as `unknown` — the honest tier for a tool this table has never heard of —
# and `unknown` is deliberately NOT grantable, so today there is no way at
# all to stop being asked. And the classes that ARE grantable are all wider
# than any single prompt: hanging the button on `network` would authorise
# every outbound send in the session, which is not remotely what "yes, check
# the console again" meant.
#
# So the button grants THE TOOL, and only the tool. Which tools may become
# standing this way is a hard, mechanical rule, not a judgement:
#
#   1. The tool's danger must live in its NAME, not its arguments. `Bash`
#      fails this outright — "always allow Bash" is a blanket grant wearing
#      a tool name, and `git push` would sail through it. So do Edit/Write/
#      NotebookEdit, whose whole classification is the path they were handed.
#      Those four are the ONLY built-ins that reach the ask tier, which is
#      why this list is short and why the rule below is `unknown`-only.
#   2. The ask must be `unknown`-class. Every ask that carries a real class
#      (push, history, delete, outside, network, publish, sudo, system,
#      shell) got that class from its arguments, and the deliberate,
#      typed-out `permctl grant <class>` is the only door those go through —
#      exactly as before, unchanged. No side door.
#   3. The ask must not be irreversible. Nothing `unknown` is marked
#      irreversible today, so this is a guard rather than a filter; it is
#      here so that the day someone teaches the classifier that some MCP
#      tool is one-way, the button closes itself without anyone remembering
#      to close it. An action with no undo does not get a standing yes from
#      a single tap — the whole tier system exists because that asymmetry is
#      real.
#   4. The name must be a plain identifier. The grants file is written by
#      hand-rolled TOML (no write-side dependency, by design), so a name
#      with a quote or a newline in it could rewrite the file. Names are
#      validated on the way in AND on the way out.

PER_TOOL_UNGRANTABLE = frozenset({
    "Bash", "Edit", "Write", "MultiEdit", "NotebookEdit",
})

_TOOL_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,119}$")

# -- and one tier wider: per-SERVER -------------------------------------------
# Added the same day, after watching the per-tool tier fail to solve the
# actual problem. Eight approvals in one session: evaluate_script,
# list_console_messages, emulate, navigate_page, take_snapshot, new_page…
# all one MCP server, all separate tools, so per-tool grants would have
# turned eight prompts into eight grants. The unit the user is thinking in is the
# BROWSER, not the tool.
#
# WHAT I CANNOT TELL, stated rather than assumed: whether a server's tools
# are uniformly safe. The gate is handed one tool name per request and
# nothing else — there is no MCP registry to enumerate, no manifest, no
# description. So vori genuinely cannot distinguish "a server that only
# reads" from "a server that reads and also deletes", and any claim it made
# about a server's risk profile would be invention. It therefore makes none.
# What it does instead is three concrete things:
#   - The offer states the true scope, in the words that are actually true:
#     every tool from this server, INCLUDING ones you have not seen it use.
#     That is the sentence that lets the user decline for a server they don't
#     trust, and it is honest for the safe case too.
#   - The grant is mechanically capped at the per-tool tier's own ceiling:
#     it only ever auto-approves a request that `can_always_allow` would
#     have allowed on its own — `unknown`-class and not irreversible. The
#     day the classifier learns that some tool from that server is
#     irreversible, or belongs to a real class, the server grant stops
#     covering it, with nobody auditing anything.
#   - The blanket is made OBSERVABLE: every auto-approval under a server
#     grant is logged with its tool name, and `permctl list` reads that log
#     back, so "every tool from chrome-devtools" resolves into the concrete
#     list of tools it has actually run. A blanket you cannot enumerate is
#     a blanket you cannot withdraw with knowledge of what you are losing.
#
# The narrow option is always offered alongside the wide one, never
# collapsed into it: two buttons, two spoken phrasings, both named.

_MCP_PREFIX = "mcp__"
_SERVER_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")

GRANT_TOOL, GRANT_SERVER = "tool", "server"


def server_of(tool: str) -> str:
    """The MCP server behind `mcp__<server>__<tool>`, or "" if there is
    none. A tool with no server can never be granted at the server tier —
    there is nothing to name."""
    if not tool.startswith(_MCP_PREFIX):
        return ""
    server, sep, rest = tool[len(_MCP_PREFIX):].partition("__")
    if not sep or not rest or not _SERVER_NAME_RE.match(server):
        return ""
    return server


def server_grantable(server: str) -> bool:
    return bool(server) and bool(_SERVER_NAME_RE.match(server))


def tool_grantable(tool: str) -> bool:
    """May a grant for this tool NAME exist at all? (Rules 1 and 4.)"""
    return bool(tool) and tool not in PER_TOOL_UNGRANTABLE \
        and bool(_TOOL_NAME_RE.match(tool))


def can_always_allow(d: Decision) -> bool:
    """May THIS ask be offered — and answered with — "always allow"?

    The single authority. Every surface (terminal, browser, voice) asks this
    one question, so no surface can offer a third option the gate would then
    refuse to honour, and none can quietly offer it somewhere the others
    don't.
    """
    return (d.tier == ASK and d.action_class == "unknown"
            and not d.irreversible and tool_grantable(d.tool))


def friendly_tool(tool: str) -> str:
    """A tool name a person can read and a mouth can say.

    `mcp__chrome-devtools__evaluate_script` is not a phrase. Out loud, over
    a phone with no screen, it has to become one.
    """
    name = tool[5:] if tool.startswith("mcp__") else tool
    return " ".join(name.replace("__", " ").replace("_", " ")
                    .replace("-", " ").split()) or tool


def can_always_allow_server(d: Decision) -> bool:
    """May this ask be answered with "always allow the whole server"?

    Everything `can_always_allow` demands, plus an actual server to name.
    Deliberately NOT weaker than the per-tool rule: the wider grant never
    gets the looser test.
    """
    return can_always_allow(d) and bool(server_of(d.tool))


def effective_scope(d: Decision, requested: str) -> str:
    """The widest grant `requested` may legally produce for this ask —
    GRANT_TOOL, GRANT_SERVER, or "" for none.

    Narrows, never widens. Asking for a whole server on a tool that has no
    server yields the tool; asking for anything at all on an ask that may
    not become standing yields nothing. Both the gate (deciding what to
    write) and the callers (deciding what to say) run this same function on
    the same decision, so what is written and what is said cannot drift.
    """
    if not requested or not can_always_allow(d):
        return ""
    if requested == GRANT_SERVER and server_of(d.tool):
        return GRANT_SERVER
    return GRANT_TOOL


def grant_outcome(d: Decision, requested: str,
                  spoken: bool = False) -> str:
    """Exactly what an "always allow" did to this ask, in plain words.
    Never empty and never vague, on any of the four paths: granted a server,
    granted a tool, asked for a server and got a tool because there wasn't
    one, or granted nothing at all. An "always" that quietly degrades into
    an ordinary yes — or quietly widens into something bigger than the words
    the user used — is the failure this function exists to make impossible.
    """
    scope = effective_scope(d, requested)
    if scope == GRANT_SERVER:
        server = server_of(d.tool)
        if spoken:
            return (f"Done — the whole {server} server is standing now. "
                    f"Every tool it offers runs without asking, including "
                    f"ones you haven't seen it use yet. Say permissions to "
                    f"see it or take it back.")
        return (f"standing grant created: EVERY tool from the {server} MCP "
                f"server now runs without asking — including tools it has "
                f"not used yet. Nothing outside that server is affected. "
                f"Undo with `permctl revoke-server {server}`.")
    if scope == GRANT_TOOL:
        # The user asked for the server and there isn't one. Say so — granting
        # less than the user asked for is safe, but silently granting less is
        # still lying about what happened.
        lead = ("There's no MCP server behind that one, so it's just the "
                "tool. " if requested == GRANT_SERVER and spoken else
                "asked for the whole server, but that tool has none — "
                "granted the tool only. " if requested == GRANT_SERVER
                else "")
        if spoken:
            return (f"{lead}That's standing now: I'll use "
                    f"{friendly_tool(d.tool)} without asking, and only that "
                    f"one tool; everything else still comes to you. Say "
                    f"permissions to see it or take it back.")
        return (f"{lead}standing grant created: the {d.tool} tool now runs "
                f"without asking — that tool alone, nothing else in its "
                f"class or its server. Undo with `permctl revoke-tool "
                f"{d.tool}` or `/permissions revoke {d.tool}`.")
    cls = d.action_class
    if spoken:
        tail = (f" If you really want every {cls} action automatic, that's a "
                f"deliberate one: permissions grant {cls}."
                if cls in GRANTABLE else "")
        return (f"Approved, this once. I can't make that one standing — it's "
                f"a {cls} action, and a standing yes from one answer only "
                f"ever covers a named tool or a named server.{tail}")
    tail = (f" The deliberate route is `permctl grant {cls}`, which "
            f"authorises the whole class."
            if cls in GRANTABLE else "")
    return (f"approved once — NOT made standing: this is a {cls} action, and "
            f"the narrow tiers only cover tools whose danger is their name "
            f"(never Bash, Edit, or Write, whose danger is their "
            f"arguments).{tail}")


# -- the state layer's pen (state/7) ------------------------------------------
#
# One writer for the permissions slice, shared by every gate and the grants
# file — module-level because gates come and go per worker while the slice
# is one. Lazily claimed; re-claimed if tests rebuilt the runtime.

_state_lock = threading.Lock()
_state_writer = None
_state_rt = None


def _state():
    rt = state_runtime.get()
    if rt is None:
        return None
    global _state_writer, _state_rt
    with _state_lock:
        if _state_writer is None or _state_rt is not rt:
            _state_writer = rt.claim("permissions", by="permissions")
            _state_rt = rt
            store = Grants()
            grants, tools = store.effective(), store.active_tools()
            servers = store.active_servers()
            mode = CFG.PERMISSION_MODE
            with _ring_lock:
                if not _ring:
                    _ring.extend(recent_rows())
                recent = list(_ring)

            def _seed(d):
                d["standing_grants"] = grants
                d["tool_grants"] = tools
                d["server_grants"] = servers
                d["grant_origins"] = store.origins()
                d["mode"] = mode
                d["recent"] = recent
                d["serious"] = list(SERIOUS)
                d["modes"] = modes_table()
                d["mode_labels"] = dict(MODES)
                d["mode_descriptions"] = dict(MODE_DESCRIPTIONS)
            _state_writer.update(_seed)
        return _state_writer


def note_mode(mode: str) -> None:
    """The session reports permission-mode changes here — the slice has one
    writer, and it is this module."""
    w = _state()
    if w is not None:
        w.update(lambda d: d.update(mode=mode),
                 kind="permission_mode", payload={"mode": mode})


def note_engine(platform: str) -> None:
    """Which engine the main session runs on, so Settings can show which
    modes it can honour (`modes`)."""
    w = _state()
    if w is not None:
        w.update(lambda d: d.update(engine=platform or ""),
                 kind="permission_engine", payload={"engine": platform or ""})


# -- the cards on screen ------------------------------------------------------
#
# `permissions.pending` is the ONLY thing the conversation view renders a
# permission card from, and a gate's own `_pending` is the only thing that can
# answer one. They are kept in step by `_park` (adds both) and `resolve` /
# `withdraw` (remove both) — and by nothing else, which is how a card outlived
# its task: a worker that ended, was cancelled, or was retired with an ask
# parked took its gate's `_pending` with it and left the slice entry behind,
# live buttons and all, with nothing on the other end of them. These helpers
# are the other ways out.
#
#   purge    — the card is gone for good (its ask is resolved or dead)
#   dismiss  — the card is hidden, the entry stays (`dismissed: true`) so it
#              can be brought back; the ask itself is untouched and can still
#              be answered by voice. Never counts as approve or deny.

_gates: "weakref.WeakSet[PermissionGate]" = weakref.WeakSet()


def live_request_ids() -> set[str]:
    """Every request id some live gate is actually holding open."""
    out: set[str] = set()
    for g in list(_gates):
        out |= g.pending_ids()
    return out


def _edit_cards(edit, kind: str, payload: dict) -> int:
    """Run `edit(pending) -> (new_pending, n_changed)` on the slice."""
    w = _state()
    if w is None:
        return 0
    n = [0]

    def _apply(data):
        data["pending"], n[0] = edit(list(data["pending"]))

    w.update(_apply, kind=kind, payload=payload)
    return n[0]


def _hits(entry: dict, request_id: str, agent: str) -> bool:
    return bool((request_id and entry.get("request_id") == request_id)
                or (agent and entry.get("agent") == agent))


def purge_cards(request_id: str = "", agent: str = "") -> int:
    """Remove the card(s) for a request id and/or an agent label."""
    if not (request_id or agent):
        return 0

    def edit(pending):
        keep = [e for e in pending if not _hits(e, request_id, agent)]
        return keep, len(pending) - len(keep)

    return _edit_cards(edit, "permission_answered",
                       {"agent": agent, "obj": "", "allow": False})


def dismiss_cards(request_id: str = "", agent: str = "",
                  dismissed: bool = True) -> int:
    """Hide (or bring back) the card(s) without answering them."""
    if not (request_id or agent):
        return 0

    def edit(pending):
        n = 0
        for e in pending:
            if _hits(e, request_id, agent) and bool(e.get("dismissed")) != dismissed:
                if dismissed:
                    e["dismissed"] = True
                    e["dismissed_at"] = time.time()
                else:
                    e.pop("dismissed", None)
                    e.pop("dismissed_at", None)
                n += 1
        return pending, n

    return _edit_cards(edit, "permission_dismissed",
                       {"agent": agent, "dismissed": dismissed})


def sweep_orphans() -> int:
    """Purge every card whose ask no live gate is holding — a card with
    buttons wired to nothing. Entries without a request id (older shapes)
    are left alone."""
    live = live_request_ids()

    def edit(pending):
        keep = [e for e in pending
                if not e.get("request_id") or e["request_id"] in live]
        return keep, len(pending) - len(keep)

    return _edit_cards(edit, "permission_answered",
                       {"agent": "", "obj": "", "allow": False})


def clear_cards_for(agent: str) -> tuple[int, int]:
    """`taskctl attention close <label>`: clear what is on screen for a task.
    An orphan (nothing live behind it) is purged; a card whose ask is still
    genuinely parked is only dismissed — the gate still holds that ask and a
    purge would strand it. Returns (purged, dismissed)."""
    if not agent:
        return 0, 0
    live = live_request_ids()
    w = _state()
    if w is None:
        return 0, 0
    counts = [0, 0]

    def _apply(data):
        keep = []
        for e in data["pending"]:
            if e.get("agent") != agent:
                keep.append(e)
            elif e.get("request_id") in live:
                if not e.get("dismissed"):
                    e["dismissed"] = True
                    e["dismissed_at"] = time.time()
                    counts[1] += 1
                keep.append(e)
            else:
                counts[0] += 1
        data["pending"] = keep

    w.update(_apply, kind="permission_answered",
             payload={"agent": agent, "obj": "", "allow": False})
    return counts[0], counts[1]


# -- standing grants ----------------------------------------------------------

_SAFE_ORIGIN = re.compile(r"^(app|ide:[A-Za-z0-9_.:-]+)$")

class Grants:
    """Allowances that survive sessions. Never blanket, on either tier.

    ~/.vori/permissions.toml, one line per grant, written by permctl or the
    /permissions command. Two arrays, two tiers:

      grants  = [...]  action CLASSES — "always allow commits", the
                       deliberate, typed-out grant. Unchanged.
      servers = [...]  MCP SERVERS — every tool from one server.
      tools   = [...]  single TOOLS — the narrowest thing an "always allow"
                       can create.

    A granted class or tool is treated as FREE — no ask, no mention — which
    is exactly what "always allow this without telling me" means. Reading
    uses tomllib; writing emits the trivial subset of TOML we need, so no
    write-side dependency.

    Every read of the `tools` and `servers` arrays is filtered through
    `tool_grantable` / `server_grantable`, not just every write. The file is
    a plain text file a person can edit, and a hand-typed `tools = ["Bash"]`
    must be inert rather than load-bearing — the widest possible grant
    should not be reachable by editing the narrowest possible tier."""

    def __init__(self, path: str | None = None) -> None:
        self.path = os.path.expanduser(
            path if path is not None else CFG.PERMISSIONS_GRANTS_PATH)
        self._lock = threading.Lock()

    def _read(self) -> dict:
        try:
            import tomllib
            with open(self.path, "rb") as fh:
                return tomllib.load(fh)
        except Exception:
            return {}

    def active(self) -> list[str]:
        """Every class in the file, as written — kept whole so a rewrite
        never deletes a line a person put there. What actually applies is
        `effective()`."""
        return [str(g) for g in self._read().get("grants", [])]

    def effective(self) -> list[str]:
        """The class grants that apply: the file minus anything no longer
        grantable (the serious list, §9.2)."""
        return [g for g in self.active() if g in GRANTABLE]

    def inert(self) -> list[str]:
        """Serious classes still in the file that no longer apply."""
        return [g for g in self.active() if g in SERIOUS]

    def active_tools(self) -> list[str]:
        return [str(t) for t in self._read().get("tools", [])
                if tool_grantable(str(t))]

    def active_servers(self) -> list[str]:
        return [str(s) for s in self._read().get("servers", [])
                if server_grantable(str(s))]

    def origins(self) -> dict[str, str]:
        """Where each standing grant was made: `<tier>:<name>` -> `ide:<tab
        id>` or `app`. Only grants that are still active, and only ones
        with a record — a grant older than this table, or typed into the
        file by hand, has none and the list says so rather than guessing."""
        raw = self._read().get("origins", {})
        if not isinstance(raw, dict):
            return {}
        live = ({f"class:{g}" for g in self.active()}
                | {f"tool:{t}" for t in self.active_tools()}
                | {f"server:{s}" for s in self.active_servers()})
        return {str(k): str(v) for k, v in raw.items()
                if k in live and str(v)}

    def allows(self, action_class: str) -> bool:
        # A class typed into the file by hand that `add` would refuse
        # (`opaque`, `mandate`) is inert, like a hand-typed tools = ["Bash"].
        return action_class in GRANTABLE and action_class in self.active()

    def allows_tool(self, tool: str) -> bool:
        return tool_grantable(tool) and tool in self.active_tools()

    def allows_server(self, server: str) -> bool:
        return server_grantable(server) and server in self.active_servers()

    def add(self, action_class: str, origin: str = "") -> bool:
        if action_class not in GRANTABLE:
            return False        # mandate/unknown/read are decisions, not grants
        with self._lock:
            grants, tools, srv = (self.active(), self.active_tools(),
                                 self.active_servers())
            if action_class in grants:
                return False
            grants.append(action_class)
            self._write(grants, tools, srv,
                        (f"class:{action_class}", origin))
        self._note_state(grants, tools, srv)
        return True

    def remove(self, action_class: str) -> bool:
        with self._lock:
            grants, tools, srv = (self.active(), self.active_tools(),
                                 self.active_servers())
            if action_class not in grants:
                return False
            grants.remove(action_class)
            self._write(grants, tools, srv)
        self._note_state(grants, tools, srv)
        return True

    def add_tool(self, tool: str, origin: str = "") -> bool:
        """Grant one named tool. Refuses anything `tool_grantable` refuses —
        so no caller, however confused, can spell a blanket grant."""
        if not tool_grantable(tool):
            return False
        with self._lock:
            grants, tools, srv = (self.active(), self.active_tools(),
                                 self.active_servers())
            if tool in tools:
                return False
            tools.append(tool)
            self._write(grants, tools, srv, (f"tool:{tool}", origin))
        self._note_state(grants, tools, srv)
        return True

    def add_server(self, server: str, origin: str = "") -> bool:
        """Grant one MCP server: every tool it offers, present and future.
        The widest of the three tiers still names exactly one thing."""
        if not server_grantable(server):
            return False
        with self._lock:
            grants, tools, srv = (self.active(), self.active_tools(),
                                 self.active_servers())
            if server in srv:
                return False
            srv.append(server)
            self._write(grants, tools, srv, (f"server:{server}", origin))
        self._note_state(grants, tools, srv)
        return True

    def remove_server(self, server: str) -> bool:
        with self._lock:
            grants, tools, srv = (self.active(), self.active_tools(),
                                 self.active_servers())
            if server not in srv:
                return False
            srv.remove(server)
            self._write(grants, tools, srv)
        self._note_state(grants, tools, srv)
        return True

    def remove_tool(self, tool: str) -> bool:
        with self._lock:
            grants, tools, srv = (self.active(), self.active_tools(),
                                 self.active_servers())
            if tool not in tools:
                return False
            tools.remove(tool)
            self._write(grants, tools, srv)
        self._note_state(grants, tools, srv)
        return True

    def _note_state(self, grants: list[str], tools: list[str],
                    servers: list[str]) -> None:
        w = _state()
        if w is not None:
            w.update(lambda d: d.update(standing_grants=[
                                            g for g in grants if g in GRANTABLE],
                                        tool_grants=list(tools),
                                        server_grants=list(servers),
                                        grant_origins=self.origins()),
                     kind="grants_changed",
                     payload={"grants": list(grants), "tools": list(tools),
                              "servers": list(servers)})

    def _write(self, grants: list[str], tools: list[str],
               servers: list[str],
               new_origin: tuple[str, str] | None = None) -> None:
        origins = self.origins()
        if new_origin is not None:
            origins[new_origin[0]] = new_origin[1] or "app"
        live = ({f"class:{g}" for g in grants}
                | {f"tool:{t}" for t in tools}
                | {f"server:{x}" for x in servers})
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        # Both arrays are already filtered to safe vocabularies (GRANTABLE
        # keys; `tool_grantable` names), which is what makes the naive
        # quoting below safe — nothing reaching here can carry a quote.
        body = "grants = [\n" + "".join(
            f'    "{g}",\n' for g in grants) + "]\n"
        body += "servers = [\n" + "".join(
            f'    "{s}",\n' for s in servers) + "]\n"
        body += "tools = [\n" + "".join(
            f'    "{t}",\n' for t in tools) + "]\n"
        # `ide:<tab id>` or `app`; the keys are `<tier>:<name>` from the
        # same safe vocabularies, quoted because of the colon.
        body += "\n[origins]\n" + "".join(
            f'"{k}" = "{v}"\n' for k, v in sorted(origins.items())
            if k in live and _SAFE_ORIGIN.match(v))
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write("# Ginu standing permission grants, widest first.\n"
                     "#   grants  — action CLASSES, granted deliberately\n"
                     "#   servers — every tool from one MCP server\n"
                     "#   tools   — a single tool, the narrowest grant\n"
                     "# `ginu permissions` lists all three; "
                     "`/permissions revoke <name>` removes one.\n"
                     + body)
        os.replace(tmp, self.path)


# -- the gate -----------------------------------------------------------------

@dataclass
class PendingAsk:
    request_id: str
    decision: Decision
    asked_at: float
    # The tool's original input, echoed back verbatim on allow — an empty
    # updatedInput would REPLACE the input, silently blanking the command.
    tool_input: dict = field(default_factory=dict)
    # Who hears the answer, when it is not the CLI: an ask vori raised
    # itself (`PermissionGate.ask_local`) answers a waiting harness thread,
    # never a control request the CLI does not have.
    respond: object = None
    # Why this reached the user (§5.2): "serious" (always asks), "mode" (the user chose
    # a mode that asks), or "judge" (Ginu wasn't sure — `reason` says why).
    why: str = ""
    reason: str = ""


@dataclass
class HeldForHook:
    """A request parked while a `tool.pre` hook decides (task 43).

    Deliberately NOT a `PendingAsk` and deliberately not in `_pending`.
    Nobody has been asked anything yet: there is no question standing, no
    row in the browser's pending list, and a spoken "yes" must not be able
    to reach it. `resolve()` pops the *oldest* `_pending` entry with no
    request id to check against, so a hook-held request sharing that list
    would be answered by a yes meant for something else entirely — the one
    failure this whole separate map exists to make impossible.
    """
    request_id: str
    tool_name: str
    tool_input: dict
    held_at: float


class PermissionGate:
    """One per bridge. Decides on the bridge's read thread, never blocks it.

    FREE and grant-covered requests answer inline. NOTIFY answers inline and
    reports upward. ASK parks the request — the CLI holds the tool call open
    until `resolve()` writes the answer, which is call #4's wait-forever
    made mechanical: nothing here counts time.

    Since task 43 there is a second reason a request parks: a `tool.pre`
    hook. The dispatcher (`vori/hooks.py`) is a *waiter* — it blocks its
    caller for up to the hook's deadline — and this thread is the one the
    bridge reads the CLI's stdout on, so the hook cannot run inline without
    stalling every message from that worker, including the tool result it
    is waiting for. So the request is held on `_hook_pending`, the verdict
    is taken off this thread, and the answer goes back through the same
    `_respond` a human answer uses. The CLI holds the call open regardless;
    that is the same wait-forever the ASK tier already relies on.

    The two parks never share a map. See `HeldForHook`.
    """

    def __init__(self, respond, workspace: str,
                 on_notify=None, on_ask=None, label: str = "",
                 grants: Grants | None = None, read_only: bool = False,
                 tools: list[str] | None = None, origin: str = "",
                 actor: str = "worker", mode=None,
                 judge_facts=None, on_checking=None) -> None:
        # Who is asking — "main" (Ginu's own engine) or "worker" — and where
        # the live Ginu mode comes from. The policy (§2.2) differs by actor:
        # Ginu's own brain is the trusted principal, a worker is judged.
        # `mode` is a callable so a switch is seen by the very next request;
        # a worker passes its effective mode (min of the user's and its
        # role's ceiling, §3.1).
        self.actor = actor
        self._mode_fn = mode or current_mode
        # Ginu as first-line approver (§4): `judge_facts()` returns the
        # task's `judge.TaskFacts`; without it a JUDGE verdict asks the user.
        # `on_checking(obj)` marks the record `checking` while a verdict is
        # pending ("" clears it) — a RUNNING sub-state, never BLOCKED.
        self._judge_facts = judge_facts
        self.on_checking = on_checking or (lambda obj: None)
        # §8.2: did the user start the turn in flight? Set on the main gate
        # only (the session's `_turn_from_user`); a widening of the mode the
        # assistant runs inside such a turn is approved by that turn. None —
        # every worker gate — means no turn ever approves anything.
        self.turn_grounded = None
        # Where the work was asked for from (`ide:<tab id>` for a lane a VS
        # Code tab spawned); rides on every ask this gate raises so a client
        # can say where it is meant to be answered.
        self.origin = origin
        # request id -> the sub-agent that is asking, "" when the CLI didn't
        # say (a VS Code tab sets it; design §13.6).
        self.subagent_of = None
        # respond(request_id, allow: bool, message: str, updated_input: dict)
        self._respond = respond
        self.workspace = workspace
        self.label = label
        self.on_notify = on_notify or (lambda decision: None)
        self.on_ask = on_ask or (lambda decision: None)
        self.grants = grants or Grants()
        # A role whose mandate is read-only (PM): the brief says so, and this
        # is the cheap backstop that makes it real. No standing grant can
        # override it — a mandate isn't a permission tier, it's what the role IS.
        self.read_only = read_only
        # An agent's `tools` allow-list (Extensions AG-25, task 11). Same
        # standing as `read_only` and checked in the same place, for the same
        # reason: it is what the agent IS, so it sits ahead of classification
        # and no standing grant can widen it. EMPTY MEANS NO RESTRICTION —
        # the overwhelmingly common case, and the one an agent definition
        # that never names a tool has to keep meaning.
        self.tools = [t for t in (tools or []) if str(t).strip()]
        self._lock = threading.Lock()
        self._pending: list[PendingAsk] = []
        # Requests held while a `tool.pre` hook decides — keyed by request
        # id, because that is the only thing that identifies one, and never
        # merged into `_pending`. Read the `HeldForHook` docstring before
        # changing either.
        self._hook_pending: dict[str, HeldForHook] = {}
        # Requests held while the judge decides — a third map, for the same
        # reason as the hook's: a spoken "yes" must never reach one, and no
        # card is drawn for it. Request id -> (decision, tool input).
        self._judge_pending: dict[str, tuple[Decision, dict]] = {}
        self._log_lock = threading.Lock()
        _gates.add(self)

    @property
    def pending(self) -> PendingAsk | None:
        with self._lock:
            return self._pending[0] if self._pending else None

    def asks(self) -> list[PendingAsk]:
        """Every parked ask, oldest first (a copy)."""
        with self._lock:
            return list(self._pending)

    def ask_for(self, decision: Decision) -> PendingAsk | None:
        """The parked ask holding exactly this decision (newest first)."""
        with self._lock:
            for p in reversed(self._pending):
                if p.decision is decision:
                    return p
        return None

    def pending_ids(self) -> set[str]:
        with self._lock:
            return {p.request_id for p in self._pending}

    def drop_all(self, reason: str = "") -> int:
        """The owner of this gate is gone (finished, failed, cancelled,
        retired): nothing can answer what it was holding, so forget it and
        take its cards off the screen. Answers nothing — there is no process
        left to hear one. Returns how many asks were dropped."""
        with self._lock:
            dropped, self._pending = self._pending, []
            self._hook_pending.clear()
            self._judge_pending.clear()
        if self.label:
            from . import judge
            judge.MEMORY.forget(self.label)
        for p in dropped:
            self._log("dropped", p.decision, p.request_id, why=reason)
        for p in dropped:
            purge_cards(request_id=p.request_id)
        if self.label:
            purge_cards(agent=self.label)
        return len(dropped)

    @property
    def hook_pending(self) -> list[str]:
        """Request ids currently held for a `tool.pre` verdict. Nothing in
        the voice path may answer these — they are here to be visible, not
        to be resolvable."""
        with self._lock:
            return list(self._hook_pending)

    def _allowed_tool(self, tool_name: str) -> bool:
        """Whether this agent's allow-list covers `tool_name`. An empty list
        covers everything. A bare server name (`chrome-devtools`) covers every
        tool that server exposes, because an allow-list written by voice names
        the integration, not the twenty tools behind it."""
        if not self.tools:
            return True
        name = (tool_name or "").strip()
        if name in self.tools:
            return True
        server = server_of(name)
        return bool(server) and server in self.tools

    def handle(self, request_id: str, tool_name: str, tool_input: dict) -> None:
        """`_handle`, guarded (graceful-failure audit G7, §1 #8).

        This class's own docstring already promises the CLI's tool call
        stays open until `_respond` (or `resolve()`) answers it — "the CLI
        holds the tool call open regardless". An exception anywhere in
        `_handle` (classification, a hook, a grant lookup) used to mean
        nobody ever called `_respond` at all: the request stayed parked,
        unanswered, for up to 600s with no record of why. A permission
        check that crashed is answered `False` instead — a maybe is worse
        than a no here, and it happens once, loudly, on this same request
        rather than as a silent hang.
        """
        try:
            self._handle(request_id, tool_name, tool_input)
        except Exception as e:      # noqa: BLE001
            d = Decision(ASK, "error",
                         f"{tool_name} — permission check failed: "
                         f"{type(e).__name__}: {e}", True)
            self._log("denied", d, request_id, why="gate raised")
            try:
                self._respond(
                    request_id, False,
                    f"a permission check failed unexpectedly "
                    f"({type(e).__name__}: {e}) — denied rather than left "
                    f"open", tool_input)
            except Exception:
                pass

    def _handle(self, request_id: str, tool_name: str, tool_input: dict) -> None:
        if not self._allowed_tool(tool_name):
            d = Decision(ASK, "mandate",
                         f"{tool_name} — this agent's tools do not include it",
                         True)
            self._log("denied", d, request_id, why="not in the agent's tools")
            self._respond(request_id, False,
                          "this agent is limited to "
                          + ", ".join(self.tools)
                          + " — ask for what you need in the handover instead",
                          tool_input)
            return
        if self.read_only and tool_name in ("Edit", "Write", "NotebookEdit"):
            path = _edit_path(tool_input, self.workspace)
            if not _is_doc_write(path, self.workspace):
                d = Decision(ASK, "mandate",
                            f"{tool_name} — this role's mandate is read-only",
                            True)
                self._log("denied", d, request_id, why="read-only mandate")
                self._respond(request_id, False,
                              "this task is read-only — it may write docs, "
                              "notes, or decisions (.md/.txt/.rst) under "
                              "docs/, decisions/, notes/, or scratch/ in its "
                              "workspace; it does not modify source or "
                              "anything else", tool_input)
                return
            # It's a write-up, not the deliverable — but that only earns it
            # a normal classify() pass, not a blanket allow. classify() still
            # enforces the workspace boundary below, so a doc written outside
            # THIS role's own workspace still asks, exactly like any other
            # write from any other role.
        if self.read_only and tool_name == "Bash":
            why = read_only_shell_refusal(
                str(tool_input.get("command", "")), self.workspace,
                str(tool_input.get("cwd") or ""))
            if why:
                d = Decision(ASK, "mandate",
                             f"Bash — read-only role: {why}"[:120], True)
                self._log("denied", d, request_id, why="read-only mandate")
                self._respond(request_id, False,
                              _RO_SHELL_MESSAGE.format(why=why), tool_input)
                return
        refusal = self_install_refusal(tool_name, tool_input, self.workspace)
        if refusal:
            d = Decision(ASK, "mandate", f"{tool_name} — Ginu's own install",
                         True)
            self._log("denied", d, request_id, why="self-install")
            self._respond(request_id, False, refusal, tool_input)
            return
        refusal = vault_refusal(tool_name, tool_input, self.workspace)
        if refusal:
            d = Decision(ASK, "memory", f"{tool_name} — the vault is memory",
                         True)
            self._log("denied", d, request_id, why="vault")
            self._respond(request_id, False, refusal, tool_input)
            return
        if self.actor != "main" and tool_name == "Bash":
            refusal = lane_ext_refusal(str(tool_input.get("command", "")))
            if refusal:
                d = Decision(ASK, "mandate",
                             f"Bash — {refusal}"[:120], True)
                self._log("denied", d, request_id, why="lane ext verb")
                self._respond(request_id, False, refusal, tool_input)
                return
        # A `tool.pre` hook, if one is bound, decides BEFORE the classifier
        # and AFTER the two mandate refusals above. After, because a verdict
        # may only narrow and those two are already the narrowest answer
        # there is — asking a hook whether to permit something already
        # refused would only spend its deadline. Before, because the whole
        # point of the event is to see the call the classifier would wave
        # through: a hook that stops `Read` on `.env` never fires at all if
        # it only sees the ASK tier.
        if self._hold_for_hook(request_id, tool_name, tool_input):
            return
        self._decide(request_id, tool_name, tool_input)

    def _decide(self, request_id: str, tool_name: str, tool_input: dict) -> None:
        """Classification onwards — grants, the three tiers, and parking an
        ASK. Split out of `handle` so a hook-held request rejoins the
        ordinary path at exactly the point it left it, on the hook thread.

        Everything here already tolerated being called off the read thread
        (`resolve` has always answered from the voice thread); what is new
        is that `on_ask` and the pending-list write can now happen there
        too.
        """
        d = classify(tool_name, tool_input, self.workspace)
        self._apply(request_id, d, tool_input)

    def mode(self) -> str:
        try:
            return normalize_mode(self._mode_fn()) or DEFAULT_MODE
        except Exception:
            return ASK_MODE     # a mode we cannot read never widens

    def _apply(self, request_id: str, d: Decision, tool_input: dict) -> None:
        """Grants, then the mode's policy, for an already-classified
        request. Shared by `_decide` and `redecide`."""
        mode = self.mode()
        # §8.2: "full auto" said in this turn IS the yes for the assistant's
        # `permission full_auto`. Ahead of the Read only rule on purpose: a
        # person in Read only must be able to talk their way out of it.
        # Only a mode widening is ever approved this way, only on the main
        # gate, and only while the turn in flight is one the user started.
        if d.widen and self.actor == "main" and self._grounded():
            self._log("turn_approved", d, request_id, verdict=ALLOW)
            self._respond(request_id, True, "", tool_input)
            return
        # Read only beats a standing allowance, the same rule a read-only
        # mandate already follows: a grant is an exception to asking, not
        # permission to change things in a mode that changes nothing.
        if mode == READ_ONLY and d.tier != FREE:
            self._deny_by_mode(request_id, d, tool_input, mode)
            return
        # The narrow tier first. `can_always_allow` is re-checked here and
        # not just at grant time on purpose: a grant is a fact on disk that
        # outlives the classifier it was made under, so if a tool that was
        # `unknown` at grant time later acquires a real class — or gets marked
        # irreversible — the standing yes stops applying by itself, without
        # anyone auditing the file. Grants narrow; they never widen.
        if can_always_allow(d):
            if self.grants.allows_tool(d.tool):
                self._log("granted_tool", d, request_id)
                self._respond(request_id, True, "", tool_input)
                return
            server = server_of(d.tool)
            if server and self.grants.allows_server(server):
                # Logged with BOTH names. This row is what makes a server
                # grant enumerable after the fact — `permctl list` reads it
                # back to answer "what has this blanket actually covered?",
                # which is the only honest answer available for a grant that
                # by construction includes tools nobody has seen yet.
                self._log("granted_server", d, request_id, server=server)
                self._respond(request_id, True, "", tool_input)
                return
        if d.tier != FREE and self.grants.allows(d.action_class):
            self._log("granted", d, request_id)
            self._respond(request_id, True, "", tool_input)
            return
        verdict = policy(mode, d, actor=self.actor)
        if verdict == ALLOW:
            self._log("free" if d.tier == FREE else
                      "notify" if d.tier == NOTIFY else "mode_allowed",
                      d, request_id, verdict=verdict)
            self._respond(request_id, True, "", tool_input)
            return
        if verdict == ALLOW_MENTION:
            self._log("notify", d, request_id, verdict=verdict)
            self._respond(request_id, True, "", tool_input)
            try:
                self.on_notify(d)
            except Exception:
                pass
            return
        if verdict == DENY:
            self._deny_by_mode(request_id, d, tool_input, mode)
            return
        if verdict == JUDGE and self._judging():
            self._hold_for_judge(request_id, d, tool_input)
            return
        self._park(request_id, d, tool_input)

    def _judging(self) -> bool:
        return _judge_enabled() and self._judge_facts is not None

    def _grounded(self) -> bool:
        try:
            return bool(self.turn_grounded and self.turn_grounded())
        except Exception:
            return False        # unknown never approves

    def _granted(self, d: Decision) -> bool:
        """Does a standing grant cover this ask now? The same three checks
        `_apply` answers with, for `redecide` to ask before it does."""
        if can_always_allow(d):
            if self.grants.allows_tool(d.tool):
                return True
            server = server_of(d.tool)
            if server and self.grants.allows_server(server):
                return True
        return d.tier != FREE and self.grants.allows(d.action_class)

    def _deny_by_mode(self, request_id: str, d: Decision, tool_input: dict,
                      mode: str) -> None:
        """A DENY is a message to the model, not silence (§2.5): it says
        why and what would change it, and the model relays that."""
        message = ERROR_DENIAL if d.action_class == "error" else READ_ONLY_DENIAL
        self._log("denied_by_mode", d, request_id, verdict=DENY)
        self._respond(request_id, False, message, tool_input)

    @property
    def judge_pending(self) -> list[str]:
        """Request ids the judge is deciding. Visible, never resolvable."""
        with self._lock:
            return list(self._judge_pending)

    def _hold_for_judge(self, request_id: str, d: Decision,
                        tool_input: dict) -> None:
        """Ginu decides this one instead of the user (§4). Held in its own
        map off the read thread; answered through the same `_respond` a
        human answer uses. A cached verdict for the same ask in the same
        task answers at once; a task the judge keeps being unsure about
        goes to the user instead (§4.5)."""
        from . import judge
        mem = judge.MEMORY
        if mem.given_up(self.label):
            self._log("judge_skipped", d, request_id, verdict=JUDGE,
                      reason=judge.UNSURE_REASON)
            self._park(request_id, d, tool_input, why="judge",
                       reason=judge.UNSURE_REASON)
            return
        cached = mem.cached(self.label, d.action_class, d.obj)
        if cached is not None:
            self._act_on_judgement(request_id, d, tool_input, cached)
            return
        with self._lock:
            self._judge_pending[request_id] = (d, dict(tool_input))
        try:
            self.on_checking(d.obj)
        except Exception:
            pass
        try:
            _judge_pool().submit(self._judge_verdict, request_id)
        except Exception as e:      # noqa: BLE001 — never leave it hanging
            with self._lock:
                self._judge_pending.pop(request_id, None)
            self._log("judge_failed", d, request_id, verdict=JUDGE,
                      error=repr(e))
            self._respond(request_id, False, judge.FAILED_MESSAGE, tool_input)

    def _judge_verdict(self, request_id: str) -> None:
        """Take the verdict on the pool thread and act on it. Never raises:
        this is the only thread that can answer this request."""
        from . import judge
        with self._lock:
            held = self._judge_pending.get(request_id)
        if held is None:
            return
        d, tool_input = held
        try:
            facts = self._judge_facts()
            ctx = judge.build_context(
                facts, d, tool_input, self.workspace,
                utterances=judge.recent_utterances(),
                previous=judge.MEMORY.previous(self.label))
            v = judge.decide(ctx)
        except Exception as e:      # noqa: BLE001
            v = judge.Verdict(judge.FAILED, f"{type(e).__name__}: {e}")
        with self._lock:
            if self._judge_pending.pop(request_id, None) is None:
                return      # dropped meanwhile; never respond twice
        try:
            self.on_checking("")
        except Exception:
            pass
        judge.MEMORY.note(self.label, d.action_class, d.obj, v)
        # The mode may have moved while the judge was thinking: the verdict
        # only stands if the request is still the judge's to decide.
        if policy(self.mode(), d, actor=self.actor) != JUDGE \
                or not self._judging():
            self._log("redecided", d, request_id,
                      verdict=policy(self.mode(), d, actor=self.actor))
            self._apply(request_id, d, tool_input)
            return
        try:
            self._act_on_judgement(request_id, d, tool_input, v)
        except Exception as e:      # noqa: BLE001
            try:
                self._respond(request_id, False, judge.FAILED_MESSAGE,
                              tool_input)
            except Exception:
                pass
            self._log("judge_failed", d, request_id, verdict=JUDGE,
                      error=repr(e))

    def _act_on_judgement(self, request_id: str, d: Decision,
                          tool_input: dict, v) -> None:
        """§4.4: allow, deny with the reason, escalate to the user with the
        reason, or — for anything that is not a clean answer — deny."""
        from . import judge
        meta = {"verdict": JUDGE, "reason": v.reason, "model": v.model,
                "ms": v.ms, "attempt": v.attempt}
        if v.cached:
            meta["cached"] = True
        if v.verdict == judge.ALLOW:
            self._log("judged_allow", d, request_id, **meta)
            self._respond(request_id, True, "", tool_input)
        elif v.verdict == judge.DENY:
            self._log("judged_deny", d, request_id, **meta)
            self._respond(request_id, False, v.reason, tool_input)
        elif v.verdict == judge.ESCALATE:
            self._log("judged_escalate", d, request_id, **meta)
            self._park(request_id, d, tool_input, why="judge",
                       reason=v.reason)
        else:
            meta["error"] = v.reason
            meta["reason"] = judge.FAILED_MESSAGE
            self._log("judge_failed", d, request_id, **meta)
            self._respond(request_id, False, judge.FAILED_MESSAGE, tool_input)

    def redecide(self) -> int:
        """The mode or the grants changed: re-run grants and the policy on
        every parked ask instead of denying them (§1.5). An ask that is
        still the user's stays parked and is not re-announced; anything
        else is answered now, with a `redecided` row first — including an
        ask a grant made since now covers, which is how "don't ask me"
        answers the standing ask without a second yes (§8.3). Asks the
        harness raised itself (`ask_local`, install consent) are left
        alone: their consent never depended on the mode. Returns how many
        were answered."""
        mode = self.mode()
        moved: list[PendingAsk] = []
        with self._lock:
            keep = []
            for p in self._pending:
                if p.respond is not None:
                    keep.append(p)
                    continue
                v = policy(mode, p.decision, actor=self.actor)
                if v == JUDGE and not self._judging():
                    v = USER
                if v == USER and mode != READ_ONLY and self._granted(p.decision):
                    v = ALLOW
                (keep if v == USER else moved).append(p)
            self._pending = keep
        for p in moved:
            rid = p.request_id
            w = _state()
            if w is not None:
                w.update(lambda data, rid=rid: data.update(
                            pending=[e for e in data["pending"]
                                     if e.get("request_id") != rid]),
                         kind="permission_answered",
                         payload={"agent": self.label, "obj": p.decision.obj,
                                  "allow": None})
            self._log("redecided", p.decision, rid,
                      verdict=policy(mode, p.decision, actor=self.actor))
            self._apply(rid, p.decision, p.tool_input)
        return len(moved)

    def ask_local(self, decision: Decision, respond) -> str:
        """Park an ask the harness raises itself, through exactly the path
        a CLI's ask takes — the state entry the phone and browser answer,
        the audit row, and `on_ask` (the spoken question). The answer goes
        to `respond(request_id, allow, message, tool_input)`, not the CLI.

        For the just-in-time install when the gate never saw the tool call
        (the main session in `bypassPermissions`): consent must not depend
        on the permission mode. Returns the request id, for `withdraw`."""
        request_id = f"vori-{uuid.uuid4().hex[:12]}"
        self._park(request_id, decision, {}, respond=respond)
        return request_id

    def withdraw(self, request_id: str) -> bool:
        """Drop a parked ask nobody answered, without answering it. Only
        for `ask_local`'s caller giving up on its own wait."""
        with self._lock:
            before = len(self._pending)
            self._pending = [p for p in self._pending
                             if p.request_id != request_id]
            gone = len(self._pending) != before
        if gone:
            w = _state()
            if w is not None:
                w.update(lambda data: data.update(
                            pending=[p for p in data["pending"]
                                     if p.get("request_id") != request_id]),
                         kind="permission_answered",
                         payload={"agent": self.label, "obj": "", "allow": False})
        return gone

    def _park(self, request_id: str, d: Decision, tool_input: dict,
              respond=None, why: str = "", reason: str = "") -> None:
        asked_at = time.time()
        why = why or ("serious" if is_serious(d) else "mode")
        with self._lock:
            self._pending.append(
                PendingAsk(request_id, d, asked_at, dict(tool_input),
                           respond=respond, why=why, reason=reason))
        self._log("ask", d, request_id, why_asked=why,
                  **({"reason": reason} if reason else {}))
        w = _state()
        if w is not None:
            entry = {"agent": self.label, "request_id": request_id,
                     "action_class": d.action_class, "obj": d.obj,
                     "irreversible": d.irreversible, "asked_at": asked_at,
                     "tool_input": dict(tool_input),
                     # why it reached the user, and the judge's sentence when
                     # Ginu escalated it — the card's muted line (§5.2)
                     "why": why, "reason": reason,
                     "why_line": why_line(why, reason),
                     # what the browser needs to know whether to draw the
                     # third button — decided HERE, by the same authority
                     # the gate will honour, never re-derived client-side
                     "tool": d.tool,
                     "can_always": can_always_allow(d),
                     "tool_label": friendly_tool(d.tool),
                     "server": server_of(d.tool),
                     "can_always_server": can_always_allow_server(d),
                     # the request id belongs to this process's pipe; a
                     # restart can only report the ask died, never revive it
                     "restorable": False}
            sub = ""
            if self.subagent_of is not None:
                try:
                    sub = self.subagent_of(request_id) or ""
                except Exception:
                    sub = ""
            if sub:
                entry["subagent"] = sub
            if self.origin:
                # `fallback`: the ask has moved to the app — its tab is
                # closed or its window has been gone two minutes — so the
                # app answers it. False means "waiting in VS Code".
                entry["origin"] = self.origin
                entry["fallback"] = False
            w.update(lambda data: data["pending"].append(entry),
                     kind="permission_ask",       # urgent-class in the relay
                     payload={"agent": self.label, "obj": d.obj,
                              "irreversible": d.irreversible})
        try:
            self.on_ask(d)
        except Exception as e:
            # The ask is parked either way — the CLI is holding the tool call
            # open and `resolve()` will still answer it. What breaks is the
            # NOTICE: `on_ask` is what writes BLOCKED and the question onto
            # the record and puts it in front of the user. Swallowed, the
            # worker sits parked forever behind a record that still says
            # `running` with an empty `question` — a death with no evidence
            # at all. So: say so, in both logs, and never let it
            # take the gate's own thread down.
            self._log("ask_notify_failed", d, request_id, error=repr(e))
            try:
                from . import ui

                ui.event("error",
                         f"[permissions] the ask for '{self.label}' parked but "
                         f"could not be announced: {e!r}", ui.QUIET)
            except Exception:
                pass

    # -- the tool.pre hook (task 43) -------------------------------------

    def _hold_for_hook(self, request_id: str, tool_name: str,
                       tool_input: dict) -> bool:
        """Park this request for a `tool.pre` verdict, off this thread.

        Returns True when it took ownership of the request — the caller
        must then do nothing more with it, because answering it twice is
        two `control_response`s for one `control_request`.

        Costs nothing when no hook lane is wired: `hooks_wired()` is false
        until something can actually run a hook body, and a session with no
        hooks behaves exactly as it did before this existed.
        """
        try:
            if not hook_dispatcher.hooks_wired():
                return False
        except Exception:
            return False
        held = HeldForHook(request_id, tool_name, dict(tool_input), time.time())
        with self._lock:
            self._hook_pending[request_id] = held
        try:
            # A thread per held request, not task 42's pool. The pool holds
            # hook *bodies* and is bounded at CFG.HOOK_POOL_MAX; a waiter
            # sitting on it occupies a slot for the whole deadline while
            # needing a second slot for the body it is waiting on, so four
            # concurrent tool calls would deadlock four workers into timing
            # each other out. The waiter is a blocked thread, not work, and
            # its lifetime is bounded by the deadline the dispatcher itself
            # enforces.
            threading.Thread(target=self._hook_verdict, args=(held,),
                             name=f"toolpre-{request_id[:12]}",
                             daemon=True).start()
        except Exception as e:
            # Out of threads, or interpreter teardown. Fail open, the same
            # posture the dispatcher takes everywhere else: the request goes
            # down the ordinary path unhooked rather than hanging forever.
            with self._lock:
                self._hook_pending.pop(request_id, None)
            self._log("hook_not_run", classify(tool_name, tool_input, self.workspace),
                      request_id, error=repr(e))
            return False
        return True

    def _hook_verdict(self, held: HeldForHook) -> None:
        """Take the verdict and act on it. Never raises: this is the only
        thread that can answer this request, so it either responds or hands
        the request back to `_decide`, always."""
        verdict = None
        try:
            verdict = hook_dispatcher.dispatch("tool.pre", {
                "event": "tool.pre",
                "tool": held.tool_name,
                "tool_input": dict(held.tool_input),
                "agent": self.label,
                "workspace": self.workspace,
                "request_id": held.request_id,
            })
        except Exception:
            # A dispatcher that raised is a vori bug, not a refusal.
            verdict = None
        with self._lock:
            if self._hook_pending.pop(held.request_id, None) is None:
                return  # answered by something else; never respond twice
        try:
            d = classify(held.tool_name, held.tool_input, self.workspace)
            if verdict is not None and verdict.verdict == hook_dispatcher.BLOCK:
                # The reason reaches the model VERBATIM as the tool's error
                # message — no prefix, no "vori says", nothing bolted on.
                # That text is the only channel a hook has to the thing it
                # just stopped, and a model that is told *why* fixes the
                # call; one told "denied" retries it.
                reason = (verdict.reason or "").strip() or (
                    f"blocked by the {verdict.hook or 'tool.pre'} hook")
                self._log("hook_blocked", d, held.request_id,
                          hook=verdict.hook, reason=reason,
                          timed_out=verdict.timed_out,
                          waited_ms=round(verdict.waited_ms, 1))
                self._respond(held.request_id, False, reason,
                              held.tool_input)
                return
            if verdict is not None and verdict.verdict == hook_dispatcher.CHANGE:
                # TODO(task 44 `hookchange`): rewrite the input here, said
                # aloud and diffed into the run record. Until that lane
                # lands a `change` is honoured as what it also is — no
                # objection — and the ORIGINAL input goes forward. A change
                # applied without its four gates is exactly the silent
                # rewrite `cli_bridge` forbids.
                self._log("hook_change_deferred", d, held.request_id,
                          hook=verdict.hook)
            if verdict is not None and verdict.hook:
                self._log("hook_allowed", d, held.request_id,
                          hook=verdict.hook, timed_out=verdict.timed_out,
                          waited_ms=round(verdict.waited_ms, 1))
            # HK-6, and the reason `allow` is routed back through the whole
            # ordinary path rather than short-circuiting to a response: a
            # hook's `allow` is "no objection", never "approved". If this
            # call was going to ask a human, it still asks one. Nothing a
            # hook can say widens anything.
            self._decide(held.request_id, held.tool_name, held.tool_input)
        except Exception as e:
            # The request is ours and unanswered; the CLI is holding the
            # tool call open. Say no, with the truth in it, rather than
            # leaving a worker parked behind a question nobody asked.
            try:
                from . import ui

                ui.event("error",
                         f"[permissions] the tool.pre hook for '{self.label}' "
                         f"failed after the verdict: {e!r}", ui.QUIET)
            except Exception:
                pass
            try:
                self._respond(held.request_id, False,
                              f"Ginu could not complete its pre-tool check: {e}",
                              held.tool_input)
            except Exception:
                pass

    def mark_fallback(self) -> None:
        """This gate's pending asks now belong to the app: flip `fallback` on
        their entries so the app draws the buttons. Idempotent."""
        w = _state()
        if w is None or not self.origin:
            return
        def _apply(data):
            for e in data["pending"]:
                if e.get("agent") == self.label and not e.get("fallback"):
                    e["fallback"] = True
        w.update(_apply, kind="permission_fallback",
                 payload={"agent": self.label})

    def resolve(self, allow: bool, why: str = "",
                always: str = "", answered: bool = True) -> Decision | None:
        """Answer the oldest parked ask. Returns its decision, or None.

        Oldest-first with no request id to check against is why a request
        held for a `tool.pre` hook lives in its own map: this method would
        otherwise hand a spoken "yes" to a request nobody has been asked
        about, and the human who said it would have approved something they
        were never shown.

        `always` is "yes, and stop asking", at one of two breadths:
        GRANT_TOOL ("this tool") or GRANT_SERVER ("every tool from this MCP
        server"). The grant is created BEFORE the allow goes back, so there
        is no window in which the tool re-requests and finds no grant.

        What actually gets written is `effective_scope(decision, always)`,
        which narrows and never widens: a server request on a tool with no
        server becomes a tool grant, and anything `can_always_allow` refuses
        becomes an ordinary approve-once with nothing written at all.
        Callers run that same `effective_scope` on the returned decision to
        learn what happened, and MUST say it out loud or in text. A standing
        grant the user was not told the shape of is a standing grant they
        cannot decide to withdraw.
        `answered=False` marks a deny nobody actually gave (the user moved on, the
        mode changed). It matters for a capability ask: a real no is
        remembered and answered with the manifest fallback; this is not.
        """
        with self._lock:
            if not self._pending:
                return None
            ask = self._pending.pop(0)
        if allow and always:
            scope = effective_scope(ask.decision, always)
            if scope == GRANT_SERVER:
                self.grants.add_server(server_of(ask.decision.tool),
                                       origin=self.origin)
                self._log("always_allowed_server", ask.decision,
                          ask.request_id,
                          server=server_of(ask.decision.tool))
            elif scope == GRANT_TOOL:
                self.grants.add_tool(ask.decision.tool, origin=self.origin)
                self._log("always_allowed", ask.decision, ask.request_id)
        w = _state()
        if w is not None:
            rid = ask.request_id
            w.update(lambda data: data.update(
                        pending=[p for p in data["pending"]
                                 if p.get("request_id") != rid]),
                     kind="permission_answered",
                     payload={"agent": self.label, "obj": ask.decision.obj,
                              "allow": allow})
        message = why or ("approved by voice" if allow else "the user said no")
        cap = ask.decision.capability
        if cap:
            from .onboarding import capability_ask
            capability_ask.note_answer(cap, allow, answered=answered,
                                       local=ask.respond is not None)
            if not allow and answered:
                # The user's word ("no", "deny") carries nothing the model can use;
                # what it needs is what to offer instead.
                message = capability_ask.deny_message(cap)
        self._log("allowed" if allow else "denied", ask.decision,
                  ask.request_id, why=why)
        (ask.respond or self._respond)(
            ask.request_id, allow, message, ask.tool_input)
        return ask.decision

    def _log(self, outcome: str, d: Decision, request_id: str,
             **extra) -> None:
        row = {"ts": round(time.time(), 3), "outcome": outcome,
               "tier": d.tier, "class": d.action_class, "obj": d.obj,
               "tool": d.tool,
               "irreversible": d.irreversible, "label": self.label,
               "mode": self.mode(), "actor": self.actor}
        if "verdict" not in extra:
            # Rows written before the policy ran (mandate, vault, hook) or
            # after a person answered carry the verdict the policy WOULD
            # give, so every row says why as well as what (§6.1).
            try:
                extra["verdict"] = (DENY if d.action_class in
                                    ("mandate", "memory", "error")
                                    else policy(row["mode"], d,
                                                actor=self.actor))
            except Exception:
                pass
        row.update(extra)
        _record(row)


# -- what a blanket has actually covered ---------------------------------------
#
# The one honest answer available to "what does `always allow all
# chrome-devtools tools` include?" — vori cannot enumerate a server's tools
# (it has no registry; it is handed one name per request), so it cannot
# answer that in advance. It CAN answer it in arrears, from its own log:
# these are the tools that grant has actually let through. The list grows,
# visibly, which is the point — a grant that keeps quietly widening in
# practice should keep visibly widening in the listing.

def covered_tools(server: str, log_path: str | None = None) -> list[str]:
    """Tools auto-approved under a per-server grant, most recent first.

    Best-effort by design: the log is a rotating record, not an audit
    ledger, and a truncated or missing file must degrade to "nothing to
    show" rather than to an exception in `permctl list`. Callers should
    present it as what it is — what has been seen — never as a complete
    inventory of what the grant permits.
    """
    if not server_grantable(server):
        return []
    path = os.path.expanduser(log_path or CFG.PERMISSIONS_LOG_PATH)
    seen: list[str] = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if row.get("outcome") != "granted_server":
                    continue
                tool = str(row.get("tool", ""))
                if row.get("server") == server and tool and tool not in seen:
                    seen.append(tool)
    except Exception:
        return []
    return list(reversed(seen))


# -- consent ------------------------------------------------------------------
#
# Deterministic, whole-turn, and only meaningful while a question is armed.
# Anything not on these lists is not an answer — the pending ask survives,
# the scanner disarms (an intervening turn breaks the echo), and the queue
# re-raises the question at the next gap.

_AFFIRM = re.compile(
    r"^(?:okay|ok|yes|yeah|yep|sure)?[,.\s]*"
    r"(?:yes|yeah|yep|go ahead|do it|approved?|allow(?:ed)? it|allow|"
    r"go for it|please do|that's fine|sounds good)?[,.\s]*"
    r"(?:please)?[.!\s]*$", re.I)
_AFFIRM_WORDS = frozenset(
    "yes yeah yep sure okay ok approve approved allow allowed go ahead do it "
    "go for it please do fine".split())
_DENY = re.compile(
    r"^(?:no|nope|deny|denied|don't|do not|stop|leave it|not now|cancel|"
    r"never mind|nevermind)[,.!\s]*(?:please|that|it)?[.!\s]*$", re.I)


# The third answer. Same philosophy as the two above — whole-turn, strict,
# a word list and not a model — and deliberately checked BEFORE them, so
# "yes, always" can never be read as a bare yes and quietly lose the
# "always" half.
#
# None of these phrasings currently reach `consent_answer` as an answer at
# all ("always" is not in `_AFFIRM_WORDS`, so "always allow" returns None
# today and the ask just re-raises). That is the bug this closes: the most
# natural way to say the thing was the one way that did nothing.
#
# What is NOT on this list, deliberately: "don't ask again", "stop asking
# me", "never ask me that". They read as consent and they are not — they are
# annoyance, and the thing they are annoyed at might be the action. Minting
# a standing grant out of an ambiguous phrase is precisely the silent
# widening the tier system exists to prevent, so those turns keep today's
# behaviour: not an answer, the ask survives, it re-raises at the next gap.
# Every phrasing below contains an explicit yes.
_ALWAYS = re.compile(
    r"^(?:okay|ok|yes|yeah|yep|sure)?[,.\s]*"
    r"(?:"
    r"(?:always|from now on)[,.\s]*"
    r"(?:allow|approve|yes|say yes|do it|go ahead)?"
    r"(?:\s+(?:it|that|this|them|these|all|all of (?:them|it|those)|"
    r"everything|every one|all its tools|all of its tools|"
    r"the whole (?:server|lot|thing)|all \w+ tools))?"
    r"|(?:allow|approve)\s+(?:it|that|this|them|all|everything)?[,.\s]*always"
    r")"
    r"[,.\s]*(?:from now on|for (?:this|that|it|them))?[.!\s]*$", re.I)

# Breadth, decided by an explicit word and never by a guess. "them" and
# "these" stay on the NARROW side deliberately: after a question about one
# tool they most likely mean that one, and where the reading is ambiguous
# the narrower grant is the one that can be widened later at no cost.
# Widening on an ambiguity is the mistake that cannot be taken back.
_BREADTH = re.compile(r"\b(?:all|every|everything|whole)\b", re.I)


def always_answer(text: str) -> str | None:
    """Was this whole turn "yes, and stop asking" — and how wide?

    GRANT_TOOL, GRANT_SERVER, or None. Either scope is an APPROVAL as well
    as a grant request: every caller treats it as consent first and a grant
    second, so a turn that lands here and turns out not to be grantable
    still approves the action rather than being thrown away.

    The server's NAME is deliberately never matched against the spoken
    words. Requiring a recogniser to hear "chrome-devtools" correctly before
    a permission could be granted would fail exactly where this feature has
    to work — on the phone, hands-free, with no screen to read the name off.
    The breadth word is what is listened for; which server it applies to is
    whichever one the standing question is about.
    """
    t = " ".join((text or "").strip().lower().split())
    if not t:
        return None
    words = re.findall(r"[a-z']+", t)
    # Same whole-turn discipline as `consent_answer`, a little looser
    # because these phrasings are simply longer ("okay, always allow all of
    # them").
    if not words or len(words) > 8:
        return None
    if not _ALWAYS.match(t):
        return None
    return GRANT_SERVER if _BREADTH.search(t) else GRANT_TOOL


def consent_answer(text: str) -> bool | None:
    """True = allow, False = deny, None = not an answer to the question.

    Deliberately strict: the whole turn has to BE the answer. "Yes, and also
    check the tests" is a conversation, not a consent token — the model gets
    it, the permission stays pending, and the question is re-asked into the
    next gap. Wrongly reading a turn as consent is the one failure this
    scanner is not allowed to have.
    """
    t = " ".join((text or "").strip().lower().split())
    if not t:
        return None
    if _DENY.match(t):
        return False
    words = [w for w in re.findall(r"[a-z']+", t)]
    if not words or len(words) > 5:
        return None
    if all(w in _AFFIRM_WORDS for w in words) and _AFFIRM.match(t):
        # "okay" alone is ambiguous the way "yeah" is — a floor-holder as
        # often as an answer. Demand at least one unambiguous word unless
        # the turn is a bare "yes".
        strong = {"yes", "yeah", "yep", "approve", "approved", "allow",
                  "allowed", "ahead", "it"}
        if any(w in strong for w in words):
            return True
    return None
