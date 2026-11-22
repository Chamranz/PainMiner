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
from painminer.enrich.wordstat import WordstatResult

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


def recurrence_score(unique_authors: int, sources: list[str], last_seen: datetime | None,
                     evidence_ids: list[int], now: datetime | None = None) -> FactorScore:
    now = now or datetime.now(UTC)
    if not evidence_ids:
        return FactorScore(0.0, notes="нет документов-доказательств")
    age_days = max(0, (now - last_seen).days) if last_seen else 999
    freshness = 1.0 if age_days <= 14 else 0.75 if age_days <= 30 else 0.5 if age_days <= 90 else 0.25
    author_part = _log_scale(unique_authors, 20)
    source_part = min(5.0, len(sources) * 2.5)
    score = min(5.0, (0.6 * author_part + 0.4 * source_part) * freshness)
    return FactorScore(score, evidence_ids, notes=f"авторов {unique_authors}, источников {len(sources)}, "
                                                   f"свежесть {freshness:.2f}").clamped()


def money_score(money: MoneySignals) -> FactorScore:
    if not money.evidence_ids:
        return FactorScore(0.0, notes="нет денежных сигналов")
    price = money.median_money_rub or 0
    price_part = _log_scale(price, 5000)
    mention_part = min(5.0, len(money.price_mentions))
    loss_part = min(5.0, len(money.losses_rub) * 1.5)
    b2b_part = 5.0 if money.b2b_docs else 0.0
    score = max(price_part, mention_part, loss_part, b2b_part)
    return FactorScore(score, money.evidence_ids,
                       notes=f"медиана {price} ₽, упоминаний {len(money.price_mentions)}, "
                             f"потерь {len(money.losses_rub)}, B2B {money.b2b_docs}").clamped()


def demand_score(results: list[WordstatResult], min_monthly: int) -> FactorScore:
    volumes = [r.monthly_volume for r in results if r.monthly_volume]
    if not volumes:
        return FactorScore(0.0, notes="нет данных Wordstat")
    best = max(volumes)
    refs = [f"wordstat:{r.query}={r.monthly_volume}" for r in results if r.monthly_volume]
    if best < min_monthly:
        return FactorScore(0.0, evidence_refs=refs, notes=f"максимум {best}/мес ниже порога {min_monthly}")
    return FactorScore(_log_scale(best, 10000), evidence_refs=refs,
                       notes=f"максимум {best}/мес").clamped()


def competition_score(competitors: list[Competitor]) -> FactorScore:
    if not competitors:
        return FactorScore(0.0, notes="нет данных о конкурентах")
    paid = [c for c in competitors if c.price_rub]
    free = len(competitors) - len(paid)
    score = max(0.0, 5.0 - len(paid) - free)
    refs = [f"competitor:{c.name}:{c.price_rub or 'free'}" for c in competitors[:10]]
    return FactorScore(score, evidence_refs=refs,
                       notes=f"платных {len(paid)}, бесплатных {free}").clamped()


def buildability_score(payload: dict[str, Any], evidence_ids: list[int]) -> FactorScore:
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
    return FactorScore(score, evidence_ids,
                       notes="эвристика: интеграции, закрытые данные, лицензии, простота MVP").clamped()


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
                    default_price_rub: int, min_demand: int) -> tuple[FactorScore, dict[str, Any]]:
    eco = economics_breakdown(price_rub, monthly_demand, assumptions, default_price_rub)
    if monthly_demand is None or monthly_demand < min_demand:
        return FactorScore(0.0, notes=eco["note"]), eco
    revenue = eco["expected_monthly_revenue_rub"] or 0
    cost = eco["monthly_cost_rub"] or 0
    if revenue <= cost:
        return FactorScore(0.0, notes=f"выручка {revenue:.0f} ₽ не покрывает затраты {cost:.0f} ₽"), eco
    ratio = revenue / max(1.0, assumptions.infra_cost_rub_month)
    score = min(5.0, math.log1p(ratio) / math.log1p(30) * 5.0)
    return FactorScore(score, notes=f"выручка {revenue:.0f} ₽/мес, маржа {eco['gross_margin']:.0%}, "
                                     f"CAC-потолок {eco['cac_ceiling_rub']:.0f} ₽"), eco


def compute_factors(*, cluster_meta: dict[str, Any], money: MoneySignals, wordstat: list[WordstatResult],
                    competitors: list[Competitor], payload: dict[str, Any], evidence_ids: list[int],
                    cfg: ScoringConfig, now: datetime | None = None) -> tuple[dict[str, FactorScore], dict[str, Any]]:
    last_seen = None
    if cluster_meta.get("last_seen"):
        try:
            last_seen = datetime.fromisoformat(str(cluster_meta["last_seen"]))
        except ValueError:
            last_seen = None
    demand = demand_score(wordstat, cfg.min_demand_monthly)
    best_demand = max((r.monthly_volume or 0 for r in wordstat), default=0) or None
    price = payload.get("price_hypothesis_rub") or money.median_price_rub
    econ, eco = economics_score(price, best_demand, cfg.assumptions, cfg.default_price_rub,
                                cfg.min_demand_monthly)
    factors = {
        "recurrence": recurrence_score(int(cluster_meta.get("unique_authors") or 0),
                                       list(cluster_meta.get("sources") or []), last_seen, evidence_ids, now),
        "money": money_score(money),
        "demand": demand,
        "competition_inv": competition_score(competitors),
        "buildability": buildability_score(payload, evidence_ids),
        "niche_fit": niche_fit_score(payload.get("segment"), payload.get("quota") or cluster_meta.get("quota"),
                                     evidence_ids),
        "economics": econ,
    }
    return factors, eco
