from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
import pytest
import respx

from feedhub.config import Settings
from feedhub.fetcher.http import (
    FetchError,
    fetch_feed,
    make_client,
    parse_max_age,
    parse_retry_after,
)

URL = "https://feeds.example.com/rss"
SETTINGS = Settings(fetch_max_bytes=1024)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with make_client(SETTINGS) as c:
        yield c


async def test_sends_conditional_headers_and_user_agent(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get(URL).respond(304)
    result = await fetch_feed(client, URL, SETTINGS, etag='"abc"', last_modified="Mon, 01 Jan")
    request = route.calls.last.request
    assert request.headers["If-None-Match"] == '"abc"'
    assert request.headers["If-Modified-Since"] == "Mon, 01 Jan"
    assert request.headers["User-Agent"].startswith("feedhub/")
    assert "application/atom+xml" in request.headers["Accept"]
    assert result.not_modified
    assert result.content is None


async def test_no_conditional_headers_on_first_fetch(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    route = respx_mock.get(URL).respond(200, content=b"<rss/>")
    await fetch_feed(client, URL, SETTINGS)
    headers = route.calls.last.request.headers
    assert "If-None-Match" not in headers
    assert "If-Modified-Since" not in headers


async def test_ok_response_captures_validators(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(
        200,
        content=b"<rss/>",
        headers={
            "ETag": 'W/"v2"',
            "Last-Modified": "Tue, 02 Jan 2024 00:00:00 GMT",
            "Content-Type": "application/rss+xml; charset=utf-8",
            "Cache-Control": "public, max-age=900",
        },
    )
    result = await fetch_feed(client, URL, SETTINGS)
    assert result.ok
    assert result.content == b"<rss/>"
    assert result.etag == 'W/"v2"'
    assert result.last_modified == "Tue, 02 Jan 2024 00:00:00 GMT"
    assert result.content_type == "application/rss+xml; charset=utf-8"
    assert result.max_age_seconds == 900
    assert result.permanent_redirect is None


async def test_permanent_redirect_chain(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(301, headers={"Location": "https://new.example.com/feed"})
    respx_mock.get("https://new.example.com/feed").respond(308, headers={"Location": "/v2"})
    respx_mock.get("https://new.example.com/v2").respond(200, content=b"<rss/>")
    result = await fetch_feed(client, URL, SETTINGS)
    assert result.final_url == "https://new.example.com/v2"
    assert result.permanent_redirect == "https://new.example.com/v2"


async def test_temporary_hop_makes_redirect_non_permanent(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(301, headers={"Location": "https://a.example.com/f"})
    respx_mock.get("https://a.example.com/f").respond(
        302, headers={"Location": "https://b.example.com/f"}
    )
    respx_mock.get("https://b.example.com/f").respond(200, content=b"<rss/>")
    result = await fetch_feed(client, URL, SETTINGS)
    assert result.final_url == "https://b.example.com/f"
    assert result.permanent_redirect is None


async def test_redirect_loop(client: httpx.AsyncClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).respond(302, headers={"Location": URL})
    with pytest.raises(FetchError, match="too many redirects"):
        await fetch_feed(client, URL, SETTINGS)


async def test_redirect_to_private_address_is_refused(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(302, headers={"Location": "http://169.254.169.254/meta"})
    with pytest.raises(FetchError, match="refusing redirect"):
        await fetch_feed(client, URL, SETTINGS)


async def test_oversized_body_by_header(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(200, content=b"x" * 10, headers={"Content-Length": "999999"})
    with pytest.raises(FetchError, match="too large"):
        await fetch_feed(client, URL, SETTINGS)


async def test_oversized_streamed_body(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(5):
            yield b"y" * 400

    respx_mock.get(URL).mock(return_value=httpx.Response(200, content=chunks()))
    with pytest.raises(FetchError, match="exceeded"):
        await fetch_feed(client, URL, SETTINGS)


async def test_network_errors_become_fetch_errors(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).mock(side_effect=httpx.ConnectTimeout("timed out"))
    with pytest.raises(FetchError, match="ConnectTimeout"):
        await fetch_feed(client, URL, SETTINGS)


async def test_error_status_has_no_body_and_retry_after(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get(URL).respond(429, content=b"slow down", headers={"Retry-After": "120"})
    result = await fetch_feed(client, URL, SETTINGS)
    assert result.status_code == 429
    assert not result.ok
    assert result.content is None
    assert result.retry_after_seconds == 120


def test_parse_retry_after() -> None:
    now = datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
    assert parse_retry_after("30", now) == 30
    assert parse_retry_after("Mon, 01 Jan 2024 12:05:00 GMT", now) == 300
    assert parse_retry_after("Mon, 01 Jan 2024 11:00:00 GMT", now) == 0
    assert parse_retry_after("soon", now) is None
    assert parse_retry_after(None, now) is None


def test_parse_max_age() -> None:
    assert parse_max_age("max-age=60") == 60
    assert parse_max_age("public, s-maxage=10, max-age=3600") == 3600
    assert parse_max_age("no-cache, max-age=60") is None
    assert parse_max_age(None) is None
    assert parse_max_age("private") is None
