from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.config import Settings
from feedhub.fetcher.refresh import RefreshStatus, refresh_feed
from feedhub.models import Entry, Feed, FeedStatus, User
from feedhub.services import library
from tests.helpers import fixture_bytes

URL = "https://blog.example.com/feed.xml"


def fixed() -> float:
    return 0.5


async def make_feed(factory: async_sessionmaker[AsyncSession], user: User, url: str = URL) -> int:
    async with factory() as session:
        subscription, _ = await library.subscribe(session, user, url)
        await session.commit()
        return subscription.feed_id


async def load(factory: async_sessionmaker[AsyncSession], feed_id: int) -> Feed:
    async with factory() as session:
        feed = await session.get(Feed, feed_id)
        assert feed is not None
        return feed


async def entry_count(factory: async_sessionmaker[AsyncSession], feed_id: int) -> int:
    async with factory() as session:
        count = await session.scalar(
            select(func.count()).select_from(Entry).where(Entry.feed_id == feed_id)
        )
        return int(count or 0)


async def test_first_fetch_then_not_modified(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    feed_id = await make_feed(factory, user)
    route = respx_mock.get(URL)
    route.side_effect = [
        httpx.Response(
            200,
            content=fixture_bytes("rss2.xml"),
            headers={"ETag": '"v1"', "Last-Modified": "Tue, 02 Jan 2024 16:00:00 GMT"},
        ),
        httpx.Response(304),
    ]
    now = datetime(2024, 1, 3, tzinfo=UTC)

    first = await refresh_feed(factory, http, settings, feed_id, now=now, rand=fixed)
    assert first.status is RefreshStatus.UPDATED
    # Four items, one duplicated within the document.
    assert (first.inserted, first.updated) == (3, 0)
    feed = await load(factory, feed_id)
    assert feed.title == "Example Engineering Blog"
    assert feed.site_url == "https://blog.example.com/"
    assert feed.etag == '"v1"'
    assert feed.ttl_seconds == 3600
    assert feed.last_success_at == now
    # RSS <ttl> of 60 minutes beats the 30 minute default.
    assert feed.next_fetch_at == now + timedelta(hours=1)

    second = await refresh_feed(factory, http, settings, feed_id, now=now, rand=fixed)
    assert second.status is RefreshStatus.NOT_MODIFIED
    assert route.calls.last.request.headers["If-None-Match"] == '"v1"'
    assert route.calls.last.request.headers["If-Modified-Since"] == "Tue, 02 Jan 2024 16:00:00 GMT"
    assert await entry_count(factory, feed_id) == 3


async def test_stored_entries_are_sanitized(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    feed_id = await make_feed(factory, user)
    respx_mock.get(URL).respond(200, content=fixture_bytes("rss2.xml"))
    await refresh_feed(factory, http, settings, feed_id)
    async with factory() as session:
        entry = await session.scalar(select(Entry).where(Entry.guid == "post-1001"))
    assert entry is not None
    assert entry.content_html is not None
    assert "<script" not in entry.content_html
    assert 'src="https://blog.example.com/img/chart.png"' in entry.content_html
    assert entry.content_text == "We moved search to tsvector."
    assert entry.summary == "Short teaser about tsvector."
    assert entry.author == "Ada Lovelace"


async def test_changed_entries_are_updated_not_duplicated(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    feed_id = await make_feed(factory, user)
    original = fixture_bytes("rss2.xml")
    edited = original.replace(
        b"Scaling Postgres full-text search", b"Scaling Postgres FTS (updated)"
    )
    respx_mock.get(URL).side_effect = [
        httpx.Response(200, content=original),
        httpx.Response(200, content=original),
        httpx.Response(200, content=edited),
    ]
    await refresh_feed(factory, http, settings, feed_id)
    unchanged = await refresh_feed(factory, http, settings, feed_id)
    assert (unchanged.inserted, unchanged.updated) == (0, 0)
    changed = await refresh_feed(factory, http, settings, feed_id)
    assert (changed.inserted, changed.updated) == (0, 1)
    async with factory() as session:
        titles = set((await session.scalars(select(Entry.title))).all())
    assert "Scaling Postgres FTS (updated)" in titles
    assert await entry_count(factory, feed_id) == 3


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(500), "HTTP 500"),
        (httpx.Response(200, content=b"<html><body>oops</body></html>"), "parse error"),
        (httpx.Response(404), "HTTP 404"),
    ],
)
async def test_failures_back_off(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
    response: httpx.Response,
    message: str,
) -> None:
    feed_id = await make_feed(factory, user)
    respx_mock.get(URL).mock(return_value=response)
    now = datetime(2024, 1, 1, tzinfo=UTC)
    delays = []
    for _ in range(3):
        outcome = await refresh_feed(factory, http, settings, feed_id, now=now, rand=fixed)
        assert outcome.status is RefreshStatus.ERROR
        assert outcome.error is not None
        assert message in outcome.error
        assert outcome.next_fetch_at is not None
        delays.append((outcome.next_fetch_at - now).total_seconds())
    assert delays == [300, 600, 1200]
    feed = await load(factory, feed_id)
    assert feed.error_count == 3
    assert feed.status is FeedStatus.ACTIVE


async def test_success_resets_errors(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    feed_id = await make_feed(factory, user)
    respx_mock.get(URL).side_effect = [
        httpx.ConnectError("refused"),
        httpx.Response(200, content=fixture_bytes("rss2.xml")),
    ]
    failed = await refresh_feed(factory, http, settings, feed_id)
    assert failed.status is RefreshStatus.ERROR
    assert failed.error is not None
    assert "ConnectError" in failed.error
    ok = await refresh_feed(factory, http, settings, feed_id)
    assert ok.status is RefreshStatus.UPDATED
    feed = await load(factory, feed_id)
    assert (feed.error_count, feed.last_error) == (0, None)


async def test_retry_after_is_honoured(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    feed_id = await make_feed(factory, user)
    respx_mock.get(URL).respond(429, headers={"Retry-After": "7200"})
    now = datetime(2024, 1, 1, tzinfo=UTC)
    outcome = await refresh_feed(factory, http, settings, feed_id, now=now, rand=fixed)
    assert outcome.next_fetch_at == now + timedelta(seconds=7200)


async def test_gone_disables_feed(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    feed_id = await make_feed(factory, user)
    route = respx_mock.get(URL).respond(410)
    outcome = await refresh_feed(factory, http, settings, feed_id)
    assert outcome.status is RefreshStatus.DISABLED
    assert (await load(factory, feed_id)).status is FeedStatus.DISABLED
    skipped = await refresh_feed(factory, http, settings, feed_id)
    assert skipped.status is RefreshStatus.SKIPPED
    assert route.call_count == 1
    # force re-enables a disabled feed if the publisher brings it back.
    route.respond(200, content=fixture_bytes("rss2.xml"))
    forced = await refresh_feed(factory, http, settings, feed_id, force=True)
    assert forced.status is RefreshStatus.UPDATED
    assert (await load(factory, feed_id)).status is FeedStatus.ACTIVE


async def test_too_many_errors_disable(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    from tests.conftest import make_test_settings

    settings = make_test_settings(max_errors_before_disable=2)
    feed_id = await make_feed(factory, user)
    respx_mock.get(URL).respond(503)
    assert (await refresh_feed(factory, http, settings, feed_id)).status is RefreshStatus.ERROR
    assert (await refresh_feed(factory, http, settings, feed_id)).status is RefreshStatus.DISABLED


async def test_permanent_redirect_moves_feed(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    feed_id = await make_feed(factory, user)
    respx_mock.get(URL).respond(301, headers={"Location": "https://new.example.com/feed"})
    respx_mock.get("https://new.example.com/feed").respond(200, content=fixture_bytes("atom.xml"))
    outcome = await refresh_feed(factory, http, settings, feed_id)
    assert outcome.status is RefreshStatus.UPDATED
    assert (await load(factory, feed_id)).url == "https://new.example.com/feed"


async def test_redirect_onto_existing_feed_keeps_url(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    feed_id = await make_feed(factory, user)
    await make_feed(factory, user, "https://new.example.com/feed")
    respx_mock.get(URL).respond(308, headers={"Location": "https://new.example.com/feed"})
    respx_mock.get("https://new.example.com/feed").respond(200, content=fixture_bytes("atom.xml"))
    outcome = await refresh_feed(factory, http, settings, feed_id)
    assert outcome.status is RefreshStatus.UPDATED
    assert (await load(factory, feed_id)).url == URL


async def test_missing_feed_is_skipped(
    factory: async_sessionmaker[AsyncSession], http: httpx.AsyncClient, settings: Settings
) -> None:
    outcome = await refresh_feed(factory, http, settings, 424242)
    assert outcome.status is RefreshStatus.SKIPPED


async def test_all_formats_ingest(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    settings: Settings,
    user: User,
    respx_mock: respx.MockRouter,
) -> None:
    expected = {"atom.xml": 3, "rdf.xml": 2, "jsonfeed.json": 3, "rss_entities.xml": 1}
    for name, count in expected.items():
        url = f"https://formats.example.com/{name}"
        feed_id = await make_feed(factory, user, url)
        respx_mock.get(url).respond(200, content=fixture_bytes(name))
        outcome = await refresh_feed(factory, http, settings, feed_id)
        assert (outcome.status, outcome.inserted) == (RefreshStatus.UPDATED, count), name
