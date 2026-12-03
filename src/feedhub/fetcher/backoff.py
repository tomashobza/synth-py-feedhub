"""When to poll a feed next."""

import random
from collections.abc import Callable
from datetime import datetime, timedelta

from feedhub.config import Settings

JITTER = 0.1


def _jittered(seconds: float, rand: Callable[[], float]) -> float:
    # Spread polls so feeds added together (e.g. one OPML import) don't stay in lockstep.
    return seconds * (1 - JITTER + 2 * JITTER * rand())


def success_delay(settings: Settings, ttl_seconds: int | None) -> float:
    interval = float(settings.poll_interval_seconds)
    if ttl_seconds:
        interval = max(interval, float(ttl_seconds))
    return min(max(interval, settings.min_poll_interval_seconds), settings.max_backoff_seconds)


def error_delay(settings: Settings, error_count: int) -> float:
    """Exponential backoff: base, 2x, 4x, ... capped at max_backoff_seconds."""
    exponent = max(0, min(error_count - 1, 32))
    base = max(settings.min_poll_interval_seconds, 60)
    return float(min(base * (2**exponent), settings.max_backoff_seconds))


def next_fetch_at(
    now: datetime,
    settings: Settings,
    *,
    error_count: int,
    ttl_seconds: int | None = None,
    retry_after_seconds: int | None = None,
    rand: Callable[[], float] = random.random,
) -> datetime:
    delay = (
        error_delay(settings, error_count)
        if error_count > 0
        else success_delay(settings, ttl_seconds)
    )
    delay = _jittered(delay, rand)
    if retry_after_seconds is not None:
        # Honour the server's Retry-After, but never let it park a feed for longer than the cap.
        delay = max(delay, min(float(retry_after_seconds), settings.max_backoff_seconds))
    return now + timedelta(seconds=delay)
