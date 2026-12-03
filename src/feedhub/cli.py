"""Admin command line: `feedhub --help`."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer
import uvicorn
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.config import Settings, get_settings
from feedhub.db import make_engine, make_sessionmaker, session_scope
from feedhub.fetcher.http import make_client
from feedhub.fetcher.refresh import RefreshStatus, refresh_feed
from feedhub.fetcher.worker import run_worker
from feedhub.models import Feed
from feedhub.opml import OPMLError
from feedhub.services import ingest, opml_io, users
from feedhub.services.errors import ServiceError
from feedhub.urls import InvalidFeedURLError, normalize_feed_url

app = typer.Typer(help="feedhub administration", no_args_is_help=True)


def _run[T](
    work: Callable[[Settings, async_sessionmaker[AsyncSession]], Awaitable[T]],
) -> T:
    settings = get_settings()

    async def main() -> T:
        engine = make_engine(settings.database_url)
        try:
            return await work(settings, make_sessionmaker(engine))
        finally:
            await engine.dispose()

    try:
        return asyncio.run(main())
    except ServiceError as exc:
        typer.secho(f"error: {exc.message}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc


@app.callback()
def configure(verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@app.command("create-user")
def create_user(
    email: str,
    password: Annotated[str, typer.Option(prompt=True, hide_input=True, confirmation_prompt=True)],
    admin: Annotated[bool, typer.Option("--admin", help="grant admin rights")] = False,
) -> None:
    """Create a user account."""

    async def work(_: Settings, factory: async_sessionmaker[AsyncSession]) -> int:
        async with session_scope(factory) as session:
            user = await users.create_user(session, email, password, is_admin=admin)
            return user.id

    user_id = _run(work)
    typer.echo(f"created user {user_id} <{users.normalize_email(email)}>")


async def _resolve_feed_id(session: AsyncSession, target: str, settings: Settings) -> int:
    if target.isdigit():
        return int(target)
    try:
        url = normalize_feed_url(target, allow_private=True)
    except InvalidFeedURLError as exc:
        raise ServiceError(str(exc)) from exc
    feed_id = await session.scalar(select(Feed.id).where(Feed.url == url))
    if feed_id is None:
        raise ServiceError(f"no feed with URL {url}")
    return feed_id


@app.command("refresh-feed")
def refresh(
    target: Annotated[str, typer.Argument(help="feed id or URL")],
    force: Annotated[
        bool, typer.Option(help="ignore ETag/Last-Modified and disabled status")
    ] = False,
) -> None:
    """Fetch one feed now, in this process, bypassing the queue."""

    async def work(settings: Settings, factory: async_sessionmaker[AsyncSession]) -> RefreshStatus:
        async with factory() as session:
            feed_id = await _resolve_feed_id(session, target, settings)
        async with make_client(settings) as client:
            outcome = await refresh_feed(factory, client, settings, feed_id, force=force)
        typer.echo(
            f"feed {feed_id}: {outcome.status} "
            f"(new {outcome.inserted}, updated {outcome.updated})"
            + (f" error: {outcome.error}" if outcome.error else "")
        )
        return outcome.status

    status = _run(work)
    if status in (RefreshStatus.ERROR, RefreshStatus.DISABLED, RefreshStatus.SKIPPED):
        raise typer.Exit(2)


@app.command("import-opml")
def import_opml(
    email: Annotated[str, typer.Argument(help="user to import into")],
    path: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
) -> None:
    """Subscribe a user to every feed in an OPML file."""

    async def work(settings: Settings, factory: async_sessionmaker[AsyncSession]) -> None:
        async with session_scope(factory) as session:
            user = await users.get_by_email(session, email)
            if user is None:
                raise ServiceError(f"no user {email}")
            try:
                result = await opml_io.import_opml(
                    session,
                    user,
                    path.read_bytes(),
                    allow_private=settings.allow_private_networks,
                )
            except OPMLError as exc:
                raise ServiceError(f"invalid OPML: {exc}") from exc
        typer.echo(
            f"added {result.added}, already subscribed {result.already_subscribed}, "
            f"invalid {len(result.invalid)}"
        )
        for url in result.invalid:
            typer.echo(f"  skipped invalid URL: {url}", err=True)

    _run(work)


@app.command("export-opml")
def export_opml(
    email: str,
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    """Write a user's subscriptions as OPML (stdout by default)."""

    async def work(_: Settings, factory: async_sessionmaker[AsyncSession]) -> bytes:
        async with factory() as session:
            user = await users.get_by_email(session, email)
            if user is None:
                raise ServiceError(f"no user {email}")
            return await opml_io.export_opml(session, user)

    document = _run(work)
    if output is None:
        typer.echo(document.decode("utf-8"))
    else:
        output.write_bytes(document)


@app.command()
def prune(
    days: Annotated[
        int | None, typer.Option(help="override FEEDHUB_ENTRIES_RETENTION_DAYS")
    ] = None,
) -> None:
    """Delete unstarred entries older than the retention window."""

    async def work(settings: Settings, factory: async_sessionmaker[AsyncSession]) -> int:
        cutoff = datetime.now(UTC) - timedelta(days=days or settings.entries_retention_days)
        async with session_scope(factory) as session:
            return await ingest.prune_entries(session, older_than=cutoff)

    typer.echo(f"deleted {_run(work)} entries")


@app.command()
def worker() -> None:
    """Run the background fetcher (scheduler + refresh consumers)."""
    asyncio.run(run_worker(get_settings()))


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 9000,
    reload: bool = False,
) -> None:
    """Run the HTTP API with uvicorn."""
    uvicorn.run("feedhub.api.app:app_factory", factory=True, host=host, port=port, reload=reload)
