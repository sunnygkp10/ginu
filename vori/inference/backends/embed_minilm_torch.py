"""Sentence embeddings for memory search — sentence-transformers on torch CPU.

T1.3, design §1.1's inventory row `SentenceTransformerEncoder`
(`memory/embeddings.py:35-70`) and §2.6. The class below is that class,
moved rather than rewritten: same lazy load behind the same double-checked
lock, same `cache_folder`, same `normalize_embeddings=True`, same four
status strings. What is new is only what the seam asks every backend for —
an `id`, a `device`, and a module that can answer "could this machine run
me?" without importing torch to find out.

This role ships on every target and is the least platform-dependent of the
seven: `all-MiniLM-L6-v2` is 90 MB of torch CPU and runs wherever torch
does. It is here because §1 question 1 is about the *import*, not the
difficulty — `import sentence_transformers` above the seam is the thing
`scripts/check_seam_imports.py` refuses, and one module under `backends/`
is what makes `vori/memory/embeddings.py` a plain numpy vector store again.

Budget: none, and `roles.BUDGETS["embedding"]` says why — this role is off
the voice path. While the weights download, `status` is
`model_downloading` and the retrieval layers fall back to lexical
(`memory/retrieve.py:100`) without any turn waiting on it.
"""
from __future__ import annotations

import importlib.util
import threading
from typing import TYPE_CHECKING

from ...storage import paths
from .. import roles

if TYPE_CHECKING:
    import numpy as np

id = "minilm_torch"
role = roles.EMBEDDING

#: The weights this backend is. `memory/embeddings.py:DEFAULT_MODEL` holds
#: the same string because the vector *cache directory* is keyed by it
#: (`cache/embeddings/<model>/`) and that key is the store's, above the
#: seam. The two must agree, and `scripts/test_inference_backends.py`
#: asserts they do rather than leaving one to drift.
MODEL = "all-MiniLM-L6-v2"


def available(hardware: roles.Hardware) -> roles.Availability:
    """Is sentence-transformers importable here.

    Checked by `find_spec`, not by importing: `available()` is asked on
    every machine and importing torch to answer it would cost a second and
    a gigabyte on a machine that then does not select this backend at all.

    The weights are deliberately *not* checked. They download on first use
    and the status this backend reports while that happens
    (`model_downloading`) is the thing the memory layer already degrades
    against — answering `WEIGHTS_NOT_FETCHED` here would turn a slow first
    search into an absent role for the whole session.
    """
    if importlib.util.find_spec("sentence_transformers") is None:
        return roles.Availability.no(
            "sentence-transformers is not installed",
            hint="it is a declared dependency; a runtime missing it is a "
                 "broken install rather than a machine that cannot embed")
    return roles.Availability.yes()


def build() -> "MiniLMEmbedding":
    return MiniLMEmbedding()


class MiniLMEmbedding:
    """Lazy, resident wrapper. `status` is what memory-meta reports."""

    id = "minilm_torch"
    device = "cpu"

    def __init__(self, model_name: str = MODEL):
        self.model_name = model_name
        self.status = "loading"
        self._model = None
        self._lock = threading.Lock()

    @property
    def model(self) -> str:
        """`roles.Embedding.model` — the weights' name, separate from `id`.
        The store keys its vector cache directory by this, so two models'
        vectors can never mix."""
        return self.model_name

    def _load(self):
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is not None:
                return self._model
            target = paths.models() / "embeddings"
            # HF's cache layout is models--<org>--<name>, not the bare name.
            hf_dir = target / ("models--sentence-transformers--"
                               + self.model_name.split("/")[-1])
            downloaded = hf_dir.exists() and any(hf_dir.rglob("*.json"))
            self.status = "loading" if downloaded else "model_downloading"
            try:
                from sentence_transformers import SentenceTransformer
                self._model = SentenceTransformer(
                    self.model_name, cache_folder=str(target))
                self.status = "ready"
            except Exception:
                self.status = "unavailable"
                raise
        return self._model

    def encode(self, texts: list[str]) -> "np.ndarray":
        import numpy as np

        model = self._load()
        return np.asarray(model.encode(texts, normalize_embeddings=True))
