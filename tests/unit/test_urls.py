import pytest

from feedhub.urls import InvalidFeedURLError, normalize_feed_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://Example.COM/feed", "https://example.com/feed"),
        ("  http://example.com:80/rss  ", "http://example.com/rss"),
        ("https://example.com:443", "https://example.com/"),
        ("https://example.com:8443/x?y=1#frag", "https://example.com:8443/x?y=1"),
        ("example.com/feed", "http://example.com/feed"),
        ("feed://example.com/rss", "http://example.com/rss"),
        ("feed:https://example.com/rss", "https://example.com/rss"),
        ("https://bücher.example/feed", "https://xn--bcher-kva.example/feed"),
        ("https://example.com./feed", "https://example.com/feed"),
    ],
)
def test_normalizes(raw: str, expected: str) -> None:
    assert normalize_feed_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "ftp://example.com/feed",
        "javascript:alert(1)",
        "http://",
        "https://user:pw@example.com/feed",
        "http://example.com:99999/",
    ],
)
def test_rejects_invalid(raw: str) -> None:
    with pytest.raises(InvalidFeedURLError):
        normalize_feed_url(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "http://localhost/feed",
        "http://app.localhost/feed",
        "http://127.0.0.1/feed",
        "http://10.1.2.3/feed",
        "http://192.168.0.10/feed",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/feed",
        "http://0.0.0.0/",
    ],
)
def test_private_hosts_blocked_by_default(raw: str) -> None:
    with pytest.raises(InvalidFeedURLError, match="private"):
        normalize_feed_url(raw)


def test_private_hosts_allowed_when_enabled() -> None:
    assert normalize_feed_url("http://127.0.0.1:9000/f", allow_private=True) == (
        "http://127.0.0.1:9000/f"
    )
    assert normalize_feed_url("http://[::1]:8080/f", allow_private=True) == "http://[::1]:8080/f"
