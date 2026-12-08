"""GPU utilisation for the system overview — macOS only, no admin rights.

Reads the "Device Utilization %" counter out of the IOAccelerator's
PerformanceStatistics via `ioreg` (no sudo, no powermetrics). One short
subprocess per sample, always with a timeout. Anything that stops a clean
read — not macOS, no ioreg, a timeout, a missing or odd value — answers
None, and the overview then hides the GPU row rather than show a 0 or a
stale number. The first failure is logged once; later ones stay quiet.
"""
from __future__ import annotations

import re
import subprocess
import sys
import time

_TIMEOUT_S = 1.5
_DEVICE_UTIL = re.compile(r'"Device Utilization %"\s*=\s*(\d+)')
_warned = False
_RETRY_AFTER_S = 60.0       # a failing read isn't retried every sample
_blocked_until = 0.0


def _warn_once(why: str) -> None:
    global _warned
    if _warned:
        return
    _warned = True
    try:
        print(f"   gpu: utilisation unavailable ({why}) — row hidden", file=sys.stderr)
    except Exception:
        pass


def parse_device_utilization(text: str) -> int | None:
    """The busiest accelerator's "Device Utilization %" in an ioreg dump,
    clamped to 0-100, or None when no accelerator reports one."""
    vals = [int(m) for m in _DEVICE_UTIL.findall(text or "")]
    if not vals:
        return None
    return max(0, min(100, max(vals)))


def read_gpu_pct() -> int | None:
    """Current GPU utilisation as a whole percent, or None if unreadable."""
    global _blocked_until
    if sys.platform != "darwin" or time.monotonic() < _blocked_until:
        return None
    try:
        out = subprocess.run(
            ["ioreg", "-r", "-d", "1", "-w0", "-c", "IOAccelerator"],
            capture_output=True, text=True, timeout=_TIMEOUT_S, check=True,
        ).stdout
    except Exception as e:  # missing binary, timeout, non-zero exit, anything
        _blocked_until = time.monotonic() + _RETRY_AFTER_S
        _warn_once(type(e).__name__)
        return None
    pct = parse_device_utilization(out)
    if pct is None:
        _blocked_until = time.monotonic() + _RETRY_AFTER_S
        _warn_once("no Device Utilization % in ioreg output")
    return pct
