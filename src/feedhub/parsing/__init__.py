"""Feed format detection and parsing."""

from feedhub.parsing.atom import parse_atom
from feedhub.parsing.jsonfeed import looks_like_json_feed, parse_json_feed
from feedhub.parsing.model import FeedKind, FeedParseError, ParsedEntry, ParsedFeed
from feedhub.parsing.rss import parse_rdf, parse_rss
from feedhub.parsing.xmlutil import NS_ATOM, NS_RDF, load_xml, local_name, namespace

__all__ = [
    "FeedKind",
    "FeedParseError",
    "ParsedEntry",
    "ParsedFeed",
    "parse_feed",
]


def parse_feed(content: bytes, base_url: str = "", content_type: str | None = None) -> ParsedFeed:
    """Parse RSS 2.0, RSS 1.0, Atom 1.0 or JSON Feed into a ParsedFeed.

    The format is sniffed from the document itself; content_type only breaks ties because
    servers routinely mislabel feeds as text/html or application/octet-stream.
    """
    if not content.strip():
        raise FeedParseError("empty document")
    is_json_type = content_type is not None and "json" in content_type.lower()
    if is_json_type or looks_like_json_feed(content):
        return parse_json_feed(content, base_url)

    head = content[:512].lstrip(b"\xef\xbb\xbf").lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html")):
        raise FeedParseError("document is an HTML page, not a feed")
    root = load_xml(content)
    name = local_name(root.tag)
    ns = namespace(root.tag)
    if name == "rss":
        return parse_rss(root, base_url)
    if name == "feed" and ns == NS_ATOM:
        return parse_atom(root, base_url)
    if name == "RDF" and ns == NS_RDF:
        return parse_rdf(root, base_url)
    if name in ("html", "HTML"):
        raise FeedParseError("document is an HTML page, not a feed")
    raise FeedParseError(f"unsupported root element <{name}>")
