"""RSS 2.0 (and 0.9x) and RSS 1.0 (RDF) parsing."""

import xml.etree.ElementTree as ET

from feedhub.parsing.dates import parse_date
from feedhub.parsing.model import FeedKind, FeedParseError, ParsedEntry, ParsedFeed
from feedhub.parsing.xmlutil import (
    NS_ATOM,
    NS_CONTENT,
    NS_DC,
    NS_RDF,
    child,
    child_text,
    children,
    namespace,
    resolve,
)
from feedhub.sanitize import plain_title


def _plain_link(element: ET.Element) -> str | None:
    """Text of the first non-Atom <link>; atom:link rel=self points at the feed, not the page."""
    for link in children(element, "link"):
        if namespace(link.tag) != NS_ATOM and link.text and link.text.strip():
            return link.text.strip()
    return None


def _atom_alternate(element: ET.Element) -> str | None:
    for link in children(element, "link", NS_ATOM):
        if link.get("rel", "alternate") == "alternate" and link.get("href"):
            return link.get("href")
    return None


def _site_url(channel: ET.Element, base_url: str) -> str | None:
    return resolve(base_url, _plain_link(channel) or _atom_alternate(channel))


def _ttl_seconds(channel: ET.Element) -> int | None:
    raw = child_text(channel, "ttl")
    if raw is None:
        return None
    try:
        minutes = int(raw)
    except ValueError:
        return None
    return minutes * 60 if minutes > 0 else None


def _author(item: ET.Element) -> str | None:
    author = child_text(item, "creator", NS_DC)
    if author:
        return author
    raw = child_text(item, "author")
    if not raw:
        return None
    # RSS 2.0 wants "email (Name)"; prefer the name when present.
    if raw.endswith(")") and "(" in raw:
        name = raw[raw.index("(") + 1 : -1].strip()
        if name:
            return name
    return raw


def _item_link(item: ET.Element, base_url: str) -> str | None:
    return resolve(base_url, _plain_link(item) or _atom_alternate(item))


def _parse_item(item: ET.Element, base_url: str) -> ParsedEntry:
    guid_el = child(item, "guid")
    guid = (guid_el.text or "").strip() if guid_el is not None else ""
    link = _item_link(item, base_url)
    # isPermaLink defaults to true, so a bare guid doubles as the link.
    is_permalink = guid_el is not None and guid_el.get("isPermaLink", "true").lower() == "true"
    if not link and is_permalink and guid.startswith("http"):
        link = guid
    if not guid:
        about = item.get(f"{{{NS_RDF}}}about")
        guid = about.strip() if about else ""

    description = child_text(item, "description")
    encoded = child_text(item, "encoded", NS_CONTENT)
    published = parse_date(child_text(item, "pubDate")) or parse_date(
        child_text(item, "date", NS_DC)
    )
    return ParsedEntry(
        guid=guid or None,
        url=link,
        # RSS titles are frequently entity-encoded HTML; store what a reader would see.
        title=plain_title(child_text(item, "title")),
        author=_author(item),
        summary=description if encoded else None,
        content=encoded or description,
        published=published,
        updated=parse_date(child_text(item, "updated", NS_ATOM)),
    )


def parse_rss(root: ET.Element, base_url: str) -> ParsedFeed:
    channel = child(root, "channel")
    if channel is None:
        raise FeedParseError("RSS document has no <channel>")
    feed = ParsedFeed(
        kind=FeedKind.RSS,
        title=plain_title(child_text(channel, "title")),
        site_url=_site_url(channel, base_url),
        description=child_text(channel, "description"),
        ttl_seconds=_ttl_seconds(channel),
    )
    item_base = feed.site_url or base_url
    feed.entries = [_parse_item(item, item_base) for item in children(channel, "item")]
    return feed


def parse_rdf(root: ET.Element, base_url: str) -> ParsedFeed:
    """RSS 1.0: items are siblings of <channel>, everything in the RSS 1.0 namespace."""
    channel = child(root, "channel")
    feed = ParsedFeed(kind=FeedKind.RDF)
    if channel is not None:
        feed.title = plain_title(child_text(channel, "title"))
        feed.site_url = resolve(base_url, _plain_link(channel))
        feed.description = child_text(channel, "description")
    item_base = feed.site_url or base_url
    feed.entries = [_parse_item(item, item_base) for item in children(root, "item")]
    return feed
