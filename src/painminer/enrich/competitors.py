"""Competitor provider with `none` / `csv` / `yandex_cloud` backends.

CSV fallback: `imports/competitors/*.csv` with columns
`query,name,url,price_rub,weakness` (optionally `source`, `confidence`).
`imports/competitors/auto.csv` is written by `painminer enrich-auto` and marked
`source=llm_estimate`; manual rows win when the same competitor is repeated.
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

from painminer.config import ROOT, AppConfig, CompetitorsConfig
from painminer.enrich.cache import cache_get, cache_put
from painminer.enrich.query import is_estimate_source, normalize_query, query_matches

log = structlog.get_logger(__name__)


@dataclass
class Competitor:
    name: str
    url: str = ""
    price_rub: int | None = None
    weakness: str = ""
    source: str = ""
    query: str = ""

    @property
    def estimated(self) -> bool:
        return is_estimate_source(self.source)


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

    def _files(self) -> list[Path]:
        base = Path(self.cfg.csv_dir)
        base = base if base.is_absolute() else ROOT / base
        return sorted(base.glob("*.csv"))

    @property
    def signature(self) -> str:
        parts = []
        for path in self._files():
            try:
                st = path.stat()
            except OSError:
                continue
            parts.append(f"{path.name}:{st.st_mtime_ns}:{st.st_size}")
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:12]

    def lookup(self, queries: list[str]) -> list[Competitor]:
        wanted = [q.strip() for q in queries if q and q.strip()]
        out: list[Competitor] = []
        seen: dict[str, Competitor] = {}
        for path in self._files():
            with open(path, newline="", encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    query = (row.get("query") or "").strip()
                    if not query:
                        continue
                    if wanted and not any(query_matches(query, w) for w in wanted):
                        continue
                    name = (row.get("name") or "").strip()
                    if not name:
                        continue
                    raw_price = (row.get("price_rub") or "").strip().replace(" ", "")
                    try:
                        price = int(float(raw_price)) if raw_price else None
                    except ValueError:
                        price = None
                    source = (row.get("source") or "csv").strip() or "csv"
                    item = Competitor(name=name, url=(row.get("url") or "").strip(), price_rub=price,
                                      weakness=(row.get("weakness") or "").strip(), source=source, query=query)
                    key = f"{normalize_query(query)}|{normalize_query(name)}"
                    previous = seen.get(key)
                    # A manual row must never be shadowed by an estimate.
                    if previous is not None and not is_estimate_source(previous.source):
                        continue
                    if previous is None:
                        out.append(item)
                    else:
                        out[out.index(previous)] = item
                    seen[key] = item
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
                                  weakness=str(item.get("weakness") or ""), source="api",
                                  query=str(item.get("query") or "")))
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
    signature = getattr(provider, "signature", "")
    cache_provider = f"competitors:{provider.name}" + (f":{signature}" if signature else "")
    key = "|".join(sorted(normalize_query(q) for q in queries))
    cached = cache_get(engine, cache_provider, key)
    if cached is not None and cached.get("items"):
        return [Competitor(**c) for c in cached.get("items", [])]
    items = provider.lookup(queries)
    # Do not cache "no competitors": a CSV edit must take effect on the next run.
    if items:
        cache_put(engine, cache_provider, key, {"items": [c.__dict__ for c in items]},
                  cfg.enrich.competitors.cache_ttl_days)
    return items
