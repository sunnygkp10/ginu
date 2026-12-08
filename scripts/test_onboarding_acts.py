#!/usr/bin/env python3
"""The onboarding acts — the page's side of the first run (design §4.2).

What matters here is not that each act returns `ok`, but that each one
refuses the things it must refuse and is safe to send twice: the
connection replays queued acts after a reconnect, so an act that is not
idempotent is an act that fires again every time the socket blinks.

    python scripts/test_onboarding_acts.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FAILS: list[str] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    mark = "\033[32m✓\033[0m" if ok else "\033[31m✗\033[0m"
    print(f"  {mark} {what}" + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(what)


LEGAL = {"terms": {"version": "1", "sha256": "a" * 64},
         "privacy": {"version": "1", "sha256": "b" * 64},
         "disclosure_version": "1"}

GOOD = {"terms_version": "1", "terms_sha256": "a" * 64,
        "privacy_version": "1", "privacy_sha256": "b" * 64,
        "reporting_enabled": True, "disclosure_version": "1"}


class Pen:
    """A `_state_session` stand-in that records what was published."""

    def __init__(self):
        self.data: dict = {}
        self.kinds: list[str] = []

    def update(self, fn, kind="", **kw):
        fn(_Dict(self.data))
        self.kinds.append(kind)


class _Dict:
    def __init__(self, target):
        self.target = target

    def update(self, **kw):
        self.target.update(kw)


class Session:
    """The three things the acts touch on a session, and nothing else."""

    def __init__(self, *, work=None, blocked=""):
        self._state_session = Pen()
        self._prereqs = []
        self._work = work
        self._blocked = blocked
        self.stopped = False
        self.boots = 0
        self.vault_errors: list[str] = []

    def shutdown(self):
        self.stopped = True

    def _vault_blocked_by_prereq(self):
        return self._blocked

    def _prereqs_check(self):
        from vori.onboarding import prereqs
        return [prereqs.Row(id="git", ok=not self._blocked, version="2.39.5"),
                prereqs.Row(id="tmux", ok=True, version="3.5a"),
                prereqs.Row(id="cli", ok=True)]

    def _work_boot(self):
        self.boots += 1
        self._work = object()

    def _publish_vault_unavailable(self, reason):
        self.vault_errors.append(reason)


def main() -> int:
    print("\n\033[1mthe onboarding acts (§4.2)\033[0m\n")

    from vori.onboarding import acts, record

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["VORI_HOME"] = tmp
        legal_path = os.path.join(tmp, "legal.json")
        with open(legal_path, "w") as f:
            json.dump(LEGAL, f)
        os.environ["VORI_LEGAL_JSON"] = legal_path

        print("the gate refuses text it was not shown")
        s = Session()
        ok, why = acts.accept(s, dict(GOOD, terms_version="2"))
        check(not ok and "version 1" in why, "a wrong version is refused", why)
        ok, why = acts.accept(s, dict(GOOD, terms_sha256="c" * 64))
        check(not ok and "does not match" in why,
              "a same-version different-hash is refused", why)
        ok, why = acts.accept(s, dict(GOOD, privacy_sha256="c" * 64))
        check(not ok and "privacy" in why,
              "the privacy notice is checked too", why)
        check(record.load() is None, "…and none of those wrote a record")

        print("\naccepting writes the record the shell writes")
        ok, why = acts.accept(s, GOOD)
        check(ok, "accept succeeds", why)
        rec = record.load()
        check(rec is not None and rec.agreement.get("accepted_at") is not None,
              "the acceptance is stamped")
        check(rec.agreement.get("sha256") == "a" * 64,
              "…against the hash of the text shown")
        check(rec.agreement.get("declined_at") is None, "…and not declined")
        check(rec.reporting.get("enabled") is True
              and rec.reporting.get("disclosure_version") == "1"
              and rec.reporting.get("decided_at"),
              "the reporting choice is recorded with its disclosure version",
              str(rec.reporting))
        check(all(v == "pending" for v in rec.steps.values()),
              "every step starts pending", str(rec.steps))
        check(record.current_step(rec) == "prereqs",
              "the page moves off the gate")
        check("onboarding_changed" in s._state_session.kinds,
              "…and the slice was published with its own kind",
              str(s._state_session.kinds))
        check(s._state_session.data.get("onboarding", {}).get("step") == "prereqs",
              "…carrying the new step", str(s._state_session.data))

        print("\nthe reporting switch is a separate decision (ON-5)")
        os.remove(record.path())
        s2 = Session()
        acts.accept(s2, dict(GOOD, reporting_enabled=False))
        check(record.load().reporting.get("enabled") is False,
              "accepting with reporting off records it off")

        print("\ndeclining writes the marker and stops the session (ON-6)")
        os.remove(record.path())
        s3 = Session()
        ok, why = acts.decline(s3, {})
        check(ok, "decline succeeds", why)
        rec = record.load()
        check(rec.agreement.get("declined_at") and not rec.agreement.get("accepted_at"),
              "the decline is recorded and nothing claims acceptance",
              str(rec.agreement))
        check(rec.reporting == {},
              "…and no reporting choice was invented", str(rec.reporting))
        check(record.current_step(rec) == "gate",
              "the next launch shows the gate again")
        check(s3.stopped, "the session was told to stop")

        print("\nrecheck re-runs the check, and retries the boot when git arrives")
        # git still missing: nothing is retried
        s4 = Session(blocked="git ≥ 2.30 is not installed")
        ok, why = acts.recheck(s4)
        check(ok, "recheck answers ok", why)
        check(s4.boots == 0, "a still-missing prerequisite retries nothing")
        check([r.id for r in s4._prereqs] == ["git", "tmux", "cli"],
              "…but the rows were re-checked")

        # git now present, vault not up: the boot is retried on a thread
        s5 = Session(blocked="")
        ok, why = acts.recheck(s5)
        deadline = time.time() + 10
        while s5.boots == 0 and time.time() < deadline:
            time.sleep(0.02)
        check(s5.boots == 1, "git arriving retries the vault boot")
        check(s5._work is not None, "…and the session now holds Work")

        # already up: nothing is retried, however many times it is sent
        s6 = Session(work=object())
        acts.recheck(s6)
        acts.recheck(s6)
        time.sleep(0.2)
        check(s6.boots == 0, "a vault already up is never re-booted")

        # a boot that raises reaches the screen instead of the thread's
        # traceback — including the held lock, which is fatal at startup
        # but must not kill a session on a button press
        s7 = Session(blocked="")

        def _boom():
            raise RuntimeError("Another vori is already running against this vault.")
        s7._work_boot = _boom
        acts.recheck(s7)
        deadline = time.time() + 10
        while not s7.vault_errors and time.time() < deadline:
            time.sleep(0.02)
        check(s7.vault_errors and "already running" in s7.vault_errors[0],
              "a failed retry publishes the reason", str(s7.vault_errors))

        print("\nthe engine choice is never lost to a vault that was not up")
        from vori import models
        driveable = next(k for k in models.REGISTRY
                         if models.bridge_unavailable_reason(k) is None)

        os.remove(record.path())
        acts.accept(Session(), GOOD)

        # vault up: written through the session's own setter, the same one
        # Settings › Engine calls
        s8 = Session(work=object())
        wrote: list[str] = []
        s8._set_engine_platform = lambda p: (wrote.append(p), (True, f"engine is now {p}"))[1]
        ok, why = acts.engine(s8, {"platform": driveable})
        check(ok and wrote == [driveable],
              "with the vault up, the choice is written straight through", why)
        check(not (record.load().pending_engine),
              "…and nothing is left pending")

        # vault down: kept, and a refusable id is still refused
        s9 = Session(work=None)
        ok, why = acts.engine(s9, {"platform": "nosuchcli"})
        check(not ok and "unknown platform" in why,
              "a vault that is down is no reason to accept an unknown id", why)
        ok, why = acts.engine(s9, {"platform": driveable})
        check(ok and "until the vault is ready" in why,
              "with the vault down, the answer is kept", why)
        check(record.load().pending_engine == driveable,
              "…in the first-run record", str(record.load().pending_engine))
        check(s9._state_session.data.get("onboarding", {}).get("engine") == driveable,
              "…and the screen shows the choice it just made",
              str(s9._state_session.data.get("onboarding")))

        # the boot transfers it
        s10 = Session(work=object())
        landed: list[str] = []
        s10._set_engine_platform = lambda p: (landed.append(p), (True, "ok"))[1]
        got = acts.apply_pending_engine(s10)
        check(got == driveable and landed == [driveable],
              "the vault coming up writes the kept choice", repr(got))
        check(record.load().pending_engine is None,
              "…and clears it, so it lands once and not on every boot")
        check(acts.apply_pending_engine(s10) == "",
              "a second boot has nothing to transfer")

        # a setter that refuses leaves the choice pending rather than
        # silently dropping it
        rec = record.load()
        rec.pending_engine = driveable
        record.save(rec)
        s11 = Session(work=object())
        s11._set_engine_platform = lambda p: (False, "refused")
        check(acts.apply_pending_engine(s11) == "",
              "a refused transfer reports nothing landed")
        check(record.load().pending_engine == driveable,
              "…and keeps the choice rather than losing it")

        print("\nsteps: answered once, and a re-send is a no-op")
        os.remove(record.path())
        s12 = Session()
        ok, why = acts.step(s12, {"step": "prereqs", "state": "done"})
        check(not ok and "not been accepted" in why,
              "a step before the gate is refused", why)

        acts.accept(s12, GOOD)
        ok, why = acts.step(s12, {"step": "nope", "state": "done"})
        check(not ok and "not an onboarding step" in why,
              "an unknown step is refused", why)
        ok, why = acts.step(s12, {"step": "prereqs", "state": "maybe"})
        check(not ok and "done or skipped" in why,
              "an unknown state is refused", why)

        ok, why = acts.step(s12, {"step": "prereqs", "state": "done"})
        check(ok and record.load().steps["prereqs"] == "done",
              "a step is recorded", why)
        check(record.current_step(record.load()) == "engine",
              "…and the page moves on")
        ok, why = acts.step(s12, {"step": "prereqs", "state": "done"})
        check(ok and "already" in why, "a re-send is an ok no-op", why)

        # the Finish screen's choice is the profile-ask register's decision
        from vori import profile_ask
        acts.step(s12, {"step": "finish", "state": "skipped"})
        check(profile_ask.load().declined,
              "skipping the profile at Finish declines the voice ask")
        rec = record.load()
        rec.steps["finish"] = "pending"
        record.save(rec)
        acts.step(s12, {"step": "finish", "state": "done"})
        check(not profile_ask.load().declined,
              "choosing 'ask me by voice later' arms it")
        rec = record.load()
        rec.steps["finish"] = "pending"
        rec.completed_at = None
        record.save(rec)

        acts.step(s12, {"step": "engine", "state": "skipped"})
        acts.step(s12, {"step": "import", "state": "skipped"})
        check(record.load().completed_at is None,
              "completed_at stays empty until every step is answered")
        acts.step(s12, {"step": "finish", "state": "done"})
        rec = record.load()
        check(rec.completed_at is not None, "…and is stamped by the last one")
        check(record.current_step(rec) == "", "the first run is over")
        stamp = rec.completed_at

        # the finish screen writes the same step again when the user
        # changes their mind about seeding — that must not move when the
        # first run ended
        acts.step(s12, {"step": "finish", "state": "skipped"})
        check(record.load().completed_at == stamp,
              "changing a settled answer does not re-stamp completed_at")
        check(record.load().steps["finish"] == "skipped",
              "…but does change the answer")

        print("\nthe reporting switch, and what it keeps")
        rec = record.load()
        check(rec.reporting["enabled"] is True and rec.reporting["changed_at"] is None,
              "reporting starts as the gate left it", str(rec.reporting))
        decided = rec.reporting["decided_at"]
        ok, why = acts.reporting(s12, {"enabled": False})
        check(ok and "no new reports" in why, "turning it off answers plainly", why)
        rec = record.load()
        check(rec.reporting["enabled"] is False, "…and the record says off")
        check(rec.reporting["decided_at"] == decided,
              "when it was first decided is untouched", str(rec.reporting))
        check(rec.reporting["changed_at"],
              "…and the change has its own stamp", str(rec.reporting))
        check(rec.reporting["disclosure_version"] == "1",
              "the disclosure it was decided against survives")
        ok, why = acts.reporting(s12, {"enabled": False})
        check(ok and "already" in why, "a re-send is an ok no-op", why)
        ok, why = acts.reporting(s12, {})
        check(not ok, "an act with no choice in it is refused", why)

        print("\nthe gate's choice reaches the settings slice (audit §3.1)")
        # The slice under test is the real one: the acts hand the choice to
        # `settingspen`, which is the settings slice's only writer, so a
        # fake pen would only prove that a mock was called.
        from vori.state import runtime, settingspen
        runtime.reset()
        settingspen.reset_for_tests()
        rt = runtime.get()

        def in_slice() -> dict:
            data, _version = rt.snapshot("settings")
            return data["reporting"]

        check(in_slice() == {"enabled": False, "disclosure_version": "",
                             "decided_at": ""},
              "a fresh slice is off with nothing disclosed", str(in_slice()))

        os.remove(record.path())
        s14 = Session()
        acts.accept(s14, GOOD)
        check(in_slice()["enabled"] is True,
              "accepting with reporting on puts it in the slice at once",
              str(in_slice()))
        check(in_slice()["disclosure_version"] == "1" and in_slice()["decided_at"],
              "…with the disclosure it was decided against", str(in_slice()))

        # The half a reload shows: a later process has no memory of the
        # gate, so the slice has to be read back out of the record.
        runtime.reset()
        settingspen.reset_for_tests()
        rt = runtime.get()
        check(in_slice()["enabled"] is False,
              "a new process starts from the schema default again",
              str(in_slice()))
        acts.seed_reporting()
        check(in_slice()["enabled"] is True,
              "…and the boot seed reads the choice back out of the record",
              str(in_slice()))

        runtime.reset()
        settingspen.reset_for_tests()

        print("\nthe profile seeding waits for the finish screen (ON-32)")
        from vori.session import VoiceSession

        # `_seeding_invited` reads nothing off the session, so a bare
        # object is the whole fixture — which is the point: whether vori
        # may ask is a fact about the record, not about the session.
        bare = type("Bare", (), {})()
        os.remove(record.path())
        check(VoiceSession._seeding_invited(bare) is True,
              "an install that predates onboarding is still seeded")

        s13 = Session()
        acts.accept(s13, GOOD)
        check(VoiceSession._seeding_invited(bare) is False,
              "mid-onboarding, nothing is asked")
        for name in ("prereqs", "engine", "import"):
            acts.step(s13, {"step": name, "state": "done"})
        check(VoiceSession._seeding_invited(bare) is False,
              "…not even on the last step before finish")

        acts.step(s13, {"step": "finish", "state": "skipped"})
        check(VoiceSession._seeding_invited(bare) is False,
              "a skipped finish means never — the button would be a lie")
        acts.step(s13, {"step": "finish", "state": "done"})
        check(VoiceSession._seeding_invited(bare) is True,
              "\"ask me later\" means later is now")

        os.environ.pop("VORI_LEGAL_JSON", None)
        os.environ.pop("VORI_HOME", None)

    print(f"\n  {len(FAILS)} failures" if FAILS else "\n  ALL PASS")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
