"""Device changes — Linux, the PipeWire-Pulse default sink/source (§1.2, §2.11.7).

`pactl` talks to whichever of PulseAudio or PipeWire's pulse-compatible
server is running — vori does not need to tell them apart, only to ask
"what is default" and "tell me when that changes", and `pactl` answers
both the same way against either. `current()` reads `get-default-sink` /
`get-default-source` plus the matching `Description:` out of `pactl list`;
`start()` follows `pactl subscribe`'s event stream in a background thread
and calls back on any server-level change — over-notifying is harmless,
the caller just re-reads `current()`.

**This service, not the audio service, owns "what is the current
device"** (`DeviceChanges`'s docstring, FR-32) — `linux/audio.py` (T2.5+)
will ask this module rather than resolving a device itself.

`_Pactl` is the injectable seam: every unit test drives `LinuxDeviceChanges`
against a fake implementing its four methods, never a real subprocess.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Callable, Protocol

from ...capability import Availability
from .. import services as S
from ..services import DevicePair, DeviceRef

log = logging.getLogger(__name__)

id = "pipewire"
service = S.DEVICE_CHANGES

#: Every `pactl` call is bounded. A sound server that has stopped answering
#: must cost one call this long, not a hang in the session's start-up or a
#: device-change handler (L16).
PACTL_CALL_TIMEOUT_S = 2.0


#: Dark until L23. While False the listing stays `supported=False`, so the
#: picker is hidden exactly as it is today; a test (or L23) flips it.
_PICKER_READY = False

#: Null sinks and other virtual nodes are not offered to a person, but the
#: live smoke test (L22) chooses one on purpose. Environment, not a setting:
#: nothing a user would ever set.
LIST_VIRTUAL_ENV = "VORI_LINUX_LIST_VIRTUAL"

#: A dead `pactl subscribe` is restarted after this long, doubling to the cap.
SUBSCRIBE_RESTART_BASE_S = 1.0
SUBSCRIBE_RESTART_MAX_S = 30.0
#: `stop()` terminates, waits this long, then kills.
SUBSCRIBE_STOP_WAIT_S = 2.0

#: The server events that can change what a person would see in the list or
#: which device is the default. `sink-input`/`source-output` (a stream
#: starting) and `client`/`module` are noise and are not matched.
_EVENT = re.compile(r"Event '(?:new|change|remove)' on (?:sink|source|card|server)(?![\w-])")


@dataclass(frozen=True)
class Snapshot:
    """One read of the sound server: the defaults and every node, together.

    One snapshot is three `pactl` calls however many devices there are --
    `info`, `list sinks`, `list sources` -- where the previous shape made one
    `list` call per name it was asked about. `why` is empty when the read
    was whole and says what failed when it was not.
    """

    default_sink: str | None = None
    default_source: str | None = None
    sinks: tuple[dict, ...] = ()
    sources: tuple[dict, ...] = ()
    why: str = ""


class _Pactl(Protocol):
    def default_sink(self) -> str | None: ...
    def default_source(self) -> str | None: ...
    def description(self, kind: str, name: str) -> str: ...
    def subscribe(self, on_event: Callable[[], None]) -> object: ...
    def unsubscribe(self, handle: object) -> None: ...


def available() -> Availability:
    if sys.platform != "linux":
        return Availability.no(
            f"linux.devices only runs on Linux (this is {sys.platform})")
    if shutil.which("pactl") is None:
        return Availability.no(
            "pactl not found — no PipeWire or PulseAudio on this machine")
    return Availability.yes()


def build() -> "LinuxDeviceChanges":
    return LinuxDeviceChanges(_RealPactl())


class LinuxDeviceChanges:
    id = id

    def __init__(self, api: _Pactl, *, settle_s: float | None = None,
                 include_virtual: bool | None = None):
        self._api = api
        self._handle: object | None = None
        self._burst: _Burst | None = None
        self._settle = settle_s
        self._include_virtual = include_virtual

    def start(self, on_change: Callable[[], None]) -> None:
        if self._handle is None:
            self._burst = _Burst(on_change, self._settle_s())
            self._handle = self._api.subscribe(self._burst)

    def stop(self) -> None:
        if self._handle is not None:
            handle, self._handle = self._handle, None
            self._api.unsubscribe(handle)
        if self._burst is not None:
            self._burst.cancel()
            self._burst = None

    def _settle_s(self) -> float:
        if self._settle is not None:
            return self._settle
        from ...config import CFG
        return CFG.DEVICE_SETTLE_MS / 1000

    def current(self) -> DevicePair:
        snapshot = getattr(self._api, "snapshot", None)
        if snapshot is not None:
            snap = snapshot()
            sink, source = snap.default_sink, snap.default_source

            def describe(kind: str, name: str) -> str:
                for node in (snap.sinks if kind == "sinks" else snap.sources):
                    if node["name"] == name:
                        return node["description"] or name
                return name
        else:
            sink, source = self._api.default_sink(), self._api.default_source()
            describe = self._api.description
            snap = None
        why = ""
        output = None
        input_ = None
        if sink:
            output = DeviceRef(id=sink, name=describe("sinks", sink))
        else:
            why = "no default sink"
        if source:
            input_ = DeviceRef(id=source, name=describe("sources", source))
        elif not why:
            why = "no default source"
        if snap is not None and snap.why and not (sink or source):
            why = f"{why} ({snap.why})"
        return DevicePair(input=input_, output=output, why=why)

    def available(self) -> S.DeviceListing:
        """Every real sink and source, for a person to choose from (L17).

        Left out: `.monitor` sources (a recording of a speaker is not a
        microphone), the echo canceller's own pair (choosing it would route
        vori's speech through vori's canceller twice), and -- unless the
        live test asks -- null sinks and other virtual nodes.
        """
        if not _PICKER_READY:
            return S.DeviceListing(
                supported=False,
                why="choosing a device is not available on this platform yet")
        health = getattr(self._api, "health", None)
        reason = health() if health is not None else ""
        if reason:
            return S.DeviceListing(supported=False, why=reason)
        snapshot = getattr(self._api, "snapshot", None)
        if snapshot is None:
            return S.DeviceListing(supported=False,
                                   why="this sound server cannot list its devices")
        snap = snapshot()
        virtual = (self._include_virtual if self._include_virtual is not None
                   else os.environ.get(LIST_VIRTUAL_ENV) == "1")
        inputs = tuple(_ref(n, "source") for n in snap.sources
                       if _offered(n, virtual))
        outputs = tuple(_ref(n, "sink") for n in snap.sinks
                        if _offered(n, virtual))
        return S.DeviceListing(inputs=inputs, outputs=outputs, supported=True,
                               why=snap.why if not (inputs or outputs) else "")


class _Burst:
    """Coalesce a burst of server events into one callback.

    One plug produces several events (a card, a sink, a source, a default
    change), and a volume drag produces a stream of them. The first event
    opens a window of `settle_s`; everything inside it is absorbed and the
    callback fires once when it closes. Leading-edge, not trailing, so a
    constant stream cannot starve the callback.
    """

    def __init__(self, callback: Callable[[], None], settle_s: float):
        self._callback = callback
        self._settle_s = settle_s
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None

    def __call__(self) -> None:
        with self._lock:
            if self._timer is not None:
                return
            self._timer = threading.Timer(self._settle_s, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def _fire(self) -> None:
        with self._lock:
            self._timer = None
        try:
            self._callback()
        except Exception:      # noqa: BLE001 -- a handler's fault is not the reader's
            log.exception("linux devices: a device-change handler raised")

    def cancel(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None


_VIRTUAL_CLASSES = {"abstract", "filter", "monitor", "virtual"}
_HARDWARE_KEYS = ("device.bus", "alsa.card", "api.alsa.path", "api.bluez5.address")


def _norm(name: str) -> str:
    return "".join(c for c in name.lower() if c.isalnum())


def _is_monitor(node: dict) -> bool:
    return (node["name"].endswith(".monitor")
            or node["properties"].get("device.class") == "monitor")


def _is_virtual(node: dict) -> bool:
    props = node["properties"]
    if props.get("device.class") in _VIRTUAL_CLASSES or props.get("node.virtual") == "true":
        return True
    if "echocancel" in _norm(node["name"]):
        return True
    return not any(k in props for k in _HARDWARE_KEYS)


def _is_echo_cancel(node: dict) -> bool:
    return "echocancel" in _norm(node["name"]) or "echocancel" in _norm(
        node["properties"].get("device.description", ""))


def _offered(node: dict, include_virtual: bool) -> bool:
    if _is_monitor(node) or _is_echo_cancel(node):
        return False
    return include_virtual or not _is_virtual(node)


def _transport(node: dict) -> str:
    props = node["properties"]
    bus = props.get("device.bus", "")
    port = node["active_port"].lower()
    if bus == "bluetooth" or props.get("device.api") == "bluez5" or node["name"].startswith("bluez"):
        return "bluetooth"
    if "hdmi" in port or "hdmi" in node["name"].lower():
        return "hdmi"
    if "displayport" in port or "displayport" in node["name"].lower():
        return "displayport"
    if bus == "usb":
        return "usb"
    if _is_virtual(node):
        return "virtual"
    return "built-in" if bus in ("pci", "platform", "isa", "") else ""


_WORN = {"headphone", "headset", "hands-free", "handset", "earphone"}
_ROOM = {"speaker", "tv", "hifi", "computer", "internal"}


def _loudspeaker(node: dict, transport: str) -> bool | None:
    """Does this output radiate into the room? Tri-state, and `None` when
    the server did not say enough (ADR 0035): a Bluetooth 'portable' is a
    speaker or a pair of earbuds and nothing here may guess which."""
    form = node["properties"].get("device.form_factor", "")
    port = node["active_port"].lower()
    if form in _WORN or "headphone" in port or "headset" in port:
        return False
    if transport in ("hdmi", "displayport"):
        return True
    if form in ("speaker", "tv", "hifi") or "speaker" in port:
        return True
    if form in _ROOM and transport == "built-in":
        return True
    return None


def _ref(node: dict, kind: str) -> DeviceRef:
    transport = _transport(node)
    return DeviceRef(
        id=node["name"], name=node["description"] or node["name"],
        loudspeaker=_loudspeaker(node, transport) if kind == "sink" else None,
        transport=transport)


class _Subscription:
    """`pactl subscribe`, kept alive.

    The reader thread restarts the subprocess with a doubling delay when it
    ends (the sound server restarted, or `pactl` was killed), so events do
    not stop silently for the rest of the session. While it is dead
    `health()` says why, and the listing reports unsupported with that
    reason instead of pretending the list is live. After each restart the
    callback fires once, because events in the gap were missed.
    """

    def __init__(self, on_event: Callable[[], None], popen: Callable | None = None,
                 base_s: float | None = None, max_s: float | None = None):
        self._on_event = on_event
        self._popen = popen or subprocess.Popen
        self._base = SUBSCRIBE_RESTART_BASE_S if base_s is None else base_s
        self._max = SUBSCRIBE_RESTART_MAX_S if max_s is None else max_s
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._proc = None
        self._why = ""
        self._said: set[str] = set()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="pactl-subscribe")

    def start(self) -> "_Subscription":
        self._thread.start()
        return self

    def health(self) -> str:
        return self._why

    def _run(self) -> None:
        delay = self._base
        restarted = False
        while not self._stop.is_set():
            env = {k: v for k, v in os.environ.items() if k != "LANGUAGE"}
            env["LC_ALL"] = "C"
            try:
                proc = self._popen(["pactl", "subscribe"], stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, env=env)
            except OSError as e:
                self._dead(f"pactl subscribe could not start: {e}", delay)
            else:
                with self._lock:
                    self._proc = proc
                    if self._stop.is_set():
                        self._terminate(proc)
                        return
                self._why = ""
                if restarted:
                    self._safe_event()
                try:
                    for line in proc.stdout or ():
                        delay = self._base
                        if _EVENT.search(line):
                            self._safe_event()
                except (OSError, ValueError):
                    pass
                if self._stop.is_set():
                    return
                self._dead("pactl subscribe ended; the sound server may have "
                           "restarted", delay)
            restarted = True
            if self._stop.wait(delay):
                return
            delay = min(delay * 2, self._max)

    def _dead(self, reason: str, delay: float) -> None:
        self._why = f"{reason} (retrying in {delay:g}s)"
        if reason not in self._said:
            self._said.add(reason)
            log.warning("linux devices: %s", self._why)

    def _safe_event(self) -> None:
        try:
            self._on_event()
        except Exception:      # noqa: BLE001
            log.exception("linux devices: an event handler raised")

    @staticmethod
    def _terminate(proc) -> None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=SUBSCRIBE_STOP_WAIT_S)
            except subprocess.TimeoutExpired:
                proc.kill()
        except OSError:
            pass

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            self._terminate(proc)
        self._thread.join(timeout=SUBSCRIBE_STOP_WAIT_S + 1)


class _RealPactl:
    """`pactl` over a subprocess: bounded, locale-pinned, never raising.

    `runner` is the one seam the tests replace -- it has `subprocess.run`'s
    shape -- so the timeout, the environment and both output formats are
    exercised without a sound server. The real binary is verified by
    `scripts/test_linux_pactl_live.py` (L22).
    """

    def __init__(self, runner: Callable | None = None, which: Callable | None = None):
        self._runner = runner or subprocess.run
        self._which = which or shutil.which
        #: None until learned; False once `-f json` has been refused (a
        #: PulseAudio older than 16 has no such flag, A8).
        self._json: bool | None = None
        #: The last failure's sentence, "" while calls are succeeding.
        self.why = ""
        self._said: set[str] = set()

    # -- the legacy three-question surface, kept for callers and fakes that
    # -- were written against it
    def default_sink(self) -> str | None:
        return self.snapshot().default_sink

    def default_source(self) -> str | None:
        return self.snapshot().default_source

    def description(self, kind: str, name: str) -> str:
        snap = self.snapshot()
        for node in (snap.sinks if kind == "sinks" else snap.sources):
            if node["name"] == name:
                return node["description"] or name
        return name

    def snapshot(self) -> Snapshot:
        info = self._run(["info"])
        if info is None:
            return Snapshot(why=self.why or "pactl did not answer")
        default_sink = default_source = None
        for line in info.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "Default Sink":
                default_sink = value.strip() or None
            elif key.strip() == "Default Source":
                default_source = value.strip() or None
        sinks = self._nodes("sinks")
        sources = self._nodes("sources")
        why = self.why if sinks is None or sources is None else ""
        return Snapshot(default_sink, default_source, tuple(sinks or ()),
                        tuple(sources or ()), why)

    def _nodes(self, kind: str) -> list[dict] | None:
        if self._json is not False:
            out = self._run(["-f", "json", "list", kind], refusal_ok=True)
            if out is not None:
                try:
                    nodes = _normalise_json(json.loads(out))
                except (ValueError, TypeError):
                    nodes = None
                if nodes is not None:
                    self._json = True
                    return nodes
                # Exit 0 but not JSON: the same refusal, differently worded.
                self._json = False
            elif self._refused:
                self._json = False
            else:
                return None     # a timeout says nothing about the flag
        out = self._run(["list", kind])
        return None if out is None else _parse_text_nodes(out)

    #: Set by `_run` when the last call exited non-zero (as opposed to
    #: timing out or being unable to start), the signal that a flag is
    #: unknown to this `pactl`.
    _refused = False

    def subscribe(self, on_event: Callable[[], None]) -> _Subscription:
        self._subscription = _Subscription(on_event).start()
        return self._subscription

    def unsubscribe(self, handle: _Subscription) -> None:
        handle.stop()
        if getattr(self, "_subscription", None) is handle:
            self._subscription = None

    def health(self) -> str:
        """Why the list cannot be trusted right now, or `""`: the event
        stream is down, so a change would go unseen. (A failing read is
        reported by the read itself, in `Snapshot.why`.)"""
        sub = getattr(self, "_subscription", None)
        return sub.health() if sub is not None else ""

    def _note(self, reason: str) -> None:
        self.why = reason
        if reason not in self._said:
            self._said.add(reason)
            log.warning("linux devices: %s", reason)

    def _run(self, args: list[str], refusal_ok: bool = False) -> str | None:
        self._refused = False
        if self._which("pactl") is None:
            self._note("pactl not found")
            return None
        # LC_ALL=C: `pactl` output is translated, and everything below
        # matches English field names (A9). LANGUAGE would win over LANG but
        # not over LC_ALL=C; it is dropped anyway.
        env = {k: v for k, v in os.environ.items() if k != "LANGUAGE"}
        env["LC_ALL"] = "C"
        try:
            out = self._runner(["pactl", *args], capture_output=True, text=True,
                               timeout=PACTL_CALL_TIMEOUT_S, env=env)
        except subprocess.TimeoutExpired:
            self._note(f"pactl {' '.join(args[:3])} did not answer within "
                       f"{PACTL_CALL_TIMEOUT_S:g}s")
            return None
        except OSError as e:
            self._note(f"pactl could not be run: {e}")
            return None
        if out.returncode != 0:
            self._refused = True
            if not refusal_ok:
                self._note(f"pactl {' '.join(args[:3])} failed ({out.returncode})")
            return None
        self.why = ""
        return out.stdout


def _normalise_json(data) -> list[dict]:
    """`pactl -f json list sinks|sources` into the node shape the rest of
    this module reads: `name`, `description`, `properties` (str -> str),
    `active_port`, `ports`. Raises ValueError/TypeError on anything else, so
    the caller treats it as "not JSON" and takes the text form."""
    if not isinstance(data, list):
        raise ValueError("not a list")
    nodes = []
    for item in data:
        props = {str(k): str(v) for k, v in (item.get("properties") or {}).items()}
        nodes.append({
            "name": str(item["name"]),
            "description": str(item.get("description") or ""),
            "owner_module": str(item.get("owner_module") or ""),
            "properties": props,
            "active_port": str(item.get("active_port") or ""),
            "ports": tuple(str(p.get("name")) for p in item.get("ports") or ()),
        })
    return nodes


def _parse_text_nodes(text: str) -> list[dict]:
    """`pactl list sinks|sources` (C locale) into the same node shape."""
    nodes = []
    for chunk in text.split("\n\n"):
        if "Name:" not in chunk:
            continue
        node = {"name": "", "description": "", "owner_module": "",
                "properties": {}, "active_port": "", "ports": ()}
        section = ""
        ports: list[str] = []
        for raw in chunk.splitlines():
            line = raw.strip()
            depth = len(raw) - len(raw.lstrip("\t"))
            if depth <= 1:
                section = ""
                if line == "Properties:":
                    section = "props"
                    continue
                if line == "Ports:":
                    section = "ports"
                    continue
                for field, prefix in (("name", "Name:"), ("description", "Description:"),
                                      ("owner_module", "Owner Module:"),
                                      ("active_port", "Active Port:")):
                    if line.startswith(prefix) and not node[field]:
                        node[field] = line[len(prefix):].strip()
            elif section == "props" and " = " in line:
                key, _, value = line.partition(" = ")
                node["properties"][key.strip()] = value.strip().strip('"')
            elif section == "ports" and ":" in line:
                ports.append(line.split(":", 1)[0].strip())
        node["ports"] = tuple(ports)
        if node["name"]:
            nodes.append(node)
    return nodes
