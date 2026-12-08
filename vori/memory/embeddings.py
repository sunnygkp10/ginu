"""Local embeddings as cache (memory spec §6).

Vectors live at `cache/embeddings/<model-name>/` — manifest.json +
vectors.npz — keyed by note id + content hash, so renames never orphan
and content changes are detectable. Never committed; delete the directory
and it rebuilds. Vectors from two models never mix: the directory is per
model name, and a model switch leaves the old directory alone (cheap to
switch back) while a full build runs for the new one.

No vector database: a few thousand 384-dim vectors is ~5 MB; brute-force
cosine with NumPy is single-digit milliseconds (D-MEM-7).

The encoder itself is no longer here. Since T1.3 (platform-independence
design §1.1, §2.6) it is an inference backend —
`vori/inference/backends/embed_minilm_torch.py` — selected by
`select.choose(roles.EMBEDDING)` and handed to the store, which keeps its
threads, its lock, its cache layout and its callers unchanged. The model
still loads lazily and stays resident (§6.4 — loading per call is the
latency trap), and while the weights download `status` is
`model_downloading` and callers fall back to the lexical layers; that
status now reaches memory-meta through `EmbeddingStore.status`, which is
also where a role with no backend at all reads as `unavailable` instead of
raising on the way to being reported (FR-8).

`Encoder` is `roles.Embedding` renamed, not redesigned: the Protocol that
lived here already had `encode(texts) -> ndarray`, which is why every test
in the suite hands this store its own bag-of-words double and none of them
had to change.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable

import numpy as np

from ..inference import roles, select
from ..inference.roles import Embedding as Encoder
from ..storage import cache, git, logs
from ..storage.index import Index
from ..storage.schema import utcnow
from ..storage.vault import Vault

DEFAULT_MODEL = "all-MiniLM-L6-v2"
PRODUCER_VERSION = "1"


log = logging.getLogger(__name__)


def _cosine(matrix: np.ndarray, vec: np.ndarray) -> np.ndarray:
    denom = (np.linalg.norm(matrix, axis=1) * np.linalg.norm(vec)) + 1e-12
    return (matrix @ vec) / denom


class EmbeddingStore:
    def __init__(self, vault: Vault, index: Index, *,
                 model_name: str = DEFAULT_MODEL,
                 encoder: Encoder | None = None):
        self.vault = vault
        self.index = index
        # A caller that brings its own encoder keeps its own `model_name`;
        # a caller that does not gets the selected backend and the model
        # name that backend actually loaded, so the vector cache directory
        # can never claim weights that were not used. Every caller in the
        # tree either injects an encoder (all of the tests, with their
        # bag-of-words doubles) or takes DEFAULT_MODEL, which is the
        # backend's own `MODEL` — asserted in
        # `scripts/test_inference_backends.py` so the two cannot drift.
        self.encoder: Encoder = (encoder if encoder is not None
                                 else select.use(roles.EMBEDDING))
        if encoder is None and not roles.is_absent(self.encoder):
            model_name = getattr(self.encoder, "model", model_name)
        self.model_name = model_name
        self._area = f"embeddings/{model_name}"
        self.ids: list[str] = []
        self.paths_: list[str] = []
        self.hashes: list[str] = []
        self.vectors: np.ndarray | None = None
        self._loaded = False
        self._lock = threading.Lock()
        #: the last reembed() attempt — set on every call, logged to
        #: logs/memory/reindex.jsonl only when it failed or was skipped
        self.last_reembed: dict = {}

    @property
    def status(self) -> str:
        """What memory-meta reports: `loading`, `model_downloading`,
        `ready` or `unavailable`.

        Read here rather than off the encoder, because one of the four
        answers is now "there is no encoder at all" — a role the seam
        reported `Absent` (`VORI_BACKENDS=embedding=none`, no candidate for
        this target). Reaching through an `Absent` for `.status` raises by
        design, so the narrowing has to happen somewhere; it happens once,
        here, and every reader gets a string (FR-8). An injected double
        with no `status` reads `ready`, exactly as memory-meta's old
        `getattr(..., "ready")` treated it.
        """
        if roles.is_absent(self.encoder):
            return "unavailable"
        return getattr(self.encoder, "status", "ready")

    # ── persistence ──────────────────────────────────────────────────

    def _npz(self) -> Path:
        return cache.path(self._area) / "vectors.npz"

    def _save(self, head: str) -> None:
        dim = 0 if self.vectors is None or not len(self.vectors) else self.vectors.shape[1]
        np.savez(self._npz(),
                 ids=np.array(self.ids), paths=np.array(self.paths_),
                 content_hashes=np.array(self.hashes),
                 vectors=self.vectors if self.vectors is not None else np.zeros((0, 0)))
        cache.write_manifest(self._area, built_from_head=head,
                             producer_version=PRODUCER_VERSION,
                             model=self.model_name, dim=dim,
                             count=len(self.ids))

    def _load_file(self) -> bool:
        m = cache.manifest(self._area)
        if m is None or m.get("model") != self.model_name:
            # never mix vectors from two models (§6.2)
            return False
        try:
            with np.load(self._npz(), allow_pickle=False) as z:
                self.ids = [str(x) for x in z["ids"]]
                self.paths_ = [str(x) for x in z["paths"]]
                self.hashes = [str(x) for x in z["content_hashes"]]
                self.vectors = np.array(z["vectors"])
            return True
        except (OSError, KeyError, ValueError):
            return False

    # ── build + maintenance (§6.3) ───────────────────────────────────

    def _note_rows(self) -> dict[str, dict]:
        return {rel: e for rel, e in self.index.list(kind="memory")
                if rel.endswith(".md") and e.get("id")}

    def _embed_rows(self, rels: list[str]) -> None:
        rows = self._note_rows()
        todo = [(rel, rows[rel]) for rel in rels if rel in rows]
        if not todo:
            return
        from ..storage.schema import parse_frontmatter
        texts = []
        readable = []
        for rel, entry in todo:
            # One unreadable note must never abort the pass: a row whose file
            # moved or vanished is skipped (and healed by ensure_current).
            try:
                content = self.vault.read(rel)
                meta, body = parse_frontmatter(content)
            except (OSError, ValueError) as e:
                log.warning("embeddings: skipping unreadable note %s: %s", rel, e)
                continue
            texts.append(f"{meta.get('title', '')}\n{body}")
            readable.append((rel, entry))
        if not texts:
            return
        vecs = self.encoder.encode(texts)
        for (rel, entry), vec in zip(readable, vecs):
            self._drop_path(rel)
            self.ids.append(str(entry["id"]))
            self.paths_.append(rel)
            self.hashes.append(str(entry["content_hash"]))
            self.vectors = vec[None, :] if self.vectors is None or not len(self.vectors) \
                else np.vstack([self.vectors, vec[None, :]])

    def _drop_path(self, rel: str) -> None:
        if rel not in self.paths_:
            return
        i = self.paths_.index(rel)
        for lst in (self.ids, self.paths_, self.hashes):
            lst.pop(i)
        if self.vectors is not None and len(self.vectors):
            self.vectors = np.delete(self.vectors, i, axis=0)

    def ensure_current(self) -> None:
        """The startup path: load, then reconcile with the vault head by
        git diff (belt) and per-entry content hashes (braces)."""
        with self._lock:
            head = self.vault.head()
            loaded = self._load_file()
            m = cache.manifest(self._area)
            built_from = (m or {}).get("built_from_head", "")

            if not loaded or not built_from or \
                    not git.is_ancestor(self.vault.path, built_from):
                self.ids, self.paths_, self.hashes = [], [], []
                self.vectors = None
                self._embed_rows(sorted(self._note_rows()))
            elif built_from != head:
                for status, rel in git.diff_names(self.vault.path, built_from,
                                                  head, pathspec="memory/"):
                    if status == "D":
                        self._drop_path(rel)
                    else:
                        self._embed_rows([rel])
            # braces: anything whose current hash differs is stale even if
            # the diff missed it (a hook that failed)
            # self-heal: an index row whose file no longer exists (a note moved
            # by hand) is dropped from the index and the store, logged.
            missing = [rel for rel in self._note_rows()
                       if not (self.vault.path / rel).exists()]
            if missing:
                for rel in missing:
                    log.warning("embeddings: dropping index row for missing "
                                "note %s", rel)
                    self.index.entries.pop(rel, None)
                    self._drop_path(rel)
                try:
                    self.index.save()
                except OSError as e:
                    log.warning("embeddings: could not save healed index: %s", e)
            rows = self._note_rows()
            stored = dict(zip(self.paths_, self.hashes))
            stale = [rel for rel, e in rows.items()
                     if stored.get(rel) != e["content_hash"]]
            gone = [rel for rel in list(self.paths_) if rel not in rows]
            for rel in gone:
                self._drop_path(rel)
            if stale:
                self._embed_rows(sorted(stale))
            self._save(head)
            self._loaded = True

    def reembed(self, rels: list[str]) -> None:
        """Post-commit hook (outside the write lock): touched memory
        notes only. Never raises — a failed re-embed must not break a
        commit — but every attempt is recorded in `last_reembed`, and a
        failure or a skip is also logged, so the silence stops being
        unobservable (§8 step 5)."""
        touched = [r for r in rels if r.startswith("memory/") and r.endswith(".md")]
        if not touched:
            return
        with self._lock:
            if not self._loaded:
                self.last_reembed = {"at": utcnow(), "paths": touched,
                                     "ok": False, "error": "",
                                     "skipped": True}
                logs.append("memory/reindex.jsonl", self.last_reembed)
                return          # startup ensure_current() will catch up
            try:
                rows = self._note_rows()
                for rel in touched:
                    if rel in rows:
                        self._embed_rows([rel])
                    else:
                        self._drop_path(rel)
                self._save(self.vault.head())
            except Exception as e:
                self.last_reembed = {"at": utcnow(), "paths": touched,
                                     "ok": False, "error": str(e),
                                     "skipped": False}
                logs.append("memory/reindex.jsonl", self.last_reembed)
                return
            self.last_reembed = {"at": utcnow(), "paths": touched,
                                 "ok": True, "error": "", "skipped": False}

    def stale_count(self) -> int:
        """Active memory notes whose `content_hash` has no matching
        vector — cheap: a dict comparison, no model, no encode."""
        rows = self._note_rows()
        stored = dict(zip(self.paths_, self.hashes))
        return sum(1 for rel, e in rows.items()
                  if stored.get(rel) != e.get("content_hash"))

    def drop(self, rel: str) -> None:
        with self._lock:
            self._drop_path(rel)
            if self._loaded:
                self._save(self.vault.head())

    # ── retrieval (§5 layer 3, §7 step 2) ────────────────────────────

    def query(self, text: str, *, k: int = 8,
              candidate_paths: set[str] | None = None) -> list[tuple[str, float]]:
        """Top-k (path, cosine) among candidates. Raises if the encoder
        is unavailable — the caller falls back to layers 1–2."""
        with self._lock:
            if self.vectors is None or not len(self.vectors):
                return []
            vec = self.encoder.encode([text])[0]
            sims = _cosine(self.vectors, vec)
            order = np.argsort(-sims)
            out = []
            for i in order:
                rel = self.paths_[int(i)]
                if candidate_paths is not None and rel not in candidate_paths:
                    continue
                out.append((rel, float(sims[int(i)])))
                if len(out) >= k:
                    break
            return out
