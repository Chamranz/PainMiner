import numpy as np

from painminer.cluster.core import centroid, cluster_vectors, greedy_cluster, representative_indices
from painminer.cluster.dedupe import HistoryItem, find_duplicate
from painminer.cluster.embed import FastEmbedder, HashingEmbedder, normalize
from painminer.cluster.name import fallback_cluster_out
from painminer.config import ClusterConfig


def test_hashing_embedder_is_stable_and_normalized():
    emb = HashingEmbedder(dim=64)
    a = emb.embed(["штраф wildberries за габариты", "штраф wildberries за габариты"])
    assert a.shape == (2, 64)
    assert np.allclose(np.linalg.norm(a, axis=1), 1.0)
    assert np.allclose(a[0], a[1])


def test_normalize_handles_zero_vectors():
    out = normalize(np.zeros((1, 4), dtype=np.float32))
    assert np.allclose(out, 0.0)


def test_fast_embedder_passes_batch_size_from_config():
    seen = {}

    class FakeModel:
        def embed(self, texts, batch_size=None, **_):
            seen["batch_size"] = batch_size
            return [np.ones(4, dtype=np.float32) for _ in texts]

    emb = FastEmbedder(ClusterConfig(embedding_model="fake", embedding_dim=4, batch_size=7))
    emb._model = FakeModel()
    out = emb.embed(["боль", "штраф"])
    assert seen["batch_size"] == 7
    assert out.shape == (2, 4)


def test_cluster_vectors_finds_two_groups():
    a = np.tile(np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32), (5, 1))
    b = np.tile(np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32), (5, 1))
    groups = cluster_vectors(np.vstack([a, b]), min_cluster_size=3, min_samples=2, cosine_threshold=0.9)
    assert len(groups) == 2
    assert all(len(g) >= 3 for g in groups)


def test_greedy_cluster_threshold():
    vectors = np.array([[1, 0], [0.99, 0.01], [0, 1], [0.01, 0.99]], dtype=np.float32)
    vectors = normalize(vectors)
    groups = greedy_cluster(vectors, threshold=0.95, min_size=2)
    assert len(groups) == 2


def test_centroid_and_representatives():
    vectors = normalize(np.array([[1, 0], [0.9, 0.1], [0, 1]], dtype=np.float32))
    c = centroid(vectors, [0, 1])
    reps = representative_indices(vectors, [0, 1], c, 1)
    assert reps == [0]
    assert np.isclose(np.linalg.norm(c), 1.0)


def test_dedupe_keeps_killed_idea_dead_until_new_signals():
    center = np.array([1.0, 0.0], dtype=np.float32)
    history = [HistoryItem(1, center, 5, "killed")]
    dead = find_duplicate(center, history, threshold=0.9, size=6, new_signal_min_size=10)
    assert dead.is_duplicate and dead.duplicate_of == 1
    alive = find_duplicate(center, history, threshold=0.9, size=15, new_signal_min_size=10)
    assert not alive.is_duplicate and alive.duplicate_of == 1


def test_dedupe_marks_running_test_as_duplicate():
    center = np.array([1.0, 0.0], dtype=np.float32)
    history = [HistoryItem(2, center, 8, "running")]
    res = find_duplicate(center, history, threshold=0.9, size=9, new_signal_min_size=10)
    assert res.is_duplicate and "уже в тесте" in res.reason


def test_dedupe_does_not_merge_different_kinds():
    center = np.array([1.0, 0.0], dtype=np.float32)
    history = [HistoryItem(3, center, 5, "proposed", "freelance_demand")]
    res = find_duplicate(center, history, threshold=0.9, size=6, new_signal_min_size=10, kind="pain")
    assert not res.is_duplicate


def test_fallback_cluster_out_uses_quote_and_stats():
    out = fallback_cluster_out({
        "hint_title": "Штрафы WB",
        "quotes": [{"text": "WB выставил штраф за габариты"}],
        "stats": {"median_price_rub": 1500},
    })
    assert out.title == "Штрафы WB"
    assert out.price_hypothesis_rub == 1500
    assert out.confidence == "low"
