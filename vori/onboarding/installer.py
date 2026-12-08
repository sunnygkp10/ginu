"""Install actions vori can run directly — the Prerequisites screen today,
the just-in-time ask later: one at a time, never a binary vori ships.

**What to run comes from the capability manifest** (`capabilities.json`,
tool-readiness brief task 3), not from a table here. `plan_for(tool)` is
the first install option on this platform whose `requires` are met, when
that option runs something; a copy-only, bundled, system or not-here row
is `None` — exactly what `plan_for` always returned where there was
nothing automatic to run. `plan_chain(id)` adds the tool's `needs`, in
order and only the missing ones: Codex and Gemini install through npm, so
on a box with no Node the chain is Node, then the CLI; `browse` is Node,
Playwright's MCP server, Playwright's Chromium. A chain with a step vori
cannot run here is refused whole, with that step's copy line — never run
half-way.

Two shapes, told apart by `Plan.visible`:

- **hidden** — git (winget/`Git.Git`, Windows), Node (winget on Windows,
  Homebrew on a Mac that has it), the npx prefetches and `npx playwright
  install chromium`. `run()` waits for it, under the manifest's own
  `timeout_s` (else `INSTALL_TIMEOUT_S`), with `winproc.creationflags()`
  so Windows never flashes a console, and reports a one-line reason on
  failure. Hidden is not silent: `install_acts` publishes every step into
  `session.onboarding.install`, so the row shows its spinner. git is GPL
  and the licence rule refuses shipping it (§"Never bundle git" in the
  project rules); none of these installs asks the user anything, so
  nothing needs to be shown but progress.
- **visible** — a supported CLI's own official install command (Mac and
  Windows) runs inside a real, on-screen terminal window the user can
  watch (Terminal.app on mac, a console on Windows — `platform.<os>.
  login_console.open_console`), and `run()` returns the moment that window
  opens rather than waiting for it to close. Kept for installers that may
  need the user (a CLI's sign-in follows its install): an install vori
  could not show the user, and that might want them, is an install vori
  should not be running unattended. **Never a binary vori ships** — every
  command is the vendor's own documented install path (Anthropic's install
  script for Claude, npm for Codex and Gemini). `CLI_INSTALL_COMMANDS`
  below pins exactly what those are, and `scripts/test_capabilities.py`
  holds the manifest to it. Linux has no terminal vori can count on
  (a bare server, a VM with no emulator), so its CLI installs are hidden
  and run into the user's home with no sudo — see the next list. A visible step can only be a chain's last: nothing
  after it could know when it finished.

`run()` never blocks a screen's thread pool past the plan's timeout on the
hidden path; the visible path never blocks it at all — opening a window
is a `Popen`, not a wait.

Linux installs, all hidden and all into the user's own home so nothing
asks for sudo: Claude runs Anthropic's `install.sh` (to `~/.local/bin`);
Node is nodejs.org's checksum-verified LTS tarball unpacked under
`~/.local/share/ginu/node` and linked into `~/.local/bin`; Codex and
Gemini run `npm install -g --prefix ~/.local`, so a root-owned system npm
prefix can never turn the install into a permission error. When one of
these cannot run (no network, no `curl`), the manifest's copy-only row is
still there and `install_acts` appends it to the failure reason.

Two fixes here came from an actual Windows box, not a spec:

- git's winget install is an Inno Setup installer underneath, and
  winget's own default silence was not enough — mid-install "not found"
  message boxes popped up unattended. `--override` passes the standard
  fully-silent Inno switches through, and `run()` still double-checks by
  running the tool's own detect afterwards (the manifest's `verify` post
  step: `git --version` against the 2.30 floor for git) rather than
  trusting the exit code alone.
- Anthropic's CLI installer drops `claude` in `%USERPROFILE%\\.local\\bin`
  and prints "not in your PATH, add it yourself" rather than fixing it —
  `fix_cli_path` (the `fix-cli-path` post step) does that one write to
  HKCU so a plain terminal opened later finds it too, not just vori's own
  PATH rebuild. Mac's install script drops it in the same-shaped place,
  `~/.local/bin` — no HKCU-style fix-up is needed there, because
  `pathprobe.rebuild_unix_path`'s own `_unix_candidates()` already lists
  it, so `prereqs.check()`'s own `refresh_environ()` call is what makes
  *Re-check* find a freshly-installed mac CLI with no restart, the same as
  it always has for Homebrew's `/opt/homebrew/bin`.
"""
from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable

from . import capabilities, pathprobe
from .. import capability as _cap
from .. import winproc

#: Installs can pull a real download over the network; long enough for a
#: slow connection, short enough that a hung installer does not wedge the
#: screen's thread pool forever. The fallback for a hidden install whose
#: manifest row names no `timeout_s` of its own (Node and Chromium do).
INSTALL_TIMEOUT_S = 300.0

GIT_WINGET_ID = "Git.Git"
CLAUDE_INSTALL_URL = "https://claude.ai/install.ps1"
CLAUDE_INSTALL_SH_URL = "https://claude.ai/install.sh"

#: Every supported CLI's own official install command, by `cli_discovery`
#: id and OS — Mac and Windows only (Linux keeps the copyable hint). Not
#: what `plan_for` reads — that is the manifest — but the contract the
#: manifest's rows are held to (`scripts/test_capabilities.py`), so the
#: button, the copyable fallback and this record never disagree about
#: what would run. Never a second, vori-invented way to install something:
#: Claude's is Anthropic's own installer script (native, no Node,
#: self-updating); Codex's and Gemini's are the npm commands their own
#: docs give.
CLI_INSTALL_COMMANDS: dict[str, dict[str, str]] = {
    "claude": {
        "darwin": f"curl -fsSL {CLAUDE_INSTALL_SH_URL} | bash",
        "windows": f"powershell -NoProfile -NonInteractive -Command "
                   f"\"irm {CLAUDE_INSTALL_URL} | iex\"",
    },
    "codex": {
        "darwin": "npm install -g @openai/codex",
        "windows": "npm install -g @openai/codex",
    },
    "gemini": {
        "darwin": "npm install -g @google/gemini-cli",
        "windows": "npm install -g @google/gemini-cli",
    },
}

#: Git for Windows is an Inno Setup installer under winget's own silent
#: switches, and those alone were not enough on a real box: mid-install
#: "not found" message boxes popped up (git worked fine once they were
#: dismissed by hand — an unattended run has nobody to do that).
#: `/SUPPRESSMSGBOXES` is the one that matters; `/NORESTART` and `/SP-`
#: are the standard companions that keep the rest of it fully silent.
#: The manifest's git row carries this string; this is its record.
GIT_SILENT_OVERRIDE = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-"

_WINDOWS_KEYS = ("windows-x64", "windows-arm64")


@dataclass(frozen=True)
class Plan:
    id: str
    # The hidden path's argv, run directly by `subprocess.run`.
    argv: list[str] = field(default_factory=list)
    # The visible path's command line, handed whole to a platform terminal
    # launcher (`login_console.open_console`) rather than exec'd here.
    shell_command: str = ""
    # True for a CLI install — opens a window and returns; False (the
    # default) is the hidden, wait-for-exit-code path.
    visible: bool = False
    # From the manifest row, so `run()` needs nothing else.
    label: str = ""
    method: str = ""
    timeout_s: float = INSTALL_TIMEOUT_S
    post: tuple[str, ...] = ()
    platform: str = ""


@dataclass(frozen=True)
class Chain:
    """What installing `target` takes here: `plans` in install order, or
    `blocked` saying in one line why vori cannot run it (a needed step has
    no automatic install on this machine — the line carries what to copy
    instead). `plans` is empty when blocked, and when everything a
    capability needs is already present."""
    target: str
    plans: tuple[Plan, ...] = ()
    blocked: str = ""

    @property
    def needs(self) -> tuple[Plan, ...]:
        """The steps that are not the target itself — what has to be asked
        about before a Codex install that would bring Node along."""
        return tuple(p for p in self.plans if p.id != self.target)


# ── the platform row ─────────────────────────────────────────────────────

def _platform_keys() -> tuple[str, ...]:
    """The manifest row(s) this machine reads: `darwin`, `linux`, or
    `windows-<arch>`, the arch from the interpreter's own build target
    (`capability.windows_machine`, never `platform.machine()`, which answers
    for the host under Prism). Read off this module's own `sys`, so the
    tests that stand in a platform keep working.

    An interpreter whose build target names neither Windows row (a 32-bit
    Python) gets both, and `plan_for` only answers where the two agree — so
    the arch can never pick a different install, and a disagreement
    refuses rather than guessing. An OS with no row gets none: a refusal.
    """
    plat = sys.platform
    if plat == "darwin":
        return ("darwin",)
    if plat.startswith("linux"):
        return ("linux",)
    if plat.startswith("win"):
        try:
            arch = _cap._ARCH.get(_cap.windows_machine().lower(), "")
        except Exception:      # noqa: BLE001 — unreadable reads as unknown
            arch = ""
        key = f"windows-{arch}"
        return (key,) if key in _WINDOWS_KEYS else _WINDOWS_KEYS
    return ()


def winget_available() -> bool:
    """False off Windows, and on a Windows box with no winget — Windows
    Server, mainly, per the licence rule's own carve-out. That is exactly
    when a winget row has to fall back to its copyable line instead of a
    button that would just fail."""
    return sys.platform.startswith("win") and shutil.which("winget") is not None


def _probe_run(argv: tuple[str, ...], timeout_s: float) -> tuple[int, str]:
    """The detector's `cmd` seam, through this module's `subprocess.run`:
    hidden on Windows, never longer than the probe's own timeout."""
    try:
        done = subprocess.run(list(argv), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout_s,
                              creationflags=winproc.creationflags())
    except (OSError, ValueError, subprocess.SubprocessError):
        return -1, ""
    return done.returncode, done.stdout or ""


def _detector(refresh: bool) -> Callable:
    """A real detector whose `which` and `cmd` go through this module, so
    what it sees is what an install here would see."""
    from .capability_detect import RealDetector
    return RealDetector(which=lambda name: shutil.which(name), run=_probe_run,
                        refresh=(lambda: pathprobe.refresh_environ()) if refresh else None)


def _present(tool_id: str, keys: tuple[str, ...], detector: Callable) -> bool:
    m = capabilities.default()
    return bool(keys) and all(
        isinstance(m.evaluate_tool(tool_id, detector, k), capabilities.Ready) for k in keys)


def _requirement_met(req: str, key: str) -> bool:
    if req == "winget":
        return winget_available()
    return _present(req, (key,), _detector(refresh=False))


def _option(tool: capabilities.Tool, key: str) -> capabilities.InstallOption | None:
    """The first option on `key` whose `requires` are all met — the row's
    own order is its preference."""
    for opt in tool.install_for(key) or ():
        if all(_requirement_met(r, key) for r in opt.requires):
            return opt
    return None


def _plan_on(tool: capabilities.Tool, key: str) -> Plan | None:
    opt = _option(tool, key)
    if opt is None or not opt.automatic:
        return None
    return Plan(tool.id, argv=list(opt.argv), shell_command=opt.shell_command,
                visible=opt.visible, label=tool.label, method=opt.method,
                timeout_s=opt.timeout_s or INSTALL_TIMEOUT_S, post=opt.post,
                platform=key)


def plan_for(target: str) -> Plan | None:
    """The command vori would run to install the manifest tool `target`
    here — `"git"`, a `cli_discovery` id (`"claude"`, `"codex"`,
    `"gemini"`), `"node"`, `"chromium"`, any tool with an automatic install
    on this platform — or `None` where there is nothing automatic to run:
    an unknown id, a detect-only tool, or a row whose first usable option
    is copy-only (git on a Mac, anything on Linux but the npx steps, git or
    Node on a Windows box with no winget). Only the tool itself: its
    `needs` are `plan_chain`'s."""
    try:
        tool = capabilities.default().tool(target)
    except KeyError:
        return None
    if tool.detect_only:
        return None
    plans = [_plan_on(tool, k) for k in _platform_keys()]
    if not plans or any(p is None for p in plans):
        return None
    first = plans[0]
    if any(dataclasses.replace(p, platform=first.platform) != first for p in plans[1:]):
        return None
    return first


def available(target: str) -> bool:
    return plan_for(target) is not None


def _distro_ids() -> list[str]:
    from ..shell import tmux
    return tmux._os_release_ids(tmux.OS_RELEASE_PATH)


def copy_line(tool_id: str) -> str:
    """What this platform's row gives the user to do by hand: the copy
    command (per distro on Linux, where the row has a table), else its
    hint or declared reason. "" when the row has nothing to say."""
    try:
        tool = capabilities.default().tool(tool_id)
    except KeyError:
        return ""
    for key in _platform_keys()[:1]:
        for opt in tool.install_for(key) or ():
            if opt.method == "copy-only":
                if opt.by_distro:
                    table = dict(opt.by_distro)
                    for distro in _distro_ids():
                        if distro in table:
                            return table[distro]
                return opt.command or opt.hint
            if opt.method == "not-here":
                return opt.reason
            if opt.method in ("system", "bundled"):
                return opt.hint
    return ""


def plan_chain(target: str, *, detector: Callable | None = None) -> Chain | None:
    """Everything installing `target` takes here, dependencies first.

    `target` is a manifest tool id or a capability id (a tool id wins: the
    `node` capability is the `node` tool). For a tool, the tool itself is
    always a step — someone asked for it — and each of its `needs` is a
    step only if it is missing. For a capability, only the missing tools
    are steps; its `needs_any` is satisfied by any one present (installed
    Chrome counts for browsing), else the first is installed. `None` for an
    unknown id, and for a capability that is only a choice (`converse`:
    name the CLI instead).

    Detection runs only when there is a dependency to ask about (git and
    Claude's chains never probe anything), with a fresh PATH, and never
    cached — `detector` is the test seam."""
    m = capabilities.default()
    tool_ids = {t.id for t in m.tools}
    cap_ids = {c.id for c in m.capabilities}
    keys = _platform_keys()
    det: list[Callable] = [detector] if detector is not None else []

    def present(tid: str) -> bool:
        if not det:
            det.append(_detector(refresh=True))
        return _present(tid, keys, det[0])

    if target not in tool_ids and (target not in cap_ids or not m.capability(target).needs):
        return None
    if not keys:
        return Chain(target, blocked=_cap.no_implementation(sys.platform))
    if target in tool_ids:
        order = m.install_order(target)
        wanted = [t for t in order if t == target or not present(t)]
    else:
        cap = m.capability(target)
        roots = list(cap.needs)
        if cap.needs_any and not any(present(t) for t in cap.needs_any):
            roots.append(cap.needs_any[0])
        order: list[str] = []
        for root in roots:
            for t in m.install_order(root):
                if t not in order:
                    order.append(t)
        wanted = [t for t in order if not present(t)]

    plans: list[Plan] = []
    for tid in wanted:
        plan = plan_for(tid)
        if plan is None:
            label = m.tool(tid).label
            line = copy_line(tid)
            return Chain(target, blocked=f"{label} has no automatic install here"
                                         + (f" — {line}" if line else ""))
        plans.append(plan)
    for plan in plans[:-1]:
        if plan.visible:
            return Chain(target, blocked=f"{plan.label} installs in its own window, "
                                         "so it has to be the last step")
    return Chain(target, tuple(plans))


# ── running ──────────────────────────────────────────────────────────────

def _one_line(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _now_present(plan: Plan) -> bool:
    """The tool's own detect, after a PATH refresh — run after a
    "successful" install because an exit code is not the whole story: on a
    real box, git's mid-install message boxes could still leave winget
    reporting 0 while git never actually finished landing. PATH is
    refreshed first, since this runs in the same process that started the
    install and never saw it appear on its own — which is also what lets
    the next step of a chain find the `npx` Node just installed."""
    keys = (plan.platform,) if plan.platform else _platform_keys()
    try:
        return _present(plan.id, keys, _detector(refresh=True))
    except KeyError:
        return True     # not a manifest tool: nothing to verify against


def fix_cli_path() -> None:
    """Anthropic's own installer drops `claude` in `~/.local/bin`
    (`%USERPROFILE%\\.local\\bin` on Windows) and does not add it to PATH
    at all — it prints "not in your PATH, add it yourself" and stops there
    (a real Windows box, a fresh Mac). `pathprobe.refresh_
    environ` already covers this process's own view; this is the one write
    that means a terminal opened after this install, not just vori, finds
    `claude` too: the HKCU PATH on Windows, the login-shell profiles
    (`~/.zprofile`, `~/.bash_profile`) elsewhere. Idempotent, and never
    allowed to turn a successful install into a failed one — the CLI is
    there either way, this is just PATH housekeeping."""
    try:
        if sys.platform.startswith("win"):
            userprofile = os.environ.get("USERPROFILE", "")
            if userprofile:
                pathprobe.ensure_user_path_has(
                    os.path.join(userprofile, ".local", "bin"))
        else:
            pathprobe.ensure_profile_path_has(
                os.path.join(os.path.expanduser("~"), ".local", "bin"))
        pathprobe.refresh_environ()
    except Exception:      # noqa: BLE001
        pass


def _run_visible(plan: Plan) -> tuple[bool, str]:
    """Open a visible terminal running `plan.shell_command` and return the
    moment it does — never waits for it to finish, the same contract
    `cli_login`'s console/Terminal windows make. `install_acts.py` marks
    the install "done" as soon as this returns `ok`; the actual progress is
    whatever is on screen in the window, and *Re-check* — by hand or the
    screen's own poll — is how the row catches up once it finishes.

    A `fix-cli-path` step (Claude's) is written up front, not after: there
    is no exit code to wait for, and the write only ever adds
    `%USERPROFILE%\\.local\\bin` to the user's own PATH, which is harmless
    before the installer has put anything there and correct once it has.
    """
    if sys.platform == "darwin":
        from ..platform.darwin import login_console
    elif sys.platform.startswith("win"):
        from ..platform.windows import login_console
    else:
        return False, "no visible terminal for this platform"
    if "fix-cli-path" in plan.post:
        fix_cli_path()
    return login_console.open_console(plan.label or plan.id, plan.shell_command)


def run(plan: Plan) -> tuple[bool, str]:
    """Run one install and report `(ok, reason)`. Never raises — a plain
    one-line failure reason is exactly what the screen (or the spoken
    reply) needs, not a stack trace it has no way to show.

    Two shapes, per `plan.visible` (see the module docstring): a CLI
    install opens a window and returns; everything else is hidden and this
    waits for it, under the plan's own timeout.
    """
    if plan.visible:
        return _run_visible(plan)
    timeout_s = plan.timeout_s or INSTALL_TIMEOUT_S
    try:
        done = subprocess.run(plan.argv, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True,
                              timeout=timeout_s,
                              creationflags=winproc.creationflags())
    except subprocess.TimeoutExpired:
        return False, f"the install did not finish within {int(timeout_s)}s"
    except OSError as e:
        return False, _one_line(str(e)) or "the install could not be started"
    if done.returncode == 0:
        if "fix-cli-path" in plan.post:
            fix_cli_path()
        if "verify" in plan.post and not _now_present(plan):
            return False, (f"{plan.method or 'the installer'} reported success but "
                           f"{plan.label or plan.id} still doesn't respond — try "
                           "Re-check, or install it manually")
        return True, "installed"
    reason = _one_line(done.stderr or done.stdout or "")
    return False, reason or f"the install failed (exit code {done.returncode})"


def run_chain(chain: Chain,
              progress: Callable[[Plan, int, int], None] | None = None) -> tuple[bool, str]:
    """Run `chain`'s steps in order, stopping at the first failure. Never
    raises. `progress(plan, n, total)` is called as each step starts (a
    failing callback is ignored — progress never stops an install). A
    failed dependency names itself ("couldn't install Node.js: …"), since
    the row showing the error is the target's; the target's own failure
    reads exactly as `run()` gave it."""
    if chain.blocked:
        return False, chain.blocked
    if not chain.plans:
        return True, "already installed"
    why = ""
    total = len(chain.plans)
    for n, plan in enumerate(chain.plans, 1):
        if progress is not None:
            try:
                progress(plan, n, total)
            except Exception:      # noqa: BLE001
                pass
        try:
            ok, why = run(plan)
        except Exception as e:      # noqa: BLE001 — a reason, never a crash
            ok, why = False, _one_line(str(e)) or "the install failed"
        if not ok:
            if plan.id != chain.target:
                why = f"couldn't install {plan.label or plan.id}: {why}"
            # Linux's installs are hidden, so the failure is all the user
            # sees: say what to do by hand instead of leaving a bare error.
            by_hand = copy_line(plan.id) if sys.platform.startswith("linux") else ""
            if by_hand and by_hand not in why:
                why = f"{why} — to do it yourself, run: {by_hand}"
            return False, why
    return True, why
