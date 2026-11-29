"""Combine factor scores with weights, enforce the evidence gate and stoppers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from painminer.config import ScoringConfig
from painminer.enrich.competitors import Competitor
from painminer.enrich.money import MoneySignals
from painminer.enrich.query import is_estimate_source
from painminer.enrich.wordstat import WordstatResult
from painminer.score.evidence import EvidenceCheck
from painminer.score.factors import compute_factors
from painminer.score.stoppers import Stopper, check_stoppers

DOCUMENT_FACTORS = {"recurrence", "money", "buildability", "niche_fit"}


@dataclass
class ScoreResult:
    scores: dict[str, float]
    total: float
    confidence: str
    price_hypothesis_rub: int | None
    economics: dict[str, Any]
    stoppers: list[Stopper]
    evidence_ids: list[int]
    notes: dict[str, str]
    evidence_ok: bool
    evidence_errors: list[str] = field(default_factory=list)

    @property
    def stopped(self) -> bool:
        return any(s.blocking for s in self.stoppers)


def score_card(*, payload: dict[str, Any], cluster_meta: dict[str, Any], money: MoneySignals,
               wordstat: list[WordstatResult], competitors: list[Competitor], evidence_ids: list[int],
               cfg: ScoringConfig, weights: dict[str, float] | None = None,
               evidence_check: EvidenceCheck | None = None, now: datetime | None = None) -> ScoreResult:
    factors, economics = compute_factors(
        cluster_meta=cluster_meta, money=money, wordstat=wordstat, competitors=competitors,
        payload=payload, evidence_ids=evidence_ids, cfg=cfg, now=now or datetime.now(UTC),
    )
    evidence_ok = evidence_check.ok if evidence_check is not None else bool(evidence_ids)
    errors = evidence_check.errors if evidence_check is not None else ([] if evidence_ids else ["нет evidence_id"])

    # Evidence gate: no proof -> no score. This is deliberately strict.
    if not evidence_ok:
        for factor in factors.values():
            factor.score = 0.0
            factor.notes = (factor.notes + " | " if factor.notes else "") + "доказательства не прошли проверку"
    else:
        for name in DOCUMENT_FACTORS:
            if name in factors and not factors[name].evidence_ids:
                factors[name].score = 0.0
                factors[name].notes = (factors[name].notes + " | " if factors[name].notes else "") + "нет доказательств"

    active_weights = (weights or cfg.weights.normalized()).copy()
    for key in factors:
        active_weights.setdefault(key, 0.0)
    total_weight = sum(active_weights.get(k, 0.0) for k in factors) or 1.0
    scores = {k: round(v.score, 2) for k, v in factors.items()}
    total = round(sum(active_weights.get(k, 0.0) * scores[k] for k in scores) / total_weight, 2)

    # Rule stoppers look at the product description, not at context fields. An MVP
    # hypothesis may legitimately mention a loan, insurance or a court while the
    # product itself is a calculator for sellers; only title/action/summary/job
    # decide whether the *product* is regulated.
    texts = [str(payload.get(k) or "") for k in
             ("title", "one_action", "summary", "job")]
    stoppers = check_stoppers(texts, payload.get("stoppers") or [])
    price = payload.get("price_hypothesis_rub") or money.median_price_rub or cfg.default_price_rub
    # An LLM may mistake a loss (e.g. 200 000 ₽) for a one-time product price.
    if not (cfg.min_price_hypothesis_rub <= int(price) <= cfg.max_price_hypothesis_rub):
        price = money.median_price_rub or cfg.default_price_rub
    if not (cfg.min_price_hypothesis_rub <= int(price) <= cfg.max_price_hypothesis_rub):
        price = cfg.default_price_rub

    measured_demand = any(r.monthly_volume and not is_estimate_source(r.source) for r in wordstat)
    demand_known = any(r.monthly_volume for r in wordstat)
    authors = int(cluster_meta.get("unique_authors") or 0)
    sources = len(cluster_meta.get("sources") or [])
    if authors >= 10 and sources >= 2 and measured_demand:
        confidence = "high"
    elif authors >= 3 or money.evidence_ids or demand_known:
        confidence = "medium"
    else:
        confidence = "low"

    return ScoreResult(
        scores=scores, total=total, confidence=confidence, price_hypothesis_rub=price,
        economics=economics, stoppers=stoppers, evidence_ids=evidence_ids,
        notes={k: v.notes for k, v in factors.items()}, evidence_ok=evidence_ok,
        evidence_errors=errors,
    )
