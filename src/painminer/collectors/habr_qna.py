"""Habr Q&A (qna.habr.com) questions by tag.

robots.txt allows /tag and /q but disallows /search and /question/, so we walk the
per-tag question lists (/tag/<tag>/questions) and open each /q/<id> page.
Tags are split into core/explore groups in config.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser

from painminer.collectors._util import MSK, html_to_text
from painminer.collectors.base import Collector, CollectResult, RawItem, SourceConfig
from painminer.collectors.http import FetchError, RobotsDisallowed

BASE = "https://qna.habr.com"


class HabrTags(BaseModel):
    core: list[str] = Field(default_factory=list)
    explore: list[str] = Field(default_factory=list)


class HabrQnaConfig(SourceConfig):
    max_pages_per_tag: int = 1
    max_items_per_run: int = 150
    backfill_days: int = 365
    tags: HabrTags = Field(default_factory=HabrTags)


class QnaListEntry(BaseModel):
    question_id: int
    url: str
    published_at: datetime


def _parse_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=MSK)
    except ValueError:
        return None


def parse_qna_list(page: str) -> list[QnaListEntry]:
    tree = LexborHTMLParser(page)
    out = []
    for li in tree.css("li.content-list__item"):
        link = li.css_first("a.question__title-link")
        time_node = li.css_first("time.question__date_publish") or li.css_first("time[datetime]")
        if link is None or time_node is None:
            continue
        href = link.attributes.get("href") or ""
        qid = href.rstrip("/").rsplit("/", 1)[-1]
        dt = _parse_dt(time_node.attributes.get("datetime"))
        if qid.isdigit() and dt:
            out.append(QnaListEntry(question_id=int(qid), url=f"{BASE}/q/{qid}", published_at=dt))
    return out


def parse_qna_question(page: str, url: str) -> RawItem | None:
    tree = LexborHTMLParser(page)
    q = tree.css_first(".question_full")
    if q is None:
        return None
    title = q.css_first(".question__title")
    body = q.css_first(".question__text")
    time_node = q.css_first("time.question__date_publish") or q.css_first('[itemprop="dateCreated"]')
    dt = _parse_dt(time_node.attributes.get("datetime") if time_node else None)
    if title is None or dt is None:
        return None
    nick = q.css_first('.user-summary__nickname meta[itemprop="alternateName"]')
    tags = [n.attributes.get("data-tagname") for n in q.css(".question__tags [data-tagname]")]
    answers = len(tree.css(".answer_wrapper")) or len(tree.css(".answer__text"))
    return RawItem(
        external_id=url.rstrip("/").rsplit("/", 1)[-1],
        url=url,
        published_at=dt,
        kind="question",
        title=title.text(strip=True),
        text=html_to_text(body.html or "") if body is not None else "",
        author_ref=nick.attributes.get("content") if nick is not None else None,
        meta={"tags": [t for t in tags if t], "answers": answers},
    )


class HabrQnaCollector(Collector):
    slug = "habr_qna"
    Config = HabrQnaConfig
    config: HabrQnaConfig

    async def collect(self, cursor: dict[str, Any] | None) -> CollectResult:
        cursor = dict(cursor or {})
        result = CollectResult(cursor=cursor)
        default_since = datetime.now(UTC) - timedelta(days=self.config.backfill_days)
        groups = [("core", t) for t in self.config.tags.core] + [("explore", t) for t in self.config.tags.explore]
        seen: set[int] = set()
        budget = self.config.max_items_per_run
        for quota, tag in groups:
            since = datetime.fromisoformat(cursor[tag]) if cursor.get(tag) else default_since
            fresh: list[QnaListEntry] = []
            for page_no in range(1, self.config.max_pages_per_tag + 1):
                url = f"{BASE}/tag/{quote(tag)}/questions" + (f"?page={page_no}" if page_no > 1 else "")
                try:
                    resp = await self.http.get(url, ok_statuses=(200, 404))
                except FetchError as e:
                    result.warnings.append(f"{tag}: {e}")
                    break
                if resp.status_code == 404:
                    result.warnings.append(f"tag not found: {tag}")
                    break
                entries = parse_qna_list(resp.text)
                fresh += [e for e in entries if e.published_at > since]
                if not entries or min(e.published_at for e in entries) <= since:
                    break
            newest = since
            for entry in sorted(fresh, key=lambda e: e.published_at):
                if budget <= 0:
                    break
                if entry.question_id in seen:
                    newest = max(newest, entry.published_at)
                    continue
                try:
                    resp = await self.http.get(entry.url, ok_statuses=(200, 404, 410))
                except RobotsDisallowed:
                    newest = max(newest, entry.published_at)
                    continue
                except FetchError as e:
                    result.warnings.append(str(e))
                    break
                newest = max(newest, entry.published_at)
                seen.add(entry.question_id)
                if resp.status_code != 200:
                    continue
                item = parse_qna_question(resp.text, entry.url)
                if item is None:
                    result.stats["parse_failed"] = result.stats.get("parse_failed", 0) + 1
                    result.warnings.append(f"parse_failed: {entry.url}")
                    continue
                item.quota_hint = quota  # type: ignore[assignment]
                result.items.append(item)
                budget -= 1
            cursor[tag] = newest.isoformat()
            result.stats[f"tag.{tag}"] = len(fresh)
        result.cursor = cursor
        return result
