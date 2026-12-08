"""The accelerator probe, run as a child process: one JSON line on stdout.

    python -m vori.inference.backends._accel_probe <provider> <step> [args…]

Windows GPU build tasks W06 (stage 1) and W07 (stage 2). The parent is
`_accel.py`, which spawns this under a timeout and caches what it prints. It
runs in a child because the first open of a GPU session can hang in a driver
or crash in native code, and neither may take the session with it: a hang is
killed by the parent's timeout, a crash is a non-zero exit, and both become a
failed verdict with a reason (build tasks §5).

**The contract every step keeps.** Print exactly one JSON object on one line
and exit 0, whatever happened. `ok` and `why` are always present; a failure
is `ok: false` with the reason, never an exception escaping. Anything else
the step learned (the adapter, its driver, timings) goes in the same object.

**Providers are data.** `STEPS` maps a provider name to its steps. `dml`
(DirectML, Windows) has `device` (stage 1: is there a DirectX 12 hardware
adapter that really runs a kernel) and `decode` (stage 2, W07). `cuda`
(NVIDIA, Linux x64) has `driver` (stage A, L28: `libcuda.so.1` loads, starts
and lists a card with enough memory, through ctypes alone) and `decode`
(stage B, L30). Nothing outside each provider's functions knows which
accelerator it is.

This module imports onnxruntime only inside a step, through `_ort.runtime()`,
so importing it (the parent never does) costs nothing.
"""
from __future__ import annotations

import json
import sys
import time
import traceback

DML_EP = "DmlExecutionProvider"

#: Adapters that are not a GPU: the software rasteriser and the display
#: driver Windows installs when there is no real one (both answer DirectX 12).
_SOFTWARE_NAMES = ("microsoft basic render driver", "microsoft basic display",
                   "warp")
_MICROSOFT_VENDOR = 0x1414
_NVIDIA, _AMD, _INTEL = 0x10DE, 0x1002, 0x8086
_QUALCOMM = (0x5143, 0x4D4F4351)


# ---------------------------------------------------------------------------
# Adapters: pure functions over plain dicts, tested on fake lists
# ---------------------------------------------------------------------------

def is_software(adapter: dict) -> bool:
    """A software or placeholder adapter: Microsoft's, WARP, or no memory."""
    name = str(adapter.get("name") or "").lower()
    if any(s in name for s in _SOFTWARE_NAMES):
        return True
    if adapter.get("vendor_id") == _MICROSOFT_VENDOR:
        return True
    mem = adapter.get("video_memory")
    return mem is not None and int(mem) <= 0


def _discrete(adapter: dict) -> bool:
    """Discrete, from the adapter's own flag when it has one, else by vendor:
    NVIDIA is discrete, Intel and Qualcomm integrated, anything else by
    whether it has 2 GiB of its own memory."""
    flag = adapter.get("discrete")
    if flag is not None:
        return bool(flag)
    vid = adapter.get("vendor_id")
    if vid == _NVIDIA:
        return True
    if vid == _INTEL or vid in _QUALCOMM:
        return False
    return int(adapter.get("video_memory") or 0) >= 2 << 30


def rank_adapters(adapters: list[dict]) -> tuple[list[dict], str]:
    """Hardware adapters, high-performance first, and the reason when none.

    Discrete before integrated, then most video memory first (winnext D9).
    Software adapters are dropped. With nothing left the reason says which
    case it was, because "only the Basic Render Driver" and "no adapter at
    all" are different findings on a support call.
    """
    hardware = [a for a in adapters if not is_software(a)]
    if not hardware:
        if adapters:
            names = sorted({str(a.get("name") or "a software adapter")
                            for a in adapters})
            return [], f"{', '.join(names)} only"
        return [], "no DirectX 12 hardware adapter"
    hardware.sort(key=lambda a: (not _discrete(a),
                                 -int(a.get("video_memory") or 0)))
    return hardware, ""


def _ep_adapters(ort) -> list[dict] | None:
    """The DirectML adapters `get_ep_devices()` lists, as plain dicts, or
    None when this onnxruntime has no such call (build tasks A2).

    Field names come from ORT's `OrtEpDevice` / `OrtHardwareDevice`; the
    metadata keys are read defensively because they are not verified on
    hardware yet (W22-W24)."""
    get = getattr(ort, "get_ep_devices", None)
    if get is None:
        return None
    out = []
    for n, d in enumerate(get()):
        if getattr(d, "ep_name", "") != DML_EP:
            continue
        hw = getattr(d, "device", None)
        meta = dict(getattr(hw, "metadata", {}) or {})
        meta.update(dict(getattr(d, "ep_metadata", {}) or {}))
        index = meta.get("DxgiAdapterNumber", meta.get("device_id"))
        mem = meta.get("DxgiVideoMemory", meta.get("VideoMemory"))
        discrete = meta.get("Discrete")
        out.append({
            "index": int(index) if str(index).isdigit() else n,
            "name": str(meta.get("Description") or getattr(hw, "vendor", "")
                        or f"adapter {n}"),
            "vendor_id": int(getattr(hw, "vendor_id", 0) or 0),
            "device_id": int(getattr(hw, "device_id", 0) or 0),
            "driver": str(meta.get("DriverVersion") or ""),
            "video_memory": _int_or_none(mem),
            "discrete": (None if discrete is None
                         else str(discrete).lower() in ("1", "true")),
        })
    return out


def _int_or_none(v):
    try:
        return int(str(v).split()[0])
    except (TypeError, ValueError, IndexError):
        return None


# ---------------------------------------------------------------------------
# A 64×64 MatMul, as ONNX bytes, with no `onnx` package (it is not shipped)
# ---------------------------------------------------------------------------

def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _field(num: int, payload: bytes | str | int) -> bytes:
    if isinstance(payload, int):
        return _varint(num << 3) + _varint(payload)
    if isinstance(payload, str):
        payload = payload.encode()
    return _varint(num << 3 | 2) + _varint(len(payload)) + payload


def matmul_model(n: int = 64) -> bytes:
    """ModelProto bytes for `C = A @ B`, all float32 `n×n`, opset 13."""
    dim = _field(1, n)                                   # Dimension.dim_value
    shape = _field(1, dim) + _field(1, dim)              # TensorShapeProto.dim
    tensor = _field(1, 1) + _field(2, shape)             # elem_type FLOAT
    type_ = _field(1, tensor)                            # TypeProto.tensor_type

    def value(name):
        return _field(1, name) + _field(2, type_)

    node = (_field(1, "A") + _field(1, "B") + _field(2, "C")
            + _field(4, "MatMul"))
    graph = (_field(1, node) + _field(2, "accel-probe")
             + _field(11, value("A")) + _field(11, value("B"))
             + _field(12, value("C")))
    opset = _field(1, "") + _field(2, 13)
    return _field(1, 8) + _field(8, opset) + _field(7, graph)


# ---------------------------------------------------------------------------
# dml: stage 1
# ---------------------------------------------------------------------------

def require_dml_provider() -> None:
    """The Windows build smoke (W20, `scripts/runtime_tree.py`): this tree's
    onnxruntime registers DirectML. Raises naming what it found instead."""
    from . import _ort

    got = _ort.runtime().get_available_providers()
    if DML_EP not in got:
        raise RuntimeError(f"{DML_EP} is not registered: {got}")


def dml_session_options(ort):
    """What every DirectML session this codebase opens is given: no memory
    pattern (DML refuses it), sequential execution, and no silent CPU
    fallback (design §6 result 2)."""
    opts = ort.SessionOptions()
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    dml_options(opts)
    return opts


def dml_device(argv: list[str]) -> dict:
    """Stage 1: a hardware DirectX 12 adapter that really ran a MatMul."""
    from . import _ort

    ort = _ort.runtime()
    base = {"ep": DML_EP, "runtime": getattr(ort, "__version__", "")}
    if DML_EP not in ort.get_available_providers():
        return {**base, "ok": False, "why": f"{DML_EP} not available"}
    listed = _ep_adapters(ort)
    if listed is None:
        listed = [{"index": 0, "name": "adapter 0"}]
    ranked, why = rank_adapters(listed)
    if not ranked:
        return {**base, "ok": False, "why": why}

    import numpy as np

    model = matmul_model(64)
    rng = np.random.default_rng(0)
    a = rng.standard_normal((64, 64)).astype(np.float32)
    b = rng.standard_normal((64, 64)).astype(np.float32)
    tried = []
    for ad in ranked:
        try:
            s = ort.InferenceSession(
                model, dml_session_options(ort),
                providers=[(DML_EP, {"device_id": ad["index"]})])
            got = s.get_providers()
            if DML_EP not in got:
                raise RuntimeError(f"providers after open: {got}")
            t0 = time.perf_counter()
            c = s.run(None, {"A": a, "B": b})[0]
            ms = (time.perf_counter() - t0) * 1000
            if not np.allclose(c, a @ b, rtol=1e-2, atol=1e-2):
                raise RuntimeError("MatMul on the GPU gave the wrong answer")
        except Exception as e:                              # noqa: BLE001
            tried.append(f"{ad.get('name')}: {_short(e)}")
            continue
        return {**base, "ok": True, "why": "", "adapter": ad.get("name", ""),
                "vendor_id": ad.get("vendor_id", 0),
                "device_id": ad["index"], "pci_device_id": ad.get("device_id", 0),
                "driver": ad.get("driver", ""), "matmul_ms": round(ms, 3),
                "tried": tried}
    return {**base, "ok": False, "why": "; ".join(tried), "tried": tried}


# ---------------------------------------------------------------------------
# dml: stage 2
# ---------------------------------------------------------------------------

def dml_decode(argv: list[str]) -> dict:
    """Stage 2: the turbo export decodes the probe clip on DirectML.

    `argv` is `<model-dir> [device_id]`, the adapter index stage 1 chose.
    Both sessions must report DirectML after open; then one encoder pass and
    three decoder steps are timed, a full greedy decode is checked against
    the pinned words (D2), and a second full pass is timed.
    """
    from pathlib import Path

    from .. import budget
    from . import _onnx_whisper as ow

    if not argv:
        return {"ok": False, "why": "dml-decode needs a model directory"}
    model_dir = Path(argv[0])
    device_id = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 0

    class _Probe(ow.OnnxWhisperLoop):
        encoder_file = ow.TURBO_FP16_ENCODER
        decoder_file = ow.TURBO_FP16_DECODER
        providers = ((DML_EP, {"device_id": device_id}),)
        bind_device = ("dml", device_id)

        def __init__(self):
            import threading

            self._model_dir, self.threads = model_dir, 1
            self.contract = None
            self._m = self._filters = self._window = None
            self._lock = threading.Lock()

        def _session_options(self, opts, ort):
            dml_options(opts)

    audio, _ = budget.load_clip(budget.PROBE_SPEECH_PATH)
    return decode_check(_Probe(), audio, DML_EP)


def dml_options(opts) -> None:
    """Edit SessionOptions for DirectML: the same settings as
    `dml_session_options`, applied to options someone else made."""
    opts.enable_mem_pattern = False
    try:
        opts.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    except Exception:
        pass


def decode_check(loop, audio, ep: str) -> dict:
    """The provider-neutral body of a decode probe: open, assert `ep` on both
    sessions, time an encoder pass and three decoder steps, decode and check
    the words, time a second pass. `loop` is an `OnnxWhisperLoop`."""
    import numpy as np

    from .. import budget
    from ..roles import DecodeContract

    if loop.contract is None:
        loop.contract = DecodeContract(fallback_temperature=None)
    t0 = time.perf_counter()
    m = loop._load()
    open_ms = (time.perf_counter() - t0) * 1000
    for name, sess in (("encoder", m.encoder), ("decoder", m.decoder)):
        got = sess.get_providers()
        if ep not in got:
            return {"ok": False, "why": f"providers after open: {got} ({name})"}

    a = audio.astype("float32").reshape(-1)
    feats = loop._features(a).astype(m.feat_dtype, copy=False)
    t0 = time.perf_counter()
    enc = loop._encode(m, feats)
    encoder_ms = (time.perf_counter() - t0) * 1000
    prefix = loop._prefix(m, None)
    t0 = time.perf_counter()
    loop._decode(m, enc, prefix, max_new=3, temperature=0.0,
                 condition_on_prev_tokens=False)
    step_ms = (time.perf_counter() - t0) * 1000 / 3

    t0 = time.perf_counter()
    text = loop.transcribe(a, None)
    first_ms = (time.perf_counter() - t0) * 1000
    want = " ".join(budget.PROBE_SPEECH_WORDS)
    base = {"open_ms": round(open_ms, 1), "encoder_ms": round(encoder_ms, 1),
            "step_ms": round(step_ms, 2), "first_pass_ms": round(first_ms, 1),
            "words": text.strip(), "n_mels": m.n_mels,
            "dtype": str(np.dtype(m.feat_dtype))}
    if budget.probe_speech_edits(text) > 1:
        return {**base, "ok": False,
                "why": f"decoded {text.strip()!r}, expected {want!r}"}
    t0 = time.perf_counter()
    loop.transcribe(a, None)
    second_ms = (time.perf_counter() - t0) * 1000
    return {**base, "ok": True, "why": "",
            "second_pass_ms": round(second_ms, 1)}


# ---------------------------------------------------------------------------
# cuda: stage A, the driver (Linux plan L28)
# ---------------------------------------------------------------------------

#: The driver's own library. Never a toolkit library: the driver is the
#: user's, and this step must answer on a machine with nothing else.
LIBCUDA = "libcuda.so.1"

#: CUDA driver API results worth a sentence on a support call.
_CUDA_ERRORS = {
    3: "the NVIDIA driver is not initialised (CUDA_ERROR_NOT_INITIALIZED)",
    35: "the NVIDIA driver is older than CUDA 12 needs "
        "(CUDA_ERROR_INSUFFICIENT_DRIVER)",
    100: "no NVIDIA GPU visible to the driver (CUDA_ERROR_NO_DEVICE)",
    101: "an NVIDIA GPU the driver cannot use (CUDA_ERROR_INVALID_DEVICE)",
    304: "the NVIDIA driver could not start (CUDA_ERROR_OPERATING_SYSTEM)",
    803: "the NVIDIA driver was updated and its kernel module was not; restart "
         "the computer (CUDA_ERROR_SYSTEM_DRIVER_MISMATCH)",
    999: "the NVIDIA driver failed (CUDA_ERROR_UNKNOWN)",
}

#: How the child opens the driver library. A test replaces it with a fake.
_load_libcuda = None


def _open_libcuda():
    if _load_libcuda is not None:
        return _load_libcuda()
    import ctypes

    return ctypes.CDLL(LIBCUDA)


def _cuda_error(rc: int, what: str) -> str:
    return _CUDA_ERRORS.get(rc, f"{what} failed with CUDA error {rc}")


def nvidia_module_version(path: str = "/proc/driver/nvidia/version") -> str:
    """The loaded kernel module's version (`550.54.14`), or "" when there is
    no NVIDIA kernel module. A file read; no driver call."""
    import re

    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head = f.readline()
    except OSError:
        return ""
    m = re.search(r"Kernel Module(?: for \S+)?\s+([0-9][0-9.]+)", head)
    return m.group(1) if m else head.strip()[:80]


def cuda_driver(argv: list[str]) -> dict:
    """Stage A: is there a working NVIDIA driver with a card big enough for
    turbo? Loads `libcuda.so.1` (ctypes; no runtime, no toolkit), calls
    `cuInit`, and reads every card's name and memory. The card with the most
    memory is the answer. Under `CUDA_MIN_VRAM_MB` it is a no with that
    reason."""
    import ctypes

    from .. import roles

    module = nvidia_module_version()
    try:
        lib = _open_libcuda()
    except OSError as e:
        why = "no NVIDIA driver"
        if module:
            why += f" (kernel module {module} is loaded but {LIBCUDA} is missing)"
        return {"ok": False, "why": why, "detail": _short(e),
                "module": module}

    c_int = ctypes.c_int
    rc = lib.cuInit(0)
    if rc:
        return {"ok": False, "why": _cuda_error(rc, "cuInit"), "module": module}
    ver = c_int(0)
    lib.cuDriverGetVersion(ctypes.pointer(ver))
    api = f"{ver.value // 1000}.{(ver.value % 1000) // 10}" if ver.value else ""
    count = c_int(0)
    rc = lib.cuDeviceGetCount(ctypes.pointer(count))
    if rc:
        return {"ok": False, "why": _cuda_error(rc, "cuDeviceGetCount"),
                "module": module, "cuda": api}
    if count.value <= 0:
        return {"ok": False, "why": _CUDA_ERRORS[100], "module": module,
                "cuda": api}
    cards = []
    for i in range(count.value):
        dev = c_int(0)
        if lib.cuDeviceGet(ctypes.pointer(dev), i):
            continue
        name = ctypes.create_string_buffer(256)
        lib.cuDeviceGetName(name, 256, dev)
        mem = ctypes.c_size_t(0)
        getmem = getattr(lib, "cuDeviceTotalMem_v2", None) or lib.cuDeviceTotalMem
        getmem(ctypes.pointer(mem), dev)
        cards.append({"index": i, "name": name.value.decode(errors="replace")
                      or f"NVIDIA GPU {i}",
                      "memory_mb": int(mem.value // (1 << 20))})
    if not cards:
        return {"ok": False, "why": "the NVIDIA driver listed cards it could "
                "not open", "module": module, "cuda": api}
    best = max(cards, key=lambda c: c["memory_mb"])
    driver = module or api
    base = {"adapter": best["name"], "vendor_id": 0x10DE,
            "device_id": best["index"], "driver": driver, "cuda": api,
            "memory_mb": best["memory_mb"], "cards": cards}
    if best["memory_mb"] < roles.CUDA_MIN_VRAM_MB:
        return {**base, "ok": False,
                "why": f"{best['name']} has {best['memory_mb']} MB of video "
                       f"memory; GPU speech needs {roles.CUDA_MIN_VRAM_MB} MB"}
    return {**base, "ok": True, "why": ""}


# ---------------------------------------------------------------------------
# cuda: stage B, the decode (Linux plan L30)
# ---------------------------------------------------------------------------

def cuda_decode(argv: list[str]) -> dict:
    """Stage B: ct2's turbo decodes the probe clip on the GPU, twice.

    `argv` is `<model-dir> [device-index] [adapter] [libs-dir]`. The fetched
    cuBLAS is preloaded by full path, CTranslate2 is asked for its CUDA
    devices and compute types, turbo is opened in float16, and the probe
    speech clip is transcribed through `stt_ct2`'s own decode call: the
    words are checked against the pinned ones (D12, at most one edit) and a
    second pass is timed. Out of video memory is marked `transient`, so the
    parent caches it for `ACCEL_RETRY_AFTER_S` only (D17).
    """
    from pathlib import Path

    from .. import budget
    from . import _ct2_cuda, stt_ct2

    if not argv:
        return {"ok": False, "why": "cuda-decode needs a model directory"}
    model_dir = Path(argv[0])
    device = int(argv[1]) if len(argv) > 1 and argv[1].isdigit() else 0
    adapter = argv[2] if len(argv) > 2 else ""
    libs = argv[3] if len(argv) > 3 else None
    base = {"device_id": device, "adapter": adapter, "vendor_id": 0x10DE}

    t0 = time.perf_counter()
    try:
        model, facts = _ct2_cuda.open_model(model_dir, device, libs)
    except _ct2_cuda.CudaUnavailable as e:
        return {**base, "ok": False, "why": e.why, "transient": e.transient}
    open_ms = (time.perf_counter() - t0) * 1000

    class _Probe(stt_ct2.Ct2STT):
        def _load(self):
            return model

    loop = _Probe(model_dir=model_dir)
    audio, _ = budget.load_clip(budget.PROBE_SPEECH_PATH)
    a = audio.astype("float32").reshape(-1)
    try:
        t0 = time.perf_counter()
        text = loop.transcribe(a, None)
        first_ms = (time.perf_counter() - t0) * 1000
        want = " ".join(budget.PROBE_SPEECH_WORDS)
        out = {**base, **facts, "open_ms": round(open_ms, 1),
               "first_pass_ms": round(first_ms, 1), "words": text.strip()}
        if budget.probe_speech_edits(text) > 1:
            return {**out, "ok": False,
                    "why": f"decoded {text.strip()!r}, expected {want!r}"}
        t0 = time.perf_counter()
        loop.transcribe(a, None)
        second_ms = (time.perf_counter() - t0) * 1000
    except Exception as e:                                  # noqa: BLE001
        why = _short(e)
        return {**base, "ok": False, "why": why,
                "transient": _ct2_cuda.is_transient(why)}
    return {**out, "ok": True, "why": "", "second_pass_ms": round(second_ms, 1)}


def _short(e: BaseException) -> str:
    text = str(e).strip().splitlines()
    return (text[-1] if text else type(e).__name__)[:300]


#: provider → step → function(argv) → dict. The Linux track registers
#: `cuda` here (Linux plan L28, L30).
STEPS: dict[str, dict] = {
    "dml": {"device": dml_device, "decode": dml_decode},
    "cuda": {"driver": cuda_driver, "decode": cuda_decode},
}


def _clip_unavailable() -> type:
    from .. import budget
    return budget.ClipUnavailable


def run(argv: list[str]) -> dict:
    """One step, its answer as a dict. Never raises."""
    if len(argv) < 2:
        return {"ok": False, "why": "usage: _accel_probe <provider> <step> …"}
    provider, step, rest = argv[0], argv[1], argv[2:]
    stage = f"{provider}-{step}"
    fn = STEPS.get(provider, {}).get(step)
    if fn is None:
        return {"ok": False, "stage": stage, "provider": provider,
                "why": f"no probe step {stage}"}
    try:
        out = fn(rest)
    except _clip_unavailable() as e:
        # A missing probe clip is a packaging fault, not a verdict on the
        # GPU: transient, so the verdict is retried rather than cached as a
        # permanent rejection, and the CPU backend carries speech meanwhile.
        out = {"ok": False, "why": f"probe clip unavailable: {_short(e)}",
               "transient": True}
    except Exception as e:                                  # noqa: BLE001
        out = {"ok": False, "why": _short(e),
               "trace": traceback.format_exc(limit=4)[-2000:]}
    out.setdefault("why", "")
    out["stage"], out["provider"] = stage, provider
    return out


def main() -> int:
    print(json.dumps(run(sys.argv[1:])), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
