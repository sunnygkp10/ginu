"""The capability manifest: every external tool vori depends on, in one file.

`capabilities.json` beside this module is the data; this is the loader, the
validator and the evaluator (tool-readiness brief, task 1). Everything that
asks "is X here, and how would it get here?" — the post-install check, the
just-in-time ask, the Settings row, the MCP-config builder, the
fresh-machine test — reads this, never a table of its own.

Two kinds of row:

- **capability** — what the user gets ("browsing"). It `needs` tools, in
  install order, and/or `needs_any` (one of: the engine CLIs; or, for
  browsing, one of Chrome / Playwright's Chromium, on top of `needs`). `level` is
  `hard` or `optional`; an optional one must say what vori can do without
  it (`fallback`), because that sentence is what the user hears on a no.
- **tool** — a thing on disk ("node"). Per platform it says how to
  `detect` it (structured probes, never a shell string) and how to
  `install` it (an ordered list of options, the first whose `requires`
  are met wins, and every list has one that needs nothing). A tool may
  `need` other tools to install — Codex and Gemini install through npm,
  so they need `node`.

Rules the validator enforces, so a bad edit fails at load rather than on a
user's machine:

- **Every platform key, every tool, both tables.** `darwin`,
  `windows-x64`, `windows-arm64`, `linux`. A platform with nothing to run
  says so explicitly (`copy-only`, `not-here`, `system`, `bundled`); a
  missing key is a load error, never "use another platform's row" (ADR
  0035: refuse, never default wider).
- **No dangling ids** in `needs`, `needs_any`, `requires` or
  `alternatives`, and no cycles in the tool graph.
- **An optional capability carries a non-empty `fallback`.**
- **`size_mb` is a number or null** — null is "unknown size", never a
  guessed figure.
- **A tool no capability uses is `detect_only`** — listed for the
  inventory (the OS helpers, Kiro, the package managers), never something
  vori would install on its own.

The platform key comes from `capability.detect_target()`, which already
reads the process's own arch under Windows' Prism emulation — never
`platform.machine()`, which answers for the host.

Absence is `capability.Absent(capability, reason)`, the one spelling of it
(FR-8); readiness is `Ready`. `evaluate` never raises for an absent or
unprobeable tool — a probe that throws reads as absent, with the reason.
Detection itself is the detector's job (task 2): this module only walks
the manifest and asks it, so a test can hand in a detector where
everything is missing.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Protocol

from .. import capability as _cap

#: The data file, beside this module.
MANIFEST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "capabilities.json")

SCHEMA = 1

#: The four platform keys every tool row must answer for.
PLATFORMS = ("darwin", "windows-x64", "windows-arm64", "linux")

LEVELS = ("hard", "optional")

#: Probe kinds. `cli` defers to `cli_discovery` (its binary overrides,
#: fallback install paths, driveable and sign-in state) so an engine row
#: never second-guesses the probe the Prerequisites screen already trusts.
#: `not-here` is a declared absence on that platform and must stand alone.
PROBE_KINDS = ("which", "path", "cmd", "mcp-present", "cli", "not-here")

#: Install methods that run something.
AUTOMATIC_METHODS = ("winget", "brew", "npx", "npm", "cli-installer")
#: Install methods that run nothing: a line to copy, a declared absence,
#: part of the OS, or shipped inside vori's own bundle.
PASSIVE_METHODS = ("copy-only", "not-here", "system", "bundled")
METHODS = AUTOMATIC_METHODS + PASSIVE_METHODS

#: Named steps the installer knows how to do after a successful run —
#: names, not code, so the manifest never carries a script.
#: `fix-cli-path`: `installer.fix_cli_path` (claude's installer skips PATH).
#: `verify`: run the tool's detect again rather than trust the exit code.
POST_STEPS = ("fix-cli-path", "verify")

TOOL_KINDS = ("engine-cli", "vcs", "terminal", "runtime", "mcp-server",
              "browser", "package-manager", "os-helper")


class ManifestError(ValueError):
    """The manifest failed validation. Carries every problem found, not
    just the first, so one edit-and-reload fixes them all."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("capability manifest is invalid:\n  - "
                         + "\n  - ".join(self.problems))


# ── the model ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Probe:
    kind: str
    names: tuple[str, ...] = ()        # which: every name must resolve
    paths: tuple[str, ...] = ()        # path: any one existing is enough
    argv: tuple[str, ...] = ()         # cmd
    timeout_s: float | None = None     # cmd: mandatory
    version_regex: str = ""            # cmd: first two groups are major.minor
    min_version: str = ""              # cmd: "2.30"
    server_name: str = ""              # mcp-present
    cli_id: str = ""                   # cli
    reason: str = ""                   # not-here

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"kind": self.kind}
        if self.names:
            out["names"] = list(self.names)
        if self.paths:
            out["paths"] = list(self.paths)
        if self.argv:
            out["argv"] = list(self.argv)
        if self.timeout_s is not None:
            out["timeout_s"] = self.timeout_s
        if self.version_regex:
            out["version_regex"] = self.version_regex
        if self.min_version:
            out["min_version"] = self.min_version
        if self.server_name:
            out["server_name"] = self.server_name
        if self.cli_id:
            out["id"] = self.cli_id
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass(frozen=True)
class InstallOption:
    method: str
    argv: tuple[str, ...] = ()         # headless: run directly, hidden
    shell_command: str = ""            # visible: handed whole to a console
    visible: bool = False
    needs_admin: bool = False
    requires: tuple[str, ...] = ()     # tool ids that must be detected first
    timeout_s: float | None = None
    post: tuple[str, ...] = ()
    command: str = ""                  # copy-only: the bare line Copy puts on the clipboard
    hint: str = ""                     # prose for display, never pasted
    by_distro: tuple[tuple[str, str], ...] = ()   # copy-only on Linux
    reason: str = ""                   # not-here

    @property
    def automatic(self) -> bool:
        return self.method in AUTOMATIC_METHODS

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"method": self.method}
        if self.argv:
            out["argv"] = list(self.argv)
        if self.shell_command:
            out["shell_command"] = self.shell_command
        if self.automatic:
            out["visible"] = self.visible
        if self.needs_admin:
            out["needs_admin"] = True
        if self.requires:
            out["requires"] = list(self.requires)
        if self.timeout_s is not None:
            out["timeout_s"] = self.timeout_s
        if self.post:
            out["post"] = list(self.post)
        if self.command:
            out["command"] = self.command
        if self.hint:
            out["hint"] = self.hint
        if self.by_distro:
            out["by_distro"] = dict(self.by_distro)
        if self.reason:
            out["reason"] = self.reason
        return out


@dataclass(frozen=True)
class McpLaunch:
    command: str
    args: tuple[str, ...]

    def to_dict(self) -> dict:
        return {"command": self.command, "args": list(self.args)}


@dataclass(frozen=True)
class Mcp:
    server_name: str
    launch: tuple[tuple[str, McpLaunch], ...]

    def launch_for(self, platform: str) -> McpLaunch | None:
        return dict(self.launch).get(platform)

    def to_dict(self) -> dict:
        return {"server_name": self.server_name,
                "launch": {k: v.to_dict() for k, v in self.launch}}


@dataclass(frozen=True)
class Tool:
    id: str
    label: str
    kind: str
    detect: tuple[tuple[str, tuple[Probe, ...]], ...]
    install: tuple[tuple[str, tuple[InstallOption, ...]], ...]
    ask_text: str = ""
    size_mb: float | None = None
    needs: tuple[str, ...] = ()
    detect_only: bool = False
    mcp: Mcp | None = None
    notes: tuple[str, ...] = ()

    def detect_for(self, platform: str) -> tuple[Probe, ...] | None:
        """The probes for `platform`, or None when the manifest has no row
        for it — which the caller must read as a refusal, never as another
        platform's row."""
        return dict(self.detect).get(platform)

    def install_for(self, platform: str) -> tuple[InstallOption, ...] | None:
        return dict(self.install).get(platform)

    def not_here(self, platform: str) -> str:
        """The declared-absence reason on `platform`, or ""."""
        probes = self.detect_for(platform) or ()
        return probes[0].reason if len(probes) == 1 and probes[0].kind == "not-here" else ""

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"id": self.id, "label": self.label, "kind": self.kind}
        if self.needs:
            out["needs"] = list(self.needs)
        if self.detect_only:
            out["detect_only"] = True
        out["ask_text"] = self.ask_text
        out["size_mb"] = self.size_mb
        out["detect"] = {k: [p.to_dict() for p in v] for k, v in self.detect}
        out["install"] = {k: [o.to_dict() for o in v] for k, v in self.install}
        if self.mcp is not None:
            out["mcp"] = self.mcp.to_dict()
        if self.notes:
            out["notes"] = list(self.notes)
        return out


@dataclass(frozen=True)
class Alternative:
    """A declared stand-in for one needed tool on some platforms (Edge for
    Playwright's Chromium on Windows). Data for the MCP-config builder;
    `evaluate` never counts it — the default path is the bundled one."""
    for_tool: str
    use: str
    platforms: tuple[str, ...]
    mcp_args: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"for": self.for_tool, "use": self.use,
                               "platforms": list(self.platforms)}
        if self.mcp_args:
            out["mcp_args"] = list(self.mcp_args)
        return out


@dataclass(frozen=True)
class Capability:
    id: str
    label: str
    spoken: str
    level: str
    engines: tuple[str, ...]
    needs: tuple[str, ...] = ()
    needs_any: tuple[str, ...] = ()
    fallback: str = ""
    triggers: tuple[str, ...] = ()
    offer_just_in_time: bool = False
    hard_for_engines: tuple[str, ...] = ()
    alternatives: tuple[Alternative, ...] = ()

    @property
    def optional(self) -> bool:
        return self.level == "optional"

    def usable_on(self, engine: str) -> bool:
        return _cap.ANY in self.engines or engine in self.engines

    def to_dict(self) -> dict:
        out: dict[str, Any] = {"id": self.id, "label": self.label,
                               "spoken": self.spoken}
        if self.triggers:
            out["triggers"] = list(self.triggers)
        out["level"] = self.level
        if self.hard_for_engines:
            out["hard_for_engines"] = list(self.hard_for_engines)
        out["engines"] = list(self.engines)
        if self.offer_just_in_time:
            out["offer_just_in_time"] = True
        if self.needs:
            out["needs"] = list(self.needs)
        if self.needs_any:
            out["needs_any"] = list(self.needs_any)
        if self.alternatives:
            out["alternatives"] = [a.to_dict() for a in self.alternatives]
        out["fallback"] = self.fallback
        return out


@dataclass(frozen=True)
class Ready:
    """The capability (or tool) is usable on this platform. `tools` are the
    ids found present, in manifest order — for `needs_any`, the ones that
    answered."""
    capability: str
    platform: str
    tools: tuple[str, ...] = ()


class Detector(Protocol):
    """Answers one probe for one tool: present or not. The real one (task
    2) does `which`/`path`/`cmd`/`mcp-present`/`cli` with timeouts; a test
    passes one where everything is absent."""

    def __call__(self, tool_id: str, probe: Probe) -> bool: ...


# ── the platform key ─────────────────────────────────────────────────────

def platform_key(target: tuple[str, str] | None = None) -> str:
    """The manifest's key for `(os, arch)` — `capability.detect_target()`
    when not given, never `platform.machine()`.

    macOS and Linux rows are per OS; Windows is per arch, because an x64
    and an arm64 build install different things. Anything else passes
    through as `os-arch`, which no row answers — so it reads as a refusal,
    not as the nearest platform we do know.
    """
    os_name, arch = target if target is not None else _cap.detect_target()
    if os_name in ("darwin", "linux"):
        return os_name
    return f"{os_name}-{arch}"


# ── the manifest ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Manifest:
    capabilities: tuple[Capability, ...]
    tools: tuple[Tool, ...]
    platforms: tuple[str, ...] = PLATFORMS
    schema: int = SCHEMA
    _by_cap: dict = field(default_factory=dict, compare=False, repr=False)
    _by_tool: dict = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        self._by_cap.update({c.id: c for c in self.capabilities})
        self._by_tool.update({t.id: t for t in self.tools})

    def capability(self, cap_id: str) -> Capability:
        """By id; an unknown id raises KeyError rather than resolving to
        something nearby (ADR 0035)."""
        return self._by_cap[cap_id]

    def tool(self, tool_id: str) -> Tool:
        return self._by_tool[tool_id]

    def to_dict(self) -> dict:
        return {"schema": self.schema, "platforms": list(self.platforms),
                "capabilities": [c.to_dict() for c in self.capabilities],
                "tools": [t.to_dict() for t in self.tools]}

    def dumps(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"

    # ── order ──

    def install_order(self, id_: str) -> tuple[str, ...]:
        """Every tool `id_` (a capability with `needs`, or a tool) brings in,
        dependencies first, each once: `browse` → node, playwright-mcp,
        chromium. A `needs_any` capability has no single order — pick the
        tool, then ask for its order."""
        if id_ in self._by_cap:
            cap = self._by_cap[id_]
            if cap.needs_any and not cap.needs:
                raise ValueError(f"{id_} needs one of {list(cap.needs_any)}; "
                                 "ask for the chosen tool's order")
            # needs plus one of needs_any: the default pick is the first
            # needs_any entry (the one vori installs when none is present).
            roots = cap.needs + cap.needs_any[:1]
        else:
            roots = (self.tool(id_).id,)
        order: list[str] = []

        def visit(tid: str) -> None:
            if tid in order:
                return
            for dep in self._by_tool[tid].needs:
                visit(dep)
            order.append(tid)

        for tid in roots:
            visit(tid)
        return tuple(order)

    # ── evaluation ──

    def _tool_state(self, tool: Tool, detector: Detector,
                    platform: str) -> tuple[bool, str]:
        """`(present, why_not)` for one tool on `platform`."""
        probes = tool.detect_for(platform)
        if probes is None:
            return False, f"{tool.label}: {_cap.no_implementation(platform)}"
        reason = tool.not_here(platform)
        if reason:
            return False, f"{tool.label}: {reason}"
        failures = []
        for probe in probes:
            try:
                if detector(tool.id, probe):
                    return True, ""
            except Exception as e:      # noqa: BLE001 — a probe never raises out
                failures.append(f"{type(e).__name__}: {e}".rstrip(": "))
        if failures:
            return False, f"{tool.label} could not be checked ({failures[-1]})"
        return False, f"{tool.label} is not installed"

    def evaluate_tool(self, tool_id: str, detector: Detector,
                      target: str | None = None) -> Ready | _cap.Absent:
        platform = target or platform_key()
        tool = self.tool(tool_id)
        present, why = self._tool_state(tool, detector, platform)
        if present:
            return Ready(tool.id, platform, (tool.id,))
        return _cap.Absent(tool.id, why)

    def evaluate(self, cap_id: str, detector: Detector,
                 target: str | None = None, *,
                 engine: str | None = None) -> Ready | _cap.Absent:
        """`Ready`, or `Absent(cap_id, reason)` saying exactly what is
        missing. `target` is a manifest platform key (default: this
        machine's, via `platform_key()`); `engine`, when given, refuses a
        capability that engine cannot use before probing anything — on
        Codex, browsing is "not available on this engine", never offered."""
        cap = self.capability(cap_id)
        platform = target or platform_key()
        if engine is not None and not cap.usable_on(engine):
            return _cap.Absent(cap.id, f"{cap.spoken} is not available on "
                                       f"this engine ({engine})")
        present, missing = [], []
        for tid in cap.needs:
            ok, why = self._tool_state(self._by_tool[tid], detector, platform)
            (present.append(tid) if ok else missing.append(why))
        if cap.needs_any:
            found = []
            for tid in cap.needs_any:
                ok, _ = self._tool_state(self._by_tool[tid], detector, platform)
                if ok:
                    found.append(tid)
            if found:
                present.extend(found)
            else:
                labels = ", ".join(self._by_tool[t].label for t in cap.needs_any)
                missing.append(f"none of {labels} is installed here")
        if not missing:
            return Ready(cap.id, platform, tuple(present))
        return _cap.Absent(cap.id, f"{cap.label}: " + "; ".join(missing))


# ── loading and validation ───────────────────────────────────────────────

_CAP_KEYS = {"id", "label", "spoken", "level", "engines", "needs", "needs_any",
             "fallback", "triggers", "offer_just_in_time", "hard_for_engines",
             "alternatives"}
_TOOL_KEYS = {"id", "label", "kind", "detect", "install", "ask_text", "size_mb",
              "needs", "detect_only", "mcp", "notes"}
_PROBE_KEYS = {
    "which": {"names"}, "path": {"paths"},
    "cmd": {"argv", "timeout_s", "version_regex", "min_version"},
    "mcp-present": {"server_name"}, "cli": {"id"}, "not-here": {"reason"},
}
_OPTION_KEYS = {"method", "argv", "shell_command", "visible", "needs_admin",
                "requires", "timeout_s", "post", "command", "hint", "by_distro",
                "reason"}
_ALT_KEYS = {"for", "use", "platforms", "mcp_args"}
_ID = re.compile(r"^[a-z][a-z0-9-]*$")
_VERSION = re.compile(r"^\d+\.\d+$")


def _strs(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value)


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class _Checker:
    def __init__(self) -> None:
        self.problems: list[str] = []

    def need(self, ok: bool, msg: str) -> bool:
        if not ok:
            self.problems.append(msg)
        return ok

    def keys(self, obj: dict, allowed: set, where: str) -> None:
        extra = sorted(set(obj) - allowed)
        self.need(not extra, f"{where}: unknown key(s) {extra}")


def _parse_probe(raw: Any, where: str, ck: _Checker) -> Probe | None:
    if not ck.need(isinstance(raw, dict), f"{where}: a probe must be an object"):
        return None
    kind = raw.get("kind")
    if not ck.need(kind in PROBE_KINDS, f"{where}: probe kind {kind!r} is not one of {list(PROBE_KINDS)}"):
        return None
    ck.keys(raw, {"kind"} | _PROBE_KEYS[kind], where)
    if kind == "which":
        ck.need(_strs(raw.get("names")) and raw["names"], f"{where}: which needs a non-empty names list")
    elif kind == "path":
        ck.need(_strs(raw.get("paths")) and raw["paths"], f"{where}: path needs a non-empty paths list")
    elif kind == "cmd":
        ck.need(_strs(raw.get("argv")) and raw["argv"], f"{where}: cmd needs a non-empty argv list")
        ck.need(_num(raw.get("timeout_s")) and raw["timeout_s"] > 0,
                f"{where}: cmd needs a positive timeout_s (a probe without one can hang a first run)")
        regex = raw.get("version_regex", "")
        if regex:
            try:
                ck.need(re.compile(regex).groups >= 2,
                        f"{where}: version_regex needs two groups (major, minor)")
            except re.error as e:
                ck.problems.append(f"{where}: version_regex does not compile ({e})")
        mv = raw.get("min_version", "")
        if mv:
            ck.need(isinstance(mv, str) and bool(_VERSION.match(mv)),
                    f"{where}: min_version must look like '2.30'")
            ck.need(bool(regex), f"{where}: min_version needs a version_regex to read against")
    elif kind == "mcp-present":
        ck.need(isinstance(raw.get("server_name"), str) and bool(raw.get("server_name")),
                f"{where}: mcp-present needs a server_name")
    elif kind == "cli":
        ck.need(isinstance(raw.get("id"), str) and bool(raw.get("id")),
                f"{where}: cli needs an id")
    elif kind == "not-here":
        ck.need(isinstance(raw.get("reason"), str) and bool(raw.get("reason", "").strip()),
                f"{where}: not-here needs a reason")
    return Probe(
        kind=kind, names=tuple(raw.get("names") or ()), paths=tuple(raw.get("paths") or ()),
        argv=tuple(raw.get("argv") or ()),
        timeout_s=float(raw["timeout_s"]) if _num(raw.get("timeout_s")) else None,
        version_regex=raw.get("version_regex", "") or "", min_version=raw.get("min_version", "") or "",
        server_name=raw.get("server_name", "") or "", cli_id=raw.get("id", "") or "",
        reason=raw.get("reason", "") or "")


def _parse_option(raw: Any, where: str, ck: _Checker) -> InstallOption | None:
    if not ck.need(isinstance(raw, dict), f"{where}: an install option must be an object"):
        return None
    ck.keys(raw, _OPTION_KEYS, where)
    method = raw.get("method")
    if not ck.need(method in METHODS, f"{where}: method {method!r} is not one of {list(METHODS)}"):
        return None
    argv, shell = raw.get("argv"), raw.get("shell_command", "")
    if method in AUTOMATIC_METHODS:
        ck.need(isinstance(raw.get("visible"), bool),
                f"{where}: an automatic install must say visible true or false")
        if raw.get("visible"):
            ck.need(isinstance(shell, str) and bool(shell) and argv is None,
                    f"{where}: a visible install runs a shell_command in a console, not an argv")
        else:
            ck.need(_strs(argv) and bool(argv) and not shell,
                    f"{where}: a hidden install runs an argv, not a shell_command")
    else:
        ck.need(argv is None and not shell and "visible" not in raw and "requires" not in raw,
                f"{where}: a {method} option runs nothing, so takes no argv, shell_command, visible or requires")
    if method == "copy-only":
        ck.need(any(raw.get(k) for k in ("command", "hint", "by_distro")),
                f"{where}: copy-only needs a command, a hint or by_distro")
    if method == "not-here":
        ck.need(isinstance(raw.get("reason"), str) and bool(raw.get("reason", "").strip()),
                f"{where}: not-here needs a reason")
    if method in ("system", "bundled"):
        ck.need(bool(raw.get("hint")), f"{where}: {method} needs a hint saying where it comes from")
    if "requires" in raw:
        ck.need(_strs(raw["requires"]) and bool(raw["requires"]), f"{where}: requires must be a list of tool ids")
    if "post" in raw:
        ck.need(_strs(raw["post"]) and all(p in POST_STEPS for p in raw["post"]),
                f"{where}: post steps must be from {list(POST_STEPS)}")
    if "timeout_s" in raw:
        ck.need(_num(raw["timeout_s"]) and raw["timeout_s"] > 0, f"{where}: timeout_s must be positive")
    if "by_distro" in raw:
        bd = raw["by_distro"]
        ck.need(isinstance(bd, dict) and all(isinstance(k, str) and isinstance(v, str) and v
                                              for k, v in bd.items()),
                f"{where}: by_distro maps distro id -> command")
    for flag in ("needs_admin",):
        if flag in raw:
            ck.need(isinstance(raw[flag], bool), f"{where}: {flag} must be true or false")
    return InstallOption(
        method=method, argv=tuple(argv or ()), shell_command=shell or "",
        visible=bool(raw.get("visible", False)), needs_admin=bool(raw.get("needs_admin", False)),
        requires=tuple(raw.get("requires") or ()),
        timeout_s=float(raw["timeout_s"]) if _num(raw.get("timeout_s")) else None,
        post=tuple(raw.get("post") or ()), command=raw.get("command", "") or "",
        hint=raw.get("hint", "") or "",
        by_distro=tuple(sorted((raw.get("by_distro") or {}).items()))
        if isinstance(raw.get("by_distro"), dict) else (),
        reason=raw.get("reason", "") or "")


def _per_platform(raw: Any, platforms: tuple[str, ...], where: str, ck: _Checker) -> dict:
    """The per-platform table, with every platform present. A missing key is
    an error, never an implicit "same as another platform"."""
    if not ck.need(isinstance(raw, dict), f"{where}: must be an object keyed by platform"):
        return {}
    for p in platforms:
        ck.need(p in raw, f"{where}: no row for {p} (say copy-only or not-here; a missing key is never a default)")
    extra = sorted(set(raw) - set(platforms))
    ck.need(not extra, f"{where}: unknown platform(s) {extra}")
    return {p: raw[p] for p in platforms if p in raw}


def _parse_tool(raw: Any, platforms: tuple[str, ...], ck: _Checker) -> Tool | None:
    if not ck.need(isinstance(raw, dict), "tools: each row must be an object"):
        return None
    tid = raw.get("id")
    where = f"tool {tid!r}"
    if not ck.need(isinstance(tid, str) and bool(_ID.match(tid or "")), f"{where}: id must be lowercase-kebab"):
        return None
    ck.keys(raw, _TOOL_KEYS, where)
    ck.need(isinstance(raw.get("label"), str) and bool(raw.get("label")), f"{where}: needs a label")
    ck.need(raw.get("kind") in TOOL_KINDS, f"{where}: kind must be one of {list(TOOL_KINDS)}")
    detect_only = raw.get("detect_only", False)
    ck.need(isinstance(detect_only, bool), f"{where}: detect_only must be true or false")
    ck.need("size_mb" in raw and (raw["size_mb"] is None or (_num(raw["size_mb"]) and raw["size_mb"] > 0)),
            f"{where}: size_mb must be a positive number or null (unknown) — never a guess, never 0")
    ask = raw.get("ask_text", "")
    ck.need(isinstance(ask, str), f"{where}: ask_text must be a string")
    if not detect_only:
        ck.need(bool(ask and ask.strip()), f"{where}: an installable tool needs ask_text (the noun phrase Ginu asks with)")
    if "needs" in raw:
        ck.need(_strs(raw["needs"]), f"{where}: needs must be a list of tool ids")

    detect: list[tuple[str, tuple[Probe, ...]]] = []
    for p, probes in _per_platform(raw.get("detect"), platforms, f"{where} detect", ck).items():
        w = f"{where} detect.{p}"
        if not ck.need(isinstance(probes, list) and bool(probes), f"{w}: needs at least one probe"):
            continue
        parsed = [x for i, pr in enumerate(probes) if (x := _parse_probe(pr, f"{w}[{i}]", ck))]
        if any(x.kind == "not-here" for x in parsed):
            ck.need(len(probes) == 1, f"{w}: not-here must stand alone")
        detect.append((p, tuple(parsed)))

    install: list[tuple[str, tuple[InstallOption, ...]]] = []
    for p, options in _per_platform(raw.get("install"), platforms, f"{where} install", ck).items():
        w = f"{where} install.{p}"
        if not ck.need(isinstance(options, list) and bool(options), f"{w}: needs at least one option"):
            continue
        parsed = [x for i, op in enumerate(options) if (x := _parse_option(op, f"{w}[{i}]", ck))]
        ck.need(any(not o.requires for o in parsed),
                f"{w}: every option has requires — one must need nothing, or the row can end with no answer")
        if any(o.method == "not-here" for o in parsed):
            ck.need(len(options) == 1, f"{w}: not-here must stand alone")
        if detect_only:
            ck.need(all(not o.automatic for o in parsed),
                    f"{w}: a detect_only tool is never installed by Ginu (passive methods only)")
        install.append((p, tuple(parsed)))

    # A declared absence on one side and not the other is a contradiction.
    d, i = dict(detect), dict(install)
    for p in platforms:
        if p in d and p in i:
            dn = len(d[p]) == 1 and d[p][0].kind == "not-here"
            inn = len(i[p]) == 1 and i[p][0].method == "not-here"
            ck.need(dn == inn, f"{where}.{p}: detect and install disagree about not-here")

    mcp = None
    if "mcp" in raw:
        m = raw["mcp"]
        if ck.need(isinstance(m, dict) and isinstance(m.get("server_name"), str) and bool(m.get("server_name")),
                   f"{where} mcp: needs a server_name"):
            ck.keys(m, {"server_name", "launch"}, f"{where} mcp")
            launch = []
            for p, spec in _per_platform(m.get("launch"), platforms, f"{where} mcp.launch", ck).items():
                if ck.need(isinstance(spec, dict) and isinstance(spec.get("command"), str)
                           and bool(spec.get("command")) and isinstance(spec.get("args"), list),
                           f"{where} mcp.launch.{p}: needs command and args"):
                    ck.keys(spec, {"command", "args"}, f"{where} mcp.launch.{p}")
                    launch.append((p, McpLaunch(spec["command"], tuple(spec["args"]))))
            mcp = Mcp(m["server_name"], tuple(launch))
    notes = raw.get("notes", [])
    ck.need(_strs(notes) if notes else True, f"{where}: notes must be a list of strings")
    return Tool(
        id=tid, label=raw.get("label", "") or "", kind=raw.get("kind", "") or "",
        detect=tuple(detect), install=tuple(install), ask_text=ask or "",
        size_mb=float(raw["size_mb"]) if _num(raw.get("size_mb")) else None,
        needs=tuple(raw.get("needs") or ()), detect_only=bool(detect_only), mcp=mcp,
        notes=tuple(notes or ()))


def _parse_capability(raw: Any, platforms: tuple[str, ...], ck: _Checker) -> Capability | None:
    if not ck.need(isinstance(raw, dict), "capabilities: each row must be an object"):
        return None
    cid = raw.get("id")
    where = f"capability {cid!r}"
    if not ck.need(isinstance(cid, str) and bool(_ID.match(cid or "")), f"{where}: id must be lowercase-kebab"):
        return None
    ck.keys(raw, _CAP_KEYS, where)
    for k in ("label", "spoken"):
        ck.need(isinstance(raw.get(k), str) and bool(raw.get(k, "").strip()), f"{where}: needs {k}")
    level = raw.get("level")
    ck.need(level in LEVELS, f"{where}: level must be one of {list(LEVELS)}")
    ck.need(_strs(raw.get("engines")) and bool(raw.get("engines")), f"{where}: engines must be a non-empty list")
    needs, any_ = raw.get("needs", []), raw.get("needs_any", [])
    ck.need((_strs(needs) if needs else True) and (_strs(any_) if any_ else True),
            f"{where}: needs / needs_any must be lists of tool ids")
    ck.need(bool(needs) or bool(any_), f"{where}: needs, needs_any, or both")
    fallback = raw.get("fallback", "")
    ck.need(isinstance(fallback, str), f"{where}: fallback must be a string")
    if level == "optional":
        ck.need(bool(isinstance(fallback, str) and fallback.strip()),
                f"{where}: an optional capability needs a fallback — what Ginu can do without it")
    for k in ("triggers", "hard_for_engines"):
        if k in raw:
            ck.need(_strs(raw[k]), f"{where}: {k} must be a list of strings")
    if "offer_just_in_time" in raw:
        ck.need(isinstance(raw["offer_just_in_time"], bool), f"{where}: offer_just_in_time must be true or false")
    alts = []
    for i, a in enumerate(raw.get("alternatives") or []):
        w = f"{where} alternatives[{i}]"
        if not ck.need(isinstance(a, dict), f"{w}: must be an object"):
            continue
        ck.keys(a, _ALT_KEYS, w)
        ck.need(a.get("for") in (*needs, *any_),
                f"{w}: 'for' must be one of this capability's needs or needs_any")
        ck.need(_strs(a.get("platforms")) and all(p in platforms for p in a.get("platforms") or []),
                f"{w}: platforms must be manifest platform keys")
        alts.append(Alternative(a.get("for", ""), a.get("use", ""), tuple(a.get("platforms") or ()),
                                tuple(a.get("mcp_args") or ())))
    return Capability(
        id=cid, label=raw.get("label", "") or "", spoken=raw.get("spoken", "") or "",
        level=level or "", engines=tuple(raw.get("engines") or ()), needs=tuple(needs or ()),
        needs_any=tuple(any_ or ()), fallback=fallback or "", triggers=tuple(raw.get("triggers") or ()),
        offer_just_in_time=bool(raw.get("offer_just_in_time", False)),
        hard_for_engines=tuple(raw.get("hard_for_engines") or ()), alternatives=tuple(alts))


def _check_graph(caps: list[Capability], tools: list[Tool], ck: _Checker) -> None:
    ids = {t.id for t in tools}
    seen: set[str] = set()
    for t in tools:
        ck.need(t.id not in seen, f"tool {t.id!r}: duplicate id")
        seen.add(t.id)
        for dep in t.needs:
            ck.need(dep in ids, f"tool {t.id!r}: needs {dep!r}, which is not a tool in the manifest")
        for p, options in t.install:
            for o in options:
                for r in o.requires:
                    ck.need(r in ids, f"tool {t.id!r} install.{p}: requires {r!r}, which is not a tool")
    seen = set()
    for c in caps:
        ck.need(c.id not in seen, f"capability {c.id!r}: duplicate id")
        seen.add(c.id)
        for dep in (*c.needs, *c.needs_any):
            ck.need(dep in ids, f"capability {c.id!r}: needs {dep!r}, which is not a tool in the manifest")
        for a in c.alternatives:
            ck.need(a.use in ids, f"capability {c.id!r}: alternative {a.use!r} is not a tool")

    graph = {t.id: [d for d in t.needs if d in ids] for t in tools}
    state: dict[str, int] = {}

    def visit(n: str, path: list[str]) -> None:
        if state.get(n) == 2:
            return
        if state.get(n) == 1:
            ck.problems.append("tool needs form a cycle: " + " -> ".join(path + [n]))
            return
        state[n] = 1
        for m in graph[n]:
            visit(m, path + [n])
        state[n] = 2

    for n in graph:
        visit(n, [])

    # Reachable from some capability, directly or through a tool's needs.
    used: set[str] = set()
    stack = [d for c in caps for d in (*c.needs, *c.needs_any) if d in ids]
    while stack:
        n = stack.pop()
        if n not in used:
            used.add(n)
            stack.extend(graph.get(n, []))
    for t in tools:
        if t.id not in used:
            ck.need(t.detect_only, f"tool {t.id!r}: no capability uses it, so it must be detect_only")


def load_dict(raw: Any) -> Manifest:
    """Validate and build a `Manifest` from parsed JSON. Raises
    `ManifestError` listing every problem."""
    ck = _Checker()
    if not isinstance(raw, dict):
        raise ManifestError(["the manifest must be a JSON object"])
    ck.keys(raw, {"schema", "platforms", "capabilities", "tools"}, "manifest")
    ck.need(raw.get("schema") == SCHEMA, f"manifest: schema must be {SCHEMA}")
    platforms = tuple(raw.get("platforms") or ())
    ck.need(platforms == PLATFORMS, f"manifest: platforms must be exactly {list(PLATFORMS)}")
    platforms = PLATFORMS
    tools = [t for r in (raw.get("tools") or []) if (t := _parse_tool(r, platforms, ck))]
    caps = [c for r in (raw.get("capabilities") or []) if (c := _parse_capability(r, platforms, ck))]
    ck.need(bool(tools) and bool(caps), "manifest: needs at least one tool and one capability")
    _check_graph(caps, tools, ck)
    if ck.problems:
        raise ManifestError(ck.problems)
    return Manifest(capabilities=tuple(caps), tools=tuple(tools), platforms=platforms)


def loads(text: str) -> Manifest:
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        raise ManifestError([f"not valid JSON: {e}"]) from e
    return load_dict(raw)


def load(path: str | None = None) -> Manifest:
    with open(path or MANIFEST_PATH, encoding="utf-8") as f:
        return loads(f.read())


@lru_cache(maxsize=1)
def default() -> Manifest:
    """The shipped manifest, loaded once per process. Only the data is
    cached — detection never is (prereqs.py's rule)."""
    return load()


def evaluate(cap_id: str, detector: Detector, target: str | None = None, *,
             engine: str | None = None, manifest: Manifest | None = None) -> Ready | _cap.Absent:
    """`Manifest.evaluate` on the shipped manifest."""
    return (manifest or default()).evaluate(cap_id, detector, target, engine=engine)
