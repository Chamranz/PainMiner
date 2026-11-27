"""Polite HTTP client shared by all collectors.

- robots.txt is fetched once per host and enforced (Protego supports wildcards like `/*?page=`).
- A minimum interval is kept between requests to the same host.
- 429/5xx/timeouts are retried with exponential backoff (honouring Retry-After).
- 403 or a captcha page means the source is blocking us: we raise SourceBlocked and
  never try to get around it.
"""

from __future__ import annotations

import asyncio
import random
import time
from urllib.parse import urlsplit

import httpx
import structlog
from protego import Protego

from painminer.config import HttpConfig

log = structlog.get_logger(__name__)

CAPTCHA_MARKERS = ("g-recaptcha", "smartcaptcha", "cf-challenge", "challenge-platform", "ddos-guard")
# Telegram web preview and discussion widgets. Only these hosts may use the proxy.
TELEGRAM_HOSTS = ("t.me", "telegram.me")


def telegram_mounts(proxy: str | None) -> dict[str, httpx.AsyncBaseTransport]:
    """Proxy transports mounted for Telegram hosts only; all other hosts stay direct."""
    if not proxy:
        return {}
    transport = httpx.AsyncHTTPTransport(proxy=proxy)
    return {f"all://{host}": transport for host in TELEGRAM_HOSTS}


class FetchError(Exception):
    """Transient failure after all retries."""


class RobotsDisallowed(Exception):
    """robots.txt forbids this URL for our user agent."""


class SourceBlocked(Exception):
    """The site refuses automated access (403, captcha). Collector must go degraded."""


class PoliteClient:
    def __init__(self, config: HttpConfig, *, user_agent: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None,
                 telegram_proxy: str | None = None, sleep=asyncio.sleep):
        self.config = config
        self.user_agent = user_agent or config.user_agent
        self.telegram_proxy = telegram_proxy
        self._client = httpx.AsyncClient(
            headers={"User-Agent": self.user_agent, "Accept-Language": "ru,en;q=0.5"},
            timeout=config.timeout_s,
            follow_redirects=True,
            transport=transport,
            mounts=telegram_mounts(telegram_proxy),
            # Explicit proxy mounts only: a stray HTTP(S)_PROXY in the environment
            # must not route Russian sources or the LLM provider through the VPS.
            trust_env=False,
        )
        self._robots: dict[str, Protego | None] = {}
        self._robots_lock = asyncio.Lock()
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._last_request: dict[str, float] = {}
        self._sleep = sleep
        self.requests_made = 0

    async def __aenter__(self) -> PoliteClient:
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- robots -----------------------------------------------------------
    async def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        async with self._robots_lock:
            if origin not in self._robots:
                self._robots[origin] = await self._load_robots(origin)
        rp = self._robots[origin]
        if rp is None:  # no robots.txt -> everything allowed
            return True
        return rp.can_fetch(url, self.user_agent)

    async def _load_robots(self, origin: str) -> Protego | None:
        resp = await self._request(f"{origin}/robots.txt", check_robots=False, ok_statuses=(200, 404, 410))
        if resp.status_code in (404, 410):
            return None
        return Protego.parse(resp.text)

    # -- requests ---------------------------------------------------------
    async def get(self, url: str, *, ok_statuses: tuple[int, ...] = (200,)) -> httpx.Response:
        return await self._request(url, check_robots=True, ok_statuses=ok_statuses)

    async def _request(self, url: str, *, check_robots: bool, ok_statuses: tuple[int, ...]) -> httpx.Response:
        if check_robots and not await self.allowed(url):
            raise RobotsDisallowed(url)
        host = urlsplit(url).netloc.lower()
        last_exc: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            await self._throttle(host)
            try:
                resp = await self._client.get(url)
                self.requests_made += 1
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_exc = e
                log.warning("http.transport_error", host=host, attempt=attempt, error=type(e).__name__)
                await self._backoff(attempt, None)
                continue

            if resp.status_code in ok_statuses:
                if len(resp.content) > self.config.max_body_bytes:
                    raise FetchError(f"body too large: {url}")
                self._check_captcha(resp, url)
                return resp
            if resp.status_code == 403:
                raise SourceBlocked(f"403 on {url}")
            if resp.status_code == 429 or resp.status_code >= 500:
                last_exc = FetchError(f"HTTP {resp.status_code} on {url}")
                await self._backoff(attempt, resp.headers.get("Retry-After"))
                continue
            raise FetchError(f"HTTP {resp.status_code} on {url}")
        raise FetchError(f"giving up on {url}: {last_exc}")

    def _check_captcha(self, resp: httpx.Response, url: str) -> None:
        ctype = resp.headers.get("content-type", "")
        if "html" not in ctype:
            return
        head = resp.text[:20000].lower()
        if any(m in head for m in CAPTCHA_MARKERS) and "<form" in head and len(resp.text) < 60000:
            raise SourceBlocked(f"captcha page on {url}")

    async def _throttle(self, host: str) -> None:
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        interval = self.config.per_host_min_interval_s.get(host, self.config.default_min_interval_s)
        async with lock:
            wait = self._last_request.get(host, 0.0) + interval - time.monotonic()
            if wait > 0:
                await self._sleep(wait)
            self._last_request[host] = time.monotonic()

    async def _backoff(self, attempt: int, retry_after: str | None) -> None:
        if attempt >= self.config.max_retries:
            return
        delay = self.config.backoff_base_s * (2**attempt) + random.uniform(0, 0.5)
        if retry_after and retry_after.isdigit():
            delay = max(delay, min(float(retry_after), 300.0))
        await self._sleep(delay)
