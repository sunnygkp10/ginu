#!/usr/bin/env python3
"""Mac and Linux are untouched by Windows GPU speech. Windows GPU build
tasks W19 (§7).

Pinned by value, so a change that reaches these targets fails here rather
than in a user's session:

  - the Mac's STT row is `(mlx_whisper,)` and the `*` row is `(ct2,)`;
  - Linux STT rows are exactly `EXPECTED_LINUX_STT_ROWS` (none today);
  - `stt_whisper_dml.available()` off Windows is `no("not Windows")` and
    spawns no process;
  - `_accel.gpu()` off Windows is `GPU_NONE` without reading or writing
    `local.json`;
  - `weights._builtin_weights()` off Windows has no `whisper_dml` row, even
    with an ok GPU verdict lying on disk;
  - `budget.warm` on a CPU (or the Mac's `apple`) backend creates no thread;
  - `tier.run` on a CPU row still persists.

It must pass before and after the Windows activation commit (W20), which
touches only Windows rows. The Linux activation commit (Linux plan L33)
adds a `linux-x64` row; that commit, and only that one, changes
`EXPECTED_LINUX_STT_ROWS` below.

Run:  python scripts/test_inference_other_targets_unchanged.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASS, FAIL = "\033[32m  ok\033[0m", "\033[31mFAIL\033[0m"
_results: list[bool] = []


def check(name: str, ok, detail: object = "") -> None:
    _results.append(bool(ok))
    print(f"{PASS if ok else FAIL}  {name}")
    if not ok and detail != "":
        print(f"        {detail}")


os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-unchanged-")

from vori import capability  # noqa: E402
from vori.capability import ANY, OVERRIDE_ENV  # noqa: E402
from vori.inference import budget, roles, select, tier, weights  # noqa: E402
from vori.inference.backends import _accel  # noqa: E402
from vori.inference.backends import stt_whisper_dml as D  # noqa: E402
from vori.storage import paths  # noqa: E402

os.environ.pop(OVERRIDE_ENV, None)

#: The Linux STT rows this build ships, as (target, candidate names). Empty
#: until the Linux GPU activation commit (Linux plan L33), which sets it to
#: {"linux-x64": ("ct2_cuda", "ct2")} in the same commit that adds the row.
#: Nothing else may change it.
EXPECTED_LINUX_STT_ROWS: dict[str, tuple[str, ...]] = {
    "linux-x64": ("ct2_cuda", "ct2"),
}

OTHER = {
    "darwin-arm64": roles.Hardware(os="darwin", arch="arm64", cpu_cores=10,
                                   gpu=roles.GPU_APPLE),
    "linux-x64": roles.Hardware(os="linux", arch="x64", cpu_cores=8,
                                gpu=roles.GPU_NONE),
    "linux-arm64": roles.Hardware(os="linux", arch="arm64", cpu_cores=4,
                                  gpu=roles.GPU_NONE),
}

# ---------------------------------------------------------------------------
print("\n\033[1m1. the candidate table\033[0m")
stt = select.CANDIDATES[roles.STT]
names = lambda row: tuple(c.name for c in row)  # noqa: E731
check("darwin-arm64's STT row is (mlx_whisper,)",
      names(stt["darwin-arm64"]) == ("mlx_whisper",), names(stt["darwin-arm64"]))
check("the * row is (ct2,)", names(stt[ANY]) == ("ct2",), names(stt[ANY]))
linux_rows = {k: names(v) for k, v in stt.items() if k.startswith("linux-")}
check(f"Linux STT rows are exactly {EXPECTED_LINUX_STT_ROWS or 'none'} "
      "(only the Linux activation commit, L33, changes this)",
      linux_rows == EXPECTED_LINUX_STT_ROWS, linux_rows)
for t in OTHER:
    row = names(capability.row_for(stt, t))
    check(f"{t} resolves to {row} — no whisper_dml in it",
          "whisper_dml" not in row, row)

# ---------------------------------------------------------------------------
print("\n\033[1m2. the GPU backend and the probe stay off these targets\033[0m")
spawns = _accel.spawns
reads = []
real_read = _accel._read_all
_accel._read_all = lambda: reads.append((_t[0], 1)) or real_read()
_t = [""]
try:
    for t, hw in OTHER.items():
        _t[0] = t
        # select._gpu() asks the accelerator about the *host's* target, not
        # the Hardware it is handed; pin the host to the target under test so
        # a linux-x64 CI runner is not charged a linux-x64 read to "arm64".
        _pin = mock.patch.object(capability, "target_key",
                                 lambda *a, _t=t, **k: _t)
        _pin.start()
        av = D.available(hw)
        check(f"stt_whisper_dml.available() on {t}: no('not Windows')",
              (av.ok, av.reason) == (False, "not Windows"), av)
        check(f"_accel.gpu() on {t} is GPU_NONE", _accel.gpu(t) == roles.GPU_NONE)
        check(f"select._gpu on {t} answers as before",
              select._gpu(hw.os, hw.arch)
              == (roles.GPU_APPLE if t == "darwin-arm64" else roles.GPU_NONE))
        _pin.stop()
finally:
    mock.patch.stopall()
    _accel._read_all = real_read
check("...and no process was spawned", _accel.spawns == spawns,
      _accel.spawns - spawns)
# linux-x64 reads the verdict slot from L33 on: its row names ct2_cuda, so
# the CUDA provider applies there. The Mac and linux-arm64 never read it.
check("...and the verdict slot was never read on the Mac or linux-arm64",
      [r for r in reads if r[0] != "linux-x64"] == [], reads)
check("...and local.json was never written", not paths.local_json().exists())

# A stray ok verdict on disk changes nothing here.
_accel.record(_accel.cache_key("dml", "device"),
              _accel.Verdict(ok=True, stage="dml-device", provider="dml"))
for t in OTHER:
    with mock.patch.object(capability, "target_key", lambda *a, _t=t, **k: _t):
        rows = [r for r in weights._builtin_weights()
                if r.get("backend") == "whisper_dml"]
    check(f"weights._builtin_weights() on {t} has no whisper_dml row", rows == [])

# ---------------------------------------------------------------------------
print("\n\033[1m3. CPU warm-ups and the tier record are as they were\033[0m")
made = []
real_thread = threading.Thread


class Counting(real_thread):
    def __init__(self, *a, **k):
        made.append(k.get("name"))
        super().__init__(*a, **k)


hw = OTHER["linux-x64"]
for device in ("cpu", "apple"):
    sel = select.choose(roles.STT, overrides={"stt": "fixture"}, hardware=hw,
                        target=hw.target)
    sel.backend.device = device
    made.clear()
    threading.Thread = Counting
    try:
        budget.warm({roles.STT: sel})
    finally:
        threading.Thread = real_thread
    check(f"budget.warm on a device='{device}' backend creates no thread",
          made == [], made)
check("'apple' (the Mac's mlx) is not an accelerated device",
      not roles.is_accelerated(type("B", (), {"device": "apple"})()))

for t in ("linux-x64", "darwin-arm64"):
    os.environ["VORI_HOME"] = tempfile.mkdtemp(prefix="vori-test-unchanged-")
    st = tier.run(t, False, lambda: 3.1, backend="ct2", measured_tier="turbo")
    check(f"tier.run on a CPU row on {t} still persists",
          tier.read() is not None and tier.read().tier == st.tier, st)

print(f"\n  \033[1m{sum(_results)}/{len(_results)} passed\033[0m")
sys.exit(0 if all(_results) else 1)
