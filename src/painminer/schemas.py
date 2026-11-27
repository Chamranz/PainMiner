"""Pydantic schemas for LLM outputs. Every LLM call must validate against one of these."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Segment = Literal["seller_active", "seller_beginner", "mp_manager", "small_online_biz", "other_b2b", "consumer",
                  "unknown"]
AuthorType = Literal["seller", "entrepreneur", "freelancer", "private", "company", "customer", "unknown"]
PricingModel = Literal["one_time", "subscription", "per_document", "unknown"]
NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


def _rub_int(value: object) -> int | None:
    """Parse '30 000 ₽', '1,5 тыс.' and similar LLM outputs into an integer RUB value."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        low = value.lower().replace("\u00a0", " ").replace("\u202f", " ")
        mult = 1
        if "тыс" in low:
            mult = 1_000
        elif "млн" in low:
            mult = 1_000_000
        m = NUMBER_RE.search(low.replace(" ", ""))
        if not m:
            return None
        try:
            return int(float(m.group(0).replace(",", ".")) * mult)
        except ValueError:
            return None
    return None


class FilterItem(BaseModel):
    id: int
    pain: bool
    money: bool = False
    confidence: float = Field(ge=0, le=1)


class FilterBatch(BaseModel):
    items: list[FilterItem]


class Losses(BaseModel):
    time: str | None = None
    money_rub: int | None = None
    risk: str | None = None

    @field_validator("money_rub", mode="before")
    @classmethod
    def _money(cls, v: object) -> int | None:
        return _rub_int(v)


class PriceMention(BaseModel):
    value_rub: int = Field(default=0, ge=0)
    context: str = Field(default="", max_length=200)

    @field_validator("value_rub", mode="before")
    @classmethod
    def _value(cls, v: object) -> int:
        return _rub_int(v) or 0


def _clip(values: list[str], n: int, size: int) -> list[str]:
    return [v.strip()[:size] for v in values if v and v.strip()][:n]


class ClusterOut(BaseModel):
    """LLM naming/synthesis for one pain cluster. All fields must be grounded in quotes.

    The business-idea fields (v3) make an idea checkable: a vague "dashboard" cannot
    pass the deterministic validator in `painminer.spec.idea` just because it sounds
    plausible. Older prompts may leave them empty; validation then marks the card
    as unstructured instead of silently trusting it.
    """

    title: str = Field(max_length=200)
    summary: str = Field(default="", max_length=500)
    segment: Segment = "unknown"
    job: str = Field(default="", max_length=400)
    obstacles: list[str] = Field(default_factory=list)
    workarounds: list[str] = Field(default_factory=list)
    mvp_hypothesis: str = Field(default="", max_length=500)
    search_queries: list[str] = Field(default_factory=list)
    price_hypothesis_rub: int | None = None
    stoppers: list[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = "low"
    # Business idea: when it hurts, who pays, what goes in and out, why not free.
    trigger: str = Field(default="", max_length=300)
    who_pays: str = Field(default="", max_length=300)
    input: str = Field(default="", max_length=300)
    output: str = Field(default="", max_length=300)
    one_action: str = Field(default="", max_length=300)
    why_not_free: str = Field(default="", max_length=400)
    wedge: str = Field(default="", max_length=400)
    first_channel: str = Field(default="", max_length=300)
    pricing_model: PricingModel = "unknown"
    kill_signal: str = Field(default="", max_length=300)

    @field_validator("obstacles", "workarounds", "search_queries", "stoppers")
    @classmethod
    def _limit_cluster(cls, v: list[str]) -> list[str]:
        return _clip(v, 10, 200)

    @field_validator("price_hypothesis_rub", mode="before")
    @classmethod
    def _price(cls, v: object) -> int | None:
        return _rub_int(v)


class EnrichWordstatOut(BaseModel):
    """LLM estimate of Wordstat demand for one query. Never treated as a measurement."""

    query: str = Field(max_length=200)
    head_query: str = Field(default="", max_length=120)
    monthly_volume: int | None = None
    confidence: Literal["low", "medium", "high"] = "low"
    basis: str = Field(default="", max_length=300)

    @field_validator("monthly_volume", mode="before")
    @classmethod
    def _volume(cls, v: object) -> int | None:
        value = _rub_int(v)
        return value if value is not None and value >= 0 else None


class EnrichCompetitorOut(BaseModel):
    """LLM estimate of one existing solution for a query."""

    query: str = Field(max_length=200)
    name: str = Field(max_length=200)
    url: str = Field(default="", max_length=300)
    price_rub: int | None = None
    weakness: str = Field(default="", max_length=300)
    confidence: Literal["low", "medium", "high"] = "low"

    @field_validator("price_rub", mode="before")
    @classmethod
    def _price(cls, v: object) -> int | None:
        value = _rub_int(v)
        return value if value is not None and value > 0 else None


class EnrichOut(BaseModel):
    """Batch enrichment estimate. Empty lists are a valid, honest answer."""

    wordstat: list[EnrichWordstatOut] = Field(default_factory=list)
    competitors: list[EnrichCompetitorOut] = Field(default_factory=list)


class PainSignalOut(BaseModel):
    is_pain: bool
    segment: Segment = "unknown"
    author_type: AuthorType = "unknown"
    summary: str = Field(default="", max_length=400)
    job: str = Field(default="", max_length=400)
    obstacles: list[str] = Field(default_factory=list)
    workarounds: list[str] = Field(default_factory=list)
    losses: Losses = Field(default_factory=Losses)
    price_mentions: list[PriceMention] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    quote: str = Field(default="", max_length=400)

    @field_validator("obstacles", "workarounds", "tools")
    @classmethod
    def _limit(cls, v: list[str]) -> list[str]:
        return _clip(v, 6, 200)
