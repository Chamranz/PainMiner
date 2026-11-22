"""Score pain cards with enrichment and evidence checks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.engine import Engine

from painminer.config import AppConfig
from painminer.db.models import PainCard, PainCluster, Run
from painminer.db.session import get_engine, session_scope
from painminer.enrich.competitors import enrich_competitors
from painminer.enrich.money import collect_money_signals
from painminer.enrich.wordstat import enrich_wordstat
from painminer.metrics import CARDS_SCORED
from painminer.pipeline.collect import config_hash, git_sha
from painminer.score.calibrate import load_active_weights
from painminer.score.evidence import verify_evidence
from painminer.score.scoring import score_card

log = structlog.get_logger(__name__)


def _start_run(engine: Engine, cfg: AppConfig) -> int:
    with session_scope(engine) as s:
        run = Run(kind="score", config_hash=config_hash(cfg), git_sha=git_sha())
        s.add(run)
        s.flush()
        return run.id


def run_scoring(cfg: AppConfig, *, engine: Engine | None = None, limit: int = 200) -> dict[str, Any]:
    engine = engine or get_engine()
    run_id = _start_run(engine, cfg)
    weights = load_active_weights(engine, cfg)
    stats: dict[str, Any] = {"cards": 0, "scored": 0, "stopped": 0, "needs_review": 0, "total_avg": 0.0}
    totals: list[float] = []
    try:
        with session_scope(engine) as s:
            rows = s.execute(
                select(PainCard, PainCluster)
                .join(PainCluster, PainCluster.id == PainCard.cluster_id)
                .where(PainCard.status.in_(["proposed", "scored", "stopped", "needs_review"]))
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
            queries = list(payload.get("search_queries") or [])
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
                "stoppers": [s.__dict__ for s in result.stoppers],
                "evidence_check": {"ok": result.evidence_ok, "errors": result.evidence_errors,
                                   "ids": len(evidence_ids), "quotes": len(quotes)},
                "price_hypothesis_rub": result.price_hypothesis_rub,
                "confidence": result.confidence,
            })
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
            stats[status if status != "scored" else "scored"] += 1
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
