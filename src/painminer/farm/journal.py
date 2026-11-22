"""Daily experiment journal: pull metrics, compare with thresholds, recommend keep/kill."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.engine import Engine

from painminer.config import AppConfig
from painminer.db.models import Experiment, ExperimentMetric
from painminer.db.session import get_engine, session_scope
from painminer.farm.config import FarmConfig, Thresholds, load_farm_config
from painminer.farm.prometheus import PrometheusClient, collect_service_metrics
from painminer.metrics import FARM_JOURNAL_RUNS
from painminer.score.calibrate import recalibrate

log = structlog.get_logger(__name__)


def evaluate(metrics: dict[str, Any], thresholds: Thresholds) -> tuple[str, str]:
    if metrics.get("error"):
        return "insufficient_data", str(metrics["error"])
    visits = float(metrics.get("visits") or 0)
    paid = float(metrics.get("paid") or 0)
    revenue = float(metrics.get("revenue_rub") or 0)
    pay_clicks = float(metrics.get("pay_clicks") or 0)
    conversion = metrics.get("conversion_visit_to_paid")
    cac = metrics.get("cac_rub")
    if visits < thresholds.min_visits:
        return "insufficient_data", f"мало трафика: {visits:.0f} < {thresholds.min_visits}"
    if paid >= thresholds.min_paid and revenue >= thresholds.min_revenue_rub:
        return "keep", f"есть оплаты: {paid:.0f}, выручка {revenue:.0f} ₽"
    if paid == 0 and pay_clicks == 0:
        return "kill", f"нет кликов по оплате при {visits:.0f} визитах"
    if conversion is not None and conversion < thresholds.min_conversion_visit_to_paid:
        return "kill", f"конверсия в оплату {conversion:.2%} ниже {thresholds.min_conversion_visit_to_paid:.2%}"
    if cac is not None and cac > thresholds.max_cac_rub:
        return "kill", f"CAC {cac:.0f} ₽ выше потолка {thresholds.max_cac_rub:.0f} ₽"
    return "watch", f"оплаты {paid:.0f}, выручка {revenue:.0f} ₽ — нужно больше данных"


def run_journal(cfg: AppConfig, *, engine: Engine | None = None,
                farm: FarmConfig | None = None) -> dict[str, Any]:
    engine = engine or get_engine()
    farm = farm or load_farm_config()
    client = PrometheusClient(farm.prometheus_url, timeout=farm.prometheus_timeout_s)
    stats: dict[str, Any] = {"experiments": 0, "keep": 0, "kill": 0, "watch": 0, "insufficient_data": 0,
                             "calibration": None}
    try:
        with session_scope(engine) as s:
            experiments = s.scalars(select(Experiment)
                                    .where(Experiment.status.in_(["planned", "running"]))
                                    .order_by(Experiment.created_at)).all()
        for exp in experiments:
            svc = farm.service(exp.slug)
            metrics = collect_service_metrics(client, svc.prometheus_job or exp.slug,
                                              exp.window_days or svc.window_days)
            recommendation, reason = evaluate(metrics, svc.thresholds)
            with session_scope(engine) as s:
                row = s.get(Experiment, exp.id)
                if row is None:
                    continue
                row.metrics = metrics
                row.recommendation = recommendation
                row.recommendation_reason = reason
                row.last_checked_at = datetime.now(UTC)
                if row.status == "planned" and row.service_url:
                    row.status = "running"
                    row.started_at = row.started_at or datetime.now(UTC)
                s.add(ExperimentMetric(experiment_id=row.id, metrics=metrics, recommendation=recommendation,
                                       reason=reason))
            stats["experiments"] += 1
            stats[recommendation] += 1
            FARM_JOURNAL_RUNS.labels(recommendation).inc()
        # After 10+ completed tests the weights are recalibrated automatically.
        calibration = recalibrate(engine, cfg)
        stats["calibration"] = calibration.__dict__
        return stats
    finally:
        client.close()
        log.info("farm.journal.done", stats=stats)


def journal_summary(stats: dict[str, Any]) -> str:
    lines = [
        f"Журнал экспериментов: {stats.get('experiments', 0)} тестов",
        f"keep={stats.get('keep', 0)} kill={stats.get('kill', 0)} watch={stats.get('watch', 0)} "
        f"insufficient_data={stats.get('insufficient_data', 0)}",
    ]
    cal = stats.get("calibration") or {}
    if cal.get("applied"):
        lines.append(f"Веса перекалиброваны: {cal.get('notes')}")
    elif cal.get("notes"):
        lines.append(f"Калибровка: {cal.get('notes')}")
    return "\n".join(lines)
