"""Persistence for the LLM layer: response cache, call ledger, spend queries.

`SqlLLMStore` is used in production; `MemoryLLMStore` in unit tests.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from painminer.db.models import LLMCacheEntry, LLMCall
from painminer.db.session import session_scope


class LLMStore(Protocol):
    def get_cache(self, key: str) -> dict[str, Any] | None: ...
    def put_cache(self, key: str, task: str, response: dict[str, Any]) -> None: ...
    def record_call(self, row: dict[str, Any]) -> None: ...
    def spent(self, week: str, group: str, since: datetime | None = None) -> float: ...


class SqlLLMStore:
    def __init__(self, engine: Engine):
        self.engine = engine

    def get_cache(self, key: str) -> dict[str, Any] | None:
        with session_scope(self.engine) as s:
            row = s.get(LLMCacheEntry, key)
            return dict(row.response) if row else None

    def put_cache(self, key: str, task: str, response: dict[str, Any]) -> None:
        with session_scope(self.engine) as s:
            s.execute(insert(LLMCacheEntry).values(key=key, task=task, response=response)
                      .on_conflict_do_nothing(index_elements=["key"]))

    def record_call(self, row: dict[str, Any]) -> None:
        with session_scope(self.engine) as s:
            s.add(LLMCall(**row))

    def spent(self, week: str, group: str, since: datetime | None = None) -> float:
        q = select(func.coalesce(func.sum(LLMCall.cost_rub), 0.0)).where(
            LLMCall.budget_week == week, LLMCall.budget_group == group)
        if since is not None:
            q = q.where(LLMCall.created_at >= since)
        with session_scope(self.engine) as s:
            return float(s.scalar(q) or 0.0)


class MemoryLLMStore:
    def __init__(self):
        self.cache: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    def get_cache(self, key: str) -> dict[str, Any] | None:
        return self.cache.get(key)

    def put_cache(self, key: str, task: str, response: dict[str, Any]) -> None:
        self.cache.setdefault(key, response)

    def record_call(self, row: dict[str, Any]) -> None:
        self.calls.append(row)

    def spent(self, week: str, group: str, since: datetime | None = None) -> float:
        return sum(c["cost_rub"] for c in self.calls if c["budget_week"] == week and c["budget_group"] == group
                   and (since is None or c["created_at"] >= since))
