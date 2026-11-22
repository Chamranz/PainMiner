"""Owner decisions on pain cards and experiments."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine

from painminer.db.models import Decision, Experiment, PainCard
from painminer.db.session import session_scope

CARD_STATUS = {"do": "approved", "no": "rejected", "later": "deferred"}
EXPERIMENT_STATUS = {"keep": "kept", "kill": "killed", "extend": "running"}


def record_decision(engine: Engine, pain_id: str, decision: str, reason: str | None = None) -> dict:
    if decision not in CARD_STATUS:
        return {"ok": False, "error": f"unknown decision {decision}"}
    with session_scope(engine) as s:
        card = s.get(PainCard, pain_id)
        if card is None:
            return {"ok": False, "error": "card not found"}
        s.add(Decision(pain_card_id=pain_id, decision=decision, reason=reason))
        card.status = CARD_STATUS[decision]
        title = card.title
    return {"ok": True, "pain_id": pain_id, "decision": decision, "title": title}


def add_reason(engine: Engine, pain_id: str, reason: str) -> bool:
    with session_scope(engine) as s:
        row = s.execute(select(Decision).where(Decision.pain_card_id == pain_id)
                        .order_by(Decision.decided_at.desc()).limit(1)).scalar_one_or_none()
        if row is None:
            return False
        row.reason = reason[:2000]
        return True


def record_experiment_decision(engine: Engine, experiment_id: int, action: str, reason: str | None = None) -> dict:
    if action not in EXPERIMENT_STATUS:
        return {"ok": False, "error": f"unknown action {action}"}
    with session_scope(engine) as s:
        exp = s.get(Experiment, experiment_id)
        if exp is None:
            return {"ok": False, "error": "experiment not found"}
        exp.status = EXPERIMENT_STATUS[action]
        exp.recommendation = action
        exp.recommendation_reason = reason or exp.recommendation_reason
        if action == "extend":
            exp.window_days += 7
        else:
            exp.ended_at = datetime.now(UTC)
        slug = exp.slug
    return {"ok": True, "experiment_id": experiment_id, "slug": slug, "action": action}
