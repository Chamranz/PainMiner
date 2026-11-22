"""Wordstat demand provider with `none` / `csv` / `yandex_cloud` backends.

The public Wordstat API is not guaranteed; CSV import is the reliable fallback:
`imports/wordstat/*.csv` with columns `query,monthly_volume` (optionally `region`).
"""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
import structlog
from sqlalchemy.engine import Engine

from painminer.config import ROOT, AppConfig, WordstatConfig
from painminer.enrich.cache import cache_get, cache_put

log = structlog.get_logger(__name__)


@dataclass
class WordstatResult:
    query: str
    monthly_volume: int | None
    provider: str
    source: str = ""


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

    def _rows(self) -> dict[str, int]:
        base = Path(self.cfg.csv_dir)
        base = base if base.is_absolute() else ROOT / base
        out: dict[str, int] = {}
        for path in sorted(base.glob("*.csv")):
            with open(path, newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    query = (row.get("query") or "").strip().lower()
                    raw = (row.get("monthly_volume") or "").strip().replace(" ", "")
                    if not query or not raw:
                        continue
                    try:
                        out[query] = int(float(raw))
                    except ValueError:
                        continue
        return out

    def lookup(self, queries: list[str]) -> dict[str, WordstatResult]:
        rows = self._rows()
        return {q: WordstatResult(q, rows.get(q.strip().lower()), self.name,
                                  "csv" if q.strip().lower() in rows else "not found in csv")
                for q in queries}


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
                found[str(item["query"]).lower()] = int(vol) if isinstance(vol, (int, float)) else None
        return {q: WordstatResult(q, found.get(q.lower()), self.name, "api") for q in queries}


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
    out: list[WordstatResult] = []
    missing: list[str] = []
    for q in queries:
        cached = cache_get(engine, f"wordstat:{provider.name}", q.lower())
        if cached is not None:
            out.append(WordstatResult(q, cached.get("monthly_volume"), provider.name, "cache"))
        else:
            missing.append(q)
    if missing:
        fresh = provider.lookup(missing)
        for q, result in fresh.items():
            cache_put(engine, f"wordstat:{provider.name}", q.lower(),
                      {"monthly_volume": result.monthly_volume, "source": result.source},
                      cfg.enrich.wordstat.cache_ttl_days)
            out.append(result)
    return out
