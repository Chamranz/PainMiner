"""Storage on real Postgres: idempotency, anonymization at the boundary, degraded sources."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import inspect, select

from painminer.collectors.base import Collector, CollectResult, RawItem
from painminer.collectors.http import SourceBlocked
from painminer.db.models import Document, Run, Source
from painminer.db.session import session_scope
from painminer.pipeline.collect import DocumentBuilder, run_one

pytestmark = pytest.mark.db

PII_TEXT = ("Меня зовут Анна Петрова, телефон +7 916 123-45-67, пишите @anna_sells или anna@mail.ru. "
            "WB выставил штраф 5000 ₽ за габариты, как оспорить?")


def item(i: int, text: str = PII_TEXT, author: str = "anna_sells") -> RawItem:
    return RawItem(external_id=str(i), url=f"https://example.ru/{i}", published_at=datetime.now(UTC),
                   kind="question", title="Штраф от WB", text=text, author_ref=author)


class FakeCollector(Collector):
    slug = "fake"

    def __init__(self, items=None, exc=None):
        self.items, self.exc, self.config = items or [], exc, None

    async def collect(self, cursor):
        if self.exc:
            raise self.exc
        n = int((cursor or {}).get("n", 0)) + 1
        return CollectResult(items=self.items, cursor={"n": n})


def new_run(engine) -> int:
    with session_scope(engine) as s:
        r = Run(kind="collect", config_hash="test")
        s.add(r)
        s.flush()
        return r.id


async def test_rerun_is_idempotent_and_cursor_advances(clean_db, cfg):
    builder = DocumentBuilder(cfg, "test-salt")
    col = FakeCollector([item(1), item(2), item(2)])  # duplicate inside one batch too
    s1 = await run_one(clean_db, cfg, builder, col, new_run(clean_db))
    s2 = await run_one(clean_db, cfg, builder, col, new_run(clean_db))
    assert s1["inserted"] == 2 and s2["inserted"] == 0
    with session_scope(clean_db) as s:
        assert len(s.scalars(select(Document)).all()) == 2
        assert s.get(Source, "fake").cursor == {"n": 2}


async def test_no_pii_reaches_database(clean_db, cfg):
    builder = DocumentBuilder(cfg, "test-salt")
    await run_one(clean_db, cfg, builder, FakeCollector([item(1)]), new_run(clean_db))
    with session_scope(clean_db) as s:
        doc = s.scalars(select(Document)).one()
        stored = " ".join(str(v) for v in (doc.title_anon, doc.text_anon, doc.meta, doc.url, doc.author_hash))
    for leaked in ("Анна", "Петрова", "916", "anna_sells", "anna@mail.ru"):
        assert leaked not in stored
    assert "штраф 5000 ₽" in doc.text_anon and doc.quota == "core"
    assert doc.author_hash and len(doc.author_hash) == 32


def test_documents_table_has_no_identity_columns(db_engine):
    cols = {c["name"] for c in inspect(db_engine).get_columns("documents")}
    assert not cols & {"author", "author_name", "author_ref", "nickname", "username", "phone", "email"}


async def test_same_author_same_hash_across_items(clean_db, cfg):
    builder = DocumentBuilder(cfg, "test-salt")
    await run_one(clean_db, cfg, builder, FakeCollector([item(1), item(2, "другой текст про ozon")]),
                  new_run(clean_db))
    with session_scope(clean_db) as s:
        hashes = {d.author_hash for d in s.scalars(select(Document))}
    assert len(hashes) == 1


async def test_blocked_source_goes_degraded_and_keeps_cursor(clean_db, cfg):
    builder = DocumentBuilder(cfg, "test-salt")
    await run_one(clean_db, cfg, builder, FakeCollector([item(1)]), new_run(clean_db))
    res = await run_one(clean_db, cfg, builder, FakeCollector(exc=SourceBlocked("403")), new_run(clean_db))
    assert res["status"] == "degraded"
    with session_scope(clean_db) as s:
        src = s.get(Source, "fake")
        assert src.status == "degraded" and src.cursor == {"n": 1} and "blocked" in src.last_error


async def test_crashing_collector_does_not_raise(clean_db, cfg):
    res = await run_one(clean_db, cfg, DocumentBuilder(cfg, "s"), FakeCollector(exc=ValueError("boom")),
                        new_run(clean_db))
    assert res == {"status": "degraded", "error": "ValueError"}
