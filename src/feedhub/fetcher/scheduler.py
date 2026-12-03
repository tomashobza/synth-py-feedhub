"""Find feeds that are due and put them on the refresh queue."""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.db import session_scope
from feedhub.fetcher.queue import RedisRefreshQueue
from feedhub.models import Feed, FeedStatus, Subscription

logger = logging.getLogger(__name__)

# A queued feed is pushed this far into the future, so a slow queue doesn't make later ticks
# enqueue it again. A successful or failed refresh overwrites it with the real next time.
LEASE = timedelta(minutes=15)
LEADER_KEY = "feedhub:scheduler:leader"


async def due_feed_ids(session: AsyncSession, now: datetime, limit: int) -> list[int]:
    has_subscribers = exists().where(Subscription.feed_id == Feed.id)
    stmt = (
        select(Feed.id)
        .where(Feed.status == FeedStatus.ACTIVE, Feed.next_fetch_at <= now, has_subscribers)
        .order_by(Feed.next_fetch_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return list((await session.scalars(stmt)).all())


async def schedule_due(
    factory: async_sessionmaker[AsyncSession],
    queue: RedisRefreshQueue,
    *,
    batch_size: int,
    now: datetime | None = None,
) -> int:
    now = now or datetime.now(UTC)
    async with session_scope(factory) as session:
        ids = await due_feed_ids(session, now, batch_size)
        if not ids:
            return 0
        await session.execute(
            update(Feed).where(Feed.id.in_(ids)).values(next_fetch_at=now + LEASE)
        )
    queued = await queue.enqueue_many(ids)
    logger.info("scheduled %s due feeds (%s newly queued)", len(ids), queued)
    return len(ids)


async def try_lead(queue: RedisRefreshQueue, worker_id: str, ttl_seconds: int) -> bool:
    """Only one worker runs the scheduler per tick; others just consume."""
    redis = queue.redis
    if await redis.set(LEADER_KEY, worker_id, nx=True, ex=ttl_seconds):
        return True
    current = await redis.get(LEADER_KEY)
    if current in (worker_id, worker_id.encode()):
        await redis.expire(LEADER_KEY, ttl_seconds)
        return True
    return False
