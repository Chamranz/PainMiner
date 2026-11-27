"""Dedupe a new cluster against cluster history and the experiment journal."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class HistoryItem:
    cluster_id: int
    centroid: np.ndarray
    size: int
    status: str  # candidate | proposed | approved | duplicate | killed | kept | running
    kind: str = ""  # pain | freelance_demand; empty means "unknown, compare anyway"


@dataclass
class DedupeResult:
    duplicate_of: int | None
    reason: str
    is_duplicate: bool


def find_duplicate(centroid: np.ndarray, history: list[HistoryItem], *, threshold: float,
                   size: int, new_signal_min_size: int, kind: str | None = None) -> DedupeResult:
    """Mark as duplicate unless the new cluster has materially more evidence.

    A killed idea stays dead until `size` grows by at least `new_signal_min_size`.
    Clusters of a different `kind` are never duplicates: a freelance order and a
    seller complaint can share vocabulary without being the same idea.
    """
    best: tuple[HistoryItem, float] | None = None
    for item in history:
        if item.centroid.shape != centroid.shape:
            continue
        if kind and item.kind and item.kind != kind:
            continue
        sim = float(centroid @ item.centroid)
        if best is None or sim > best[1]:
            best = (item, sim)
    if best is None or best[1] < threshold:
        return DedupeResult(None, "", False)
    item, sim = best
    new_signals = size >= item.size + new_signal_min_size
    if item.status == "killed" and not new_signals:
        return DedupeResult(item.cluster_id, f"убитая идея, сходство {sim:.2f}", True)
    if item.status in {"kept", "running"} and not new_signals:
        return DedupeResult(item.cluster_id, f"уже в тесте, сходство {sim:.2f}", True)
    if new_signals:
        return DedupeResult(item.cluster_id,
                            f"похоже на кластер {item.cluster_id}, но сигналов больше ({size} vs {item.size})",
                            False)
    return DedupeResult(item.cluster_id, f"похоже на кластер {item.cluster_id}, сходство {sim:.2f}", True)
