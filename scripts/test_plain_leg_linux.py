#!/usr/bin/env python3
"""L19 — the plain legs open a chosen sound-server node on Linux.

PortAudio here is ALSA-only, so a node is reached by opening the bridge PCM
with the route in the environment for the length of the open. A fake
`sounddevice` records the environment it was opened under. Which bridge a
real desktop honours is L22's two-sink test (A10).

Run:  python3 scripts/test_plain_leg_linux.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("VORI_HOME", tempfile.mkdtemp())

from vori import devices  # noqa: E402
from vori.platform import legacy_audio_index as lai  # noqa: E402
from vori.platform.linux import route_env  # noqa: E402
from vori.platform.services import DevicePair, DeviceRef  # noqa: E402

NODE_OUT = "alsa_output.usb-Desk_DAC.analog-stereo"
NODE_IN = "alsa_input.usb-Jabra.mono-fallback"


def row(name, i, o):
    return {"name": name, "max_input_channels": i, "max_output_channels": o}


ROWS = [row("HDA Intel PCH: ALC (hw:0,0)", 2, 2), row("sysdefault", 128, 128),
        row("pipewire", 64, 64), row("pulse", 32, 32), row("default", 64, 64)]


class FakeSD:
    def __init__(self, rows=ROWS, raises=None):
        self.rows, self.raises = rows, raises
        self.opened: list[dict] = []

    def query_devices(self, *a):
        return list(self.rows)

    def _open(self, kind, **kw):
        self.opened.append({"kind": kind, "device": kw["device"], "kwargs": kw,
                            "env": {k: os.environ.get(k) for k in route_env._VARIABLES}})
        if self.raises:
            raise self.raises
        return object()

    def InputStream(self, **kw):
        return self._open("in", **kw)

    def OutputStream(self, **kw):
        return self._open("out", **kw)


def use(inp=None, out=None, in_src="system", out_src="system"):
    ref = lambda n: DeviceRef(id=n, name="Friendly " + n) if n else None  # noqa: E731
    return devices.InUse(pair=DevicePair(input=ref(inp), output=ref(out)),
                         input_source=in_src, output_source=out_src)


class Harness:
    def __init__(self, sd, in_use):
        self.sd, self.in_use = sd, in_use

    def __enter__(self):
        for k in route_env._VARIABLES:
            os.environ.pop(k, None)
        self.patches = [mock.patch.object(lai, "import_sounddevice", lambda: self.sd),
                        mock.patch.object(devices, "in_use", lambda *a, **k: self.in_use),
                        mock.patch.object(sys, "platform", "linux")]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *a):
        for p in reversed(self.patches):
            p.stop()
        lai._stage_route(True, None)
        lai._stage_route(False, None)


def clean_env() -> bool:
    return all(k not in os.environ for k in route_env._VARIABLES)


def test_a_chosen_output_opens_the_bridge_with_the_node_pinned():
    sd = FakeSD()
    with Harness(sd, use(out=NODE_OUT, out_src="chosen")):
        spec, attempted = lai.leg_spec("", want_input=False)
        assert spec == "2" and NODE_OUT in attempted and "pipewire" in attempted, (spec, attempted)
        assert clean_env(), "choosing must not touch the environment; only the open does"
        lai.open_output_stream(samplerate=24000, blocksize=512, device=int(spec))
    opened = sd.opened[0]
    assert opened["device"] == 2
    assert opened["env"]["PULSE_SINK"] == NODE_OUT and opened["env"]["PIPEWIRE_NODE"] == NODE_OUT
    assert opened["env"]["PULSE_SOURCE"] is None, "an output open must not aim the input"
    assert clean_env()


def test_a_chosen_input_pins_the_source_in_both_families():
    sd = FakeSD()
    with Harness(sd, use(inp=NODE_IN, in_src="chosen")):
        spec, _ = lai.leg_spec("", want_input=True)
        lai.open_input_stream(samplerate=16000, blocksize=512, callback=None, device=int(spec))
    env = sd.opened[0]["env"]
    assert env["PULSE_SOURCE"] == NODE_IN and env["PIPEWIRE_NODE"] == NODE_IN
    assert env["PULSE_SINK"] is None
    assert clean_env()


def test_the_environment_is_restored_even_when_the_open_raises():
    sd = FakeSD(raises=RuntimeError("PortAudioError: device busy"))
    with Harness(sd, use(out=NODE_OUT, out_src="chosen")):
        os.environ["PULSE_SINK"] = "the-users-own"
        spec, _ = lai.leg_spec("", want_input=False)
        try:
            lai.open_output_stream(samplerate=24000, blocksize=512, device=int(spec))
        except RuntimeError:
            pass
        else:
            raise AssertionError("the open error must still reach the caller")
        assert os.environ["PULSE_SINK"] == "the-users-own", "a user's own export comes back unchanged"
        assert "PIPEWIRE_NODE" not in os.environ
        os.environ.pop("PULSE_SINK")
    assert sd.opened[0]["env"]["PULSE_SINK"] == NODE_OUT


def test_nothing_chosen_passes_no_extra_settings():
    """C5: identical to today -- same device argument, same kwargs, no env."""
    sd = FakeSD()
    with Harness(sd, use(out=NODE_OUT, inp=NODE_IN)):       # system legs
        assert lai.leg_spec("sys", False) == ("sys", "sys")
        assert lai.leg_spec("sys", True) == ("sys", "sys")
        lai.open_output_stream(samplerate=24000, blocksize=512, device=None)
        lai.open_input_stream(samplerate=16000, blocksize=512, callback=None, device=None)
    for o in sd.opened:
        assert o["device"] is None
        assert all(v is None for v in o["env"].values()), o
    assert set(sd.opened[0]["kwargs"]) == {"samplerate", "channels", "dtype", "blocksize", "device"}


def test_no_bridge_row_means_unresolved_and_the_default_opens():
    sd = FakeSD(rows=[ROWS[0]])           # raw cards only
    with Harness(sd, use(out=NODE_OUT, out_src="chosen")):
        logged = []
        with mock.patch("vori.remote.log.event", lambda n, **kw: logged.append(n)):
            got = lai.leg_spec("sys", want_input=False)
        assert got == ("sys", "sys")
        assert logged == ["device_choice_unresolved"]
        lai.open_output_stream(samplerate=24000, blocksize=512, device=None)
    assert all(v is None for v in sd.opened[0]["env"].values())


def test_a_bridge_with_no_channels_in_that_direction_is_not_used():
    rows = [row("pipewire", 2, 0), row("pulse", 2, 0), row("default", 0, 2)]
    sd = FakeSD(rows=rows)
    with Harness(sd, use(out=NODE_OUT, out_src="chosen")):
        spec, _ = lai.leg_spec("", want_input=False)
    assert spec == "2"


def test_a_stale_staged_route_never_aims_a_later_unrelated_open():
    sd = FakeSD()
    with Harness(sd, use(out=NODE_OUT, out_src="chosen")):
        lai.leg_spec("", want_input=False)           # staged, never opened
        with mock.patch.object(lai, "_ROUTE_TTL_S", -1.0):
            lai.open_output_stream(samplerate=24000, blocksize=512, device=None)
    assert all(v is None for v in sd.opened[0]["env"].values())


def test_a_later_unchosen_leg_clears_what_an_earlier_one_staged():
    sd = FakeSD()
    with Harness(sd, use(out=NODE_OUT, out_src="chosen")) as h:
        lai.leg_spec("", want_input=False)
        h.in_use = use(out=NODE_OUT)                   # now nothing chosen
        devices.in_use = lambda *a, **k: h.in_use
        lai.leg_spec("", want_input=False)
        lai.open_output_stream(samplerate=24000, blocksize=512, device=None)
    assert all(v is None for v in sd.opened[0]["env"].values())


def test_other_platforms_still_resolve_by_exact_name():
    sd = FakeSD(rows=[row("MacBook Speakers", 0, 2), row("Desk DAC", 0, 2)])
    with Harness(sd, use(out="Desk DAC", out_src="chosen")):
        sys.platform = "darwin"           # Harness restores it on exit
        devices.in_use = lambda *a, **k: devices.InUse(
            pair=DevicePair(output=DeviceRef(id="uid", name="Desk DAC")), output_source="chosen")
        assert lai.leg_spec("", False)[0] == "1"
    assert not lai._pending_route


def test_the_duplex_path_shares_the_lock_and_the_bridge_choice():
    from vori.platform.linux import audio as la
    assert la._ROUTE_LOCK is route_env.ROUTE_LOCK
    assert la.BRIDGE_DEVICES == route_env.BRIDGE_DEVICES
    assert la._bridge_index([{"index": 3, "name": "pulse", "max_input_channels": 2}],
                            "max_input_channels") == 3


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
    sys.exit(1 if failed else 0)
