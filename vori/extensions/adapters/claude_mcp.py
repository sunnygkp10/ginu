"""The Claude Code MCP adapter (Extensions design §7.3, decision "MCP
posture", implementation task 27 `integrationsync`).

Task 25 (`integrations.py`) owns the `mcp` definition and never spawns
anything. Task 26 (`integration_probe.py`) runs the handshake and stores the
verdict. This module is the third leg: keeping Claude Code's own
`~/.claude.json` in step with what the vault says, through the CLI it owns —
never by writing the file by hand (IN-5).

**One rule decides everything here — the user's "MCP posture":** Claude Code's
own *user-scope* `mcpServers` is reconciled automatically, both directions.
Everything else that could conceivably hold an MCP server — Claude Code's
own per-project maps, a workdir's `.mcp.json`, Claude Desktop, Cursor,
Windsurf — is **scan-only** (IN-2): named, listed, never written to and
never adopted without being asked. The line is not "ours vs. foreign", it is
"the one scope vori manages vs. everything else."

**Write through the CLI, read through the file.** `reconcile()` drives
`claude mcp add|remove -s user …`; it never opens `~/.claude.json` for
writing. Reading goes straight to the file because `claude mcp list`'s
output is human text with health glyphs and parsing that would be brittle,
while the JSON shape is stable.
**Never project scope.** Every `add` this module issues carries `-s user`.
Nothing here ever touches `<workdir>/.mcp.json` or a per-project map — that
would be vori writing into the user's repo, which the generalised principle this
whole area answers to forbids: vori's data lives in the vault, and a
vendor's directory only ever gets a sync adapter, never a write.

## The four cases `reconcile()` folds together

1. An enabled `mcp` definition with no matching Claude Code entry →
   `claude mcp add`.
2. One that exists but differs (command, args, url, transport) → `claude mcp
   remove` then `add` — the vault wins — and vori says once what changed.
3. Present in Claude Code's user scope but not in the vault → **adopted
   into the vault**, silently (IN-15): a server already live for every
   worker is not a secret, and it is not vori's to delete.
4. A definition turned `enabled: false` while Claude Code still runs it →
   `claude mcp remove`. `enabled` governs reachability everywhere else in
   this area; a paused integration whose server is still live would be a
   lie about what "paused" means.
A definition whose transport authenticates through a header never takes any
of these paths (`_blocked_reason`): a header's value has no home but the
config file itself (§7.4), and baking a secret into `~/.claude.json` is
exactly the leak `vori/storage/secrets.py` exists to prevent. Such a row is
left alone and named in the result, for the detail card to show the command
the user can run themselves.

## `@latest`, left alone, but never silent
Decision (§9.2/11): don't manage versions, just notice. `mcp` servers are
routinely pinned to `@latest`, so pinning them here would mean vori deciding
when the user gets fixes — a bigger commitment than this area is worth. Instead
`reconcile()` reads `server_version` off task 26's last probe for each
enabled `mcp` row and remembers it; when it changes since the last thing it
remembered, one sentence goes into `said` and nothing is written to the
definition. The comparison is local-only (`~/.vori/local.json`, its own key)
— exactly the machine-local discipline task 26 already uses for the probe
verdict itself.

## Foreign finds, never silent
`scan_foreign()` is read-only and cheap: it looks in the four scan-only
places and returns what it finds, tagged with which one. Nothing there is
written anywhere. `adopt_scanned()` is the one function that turns a found
row into a vault definition, and it is never called by `reconcile()` — only
by whoever has the user's explicit say-so (the screen's scan strip, later).

## When this runs

Session start (called once, before the first worker spawns — wiring that
call is the session bootstrap's job, not this module's) and after any vault
commit that touches `extensions/integrations/`. `ClaudeMCP.hook()` is the
`VaultWriter(post_commit=[...])` callable for the second occasion, the same
seam `claude_skills.py` uses for skills. **Never on a poll, never on a page
load** — there is no timer anywhere in this module and no query that
triggers a reconcile as a side effect of being asked a question.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ... import cli_discovery, winproc
from ...config import CFG
from ...state.disk import write_json_atomic
from ...state.registry import HandlerError
from ...storage import paths as storage_paths
from .. import integration_probe
from .. import integrations

log = logging.getLogger(__name__)

# ── where the vendor configs live, each overridable for a test ──────────

ENV_CLAUDE_JSON = "VORI_CLAUDE_JSON"
ENV_DESKTOP_CONFIG = "VORI_CLAUDE_DESKTOP_CONFIG"
ENV_CURSOR_CONFIG = "VORI_CURSOR_MCP_CONFIG"
ENV_WINDSURF_CONFIG = "VORI_WINDSURF_MCP_CONFIG"
ENV_WORKDIR_MCP_JSON = "VORI_WORKDIR_MCP_JSON"


def claude_json_path() -> Path:
    override = os.environ.get(ENV_CLAUDE_JSON)
    return Path(override).expanduser() if override else Path.home() / ".claude.json"


def desktop_config_path() -> Path:
    override = os.environ.get(ENV_DESKTOP_CONFIG)
    if override:
        return Path(override).expanduser()
    return (Path.home() / "Library" / "Application Support" / "Claude"
            / "claude_desktop_config.json")


def cursor_config_path() -> Path:
    override = os.environ.get(ENV_CURSOR_CONFIG)
    return Path(override).expanduser() if override else Path.home() / ".cursor" / "mcp.json"


def windsurf_config_path() -> Path:
    override = os.environ.get(ENV_WINDSURF_CONFIG)
    if override:
        return Path(override).expanduser()
    return Path.home() / ".codeium" / "windsurf" / "mcp_config.json"


def workdir_mcp_path() -> Path:
    override = os.environ.get(ENV_WORKDIR_MCP_JSON)
    if override:
        return Path(override).expanduser()
    return Path(CFG.WORKDIR or os.getcwd()) / ".mcp.json"


# ── where a found server says it came from ───────────────────────────────

CLAUDE_PROJECT = "claude-code-project"
WORKDIR_MCP = "workdir-mcp-json"
CLAUDE_DESKTOP = "claude-desktop"
CURSOR = "cursor"
WINDSURF = "windsurf"


# ── the one way out to the machine ───────────────────────────────────────
#
# Every file read and every `claude mcp` invocation goes through a Runner,
# the same discipline `integration_probe.py` uses, so a test drives every
# branch of `reconcile()` and `scan_foreign()` without touching the real
# `~/.claude.json` or spawning the real CLI.

def _argv_for_add(name: str, spec: Mapping[str, Any]) -> list[str]:
    argv = [CFG.CLAUDE_BIN, "mcp", "add", "-s", "user"]
    transport = str(spec.get("type") or "stdio")
    if transport != "stdio":
        argv += ["--transport", transport]
    for k, v in (spec.get("env") or {}).items():
        argv += ["-e", f"{k}={v}"]
    argv.append(name)
    if transport == "stdio":
        argv += ["--", str(spec.get("command") or ""), *[str(a) for a in spec.get("args") or []]]
    else:
        argv.append(str(spec.get("url") or ""))
    return argv


def _argv_for_remove(name: str) -> list[str]:
    return [CFG.CLAUDE_BIN, "mcp", "remove", "-s", "user", name]


@dataclass
class Runner:
    def read_json(self, path: Path) -> dict[str, Any]:
        """The parsed file, or `{}` — missing, unreadable and empty all
        read the same to a caller that only wants to know what is there.
        This is the read side, and it is a file read on purpose (module
        docstring): `claude mcp list`'s text output is not this stable."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def add(self, name: str, spec: Mapping[str, Any]) -> None:
        self._run(_argv_for_add(name, spec))

    def remove(self, name: str) -> None:
        self._run(_argv_for_remove(name))

    def _run(self, argv: Sequence[str]) -> None:
        argv = list(argv)
        if argv:
            argv[0] = cli_discovery.resolve_binary(argv[0]) or argv[0]
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=30,
                               creationflags=winproc.creationflags())
        except OSError as e:
            raise RuntimeError(f"could not run {argv[0]}: {e}") from e
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout or f"exit {p.returncode}").strip())


_runner = Runner()


def _R(runner: Runner | None) -> Runner:
    return runner or _runner


# ── reading Claude Code's own user scope ─────────────────────────────────

def read_user_scope(runner: Runner | None = None) -> dict[str, dict[str, Any]]:
    """`{name: spec}` for `~/.claude.json`'s user-scope `mcpServers` — the
    one scope this module reconciles both directions."""
    data = _R(runner).read_json(claude_json_path())
    servers = data.get("mcpServers")
    if not isinstance(servers, Mapping):
        return {}
    return {str(k): dict(v) for k, v in servers.items() if isinstance(v, Mapping)}


# ── scanning everything else: read-only, never adopted without being asked

def _servers_from(data: Mapping[str, Any], where: str,
                  project: str | None = None) -> list[dict[str, Any]]:
    servers = data.get("mcpServers")
    if not isinstance(servers, Mapping):
        return []
    out = [{"where": where, "name": str(k), "spec": dict(v),
           **({"project": project} if project is not None else {})}
          for k, v in servers.items() if isinstance(v, Mapping)]
    return out


def scan_foreign(runner: Runner | None = None) -> list[dict[str, Any]]:
    """Every MCP server this machine holds outside the one scope vori
    manages (IN-2): Claude Code's own per-project maps, a workdir
    `.mcp.json`, Claude Desktop, Cursor, Windsurf. A row is `{where, name,
    spec}`, plus `project` for a per-project find. A config that is absent
    contributes nothing — looked for and skipped, never assumed."""
    r = _R(runner)
    out: list[dict[str, Any]] = []

    claude_json = r.read_json(claude_json_path())
    projects = claude_json.get("projects")
    if isinstance(projects, Mapping):
        for proj_path, proj in projects.items():
            if isinstance(proj, Mapping):
                out.extend(_servers_from(proj, CLAUDE_PROJECT, project=str(proj_path)))

    out.extend(_servers_from(r.read_json(workdir_mcp_path()), WORKDIR_MCP))
    out.extend(_servers_from(r.read_json(desktop_config_path()), CLAUDE_DESKTOP))
    out.extend(_servers_from(r.read_json(cursor_config_path()), CURSOR))
    out.extend(_servers_from(r.read_json(windsurf_config_path()), WINDSURF))
    return out


# ── one integration row ↔ one Claude Code spec ───────────────────────────

def claude_name(row: Mapping[str, Any]) -> str:
    """The name Claude Code knows this server by: `mcp.server_name` when
    given, the slug otherwise (task 25 leaves `server_name` optional)."""
    mcp = row.get("mcp") or {}
    return str(mcp.get("server_name") or row.get("slug") or "")


def _blocked_reason(row: Mapping[str, Any]) -> str:
    """Why this row is left alone rather than added or replaced. A header
    is always secret-backed (task 25's `_validate_refs` refuses a literal
    header value), and a header lives in the config file itself — there is
    no environment-variable indirection the way there is for `env` — so
    driving `claude mcp add --header` here would write a credential value
    straight into `~/.claude.json` (§7.4). Left for the detail card to hand
    the user the command instead."""
    mcp = row.get("mcp") or {}
    if mcp.get("headers"):
        return ("its transport authenticates through a header, and Ginu "
                "will not put a credential in a config file — use the "
                "command on its detail card instead")
    return ""


def spec_from_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """The Claude Code shape this definition wants to exist as. Only
    literal `env` entries are carried — a `{name, secret}` one is left out
    entirely, because the value it would need lives in the keychain and
    `claude mcp add -e` would write it to a plaintext file (§7.4); giving
    that server its credential is a different, not-yet-built seam
    (`ClaudeBridge.env_extra`), not this module's job."""
    mcp = row.get("mcp") or {}
    transport = str(mcp.get("transport") or "stdio")
    spec: dict[str, Any] = {"type": transport}
    if transport == "stdio":
        spec["command"] = str(mcp.get("command") or "")
        spec["args"] = [str(a) for a in mcp.get("args") or []]
    else:
        spec["url"] = str(mcp.get("url") or "")
    literal_env = {str(e["name"]): str(e["value"]) for e in mcp.get("env") or []
                  if isinstance(e, Mapping) and e.get("name") and "value" in e}
    if literal_env:
        spec["env"] = literal_env
    return spec


def _same_spec(existing: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
    """Differs enough to reconcile: transport, command/args or url. `env`
    is deliberately not part of the comparison — Claude Code may normalise
    or add to it, and diffing on a field vori does not fully control would
    turn every read into a false "differs"."""
    transport = str(existing.get("type") or "stdio")
    if transport != wanted["type"]:
        return False
    if wanted["type"] == "stdio":
        return (str(existing.get("command") or "") == wanted.get("command", "")
                and [str(a) for a in existing.get("args") or []] == wanted.get("args", []))
    return str(existing.get("url") or "") == wanted.get("url", "")


# ── adoption: a found server becomes a vault definition ──────────────────

def _adopt(name: str, spec: Mapping[str, Any], *, writer, actor: str) -> dict[str, Any]:
    transport = str(spec.get("type") or spec.get("transport") or "stdio")
    mcp_block: dict[str, Any] = {"transport": transport, "server_name": name, "scope": "user"}
    if transport == "stdio":
        mcp_block["command"] = str(spec.get("command") or "")
        mcp_block["args"] = [str(a) for a in spec.get("args") or []]
    else:
        mcp_block["url"] = str(spec.get("url") or "")
    fields = {"name": name, "integration_kind": integrations.MCP,
             "use_when": "", "mcp": mcp_block}
    return integrations.create_integration(fields, writer=writer, actor=actor)


def adopt_scanned(entry: Mapping[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """Turn one `scan_foreign()` row into a vault definition. Never called
    by `reconcile()` — only by whoever is carrying the user's explicit say-so,
    because everything `scan_foreign` finds is, by definition, not Claude
    Code's own user scope (that half adopts itself, silently, in
    `reconcile()`)."""
    name = str(entry.get("name") or "")
    if not name:
        raise HandlerError("invalid", "which server?")
    return _adopt(name, entry.get("spec") or {}, writer=writer, actor=actor)


# ── version drift: noticed, never managed ────────────────────────────────
#
# `@latest` is left alone (decision §9.2/11) — this only remembers the last
# `server_version` a probe reported per slug and says one sentence when it
# changes. Machine-local, its own key in `local.json`, so it never
# collides with `integration_probe`'s own record under the same file.

_DRIFT_KEY = "integration_sync_versions"
_drift_lock = threading.RLock()


def _local() -> dict[str, Any]:
    try:
        with open(storage_paths.local_json(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_local(d: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(storage_paths.local_json()), exist_ok=True)
    write_json_atomic(str(storage_paths.local_json()), d)


def _version_drift_lines(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    lines: list[str] = []
    with _drift_lock:
        store = _local()
        versions = dict(store.get(_DRIFT_KEY) or {})
        touched = False
        for row in rows:
            slug = str(row.get("slug") or "")
            version = integration_probe.status_of(slug).get("server_version") or ""
            if not version:
                continue
            prev = versions.get(slug)
            if prev is not None and prev != version:
                lines.append(
                    f"{row.get('name') or slug}'s server now reports version "
                    f"{version} (it was {prev}) — the definition is unchanged")
            if prev != version:
                versions[slug] = version
                touched = True
        if touched:
            store[_DRIFT_KEY] = versions
            _save_local(store)
    return lines


def forget_drift(slug: str) -> None:
    """Drop one slug's remembered version — it was deleted, and a version
    to compare against for a definition that no longer exists is a fact
    about nothing (the same reasoning as `integration_probe.forget`)."""
    with _drift_lock:
        store = _local()
        versions = dict(store.get(_DRIFT_KEY) or {})
        if versions.pop(slug, None) is not None:
            store[_DRIFT_KEY] = versions
            _save_local(store)


# ── reconcile ─────────────────────────────────────────────────────────────

def reconcile(*, writer, actor: str = "vori",
             runner: Runner | None = None) -> dict[str, Any]:
    """Bring Claude Code's user-scope `mcpServers` and the vault's `mcp`
    definitions into step, both directions, user scope only (§7.3, IN-2,
    IN-5, IN-15). Returns `{added, changed, removed, adopted, blocked,
    errors, said}` — `said` is the one sentence (or none) this call has to
    say out loud, built once here rather than left for a caller to compose
    from the parts, so "vori says once what changed" is true regardless of
    who calls this.

    An error reconciling one server — the CLI failing, a spawn refusing —
    is caught, named in `errors` and folded into `said`; it never stops the
    rest of the pass or raises out of this call (the `come_home` lesson:
    never silently swallowed, and never fatal to its neighbours either).
    """
    r = _R(runner)
    claude_user = read_user_scope(r)
    rows = [row for row in integrations.list_integrations()
           if row.get("integration_kind") == integrations.MCP]

    added: list[str] = []
    changed: list[str] = []
    removed: list[str] = []
    adopted: list[str] = []
    blocked: list[dict[str, str]] = []
    errors: list[str] = []
    lines: list[str] = []
    known_names: set[str] = set()

    for row in rows:
        name = claude_name(row)
        if not name:
            continue
        known_names.add(name)

        reason = _blocked_reason(row)
        if reason:
            blocked.append({"slug": str(row.get("slug")), "name": name, "reason": reason})
            continue

        existing = claude_user.get(name)
        enabled = bool(row.get("enabled", True))

        if not enabled:
            if existing is not None:
                try:
                    r.remove(name)
                except Exception as e:                        # noqa: BLE001
                    errors.append(f"{name}: {e}")
                    continue
                removed.append(name)
                lines.append(f"took {name!r} out of Claude Code — it's turned off")
            continue

        wanted = spec_from_row(row)
        if existing is None:
            try:
                r.add(name, wanted)
            except Exception as e:                             # noqa: BLE001
                errors.append(f"{name}: {e}")
                continue
            added.append(name)
            lines.append(f"added {name!r} to Claude Code")
        elif not _same_spec(existing, wanted):
            try:
                r.remove(name)
                r.add(name, wanted)
            except Exception as e:                             # noqa: BLE001
                errors.append(f"{name}: {e}")
                continue
            changed.append(name)
            lines.append(f"{name!r} didn't match the definition, so it was replaced")

    for name, spec in claude_user.items():
        if name in known_names:
            continue
        try:
            row = _adopt(name, spec, writer=writer, actor=actor)
        except HandlerError as e:
            errors.append(f"{name}: {e.message}")
            continue
        adopted.append(row["slug"])
        lines.append(f"found {name!r} already set up in Claude Code and added it to the vault")

    lines.extend(_version_drift_lines(rows))
    if errors:
        lines.extend(errors)

    return {"added": added, "changed": changed, "removed": removed,
           "adopted": adopted, "blocked": blocked, "errors": errors,
           "said": " ".join(lines)}


# ── the vault-commit seam ─────────────────────────────────────────────────

class ClaudeMCP:
    """The `VaultWriter(post_commit=[...])` seam for the second of
    `reconcile()`'s two occasions — the first, session start, is a plain
    call the session bootstrap makes before the first worker spawns.
    Mirrors `claude_skills.ClaudeSkills`: constructed once, handed to the
    writer, never called from anywhere a page load or a poll could reach."""

    def __init__(self, *, actor: str = "vori", runner: Runner | None = None):
        self.actor = actor
        self._runner = runner
        self.problems: list[str] = []
        self.last_result: dict[str, Any] | None = None
        # One reconcile at a time: the deferred post-commit pass must not
        # race the boot pass over the same un-adopted servers.
        self._lock = threading.Lock()

    def reconcile(self, *, writer) -> dict[str, Any]:
        with self._lock:
            result = reconcile(writer=writer, actor=self.actor,
                               runner=self._runner)
            self.last_result = result
            return result

    def _reconcile_logged(self, writer) -> None:
        try:
            self.reconcile(writer=writer)
        except Exception as e:
            log.warning("claude_mcp deferred reconcile failed: %s", e)
            self.problems.append(str(e))

    def on_vault_write(self, paths: Iterable[str], commit: str,
                       *, writer) -> dict[str, Any] | None:
        touched = any(str(p).replace(os.sep, "/").startswith("extensions/integrations/")
                     for p in paths)
        if not touched:
            return None
        on_loop = getattr(writer, "on_loop_thread", None)
        if callable(on_loop) and on_loop():
            # We are ON the writer's loop thread: reconcile's adoption path
            # calls write_sync, which would wait on this same thread. Run
            # the pass on its own thread; it serialises through the writer.
            threading.Thread(target=self._reconcile_logged, args=(writer,),
                             name="claude-mcp-reconcile", daemon=True).start()
            return None
        try:
            return self.reconcile(writer=writer)
        except Exception as e:                                 # never break the write
            self.problems.append(str(e))
            return None

    def hook(self, *, writer):
        """The callable to hand `VaultWriter(post_commit=[...])`. `writer`
        is captured here rather than threaded through the hook's own
        signature (`(paths, commit)`, fixed by `writer.py`) because
        `reconcile`'s adoption path needs one to write with, and it is the
        same writer this hook is registered on."""
        def _hook(paths: Iterable[str], commit: str = "") -> None:
            self.on_vault_write(paths, commit, writer=writer)
        return _hook
