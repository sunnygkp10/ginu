"""GPU utilisation for the system overview (vori/gpu_util.py).

A captured ioreg PerformanceStatistics line parses to its "Device
Utilization %"; anything that isn't a clean read — wrong OS, no ioreg, a
timeout, output with no counter — answers None, never 0, and the failure
is logged once.

Run:  python scripts/test_gpu_util.py   (or pytest)
"""
from __future__ import annotations

import os
import subprocess
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vori import gpu_util  # noqa: E402

# Captured from `ioreg -r -d 1 -w0 -c IOAccelerator` on an Apple M5.
SAMPLE = '''+-o AGXAcceleratorG17G  <class AGXAcceleratorG17G, id 0x10000067f, registered, matched, active, busy 0 (3608 ms), retain 61>
    {
      "model" = "Apple M5"
      "PerformanceStatistics" = {"In use system memory (driver)"=0,"Alloc system memory"=15115911168,"Tiler Utilization %"=3,"recoveryCount"=0,"lastRecoveryTime"=0,"Renderer Utilization %"=44,"TiledSceneBytes"=3342336,"Device Utilization %"=96,"SplitSceneCount"=0,"Allocated PB Size"=104333312,"In use system memory"=10535239680}
    }
'''


def _reset():
    gpu_util._warned = False
    gpu_util._blocked_until = 0.0


def test_parses_device_utilization_not_renderer_or_tiler():
    assert gpu_util.parse_device_utilization(SAMPLE) == 96


def test_no_counter_is_none_not_zero():
    assert gpu_util.parse_device_utilization("") is None
    assert gpu_util.parse_device_utilization('"Tiler Utilization %"=3') is None


def test_read_uses_ioreg_with_a_timeout():
    _reset()
    done = subprocess.CompletedProcess([], 0, stdout=SAMPLE)
    with mock.patch.object(sys, "platform", "darwin"), \
            mock.patch("subprocess.run", return_value=done) as run:
        assert gpu_util.read_gpu_pct() == 96
    assert run.call_args.kwargs["timeout"] > 0


def test_failed_read_yields_none_and_logs_once(capsys=None):
    _reset()
    with mock.patch.object(sys, "platform", "darwin"), \
            mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("ioreg", 1)) as run:
        assert gpu_util.read_gpu_pct() is None
        assert gpu_util.read_gpu_pct() is None      # backed off: no second spawn
    assert run.call_count == 1
    assert gpu_util._warned


def test_garbage_output_yields_none():
    _reset()
    done = subprocess.CompletedProcess([], 0, stdout="nothing useful")
    with mock.patch.object(sys, "platform", "darwin"), \
            mock.patch("subprocess.run", return_value=done):
        assert gpu_util.read_gpu_pct() is None


def test_other_platforms_never_spawn():
    _reset()
    for plat in ("linux", "win32"):
        with mock.patch.object(sys, "platform", plat), \
                mock.patch("subprocess.run") as run:
            assert gpu_util.read_gpu_pct() is None
        run.assert_not_called()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ✓ {fn.__name__}")
