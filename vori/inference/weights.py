"""Model weights, fetched once, with progress (onboarding design §6, ON-9).

Platform-independence's design (§3) replaces the old HF-cache-warming body
with a manifest-driven fetcher. Weights live in `~/.vori/models/<role>/
<backend>/<tier>/`, not in a vendor directory. Resumable downloads with
sha256 verification, no `huggingface_hub` at runtime.

`WEIGHTS`, `rows()`, `present()` and `total_bytes()` keep their old names and
signatures for onboarding compatibility. `prefetch()` kept its name but lost
its `progress` callback (T3.3): it now writes `download-state.json` as it
runs, and `session.py` polls `read_state()` instead of being called back —
screens never change either way (§19 decision 4).

Nothing here ever reads a whole weight file into memory. A weight is
gigabytes; every hash in this module goes through `_sha256_file`, which
streams. `present()` is deliberately cheaper still — see its docstring.

Two rules sit on top of that fetcher:

* **T3.4** — a machine that already has the bytes does not download them
  again. Before fetching, an existing Hugging Face cache is searched and a
  match is hardlinked into `paths.models()`. The sha256 is the gate, not
  the path: a cache entry that hashes wrong is ignored, out loud, and
  never adopted or repaired. See `_adopt_from_hf_cache`.
* **T3.5** — every boot checks each listed file's size, and re-hashes only
  when the size disagrees or `--verify-weights` asked for it. A mismatch
  is refused with the file named and the file left alone. See
  `verify_on_disk`.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import shutil
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from ..manifest.validate import load_manifest
from ..storage import machine, paths

#: `download-state.json`'s filename (T3.3) — a sibling of the weight
#: directories, not nested under any one role/backend/tier, because it
#: describes the whole prefetch rather than one file.
STATE_FILENAME = "download-state.json"

#: How often an in-progress file's chunk callback is allowed to rewrite
#: the state file. Small enough that a poller reading it looks live,
#: large enough that a fast local link does not spend more wall time on
#: `os.replace` than on the socket. The last chunk of a finished file is
#: never throttled away — see the `on_bytes` closure in `prefetch`.
_STATE_INTERVAL = 0.25

#: Socket read size. Small, because it is also the granularity at which a
#: cancel is noticed and at which progress is reported.
_NET_CHUNK = 1 << 16

#: Hash read size. Bigger, because nothing waits on it.
_HASH_CHUNK = 1 << 20

#: The hosts whose URLs a Hugging Face cache could possibly hold. A
#: manifest may point anywhere; only these two are worth looking up.
_HF_HOSTS = ("huggingface.co", "hf.co")

#: A `refs/<branch>` file holds one commit sha and nothing else. Read a
#: bounded slice of it rather than the file, on the same principle as
#: everything else here: this module never slurps a path it did not write.
_REF_READ = 128

#: The exact logger `huggingface_hub==1.27.0` (the pinned version) puts the
#: "set a HF_TOKEN" notice on. Anonymous `resolve` responses from
#: huggingface.co carry an `X-HF-Warning: unauthenticated; Warning: You are
#: sending unauthenticated requests…` header — confirmed by hand against a
#: real response, not just read off the source — and huggingface_hub's own
#: `_warn_on_warning_headers` (`huggingface_hub/utils/_http.py`) logs that
#: text verbatim via `logging.get_logger(__name__)`, i.e.
#: `logging.getLogger("huggingface_hub.utils._http")`. Not `warnings.warn`,
#: not `print` — an ordinary logger call, on a *child* of the
#: `"huggingface_hub"` logger `_hf.quiet_hub_logging()` already mutes.
#:
#: It escapes that mute because it is never routed through it: this
#: module's own downloader talks to huggingface.co directly — no
#: `huggingface_hub` import, so nothing here ever calls
#: `quiet_hub_logging()` — and `faster_whisper` (this backend's only
#: consumer of the real library) imports `huggingface_hub` on the same
#: process the moment `stt_ct2._load()` runs, which both attaches the
#: library's *own* `StreamHandler` straight onto the `"huggingface_hub"`
#: logger (unconditionally, on import, regardless of anything muted
#: already) and does so from a thread this fetch has no ordering control
#: over. A handler-based mute cannot outrun that. A `Filter` on the exact
#: originating logger can: `Logger.handle()` checks a logger's own filters
#: before it ever walks up to a parent's handlers, so this drops the
#: record before either `huggingface_hub`'s handler or ours ever sees it —
#: whichever gets attached, whenever.
_HF_UNAUTH_LOGGER = "huggingface_hub.utils._http"

#: The phrase that names this one notice and no other. Anonymous access to
#: a public weight is this fetcher's ordinary, intended path (T3.4/T3.5) —
#: nobody here is meant to be told to set a token for that — so this drops
#: exactly that message by content, not the logger's output wholesale: a
#: real transfer error logged on the same logger must still get through.
_HF_UNAUTH_PHRASE = "unauthenticated requests"

_hf_unauth_muted = False
_hf_unauth_lock = threading.Lock()


class _DropUnauthenticatedWarning(logging.Filter):
    """Filters out only huggingface_hub's own "set a HF_TOKEN" notice."""

    def filter(self, record: logging.LogRecord) -> bool:
        return _HF_UNAUTH_PHRASE not in record.getMessage()


def _quiet_unauthenticated_warning() -> None:
    """Mute huggingface_hub's "set a HF_TOKEN" notice, once, before any
    fetch runs. Idempotent, same shape as `_hf.quiet_hub_logging()`'s own
    guard — see `_HF_UNAUTH_LOGGER`'s docstring for why a `Filter` on the
    originating logger is what actually holds regardless of when
    `huggingface_hub` gets imported."""
    global _hf_unauth_muted
    if _hf_unauth_muted:
        return
    with _hf_unauth_lock:
        if _hf_unauth_muted:
            return
        logging.getLogger(_HF_UNAUTH_LOGGER).addFilter(
            _DropUnauthenticatedWarning())
        _hf_unauth_muted = True


class Cancelled(RuntimeError):
    """The cancel event was set mid-download."""


class WeightMismatch(RuntimeError):
    """A file on disk is not the file the manifest describes (T3.5).

    A `RuntimeError` subclass on purpose: `session.py` already turns one
    into a line on the boot screen, so the refusal reaches a person
    through the path that exists rather than needing a new one.
    """


@dataclass(frozen=True)
class Weight:
    """One weight from the manifest, compatible with old code."""
    role: str
    bytes: int


def _manifest() -> dict:
    """Load the bundle manifest from the runtime directory.

    A machine with no manifest at all — a dev checkout, or a build that
    has not been packaged — has nothing to fetch, which is not an error.
    That case is answered by the `is_file` test below and not by catching
    `OSError`: `load_manifest` turns an unreadable path into a
    `ManifestError`, so an `except OSError` here could never fire. A
    manifest that exists but is malformed still raises, loudly.
    """
    runtime_dir = paths.home() / "runtime"
    manifest_path = runtime_dir / "manifest.json"
    if not manifest_path.is_file():
        return {}
    return load_manifest(manifest_path, root_dir=runtime_dir)


#: `stt`/`ct2`'s two tiers, standing in for the release manifest's own
#: entry until T5.2 builds a real one (see `_builtin_weights()`). The repo
#: ids and per-file sha256/size are `faster_whisper==1.2.1`'s own `_MODELS`
#: table resolved once by hand — "turbo" -> `mobiuslabsgmbh/faster-whisper-
#: large-v3-turbo` (a Hugging Face org rename currently redirects that id to
#: `dropbox-dash/faster-whisper-large-v3-turbo`; this fetches the redirect
#: target directly rather than lean on the redirect surviving a `Range`
#: request) and "small" -> `Systran/faster-whisper-small.en`. Recorded here
#: rather than read off `faster_whisper.utils._MODELS` at run time: a size
#: shown on the Prerequisites screen before a single byte is fetched must
#: not cost a network round trip, and this module does not import
#: `faster_whisper` at all (§3's "no huggingface_hub at runtime" applies
#: just as much to the library that wraps it).
_CT2_HF_REPO = {
    "turbo": "dropbox-dash/faster-whisper-large-v3-turbo",
    "small": "Systran/faster-whisper-small.en",
}

#: `(filename, size, sha256)` for every file `faster_whisper.download_model`
#: itself fetches for that repo (its own `allow_patterns` — `config.json`,
#: `preprocessor_config.json`, `model.bin`, `tokenizer.json`,
#: `vocabulary.*` — is why this list is shorter than the repo's full file
#: list; `README.md` and `.gitattributes` are never downloaded either way).
_CT2_FILES = {
    "turbo": (
        ("config.json", 2263,
         "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"),
        ("preprocessor_config.json", 340,
         "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
        ("model.bin", 1_617_884_929,
         "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"),
        ("tokenizer.json", 2_710_337,
         "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
        ("vocabulary.json", 1_068_114,
         "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
    ),
    "small": (
        ("config.json", 2657,
         "666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae"),
        ("model.bin", 483_545_366,
         "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a"),
        ("tokenizer.json", 2_128_466,
         "929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df"),
        ("vocabulary.txt", 422_309,
         "ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf"),
    ),
}


def ct2_turbo_model_id() -> str:
    """The identity of ct2's pinned turbo weights: the CUDA decode probe's
    verdict is keyed by it (`_accel`, Linux plan L30), so new weights mean
    a new probe."""
    h = hashlib.sha256()
    for name, size, sha in _CT2_FILES["turbo"]:
        h.update(f"{name}:{size}:{sha}\n".encode())
    return f"ct2-turbo-{h.hexdigest()[:16]}"


def _ct2_tier() -> str:
    """`tier.py`'s persisted decision, or `"turbo"` on a machine that has
    never measured — the same default `stt_ct2._resolve_tier()` applies at
    its own build time, so this module and the backend never disagree
    about which tier's weights belong in `~/.vori/models/stt/ct2/`."""
    from . import tier as tier_mod
    state = tier_mod.read()
    return state.tier if state is not None else tier_mod.TURBO


#: `stt`/`torch_whisper`'s one weights row (B2) — `openai/whisper-small.en`,
#: parked alongside `_CT2_HF_REPO` for the same reason: a size shown on the
#: Prerequisites screen before a byte moves must not cost a round trip.
#: There is no tier table here the way `_CT2_HF_REPO` has one — this
#: backend ships exactly the checkpoint B2 measured, and a second tier is a
#: later task's row to add, not a dict this one pre-guesses the shape of.
#: The eleven files are exactly what `WhisperProcessor.from_pretrained` and
#: `WhisperForConditionalGeneration.from_pretrained` read from a local
#: directory with `local_files_only=True` — verified by hand against a real
#: download (README.md and the three other-framework weight
#: files — flax, tf, and the fp32 `pytorch_model.bin` `model.safetensors`
#: already supersedes — are never fetched).
_TORCH_WHISPER_HF_REPO = "openai/whisper-small.en"

_TORCH_WHISPER_FILES = (
    ("config.json", 1943,
     "3441094addfb2a31ef62ea117e95bd6e437bbad8e93d3697fe420a4a6d3603a5"),
    ("generation_config.json", 1931,
     "aad4e18c0fb1d063c5b38b4080cec3c4c8cdfff95e1de4797013470654a5a72a"),
    ("model.safetensors", 966_992_008,
     "6014ac49b506df900f66f4aca6b0801eed7245594ace97bcaf73e0ae5b863066"),
    ("preprocessor_config.json", 184_990,
     "9b5cd03a36fbb8a627c64d98a5b5b126ead95a77720723944487311f0110b666"),
    ("tokenizer_config.json", 805,
     "14f84bdf4b9ecdbd4738ddc81c17a1baedfc02bb93c6e049c951e15a1b40b70d"),
    ("tokenizer.json", 2_405_679,
     "5eb60cec1e77aeeb6869a2bb5a8e01a84c3fe5d072d75369343021fe6f5310d0"),
    ("vocab.json", 798_156,
     "3ba3c3109ff33976c4bd966589c11ee14fcaa1f4c9e5e154c2ed7f99d80709e7"),
    ("merges.txt", 456_318,
     "1ce1664773c50f3e0cc8842619a93edc4624525b728b188a9e0be33b7726adc5"),
    ("normalizer.json", 52_666,
     "bf1c507dc8724ca9cf9903640dacfb69dae2f00edee4f21ceba106a7392f26dd"),
    ("special_tokens_map.json", 1830,
     "014f8f802366ed818919550be0ad9e35907327cb9e142e8aaa102420f460bda8"),
    ("added_tokens.json", 34_604,
     "560be47bea388757f8d4cc185c5d82067426cbb6361e38016dd90ddc01ab203a"),
)


def _ct2_builtin_weights() -> list[dict]:
    """`stt`/`ct2`'s rows, for a machine whose manifest has none of its own.

    Gated on `faster_whisper` being importable — the same test
    `stt_ct2.available()` makes — rather than on the OS name, so a target
    that could not run ct2 anyway never owes bytes for it. Mac clears this
    the same way: `faster-whisper` is not even a declared dependency there
    (`pyproject.toml`), so `find_spec` answers `None` without this function
    needing to know why. mlx-whisper's own Hugging Face cache fetch
    (`stt_mlx_whisper.py`) is a separate, pre-existing gap this does not
    close — "lifted as it was" the day that backend moved, and unrelated to
    the crash this one exists to fix: a non-Mac machine had no path to its
    stt weights at all, lazy or otherwise, until this function.
    """
    if importlib.util.find_spec("faster_whisper") is None:
        return []
    tier = _ct2_tier()
    repo = _CT2_HF_REPO.get(tier)
    if repo is None:
        return []
    return [
        {"role": "stt", "backend": "ct2", "tier": tier,
         "url": f"https://huggingface.co/{repo}/resolve/main/{name}",
         "sha256": sha, "size": size}
        for name, size, sha in _CT2_FILES[tier]
    ]


def _torch_whisper_builtin_weights() -> list[dict]:
    """`stt`/`torch_whisper`'s row — B2's Windows ARM64 engine, the same
    shape as `_ct2_builtin_weights()` and gated the same way: no
    `transformers`, no bytes owed."""
    if importlib.util.find_spec("transformers") is None:
        return []
    return [
        {"role": "stt", "backend": "torch_whisper", "tier": "small",
         "url": f"https://huggingface.co/{_TORCH_WHISPER_HF_REPO}"
                f"/resolve/main/{name}",
         "sha256": sha, "size": size}
        for name, size, sha in _TORCH_WHISPER_FILES
    ]


#: `stt`/`whisper_onnx`'s rows (`stt_whisper_onnx.py`) — the
#: `onnx-community/whisper-<tier>.en` exports, pinned to the commit each was
#: measured against: int8 encoder, fp32 merged decoder, tokenizer, generation
#: config. Sizes and sha256 recorded by hand from those exact files.
_WHISPER_ONNX_HF = {
    "small": ("onnx-community/whisper-small.en",
              "482fb8ba081b6e906f92efe103622316b2a0cc69"),
    "base": ("onnx-community/whisper-base.en",
             "51eefc0af78b103839eda9e7e4f4186acc6517fe"),
    "tiny": ("onnx-community/whisper-tiny.en",
             "2575352d61be1bf7225cf8f8b268a4678025fc58"),
}

_WHISPER_TOKENIZER = (
    "tokenizer.json", 2_405_679,
    "5eb60cec1e77aeeb6869a2bb5a8e01a84c3fe5d072d75369343021fe6f5310d0")

_WHISPER_ONNX_FILES = {
    "small": (
        ("onnx/encoder_model_int8.onnx", 92_326_127,
         "0a143c26b5aa5f549bef89a9363a56a5610a00985afe1e56443a71852bd642d4"),
        ("onnx/decoder_model_merged.onnx", 615_321_229,
         "12ac13a2dc4bd3ed56012bc63caa1cee67ca71d6a608d1a436fb5f4b5df1460e"),
        _WHISPER_TOKENIZER,
        ("generation_config.json", 1_956,
         "5490747ca976d6b3765280a0697d66489020c2afa6e754244d9cd093e1639331"),
    ),
    "base": (
        ("onnx/encoder_model_int8.onnx", 23_201_297,
         "3d4c91680a8050bc13b8fd0f9acc9deb19f6e535c83bbf58f13b2c7bbcdf8e8d"),
        ("onnx/decoder_model_merged.onnx", 208_519_480,
         "e98d168e2d82e7fb4fabcceabc4ec8ef986c864ddd5fc66ff3ef1410cd2c5cff"),
        _WHISPER_TOKENIZER,
        ("generation_config.json", 1_556,
         "3479b1f44a07e41db799e22599222fee5816738036def94a39841cb9cdbb4120"),
    ),
    "tiny": (
        ("onnx/encoder_model_int8.onnx", 10_124_977,
         "21712ecbe2d1078eaa206b41218a6dff945eb9ac0854b55fd584e8bc88b20368"),
        ("onnx/decoder_model_merged.onnx", 118_552_291,
         "33581ce4a48f9a59dad036a3939a24f290e0756e05387b977fe6f613460b495e"),
        _WHISPER_TOKENIZER,
        ("generation_config.json", 1_646,
         "7b2e8451ed5f118e75fdd991409d72119d21d2fef1eba9723f68fb9c57fe5dc9"),
    ),
}

#: `tts`/`kokoro_onnx`'s one row (`tts_kokoro_onnx.py`): the timestamped
#: export's `model_uint8.onnx`, pinned. The vocabulary and voice packs are
#: still the Hugging Face cache's, exactly as for `kokoro_torch`.
_KOKORO_ONNX_HF = ("onnx-community/Kokoro-82M-v1.0-ONNX-timestamped",
                   "dd4401a9add81ac692d20e240d22ec9dda82cc29")
_KOKORO_ONNX_FILE = (
    "onnx/model_uint8.onnx", 177_464_571,
    "b44c5c0d90458a8d9175cea933ff6d8a6351b74f1e651060df48672f5a167e4f")

#: The one target the two ONNX backends are selected on (`select.py`).
_ONNX_TARGET = "windows-arm64"


def _on_onnx_target() -> bool:
    from .. import capability
    return capability.target_key() == _ONNX_TARGET


def _whisper_onnx_builtin_weights() -> list[dict]:
    """`stt`/`whisper_onnx`'s rows — the tier `tier.py` chose and every
    tier below it on the ladder, so the step-down `tier.switch_live` makes
    has its files already on disk and never waits on a download. Gated on
    the target, not on a package: onnxruntime is installed everywhere, and
    a Mac or Linux box must never owe these bytes."""
    if not _on_onnx_target():
        return []
    from .backends import stt_whisper_onnx as stt_onnx

    tiers = [t for t, _ in stt_onnx.LADDER]
    start = tiers.index(stt_onnx.resolve_tier())
    rows = []
    for tier in tiers[start:]:
        repo, rev = _WHISPER_ONNX_HF[tier]
        rows += [
            {"role": "stt", "backend": "whisper_onnx", "tier": tier,
             "url": f"https://huggingface.co/{repo}/resolve/{rev}/{name}",
             "sha256": sha, "size": size}
            for name, size, sha in _WHISPER_ONNX_FILES[tier]
        ]
    return rows


def _kokoro_onnx_builtin_weights() -> list[dict]:
    """`tts`/`kokoro_onnx`'s row, gated the same way."""
    if not _on_onnx_target():
        return []
    from .backends import tts_kokoro_onnx as tts_onnx

    repo, rev = _KOKORO_ONNX_HF
    name, size, sha = _KOKORO_ONNX_FILE
    return [{"role": "tts", "backend": "kokoro_onnx", "tier": tts_onnx.TIER,
             "url": f"https://huggingface.co/{repo}/resolve/{rev}/{name}",
             "sha256": sha, "size": size}]


#: `stt`/`whisper_dml`'s rows (`stt_whisper_dml.py`, Windows GPU build tasks
#: W11): the fp16 large-v3-turbo export, pinned to the commit the design read
#: (A5). LFS sizes and sha256 from the Hugging Face tree API at that commit;
#: the three json files downloaded and hashed by hand. Its
#: `config.json` says 128 mel bins and a 51866-token vocabulary, which is
#: what `_onnx_whisper._Model` reads to build turbo's prefix and features.
_WHISPER_DML_HF = ("onnx-community/whisper-large-v3-turbo",
                   "360ebcde2559d60bb474678be3c1de9ef347d01a")

_WHISPER_DML_FILES = (
    ("onnx/encoder_model_fp16.onnx", 1_274_342_603,
     "fdadc70836e6b028fd5e580417c312208dad073d2d01e509e2d127c1373399d8"),
    ("onnx/decoder_model_merged_fp16.onnx", 344_227_339,
     "fdf10afca73a0c7bf87286cfb96cf7028a9edbc9bb02512509a526f95b126c9d"),
    ("tokenizer.json", 2_480_617,
     "6d8cbd7cd0d8d5815e478dac67b85a26bbe77c1f5e0c6d76d1ce2abc0e5f21ca"),
    ("generation_config.json", 3_897,
     "16f95291d2f47c944d3c2b19390bba7965666555c1ea2a0bdc850d1fab45612f"),
    ("config.json", 1_332,
     "35cd83669f75bc2867f3b3a4461850392d5e308cd6ea951c3700539883c28df1"),
)

#: The targets the DirectML backend can run on.
_DML_TARGETS = ("windows-x64", "windows-arm64")


def whisper_dml_model_id() -> str:
    """The identity of the pinned GPU speech weights: the stage-2 probe's
    verdict is keyed by it (`_accel`), so new weights mean a new probe."""
    h = hashlib.sha256()
    for name, size, sha in _WHISPER_DML_FILES:
        h.update(f"{name}:{size}:{sha}\n".encode())
    return f"{_WHISPER_DML_HF[1][:12]}-{h.hexdigest()[:16]}"


def _cpu_stt_files_present(target: str) -> bool:
    """The CPU candidate's files for `target` are on disk: ct2's tier
    directory on x64, `whisper_onnx`'s tier on arm64. The same checks their
    own `available()` makes."""
    if target == "windows-arm64":
        from .backends import stt_whisper_onnx as stt_onnx
        return stt_onnx._has_files(stt_onnx._model_dir(stt_onnx.resolve_tier()))
    from .backends import stt_ct2
    d = stt_ct2._model_dir(stt_ct2._resolve_tier())
    return d.is_dir() and any(d.iterdir())


def _whisper_dml_builtin_weights() -> list[dict]:
    """`stt`/`whisper_dml`'s five rows, or none (build tasks D6, F8).

    Offered only when all three hold: this is a Windows target; a DirectX 12
    adapter has passed the stage-1 probe (`_accel`'s cached verdict; this
    never spawns one); and the CPU candidate's files are already on disk.
    The last one is the guard against F8: `_resolved_weights` gives a role
    to the first backend that claims it, so a GPU row on a fresh install
    would starve the CPU candidate and the first session would have no
    ears. Here a fresh install fetches the CPU files first, and the GPU
    files on the next boot.
    """
    from .. import capability
    target = capability.target_key()
    if target not in _DML_TARGETS:
        return []
    try:
        from .backends import _accel
        v = _accel.verdict(_accel.cache_key("dml", "device"))
    except Exception:
        return []
    if v is None or not v.ok:
        return []
    try:
        if not _cpu_stt_files_present(target):
            return []
    except Exception:
        return []
    repo, rev = _WHISPER_DML_HF
    return [
        {"role": "stt", "backend": "whisper_dml", "tier": "turbo",
         "url": f"https://huggingface.co/{repo}/resolve/{rev}/{name}",
         "sha256": sha, "size": size}
        for name, size, sha in _WHISPER_DML_FILES
    ]


#: The CUDA library `ct2_cuda` needs that the driver does not provide
#: (Linux plan L29). Read off the shipped `ctranslate2==4.8.2` x86_64 wheel:
#: `libctranslate2` links the CUDA runtime statically and names only
#: `libcuda.so.1` (the driver's) and `libcublas.so.12`; it has no cuDNN
#: reference at all, so the plan's cuDNN download is not needed.
#: `libcublas.so.12` loads `libcublasLt.so.12` beside it. Both are on the CUDA
#: EULA's Attachment A (redistributable); the wheel's own licence is unpacked
#: beside them. Wheel size and sha256 from PyPI; member sizes from the wheel's
#: central directory.
_CUDA_LIBS_WHEEL = {
    "package": "nvidia-cublas-cu12",
    "version": "12.9.2.10",
    "url": "https://files.pythonhosted.org/packages/cb/c0/"
           "0a517bfe63ccd3b92eb254d264e28fca3c7cab75d07daea315250fb1bf73/"
           "nvidia_cublas_cu12-12.9.2.10-py3-none-manylinux_2_27_x86_64.whl",
    "size": 581_240_110,
    "sha256": "e4f53a8ca8c5d6e8c492d0d0a3d565ecb59a751b19cfdaa4f6da0ab2104c1702",
    "members": {
        "nvidia/cublas/lib/libcublasLt.so.12": 749_210_000,
        "nvidia/cublas/lib/libcublas.so.12": 105_140_976,
        "nvidia_cublas_cu12-12.9.2.10.dist-info/licenses/License.txt": 59_262,
    },
}

#: The shared libraries, in the order they must be preloaded (a library
#: before the one that needs it).
CUDA_LIBS = ("libcublasLt.so.12", "libcublas.so.12")

#: Where they are unpacked: `~/.vori/models/accel/cuda12/`.
_CUDA_ROLE, _CUDA_BACKEND = "accel", "cuda12"

#: Room left free on the disk after the fetch, beyond what it writes.
_CUDA_DISK_MARGIN = 1 << 30

_CUDA_TARGET = "linux-x64"


def cuda_libs_dir() -> Path:
    return paths.models() / _CUDA_ROLE / _CUDA_BACKEND


def cuda_libs_id() -> str:
    """`cublas-12.9.2.10`: what the decode probe's key records, so new
    libraries mean a new probe."""
    return f"cublas-{_CUDA_LIBS_WHEEL['version']}"


def _unpacked_name(member: str) -> str:
    return member.rsplit("/", 1)[-1]


def _marker(w: dict) -> Path:
    return cuda_libs_dir() / f".{w['url'].split('/')[-1]}.done"


def _wheel_libs_present(w: dict) -> bool:
    """A wheel row is present when its marker names this wheel's hash and
    every member it unpacked is on disk at its listed size. The wheel
    itself is deleted once unpacked."""
    try:
        with open(_marker(w), encoding="utf-8") as f:
            rec = json.load(f)
        if rec.get("sha256") != w["sha256"]:
            return False
        for member, size in w["members"].items():
            if (cuda_libs_dir() / _unpacked_name(member)).stat().st_size != size:
                return False
    except (OSError, ValueError, AttributeError):
        return False
    return True


def cuda_libs_present() -> bool:
    """The CUDA libraries are unpacked and complete (`stt_ct2_cuda`'s
    'libraries not fetched' answer). A file check; nothing is loaded."""
    return _wheel_libs_present(_cuda_libs_row())


def _cuda_libs_row() -> dict:
    w = _CUDA_LIBS_WHEEL
    return {"role": _CUDA_ROLE, "backend": _CUDA_BACKEND, "tier": "",
            "url": w["url"], "sha256": w["sha256"], "size": w["size"],
            "kind": "wheel-libs", "members": dict(w["members"]),
            "optional": True}


def _unpack_wheel_libs(wheel: Path, w: dict) -> None:
    """Unpack the row's members flat into the wheel's directory, write the
    marker, delete the wheel. Any failure (a full disk) removes what it
    wrote and the wheel, and raises: the next boot fetches again."""
    import zipfile

    out_dir = wheel.parent
    written: list[Path] = []
    try:
        with zipfile.ZipFile(wheel) as zf:
            for member in w["members"]:
                dest = out_dir / _unpacked_name(member)
                part = _part_path(dest)
                written.append(part)
                with zf.open(member) as src, open(part, "wb") as dst:
                    shutil.copyfileobj(src, dst, _HASH_CHUNK)
                if part.stat().st_size != w["members"][member]:
                    raise OSError(f"{member}: unpacked to the wrong size")
                part.replace(dest)
                written.append(dest)
        _marker(w).write_text(json.dumps({"sha256": w["sha256"],
                                          "members": w["members"]}),
                              encoding="utf-8")
    except (OSError, KeyError, zipfile.BadZipFile) as e:
        for p in written:
            p.unlink(missing_ok=True)
        raise RuntimeError(f"{wheel.name}: could not unpack: {e}") from e
    finally:
        wheel.unlink(missing_ok=True)


def _free_bytes(p: Path) -> int | None:
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return None


def _cuda_optional_weights() -> list[dict]:
    """GPU speech's files on Linux x64, or none (Linux plan L29).

    Offered only when: this is Linux x64; faster-whisper is installed; and
    the CUDA driver check (stage A, `_accel`) has passed on this machine,
    read from its cached verdict, never spawned from here. Then: the cuBLAS
    wheel, unpacked to `~/.vori/models/accel/cuda12/`, and ct2's turbo
    weights if this machine had dropped to `small` on its CPU (the GPU runs
    turbo only). Never offered when the disk would be left with under 1 GB:
    that is one logged line and no rows, and the CPU keeps serving.
    """
    from .. import capability

    if capability.target_key() != _CUDA_TARGET:
        return []
    if importlib.util.find_spec("faster_whisper") is None:
        return []
    try:
        from .backends import _accel
        v = _accel.verdict(_accel.cache_key("cuda", "driver"))
    except Exception:
        return []
    if v is None or not v.ok:
        return []
    rows = [_cuda_libs_row()]
    if _ct2_tier() != "turbo":
        repo = _CT2_HF_REPO["turbo"]
        rows += [{"role": "stt", "backend": "ct2", "tier": "turbo",
                  "url": f"https://huggingface.co/{repo}/resolve/main/{name}",
                  "sha256": sha, "size": size, "optional": True}
                 for name, size, sha in _CT2_FILES["turbo"]]
    missing = [w for w in rows if not _file_present(w)]
    if not missing:
        return rows
    need = sum(w["size"] + sum(w.get("members", {}).values()) for w in missing)
    free = _free_bytes(cuda_libs_dir())
    if free is not None and free < need + _CUDA_DISK_MARGIN:
        _note("cuda12", f"GPU speech files not fetched: they need "
                        f"{(need + _CUDA_DISK_MARGIN) / 1e9:.1f} GB free and "
                        f"{free / 1e9:.1f} GB is; speech stays on the CPU")
        return []
    return rows


def _optional_weights() -> list[dict]:
    """Files only an accelerator uses. Never in `prefetch()`'s pass, which
    the ears wait on at start-up; `prefetch_optional()` fetches them in the
    background afterwards, and the next start uses them."""
    return _cuda_optional_weights()


def prefetch_optional(*, cancel: threading.Event | None = None) -> list[str]:
    """Fetch every missing optional file (`_optional_weights`). Background
    only: writes no `download-state.json` (the start-up progress is about
    the files a session needs), says one line when it starts and one when
    it ends, resumes a `.part` from an earlier boot, deletes a file whose
    hash is wrong. Never raises; returns the errors, one line each."""
    cancel = cancel or threading.Event()
    try:
        rows = [w for w in _optional_weights() if not _file_present(w)]
    except Exception as e:                                  # noqa: BLE001
        return [f"optional weights: {e}"]
    if not rows:
        return []
    total = sum(w["size"] for w in rows)
    _note("optional", f"fetching {len(rows)} file(s), {total / 1e9:.2f} GB, "
                      f"for GPU speech; used from the next start")
    errors = []
    for w in rows:
        if cancel.is_set():
            break
        dest = _weight_path(w["role"], w["backend"], w["tier"],
                            w["url"].split("/")[-1])
        try:
            if not _adopt_from_hf_cache(w["url"], dest, w["sha256"], w["size"]):
                _download_with_resume(w["url"], dest, cancel=cancel)
                _verify_and_rename(_part_path(dest), dest, w["sha256"])
            if w.get("kind") == "wheel-libs":
                _unpack_wheel_libs(dest, w)
        except Cancelled:
            break
        except Exception as e:                              # noqa: BLE001
            errors.append(" ".join(str(e).split())[:200])
    _note("optional", "GPU speech files fetched" if not errors and not
          cancel.is_set() else f"GPU speech files not fetched: "
          f"{'; '.join(errors) or 'cancelled'}; retried next start")
    return errors


def _builtin_weights() -> list[dict]:
    """Every local `stt` backend's fallback row, ct2 first.

    Both helpers are gated purely on their own package being importable, so
    a dev machine that happens to have both `faster_whisper` and
    `transformers` installed gets both rows back here — deliberately: which
    one actually gets used is `_resolved_weights()`'s call (one fallback per
    role, first one wins), not this function's, and ct2 is listed first so
    it keeps winning that tie everywhere it is the real pick (§4.2:
    "ct2 stays the pick on x64/Linux/Mac"). `torch_whisper` only ever
    surfaces on a machine where `faster_whisper` has nothing to offer at
    all — true today of every real windows-arm64 box, since CTranslate2
    ships no wheel there.

    The GPU rows (`whisper_dml`) come before everything, but exist only
    once the CPU candidate's files are on disk (see
    `_whisper_dml_builtin_weights`), so they never starve it.

    On windows-arm64 the ONNX rows come first and claim both roles
    (`_resolved_weights`' first-backend-wins), so a fresh install fetches
    the onnxruntime models and not torch's 967 MB `small.en`; a box that
    already has torch's files keeps them, and `torch_whisper` stays a
    working fallback there.
    """
    return (_whisper_dml_builtin_weights()
            + _whisper_onnx_builtin_weights() + _kokoro_onnx_builtin_weights()
            + _ct2_builtin_weights() + _torch_whisper_builtin_weights())


def _resolved_weights(*, include_fallback: bool) -> list[dict]:
    """Every weight a caller should consider: the manifest's own rows, plus
    — only when a real boot asks for it — the built-in fallback for
    whichever roles the manifest does not cover.

    `include_fallback` defaults to off everywhere in this module and is
    turned on only by `session.py`'s real prefetch call. `weights_testkit.py`
    promises its tests never touch the network, and `_builtin_weights()`
    otherwise would: a fixture manifest built for a `vad`-only test carries
    no `stt` row, so without this switch every one of those tests would
    also pick up a real `https://huggingface.co/...` URL for `stt` the
    moment it ran on a non-Mac machine — passing on a Mac, failing (or
    worse, hanging on a real download) everywhere else. A row a real
    manifest already has for a role wins outright; the fallback only fills
    a gap, never overrides one — and now that `_builtin_weights()` can name
    more than one backend for the same role (ct2 and `torch_whisper` both
    answer for `stt` on a machine with both installed), a role's fallback
    is claimed by whichever backend's row it sees first and every other
    backend's rows for that role are skipped, so a gap gets exactly one
    backend's files rather than a mix of two backends' — a role is never
    covered file-by-file, one row per role would just as wrongly drop
    ct2's other four files the moment its first file claimed the role.
    """
    weights = list(_manifest().get("weights", []))
    if not include_fallback:
        return weights
    manifest_roles = {w.get("role") for w in weights}
    claimed_by: dict[str, str] = {}
    for w in _builtin_weights():
        role, backend = w["role"], w.get("backend")
        if role in manifest_roles:
            continue
        if role in claimed_by and claimed_by[role] != backend:
            continue
        claimed_by[role] = backend
        weights.append(w)
    return weights


def _weight_path(role: str, backend: str, tier: str, filename: str) -> Path:
    """The path where a weight file is stored."""
    return paths.models() / role / backend / tier / filename


def _part_path(dest: Path) -> Path:
    """`<file>.part` — the suffix is APPENDED, never substituted.

    `Path("model.safetensors").with_suffix(".part")` is `model.part`: it
    replaces the extension. Two weights in one `<role>/<backend>/<tier>/`
    directory that share a stem — `model.safetensors` and `model.bin` —
    would then share a single partial file, and a resume would splice one
    file's tail onto the other's head. The sha256 at the end would catch
    it, but only as "sha256 mismatch", which names the wrong cause.
    """
    return dest.with_name(dest.name + ".part")


def _sha256_file(path: Path) -> str:
    """sha256 of a file, read a chunk at a time.

    Never `path.read_bytes()`. A weight is gigabytes and this runs once per
    file; reading the whole thing in to hash it would peak at the size of
    the largest model. Same loop as `vori/manifest/validate.py`.
    """
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(_HASH_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _note(dest_name: str, text: str) -> None:
    """One line about server behaviour, to the machine channel and stderr.

    Both, on purpose: the machine ledger is what anyone reads back after
    the fact, and stderr is what is visible when a download is being
    watched live.
    """
    line = f"[weights] {dest_name}: {text}"
    machine.record("notice", line)
    print(line, file=sys.stderr)


def _response_status(response) -> int:
    """The HTTP status of an `urlopen` result, or 0 if it has none."""
    status = getattr(response, "status", None)
    if status is None:
        getter = getattr(response, "getcode", None)
        status = getter() if callable(getter) else None
    return int(status) if status is not None else 0


def _hf_cache_root() -> Path:
    """Where an existing Hugging Face cache lives on this machine (T3.4).

    The same precedence `huggingface_hub` itself resolves — `HF_HUB_CACHE`,
    then `HF_HOME/hub`, then `XDG_CACHE_HOME/huggingface/hub`, then
    `~/.cache/huggingface/hub`. Nothing here imports `huggingface_hub` to
    ask it (§3 removed that dependency at runtime, and the seam checker
    enforces it); the layout is stable and four lines of `os.environ` is
    the whole of it.
    """
    explicit = os.environ.get("HF_HUB_CACHE")
    if explicit:
        return Path(explicit).expanduser()
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        return Path(hf_home).expanduser() / "hub"
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg).expanduser() / "huggingface" / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def _hf_repo_and_path(url: str) -> tuple[str, str, str] | None:
    """`(repo_id, revision, path_in_repo)` for a Hugging Face URL, else None.

    The one shape that matters is
    `https://huggingface.co/<owner>/<repo>/resolve/<rev>/<path…>`. Anything
    else — another host, a bare repo root, a URL with no `resolve` segment
    — returns None and the caller downloads, which is the correct answer
    for a weight that never came from Hugging Face in the first place.
    """
    split = urlsplit(url)
    if split.hostname not in _HF_HOSTS:
        return None
    parts = [p for p in split.path.split("/") if p]
    if len(parts) < 5 or parts[2] != "resolve":
        return None
    return f"{parts[0]}/{parts[1]}", parts[3], "/".join(parts[4:])


def _hf_candidates(url: str) -> list[Path]:
    """Every file an existing Hugging Face cache might already hold for `url`.

    `snapshots/<rev>/<path>` is the documented place to look, and it is
    tried first. But `<rev>` in a manifest URL is usually a branch name
    while the snapshot directory is named after the commit that branch
    resolved to; `refs/<rev>` is the file mapping one to the other. When
    neither names a hit, every snapshot in the repo is offered.

    Widening the search like that is safe because a path here only ever
    *proposes* a candidate. `_adopt_from_hf_cache` hashes it, and the
    sha256 is what authorises the adoption — bytes that match the manifest
    are the right bytes whichever revision directory they were filed under.
    """
    found = _hf_repo_and_path(url)
    if not found:
        return []
    repo_id, revision, rel = found

    repo_dir = _hf_cache_root() / ("models--" + repo_id.replace("/", "--"))
    snapshots = repo_dir / "snapshots"

    revisions = [revision]
    ref = repo_dir / "refs" / revision
    try:
        with ref.open("r", encoding="utf-8") as f:
            pinned = f.read(_REF_READ).strip()
        if pinned and pinned not in revisions:
            revisions.insert(0, pinned)
    except (OSError, ValueError):
        # No ref file, or one that is not text. Neither is a reason to
        # give up: the revision in the URL is still worth trying, and the
        # sweep below is still there behind it.
        pass

    candidates = []
    for name in revisions:
        candidate = snapshots / name / rel
        if candidate.is_file():
            candidates.append(candidate)
    if candidates:
        return candidates

    try:
        every = sorted(snapshots.iterdir())
    except OSError:
        return []
    return [d / rel for d in every if (d / rel).is_file()]


def _place(src: Path, dest: Path) -> bool:
    """Hardlink `src` onto `dest`, copying when the link cannot be made.

    Through a temporary sibling and a rename, never straight onto `dest`:
    a copy that dies half-way must not leave something that looks like a
    finished weight. The temporary name is `.adopt` and deliberately not
    `.part` — `_download_with_resume` `Range`-resumes a `.part`, and
    resuming a half-copied file would splice a download onto its tail.

    A hardlink is the point of the whole exercise: a warm cache costs
    zero bytes of disk as well as zero bytes of network. `os.link` follows
    the symlink a snapshot entry usually is, so what gets linked is the
    blob, and the weight survives the cache being cleaned out from under it.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".adopt")
    tmp.unlink(missing_ok=True)
    try:
        try:
            os.link(src, tmp)
        except OSError:
            # A different filesystem, or a cache mounted read-only in a way
            # that refuses links. Copying costs the disk but still costs no
            # network, which is the done-condition that matters.
            shutil.copyfile(src, tmp)
            if tmp.stat().st_size != src.stat().st_size:
                raise OSError(f"copy is {tmp.stat().st_size} bytes, "
                              f"source is {src.stat().st_size}")
        tmp.replace(dest)
        return True
    except OSError as e:
        tmp.unlink(missing_ok=True)
        _note(dest.name, f"could not adopt {src}: {e}")
        return False


def _adopt_from_hf_cache(url: str, dest: Path, sha256: str, size: int) -> bool:
    """Take a file out of an existing Hugging Face cache instead of fetching.

    True when `dest` now holds the right bytes and nothing was downloaded.

    The hash is the gate, not the path. A cache entry whose sha256 is not
    the manifest's is **ignored** — said out loud, then left completely
    alone. It is not adopted, and it is not repaired either: someone
    else's cache is not ours to trust or to write into. The download that
    follows is the correct outcome, and the note is what explains why a
    machine with a warm cache downloaded anyway.

    Size is checked before the hash because hashing a file that is
    self-evidently the wrong one would stream gigabytes to learn nothing.
    """
    for src in _hf_candidates(url):
        try:
            on_disk = src.stat().st_size
        except OSError:
            continue
        if on_disk != size:
            _note(dest.name,
                  f"the Hugging Face cache entry {src} is {on_disk} bytes "
                  f"and the manifest says {size} — ignored, not adopted")
            continue

        try:
            actual = _sha256_file(src)
        except OSError as e:
            _note(dest.name, f"could not read {src}: {e} — ignored, not adopted")
            continue
        if actual != sha256:
            _note(dest.name,
                  f"the Hugging Face cache entry {src} hashes to {actual} and "
                  f"the manifest says {sha256} — ignored, not adopted")
            continue

        if _place(src, dest):
            _note(dest.name,
                  f"adopted from the Hugging Face cache at {src}, "
                  f"nothing downloaded")
            return True
    return False


def _download_with_resume(
    url: str, dest: Path, *, cancel: threading.Event | None = None,
    on_bytes: Callable[[int], None] | None = None,
) -> None:
    """Download a file into `<dest>.part` with Range-based resume.

    `on_bytes(downloaded)` is called after every chunk with this file's
    own byte count, not the prefetch's — `prefetch` is what knows about
    other files and the state file, this function only knows about one.

    The caller verifies and renames. Raises `Cancelled` if `cancel` is set.
    """
    cancel = cancel or threading.Event()
    dest.parent.mkdir(parents=True, exist_ok=True)
    part_file = _part_path(dest)

    resume_from = 0
    if part_file.exists():
        resume_from = part_file.stat().st_size

    try:
        headers = {}
        if resume_from > 0:
            headers["Range"] = f"bytes={resume_from}-"

        req = Request(url, headers=headers)
        with urlopen(req, timeout=30) as response:
            mode = "ab"
            # A `Range` request the server declines to honour comes back
            # 200 with the WHOLE body, not 206 with the tail. Appending
            # that onto the partial produces a file that is too long and
            # hashes to nothing; the sha256 at the end would refuse it,
            # but it would report "sha256 mismatch" for what is really a
            # server that ignores Range. Catch it here, where the cause is
            # still known, and restart the file from zero.
            status = _response_status(response)
            if resume_from > 0 and status != 206:
                _note(dest.name,
                      f"asked for bytes {resume_from}- and the server "
                      f"answered HTTP {status}, not 206 — the Range was "
                      f"not honoured, so the .part is truncated to zero "
                      f"and the file restarts from the beginning")
                mode = "wb"
                resume_from = 0

            downloaded = resume_from

            with open(part_file, mode) as f:
                while True:
                    if cancel.is_set():
                        raise Cancelled("cancelled")

                    chunk = response.read(_NET_CHUNK)
                    if not chunk:
                        break

                    f.write(chunk)
                    downloaded += len(chunk)
                    if on_bytes is not None:
                        try:
                            on_bytes(downloaded)
                        except Exception:
                            pass

    except HTTPError as e:
        if e.code == 416:
            part_file.unlink(missing_ok=True)
            raise RuntimeError(f"{dest.name}: corrupted .part file (got HTTP 416), removed; retry")
        raise
    except Exception as e:
        if cancel.is_set():
            raise Cancelled("cancelled")
        raise RuntimeError(f"{dest.name}: download failed: {e}") from e


def _verify_and_rename(part_file: Path, dest: Path, expected_sha: str) -> None:
    """Verify the part file's hash and atomically rename it."""
    if not part_file.exists():
        raise RuntimeError(f"{dest.name}: .part file disappeared")

    actual_sha = _sha256_file(part_file)
    if actual_sha != expected_sha:
        part_file.unlink()
        raise RuntimeError(f"{dest.name}: sha256 mismatch; expected {expected_sha}, got {actual_sha}")

    part_file.replace(dest)


def state_path() -> Path:
    """Where `download-state.json` lives (T3.3).

    This module's own writer and `session.py`'s poller both resolve it
    here, so there is exactly one answer to "where" — never a path built
    twice and allowed to drift apart.
    """
    return paths.models() / STATE_FILENAME


def _write_state(payload: dict) -> None:
    """Write `download-state.json` atomically.

    Through a temporary sibling and `os.replace`, the same shape as
    `_place`'s hardlink-or-copy above and for the same reason: a reader —
    `read_state`, polling from another thread, or a fresh process started
    after this one was killed — must never see a file half-written by a
    process that died mid-write.
    """
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(path)


def read_state() -> dict | None:
    """The last `download-state.json` written, or `None`.

    Absent, unreadable, or not valid JSON all come back as `None` rather
    than raising: a poller on another thread, or a fresh process racing
    this module's own writer, must be refused a half-read file rather than
    handed one to crash on. `None` reads as "nothing to report", the same
    answer as a file that was never written.
    """
    try:
        text = state_path().read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _file_record(w: dict, *, state: str, done_bytes: int) -> dict:
    """One `download-state.json` file entry, in the row's shape.

    `sha256` here is always the manifest's expected hash, never one
    computed off the file on disk — a "done" file is trusted on
    `present()`'s size check alone (T3.5's re-hash is a separate, on-demand
    path), so this must not imply a hash was taken just to report state.
    """
    dest = _weight_path(w["role"], w["backend"], w["tier"],
                        w["url"].split("/")[-1])
    return {
        "role": w["role"], "backend": w["backend"], "tier": w["tier"],
        "url": w["url"], "path": str(dest),
        "done_bytes": done_bytes, "total_bytes": w["size"],
        "sha256": w["sha256"], "state": state,
    }


WEIGHTS: tuple[Weight, ...] = ()


def rows(*, include_fallback: bool = False) -> list[Weight]:
    """The weights this session needs, from the manifest."""
    weights = _resolved_weights(include_fallback=include_fallback)

    result = []
    for w in weights:
        role = w.get("role", "")
        if role:
            result.append(Weight(role, w.get("size", 0)))
    return result


def _verify_requested() -> bool:
    """True when this boot asked for the full re-hash (`--verify-weights`).

    The environment carries it rather than a module flag or a `CFG` field:
    the prefetch runs on a thread inside a session that imports this
    module lazily, and workers are separate processes that inherit the
    environment and nothing else. `vori --verify-weights` sets it.
    """
    return os.environ.get("VORI_VERIFY_WEIGHTS", "").strip().lower() \
        not in ("", "0", "false", "no", "off")


def _listed_name(w: dict) -> str:
    """`<role>/<backend>/<tier>/<file>` — how a weight is named in a refusal.

    The bare filename would do for one model and stop doing the moment two
    roles both ship a `model.safetensors`. A person reading "refused" needs
    to know which file to go and look at.
    """
    return f"{w['role']}/{w['backend']}/{w['tier']}/{w['url'].split('/')[-1]}"


def verify_on_disk(*, rehash: bool | None = None,
                   include_fallback: bool = False) -> None:
    """Check the weights already on disk against the manifest (T3.5).

    Size, always: it is one `stat` per file and costs nothing, which is
    why it can run at every boot. The sha256 only when the size disagrees
    with the manifest, or when `rehash` (default: whether
    `--verify-weights` was passed) asks for it. A full re-hash of every
    model on every start is what `present()`'s docstring refuses to do,
    and this does not quietly undo that.

    A file that is **absent** is not a mismatch — that is a first run, and
    `prefetch` fetches it. A file that is **wrong** raises `WeightMismatch`
    naming it, and is left exactly where it is: not deleted, not renamed
    out of the way, and above all not re-fetched. A silent re-fetch turns
    a failing disk into a mystery download, and does it again every boot,
    with nothing on the screen ever saying why.

    Every bad file is named in one raise rather than the first one
    aborting the pass, because "one of your weights is broken" and "your
    disk is going" are different messages and the count is what tells
    them apart.
    """
    rehash = _verify_requested() if rehash is None else rehash

    problems: list[str] = []
    for w in _resolved_weights(include_fallback=include_fallback):
        dest = _weight_path(w["role"], w["backend"], w["tier"],
                            w["url"].split("/")[-1])
        try:
            stat = dest.stat()
        except OSError:
            continue

        wrong_size = stat.st_size != w["size"]
        if not (wrong_size or rehash):
            continue

        actual = _sha256_file(dest)
        if actual == w["sha256"] and not wrong_size:
            continue

        name = _listed_name(w)
        if actual == w["sha256"]:
            # Right bytes, wrong recorded size: the file is fine and the
            # manifest contradicts itself. Still a refusal — accepting it
            # would mean trusting a manifest that has already been caught
            # being wrong about the thing it exists to assert.
            problems.append(
                f"{name}: {stat.st_size} bytes on disk where the manifest "
                f"says {w['size']}, yet the sha256 matches — the manifest "
                f"disagrees with itself")
        else:
            measured = (f" ({stat.st_size} bytes on disk, expected "
                        f"{w['size']})" if wrong_size else "")
            problems.append(
                f"{name}: sha256 {actual} where the manifest says "
                f"{w['sha256']}{measured}")

    if problems:
        raise WeightMismatch(
            f"{len(problems)} weight file(s) on disk do not match the "
            f"manifest and were left alone rather than re-fetched: "
            + "; ".join(problems))


def present(weight: Weight, *, verify: bool = False,
            include_fallback: bool = False) -> bool:
    """True when every file for this weight's role is on disk.

    Cheap by default: existence, and size against the manifest. Nothing is
    read. This is called once per weight by `total_bytes()`, which
    `session.py:_start_weight_prefetch` calls on the boot thread — hashing
    here would mean every start streams every model file on disk, for ever.

    `verify=True` adds the full sha256 and is the on-demand re-hash. No
    caller inside this module passes it; boot must not — unless the boot
    asked for it by name, which is what `_verify_requested()` answers.
    `--verify-weights` makes this expensive on purpose: re-hashing every
    model on disk is precisely what was requested, and it is the only way
    a wrong file of the *right size* is caught on a machine that owes
    nothing and would otherwise never reach `prefetch`.

    Verification did not disappear, it moved: a freshly downloaded file is
    still hashed in full by `_verify_and_rename` before it is renamed into
    place, so nothing is ever accepted unverified. **T3.5 owns the
    boot-time verification policy** ("verify at every boot, and re-hash on
    demand") and this cheap presence check is what it builds on — a full
    re-hash of the whole model directory is explicitly not what boot does.
    """
    weights = _resolved_weights(include_fallback=include_fallback)

    for w in weights:
        if w.get("role") != weight.role:
            continue

        dest = _weight_path(w["role"], w["backend"], w["tier"],
                            w["url"].split("/")[-1])
        try:
            stat = dest.stat()
        except OSError:
            return False
        if stat.st_size != w["size"]:
            return False

        if (verify or _verify_requested()) \
                and _sha256_file(dest) != w["sha256"]:
            return False

    return True


def _file_present(w: dict) -> bool:
    """One row's file on disk at its listed size (and hash, when a re-hash
    was asked for) — `present()`'s test, per file rather than per role.

    Per file because a role can now span several tiers' files
    (`whisper_onnx`): asking per role marked every file of the role missing
    the moment one was, and the fetch then re-downloaded the ones already
    on disk.
    """
    if w.get("kind") == "wheel-libs":
        return _wheel_libs_present(w)
    dest = _weight_path(w["role"], w["backend"], w["tier"],
                        w["url"].split("/")[-1])
    try:
        if dest.stat().st_size != w["size"]:
            return False
    except OSError:
        return False
    if _verify_requested() and _sha256_file(dest) != w["sha256"]:
        return False
    return True


def total_bytes(missing_only: bool = True, *,
                include_fallback: bool = False) -> int:
    """How much this machine still has to download.

    Uses the cheap `present()`, deliberately — see its docstring. This runs
    on the boot thread.
    """
    weights = _resolved_weights(include_fallback=include_fallback)

    total = 0
    for w in weights:
        if missing_only and _file_present(w):
            continue
        total += w.get("size", 0)

    return total


def prefetch(*, cancel: threading.Event | None = None,
             include_fallback: bool = False) -> None:
    """Fetch every missing weight from the manifest, writing
    `download-state.json` as it goes (T3.3).

    `include_fallback` folds in `_builtin_weights()` — see its docstring
    and `_resolved_weights()`'s for why this defaults off and why
    `session.py` is the one caller that turns it on.

    Raises `Cancelled` when the event is set mid-download, and
    `WeightMismatch` when a file already on disk is not the file the
    manifest describes. There is no callback parameter any more: this is
    the one writer of the state file, and `session.py` (or anything else
    that wants to watch) polls `read_state()` off a thread of its own —
    which means a page that joined mid-download and a fresh process
    started after this one was killed read the exact same file.

    `total_bytes` in the state file is what this run owes — bytes for
    weights already `present()` are not in it — the same "missing only"
    number `total_bytes(missing_only=True)` has always reported, so a
    reader that only ever saw the old callback's `(role, file, done,
    total)` sees the same numbers in the new place.

    `verify_on_disk` runs first, before a single byte is fetched. That
    ordering is the whole of T3.5: a weight truncated on disk has a size
    that disagrees with the manifest, so it counts as missing, so without
    the gate the very next boot would quietly download over it and the
    corruption would never be mentioned. It is also why a corrupt file is
    never repaired out of the Hugging Face cache below — the refusal
    happens before adoption is even considered.
    """
    _quiet_unauthenticated_warning()

    cancel = cancel or threading.Event()
    weights = _resolved_weights(include_fallback=include_fallback)

    if not weights:
        _write_state({"files": [], "done_bytes": 0, "total_bytes": 0,
                      "stage": "ready", "error": ""})
        return

    verify_on_disk(include_fallback=include_fallback)

    records: list[dict] = []
    missing_weights: list[dict] = []
    owed_total = 0
    for w in weights:
        if _file_present(w):
            records.append(_file_record(w, state="done", done_bytes=w["size"]))
        else:
            records.append(_file_record(w, state="pending", done_bytes=0))
            missing_weights.append(w)
            owed_total += w.get("size", 0)

    by_path = {r["path"]: r for r in records}

    def _snapshot(stage: str, downloaded: int, *, error: str = "") -> None:
        _write_state({"files": records, "done_bytes": downloaded,
                      "total_bytes": owed_total, "stage": stage,
                      "error": error})

    if not missing_weights:
        _snapshot("ready", 0)
        return

    _snapshot("downloading", 0)

    downloaded = 0
    last_write = [0.0]
    for w in missing_weights:
        if cancel.is_set():
            _snapshot("cancelled", downloaded)
            raise Cancelled("cancelled")

        role = w["role"]
        backend = w["backend"]
        tier = w["tier"]
        url = w["url"]
        sha256 = w["sha256"]
        size = w["size"]
        filename = url.split("/")[-1]

        dest = _weight_path(role, backend, tier, filename)
        part_file = _part_path(dest)
        rec = by_path[str(dest)]
        rec["state"] = "downloading"
        base_done = downloaded

        # T3.4: the bytes may already be on this machine, in a Hugging
        # Face cache some earlier tool warmed. Adoption is hashed, so it
        # is as safe as a download and costs no network at all.
        if _adopt_from_hf_cache(url, dest, sha256, size):
            downloaded += size
            # A half-finished download of the file we just adopted is no
            # longer a resume point, it is litter — and litter a later run
            # would try to `Range`-resume against a file it no longer needs.
            part_file.unlink(missing_ok=True)
            rec["state"], rec["done_bytes"] = "done", size
        else:
            def _on_bytes(file_done: int, rec=rec, base_done=base_done) -> None:
                rec["done_bytes"] = file_done
                now = time.monotonic()
                if now - last_write[0] < _STATE_INTERVAL and file_done < size:
                    return
                last_write[0] = now
                _snapshot("downloading", base_done + file_done)

            try:
                _download_with_resume(url, dest, cancel=cancel,
                                      on_bytes=_on_bytes)
                _verify_and_rename(part_file, dest, sha256)
                downloaded += size
                rec["state"], rec["done_bytes"] = "done", size
            except Cancelled:
                _snapshot("cancelled", base_done + rec["done_bytes"])
                raise
            except Exception as e:
                rec["state"] = "error"
                _snapshot("error", base_done + rec["done_bytes"],
                          error=" ".join(str(e).split())[:200])
                raise RuntimeError(f"weights.prefetch: {e}") from e

        _snapshot("downloading", downloaded)

    _snapshot("ready", downloaded)
