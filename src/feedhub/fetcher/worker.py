"""Long-running worker: scheduler loop plus N concurrent refresh consumers."""

import asyncio
import contextlib
import logging
import os
import signal
import socket
import uuid
from dataclasses import dataclass

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.config import Settings
from feedhub.db import make_engine, make_sessionmaker
from feedhub.fetcher.http import make_client
from feedhub.fetcher.queue import RedisRefreshQueue
from feedhub.fetcher.refresh import RefreshOutcome, refresh_feed
from feedhub.fetcher.scheduler import schedule_due, try_lead

logger = logging.getLogger(__name__)


@dataclass
class Worker:
    settings: Settings
    factory: async_sessionmaker[AsyncSession]
    queue: RedisRefreshQueue
    client: httpx.AsyncClient
    worker_id: str = ""

    def __post_init__(self) -> None:
        if not self.worker_id:
            self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._stopping = asyncio.Event()

    def stop(self) -> None:
        self._stopping.set()

    async def process_one(self, wait_seconds: int = 1) -> RefreshOutcome | None:
        """Claim and refresh a single feed. Returns None when the queue stayed empty."""
        feed_id = await self.queue.claim(wait_seconds)
        if feed_id is None:
            return None
        token = uuid.uuid4().hex
        try:
            if not await self.queue.acquire_lock(feed_id, token):
                logger.debug("feed %s is locked by another worker", feed_id)
                return None
            try:
                outcome = await refresh_feed(self.factory, self.client, self.settings, feed_id)
            finally:
                await self.queue.release_lock(feed_id, token)
        finally:
            await self.queue.ack(feed_id)
        logger.info(
            "feed %s: %s (+%s ~%s)",
            feed_id,
            outcome.status,
            outcome.inserted,
            outcome.updated,
        )
        return outcome

    async def _consume(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.process_one()
            except Exception:
                # One bad feed or a DB hiccup must not kill the consumer.
                logger.exception("refresh failed")
                await asyncio.sleep(1)

    async def _schedule(self) -> None:
        tick = self.settings.scheduler_tick_seconds
        while not self._stopping.is_set():
            try:
                if await try_lead(self.queue, self.worker_id, int(tick * 3) + 1):
                    await schedule_due(
                        self.factory, self.queue, batch_size=self.settings.scheduler_batch_size
                    )
            except Exception:
                logger.exception("scheduler tick failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), timeout=tick)

    async def run(self) -> None:
        recovered = await self.queue.recover()
        if recovered:
            logger.info("re-queued %s feeds abandoned by a previous worker", recovered)
        logger.info(
            "worker %s started with %s consumers", self.worker_id, self.settings.worker_concurrency
        )
        async with asyncio.TaskGroup() as group:
            group.create_task(self._schedule())
            for _ in range(self.settings.worker_concurrency):
                group.create_task(self._consume())
        logger.info("worker %s stopped", self.worker_id)


async def run_worker(settings: Settings) -> None:
    engine = make_engine(settings.database_url)
    redis = Redis.from_url(settings.redis_url)
    try:
        async with make_client(settings) as client:
            worker = Worker(settings, make_sessionmaker(engine), RedisRefreshQueue(redis), client)
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, worker.stop)
            await worker.run()
    finally:
        await redis.aclose()
        await engine.dispose()
