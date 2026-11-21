from __future__ import annotations

import html as html_lib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")
LOC_RE = re.compile(r"<url>\s*<loc>([^<]+)</loc>(?:\s*<lastmod>([^<]+)</lastmod>)?", re.S)
SITEMAP_LOC_RE = re.compile(r"<sitemap>\s*<loc>([^<]+)</loc>", re.S)


def parse_sitemap(xml: str) -> list[tuple[str, datetime | None]]:
    out = []
    for loc, lastmod in LOC_RE.findall(xml):
        out.append((html_lib.unescape(loc.strip()), datetime.fromisoformat(lastmod.strip()) if lastmod else None))
    return out


def parse_sitemap_index(xml: str) -> list[str]:
    return [html_lib.unescape(x.strip()) for x in SITEMAP_LOC_RE.findall(xml)]


def html_to_text(fragment: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>|</li>|</div>", "\n", fragment, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s).replace("\r", "").replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    return "\n".join(line.strip() for line in s.split("\n")).strip()


def extract_js_object(page: str, marker: str) -> dict | None:
    """Decode the JSON object literal that follows `marker` (e.g. 'window.stateData=')."""
    i = page.find(marker)
    if i < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(page[i + len(marker):].lstrip())
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def to_int_rub(value) -> int | None:
    try:
        v = int(float(str(value).replace(" ", "").replace(",", ".")))
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None
