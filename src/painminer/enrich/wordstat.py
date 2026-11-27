"""Wordstat demand provider with `none` / `csv` / `yandex_cloud` backends.

The public Wordstat API is not guaranteed; CSV import is the reliable fallback:
`imports/wordstat/*.csv` with columns `query,monthly_volume` (optionally `region`,
`source`, `confidence`, `head_query`). `imports/wordstat/auto.csv` is written by
`painminer enrich-auto` and marked `source=llm_estimate`; manual rows win over it.
"""

from __future__ import annotations

import csv
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
import structlog
from sqlalchemy.engine import Engine

from painminer.config import ROOT, AppConfig, WordstatConfig
from painminer.enrich.cache import cache_get, cache_put
from painminer.enrich.query import is_estimate_source, normalize_query, query_matches

log = structlog.get_logger(__name__)


@dataclass
class WordstatResult:
    query: str
    monthly_volume: int | None
    provider: str
    source: str = ""

    @property
    def estimated(self) -> bool:
        return is_estimate_source(self.source)


class WordstatProvider(Protocol):
    name: str

    def lookup(self, queries: list[str]) -> dict[str, WordstatResult]: ...


class NoneProvider:
    name = "none"

    def lookup(self, queries: list[str]) -> dict[str, WordstatResult]:
        return {q: WordstatResult(q, None, self.name, "no provider configured") for q in queries}


class CsvProvider:
    name = "csv"

    def __init__(self, cfg: WordstatConfig):
        self.cfg = cfg

    def _files(self) -> list[Path]:
        base = Path(self.cfg.csv_dir)
        base = base if base.is_absolute() else ROOT / base
        return sorted(base.glob("*.csv"))

    @property
    def signature(self) -> str:
        """Content fingerprint of the CSV directory; invalidates stale cache entries."""
        parts = []
        for path in self._files():
            try:
                st = path.stat()
            except OSError:
                continue
            parts.append(f"{path.name}:{st.st_mtime_ns}:{st.st_size}")
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]

    def _rows(self) -> dict[str, tuple[int, str]]:
        """Normalised query -> (monthly volume, source). Later files override earlier ones."""
        out: dict[str, tuple[int, str]] = {}
        for path in self._files():
            with open(path, newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    query = normalize_query(row.get("query") or "")
                    raw = (row.get("monthly_volume") or "").strip().replace(" ", "")
                    if not query or not raw:
                        continue
                    try:
                        volume = int(float(raw))
                    except ValueError:
                        continue
                    source = (row.get("source") or "csv").strip() or "csv"
                    # A manual row must never be shadowed by an estimate from auto.csv.
                    if query in out and not is_estimate_source(out[query][1]):
                        continue
                    out[query] = (volume, source)
        return out

    @staticmethod
    def _best(rows: dict[str, tuple[int, str]], query: str) -> tuple[int, str] | None:
        key = normalize_query(query)
        candidates = [rows[key]] if key in rows else []
        candidates += [item for row_query, item in rows.items()
                       if row_query != key and query_matches(row_query, query)]
        if not candidates:
            return None
        # The factor is "demand for the pain", so take the strongest matching row.
        # On a tie a measured value beats an estimate.
        candidates.sort(key=lambda item: (-item[0], is_estimate_source(item[1])))
        return candidates[0]

    def lookup(self, queries: list[str]) -> dict[str, WordstatResult]:
        rows = self._rows()
        out: dict[str, WordstatResult] = {}
        for query in queries:
            hit = self._best(rows, query)
            if hit is None:
                out[query] = WordstatResult(query, None, self.name, "not found in csv")
            else:
                volume, source = hit
                out[query] = WordstatResult(query, volume, self.name, source)
        return out


class YandexCloudProvider:
    """Generic official-API adapter. Endpoint and credentials come from config/env.

    The exact Wordstat response shape may differ; the adapter accepts a list of
    `{"query": ..., "monthly_volume": ...}` objects and never fabricates values.
    """

    name = "yandex_cloud"

    def __init__(self, cfg: WordstatConfig):
        self.cfg = cfg
        self.api_key = os.environ.get(cfg.api_key_env, "")
        self.folder_id = os.environ.get(cfg.folder_id_env, "")

    @property
    def ready(self) -> bool:
        return bool(self.cfg.endpoint and self.api_key)

    def lookup(self, queries: list[str]) -> dict[str, WordstatResult]:
        if not self.ready:
            return NoneProvider().lookup(queries)
        try:
            with httpx.Client(timeout=20) as client:
                resp = client.post(self.cfg.endpoint, json={"queries": queries, "folderId": self.folder_id},
                                   headers={"Authorization": f"Api-Key {self.api_key}"})
                resp.raise_for_status()
                data = resp.json()
        except Exception as e:  # noqa: BLE001 - provider failure must not stop scoring
            log.warning("wordstat.provider_failed", error=type(e).__name__)
            return {q: WordstatResult(q, None, self.name, f"error:{type(e).__name__}") for q in queries}
        found = {}
        for item in data.get("results", []) if isinstance(data, dict) else []:
            if isinstance(item, dict) and item.get("query"):
                vol = item.get("monthly_volume")
                found[normalize_query(str(item["query"]))] = int(vol) if isinstance(vol, (int, float)) else None
        return {q: WordstatResult(q, found.get(normalize_query(q)), self.name, "api") for q in queries}


def get_provider(cfg: WordstatConfig) -> WordstatProvider:
    if cfg.provider == "csv":
        return CsvProvider(cfg)
    if cfg.provider == "yandex_cloud":
        return YandexCloudProvider(cfg)
    return NoneProvider()


def enrich_wordstat(engine: Engine, cfg: AppConfig, queries: list[str]) -> list[WordstatResult]:
    queries = list(dict.fromkeys(q.strip() for q in queries if q and q.strip()))[:20]
    if not queries:
        return []
    provider = get_provider(cfg.enrich.wordstat)
    signature = getattr(provider, "signature", "")
    cache_provider = f"wordstat:{provider.name}" + (f":{signature}" if signature else "")
    out: list[WordstatResult] = []
    missing: list[str] = []
    for q in queries:
        cached = cache_get(engine, cache_provider, normalize_query(q))
        if cached is not None and cached.get("monthly_volume") is not None:
            out.append(WordstatResult(q, cached.get("monthly_volume"), provider.name,
                                      str(cached.get("source") or "cache")))
        else:
            missing.append(q)
    if missing:
        fresh = provider.lookup(missing)
        for q, result in fresh.items():
            # Do not cache "not found": a CSV edit must take effect on the next run.
            if result.monthly_volume is not None:
                cache_put(engine, cache_provider, normalize_query(q),
                          {"monthly_volume": result.monthly_volume, "source": result.source},
                          cfg.enrich.wordstat.cache_ttl_days)
            out.append(result)
    return out
