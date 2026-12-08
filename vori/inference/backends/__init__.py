"""The inference seam's runtime implementations (platform-independence §2.8).

Each module in this directory is a backend — a concrete implementation of one
of the seven role Protocols from `vori.inference.roles`. The selector in
`select.py` (T1.4) imports the module named in the candidate table for the
target platform, checks `available()` on the runtime, and calls `build()` to
construct a backend object.

A backend module's public contract is the Implementation protocol: `id`, `role`,
`available(Hardware) -> Availability`, and `build() -> Backend`. Nothing else
in the module is stable. A module that fills more than one role declares `role`
as the tuple of them and takes the role in `build(role)`; `fixture` is the only
one that does, and the only one that should.

A module in this directory is the one place under `vori/inference/` allowed to
name an inference runtime at all — which is why the runtime-shaped helpers live
here rather than beside their callers: an underscore-prefixed module is a helper
and not a candidate (`_ort.py` holds §2.4's single
`ort.disable_telemetry_events()` call; `_accel.py` answers `select.probe()`'s
CUDA question, which is two calls into ctranslate2 and torch; `_hf.py` mutes
huggingface_hub's own logging, once, for every backend that resolves a repo id
through it).

**Where in the module, though, is fixed by two rules T1.3 had to obey and every
later backend inherits.**

*Never at module scope.* `capability.import_implementation` treats a module that
raises on import as a **broken build** and refuses start-up, so a module-scope
`import torch` turns "this machine has no torch" into a crash instead of the
honest absence `available()` is there to report. `available()` answers with
`importlib.util.find_spec`, which asks the same question without paying for it.

*Not in `build()` either.* §2.8 item 4 selects every role **before the models
load**: `select.choose_all()` is a cheap sweep that decides what will be used,
and `scripts/test_inference_select.py` §1 holds it to that in a subprocess —
selecting all seven roles must leave `sys.modules` free of every runtime. So
`build()` constructs a wrapper that knows what it will load, and the import and
the weights happen on first use, behind that wrapper's own lock. Every backend
here was already lazy on the other side of the seam, which is why this costs
nothing: the eager touch that used to sit in `Ears.load()` and `Mouth.load()` is
still there, still in the same place in start-up, now spelled as a call on the
role object.

Modules:
  - fixture: deterministic test doubles for all 7 roles (T1.2)
  - stt_mlx_whisper, tts_kokoro_torch, vad_silero_torch, etc.: Mac backends (T1.3)
  - stt_ct2: the non-Mac stt backend, faster-whisper on CTranslate2 (T4.1)
  - stt_whisper_onnx, tts_kokoro_onnx: Windows ARM64's stt and tts, on
    onnxruntime, ahead of the torch builds in that target's rows
  - stt_whisper_dml: Whisper turbo on a DirectX 12 GPU (DirectML), proved by
    the out-of-process probe in _accel/_accel_probe; in no row until the
    Windows GPU activation commit
"""
