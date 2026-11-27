"""Automatic enrichment: LLM estimates written to `imports/*/auto.csv`.

The owner does not fill CSVs by hand. This module asks the configured LLM for a
conservative Wordstat volume and a short list of existing solutions, writes them to
`auto.csv` with `source=llm_estimate`, and clears the enrichment cache.

Estimates are **not** measurements:
- manual rows in `queries.csv` are never overwritten;
- the scorer applies `scoring.estimate_discount` and marks the factor notes;
- `painminer enrich-auto --refresh` re-estimates, `enrich-status` shows the split.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy.engine import Engine

from painminer.config import ROOT, AppConfig
from painminer.enrich.query import is_estimate_source, lint_queries, normalize_query, short_query
from painminer.enrich.template import _read_rows, _write_rows, collect_queries, coverage_for_queries
from painminer.enrich.wordstat import get_provider as wordstat_provider
from painminer.llm import BudgetExhausted, LLMClient, LLMInvalidOutput, LLMUnavailable
from painminer.schemas import EnrichOut

log = structlog.get_logger(__name__)

AUTO_SOURCE = "llm_estimate"
AUTO_FILE = "auto.csv"
WORDSTAT_COLUMNS = ["query", "monthly_volume", "head_query", "source", "confidence", "basis"]
COMPETITOR_COLUMNS = ["query", "name", "url", "price_rub", "weakness", "source", "confidence"]


def csv_dir(value: str) -> Path:
    base = Path(value)
    return base if base.is_absolute() else ROOT / base


def auto_path(csv_dir_value: str, name: str = AUTO_FILE) -> Path:
    return csv_dir(csv_dir_value) / name


def _columns(rows: list[dict[str, str]], base: list[str]) -> list[str]:
    extra = [key for row in rows for key in row if key not in base]
    return base + list(dict.fromkeys(extra))


def merge_wordstat_estimates(path: Path, items: list[Any]) -> int:
    """Write estimates to auto.csv, never overwriting a manual row. Returns rows written."""
    rows = _read_rows(path)
    columns = _columns(rows, WORDSTAT_COLUMNS)
    index = {normalize_query(row.get("query") or ""): row for row in rows}
    manual_keys = set(index)  # rows that existed before this merge
    written = 0
    for item in items:
        if item.monthly_volume is None:
            continue
        targets = [(item.query, item.head_query or short_query(item.query))]
        head = normalize_query(item.head_query or "")
        if head and head != normalize_query(item.query):
            targets.append((item.head_query, item.head_query))
        for query, head_query in targets:
            key = normalize_query(query)
            row = index.get(key)
            if row is None:
                row = {c: "" for c in columns}
                row["query"] = query
                rows.append(row)
                index[key] = row
            elif key in manual_keys and not is_estimate_source(row.get("source")):
                continue  # manual data stays authoritative
            row.update({"monthly_volume": str(item.monthly_volume), "head_query": head_query or "",
                        "source": AUTO_SOURCE, "confidence": item.confidence, "basis": item.basis})
            written += 1
    _write_rows(path, columns, rows)
    return written


def merge_competitor_estimates(path: Path, items: list[Any]) -> int:
    rows = _read_rows(path)
    columns = _columns(rows, COMPETITOR_COLUMNS)
    index = {(normalize_query(r.get("query") or ""), normalize_query(r.get("name") or "")): r
             for r in rows if (r.get("name") or "").strip()}
    manual_keys = set(index)
    written = 0
    for item in items:
        key = (normalize_query(item.query), normalize_query(item.name))
        row = index.get(key)
        if row is None:
            row = {c: "" for c in columns}
            row.update({"query": item.query, "name": item.name})
            rows.append(row)
            index[key] = row
        elif key in manual_keys and not is_estimate_source(row.get("source")):
            continue
        row.update({"url": item.url, "price_rub": str(item.price_rub) if item.price_rub else "",
                    "weakness": item.weakness, "source": AUTO_SOURCE, "confidence": item.confidence})
        written += 1
    _write_rows(path, columns, rows)
    return written


def pending_queries(cfg: AppConfig, engine: Engine, *, refresh: bool = False) -> list[str]:
    """Queries that still have weak demand or no competitors."""
    queries, _ = lint_queries(collect_queries(engine))
    if refresh:
        return queries
    volumes = wordstat_provider(cfg.enrich.wordstat).lookup(queries)
    with_competitors = coverage_for_queries(csv_dir(cfg.enrich.competitors.csv_dir), "name", queries)
    return [q for q in queries
            if q not in with_competitors
            or (volumes[q].monthly_volume or 0) < cfg.scoring.min_demand_monthly]


@dataclass
class AutoEnrichStats:
    queries_total: int = 0
    queries_estimated: int = 0
    wordstat_rows: int = 0
    competitor_rows: int = 0
    cache_cleared: int = 0
    batches: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__


async def auto_enrich(cfg: AppConfig, engine: Engine, client: LLMClient | None, *,
                      limit: int = 20, refresh: bool = False, batch_size: int = 6,
                      run_id: int | None = None) -> AutoEnrichStats:
    """Estimate demand/competitors for weak queries and write `imports/*/auto.csv`."""
    from painminer.enrich.template import clear_enrichment_cache

    stats = AutoEnrichStats()
    all_queries = collect_queries(engine)
    stats.queries_total = len(all_queries)
    queries = pending_queries(cfg, engine, refresh=refresh)[:limit]
    if not queries:
        return stats
    if client is None:
        stats.errors.append("LLM client is not configured")
        return stats

    wordstat_items: list[Any] = []
    competitor_items: list[Any] = []
    for start in range(0, len(queries), batch_size):
        chunk = queries[start:start + batch_size]
        payload = {"queries": chunk, "min_demand_monthly": cfg.scoring.min_demand_monthly}
        try:
            result = await client.complete("enrich", payload, EnrichOut, run_id=run_id)
        except (BudgetExhausted, LLMInvalidOutput, LLMUnavailable) as e:
            stats.errors.append(f"{type(e).__name__}: {str(e)[:200]}")
            log.warning("enrich.auto_batch_failed", error=type(e).__name__)
            break
        stats.batches += 1
        # Only accept answers for queries we actually asked about.
        wanted = {normalize_query(q) for q in chunk}
        wordstat_items += [w for w in result.value.wordstat if normalize_query(w.query) in wanted]
        competitor_items += [c for c in result.value.competitors if normalize_query(c.query) in wanted]
    if not wordstat_items and not competitor_items:
        return stats

    stats.wordstat_rows = merge_wordstat_estimates(auto_path(cfg.enrich.wordstat.csv_dir), wordstat_items)
    stats.competitor_rows = merge_competitor_estimates(auto_path(cfg.enrich.competitors.csv_dir),
                                                       competitor_items)
    stats.queries_estimated = len({normalize_query(w.query) for w in wordstat_items})
    stats.cache_cleared = clear_enrichment_cache(engine)
    log.info("enrich.auto_done", **stats.as_dict())
    return stats


def run_auto_enrich(cfg: AppConfig, engine: Engine, *, limit: int = 20, refresh: bool = False,
                    run_id: int | None = None) -> AutoEnrichStats:
    """Synchronous entry point used by the CLI and the scheduler."""
    from painminer.pipeline.process import build_client

    async def go() -> AutoEnrichStats:
        client, _ = build_client(cfg, engine)
        try:
            return await auto_enrich(cfg, engine, client, limit=limit, refresh=refresh, run_id=run_id)
        finally:
            await client.aclose()

    return asyncio.run(go())
