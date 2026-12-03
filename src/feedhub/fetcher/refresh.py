"""Fetch one feed, store its new entries and schedule the next poll."""

import enum
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.config import Settings
from feedhub.db import session_scope
from feedhub.fetcher.backoff import next_fetch_at
from feedhub.fetcher.http import FetchError, FetchResult, fetch_feed
from feedhub.models import Feed, FeedStatus
from feedhub.parsing import FeedParseError, parse_feed
from feedhub.services.ingest import store_entries

logger = logging.getLogger(__name__)

MAX_ERROR_LENGTH = 1000


class RefreshStatus(enum.StrEnum):
    UPDATED = "updated"
    NOT_MODIFIED = "not_modified"
    ERROR = "error"
    DISABLED = "disabled"
    SKIPPED = "skipped"


@dataclass(slots=True)
class RefreshOutcome:
    status: RefreshStatus
    feed_id: int
    inserted: int = 0
    updated: int = 0
    error: str | None = None
    next_fetch_at: datetime | None = None


@dataclass(slots=True)
class _Snapshot:
    url: str
    etag: str | None
    last_modified: str | None


async def _snapshot(
    factory: async_sessionmaker[AsyncSession], feed_id: int, force: bool
) -> _Snapshot | None:
    async with factory() as session:
        feed = await session.get(Feed, feed_id)
        if feed is None or (feed.status is FeedStatus.DISABLED and not force):
            return None
        # A forced refresh re-downloads everything, e.g. after a parser fix.
        if force:
            return _Snapshot(feed.url, None, None)
        return _Snapshot(feed.url, feed.etag, feed.last_modified)


def _record_failure(
    feed: Feed,
    message: str,
    now: datetime,
    settings: Settings,
    rand: Callable[[], float],
    retry_after: int | None = None,
) -> RefreshOutcome:
    feed.error_count += 1
    feed.last_error = message[:MAX_ERROR_LENGTH]
    feed.last_fetched_at = now
    if feed.error_count >= settings.max_errors_before_disable:
        feed.status = FeedStatus.DISABLED
    feed.next_fetch_at = next_fetch_at(
        now,
        settings,
        error_count=feed.error_count,
        retry_after_seconds=retry_after,
        rand=rand,
    )
    logger.info("feed %s failed (%s errors): %s", feed.id, feed.error_count, message)
    status = RefreshStatus.DISABLED if feed.status is FeedStatus.DISABLED else RefreshStatus.ERROR
    return RefreshOutcome(status, feed.id, error=feed.last_error, next_fetch_at=feed.next_fetch_at)


def _record_success(
    feed: Feed, now: datetime, settings: Settings, rand: Callable[[], float]
) -> None:
    feed.error_count = 0
    feed.last_error = None
    feed.last_fetched_at = now
    feed.last_success_at = now
    feed.status = FeedStatus.ACTIVE
    feed.next_fetch_at = next_fetch_at(
        now, settings, error_count=0, ttl_seconds=feed.ttl_seconds, rand=rand
    )


async def _apply_redirect(session: AsyncSession, feed: Feed, new_url: str) -> None:
    taken = await session.scalar(select(Feed.id).where(Feed.url == new_url, Feed.id != feed.id))
    if taken is None:
        logger.info("feed %s moved permanently to %s", feed.id, new_url)
        feed.url = new_url
    else:
        # shortcut: two Feed rows now point at the same document; merging their subscriptions
        # and entries is left to an admin. Do it automatically if this shows up in practice.
        logger.warning("feed %s redirects to %s, already feed %s", feed.id, new_url, taken)


async def _apply_result(
    session: AsyncSession,
    feed: Feed,
    result: FetchResult,
    now: datetime,
    settings: Settings,
    rand: Callable[[], float],
) -> RefreshOutcome:
    if result.permanent_redirect:
        await _apply_redirect(session, feed, result.permanent_redirect)

    if result.not_modified:
        _record_success(feed, now, settings, rand)
        return RefreshOutcome(RefreshStatus.NOT_MODIFIED, feed.id, next_fetch_at=feed.next_fetch_at)

    if result.status_code == 410:
        feed.status = FeedStatus.DISABLED
        feed.last_error = "410 Gone: the publisher removed this feed"
        feed.last_fetched_at = now
        return RefreshOutcome(RefreshStatus.DISABLED, feed.id, error=feed.last_error)

    if not result.ok or result.content is None:
        return _record_failure(
            feed,
            f"HTTP {result.status_code}",
            now,
            settings,
            rand,
            retry_after=result.retry_after_seconds,
        )

    try:
        parsed = parse_feed(result.content, result.final_url, result.content_type)
    except FeedParseError as exc:
        return _record_failure(feed, f"parse error: {exc}", now, settings, rand)

    feed.title = parsed.title[:1024] if parsed.title else feed.title
    feed.site_url = parsed.site_url[:2048] if parsed.site_url else feed.site_url
    feed.description = parsed.description or feed.description
    feed.ttl_seconds = parsed.ttl_seconds or result.max_age_seconds
    feed.etag = result.etag[:512] if result.etag else None
    feed.last_modified = result.last_modified[:128] if result.last_modified else None
    stored = await store_entries(
        session,
        feed_id=feed.id,
        entries=parsed.entries,
        base_url=parsed.site_url or result.final_url,
        fetched_at=now,
    )
    _record_success(feed, now, settings, rand)
    return RefreshOutcome(
        RefreshStatus.UPDATED,
        feed.id,
        inserted=stored.inserted,
        updated=stored.updated,
        next_fetch_at=feed.next_fetch_at,
    )


async def refresh_feed(
    factory: async_sessionmaker[AsyncSession],
    client: httpx.AsyncClient,
    settings: Settings,
    feed_id: int,
    *,
    force: bool = False,
    now: datetime | None = None,
    rand: Callable[[], float] = random.random,
) -> RefreshOutcome:
    """Poll one feed. Never raises for remote-side problems; they are recorded on the feed."""
    snapshot = await _snapshot(factory, feed_id, force)
    if snapshot is None:
        return RefreshOutcome(RefreshStatus.SKIPPED, feed_id)

    # The HTTP request happens outside any transaction so slow servers don't hold DB locks.
    fetched: FetchResult | FetchError
    try:
        fetched = await fetch_feed(
            client,
            snapshot.url,
            settings,
            etag=snapshot.etag,
            last_modified=snapshot.last_modified,
        )
    except FetchError as exc:
        fetched = exc

    now = now or datetime.now(UTC)
    async with session_scope(factory) as session:
        feed = await session.get(Feed, feed_id, with_for_update=True)
        if feed is None:
            return RefreshOutcome(RefreshStatus.SKIPPED, feed_id)
        if isinstance(fetched, FetchError):
            return _record_failure(feed, str(fetched), now, settings, rand)
        return await _apply_result(session, feed, fetched, now, settings, rand)
