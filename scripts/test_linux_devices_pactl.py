#!/usr/bin/env python3
"""L16 — every `pactl` call is bounded, locale-pinned and never raises.

The sound server is a fake `runner` with `subprocess.run`'s shape, so the
timeout, the environment and both output formats run the production code
unchanged. What only a real PipeWire can prove (the exact bytes of
`pactl -f json`, the German translations) is `test_linux_pactl_live.py` (L22).

Run:  python3 scripts/test_linux_devices_pactl.py
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from vori.platform.linux import devices as d  # noqa: E402

SPK = "alsa_output.pci-0000_00_1f.3.analog-stereo"
MIC = "alsa_input.pci-0000_00_1f.3.analog-stereo"


def text_node(kind: str, idx: int, name: str, desc: str, port: str, props: dict,
              labels: dict | None = None) -> str:
    """One `pactl list` block as PulseAudio prints it: tab-indented fields,
    a Properties block and a Ports block. `labels` swaps the field names for
    a translation (German prints `Beschreibung:`, which is what C must beat)."""
    L = {"Name": "Name", "Description": "Description", "Active Port": "Active Port"}
    L.update(labels or {})
    body = "".join(f'\t\t{k} = "{v}"\n' for k, v in props.items())
    return (f"{kind.title()[:-1]} #{idx}\n\tState: SUSPENDED\n\t{L['Name']}: {name}\n"
            f"\t{L['Description']}: {desc}\n\tOwner Module: 7\n\tProperties:\n{body}"
            f"\tPorts:\n\t\t{port}: Port (type: Speaker, priority: 1, availability unknown)\n"
            f"\t{L['Active Port']}: {port}\n\tFormats:\n\t\tpcm\n")


def sinks_text(labels=None) -> str:
    return text_node("sinks", 0, SPK, "Built-in Audio Analog Stereo", "analog-output-speaker",
                     {"device.bus": "pci", "device.form_factor": "internal"}, labels) + "\n"


def sources_text(labels=None) -> str:
    return text_node("sources", 1, MIC, "Built-in Audio Analog Stereo", "analog-input-mic",
                     {"device.bus": "pci"}, labels) + "\n"


def info_text() -> str:
    return f"Server Name: PulseAudio (on PipeWire 1.0.5)\nDefault Sink: {SPK}\nDefault Source: {MIC}\n"


def as_json(kind: str) -> str:
    name, desc, port = ((SPK, "Built-in Audio Analog Stereo", "analog-output-speaker")
                        if kind == "sinks" else (MIC, "Built-in Audio Analog Stereo", "analog-input-mic"))
    return json.dumps([{"index": 0, "name": name, "description": desc, "owner_module": 7,
                        "properties": {"device.bus": "pci"}, "active_port": port,
                        "ports": [{"name": port, "description": "Port"}]}])


class Runner:
    """`subprocess.run`, answering from a table. `json_ok=False` is a pactl
    older than 16: it exits 1 on `-f`."""

    def __init__(self, json_ok=True, hang_on=None, fail_on=None):
        self.calls: list[tuple[list[str], dict]] = []
        self.json_ok, self.hang_on, self.fail_on = json_ok, hang_on, fail_on

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        args = argv[1:]
        if self.hang_on and self.hang_on in args:
            time.sleep(min(kw["timeout"], 30))
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        if self.fail_on and self.fail_on in args:
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        german = kw["env"].get("LC_ALL") != "C"
        labels = ({"Name": "Name", "Description": "Beschreibung", "Active Port": "Aktiver Port"}
                  if german else None)
        if args == ["info"]:
            out = info_text().replace("Default Sink", "Standard-Ziel") if german else info_text()
            return subprocess.CompletedProcess(argv, 0, out, "")
        if args[:2] == ["-f", "json"]:
            if not self.json_ok:
                return subprocess.CompletedProcess(argv, 1, "", "invalid option -- 'f'")
            return subprocess.CompletedProcess(argv, 0, as_json(args[3]), "")
        if args[0] == "list":
            return subprocess.CompletedProcess(
                argv, 0, sinks_text(labels) if args[1] == "sinks" else sources_text(labels), "")
        raise AssertionError(argv)


def pactl(runner: Runner) -> d._RealPactl:
    return d._RealPactl(runner=runner, which=lambda name: "/usr/bin/pactl")


def test_timeout_is_two_seconds_and_reaches_every_call():
    assert d.PACTL_CALL_TIMEOUT_S == 2.0
    r = Runner()
    pactl(r).snapshot()
    assert r.calls and all(kw["timeout"] == 2.0 for _, kw in r.calls)


def test_a_call_that_blocks_returns_within_its_limit_with_a_reason(monkeypatch=None):
    saved = d.PACTL_CALL_TIMEOUT_S
    d.PACTL_CALL_TIMEOUT_S = 0.2
    try:
        r = Runner(hang_on="info")
        p = pactl(r)
        t0 = time.monotonic()
        snap = p.snapshot()
        elapsed = time.monotonic() - t0
        pair = d.LinuxDeviceChanges(p).current()
    finally:
        d.PACTL_CALL_TIMEOUT_S = saved
    assert elapsed < 1.0, elapsed
    assert snap.default_sink is None and "did not answer" in snap.why
    assert pair.input is None and pair.output is None and "did not answer" in pair.why


def test_environment_is_forced_to_the_c_locale():
    r = Runner()
    import os
    os.environ["LANGUAGE"] = "de"
    os.environ["LC_ALL"] = "de_DE.UTF-8"
    try:
        snap = pactl(r).snapshot()
    finally:
        os.environ.pop("LANGUAGE", None)
        os.environ.pop("LC_ALL", None)
    for argv, kw in r.calls:
        assert kw["env"]["LC_ALL"] == "C" and "LANGUAGE" not in kw["env"], argv
    # A German-speaking runner would have answered `Standard-Ziel:`; C beat it.
    assert snap.default_sink == SPK and snap.default_source == MIC


def test_text_form_parses_names_descriptions_ports_and_properties():
    r = Runner(json_ok=False)
    snap = pactl(r).snapshot()
    assert [n["name"] for n in snap.sinks] == [SPK]
    n = snap.sinks[0]
    assert n["description"] == "Built-in Audio Analog Stereo"
    assert n["properties"]["device.bus"] == "pci"
    assert n["active_port"] == "analog-output-speaker" and n["ports"] == ("analog-output-speaker",)
    assert snap.sources[0]["name"] == MIC


def test_json_and_text_give_the_same_pair_and_the_same_nodes():
    pj = d.LinuxDeviceChanges(pactl(Runner(json_ok=True))).current()
    pt = d.LinuxDeviceChanges(pactl(Runner(json_ok=False))).current()
    assert pj == pt and pj.output.id == SPK and pj.input.name == "Built-in Audio Analog Stereo"
    a, b = pactl(Runner(json_ok=True)).snapshot(), pactl(Runner(json_ok=False)).snapshot()
    for key in ("name", "description", "active_port", "ports"):
        assert [n[key] for n in a.sinks] == [n[key] for n in b.sinks], key
    assert a.sinks[0]["properties"]["device.bus"] == b.sinks[0]["properties"]["device.bus"]


def test_a_refused_json_flag_is_learned_once_but_a_timeout_does_not_teach_it():
    r = Runner(json_ok=False)
    p = pactl(r)
    p.snapshot()
    p.snapshot()
    json_tries = [a for a, _ in r.calls if a[1:3] == ["-f", "json"]]
    assert len(json_tries) == 1, json_tries        # refused once, never asked again
    saved = d.PACTL_CALL_TIMEOUT_S
    d.PACTL_CALL_TIMEOUT_S = 0.1
    try:
        r2 = Runner(hang_on="json")
        p2 = pactl(r2)
        p2.snapshot()
    finally:
        d.PACTL_CALL_TIMEOUT_S = saved
    assert p2._json is None, "a slow server must not make us give up on JSON"


def test_one_snapshot_is_three_calls_not_one_per_name():
    r = Runner()
    pactl(r).snapshot()
    assert len(r.calls) == 3, [a for a, _ in r.calls]


def test_no_pactl_is_an_empty_answer_with_a_reason_and_never_a_raise():
    p = d._RealPactl(runner=lambda *a, **k: 1 / 0, which=lambda n: None)
    snap = p.snapshot()
    assert snap.default_sink is None and "not found" in snap.why
    pair = d.LinuxDeviceChanges(p).current()
    assert pair.output is None and "no default sink" in pair.why


def test_an_os_error_and_a_failing_exit_are_reasons_not_exceptions():
    def boom(argv, **kw):
        raise PermissionError("denied")
    snap = d._RealPactl(runner=boom, which=lambda n: "/x").snapshot()
    assert "could not be run" in snap.why
    snap = pactl(Runner(fail_on="info")).snapshot()
    assert "failed" in snap.why


def test_each_reason_is_logged_once():
    records: list[str] = []

    class H(logging.Handler):
        def emit(self, rec):
            records.append(rec.getMessage())

    h = H()
    d.log.addHandler(h)
    try:
        p = d._RealPactl(runner=lambda *a, **k: 1 / 0, which=lambda n: None)
        for _ in range(5):
            p.snapshot()
    finally:
        d.log.removeHandler(h)
    assert sum("not found" in m for m in records) == 1, records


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
