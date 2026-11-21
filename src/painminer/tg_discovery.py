"""Telegram channel discovery for manual approval (sources/telegram_candidates.csv).

Snowball from seed channels through forwards and t.me mentions, probing each candidate via
its public web preview and scoring it with cheap heuristics. Nothing here is collected into
the database: the output is a CSV the owner reviews before channels enter regular collection.
"""

from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import structlog

from painminer.collectors.http import FetchError, PoliteClient, RobotsDisallowed, SourceBlocked
from painminer.collectors.telegram_web import parse_channel_page, parse_discussion

log = structlog.get_logger(__name__)

SELLER_RE = re.compile(
    r"селлер|продавц|поставщик|поставк|склад|фулфилмент|карточк|юнит|маржа|комисси|логистик|тариф|"
    r"штраф|блокир|оферт|маркировк|честн\w+ знак|\bfbo\b|\bfbs\b|выкуп|реклам\w* кабинет|личн\w+ кабинет|"
    r"wildberries|\bwb\b|\bвб\b|ozon|озон|маркетплейс|яндекс.?маркет|ип\b|самозанят|бизнес|клиент",
    re.I,
)
BUYER_RE = re.compile(
    r"скидк|промокод|находк|распродаж|артикул[:\s]*\d|цена[:\s]*\d+|₽\s*вместо|успей|"
    r"wildberries\.ru/catalog|ozon\.ru/(t|product)/|кешбэк|кэшбэк|за отзыв",
    re.I,
)
PAIN_RE = re.compile(
    r"\bпочему\b|не могу|не получается|не работает|проблем|помогите|подскажите|ошибк|штраф|заблокир|"
    r"задерж|не приход|списал|верните|ужас|невозможно|сколько стоит|ищу\b|как быть|что делать|"
    r"\?",
    re.I,
)
MARKETPLACE_RE = re.compile(
    r"wildberries|вайлдбер|\bwb\b|\bвб\b|ozon|озон|маркетплейс|яндекс.?маркет|селлер|фулфилмент|карточк\w* товар|"
    r"\bfbo\b|\bfbs\b|честн\w+ знак|маркировк|мегамаркет|lamoda|ламода",
    re.I,
)
ADS_RE = re.compile(r"#реклама|реклама\.?\s*(ооо|ип)|erid|рекламодатель", re.I)


@dataclass
class Candidate:
    handle: str
    url: str = ""
    title: str = ""
    subscribers: int | None = None
    posts_seen: int = 0
    posts_14d: int = 0
    last_post: str = ""
    seller_share: float = 0.0
    core_share: float = 0.0
    quota_guess: str = ""
    buyer_share: float = 0.0
    ads_share: float = 0.0
    pain_share_posts: float = 0.0
    comments_available: bool = False
    comments_sampled: int = 0
    pain_share_comments: float = 0.0
    depth: int = 0
    found_via: str = ""
    mentioned_by: int = 0
    status: str = "ok"
    verdict: str = ""
    reason: str = ""
    linked_from: list[str] = field(default_factory=list)


def _share(regex: re.Pattern[str], texts: list[str]) -> float:
    texts = [t for t in texts if t]
    return round(sum(bool(regex.search(t)) for t in texts) / len(texts), 2) if texts else 0.0


def judge(c: Candidate) -> tuple[str, str]:
    """Heuristic verdict; the final decision is always the owner's."""
    if c.status != "ok":
        return "reject", c.status
    if c.posts_seen == 0:
        return "reject", "нет публичных постов"
    if c.posts_14d == 0:
        return "reject", "нет постов за 14 дней"
    if c.buyer_share >= 0.4:
        return "reject", "похоже на канал для покупателей (скидки/находки)"
    if c.seller_share < 0.25:
        return "reject", "мало постов про продажи/бизнес"
    if c.ads_share >= 0.5:
        return "maybe", "много рекламы"
    reasons = [f"{int(c.seller_share * 100)}% постов про продажи"]
    if c.comments_available:
        reasons.append(f"открыты комментарии, {int(c.pain_share_comments * 100)}% с маркерами проблем")
    score_ok = c.comments_available and c.pain_share_comments >= 0.3 or c.pain_share_posts >= 0.3
    return ("recommend" if score_ok else "maybe"), "; ".join(reasons)


async def probe(http: PoliteClient, handle: str, comment_posts: int = 2) -> tuple[Candidate, list[str]]:
    c = Candidate(handle=handle, url=f"https://t.me/s/{handle}")
    try:
        resp = await http.get(f"https://t.me/s/{handle}")
    except (FetchError, SourceBlocked, RobotsDisallowed) as e:
        c.status = f"ошибка загрузки: {type(e).__name__}"
        return c, []
    if "/s/" not in str(resp.url):  # no web preview -> redirected to the plain profile page
        c.status = "нет веб-превью (закрытый/не канал)"
        return c, []
    page = parse_channel_page(resp.text, handle)
    now = datetime.now(UTC)
    texts = [p.text for p in page.posts]
    c.title = page.title or ""
    c.subscribers = page.subscribers
    c.posts_seen = len(page.posts)
    c.posts_14d = sum(p.published_at >= now - timedelta(days=14) for p in page.posts)
    c.last_post = max((p.published_at for p in page.posts), default=None).isoformat() if page.posts else ""
    c.seller_share = _share(SELLER_RE, texts + [page.description or ""])
    c.buyer_share = _share(BUYER_RE, texts)
    c.core_share = _share(MARKETPLACE_RE, texts)
    c.quota_guess = "core" if c.core_share >= 0.3 else "explore"
    c.ads_share = _share(ADS_RE, texts)
    c.pain_share_posts = _share(PAIN_RE, texts)

    comments: list[str] = []
    for post in sorted(page.posts, key=lambda p: p.post_id, reverse=True)[1 : 1 + comment_posts]:
        try:
            r = await http.get(f"https://t.me/{handle}/{post.post_id}?embed=1&discussion=1&comments_limit=30")
        except (FetchError, SourceBlocked, RobotsDisallowed):
            break
        disc = parse_discussion(r.text)
        if disc.available:
            c.comments_available = True
            comments += [cm.text for cm in disc.comments if not cm.verified]
    c.comments_sampled = len(comments)
    c.pain_share_comments = _share(PAIN_RE, comments)

    linked = []
    for p in page.posts:
        linked += ([p.forwarded_from] if p.forwarded_from else []) + p.mentions
    return c, [h for h in linked if h and h != handle]


async def discover(http: PoliteClient, seeds: list[str], *, max_depth: int = 2, max_probes: int = 150,
                   expand_per_level: int = 40) -> list[Candidate]:
    seen: dict[str, Candidate] = {}
    mentions: dict[str, set[str]] = defaultdict(set)
    frontier = [(s.lower(), 0, "seed") for s in seeds]
    while frontier and len(seen) < max_probes:
        next_level: Counter[str] = Counter()
        for handle, depth, via in frontier:
            if handle in seen or len(seen) >= max_probes:
                continue
            cand, linked = await probe(http, handle)
            cand.depth, cand.found_via = depth, via
            seen[handle] = cand
            log.info("tg.probe", handle=handle, depth=depth, status=cand.status, seller=cand.seller_share)
            # Only expand through channels that look like seller/business channels.
            if cand.status == "ok" and cand.seller_share >= 0.25 and cand.buyer_share < 0.4:
                for h in set(linked):
                    mentions[h].add(handle)
                    if h not in seen:
                        next_level[h] += 1
        depth = frontier[0][1] + 1
        if depth > max_depth:
            break
        frontier = [(h, depth, ",".join(sorted(mentions[h]))[:120])
                    for h, _ in next_level.most_common(expand_per_level)]

    for h, c in seen.items():
        c.mentioned_by = len(mentions.get(h, ()))
        c.linked_from = sorted(mentions.get(h, ()))
        c.verdict, c.reason = judge(c)
    order = {"recommend": 0, "maybe": 1, "reject": 2}
    return sorted(seen.values(), key=lambda c: (order[c.verdict], -(c.pain_share_comments + c.pain_share_posts),
                                                -(c.subscribers or 0)))


CSV_FIELDS = ["verdict", "quota_guess", "handle", "url", "title", "subscribers", "posts_14d", "last_post",
              "seller_share", "core_share",
              "buyer_share", "ads_share", "pain_share_posts", "comments_available", "comments_sampled",
              "pain_share_comments", "depth", "found_via", "mentioned_by", "reason", "status"]


def write_csv(cands: list[Candidate], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        for c in cands:
            w.writerow(asdict(c))
