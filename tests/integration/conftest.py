from collections.abc import AsyncIterator

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.config import Settings
from feedhub.fetcher.http import make_client
from feedhub.fetcher.queue import RedisRefreshQueue
from feedhub.models import User
from feedhub.services import users
from tests.conftest import TEST_REDIS_URL


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    client = Redis.from_url(TEST_REDIS_URL)
    await client.flushdb()
    yield client
    await client.flushdb()
    await client.aclose()


@pytest.fixture
def queue(redis: Redis) -> RedisRefreshQueue:
    return RedisRefreshQueue(redis, prefix="feedhub-test:refresh")


@pytest.fixture
async def http(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    async with make_client(settings) as client:
        yield client


@pytest.fixture
async def user(factory: async_sessionmaker[AsyncSession]) -> User:
    async with factory() as session:
        created = await users.create_user(session, "worker@example.com", "password123")
        await session.commit()
        return created
