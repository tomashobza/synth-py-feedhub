from datetime import UTC, datetime

import pytest

from feedhub.services.entries import decode_cursor, encode_cursor
from feedhub.services.errors import InvalidInputError


def test_roundtrip() -> None:
    when = datetime(2024, 1, 2, 3, 4, 5, 678, tzinfo=UTC)
    assert decode_cursor(encode_cursor(when, 99)) == (when, 99)


@pytest.mark.parametrize(
    "cursor",
    ["", "!!!", "bm9waXBl", encode_cursor(datetime(2024, 1, 1, tzinfo=UTC), 1)[:-3] + "zzz"],
)
def test_garbage_is_rejected(cursor: str) -> None:
    with pytest.raises(InvalidInputError):
        decode_cursor(cursor)


def test_naive_timestamp_is_rejected() -> None:
    import base64

    raw = base64.urlsafe_b64encode(b"2024-01-01T00:00:00|5").decode()
    with pytest.raises(InvalidInputError):
        decode_cursor(raw)
