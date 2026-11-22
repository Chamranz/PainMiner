"""Competitor provider with `none` / `csv` / `yandex_cloud` backends.

CSV fallback: `imports/competitors/*.csv` with columns
`query,name,url,price_rub,weakness`.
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

from painminer.config import ROOT, AppConfig, CompetitorsConfig
from painminer.enrich.cache import cache_get, cache_put

log = structlog.get_logger(__name__)


@dataclass
class Competitor:
    name: str
    url: str = ""
    price_rub: int | None = None
    weakness: str = ""
    source: str = ""


class CompetitorProvider(Protocol):
    name: str

    def lookup(self, queries: list[str]) -> list[Competitor]: ...


class NoneProvider:
    name = "none"

    def lookup(self, queries: list[str]) -> list[Competitor]:
        return []


class CsvProvider:
    name = "csv"

    def __init__(self, cfg: CompetitorsConfig):
        self.cfg = cfg

    def lookup(self, queries: list[str]) -> list[Competitor]:
        base = Path(self.cfg.csv_dir)
        base = base if base.is_absolute() else ROOT / base
        wanted = {q.strip().lower() for q in queries}
        out: list[Competitor] = []
        for path in sorted(base.glob("*.csv")):
            with open(path, newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    query = (row.get("query") or "").strip().lower()
                    if query and wanted and query not in wanted:
                        continue
                    name = (row.get("name") or "").strip()
                    if not name:
                        continue
                    raw_price = (row.get("price_rub") or "").strip().replace(" ", "")
                    try:
                        price = int(float(raw_price)) if raw_price else None
                    except ValueError:
                        price = None
                    out.append(Competitor(name=name, url=(row.get("url") or "").strip(), price_rub=price,
                                          weakness=(row.get("weakness") or "").strip(), source="csv"))
        return out


class YandexCloudProvider:
    name = "yandex_cloud"

    def __init__(self, cfg: CompetitorsConfig):
        self.cfg = cfg
        self.api_key = os.environ.get(cfg.api_key_env, "")
        self.folder_id = os.environ.get(cfg.folder_id_env, "")

    @property
    def ready(self) -> bool:
        return bool(self.cfg.endpoint and self.api_key)

    def lookup(self, queries: list[str]) -> list[Competitor]:
        if not self.ready:
            return []
        try:
            with httpx.Client(timeout=20) as client:
                resp = client.post(self.cfg.endpoint, json={"queries": queries, "folderId": self.folder_id},
                                   headers={"Authorization": f"Api-Key {self.api_key}"})
                resp.raise_for_status()
                data = resp.json()
        except Exception as e:  # noqa: BLE001
            log.warning("competitors.provider_failed", error=type(e).__name__)
            return []
        out = []
        for item in data.get("results", []) if isinstance(data, dict) else []:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            price = item.get("price_rub")
            out.append(Competitor(name=str(item["name"]), url=str(item.get("url") or ""),
                                  price_rub=int(price) if isinstance(price, (int, float)) else None,
                                  weakness=str(item.get("weakness") or ""), source="api"))
        return out


def get_provider(cfg: CompetitorsConfig) -> CompetitorProvider:
    if cfg.provider == "csv":
        return CsvProvider(cfg)
    if cfg.provider == "yandex_cloud":
        return YandexCloudProvider(cfg)
    return NoneProvider()


def enrich_competitors(engine: Engine, cfg: AppConfig, queries: list[str]) -> list[Competitor]:
    queries = list(dict.fromkeys(q.strip() for q in queries if q and q.strip()))[:20]
    if not queries:
        return []
    provider = get_provider(cfg.enrich.competitors)
    key = "|".join(sorted(q.lower() for q in queries))
    cached = cache_get(engine, f"competitors:{provider.name}", key)
    if cached is not None:
        return [Competitor(**c) for c in cached.get("items", [])]
    items = provider.lookup(queries)
    cache_put(engine, f"competitors:{provider.name}", key,
              {"items": [c.__dict__ for c in items]}, cfg.enrich.competitors.cache_ttl_days)
    return items
