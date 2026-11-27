"""Monthly niche-ring retro: recommend whether to move to the next ring.

It also reports whether the top of the report was worth the owner's attention:
precision of `do` decisions, rejection reasons, and how many cards had a
structured idea and real money evidence. This is the feedback loop for weights.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from painminer.db.models import Decision, Experiment, PainCard
from painminer.db.session import get_engine, session_scope
from painminer.farm.config import FarmConfig, load_farm_config
from painminer.report.quality import has_money_evidence
from painminer.spec.idea import spec_ok


def _factor_means(cards: list[PainCard], status: str) -> dict[str, float]:
    rows = [c for c in cards if c.status == status]
    if not rows:
        return {}
    keys: set[str] = set()
    for card in rows:
        keys.update(((card.payload or {}).get("scores") or {}).keys())
    return {
        key: round(sum(float(((c.payload or {}).get("scores") or {}).get(key) or 0) for c in rows) / len(rows), 2)
        for key in sorted(keys)
    }


def retro(engine: Engine | None = None, farm: FarmConfig | None = None) -> dict[str, Any]:
    engine = engine or get_engine()
    farm = farm or load_farm_config()
    with session_scope(engine) as s:
        statuses = list(s.scalars(select(Experiment.status)
                                  .where(Experiment.status.in_(["kept", "killed"]))).all())
        decisions = dict(s.execute(select(Decision.decision, func.count())
                                   .group_by(Decision.decision)).all())
        reasons = dict(s.execute(select(Decision.reason, func.count())
                                 .where(Decision.reason.is_not(None))
                                 .group_by(Decision.reason)).all())
        cards = list(s.scalars(select(PainCard)).all())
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
    do_count, no_count = int(decisions.get("do", 0)), int(decisions.get("no", 0))
    decided = do_count + no_count
    return {
        "ring": farm.ring, "next_ring": farm.ring + 1, "completed": completed, "kept": kept,
        "recommendation": recommendation, "reason": reason,
        "quality": {
            "decisions": {str(k): int(v) for k, v in decisions.items()},
            "top_precision": round(do_count / decided, 3) if decided else None,
            "rejection_reasons": {str(k): int(v) for k, v in reasons.items()},
            "cards": len(cards),
            "spec_ok": sum(1 for c in cards if spec_ok(c.payload or {})),
            "real_money": sum(1 for c in cards if has_money_evidence(c.payload or {})),
            "factor_means_do": _factor_means(cards, "approved"),
            "factor_means_no": _factor_means(cards, "rejected"),
        },
    }
