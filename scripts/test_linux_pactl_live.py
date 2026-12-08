#!/usr/bin/env python3
"""L22 — the Linux device service against a REAL sound server.

Linux only, and only when asked (`GINU_LIVE_AUDIO=1`): it needs PipeWire (or
PulseAudio) with `pipewire-pulse`, and L07's rig for the virtual devices.
Anywhere else it prints SKIP and exits 0, so the offline suite stays green on
a Mac and on a CI box with no sound server.

The work runs in a **child process with a 60 s limit** so a wedged server
fails this test, not the runner. Steps, in order:

  1  list: the rig's two null sinks and its virtual microphone are offered
  2  hot-plug: loading a third null sink gives exactly one change in 3 s;
     moving the default gives one
  3  routing, once per variable family -- choose `ginu_spk_b`, play a tone
     through the plain output leg, and require energy on B's monitor and
     silence on A's. Run with `PULSE_SINK` alone, `PIPEWIRE_NODE` alone and
     both. Only "both" must pass; the other two are reported, because which
     ALSA plugin a desktop's `default` PCM goes through is assumption A10
     and this is the measurement that settles it (F8).
  4  server loss: kill `pipewire-pulse`; the listing becomes unsupported with
     a reason; restart it; the listing recovers

    GINU_LIVE_AUDIO=1 python3 scripts/linux_audio_rig.sh up   # first
    GINU_LIVE_AUDIO=1 python3 scripts/test_linux_pactl_live.py
    python3 scripts/test_linux_pactl_live.py --self-test      # anywhere; no audio

NOT RUN in the session that wrote it: there was no Linux machine. First real
run is L22 in the VM, then L35 under both ALSA plugins.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CHILD_LIMIT_S = 60
SETTLE_S = 3.0
TONE_HZ, TONE_S, RECORD_S = 440.0, 1.6, 1.4
#: Energy a monitor must carry to count as "heard", and how much quieter the
#: other sink must be. A 0.3-amplitude sine is ~0.21 RMS; silence is ~0.
HEARD_RMS, SILENT_RATIO = 0.02, 0.1


# -- pure helpers (checked by --self-test, anywhere) -------------------------

def wav_rms(path: str) -> float:
    with wave.open(path, "rb") as w:
        raw = w.readframes(w.getnframes())
        width = w.getsampwidth()
    if not raw:
        return 0.0
    if width == 2:
        import array
        samples = array.array("h", raw)
        scale = 32768.0
    else:
        raise ValueError(f"unsupported sample width {width}")
    return math.sqrt(sum((s / scale) ** 2 for s in samples) / len(samples))


def routed_to(rms_target: float, rms_other: float) -> tuple[bool, str]:
    if rms_target < HEARD_RMS:
        return False, f"nothing heard on the chosen sink (rms {rms_target:.4f})"
    if rms_other > rms_target * SILENT_RATIO:
        return False, f"the other sink heard it too (target {rms_target:.4f}, other {rms_other:.4f})"
    return True, f"target {rms_target:.4f}, other {rms_other:.4f}"


def self_test() -> int:
    import array
    tmp = tempfile.mkdtemp()

    def write(name, amp):
        path = os.path.join(tmp, name)
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(array.array("h", [int(amp * 32767 * math.sin(i / 7)) for i in range(16000)]).tobytes())
        return path
    loud, quiet = wav_rms(write("l.wav", 0.3)), wav_rms(write("q.wav", 0.0))
    assert 0.18 < loud < 0.24 and quiet == 0.0, (loud, quiet)
    assert routed_to(loud, quiet)[0]
    assert not routed_to(quiet, quiet)[0]
    assert not routed_to(loud, loud)[0]
    print("self-test ok")
    return 0


# -- the live run -------------------------------------------------------------

def sh(argv, limit=5.0) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=limit,
                          env=dict(os.environ, LC_ALL="C")).stdout.strip()


def wait_until(cond, timeout: float, step: float = 0.05) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


def child() -> int:
    os.environ["VORI_LINUX_LIST_VIRTUAL"] = "1"
    from vori.platform import legacy_audio_index as lai
    from vori.platform.linux import devices as d
    from vori.platform.linux import route_env
    from vori.platform.services import DeviceRef

    d._PICKER_READY = True
    results: dict[str, object] = {}
    failures: list[str] = []

    def must(name: str, ok: bool, detail: str = "") -> None:
        results[name] = {"ok": bool(ok), "detail": detail}
        print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f" -- {detail}" if detail else ""), flush=True)
        if not ok:
            failures.append(name)

    svc = d.LinuxDeviceChanges(d._RealPactl(), settle_s=0.3)

    # 1 -- list
    listing = svc.available()
    outs = {r.id for r in listing.outputs}
    ins = {r.id for r in listing.inputs}
    must("1 listing is supported", listing.supported, listing.why)
    must("1 the rig's two speakers are offered", {"ginu_spk_a", "ginu_spk_b"} <= outs, str(sorted(outs)))
    must("1 the virtual microphone is offered, no monitors", "ginu_mic" in ins
         and not any(i.endswith(".monitor") for i in ins | outs), str(sorted(ins)))

    # 2 -- hot-plug
    changes: list[float] = []
    svc.start(lambda: changes.append(time.monotonic()))
    time.sleep(0.5)
    changes.clear()
    module = sh(["pactl", "load-module", "module-null-sink", "sink_name=ginu_spk_c"])
    try:
        got = wait_until(lambda: len(changes) >= 1, SETTLE_S)
        time.sleep(0.8)
        must("2 loading a sink gives one change within 3 s", got and len(changes) == 1,
             f"{len(changes)} callbacks")
        must("2 ...and the new sink is listed", "ginu_spk_c" in {r.id for r in svc.available().outputs})
        changes.clear()
        sh(["pactl", "set-default-sink", "ginu_spk_b"])
        got = wait_until(lambda: len(changes) >= 1, SETTLE_S)
        time.sleep(0.8)
        must("2 moving the default gives one change", got and len(changes) == 1, f"{len(changes)} callbacks")
        must("2 ...and current() follows it", svc.current().output.id == "ginu_spk_b")
    finally:
        sh(["pactl", "unload-module", module])

    # 3 -- routing, per variable family
    import numpy as np
    sd = lai.import_sounddevice()

    def play_and_measure(label: str, keep) -> tuple[bool, str]:
        env = {k: v for k, v in route_env.route_environment(
            sink="ginu_spk_b", node="ginu_spk_b").items() if keep(k)}
        tmp = tempfile.mkdtemp()
        rec = {}
        for side in ("a", "b"):
            path = os.path.join(tmp, f"{side}.wav")
            rec[side] = (path, subprocess.Popen(
                ["parecord", f"--device=ginu_spk_{side}.monitor", "--rate=16000", "--channels=1",
                 "--format=s16le", "--file-format=wav", path],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(0.3)
        bridge = route_env.bridge_index(
            [dict(row, index=i) for i, row in enumerate(sd.query_devices())], "max_output_channels")
        if bridge is None:
            return False, "PortAudio lists no sound-server bridge"
        t = np.arange(int(24000 * TONE_S)) / 24000.0
        tone = (0.3 * np.sin(2 * math.pi * TONE_HZ * t)).astype("float32").reshape(-1, 1)
        with route_env.routed(env):
            stream = sd.OutputStream(samplerate=24000, channels=1, dtype="float32", device=bridge)
        with stream:
            stream.write(tone)
        time.sleep(max(0.0, RECORD_S - TONE_S) + 0.3)
        for _, proc in rec.values():
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
        return routed_to(wav_rms(rec["b"][0]), wav_rms(rec["a"][0]))

    variants = {"PULSE_SINK only": lambda k: k.startswith("PULSE"),
                "PIPEWIRE_NODE only": lambda k: k == "PIPEWIRE_NODE",
                "both": lambda k: True}
    a10: dict[str, str] = {}
    for label, keep in variants.items():
        ok, detail = play_and_measure(label, keep)
        a10[label] = f"{'honoured' if ok else 'ignored'} ({detail})"
        if label == "both":
            must("3 choosing ginu_spk_b routes the plain output leg there (both families)", ok, detail)
    print("  A10 (which variable this machine's ALSA default honours):", flush=True)
    for label, verdict in a10.items():
        print(f"      {label}: {verdict}", flush=True)
    results["A10"] = a10

    # 4 -- server loss and recovery
    sh(["pkill", "-x", "pipewire-pulse"])
    gone = wait_until(lambda: not svc.available().supported, 8.0)
    why = svc.available().why
    must("4 killing pipewire-pulse makes the listing unsupported, with a reason", gone and bool(why), why)
    daemon = shutil.which("pipewire-pulse")
    if daemon:
        subprocess.Popen(["nohup", daemon], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    back = wait_until(lambda: svc.available().supported, 20.0, 0.25)
    must("4 ...and it recovers when the server returns", back, svc.available().why)
    svc.stop()

    Path(os.environ.get("GINU_LIVE_RESULTS", "/tmp/linux-pactl-live.json")).write_text(
        json.dumps(results, indent=2))
    return 1 if failures else 0


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    if "--child" in sys.argv:
        return child()
    if not sys.platform.startswith("linux") or os.environ.get("GINU_LIVE_AUDIO") != "1":
        print("SKIP: needs Linux and GINU_LIVE_AUDIO=1 (a real sound server and L07's rig)")
        return 0
    if shutil.which("pactl") is None:
        print("SKIP: no pactl on this machine")
        return 0
    try:
        proc = subprocess.run([sys.executable, __file__, "--child"], timeout=CHILD_LIMIT_S)
    except subprocess.TimeoutExpired:
        print(f"FAIL: the live run did not finish in {CHILD_LIMIT_S}s (child killed)")
        return 1
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
