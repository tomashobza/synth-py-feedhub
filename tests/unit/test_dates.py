from datetime import UTC, datetime, timedelta

import pytest

from feedhub.parsing.dates import parse_date


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Tue, 02 Jan 2024 15:04:05 GMT", datetime(2024, 1, 2, 15, 4, 5, tzinfo=UTC)),
        ("Tue, 02 Jan 2024 15:04:05 +0200", datetime(2024, 1, 2, 13, 4, 5, tzinfo=UTC)),
        ("02 Jan 2024 15:04 EST", datetime(2024, 1, 2, 20, 4, tzinfo=UTC)),
        ("Tue, 02 Jan 2024 15:04:05 CEST", datetime(2024, 1, 2, 13, 4, 5, tzinfo=UTC)),
        ("Tue, 02 Jan 2024 15:04:05 IST", datetime(2024, 1, 2, 9, 34, 5, tzinfo=UTC)),
        ("2024-01-02T15:04:05Z", datetime(2024, 1, 2, 15, 4, 5, tzinfo=UTC)),
        ("2024-01-02T15:04:05z", datetime(2024, 1, 2, 15, 4, 5, tzinfo=UTC)),
        ("2024-01-02T15:04:05+01:00", datetime(2024, 1, 2, 14, 4, 5, tzinfo=UTC)),
        ("2024-01-02T15:04:05+0100", datetime(2024, 1, 2, 14, 4, 5, tzinfo=UTC)),
        ("2024-01-02 15:04:05", datetime(2024, 1, 2, 15, 4, 5, tzinfo=UTC)),
        ("2024-01-02", datetime(2024, 1, 2, tzinfo=UTC)),
        (
            "2024-01-02T15:04:05.123456789Z",
            datetime(2024, 1, 2, 15, 4, 5, 123456, tzinfo=UTC),
        ),
        ("  Tue,  02 Jan 2024\n 15:04:05 GMT ", datetime(2024, 1, 2, 15, 4, 5, tzinfo=UTC)),
    ],
)
def test_parses_common_formats(raw: str, expected: datetime) -> None:
    assert parse_date(raw) == expected


@pytest.mark.parametrize(
    "raw", [None, "", "   ", "yesterday", "32/13/2024", "0001-01-01T00:00:00Z"]
)
def test_unparseable_or_bogus_dates_are_none(raw: str | None) -> None:
    assert parse_date(raw) is None


def test_far_future_dates_are_rejected() -> None:
    future = (datetime.now(UTC) + timedelta(days=365 * 5)).isoformat()
    assert parse_date(future) is None


def test_result_is_always_utc() -> None:
    parsed = parse_date("2024-06-01T12:00:00-07:00")
    assert parsed is not None
    assert parsed.tzinfo is UTC
    assert parsed.hour == 19
