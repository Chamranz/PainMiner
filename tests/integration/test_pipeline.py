"""E2E: documents -> clusters -> score -> report-ready card -> BRIEF -> journal."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from painminer.cluster.embed import HashingEmbedder
from painminer.cluster.run import run_clustering
from painminer.db.models import Document, Experiment, PainCard, PainSignal, Source
from painminer.db.session import session_scope
from painminer.farm.journal import run_journal
from painminer.score.run import run_scoring
from painminer.spec.brief import generate_brief

pytestmark = pytest.mark.db

TEXT = ("WB выставил штраф за габариты, как оспорить и вернуть деньги? "
        "Каждый раз вручную считаю потери и пишу в поддержку.")
QUOTE = "WB выставил штраф за габариты"


def _seed(engine, n: int = 6) -> None:
    now = datetime.now(UTC)
    with session_scope(engine) as s:
        s.add(Source(slug="telegram_web", kind="TelegramWebCollector", cursor={}))
        s.flush()
        for i in range(n):
            doc = Document(
                source="telegram_web", external_id=f"wbsellerofficial/{i}", kind="comment",
                url=f"https://t.me/wbsellerofficial/{i}", published_at=now,
                quota="core", title_anon="Штраф WB", text_anon=TEXT, text_hash=f"hash-{i}",
                text_len=len(TEXT), text_expires_at=now + timedelta(days=180),
                author_hash=f"author-{i}", lang="ru",
            )
            s.add(doc)
            s.flush()
            s.add(PainSignal(
                document_id=doc.id, segment="seller_active", author_type="seller", job="оспорить штраф",
                obstacles=["штраф приходит без уведомления"], workarounds=["считаю вручную"],
                losses={"money_rub": 5000}, price_mentions=[{"value_rub": 5000, "context": "штраф"}],
                tools=[], quote=QUOTE, quote_verified=True, summary="Штраф за габариты",
            ))


def test_full_pipeline_to_brief_and_journal(clean_db, cfg, monkeypatch, tmp_path):
    _seed(clean_db, 6)
    monkeypatch.setattr("painminer.cluster.run.get_embedder",
                        lambda cluster_cfg: (HashingEmbedder(dim=cluster_cfg.embedding_dim), "test"))

    cluster_stats = asyncio.run(run_clustering(cfg, engine=clean_db, client=None, limit=100))
    assert cluster_stats["clusters"] >= 1
    assert cluster_stats["cards"] >= 1

    score_stats = run_scoring(cfg, engine=clean_db)
    assert score_stats["scored"] >= 1

    with session_scope(clean_db) as s:
        card = s.scalars(select(PainCard)).first()
        assert card is not None
        assert card.status == "scored"
        assert card.total > 0
        assert card.payload["evidence_check"]["ok"] is True
        pain_id = card.id

    monkeypatch.setenv("PAINMINER_BUSINESS_DIR", str(tmp_path))
    brief = generate_brief(cfg, clean_db, pain_id)
    assert brief["ok"], brief
    brief_path = tmp_path / brief["slug"] / "BRIEF.md"
    assert brief_path.exists()
    assert "## Контракт фермы" in brief_path.read_text(encoding="utf-8")

    with session_scope(clean_db) as s:
        experiment = s.scalars(select(Experiment)).one()
        assert experiment.status == "planned"

    journal = run_journal(cfg, engine=clean_db)
    assert journal["experiments"] == 1
    assert journal["insufficient_data"] == 1


def test_golden_progress_starts_empty(clean_db):
    from painminer.quality.golden import progress

    assert progress(clean_db) == {"total": 0, "labeled": 0, "remaining": 0, "pain": 0, "not_pain": 0,
                                  "prelabeled": 0}
