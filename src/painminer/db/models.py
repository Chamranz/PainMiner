"""ORM models.

Privacy by construction: `documents` has no column for author names/handles. Only the
keyed hash (author_hash) and anonymized text are stored.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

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
