"""Money signals extracted from stored documents and pain signals."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine

from painminer.db.models import Document, PainSignal
from painminer.db.session import session_scope

B2B_SEGMENTS = {"seller_active", "seller_beginner", "mp_manager", "small_online_biz", "other_b2b"}
# A fine or a loss is a risk signal, not a price the customer is willing to pay.
# Mixing them inflated both the price median and the money factor.
LOSS_CONTEXT_RE = re.compile(
    r"штраф|потер|недополуч|убыт|списал|удержан|недосчита|пени|неустойк|компенсац\w* (не|отказ)",
    re.I,
)


@dataclass
class MoneySignals:
    freelance_prices: list[int] = field(default_factory=list)
    price_mentions: list[dict[str, Any]] = field(default_factory=list)
    losses_rub: list[int] = field(default_factory=list)
    b2b_docs: int = 0
    evidence_ids: list[int] = field(default_factory=list)
    median_price_rub: int | None = None  # product/order price, losses excluded
    median_money_rub: int | None = None  # all money signals, including losses

    @property
    def price_signals(self) -> list[int]:
        prices = [*self.freelance_prices]
        prices += [int(m["value_rub"]) for m in self.price_mentions
                   if isinstance(m, dict) and isinstance(m.get("value_rub"), (int, float))]
        return [p for p in prices if p > 0]

    @property
    def all_prices(self) -> list[int]:
        return [*self.price_signals, *[p for p in self.losses_rub if p > 0]]


def collect_money_signals(engine: Engine, document_ids: list[int]) -> MoneySignals:
    ids = list(dict.fromkeys(int(i) for i in document_ids))[:200]
    if not ids:
        return MoneySignals()
    with session_scope(engine) as s:
        rows = s.execute(
            select(Document.id, Document.kind, Document.meta, PainSignal.price_mentions, PainSignal.losses,
                   PainSignal.segment)
            .join(PainSignal, PainSignal.document_id == Document.id)
            .where(Document.id.in_(ids))
        ).all()
    out = MoneySignals()
    for doc_id, kind, meta, mentions, losses, segment in rows:
        signals = False
        if kind == "freelance_order" and isinstance(meta, dict) and meta.get("price_rub"):
            try:
                price = int(meta["price_rub"])
                if price > 0:
                    out.freelance_prices.append(price)
                    signals = True
            except (TypeError, ValueError):
                pass
        if isinstance(mentions, list):
            for m in mentions:
                if isinstance(m, dict) and isinstance(m.get("value_rub"), (int, float)) and m["value_rub"] > 0:
                    value = int(m["value_rub"])
                    context = str(m.get("context") or "")[:200]
                    if LOSS_CONTEXT_RE.search(context):
                        out.losses_rub.append(value)
                    else:
                        out.price_mentions.append({"document_id": doc_id, "value_rub": value, "context": context})
                    signals = True
        if isinstance(losses, dict) and isinstance(losses.get("money_rub"), (int, float)) and losses["money_rub"] > 0:
            out.losses_rub.append(int(losses["money_rub"]))
            signals = True
        if segment in B2B_SEGMENTS:
            out.b2b_docs += 1
            signals = True
        if signals:
            out.evidence_ids.append(int(doc_id))
    price_signals = out.price_signals
    money_signals = out.all_prices
    out.median_price_rub = int(median(price_signals)) if price_signals else None
    out.median_money_rub = int(median(money_signals)) if money_signals else None
    out.evidence_ids = list(dict.fromkeys(out.evidence_ids))
    return out
