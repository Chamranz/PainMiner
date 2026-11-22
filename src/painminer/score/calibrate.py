"""Recalibrate scoring weights from the experiment journal after enough completed tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.engine import Engine

from painminer.config import AppConfig
from painminer.db.models import CalibrationRun, Experiment, PainCard
from painminer.db.session import session_scope

log = structlog.get_logger(__name__)
FACTORS = ["recurrence", "money", "demand", "competition_inv", "buildability", "niche_fit", "economics"]


@dataclass
class CalibrationResult:
    n_tests: int
    applied: bool
    old_weights: dict[str, float] = field(default_factory=dict)
    new_weights: dict[str, float] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    notes: str = ""


def load_active_weights(engine: Engine, cfg: AppConfig) -> dict[str, float]:
    """Use the latest applied calibration, or the config weights when there are < 10 tests."""
    with session_scope(engine) as s:
        row = s.execute(select(CalibrationRun).order_by(CalibrationRun.created_at.desc()).limit(1)).scalar_one_or_none()
    if row is not None and row.n_tests >= 10 and row.new_weights:
        weights = {k: float(v) for k, v in row.new_weights.items() if k in FACTORS}
        total = sum(weights.values())
        if total > 0:
            return {k: v / total for k, v in weights.items()}
    return cfg.scoring.weights.normalized()


def recalibrate(engine: Engine, cfg: AppConfig, *, min_tests: int = 10, apply: bool = True) -> CalibrationResult:
    with session_scope(engine) as s:
        rows = s.execute(
            select(PainCard.payload, Experiment.status)
            .join(Experiment, Experiment.pain_card_id == PainCard.id)
            .where(Experiment.status.in_(["kept", "killed"]))
        ).all()
    samples: list[tuple[dict[str, float], int]] = []
    for payload, status in rows:
        scores = (payload or {}).get("scores") if isinstance(payload, dict) else None
        if isinstance(scores, dict) and all(k in scores for k in FACTORS):
            samples.append(({k: float(scores[k]) for k in FACTORS}, 1 if status == "kept" else 0))
    old = cfg.scoring.weights.normalized()
    if len(samples) < min_tests:
        return CalibrationResult(len(samples), False, old, old,
                                 notes=f"нужно {min_tests} завершённых тестов, есть {len(samples)}")
    labels = {label for _, label in samples}
    if len(labels) < 2:
        return CalibrationResult(len(samples), False, old, old,
                                 notes="все тесты с одним исходом, калибровка невозможна")
    try:
        import numpy as np
        from sklearn.linear_model import LogisticRegression

        x = np.asarray([[scores[k] for k in FACTORS] for scores, _ in samples], dtype=float)
        y = np.asarray([label for _, label in samples], dtype=int)
        model = LogisticRegression(class_weight="balanced", C=0.5, max_iter=1000)
        model.fit(x, y)
        coefs = np.clip(model.coef_[0], 0, None)
        if float(coefs.sum()) <= 0:
            return CalibrationResult(len(samples), False, old, old, notes="модель дала нулевые веса")
        new = {k: float(v / coefs.sum()) for k, v in zip(FACTORS, coefs, strict=False)}
        metrics = {"accuracy": round(float(model.score(x, y)), 3), "n": len(samples),
                   "kept": int(y.sum()), "killed": int(len(y) - y.sum())}
    except Exception as e:  # noqa: BLE001 - calibration must never break the report
        log.warning("calibration.failed", error=type(e).__name__)
        return CalibrationResult(len(samples), False, old, old, notes=f"ошибка калибровки: {type(e).__name__}")
    if apply:
        with session_scope(engine) as s:
            s.add(CalibrationRun(n_tests=len(samples), old_weights=old, new_weights=new, metrics=metrics))
    return CalibrationResult(len(samples), True, old, new, metrics,
                             notes="веса обновлены; применяются со следующего скоринга")
