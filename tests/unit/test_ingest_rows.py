from datetime import UTC, datetime

from feedhub.parsing import ParsedEntry
from feedhub.services.ingest import build_row, dedupe, entry_identity, guid_hash

NOW = datetime(2024, 5, 1, tzinfo=UTC)


def test_identity_prefers_guid_then_link_then_title() -> None:
    assert entry_identity(ParsedEntry(guid=" g1 ", url="https://x/1")) == "guid:g1"
    assert entry_identity(ParsedEntry(url="https://x/1", title="t")) == "link:https://x/1"
    assert entry_identity(ParsedEntry(title="t", published=NOW)) == (
        "title:t|2024-05-01T00:00:00+00:00"
    )
    assert entry_identity(ParsedEntry(content="<p>c</p>")).startswith("content:")


def test_guid_hash_is_stable_and_distinct() -> None:
    a = ParsedEntry(guid="a")
    assert guid_hash(a) == guid_hash(ParsedEntry(guid="a", title="different"))
    assert guid_hash(a) != guid_hash(ParsedEntry(url="a"))
    assert len(guid_hash(a)) == 64


def test_dedupe_keeps_first_occurrence() -> None:
    entries = [
        ParsedEntry(guid="1", title="first"),
        ParsedEntry(guid="2"),
        ParsedEntry(guid="1", title="again"),
        ParsedEntry(url="https://x/3"),
        ParsedEntry(url="https://x/3"),
    ]
    unique, skipped = dedupe(entries)
    assert [e.title for e in unique] == ["first", None, None]
    assert skipped == 2


def test_build_row_sanitizes_and_extracts() -> None:
    entry = ParsedEntry(
        guid="g",
        url="https://blog.example/post",
        title="  Hello\n   world ",
        content='<p>Body <a href="/x">link</a></p><script>bad()</script>',
        author="A" * 600,
    )
    row = build_row(entry, feed_id=7, base_url="https://blog.example/", fetched_at=NOW)
    assert row["feed_id"] == 7
    assert row["guid"] == "g"
    assert row["title"] == "Hello world"
    assert row["content_html"] == (
        '<p>Body <a href="https://blog.example/x" rel="noopener noreferrer nofollow">link</a></p>'
    )
    assert row["content_text"] == "Body link"
    assert row["summary"] == "Body link"
    assert row["published_at"] == NOW
    assert len(row["author"]) == 512


def test_build_row_uses_xml_base_and_title_fallback() -> None:
    entry = ParsedEntry(
        guid="g",
        url="https://elsewhere.example/a/b",
        base_url="https://atom.example/blog/",
        content='<img src="pic.png" alt="">' + "<p>" + "word " * 40 + "</p>",
    )
    row = build_row(entry, feed_id=1, base_url="", fetched_at=NOW)
    assert 'src="https://atom.example/blog/pic.png"' in row["content_html"]
    assert row["title"].endswith("…")
    assert len(row["title"]) <= 81


def test_content_hash_changes_with_content() -> None:
    base = ParsedEntry(guid="g", title="t", content="<p>a</p>")
    changed = ParsedEntry(guid="g", title="t", content="<p>b</p>")
    a = build_row(base, feed_id=1, base_url="", fetched_at=NOW)
    b = build_row(changed, feed_id=1, base_url="", fetched_at=NOW)
    assert a["guid_hash"] == b["guid_hash"]
    assert a["content_hash"] != b["content_hash"]
