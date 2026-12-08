"""What has to be on the machine, checked before the vault is opened.

ON-7 in one module. Today a missing `git` is found by `bootstrap._check_git`
*inside* the vault boot, where the only thing it can do is refuse — the
failure reaches `session.vault.status` and the Memory screen says the
vault is unavailable, but nothing says what to install or offers to look
again. These rows run **before** the boot and carry the fix with them.

Three rules the shape enforces:

- **A row is a fact, not a task.** `absent_here` is for a prerequisite
  that does not exist on this platform at all (tmux on Windows): the row
  still renders, as "not available here", rather than as something the
  user has failed to install.
- **`blocks_text` is False on every row today.** A text conversation needs
  none of these (ON-8). The field exists so a future row can say True and
  the screen's Continue button already knows what to do about it, rather
  than the day that arrives being the day someone invents the concept.
- **Nothing here is cached across a launch.** Detection re-runs at every
  boot and on every *Re-check* (ON-16), because the whole point is the
  user who installs git while the screen is open.
- **`optional` says whether a missing row may block Continue.** tmux is
  the only one — its absence only turns off the Shell section. git (no
  vault without it — `_vault_blocked_by_prereq`) and the CLI (no way to
  talk to vori at all without a driveable, signed-in one — R finding A)
  both hold Continue back. `installable` is a separate question — whether
  this screen can run an install for the row right now (`installer.py`)
  — and unrelated to whether the row blocks.
- **The CLI row (`id="cli"`, `label="Supported CLI"`) is a card per CLI,
  not a claim about one.** macprereq: it used to name whichever driveable
  CLI the probe happened to check first, so a machine with only Codex
  installed still read "missing" if Claude's name was what the row was
  built to look for. `clis` now carries one card per `cli_discovery.CLIS`
  entry (`_cli_card`) — its own installed/driveable/sign-in state, its own
  `installable` — and the row is `ok` the instant ANY one card is ready.
  "Ready" for a card with a known sign-in command means confirmed
  authenticated — "unknown" reads the same as an explicit "no" (R finding
  A), because we have not found out it works. A CLI with no sign-in
  command of its own (Kiro, Gemini — ON-15) has nothing to confirm, so
  installed and driveable alone makes it ready; its card says `has_login:
  false` rather than letting a screen claim a sign-in nothing checked.
"""
from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass

from ..storage import git
from .. import winproc
from . import pathprobe

#: The git probe's own timeout. On a fresh Mac `git` is a Command Line
#: Tools stub that pops the install dialog and blocks until it is
#: answered (R §1.4) — so a check that waits forever is a first run that
#: never renders. A timeout reads as absent, with the hint, which is the
#: same thing the user needs to do about it anyway.
GIT_PROBE_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class Row:
    id: str                    # "git" | "tmux" | "cli"
    ok: bool
    version: str = ""
    required_for: str = ""     # what stops working without it
    blocks_text: bool = False  # always False today; see the module docstring
    hint: str = ""             # the sentence explaining what's missing, for display
    # empty when ok; otherwise the bare line Copy puts on the clipboard — a
    # PowerShell/shell command that runs as pasted, never `hint`'s prose
    # (a full sentence, pasted into a terminal, is just a syntax error).
    command: str = ""
    absent_here: str = ""      # "" or "not available on Windows in this release"
    label: str = ""
    # Whether a missing/not-ok row may hold the Prerequisites screen's
    # Continue back. tmux is the one truly optional row — its absence only
    # turns off the Shell section. git and the CLI are not: no vault
    # without git, no way to talk to vori at all without a driveable,
    # signed-in CLI (R finding A). Independent of `_vault_blocked_by_prereq`,
    # which only ever reads the git row — that is about the vault
    # specifically, this is about what Continue may let through.
    optional: bool = False
    # Whether this screen can run an automatic install for this row on
    # this machine right now (Windows + winget for git, Windows always
    # for the CLI's own installer) — never true on mac/Linux, which keep
    # the copyable hint alone.
    installable: bool = False
    # The CLI row's third state (R finding A): installed and driveable,
    # but not confirmed signed in — an auth probe answering "unknown" (no
    # probe ever run, or none exists) reads as this too, since we have not
    # found out it works. Always False for git/tmux.
    needs_sign_in: bool = False
    # Which `cli_discovery` id a Sign In button should send to `cli_login`
    # when `needs_sign_in` is true. "" otherwise.
    sign_in_target: str = ""
    # The "cli" row only (macprereq): one card per CLI `cli_discovery`
    # knows about, `cli_discovery.CLIS` order — install/sign-in state a
    # screen can render standalone, per card. See `_cli_card`. Empty tuple
    # for every other row.
    clis: tuple[dict, ...] = ()

    def as_dict(self) -> dict:
        return {"id": self.id, "ok": self.ok, "version": self.version,
                "required_for": self.required_for,
                "blocks_text": self.blocks_text, "hint": self.hint,
                "command": self.command,
                "absent_here": self.absent_here, "label": self.label,
                "optional": self.optional, "installable": self.installable,
                "needs_sign_in": self.needs_sign_in,
                "sign_in_target": self.sign_in_target,
                "clis": list(self.clis)}


def check() -> list[Row]:
    """The three rows, freshly probed, in the order the screen shows them.

    PATH is rebuilt first (`pathprobe.refresh_environ`): a tool installed
    after this process started is otherwise invisible to every probe below
    until vori restarts, which is exactly the moment *Re-check* — manual or
    the screen's own auto-refresh — exists to catch.
    """
    pathprobe.refresh_environ()
    return [_git_row(), _tmux_row(), _cli_row()]


def as_dicts(rows: list[Row] | None = None) -> list[dict]:
    """`check()` in the shape the session slice publishes."""
    return [r.as_dict() for r in (check() if rows is None else rows)]


# ── git ──────────────────────────────────────────────────────────────────

_GIT_REQUIRED_FOR = "memory, projects, extensions and the Work section"


def _git_hint() -> str:
    floor = ".".join(str(n) for n in git.MIN_VERSION)
    if sys.platform == "darwin":
        return (f"Ginu needs git {floor} or newer. Install Apple's command "
                "line tools with `xcode-select --install`, or a current git "
                "with `brew install git`.")
    if sys.platform.startswith("win"):
        return (f"Ginu needs git {floor} or newer. Install Git for Windows "
                "from git-scm.com, or copy the command below.")
    return (f"Ginu needs git {floor} or newer — `apt install git` on "
            "Debian and Ubuntu, `dnf install git` on Fedora.")


#: Windows Server carries no winget at all (the licence rule's own
#: carve-out — git is GPL and vori never bundles it — is exactly why
#: `installer.py` only offers a button where winget exists). This is the
#: one line that has to work with nothing but PowerShell already on the
#: box: it resolves the latest Git for Windows release off GitHub's own
#: API and runs its installer fully silently, with no winget dependency —
#: which is also why it is the copyable command on a winget machine too,
#: rather than a second, different one sitting beside the Install button.
_GIT_WINDOWS_COMMAND = (
    "$a=(Invoke-RestMethod https://api.github.com/repos/git-for-windows/git/releases/latest).assets "
    "| Where-Object name -match '^Git-.*-64-bit\\.exe$' | Select-Object -First 1; "
    "Invoke-WebRequest $a.browser_download_url -OutFile \"$env:TEMP\\git.exe\" -UseBasicParsing; "
    "Start-Process \"$env:TEMP\\git.exe\" -ArgumentList '/VERYSILENT','/NORESTART','/SP-' -Wait"
)


def _git_command() -> str:
    """The bare line Copy puts on the clipboard — never `_git_hint()`'s
    prose, which reads fine but is a syntax error pasted into a shell."""
    if sys.platform == "darwin":
        return "xcode-select --install"
    if sys.platform.startswith("win"):
        return _GIT_WINDOWS_COMMAND
    return "sudo apt install -y git"


def _git_probe() -> tuple[tuple[int, int] | None, str]:
    """`((major, minor), "2.39.5")`, or `(None, "")` for absent, unreadable
    or too slow to answer."""
    try:
        done = subprocess.run(["git", "--version"], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True,
                              timeout=GIT_PROBE_TIMEOUT_S,
                              creationflags=winproc.creationflags())
    except (OSError, subprocess.SubprocessError):
        return None, ""
    out = (done.stdout or done.stderr or "").strip()
    m = re.search(r"(\d+)\.(\d+)(?:\.\S+)?", out)
    if done.returncode != 0 or not m:
        return None, ""
    return (int(m.group(1)), int(m.group(2))), m.group(0)


def _git_row() -> Row:
    found, version = _git_probe()
    ok = found is not None and found >= git.MIN_VERSION
    from . import installer
    return Row(id="git", label="git", ok=ok, version=version,
               required_for=_GIT_REQUIRED_FOR,
               hint="" if ok else _git_hint(),
               command="" if ok else _git_command(),
               installable=(not ok) and installer.available("git"))


# ── tmux ─────────────────────────────────────────────────────────────────

_TMUX_REQUIRED_FOR = "the Shell section and the in-app CLI sign-in"


def _tmux_row() -> Row:
    if sys.platform.startswith("win"):
        # A fact, not a task: there is no tmux to install here, and a row
        # that read "missing — run apt install tmux" on Windows would be
        # asking for something impossible (platform-independence FR-13).
        return Row(id="tmux", label="tmux", ok=False,
                   required_for=_TMUX_REQUIRED_FOR, optional=True,
                   absent_here="not available on Windows in this release")
    from ..shell import tmux
    pre = tmux.preflight(force=True)
    return Row(id="tmux", label="tmux", ok=pre.ok, version=pre.version,
               required_for=_TMUX_REQUIRED_FOR, hint=pre.hint,
               command=pre.command, optional=True)


# ── a supported CLI to talk through ─────────────────────────────────────
#
# macprereq: this used to be a single row that only ever knew how to name
# Claude — installed-and-signed-in on the FIRST driveable CLI the probe
# happened to return, missing on every other machine even when, say, Codex
# was right there. It is now one row ("Supported CLI") that carries a card
# per CLI vori knows about (`clis`, in `cli_discovery.CLIS` order), and the
# row is satisfied the moment ANY one of them is installed and, where vori
# knows how to tell, signed in. `_cli_hint`/`_cli_command` are gone with it:
# each
# card carries its own install command (`installer.plan_for(cli_id)`)
# rather than one hint that could only ever have meant Claude.

_CLI_REQUIRED_FOR = "talking to Ginu at all"


def _driveable(row: dict) -> bool:
    """Whether vori can actually run a conversation through this CLI.

    Capability, never a hard-coded exclusion (the working copy's ON-14):
    the answer comes from `models.py`'s registry, so the day a second
    bridge lands its row flips with no change here. `driveable` is a field
    of the probe row once the declarative CLI table exists; until then it
    is computed the same way from the same source.
    """
    if "driveable" in row:
        return bool(row["driveable"])
    from .. import models
    cli_id = row.get("id") or ""
    return (cli_id in models.REGISTRY
            and models.bridge_unavailable_reason(cli_id) is None)


def _cli_ready(row: dict) -> bool:
    """Installed and driveable is enough on its own for a CLI with no
    sign-in command of its own (Kiro, Gemini — ON-15's "offers nothing
    rather than guessing"): there is nothing further to confirm. One that
    DOES have a login command is only ready once it has actually said so
    — "unknown" (never probed, or an inconclusive answer) reads the same
    as an explicit "no" (R finding A), because we have not found out it
    works, which is not the same as having found out that it does.

    This is the row's only claim of "signed in" — a CLI with no login
    command reads `ready` too (nothing to confirm), but the card that
    reports it never claims to have *verified* a sign-in it has no way to
    check (the "honestly" rule): `_cli_card`'s `has_login` is what a
    screen reads to tell the two apart.
    """
    return not row.get("login") or row.get("auth") == "authenticated"


def _cli_card(row: dict) -> dict:
    """One `clis[]` entry — a card a screen can render standalone: its own
    install/sign-in state, never borrowed from a sibling."""
    from . import installer
    cli_id = str(row.get("id") or "")
    driveable = _driveable(row)
    installed = bool(row.get("installed"))
    has_login = bool(row.get("login"))
    ready = driveable and installed and _cli_ready(row)
    return {
        "id": cli_id,
        "label": str(row.get("label") or cli_id),
        "driveable": driveable,
        "installed": installed,
        "has_login": has_login,
        "auth": str(row.get("auth") or "unknown"),
        "version": str(row.get("version") or ""),
        "reason": str(row.get("reason") or ""),
        "ready": ready,
        # Never true for a row already installed — Install is a not-here
        # action, and a screen that showed it beside a green check would be
        # offering to reinstall something that already works.
        "installable": driveable and not installed and installer.available(cli_id),
    }


def _cli_row() -> Row:
    from .. import cli_discovery
    try:
        probed = cli_discovery.probe(force=True)
    except Exception:       # noqa: BLE001 — a probe spawns processes; a
        probed = {}         # failure there is "none found", never a crash

    cards = [_cli_card(probed.get(spec.id, {"id": spec.id, "label": spec.label}))
             for spec in cli_discovery.CLIS]
    ready_cards = [c for c in cards if c["ready"]]
    pending_cards = [c for c in cards if c["driveable"] and c["installed"] and not c["ready"]]

    _maybe_preselect_engine([c["id"] for c in ready_cards])

    ok = bool(ready_cards)
    return Row(id="cli", label="Supported CLI", ok=ok,
               version=", ".join(c["label"] for c in ready_cards),
               required_for=_CLI_REQUIRED_FOR,
               needs_sign_in=(not ok and bool(pending_cards)),
               sign_in_target=(pending_cards[0]["id"] if (not ok and pending_cards) else ""),
               clis=tuple(cards))


def _maybe_preselect_engine(ready_ids: list[str]) -> None:
    """If no engine has been chosen yet, anywhere, pre-select the first
    detected, driveable, ready CLI — in `cli_discovery.CLIS` order, so the
    choice is deterministic — as the pending engine the Engine step (and a
    vault boot that finishes before anyone visits it) will apply.

    Without this, a machine with Codex installed and no Claude at all still
    defaulted to `models.DEFAULT_PLATFORM` ("claude") the moment Continue
    was pressed on THIS screen, because nothing had told the engine table
    otherwise yet — the Engine step exists to ask, but a first run that
    skips or has not yet reached it should not boot pointed at a CLI that
    is not even on the machine. A real choice always wins: this only ever
    fills a hole, checked by reading the record before writing it, and by
    `record.mark`'s own idempotence if the engine step is later answered
    with the same CLI it already preselected.
    """
    if not ready_ids:
        return
    from . import record
    rec = record.load()
    if rec is None or rec.pending_engine or rec.steps.get("engine") != "pending":
        return
    if rec.engine_chosen:
        return      # already landed (acts.recheck applies it at once)
    rec.pending_engine = ready_ids[0]
    try:
        record.save(rec)
    except OSError:
        pass
