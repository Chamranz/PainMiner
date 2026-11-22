"""Tiny DB-backed cache for external enrichment calls."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from painminer.db.models import EnrichmentCache
from painminer.db.session import session_scope


def cache_get(engine: Engine, provider: str, key: str) -> dict[str, Any] | None:
    now = datetime.now(UTC)
    with session_scope(engine) as s:
        row = s.execute(select(EnrichmentCache).where(EnrichmentCache.provider == provider,
                                                       EnrichmentCache.key == key)).scalar_one_or_none()
        if row is None:
            return None
        if row.expires_at is not None and row.expires_at < now:
            return None
        return dict(row.payload)


def cache_put(engine: Engine, provider: str, key: str, payload: dict[str, Any], ttl_days: int) -> None:
    now = datetime.now(UTC)
    expires = now + timedelta(days=ttl_days)
    with session_scope(engine) as s:
        stmt = insert(EnrichmentCache).values(provider=provider, key=key, payload=payload,
                                              fetched_at=now, expires_at=expires)
        stmt = stmt.on_conflict_do_update(
            constraint="uq_enrichment_provider_key",
            set_={"payload": payload, "fetched_at": now, "expires_at": expires},
        )
        s.execute(stmt)
