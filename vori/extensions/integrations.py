"""The Integrations area module (Extensions design §3.3, implementation
task 25 `integrationdef`).

An integration is `extensions/integrations/<slug>.yaml`: the envelope
(task 1) plus this area's fields, all top-level keys — a `.yaml` item has
no body, so `notes` is a field and not a markdown tail.

It is deliberately **bounded: probe + repair + status, and nothing else**
(IN-6, IN-7). This module owns the definition and its validation. Running a
probe or a repair is task 26; keeping Claude Code in sync is task 27; the
screens are task 28. Nothing here spawns a process or reads
`~/.vori/local.json`.

| field | what it is |
|---|---|
| `integration_kind` | `mcp` or `command` — the two, and only the two |
| `mcp` | `{transport, command, args, url, headers, env, scope, server_name}`, `mcp` kind only |
| `probe` | `{run, timeout_s, expect_exit, ok_when}`, `command` kind only |
| `repair` | `{run, timeout_s, interactive, unattended}`, `command` kind only |
| `secrets` | credential **declarations**: `{key, env_var, required, hint}` |
| `notes` | the procedure for getting access — prose, never a credential |

**Why `integration_kind` and not `kind`.** `design-integrations.md` §3's
worked example writes `kind: mcp` at the top level, but that predates the
envelope: `kind` is the envelope's own field and it is the area name
(`integration`), checked against the directory the file lives in
(design-FINAL §2.1). The two cannot share a key, and the discriminator is
the one that has to move, so the enum keeps its values — `mcp` and
`command`, decision §9.1.8, where "connection" stays prose and is never an
enum value — under a name that cannot collide.

**For `mcp` the probe and repair are implicit and not user-editable**
(design §3.3, §3.3.3): the probe is an `initialize` handshake, the repair
is a restart, and neither is a field. A definition that hands one over is
refused at validation rather than quietly ignored — a `probe:` block
someone wrote and vori silently dropped is a lie about what will run.
Symmetrically, a `command` definition carrying an `mcp:` block is refused.

**`repair.interactive: true` forces `repair.unattended` to false**, at
write time, so the stored file says what will happen. A repair that needs a
human cannot also be something a trigger runs while nobody is watching.

## Credentials

A **declaration** lives here; a **value** never does. There is no field in
this module that holds one, and `_normalise_secrets` refuses an unknown key
on a declaration by name so that `value:` cannot arrive by accident or by
optimism. Values live in the macOS keychain through
`vori/storage/secrets.py` — the one wrapper, at `ginu/<slug>/<key>` — and
`ref` is derived on read, never stored.
**IN-12: a credential value is never accepted by voice.** `set_secret`
takes an `origin` (`vori/origin.py`) and refuses anything that is not the
screen with exactly `SAY_IT_ON_THE_SCREEN`, then pushes the integration onto
the scratchpad with that field focused so the refusal lands somewhere the user can
act on. Fail-closed: an origin that was never stamped reads as voice. This is
the one designed exception to voice parity (PR-1) — clearing a secret and
reading which ones are set are still ordinary voice actions, because neither
of them carries a value.
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .. import origin as origin_mod
from ..state.registry import HandlerError
from ..storage import paths as storage_paths
from ..storage import secrets as secrets_store
from ..storage.schema import utcnow
from . import envelope
from . import index as ext_index
from . import last_used
from . import REQUIRED_ROW_KEYS, register_area

KIND = "integration"

#: The two, and only the two (design §9.1.8).
INTEGRATION_KINDS: tuple[str, ...] = ("mcp", "command")
MCP = "mcp"
COMMAND = "command"

#: The exact words IN-12 refuses with. Pinned as a constant because it is
#: quoted in the design and said out loud — the reply carries the field to
#: focus as structure, so the sentence itself stays the sentence.
SAY_IT_ON_THE_SCREEN = "say it on the screen"

TRANSPORTS: tuple[str, ...] = ("stdio", "http", "sse")
#: Only `user` today (design §3.3.2: vori never writes into the user's repo).
MCP_SCOPES: tuple[str, ...] = ("user",)

SECRET_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

#: Exactly what a credential declaration may say. `ref` is derived and
#: `value` is the thing this whole area exists to keep out of a file, so
#: both are refused by name rather than tolerated and dropped.
SECRET_FIELDS: tuple[str, ...] = ("key", "env_var", "required", "hint")

PROBE_TIMEOUT_RANGE = (1, 120)
REPAIR_TIMEOUT_RANGE = (1, 900)
DEFAULT_PROBE_TIMEOUT_S = 20
DEFAULT_REPAIR_TIMEOUT_S = 300

#: What an area-only field defaults to when a fixture or a partial patch
#: omits it — used to fill out a row for `list()`/`get()`, never to decide
#: what a create/update actually persists. `integration_kind` has no
#: default: a file that does not say which of the two it is is a broken
#: file, and `""` is how the row says so.
_AREA_DEFAULTS: dict[str, Any] = {
    "integration_kind": "", "mcp": {}, "probe": {}, "repair": {},
    "secrets": [], "notes": "",
}


# ── the scratchpad seam ──────────────────────────────────────────────────

_scratchpad: Callable[[dict[str, Any]], None] | None = None


def register_scratchpad(push: Callable[[dict[str, Any]], None] | None) -> None:
    """Whoever owns the scratchpad hands over one callable, the same shape
    `register_area` takes. Unset means the refusal still refuses — it just
    has nowhere to draw itself, which is a session with no screen attached
    and not an error."""
    global _scratchpad
    _scratchpad = push


def _push_scratchpad(payload: dict[str, Any]) -> None:
    if _scratchpad is None:
        return
    try:
        _scratchpad(payload)
    except Exception:
        pass  # a screen that cannot draw never turns a refusal into a crash


# ── the change seam (task 26) ────────────────────────────────────────────

_observer: Callable[[str, str, dict[str, Any] | None, dict[str, Any] | None],
                    None] | None = None


def register_observer(fn: Callable[[str, str, dict[str, Any] | None,
                                    dict[str, Any] | None], None] | None) -> None:
    """One callable, told `(event, slug, before, after)` after a create, an
    update or a delete lands. `event` is `"create"`, `"update"` or
    `"delete"`; `before`/`after` are full rows, `None` on the side that does
    not exist.

    This exists so that two of the five occasions a probe may run — on
    create, and on an edit that changes reachability (design §3.3.1) — can
    be wired where the change actually happens, without this module
    learning how to spawn a process. `vori/extensions/integration_probe.py`
    registers here; nothing else does.
    """
    global _observer
    _observer = fn


def _notify(event: str, slug: str, before: dict[str, Any] | None,
            after: dict[str, Any] | None) -> None:
    if _observer is None:
        return
    try:
        _observer(event, slug, before, after)
    except Exception:
        pass  # an observer that fails never un-writes a write that landed


# ── where the bytes live ─────────────────────────────────────────────────

def _dir() -> Path:
    return storage_paths.vault() / "extensions" / "integrations"


def _rel_path(slug: str) -> str:
    return f"extensions/integrations/{slug}.yaml"


def _abs_path(slug: str) -> Path:
    return storage_paths.vault() / _rel_path(slug)


def _files() -> list[Path]:
    d = _dir()
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.yaml") if p.is_file())


def _mtime(path: Path) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _read_raw(slug: str) -> dict[str, Any] | None:
    """The envelope for one integration's file, or `None` — missing, or
    unreadable (a broken or newer-format file), both read the same to a
    caller deciding whether the integration exists."""
    p = _abs_path(slug)
    if not p.is_file():
        return None
    try:
        env, _body = envelope.read(p)
    except (envelope.EnvelopeRefused, OSError):
        return None
    return env


# ── credential refs ──────────────────────────────────────────────────────

def secret_ref(slug: str, key: str) -> str:
    """`ginu/<slug>/<key>` — the keyring account under service `ginu`, the
    exact format `vori/storage/secrets.py` already enforces. Derived here
    and never stored, so a rename or a hand-edit cannot desynchronise it
    from the file it belongs to."""
    return f"ginu/{slug}/{key}"


def _with_refs(slug: str, secrets: Any) -> list[dict[str, Any]]:
    """Declarations as every reader sees them: the four stored fields plus
    the derived `ref`. Never a value — there is nowhere for one to be."""
    out: list[dict[str, Any]] = []
    if not isinstance(secrets, list):
        return out
    for entry in secrets:
        if not isinstance(entry, Mapping):
            continue
        key = str(entry.get("key") or "")
        out.append({
            "key": key,
            "env_var": str(entry.get("env_var") or ""),
            "required": bool(entry.get("required", True)),
            "hint": str(entry.get("hint") or ""),
            "ref": secret_ref(slug, key) if key else "",
        })
    return out


# ── reading ──────────────────────────────────────────────────────────────

def _row(env: dict[str, Any], path: Path) -> dict[str, Any]:
    """One integration as every screen and the shared index read it: the
    full envelope and the derived facts (§2.2, §2.9). A `.yaml` item has no
    body, so `modified` compares the envelope against an empty body.

    The last probe's verdict is **not** here. It is machine-local, lives in
    `~/.vori/local.json`, and belongs to task 26 — a status on a vault row
    would be a claim this module has not checked.
    """
    row = dict(env)
    row["kind"] = KIND
    row.setdefault("enabled", True)
    row.setdefault("system", False)
    row.setdefault("products", [])
    row.setdefault("source", None)
    row.setdefault("auto_update", "inherit")
    row["modified"] = envelope.is_modified(env, "")
    row["update_available"] = False  # no update machinery yet (task 44+)
    row["updated_at"] = _mtime(path)
    row["last_used_at"] = last_used.get(KIND, str(row.get("slug") or ""))
    for field, default in _AREA_DEFAULTS.items():
        if field not in row:
            row[field] = (list(default) if isinstance(default, list)
                          else dict(default) if isinstance(default, dict)
                          else default)
    row["secrets"] = _with_refs(str(row.get("slug") or ""), row.get("secrets"))
    return row


def list_integrations() -> list[dict[str, Any]]:
    """Every integration on disk, in slug order. A file that fails to read
    (a hand-broken or newer-format item) is skipped rather than taking the
    whole list down — `ext.read` on that one slug still surfaces why."""
    out: list[dict[str, Any]] = []
    for p in _files():
        try:
            env, _body = envelope.read(p)
        except (envelope.EnvelopeRefused, OSError):
            continue
        out.append(_row(env, p))
    return out


def get_integration(slug: str) -> dict[str, Any] | None:
    env = _read_raw(slug)
    if env is None:
        return None
    return _row(env, _abs_path(slug))


# ── validation ───────────────────────────────────────────────────────────

def _is_map(v: Any) -> bool:
    return isinstance(v, Mapping)


def _blank(v: Any) -> bool:
    return not isinstance(v, str) or not v.strip()


def _int_in(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _normalise_secrets(secrets: Any) -> tuple[list[str], list[dict[str, Any]]]:
    """Declarations as they will be stored: exactly `SECRET_FIELDS`, in
    that order, nothing else. Returns `(problems, normalised)`.

    An unknown key is refused **by name**, and `value` gets its own
    sentence, because a hopeful `value: sk-…` in a hand-written YAML is the
    one mistake this area cannot let through: the write would land in git.
    """
    problems: list[str] = []
    out: list[dict[str, Any]] = []
    if not isinstance(secrets, list):
        return ["secrets: must be a list of {key, env_var, required, hint}"], []

    seen: set[str] = set()
    for i, entry in enumerate(secrets):
        where = f"secrets[{i}]"
        if not _is_map(entry):
            problems.append(f"{where}: must be a map of key, env_var, required, hint")
            continue

        extra = [k for k in entry if k not in SECRET_FIELDS]
        if "value" in extra or "secret" in extra:
            problems.append(
                f"{where}.value: a credential declaration never holds the "
                f"credential — the value goes in the keychain, and this file "
                f"goes in git")
        for k in extra:
            if k in ("value", "secret"):
                continue
            if k == "ref":
                problems.append(
                    f"{where}.ref: derived from the slug and the key, never "
                    f"written by hand")
            else:
                problems.append(
                    f"{where}.{k}: not a field of a credential declaration; "
                    f"the four are {', '.join(SECRET_FIELDS)}")

        key = entry.get("key")
        if _blank(key):
            problems.append(f"{where}.key: required")
        elif not SECRET_KEY_RE.match(str(key)):
            problems.append(
                f"{where}.key: {key!r} must be letters, digits, underscore, "
                f"dot or hyphen — it becomes half of the keychain ref")
        else:
            key = str(key)
            if key in seen:
                problems.append(f"{where}.key: {key!r} is declared twice")
            seen.add(key)

        env_var = entry.get("env_var", "")
        if not isinstance(env_var, str):
            problems.append(f"{where}.env_var: must be text")
            env_var = ""
        elif env_var and not ENV_VAR_RE.match(env_var):
            problems.append(
                f"{where}.env_var: {env_var!r} must be an upper-case "
                f"environment variable name")

        required = entry.get("required", True)
        if not isinstance(required, bool):
            problems.append(f"{where}.required: must be true or false")
            required = True

        hint = entry.get("hint", "")
        if not isinstance(hint, str):
            problems.append(f"{where}.hint: must be text")
            hint = ""
        elif "\n" in hint.strip():
            problems.append(f"{where}.hint: one line — it sits beside the field")

        out.append({
            "key": str(key) if isinstance(key, str) else "",
            "env_var": env_var,
            "required": required,
            "hint": hint,
        })
    return problems, out


def _validate_mcp(env: dict[str, Any], declared_keys: set[str]) -> list[str]:
    problems: list[str] = []

    for field in ("probe", "repair"):
        if env.get(field):
            problems.append(
                f"{field}: an mcp integration's probe is an initialize "
                f"handshake and its repair is a restart — both are built in "
                f"and neither is a field, so a hand-written {field} would "
                f"never run")

    block = env.get("mcp", {})
    if not _is_map(block):
        problems.append("mcp: must be a map of transport, command, args, url, "
                        "headers, env, scope, server_name")
        return problems

    transport = block.get("transport", "stdio")
    if transport not in TRANSPORTS:
        problems.append(
            f"mcp.transport: {transport!r} must be one of {', '.join(TRANSPORTS)}")
        transport = ""

    command = block.get("command", "")
    url = block.get("url", "")
    if not isinstance(command, str):
        problems.append("mcp.command: must be text")
        command = ""
    if not isinstance(url, str):
        problems.append("mcp.url: must be text")
        url = ""

    if transport == "stdio":
        if not command.strip():
            problems.append("mcp.command: required for a stdio server")
        if url.strip():
            problems.append("mcp.url: a stdio server is spawned, not fetched")
    elif transport in ("http", "sse"):
        if not url.strip():
            problems.append(f"mcp.url: required for a {transport} server")
        elif not url.startswith(("http://", "https://")):
            problems.append(f"mcp.url: {url!r} must be an absolute http(s) URL")
        if command.strip():
            problems.append(
                f"mcp.command: a {transport} server is fetched, not spawned")

    args = block.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        problems.append("mcp.args: must be a list of argv strings")

    problems.extend(_validate_refs(
        block.get("headers", []), "mcp.headers", declared_keys, allow_value=False))
    problems.extend(_validate_refs(
        block.get("env", []), "mcp.env", declared_keys, allow_value=True))

    scope = block.get("scope", "user")
    if scope not in MCP_SCOPES:
        problems.append(
            f"mcp.scope: {scope!r} — Ginu writes only to Claude Code's "
            f"{MCP_SCOPES[0]} scope, never into a repo")

    server_name = block.get("server_name", "")
    if not isinstance(server_name, str):
        problems.append("mcp.server_name: must be text")
    elif server_name and not envelope.SLUG_RE.match(server_name):
        problems.append(
            f"mcp.server_name: {server_name!r} must be lowercase letters, "
            f"digits and hyphens — Claude Code knows the server by it")

    return problems


def _validate_refs(entries: Any, where: str, declared_keys: set[str],
                   *, allow_value: bool) -> list[str]:
    """`mcp.headers` and `mcp.env`: `{name, secret}` naming a declaration,
    or — for `env` only — `{name, value}` carrying a literal that is not a
    credential. A header has no value form at all, because a header's whole
    reason to exist here is to carry an authorization token."""
    problems: list[str] = []
    if not isinstance(entries, list):
        return [f"{where}: must be a list of "
                f"{{name, secret}}" + (" or {name, value}" if allow_value else "")]
    for i, entry in enumerate(entries):
        at = f"{where}[{i}]"
        if not _is_map(entry):
            problems.append(f"{at}: must be a map")
            continue
        name = entry.get("name")
        if _blank(name):
            problems.append(f"{at}.name: required")
        has_secret = bool(entry.get("secret"))
        has_value = "value" in entry
        if has_value and not allow_value:
            problems.append(
                f"{at}.value: a header carries no literal — name a declared "
                f"secret and the value comes from the keychain at spawn")
        if not has_secret and not (has_value and allow_value):
            problems.append(
                f"{at}.secret: must name one of this integration's declared "
                f"secrets" + (" (or give a non-secret value)" if allow_value else ""))
        if has_secret and has_value:
            problems.append(f"{at}: name a secret or give a value, never both")
        if has_secret:
            ref = str(entry.get("secret"))
            if ref not in declared_keys:
                problems.append(
                    f"{at}.secret: {ref!r} is not declared in secrets — "
                    f"declared here: {', '.join(sorted(declared_keys)) or 'none'}")
        if has_value and allow_value:
            value = entry.get("value")
            if not isinstance(value, str):
                problems.append(f"{at}.value: must be text")
            else:
                try:
                    secrets_store.lint_content(at, value)
                except secrets_store.SecretRefused as e:
                    problems.append(str(e))
    return problems


def _validate_command(env: dict[str, Any]) -> list[str]:
    problems: list[str] = []

    if env.get("mcp"):
        problems.append(
            "mcp: a command integration is reached by running its probe, "
            "not by an MCP server — the mcp block belongs to the other kind")

    probe = env.get("probe", {})
    if not _is_map(probe):
        problems.append("probe: must be a map of run, timeout_s, expect_exit, ok_when")
    else:
        if _blank(probe.get("run")):
            problems.append("probe.run: required — a command integration is "
                            "the command that answers 'am I still signed in?'")
        timeout = probe.get("timeout_s", DEFAULT_PROBE_TIMEOUT_S)
        if not _int_in(timeout, *PROBE_TIMEOUT_RANGE):
            problems.append(
                f"probe.timeout_s: must be a whole number of seconds between "
                f"{PROBE_TIMEOUT_RANGE[0]} and {PROBE_TIMEOUT_RANGE[1]}")
        expect_exit = probe.get("expect_exit", 0)
        if isinstance(expect_exit, bool) or not isinstance(expect_exit, int):
            problems.append("probe.expect_exit: must be an exit code")
        if not isinstance(probe.get("ok_when", ""), str):
            problems.append("probe.ok_when: must be text found in stdout")

    repair = env.get("repair", {})
    if not _is_map(repair):
        problems.append("repair: must be a map of run, timeout_s, interactive, unattended")
    else:
        if not isinstance(repair.get("run", ""), str):
            problems.append("repair.run: must be text — blank means there is no repair")
        timeout = repair.get("timeout_s", DEFAULT_REPAIR_TIMEOUT_S)
        if not _int_in(timeout, *REPAIR_TIMEOUT_RANGE):
            problems.append(
                f"repair.timeout_s: must be a whole number of seconds between "
                f"{REPAIR_TIMEOUT_RANGE[0]} and {REPAIR_TIMEOUT_RANGE[1]}")
        for flag in ("interactive", "unattended"):
            if flag in repair and not isinstance(repair[flag], bool):
                problems.append(f"repair.{flag}: must be true or false")

    return problems


def _force_unattended(env: dict[str, Any]) -> None:
    """`interactive: true` forces `unattended` to false (design §3.3.3), in
    the file rather than at read time: a repair that needs a human at a
    browser tab cannot also be something a trigger fires at 3am, and the
    stored definition should say so out loud."""
    repair = env.get("repair")
    if _is_map(repair) and repair.get("interactive") is True:
        env["repair"] = {**repair, "unattended": False}


def _validate_area_fields(env: dict[str, Any]) -> list[str]:
    problems: list[str] = []

    integration_kind = env.get("integration_kind", "")
    if integration_kind not in INTEGRATION_KINDS:
        problems.append(
            f"integration_kind: {integration_kind!r} must be one of "
            f"{', '.join(INTEGRATION_KINDS)}")

    secret_problems, normalised = _normalise_secrets(env.get("secrets", []))
    problems.extend(secret_problems)
    declared_keys = {s["key"] for s in normalised if s["key"]}

    if integration_kind == MCP:
        problems.extend(_validate_mcp(env, declared_keys))
    elif integration_kind == COMMAND:
        problems.extend(_validate_command(env))

    notes = env.get("notes", "")
    if not isinstance(notes, str):
        problems.append("notes: must be text")

    return problems


def _stamped(env: dict[str, Any], *, created: str | None) -> dict[str, Any]:
    out = dict(env)
    out["schema_version"] = envelope.EXT_SCHEMA
    now = utcnow()
    out["created"] = created or now
    out["updated"] = now
    return out


def _persisted(env: dict[str, Any]) -> dict[str, Any]:
    """The envelope as it goes to disk: secrets normalised to the four
    declared fields (so `ref` is never stored and nothing else can ride
    along), and the blocks the other kind does not use dropped rather than
    written empty."""
    out = dict(env)
    _, normalised = _normalise_secrets(out.get("secrets", []))
    out["secrets"] = normalised
    if out.get("integration_kind") == MCP:
        out.pop("probe", None)
        out.pop("repair", None)
    elif out.get("integration_kind") == COMMAND:
        out.pop("mcp", None)
    return out


# ── CRUD ─────────────────────────────────────────────────────────────────

def create_integration(fields: dict[str, Any], *, writer, actor: str) -> dict[str, Any]:
    """`fields`: `name` (required), `integration_kind` (required),
    `use_when`, `slug` (optional — derived from `name` when absent), `mcp`
    or `probe`/`repair` depending on the kind, `secrets`, `notes`,
    `enabled`, `system`, `products`. Returns the created row."""
    name = str(fields.get("name") or "").strip()
    if not name:
        raise HandlerError("invalid", "name: required")

    slug = fields.get("slug") or ""
    existing_slugs = {str(r.get("slug")) for r in list_integrations()}
    if slug:
        if not envelope.SLUG_RE.match(slug):
            raise HandlerError(
                "invalid",
                f"slug: {slug!r} must be lowercase letters, digits and "
                f"hyphens, at most {envelope.SLUG_MAX} characters")
        if slug in existing_slugs:
            raise HandlerError(
                "conflict", f"an integration slugged {slug!r} already exists")
    else:
        slug = envelope.new_slug(name, existing_slugs)

    env: dict[str, Any] = {
        "kind": KIND,
        "slug": slug,
        "name": name,
        "use_when": str(fields.get("use_when") or ""),
        "enabled": bool(fields.get("enabled", True)),
        "system": bool(fields.get("system", False)),
        "products": list(fields.get("products") or []),
        "integration_kind": fields.get("integration_kind", ""),
        "secrets": fields.get("secrets") if fields.get("secrets") is not None else [],
        "notes": fields.get("notes") if fields.get("notes") is not None else "",
    }
    for field in ("mcp", "probe", "repair"):
        if fields.get(field) is not None:
            env[field] = fields[field]

    _force_unattended(env)
    area_problems = _validate_area_fields(env)
    stamped = _stamped(_persisted(env), created=None)
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="integration: create",
                      summary=f"integration: create {slug}")
    row = get_integration(slug)
    assert row is not None
    _notify("create", slug, None, row)
    return row


def update_integration(slug: str, patch: dict[str, Any], *, writer,
                       actor: str) -> dict[str, Any]:
    """Merges `patch` over the stored envelope. `slug` in the patch is
    always refused — it is the item's identity, encoded in the path.
    `integration_kind` too: an mcp server and a shell command share nothing
    but a name, so switching kind in place would leave a definition half
    describing each. Delete it and make the other one."""
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no integration:{slug}")
    before = get_integration(slug)

    if "slug" in patch and str(patch["slug"]) != slug:
        raise HandlerError(
            "invalid", "slug: cannot be changed once created — it is the "
            "item's identity")

    if ("integration_kind" in patch
            and patch["integration_kind"] != env.get("integration_kind")):
        raise HandlerError(
            "invalid",
            f"integration_kind: cannot be changed from "
            f"{env.get('integration_kind')!r} to {patch['integration_kind']!r} "
            f"— an mcp server and a command share nothing but a name; make "
            f"the other one and delete this")

    if ("mcp" in patch
            and env.get("integration_kind") == "mcp"
            and "server_name" in patch["mcp"]
            and patch["mcp"]["server_name"] != env.get("mcp", {}).get("server_name", "")):
        raise HandlerError(
            "invalid",
            f"mcp.server_name: cannot be changed once created — it is the "
            f"server's identity; make the other one and delete this")

    new_env = dict(env)
    for key, value in patch.items():
        if key in ("slug", "kind", "schema_version", "created", "updated"):
            continue
        new_env[key] = value

    if "name" in patch:
        new_name = str(new_env.get("name") or "").strip()
        if not new_name:
            raise HandlerError("invalid", "name: required")

    _force_unattended(new_env)
    area_problems = _validate_area_fields(new_env)
    stamped = _stamped(_persisted(new_env), created=env.get("created"))
    problems = envelope.validate_common(stamped) + area_problems
    if problems:
        raise HandlerError("invalid", "; ".join(problems))

    text = envelope.render(stamped, "", "yaml")
    writer.write_sync([(_rel_path(slug), text)], actor=actor,
                      reason="integration: update",
                      summary=f"integration: update {slug}")
    row = get_integration(slug)
    assert row is not None
    _notify("update", slug, before, row)
    return row


def delete_integration(slug: str, *, writer, actor: str) -> None:
    """Deletes the definition. The keychain entries its declarations point
    at are **not** removed here: taking a live credential off the machine
    because a definition was tidied away is the kind of thing that cannot
    be undone by re-creating the file. `secret clear` is the verb for that
    and it is deliberately separate."""
    env = _read_raw(slug)
    if env is None:
        raise HandlerError("not_found", f"no integration:{slug}")
    if env.get("system") is True:
        raise HandlerError(
            "invalid",
            f"integration:{slug} is one of Ginu's own and cannot be deleted")
    before = get_integration(slug)
    writer.write_sync([(_rel_path(slug), None)], actor=actor,
                      reason="integration: delete",
                      summary=f"integration: delete {slug}")
    last_used.clear(KIND, slug)
    _notify("delete", slug, before, None)


# ── credentials (IN-12) ──────────────────────────────────────────────────

def _declared(slug: str, key: str) -> dict[str, Any]:
    row = get_integration(slug)
    if row is None:
        raise HandlerError("not_found", f"no integration:{slug}")
    for entry in row.get("secrets", []):
        if entry.get("key") == key:
            return entry
    declared = ", ".join(str(e.get("key")) for e in row.get("secrets", []))
    raise HandlerError(
        "not_found",
        f"integration:{slug} declares no credential {key!r}"
        + (f"; it declares {declared}" if declared else " — it declares none"))


def set_secret(slug: str, key: str, value: str, *, origin: str) -> dict[str, Any]:
    """Put a credential value in the keychain. **Screen only (IN-12).**

    `origin` is `vori/origin.py`'s marker, stamped by the door the call came
    through. Anything that is not the screen — including a call that never
    said — is refused with `SAY_IT_ON_THE_SCREEN` and the integration is
    pushed onto the scratchpad with this field focused, so the answer to
    "set my token" is a place to type it rather than a dead end.

    The value goes straight to `vori/storage/secrets.py`. It is never
    returned, never logged, and never touches a vault file.
    """
    entry = _declared(slug, key)

    if origin != origin_mod.SCREEN:
        row = get_integration(slug) or {}
        _push_scratchpad({
            "type": "integration",
            "integration": slug,
            "title": str(row.get("name") or slug),
            "focus": key,
            "hint": entry.get("hint", ""),
            "reason": SAY_IT_ON_THE_SCREEN,
        })
        raise HandlerError("invalid", SAY_IT_ON_THE_SCREEN)

    if not isinstance(value, str) or not value:
        raise HandlerError("invalid", f"{key}: no value given")

    ref = secret_ref(slug, key)
    try:
        secrets_store.set(ref, value)
    except secrets_store.KeychainUnavailable as e:
        raise HandlerError(
            "unavailable",
            f"the keychain is not available, so {key!r} was not stored ({e})")
    return {"slug": slug, "key": key, "ref": ref, "set": True}


def clear_secret(slug: str, key: str, *, origin: str = origin_mod.VOICE) -> dict[str, Any]:
    """Remove a credential value from the keychain. Voice is fine: IN-12 is
    about a value being *accepted*, and clearing carries none. `origin` is
    taken so the two credential verbs read the same at the call site."""
    _declared(slug, key)
    ref = secret_ref(slug, key)
    try:
        secrets_store.delete(ref)
    except secrets_store.KeychainUnavailable as e:
        raise HandlerError(
            "unavailable",
            f"the keychain is not available, so {key!r} was not cleared ({e})")
    return {"slug": slug, "key": key, "ref": ref, "set": False}


def secret_status(slug: str) -> dict[str, Any]:
    """Which of this integration's declared credentials have a value, and
    which do not. Booleans and hints — never a value, and never a prefix of
    one. A keychain vori cannot open reads as `unavailable` and every
    credential as not-set, which is the `needs_credentials` answer §3.3.1
    wants rather than an accusation."""
    row = get_integration(slug)
    if row is None:
        raise HandlerError("not_found", f"no integration:{slug}")

    available = True
    out: list[dict[str, Any]] = []
    for entry in row.get("secrets", []):
        is_set = False
        if available:
            try:
                is_set = bool(secrets_store.get(entry["ref"]))
            except secrets_store.KeychainUnavailable:
                available = False
            except ValueError:
                is_set = False
        out.append({
            "key": entry["key"], "env_var": entry["env_var"],
            "required": entry["required"], "hint": entry["hint"],
            "ref": entry["ref"], "set": is_set,
        })
    if not available:
        for entry in out:
            entry["set"] = False
    missing = [e["key"] for e in out if e["required"] and not e["set"]]
    return {"slug": slug, "keychain_available": available,
            "secrets": out, "missing": missing}


# ── registration: task 5's index, task 4's façade ───────────────────────

def rows() -> list[dict[str, Any]]:
    """`ext_index.register_kind`'s callback. `index.py` renders an
    integration as `name: use_when` under `[you can reach these]` and reads
    nothing else off the row, so everything is carried through untouched —
    declarations included, because they are declarations."""
    return list_integrations()


def _facade_row(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row.get(k) for k in REQUIRED_ROW_KEYS}
    out["integration_kind"] = row.get("integration_kind", "")
    out["secrets"] = row.get("secrets", [])
    return out


def view() -> dict[str, Any]:
    """The façade's `view()` contribution (task 4): `extensions.integrations`
    and this area's slice of `extensions.counts`."""
    facade_rows = [_facade_row(r) for r in list_integrations()]
    return {"extensions": {"integrations": facade_rows,
                           "counts": {"integration": len(facade_rows)}}}


def register() -> None:
    """Wire this area into the shared index and the façade. Not called at
    import — a module importing `integrations` for its CRUD functions (a
    test, say) must not have a side effect on either shared registry.

    The action names come from `verbs.INTEGRATION_SUBS` rather than a
    second literal, the same way `agents.py` reads `verbs.AGENT_SUBS` — a
    grammar line and a dispatch that disagree is a door the model is told
    about and then refused at.

    The credential verb is declared separately through `register_verb`,
    because it is not CRUD and must not read as though it were — and its
    line says up front that setting a value is a screen action, so the
    model reads the rule before it tries rather than after it is refused.
    `probe|reconnect|repair` is declared the same way and **not here**:
    `integration_probe.register()` owns that line, because that module is
    what runs them. `register_verb` is last-write-wins on its key, so a
    second `"integration probe"` line written here would quietly replace
    the one naming IN-16's refusal, depending on registration order.
    """
    from .verbs import INTEGRATION_SUBS

    ext_index.register_kind(KIND, rows, actions=INTEGRATION_SUBS)
    ext_index.register_verb(
        "integration secret",
        "ext integration secret status|set|clear <slug> [<key>] — "
        f"setting a value is a screen action: {SAY_IT_ON_THE_SCREEN}")
    register_area("integrations", view)
