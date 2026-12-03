"""Atom 1.0 parsing (RFC 4287)."""

import html
import xml.etree.ElementTree as ET

from feedhub.parsing.dates import parse_date
from feedhub.parsing.model import FeedKind, ParsedEntry, ParsedFeed
from feedhub.parsing.xmlutil import (
    NS_ATOM,
    child,
    child_text,
    children,
    inner_xml,
    resolve,
    text,
    xml_base,
)
from feedhub.sanitize import html_to_text


def _text_construct(element: ET.Element | None) -> str | None:
    """Atom text constructs (title, summary, content) returned as HTML."""
    if element is None:
        return None
    kind = element.get("type", "text").lower()
    if kind in ("xhtml", "application/xhtml+xml"):
        div = child(element, "div")
        value = inner_xml(div if div is not None else element)
        return value or None
    raw = text(element)
    if raw is None:
        return None
    if kind in ("html", "text/html"):
        return raw
    return html.escape(raw, quote=False)


def _plain_text_construct(element: ET.Element | None) -> str | None:
    """Titles are stored as plain text, whatever type the publisher used."""
    if element is None:
        return None
    if element.get("type", "text").lower() in ("html", "xhtml", "text/html"):
        return html_to_text(_text_construct(element) or "") or None
    return text(element)


def _alternate_link(element: ET.Element, base: str) -> str | None:
    fallback: str | None = None
    for link in children(element, "link"):
        href = link.get("href")
        if not href:
            continue
        rel = link.get("rel", "alternate")
        if rel == "alternate" and link.get("type", "text/html").startswith("text/html"):
            return resolve(base, href)
        if rel == "alternate" and fallback is None:
            fallback = resolve(base, href)
    return fallback


def _author(element: ET.Element) -> str | None:
    author = child(element, "author")
    if author is None:
        return None
    return child_text(author, "name") or child_text(author, "email")


def _parse_entry(entry: ET.Element, base: str, feed_author: str | None) -> ParsedEntry:
    base = xml_base(entry, base)
    content_el = child(entry, "content")
    content: str | None = None
    if content_el is not None and not content_el.get("src"):
        content = _text_construct(content_el)
    summary = _text_construct(child(entry, "summary"))
    updated = parse_date(child_text(entry, "updated"))
    published = parse_date(child_text(entry, "published")) or updated
    return ParsedEntry(
        guid=child_text(entry, "id"),
        url=_alternate_link(entry, base),
        title=_plain_text_construct(child(entry, "title")),
        author=_author(entry) or feed_author,
        summary=summary if content else None,
        content=content or summary,
        published=published,
        updated=updated,
        base_url=base or None,
    )


def parse_atom(root: ET.Element, base_url: str) -> ParsedFeed:
    base = xml_base(root, base_url)
    feed_author = _author(root)
    feed = ParsedFeed(
        kind=FeedKind.ATOM,
        title=_plain_text_construct(child(root, "title")),
        site_url=_alternate_link(root, base),
        description=_plain_text_construct(child(root, "subtitle")),
    )
    feed.entries = [
        _parse_entry(entry, base, feed_author) for entry in children(root, "entry", NS_ATOM)
    ]
    return feed
