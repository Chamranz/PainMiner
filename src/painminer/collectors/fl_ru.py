"""FL.ru public projects.

Discovery via the official projects sitemap (robots.txt allows /projects/ and lists the
sitemap; RSS is disallowed there). Each project page carries schema.org JSON-LD with the
title, description and budget. Customers are anonymous on the public page, so author_ref
is None and every order counts as a separate author.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from painminer.collectors._util import MSK, html_to_text, parse_sitemap, to_int_rub
from painminer.collectors.base import Collector, CollectResult, RawItem, SourceConfig
from painminer.collectors.http import FetchError, RobotsDisallowed, SourceBlocked

PROJECT_URL_RE = re.compile(r"^https://www\.fl\.ru/projects/(\d+)/[^?#]*$")
PUBLISHED_RE = re.compile(r"Опубликован\s+(\d{2})\.(\d{2})\.(\d{4})\s+в\s+(\d{2}):(\d{2})")


MAX_RESTRICTED_STREAK = 5


class FlRuConfig(SourceConfig):
    sitemap_url: str = "https://www.fl.ru/sitemap2/projects.xml"
    backfill_days: int = 3
    max_items_per_run: int = 300
    core_categories: list[str] = ["marketplace-management"]


def parse_fl_sitemap(xml: str) -> list[tuple[str, str, datetime]]:
    out = []
    for url, lastmod in parse_sitemap(xml):
        m = PROJECT_URL_RE.match(url)
        if m and lastmod:
            out.append((url, m.group(1), lastmod))
    return out


def parse_fl_project(page: str, url: str, core_categories: list[str] | None = None) -> RawItem | None:
    tree = LexborHTMLParser(page)
    product: dict[str, Any] | None = None
    for node in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text())
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Product":
            product = data
            break
    if not product or not product.get("name"):
        return None
    m = PROJECT_URL_RE.match(url)
    if not m:
        return None

    # Prefer the HTML description (keeps paragraphs); fall back to JSON-LD.
    desc_node = tree.css_first(f"#projectp{m.group(1)}")
    text = html_to_text(desc_node.html or "") if desc_node is not None else html_to_text(product.get("description", ""))

    pm = PUBLISHED_RE.search(page)
    if not pm:
        return None
    d, mo, y, hh, mi = map(int, pm.groups())
    published = datetime(y, mo, d, hh, mi, tzinfo=MSK)

    categories = [a.attributes.get("href", "") for a in tree.css('[itemtype="https://schema.org/BreadcrumbList"] a')]
    cat_slugs = [c.strip("/").split("/")[2:] for c in categories if c.startswith("/projects/category/")]
    flat = list(dict.fromkeys(s for parts in cat_slugs for s in parts))
    names = [n.text(strip=True) for n in tree.css('[itemtype="https://schema.org/BreadcrumbList"] [itemprop="name"]')]
    offers = product.get("offers") or {}
    price = to_int_rub(offers.get("price")) if isinstance(offers, dict) else None

    quota_hint = "core" if core_categories and any(c in flat for c in core_categories) else None
    return RawItem(
        external_id=m.group(1),
        url=url,
        published_at=published,
        kind="freelance_order",
        title=html_to_text(product["name"]),
        text=text,
        author_ref=None,
        author_type="customer",
        quota_hint=quota_hint,
        meta={"price_rub": price, "category_path": flat, "category_names": names[1:]},
    )


class FlRuCollector(Collector):
    slug = "fl_ru"
    Config = FlRuConfig
    config: FlRuConfig

    async def collect(self, cursor: dict[str, Any] | None) -> CollectResult:
        cursor = dict(cursor or {})
        result = CollectResult(cursor=cursor)
        since = (datetime.fromisoformat(cursor["last_lastmod"]) if cursor.get("last_lastmod")
                 else datetime.now(UTC) - timedelta(days=self.config.backfill_days))
        sitemap = await self.http.get(self.config.sitemap_url)
        entries = sorted((e for e in parse_fl_sitemap(sitemap.text) if e[2] > since), key=lambda e: e[2])
        result.stats["sitemap_new"] = len(entries)
        last = since
        restricted_streak = 0
        for url, _pid, lastmod in entries[: self.config.max_items_per_run]:
            try:
                resp = await self.http.get(url, ok_statuses=(200, 403, 404, 410))
            except RobotsDisallowed:
                result.stats["robots_skipped"] = result.stats.get("robots_skipped", 0) + 1
                last = max(last, lastmod)
                continue
            except FetchError as e:
                result.warnings.append(str(e))
                break  # keep cursor before the failure, retry next run
            last = max(last, lastmod)
            if resp.status_code == 403:
                # a single hidden/PRO-only item; many in a row means the site is refusing us
                restricted_streak += 1
                result.stats["restricted"] = result.stats.get("restricted", 0) + 1
                if restricted_streak >= MAX_RESTRICTED_STREAK:
                    raise SourceBlocked(f"{restricted_streak} consecutive 403 responses, last {url}")
                continue
            restricted_streak = 0
            if resp.status_code != 200 or str(resp.url).split("?")[0] != url:
                # removed/hidden projects 404 or redirect to the listing
                result.stats["gone"] = result.stats.get("gone", 0) + 1
                continue
            item = parse_fl_project(resp.text, url, self.config.core_categories)
            if item is None:
                result.stats["parse_failed"] = result.stats.get("parse_failed", 0) + 1
                result.warnings.append(f"parse_failed: {url}")
                continue
            result.items.append(item)
        cursor["last_lastmod"] = last.isoformat()
        result.cursor = cursor
        return result
