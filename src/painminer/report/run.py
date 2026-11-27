"""Build, save and send the weekly report."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine

from painminer.config import AppConfig
from painminer.db.models import PainCard
from painminer.db.session import get_engine, session_scope
from painminer.report.builder import build_weekly_report, save_report
from painminer.report.quality import format_missing, money_line
from painminer.report.telegram import send_report


def run_weekly_report(cfg: AppConfig, *, engine: Engine | None = None, dry_run: bool = False,
                      week: str | None = None) -> dict[str, Any]:
    engine = engine or get_engine()
    markdown, meta = build_weekly_report(cfg, engine, week=week)
    save_report(engine, meta["week"], markdown)
    with session_scope(engine) as s:
        cards = [
            {
                "id": c.id, "title": c.title, "total": c.total, "confidence": c.confidence,
                "why": (c.payload or {}).get("wedge") or (c.payload or {}).get("summary") or "",
                "money": money_line(c.payload or {}),
                "missing": format_missing(c, min_total=cfg.scoring.min_total_for_top),
            }
            for c in s.scalars(select(PainCard).where(PainCard.id.in_(meta["top_ids"])))
        ]
    messages = send_report(cfg, markdown, cards, dry_run=dry_run)
    return {"week": meta["week"], "counts": meta["counts"], "top_ids": meta["top_ids"],
            "messages": len(messages), "dry_run": dry_run or not messages}
