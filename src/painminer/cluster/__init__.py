"""Local embeddings, clustering, dedupe and cluster naming (M3)."""

from painminer.cluster.core import centroid, cluster_vectors, representative_indices
from painminer.cluster.dedupe import DedupeResult, HistoryItem, find_duplicate
from painminer.cluster.embed import Embedder, FastEmbedder, HashingEmbedder, get_embedder, normalize

__all__ = [
    "DedupeResult",
    "Embedder",
    "FastEmbedder",
    "HashingEmbedder",
    "HistoryItem",
    "centroid",
    "cluster_vectors",
    "find_duplicate",
    "get_embedder",
    "normalize",
    "representative_indices",
]
