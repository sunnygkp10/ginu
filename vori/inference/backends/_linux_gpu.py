"""Which graphics cards a Linux machine has, read from sysfs. Linux plan L26.

The start-up report names the GPU a user has even when Ginu cannot use it:
`gpu: none (AMD Radeon found; Ginu has no accelerated speech for it on Linux
yet)`. That sentence is shown on the machine panel and never spoken. This
module is its reader: one small file read per card, no subprocess, no
driver call, no runtime import, so it is safe on the report's path and on a
machine with no GPU at all.

Each `/sys/class/drm/card<N>/device/vendor` holds the PCI vendor id
(`0x10de\\n`); `device` beside it holds the PCI device id. Connector entries
(`card0-HDMI-A-1`) are skipped, and two `card*` nodes on one PCI device count
once. A missing or unreadable tree is no cards, never an error: the report
then prints `gpu: none`.

The CUDA probe's cache key reads the NVIDIA cards from here too (L30: "a
changed card forces a new probe"), because it must be computable without
spawning anything.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

#: Where the kernel lists display devices.
DRM_ROOT = "/sys/class/drm"

NVIDIA, AMD, INTEL = 0x10DE, 0x1002, 0x8086

#: The vendors worth a name on a support call. Anything else prints its id.
VENDOR_NAMES = {NVIDIA: "NVIDIA", AMD: "AMD Radeon", INTEL: "Intel"}

#: Emulated display adapters: virtio, QEMU's standard VGA, VMware,
#: VirtualBox, Hyper-V, Cirrus. None of them is a GPU worth asking about.
VIRTUAL_VENDORS = frozenset({0x1AF4, 0x1234, 0x15AD, 0x80EE, 0x1414, 0x1013})

_CARD = re.compile(r"card\d+$")


@dataclass(frozen=True)
class Card:
    vendor_id: int
    device_id: int
    node: str           # "card0"

    @property
    def virtual(self) -> bool:
        return self.vendor_id in VIRTUAL_VENDORS

    @property
    def name(self) -> str:
        if self.virtual:
            return "a virtual display adapter"
        return VENDOR_NAMES.get(self.vendor_id, f"vendor 0x{self.vendor_id:04x}")


def _hex(path: str) -> int | None:
    try:
        with open(path, encoding="ascii") as f:
            return int(f.read().strip(), 16)
    except (OSError, ValueError):
        return None


def cards(root: str | None = None) -> list[Card]:
    """Every display device under `root` (default `DRM_ROOT`), in card
    order. Never raises."""
    root = DRM_ROOT if root is None else root
    try:
        names = sorted((n for n in os.listdir(root) if _CARD.match(n)),
                       key=lambda n: int(n[4:]))
    except OSError:
        return []
    out, seen = [], set()
    for n in names:
        dev = os.path.join(root, n, "device")
        vendor = _hex(os.path.join(dev, "vendor"))
        if vendor is None:
            continue
        try:
            real = os.path.realpath(dev)
        except OSError:
            real = dev
        if real in seen:
            continue
        seen.add(real)
        out.append(Card(vendor, _hex(os.path.join(dev, "device")) or 0, n))
    return out


def nvidia_fingerprint(root: str | None = None) -> str:
    """`10de:2236,10de:1eb8` — the NVIDIA cards present, for a cache key."""
    found = sorted(f"{c.vendor_id:04x}:{c.device_id:04x}"
                   for c in cards(root) if c.vendor_id == NVIDIA)
    return ",".join(found) or "-"


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else (
        ", ".join(names[:-1]) + " and " + names[-1])


def summary(found: list[Card], *, cuda_target: bool) -> str:
    """The `gpu:` line's value when no accelerator verdict says more.

    `cuda_target` is whether this target has an NVIDIA speech path at all
    (Linux x64); on any other target an NVIDIA card is named like the rest.
    """
    if not found:
        return "none"
    real = [c for c in found if not c.virtual]
    if not real:
        return "none (virtual display adapter only)"
    names = list(dict.fromkeys(c.name for c in real))
    if cuda_target and any(c.vendor_id == NVIDIA for c in real):
        return (f"none ({_join(names)} found; GPU speech has not checked the "
                f"NVIDIA card)")
    it = "it" if len(names) == 1 else "them"
    return (f"none ({_join(names)} found; Ginu has no accelerated speech for "
            f"{it} on Linux yet)")
