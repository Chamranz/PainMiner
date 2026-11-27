"""Score pain cards with enrichment and evidence checks."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import or_, select
from sqlalchemy.engine import Engine

from painminer.config import AppConfig
from painminer.db.models import Decision, Experiment, PainCard, PainCluster, Run
from painminer.db.session import get_engine, session_scope
from painminer.enrich.competitors import enrich_competitors
from painminer.enrich.money import collect_money_signals
from painminer.enrich.query import lint_queries
from painminer.enrich.wordstat import enrich_wordstat
from painminer.metrics import CARDS_REAL_MONEY, CARDS_SCORED, IDEA_SPEC_OK
from painminer.pipeline.collect import config_hash, git_sha
from painminer.score.calibrate import load_active_weights
from painminer.score.evidence import verify_evidence
from painminer.score.scoring import score_card

log = structlog.get_logger(__name__)


def _cosine(left: list[float] | None, right: list[float] | None) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=False))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    return dot / (norm_left * norm_right) if norm_left and norm_right else 0.0


def _similar_rejected(engine: Engine, cluster: PainCluster, *, exclude_id: str,
                      threshold: float = 0.85) -> dict[str, Any] | None:
    """Warn when a new idea is a near-copy of something the owner already rejected."""
    if not cluster.centroid:
        return None
    with session_scope(engine) as s:
        rows = s.execute(
            select(PainCard.id, PainCard.title, PainCluster.centroid)
            .join(PainCluster, PainCluster.id == PainCard.cluster_id)
            .outerjoin(Experiment, Experiment.pain_card_id == PainCard.id)
            .where(or_(PainCard.status.in_(["rejected", "stopped"]), Experiment.status == "killed"))
            .where(PainCluster.centroid.is_not(None))
            .limit(200)
        ).all()
        best: tuple[float, str, str] | None = None
        seen: set[str] = set()
        for pain_id, title, centroid in rows:
            if pain_id == exclude_id or pain_id in seen:
                continue
            seen.add(pain_id)
            score = _cosine(cluster.centroid, list(centroid or []))
            if score >= threshold and (best is None or score > best[0]):
                best = (score, pain_id, title)
        if best is None:
            return None
        reason = s.execute(select(Decision.reason).where(Decision.pain_card_id == best[1])
                           .order_by(Decision.decided_at.desc()).limit(1)).scalar_one_or_none()
    return {"pain_id": best[1], "title": best[2], "similarity": round(best[0], 3),
            "reason": reason or ""}


def _start_run(engine: Engine, cfg: AppConfig) -> int:
    with session_scope(engine) as s:
        run = Run(kind="score", config_hash=config_hash(cfg), git_sha=git_sha())
        s.add(run)
        s.flush()
        return run.id


def run_scoring(cfg: AppConfig, *, engine: Engine | None = None, limit: int = 200,
                rescore_stopped: bool = False) -> dict[str, Any]:
    """Score pending cards. `stopped` cards are re-checked only on explicit request.

    Re-scoring a stopped card every day made a false-positive stopper permanent
    and inflated the reported average with cards that never reach the report.
    """
    engine = engine or get_engine()
    run_id = _start_run(engine, cfg)
    weights = load_active_weights(engine, cfg)
    stats: dict[str, Any] = {"cards": 0, "scored": 0, "stopped": 0, "needs_review": 0, "total_avg": 0.0}
    totals: list[float] = []
    statuses = ["proposed", "scored", "needs_review"]
    if rescore_stopped:
        statuses.append("stopped")
    try:
        with session_scope(engine) as s:
            rows = s.execute(
                select(PainCard, PainCluster)
                .join(PainCluster, PainCluster.id == PainCard.cluster_id)
                .where(PainCard.status.in_(statuses))
                .order_by(PainCard.created_at.desc())
                .limit(limit)
            ).all()
        for card, cluster in rows:
            payload = dict(card.payload or {})
            payload.setdefault("quota", cluster.quota)
            payload.setdefault("segment", card.segment)
            evidence_ids = list(cluster.evidence_ids or [])
            quotes = [(int(e["document_id"]), str(e.get("quote") or ""))
                      for e in payload.get("evidence", []) if isinstance(e, dict) and e.get("document_id")]
            check = verify_evidence(engine, evidence_ids, quotes)
            money = collect_money_signals(engine, evidence_ids)
            # Long question-like queries return 0 in Wordstat: shorten them first.
            queries, _ = lint_queries(list(payload.get("search_queries") or []))
            wordstat = enrich_wordstat(engine, cfg, queries)
            competitors = enrich_competitors(engine, cfg, queries)
            result = score_card(payload=payload, cluster_meta=dict(cluster.meta or {}), money=money,
                                wordstat=wordstat, competitors=competitors, evidence_ids=evidence_ids,
                                cfg=cfg.scoring, weights=weights, evidence_check=check,
                                now=datetime.now(UTC))
            payload.update({
                "scores": result.scores,
                "factor_notes": result.notes,
                "economics": result.economics,
                "similar_rejected": _similar_rejected(engine, cluster, exclude_id=card.id),
                "money_signals": {
                    "price_count": len(money.price_signals),
                    "median_price_rub": money.median_price_rub,
                    "paid_competitors": sum(1 for c in competitors if c.price_rub),
                    "losses": len(money.losses_rub),
                    "b2b_docs": money.b2b_docs,
                },
                "stoppers": [s.__dict__ for s in result.stoppers],
                "evidence_check": {"ok": result.evidence_ok, "errors": result.evidence_errors,
                                   "ids": len(evidence_ids), "quotes": len(quotes)},
                "price_hypothesis_rub": result.price_hypothesis_rub,
                "confidence": result.confidence,
            })
            spec = payload.get("spec") or {}
            IDEA_SPEC_OK.labels("ok" if spec.get("ok") else "unstructured").inc()
            if money.price_signals or any(c.price_rub for c in competitors):
                CARDS_REAL_MONEY.labels(cluster.quota).inc()
            status = "needs_review" if not result.evidence_ok else ("stopped" if result.stopped else "scored")
            with session_scope(engine) as s:
                c = s.get(PainCard, card.id)
                if c is None:
                    continue
                c.payload = payload
                c.total = result.total
                c.confidence = result.confidence
                c.price_hypothesis_rub = result.price_hypothesis_rub
                c.status = status
                cl = s.get(PainCluster, cluster.id)
                if cl is not None:
                    cl.score_total = result.total
                    cl.scores = result.scores
                    cl.status = status
            stats["cards"] += 1
            stats[status] += 1
            if status == "scored":
                totals.append(result.total)
            CARDS_SCORED.labels(cluster.quota).inc()
        stats["total_avg"] = round(sum(totals) / len(totals), 2) if totals else 0.0
        return stats
    finally:
        with session_scope(engine) as s:
            run = s.get(Run, run_id)
            if run is not None:
                run.status = "ok"
                run.stats = stats
                run.finished_at = datetime.now(UTC)
        log.info("score.done", run_id=run_id, stats=stats)
