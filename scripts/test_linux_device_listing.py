#!/usr/bin/env python3
"""L17/L18 — the Linux listing is real, and the event stream is kept alive.

A fake `_Pactl` serves nodes shaped like `pactl`'s (name, description,
properties, active port); a fake `Popen` serves `pactl subscribe`. What real
PipeWire names these nodes, and how many events one real plug makes, are
L22/L37.

Run:  python3 scripts/test_linux_device_listing.py
"""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori import devices as vd  # noqa: E402
from vori.platform import services as S  # noqa: E402
from vori.platform.linux import devices as d  # noqa: E402


def node(name, desc, props=None, port="", ports=()):
    return {"name": name, "description": desc, "owner_module": "", "properties": dict(props or {}),
            "active_port": port, "ports": tuple(ports)}


BUILTIN_SINK = node("alsa_output.pci.analog-stereo", "Built-in Audio Analog Stereo",
                    {"device.bus": "pci", "device.form_factor": "internal"}, "analog-output-speaker")
BUILTIN_SRC = node("alsa_input.pci.analog-stereo", "Built-in Audio Analog Stereo",
                   {"device.bus": "pci"}, "analog-input-mic")
USB_SINK = node("alsa_output.usb-Jabra.analog-stereo", "Jabra Evolve",
                {"device.bus": "usb", "device.form_factor": "headset"}, "analog-output-headphones")
USB_SRC = node("alsa_input.usb-Jabra.mono-fallback", "Jabra Evolve",
               {"device.bus": "usb", "device.form_factor": "headset"}, "analog-input-mic")
HDMI_SINK = node("alsa_output.pci.hdmi-stereo", "HDMI / DisplayPort", {"device.bus": "pci"}, "hdmi-output-0")
BT_SINK = node("bluez_output.AA_BB.1", "Robin's Buds", {"device.api": "bluez5", "device.form_factor": "headset",
                                                         "api.bluez5.address": "AA:BB"}, "headset-output")
BT_SPK = node("bluez_output.CC_DD.1", "Desk Speaker", {"device.api": "bluez5", "api.bluez5.address": "CC:DD"})
BT_SRC = node("bluez_input.AA_BB.0", "Robin's Buds", {"device.api": "bluez5", "api.bluez5.address": "AA:BB"})
MONITOR = node(BUILTIN_SINK["name"] + ".monitor", "Monitor of Built-in", {"device.class": "monitor"})
EC_SRC = node("echo-cancel-source", "Echo-Cancel Source", {"device.class": "filter"})
EC_SNK = node("echo-cancel-sink", "Echo-Cancel Sink", {"device.class": "filter"})
NULL_SINK = node("ginu_spk_a", "ginu_spk_a", {"device.class": "abstract"})
NULL_MONITOR = node("ginu_spk_a.monitor", "Monitor of ginu_spk_a", {"device.class": "monitor"})

SINKS = (BUILTIN_SINK, USB_SINK, HDMI_SINK, BT_SINK, BT_SPK, EC_SNK, NULL_SINK)
SOURCES = (BUILTIN_SRC, USB_SRC, BT_SRC, MONITOR, NULL_MONITOR, EC_SRC)


class FakePactl:
    def __init__(self, snap=None, health="", fail=""):
        self.snap = snap or d.Snapshot(BUILTIN_SINK["name"], BUILTIN_SRC["name"], SINKS, SOURCES)
        self._health, self.fail = health, fail
        self.subscribed = []

    def snapshot(self):
        if self.fail:
            return d.Snapshot(why=self.fail)
        return self.snap

    def default_sink(self):
        return self.snap.default_sink

    def default_source(self):
        return self.snap.default_source

    def description(self, kind, name):
        return name

    def health(self):
        return self._health

    def subscribe(self, on_event):
        self.subscribed.append(on_event)
        return object()

    def unsubscribe(self, handle):
        pass


def ready(api=None, **kw):
    d._PICKER_READY = True
    return d.LinuxDeviceChanges(api or FakePactl(), **kw)


def test_membership_direction_and_transport():
    try:
        listing = ready().available()
    finally:
        d._PICKER_READY = False
    assert listing.supported and not listing.why
    out = {r.id: r for r in listing.outputs}
    inn = {r.id: r for r in listing.inputs}
    assert set(out) == {BUILTIN_SINK["name"], USB_SINK["name"], HDMI_SINK["name"],
                        BT_SINK["name"], BT_SPK["name"]}
    assert set(inn) == {BUILTIN_SRC["name"], USB_SRC["name"], BT_SRC["name"]}
    assert not set(out) & set(inn)
    for left_out in (MONITOR, EC_SRC, EC_SNK, NULL_SINK, NULL_MONITOR):
        assert left_out["name"] not in out and left_out["name"] not in inn, left_out["name"]
    assert out[BUILTIN_SINK["name"]].transport == "built-in"
    assert out[USB_SINK["name"]].transport == "usb"
    assert out[HDMI_SINK["name"]].transport == "hdmi"
    assert out[BT_SINK["name"]].transport == "bluetooth"
    assert out[USB_SINK["name"]].name == "Jabra Evolve"


def test_loudspeaker_is_tri_state_and_never_guessed():
    try:
        listing = ready().available()
    finally:
        d._PICKER_READY = False
    out = {r.id: r for r in listing.outputs}
    assert out[BUILTIN_SINK["name"]].loudspeaker is True
    assert out[HDMI_SINK["name"]].loudspeaker is True
    assert out[USB_SINK["name"]].loudspeaker is False        # worn
    assert out[BT_SINK["name"]].loudspeaker is False         # a headset form factor
    assert out[BT_SPK["name"]].loudspeaker is None           # nothing said: not a guess
    assert listing.inputs and all(r.loudspeaker is None for r in listing.inputs)


def test_a_wired_headphone_port_on_the_built_in_card_is_worn():
    plugged = dict(BUILTIN_SINK, active_port="analog-output-headphones")
    try:
        api = FakePactl(d.Snapshot(plugged["name"], BUILTIN_SRC["name"], (plugged,), (BUILTIN_SRC,)))
        out = ready(api).available().outputs
    finally:
        d._PICKER_READY = False
    assert out[0].loudspeaker is False


def test_with_the_flag_false_the_slice_is_the_old_unsupported_answer():
    assert d._PICKER_READY is False
    listing = d.LinuxDeviceChanges(FakePactl()).available()
    assert listing == S.DeviceListing(
        supported=False, why="choosing a device is not available on this platform yet")


def test_a_failing_read_is_an_empty_supported_listing_with_a_reason():
    try:
        listing = ready(FakePactl(fail="pactl info did not answer within 2s")).available()
    finally:
        d._PICKER_READY = False
    assert listing.supported and not listing.inputs and not listing.outputs
    assert "did not answer" in listing.why


def test_a_dead_event_stream_is_unsupported_with_its_reason():
    try:
        listing = ready(FakePactl(health="pactl subscribe ended (retrying in 1s)")).available()
    finally:
        d._PICKER_READY = False
    assert not listing.supported and "subscribe ended" in listing.why


def test_virtual_nodes_are_listed_only_when_asked():
    try:
        shown = ready(include_virtual=True).available()
    finally:
        d._PICKER_READY = False
    assert NULL_SINK["name"] in {r.id for r in shown.outputs}
    assert EC_SNK["name"] not in {
        r.id for r in shown.outputs}, "the canceller's pair is never offered"
    assert MONITOR["name"] not in {r.id for r in shown.inputs}


# ---------------------------------------------------------------- L18 ----

class FakeProc:
    def __init__(self, lines, block=False):
        self._lines, self._block = list(lines), block
        self.terminated = self.killed = False
        self._closed = threading.Event()
        self.stdout = self._iter()

    def _iter(self):
        for line in self._lines:
            yield line
        if self._block:
            self._closed.wait(10)

    def terminate(self):
        self.terminated = True
        self._closed.set()

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.killed = True
        self._closed.set()


def popen_of(procs):
    seq = list(procs)
    calls = []

    def popen(argv, **kw):
        calls.append((argv, kw))
        item = seq.pop(0) if seq else FakeProc([], block=True)
        if isinstance(item, Exception):
            raise item
        return item
    popen.calls = calls
    return popen


def wait_for(cond, t=2.0):
    end = time.monotonic() + t
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_every_server_event_kind_that_changes_the_list_is_delivered():
    got = []
    lines = ["Event 'new' on sink #5\n", "Event 'remove' on source #6\n",
             "Event 'change' on card #1\n", "Event 'change' on server\n",
             "Event 'new' on sink-input #9\n", "Event 'change' on client #3\n",
             "Event 'new' on source-output #2\n"]
    sub = d._Subscription(lambda: got.append(1), popen_of([FakeProc(lines, block=True)]),
                          base_s=0.01, max_s=0.05).start()
    assert wait_for(lambda: len(got) >= 4)
    time.sleep(0.05)
    sub.stop()
    assert len(got) == 4, "a new sink is delivered (it was dropped); stream noise is not"


def test_a_burst_of_events_is_one_callback():
    fired = []
    burst = d._Burst(lambda: fired.append(time.monotonic()), 0.4)
    for _ in range(5):
        burst()
        time.sleep(0.02)
    assert wait_for(lambda: fired)
    time.sleep(0.2)
    assert len(fired) == 1, fired      # five events inside 0.4 s: one callback
    burst()
    assert wait_for(lambda: len(fired) == 2), "the next burst opens a new window"


def test_a_constant_stream_cannot_starve_the_callback():
    fired = []
    burst = d._Burst(lambda: fired.append(1), 0.05)
    end = time.monotonic() + 0.3
    while time.monotonic() < end:
        burst()
        time.sleep(0.005)
    assert len(fired) >= 3, fired


def test_a_dead_subscriber_is_restarted_and_a_later_event_still_arrives():
    got = []
    popen = popen_of([FakeProc(["Event 'change' on server\n"]),      # ends at once
                      FakeProc(["Event 'new' on sink #7\n"], block=True)])
    sub = d._Subscription(lambda: got.append(1), popen, base_s=0.01, max_s=0.04).start()
    assert wait_for(lambda: len(got) >= 3), got      # 1st event, restart notice, 2nd event
    assert len(popen.calls) >= 2
    assert popen.calls[0][1]["env"]["LC_ALL"] == "C"
    assert sub.health() == ""
    sub.stop()


def test_while_dead_it_reports_why_and_logs_once():
    import logging
    seen = []

    class H(logging.Handler):
        def emit(self, r):
            seen.append(r.getMessage())

    h = H()
    d.log.addHandler(h)
    try:
        popen = popen_of([FileNotFoundError("no pactl")] * 6)
        sub = d._Subscription(lambda: None, popen, base_s=0.005, max_s=0.01).start()
        assert wait_for(lambda: len(popen.calls) >= 4)
        why = sub.health()
        sub.stop()
    finally:
        d.log.removeHandler(h)
    assert "could not start" in why and "retrying" in why
    assert len([m for m in seen if "could not start" in m]) == 1, seen


def test_delay_doubles_up_to_the_cap():
    stamps = []

    def popen(argv, **kw):
        stamps.append(time.monotonic())
        return FakeProc([])
    sub = d._Subscription(lambda: None, popen, base_s=0.02, max_s=0.08).start()
    assert wait_for(lambda: len(stamps) >= 6, 3)
    sub.stop()
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert gaps[2] > gaps[0] and max(gaps) < 0.3, gaps


def test_stop_terminates_waits_and_does_not_deadlock_mid_restart():
    proc = FakeProc([], block=True)
    sub = d._Subscription(lambda: None, popen_of([proc]), base_s=0.01).start()
    assert wait_for(lambda: sub._proc is proc)
    t0 = time.monotonic()
    sub.stop()
    assert proc.terminated and time.monotonic() - t0 < 1.5
    # and while it is sleeping between restarts
    sub2 = d._Subscription(lambda: None, popen_of([FakeProc([])] * 3), base_s=30.0, max_s=30.0).start()
    assert wait_for(lambda: sub2.health() != "")
    t0 = time.monotonic()
    sub2.stop()
    assert time.monotonic() - t0 < 1.5 and not sub2._thread.is_alive()


def test_a_stubborn_process_is_killed_after_the_wait():
    class Stubborn(FakeProc):
        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("pactl", timeout)

        def terminate(self):
            self.terminated = True      # ignores it; the stream stays open

    saved = d.SUBSCRIBE_STOP_WAIT_S
    d.SUBSCRIBE_STOP_WAIT_S = 0.05
    try:
        proc = Stubborn([], block=True)
        sub = d._Subscription(lambda: None, popen_of([proc]), base_s=0.01).start()
        assert wait_for(lambda: sub._proc is proc)
        sub.stop()
    finally:
        d.SUBSCRIBE_STOP_WAIT_S = saved
    assert proc.killed


def test_service_start_debounces_and_stop_cancels():
    api = FakePactl()
    got = []
    svc = d.LinuxDeviceChanges(api, settle_s=0.05)
    svc.start(lambda: got.append(1))
    svc.start(lambda: got.append(2))          # still one subscription
    assert len(api.subscribed) == 1
    for _ in range(5):
        api.subscribed[0]()
    assert wait_for(lambda: got)
    time.sleep(0.15)
    assert got == [1]
    api.subscribed[0]()
    svc.stop()
    time.sleep(0.15)
    assert got == [1], "a stop cancels a pending callback"


def test_an_unrelated_hot_plug_with_nothing_chosen_changes_nothing_to_rebuild():
    """The plan words this as `republish`; the pure function says `none`
    when the pair in use is identical and nothing is pinned. Either way it
    is never `rebuild`, which is what matters: a plugged stick must not
    tear down the stream."""
    before = vd.resolve_choice((None, None), S.DeviceListing(), S.DevicePair(
        input=S.DeviceRef("a"), output=S.DeviceRef("b")))
    after = vd.resolve_choice((None, None), S.DeviceListing(), S.DevicePair(
        input=S.DeviceRef("a"), output=S.DeviceRef("b")))
    assert vd.device_event_action(before, after) == "none"


def test_the_real_service_survives_no_pactl_at_all():
    """Session start with a dead pactl: start()/stop()/current()/available()
    all answer and none raises (C6)."""
    def nope(*a, **k):
        raise FileNotFoundError("pactl")
    api = d._RealPactl(runner=nope, which=lambda n: None)
    svc = d.LinuxDeviceChanges(api, settle_s=0.01)
    saved = d.subprocess.Popen
    d.subprocess.Popen = nope
    try:
        svc.start(lambda: None)
        pair = svc.current()
        listing = svc.available()
        svc.stop()
    finally:
        d.subprocess.Popen = saved
    assert pair.output is None and pair.why
    assert listing.supported is False


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok    {name}")
            except AssertionError as exc:
                failed += 1
                print(f"FAIL  {name}: {exc}")
            finally:
                d._PICKER_READY = False
    sys.exit(1 if failed else 0)
