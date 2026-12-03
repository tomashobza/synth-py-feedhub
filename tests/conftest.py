"""Fixtures shared by the API and integration suites (real Postgres, optional Redis)."""

import asyncio
import os
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from feedhub.config import Settings
from feedhub.db import make_engine, make_sessionmaker
from feedhub.models import Base

ROOT = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.environ.get(
    "FEEDHUB_TEST_DATABASE_URL",
    "postgresql+asyncpg://feedhub:feedhub@localhost:5435/feedhub_test",
)
TEST_REDIS_URL = os.environ.get("FEEDHUB_TEST_REDIS_URL", "redis://localhost:6380/15")
TABLES = [table.name for table in Base.metadata.sorted_tables]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        path = Path(str(item.path))
        if "api" in path.parts:
            item.add_marker(pytest.mark.postgres)
        if "integration" in path.parts:
            item.add_marker(pytest.mark.postgres)
            item.add_marker(pytest.mark.redis)


def make_test_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": TEST_DATABASE_URL,
        "redis_url": TEST_REDIS_URL,
        "jwt_secret": "test-secret-0123456789abcdefghijklmnop",
    }
    values.update(overrides)
    return Settings.model_validate(values)


@pytest.fixture
def settings() -> Settings:
    return make_test_settings()


async def ensure_database(url: str) -> None:
    parsed = make_url(url)
    conn = await asyncpg.connect(
        host=parsed.host,
        port=parsed.port,
        user=parsed.username,
        password=parsed.password,
        database="postgres",
    )
    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", parsed.database
        )
        if not exists:
            await conn.execute(f'CREATE DATABASE "{parsed.database}"')
    finally:
        await conn.close()


def alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    config.attributes["configure_logging"] = False
    return config


def run_alembic(url: str, action: str, revision: str) -> None:
    # env.py calls asyncio.run, which must not share a thread with pytest-asyncio's loop.
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(getattr(command, action), alembic_config(url), revision).result()


@pytest.fixture(scope="session")
def migrated_database() -> str:
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, ensure_database(TEST_DATABASE_URL)).result()
    run_alembic(TEST_DATABASE_URL, "upgrade", "head")
    return TEST_DATABASE_URL


@pytest.fixture(scope="session")
async def engine(migrated_database: str) -> AsyncIterator[AsyncEngine]:
    eng = make_engine(migrated_database)
    yield eng
    await eng.dispose()


@pytest.fixture
async def factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
    return make_sessionmaker(engine)


@pytest.fixture
async def session(factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    async with factory() as s:
        yield s
