"""`onboarding_install` — run this platform's install for a manifest tool
(git via winget on Windows; a supported CLI's own official install command
on Mac and Windows; Node; Playwright's Chromium) and re-detect afterwards
with no restart (ON-7 addendum, extended by macprereq and tool readiness).

Lives beside `import_acts.py` for the same reason: this is the only other
onboarding act that takes real time. It answers `ok` at once, runs the
install on a thread, and reports through `session.onboarding.install` —
the page reads state, never a return value. `id` stays the row that asked
the whole time, so its spinner runs until the last step is done; `step`,
`steps` and `detail` say which step is running ("installing Node.js (1 of
2)"), because a hidden install is never a silent one.

`id` is a manifest tool id ("git", "claude", "codex", "gemini", "node",
"chromium", …) or a capability id ("browse"). `installer.plan_chain`
resolves what that takes here. This act refuses:

- where there is nothing automatic to run (`plan_for` is `None` for the
  tool itself — git on a Mac or on a Windows box with
  no winget), which is fine: those platforms never show the button;
- where a needed step cannot run here, with that step's copy line;
- where the install would bring a dependency along (Codex on a box with no
  Node) and the caller has not said `accept_needs: true` — the reason names
  what would be installed, so whoever asked can ask the user first;
- while another install is in flight — one at a time, same as scan and
  import.
"""
from __future__ import annotations

import threading
from typing import Any

from . import acts, capabilities, installer

_CLAIM = threading.Lock()


def _set_install(session: Any, **fields: Any) -> None:
    state = dict(getattr(session, "_onboarding_install", None) or
                 {"id": "", "state": "idle", "error": ""})
    state.update(fields)
    session._onboarding_install = state
    acts.publish(session)


def _labels(plans: tuple[installer.Plan, ...]) -> str:
    names = [p.label or p.id for p in plans]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def install_act(session: Any, params: dict | None = None) -> tuple[bool, str]:
    """`onboarding_install {id, accept_needs?}` — see the module docstring
    for what `id` may be and when this refuses."""
    params = params or {}
    target = str(params.get("id") or "")
    nothing = f"there is no automatic install for {target!r} on this machine"
    is_tool = target in {t.id for t in capabilities.default().tools}
    if is_tool and installer.plan_for(target) is None:
        return False, nothing
    if getattr(session, "_onboarding_installing", False):
        return False, "an install is already running"
    chain = installer.plan_chain(target)
    if chain is None:
        return False, nothing
    if chain.blocked:
        return False, chain.blocked
    if not chain.plans:
        return True, f"{target} is already installed"
    if chain.needs and not params.get("accept_needs"):
        own = [p.label or p.id for p in chain.plans if p.id == target]
        then = f", then {own[0]}" if own else ""
        name = own[0] if own else target
        return False, (f"{name} needs {_labels(chain.needs)} first — installing it "
                       f"means {_labels(chain.needs)}{then}")
    if not _claim(session):
        return False, "an install is already running"
    threading.Thread(target=_run_claimed, args=(session, target, chain),
                     name="onboarding-install", daemon=True).start()
    return True, f"installing {target}"


def _claim(session: Any) -> bool:
    # Checked again under the lock: detection ran between the caller's
    # first check and here, and two installs must never both get through.
    with _CLAIM:
        if getattr(session, "_onboarding_installing", False):
            return False
        session._onboarding_installing = True
    return True


def _run_claimed(session: Any, target: str,
                 chain: installer.Chain) -> tuple[bool, str]:
    steps = [p.id for p in chain.plans]

    def _progress(plan: installer.Plan, n: int, total: int) -> None:
        label = plan.label or plan.id
        _set_install(session, step=plan.id,
                     detail=f"installing {label}" + (f" ({n} of {total})" if total > 1 else ""))

    try:
        _set_install(session, id=target, state="running", error="",
                     step=steps[0], steps=steps, detail="")
        ok, why = installer.run_chain(chain, _progress)
    except Exception as e:      # noqa: BLE001 — the screen needs a
        ok, why = False, str(e) or "the install failed"   # plain reason,
    session._onboarding_installing = False               # never a crash
    _set_install(session, id=target, state="done" if ok else "error",
                 error="" if ok else why, step="", detail="")
    if ok:
        acts.note_setup_cli(target)
    # ON-16: look again regardless of outcome — a winget run that
    # "failed" because git was already there still leaves the row ok,
    # and this is the only thing that would ever tell the screen that.
    try:
        acts.recheck(session)
    except Exception:      # noqa: BLE001
        pass
    return ok, why


def run_install(session: Any, target: str,
                chain: installer.Chain) -> tuple[bool, str]:
    """The same install as the act, waited for: the just-in-time ask's
    verb (`capability_ask.ensure`) blocks on this, with the same progress
    in `session.onboarding.install` and the same one-at-a-time claim."""
    if not _claim(session):
        return False, "an install is already running"
    return _run_claimed(session, target, chain)


def register(server: Any, session: Any) -> None:
    server.register_act("onboarding_install", lambda p: install_act(session, p))
