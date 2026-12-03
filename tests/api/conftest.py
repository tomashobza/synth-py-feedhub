"""App wired to the test database with an in-memory queue and mocked outbound HTTP."""

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.api.app import create_app
from feedhub.api.deps import AppResources
from feedhub.config import Settings
from feedhub.fetcher.http import make_client
from feedhub.parsing import ParsedEntry
from feedhub.services import library
from feedhub.services.ingest import store_entries


class FakeQueue:
    def __init__(self) -> None:
        self.queued: list[int] = []

    async def enqueue(self, feed_id: int) -> bool:
        if feed_id in self.queued:
            return False
        self.queued.append(feed_id)
        return True


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
async def app(
    factory: async_sessionmaker[AsyncSession], settings: Settings, queue: FakeQueue
) -> AsyncIterator[FastAPI]:
    async def ping() -> bool:
        return True

    async with make_client(settings) as outbound:
        yield create_app(
            resources=AppResources(
                settings=settings,
                sessionmaker=factory,
                queue=queue,
                http_client=outbound,
                redis_ping=ping,
            )
        )


@pytest.fixture
async def app_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


Register = Callable[..., Awaitable[httpx.AsyncClient]]


@pytest.fixture
async def register(app: FastAPI, app_client: httpx.AsyncClient) -> AsyncIterator[Register]:
    """Create a user and return a client authenticated as them."""
    opened: list[httpx.AsyncClient] = []

    async def make(
        email: str = "reader@example.com", password: str = "s3cret-password"
    ) -> httpx.AsyncClient:
        response = await app_client.post(
            "/auth/register", json={"email": email, "password": password}
        )
        assert response.status_code == 201, response.text
        token = await app_client.post("/auth/token", data={"username": email, "password": password})
        assert token.status_code == 200, token.text
        authed = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token.json()['access_token']}"},
        )
        opened.append(authed)
        return authed

    yield make
    for c in opened:
        await c.aclose()


@pytest.fixture
async def client(register: Register) -> httpx.AsyncClient:
    return await register()


SeedFeed = Callable[..., Awaitable[int]]


@pytest.fixture
def seed_feed(factory: async_sessionmaker[AsyncSession]) -> SeedFeed:
    """Insert a feed with entries directly, bypassing HTTP. Returns the feed id."""

    async def seed(url: str, entries: list[dict[str, Any]], title: str | None = None) -> int:
        async with factory() as session:
            feed, _ = await library.get_or_create_feed(session, url)
            feed.title = title
            await store_entries(
                session,
                feed_id=feed.id,
                entries=[ParsedEntry(**e) for e in entries],
                base_url=url,
                fetched_at=datetime.now(UTC),
            )
            await session.commit()
            return feed.id

    return seed


async def subscribe_to_seeded(client: httpx.AsyncClient, url: str, **extra: Any) -> dict[str, Any]:
    response = await client.post("/subscriptions", json={"url": url, "discover": False, **extra})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body
