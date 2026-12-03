from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from feedhub.config import Settings
from feedhub.fetcher.http import make_client
from feedhub.services.discovery import discover_feed, find_feed_links
from feedhub.services.errors import InvalidInputError
from tests.helpers import fixture_bytes

SETTINGS = Settings()


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with make_client(SETTINGS) as c:
        yield c


def test_find_feed_links_orders_by_format_and_dedupes() -> None:
    page = fixture_bytes("homepage.html").decode()
    assert find_feed_links(page, "https://www.example.com/") == [
        "https://www.example.com/site/atom.xml",
        "https://www.example.com/rss.xml",
        "https://www.example.com/site/feed.json",
    ]


def test_find_feed_links_ignores_non_feeds() -> None:
    page = '<link rel="stylesheet" href="a.css"><link rel="alternate" hreflang="de" href="/de">'
    assert find_feed_links(page, "https://x.example/") == []


async def test_direct_feed_url(client: httpx.AsyncClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://blog.example.com/feed.xml").respond(
        200, content=fixture_bytes("rss2.xml")
    )
    found = await discover_feed(client, "https://blog.example.com/feed.xml", SETTINGS)
    assert found.url == "https://blog.example.com/feed.xml"
    assert found.title == "Example Engineering Blog"


async def test_homepage_is_followed_to_its_feed(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get("https://www.example.com/").respond(
        200, content=fixture_bytes("homepage.html"), headers={"Content-Type": "text/html"}
    )
    respx_mock.get("https://www.example.com/site/atom.xml").respond(
        200, content=fixture_bytes("atom.xml")
    )
    found = await discover_feed(client, "https://www.example.com/", SETTINGS)
    assert found.url == "https://www.example.com/site/atom.xml"
    assert found.title == "Atom Example"


async def test_permanent_redirect_is_used(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get("https://old.example.com/rss").respond(
        301, headers={"Location": "https://new.example.com/rss"}
    )
    respx_mock.get("https://new.example.com/rss").respond(200, content=fixture_bytes("rss2.xml"))
    found = await discover_feed(client, "https://old.example.com/rss", SETTINGS)
    assert found.url == "https://new.example.com/rss"


async def test_page_without_feed(client: httpx.AsyncClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://plain.example.com/").respond(200, content=b"<html><p>hi</p></html>")
    with pytest.raises(InvalidInputError, match="no feed found"):
        await discover_feed(client, "https://plain.example.com/", SETTINGS)


async def test_http_error(client: httpx.AsyncClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://gone.example.com/").respond(404)
    with pytest.raises(InvalidInputError, match="HTTP 404"):
        await discover_feed(client, "https://gone.example.com/", SETTINGS)


async def test_network_error(client: httpx.AsyncClient, respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://down.example.com/").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(InvalidInputError, match="could not fetch"):
        await discover_feed(client, "https://down.example.com/", SETTINGS)


async def test_page_linking_to_private_feed(
    client: httpx.AsyncClient, respx_mock: respx.MockRouter
) -> None:
    respx_mock.get("https://sneaky.example.com/").respond(
        200,
        content=b'<html><link rel="alternate" type="application/rss+xml" '
        b'href="http://127.0.0.1/feed"></html>',
    )
    with pytest.raises(InvalidInputError, match="invalid feed URL"):
        await discover_feed(client, "https://sneaky.example.com/", SETTINGS)
