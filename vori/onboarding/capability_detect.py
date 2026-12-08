"""The real `Detector` for the capability manifest (tool-readiness brief, task 2).

`capabilities.evaluate(cap, detector)` asks one question per probe; this is
the thing that answers it on a real machine. Every kind in the manifest:

- **which** — every name resolves on PATH (`shutil.which`).
- **path** — any one path exists, after `{bundle}`, `${VAR}` and `~`
  expansion. A path containing `*` is a glob: any match counts (Playwright
  names its browser dirs by revision, `chromium-1247`, and the revision
  changes every release). Substituted values are glob-escaped, so a
  variable holding `[` is never read as a pattern. A path whose variable
  is unset or empty is skipped, never read as the filesystem root.
- **cmd** — run the argv with a timeout and `winproc.creationflags()`; the
  exit status must be 0, and when the row names a `version_regex` and
  `min_version`, the first two groups must meet it. A hung child is killed
  and the probe answers absent — it never blocks the caller past its
  timeout (plus a short, fixed reap).
- **mcp-present** — the server name is in Claude's user-scope `mcpServers`
  (`claude_mcp.read_user_scope()`); read-only, never edited.
- **cli** — `cli_discovery`'s own file-based installed check, so an engine
  row agrees with the Prerequisites screen.
- **not-here** — always absent (the evaluator normally short-circuits it).

`pathprobe.refresh_environ()` runs once at construction (and on `refresh()`),
so a tool installed a moment ago by an installer that only edited the
registry or a profile is found without a restart. Every external effect is
an injected seam so tests never read the real machine.
"""
from __future__ import annotations

import glob as _glob
import os
import re
import shutil
import subprocess
from typing import Any, Callable, Mapping

from .. import winproc
from . import pathprobe
from .capabilities import Probe

#: Longest we wait for a killed child's pipes to close.
_REAP_S = 1.0
#: A `cmd` probe with no timeout of its own (the validator forbids it, but
#: a hand-built Probe may) still gets one.
DEFAULT_TIMEOUT_S = 5.0


def _run_cmd(argv: tuple[str, ...], timeout_s: float) -> tuple[int, str]:
    """`(returncode, stdout)`; `(-1, "")` when it could not start or hung."""
    try:
        proc = subprocess.Popen(
            list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace",
            creationflags=winproc.creationflags())
    except (OSError, ValueError):
        return -1, ""
    try:
        out, _ = proc.communicate(timeout=timeout_s)
        return proc.returncode, out or ""
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.communicate(timeout=_REAP_S)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass
        return -1, ""


def _read_user_scope() -> Mapping[str, Any]:
    from ..extensions.adapters import claude_mcp
    return claude_mcp.read_user_scope()


def _cli_installed(cli_id: str) -> bool:
    from .. import cli_discovery
    for spec in cli_discovery.CLIS:
        if spec.id == cli_id:
            return cli_discovery._installed(spec.binary())
    return False


def _version_ok(text: str, regex: str, minimum: str) -> bool:
    m = re.search(regex, text)
    if not m or len(m.groups()) < 2:
        return False
    try:
        got = (int(m.group(1)), int(m.group(2)))
        want_major, want_minor = (int(p) for p in minimum.split(".")[:2])
    except ValueError:
        return False
    return got >= (want_major, want_minor)


class RealDetector:
    """Callable `Detector`. Construct one per check; seams are for tests."""

    def __init__(self, *, bundle: str | None = None,
                 which: Callable[[str], str | None] = shutil.which,
                 exists: Callable[[str], bool] = os.path.exists,
                 glob: Callable[[str], list[str]] = _glob.glob,
                 run: Callable[[tuple[str, ...], float], tuple[int, str]] = _run_cmd,
                 user_mcp: Callable[[], Mapping[str, Any]] = _read_user_scope,
                 cli_installed: Callable[[str], bool] = _cli_installed,
                 refresh: Callable[[], Any] | None = pathprobe.refresh_environ):
        self._bundle = bundle if bundle is not None else os.environ.get(
            "VORI_APP_BUNDLE", "")
        self._which, self._exists, self._run = which, exists, run
        self._glob = glob
        self._user_mcp, self._cli_installed = user_mcp, cli_installed
        self._refresh = refresh
        self.refresh()

    def refresh(self) -> None:
        """Re-read PATH from the registry/profile. A failure leaves PATH as
        it was — detection still runs, on the environment we have."""
        if self._refresh is not None:
            try:
                self._refresh()
            except Exception:  # noqa: BLE001
                pass

    def __call__(self, tool_id: str, probe: Probe) -> bool:
        kind = probe.kind
        if kind == "which":
            return bool(probe.names) and all(self._which(n) for n in probe.names)
        if kind == "path":
            return any(self._path_present(p) for p in probe.paths)
        if kind == "cmd":
            if not probe.argv:
                return False
            code, out = self._run(probe.argv, probe.timeout_s or DEFAULT_TIMEOUT_S)
            if code != 0:
                return False
            if probe.version_regex and probe.min_version:
                return _version_ok(out, probe.version_regex, probe.min_version)
            return True
        if kind == "mcp-present":
            return probe.server_name in self._user_mcp()
        if kind == "cli":
            return self._cli_installed(probe.cli_id)
        return False

    def _path_present(self, template: str) -> bool:
        glob_mode = "*" in template
        path = self._expand(template, escape=glob_mode)
        if not path:
            return False
        if glob_mode:
            try:
                return bool(self._glob(path))
            except OSError:
                return False
        return self._exists(path)

    def _expand(self, path: str, escape: bool = False) -> str:
        """`""` when the path cannot be resolved (no bundle, unset variable).
        `escape` glob-escapes every substituted value."""
        esc = _glob.escape if escape else (lambda v: v)
        if "{bundle}" in path:
            if not self._bundle:
                return ""
            path = path.replace("{bundle}", esc(self._bundle))
        for var in re.findall(r"\$\{(\w+)\}", path):
            if not os.environ.get(var):
                return ""
            path = path.replace("${%s}" % var, esc(os.environ[var]))
        if path == "~" or path[:2] in ("~/", "~\\"):
            path = esc(os.path.expanduser("~")) + path[1:]
        return path


def default_detector() -> RealDetector:
    return RealDetector()
