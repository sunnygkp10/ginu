#!/usr/bin/env python3
"""T3.7 — `vori/inference/tier.py`: the model tier switch (design §2.9's
last paragraph, NFR-2).

The three done conditions from tasks.md ^32472e5c5805, all offline and
fixture-driven — no hardware, no real weights, no network:

  1. A fixture STT backend forced to a 2.5 s pass (`VORI_FIXTURE_STT_DELAY`,
     FR-10's own recipe) triggers exactly one tier switch on a non-Mac
     target: the first `run()` measures and switches; two more `run()`
     calls right after read the persisted `small` back without calling
     `measure` again — not two switches, not a loop.
  2. A second boot — a fresh `read()` against the same `VORI_HOME`, no
     in-memory state carried over — sees the persisted tier without any
     measurement happening.
  3. A Mac target (`darwin-arm64`) never tiers, whatever the forced pass
     reports — proved with the same 2.5 s fixture that flips a non-Mac
     target to `small`.

Each section gets its own `VORI_HOME`, the same isolation
`scripts/test_inference_report.py` uses, so one scenario's persisted state
never leaks into another's — a real machine only ever measures against its
own target, but this file exercises several in one process.

§6 is the red-proof.

Run:  python scripts/test_inference_tier.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def red_proof(name: str, holds, break_it, fix_it) -> None:
    before = holds()
    broke = False
    try:
        break_it()
        broke = not holds()
    finally:
        fix_it()
    after = holds()
    check(f"red-proof — {name}", before and broke and after,
          f"held before={before}, went red when broken={broke}, "
          f"held after={after}")


def fresh_home() -> None:
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-tier-")


def main() -> int:
    fresh_home()
    from vori.inference import budget, roles, select, tier

    NON_MAC = roles.Hardware(os="linux", arch="x64", cpu_cores=8,
                             gpu=roles.GPU_NONE)
    MAC = roles.Hardware(os="darwin", arch="arm64", cpu_cores=8,
                         gpu=roles.GPU_APPLE)

    def fixture_pass(hw: roles.Hardware, delay_s: float) -> float:
        """A real warm-up pass against the fixture STT backend, forced to
        `delay_s` via `VORI_FIXTURE_STT_DELAY` — FR-10's own recipe, off
        the selector's cache so it never touches the process-wide
        selection (`select.choose`'s `target=`/`hardware=`/`overrides=`
        keyword form)."""
        os.environ["VORI_FIXTURE_STT_DELAY"] = str(delay_s)
        try:
            sel = select.choose(roles.STT, target=hw.target, hardware=hw,
                                overrides={roles.STT: "fixture"})
            wr = budget.warm({roles.STT: sel})
            return wr.measurements[roles.STT].measured_s
        finally:
            os.environ.pop("VORI_FIXTURE_STT_DELAY", None)

    print("\n\033[1m1. a fixture forced to 2.5s: exactly one switch on a "
          "non-Mac target\033[0m")

    fresh_home()
    calls = {"n": 0}

    def measure_2_5():
        calls["n"] += 1
        return fixture_pass(NON_MAC, 2.5)

    switches: list[tier.TierState] = []
    first = tier.run(NON_MAC.target, False, measure_2_5,
                     on_switch=switches.append)
    check("2.5s misses the 2.0s ceiling — tier is small",
          first.tier == tier.SMALL, first.as_dict())
    check("...for the right reason", first.reason == tier.REASON_MEASURED,
          first.reason)
    check("...on the first boot's trigger",
          first.trigger == tier.TRIGGER_FIRST_BOOT, first.trigger)
    check("measure() ran exactly once", calls["n"] == 1, calls["n"])
    check("on_switch fired exactly once (turbo → small is a real switch)",
          len(switches) == 1 and switches[0].tier == tier.SMALL, switches)

    second = tier.run(NON_MAC.target, False, measure_2_5,
                      on_switch=switches.append)
    third = tier.run(NON_MAC.target, False, measure_2_5,
                     on_switch=switches.append)
    check("a second run() reads the persisted tier back unchanged",
          second.tier == tier.SMALL and second == first, second.as_dict())
    check("a third run() does too",
          third.tier == tier.SMALL and third == first, third.as_dict())
    check("measure() was NEVER called again — not two switches, not a loop",
          calls["n"] == 1, calls["n"])
    check("on_switch never fired again (no new switch happened)",
          len(switches) == 1, switches)

    print("\n\033[1m2. a second boot reads the persisted tier without "
          "re-measuring\033[0m")

    # "Second boot" is modelled the way every other local.json consumer in
    # this codebase is tested: a fresh read against the same VORI_HOME, no
    # module-level cache to reset — tier.py keeps none, on purpose.
    reread = tier.read()
    check("the persisted tier survives an independent read()",
          reread is not None and reread.tier == tier.SMALL, reread)

    def boom():
        raise AssertionError("measure() must not be called on an "
                             "unchanged, already-decided machine")

    again = tier.run(NON_MAC.target, False, boom)
    check("run() on an ordinary boot never calls measure at all",
          again.tier == tier.SMALL, again.as_dict())

    print("\n\033[1m3. a Mac session never tiers, whatever the pass "
          "reports\033[0m")

    fresh_home()
    mac_calls = {"n": 0}

    def mac_measure_2_5():
        mac_calls["n"] += 1
        return fixture_pass(MAC, 2.5)

    mac_first = tier.run(MAC.target, True, mac_measure_2_5)
    check("2.5s on a darwin target still comes back turbo",
          mac_first.tier == tier.TURBO, mac_first.as_dict())
    check("...for the Mac-exempt reason, not 'measured'",
          mac_first.reason == tier.REASON_MAC_EXEMPT, mac_first.reason)
    check("the fixture really did report 2.5s (the exemption looked and "
          "ignored it, rather than never measuring)",
          mac_first.measured_s is not None and mac_first.measured_s >= 2.4,
          mac_first.measured_s)

    mac_again = tier.run(MAC.target, True, mac_measure_2_5, requested=True)
    check("asking again (an explicit re-measure) still exempts the Mac",
          mac_again.tier == tier.TURBO
          and mac_again.reason == tier.REASON_MAC_EXEMPT, mac_again.as_dict())
    check("decide() alone agrees, with no I/O at all",
          tier.decide(MAC.target, True, 2.5,
                     trigger=tier.TRIGGER_USER_REQUESTED).tier == tier.TURBO,
          None)

    print("\n\033[1m4. the gate, in isolation\033[0m")

    fresh_home()
    check("should_measure: nothing persisted yet is TRIGGER_FIRST_BOOT",
          tier.should_measure(NON_MAC.target, False) == tier.TRIGGER_FIRST_BOOT,
          None)
    check("read(): nothing persisted yet is None",
          tier.read() is None, tier.read())

    tier.run(NON_MAC.target, False, lambda: 0.3)   # establishes turbo, unaccelerated
    check("should_measure: an ordinary boot, nothing changed, is None",
          tier.should_measure(NON_MAC.target, False) is None, None)
    check("should_measure: the accelerated component newly appearing fires",
          tier.should_measure(NON_MAC.target, True)
          == tier.TRIGGER_ACCELERATOR_APPEARED, None)
    check("should_measure: an explicit ask always wins",
          tier.should_measure(NON_MAC.target, False, requested=True)
          == tier.TRIGGER_USER_REQUESTED, None)
    check("decide(): a pass under the ceiling is turbo",
          tier.decide("linux-x64", False, 1.0,
                     trigger=tier.TRIGGER_FIRST_BOOT).tier == tier.TURBO,
          None)
    check("decide(): no measurement at all is turbo, with its own reason",
          tier.decide("linux-x64", False, None,
                     trigger=tier.TRIGGER_FIRST_BOOT).reason
          == tier.REASON_NO_MEASUREMENT, None)

    print("\n\033[1m5. run_from_report() and remeasure_async()\033[0m")

    fresh_home()

    class FakeRoleRow:
        def __init__(self, measured_s, absent=""):
            self.measured_s = measured_s
            self.absent = absent

    class FakeReport:
        def __init__(self, target, accelerated, measured_s):
            self.target = target
            self.accelerated = accelerated
            self.roles = {roles.STT: FakeRoleRow(measured_s)}

    from_report = tier.run_from_report(FakeReport(NON_MAC.target, False, 2.5))
    check("run_from_report() reads the STT row's measured_s, no re-warm",
          from_report.tier == tier.SMALL
          and from_report.reason == tier.REASON_MEASURED,
          from_report.as_dict())

    stt_role_name = roles.STT   # class-body scoping can't see `roles` once
                                # the class defines its own `roles` attribute

    class AbsentReport:
        target = NON_MAC.target
        accelerated = False
        roles = {stt_role_name: FakeRoleRow(None, absent="disabled")}

    fresh_home()
    absent_report = tier.run_from_report(AbsentReport())
    check("an absent STT row decides with no measurement, not a crash",
          absent_report.reason == tier.REASON_NO_MEASUREMENT,
          absent_report.as_dict())

    fresh_home()
    # remeasure_async() walks the REAL global selector (`select.choose`,
    # no kwargs — the process-wide cache), not the test's off-cache form
    # used above. Force the fixture through the normal override so this
    # never touches mlx-whisper or downloads anything.
    os.environ["VORI_BACKENDS"] = "stt=fixture"
    os.environ["VORI_FIXTURE_STT_DELAY"] = "0.1"
    select.reset()
    check("status() starts idle", tier.status()["running"] is False, tier.status())
    ok, note = tier.remeasure_async()
    check("remeasure_async() hands off and returns immediately",
          ok is True and isinstance(note, str), (ok, note))
    ok2, note2 = tier.remeasure_async()
    # A race is possible (the daemon thread may finish before this second
    # call lands), so this only asserts the *shape* of the guard rather
    # than timing: either it refused because one was already running, or
    # the first had already finished and this started a second — either
    # way `ok2` must be a bool and never raise.
    check("a second call while the first is (probably) still in flight "
          "returns a clean (bool, str), never raises",
          isinstance(ok2, bool) and isinstance(note2, str), (ok2, note2))
    deadline = time.time() + 10
    while tier.status()["running"] and time.time() < deadline:
        time.sleep(0.05)
    check("the daemon thread finishes and clears the running flag",
          tier.status()["running"] is False, tier.status())
    settled = tier.read()
    check("remeasure_async() persisted a real decision",
          settled is not None and settled.trigger == tier.TRIGGER_USER_REQUESTED,
          settled)
    os.environ.pop("VORI_BACKENDS", None)
    os.environ.pop("VORI_FIXTURE_STT_DELAY", None)
    select.reset()

    print("\n\033[1m6. red-proof\033[0m")

    real_decide = tier.decide

    def leaky_decide(target, accelerated, pass_s, *, trigger):
        # A Mac branch that looks at the pass anyway — exactly the bug the
        # module docstring's "unconditional" claim exists to rule out.
        if target.startswith("darwin-"):
            small = pass_s is not None and pass_s > roles.ASR_PASS_CEILING_S
            return tier.TierState(
                tier=tier.SMALL if small else tier.TURBO,
                reason=tier.REASON_MEASURED, target=target,
                accelerated=accelerated, measured_s=pass_s, measured_at=0.0,
                trigger=trigger)
        return real_decide(target, accelerated, pass_s, trigger=trigger)

    def _mac_exempt_holds() -> bool:
        return tier.decide("darwin-arm64", True, 2.5,
                           trigger=tier.TRIGGER_USER_REQUESTED).tier == tier.TURBO

    red_proof(
        "the Mac exemption is unconditional",
        holds=_mac_exempt_holds,
        break_it=lambda: setattr(tier, "decide", leaky_decide),
        fix_it=lambda: setattr(tier, "decide", real_decide),
    )

    real_should_measure = tier.should_measure

    def leaky_should_measure(target, accelerated, *, requested=False):
        # A boot-time heuristic sneaking in as a fourth trigger — the exact
        # shape "if it looks slow" or a timer would take.
        return tier.TRIGGER_FIRST_BOOT

    fresh_home()
    tier.run(NON_MAC.target, False, lambda: 0.3)   # one persisted decision

    def _gate_holds() -> bool:
        return tier.should_measure(NON_MAC.target, False) is None

    red_proof(
        "an ordinary boot never re-measures (the gate has no fourth "
        "trigger)",
        holds=_gate_holds,
        break_it=lambda: setattr(tier, "should_measure", leaky_should_measure),
        fix_it=lambda: setattr(tier, "should_measure", real_should_measure),
    )

    # -- W05: the tier record stays a fact about the CPU -------------------
    print("\nW05 — an accelerated STT row never writes the tier")
    from vori.inference import weights
    from vori.inference.backends import stt_ct2

    class _Row:
        def __init__(self, backend, tier_, device, s_):
            self.backend, self.tier, self.device = backend, tier_, device
            self.measured_s, self.absent, self.ladder = s_, "", None

    class _Rep:
        def __init__(self, row, target="windows-x64", accelerated=True):
            self.target, self.accelerated = target, accelerated
            self.roles = {roles.STT: row}

    fresh_home()
    tier.run("windows-x64", False, lambda: 3.1, backend="ct2",
             measured_tier="turbo")
    from vori.storage import paths as _paths
    before_bytes = _paths.local_json().read_bytes()
    gpu_row = _Row("whisper_dml", "turbo", "gpu", 0.3)
    got = tier.run_from_report(_Rep(gpu_row))
    check("persisted small on ct2, then a GPU row: local.json byte-identical",
          _paths.local_json().read_bytes() == before_bytes)
    check("...the state handed back is the persisted one", got.tier == "small",
          repr(got))
    check("...stt_ct2._resolve_tier() still answers small",
          stt_ct2._resolve_tier() == "small", stt_ct2._resolve_tier())
    check("...and weights._ct2_tier() still answers small",
          weights._ct2_tier() == "small", weights._ct2_tier())
    check("a CUDA row (the Linux track) is held the same way",
          tier.run_from_report(_Rep(_Row("ct2_cuda", "turbo", "cuda", 0.2),
                                    target="linux-x64")).tier == "small"
          and _paths.local_json().read_bytes() == before_bytes)

    fresh_home()
    got = tier.run_from_report(_Rep(gpu_row))
    check("no persisted state and a GPU row: the no-measurement default, "
          "nothing written",
          got.reason == tier.REASON_NO_MEASUREMENT and tier.read() is None,
          repr(got))

    fresh_home()
    cpu_row = _Row("ct2", "turbo", "cpu", 3.1)
    got = tier.run_from_report(_Rep(cpu_row, accelerated=False))
    check("a CPU row behaves exactly as before: measured and persisted",
          got.tier == "small" and tier.read() is not None
          and tier.read().tier == "small", repr(got))

    fresh_home()
    mac_row = _Row("mlx_whisper", "turbo", "apple", 0.4)
    got = tier.run_from_report(_Rep(mac_row, target="darwin-arm64"))
    check("the Mac's mlx row ('apple') still persists its exemption",
          got.reason == tier.REASON_MAC_EXEMPT and tier.read() is not None,
          repr(got))

    real_is_acc = roles.is_accelerated
    fresh_home()
    tier.run("windows-x64", False, lambda: 3.1, backend="ct2",
             measured_tier="turbo")

    def _gpu_row_leaves_small() -> bool:
        tier.run_from_report(_Rep(_Row("whisper_dml", "turbo", "gpu", 0.3)))
        st = tier.read()
        ok = st is not None and st.tier == "small"
        tier.run("windows-x64", False, lambda: 3.1, backend="ct2",
                 measured_tier="turbo", requested=True)
        return ok

    red_proof(
        "a GPU row cannot overwrite the CPU tier (without the guard it "
        "writes turbo)",
        holds=_gpu_row_leaves_small,
        break_it=lambda: setattr(roles, "is_accelerated", lambda b: False),
        fix_it=lambda: setattr(roles, "is_accelerated", real_is_acc),
    )

    # Settings › Re-measure while the GPU serves: no pass, no write.
    fresh_home()
    tier.run("windows-x64", False, lambda: 3.1, backend="ct2",
             measured_tier="turbo")
    before_bytes = _paths.local_json().read_bytes()
    calls = []
    real_live, real_measure = tier._live_backend, tier._measure_live
    from vori.state import machinepen
    real_note = machinepen.note_model_tier
    tier._live_backend = lambda: type("Live", (), {"device": "gpu",
                                                   "id": "whisper_dml"})()
    tier._measure_live = lambda: calls.append(1) or 0.3
    machinepen.note_model_tier = lambda d: None
    try:
        started, _ = tier.remeasure_async()
        deadline = time.time() + 5
        while tier.status()["running"] and time.time() < deadline:
            time.sleep(0.02)
    finally:
        tier._live_backend, tier._measure_live = real_live, real_measure
        machinepen.note_model_tier = real_note
    check("Re-measure with a GPU backend serving takes no pass and writes "
          "nothing", started and not calls
          and _paths.local_json().read_bytes() == before_bytes, repr(calls))

    select.reset()
    check("status() says the CPU serves when nothing is selected",
          tier.status().get("serving") == "cpu", repr(tier.status()))

    print()
    if not all(_results):
        print(f"{_results.count(False)} failure(s)")
        return 1
    print("all good")
    return 0


if __name__ == "__main__":
    sys.exit(main())
