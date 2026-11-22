from __future__ import annotations

import os
from pathlib import Path

import pytest

from painminer.config import ROOT, AppConfig, load_config

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def cfg() -> AppConfig:
    return load_config(ROOT / "config" / "painminer.yaml")


@pytest.fixture
def fixture_text():
    def read(rel: str) -> str:
        return (FIXTURES / rel).read_text(encoding="utf-8")

    return read


@pytest.fixture(scope="session")
def anonymizer(cfg):
    from painminer.anonymize import Anonymizer

    return Anonymizer(cfg.anonymize)


def _test_db_url() -> str | None:
    if url := os.environ.get("TEST_DATABASE_URL"):
        return url
    from painminer.config import get_settings

    s = get_settings()
    if not s.postgres_password.get_secret_value():
        return None
    return s.database_url.rsplit("/", 1)[0] + "/painminer_test"


@pytest.fixture(scope="session")
def db_engine():
    """Fresh schema in a dedicated test database; skipped when Postgres is unavailable."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import OperationalError

    url = _test_db_url()
    if not url:
        pytest.skip("no TEST_DATABASE_URL / POSTGRES_PASSWORD")
    admin_url = url.rsplit("/", 1)[0] + "/painminer"
    try:
        admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            if not c.execute(text("select 1 from pg_database where datname='painminer_test'")).scalar():
                c.execute(text("create database painminer_test"))
        admin.dispose()
    except OperationalError as e:
        pytest.skip(f"postgres unavailable: {e.__class__.__name__}")

    from painminer.db.models import Base

    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("create extension if not exists vector"))
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def clean_db(db_engine):
    from sqlalchemy import text

    tables = (
        "decisions, experiment_metrics, experiments, reports, pain_cards, cluster_members, pain_clusters, "
        "embeddings, calibration_runs, enrichment_cache, doc_labels, pain_signals, golden_labels, llm_calls, "
        "llm_cache, documents, sources, runs, tg_channels"
    )
    with db_engine.begin() as c:
        c.execute(text(f"truncate {tables} restart identity cascade"))
    return db_engine
