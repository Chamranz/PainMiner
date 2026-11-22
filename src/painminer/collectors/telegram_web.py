"""Public Telegram channels via the web preview (t.me/s/<channel>) and the public
discussion embed widget (t.me/<channel>/<post>?embed=1&discussion=1) for comments.

No login, no MTProto. Only channels listed in the approved file are collected.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog
import yaml
from pydantic import BaseModel, Field
from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode as Node

from painminer.collectors.base import Collector, CollectResult, RawItem, SourceConfig
from painminer.config import ROOT

log = structlog.get_logger(__name__)

TG_HANDLE_RE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})(?:/(\d+))?")
SERVICE_HANDLES = {"share", "joinchat", "addstickers", "proxy", "socks", "iv", "addemoji", "addlist", "boost", "c", "s"}


# ---------------------------------------------------------------- models
class TgPost(BaseModel):
    channel: str
    post_id: int
    published_at: datetime
    text: str
    views: str | None = None
    forwarded_from: str | None = None
    mentions: list[str] = Field(default_factory=list)


class TgChannelPage(BaseModel):
    handle: str
    title: str | None = None
    description: str | None = None
    subscribers: int | None = None
    posts: list[TgPost] = Field(default_factory=list)
    before: int | None = None  # pass as ?before= to get older posts


class TgComment(BaseModel):
    comment_id: int
    published_at: datetime
    text: str
    author_ref: str | None = None
    verified: bool = False  # official replies (channel admins/bots) are marked verified


class TgDiscussion(BaseModel):
    comments: list[TgComment] = Field(default_factory=list)
    comments_count: int | None = None
    available: bool = True


# ---------------------------------------------------------------- parsing
def _text(node: Node | None) -> str:
    if node is None:
        return ""
    html = node.html or ""
    html = re.sub(r"<br\s*/?>", "\n", html)
    # Emoji images carry the emoji char inside <b>; drop tags, keep text.
    text = HTMLParser(html).text(separator="")
    return re.sub(r"[ \t]+", " ", text).strip()


def parse_count(raw: str | None) -> int | None:
    if not raw:
        return None
    raw = raw.strip().replace(" ", "").replace(",", ".")
    mult = 1
    if raw[-1:] in "KkКк":
        mult, raw = 1_000, raw[:-1]
    elif raw[-1:] in "MmМм":
        mult, raw = 1_000_000, raw[:-1]
    try:
        return int(float(raw) * mult)
    except ValueError:
        return None


def extract_handles(text_or_html: str) -> list[str]:
    out = []
    for m in TG_HANDLE_RE.finditer(text_or_html):
        h = m.group(1).lower()
        if h not in SERVICE_HANDLES and h not in out:
            out.append(h)
    return out


def parse_channel_page(html: str, handle: str) -> TgChannelPage:
    tree = HTMLParser(html)
    page = TgChannelPage(handle=handle.lower())
    title = tree.css_first(".tgme_channel_info_header_title")
    page.title = _text(title) or None
    desc = tree.css_first(".tgme_channel_info_description")
    page.description = _text(desc) or None
    for counter in tree.css(".tgme_channel_info_counter"):
        ctype = _text(counter.css_first(".counter_type"))
        if ctype.startswith("subscriber") or ctype.startswith("подписчик"):
            page.subscribers = parse_count(_text(counter.css_first(".counter_value")))

    for msg in tree.css(".tgme_widget_message[data-post]"):
        data_post = msg.attributes.get("data-post") or ""
        if "/" not in data_post:
            continue
        ch, pid = data_post.rsplit("/", 1)
        if ch.lower() != page.handle or not pid.isdigit():
            continue
        time_node = msg.css_first(".tgme_widget_message_date time[datetime]") or msg.css_first("time[datetime]")
        if time_node is None:
            continue
        text_node = msg.css_first(".tgme_widget_message_text")
        fwd = msg.css_first(".tgme_widget_message_forwarded_from_name")
        fwd_handle = None
        if fwd is not None and fwd.attributes.get("href"):
            hs = extract_handles(fwd.attributes["href"])
            fwd_handle = hs[0] if hs else None
        mentions = extract_handles(text_node.html or "") if text_node is not None else []
        mentions += [m[1:].lower() for m in re.findall(r"@[A-Za-z][A-Za-z0-9_]{3,31}", _text(text_node))]
        page.posts.append(
            TgPost(
                channel=page.handle,
                post_id=int(pid),
                published_at=datetime.fromisoformat(time_node.attributes["datetime"]),
                text=_text(text_node),
                views=_text(msg.css_first(".tgme_widget_message_views")) or None,
                forwarded_from=fwd_handle,
                mentions=[m for m in dict.fromkeys(mentions) if m != page.handle],
            )
        )
    more = tree.css_first("a.tme_messages_more[data-before]") or tree.css_first("[data-before]")
    if more is not None and (more.attributes.get("data-before") or "").isdigit():
        page.before = int(more.attributes["data-before"])
    elif page.posts:
        page.before = min(p.post_id for p in page.posts)
    return page


def parse_discussion(html: str) -> TgDiscussion:
    tree = HTMLParser(html)
    disc = TgDiscussion()
    if tree.css_first(".tme_no_messages_found") is not None:
        disc.available = False
        return disc
    m = re.search(r'"comments_cnt":(\d+)', html)
    disc.comments_count = int(m.group(1)) if m else None
    for msg in tree.css(".tgme_widget_message[data-post-id], .tgme_widget_message[data-post]"):
        cid = msg.attributes.get("data-post-id") or ""
        if not cid.isdigit():
            # Some embed variants expose data-post="channel/<id>" instead.
            cid = (msg.attributes.get("data-post") or "").rsplit("/", 1)[-1]
        if not cid.isdigit():
            continue
        bubble = msg.css_first(".tgme_widget_message_bubble")
        if bubble is None:
            continue
        text_node = None
        for node in bubble.css(".js-message_text, .tgme_widget_message_text"):
            # skip quoted reply and reply template blocks
            parent_classes = ""
            p = node.parent
            while p is not None and p is not bubble:
                parent_classes += " " + (p.attributes.get("class") or "")
                p = p.parent
            if "js-reply_to" in parent_classes or "js-reply_tpl" in parent_classes:
                continue
            text_node = node
            break
        time_node = msg.css_first("time[datetime]")
        if text_node is None or time_node is None:
            continue
        # First author element in the bubble is the commenter (the quoted reply comes later).
        # Username link if present, else display name; used only for hashing, never stored.
        author_block = bubble.css_first(".tgme_widget_message_author")
        author = bubble.css_first(".tgme_widget_message_author_name")
        author_ref = None
        if author is not None:
            author_ref = author.attributes.get("href") or _text(author) or None
        disc.comments.append(
            TgComment(
                comment_id=int(cid),
                published_at=datetime.fromisoformat(time_node.attributes["datetime"]),
                text=_text(text_node),
                author_ref=author_ref,
                verified=author_block is not None and author_block.css_first(".verified-icon") is not None,
            )
        )
    return disc


# ---------------------------------------------------------------- collector
class TelegramWebConfig(SourceConfig):
    channels_file: str = "sources/telegram_approved.yaml"
    max_pages_per_channel: int = 5
    backfill_days: int = 30
    comments: bool = True
    comments_limit: int = 50
    comment_recheck_after_days: int = 2  # second (final) comments pass for each post
    max_items_per_run: int = 5000
    # Discussions are the expensive part (one request per post). Spread them over runs
    # instead of trying to fetch every post in a single nightly job.
    max_discussions_per_run: int = 50
    max_posts_per_run: int = 2000


def load_approved_channels(path: str) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        return []
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return [c for c in data.get("channels", []) if c.get("handle")]


class TelegramWebCollector(Collector):
    slug = "telegram_web"
    Config = TelegramWebConfig
    config: TelegramWebConfig

    async def fetch_channel_page(self, handle: str, before: int | None = None) -> TgChannelPage:
        url = f"https://t.me/s/{handle}" + (f"?before={before}" if before else "")
        resp = await self.http.get(url)
        return parse_channel_page(resp.text, handle)

    async def fetch_discussion(self, handle: str, post_id: int) -> TgDiscussion:
        url = f"https://t.me/{handle}/{post_id}?embed=1&discussion=1&comments_limit={self.config.comments_limit}"
        resp = await self.http.get(url)
        return parse_discussion(resp.text)

    async def collect(self, cursor: dict[str, Any] | None) -> CollectResult:
        cursor = dict(cursor or {})
        result = CollectResult(cursor=cursor)
        now = datetime.now(UTC)
        channels = load_approved_channels(self.config.channels_file)
        if not channels:
            result.warnings.append(f"no approved channels in {self.config.channels_file}")
            return result

        for ch in channels:
            handle = ch["handle"].lower()
            quota = ch.get("quota")
            state = dict(cursor.get(handle) or {"last_post_id": 0, "posts": {}})
            posts_state: dict[str, dict[str, Any]] = dict(state.get("posts") or {})
            new_posts: list[TgPost] = []
            before = None
            since = now - timedelta(days=self.config.backfill_days)
            for _ in range(self.config.max_pages_per_channel):
                page = await self.fetch_channel_page(handle, before)
                fresh = [p for p in page.posts if p.post_id > state["last_post_id"] and p.published_at >= since]
                new_posts += fresh
                oldest = min((p for p in page.posts), key=lambda p: p.post_id, default=None)
                if (not page.posts or oldest is None or oldest.post_id <= state["last_post_id"]
                        or oldest.published_at < since or page.before is None):
                    break
                before = page.before

            new_posts = sorted(new_posts, key=lambda p: p.post_id)[: self.config.max_posts_per_run]
            for post in new_posts:
                if post.text and len(result.items) < self.config.max_items_per_run:
                    result.items.append(RawItem(
                        external_id=f"{handle}/{post.post_id}",
                        url=f"https://t.me/{handle}/{post.post_id}",
                        published_at=post.published_at,
                        kind="post",
                        text=post.text,
                        author_ref=f"channel:{handle}",
                        author_type="channel",
                        quota_hint=quota,
                        meta={"channel": handle, "views": post.views, "forwarded_from": post.forwarded_from},
                    ))
                posts_state[str(post.post_id)] = {"ts": post.published_at.isoformat(), "last_comment_id": 0,
                                                  "passes": 0}
                state["last_post_id"] = max(state["last_post_id"], post.post_id)

            if self.config.comments and len(result.items) < self.config.max_items_per_run:
                await self._collect_comments(handle, quota, posts_state, now, result,
                                             limit=self.config.max_discussions_per_run)

            # forget posts whose comment window is closed
            state["posts"] = {k: v for k, v in posts_state.items() if v.get("passes", 0) < 2}
            cursor[handle] = state
            result.stats[f"{handle}.posts"] = len(new_posts)

        result.cursor = cursor
        return result

    async def _collect_comments(self, handle: str, quota: str | None, posts_state: dict[str, dict[str, Any]],
                                now: datetime, result: CollectResult, limit: int | None = None) -> None:
        recheck = timedelta(days=self.config.comment_recheck_after_days)
        # Newest posts first: complaints under fresh posts are the most valuable signal.
        due_posts = []
        for pid, st in posts_state.items():
            age = now - datetime.fromisoformat(st["ts"])
            due = st.get("passes", 0) == 0 or (st.get("passes", 0) == 1 and age >= recheck)
            if due and st.get("passes", 0) < 2:
                due_posts.append((int(pid), st))
        due_posts.sort(key=lambda item: item[0], reverse=True)
        if limit is not None:
            due_posts = due_posts[:limit]
        for pid, st in due_posts:
            if len(result.items) >= self.config.max_items_per_run:
                break
            disc = await self.fetch_discussion(handle, pid)
            st["passes"] = st.get("passes", 0) + 1
            if not disc.available:
                st["passes"] = 2
                continue
            for c in disc.comments:
                if c.comment_id <= st.get("last_comment_id", 0) or c.verified or not c.text:
                    continue
                result.items.append(RawItem(
                    external_id=f"{handle}/{pid}/c{c.comment_id}",
                    url=f"https://t.me/{handle}/{pid}?comment={c.comment_id}",
                    published_at=c.published_at,
                    kind="comment",
                    text=c.text,
                    author_ref=c.author_ref,
                    quota_hint=quota,
                    meta={"channel": handle, "post_id": int(pid), "comments_count": disc.comments_count},
                ))
            if disc.comments:
                st["last_comment_id"] = max(st.get("last_comment_id", 0), max(c.comment_id for c in disc.comments))
