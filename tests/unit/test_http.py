import httpx
import pytest
import respx

from painminer.collectors.http import (
    FetchError,
    PoliteClient,
    RobotsDisallowed,
    SourceBlocked,
    telegram_mounts,
)
from painminer.config import HttpConfig

KWORK_ROBOTS = "User-agent: *\nDisallow: /*?page=\nDisallow: /search\n"


async def _nosleep(_):
    return None


def client(**kw):
    cfg = HttpConfig(default_min_interval_s=0, backoff_base_s=0, max_retries=2, **kw)
    return PoliteClient(cfg, sleep=_nosleep)


@respx.mock
async def test_robots_wildcards_are_enforced():
    respx.get("https://kwork.ru/robots.txt").respond(200, text=KWORK_ROBOTS)
    respx.get("https://kwork.ru/projects").respond(200, text="ok")
    async with client() as http:
        assert (await http.get("https://kwork.ru/projects")).text == "ok"
        with pytest.raises(RobotsDisallowed):
            await http.get("https://kwork.ru/projects?page=2")
        with pytest.raises(RobotsDisallowed):
            await http.get("https://kwork.ru/search?q=x")


@respx.mock
async def test_missing_robots_allows_everything():
    respx.get("https://t.me/robots.txt").respond(404)
    respx.get("https://t.me/s/chan").respond(200, text="x")
    async with client() as http:
        assert (await http.get("https://t.me/s/chan")).status_code == 200


@respx.mock
async def test_retries_on_5xx_then_succeeds():
    respx.get("https://a.ru/robots.txt").respond(404)
    route = respx.get("https://a.ru/p").mock(side_effect=[httpx.Response(503), httpx.Response(429),
                                                          httpx.Response(200, text="ok")])
    async with client() as http:
        assert (await http.get("https://a.ru/p")).text == "ok"
    assert route.call_count == 3


@respx.mock
async def test_gives_up_after_retries():
    respx.get("https://a.ru/robots.txt").respond(404)
    respx.get("https://a.ru/p").respond(502)
    async with client() as http:
        with pytest.raises(FetchError):
            await http.get("https://a.ru/p")


@respx.mock
async def test_403_means_blocked_and_no_retry():
    respx.get("https://a.ru/robots.txt").respond(404)
    route = respx.get("https://a.ru/p").respond(403)
    async with client() as http:
        with pytest.raises(SourceBlocked):
            await http.get("https://a.ru/p")
    assert route.call_count == 1


@respx.mock
async def test_captcha_page_means_blocked():
    respx.get("https://a.ru/robots.txt").respond(404)
    respx.get("https://a.ru/p").respond(200, html='<html><form><div class="smartcaptcha"></div></form></html>')
    async with client() as http:
        with pytest.raises(SourceBlocked):
            await http.get("https://a.ru/p")


def test_telegram_mounts_cover_only_telegram_hosts():
    mounts = telegram_mounts("http://127.0.0.1:3128")
    assert set(mounts) == {"all://t.me", "all://telegram.me"}
    assert all(isinstance(transport, httpx.AsyncHTTPTransport) for transport in mounts.values())
    assert telegram_mounts(None) == {}


async def test_throttle_waits_between_requests_to_same_host():
    waits = []

    async def fake_sleep(s):
        waits.append(s)

    transport = httpx.MockTransport(lambda req: httpx.Response(404 if req.url.path == "/robots.txt" else 200))
    http = PoliteClient(HttpConfig(default_min_interval_s=5), transport=transport, sleep=fake_sleep)
    await http.get("https://b.ru/1")
    await http.get("https://b.ru/2")
    await http.aclose()
    assert any(w > 4 for w in waits)
