"""Speaker mode on Linux: one duplex PortAudio stream, two cancellers over it.

Linux's half of the eighth service (§1.2, §2.11.1, §2.11.9). This module is
the machinery both Linux candidates share; the candidates themselves are
`audio_echocancel.py` (`pipewire_echocancel`) and `audio_apm.py`
(`pipewire_apm`), one module each, because `select.Candidate`'s docstring
requires every implementation in the tree to satisfy the same four-name
module contract. They differ in two decisions apiece — which server node
pair the stream is pinned to, and whether they carry a canceller of their
own — and share everything below.

**The library, and why the Windows trade-off reads differently here.**
PortAudio through `sounddevice`, which §2.11.9 chose precisely so *"the same
`sounddevice`-shaped code serves both candidates and Linux"*. On Windows that
choice cost device identity: PortAudio's table is indices and names, and a
`DeviceId` there is an `IMMDevice` id string, so `windows/audio.py:_resolve`
has to bridge the two by name and refuses whenever the bridge is ambiguous.
**On Linux that cost is not paid.** `linux/devices.py` mints a `DeviceId`
from `pactl get-default-sink`/`get-default-source`, which is the server's own
node name — and a node name is exactly what the routing mechanism below
takes. So `opened()` here reports the ids it was actually pinned to rather
than reconstructing them, and `_resolve` is a comparison rather than a
search. What Linux pays instead is described in the next two paragraphs.

**How a stream is pinned to one server node, and the one caveat.**
PortAudio on Linux sees ALSA devices, not PipeWire nodes: the server appears
in its table as a single bridge PCM (`pipewire`, `pulse` or `default`,
depending on which compatibility plugin is installed), and every node behind
that bridge is reached through the same entry. The handle for choosing
*which* node is the pair of environment variables `PULSE_SOURCE` and
`PULSE_SINK`, read at PCM-open time by the ALSA pulse plugin and honoured
identically by `pipewire-pulse`. `_RealPortAudio.open` therefore sets them
around the `sd.Stream(...)` construction and restores them immediately
afterwards, under `_ROUTE_LOCK` so two opens cannot interleave. That is a
process-global mutation held for the duration of one call, and it is stated
here rather than hidden: a second thread opening an unrelated PortAudio
stream inside that window would inherit the route. Nothing in vori does —
`select._lock` already serialises building the one audio unit — and the
alternative, a PulseAudio host API, is not in the PortAudio builds any
distribution ships.

**Which node each candidate asks for is the whole difference between them.**
`module-echo-cancel` (PulseAudio's, or PipeWire's `libpipewire-module-echo-cancel`)
does not process the physical device in place; it publishes a *virtual*
source/sink pair whose backend is WebRTC's own AEC3, wrapping a master pair
that stays visible alongside it. So:

- `pipewire_echocancel` pins the stream to the virtual pair. Cancellation is
  the module's, running in the user's session, on hardware and settings we
  did not choose.
- `pipewire_apm` pins the stream to the **master** pair — the physical
  devices behind the virtual ones — and runs the bundled AEC3 itself.

That second sentence is `audio_apm.py`'s reason for existing and §2.11.9's
*"deliberately not both: two cancellers in series is a distortion source, not
a belt and braces."* It is not enough for `pipewire_apm` to merely not ask
for the virtual node: on a session where the user has made the virtual source
the **default**, "open the default device" *is* "open the canceller". So
`apm_route` below walks the default pair, replaces any cancelling node with
its master, and **refuses with a sentence when it cannot identify the
master** rather than stacking AEC3 on a signal something else already
processed. Fail-closed costs a candidate on a machine whose server will not
say what it wrapped; guessing costs the user a session that measures fine and
sounds wrong.

**Where there is no sound server at all**, `apm_route` answers `None`, no
environment is set, and the stream opens on PortAudio's own default — the
plain ALSA path the task text names (*"or over ALSA where neither PipeWire
nor PulseAudio is present"*). `pipewire_echocancel` has nothing to route to
in that case and is honestly unavailable.

**48 kHz inside, 16 and 24 outside.** Identical to `windows/audio.py` and for
identical reasons: §2.11.3's frame contract is 16 kHz `CFG.VAD_FRAME` blocks
one way and `CFG.TTS_SAMPLE_RATE` the other, two rates one duplex stream
cannot have; 48 kHz is an exact integer multiple of both (48 = 16 x 3 =
24 x 2) so the conversions are integer-ratio polyphase FIRs with no
fractional phase to drift; and the engine block is 480 samples because that
is `_apm.CHUNK_MS` at this rate, so nothing re-chunks between the render
reference and the capture it is subtracted from.

**Why `_Resampler` is written out here rather than imported from
`windows/audio.py`.** §2.11.9 names exactly one shared module —
*"`vori/platform/_apm/` is one wrapper around one bundled library, used by
`windows/audio.py` and `linux/audio.py`"* — and FR-17 forbids a bundle for
one target carrying an implementation for another. A Linux unit that imported
`vori.platform.windows.audio` for forty lines of filter design would make
`windows/audio.py` a Linux runtime dependency, which is exactly the
cross-contamination `release_gate.py`'s check 15 exists to catch. The
duplication is deliberate and both copies are frozen by their own test file.

**Nothing here compiles anything** (FR-34, NFR-7). `pipewire_echocancel`
needs only what the user's session already loaded; `pipewire_apm` needs the
bundled AEC3 component, and `platform/_apm` refuses with a sentence when it
is not in the tree rather than building one.
"""
from __future__ import annotations

import contextlib
import math
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterator, Optional, Protocol

import numpy as np

from ... import ui
from ...capability import Availability
from ...config import CFG
from .. import services as S
from . import route_env
from .._sounddevice import import_sounddevice
from ..audio import AudioCapabilities, AudioLatency, Cancellation, DeviceId

__all__ = ["chosen_pair", "PipeWireUnavailable", "PipeWireDuplex", "Route", "ENGINE_RATE",
           "ENGINE_BLOCK", "real_portaudio", "real_pactl",
           "echo_cancel_route", "apm_route", "ECHO_CANCEL_MODULES",
           "BRIDGE_DEVICES"]

#: The one rate the duplex stream runs at, and why it is not negotiable: it
#: is simultaneously the rate PipeWire and PulseAudio both run their graphs
#: at by default (so the server's own resampler stays out of the path), an
#: integer multiple of both seam rates, and one of AEC3's `SUPPORTED_RATES`.
ENGINE_RATE = 48_000

#: 10 ms at `ENGINE_RATE`. Equals `_apm.CHUNK_MS` at this rate by
#: construction — `_apm.open` asserts it rather than trusting the arithmetic
#: to stay true if someone edits one of the two constants.
ENGINE_BLOCK = ENGINE_RATE * 10 // 1000          # 480

#: The module names that publish a cancelling virtual node pair. Both
#: spellings, because PulseAudio and PipeWire's native module are two
#: different implementations of the same idea and a machine may report
#: either — `pipewire-pulse` relays the first, a `pipewire.conf.d` drop-in
#: loads the second and `pactl` never sees it at all, which is why the
#: discovery below treats this list as a hint and the node table as the
#: source of truth.
ECHO_CANCEL_MODULES = ("module-echo-cancel", "libpipewire-module-echo-cancel")

#: PortAudio's names for the sound server, most specific first. The stream
#: is opened on whichever of these the table lists; the node within it is
#: chosen by `Route` (see the module docstring). `default` is last because on
#: a machine with no server plugin it is a raw ALSA PCM, which is a correct
#: thing to open and a wrong thing to route through.
BRIDGE_DEVICES = route_env.BRIDGE_DEVICES

#: Held across the environment mutation `_RealPortAudio.open` makes and
#: nothing else. Module-level rather than per-instance: the variables are the
#: process's, so two units would not be excluding each other by holding
#: their own locks.
_ROUTE_LOCK = route_env.ROUTE_LOCK


class PipeWireUnavailable(RuntimeError):
    """The duplex stream cannot be opened, or cannot be opened as asked.

    The Linux counterpart of `darwin.audio.AECUnavailable` and
    `windows.audio.WasapiUnavailable`, and used the same way: `available()`
    and `build()` turn it into a reason a person reads, never a traceback at
    a surface.
    """


@dataclass(frozen=True)
class Route:
    """The server-side node pair a stream is pinned to, and how it was found.

    `source`/`sink` are node names — which on Linux are also `DeviceId`s
    (`linux/devices.py` mints them from the same `pactl` answers), so this is
    the one platform where `opened()` can report exactly what it opened
    rather than reconstructing it from a device table.

    `why` is the sentence the report and `self_check` print. It exists
    because "this stream is cancelled by the user's own module-echo-cancel"
    and "this stream is on the physical device because the canceller was
    routed around" are the two facts a person debugging Linux echo actually
    needs, and neither is recoverable from a pair of node names.
    """

    source: str
    sink: str
    why: str = ""

    def __str__(self) -> str:
        return f"{self.source} -> {self.sink}" + (f" ({self.why})" if self.why else "")


# ---------------------------------------------------------------------------
# The PortAudio seam
# ---------------------------------------------------------------------------

class _Stream(Protocol):
    """The subset of `sounddevice.Stream` this module uses."""

    latency: tuple[float, float]

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def close(self) -> None: ...


class _PortAudioApi(Protocol):
    """Everything this module asks of PortAudio, behind one object.

    Same discipline as `windows/audio.py`'s `_PortAudioApi` and
    `linux/devices.py`'s `_Pactl`, for the same reason: it is what lets the
    unit be driven, end to end and including its callback, on a machine with
    no PipeWire — which is every machine it is unit-tested on.
    `real_portaudio()` builds the one that talks to `sounddevice`.

    `open` takes a `Route` rather than a device name because pinning a
    stream to a node is not something PortAudio's own API can express; see
    the module docstring. A `None` route means "PortAudio's own default",
    which is the ALSA path.
    """

    def devices(self) -> list[dict]: ...

    def default_pair(self) -> tuple[int | None, int | None]: ...

    def open(self, *, input: int | None, output: int | None,
             samplerate: int, blocksize: int, callback,
             route: "Route | None") -> _Stream: ...


def real_portaudio() -> _PortAudioApi:
    """The `sounddevice` binding, imported here and nowhere above.

    Imported inside the function rather than at module scope so this file
    stays importable with no PortAudio shared library present — the rule
    `select.py`'s docstring states for every implementation module, and the
    reason `available()` exists. On this project's own Macs that is not a
    theoretical concern: `import sounddevice` calls `Pa_Initialize()`, which
    is a side effect a selector must not have merely by looking at a
    candidate.
    """
    sd = import_sounddevice()

    class _Real:
        def devices(self) -> list[dict]:
            return [dict(d, index=i) for i, d in enumerate(sd.query_devices())]

        def default_pair(self) -> tuple[int | None, int | None]:
            # `sd.default.device` is a `sounddevice._InputOutputPair` on
            # every sounddevice recent enough to matter (0.5.x) — it answers
            # `[0]`/`[1]` like a two-tuple but is not one, so
            # `isinstance(..., (list, tuple))` is always false and this used
            # to fall through to `int()` on the pair object itself
            # (`windows/audio.py`'s identical bug, same fix: index both
            # shapes rather than branching on type).
            got = sd.default.device
            here, there = got[0], got[1]
            return (None if here in (None, -1) else int(here),
                    None if there in (None, -1) else int(there))

        def open(self, *, input, output, samplerate, blocksize, callback,
                 route) -> _Stream:
            with _ROUTE_LOCK:
                restore = _apply_route(route)
                try:
                    return sd.Stream(
                        device=(input, output), samplerate=samplerate,
                        blocksize=blocksize, dtype="float32", channels=1,
                        callback=callback, latency="low")
                finally:
                    _restore_route(restore)

        def refresh(self) -> None:
            # PortAudio caches its device table at initialisation, so a
            # stream reopened after a device left would otherwise be opened
            # against a table that still lists it.
            sd._terminate()
            sd._initialize()

    return _Real()


def _apply_route(route: "Route | None") -> dict[str, str | None]:
    """Set `PULSE_SOURCE`/`PULSE_SINK`, returning what was there before.

    Returns the previous values (including `None` for "was not set") rather
    than deleting on the way out, so a session launched with these already
    exported by the user's own environment gets them back unchanged.
    """
    previous = {k: os.environ.get(k) for k in ("PULSE_SOURCE", "PULSE_SINK")}
    if route is None:
        return previous
    os.environ["PULSE_SOURCE"] = route.source
    os.environ["PULSE_SINK"] = route.sink
    return previous


def _restore_route(previous: dict[str, str | None]) -> None:
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


# ---------------------------------------------------------------------------
# The sound-server seam — what `pactl` is asked, and nothing more
# ---------------------------------------------------------------------------

class _PulseApi(Protocol):
    """The three questions this module asks the sound server.

    Deliberately not `linux/devices.py`'s `_Pactl`: that service answers
    "what is the current default, and tell me when it changes", which is its
    own job under FR-32 and is not what routing needs. This one asks what
    nodes exist and what each one wraps. Two seams over one binary, each
    shaped to its own question, rather than one seam that has to satisfy
    both.
    """

    def modules(self) -> list[dict]: ...

    def nodes(self, kind: str) -> list[dict]: ...

    def default_pair(self) -> tuple[str | None, str | None]: ...


def real_pactl() -> _PulseApi:
    """The `pactl` binding. Answers empty on a machine with no `pactl`
    rather than raising, because "there is no sound server here" is a
    routing answer (`apm_route` returns `None` and the stream opens on
    ALSA), not an error."""
    return _RealPactl()


class _RealPactl:
    """`pactl` over subprocess, parsed. The unit tests never touch this —
    they drive the discovery functions against a fake `_PulseApi`, exactly
    as `linux/devices.py`'s own tests do."""

    def modules(self) -> list[dict]:
        return _parse_modules(self._run(["pactl", "list", "short", "modules"]) or "")

    def nodes(self, kind: str) -> list[dict]:
        out = self._run(["pactl", "list", kind]) or ""
        return [_parse_node(chunk) for chunk in out.split("\n\n") if "Name:" in chunk]

    def default_pair(self) -> tuple[str | None, str | None]:
        return (self._run(["pactl", "get-default-source"]),
                self._run(["pactl", "get-default-sink"]))

    def _run(self, argv: list[str]) -> str | None:
        if shutil.which(argv[0]) is None:
            return None
        try:
            out = subprocess.run(argv, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if out.returncode != 0:
            return None
        return out.stdout.strip() or None


def _parse_modules(text: str) -> list[dict]:
    """`pactl list short modules` into `{id, name, argument}` rows.

    Split out of `_RealPactl` so the parsing is reachable from a test on a
    machine with no `pactl`: the subprocess is the part that cannot be
    driven here, the format is the part that can go wrong silently.
    """
    found: list[dict] = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            found.append({"id": parts[0].strip(), "name": parts[1].strip(),
                          "argument": parts[2].strip() if len(parts) > 2 else ""})
    return found


def _parse_node(chunk: str) -> dict:
    """One `pactl list sources|sinks` block into the four fields routing
    needs: its name, its description, the module that owns it, and its
    property bag — which is where `device.master_device` lives on the
    PulseAudio implementation."""
    node = {"name": "", "description": "", "owner_module": "",
            "properties": {}}
    in_props = False
    for raw in chunk.splitlines():
        line = raw.strip()
        if line.startswith("Properties:"):
            in_props = True
            continue
        if in_props:
            if " = " not in line:
                # The property bag is the last indented block in a `pactl`
                # node; anything without a `key = "value"` shape has left it.
                if line and not raw.startswith(("\t", " ")):
                    in_props = False
                continue
            key, _, value = line.partition(" = ")
            node["properties"][key.strip()] = value.strip().strip('"')
            continue
        for field, prefix in (("name", "Name:"), ("description", "Description:"),
                              ("owner_module", "Owner Module:")):
            if line.startswith(prefix) and not node[field]:
                node[field] = line[len(prefix):].strip()
    return node


# ---------------------------------------------------------------------------
# Routing — which node pair each candidate opens
# ---------------------------------------------------------------------------

def _norm(name: str) -> str:
    """Lowercase alphanumerics only, so `echo-cancel-source`,
    `echoCancel_source` and `echo_cancel_source` are one token. The three
    spellings are three implementations' defaults, not a choice anybody
    made, and matching them one at a time is how a machine ends up honestly
    reporting "no canceller" while running one."""
    return "".join(c for c in name.lower() if c.isalnum())


def _echo_cancel_module_ids(pactl: _PulseApi) -> set[str]:
    return {m.get("id", "") for m in pactl.modules()
            if m.get("name", "") in ECHO_CANCEL_MODULES}


def _is_cancelling(node: dict, module_ids: set[str]) -> bool:
    """Is this node the output of an echo-cancel module?

    Owner module first, because it is a fact the server states. The name
    fallback exists for PipeWire's native module, which a `pipewire.conf.d`
    drop-in loads into the graph directly and which therefore never appears
    in `pactl list modules` at all — its nodes do appear, under the name it
    gave them. A physical device that happened to carry "echo cancel" in its
    own name would be misread by that fallback; the consequence is that
    `pipewire_apm` refuses it rather than opening it, which is the safe
    direction of a wrong guess.
    """
    if node.get("owner_module") and node["owner_module"] in module_ids:
        return True
    return "echocancel" in _norm(node.get("name", ""))


def _master_of(node: dict, argument: str = "", kind: str = "source") -> str:
    """The physical node a virtual one wraps, or `""`.

    Two places to look, in the order they are trustworthy: the node's own
    `device.master_device` property, which PulseAudio's module sets on both
    halves of the pair, and the module's argument string
    (`source_master=`/`sink_master=`), which is what the user typed. Neither
    is guaranteed — PipeWire's native module names neither by default — and
    `""` is that honest answer rather than a guess at the first physical
    device.
    """
    direct = node.get("properties", {}).get("device.master_device", "")
    if direct:
        return direct
    key = f"{kind}_master="
    for token in argument.split():
        if token.startswith(key):
            return token[len(key):].strip('"')
    return ""


def _cancelling_pair(pactl: _PulseApi) -> tuple[list[dict], list[dict], str]:
    """Every cancelling source and sink the server publishes, plus the
    module argument that produced them (for `_master_of`)."""
    module_ids = _echo_cancel_module_ids(pactl)
    argument = " ".join(m.get("argument", "") for m in pactl.modules()
                        if m.get("name", "") in ECHO_CANCEL_MODULES)
    sources = [n for n in pactl.nodes("sources") if _is_cancelling(n, module_ids)]
    sinks = [n for n in pactl.nodes("sinks") if _is_cancelling(n, module_ids)]
    return sources, sinks, argument


def echo_cancel_route(pactl: _PulseApi) -> Route:
    """The virtual pair `pipewire_echocancel` opens, or a stated refusal.

    This is the function that decides the row's own done condition: *"a
    machine with `module-echo-cancel` unloaded falls through to
    `pipewire_apm` rather than declaring absence."* It raises with the
    remedy, `audio_echocancel.available()` turns that into `Availability.no`,
    and the selector moves on — the same shape `wasapi_comms` has on a
    Windows machine whose driver ships no AEC.
    """
    sources, sinks, _ = _cancelling_pair(pactl)
    if not sources or not sinks:
        loaded = bool(_echo_cancel_module_ids(pactl))
        missing = "source" if not sources else "sink"
        if loaded:
            raise PipeWireUnavailable(
                f"an echo-cancel module is loaded but publishes no virtual "
                f"{missing} this stream could be opened on — the module is "
                f"present and not doing anything, which is a session to fix "
                f"rather than a canceller to use")
        raise PipeWireUnavailable(
            "this session has no module-echo-cancel loaded, so there is no "
            "cancelling node to open — most distributions ship the module "
            "and do not load it by default.\n"
            "  Load it with `pactl load-module module-echo-cancel "
            "aec_method=webrtc`, or leave it and let Ginu use its own "
            "bundled canceller instead")
    if len(sources) > 1 or len(sinks) > 1:
        raise PipeWireUnavailable(
            f"this session publishes {len(sources)} cancelling sources and "
            f"{len(sinks)} cancelling sinks; which pair belongs together is "
            f"not something a node table states, so this refuses rather than "
            f"pinning the microphone to one canceller and the speaker to "
            f"another")
    return Route(sources[0]["name"], sinks[0]["name"],
                 "through the session's own module-echo-cancel")


def echo_cancel_master(pactl: _PulseApi) -> Route | None:
    """The physical pair behind the virtual one, or `None` when the server
    will not say. `None` is what makes `pipewire_echocancel` declare
    `can_bypass = False`, so §2.11.8's coupling probe refuses with a reason
    instead of measuring a room through a canceller it could not remove."""
    sources, sinks, argument = _cancelling_pair(pactl)
    if len(sources) != 1 or len(sinks) != 1:
        return None
    here = _master_of(sources[0], argument, "source")
    there = _master_of(sinks[0], argument, "sink")
    if not here or not there:
        return None
    return Route(here, there, "the masters behind module-echo-cancel")


def chosen_pair() -> tuple[str | None, str | None]:
    """The node ids the person picked in the device picker, `(input, output)`,
    each `None` for a leg that follows the system default. Never raises: a
    lookup that fails is "nothing chosen", which is today's behaviour."""
    try:
        from ... import devices
        use = devices.in_use()
        return (use.pair.input.id if use.input_source == devices.CHOSEN
                and use.pair.input is not None else None,
                use.pair.output.id if use.output_source == devices.CHOSEN
                and use.pair.output is not None else None)
    except Exception:       # noqa: BLE001 -- a preference never stops an open
        return None, None


def apm_route(pactl: _PulseApi, input: str | None = None,
              output: str | None = None) -> Route | None:
    """The pair `pipewire_apm` opens: the pair in use -- a leg the person
    chose, else the session default -- with any cancelling node replaced by
    the master behind it.

    `input`/`output` are chosen node ids. `None` means "follow the default",
    exactly as before. A chosen id the server no longer publishes refuses
    rather than quietly opening the default under a picker that says
    otherwise (ADR 0035); the session's own fall-back then rebuilds on the
    system default and says so.

    `None` means "there is no sound server to route within" and the stream
    opens on PortAudio's own default — the ALSA path T4.6's text names.

    The replacement is the whole of §2.11.9's *"deliberately not both"*.
    Merely declining to ask for the virtual node is not enough: on a session
    where the user made the cancelling source the default, opening "the
    default device" is opening the canceller, and AEC3 would then be
    adapting against a signal another AEC3 had already altered. Where the
    master cannot be identified this **refuses**, because the alternative is
    a stream that measures fine and sounds wrong.
    """
    default_source, default_sink = pactl.default_pair()
    source, sink = input or default_source, output or default_sink
    if not source and not sink:
        return None
    module_ids = _echo_cancel_module_ids(pactl)
    argument = " ".join(m.get("argument", "") for m in pactl.modules()
                        if m.get("name", "") in ECHO_CANCEL_MODULES)
    by_name = {}
    for kind in ("sources", "sinks"):
        for node in pactl.nodes(kind):
            by_name[(kind, node.get("name", ""))] = node

    resolved: dict[str, str] = {}
    replaced = False
    for kind, wanted, key in (("sources", source, "source"),
                              ("sinks", sink, "sink")):
        if not wanted:
            raise PipeWireUnavailable(
                f"this session reports no default {key} — there is half a "
                f"duplex pair here, and opening the other half alone would "
                f"give the canceller a reference for a speaker nothing is "
                f"playing through")
        node = by_name.get((kind, wanted))
        if node is None and wanted == (input if key == "source" else output):
            raise PipeWireUnavailable(
                f"the chosen {key} {wanted!r} is not a node this server "
                f"publishes -- it was unplugged, or the server restarted. "
                f"Refusing rather than opening the system default under a "
                f"picker that says otherwise (ADR 0035)")
        if node is None or not _is_cancelling(node, module_ids):
            resolved[key] = wanted
            continue
        master = _master_of(node, argument, key)
        if not master:
            raise PipeWireUnavailable(
                f"the default {key} {wanted!r} is an echo-cancel node and "
                f"this server does not say what it wraps — neither a "
                f"device.master_device property nor a {key}_master= argument. "
                f"Running the bundled canceller on top of it would put two "
                f"cancellers in series (§2.11.9), so this refuses.\n"
                f"  Either unload module-echo-cancel and let Ginu cancel, or "
                f"leave it loaded and let pipewire_echocancel use it")
        resolved[key] = master
        replaced = True
    return Route(resolved["source"], resolved["sink"],
                 "routed around module-echo-cancel to its masters" if replaced
                 else "the session default, with no canceller in the path")


# ---------------------------------------------------------------------------
# Rate conversion — see the module docstring for why this is not imported
# ---------------------------------------------------------------------------

def _lowpass(cutoff_hz: float, rate: int, ntaps: int) -> np.ndarray:
    """A Hamming-windowed sinc, normalised to unity DC gain.

    Written out rather than taken from `scipy.signal`: scipy is not a
    dependency of this project and adding one for 6 lines of filter design
    would put a 90 MB wheel into every Linux bundle (FR-17's per-target
    content list is measured, §4.5).
    """
    n = np.arange(ntaps) - (ntaps - 1) / 2.0
    fc = cutoff_hz / rate
    h = 2 * fc * np.sinc(2 * fc * n) * np.hamming(ntaps)
    return h / h.sum()


class _Resampler:
    """Integer-ratio `up`/`down` conversion that survives block boundaries.

    The state that matters is `_tail`: the last `ntaps-1` input samples,
    carried into the next call so the filter sees a continuous signal rather
    than `ntaps-1` samples of fabricated silence at every block edge. A
    stateless per-block resampler is the classic source of a faint buzz at
    the block rate — 100 Hz here — which is exactly the kind of artefact an
    echo canceller then spends its life failing to subtract.

    `_phase` carries the decimation offset for the same reason. Both
    conversions this module uses happen to divide `ENGINE_BLOCK` evenly, so
    the phase never moves in production; it is here because a resampler that
    is only correct for one block size is a trap for whoever changes the
    block size.
    """

    def __init__(self, up: int, down: int, taps: np.ndarray):
        self._up, self._down = up, down
        self._taps = taps.astype(np.float64)
        self._tail = np.zeros(len(taps) - 1, dtype=np.float64)
        self._phase = 0

    @property
    def group_delay_samples(self) -> float:
        """Half the filter length, at the *output* rate — the honest part of
        `latency()` that this conversion adds."""
        return (len(self._taps) - 1) / 2.0 / self._down

    def reset(self) -> None:
        self._tail[:] = 0.0
        self._phase = 0

    def __call__(self, block: np.ndarray) -> np.ndarray:
        if self._up > 1:
            stuffed = np.zeros(len(block) * self._up, dtype=np.float64)
            # Zero-stuffing divides amplitude by `up`; the filter is unity
            # DC gain, so the factor has to come back explicitly.
            stuffed[::self._up] = np.asarray(block, dtype=np.float64) * self._up
        else:
            stuffed = np.asarray(block, dtype=np.float64)
        x = np.concatenate((self._tail, stuffed))
        y = np.convolve(x, self._taps, mode="valid")
        self._tail = x[len(x) - len(self._taps) + 1:] if len(self._taps) > 1 else x[:0]
        if self._down == 1:
            return y.astype(np.float32)
        out = y[self._phase::self._down]
        self._phase = (self._phase - len(y)) % self._down
        return out.astype(np.float32)


def _capture_resampler() -> _Resampler:
    """48 kHz to 16 kHz. Cut at 7.2 kHz — 90% of the output's Nyquist, so the
    transition band lands below 8 kHz and nothing folds back into speech."""
    return _Resampler(1, ENGINE_RATE // CFG.SAMPLE_RATE,
                      _lowpass(7_200.0, ENGINE_RATE, 61))


def _render_resampler() -> _Resampler:
    """24 kHz to 48 kHz. Cut at 10.8 kHz, the same 90% rule against the
    input's Nyquist, which is what removes the zero-stuffing image."""
    return _Resampler(ENGINE_RATE // CFG.TTS_SAMPLE_RATE, 1,
                      _lowpass(10_800.0, ENGINE_RATE, 61))


# ---------------------------------------------------------------------------
# The duplex unit
# ---------------------------------------------------------------------------

class PipeWireDuplex:
    """One duplex stream: mic in, speaker out, one clock, one thread.

    Both candidates are this class with three hooks filled in. Subclasses set
    `id`, override `_discover()` to say which node pair they want, and
    override `_open_aec()` where they carry a canceller of their own.

    **Routing is discovered at construction, not at `start()`**, so
    `capabilities` is honest before anything is opened: `pipewire_echocancel`
    can only declare `can_bypass` once it knows whether the master behind the
    canceller is identifiable, and §2.11.8's probe reads that flag rather
    than finding out by failing. A discovery that refuses is *remembered*
    (`_route_why`) rather than raised here — a constructor that threw would
    turn an honest "this machine has no canceller loaded" into
    `import_implementation`'s broken-build refusal.
    """

    id = "pipewire"
    #: True where the stream must be pinned to a node pair and there is
    #: nothing sensible to open without one. `pipewire_apm` sets this False:
    #: no server at all is the ALSA path, not a failure.
    _requires_route = True
    #: True where bypass means reopening on a different node pair (the
    #: canceller is a node in the server's graph, so it cannot be switched
    #: off in place); False where the canceller is a filter of ours that we
    #: can simply skip.
    _reopen_to_bypass = True

    def __init__(self, api: _PortAudioApi | None = None,
                 pactl: _PulseApi | None = None,
                 on_audio: Callable[[np.ndarray], None] | None = None):
        self._api = api if api is not None else real_portaudio()
        self._pactl = pactl if pactl is not None else real_pactl()
        self.on_audio = on_audio or (lambda a: None)
        self._route: Route | None = None
        self._bypass_route: Route | None = None
        self._route_why = ""
        try:
            self._route, self._bypass_route = self._discover()
        except PipeWireUnavailable as e:
            self._route_why = str(e)
        self.capabilities = AudioCapabilities(
            duplex=True, cancels=True,
            # The one place a Linux candidate can honestly say no: where the
            # canceller is a node in someone else's graph and the server
            # will not say what it wraps, there is nowhere to reopen to.
            can_bypass=not self._reopen_to_bypass or self._bypass_route is not None,
            # Both candidates keep delivering capture while they render; a
            # duplex stream that stopped would fail its own self-check long
            # before the watchdog saw it (§2.11.4).
            half_duplex_while_rendering=False,
            capture_frame=CFG.VAD_FRAME,
        )
        self._stream: Optional[_Stream] = None
        self._lock = threading.Lock()
        self._input: DeviceId | None = None
        self._output: DeviceId | None = None
        self._last_check: tuple[bool, str] | None = None
        self._erle_db: float | None = None
        #: §2.11.2/FR-27. Set by `note_sink_adopted`; the session is the only
        #: thing that knows a transport has taken the sink.
        self._sink_adopted = False
        self._bypassed = False
        self._aec = None
        self._capture_rs = _capture_resampler()
        self._render_rs = _render_resampler()
        #: 16 kHz samples waiting to be cut into `CFG.VAD_FRAME` frames.
        self._pending = np.zeros(0, dtype=np.float32)
        #: 24 kHz samples `play()` has queued and the callback has not
        #: consumed. A list of blocks rather than one array: `play()` runs on
        #: the session's thread and must not spend its time copying a growing
        #: buffer while the audio callback waits on the lock.
        self._queue: list[np.ndarray] = []
        self._queued = 0
        #: Callbacks that raised and were swallowed to keep the stream alive,
        #: and the last reason. Surfaced by `self_check` — see `_callback`.
        self._late = 0
        self._last_fault = ""

    # -- the hooks the two candidates fill in -------------------------------

    def _discover(self) -> tuple[Route | None, Route | None]:
        """`(route, bypass_route)` for this candidate. Raises
        `PipeWireUnavailable` with the reason where the route this candidate
        needs cannot be had."""
        return None, None

    def _open_aec(self) -> None:
        """Attach a canceller of our own, where this candidate has one.

        The base class has none: `pipewire_echocancel` asks the user's own
        session to do it and checks the result, which is the whole of its
        mechanism.
        """
        self._aec = None

    def _why_not_cancelling(self) -> str:
        """The candidate-specific half of a pass-through verdict."""
        return "this stream reports no cancellation of its own"

    # -- services.Implementation's half, shared by both candidates ----------

    def start(self, input: DeviceId | None = None,
              output: DeviceId | None = None) -> None:
        """Open and start the duplex stream on the named pair.

        `input`/`output` are §2.11.1's device pair. On Linux a `DeviceId`
        *is* a node name, so an explicit one is checked against this
        candidate's route rather than searched for in a device table
        (`_route_for`); an id that contradicts the candidate's whole reason
        for existing refuses rather than silently opening something else.
        Neither given — which is every call today — takes the candidate's own
        discovered route.
        """
        self.stop()
        self._input, self._output = input, output
        self._last_check = None
        self._erle_db = None
        self._capture_rs.reset()
        self._render_rs.reset()
        self._pending = np.zeros(0, dtype=np.float32)
        with self._lock:
            self._queue.clear()
            self._queued = 0
        self._late, self._last_fault = 0, ""

        route = self._route_for(input, output)
        here, there = self._endpoints(route)
        where = str(route) if route is not None else "PortAudio's own default"
        try:
            stream = self._api.open(
                input=here, output=there, samplerate=ENGINE_RATE,
                blocksize=ENGINE_BLOCK, callback=self._callback, route=route)
            stream.start()
        except PipeWireUnavailable:
            raise
        except Exception as e:
            raise PipeWireUnavailable(
                f"could not open a {ENGINE_RATE} Hz duplex stream on "
                f"{where}: {e!r}") from e
        self._stream = stream
        self._open_aec()

    def verify(self) -> Availability:
        """§2.11.5's live check in the shape `select._build` calls it.

        Identical in role to `darwin.audio.coreaudio_vpio.verify`, and it
        matters more here than there: this is the call that decides between
        the two Linux candidates. A session whose `module-echo-cancel` is
        loaded but mis-configured — wrong master, or a sink it does not
        reference — opens `pipewire_echocancel`'s stream perfectly well and
        cancels nothing, and the only thing standing between that and a
        session that interrupts itself is this returning `no` so the selector
        moves on to `pipewire_apm`.

        **Cached the same way `darwin.audio.coreaudio_vpio.verify` is, per
        device pair, OS build and implementation** — see that docstring.
        `self.id` (`"pipewire_echocancel"` or `"pipewire_apm"`) keeps the two
        Linux candidates' verdicts separate the same way it keeps Windows'
        `wasapi_comms`/`wasapi_apm` separate. `self_check()` itself always
        measures; only this caller skips it on a cache hit.
        """
        from ...coupling import cached_verify, write_verify_pass
        cached = cached_verify(self.id)
        if cached is not None:
            detail, erle_db = cached
            self._last_check = (True, detail)
            self._erle_db = erle_db
            ui.event(ui.KIND_NOTICE,
                     f"[audio] canceller self-check skipped — cached pass "
                     f"for this device pair ({detail})", ui.DEBUG)
            return Availability.yes()
        ok, detail = self.self_check()
        if ok:
            write_verify_pass(self.id, detail, self._erle_db)
        return Availability.yes() if ok else Availability.no(detail)

    def stop(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            for call in (stream.stop, stream.close):
                try:
                    call()
                except Exception:
                    pass
        if self._aec is not None:
            try:
                self._aec.close()
            except Exception:
                pass
            self._aec = None

    def restart(self) -> None:
        """Tear the stream down and bring it back on the current default.

        `session.py:3894` and `:8682` call this on the selected device after
        a route change, exactly as they do on the Mac. Two tables can have
        gone stale in the meantime and both are rebuilt: PortAudio's, which
        is cached at initialisation, and this candidate's own node discovery
        — on Linux a `module-echo-cancel` can be loaded or unloaded while
        vori is running, and a reopen against the pair discovered at start-up
        would pin the stream to a node that is no longer there.

        `on_audio` survives deliberately — the ears are wired to this object
        and must not have to re-subscribe to keep hearing.
        """
        self.stop()
        self._refresh()
        try:
            self._route, self._bypass_route = self._discover()
            self._route_why = ""
        except PipeWireUnavailable as e:
            self._route, self._bypass_route = None, None
            self._route_why = str(e)
        self.start(self._input, self._output)

    def _refresh(self) -> None:
        """Let the real binding rebuild PortAudio's device table. The fake in
        the tests has nothing to rebuild and says so by not offering the
        hook."""
        fn = getattr(self._api, "refresh", None)
        if fn is not None:
            try:
                fn()
            except Exception:
                pass

    @property
    def alive(self) -> bool:
        return self._stream is not None

    # -- routing ------------------------------------------------------------

    def _route_for(self, input: DeviceId | None,
                   output: DeviceId | None) -> Route | None:
        """The node pair this `start()` will pin to.

        The bypass route wins while `bypassed()` is active *and* this
        candidate bypasses by reopening — that is the whole mechanism on
        `pipewire_echocancel`, where taking cancellation out of the path
        means opening the master devices instead of the virtual ones. A
        candidate whose canceller is a filter of ours keeps its own route
        throughout, because skipping the filter is all its bypass is.
        """
        route = self._route_while_bypassed() if self._bypassed else self._route
        if route is None:
            if self._bypassed and self._reopen_to_bypass:
                raise PipeWireUnavailable(
                    f"{self.id} cannot be bypassed on this machine — the "
                    f"master behind the echo-cancel node is not identifiable, "
                    f"so there is nowhere to reopen to")
            if self._requires_route:
                raise PipeWireUnavailable(
                    self._route_why or
                    f"{self.id} has no node pair to open on this machine")
            if input is not None or output is not None:
                raise PipeWireUnavailable(
                    f"{input or output!r} was asked for, but this machine has "
                    f"no sound server to resolve a node name against — "
                    f"refusing rather than opening whatever PortAudio's "
                    f"default happens to be (ADR 0035)")
            return None
        return Route(self._check_side(route.source, input, "input"),
                     self._check_side(route.sink, output, "output"),
                     route.why)

    def _route_while_bypassed(self) -> Route | None:
        """Where a bypassed stream opens. Only `_reopen_to_bypass` candidates
        move; the rest keep their own route and skip their filter instead."""
        return self._bypass_route if self._reopen_to_bypass else self._route

    def _check_side(self, chosen: str, asked: DeviceId | None, kind: str) -> str:
        """An explicit `DeviceId` against what this candidate routes to.

        ADR 0035's refusal rule, in the shape Linux gives it. Because a
        `DeviceId` here is the server's own node name, there is nothing to
        resolve — the only question is whether the id the caller named is the
        node this candidate must open, and an id that is not refuses. The
        subclasses say why in `_refuse_side`, because the reason is the whole
        difference between the two: one exists to be on the canceller and one
        exists not to be.
        """
        if asked is None or asked == chosen:
            return chosen
        raise PipeWireUnavailable(self._refuse_side(chosen, asked, kind))

    def _refuse_side(self, chosen: str, asked: DeviceId, kind: str) -> str:
        return (f"{asked!r} was asked for as the {kind}, but {self.id} is "
                f"pinned to {chosen!r} — refusing rather than opening a "
                f"different device (ADR 0035)")

    def _endpoints(self, route: Route | None) -> tuple[int | None, int | None]:
        """PortAudio indices for a route, or its own defaults without one.

        With a route, both sides are the same bridge device: the node within
        it is chosen by the environment, not by the index (module docstring).
        """
        if route is None:
            return self._api.default_pair()
        devices = self._api.devices()
        here = _bridge_index(devices, "max_input_channels")
        there = _bridge_index(devices, "max_output_channels")
        if here is None or there is None:
            raise PipeWireUnavailable(
                f"PortAudio lists no sound-server bridge device (looked for "
                f"{', '.join(BRIDGE_DEVICES)}), so a stream cannot be pinned "
                f"to {route}. Install the ALSA compatibility plugin — "
                f"`pipewire-alsa` or `pulseaudio-alsa` — or run without a "
                f"sound server and let Ginu open ALSA directly")
        return here, there

    # -- the audio callback -------------------------------------------------

    def _callback(self, indata, outdata, frames, timing, status) -> None:
        """One 10 ms engine block, both directions, on PortAudio's thread.

        Everything expensive is forbidden here and nothing in it allocates
        beyond the three small arrays the conversions need. The order is the
        one `_apm.Processor` documents and it is the order that makes an AEC
        work: the far-end reference goes in first, then the near-end block
        that may contain its echo — including when the far end is silence,
        because a gap in the reference timeline is what makes a converged
        filter fall apart.
        """
        try:
            render = self._next_render(frames)
            if self._aec is not None and not self._bypassed:
                self._aec.process_render(render)
            outdata[:, 0] = render

            captured = np.asarray(indata[:, 0], dtype=np.float32)
            if self._aec is not None and not self._bypassed:
                captured = self._aec.process_capture(captured)
            self._emit(self._capture_rs(captured))
        except Exception as e:
            # A raise out of a PortAudio callback aborts the stream, so this
            # is caught — but a swallowed exception is a canceller that
            # quietly stopped running, so it is counted and `self_check`
            # reports the count. Silence here is what would make a broken
            # callback indistinguishable from a quiet room.
            self._late += 1
            self._last_fault = repr(e)
            if CFG.DEBUG:
                ui.event("error", f"  [pipewire] callback: {e!r}", ui.DEBUG)

    def _next_render(self, frames: int) -> np.ndarray:
        """`frames` samples at `ENGINE_RATE`, drawn from the 24 kHz queue.

        Silence is zeros and never a gap (§2.11.3): an empty queue renders a
        block of zeros, which is also a reference block the canceller needs
        to see.
        """
        want = frames * CFG.TTS_SAMPLE_RATE // ENGINE_RATE
        with self._lock:
            take: list[np.ndarray] = []
            got = 0
            while self._queue and got < want:
                head = self._queue[0]
                need = want - got
                if len(head) <= need:
                    take.append(self._queue.pop(0))
                    got += len(head)
                else:
                    take.append(head[:need])
                    self._queue[0] = head[need:]
                    got += need
            self._queued = max(0, self._queued - got)
        block = (np.concatenate(take) if take else np.zeros(0, dtype=np.float32))
        if len(block) < want:
            block = np.concatenate(
                (block, np.zeros(want - len(block), dtype=np.float32)))
        wide = self._render_rs(block)
        if len(wide) < frames:
            # Only reachable if PortAudio ever calls back with an odd
            # `frames`, which a fixed `blocksize` says it will not. Padded
            # rather than left to raise: the exception would be swallowed by
            # the callback's own guard and the symptom would be a stream that
            # is silent for no stated reason.
            wide = np.concatenate(
                (wide, np.zeros(frames - len(wide), dtype=np.float32)))
        return wide[:frames]

    def _emit(self, pcm16k: np.ndarray) -> None:
        """Cut 16 kHz samples into exactly `CFG.VAD_FRAME` frames.

        The engine block is 10 ms (160 samples at 16 kHz) and a VAD frame is
        512, so no device block ever lines up with a frame and the remainder
        has to be carried. `ears.py` is entitled to assume every callback is
        exactly `CFG.VAD_FRAME` long (§2.11.3) and this is the only place
        that is made true.
        """
        self._pending = (pcm16k if not len(self._pending)
                         else np.concatenate((self._pending, pcm16k)))
        n = CFG.VAD_FRAME
        while len(self._pending) >= n:
            frame, self._pending = self._pending[:n], self._pending[n:]
            self.on_audio(frame)

    # -- PlaybackSink -------------------------------------------------------

    def play(self, audio: np.ndarray) -> None:
        """Queue float32 mono at `CFG.TTS_SAMPLE_RATE`. Never blocks."""
        block = np.ascontiguousarray(audio, dtype=np.float32)
        if not len(block):
            return
        with self._lock:
            self._queue.append(block)
            self._queued += len(block)

    def flush(self) -> None:
        """Barge-in: drop everything queued and go silent on the next block.

        The render resampler is deliberately *not* reset. Its state is the
        tail of audio already played; zeroing it would make the first block
        after a flush start from a discontinuity, which is an audible click
        at precisely the moment vori is being interrupted.
        """
        with self._lock:
            self._queue.clear()
            self._queued = 0

    # -- what a duplex unit is that a plain transport is not (§2.11.1) ------

    def opened(self) -> tuple[DeviceId, DeviceId]:
        """The pair this unit is running on, in `DeviceChanges`' vocabulary.

        Reports; never resolves (§2.11.7). This is the one implementation of
        the three that can answer exactly: the route it pinned the stream to
        *is* a pair of `DeviceId`s, because `linux/devices.py` mints ids from
        the same node names. With no route — the ALSA path — there is nothing
        this unit chose, so it asks the service that owns device identity and
        reports empty where even that has nothing to say.
        """
        route = self._route_while_bypassed() if self._bypassed else self._route
        if route is not None:
            return (self._input or route.source, self._output or route.sink)
        pair = self._current_pair()
        here = self._input or (pair.input.id if pair and pair.input else "")
        there = self._output or (pair.output.id if pair and pair.output else "")
        return here, there

    def cancellation(self) -> Cancellation:
        """The live verdict — §2.11.5's four states (FR-27).

        `_sink_adopted` is checked before `alive` for the reason
        `darwin/audio.py` states: once a transport owns the sink, this stream
        may still be running, but the microphone it hears is not this room's
        and the speaker it would cancel against is not the one playing.
        `inactive (remote sink adopted)` is the true sentence; `absent` would
        read as a broken machine.
        """
        if self._sink_adopted:
            return Cancellation("inactive", "remote sink adopted")
        if not self.alive:
            return Cancellation("absent", "the audio stream is not open")
        if self._bypassed:
            return Cancellation("inactive", "bypassed for a measurement")
        if self._last_check is None:
            return Cancellation("unverified",
                                "this stream has not been self-checked yet")
        ok, detail = self._last_check
        if ok:
            return Cancellation("active", erle_db=self._erle_db)
        return Cancellation("inactive", detail, self._erle_db)

    def note_sink_adopted(self, adopted: bool) -> None:
        """Told by `VoiceSession._bind_audio`, the single writer of
        `_active_transport`, whenever ownership of the sink changes.
        Bookkeeping for `cancellation()` alone — nothing here touches the
        stream, so `adopt_transport`'s owner-first ordering can call it
        without racing the audio thread."""
        self._sink_adopted = adopted

    def self_check(self, seconds: float = 1.2) -> tuple[bool, str]:
        """§2.11.5's three states, measured, on the candidate that is live.

        The same three the Mac's own check catches, and on Linux the third is
        the expected outcome for a large share of sessions rather than a rare
        flake: most distributions ship `module-echo-cancel` and do not load
        it (§2.11.9), so a stream that opens cleanly and cancels nothing is
        the normal state of a default install. This measurement is the only
        thing that tells those two apart, and failing it is how the selector
        is told to go and try `pipewire_apm`.

        1. **frames arriving at rate** — a trickling stream is one about to
           stop;
        2. **not digital silence** — a muted source, or PipeWire's dummy
           driver with no hardware behind it, yields a stream of exact zeros
           rather than an error;
        3. **cancelling, not passing through** — measured the same way the
           Mac and Windows measure it, as the probe's return against the room
           floor. **This is the whole of FR-29**: the verdict carries the
           measurement, never a bare `True`.
        """
        self._last_check = None
        self._erle_db = None
        verdict = self._measure(seconds)
        self._last_check = verdict
        return verdict

    def _measure(self, seconds: float) -> tuple[bool, str]:
        if not self.alive:
            return False, "the audio stream is not open"
        self._late, self._last_fault = 0, ""

        seen: list[np.ndarray] = []
        previous, self.on_audio = self.on_audio, lambda a: seen.append(a)
        time.sleep(seconds)
        self.on_audio = previous

        # Ahead of "no frames arrived", deliberately. A swallowed callback
        # fault is a *recorded cause*; an empty frame list is a symptom that
        # fault produces, and reporting the symptom would send whoever reads
        # it looking at the device instead of at the exception we already
        # caught.
        if self._late:
            return False, (
                f"{self._late} audio callbacks raised and were swallowed to "
                f"keep the stream alive — the last was {self._last_fault}; "
                f"this unit is not processing audio reliably")
        if not seen:
            return False, (
                "no audio frames arrived from the stream — the device opened "
                "but is delivering nothing")
        audio = np.concatenate(seen)
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        # Against a threshold rather than `== 0.0`, for `darwin/audio.py`'s
        # reason: a dead path is exact zeros, but a broken conversion can
        # carry dither alone, and a working mic's own thermal noise sits
        # orders of magnitude above 1e-6.
        if peak < 1e-6:
            source = self._route.source if self._route else "the default source"
            return False, (
                f"the capture stream is silent — the input path is delivering "
                f"exact zeros.\n"
                f"  Linux has no microphone permission to grant "
                f"(`linux/mic.py` is `no_prompt`), so this is the device "
                f"itself: check `pactl list sources` for `Mute: yes` on "
                f"{source}, and that the server is not running on its dummy "
                f"driver with no hardware behind it.")
        expected = seconds * CFG.SAMPLE_RATE
        if len(audio) < expected * 0.5:
            return False, (
                f"capture is trickling ({len(audio)} samples in "
                f"{seconds:.1f}s, expected ~{int(expected)}) — the stream is "
                f"not healthy")

        floor = max(_rms(audio), 1e-6)
        from ...coupling import _probe_signal

        heard: list[np.ndarray] = []
        previous, self.on_audio = self.on_audio, lambda a: heard.append(a)
        self.play(_probe_signal(0.5, CFG.TTS_SAMPLE_RATE))
        time.sleep(0.15)          # let the first samples reach the device
        heard.clear()             # ...and measure only the steady part
        time.sleep(0.6)
        self.on_audio = previous

        returned = _rms(np.concatenate(heard)) if heard else 0.0
        leak = returned / floor
        # Floor-relative, in dB, exactly as `darwin/audio.py` and
        # `windows/audio.py` compute it — positive means the burst came back
        # below the room floor, which is a canceller working; negative is
        # pass-through. Keeping all three implementations' `erle_db` on one
        # definition is what lets the report compare sessions across targets.
        self._erle_db = -20.0 * math.log10(max(leak, 1e-9))
        if leak > CFG.AEC_MAX_LEAK:
            return False, (
                f"echo cancellation is not engaging — probe returned "
                f"{leak:.0f}x over the room floor (limit "
                f"{CFG.AEC_MAX_LEAK:.0f}x); {self._why_not_cancelling()}")
        return True, (f"capture live (peak {peak:.4f}, probe {leak:.1f}x "
                      f"floor, {self._erle_db:+.0f} dB)")

    @contextlib.contextmanager
    def bypassed(self) -> Iterator[None]:
        """Take cancellation out of the path for the duration (§2.11.8).

        Two mechanisms, one per candidate, and `_reopen_to_bypass` says
        which: where the canceller is a node in the server's graph, the only
        way out is to reopen the stream on the master devices behind it;
        where it is a filter of ours, the callback simply skips it.

        **What this *can* promise, and Windows cannot.** `wasapi_comms` has
        to note that `eStreamOptionRaw` is a request Windows may ignore with
        no readback. Here there is no request: routing to the master node is
        routing to a different device, and a stream that opened on it is not
        going through the canceller. The Linux bypass is therefore provable
        in the one case it exists — and where it does not exist, because the
        server will not say what the virtual node wraps,
        `capabilities.can_bypass` is `False` and `coupling.measure` refuses
        with the reason instead of reading a cancelled room as an uncoupled
        one.

        The stream comes back afterwards. If it cannot, that is reported
        rather than raised over whatever the caller was doing, and
        `cancellation()` then answers `absent`.
        """
        if self._bypassed:
            raise PipeWireUnavailable(
                "bypassed() is already active — nesting it would restore "
                "cancellation at the inner block's exit, while the outer "
                "block believed it was still measuring a bare room")
        if not self.capabilities.can_bypass:
            why = self._route_why or (
                "the master behind the echo-cancel node is not identifiable, "
                "so there is nowhere to reopen to")
            raise PipeWireUnavailable(
                f"{self.id} cannot take its canceller out of the path on this "
                f"machine: {why}. Refusing rather than measuring a cancelled "
                f"room and reporting it as an uncoupled one (§2.11.8)")
        was_running = self.alive
        self._bypassed = True
        try:
            if self._reopen_to_bypass and was_running:
                self._reopen()
            yield
        finally:
            self._bypassed = False
            if self._reopen_to_bypass and was_running:
                try:
                    self._reopen()
                except PipeWireUnavailable as e:
                    ui.event("error",
                             f"the echo canceller did not come back after a "
                             f"bypassed measurement: {e}", ui.QUIET)

    def _reopen(self) -> None:
        """Reopen the stream on whatever `_route_for()` now asks for, keeping
        the device pair and the subscriber. Separate from `start()` so the
        bypass cannot accidentally re-run node discovery mid-probe — a
        `module-echo-cancel` unloaded during a coupling measurement would
        otherwise change what the outer block thinks it is measuring."""
        self.stop()
        self.start(self._input, self._output)

    def latency(self) -> AudioLatency:
        """What §2.12's budget can have from this implementation.

        `capture_ms` is PortAudio's own stream figure plus the two delays
        this module adds itself — the 10 ms engine block and the capture
        filter's group delay. Where a canceller of ours is in the path its
        algorithmic delay is inside the stream figure already, because AEC3
        runs inside the callback. Where the *server's* canceller is in the
        path (`pipewire_echocancel`) its delay is inside PortAudio's figure
        too, because the virtual node is what the stream is opened on.

        `playback_queue_ms` is what `flush()` would discard, counted from the
        queue itself rather than modelled from a drain clock: this side owns
        the queue, so the number is exact, and the device's own buffer is
        added because barge-in has to wait for that too.
        """
        here, there = self._stream_latency()
        with self._lock:
            queued = self._queued
        return AudioLatency(
            capture_ms=1000.0 * (here
                                 + ENGINE_BLOCK / ENGINE_RATE
                                 + self._capture_rs.group_delay_samples
                                 / CFG.SAMPLE_RATE),
            playback_queue_ms=1000.0 * (queued / CFG.TTS_SAMPLE_RATE + there),
        )

    def _stream_latency(self) -> tuple[float, float]:
        """PortAudio's figures in seconds, or zeros with no stream open.

        Zeros rather than a guess: `latency()` is read into a budget, and a
        plausible-looking constant standing in for a closed stream is how a
        budget quietly stops describing the machine it is running on.
        """
        if self._stream is None:
            return 0.0, 0.0
        got = getattr(self._stream, "latency", (0.0, 0.0))
        if isinstance(got, (tuple, list)) and len(got) == 2:
            return float(got[0]), float(got[1])
        return float(got), float(got)

    def _current_pair(self):
        """What `DeviceChanges` says the current default pair is, or None.

        This service never resolves a device itself (FR-32, §2.11.7); it asks
        the one that owns the statement. An absent device service is not an
        error here — the ALSA path still has a default — so this answers None
        and `opened()` reports empty rather than inventing a name.
        """
        from ...capability import is_absent
        from .. import select as platform_select
        try:
            changes = platform_select.use(S.DEVICE_CHANGES)
        except Exception:
            return None
        return None if is_absent(changes) else changes.current()


_bridge_index = route_env.bridge_index


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x.astype(np.float64))))) if len(x) else 0.0
