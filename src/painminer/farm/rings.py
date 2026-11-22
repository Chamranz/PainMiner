"""Monthly niche-ring retro: recommend whether to move to the next ring."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine

from painminer.db.models import Experiment
from painminer.db.session import get_engine, session_scope
from painminer.farm.config import FarmConfig, load_farm_config


def retro(engine: Engine | None = None, farm: FarmConfig | None = None) -> dict[str, Any]:
    engine = engine or get_engine()
    farm = farm or load_farm_config()
    with session_scope(engine) as s:
        statuses = list(s.scalars(select(Experiment.status)
                                  .where(Experiment.status.in_(["kept", "killed"]))).all())
    completed = len(statuses)
    kept = statuses.count("kept")
    if completed < 5:
        recommendation, reason = "stay", f"мало завершённых тестов: {completed} < 5"
    elif kept == 0:
        recommendation, reason = "next_ring", f"{completed} тестов без единого keep — ядро не выстрелило"
    elif kept / completed < 0.15 and completed >= 7:
        recommendation, reason = "next_ring", f"доля keep {kept}/{completed} ниже 15%"
    else:
        recommendation, reason = "stay", f"доля keep {kept}/{completed}; продолжаем текущее кольцо"
    return {"ring": farm.ring, "next_ring": farm.ring + 1, "completed": completed, "kept": kept,
            "recommendation": recommendation, "reason": reason}
