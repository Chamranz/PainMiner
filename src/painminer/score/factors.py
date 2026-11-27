"""Seven factor scores, 0..5. Every factor carries evidence or is explicitly zero."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from painminer.config import ScoringAssumptions, ScoringConfig
from painminer.enrich.competitors import Competitor
from painminer.enrich.money import MoneySignals
from painminer.enrich.query import is_estimate_source
from painminer.enrich.wordstat import WordstatResult

# Source slugs are not source types: two Telegram channels are still one channel type.
# Counting slugs saturated the factor at two sources and hid the difference between
# "two chats" and "a freelance order plus a Q&A question plus a chat".
SOURCE_TYPES = {
    "fl_ru": "freelance",
    "kwork": "freelance",
    "habr_qna": "qna",
    "telegram_web": "telegram",
    "csv_import": "imported",
}

INTEGRATION_RE = re.compile(r"1[сc]|битрикс|bitrix|amo|crm|\bapi\b|интеграц|выгрузк|парс", re.I)
CLOSED_DATA_RE = re.compile(r"закрыт\w* (данн|кабинет)|личн\w* кабинет|доступ\w* к", re.I)
LICENSE_RE = re.compile(r"лиценз|сертифик|регулир|аккредит", re.I)
SIMPLE_RE = re.compile(r"калькулятор|чек.?лист|шаблон|генератор|конструктор|сравнен|анализ", re.I)
MVP_CLOSED_RE = re.compile(
    r"личн\w* кабинет|закрыт\w* (api|данн)|только через приложение|oauth|webhook|"
    r"интеграц|подключ|мониторинг|автоматическ\w* (отслеж|слеж|сбор)",
    re.I,
)


@dataclass
class FactorScore:
    score: float
    evidence_ids: list[int] = field(default_factory=list)
    evidence_refs: list[str] = field(default_factory=list)
    notes: str = ""

    def clamped(self) -> FactorScore:
        self.score = max(0.0, min(5.0, float(self.score)))
        return self


def _log_scale(value: float, max_value: float) -> float:
    if value <= 0:
        return 0.0
    return min(5.0, math.log1p(value) / math.log1p(max_value) * 5.0)


def source_types(sources: list[str]) -> set[str]:
    """Distinct source *types* behind a cluster, for recurrence and quality gates."""
    return {SOURCE_TYPES.get(slug, slug or "unknown") for slug in sources if slug}


def recurrence_score(unique_authors: int, sources: list[str], last_seen: datetime | None,
                     evidence_ids: list[int], now: datetime | None = None) -> FactorScore:
    now = now or datetime.now(UTC)
    if not evidence_ids:
        return FactorScore(0.0, notes="нет документов-доказательств")
    age_days = max(0, (now - last_seen).days) if last_seen else 999
    freshness = 1.0 if age_days <= 14 else 0.75 if age_days <= 30 else 0.5 if age_days <= 90 else 0.25
    author_part = _log_scale(unique_authors, 20)
    types = source_types(sources)
    # Two channels are one source type; a second *type* is what proves the pain is not
    # an artefact of one community.
    source_part = min(4.0, 1.5 * len(types) + 0.5 * max(0, len(sources) - len(types)))
    score = min(5.0, (0.55 * author_part + 0.45 * source_part) * freshness)
    if unique_authors >= 10 and len(types) >= 2:
        score = min(5.0, score + 0.5)
    return FactorScore(score, evidence_ids,
                       notes=f"авторов {unique_authors}, источников {len(sources)}, "
                             f"типов {len(types)} ({', '.join(sorted(types)) or 'нет'}), "
                             f"свежесть {freshness:.2f}").clamped()


def money_score(money: MoneySignals, competitors: list[Competitor] | None = None,
                estimate_discount: float = 1.0) -> FactorScore:
    """Willingness to pay: a price someone already pays, not just a B2B audience.

    A single B2B document used to give 5.0 because the old formula took `max()` over
    components, one of which was `5.0 if b2b_docs`. Now B2B is a small bonus, losses
    are capped as risk, and a paid competitor counts as a price signal.
    """
    if not money.evidence_ids:
        return FactorScore(0.0, notes="нет денежных сигналов")
    prices = money.price_signals
    price_part = _log_scale(money.median_price_rub or 0, 5000) if prices else 0.0
    repeat_part = min(1.5, 0.3 * len(prices))
    paid = [c for c in (competitors or []) if c.price_rub]
    measured_paid = [c for c in paid if not c.estimated]
    estimated_paid = [c for c in paid if c.estimated]

    def comp_points(rows: list[Competitor]) -> float:
        return 4.0 if len(rows) >= 3 else 3.0 if len(rows) == 2 else 2.0

    if measured_paid:
        comp_part = comp_points(measured_paid)
    elif estimated_paid:
        comp_part = comp_points(estimated_paid) * estimate_discount
    else:
        comp_part = 0.0
    loss_part = min(1.0, 0.25 * len(money.losses_rub))
    b2b_part = 0.5 if money.b2b_docs else 0.0
    score = min(5.0, price_part + repeat_part + comp_part + loss_part + b2b_part)
    if not prices and not paid:
        # No price and no paid rival: the pain is real, the business case is not.
        score = min(score, 1.0)
    refs = [f"competitor:{c.name}:{c.price_rub}" for c in paid[:10]]
    return FactorScore(score, money.evidence_ids, evidence_refs=refs,
                       notes=f"медиана цены {money.median_price_rub or 0} ₽, ценовых сигналов {len(prices)}, "
                             f"платных конкурентов {len(measured_paid)} "
                             f"(оценок {len(estimated_paid)}), потерь {len(money.losses_rub)}, "
                             f"B2B {money.b2b_docs}").clamped()


def wedge_score(payload: dict[str, Any], competitors: list[Competitor], evidence_ids: list[int],
                estimate_discount: float = 1.0) -> FactorScore:
    """Why this idea wins: an explicit wedge plus weaknesses of existing solutions."""
    wedge_text = " ".join(str(payload.get(k) or "").strip() for k in ("wedge", "why_not_free")).strip()
    weaknesses = [c for c in competitors if c.weakness.strip()]
    measured = [c for c in weaknesses if not c.estimated]
    estimated = [c for c in weaknesses if c.estimated]
    if not wedge_text and not weaknesses:
        return FactorScore(0.0, notes="нет описания клина и слабостей конкурентов")
    score = 1.5 if wedge_text else 0.0
    score += min(2.5, 1.0 * len(measured) + 0.5 * len(estimated) * estimate_discount)
    if str(payload.get("trigger") or "").strip():
        score += 0.5
    refs = [f"competitor:{c.name}:{c.weakness[:60]}" for c in (measured + estimated)[:10]]
    return FactorScore(min(5.0, score), evidence_ids, evidence_refs=refs,
                       notes=f"клин описан: {bool(wedge_text)}, слабостей конкурентов "
                             f"{len(measured)} (оценок {len(estimated)}), триггер "
                             f"{bool(str(payload.get('trigger') or '').strip())}").clamped()


def demand_score(results: list[WordstatResult], min_monthly: int, estimate_discount: float = 1.0) -> FactorScore:
    measured = [r for r in results if r.monthly_volume and not is_estimate_source(r.source)]
    estimated = [r for r in results if r.monthly_volume and is_estimate_source(r.source)]
    refs = [f"wordstat:{r.query}={r.monthly_volume}" for r in results if r.monthly_volume]
    best_measured = max((r.monthly_volume or 0 for r in measured), default=0)
    best_estimated = max((r.monthly_volume or 0 for r in estimated), default=0)
    if best_measured >= min_monthly:
        return FactorScore(_log_scale(best_measured, 10000), evidence_refs=refs,
                           notes=f"максимум {best_measured}/мес").clamped()
    if best_estimated >= min_monthly:
        score = _log_scale(best_estimated, 10000) * estimate_discount
        return FactorScore(score, evidence_refs=refs,
                           notes=f"оценка LLM: максимум {best_estimated}/мес, "
                                 f"дисконт {estimate_discount:.2f} (не Wordstat)").clamped()
    if not measured and not estimated:
        return FactorScore(0.0, notes="нет данных Wordstat")
    best = max(best_measured, best_estimated)
    return FactorScore(0.0, evidence_refs=refs, notes=f"максимум {best}/мес ниже порога {min_monthly}")


def _inverse_competition(groups: dict[str, list[Competitor]]) -> float:
    """Average `5 - competitors` over queries: 2 rivals on a query is not 10 rivals on a card."""
    if not groups:
        return 0.0
    per_query = [max(0.0, 5.0 - len(rows)) for rows in groups.values()]
    return sum(per_query) / len(per_query)


def competition_score(competitors: list[Competitor], estimate_discount: float = 1.0) -> FactorScore:
    measured = [c for c in competitors if not is_estimate_source(c.source)]
    estimated = [c for c in competitors if is_estimate_source(c.source)]

    def grouped(rows: list[Competitor]) -> dict[str, list[Competitor]]:
        out: dict[str, list[Competitor]] = {}
        for c in rows:
            out.setdefault(c.query or "", []).append(c)
        return out

    if measured:
        groups = grouped(measured)
        paid = sum(1 for c in measured if c.price_rub)
        free = len(measured) - paid
        refs = [f"competitor:{c.name}:{c.price_rub or 'free'}" for c in measured[:10]]
        return FactorScore(_inverse_competition(groups), evidence_refs=refs,
                           notes=f"запросов с конкурентами {len(groups)}, "
                                 f"платных {paid}, бесплатных {free}").clamped()
    if estimated:
        groups = grouped(estimated)
        score = _inverse_competition(groups) * estimate_discount
        refs = [f"competitor:{c.name}:{c.price_rub or 'free'}" for c in estimated[:10]]
        return FactorScore(score, evidence_refs=refs,
                           notes=f"оценка LLM: запросов с конкурентами {len(groups)}, "
                                 f"дисконт {estimate_discount:.2f}").clamped()
    return FactorScore(0.0, notes="нет данных о конкурентах")


def buildability_score(payload: dict[str, Any], evidence_ids: list[int],
                       spec_ok: bool | None = None) -> FactorScore:
    mvp = str(payload.get("mvp_hypothesis") or "")
    text = " ".join(str(payload.get(k) or "") for k in
                    ("mvp_hypothesis", "job", "summary", "obstacles", "workarounds"))
    if MVP_CLOSED_RE.search(mvp):
        return FactorScore(1.5, evidence_ids,
                           notes="MVP требует закрытой интеграции/мониторинга; нужен self-contained сценарий")
    score = 5.0
    if INTEGRATION_RE.search(text):
        score -= 1.5
    if CLOSED_DATA_RE.search(text):
        score -= 1.5
    if LICENSE_RE.search(text):
        score -= 2.0
    if SIMPLE_RE.search(text):
        score += 0.5
    notes = "эвристика: интеграции, закрытые данные, лицензии, простота MVP"
    if spec_ok is False:
        # A free-form "MVP" that cannot name its input and output is not buildable yet.
        score = min(score, 2.5)
        notes += " | идея не прошла структурную проверку"
    elif spec_ok is True:
        if str(payload.get("pricing_model") or "") == "one_time":
            score += 0.5
        notes += " | структура идеи заполнена"
    return FactorScore(score, evidence_ids, notes=notes).clamped()


def niche_fit_score(segment: str | None, quota: str | None, evidence_ids: list[int]) -> FactorScore:
    base = {"seller_active": 5.0, "seller_beginner": 5.0, "mp_manager": 4.5, "small_online_biz": 4.0,
            "other_b2b": 2.0, "consumer": 0.0, "unknown": 2.0}.get(segment or "unknown", 2.0)
    if quota == "core":
        base = min(5.0, base + 0.5)
    return FactorScore(base, evidence_ids, notes=f"сегмент {segment or 'unknown'}, квота {quota or '?'}").clamped()


def economics_breakdown(price_rub: int | None, monthly_demand: int | None,
                        assumptions: ScoringAssumptions, default_price_rub: int) -> dict[str, Any]:
    price = price_rub or default_price_rub
    if monthly_demand is None:
        return {"price_rub": price, "monthly_demand": None, "expected_monthly_revenue_rub": None,
                "monthly_cost_rub": None, "gross_margin": None, "cac_ceiling_rub": None,
                "assumptions": assumptions.model_dump(), "note": "нет данных о спросе"}
    revenue = monthly_demand * assumptions.ctr * assumptions.paid_conversion * price
    payment_fee = revenue * assumptions.acquiring_fee
    cost = assumptions.infra_cost_rub_month + payment_fee
    profit = revenue - cost
    margin = profit / revenue if revenue else 0.0
    return {
        "price_rub": price,
        "monthly_demand": monthly_demand,
        "expected_monthly_revenue_rub": round(revenue, 2),
        "monthly_cost_rub": round(cost, 2),
        "gross_margin": round(margin, 3),
        "cac_ceiling_rub": round(price * max(0.0, margin), 2),
        "assumptions": assumptions.model_dump(),
        "note": "оценка по допущениям, не факт",
    }


def economics_score(price_rub: int | None, monthly_demand: int | None, assumptions: ScoringAssumptions,
                    default_price_rub: int, min_demand: int, *, demand_estimated: bool = False,
                    estimate_discount: float = 1.0) -> tuple[FactorScore, dict[str, Any]]:
    eco = economics_breakdown(price_rub, monthly_demand, assumptions, default_price_rub)
    if monthly_demand is None or monthly_demand < min_demand:
        return FactorScore(0.0, notes=eco["note"]), eco
    revenue = eco["expected_monthly_revenue_rub"] or 0
    payment_fee = revenue * assumptions.acquiring_fee
    cost = eco["monthly_cost_rub"] or 0
    # Below the variable cost (acquiring) there is no business at all.
    if revenue <= payment_fee:
        return FactorScore(0.0, notes=f"выручка {revenue:.0f} ₽ не покрывает эквайринг"), eco
    ratio = revenue / max(1.0, assumptions.infra_cost_rub_month)
    score = min(5.0, math.log1p(ratio) / math.log1p(30) * 5.0)
    if revenue <= cost:
        # The idea is not profitable at the current assumptions, but this is not
        # "no data": keep a small positive score so a conservative price floor
        # does not zero out an otherwise strong pain.
        score = min(score, 1.0)
        note = (f"выручка {revenue:.0f} ₽/мес не покрывает инфраструктуру {cost:.0f} ₽; "
                f"маржа {eco['gross_margin']:.0%}, CAC-потолок {eco['cac_ceiling_rub']:.0f} ₽")
    else:
        note = (f"выручка {revenue:.0f} ₽/мес, маржа {eco['gross_margin']:.0%}, "
                f"CAC-потолок {eco['cac_ceiling_rub']:.0f} ₽")
    if demand_estimated:
        score *= estimate_discount
        note += f" | спрос — оценка LLM, дисконт {estimate_discount:.2f}"
    return FactorScore(score, notes=note), eco


def compute_factors(*, cluster_meta: dict[str, Any], money: MoneySignals, wordstat: list[WordstatResult],
                    competitors: list[Competitor], payload: dict[str, Any], evidence_ids: list[int],
                    cfg: ScoringConfig, now: datetime | None = None) -> tuple[dict[str, FactorScore], dict[str, Any]]:
    last_seen = None
    if cluster_meta.get("last_seen"):
        try:
            last_seen = datetime.fromisoformat(str(cluster_meta["last_seen"]))
        except ValueError:
            last_seen = None
    demand = demand_score(wordstat, cfg.min_demand_monthly, cfg.estimate_discount)
    best_measured = max((r.monthly_volume or 0 for r in wordstat
                         if r.monthly_volume and not is_estimate_source(r.source)), default=0)
    best_estimated = max((r.monthly_volume or 0 for r in wordstat
                          if r.monthly_volume and is_estimate_source(r.source)), default=0)
    demand_estimated = best_measured < cfg.min_demand_monthly <= best_estimated
    best_demand = (best_measured if best_measured >= cfg.min_demand_monthly else best_estimated) or None
    price = payload.get("price_hypothesis_rub") or money.median_price_rub
    econ, eco = economics_score(price, best_demand, cfg.assumptions, cfg.default_price_rub,
                                cfg.min_demand_monthly, demand_estimated=demand_estimated,
                                estimate_discount=cfg.estimate_discount)
    spec = payload.get("spec")
    spec_ok = spec.get("ok") if isinstance(spec, dict) else None
    factors = {
        "recurrence": recurrence_score(int(cluster_meta.get("unique_authors") or 0),
                                       list(cluster_meta.get("sources") or []), last_seen, evidence_ids, now),
        "money": money_score(money, competitors, cfg.estimate_discount),
        "demand": demand,
        "competition_inv": competition_score(competitors, cfg.estimate_discount),
        "buildability": buildability_score(payload, evidence_ids, spec_ok),
        "niche_fit": niche_fit_score(payload.get("segment"), payload.get("quota") or cluster_meta.get("quota"),
                                     evidence_ids),
        "economics": econ,
        "wedge": wedge_score(payload, competitors, evidence_ids, cfg.estimate_discount),
    }
    return factors, eco
