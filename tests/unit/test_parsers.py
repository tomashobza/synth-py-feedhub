from datetime import UTC, datetime

import pytest

from feedhub.parsing import FeedKind, FeedParseError, parse_feed
from tests.helpers import fixture_bytes


class TestRSS:
    def test_channel_metadata(self) -> None:
        feed = parse_feed(fixture_bytes("rss2.xml"), "https://blog.example.com/feed.xml")
        assert feed.kind is FeedKind.RSS
        assert feed.title == "Example Engineering Blog"
        assert feed.site_url == "https://blog.example.com/"
        assert feed.description == "Posts about <systems> and software"
        assert feed.ttl_seconds == 3600

    def test_items(self) -> None:
        feed = parse_feed(fixture_bytes("rss2.xml"), "https://blog.example.com/feed.xml")
        first, second, third, duplicate = feed.entries
        assert first.guid == "post-1001"
        assert first.url == "https://blog.example.com/posts/fts"
        assert first.author == "Ada Lovelace"
        assert first.published == datetime(2024, 1, 2, 15, 4, 5, tzinfo=UTC)
        # content:encoded wins over description; description becomes the summary.
        assert first.content is not None
        assert "<b>tsvector</b>" in first.content
        assert first.summary == "Short teaser about tsvector."

        assert second.url == "https://blog.example.com/posts/second"
        assert second.author == "Bob Builder"
        assert second.content == "<p>Escaped <em>HTML</em> description</p>"
        assert second.summary is None

        assert third.guid is None
        assert third.url == "https://blog.example.com/posts/relative"
        assert third.published == datetime(2023, 12, 31, 13, 0, tzinfo=UTC)
        # Parsers keep duplicates; dedup happens at ingest.
        assert duplicate.guid == second.guid

    def test_html_entities_without_dtd_are_tolerated(self) -> None:
        feed = parse_feed(fixture_bytes("rss_entities.xml"))
        assert feed.title == "Café & Bar News"
        (entry,) = feed.entries
        assert entry.title == "Menu — today"
        assert entry.content == "Fresh\xa0bread © 2024 &bogus;"

    def test_missing_channel(self) -> None:
        with pytest.raises(FeedParseError, match="channel"):
            parse_feed(b'<rss version="2.0"></rss>')

    def test_bare_permalink_guid_becomes_link(self) -> None:
        doc = b"""<rss version="2.0"><channel><title>t</title>
        <item><guid>https://x.example/1</guid><title>a</title></item>
        <item><guid isPermaLink="false">https://x.example/2</guid><title>b</title></item>
        </channel></rss>"""
        first, second = parse_feed(doc).entries
        assert first.url == "https://x.example/1"
        assert second.url is None

    def test_title_markup_is_flattened(self) -> None:
        doc = b"""<rss version="2.0"><channel><title>t</title>
        <item><title>&lt;b&gt;Bold&lt;/b&gt; AT&amp;amp;T</title></item></channel></rss>"""
        (entry,) = parse_feed(doc).entries
        assert entry.title == "Bold AT&T"

    def test_invalid_ttl_is_ignored(self) -> None:
        doc = b'<rss version="2.0"><channel><title>t</title><ttl>soon</ttl></channel></rss>'
        assert parse_feed(doc).ttl_seconds is None


class TestRDF:
    def test_rss1(self) -> None:
        feed = parse_feed(fixture_bytes("rdf.xml"))
        assert feed.kind is FeedKind.RDF
        assert feed.title == "Example RDF News"
        assert feed.site_url == "https://news.example.net/"
        first, second = feed.entries
        assert first.guid == "https://news.example.net/story/1"
        assert first.url == "https://news.example.net/story/1"
        assert first.author == "Reporter One"
        assert first.published == datetime(2024, 3, 5, 8, 30, tzinfo=UTC)
        assert second.content is None


class TestAtom:
    def test_feed_metadata(self) -> None:
        feed = parse_feed(fixture_bytes("atom.xml"), "https://atom.example.com/blog/atom.xml")
        assert feed.kind is FeedKind.ATOM
        assert feed.title == "Atom Example"
        assert feed.description == "All the atoms"
        assert feed.site_url == "https://atom.example.com/blog/"

    def test_xhtml_entry(self) -> None:
        entry = parse_feed(fixture_bytes("atom.xml")).entries[0]
        assert entry.guid == "tag:atom.example.com,2024:1"
        assert entry.url == "https://atom.example.com/blog/2024/xhtml"
        assert entry.author == "Entry Author"
        assert entry.content == '<p>Hello <a href="../about">about</a> <strong>world</strong></p>'
        assert entry.summary == "Plain &amp; simple summary"
        assert entry.published == datetime(2024, 2, 9, 13, 0, tzinfo=UTC)
        assert entry.updated == datetime(2024, 2, 10, 18, 30, 2, tzinfo=UTC)
        assert entry.base_url == "https://atom.example.com/blog/"

    def test_entry_xml_base_and_feed_author_fallback(self) -> None:
        entry = parse_feed(fixture_bytes("atom.xml")).entries[1]
        assert entry.url == "https://other.example.com/post"
        assert entry.author == "Feed Author"
        assert entry.content is not None
        assert entry.content.startswith("<p onclick")
        # No <published>: fall back to <updated>.
        assert entry.published == entry.updated

    def test_text_constructs_are_escaped(self) -> None:
        entry = parse_feed(fixture_bytes("atom.xml")).entries[2]
        assert entry.title == "Text summary only <b>not bold</b>"
        assert entry.content == "1 &lt; 2"
        assert entry.published is None

    def test_out_of_line_content_uses_summary(self) -> None:
        doc = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>t</title>
        <entry><id>1</id><title>x</title><summary>s</summary>
        <content src="https://example.com/c" type="text/html"/></entry></feed>"""
        (entry,) = parse_feed(doc).entries
        assert entry.content == "s"

    def test_prefers_html_alternate(self) -> None:
        doc = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>t</title>
        <entry><id>1</id><title>x</title>
        <link rel="alternate" type="application/pdf" href="https://e.x/a.pdf"/>
        <link rel="alternate" type="text/html" href="https://e.x/a.html"/></entry></feed>"""
        (entry,) = parse_feed(doc).entries
        assert entry.url == "https://e.x/a.html"


class TestJSONFeed:
    def test_v11(self) -> None:
        feed = parse_feed(fixture_bytes("jsonfeed.json"), "https://json.example.com/feed.json")
        assert feed.kind is FeedKind.JSON
        assert feed.title == "JSON Example"
        assert feed.site_url == "https://json.example.com/"
        first, second, third = feed.entries
        assert first.author == "Writer A, Writer B"
        assert first.content == "<p>Hello <i>JSON</i></p>"
        assert first.summary == "Greeting"
        assert second.guid == "2"
        assert second.url == "https://json.example.com/posts/2"
        assert second.content == "<p>Plain &lt;text&gt; &amp; stuff</p>"
        assert second.author == "Jay Son"
        # Only date_modified given: used as the publish date too.
        assert second.published == datetime(2024, 3, 1, tzinfo=UTC)
        assert third.url == "https://elsewhere.example.org/x"

    def test_v1_author_object(self) -> None:
        feed = parse_feed(fixture_bytes("jsonfeed_v1.json"))
        assert feed.entries[0].author == "Legacy"

    def test_detected_by_content_type(self) -> None:
        with pytest.raises(FeedParseError, match="invalid JSON"):
            parse_feed(b"not json", content_type="application/feed+json")

    @pytest.mark.parametrize(
        ("doc", "message"),
        [
            (b"[1, 2]", "must be an object"),
            (b'{"items": []}', "version"),
            (b'{"version": "https://jsonfeed.org/version/1.1"}', "items"),
        ],
    )
    def test_invalid_documents(self, doc: bytes, message: str) -> None:
        with pytest.raises(FeedParseError, match=message):
            parse_feed(doc)


class TestDetection:
    def test_empty(self) -> None:
        with pytest.raises(FeedParseError, match="empty"):
            parse_feed(b"  \n ")

    def test_html_page(self) -> None:
        with pytest.raises(FeedParseError, match="HTML page"):
            parse_feed(fixture_bytes("homepage.html"))

    def test_xhtml_root(self) -> None:
        with pytest.raises(FeedParseError, match="HTML page"):
            parse_feed(b'<?xml version="1.0"?><html><body/></html>')

    def test_unknown_root(self) -> None:
        with pytest.raises(FeedParseError, match="unsupported root"):
            parse_feed(b"<sitemap/>")

    def test_malformed_xml(self) -> None:
        with pytest.raises(FeedParseError, match="malformed"):
            parse_feed(b"<rss><channel></rss>")

    def test_entity_expansion_attack_is_refused(self) -> None:
        with pytest.raises(FeedParseError, match="forbidden"):
            parse_feed(fixture_bytes("billion_laughs.xml"))

    def test_leading_whitespace_and_bom(self) -> None:
        doc = (
            b'\xef\xbb\xbf  \n<?xml version="1.0"?>'
            b'<rss version="2.0"><channel><title>t</title></channel></rss>'
        )
        assert parse_feed(doc).title == "t"

    def test_declared_latin1_encoding(self) -> None:
        doc = (
            '<?xml version="1.0" encoding="ISO-8859-1"?>'
            '<rss version="2.0"><channel><title>Caf\xe9</title></channel></rss>'
        ).encode("latin-1")
        assert parse_feed(doc).title == "Café"
