"""Pre-labelling helpers: marker parsing, import validation, review queue."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import insert, select

from painminer.quality.golden import (
    apply_corrections,
    apply_prelabels,
    defer_prelabel,
    is_prelabel,
    next_prelabeled,
    pending_items,
    prelabel_reason,
    progress,
    save_label,
)


def test_prelabel_notes_helpers() -> None:
    assert not is_prelabel(None)
    assert not is_prelabel("")
    assert not is_prelabel("ручная заметка")
    assert is_prelabel("prelabel|сегмент по тексту")
    assert prelabel_reason("prelabel|сегмент по тексту") == "сегмент по тексту"
    assert prelabel_reason("ручная заметка") == ""
    assert prelabel_reason(None) == ""


def _seed(engine) -> int:
    from painminer.db.models import Document, GoldenLabel, Source

    with engine.begin() as c:
        c.execute(insert(Source).values(slug="kwork", kind="test", cursor={}))
        c.execute(insert(Document).values(
            source="kwork", external_id="1", kind="freelance_order",
            url="https://kwork.ru/projects/1/view", published_at=datetime.now(UTC), quota="core",
            title_anon="Нужен парсер отчётов", text_anon="Каждый день выгружаю отчёт руками, теряю 2 часа",
            text_hash="h1", text_len=54, text_expires_at=datetime.now(UTC), lang="ru", meta={}))
        doc_id = int(c.execute(select(Document.id)).scalar_one())
        c.execute(insert(GoldenLabel).values(document_id=doc_id, stratum="random"))
    return doc_id


def test_pending_items_excludes_labelled(clean_db) -> None:
    doc_id = _seed(clean_db)
    assert [i["document_id"] for i in pending_items(clean_db)] == [doc_id]
    apply_prelabels(clean_db, [{"document_id": doc_id, "is_pain": False}])
    assert pending_items(clean_db) == []


def test_apply_prelabels_validates_and_is_idempotent(clean_db) -> None:
    doc_id = _seed(clean_db)

    assert apply_prelabels(clean_db, [{"document_id": doc_id, "is_pain": "yes"}]) == {
        "applied": 0, "skipped": 0, "invalid": 1}
    assert apply_prelabels(clean_db, [
        {"document_id": doc_id, "is_pain": True, "segment": "nope"}]) == {
        "applied": 0, "skipped": 0, "invalid": 1}
    assert apply_prelabels(clean_db, [{"document_id": doc_id, "is_pain": True, "money": "y"}]) == {
        "applied": 0, "skipped": 0, "invalid": 1}
    assert apply_prelabels(clean_db, [{"document_id": 10 ** 9, "is_pain": True}]) == {
        "applied": 0, "skipped": 1, "invalid": 0}

    stats = apply_prelabels(clean_db, [{
        "document_id": doc_id, "is_pain": True, "segment": "seller_active", "money": True,
        "reason": "ручная выгрузка отчётов каждый день"}])
    assert stats == {"applied": 1, "skipped": 0, "invalid": 0}

    # A second import must not overwrite an already labelled document.
    assert apply_prelabels(clean_db, [{"document_id": doc_id, "is_pain": False}]) == {
        "applied": 0, "skipped": 1, "invalid": 0}


def test_prelabel_queue_and_review(clean_db) -> None:
    doc_id = _seed(clean_db)
    apply_prelabels(clean_db, [{
        "document_id": doc_id, "is_pain": True, "segment": "other_b2b", "money": False,
        "reason": "СПОРНО: сегмент между 4 и 5"}])

    stats = progress(clean_db)
    assert stats["labeled"] == 1
    assert stats["prelabeled"] == 1

    item = next_prelabeled(clean_db)
    assert item is not None
    g, d = item
    assert g.document_id == doc_id and d.id == doc_id
    assert prelabel_reason(g.notes) == "СПОРНО: сегмент между 4 и 5"

    # `s` in review defers the item without dropping the pre-label.
    defer_prelabel(clean_db, doc_id)
    assert next_prelabeled(clean_db) is not None

    # Accepting the label clears the marker, so it leaves the review queue.
    save_label(clean_db, doc_id, is_pain=True, segment="other_b2b", money=False,
               notes="сегмент 5: услуга, не онлайн-товары")
    assert next_prelabeled(clean_db) is None
    assert progress(clean_db)["prelabeled"] == 0


def test_apply_corrections_keeps_omitted_fields(clean_db) -> None:
    doc_id = _seed(clean_db)
    save_label(clean_db, doc_id, is_pain=True, segment="seller_active", money=True, notes="старая заметка")

    # Only the pain flag changes; segment, money and notes stay as they were.
    assert apply_corrections(clean_db, [{"document_id": doc_id, "is_pain": False}])["updated"] == 1
    item = next_prelabeled(clean_db)
    assert item is None
    assert progress(clean_db)["pain"] == 0

    # A correction back to pain without a segment falls back to `unknown`, never to a stale one.
    apply_corrections(clean_db, [{"document_id": doc_id, "is_pain": True, "reason": "правило"}])
    stats = progress(clean_db)
    assert stats["pain"] == 1


def test_apply_corrections_validates_values(clean_db) -> None:
    doc_id = _seed(clean_db)
    save_label(clean_db, doc_id, is_pain=True, segment="other_b2b", money=False, notes=None)
    assert apply_corrections(clean_db, [{"document_id": doc_id, "is_pain": "yes"}])["invalid"] == 1
    assert apply_corrections(clean_db, [{"document_id": doc_id, "is_pain": True, "segment": "nope"}])["invalid"] == 1
    assert apply_corrections(clean_db, [{"document_id": 10 ** 9, "is_pain": True}])["skipped"] == 1
