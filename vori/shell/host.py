"""The seam between the shell manager and whatever actually runs a shell.
`ShellManager` and the verbs never name tmux: they hold a `ShellHost` and
speak these seven verbs — `preflight`, `list`, `create`, `respawn`, `kill`,
`capture`, `attach` (which returns a stream). `TmuxHost` is today's only
implementation and is a thin delegation to `tmux.py`, so what runs is exactly
what ran before the seam existed (T3.1). A ConPTY host
for Windows slots in here without touching the manager.

`TmuxHost` looks every verb up on the `tmux` module at call time rather than
binding it at construction, so anything that already reaches into `tmux.py`
(a test, a patched binary) keeps meaning the same thing.

An unusable host raises `tmux.TmuxUnavailable` — it carries the `Preflight`
whose `.hint` the panel shows. A second host should raise the same type
rather than invent one; callers catch that one.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol

from ..capability import require
from ..platform import select as platform_select
from ..platform import services as platform_services
from . import tmux
from .tmux import Preflight, SessionInfo


def _terminal():
    """The platform terminal, or a refusal naming why this machine has none.

    `require` rather than a degraded path on purpose: by the time anything
    calls this, a browser has asked to attach to a shell. A target with no
    terminal says so on the Shell screen from `Terminal.available()`, long
    before here — reaching this point with no pty means the surface let the
    attach through, and forking half an attachment would be worse than the
    exception.
    """
    return require(platform_select.use(platform_services.TERMINAL),
                   door="shell attach")


@dataclass
class HostStream:
    """One live attachment: the fd the manager reads and writes, the child
    behind it, and the client's name for the host's own detach/redraw."""

    master: int
    pid: int
    tty: str


class ShellHost(Protocol):
    session_prefix: str

    def preflight(self, *, force: bool = False) -> Preflight: ...
    def list(self) -> list[SessionInfo]: ...
    def exists(self, slug: str) -> bool: ...
    def create(self, slug: str, *, cols: int, rows: int, cwd: str) -> None: ...
    def respawn(self, slug: str, *, cwd: str) -> None: ...
    def kill(self, slug: str) -> bool: ...
    def capture(self, slug: str, *, history_only: bool = False) -> str: ...
    def resize(self, slug: str, *, cols: int, rows: int) -> None: ...
    def send_keys(self, slug: str, line: str) -> bool: ...
    def attach(self, slug: str, cols: int, rows: int) -> HostStream: ...
    def detach(self, stream: HostStream) -> bool: ...
    def redraw(self, stream: HostStream) -> bool: ...
    def session_name(self, slug: str) -> str: ...
    def slug_of(self, name: str) -> str: ...


class TmuxHost:
    session_prefix = tmux.SESSION_PREFIX

    def preflight(self, *, force: bool = False) -> Preflight:
        return tmux.preflight(force=force)

    def list(self) -> list[SessionInfo]:
        return tmux.list_sessions()

    def exists(self, slug: str) -> bool:
        return tmux.has_session(slug)

    def create(self, slug: str, *, cols: int, rows: int, cwd: str) -> None:
        tmux.new_session(slug, cols=cols, rows=rows, cwd=cwd)

    def respawn(self, slug: str, *, cwd: str) -> None:
        tmux.respawn(slug, cwd=cwd)

    def kill(self, slug: str) -> bool:
        return tmux.kill(slug)

    def capture(self, slug: str, *, history_only: bool = False) -> str:
        return tmux.capture(slug, history_only=history_only)

    def resize(self, slug: str, *, cols: int, rows: int) -> None:
        tmux.resize(slug, cols=cols, rows=rows)

    def send_keys(self, slug: str, line: str) -> bool:
        return tmux.send_keys(slug, line)

    def session_name(self, slug: str) -> str:
        return tmux.session_name(slug)

    def slug_of(self, name: str) -> str:
        return tmux.slug_of(name)

    def attach(self, slug: str, cols: int, rows: int) -> HostStream:
        """A pty, sized before the fork, running `tmux attach-session`."""
        # Resolved here, before the fork. The child between `fork` and
        # `exec` runs with one thread and whatever locks the others were
        # holding, so it may not import a module — and the first call to
        # the selector imports one.
        term = _terminal()
        master, slave = term.openpty()
        term.set_winsize(slave, cols, rows)
        tty = os.ttyname(slave)
        argv = tmux.attach_argv(slug)
        env = dict(os.environ, **tmux.ATTACH_ENV)
        # A vori started from inside tmux hands the child a $TMUX that makes
        # `attach-session` refuse to nest. The shell it opens is not the one
        # vori is running in, so the refusal is wrong here.
        env.pop("TMUX", None)
        env.pop("TMUX_PANE", None)
        pid = os.fork()
        if pid == 0:                      # child: exec-only from here
            try:
                os.close(master)
                os.setsid()
                term.set_controlling_tty(slave)
                for fd in (0, 1, 2):
                    os.dup2(slave, fd)
                if slave > 2:
                    os.close(slave)
                os.execvpe(argv[0], argv, env)
            except BaseException:
                pass
            os._exit(126)
        os.close(slave)
        os.set_blocking(master, False)
        return HostStream(master, pid, tty)

    def detach(self, stream: HostStream) -> bool:
        return tmux.detach_client(stream.tty)

    def redraw(self, stream: HostStream) -> bool:
        return tmux.refresh_client(stream.tty)
