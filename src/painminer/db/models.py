"""ORM models.

Privacy by construction: `documents` has no column for author names/handles. Only the
keyed hash (author_hash) and anonymized text are stored.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

EMBEDDING_DIM = 1024


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB}


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))  # collect | filter | weekly ...
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | ok | partial | failed
    config_hash: Mapped[str] = mapped_column(String(64))
    git_sha: Mapped[str | None] = mapped_column(String(40))
    prompt_versions: Mapped[dict[str, Any]] = mapped_column(default=dict)
    models: Mapped[dict[str, Any]] = mapped_column(default=dict)
    stats: Mapped[dict[str, Any]] = mapped_column(default=dict)


class Source(Base):
    __tablename__ = "sources"

    slug: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    ring: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="ok")  # ok | degraded | disabled
    cursor: Mapped[dict[str, Any]] = mapped_column(default=dict)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_documents_source_external"),
        Index("ix_documents_published", "published_at"),
        Index("ix_documents_quota_published", "quota", "published_at"),
        Index("ix_documents_text_hash", "text_hash"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source: Mapped[str] = mapped_column(ForeignKey("sources.slug"))
    external_id: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(32))
    url: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    author_hash: Mapped[str | None] = mapped_column(String(32), index=True)
    author_type: Mapped[str | None] = mapped_column(String(32))
    quota: Mapped[str] = mapped_column(String(8))  # core | explore
    title_anon: Mapped[str | None] = mapped_column(Text)
    text_anon: Mapped[str | None] = mapped_column(Text)  # NULL after TTL purge
    text_hash: Mapped[str] = mapped_column(String(64))  # sha256 of normalized anonymized text
    text_len: Mapped[int] = mapped_column(Integer)
    text_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lang: Mapped[str | None] = mapped_column(String(8))
    simhash: Mapped[int | None] = mapped_column(BigInteger)  # signed 64-bit SimHash of normalized text
    meta: Mapped[dict[str, Any]] = mapped_column(default=dict)


class TgChannel(Base):
    __tablename__ = "tg_channels"

    handle: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str | None] = mapped_column(Text)
    quota: Mapped[str] = mapped_column(String(8), default="core")
    status: Mapped[str] = mapped_column(String(16), default="candidate")  # candidate | approved | rejected
    subscribers: Mapped[int | None] = mapped_column(Integer)
    posts_14d: Mapped[int | None] = mapped_column(Integer)
    pain_share: Mapped[float | None] = mapped_column()
    reason: Mapped[str | None] = mapped_column(Text)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocLabel(Base):
    """Per-stage verdict on a document: prefilter | llm_filter."""

    __tablename__ = "doc_labels"
    __table_args__ = (UniqueConstraint("document_id", "stage", name="uq_doc_labels_doc_stage"),
                      Index("ix_doc_labels_stage_label", "stage", "label"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    stage: Mapped[str] = mapped_column(String(16))
    label: Mapped[str] = mapped_column(String(16))  # pass | reject | duplicate | pain | not_pain
    score: Mapped[float | None] = mapped_column(Float)
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)
    model: Mapped[str | None] = mapped_column(String(64))
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PainSignal(Base):
    """Structured pain extracted from one document (stage `extract`)."""

    __tablename__ = "pain_signals"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), unique=True)
    segment: Mapped[str] = mapped_column(String(32))
    author_type: Mapped[str | None] = mapped_column(String(32))
    job: Mapped[str | None] = mapped_column(Text)
    obstacles: Mapped[list[Any]] = mapped_column(default=list)
    workarounds: Mapped[list[Any]] = mapped_column(default=list)
    losses: Mapped[dict[str, Any]] = mapped_column(default=dict)
    price_mentions: Mapped[list[Any]] = mapped_column(default=list)
    tools: Mapped[list[Any]] = mapped_column(default=list)
    quote: Mapped[str | None] = mapped_column(Text)  # verbatim span of text_anon, <= 300 chars
    quote_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    summary: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(64))
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LLMCall(Base):
    """Ledger of every LLM call (including cache hits at zero cost)."""

    __tablename__ = "llm_calls"
    __table_args__ = (Index("ix_llm_calls_week_group", "budget_week", "budget_group"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    task: Mapped[str] = mapped_column(String(32))
    budget_group: Mapped[str] = mapped_column(String(32))
    budget_week: Mapped[str] = mapped_column(String(10))  # e.g. 2026-W47
    model: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str] = mapped_column(String(32))
    input_hash: Mapped[str] = mapped_column(String(64))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_rub: Mapped[float] = mapped_column(Float, default=0.0)
    cost_source: Mapped[str] = mapped_column(String(16), default="estimate")  # provider | estimate | cache
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    cached: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16))  # ok | invalid | error
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LLMCacheEntry(Base):
    __tablename__ = "llm_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    task: Mapped[str] = mapped_column(String(32))
    response: Mapped[dict[str, Any]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GoldenLabel(Base):
    """Owner-labelled ground truth. Rows with is_pain NULL are the labelling queue."""

    __tablename__ = "golden_labels"

    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    stratum: Mapped[str] = mapped_column(String(32))
    is_pain: Mapped[bool | None] = mapped_column(Boolean)
    segment: Mapped[str | None] = mapped_column(String(32))
    money_signal: Mapped[bool | None] = mapped_column(Boolean)
    notes: Mapped[str | None] = mapped_column(Text)
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    labeled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Embedding(Base):
    """Local embedding of one document. Never sent to an external provider."""

    __tablename__ = "embeddings"

    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True)
    model: Mapped[str] = mapped_column(String(64))
    dim: Mapped[int] = mapped_column(Integer)
    vector: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PainCluster(Base):
    """A candidate pain: similar documents grouped together."""

    __tablename__ = "pain_clusters"
    __table_args__ = (Index("ix_pain_clusters_status", "status"), Index("ix_pain_clusters_kind", "kind"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"))
    kind: Mapped[str] = mapped_column(String(32), default="pain")  # pain | freelance_demand
    title: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    segment: Mapped[str | None] = mapped_column(String(32))
    job: Mapped[str | None] = mapped_column(Text)
    quota: Mapped[str] = mapped_column(String(8), default="core")
    size: Mapped[int] = mapped_column(Integer, default=0)
    unique_authors: Mapped[int] = mapped_column(Integer, default=0)
    sources: Mapped[list[Any]] = mapped_column(default=list)
    first_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    centroid: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    score_total: Mapped[float] = mapped_column(Float, default=0.0)
    scores: Mapped[dict[str, Any]] = mapped_column(default=dict)
    evidence_ids: Mapped[list[Any]] = mapped_column(default=list)
    status: Mapped[str] = mapped_column(String(16), default="candidate")
    duplicate_of: Mapped[int | None] = mapped_column(BigInteger)
    meta: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ClusterMember(Base):
    __tablename__ = "cluster_members"
    __table_args__ = (UniqueConstraint("cluster_id", "document_id", name="uq_cluster_members_cluster_doc"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    cluster_id: Mapped[int] = mapped_column(ForeignKey("pain_clusters.id", ondelete="CASCADE"))
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    distance: Mapped[float] = mapped_column(Float, default=0.0)
    is_representative: Mapped[bool] = mapped_column(Boolean, default=False)


class PainCard(Base):
    """A scored, report-ready pain. `id` is the stable human-facing identifier."""

    __tablename__ = "pain_cards"
    __table_args__ = (Index("ix_pain_cards_status", "status"), Index("ix_pain_cards_quota", "quota"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # pain_2026_11_0042
    cluster_id: Mapped[int] = mapped_column(ForeignKey("pain_clusters.id", ondelete="CASCADE"), unique=True)
    title: Mapped[str] = mapped_column(Text)
    segment: Mapped[str | None] = mapped_column(String(32))
    quota: Mapped[str] = mapped_column(String(8), default="core")
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    total: Mapped[float] = mapped_column(Float, default=0.0)
    confidence: Mapped[str] = mapped_column(String(16), default="low")
    price_hypothesis_rub: Mapped[int | None] = mapped_column(Integer)
    mvp_hypothesis: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="proposed")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    week: Mapped[str] = mapped_column(String(10), unique=True)
    markdown: Mapped[str] = mapped_column(Text)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Decision(Base):
    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    pain_card_id: Mapped[str] = mapped_column(ForeignKey("pain_cards.id", ondelete="CASCADE"))
    decision: Mapped[str] = mapped_column(String(16))  # do | no | later
    reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Experiment(Base):
    """One launched farm service and its keep/kill lifecycle."""

    __tablename__ = "experiments"
    __table_args__ = (Index("ix_experiments_status", "status"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    pain_card_id: Mapped[str] = mapped_column(ForeignKey("pain_cards.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    service_url: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="planned")  # planned|running|kept|killed|paused
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    window_days: Mapped[int] = mapped_column(Integer, default=14)
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict)
    recommendation: Mapped[str | None] = mapped_column(String(32))  # keep|kill|watch|insufficient_data
    recommendation_reason: Mapped[str | None] = mapped_column(Text)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExperimentMetric(Base):
    __tablename__ = "experiment_metrics"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict)
    recommendation: Mapped[str | None] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(Text)


class CalibrationRun(Base):
    __tablename__ = "calibration_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    n_tests: Mapped[int] = mapped_column(Integer, default=0)
    old_weights: Mapped[dict[str, Any]] = mapped_column(default=dict)
    new_weights: Mapped[dict[str, Any]] = mapped_column(default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict)
    notes: Mapped[str | None] = mapped_column(Text)


class EnrichmentCache(Base):
    __tablename__ = "enrichment_cache"
    __table_args__ = (UniqueConstraint("provider", "key", name="uq_enrichment_provider_key"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32))
    key: Mapped[str] = mapped_column(String(256))
    payload: Mapped[dict[str, Any]] = mapped_column(default=dict)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
