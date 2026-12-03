import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import respx
from redis.asyncio import Redis
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.config import Settings
from feedhub.fetcher.queue import RedisRefreshQueue
from feedhub.fetcher.refresh import RefreshStatus
from feedhub.fetcher.scheduler import LEASE, due_feed_ids, schedule_due, try_lead
from feedhub.fetcher.worker import Worker
from feedhub.models import Entry, Feed, FeedStatus, User
from feedhub.services import library
from tests.conftest import make_test_settings
from tests.helpers import fixture_bytes

NOW = datetime(2024, 6, 1, tzinfo=UTC)


class TestQueue:
    async def test_enqueue_is_idempotent_until_claimed(self, queue: RedisRefreshQueue) -> None:
        assert await queue.enqueue(1)
        assert not await queue.enqueue(1)
        assert await queue.enqueue(2)
        assert await queue.depth() == 2
        assert await queue.claim() == 1
        # Once claimed it may be queued again (e.g. a manual refresh while fetching).
        assert await queue.enqueue(1)
        assert await queue.claim() == 2
        assert await queue.claim() == 1
        assert await queue.in_flight() == 3
        await queue.ack(1)
        await queue.ack(2)
        await queue.ack(1)
        assert await queue.in_flight() == 0

    async def test_claim_times_out_on_empty_queue(self, queue: RedisRefreshQueue) -> None:
        assert await queue.claim(wait_seconds=1) is None

    async def test_enqueue_many(self, queue: RedisRefreshQueue) -> None:
        assert await queue.enqueue_many([5, 6, 5, 7]) == 3

    async def test_locks(self, queue: RedisRefreshQueue) -> None:
        assert await queue.acquire_lock(9, "a")
        assert not await queue.acquire_lock(9, "b")
        await queue.release_lock(9, "b")
        assert not await queue.acquire_lock(9, "b")
        await queue.release_lock(9, "a")
        assert await queue.acquire_lock(9, "b")

    async def test_recover_only_unlocked_claims(self, queue: RedisRefreshQueue) -> None:
        await queue.enqueue_many([1, 2])
        await queue.claim()
        await queue.claim()
        # Feed 2 is still being worked on by a live worker.
        await queue.acquire_lock(2, "live")
        assert await queue.recover() == 1
        assert await queue.depth() == 1
        assert await queue.in_flight() == 1
        assert await queue.claim() == 1


async def subscribed_feed(factory: async_sessionmaker[AsyncSession], user: User, url: str) -> int:
    async with factory() as session:
        sub, _ = await library.subscribe(session, user, url)
        await session.commit()
        return sub.feed_id


class TestScheduler:
    async def test_only_due_active_subscribed_feeds(
        self, factory: async_sessionmaker[AsyncSession], user: User
    ) -> None:
        due = await subscribed_feed(factory, user, "https://due.example/feed")
        later = await subscribed_feed(factory, user, "https://later.example/feed")
        disabled = await subscribed_feed(factory, user, "https://disabled.example/feed")
        async with factory() as session:
            orphan, _ = await library.get_or_create_feed(session, "https://orphan.example/feed")
            await session.execute(
                update(Feed)
                .where(Feed.id.in_([due, disabled, orphan.id]))
                .values(next_fetch_at=NOW - timedelta(minutes=1))
            )
            await session.execute(
                update(Feed).where(Feed.id == later).values(next_fetch_at=NOW + timedelta(hours=1))
            )
            await session.execute(
                update(Feed).where(Feed.id == disabled).values(status=FeedStatus.DISABLED)
            )
            await session.commit()
        async with factory() as session:
            assert await due_feed_ids(session, NOW, 100) == [due]

    async def test_schedule_due_enqueues_and_leases(
        self,
        factory: async_sessionmaker[AsyncSession],
        queue: RedisRefreshQueue,
        user: User,
    ) -> None:
        ids = [await subscribed_feed(factory, user, f"https://s{i}.example/feed") for i in range(3)]
        async with factory() as session:
            await session.execute(update(Feed).values(next_fetch_at=NOW - timedelta(seconds=1)))
            await session.commit()

        assert await schedule_due(factory, queue, batch_size=2, now=NOW) == 2
        assert await schedule_due(factory, queue, batch_size=2, now=NOW) == 1
        # Everything is leased now, so nothing is due on the next tick.
        assert await schedule_due(factory, queue, batch_size=2, now=NOW) == 0
        assert await queue.depth() == 3
        async with factory() as session:
            leases = set((await session.scalars(select(Feed.next_fetch_at))).all())
        assert leases == {NOW + LEASE}
        claimed = {await queue.claim() for _ in ids}
        assert claimed == set(ids)

    async def test_single_leader(self, queue: RedisRefreshQueue) -> None:
        assert await try_lead(queue, "worker-a", 10)
        assert not await try_lead(queue, "worker-b", 10)
        assert await try_lead(queue, "worker-a", 10)
        await queue.redis.delete("feedhub:scheduler:leader")
        assert await try_lead(queue, "worker-b", 10)


class TestWorker:
    async def test_process_one(
        self,
        factory: async_sessionmaker[AsyncSession],
        queue: RedisRefreshQueue,
        http: httpx.AsyncClient,
        settings: Settings,
        user: User,
        respx_mock: respx.MockRouter,
    ) -> None:
        feed_id = await subscribed_feed(factory, user, "https://w.example/feed")
        respx_mock.get("https://w.example/feed").respond(200, content=fixture_bytes("rss2.xml"))
        worker = Worker(settings, factory, queue, http)
        assert await worker.process_one(wait_seconds=1) is None
        await queue.enqueue(feed_id)
        outcome = await worker.process_one()
        assert outcome is not None
        assert (outcome.status, outcome.inserted) == (RefreshStatus.UPDATED, 3)
        assert await queue.in_flight() == 0
        assert not await queue.redis.exists(f"{queue.prefix}:lock:{feed_id}")

    async def test_locked_feed_is_skipped(
        self,
        factory: async_sessionmaker[AsyncSession],
        queue: RedisRefreshQueue,
        http: httpx.AsyncClient,
        settings: Settings,
    ) -> None:
        await queue.enqueue(77)
        await queue.acquire_lock(77, "someone-else")
        worker = Worker(settings, factory, queue, http)
        assert await worker.process_one() is None
        assert await queue.in_flight() == 0

    async def test_run_until_stopped(
        self,
        factory: async_sessionmaker[AsyncSession],
        redis: Redis,
        http: httpx.AsyncClient,
        user: User,
        respx_mock: respx.MockRouter,
    ) -> None:
        settings = make_test_settings(worker_concurrency=2, scheduler_tick_seconds=0.2)
        queue = RedisRefreshQueue(redis)  # the scheduler uses the default prefix
        urls = [f"https://run{i}.example/feed" for i in range(3)]
        for url in urls:
            await subscribed_feed(factory, user, url)
            respx_mock.get(url).respond(200, content=fixture_bytes("atom.xml"))

        worker = Worker(settings, factory, queue, http)
        task = asyncio.create_task(worker.run())
        try:
            async with asyncio.timeout(15):
                while True:
                    async with factory() as session:
                        count = await session.scalar(select(func.count()).select_from(Entry))
                    if count == 9:
                        break
                    await asyncio.sleep(0.1)
        finally:
            worker.stop()
            await asyncio.wait_for(task, timeout=10)
        async with factory() as session:
            feeds = (await session.scalars(select(Feed))).all()
        assert all(f.last_success_at is not None for f in feeds)
        assert all(f.next_fetch_at > datetime.now(UTC) for f in feeds)
