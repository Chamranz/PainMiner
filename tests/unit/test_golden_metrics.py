"""Golden metrics: corpus reweighting of the prefilter noise cut."""

from __future__ import annotations

from painminer.quality.golden import BinaryMetrics, reweighted_noise_cut


def _metrics(tp: int, fp: int, fn: int, tn: int) -> BinaryMetrics:
    m = BinaryMetrics()
    for truth, pred in [(True, True)] * tp + [(False, True)] * fp + [(True, False)] * fn + [(False, False)] * tn:
        m.add(truth, pred)
    return m


def test_reweighted_noise_cut_uses_corpus_shares() -> None:
    # pass stratum: 100 docs, 45 non-pain reach the LLM, 5 non-pain are cut
    pass_m = _metrics(tp=50, fp=45, fn=0, tn=5)
    # reject stratum: 60 docs, 45 non-pain cut, 5 non-pain reach the LLM
    reject_m = _metrics(tp=10, fp=5, fn=0, tn=45)
    # corpus: 15% pass / 85% reject -> tn 0.6375 vs fp 0.0675
    assert reweighted_noise_cut(pass_m, reject_m, 0.15) == 0.904


def test_reweighted_equals_headline_when_strata_are_balanced() -> None:
    pass_m = _metrics(tp=0, fp=3, fn=0, tn=7)
    reject_m = _metrics(tp=0, fp=3, fn=0, tn=7)
    # Same precision inside both strata and equal corpus shares -> the same noise cut.
    assert reweighted_noise_cut(pass_m, reject_m, 0.5) == 0.7


def test_reweighted_noise_cut_edges() -> None:
    pass_m = _metrics(tp=0, fp=3, fn=0, tn=7)
    reject_m = _metrics(tp=0, fp=3, fn=0, tn=7)
    assert reweighted_noise_cut(None, reject_m, 0.2) is None
    assert reweighted_noise_cut(pass_m, None, 0.2) is None
    assert reweighted_noise_cut(pass_m, reject_m, None) is None
    assert reweighted_noise_cut(BinaryMetrics(), reject_m, 0.2) is None
    assert reweighted_noise_cut(pass_m, reject_m, 1.5) is None
    assert reweighted_noise_cut(pass_m, reject_m, 0.0) == 1.0
    assert reweighted_noise_cut(pass_m, reject_m, 1.0) == 0.0
