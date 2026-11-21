"""Kwork public project requests ("Биржа проектов").

robots.txt disallows listing pagination (`/*?page=`), so discovery goes through the
sitemap index (sitemap_wants_*.xml); each /projects/<id>/view page embeds a JSON
`window.stateData` with `wantData`. The customer id is used only for the author hash.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from painminer.collectors._util import (
    MSK,
    extract_js_object,
    html_to_text,
    parse_sitemap,
    parse_sitemap_index,
    to_int_rub,
)
from painminer.collectors.base import Collector, CollectResult, RawItem, SourceConfig
from painminer.collectors.http import FetchError, RobotsDisallowed, SourceBlocked

VIEW_URL_RE = re.compile(r"^https://kwork\.ru/projects/(\d+)/view$")


MAX_RESTRICTED_STREAK = 5


class KworkConfig(SourceConfig):
    sitemap_index_url: str = "https://kwork.ru/sitemap.xml"
    max_items_per_run: int = 300
    backfill_items: int = 150


def parse_kwork_sitemap_ids(xml: str) -> list[int]:
    ids = []
    for url, _ in parse_sitemap(xml):
        m = VIEW_URL_RE.match(url)
        if m:
            ids.append(int(m.group(1)))
    return sorted(set(ids))


def parse_kwork_view(page: str, url: str) -> RawItem | None:
    state = extract_js_object(page, "window.stateData=")
    want = (state or {}).get("wantData")
    if not isinstance(want, dict) or not want.get("id") or not want.get("name"):
        return None
    created = want.get("date_create")
    try:
        published = datetime.strptime(created, "%Y-%m-%d %H:%M:%S").replace(tzinfo=MSK)
    except (TypeError, ValueError):
        return None
    user = want.get("user") if isinstance(want.get("user"), dict) else {}
    author_ref = str(user.get("USERID") or user.get("username") or "") or None
    return RawItem(
        external_id=str(want["id"]),
        url=url,
        published_at=published,
        kind="freelance_order",
        title=html_to_text(want["name"]),
        text=html_to_text(want.get("description") or ""),
        author_ref=author_ref,
        author_type="customer",
        meta={
            "price_rub": to_int_rub(want.get("priceLimit")),
            "price_max_rub": to_int_rub(want.get("possiblePriceLimit")),
            "category_id": want.get("category_id"),
            "status": want.get("status"),
            "offers_count": want.get("kwork_count"),
        },
    )


class KworkCollector(Collector):
    slug = "kwork"
    Config = KworkConfig
    config: KworkConfig

    async def collect(self, cursor: dict[str, Any] | None) -> CollectResult:
        cursor = dict(cursor or {})
        result = CollectResult(cursor=cursor)
        index = await self.http.get(self.config.sitemap_index_url)
        ids: list[int] = []
        for sm in parse_sitemap_index(index.text):
            if "sitemap_wants" in sm:
                ids += parse_kwork_sitemap_ids((await self.http.get(sm)).text)
        ids = sorted(set(ids))
        max_id = int(cursor.get("max_id") or 0)
        new_ids = [i for i in ids if i > max_id] if max_id else ids[-self.config.backfill_items:]
        result.stats["sitemap_new"] = len(new_ids)
        done = max_id
        restricted_streak = 0
        for pid in new_ids[: self.config.max_items_per_run]:
            url = f"https://kwork.ru/projects/{pid}/view"
            try:
                resp = await self.http.get(url, ok_statuses=(200, 403, 404, 410))
            except RobotsDisallowed:
                done = pid
                continue
            except FetchError as e:
                result.warnings.append(str(e))
                break
            done = pid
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
            item = parse_kwork_view(resp.text, url)
            if item is None:
                result.stats["parse_failed"] = result.stats.get("parse_failed", 0) + 1
                result.warnings.append(f"parse_failed: {url}")
                continue
            result.items.append(item)
        cursor["max_id"] = done
        result.cursor = cursor
        return result
