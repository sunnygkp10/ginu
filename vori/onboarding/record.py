"""The first-run record — `~/.vori/first-run.json` (onboarding design §1.3).

One JSON file, mode 0600, holding four things: which agreement you
accepted and the hash of the text you accepted it against, the
usage-reporting choice, how far the first run got, and the handful of
answers the first run has to remember (a chosen engine the vault was not
up to take, the folders you pointed the scanner at, the imports you ran).

It is written by exactly one process at a time. The shell writes it once,
at the gate, because that is the only moment no session exists; every
later write is the session's. There are never two live writers.

Two rules the file exists to keep:

- **A purge keeps it** (`vori/purge.py`, class ``keep``). Deleting the
  proof that you agreed, as a side effect of a privacy action, would
  leave the app unable to say whether it ever had permission to run.
- **A corrupt file never blocks a boot.** It is renamed aside and treated
  as absent, which shows the gate again. Refusing to start because a
  machine-local JSON file lost its tail would be the worst possible
  reading of "be careful with the record".
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from ..state.disk import write_json_atomic
from ..storage import paths

#: The steps after the gate, in the order they are offered. The gate is
#: not in here: it is the precondition, not a step (§4.1).
STEPS = ("prereqs", "engine", "import", "finish")

#: Steps kept in the record and the code but not offered. The Import
#: screen confused people and its only way through was "import nothing", so
#: first run steps over it as if that had been chosen. Remove a name here to
#: bring the screen back; Settings › Data › Import context… still works.
HIDDEN_STEPS = ("import",)

#: `steps` values. `skipped` is a real answer, not a missing one — the
#: finish screen's "I'll fill the profile in Settings" is a skip that
#: onboarding has to remember (§10.5).
STATES = ("pending", "done", "skipped")

SCHEMA = 1


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class FirstRunRecord:
    """The file, in memory. Every field defaults, so a record written by an
    older build (or a half-written one from the shell, which writes only
    the decline marker) loads without a KeyError."""

    agreement: dict = field(default_factory=dict)
    privacy_notice: dict = field(default_factory=dict)
    reporting: dict = field(default_factory=dict)
    steps: dict = field(default_factory=lambda: {s: "pending" for s in STEPS})
    completed_at: str | None = None
    pending_engine: str | None = None
    #: Who settled the engine: "" nobody yet, "user" (the Engine radio —
    #: never overruled), "setup" (a CLI installed/signed in or detected
    #: during setup — a later setup pick may replace it). The settings file
    #: cannot say: migration 0002 writes `engine.platform: claude` into
    #: every vault, so a stored platform is not evidence of a choice.
    engine_chosen: str = ""
    scan_roots: list = field(default_factory=list)
    imports: list = field(default_factory=list)

    def to_json(self) -> dict:
        return {
            "schema": SCHEMA,
            "agreement": self.agreement,
            "privacy_notice": self.privacy_notice,
            "reporting": self.reporting,
            "steps": self.steps,
            "completed_at": self.completed_at,
            "pending_engine": self.pending_engine,
            "engine_chosen": self.engine_chosen,
            "scan_roots": list(self.scan_roots),
            "imports": list(self.imports),
        }

    @classmethod
    def from_json(cls, data: dict) -> "FirstRunRecord":
        steps = {s: "pending" for s in STEPS}
        for name, state in (data.get("steps") or {}).items():
            if name in steps and state in STATES:
                steps[name] = state
        return cls(
            agreement=data.get("agreement") or {},
            privacy_notice=data.get("privacy_notice") or {},
            reporting=data.get("reporting") or {},
            steps=steps,
            completed_at=data.get("completed_at") or None,
            pending_engine=data.get("pending_engine") or None,
            engine_chosen=str(data.get("engine_chosen") or ""),
            scan_roots=list(data.get("scan_roots") or []),
            imports=list(data.get("imports") or []),
        )


def path() -> str:
    return str(paths.first_run_json())


def load() -> FirstRunRecord | None:
    """The record, or `None` when there isn't one.

    A file that will not parse is renamed to `first-run.json.bad-<date>`
    and reported as absent — the gate shows again, and the bad file is
    still there to look at.
    """
    p = path()
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        _set_aside(p)
        return None
    if not isinstance(data, dict):
        _set_aside(p)
        return None
    return FirstRunRecord.from_json(data)


def save(rec: FirstRunRecord) -> None:
    """Atomically, owner-only. Raises — a first-run record that could not
    be written is not something to shrug at, and the caller (the gate act)
    turns it into the failure the screen shows (§13)."""
    write_json_atomic(path(), rec.to_json(), mode=0o600)


# ── the shipped agreement ────────────────────────────────────────────────

#: Where the session looks for the legal text it was built with. The page
#: imports the Markdown directly; this is the manifest of versions and
#: hashes beside it, which is all the session needs to answer "is the
#: record's acceptance still about the text we ship?" (§2.2, §2.5).
_LEGAL_CANDIDATES = (
    Path("vori-web/dist/legal.json"),
    Path("vori-web/src/screens/onboarding/legal/legal.json"),
)


def shipped_legal() -> dict:
    """`{"terms": {version, sha256}, "privacy": {...}, "disclosure_version"}`,
    or `{}` when this build ships no legal manifest.

    An empty answer means no comparison is possible, and `current_step`
    then trusts what the record says. That is deliberate: a build that
    forgot to copy the manifest must not lock a user who has already
    accepted out behind a gate they cannot satisfy. The release gate that
    refuses a missing or fixture manifest is the build's job (§2.2), not
    the running session's.
    """
    override = os.environ.get("VORI_LEGAL_JSON")
    roots = [Path(override)] if override else []
    pkg_root = Path(__file__).resolve().parent.parent.parent
    roots += [pkg_root / c for c in _LEGAL_CANDIDATES]
    for p in roots:
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return {}


# ── the step machine ─────────────────────────────────────────────────────

def accepted(rec: FirstRunRecord | None, legal: dict | None = None) -> bool:
    """True when this record's acceptance is about the text we ship.

    ON-4 re-presents on a version change. The design adds the same-version
    different-hash case (§2.5): text that changed without a version bump
    is a release mistake, and re-presenting is the safe reading of it.
    """
    if rec is None or not rec.agreement.get("accepted_at"):
        return False
    terms = (legal if legal is not None else shipped_legal()).get("terms") or {}
    if not terms:
        return True
    if terms.get("version") and rec.agreement.get("version") != terms["version"]:
        return False
    if terms.get("sha256") and rec.agreement.get("sha256") != terms["sha256"]:
        return False
    return True


def sync_payload(rec: FirstRunRecord | None) -> dict | None:
    """The six fields the signed-in account keeps a copy of
    (`POST /api/account/agreement`, vori-server ADR 0032), or None when this
    record holds no complete acceptance to copy.

    The record is the acceptance; the account's copy is evidence of it, so
    this sends what was recorded and nothing derived — `accepted_at` is the
    moment on this machine, never the moment of the sync. A record from
    before the privacy hash was kept, or a decline, has nothing provable to
    send and sends nothing, rather than half a record the host would refuse
    on every boot.
    """
    if rec is None or rec.agreement.get("declined_at"):
        return None
    payload = {
        "terms_version": rec.agreement.get("version"),
        "terms_sha256": rec.agreement.get("sha256"),
        "privacy_version": rec.privacy_notice.get("version"),
        "privacy_sha256": rec.privacy_notice.get("sha256"),
        "accepted_at": rec.agreement.get("accepted_at"),
        "app_version": rec.agreement.get("app_version"),
    }
    if not all(isinstance(v, str) and v for v in payload.values()):
        return None
    return payload


def settled(rec: FirstRunRecord | None) -> bool:
    """Every step answered, one way or the other."""
    if rec is None:
        return False
    return all(rec.steps.get(s) in ("done", "skipped")
               for s in STEPS if s not in HIDDEN_STEPS)


def current_step(rec: FirstRunRecord | None, legal: dict | None = None) -> str:
    """Which screen the page should be on: `"gate"`, one of `STEPS`, or
    `""` for "none — show home".

    Re-accepting never rewinds the steps (§2.5): an upgrade that changes
    the terms asks for the agreement again and nothing else, so a user who
    finished onboarding a year ago is not asked about prerequisites,
    engines and imports a second time.
    """
    if not accepted(rec, legal):
        return "gate"
    assert rec is not None  # accepted() is False for None
    for step in STEPS:
        if step in HIDDEN_STEPS:
            continue
        if rec.steps.get(step, "pending") == "pending":
            return step
    return ""


def mark(rec: FirstRunRecord, step: str, state: str) -> None:
    """Answer one step. `completed_at` is stamped when the last one is
    answered and never re-stamped afterwards — changing a settled answer
    (the finish screen's two buttons write the same step) must not move
    the moment the first run ended."""
    if step not in STEPS:
        raise ValueError(f"not an onboarding step: {step!r}")
    if state not in ("done", "skipped"):
        raise ValueError(f"not a settled state: {state!r}")
    rec.steps[step] = state
    if settled(rec):
        rec.completed_at = rec.completed_at or _utcnow()
    else:
        rec.completed_at = None


def _set_aside(p: str) -> None:
    """Rename a corrupt record out of the way. Never raises: being unable
    to move it aside must not be worse than the corruption itself."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    target = f"{p}.bad-{stamp}"
    n = 1
    while os.path.exists(target):
        target = f"{p}.bad-{stamp}-{n}"
        n += 1
    try:
        os.replace(p, target)
    except OSError:
        pass
