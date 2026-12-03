"""Conditional HTTP GET of feed documents."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from feedhub.config import Settings
from feedhub.urls import InvalidFeedURLError, normalize_feed_url

ACCEPT = (
    "application/atom+xml, application/rss+xml, application/feed+json, "
    "application/json;q=0.9, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5"
)
MAX_REDIRECTS = 5
_MAX_AGE_RE = re.compile(r"max-age\s*=\s*(\d+)", re.IGNORECASE)


class FetchError(Exception):
    """Network-level failure: DNS, connect, TLS, timeout, oversized body."""


@dataclass(slots=True)
class FetchResult:
    status_code: int
    final_url: str
    # Set only when every hop of the redirect chain was permanent (301/308).
    permanent_redirect: str | None = None
    content: bytes | None = None
    content_type: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    retry_after_seconds: int | None = None
    max_age_seconds: int | None = None

    @property
    def not_modified(self) -> bool:
        return self.status_code == 304

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300


def parse_retry_after(value: str | None, now: datetime) -> int | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0, int((when - now).total_seconds()))


def parse_max_age(cache_control: str | None) -> int | None:
    if not cache_control or "no-cache" in cache_control.lower():
        return None
    match = _MAX_AGE_RE.search(cache_control)
    return int(match.group(1)) if match else None


def make_client(settings: Settings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(settings.fetch_timeout_seconds),
        headers={"User-Agent": settings.fetch_user_agent, "Accept": ACCEPT},
        follow_redirects=False,
    )


async def fetch_feed(
    client: httpx.AsyncClient,
    url: str,
    settings: Settings,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    now: datetime | None = None,
) -> FetchResult:
    headers: dict[str, str] = {}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    current = url
    all_permanent = True
    # Redirects are followed by hand so we can tell permanent moves from temporary ones.
    for _ in range(MAX_REDIRECTS + 1):
        try:
            async with client.stream("GET", current, headers=headers) as response:
                if response.is_redirect and "location" in response.headers:
                    all_permanent = all_permanent and response.status_code in (301, 308)
                    target = str(response.url.join(response.headers["location"]))
                    try:
                        current = normalize_feed_url(
                            target, allow_private=settings.allow_private_networks
                        )
                    except InvalidFeedURLError as exc:
                        raise FetchError(f"refusing redirect to {target}: {exc}") from exc
                    continue
                content = None
                if response.status_code == 200:
                    content = await _read_limited(response, settings.fetch_max_bytes)
                return FetchResult(
                    status_code=response.status_code,
                    final_url=current,
                    permanent_redirect=current if current != url and all_permanent else None,
                    content=content,
                    content_type=response.headers.get("content-type"),
                    etag=response.headers.get("etag"),
                    last_modified=response.headers.get("last-modified"),
                    retry_after_seconds=parse_retry_after(
                        response.headers.get("retry-after"), now or datetime.now(UTC)
                    ),
                    max_age_seconds=parse_max_age(response.headers.get("cache-control")),
                )
        except httpx.HTTPError as exc:
            raise FetchError(f"{type(exc).__name__}: {exc}") from exc
    raise FetchError(f"too many redirects (>{MAX_REDIRECTS})")


async def _read_limited(response: httpx.Response, limit: int) -> bytes:
    declared = response.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise FetchError(f"response too large ({declared} bytes)")
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise FetchError(f"response exceeded {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)
