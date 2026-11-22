"""Deterministic Markdown weekly report. The LLM does not write the report, so numbers stay auditable."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from painminer.config import AppConfig
from painminer.db.models import DocLabel, Document, Experiment, LLMCall, PainCard, Report, Source
from painminer.db.session import session_scope
from painminer.llm.budget import week_key

FACTOR_NAMES = {
    "recurrence": "повторяемость", "money": "деньги", "demand": "спрос",
    "competition_inv": "конкуренция", "buildability": "собираемость", "niche_fit": "близость к нише",
    "economics": "экономика",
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


def format_card(card: PainCard, position: int) -> str:
    payload = card.payload or {}
    scores = payload.get("scores") or {}
    notes = payload.get("factor_notes") or {}
    evidence = payload.get("evidence") or []
    eco = payload.get("economics") or {}
    stats = payload.get("stats") or {}
    stoppers = payload.get("stoppers") or []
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
    lines.append("")
    return "\n".join(lines)


def _pipeline_health(engine: Engine, week: str) -> list[str]:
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
    lines = [f"- Документов в базе: {docs}"]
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
    with session_scope(engine) as s:
        cards = s.scalars(select(PainCard)
                          .where(PainCard.status.in_(["scored", "approved", "deferred", "stopped", "needs_review"]))
                          .order_by(PainCard.total.desc())).all()
    scored = [c for c in cards if c.status == "scored"]
    min_total = cfg.scoring.min_total_for_top
    qualified = [c for c in scored if c.total >= min_total]
    core = [c for c in qualified if c.quota == "core"]
    explore = [c for c in qualified if c.quota != "core"]
    explore_slots = max(1, round(5 * cfg.quota.explore_share))
    top = core[: 5 - explore_slots] + explore[:explore_slots]
    if len(top) < 5:
        rest = [c for c in qualified if c not in top]
        top += rest[: 5 - len(top)]
    top_ids = [c.id for c in top]
    almost = [c for c in scored if c not in top][:5]
    stopped = [c for c in cards if c.status == "stopped"]
    needs_review = [c for c in cards if c.status == "needs_review"]
    approved = [c for c in cards if c.status == "approved"]
    deferred = [c for c in cards if c.status == "deferred"]

    lines = [
        f"# PainMiner: отчёт за {week}",
        "",
        f"Сгенерирован {datetime.now(UTC):%Y-%m-%d %H:%M} UTC. "
        f"Карточек: {len(cards)}, выше порога {min_total:.1f}: {len(qualified)} "
        f"(core {len(core)} / explore {len(explore)}).",
        "",
    ]
    if not qualified:
        lines += [
            f"> **Ни одна идея не набрала {min_total:.1f}/5.** Ниже — «почти прошли»; "
            "не запускайте их без дополнительных доказательств.",
            "",
        ]
    if len(scored) < 3:
        lines += [
            "> **Мало данных.** Для честных выводов нужно минимум 3–5 кластеров с доказательствами. "
            "Увеличьте сбор (комментарии Telegram, теги Habr, Kwork/FL.ru) и разметьте golden set.",
            "",
        ]
    lines += ["## Ядро", ""]
    core_top = [c for c in top if c.quota == "core"]
    lines += [format_card(c, i + 1) for i, c in enumerate(core_top)] or ["_Пока нет идей ядра._", ""]
    lines += ["## Исследование", ""]
    explore_top = [c for c in top if c.quota != "core"]
    lines += [format_card(c, i + 1) for i, c in enumerate(explore_top)] or ["_Пока нет идей исследования._", ""]
    lines += ["## Почти прошли", ""]
    if almost:
        for c in almost:
            scores = (c.payload or {}).get("scores") or {}
            weak = [f"{FACTOR_NAMES.get(k, k)} {v:g}" for k, v in scores.items() if v < 3]
            missing = ", ".join(weak) or "доказательств"
            lines.append(f"- **{c.title}** — {c.total:.2f}/5 ({c.quota}); слабые факторы: {missing}")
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
    lines += ["## Идущие тесты", ""] + _running_tests(engine) + [""]
    lines += ["## Здоровье пайплайна", ""] + _pipeline_health(engine, week) + [""]
    markdown = "\n".join(lines)
    meta = {"week": week, "top_ids": top_ids,
            "counts": {"scored": len(scored), "qualified": len(qualified), "core": len(core),
                       "explore": len(explore), "approved": len(approved), "deferred": len(deferred),
                       "stopped": len(stopped), "needs_review": len(needs_review)}}
    return markdown, meta


def save_report(engine: Engine, week: str, markdown: str) -> None:
    with session_scope(engine) as s:
        stmt = insert(Report).values(week=week, markdown=markdown)
        stmt = stmt.on_conflict_do_update(index_elements=["week"], set_={"markdown": markdown})
        s.execute(stmt)
