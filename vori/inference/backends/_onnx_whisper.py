"""The ONNX Whisper decode loop, shared by every backend that runs Whisper on
onnxruntime.

Lifted unchanged out of `stt_whisper_onnx.py` (Windows GPU build tasks W02) so
the DirectML backend (`stt_whisper_dml.py`) runs the very same numpy loop on a
different execution provider. Read `stt_whisper_onnx.py`'s docstring for what
the loop does and why: the features, the prompt, the greedy decode and the
new-token cap are all described there and all implemented here.

What a backend chooses: the two graph file names, the provider list and a hook
on the `SessionOptions`. What it does not choose: anything about the decode.
The one `_decode` call, with its contract literals, lives here and is checked
by `scripts/test_inference_onnx.py`.
"""
from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    import numpy as np
    from pathlib import Path

_SR = 16_000
_N_SAMPLES = 30 * _SR        # Whisper's window: the encoder only takes 30 s
_N_FFT, _HOP = 400, 160
_MAX_TARGET = 448            # decoder context, config.max_target_positions

#: The fp16 turbo export (`onnx-community/whisper-large-v3-turbo`): the graphs
#: the accelerated backend and its decode probe open. Model facts, not
#: provider facts, so they live with the loop.
TURBO_FP16_ENCODER = "encoder_model_fp16.onnx"
TURBO_FP16_DECODER = "decoder_model_merged_fp16.onnx"


class _Model:
    """One Whisper export, opened: two sessions, a tokenizer, the special ids.

    `providers` and `session_options` default to exactly what
    `whisper_onnx` has always used (the CPU provider, no extra options), so
    lifting this here changed nothing for it. An accelerated subclass passes
    its own provider list and a hook that edits the `SessionOptions` before
    either session opens.
    """

    def __init__(self, model_dir: "Path", threads: int, *,
                 encoder: str, decoder: str,
                 providers: "list | tuple" = ("CPUExecutionProvider",),
                 session_options: "Callable | None" = None) -> None:
        import numpy as np
        from tokenizers import Tokenizer

        from . import _ort

        ort = _ort.runtime()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if session_options is not None:
            session_options(opts, ort)
        providers = list(providers)
        self.ort = ort
        #: `(device_type, device_id)` when the loop keeps tensors on the
        #: device with IOBinding (`OnnxWhisperLoop.bind_device`), else None.
        self.bind: "tuple[str, int] | None" = None
        self.encoder = ort.InferenceSession(str(model_dir / encoder), opts,
                                            providers=providers)
        self.decoder = ort.InferenceSession(str(model_dir / decoder), opts,
                                            providers=providers)
        self.tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        with open(model_dir / "generation_config.json", encoding="utf-8") as f:
            gen = json.load(f)

        # The export's own description of itself. `whisper_onnx`'s `.en`
        # tiers never fetch a config.json, and a missing one means what they
        # are: 80 mel bins, English-only (W03).
        cfg_path = model_dir / "config.json"
        cfg = {}
        if cfg_path.is_file():
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
        self.n_mels = int(cfg.get("num_mel_bins") or 80)

        tok = self.tokenizer.token_to_id
        self.sot = tok("<|startoftranscript|>")
        self.prev = tok("<|startofprev|>")
        self.no_ts = int(gen.get("no_timestamps_token_id")
                         or tok("<|notimestamps|>"))
        self.eos = int(gen.get("eos_token_id") or tok("<|endoftext|>"))
        if None in (self.sot, self.prev):
            raise RuntimeError(f"{model_dir}/tokenizer.json lacks Whisper's "
                               f"special tokens")
        # Multilingual is Whisper's own rule (`n_vocab >= 51865`), and only
        # then the two tokens the prefix needs. A `.en` export decodes with
        # `[sot, no_ts]` exactly as it always has.
        lang, task = tok("<|en|>"), tok("<|transcribe|>")
        self.lang_task: list[int] = (
            [lang, task]
            if int(cfg.get("vocab_size") or 0) >= 51865
            and None not in (lang, task) else [])

        vocab = self.decoder.get_outputs()[0].shape[-1]
        suppress = np.zeros(vocab, dtype=bool)
        for t in gen.get("suppress_tokens") or ():
            if 0 <= t < vocab:
                suppress[t] = True
        suppress[self.no_ts + 1:] = True      # every timestamp token
        self.suppress = suppress
        self.begin_suppress = [t for t in gen.get("begin_suppress_tokens") or ()
                               if 0 <= t < vocab]

        # The KV-cache inputs, and an empty tensor of the right shape for
        # each one on the first (uncached) step.
        self.past = [i for i in self.decoder.get_inputs()
                     if i.name.startswith("past_key_values.")]
        # Float types come off the graph, not from an assumption: the fp16
        # turbo export wants fp16 features and fp16 caches, the `.en`
        # exports float32 (the spike's table, design §4).
        self.feat_dtype = _np_of(self.encoder.get_inputs()[0])
        self.empty = {
            i.name: np.zeros((1, i.shape[1], 0, i.shape[3]), dtype=_np_of(i))
            for i in self.past}
        self.out_names = [o.name for o in self.decoder.get_outputs()]



class OnnxWhisperLoop:
    """The decode loop every ONNX Whisper backend shares.

    A subclass sets `encoder_file`, `decoder_file`, `providers` and, if it
    needs one, `_session_options`; it owns `_model_dir`, `threads`,
    `contract` and the lock. Nothing here knows which provider it runs on.
    """

    encoder_file: str = ""
    decoder_file: str = ""
    providers: tuple = ("CPUExecutionProvider",)
    #: `(device_type, device_id)` to keep the encoder output and the KV
    #: caches on that device between steps (IOBinding, W10). None — the CPU
    #: path — runs today's `run()` loop unchanged.
    bind_device: "tuple[str, int] | None" = None

    def _session_options(self, opts, ort) -> None:
        """Edit the SessionOptions before both sessions open. None here."""

    def _open(self) -> _Model:
        m = _Model(self._model_dir, self.threads,
                   encoder=self.encoder_file, decoder=self.decoder_file,
                   providers=self.providers,
                   session_options=self._session_options)
        m.bind = self.bind_device
        return m

    def _load(self) -> _Model:
        m = self._m
        if m is not None:
            return m
        with self._lock:
            if self._m is None:
                import numpy as np

                m = self._open()
                self._filters = _mel_filters(m.n_mels)
                self._window = np.hanning(_N_FFT + 1)[:-1].astype(np.float32)
                self._m = m
            return self._m

    # -- the pass --------------------------------------------------------------

    def transcribe(self, audio: "np.ndarray", prompt: str | None) -> str:
        """The model call itself; the caller holds its own lock (same as
        both siblings). `temperature=0.0`, greedy argmax, no conditioning on
        previous text: `DecodeContract`'s defaults, as literals at the call
        so the report's copy can be checked against them."""
        import numpy as np

        m = self._load()
        audio = audio.astype("float32").reshape(-1)
        feats = self._features(audio).astype(m.feat_dtype, copy=False)
        enc = self._encode(m, feats)

        prefix = self._prefix(m, prompt)
        tokens = self._decode(m, enc, prefix,
                              max_new=_max_new_tokens(len(audio), len(prefix)),
                              temperature=0.0, condition_on_prev_tokens=False)
        return m.tokenizer.decode(tokens, skip_special_tokens=True).strip()

    def _prefix(self, m: _Model, prompt: str | None) -> list[int]:
        head = [m.sot, *m.lang_task, m.no_ts]
        if not prompt or not prompt.strip():
            return head
        ids = m.tokenizer.encode(" " + prompt.strip(),
                                 add_special_tokens=False).ids
        keep = self.contract.prompt_max_tokens
        if len(ids) > keep:
            ids = ids[-keep:]                 # FR-4: keep the tail
        return [m.prev, *ids, *head]

    def _decode(self, m: _Model, enc, prefix: list[int], *, max_new: int,
                temperature: float, condition_on_prev_tokens: bool) -> list[int]:
        """Greedy decode with the merged decoder's KV cache. The two
        keyword arguments are the contract made visible at the call; the
        loop below only implements their single supported value."""
        import numpy as np

        assert temperature == 0.0 and not condition_on_prev_tokens
        if m.bind is not None:
            return self._decode_bound(m, enc, prefix, max_new=max_new)
        feeds = {"input_ids": np.asarray([prefix], dtype=np.int64),
                 "encoder_hidden_states": enc,
                 "use_cache_branch": np.asarray([False])}
        feeds.update(m.empty)
        out: list[int] = []
        encoder_kv: dict = {}
        for step in range(max_new):
            res = dict(zip(m.out_names, m.decoder.run(None, feeds)))
            logits = res["logits"][0, -1].copy()
            logits[m.suppress] = -np.inf
            if step == 0:
                logits[m.begin_suppress] = -np.inf
            nxt = int(np.argmax(logits))
            if nxt == m.eos:
                break
            out.append(nxt)
            if step == 0:
                # The encoder half of the cache is computed once, on the
                # uncached step, and reused verbatim after that.
                encoder_kv = {
                    p.name: res[p.name.replace("past_key_values", "present")]
                    for p in m.past if ".encoder." in p.name}
            feeds = {"input_ids": np.asarray([[nxt]], dtype=np.int64),
                     "encoder_hidden_states": enc,
                     "use_cache_branch": np.asarray([True])}
            for p in m.past:
                feeds[p.name] = (encoder_kv[p.name] if ".encoder." in p.name
                                 else res[p.name.replace("past_key_values",
                                                         "present")])
        return out

    def _encode(self, m: _Model, feats):
        """The encoder pass. On the CPU path its output comes back as numpy,
        exactly as before; with `m.bind` it stays on the device as an
        `OrtValue` and is bound, not fed, into every decoder step."""
        if m.bind is None:
            return m.encoder.run(None, {"input_features": feats})[0]
        dev, idx = m.bind
        io = m.encoder.io_binding()
        io.bind_cpu_input("input_features", feats)
        io.bind_output(m.encoder.get_outputs()[0].name, dev, idx)
        m.encoder.run_with_iobinding(io)
        return io.get_outputs()[0]

    def _decode_bound(self, m: _Model, enc, prefix: list[int], *,
                      max_new: int) -> list[int]:
        """`_decode`'s greedy loop with the tensors kept on the device.

        One `IOBinding` per utterance. The encoder output is bound once; the
        encoder half of the KV cache is bound once, from step 0's outputs;
        the decoder half is bound output-to-input each step. Only `logits`
        comes back to the host. Same suppression, same argmax, same stop as
        the `run()` loop, so the tokens are the same.
        """
        import numpy as np

        dev, idx = m.bind
        if isinstance(enc, np.ndarray):
            enc = m.ort.OrtValue.ortvalue_from_numpy(enc, dev, idx)
        io = m.decoder.io_binding()
        io.bind_ortvalue_input("encoder_hidden_states", enc)
        for name, empty in m.empty.items():
            io.bind_cpu_input(name, empty)
        presents = [n for n in m.out_names if n != "logits"]
        out: list[int] = []
        ids = np.asarray([prefix], dtype=np.int64)
        for step in range(max_new):
            io.bind_cpu_input("input_ids", ids)
            io.bind_cpu_input("use_cache_branch", np.asarray([step > 0]))
            io.bind_output("logits", "cpu")
            for n in presents:
                io.bind_output(n, dev, idx)
            m.decoder.run_with_iobinding(io)
            got = dict(zip(["logits", *presents], io.get_outputs()))
            logits = got["logits"].numpy()[0, -1].astype(np.float32, copy=True)
            logits[m.suppress] = -np.inf
            if step == 0:
                logits[m.begin_suppress] = -np.inf
            nxt = int(np.argmax(logits))
            if nxt == m.eos:
                break
            out.append(nxt)
            for p in m.past:
                if ".encoder." in p.name and step > 0:
                    continue                    # bound at step 0, kept
                io.bind_ortvalue_input(
                    p.name, got[p.name.replace("past_key_values", "present")])
            ids = np.asarray([[nxt]], dtype=np.int64)
        return out

    def _features(self, audio: "np.ndarray") -> "np.ndarray":
        """WhisperFeatureExtractor(chunk_length=30), by hand: zero-pad to
        30 s, centred STFT, power, mel, log10, clamp to 8 dB under the peak,
        rescale. `(1, 80, 3000)` float32."""
        import numpy as np

        a = audio[:_N_SAMPLES]
        if len(a) < _N_SAMPLES:
            a = np.pad(a, (0, _N_SAMPLES - len(a)))
        pad = _N_FFT // 2
        x = np.pad(a, (pad, pad), mode="reflect")
        n_frames = 1 + (len(x) - _N_FFT) // _HOP
        frames = np.lib.stride_tricks.as_strided(
            x, (n_frames, _N_FFT), (x.strides[0] * _HOP, x.strides[0]))
        stft = np.fft.rfft(frames * self._window, axis=1)
        mag = (np.abs(stft) ** 2)[:-1]        # Whisper drops the last frame
        mel = mag.astype(np.float64) @ self._filters.T
        log_spec = np.log10(np.maximum(mel, 1e-10))
        log_spec = np.maximum(log_spec, log_spec.max() - 8.0)
        log_spec = (log_spec + 4.0) / 4.0
        return log_spec.T[None].astype(np.float32)


def _max_new_tokens(n_samples: int, prefix_len: int) -> int:
    """8 tokens per second of audio plus 32, never past the context."""
    budget = 32 + int(8 * n_samples / _SR)
    return max(1, min(budget, _MAX_TARGET - prefix_len))


def _np_of(arg):
    """The numpy float type of one graph input: `tensor(float16)` is
    float16, anything else float32 (what every export before turbo used)."""
    import numpy as np

    return (np.float16 if getattr(arg, "type", "") == "tensor(float16)"
            else np.float32)


def _mel_filters(n_mels: int = 80):
    """Whisper's filterbank with `n_mels` rows: 80 is the file `turn_model.py`
    vendors and verifies; 128 (large-v3 and turbo) is vendored beside it from
    the same Whisper asset."""
    import numpy as np

    if n_mels not in (80, 128):
        raise RuntimeError(f"no {n_mels}-bin mel filterbank ships with Ginu")
    here = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    with np.load(os.path.join(here, f"mel_filters_{n_mels}.npz")) as data:
        return np.array(data[f"mel_{n_mels}"], dtype=np.float64)
