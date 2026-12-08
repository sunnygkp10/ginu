#!/usr/bin/env python3
"""T1.9/T2.10 — `vori/inference/report.py`: the frozen start-up report, and
its landing in `MachineSlice.roles`/`MachineSlice.services` (design §2.10,
§2.11, FR-8, FR-13, FR-27, FR-33).

The done conditions this file exists to prove, all runnable on this Mac
with no corpus and no other hardware:

  1. A session's report names all seven roles, each with a measured pass
     against its budget where the role has one — the fixture backend
     stands in for the real models so this runs in well under a second
     instead of loading Whisper/Kokoro/mlx_lm.
  2. `VORI_BACKENDS=addressing=none` renders `absent: addressing` in the
     panel lines, and the addressing row's `as_dict()` is `{"absent":
     "…"}` — no backend field a Settings row could mistake for a live one.
  3. (T2.10) A Mac session's report shows all eight platform services,
     each present service printing as a bare id and each absent one as
     `{"absent": "<reason>"}` — audio's shape is richer (§2.11) and its own
     section below proves it field by field, against a fixture
     `AudioDevice` rather than this machine's real, possibly-flaky one.
  4. (T2.10) A simulated Windows target renders `terminal` as
     `{"absent": "not available on Windows in this release"}` — disabled,
     with its own reason, not a generic "no implementation" wrapper.
  5. (T2.10 closing T2.9's third clause) When a real audio candidate is
     tried and fails its self-check, the entry carries T2.9's declared
     fallback sentence verbatim — the same one `MachineSlice.audio_health`
     and the Settings row already show — not the selector's more technical
     `nothing_worked()` reason.
  6. `MachineSlice` tolerates a payload with no `roles`/`services` key at
     all — the old-backend rule (CLAUDE.md, project rules) — proved at
     `from_json`, which is what a client actually receives from an older
     backend that never had this row.

§8 is the red-proof:
several of the assertions above are broken on purpose, shown to fail with a
real traceback, and restored.

Run:  python scripts/test_inference_report.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail:
        print(f"        {detail}")


def red_proof(name: str, holds, break_it, fix_it) -> None:
    """Assert `holds()` is true, goes false when broken on purpose, and is
    true again once restored — same pattern as
    scripts/test_inference_select.py and scripts/test_asr_budget.py."""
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


FIXTURE_ALL = ",".join(f"{r}=fixture" for r in
                       ("stt", "tts", "vad", "turn", "addressing",
                        "fingerprint", "embedding"))


def unbuilt_audio_selection():
    """An audio selection whose only candidate is not in the tree.

    Every real target's audio row is built as of T4.6 — Mac, Windows and now
    Linux — so "an unbuilt audio target" can no longer be pointed at a real
    row. It is still a state `report._audio_value` must render correctly:
    `import_implementation` produces `"not built yet (<path>)"` for a module
    that was never written, and T2.9's live-machine fallback sentence must
    not be substituted for it, because nothing ever opened a device.

    A fixture row rather than a real one is the honest home for that claim.
    It also makes the assertion independent of which target happens to be
    unfinished this month, which is what let the previous version of this
    check quietly lose its subject when T4.6 landed.
    """
    from vori.platform import select as platform_select
    from vori.platform import services as platform_services

    table = {platform_services.AUDIO: {
        "fixture-unbuilt": (
            platform_select.Candidate("never_written",
                                      "linux.audio_never_written"),
        ),
    }}
    return platform_select.choose(platform_services.AUDIO, table=table,
                                  target="fixture-unbuilt")


def _fake_drm(cards: dict) -> str:
    """A fake `/sys/class/drm`: `{"card0": (vendor, device) | "unreadable"}`.
    Connector entries are added beside every card, as the kernel does."""
    import os
    import tempfile
    from pathlib import Path

    root = Path(tempfile.mkdtemp(prefix="vori-drm-"))
    for name, ids in cards.items():
        dev = root / f"pci-{name}"
        dev.mkdir()
        (root / name).mkdir()
        os.symlink(dev, root / name / "device")
        (root / f"{name}-HDMI-A-1").mkdir()
        if ids == "unreadable":
            (dev / "vendor").mkdir()            # a directory: open() fails
            continue
        (dev / "vendor").write_text(f"0x{ids[0]:04x}\n")
        (dev / "device").write_text(f"0x{ids[1]:04x}\n")
    return str(root)


def _linux_section(report, roles) -> None:
    """Linux plan L26 — name the GPU the user has, even when it cannot be
    used. Fake sysfs trees, read through the real report."""
    from vori.inference.backends import _linux_gpu as lg

    print("\n\033[1m9a. Linux: the cards sysfs lists (L26)\033[0m")
    x64 = roles.Hardware(os="linux", arch="x64", cpu_cores=8, gpu=roles.GPU_NONE)
    arm = roles.Hardware(os="linux", arch="arm64", cpu_cores=4,
                         gpu=roles.GPU_NONE)
    real_root = lg.DRM_ROOT

    def line(tree, hw=x64):
        lg.DRM_ROOT = tree
        try:
            return report._machine(hw).get("gpu")
        finally:
            lg.DRM_ROOT = real_root

    amd = _fake_drm({"card0": (0x1002, 0x73BF)})
    check("AMD: names it and says there is no accelerated speech for it",
          line(amd) == "none (AMD Radeon found; Ginu has no accelerated "
                       "speech for it on Linux yet)", line(amd))
    intel = _fake_drm({"card0": (0x8086, 0x46A6)})
    check("Intel: the same sentence", line(intel) == "none (Intel found; Ginu "
          "has no accelerated speech for it on Linux yet)", line(intel))
    nv = _fake_drm({"card0": (0x10DE, 0x1EB8)})
    check("NVIDIA on x64 before any probe: named, not yet checked",
          line(nv) == "none (NVIDIA found; GPU speech has not checked the "
                      "NVIDIA card)", line(nv))
    check("NVIDIA on arm64: no speech path there, said so",
          line(nv, arm) == "none (NVIDIA found; Ginu has no accelerated "
                           "speech for it on Linux yet)", line(nv, arm))
    two = _fake_drm({"card0": (0x8086, 0x46A6), "card1": (0x1002, 0x73BF)})
    check("two cards: both named, 'them'", line(two) == "none (Intel and AMD "
          "Radeon found; Ginu has no accelerated speech for them on Linux "
          "yet)", line(two))
    hybrid = _fake_drm({"card0": (0x8086, 0x46A6), "card1": (0x10DE, 0x2236)})
    check("Intel + NVIDIA laptop: both named, the NVIDIA card not yet checked",
          line(hybrid) == "none (Intel and NVIDIA found; GPU speech has not "
                          "checked the NVIDIA card)", line(hybrid))
    check("...and the NVIDIA fingerprint reads only the NVIDIA card",
          lg.nvidia_fingerprint(hybrid) == "10de:2236",
          lg.nvidia_fingerprint(hybrid))
    vm = _fake_drm({"card0": (0x1AF4, 0x1050)})
    check("a VM's virtio adapter: none (virtual display adapter only)",
          line(vm) == "none (virtual display adapter only)", line(vm))
    empty = _fake_drm({})
    check("no cards: gpu: none", line(empty) == "none", line(empty))
    check("no sysfs at all: gpu: none",
          line("/nonexistent/drm") == "none", line("/nonexistent/drm"))
    bad = _fake_drm({"card0": "unreadable"})
    check("an unreadable vendor file: gpu: none, nothing raised",
          line(bad) == "none", line(bad))
    mixed = _fake_drm({"card0": "unreadable", "card1": (0x1002, 0x73BF)})
    check("one unreadable card beside a readable one: the readable one named",
          line(mixed).startswith("none (AMD Radeon found"), line(mixed))
    check("connector entries are not cards",
          [c.node for c in lg.cards(two)] == ["card0", "card1"],
          [c.node for c in lg.cards(two)])
    from vori.inference.backends import _accel
    real_describe = _accel.describe

    def with_verdict(tree, desc):
        _accel.describe = lambda target=None: desc
        try:
            return line(tree)
        finally:
            _accel.describe = real_describe

    no_drv = {"provider": "cuda", "ok": False, "why": "no NVIDIA driver"}
    check("a failed CUDA verdict on an AMD-only machine: still names the AMD "
          "card, not 'no NVIDIA driver'",
          with_verdict(amd, no_drv).startswith("none (AMD Radeon found"),
          with_verdict(amd, no_drv))
    check("...on an NVIDIA machine: the verdict's reason",
          with_verdict(nv, no_drv) == "none (no NVIDIA driver)",
          with_verdict(nv, no_drv))
    ok = {"provider": "cuda", "ok": True, "adapter": "Tesla T4", "why": ""}
    check("an ok CUDA verdict: gpu: cuda (<card>), even where sysfs is "
          "unreadable (a container)", with_verdict(nv, ok) == "cuda (Tesla T4)"
          and with_verdict(empty, ok) == "cuda (Tesla T4)",
          (with_verdict(nv, ok), with_verdict(empty, ok)))
    rep = report.Report(target="linux-x64", accelerated=False, roles={},
                        machine={"process_arch": "x64", "host_arch": "x64",
                                 "emulated": False, "cores": 8,
                                 "gpu": line(amd)})
    check("the panel shows it under the machine line",
          rep.panel_lines()[1].startswith("gpu: none (AMD Radeon found"),
          rep.panel_lines())


def _gpu_section(report, roles, select) -> None:
    """W15 — the report tells the truth about the GPU (F6)."""
    import textwrap
    from pathlib import Path

    from vori.inference import budget
    from vori.inference.backends import _accel

    print("\n\033[1m9. the GPU, as the verdicts and the selection say "
          "(W15)\033[0m")
    win = roles.Hardware(os="windows", arch="x64", cpu_cores=8,
                         gpu=roles.GPU_NONE)
    real_describe = _accel.describe

    def gpu_line(desc):
        _accel.describe = lambda target=None: desc
        try:
            return report._machine(win).get("gpu")
        finally:
            _accel.describe = real_describe

    check("a passed decode probe: gpu: dml (<adapter>)",
          gpu_line({"provider": "dml", "ok": True, "adapter": "NVIDIA T4",
                    "why": ""}) == "dml (NVIDIA T4)")
    check("a failed probe: gpu: none (<why>), so a Basic Display Adapter "
          "machine reads the reason",
          gpu_line({"provider": "dml", "ok": False, "adapter": "",
                    "why": "Microsoft Basic Render Driver only"})
          == "none (Microsoft Basic Render Driver only)")
    check("no probe yet: gpu: none",
          gpu_line({"provider": "dml", "ok": False, "adapter": "",
                    "why": ""}) == "none")
    hw = roles.Hardware(os="darwin", arch="arm64", cpu_cores=8,
                        gpu=roles.GPU_APPLE)
    check("darwin-arm64: no gpu field, so its report does not change",
          "gpu" not in report._machine(hw))
    _linux_section(report, roles)
    rep = report.Report(target="windows-x64", accelerated=True, roles={},
                        machine={"process_arch": "x64", "host_arch": "x64",
                                 "emulated": False, "cores": 8,
                                 "gpu": "dml (NVIDIA T4)"})
    check("the panel prints the gpu line under the machine line",
          rep.panel_lines()[1] == "gpu: dml (NVIDIA T4)", rep.panel_lines())

    on_gpu = report.RoleReport(role="stt", backend="whisper_dml", device="gpu",
                               tier="turbo", runtime="onnxruntime-dml 1.30.0",
                               adapter="NVIDIA T4")
    check("stt on the GPU: whisper_dml/turbo on <adapter>",
          report._role_line("stt", on_gpu).startswith(
              "stt: whisper_dml/turbo on NVIDIA T4 · onnxruntime-dml 1.30.0 gpu"),
          report._role_line("stt", on_gpu))
    fell = report.RoleReport(role="stt", backend="ct2", device="cpu",
                             tier="small.en",
                             tried_gpu="whisper_dml: warm-up timed out after 10 s")
    check("after a demotion: ct2/small.en (tried whisper_dml: <reason>)",
          report._role_line("stt", fell) == "stt: ct2/small.en (tried "
          "whisper_dml: warm-up timed out after 10 s) · cpu",
          report._role_line("stt", fell))
    plain = report.RoleReport(role="stt", backend="ct2", device="cpu")
    check("as_dict is additive: no adapter or tried_gpu keys when there is "
          "nothing to say", "adapter" not in plain.as_dict()
          and "tried_gpu" not in plain.as_dict())
    check("...and present when there is", on_gpu.as_dict().get("adapter")
          == "NVIDIA T4" and fell.as_dict().get("tried_gpu", "").startswith(
              "whisper_dml"))
    check("Report.as_dict has no notices key on a clean boot",
          "notices" not in rep.as_dict())

    # A real selection, demoted, through report.build.
    root = Path(tempfile.mkdtemp(prefix="vori-report-gpu-"))
    (root / "gpurep").mkdir()
    (root / "gpurep" / "__init__.py").write_text("")
    src = textwrap.dedent('''\
        from vori.inference import roles
        id = {id!r}
        role = roles.STT
        device = {device!r}

        class _S:
            id = {id!r}
            device = {device!r}
            tier = "turbo"
            adapter = {adapter!r}
            contract = roles.DecodeContract(fallback_temperature=None)
            def transcribe(self, audio, prompt):
                return "x"

        def available(hw):
            return roles.Availability.yes()

        def build():
            return _S()
        ''')
    (root / "gpurep" / "g.py").write_text(src.format(id="g", device="gpu",
                                                      adapter="NVIDIA T4"))
    (root / "gpurep" / "c.py").write_text(src.format(id="c", device="cpu",
                                                      adapter=""))
    sys.path.insert(0, str(root))
    table = {roles.STT: {win.target: (select.Candidate("g", "g", package="gpurep"),
                                      select.Candidate("c", "c", package="gpurep"))}}
    real_table = select.CANDIDATES
    saved_env = os.environ.pop("VORI_BACKENDS", None)
    try:
        select.reset()
        select.CANDIDATES, select._hardware = table, win
        sel = select.choose(roles.STT)
        wr = budget.WarmResult(measurements={}, cadence=budget.default_cadence())
        clean = report.build(selections={roles.STT: sel}, warm_result=wr,
                             platform_selections={})
        check("a clean GPU selection: the line names the adapter, no notice",
              clean.roles["stt"].adapter == "NVIDIA T4" and clean.notices == ()
              and not any("GPU failed" in ln for ln in clean.panel_lines()),
              clean.panel_lines())
        new = select.demote(roles.STT, "warm-up timed out after 10 s")
        rep2 = report.build(selections={roles.STT: new}, warm_result=wr,
                            platform_selections={})
        want = select.demotion_notice("stt", "warm-up timed out after 10 s", "c")
        check("a demoted selection: exactly one notice line, Ears' sentence",
              [ln for ln in rep2.panel_lines() if "GPU failed" in ln] == [want],
              rep2.panel_lines())
        check("...and the STT line says what it tried",
              rep2.roles["stt"].tried_gpu == "g: warm-up timed out after 10 s",
              rep2.roles["stt"])

        # report.build's own warm pass: a GPU that fails it does not take the
        # report down.
        select.reset()
        select.CANDIDATES, select._hardware = table, win
        sel = select.choose(roles.STT)
        sel.backend.transcribe = lambda a, p: (_ for _ in ()).throw(
            RuntimeError("device lost"))
        got = report.build(selections={roles.STT: sel}, platform_selections={})
        check("report.build survives a GPU failing its warm pass: the row is "
              "there, unmeasured", got.roles["stt"].measured_s is None
              and got.roles["stt"].backend == "g")
    finally:
        select.CANDIDATES = real_table
        select.reset()
        if saved_env is not None:
            os.environ["VORI_BACKENDS"] = saved_env

    real_gpu = _accel.gpu
    try:
        _accel.gpu = lambda target=None: roles.GPU_DML
        check("select._gpu passes GPU_DML through",
              select._gpu("windows", "x64") == roles.GPU_DML)
        _accel.gpu = lambda target=None: (_ for _ in ()).throw(OSError("x"))
        check("...and is GPU_NONE when the module raises",
              select._gpu("windows", "x64") == roles.GPU_NONE)
    finally:
        _accel.gpu = real_gpu


def main() -> int:
    home = tempfile.mkdtemp(prefix="vori-test-inference-report-")
    os.environ["VORI_HOME"] = home
    os.environ["VORI_BACKENDS"] = FIXTURE_ALL

    from vori.capability import Absent, Selection, Tried
    from vori.inference import report, roles, select
    from vori.platform import audio as platform_audio
    from vori.platform import select as platform_select
    from vori.platform import services as platform_services

    print("\n\033[1m1. a Mac session's report names all seven roles\033[0m")

    select.reset()
    platform_select.reset()
    rpt = report.build()

    check("target and accelerated are the probed machine's, not a guess",
          rpt.target == select.probe().target, rpt.target)
    check("every one of the seven roles has a row",
          set(rpt.roles) == set(roles.ROLES), sorted(rpt.roles))
    for role in roles.ROLES:
        rr = rpt.roles[role]
        b = roles.budget_for(role)
        if b.seconds is None:
            check(f"{role} (unbudgeted): backend present, no measured_s",
                  not rr.absent and rr.backend == "fixture"
                  and "measured_s" not in rr.as_dict(), rr.as_dict())
        else:
            check(f"{role}: measured against its budget",
                  not rr.absent and rr.measured_s is not None
                  and rr.budget_s == b.seconds and rr.met is True,
                  rr.as_dict())
    check("services carries all eight platform services, not {}",
          set(rpt.services) == set(platform_services.SERVICES), sorted(rpt.services))
    non_audio = {s: v for s, v in rpt.services.items() if s != platform_services.AUDIO}
    # On a Mac every one resolves to an implementation. Elsewhere a service
    # whose tool is simply not installed (no systemd-inhibit, no pactl on a
    # bare CI image) is reported absent *with its reason* -- still a stated
    # answer, which is what the report is for.
    check("every non-audio service resolves to an implementation string, or "
          "says why it is absent",
          all(isinstance(v, str)
              or (sys.platform != "darwin" and isinstance(v, dict)
                  and v.get("absent"))
              for v in non_audio.values()), non_audio)
    check("as_dict()'s services matches .services exactly",
          rpt.as_dict()["services"] == dict(rpt.services), rpt.as_dict()["services"])

    print("\n\033[1m2. VORI_BACKENDS=addressing=none\033[0m")

    os.environ["VORI_BACKENDS"] = FIXTURE_ALL.replace(
        "addressing=fixture", "addressing=none")
    select.reset()
    rpt_absent = report.build()

    check("addressing reads absent, with the override's reason",
          rpt_absent.roles["addressing"].absent == "disabled by configuration",
          rpt_absent.roles["addressing"].absent)
    check("...and as_dict() carries no backend field at all",
          rpt_absent.roles["addressing"].as_dict()
          == {"absent": "disabled by configuration"},
          rpt_absent.roles["addressing"].as_dict())
    check("absent_roles() names exactly addressing",
          rpt_absent.absent_roles() == ["addressing"],
          rpt_absent.absent_roles())
    check("the startup panel's line reads 'absent: addressing'",
          "absent: addressing" in rpt_absent.panel_lines(),
          rpt_absent.panel_lines())

    print("\n\033[1m3. platform services (T2.10) — a simulated Windows "
          "target\033[0m")

    win_sels = platform_select.choose_all(target="windows-x64")

    check("terminal reads its own declared sentence, not a generic wrapper",
          report._service_value(win_sels[platform_services.TERMINAL])
          == {"absent": "not available on Windows in this release"},
          report._service_value(win_sels[platform_services.TERMINAL]))
    check("a service refused for a platform reason still carries it plainly",
          report._service_value(win_sels[platform_services.KEEP_AWAKE])
          == {"absent": f"windows.keepawake only runs on Windows (this is {sys.platform})"},
          report._service_value(win_sels[platform_services.KEEP_AWAKE]))
    win_audio = report._audio_value(win_sels[platform_services.AUDIO])
    # Windows audio used to be an unbuilt row and this check read "not built
    # yet". `windows/audio_comms.py` and `audio_apm.py` now exist, so on a
    # Mac they are reached, refused for a platform reason, and the entry is
    # absent for a reason that names neither an unbuilt module nor a
    # measurement — the target is simulated and no stream was ever opened.
    check("windows audio is now a built row: neither candidate reads as "
          "'not built yet'",
          "absent" in win_audio
          and "not built yet" not in win_audio["absent"],
          win_audio)
    check("candidates_tried still names both Windows audio candidates",
          win_audio["candidates_tried"] == ["wasapi_comms", "wasapi_apm"],
          win_audio["candidates_tried"])

    lin_audio = report._audio_value(
        platform_select.choose(platform_services.AUDIO, target="linux-x64"))
    check("linux audio is a built row too: neither candidate reads as "
          "'not built yet'",
          "absent" in lin_audio
          and "not built yet" not in lin_audio["absent"], lin_audio)
    check("candidates_tried names both Linux audio candidates",
          lin_audio["candidates_tried"] == ["pipewire_echocancel",
                                            "pipewire_apm"],
          lin_audio["candidates_tried"])

    # **There is no unbuilt audio target left.** T4.6 wrote the Linux pair,
    # which was the last one, so the "never invent a measurement" claim this
    # pair and the red-proof below exist for has no real target to stand on
    # any more — and a claim with no subject silently stops being checked.
    # It is rehomed onto a fixture row rather than deleted: the distinction
    # `_live_candidate_failed` draws is about a *reason*, not about which
    # operating system is missing an implementation this month, and it will
    # outlive every target's build state.
    #
    # Note what this still exposes, and what the task report records as a
    # follow-up: `_live_candidate_failed` reads any reason that is not "not
    # built yet" as a live self-check failure, so a candidate refused by
    # `available()` — as all four Windows and Linux ones are on this Mac —
    # gets T2.9's fallback sentence despite never having opened a device.
    # The distinction its own docstring draws is not one `Tried` carries.
    unbuilt_audio = report._audio_value(unbuilt_audio_selection())
    check("an unbuilt audio target is absent with the selector's technical "
          "reason, not T2.9's live-machine fallback sentence",
          "absent" in unbuilt_audio
          and unbuilt_audio["absent"] != platform_audio.FALLBACK_MESSAGE
          and "not built yet" in unbuilt_audio["absent"],
          unbuilt_audio)

    print("\n\033[1m4. the audio entry (T2.10, §2.11) — fixture "
          "AudioDevice, present\033[0m")

    class FixtureAudioDevice:
        id = "fixture_audio"

        def __init__(self, cancellation):
            self.capabilities = platform_audio.AudioCapabilities(
                duplex=True, cancels=True, can_bypass=True,
                half_duplex_while_rendering=False)
            self._cancellation = cancellation

        def opened(self):
            return "mic-1", "speaker-1"

        def cancellation(self):
            return self._cancellation

        def latency(self):
            return platform_audio.AudioLatency(capture_ms=8.0, playback_queue_ms=12.0)

    present_sel = Selection(
        platform_services.AUDIO, FixtureAudioDevice(
            platform_audio.Cancellation("active", erle_db=21.4)),
        name="fixture_audio", id="fixture_audio",
        tried=(Tried("fixture_audio"),))
    present = report._audio_value(present_sel)

    check("implementation and candidates_tried",
          present["implementation"] == "fixture_audio"
          and present["candidates_tried"] == ["fixture_audio"], present)
    check("duplex / half_duplex_while_rendering read off capabilities",
          present["duplex"] is True and present["half_duplex_while_rendering"] is False,
          present)
    check("input / output read off opened(), not resolved here",
          present["input"] == "mic-1" and present["output"] == "speaker-1", present)
    check("cancellation is the four-state string, never a boolean",
          present["cancellation"] == "active" and isinstance(present["cancellation"], str),
          present)
    check("verdict carries the measured erle_db, not invented text",
          present["verdict"] == "erle +21.4 dB", present["verdict"])
    check("round_trip_ms sums capture_ms and playback_queue_ms",
          present["round_trip_ms"] == 20.0, present["round_trip_ms"])
    check("bypass_supported reads capabilities.can_bypass",
          present["bypass_supported"] is True, present)

    print("\n\033[1m5. the audio entry — a real candidate that failed its "
          "self-check (closes T2.9's third clause)\033[0m")

    failed_sel = Selection(
        platform_services.AUDIO,
        Absent(platform_services.AUDIO, "did not come up (retried once)"),
        tried=(Tried("fixture_audio", "did not come up (retried once)"),))
    failed = report._audio_value(failed_sel)

    check("a live candidate that failed self-check gets T2.9's exact "
          "declared sentence, not the selector's technical reason",
          failed == {"absent": platform_audio.FALLBACK_MESSAGE,
                     "candidates_tried": ["fixture_audio"]},
          failed)

    unverified_sel = Selection(
        platform_services.AUDIO, FixtureAudioDevice(
            platform_audio.Cancellation("unverified", "this helper has not "
                                        "been self-checked yet")),
        name="fixture_audio", id="fixture_audio",
        tried=(Tried("fixture_audio"),))
    unverified = report._audio_value(unverified_sel)
    check("unverified reads as its own state (with its reason folded in, "
          "same as Cancellation.__str__), and verdict carries the reason",
          unverified["cancellation"]
          == "unverified (this helper has not been self-checked yet)"
          and unverified["verdict"] == "this helper has not been self-checked yet",
          unverified)

    print("\n\033[1m6. panel_lines() and MachineSlice.services — landing, "
          "additive\033[0m")

    plat_sels = dict(win_sels)
    plat_sels[platform_services.AUDIO] = present_sel
    built = report.build(selections=select.choose_all(), platform_selections=plat_sels)
    check("panel_lines() names the audio line, not folded into 'absent: …'",
          "audio: fixture_audio (active)" in built.panel_lines(), built.panel_lines())
    check("...and the absent terminal service stays out of the roles' "
          "'absent: …' line — that line is roles only",
          not any(line.startswith("absent:") and "terminal" in line
                  for line in built.panel_lines()),
          built.panel_lines())

    from vori.state import machinepen, runtime, schema

    runtime.reset()
    machinepen.reset_for_tests()
    rt = runtime.get()
    machinepen.note_report(rpt.roles_as_dict(), rpt.services)
    data, _ = rt.snapshot("machine")
    check("note_report() writes the roles block into the machine slice",
          data["roles"]["stt"]["backend"] == "fixture", data.get("roles"))
    check("...and services, carrying every platform service through",
          data["services"] == rpt.services, data.get("services"))

    print("\n\033[1m7. the old-backend rule: no 'roles'/'services' key at "
          "all\033[0m")

    payload = schema.to_json(schema.MachineSlice())
    del payload["roles"]
    del payload["services"]
    check("to_json's default payload can lose the keys entirely and "
          "from_json still builds a slice (this is what an OLDER "
          "backend's payload looks like to a NEW client)",
          "roles" not in payload and "services" not in payload, payload)
    restored = schema.from_json(schema.MachineSlice, payload)
    check("...and the rebuilt slice defaults both to {} rather than raising",
          restored.roles == {} and restored.services == {},
          (restored.roles, restored.services))

    print("\n\033[1m8. red-proof\033[0m")

    real_as_dict = report.RoleReport.as_dict

    def leaky_as_dict(self):
        # An absent role's as_dict() that still carries a backend field —
        # exactly the shape a Settings row could misread as "present".
        if self.absent:
            return {"absent": self.absent, "backend": self.backend}
        return real_as_dict(self)

    def _absent_shape_holds() -> bool:
        return report.RoleReport(role="addressing", absent="x").as_dict() \
            == {"absent": "x"}

    red_proof(
        "an absent role's as_dict() carries no backend field",
        holds=_absent_shape_holds,
        break_it=lambda: setattr(report.RoleReport, "as_dict", leaky_as_dict),
        fix_it=lambda: setattr(report.RoleReport, "as_dict", real_as_dict),
    )

    def leaky_embedding_dict(self):
        d = real_as_dict(self)
        if self.role == roles.EMBEDDING and not self.absent:
            d.setdefault("measured_s", 0.0)   # a vacuous number, printed anyway
        return d

    def _embedding_omits_measured_holds() -> bool:
        select.reset()
        os.environ["VORI_BACKENDS"] = FIXTURE_ALL
        return "measured_s" not in report.build().roles[roles.EMBEDDING].as_dict()

    red_proof(
        "an unbudgeted role (embedding) prints no measured_s",
        holds=_embedding_omits_measured_holds,
        break_it=lambda: setattr(report.RoleReport, "as_dict", leaky_embedding_dict),
        fix_it=lambda: setattr(report.RoleReport, "as_dict", real_as_dict),
    )

    real_audio_value = report._audio_value

    def faked_fallback(sel):
        # A service report a value nothing measured: fabricate FALLBACK_MESSAGE
        # for a candidate the selector never actually tried.
        d = real_audio_value(sel)
        if "absent" in d:
            d["absent"] = platform_audio.FALLBACK_MESSAGE
        return d

    def _unbuilt_audio_stays_technical_holds() -> bool:
        # The fixture row, not a real target: T4.6 built the last unbuilt
        # audio target, so a real one would make this hold vacuously — see
        # `unbuilt_audio_selection`.
        v = report._audio_value(unbuilt_audio_selection())
        return "absent" in v and v["absent"] != platform_audio.FALLBACK_MESSAGE

    red_proof(
        "an unbuilt target's audio entry never claims T2.9's live-machine "
        "fallback sentence",
        holds=_unbuilt_audio_stays_technical_holds,
        break_it=lambda: setattr(report, "_audio_value", faked_fallback),
        fix_it=lambda: setattr(report, "_audio_value", real_audio_value),
    )

    real_str_cancellation = platform_audio.Cancellation.__str__

    def coerced_to_bool(self):
        # The Windows row rendering enabled when it should not: collapse the
        # four-state cancellation string down to a bare "on"/"off" — exactly
        # the boolean-coercion the row explicitly forbids.
        return "on" if self.state == "active" else "off"

    def _cancellation_is_four_state_holds() -> bool:
        v = report._audio_value(present_sel)
        return v["cancellation"] in ("active", "inactive", "unverified") \
            or v["cancellation"].startswith("absent")

    red_proof(
        "cancellation is never coerced to a boolean-shaped string",
        holds=_cancellation_is_four_state_holds,
        break_it=lambda: setattr(platform_audio.Cancellation, "__str__", coerced_to_bool),
        fix_it=lambda: setattr(platform_audio.Cancellation, "__str__", real_str_cancellation),
    )

    _gpu_section(report, roles, select)

    select.reset()
    platform_select.reset()
    print()
    if not all(_results):
        print(f"{_results.count(False)} failure(s)")
        return 1
    print("all good")
    return 0


if __name__ == "__main__":
    sys.exit(main())
