import asyncio
from concurrent.futures import ThreadPoolExecutor

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, inspect
from sqlalchemy.engine import make_url

from feedhub.db import make_engine
from feedhub.models import Base
from tests.conftest import TEST_DATABASE_URL, ensure_database, run_alembic

SCRATCH_URL = make_url(TEST_DATABASE_URL).set(database="feedhub_migrations_test")


def _diff(connection: Connection) -> list[object]:
    context = MigrationContext.configure(connection)
    return list(compare_metadata(context, Base.metadata))


def _tables(connection: Connection) -> set[str]:
    return set(inspect(connection).get_table_names())


async def test_upgrade_downgrade_upgrade_matches_models() -> None:
    url = SCRATCH_URL.render_as_string(hide_password=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, ensure_database(url)).result()

    run_alembic(url, "downgrade", "base")
    engine = make_engine(url)
    try:
        async with engine.connect() as conn:
            assert await conn.run_sync(_tables) <= {"alembic_version"}
        run_alembic(url, "upgrade", "head")
        run_alembic(url, "downgrade", "base")
        run_alembic(url, "upgrade", "head")
        async with engine.connect() as conn:
            assert {"users", "feeds", "entries", "entry_states"} <= await conn.run_sync(_tables)
            assert await conn.run_sync(_diff) == []
    finally:
        await engine.dispose()
