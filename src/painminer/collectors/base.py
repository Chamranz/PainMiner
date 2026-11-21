"""Collector plugin interface.

A collector = network orchestration (`collect`) + pure parsers (module-level `parse_*`
functions) so parsers can be unit-tested on saved fixtures without network.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, Field

from painminer.collectors.http import PoliteClient

Quota = Literal["core", "explore"]
ItemKind = Literal["freelance_order", "question", "post", "comment", "review", "vacancy"]


class RawItem(BaseModel):
    """One collected public text. `author_ref` is hashed before storage and never persisted."""

    external_id: str
    url: str
    published_at: datetime
    kind: ItemKind
    title: str | None = None
    text: str
    author_ref: str | None = None
    author_type: str | None = None
    quota_hint: Quota | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


class CollectResult(BaseModel):
    items: list[RawItem] = Field(default_factory=list)
    cursor: dict[str, Any] = Field(default_factory=dict)
    stats: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class SourceConfig(BaseModel):
    enabled: bool = True
    max_items_per_run: int = 200


class QuotaClassifier:
    """Keyword-based core/explore split. Collectors may override via quota_hint."""

    def __init__(self, core_patterns: list[str]):
        self._re = re.compile("|".join(f"(?:{p})" for p in core_patterns), re.IGNORECASE) if core_patterns else None

    def __call__(self, *texts: str | None) -> Quota:
        if self._re is None:
            return "explore"
        joined = " ".join(t for t in texts if t)
        return "core" if self._re.search(joined) else "explore"


class Collector(ABC):
    slug: ClassVar[str]
    Config: ClassVar[type[SourceConfig]] = SourceConfig

    def __init__(self, config: SourceConfig, http: PoliteClient):
        self.config = config
        self.http = http

    @classmethod
    def from_raw_config(cls, raw: dict[str, Any], http: PoliteClient) -> Collector:
        return cls(cls.Config.model_validate(raw), http)

    @abstractmethod
    async def collect(self, cursor: dict[str, Any] | None) -> CollectResult:
        """Fetch items newer than `cursor`; return them plus the next cursor.

        Must be safe to re-run: the storage layer dedupes on (source, external_id).
        Raise http.SourceBlocked if the site refuses access.
        """
