"""Collector orchestration on mocked HTTP: incremental cursors, gone pages, comment passes."""

import re
from datetime import UTC, datetime, timedelta

import httpx
import respx
import yaml

from painminer.collectors.fl_ru import FlRuCollector, FlRuConfig
from painminer.collectors.http import PoliteClient
from painminer.collectors.kwork import KworkCollector, KworkConfig
from painminer.collectors.telegram_web import TelegramWebCollector, TelegramWebConfig
from painminer.config import HttpConfig


async def _nosleep(_):
    return None


def http():
    return PoliteClient(HttpConfig(default_min_interval_s=0, backoff_base_s=0), sleep=_nosleep)


def fl_sitemap(entries):
    body = "".join(f"<url><loc>{u}</loc><lastmod>{m}</lastmod></url>" for u, m in entries)
    return f'<?xml version="1.0"?><urlset>{body}</urlset>'


@respx.mock
async def test_fl_incremental_cursor(fixture_text):
    respx.get("https://www.fl.ru/robots.txt").respond(200, text="User-agent: *\nDisallow: */rss/*\n")
    now = datetime.now(UTC)
    u1 = "https://www.fl.ru/projects/5527778/a.html"
    u2 = "https://www.fl.ru/projects/5527779/b.html"
    sm = respx.get("https://www.fl.ru/sitemap2/projects.xml")
    sm.respond(200, text=fl_sitemap([(u1, (now - timedelta(hours=2)).isoformat()),
                                     (u2, (now - timedelta(hours=1)).isoformat())]))
    page = fixture_text("fl_ru/project.html")
    respx.get(u1).respond(200, text=page)
    respx.get(u2).respond(404)

    async with http() as h:
        col = FlRuCollector(FlRuConfig(backfill_days=1), h)
        r1 = await col.collect(None)
        assert [i.external_id for i in r1.items] == ["5527778"]
        assert r1.stats["gone"] == 1
        # second run: nothing newer than cursor -> no page fetches
        r2 = await col.collect(r1.cursor)
        assert r2.items == [] and r2.stats["sitemap_new"] == 0


@respx.mock
async def test_kwork_backfill_then_only_new_ids(fixture_text):
    respx.get("https://kwork.ru/robots.txt").respond(200, text="User-agent: *\nDisallow: /*?page=\n")
    respx.get("https://kwork.ru/sitemap.xml").respond(
        200, text="<sitemapindex><sitemap><loc>https://kwork.ru/sitemap/market_ru/sitemap_wants_1.xml</loc></sitemap>"
                  "<sitemap><loc>https://kwork.ru/sitemap/market_ru/sitemap_user_1.xml</loc></sitemap></sitemapindex>")
    wants = respx.get("https://kwork.ru/sitemap/market_ru/sitemap_wants_1.xml")
    ids = [100, 101, 102]
    wants.mock(side_effect=lambda req: httpx.Response(200, text="<urlset>" + "".join(
        f"<url><loc>https://kwork.ru/projects/{i}/view</loc></url>" for i in ids) + "</urlset>"))
    view = fixture_text("kwork/view.html")
    respx.get(url__regex=r"https://kwork\.ru/projects/\d+/view").mock(
        side_effect=lambda req: httpx.Response(200, text=view.replace("3271352", req.url.path.split("/")[2])))

    async with http() as h:
        col = KworkCollector(KworkConfig(backfill_items=2), h)
        r1 = await col.collect(None)
        assert [i.external_id for i in r1.items] == ["101", "102"]
        assert r1.cursor["max_id"] == 102
        ids.append(103)
        r2 = await col.collect(r1.cursor)
        assert [i.external_id for i in r2.items] == ["103"]


@respx.mock
async def test_kwork_removed_project_redirect_is_gone(fixture_text):
    respx.get("https://kwork.ru/robots.txt").respond(404)
    respx.get("https://kwork.ru/sitemap.xml").respond(
        200, text="<sitemapindex><sitemap><loc>https://kwork.ru/sm/sitemap_wants_1.xml</loc></sitemap></sitemapindex>")
    respx.get("https://kwork.ru/sm/sitemap_wants_1.xml").respond(
        200, text="<urlset><url><loc>https://kwork.ru/projects/5/view</loc></url></urlset>")
    respx.get("https://kwork.ru/projects/5/view").respond(302, headers={"Location": "https://kwork.ru/projects"})
    respx.get("https://kwork.ru/projects").respond(200, text="<html>list</html>")
    async with http() as h:
        r = await KworkCollector(KworkConfig(), h).collect(None)
    assert r.items == [] and r.stats["gone"] == 1 and "parse_failed" not in r.stats


@respx.mock
async def test_telegram_posts_and_two_comment_passes(tmp_path, fixture_text, monkeypatch):
    channels = tmp_path / "approved.yaml"
    channels.write_text(yaml.safe_dump({"channels": [{"handle": "wbsellerofficial", "quota": "core"}]}))
    respx.get("https://t.me/robots.txt").respond(404)

    page = fixture_text("telegram/channel.html")
    # make posts recent so they pass the backfill window
    recent = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
    page = re.sub(r'datetime="[^"]+"', f'datetime="{recent}"', page)
    respx.get("https://t.me/s/wbsellerofficial").respond(200, text=page)
    respx.get(url__regex=r"https://t\.me/s/wbsellerofficial\?before=\d+").respond(200, text="<html></html>")
    disc = respx.get(url__regex=r"https://t\.me/wbsellerofficial/\d+\?embed=1.*")
    disc.respond(200, text=fixture_text("telegram/discussion.html"))

    async with http() as h:
        col = TelegramWebCollector(TelegramWebConfig(channels_file=str(channels)), h)
        r1 = await col.collect(None)
        posts = [i for i in r1.items if i.kind == "post"]
        comments = [i for i in r1.items if i.kind == "comment"]
        assert {p.external_id for p in posts} <= {f"wbsellerofficial/{n}" for n in range(6921, 6925)}
        assert comments and all(c.author_ref and "test_user" in c.author_ref for c in comments)  # verified skipped
        assert all(c.quota_hint == "core" for c in r1.items)
        st = r1.cursor["wbsellerofficial"]
        assert st["last_post_id"] == 6924 and all(v["passes"] == 1 for v in st["posts"].values())

        # second run right away: no new posts, comment recheck not yet due
        calls = disc.call_count
        r2 = await col.collect(r1.cursor)
        assert r2.items == [] and disc.call_count == calls

        # pretend 3 days passed -> final pass; already-seen comments are not duplicated
        for v in r1.cursor["wbsellerofficial"]["posts"].values():
            v["ts"] = (datetime.now(UTC) - timedelta(days=3)).isoformat()
        r3 = await col.collect(r1.cursor)
        assert disc.call_count > calls and r3.items == []
        assert r3.cursor["wbsellerofficial"]["posts"] == {}  # window closed


async def test_telegram_without_approved_channels(tmp_path):
    async with http() as h:
        r = await TelegramWebCollector(TelegramWebConfig(channels_file=str(tmp_path / "none.yaml")), h).collect(None)
    assert r.items == [] and r.warnings


@respx.mock
async def test_fl_single_403_is_restricted_but_streak_blocks(fixture_text):
    import pytest

    from painminer.collectors.http import SourceBlocked

    respx.get("https://www.fl.ru/robots.txt").respond(404)
    now = datetime.now(UTC)
    urls = [f"https://www.fl.ru/projects/{5527700 + i}/x.html" for i in range(7)]
    respx.get("https://www.fl.ru/sitemap2/projects.xml").respond(
        200, text=fl_sitemap([(u, (now - timedelta(minutes=60 - i)).isoformat()) for i, u in enumerate(urls)]))
    respx.get(urls[0]).respond(403)
    respx.get(urls[1]).respond(200, text=fixture_text("fl_ru/project.html").replace("5527778", "5527701"))
    for u in urls[2:]:
        respx.get(u).respond(403)
    async with http() as h:
        col = FlRuCollector(FlRuConfig(backfill_days=1, max_items_per_run=2), h)
        r = await col.collect(None)
        assert [i.external_id for i in r.items] == ["5527701"] and r.stats["restricted"] == 1
        with pytest.raises(SourceBlocked):
            await FlRuCollector(FlRuConfig(backfill_days=1), h).collect(r.cursor)
