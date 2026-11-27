"""collect -> clean & anonymize -> store. Idempotent: (source, external_id) is unique."""

from __future__ import annotations

import hashlib
import re
import subprocess
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from painminer.anonymize import Anonymizer, author_hash
from painminer.collectors.base import Collector, QuotaClassifier, RawItem
from painminer.collectors.http import PoliteClient, SourceBlocked
from painminer.collectors.registry import COLLECTORS
from painminer.config import ROOT, AppConfig, get_settings
from painminer.db.models import Document, Run, Source
from painminer.db.session import get_engine, session_scope
from painminer.metrics import (
    COLLECT_DURATION,
    COLLECTOR_ERRORS,
    COLLECTOR_UP,
    HTTP_REQUESTS,
    ITEMS_COLLECTED,
    ITEMS_INSERTED,
)

log = structlog.get_logger(__name__)
CYRILLIC_RE = re.compile(r"[а-яё]", re.I)
LATIN_RE = re.compile(r"[a-z]", re.I)


def config_hash(cfg: AppConfig) -> str:
    return hashlib.sha256(cfg.model_dump_json().encode()).hexdigest()


def git_sha() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def normalize_for_hash(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def detect_lang(text: str) -> str:
    cyr, lat = len(CYRILLIC_RE.findall(text)), len(LATIN_RE.findall(text))
    if cyr + lat == 0:
        return "unk"
    return "ru" if cyr >= lat else "other"


class DocumentBuilder:
    """Turns RawItem into a DB row. The only place where raw text meets the anonymizer."""

    def __init__(self, cfg: AppConfig, salt: str, anonymizer: Anonymizer | None = None):
        self.cfg = cfg
        self.salt = salt
        self.anonymize = anonymizer or Anonymizer(cfg.anonymize)
        self.quota = QuotaClassifier(cfg.quota.core_keywords)

    def build(self, source: str, item: RawItem, run_id: int | None, now: datetime) -> dict[str, Any]:
        title = self.anonymize(item.title) if item.title else None
        text = self.anonymize(item.text)[: self.cfg.storage.max_text_chars]
        quota = item.quota_hint or self.quota(item.title, item.text)
        return {
            "source": source,
            "external_id": item.external_id[:128],
            "kind": item.kind,
            "url": item.url,
            "published_at": item.published_at,
            "collected_at": now,
            "run_id": run_id,
            "author_hash": author_hash(source, item.author_ref, self.salt),
            "author_type": item.author_type,
            "quota": quota,
            "title_anon": title,
            "text_anon": text,
            "text_hash": hashlib.sha256(normalize_for_hash(f"{title or ''}\n{text}").encode()).hexdigest(),
            "text_len": len(text),
            "text_expires_at": now + timedelta(days=self.cfg.storage.text_ttl_days),
            "lang": detect_lang(f"{title or ''} {text}"),
            "meta": item.meta,
        }


def store_items(engine: Engine, builder: DocumentBuilder, source: str, items: list[RawItem], run_id: int | None,
                cursor: dict[str, Any]) -> int:
    """Insert new documents and advance the cursor in one transaction."""
    now = datetime.now(UTC)
    rows = [builder.build(source, it, run_id, now) for it in items]
    inserted = 0
    with session_scope(engine) as s:
        for i in range(0, len(rows), 500):
            chunk = rows[i : i + 500]
            stmt = insert(Document).values(chunk).on_conflict_do_nothing(constraint="uq_documents_source_external")
            inserted += len(s.execute(stmt.returning(Document.id)).all())
        src = s.get(Source, source)
        src.cursor = cursor
        src.status = "ok"
        src.last_error = None
        src.last_success_at = now
    return inserted


async def run_one(engine: Engine, cfg: AppConfig, builder: DocumentBuilder, collector: Collector,
                  run_id: int) -> dict[str, Any]:
    slug = collector.slug
    with session_scope(engine) as s:
        src = s.get(Source, slug) or Source(slug=slug, kind=collector.__class__.__name__, cursor={})
        s.add(src)
        s.flush()
        cursor = dict(src.cursor or {})
    t0 = time.monotonic()
    # Without this line a cold backfill looks frozen: the first item is stored only
    # after the whole collector returns, which can take many minutes with throttling.
    log.info("collector.start", source=slug)
    try:
        result = await collector.collect(cursor)
    except SourceBlocked as e:
        return _mark_degraded(engine, slug, "blocked", str(e))
    except Exception as e:  # noqa: BLE001 - a broken collector must not stop the pipeline
        log.exception("collector.failed", source=slug)
        return _mark_degraded(engine, slug, type(e).__name__, str(e))
    finally:
        COLLECT_DURATION.labels(slug).observe(time.monotonic() - t0)
    inserted = store_items(engine, builder, slug, result.items, run_id, result.cursor)
    ITEMS_COLLECTED.labels(slug).inc(len(result.items))
    ITEMS_INSERTED.labels(slug).inc(inserted)
    COLLECTOR_UP.labels(slug).set(1)
    log.info("collector.done", source=slug, collected=len(result.items), inserted=inserted, stats=result.stats,
             warnings=result.warnings[:5])
    return {"status": "ok", "collected": len(result.items), "inserted": inserted, "warnings": len(result.warnings)}


def _mark_degraded(engine: Engine, slug: str, kind: str, message: str) -> dict[str, Any]:
    COLLECTOR_ERRORS.labels(slug, kind).inc()
    COLLECTOR_UP.labels(slug).set(0)
    with session_scope(engine) as s:
        src = s.get(Source, slug)
        src.status = "degraded"
        src.last_error = f"{kind}: {message}"[:2000]
    log.warning("collector.degraded", source=slug, kind=kind, error=message[:300])
    return {"status": "degraded", "error": kind}


async def run_collect(cfg: AppConfig, only: list[str] | None = None, engine: Engine | None = None,
                      http: PoliteClient | None = None) -> dict[str, dict[str, Any]]:
    engine = engine or get_engine()
    settings = get_settings()
    builder = DocumentBuilder(cfg, settings.author_hash_salt.get_secret_value())
    with session_scope(engine) as s:
        run = Run(kind="collect", config_hash=config_hash(cfg), git_sha=git_sha(), status="running")
        s.add(run)
        s.flush()
        run_id = run.id

    own_http = http is None
    if http is None:
        ua = cfg.http.user_agent + (f"; {settings.http_contact}" if settings.http_contact else "")
        http = PoliteClient(cfg.http, user_agent=ua,
                            telegram_proxy=settings.telegram_proxy.get_secret_value() or None)
    summary: dict[str, dict[str, Any]] = {}
    crashed: str | None = None
    selected = [slug for slug in cfg.sources if not only or slug in only]
    log.info("collect.start", sources=selected)
    try:
        for slug, raw in cfg.sources.items():
            if only and slug not in only:
                continue
            cls = COLLECTORS.get(slug)
            if cls is None:
                summary[slug] = {"status": "unknown_source"}
                continue
            collector = cls.from_raw_config(raw, http)
            if not collector.config.enabled:
                continue
            before = http.requests_made
            summary[slug] = await run_one(engine, cfg, builder, collector, run_id)
            HTTP_REQUESTS.labels(slug).inc(http.requests_made - before)
    except BaseException as e:
        crashed = f"{type(e).__name__}: {str(e)[:300]}"
        raise
    finally:
        if own_http:
            await http.aclose()
        statuses = {v.get("status") for v in summary.values()}
        status = "ok" if statuses <= {"ok"} else ("failed" if "ok" not in statuses else "partial")
        if crashed:
            status, summary["_error"] = "failed", {"status": "failed", "error": crashed}
        try:
            with session_scope(engine) as s:
                run = s.get(Run, run_id)
                run.finished_at = datetime.now(UTC)
                run.status = status
                run.stats = summary
        except Exception:  # noqa: BLE001 - DB may be the thing that failed
            log.exception("collect.run_status_not_saved", run_id=run_id)
    return summary


def count_documents(engine: Engine) -> int:
    with session_scope(engine) as s:
        return s.scalar(select(func.count(Document.id))) or 0
