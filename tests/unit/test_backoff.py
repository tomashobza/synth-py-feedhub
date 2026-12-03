from datetime import UTC, datetime, timedelta

import pytest

from feedhub.config import Settings
from feedhub.fetcher.backoff import error_delay, next_fetch_at, success_delay

NOW = datetime(2024, 1, 1, tzinfo=UTC)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        poll_interval_seconds=1800,
        min_poll_interval_seconds=300,
        max_backoff_seconds=86400,
    )


def no_jitter() -> float:
    return 0.5


def test_success_uses_poll_interval(settings: Settings) -> None:
    assert success_delay(settings, None) == 1800


def test_ttl_can_only_slow_polling_down(settings: Settings) -> None:
    assert success_delay(settings, 7200) == 7200
    assert success_delay(settings, 60) == 1800


def test_ttl_is_capped(settings: Settings) -> None:
    assert success_delay(settings, 10 * 86400) == 86400


@pytest.mark.parametrize(
    ("errors", "expected"),
    [(1, 300), (2, 600), (3, 1200), (4, 2400), (9, 76800), (10, 86400), (1000, 86400)],
)
def test_error_backoff_is_exponential_and_capped(
    settings: Settings, errors: int, expected: int
) -> None:
    assert error_delay(settings, errors) == expected


def test_next_fetch_without_jitter(settings: Settings) -> None:
    assert next_fetch_at(NOW, settings, error_count=0, rand=no_jitter) == NOW + timedelta(
        seconds=1800
    )
    assert next_fetch_at(NOW, settings, error_count=3, rand=no_jitter) == NOW + timedelta(
        seconds=1200
    )


@pytest.mark.parametrize("rand", [0.0, 0.25, 0.999])
def test_jitter_stays_within_ten_percent(settings: Settings, rand: float) -> None:
    when = next_fetch_at(NOW, settings, error_count=0, rand=lambda: rand)
    delay = (when - NOW).total_seconds()
    assert 1620 <= delay <= 1980


def test_retry_after_extends_but_is_capped(settings: Settings) -> None:
    longer = next_fetch_at(NOW, settings, error_count=1, retry_after_seconds=7200, rand=no_jitter)
    assert longer == NOW + timedelta(seconds=7200)
    shorter = next_fetch_at(NOW, settings, error_count=1, retry_after_seconds=10, rand=no_jitter)
    assert shorter == NOW + timedelta(seconds=300)
    huge = next_fetch_at(NOW, settings, error_count=1, retry_after_seconds=10**9, rand=no_jitter)
    assert huge == NOW + timedelta(seconds=86400)
