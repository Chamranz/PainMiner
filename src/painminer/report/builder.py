"""Deterministic Markdown weekly report. The LLM does not write the report, so numbers stay auditable."""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from painminer.config import AppConfig
from painminer.db.models import (
    Decision,
    DocLabel,
    Document,
    Experiment,
    LLMCall,
    PainCard,
    PainCluster,
    PainSignal,
    Report,
    Source,
)
from painminer.db.session import session_scope
from painminer.llm.budget import week_key
from painminer.metrics import IDEA_QUALITY_MISSING
from painminer.report.quality import format_missing, missing_requirements, quality_summary

FACTOR_NAMES = {
    "recurrence": "повторяемость", "money": "деньги", "demand": "спрос",
    "competition_inv": "конкуренция", "buildability": "собираемость", "niche_fit": "близость к нише",
    "economics": "экономика", "wedge": "клин",
}


def _week_bounds(week: str) -> tuple[datetime, datetime]:
    """ISO week `2026-W48` -> [Monday 00:00 UTC, next Monday 00:00 UTC)."""
    start = datetime.strptime(f"{week}-1", "%G-W%V-%u").replace(tzinfo=UTC)
    return start, start + timedelta(days=7)


def _dedupe_bucket(reason: str) -> str:
    if "убитая идея" in reason:
        return "убитая идея"
    if "уже в тесте" in reason:
        return "уже в тесте"
    if "сигналов больше" in reason:
        return "прирост сигналов"
    if "похоже на кластер" in reason:
        return "похоже на кластер"
    return reason[:40] or "без причины"


def _funnel(engine: Engine) -> dict[str, Any]:
    """Signals -> clusters -> cards, so the report shows where ideas are lost."""
    with session_scope(engine) as s:
        signals = s.scalar(select(func.count(PainSignal.id))) or 0
        cluster_rows = s.execute(select(PainCluster.status, PainCluster.meta)).all()
        card_rows = s.execute(select(PainCard.status, func.count()).group_by(PainCard.status)).all()
    cluster_counts: Counter[str] = Counter(str(status) for status, _ in cluster_rows)
    duplicate_reasons: Counter[str] = Counter()
    for status, meta in cluster_rows:
        if status != "duplicate" or not isinstance(meta, dict):
            continue
        duplicate_reasons[_dedupe_bucket(str(meta.get("dedupe_reason") or ""))] += 1
    return {
        "signals": int(signals),
        "clusters": dict(cluster_counts),
        "cards": {str(status): int(n) for status, n in card_rows},
        "duplicate_reasons": duplicate_reasons,
    }


def _money(value: float | int | None) -> str:
    return f"{value:,.0f} ₽".replace(",", " ") if isinstance(value, (int, float)) else "нет данных"


def _quote(evidence: dict[str, Any]) -> str:
    quote = str(evidence.get("quote") or "").strip().replace("\n", " ")
    if len(quote) > 220:
        quote = quote[:217] + "…"
    source = evidence.get("source") or "source"
    url = evidence.get("url") or ""
    link = f"[{source}]({url})" if url else source
    return f"«{quote}» — {link}"


def _job_key(card: PainCard) -> str:
    payload = card.payload or {}
    text = str(payload.get("job") or card.title or "").lower()
    return re.sub(r"\s+", " ", text).strip()[:60]


def _arrow(input_value: Any, output_value: Any) -> str:
    left, right = str(input_value or "").strip(), str(output_value or "").strip()
    if not left and not right:
        return ""
    return f"{left or '—'} → {right or '—'}"


def format_card(card: PainCard, position: int, *, min_total: float | None = None) -> str:
    payload = card.payload or {}
    scores = payload.get("scores") or {}
    notes = payload.get("factor_notes") or {}
    evidence = payload.get("evidence") or []
    eco = payload.get("economics") or {}
    stats = payload.get("stats") or {}
    stoppers = payload.get("stoppers") or []
    money = payload.get("money_signals") or {}
    lines = [
        f"### {position}. {card.title} — {card.total:.2f}/5 · уверенность {card.confidence}",
        "",
        str(payload.get("summary") or "").strip(),
        "",
        f"- **Сегмент:** {payload.get('segment') or 'не определён'} · **квота:** {card.quota}",
        f"- **Job:** {payload.get('job') or 'не указан'}",
        f"- **MVP-гипотеза:** {payload.get('mvp_hypothesis') or 'не сформулирована'}",
        f"- **Цена-гипотеза:** {_money(card.price_hypothesis_rub)}",
        f"- **Масштаб:** {stats.get('size', 0)} сигналов, {stats.get('unique_authors', 0)} авторов, "
        f"источники: {', '.join(stats.get('sources') or []) or 'нет'}",
    ]
    idea = [
        ("Когда болит", payload.get("trigger")),
        ("Кто платит", payload.get("who_pays")),
        ("Вход → выход", _arrow(payload.get("input"), payload.get("output"))),
        ("Почему не бесплатно", payload.get("why_not_free")),
        ("Чем лучше текущего", payload.get("wedge")),
        ("Первые 10 клиентов", payload.get("first_channel")),
        ("Что убьёт", payload.get("kill_signal")),
    ]
    filled = [(label, str(value).strip()) for label, value in idea if str(value or "").strip()]
    if filled:
        lines.append("- **Бизнес-идея:**")
        lines.extend(f"  - **{label}:** {value}" for label, value in filled)
    if money:
        lines.append(
            f"- **Деньги:** ценовых сигналов {money.get('price_count', 0)}, "
            f"медиана {_money(money.get('median_price_rub'))}, "
            f"платных конкурентов {money.get('paid_competitors', 0)}, "
            f"потерь {money.get('losses', 0)}"
        )
    if scores:
        factor_line = " · ".join(f"{FACTOR_NAMES.get(k, k)} {v:g}" for k, v in scores.items())
        lines.append(f"- **Факторы:** {factor_line}")
    if eco:
        revenue = eco.get("expected_monthly_revenue_rub")
        if revenue is not None:
            lines.append(
                f"- **Экономика:** ~{_money(revenue)}/мес при допущениях CTR {eco['assumptions']['ctr']:.0%}, "
                f"оплата {eco['assumptions']['paid_conversion']:.0%}, маржа {eco.get('gross_margin', 0):.0%}; "
                f"CAC-потолок {_money(eco.get('cac_ceiling_rub'))}. Это оценка, не факт.")
        else:
            lines.append(f"- **Экономика:** {eco.get('note') or 'нет данных'}. Нужен Wordstat или ручной ввод спроса.")
    if evidence:
        lines.append("- **Доказательства:**")
        lines.extend(f"  - {_quote(e)}" for e in evidence[:3])
    if notes:
        missing = [FACTOR_NAMES.get(k, k) for k, v in notes.items() if "нет данных" in str(v).lower()]
        if missing:
            lines.append(f"- **Чего не хватает:** {', '.join(missing)}")
    if stoppers:
        lines.append("- **Стопперы:** " + "; ".join(str(s.get("reason") or s.get("code")) for s in stoppers))
    similar = payload.get("similar_rejected")
    if isinstance(similar, dict) and similar.get("title"):
        reason = str(similar.get("reason") or "").strip() or "причина не указана"
        lines.append(f"- **Похоже на отклонённое:** {similar['title']} — {reason}")
    if min_total is not None:
        missing = format_missing(card, min_total=min_total)
        lines.append(f"- **Не хватает:** {missing or '—'}")
    lines.append("")
    return "\n".join(lines)


def _pipeline_health(engine: Engine, week: str, funnel: dict[str, Any] | None = None) -> list[str]:
    with session_scope(engine) as s:
        docs = s.scalar(select(func.count(Document.id))) or 0
        labels = s.execute(select(DocLabel.stage, DocLabel.label, func.count())
                           .group_by(DocLabel.stage, DocLabel.label)).all()
        sources = s.execute(select(Source.slug, Source.status, Source.last_error).order_by(Source.slug)).all()
        spend = s.execute(select(LLMCall.budget_group, func.sum(LLMCall.cost_rub))
                          .where(LLMCall.budget_week == week).group_by(LLMCall.budget_group)).all()
    counts: Counter[str] = Counter()
    for stage, label, n in labels:
        counts[f"{stage}:{label}"] += int(n)
    funnel = funnel or _funnel(engine)
    clusters = funnel["clusters"]
    cards = funnel["cards"]
    lines = [f"- Документов в базе: {docs}"]
    lines.append(
        f"- Воронка: болей {funnel['signals']}, кластеров {sum(clusters.values())} "
        f"({', '.join(f'{k}={v}' for k, v in sorted(clusters.items())) or 'нет'}), "
        f"карточек {sum(cards.values())} "
        f"({', '.join(f'{k}={v}' for k, v in sorted(cards.items())) or 'нет'})"
    )
    if funnel["duplicate_reasons"]:
        lines.append("- Причины дублей: " + ", ".join(
            f"{k}={v}" for k, v in funnel["duplicate_reasons"].most_common(5)))
    if counts:
        lines.append("- Этапы: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    if spend:
        total = sum(float(v or 0) for _, v in spend)
        lines.append("- LLM за неделю: " + ", ".join(f"{g}={float(v or 0):.2f} ₽" for g, v in spend)
                     + f" (итого {total:.2f} ₽)")
    bad = [(slug, status, err) for slug, status, err in sources if status != "ok"]
    if bad:
        problems = "; ".join(f"{slug}={status} ({err or ''})" for slug, status, err in bad)
        lines.append(f"- Проблемные коллекторы: {problems}")
    else:
        lines.append("- Все коллекторы в статусе ok")
    return lines


def _running_tests(engine: Engine) -> list[str]:
    with session_scope(engine) as s:
        rows = s.scalars(select(Experiment).where(Experiment.status.in_(["planned", "running"]))
                         .order_by(Experiment.created_at.desc())).all()
    if not rows:
        return ["- Активных тестов нет."]
    lines = []
    for exp in rows:
        metrics = exp.metrics or {}
        paid = metrics.get("paid", "?")
        revenue = metrics.get("revenue_rub", "?")
        lines.append(f"- **{exp.slug}** ({exp.status}): paid={paid}, revenue={revenue} ₽, "
                     f"рекомендация={exp.recommendation or 'ещё не рассчитана'}"
                     + (f" — {exp.recommendation_reason}" if exp.recommendation_reason else ""))
    return lines


def build_weekly_report(cfg: AppConfig, engine: Engine, *, week: str | None = None) -> tuple[str, dict[str, Any]]:
    week = week or week_key(datetime.now(UTC))
    start, end = _week_bounds(week)
    funnel = _funnel(engine)
    with session_scope(engine) as s:
        week_cards = s.scalars(select(PainCard)
                               .where(PainCard.created_at >= start, PainCard.created_at < end)
                               .order_by(PainCard.total.desc())).all()
        # A card created earlier can still be decided this week: keep it in scope.
        decided_ids = list(s.scalars(select(Decision.pain_card_id)
                                     .where(Decision.decided_at >= start, Decision.decided_at < end)).all())
        decided = (s.scalars(select(PainCard).where(PainCard.id.in_(decided_ids))).all()
                   if decided_ids else [])
    by_id = {c.id: c for c in week_cards}
    by_id.update({c.id: c for c in decided})
    # Duplicate cards are cluster bookkeeping, not report-ready ideas.
    cards = [c for c in sorted(by_id.values(), key=lambda c: c.total, reverse=True)
             if c.status != "duplicate"]
    scored = [c for c in cards if c.status == "scored"]
    min_total = cfg.scoring.min_total_for_top
    qualified = [c for c in scored if not missing_requirements(c, min_total=min_total)]
    gate_failed = [c for c in scored if c not in qualified]
    for failed in gate_failed:
        for requirement in missing_requirements(failed, min_total=min_total):
            IDEA_QUALITY_MISSING.labels(requirement[:40]).inc()
    core = [c for c in qualified if c.quota == "core"]
    explore = [c for c in qualified if c.quota != "core"]
    explore_slots = max(1, round(5 * cfg.quota.explore_share))
    top: list[PainCard] = []
    seen_jobs: set[tuple[str, str]] = set()

    def add_unique(rows: list[PainCard], limit: int) -> None:
        for row in rows:
            if len(top) >= limit:
                break
            key = (str(row.segment or "unknown"), _job_key(row))
            if key in seen_jobs:
                continue
            seen_jobs.add(key)
            top.append(row)

    # The quota split is a target, not a reason to fill the fifth slot with a weak idea.
    add_unique(core, 5 - explore_slots)
    add_unique(explore, explore_slots)
    top_ids = [c.id for c in top]
    almost = sorted(gate_failed, key=lambda c: c.total, reverse=True)[:5]
    stopped = [c for c in cards if c.status == "stopped"]
    needs_review = [c for c in cards if c.status == "needs_review"]
    approved = [c for c in cards if c.status == "approved"]
    deferred = [c for c in cards if c.status == "deferred"]
    rejected = [c for c in cards if c.status == "rejected"]
    total_cards = sum(funnel["cards"].values())

    lines = [
        f"# PainMiner: отчёт за {week}",
        "",
        f"Сгенерирован {datetime.now(UTC):%Y-%m-%d %H:%M} UTC. "
        f"Карточек за неделю: {len(cards)} (всего в базе: {total_cards}), "
        f"прошли гейт качества: {len(qualified)} из {len(scored)} "
        f"(core {len(core)} / explore {len(explore)}), не прошли: {len(gate_failed)}.",
        "",
    ]
    if not qualified:
        lines += [
            "> **Ни одна идея не прошла гейт качества.** Ниже — «почти прошли» с точной причиной; "
            "не запускайте их без дополнительных доказательств.",
            "",
        ]
    cluster_total = sum(funnel["clusters"].values())
    if funnel["signals"] < 30 or cluster_total < 3:
        lines += [
            "> **Мало данных.** Для честных выводов нужно минимум 3–5 кластеров с доказательствами. "
            f"Сейчас болей {funnel['signals']}, кластеров {cluster_total}. "
            "Увеличьте сбор (комментарии Telegram, теги Habr, Kwork/FL.ru) и разметьте golden set.",
            "",
        ]
    lines += ["## Ядро", ""]
    core_top = [c for c in top if c.quota == "core"]
    lines += ([format_card(c, i + 1, min_total=min_total) for i, c in enumerate(core_top)]
              or ["_Пока нет идей ядра, прошедших гейт._", ""])
    lines += ["## Исследование", ""]
    explore_top = [c for c in top if c.quota != "core"]
    lines += ([format_card(c, i + 1, min_total=min_total) for i, c in enumerate(explore_top)]
              or ["_Пока нет идей исследования, прошедших гейт._", ""])
    lines += ["## Почти прошли", ""]
    if almost:
        for c in almost:
            missing = format_missing(c, min_total=min_total)
            lines.append(f"- **{c.title}** — {c.total:.2f}/5 ({c.quota}); "
                         f"не хватает: {missing or '—'}")
    else:
        lines.append("_Нет карточек в очереди._")
    lines.append("")
    lines += ["## Одобрено и в работе", ""]
    if approved:
        for c in approved:
            lines.append(f"- **{c.title}** — {c.total:.2f}/5; BRIEF создан, статус смотрите в «Идущие тесты».")
    else:
        lines.append("_Нет одобренных идей._")
    lines.append("")
    if deferred:
        lines += ["## Отложено", ""]
        for c in deferred:
            lines.append(f"- **{c.title}** — {c.total:.2f}/5")
        lines.append("")
    lines += ["## Отклонено владельцем", ""]
    if rejected:
        for c in rejected:
            lines.append(f"- **{c.title}** — {c.total:.2f}/5")
    else:
        lines.append("_Нет отклонённых идей за неделю._")
    lines.append("")
    lines += ["## Отсеяно стопперами", ""]
    if stopped:
        for c in stopped:
            reasons = "; ".join(str(s.get("reason") or s.get("code")) for s in (c.payload or {}).get("stoppers", []))
            lines.append(f"- **{c.title}** — {reasons or 'причина не указана'}")
    else:
        lines.append("_Стопперов нет._")
    lines.append("")
    if needs_review:
        lines += ["## Требует проверки доказательств", ""]
        for c in needs_review:
            errors = (c.payload or {}).get("evidence_check", {}).get("errors", [])
            lines.append(f"- **{c.title}** — {'; '.join(errors[:2]) or 'нет доказательств'}")
        lines.append("")
    quality = quality_summary(scored)
    lines += ["## Качество идей", ""]
    lines.append(f"- Со структурой идеи: {quality['spec_ok']} из {quality['cards']}")
    lines.append(f"- С доказательством оплаты: {quality['real_money']}")
    lines.append(f"- С измеренным спросом: {quality['measured_demand']}")
    lines.append(f"- С двумя и более типами источников: {quality['evidence_types']}")
    if quality["cards"] and quality["spec_ok"] * 2 < quality["cards"]:
        lines.append("- Больше половины идей без структуры: перезапустите `painminer cluster` "
                     "на промпте synthesize/v3.")
    lines.append("")
    lines += ["## Идущие тесты", ""] + _running_tests(engine) + [""]
    lines += ["## Здоровье пайплайна", ""] + _pipeline_health(engine, week, funnel) + [""]
    markdown = "\n".join(lines)
    meta = {"week": week, "top_ids": top_ids,
            "counts": {"scored": len(scored), "qualified": len(qualified), "core": len(core),
                       "explore": len(explore), "approved": len(approved), "deferred": len(deferred),
                       "stopped": len(stopped), "needs_review": len(needs_review),
                       "rejected": len(rejected), "gate_failed": len(gate_failed),
                       "week_cards": len(cards)},
            "quality": quality}
    return markdown, meta


def save_report(engine: Engine, week: str, markdown: str) -> None:
    with session_scope(engine) as s:
        stmt = insert(Report).values(week=week, markdown=markdown)
        stmt = stmt.on_conflict_do_update(index_elements=["week"], set_={"markdown": markdown})
        s.execute(stmt)
