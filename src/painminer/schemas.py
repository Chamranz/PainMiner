"""Pydantic schemas for LLM outputs. Every LLM call must validate against one of these."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

Segment = Literal["seller_active", "seller_beginner", "mp_manager", "small_online_biz", "other_b2b", "consumer",
                  "unknown"]
AuthorType = Literal["seller", "entrepreneur", "freelancer", "private", "company", "unknown"]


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


class PriceMention(BaseModel):
    value_rub: int = Field(ge=0)
    context: str = Field(max_length=200)


def _clip(values: list[str], n: int, size: int) -> list[str]:
    return [v.strip()[:size] for v in values if v and v.strip()][:n]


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
