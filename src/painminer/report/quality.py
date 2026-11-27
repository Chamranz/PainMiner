"""Quality gate for the weekly top.

A high score is not enough to call a pain a business idea. The gate checks the
things that make an idea actionable: proof that someone pays, a structured MVP,
independent sources, and a cluster that is not noise. Cards that fail go to
"Почти прошли" with the exact missing requirement and a hint on how to obtain it.
"""

from __future__ import annotations

from typing import Any

from painminer.score.factors import source_types
from painminer.spec.idea import spec_ok

HINTS = {
    "низкий скор": "дождитесь новых сигналов или усилите доказательства",
    "мало независимых источников": "нужны 3+ независимых автора, сейчас их меньше",
    "идея не структурирована": "перезапустите painminer cluster: промпт synthesize/v3 "
                              "заполнит вход, выход и канал",
    "нет доказательства готовности платить": "заполните imports/competitors/competitors.csv "
                                            "ценами или imports/wordstat/queries.csv",
    "один источник": "добавьте каналы с комментариями или теги Хабр Q&A",
    "слабый кластер": "проверьте golden set и cluster.min_cluster_size: кластер слишком разнородный",
}


def _payload(card: Any) -> dict[str, Any]:
    return getattr(card, "payload", None) or {}


def has_money_evidence(payload: dict[str, Any]) -> bool:
    money = payload.get("money_signals") or {}
    return bool(money.get("price_count") or money.get("paid_competitors"))


def has_measured_demand(payload: dict[str, Any]) -> bool:
    scores = payload.get("scores") or {}
    notes = payload.get("factor_notes") or {}
    return float(scores.get("demand") or 0) > 0 and "оценка LLM" not in str(notes.get("demand") or "")


def missing_requirements(card: Any, *, min_total: float) -> list[str]:
    """Everything that still prevents this card from being a ranked business idea."""
    payload = _payload(card)
    missing: list[str] = []
    if float(getattr(card, "total", 0) or 0) < min_total:
        missing.append("низкий скор")
    if str(getattr(card, "confidence", "low") or "low") == "low":
        missing.append("мало независимых источников")
    if not spec_ok(payload):
        missing.append("идея не структурирована")
    if not has_money_evidence(payload):
        missing.append("нет доказательства готовности платить")
    stats = payload.get("stats") or {}
    sources = list(stats.get("sources") or [])
    authors = int(stats.get("unique_authors") or 0)
    if len(source_types(sources)) < 2 and authors < 5:
        missing.append("один источник")
    if stats.get("weak"):
        missing.append("слабый кластер")
    return missing


def missing_hint(requirement: str) -> str:
    for key, hint in HINTS.items():
        if requirement.startswith(key):
            return hint
    return "усильте доказательства"


def money_line(payload: dict[str, Any]) -> str:
    """One-line money evidence for a Telegram decision message."""
    money = payload.get("money_signals") or {}
    parts: list[str] = []
    if money.get("price_count"):
        parts.append(f"ценовых сигналов {money['price_count']}")
    if money.get("median_price_rub"):
        parts.append(f"медиана {money['median_price_rub']} ₽")
    if money.get("paid_competitors"):
        parts.append(f"платных конкурентов {money['paid_competitors']}")
    return ", ".join(parts) or "нет данных"


def format_missing(card: Any, *, min_total: float, limit: int = 2) -> str:
    missing = missing_requirements(card, min_total=min_total)
    if not missing:
        return ""
    return "; ".join(f"{m} — {missing_hint(m)}" for m in missing[:limit])


def quality_summary(cards: list[Any]) -> dict[str, int]:
    """Counts for the "Качество идей" block: how much of the week is real."""
    payloads = [_payload(c) for c in cards]
    return {
        "cards": len(cards),
        "spec_ok": sum(1 for p in payloads if spec_ok(p)),
        "real_money": sum(1 for p in payloads if has_money_evidence(p)),
        "measured_demand": sum(1 for p in payloads if has_measured_demand(p)),
        "evidence_types": sum(1 for p in payloads
                              if len(source_types(list((p.get("stats") or {}).get("sources") or []))) >= 2),
    }
