"""A small reliable Redis work queue of feed ids to refresh.

Layout (all keys under a prefix):
  <p>:pending     LIST of feed ids waiting to be fetched
  <p>:queued      SET mirroring pending, so a feed is never queued twice
  <p>:processing  LIST of ids a worker has claimed but not acknowledged yet
  <p>:lock:<id>   per-feed lock with a TTL, guards against two workers on one feed
"""

from typing import Protocol

from redis.asyncio import Redis

DEFAULT_PREFIX = "feedhub:refresh"
LOCK_TTL_SECONDS = 300

# Pushes only when the id is not already queued; both writes happen atomically.
_ENQUEUE_SCRIPT = """
if redis.call('SADD', KEYS[1], ARGV[1]) == 1 then
  redis.call('LPUSH', KEYS[2], ARGV[1])
  return 1
end
return 0
"""

_RELEASE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


class RefreshQueue(Protocol):
    async def enqueue(self, feed_id: int) -> bool: ...


class RedisRefreshQueue:
    def __init__(self, redis: Redis, prefix: str = DEFAULT_PREFIX) -> None:
        self.redis = redis
        self.prefix = prefix
        self.pending_key = f"{prefix}:pending"
        self.queued_key = f"{prefix}:queued"
        self.processing_key = f"{prefix}:processing"
        self._enqueue = redis.register_script(_ENQUEUE_SCRIPT)
        self._release = redis.register_script(_RELEASE_SCRIPT)

    def _lock_key(self, feed_id: int) -> str:
        return f"{self.prefix}:lock:{feed_id}"

    async def enqueue(self, feed_id: int) -> bool:
        """Queue a feed; returns False when it was already waiting."""
        added = await self._enqueue(keys=[self.queued_key, self.pending_key], args=[feed_id])
        return bool(added)

    async def enqueue_many(self, feed_ids: list[int]) -> int:
        count = 0
        for feed_id in feed_ids:
            count += await self.enqueue(feed_id)
        return count

    async def claim(self, wait_seconds: int = 1) -> int | None:
        """Block until a feed id is available and move it to the processing list."""
        raw = await self.redis.blmove(
            self.pending_key, self.processing_key, wait_seconds, src="RIGHT", dest="LEFT"
        )
        if raw is None:
            return None
        await self.redis.srem(self.queued_key, raw)
        return int(raw)

    async def ack(self, feed_id: int) -> None:
        await self.redis.lrem(self.processing_key, 1, str(feed_id))

    async def acquire_lock(self, feed_id: int, token: str) -> bool:
        return bool(
            await self.redis.set(self._lock_key(feed_id), token, nx=True, ex=LOCK_TTL_SECONDS)
        )

    async def release_lock(self, feed_id: int, token: str) -> None:
        # Only drop the lock if it is still ours; it may have expired and been re-taken.
        await self._release(keys=[self._lock_key(feed_id)], args=[token])

    async def recover(self) -> int:
        """Re-queue claimed ids whose worker died (claimed, but no live lock). Safe to run
        while other workers are busy, since their in-flight feeds still hold a lock."""
        recovered = 0
        for raw in await self.redis.lrange(self.processing_key, 0, -1):
            feed_id = int(raw)
            if await self.redis.exists(self._lock_key(feed_id)):
                continue
            if await self.redis.lrem(self.processing_key, 1, str(feed_id)):
                recovered += await self.enqueue(feed_id)
        return recovered

    async def depth(self) -> int:
        return int(await self.redis.llen(self.pending_key))

    async def in_flight(self) -> int:
        return int(await self.redis.llen(self.processing_key))
