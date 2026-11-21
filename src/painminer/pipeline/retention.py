from __future__ import annotations

from sqlalchemy import func, update
from sqlalchemy.engine import Engine

from painminer.db.models import Document
from painminer.db.session import get_engine, session_scope


def purge_expired(engine: Engine | None = None) -> int:
    """Null out full texts past TTL. Rows stay for counts; evidence quotes live elsewhere."""
    with session_scope(engine or get_engine()) as s:
        res = s.execute(
            update(Document)
            .where(Document.text_expires_at < func.now(), Document.text_anon.is_not(None))
            .values(text_anon=None)
        )
        return res.rowcount or 0
