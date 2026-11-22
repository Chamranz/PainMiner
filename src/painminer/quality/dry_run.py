"""Dry run: estimate the weekly LLM cost at the current collection volume without calling the LLM.

Volume comes from documents collected in the last N days (or from test fixtures when the DB
is empty). The free prefilter is run for real on those texts; pain rate and output sizes come
from the ledger/labels when available, otherwise from explicit assumptions (marked as such).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from painminer.config import AppConfig
from painminer.db.models import DocLabel, Document, LLMCall
from painminer.db.session import session_scope
from painminer.llm.prompts import load_prompt
from painminer.prefilter import HeuristicScorer

ASSUMED_PAIN_RATE = 0.4  # share of prefilter-passed texts the LLM filter marks as pain
ASSUMED_FILTER_OUT_PER_ITEM = 30  # completion tokens per item in a filter batch
ASSUMED_EXTRACT_OUT = 350  # completion tokens per extract call
CHARS_PER_TOKEN = 2.6


@dataclass
class DryRunReport:
    days_observed: float
    docs_per_day: dict[str, float]
    prefilter_pass_rate: float
    pain_rate: float
    assumptions: list[str] = field(default_factory=list)
    weekly: dict[str, dict[str, float]] = field(default_factory=dict)
    total_week_rub: float = 0.0
    budget_rub: float = 0.0
    suggestions: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__


def _tokens(chars: float) -> float:
    return chars / CHARS_PER_TOKEN


def _prices(engine: Engine, cfg: AppConfig) -> tuple[float, float, str]:
    """Effective RUB per 1M tokens from provider-reported costs if we have enough calls."""
    with session_scope(engine) as s:
        row = s.execute(select(func.count(), func.sum(LLMCall.cost_rub), func.sum(LLMCall.prompt_tokens),
                               func.sum(LLMCall.completion_tokens))
                        .where(LLMCall.cost_source == "provider", LLMCall.cached.is_(False))).one()
    n, cost, tin, tout = row
    if n and n >= 20 and cost and (tin or tout):
        # split cost by the configured in/out price ratio
        ratio = cfg.llm.price_out_rub_per_1m / cfg.llm.price_in_rub_per_1m
        unit = cost / ((tin or 0) + ratio * (tout or 0))
        return unit * 1e6, unit * ratio * 1e6, f"по факту {n} вызовов"
    return cfg.llm.price_in_rub_per_1m, cfg.llm.price_out_rub_per_1m, "заглушка из конфига"


def dry_run(engine: Engine, cfg: AppConfig, days: int = 7, extra_docs_per_day: dict[str, float] | None = None,
            texts_override: list[tuple[str, str, str]] | None = None) -> DryRunReport:
    now = datetime.now(UTC)
    since = now - timedelta(days=days)
    with session_scope(engine) as s:
        docs = s.execute(select(Document.source, Document.kind, Document.title_anon, Document.text_anon,
                                Document.lang, Document.collected_at, Document.published_at)
                         .where(Document.collected_at >= since, Document.text_anon.is_not(None))).all()
        labels = dict(s.execute(select(DocLabel.label, func.count()).where(DocLabel.stage == "llm_filter",
                                                                           DocLabel.label.in_(["pain", "not_pain"]))
                                .group_by(DocLabel.label)).all())
    assumptions: list[str] = []
    if texts_override is not None:
        items = texts_override
        span = 1.0
        assumptions.append("объём: фикстуры, 1 день")
    else:
        items = [(d.source, d.kind, f"{d.title_anon or ''}\n{d.text_anon}") for d in docs]
        # Backfilled documents are collected today but published over weeks. Using
        # published_at gives a realistic steady-state daily rate instead of a 30x spike.
        oldest = min((d.published_at for d in docs), default=now)
        # Cap at the 30-day backfill window: a few very old posts must not dilute the rate.
        span = max(1.0, min(30.0, (now - oldest).total_seconds() / 86400))
        assumptions.append(f"объём: по published_at за {span:.1f} дн. (окно бэкфилла ≤ 30 дн.)")
    per_source: dict[str, float] = {}
    for src, _, _ in items:
        per_source[src] = per_source.get(src, 0) + 1 / span

    scorer = HeuristicScorer(cfg.prefilter)
    passed = [t for _, kind, t in items if scorer(t, kind=kind).label == "pass"]
    pass_rate = len(passed) / len(items) if items else 0.0
    avg_chars_pass = sum(len(t) for t in passed) / len(passed) if passed else 600.0

    for src, n in (extra_docs_per_day or {}).items():
        per_source[src] = per_source.get(src, 0) + n
        assumptions.append(f"добавлено {n:g} текстов/день для {src}")
    docs_day = sum(per_source.values())

    if labels.get("pain", 0) + labels.get("not_pain", 0) >= 50:
        pain_rate = labels["pain"] / (labels["pain"] + labels["not_pain"])
    else:
        pain_rate = ASSUMED_PAIN_RATE
        assumptions.append(f"доля болей после LLM-фильтра = {ASSUMED_PAIN_RATE} (допущение, мало разметки)")

    p_in, p_out, price_src = _prices(engine, cfg)
    assumptions.append(f"цены: {p_in:.1f} / {p_out:.1f} ₽ за 1М токенов ({price_src})")

    ft, et = cfg.llm.tasks["filter"], cfg.llm.tasks["extract"]
    f_sys = len(load_prompt(ft.prompt).system) + len(load_prompt(ft.prompt).user_template)
    e_sys = len(load_prompt(et.prompt).system) + len(load_prompt(et.prompt).user_template)
    week_pass = docs_day * pass_rate * 7
    batches = math.ceil(week_pass / ft.batch_size)
    f_in = batches * _tokens(f_sys) + week_pass * _tokens(min(avg_chars_pass, ft.max_input_chars) + 70)
    f_out = week_pass * ASSUMED_FILTER_OUT_PER_ITEM
    week_pain = week_pass * pain_rate
    e_in = week_pain * _tokens(e_sys + min(avg_chars_pass, et.max_input_chars) + 60)
    e_out = week_pain * ASSUMED_EXTRACT_OUT

    def rub(tin: float, tout: float) -> float:
        return (tin * p_in + tout * p_out) / 1e6

    weekly = {
        "filter": {"calls": batches, "texts": round(week_pass), "rub": round(rub(f_in, f_out), 2),
                   "cap": cfg.llm.weekly_budget_rub * cfg.llm.budget_shares.get("filter", 0)},
        "extract": {"calls": round(week_pain), "texts": round(week_pain), "rub": round(rub(e_in, e_out), 2),
                    "cap": cfg.llm.weekly_budget_rub * cfg.llm.budget_shares.get("extract", 0)},
    }
    st = cfg.llm.tasks.get("synthesize")
    if st is not None:
        clusters = max(1, math.ceil(week_pain / max(1, cfg.cluster.min_cluster_size)))
        s_sys = len(load_prompt(st.prompt).system) + len(load_prompt(st.prompt).user_template)
        s_in = clusters * _tokens(s_sys + cfg.cluster.representative_docs
                                  * min(avg_chars_pass, st.max_input_chars) + 200)
        s_out = clusters * 600
        weekly["synthesize"] = {
            "calls": clusters, "texts": round(week_pain), "rub": round(rub(s_in, s_out), 2),
            "cap": cfg.llm.weekly_budget_rub * cfg.llm.budget_shares.get("synth_score", 0),
        }
        assumptions.append(f"кластеров: {clusters} (min_cluster_size={cfg.cluster.min_cluster_size}), "
                           "синтез по representative_docs на кластер")
    total = sum(v["rub"] for v in weekly.values())
    rep = DryRunReport(days_observed=round(span, 2), docs_per_day={k: round(v, 1) for k, v in per_source.items()},
                       prefilter_pass_rate=round(pass_rate, 3), pain_rate=round(pain_rate, 3),
                       assumptions=assumptions, weekly=weekly, total_week_rub=round(total, 2),
                       budget_rub=cfg.llm.weekly_budget_rub)
    for task, v in weekly.items():
        if v["rub"] > v["cap"]:
            factor = v["cap"] / v["rub"]
            rep.suggestions.append(
                f"{task}: оценка {v['rub']:.0f} ₽ > доли {v['cap']:.0f} ₽. Варианты: поднять порог префильтра, "
                f"урезать самые шумные источники или частоту сбора; без изменений обработается ~{factor:.0%} потока")
    if pass_rate > 0.2:
        rep.suggestions.append(f"префильтр пропускает {pass_rate:.0%} текстов (цель ≤ 20%): после разметки "
                               "golden set поднять pass_score или веса маркеров")
    return rep
