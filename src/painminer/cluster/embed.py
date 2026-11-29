"""Local embeddings on CPU.

Primary model: fastembed (bge-m3 / multilingual-e5 family). When the model cannot be
loaded (no download, unsupported model), a deterministic hashing embedder is used so the
pipeline still works offline. The fallback is explicitly marked in cluster metadata.
"""

from __future__ import annotations

import hashlib
import re
from typing import Protocol

import numpy as np
import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from painminer.config import ClusterConfig
from painminer.db.models import Embedding
from painminer.db.session import session_scope

log = structlog.get_logger(__name__)
WORD_RE = re.compile(r"[\wё]+", re.I)


class EmbeddingUnavailable(RuntimeError):
    """The configured model could not be loaded."""


class Embedder(Protocol):
    model_name: str
    dim: int

    def embed(self, texts: list[str]) -> np.ndarray: ...


def normalize(vectors: np.ndarray) -> np.ndarray:
    if vectors.size == 0:
        return vectors
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vectors / norms


class FastEmbedder:
    """fastembed wrapper. Model download happens once into `cache_dir`."""

    def __init__(self, cfg: ClusterConfig):
        self.cfg = cfg
        self.model_name = cfg.embedding_model
        self.dim = cfg.embedding_dim
        self._model = None

    def _load(self) -> None:
        try:
            from fastembed import TextEmbedding
        except ImportError as e:  # pragma: no cover - depends on the environment
            raise EmbeddingUnavailable("fastembed is not installed") from e
        try:
            self._model = TextEmbedding(model_name=self.model_name, cache_dir=self.cfg.cache_dir)
        except Exception as e:  # noqa: BLE001 - model download/ONNX failures are environment-specific
            raise EmbeddingUnavailable(f"cannot load {self.model_name}: {type(e).__name__}: {e}") from e

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        if self._model is None:
            self._load()
        # E5-family models expect the "passage: " prefix for documents.
        prefixed = [f"passage: {t}" for t in texts]
        log.info("embed.start", texts=len(prefixed), batch_size=self.cfg.batch_size,
                 model=self.model_name)
        try:
            # fastembed defaults to batch_size=256, which on a 3-4 GB VM spikes memory
            # and can OOM-kill the worker. The batch is a config knob for that reason.
            vectors = np.asarray(
                list(self._model.embed(prefixed, batch_size=self.cfg.batch_size)),  # type: ignore[union-attr]
                dtype=np.float32,
            )
        except Exception as e:  # noqa: BLE001
            raise EmbeddingUnavailable(f"embedding failed: {type(e).__name__}: {e}") from e
        log.info("embed.done", texts=len(prefixed), vectors=len(vectors))
        if vectors.ndim != 2 or vectors.shape[1] != self.dim:
            raise EmbeddingUnavailable(
                f"model {self.model_name} returned dim {vectors.shape[1] if vectors.ndim == 2 else '?'}, "
                f"expected {self.dim}; update cluster.embedding_dim and the migration")
        return normalize(vectors)


class HashingEmbedder:
    """Deterministic character/word hashing fallback. Not semantic, but offline and stable."""

    model_name = "hashing-v1"

    def __init__(self, dim: int = 1024):
        self.dim = dim

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for word in WORD_RE.findall(text.lower()):
                h = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=8).digest(), "big")
                out[row, h % self.dim] += 1.0
        return normalize(out)


def get_embedder(cfg: ClusterConfig, *, allow_fallback: bool = True) -> tuple[Embedder, str]:
    """Return an embedder and a status string: `fastembed` or `fallback:<reason>`."""
    fast = FastEmbedder(cfg)
    try:
        fast.embed(["прогрев модели"])
        return fast, "fastembed"
    except Exception as e:  # noqa: BLE001 - fallback is intentional
        if not allow_fallback:
            raise
        log.warning("embedding.fallback", model=cfg.embedding_model, error=str(e)[:300])
        return HashingEmbedder(dim=cfg.embedding_dim), f"fallback:{type(e).__name__}"


def load_embeddings(engine: Engine, model: str) -> dict[int, np.ndarray]:
    with session_scope(engine) as s:
        rows = s.execute(select(Embedding.document_id, Embedding.vector).where(Embedding.model == model)).all()
    return {doc_id: np.asarray(vec, dtype=np.float32) for doc_id, vec in rows}


def store_embeddings(engine: Engine, model: str, dim: int, vectors: dict[int, np.ndarray]) -> int:
    if not vectors:
        return 0
    rows = [{"document_id": doc_id, "model": model, "dim": dim, "vector": vec.tolist()}
            for doc_id, vec in vectors.items()]
    with session_scope(engine) as s:
        stmt = insert(Embedding).values(rows)
        # One row per document. A new embedder must replace the old vector: otherwise
        # switching from the hashing fallback to fastembed silently keeps hashes forever.
        stmt = stmt.on_conflict_do_update(
            index_elements=["document_id"],
            set_={"model": stmt.excluded.model, "dim": stmt.excluded.dim,
                  "vector": stmt.excluded.vector},
        )
        s.execute(stmt)
    return len(rows)
