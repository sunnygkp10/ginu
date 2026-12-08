"""Fake onnxruntime sessions and a fake tokenizer for the ONNX Whisper loop.

Not a test. The doubles `test_inference_onnx.py`, `test_inference_accel.py`
and `test_inference_dml.py` open `backends/_onnx_whisper._Model` against, so
the loop can be exercised on any machine with no weights and no DirectML
build of onnxruntime (Windows GPU build tasks F10).

A `Layout` says what the export looks like: mel bins, dtype, multilingual or
`.en`, which providers a session reports after open, and the words the
decoder will "say". `install(layout)` patches `_ort.runtime` and the
`tokenizers` module for the duration of a `with`; `model_dir(layout)` writes
the json files `_Model` reads.

The decoder is scripted, not computed: step *n* puts the highest logit on
`layout.script[n]`, then end-of-text. Every `run()` feed is recorded so a
test can assert what was fed and what was not.
"""
from __future__ import annotations

import contextlib
import json
import sys
import tempfile
import types
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SOT, PREV, NO_TS, EOS = 50258, 50361, 50363, 50257
LANG_EN, TRANSCRIBE = 50259, 50360
WORD_BASE = 1000

_TYPES = {"float32": "tensor(float)", "float16": "tensor(float16)"}


@dataclass
class Layout:
    n_mels: int = 80
    dtype: str = "float32"                  # graph float type
    multilingual: bool = False
    words: tuple[str, ...] = ("hello", "world")
    providers_after_open: tuple[str, ...] | None = None   # None = as asked
    decoder_providers_after_open: tuple[str, ...] | None = None
    n_layers: int = 2
    heads: int = 2
    head_dim: int = 4
    open_error: BaseException | None = None
    run_delay_s: float = 0.0
    run_error: BaseException | None = None
    sessions: list = field(default_factory=list)

    @property
    def vocab(self) -> int:
        return 51866 if self.multilingual else 51864

    @property
    def script(self) -> list[int]:
        return [WORD_BASE + i for i in range(len(self.words))]


class _Arg:
    def __init__(self, name, type_, shape):
        self.name, self.type, self.shape = name, type_, shape


class FakeSession:
    def __init__(self, path, opts=None, providers=None, layout: Layout = None):
        if layout.open_error is not None:
            raise layout.open_error
        self.path, self.opts, self.layout = str(path), opts, layout
        self.asked = list(providers or [])
        self.kind = "encoder" if "encoder" in Path(path).name else "decoder"
        after = (layout.decoder_providers_after_open
                 if self.kind == "decoder" and layout.decoder_providers_after_open
                 is not None else layout.providers_after_open)
        self._providers = (list(after) if after is not None
                           else [p[0] if isinstance(p, tuple) else p
                                 for p in self.asked])
        self.feeds: list[dict] = []
        self.bound_feeds: list[dict] = []
        self.bindings: list = []
        self._history: list[dict] = []
        layout.sessions.append(self)

    def get_providers(self):
        return list(self._providers)

    def io_binding(self):
        b = FakeIOBinding(self)
        self.bindings.append(b)
        return b

    def run_with_iobinding(self, io):
        feeds = {k: v.numpy() for k, v in io.inputs.items()}
        self.bound_feeds.append({k: v for k, v in io.inputs.items()})
        names = [o.name for o in self.get_outputs()]
        res = dict(zip(names, self._compute(feeds)))
        io._results = [FakeOrtValue(res[n], dev, i) for n, dev, i in io.outputs]

    def _cache_names(self, prefix):
        out = []
        for i in range(self.layout.n_layers):
            for half in ("decoder", "encoder"):
                for kv in ("key", "value"):
                    out.append(f"{prefix}.{i}.{half}.{kv}")
        return out

    def get_inputs(self):
        t = _TYPES[self.layout.dtype]
        L = self.layout
        if self.kind == "encoder":
            return [_Arg("input_features", t, [1, L.n_mels, 3000])]
        return ([_Arg("input_ids", "tensor(int64)", [1, "seq"]),
                 _Arg("encoder_hidden_states", t, [1, 1500, L.heads * L.head_dim])]
                + [_Arg(n, t, [1, L.heads, "past", L.head_dim])
                   for n in self._cache_names("past_key_values")]
                + [_Arg("use_cache_branch", "tensor(bool)", [1])])

    def get_outputs(self):
        t = _TYPES[self.layout.dtype]
        L = self.layout
        if self.kind == "encoder":
            return [_Arg("last_hidden_state", t, [1, 1500, L.heads * L.head_dim])]
        return ([_Arg("logits", t, [1, "seq", L.vocab])]
                + [_Arg(n, t, [1, L.heads, "len", L.head_dim])
                   for n in self._cache_names("present")])

    def run(self, names, feeds):
        self.feeds.append(dict(feeds))
        return self._compute(feeds)

    def _compute(self, feeds):
        import time

        L = self.layout
        self._history.append(feeds)
        if L.run_delay_s:
            time.sleep(L.run_delay_s)
        if L.run_error is not None:
            raise L.run_error
        dt = np.dtype(L.dtype)
        if self.kind == "encoder":
            x = feeds["input_features"]
            assert x.shape == (1, L.n_mels, 3000), x.shape
            assert x.dtype == dt, (x.dtype, dt)
            return [np.zeros((1, 1500, L.heads * L.head_dim), dtype=dt)]
        return self._decode_step(feeds, dt)

    def _decode_step(self, feeds, dt):
        L = self.layout
        ids = feeds["input_ids"]
        step = self._step_of(feeds)
        script = L.script
        nxt = script[step] if step < len(script) else EOS
        logits = np.zeros((1, ids.shape[1], L.vocab), dtype=dt)
        logits[0, -1, nxt] = 10.0
        past = feeds["past_key_values.0.decoder.key"].shape[2]
        out = [logits]
        for n in self._cache_names("present"):
            if ".encoder." in n:
                out.append(np.zeros((1, L.heads, 1500, L.head_dim), dtype=dt))
            else:
                out.append(np.zeros((1, L.heads, past + ids.shape[1], L.head_dim),
                                    dtype=dt))
        for n in self._cache_names("past_key_values"):
            assert feeds[n].dtype == dt, (n, feeds[n].dtype, dt)
        return out

    def _step_of(self, feeds) -> int:
        """Steps since the last uncached feed: 0 on the prefix step."""
        n = 0
        for f in reversed(self._history):
            if not bool(np.asarray(f["use_cache_branch"]).reshape(-1)[0]):
                return n
            n += 1
        return n


class FakeOrtValue:
    """An `OrtValue`: an array, and the device it claims to live on."""

    def __init__(self, arr, device="cpu", device_id=0):
        self.arr, self.device, self.device_id = arr, device, device_id

    def numpy(self):
        return self.arr

    @staticmethod
    def ortvalue_from_numpy(arr, device="cpu", device_id=0):
        return FakeOrtValue(np.asarray(arr), device, device_id)


class FakeIOBinding:
    """Records every bind call; `run_with_iobinding` turns them into feeds."""

    def __init__(self, session):
        self.session = session
        self.inputs: dict = {}
        self.outputs: list = []
        self.log: list = []          # (call, name, kind/device)
        self._results: list = []

    def bind_cpu_input(self, name, arr):
        self.inputs[name] = FakeOrtValue(np.asarray(arr), "cpu")
        self.log.append(("cpu_input", name, "cpu"))

    def bind_ortvalue_input(self, name, ov):
        assert isinstance(ov, FakeOrtValue), (name, type(ov))
        self.inputs[name] = ov
        self.log.append(("ortvalue_input", name, ov.device))

    def bind_output(self, name, device_type="cpu", device_id=0):
        self.outputs = [o for o in self.outputs if o[0] != name]
        self.outputs.append((name, device_type, device_id))
        self.log.append(("output", name, device_type))

    def get_outputs(self):
        return list(self._results)


class _Encoding:
    def __init__(self, ids):
        self.ids = ids


class FakeTokenizer:
    def __init__(self, layout: Layout):
        self.layout = layout
        self.special = {"<|startoftranscript|>": SOT, "<|startofprev|>": PREV,
                        "<|notimestamps|>": NO_TS, "<|endoftext|>": EOS}
        if layout.multilingual:
            self.special.update({"<|en|>": LANG_EN, "<|transcribe|>": TRANSCRIBE})

    def token_to_id(self, tok):
        return self.special.get(tok)

    def encode(self, text, add_special_tokens=False):
        return _Encoding([2000 + (sum(map(ord, w)) % 500) for w in text.split()])

    def decode(self, tokens, skip_special_tokens=True):
        words = [self.layout.words[t - WORD_BASE] for t in tokens
                 if WORD_BASE <= t < WORD_BASE + len(self.layout.words)]
        return " " + " ".join(words)


def fake_ort(layout: Layout):
    m = types.ModuleType("onnxruntime")

    class SessionOptions:
        def __init__(self):
            self.entries = {}
            self.enable_mem_pattern = True

        def add_session_config_entry(self, k, v):
            self.entries[k] = v

        def get_session_config_entry(self, k):
            return self.entries[k]

    m.SessionOptions = SessionOptions
    m.ExecutionMode = types.SimpleNamespace(ORT_SEQUENTIAL="seq", ORT_PARALLEL="par")
    m.GraphOptimizationLevel = types.SimpleNamespace(ORT_ENABLE_ALL="all")
    m.InferenceSession = (lambda path, opts=None, providers=None:
                          FakeSession(path, opts, providers, layout=layout))
    m.OrtValue = FakeOrtValue
    m.__version__ = "1.30.0-fake"
    return m


@contextlib.contextmanager
def install(layout: Layout):
    """Patch `_ort.runtime` and `tokenizers.Tokenizer` for one `with`."""
    from vori.inference.backends import _ort

    tok_mod = types.ModuleType("tokenizers")
    tok_mod.Tokenizer = types.SimpleNamespace(
        from_file=lambda path: FakeTokenizer(layout))
    real_runtime = _ort.runtime
    real_tok = sys.modules.get("tokenizers")
    _ort.runtime = lambda: fake_ort(layout)
    sys.modules["tokenizers"] = tok_mod
    try:
        yield layout
    finally:
        _ort.runtime = real_runtime
        if real_tok is not None:
            sys.modules["tokenizers"] = real_tok
        else:
            sys.modules.pop("tokenizers", None)


def model_dir(layout: Layout, files=(), root: Path | None = None) -> Path:
    """A directory holding the json `_Model` reads, plus empty `files`."""
    d = Path(root or tempfile.mkdtemp(prefix="vori-fake-whisper-"))
    d.mkdir(parents=True, exist_ok=True)
    gen = {"no_timestamps_token_id": NO_TS, "eos_token_id": EOS,
           "suppress_tokens": [1, 2], "begin_suppress_tokens": [220]}
    (d / "generation_config.json").write_text(json.dumps(gen))
    (d / "tokenizer.json").write_text("{}")
    cfg = {"num_mel_bins": layout.n_mels, "vocab_size": layout.vocab}
    (d / "config.json").write_text(json.dumps(cfg))
    for f in files:
        (d / f).write_bytes(b"")
    return d
