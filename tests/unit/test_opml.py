from datetime import UTC, datetime

import pytest

from feedhub.opml import MAX_OUTLINES, OPMLError, OPMLFeed, parse_opml, render_opml
from tests.helpers import fixture_bytes


def test_parse_fixture() -> None:
    feeds = parse_opml(fixture_bytes("subscriptions.opml"))
    assert [f.url for f in feeds] == [
        "https://blog.example.com/feed.xml",
        "https://atom.example.com/blog/atom.xml",
        "https://json.example.com/feed.json",
        "ftp://files.example.com/feed",
    ]
    blog, atom, json_feed, _ = feeds
    assert blog.folder == "Tech"
    assert blog.title == "Example Blog"
    assert blog.site_url == "https://blog.example.com/"
    assert blog.tags == ["programming", "postgres"]
    # Nested folders flatten to the innermost name; attribute casing is irrelevant.
    assert atom.folder == "Nested"
    assert json_feed.folder is None
    assert json_feed.title == "JSON"


@pytest.mark.parametrize(
    ("doc", "message"),
    [
        (b"<rss/>", "not an OPML"),
        (b"<opml version='2.0'><head/></opml>", "no <body>"),
        (b"<opml><body>", "malformed"),
    ],
)
def test_invalid(doc: bytes, message: str) -> None:
    with pytest.raises(OPMLError, match=message):
        parse_opml(doc)


def test_too_many_outlines() -> None:
    outlines = "".join(
        f'<outline xmlUrl="https://e.example/{i}"/>' for i in range(MAX_OUTLINES + 1)
    )
    with pytest.raises(OPMLError, match="too many"):
        parse_opml(f"<opml><body>{outlines}</body></opml>".encode())


def test_render_roundtrip() -> None:
    feeds = [
        OPMLFeed(url="https://a.example/feed", title="A & B", folder="News", tags=["x", "y"]),
        OPMLFeed(url="https://b.example/feed", site_url="https://b.example/"),
        OPMLFeed(url="https://c.example/feed", title="C", folder="News"),
    ]
    document = render_opml(feeds, title="mine", created=datetime(2024, 1, 1, tzinfo=UTC))
    assert document.startswith(b"<?xml version='1.0' encoding='utf-8'?>")
    assert b"Mon, 01 Jan 2024 00:00:00 +0000" in document
    parsed = parse_opml(document)
    assert [(f.url, f.title, f.folder, f.tags, f.site_url) for f in parsed] == [
        ("https://a.example/feed", "A & B", "News", ["x", "y"], None),
        ("https://c.example/feed", "C", "News", [], None),
        ("https://b.example/feed", "https://b.example/feed", None, [], "https://b.example/"),
    ]
