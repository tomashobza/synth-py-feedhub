from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import respx
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from typer.testing import CliRunner, Result

from feedhub.cli import app
from feedhub.config import get_settings
from feedhub.models import Entry, EntryState, Subscription, User
from tests.conftest import TEST_DATABASE_URL, TEST_REDIS_URL
from tests.helpers import FIXTURES, fixture_bytes

Invoke = Callable[..., Result]


@pytest.fixture
def invoke(monkeypatch: pytest.MonkeyPatch) -> Iterator[Invoke]:
    monkeypatch.setenv("FEEDHUB_DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("FEEDHUB_REDIS_URL", TEST_REDIS_URL)
    get_settings.cache_clear()
    runner = CliRunner()

    def run(*args: str, input: str | None = None) -> Result:
        # The CLI calls asyncio.run, so keep it off the test's event loop thread.
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(runner.invoke, app, list(args), input=input).result()

    yield run
    get_settings.cache_clear()


async def scalar_count(factory: async_sessionmaker[AsyncSession], model: type) -> int:
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def test_create_user(factory: async_sessionmaker[AsyncSession], invoke: Invoke) -> None:
    result = invoke("create-user", "Admin@Example.com", "--password", "password123", "--admin")
    assert result.exit_code == 0, result.output
    assert "<admin@example.com>" in result.output
    async with factory() as session:
        user = await session.scalar(select(User))
    assert user is not None
    assert user.is_admin

    duplicate = invoke("create-user", "admin@example.com", "--password", "password123")
    assert duplicate.exit_code == 1
    assert "already exists" in duplicate.output

    short = invoke("create-user", "x@example.com", "--password", "short")
    assert short.exit_code == 1


async def test_password_prompt(factory: async_sessionmaker[AsyncSession], invoke: Invoke) -> None:
    result = invoke("create-user", "p@example.com", input="password123\npassword123\n")
    assert result.exit_code == 0, result.output
    assert await scalar_count(factory, User) == 1


async def test_import_refresh_export_prune(
    factory: async_sessionmaker[AsyncSession],
    invoke: Invoke,
    respx_mock: respx.MockRouter,
    tmp_path: Path,
) -> None:
    assert invoke("create-user", "me@example.com", "--password", "password123").exit_code == 0

    imported = invoke("import-opml", "me@example.com", str(FIXTURES / "subscriptions.opml"))
    assert imported.exit_code == 0, imported.output
    assert "added 3, already subscribed 0, invalid 1" in imported.output
    assert await scalar_count(factory, Subscription) == 3

    respx_mock.get("https://blog.example.com/feed.xml").respond(
        200, content=fixture_bytes("rss2.xml")
    )
    refreshed = invoke("refresh-feed", "https://blog.example.com/feed.xml")
    assert refreshed.exit_code == 0, refreshed.output
    assert "updated (new 3, updated 0)" in refreshed.output

    respx_mock.get("https://json.example.com/feed.json").respond(500)
    failed = invoke("refresh-feed", "https://json.example.com/feed.json")
    assert failed.exit_code == 2
    assert "HTTP 500" in failed.output

    missing = invoke("refresh-feed", "https://unknown.example.com/feed")
    assert missing.exit_code == 1

    out = tmp_path / "export.opml"
    exported = invoke("export-opml", "me@example.com", "-o", str(out))
    assert exported.exit_code == 0
    assert out.read_bytes().count(b"xmlUrl=") == 3
    stdout = invoke("export-opml", "me@example.com")
    assert "https://json.example.com/feed.json" in stdout.output

    async with factory() as session:
        user = await session.scalar(select(User))
        assert user is not None
        entries = (await session.scalars(select(Entry).order_by(Entry.id))).all()
        old = datetime.now(UTC) - timedelta(days=400)
        await session.execute(update(Entry).values(published_at=old))
        session.add(EntryState(user_id=user.id, entry_id=entries[0].id, starred=True))
        await session.commit()
    pruned = invoke("prune", "--days", "30")
    assert pruned.exit_code == 0
    assert "deleted 2 entries" in pruned.output
    assert await scalar_count(factory, Entry) == 1


async def test_unknown_user_and_bad_opml(
    factory: async_sessionmaker[AsyncSession], invoke: Invoke, tmp_path: Path
) -> None:
    result = invoke("import-opml", "ghost@example.com", str(FIXTURES / "subscriptions.opml"))
    assert result.exit_code == 1
    assert "no user" in result.output
    invoke("create-user", "me@example.com", "--password", "password123")
    bad = tmp_path / "bad.opml"
    bad.write_text("<rss/>")
    assert invoke("import-opml", "me@example.com", str(bad)).exit_code == 1
    assert invoke("export-opml", "ghost@example.com").exit_code == 1


def test_help_lists_commands() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("create-user", "refresh-feed", "import-opml", "worker", "serve", "prune"):
        assert command in result.output


async def test_refresh_by_id(
    factory: async_sessionmaker[AsyncSession], invoke: Invoke, respx_mock: respx.MockRouter
) -> None:
    invoke("create-user", "me@example.com", "--password", "password123")
    invoke("import-opml", "me@example.com", str(FIXTURES / "subscriptions.opml"))
    async with factory() as session:
        feed_id = await session.scalar(select(Subscription.feed_id).order_by(Subscription.id))
    respx_mock.get("https://blog.example.com/feed.xml").respond(304)
    result = invoke("refresh-feed", str(feed_id))
    assert result.exit_code == 0, result.output
    assert "not_modified" in result.output
