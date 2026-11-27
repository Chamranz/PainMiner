"""CSV templates and coverage checks for manual enrichment imports.

The CSV providers are the only offline source of demand/competition data. This module
turns the `search_queries` of existing pain cards into ready-to-fill CSV files and
reports how many queries already have data, without inventing values.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine

from painminer.config import ROOT, AppConfig
from painminer.db.models import EnrichmentCache, PainCard
from painminer.db.session import session_scope
from painminer.enrich.query import is_estimate_source, query_matches

WORDSTAT_COLUMNS = ["query", "monthly_volume"]
COMPETITOR_COLUMNS = ["query", "name", "url", "price_rub", "weakness"]


def collect_queries(engine: Engine) -> list[str]:
    """Unique `search_queries` across pain cards, preserving first-seen order."""
    with session_scope(engine) as s:
        payloads = list(s.scalars(select(PainCard.payload)))
    out: list[str] = []
    seen: set[str] = set()
    for payload in payloads:
        for raw in (payload or {}).get("search_queries") or []:
            query = str(raw).strip()
            if query and query.lower() not in seen:
                seen.add(query.lower())
                out.append(query)
    return out


def _read_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [dict(row) for row in csv.DictReader(f)]


def _write_rows(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def merge_wordstat_template(path: Path, queries: list[str]) -> tuple[int, int]:
    """Add missing queries to a Wordstat CSV. Existing rows and volumes are kept.

    Returns `(added, total)`.
    """
    rows = _read_rows(path)
    known = {(r.get("query") or "").strip().lower() for r in rows}
    added = 0
    for query in queries:
        if query.lower() in known:
            continue
        rows.append({"query": query, "monthly_volume": ""})
        known.add(query.lower())
        added += 1
    _write_rows(path, WORDSTAT_COLUMNS, rows)
    return added, len(rows)


def merge_competitors_template(path: Path, queries: list[str]) -> tuple[int, int]:
    """Add one empty competitor row per query that has none. Existing rows are kept.

    Returns `(added, total)`.
    """
    rows = _read_rows(path)
    known = {(r.get("query") or "").strip().lower() for r in rows}
    added = 0
    for query in queries:
        if query.lower() in known:
            continue
        rows.append({c: "" for c in COMPETITOR_COLUMNS} | {"query": query})
        known.add(query.lower())
        added += 1
    _write_rows(path, COMPETITOR_COLUMNS, rows)
    return added, len(rows)


def covered_queries(directory: Path, value_column: str, *, exclude: tuple[str, ...] = ()) -> set[str]:
    """Queries that have a value in any `*.csv` of the directory (providers read them all)."""
    out: set[str] = set()
    for path in sorted(directory.glob("*.csv")):
        if path.name in exclude:
            continue
        for row in _read_rows(path):
            query = (row.get("query") or "").strip().lower()
            if query and (row.get(value_column) or "").strip():
                out.add(query)
    return out


def coverage_for_queries(directory: Path, value_column: str, queries: list[str], *,
                         exclude: tuple[str, ...] = ()) -> set[str]:
    """Card queries answered by a CSV row, using short-phrase containment matching."""
    rows: list[dict[str, str]] = []
    for path in sorted(directory.glob("*.csv")):
        if path.name in exclude:
            continue
        rows += [r for r in _read_rows(path) if (r.get(value_column) or "").strip()]
    covered: set[str] = set()
    for query in queries:
        if any(query_matches(row.get("query") or "", query) for row in rows):
            covered.add(query)
    return covered


def split_estimates(directory: Path, value_column: str) -> dict[str, int]:
    """Count measured vs LLM-estimated rows in a CSV directory."""
    measured = estimated = 0
    for path in sorted(directory.glob("*.csv")):
        for row in _read_rows(path):
            if not (row.get(value_column) or "").strip():
                continue
            if is_estimate_source(row.get("source")):
                estimated += 1
            else:
                measured += 1
    return {"measured": measured, "estimated": estimated}


def _csv_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def _max_volume(directory: Path, queries: list[str]) -> dict[str, int]:
    rows = [row for path in sorted(directory.glob("*.csv")) for row in _read_rows(path)
            if (row.get("monthly_volume") or "").strip()]
    out: dict[str, int] = {}
    for query in queries:
        values: list[int] = []
        for row in rows:
            if not query_matches(row.get("query") or "", query):
                continue
            try:
                values.append(int(float((row.get("monthly_volume") or "").replace(" ", ""))))
            except ValueError:
                continue
        out[query] = max(values) if values else 0
    return out


def enrichment_coverage(cfg: AppConfig, engine: Engine) -> dict[str, Any]:
    """How many card queries have Wordstat volume and competitor rows in the CSVs."""
    queries = collect_queries(engine)
    wordstat_dir = _csv_path(cfg.enrich.wordstat.csv_dir)
    competitors_dir = _csv_path(cfg.enrich.competitors.csv_dir)
    wordstat = coverage_for_queries(wordstat_dir, "monthly_volume", queries)
    # auto.csv is written by the LLM: it is an estimate, not a measurement.
    measured = coverage_for_queries(wordstat_dir, "monthly_volume", queries, exclude=("auto.csv",))
    competitors = coverage_for_queries(competitors_dir, "name", queries)
    volumes = _max_volume(wordstat_dir, queries)
    weak = [q for q in queries if volumes.get(q, 0) < cfg.scoring.min_demand_monthly]
    return {
        "queries": len(queries),
        "wordstat_provider": cfg.enrich.wordstat.provider,
        "wordstat_with_volume": len(wordstat),
        "wordstat_measured_queries": len(measured),
        "wordstat_measured_share": round(len(measured) / len(queries), 3) if queries else 0.0,
        "wordstat_above_threshold": len(queries) - len(weak),
        "competitors_provider": cfg.enrich.competitors.provider,
        "queries_with_competitors": len(competitors),
        "wordstat_rows": split_estimates(wordstat_dir, "monthly_volume"),
        "competitor_rows": split_estimates(competitors_dir, "name"),
        "pending_queries": weak[:10],
        "wordstat_dir": str(wordstat_dir),
        "competitors_dir": str(competitors_dir),
    }


def clear_enrichment_cache(engine: Engine) -> int:
    """Drop cached provider answers, e.g. after filling the CSV files."""
    with session_scope(engine) as s:
        result = s.execute(delete(EnrichmentCache))
        return int(result.rowcount or 0)
