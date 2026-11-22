"""Pure clustering helpers. Vectors are L2-normalized, so cosine similarity is a dot product."""

from __future__ import annotations

import numpy as np


def centroid(vectors: np.ndarray, indices: list[int]) -> np.ndarray:
    if not indices:
        return np.zeros(vectors.shape[1], dtype=np.float32)
    c = vectors[indices].mean(axis=0)
    norm = float(np.linalg.norm(c))
    return c / norm if norm else c


def representative_indices(vectors: np.ndarray, indices: list[int], center: np.ndarray, n: int) -> list[int]:
    if not indices:
        return []
    sims = vectors[indices] @ center
    order = np.argsort(-sims)
    return [indices[i] for i in order[:n]]


def _groups_from_labels(labels: np.ndarray, min_size: int) -> list[list[int]]:
    groups: dict[int, list[int]] = {}
    for idx, label in enumerate(labels):
        if int(label) >= 0:
            groups.setdefault(int(label), []).append(idx)
    return [g for g in groups.values() if len(g) >= min_size]


def greedy_cluster(vectors: np.ndarray, threshold: float, min_size: int) -> list[list[int]]:
    """Online cosine clustering. Used when HDBSCAN is unavailable or finds nothing."""
    centers: list[np.ndarray] = []
    groups: list[list[int]] = []
    for idx, vec in enumerate(vectors):
        if not centers:
            centers.append(vec.copy())
            groups.append([idx])
            continue
        sims = np.asarray([float(vec @ c) for c in centers])
        best = int(np.argmax(sims))
        if float(sims[best]) >= threshold:
            groups[best].append(idx)
            merged = vectors[groups[best]].mean(axis=0)
            norm = float(np.linalg.norm(merged))
            centers[best] = merged / norm if norm else merged
        else:
            centers.append(vec.copy())
            groups.append([idx])
    return [g for g in groups if len(g) >= min_size]


def cluster_vectors(vectors: np.ndarray, *, min_cluster_size: int, min_samples: int,
                    cosine_threshold: float) -> list[list[int]]:
    """HDBSCAN first, greedy cosine clustering as a fallback. Returns lists of row indices."""
    if len(vectors) < min_cluster_size:
        return []
    labels: np.ndarray | None = None
    try:
        from sklearn.cluster import HDBSCAN

        labels = HDBSCAN(min_cluster_size=min_cluster_size, min_samples=min_samples,
                         metric="euclidean").fit_predict(vectors)
    except Exception:  # noqa: BLE001 - older sklearn or numerical failure -> fallback
        labels = None
    if labels is not None:
        groups = _groups_from_labels(labels, min_cluster_size)
        if groups:
            return groups
    return greedy_cluster(vectors, cosine_threshold, min_cluster_size)
