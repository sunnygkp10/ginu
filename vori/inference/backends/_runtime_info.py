"""What the loaded inference runtimes say about themselves, for the start-up
report.

Not a backend — the leading underscore says so, same as `_ort.py` — but the
one place `report.py` can learn a runtime's version, thread count and CPU
kernels without importing a runtime above the seam.

**It never imports a runtime that is not already loaded.** It reads
`sys.modules`, so a machine whose roles never touched torch reports no torch
rather than paying a two-second import to say so. By the time the report is
built every selected backend has run its warm-up pass, so whatever is in use
is already there.
The surface-latency note (item 5) is why this exists: the first Windows ARM64
session could not say whether torch was native or emulated, how many threads it
ran, or which CPU kernels its wheel was built with, and every one of those was a guess.
"""
from __future__ import annotations

import sys

#: The `torch.__config__.show()` keys worth a line: which BLAS the wheel
#: links and whether the oneDNN/ACL paths exist. The rest is build trivia.
_TORCH_CONFIG_KEYS = ("BLAS_INFO", "LAPACK_INFO", "USE_MKLDNN", "USE_OPENMP")


def describe() -> dict:
    """`{"onnxruntime": {...}, "torch": {...}}` for whichever are loaded.
    Never raises: a runtime that cannot answer a question omits the key."""
    out: dict = {}
    ort = sys.modules.get("onnxruntime")
    if ort is not None:
        info: dict = {}
        try:
            info["version"] = ort.__version__
            info["providers"] = list(ort.get_available_providers())
        except Exception:
            pass
        out["onnxruntime"] = info
    torch = sys.modules.get("torch")
    if torch is not None:
        info = {}
        try:
            info["version"] = torch.__version__
            info["threads"] = int(torch.get_num_threads())
            info["interop_threads"] = int(torch.get_num_interop_threads())
        except Exception:
            pass
        try:
            info["cpu_capability"] = torch.backends.cpu.get_cpu_capability()
        except Exception:
            pass
        try:
            info.update(_torch_config(torch.__config__.show()))
        except Exception:
            pass
        out["torch"] = info
    return out


def _torch_config(text: str) -> dict:
    """The `_TORCH_CONFIG_KEYS` out of `torch.__config__.show()`'s
    `Build settings:` line, which is `KEY=value, KEY=value, …`."""
    found: dict = {}
    for part in text.replace("\n", ",").split(","):
        key, sep, value = part.strip().partition("=")
        key = key.split()[-1] if key.split() else ""   # "Build settings: X"
        if sep and key in _TORCH_CONFIG_KEYS:
            found[key.lower()] = value.strip()
    return found


def torch_threads() -> int | None:
    """torch's intra-op thread count if torch is loaded, else `None`."""
    torch = sys.modules.get("torch")
    if torch is None:
        return None
    try:
        return int(torch.get_num_threads())
    except Exception:
        return None


def version(name: str) -> str:
    """`"<name> <version>"` for a loaded runtime, or just `name`. A name
    with a variant after a hyphen (`onnxruntime-dml`) reads the version of
    the module before it."""
    mod = sys.modules.get(name) or sys.modules.get(name.split("-")[0])
    v = getattr(mod, "__version__", "") if mod is not None else ""
    return f"{name} {v}" if v else name
