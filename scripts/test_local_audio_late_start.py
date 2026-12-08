"""In-process audio start (VS Code design §2.3, §4.2, T35).

An engine booted with `VORI_LOCAL_AUDIO=0` — VS Code's headless launch —
turns voice on through `POST /local-audio` without a restart: the flag
flips, the device-change rebuild binds the microphone and speaker, and
live lanes, the brain and every client are left exactly where they were.
A start that cannot finish backs off to headless with a reason, never a
crash.

Every hardware call is faked before it can be reached: `has_input_device`,
`open_input_stream`, `resolve_index`, the coupling cache, the PortAudio
refresh and the microphone pick. Nothing here touches a real device.

Run:  python scripts/test_local_audio_late_start.py   (or under pytest)
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_TMP = tempfile.mkdtemp(prefix="vori-late-audio-")
os.environ.setdefault("VORI_HOME", os.path.join(_TMP, "home"))
os.environ.setdefault("VORI_REMOTE_LOG_PATH", os.path.join(_TMP, "remote.jsonl"))

from vori.config import CFG  # noqa: E402

CFG.STATE_STORE = True

from vori import coupling  # noqa: E402
from vori import tasks as taskmod  # noqa: E402
from vori.ears import Ears  # noqa: E402
from vori.platform import legacy_audio_index  # noqa: E402
from vori.session import VoiceSession  # noqa: E402
from vori.state import runtime  # noqa: E402
from vori.state.relay import Relay  # noqa: E402
from vori.state.server import StateServer  # noqa: E402


class FakeStream:
    def __init__(self) -> None:
        self.started = self.closed = False

    def start(self) -> None: self.started = True
    def stop(self) -> None: pass
    def close(self) -> None: self.closed = True


class Devices:
    """The fake machine: one microphone, opened through the real `Ears`
    code path but never reaching PortAudio."""

    def __init__(self, *, has_mic: bool = True, open_raises: bool = False):
        self.has_mic = has_mic
        self.open_raises = open_raises
        self.opened: list[FakeStream] = []

    def open_input_stream(self, **kw):
        if self.open_raises:
            raise OSError("Error querying device -1")
        s = FakeStream()
        self.opened.append(s)
        return s


@contextlib.contextmanager
def fake_devices(**kw):
    """Patch the fake machine in, and put everything back afterwards."""
    d = Devices(**kw)
    patches = [
        (CFG, "LOCAL_AUDIO", False),
        (CFG, "SPEAKER_MODE", True),
        (legacy_audio_index, "has_input_device", lambda spec: d.has_mic),
        (legacy_audio_index, "load_error", lambda: None),
        (legacy_audio_index, "open_input_stream", d.open_input_stream),
        (legacy_audio_index, "resolve_index",
         lambda spec, want_input, fallback=False: None),
        (coupling, "device_key", lambda: "Fake out → Fake in"),
        # Earphones, read from the device table: no chime, no canceller.
        (coupling, "answer_without_measuring", lambda force=False: (False, False)),
    ]
    saved = [(obj, name, getattr(obj, name)) for obj, name, _ in patches]
    for obj, name, value in patches:
        setattr(obj, name, value)
    try:
        yield d
    finally:
        for obj, name, value in saved:
            setattr(obj, name, value)


def _headless_engine(devices: Devices):
    """A `VORI_LOCAL_AUDIO=0` engine as `start()` leaves it: Ears built and
    started (on nothing), the mouth idle, one lane running, and the state
    server's seams wired the way `start()` wires them."""
    s = VoiceSession()
    s._refresh_portaudio = lambda: None
    s._pick_microphone = lambda rebinding=False: None
    m = s.mouth
    m.switch_sink = lambda sink, wait=2.0: (setattr(m, "sink", sink), True)[1]
    m.sink_settled = lambda sink: True
    m.close_output = lambda: True
    m.reopen_output = lambda: True

    ears = Ears(on_utterance=lambda u: None)
    ears._vad = object()            # skip the model load; start() checks `is None`
    ears.start()
    s.ears = ears

    lane = SimpleNamespace(rec=SimpleNamespace(status=taskmod.RUNNING))
    s._pool = SimpleNamespace(workers={"t1": lane})
    s.bridge = bridge = object()
    restarts: list[str] = []
    s.shutdown = lambda *a, **kw: restarts.append("shutdown")

    runtime.reset()
    rt = runtime.get()
    web = tempfile.mkdtemp(prefix="vori-late-audio-web-")
    Path(web, "index.html").write_text("<title>vori</title>")
    srv = StateServer(rt, Relay(rt), port=0, web_root=web)
    srv.lanes_live_fn = s._health_lanes_live
    srv.start_local_audio_fn = s.start_local_audio
    return s, srv, SimpleNamespace(lane=lane, bridge=bridge, restarts=restarts)


def _health(port: int) -> dict:
    return json.loads(urllib.request.urlopen(
        f"http://127.0.0.1:{port}/health", timeout=5).read())


def _turn_on(port: int, origin: str | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/local-audio", data=b"", method="POST")
    if origin:
        req.add_header("Origin", origin)
    try:
        r = urllib.request.urlopen(req, timeout=30)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read()
        return e.code, (json.loads(body) if body.startswith(b"{") else {})


def _teardown(s, srv) -> None:
    if s.ears is not None:
        s.ears._running.clear()
    srv._httpd.shutdown()


def test_headless_ears_start_opens_no_microphone():
    with fake_devices() as devices:
        s, srv, _ = _headless_engine(devices)
        try:
            assert devices.opened == []
            assert not s.ears.capture_bound
        finally:
            _teardown(s, srv)


def test_the_act_starts_audio_and_live_lanes_survive():
    with fake_devices() as devices:
        s, srv, world = _headless_engine(devices)
        try:
            before = _health(srv.port)
            assert (before["local_audio"], before["lanes_live"]) == (False, 1)

            status, body = _turn_on(srv.port)

            assert status == 200 and body["ok"] is True, body
            assert CFG.LOCAL_AUDIO is True
            assert len(devices.opened) == 1 and devices.opened[0].started
            assert s.ears.capture_bound
            after = _health(srv.port)
            assert (after["local_audio"], after["lanes_live"]) == (True, 1)
            # Nothing restarted: same lane object, still running; same brain.
            assert s._pool.workers["t1"] is world.lane
            assert world.lane.rec.status == taskmod.RUNNING
            assert s.bridge is world.bridge
            assert world.restarts == []
        finally:
            _teardown(s, srv)


def test_a_second_press_is_already_on():
    with fake_devices() as devices:
        s, srv, _ = _headless_engine(devices)
        try:
            _turn_on(srv.port)
            status, body = _turn_on(srv.port)
            assert status == 200 and body == {"ok": True, "why": "voice is already on"}
            assert len(devices.opened) == 1
        finally:
            _teardown(s, srv)


def test_no_input_device_refuses_and_stays_headless():
    with fake_devices() as devices:
        devices.has_mic = False
        s, srv, world = _headless_engine(devices)
        try:
            status, body = _turn_on(srv.port)
            assert status == 200 and body["ok"] is False
            assert "no input device" in body["why"]
            assert CFG.LOCAL_AUDIO is False and devices.opened == []
            assert _health(srv.port)["local_audio"] is False
            assert world.lane.rec.status == taskmod.RUNNING
        finally:
            _teardown(s, srv)


def test_a_microphone_that_will_not_open_backs_off_to_headless():
    with fake_devices() as devices:
        devices.open_raises = True
        s, srv, world = _headless_engine(devices)
        s._LOCAL_AUDIO_BIND_WAIT_S = 0.5
        try:
            status, body = _turn_on(srv.port)
            assert status == 200 and body["ok"] is False
            assert body["why"] == "the microphone would not open"
            assert CFG.LOCAL_AUDIO is False
            assert not s.ears.capture_bound
            assert _health(srv.port)["local_audio"] is False
            assert world.lane.rec.status == taskmod.RUNNING and world.restarts == []
            # And it can be tried again once the device is back.
            devices.open_raises = False
            status, body = _turn_on(srv.port)
            assert body["ok"] is True and s.ears.capture_bound
        finally:
            _teardown(s, srv)


def test_a_rebuild_that_raises_backs_off_rather_than_crashing():
    with fake_devices() as devices:
        s, srv, _ = _headless_engine(devices)

        def boom(force, device_changed=False):
            raise RuntimeError("canceller wedged")

        s._rebuild_audio_path = boom
        try:
            status, body = _turn_on(srv.port)
            assert status == 200 and body["ok"] is False
            assert "canceller wedged" in body["why"]
            assert CFG.LOCAL_AUDIO is False and not s.ears.capture_bound
        finally:
            _teardown(s, srv)


def test_a_foreign_origin_cannot_open_the_microphone():
    with fake_devices() as devices:
        s, srv, _ = _headless_engine(devices)
        try:
            status, _body = _turn_on(srv.port, origin="https://evil.example")
            assert status == 403
            assert CFG.LOCAL_AUDIO is False and devices.opened == []
        finally:
            _teardown(s, srv)


def test_the_watchdog_does_not_judge_a_headless_engine():
    with fake_devices() as devices:
        from vori.watchdog import OK, AudioWatchdog
        calls: list[str] = []
        wd = AudioWatchdog(frames_at=lambda: 0.0, signal_at=lambda: 0.0,
                           restart=lambda: calls.append("restart") or False,
                           report=lambda k, t: None,
                           expecting_audio=lambda: bool(CFG.LOCAL_AUDIO))
        assert wd.tick(time.monotonic()) == OK and calls == []
        CFG.LOCAL_AUDIO = True
        wd.tick(time.monotonic())
        assert calls == ["restart"]


if __name__ == "__main__":
    import inspect
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and inspect.isfunction(fn):
            try:
                fn()
                print(f"ok   {name}")
            except Exception as e:      # noqa: BLE001
                fails += 1
                print(f"FAIL {name}: {e!r}")
    sys.exit(1 if fails else 0)
