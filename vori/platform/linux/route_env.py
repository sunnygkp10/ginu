"""The environment a PCM open is routed by, and the lock that keeps two opens
from seeing each other's (L19).
Which sound-server node an ALSA stream lands on is decided at `snd_pcm_open`
time by environment variables the ALSA plugin reads: `PULSE_SOURCE` and
`PULSE_SINK` for the *pulse* plugin, and `PIPEWIRE_NODE` for the *pipewire*
one (A10 : which of the two a given desktop's
`default` PCM goes through is not known until L22 measures it, so both
families are set). The variables are the process's, so the mutation is held
under one lock, taken for exactly the open and released straight after, and
the previous values are put back -- including "was not set" -- even when the
open raises.

`linux/audio.py`'s duplex stream and `legacy_audio_index`'s plain legs share
this lock and these helpers, so they cannot interleave.
"""
from __future__ import annotations

import contextlib
import os
import threading
from typing import Iterator

__all__ = ["ROUTE_LOCK", "BRIDGE_DEVICES", "bridge_index", "route_environment",
           "apply_route", "restore_route", "routed"]

#: Held across the environment mutation an open makes and nothing else.
ROUTE_LOCK = threading.Lock()

#: PortAudio's names for the sound server, most specific first. `default` is
#: last because on a machine with no server plugin it is a raw ALSA PCM,
#: which is a correct thing to open and a wrong thing to route through.
BRIDGE_DEVICES = ("pipewire", "pulse", "default")

_VARIABLES = ("PULSE_SOURCE", "PULSE_SINK", "PIPEWIRE_NODE")


def bridge_index(devices: list[dict], channels: str) -> int | None:
    """The PortAudio index of the sound-server bridge, most specific first.
    `devices` rows carry `index`, `name` and `max_*_channels`."""
    for wanted in BRIDGE_DEVICES:
        for d in devices:
            if (d.get("name", "") or "").strip().lower() == wanted \
                    and d.get(channels, 0) > 0:
                return int(d["index"])
    return None


def route_environment(*, source: str | None = None, sink: str | None = None,
                      node: str | None = None) -> dict[str, str]:
    """The variables that pin one open. `node` is the single node a
    one-directional stream is aimed at (`PIPEWIRE_NODE` names one node, so a
    duplex open must not set it)."""
    env: dict[str, str] = {}
    if source:
        env["PULSE_SOURCE"] = source
    if sink:
        env["PULSE_SINK"] = sink
    if node:
        env["PIPEWIRE_NODE"] = node
    return env


def apply_route(env: dict[str, str]) -> dict[str, str | None]:
    """Set `env`, returning what was there before for every variable this
    module owns (`None` for "was not set"), so a session launched with them
    already exported gets them back unchanged."""
    previous = {k: os.environ.get(k) for k in _VARIABLES}
    os.environ.update(env)
    return previous


def restore_route(previous: dict[str, str | None]) -> None:
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@contextlib.contextmanager
def routed(env: dict[str, str]) -> Iterator[None]:
    """Hold the lock, pin the open, and always put the environment back."""
    with ROUTE_LOCK:
        previous = apply_route(env)
        try:
            yield
        finally:
            restore_route(previous)
