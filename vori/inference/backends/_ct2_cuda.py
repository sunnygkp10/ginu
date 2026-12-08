"""Opening CTranslate2 on an NVIDIA GPU: shared by the decode probe (Linux
plan L30, in a child) and the `ct2_cuda` backend (L31, in the session).

Two steps, both here so the probe proves exactly what the backend does:

1. **Preload the fetched cuBLAS by full path**, `RTLD_GLOBAL`, a library
   before the one that needs it (`weights.CUDA_LIBS`). CTranslate2 opens
   `libcublas.so.12` by soname when its first GPU matrix multiply runs; a
   library already loaded under that soname satisfies the lookup (A15,
   unverified until L36), so nothing is installed system-wide and
   `LD_LIBRARY_PATH` is never touched.
2. **Open faster-whisper's model on `cuda` in `float16`**, after asking
   CTranslate2 how many CUDA devices it sees and whether float16 is
   supported there. turbo only: the GPU candidate has one tier.

Every failure raises `CudaUnavailable` with a sentence; `transient` marks
one worth retrying later (out of video memory: Linux plan D17). Nothing is
imported at module scope.
"""
from __future__ import annotations

import os
from pathlib import Path

#: How a library is opened. A test replaces it.
_dlopen = None

#: Error text that means the card is busy, not broken (D17).
_TRANSIENT = ("out of memory", "cuda_error_out_of_memory",
              "cublas_status_alloc_failed", "cudaerrormemoryallocation")

COMPUTE_TYPE = "float16"


class CudaUnavailable(RuntimeError):
    def __init__(self, why: str, *, transient: bool = False) -> None:
        super().__init__(why)
        self.why = why
        self.transient = transient


def is_transient(text: str) -> bool:
    t = str(text).lower()
    return any(s in t for s in _TRANSIENT)


def _open_lib(path: str):
    if _dlopen is not None:
        return _dlopen(path)
    import ctypes

    return ctypes.CDLL(path, mode=getattr(os, "RTLD_GLOBAL", 0)
                       | getattr(os, "RTLD_NOW", 0))


def preload(libs_dir: "str | os.PathLike | None" = None) -> list:
    """Load every fetched CUDA library by full path. Raises
    `CudaUnavailable` naming the one that would not load."""
    from .. import weights

    d = Path(libs_dir) if libs_dir is not None else weights.cuda_libs_dir()
    handles = []
    for name in weights.CUDA_LIBS:
        p = d / name
        if not p.is_file():
            raise CudaUnavailable(f"{name} is not in {d}")
        try:
            handles.append(_open_lib(str(p)))
        except OSError as e:
            text = str(e).strip().splitlines()
            raise CudaUnavailable(
                f"{name} would not load: {text[-1] if text else e}") from e
    return handles


def check_runtime(device_index: int = 0) -> dict:
    """CTranslate2's own view: CUDA devices and compute types. Raises
    `CudaUnavailable` when it sees no device or no float16."""
    import ctranslate2

    n = int(ctranslate2.get_cuda_device_count())
    if n <= 0:
        raise CudaUnavailable("CTranslate2 sees no CUDA device")
    if device_index >= n:
        raise CudaUnavailable(f"CTranslate2 sees {n} CUDA device(s); card "
                              f"{device_index} is not one of them")
    types = sorted(ctranslate2.get_supported_compute_types("cuda",
                                                           device_index))
    if COMPUTE_TYPE not in types:
        raise CudaUnavailable(f"CTranslate2 has no {COMPUTE_TYPE} on this "
                              f"card ({', '.join(types) or 'nothing'})")
    return {"cuda_devices": n, "compute_types": types}


def open_model(model_dir: "str | os.PathLike", device_index: int = 0,
               libs_dir: "str | os.PathLike | None" = None):
    """Preload, check, open. Returns `(WhisperModel, facts)`. Any failure
    is `CudaUnavailable`, transient when it reads as out of memory."""
    try:
        preload(libs_dir)
        facts = check_runtime(device_index)
        from faster_whisper import WhisperModel

        model = WhisperModel(str(model_dir), device="cuda",
                             device_index=device_index,
                             compute_type=COMPUTE_TYPE, num_workers=1)
    except CudaUnavailable:
        raise
    except Exception as e:                                  # noqa: BLE001
        text = str(e).strip().splitlines()
        why = f"{type(e).__name__}: {text[-1] if text else ''}".rstrip(": ")
        raise CudaUnavailable(why, transient=is_transient(why)) from e
    return model, facts
