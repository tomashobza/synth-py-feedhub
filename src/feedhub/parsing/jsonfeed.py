"""JSON Feed 1.0 / 1.1 parsing (https://jsonfeed.org/version/1.1)."""

import html
import json
from typing import Any

from feedhub.parsing.dates import parse_date
from feedhub.parsing.model import FeedKind, FeedParseError, ParsedEntry, ParsedFeed
from feedhub.parsing.xmlutil import resolve


def _str(value: Any) -> str | None:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    return None


def _author(obj: dict[str, Any]) -> str | None:
    # 1.1 uses an "authors" array; 1.0 used a single "author" object.
    authors = obj.get("authors")
    if isinstance(authors, list):
        names = [_str(a.get("name")) for a in authors if isinstance(a, dict)]
        joined = ", ".join(n for n in names if n)
        if joined:
            return joined
    author = obj.get("author")
    if isinstance(author, dict):
        return _str(author.get("name"))
    return None


def _parse_item(item: dict[str, Any], base_url: str, feed_author: str | None) -> ParsedEntry:
    content = _str(item.get("content_html"))
    if content is None:
        plain = _str(item.get("content_text"))
        content = f"<p>{html.escape(plain)}</p>" if plain else None
    summary = _str(item.get("summary"))
    published = parse_date(_str(item.get("date_published")))
    updated = parse_date(_str(item.get("date_modified")))
    return ParsedEntry(
        guid=_str(item.get("id")),
        url=resolve(base_url, _str(item.get("url")) or _str(item.get("external_url"))),
        title=_str(item.get("title")),
        author=_author(item) or feed_author,
        summary=html.escape(summary) if summary and content else None,
        content=content or (html.escape(summary) if summary else None),
        published=published or updated,
        updated=updated,
    )


def looks_like_json_feed(content: bytes) -> bool:
    return content.lstrip(b"\xef\xbb\xbf").lstrip()[:1] in (b"{", b"[")


def parse_json_feed(content: bytes, base_url: str) -> ParsedFeed:
    try:
        data = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FeedParseError(f"invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise FeedParseError("JSON feed must be an object")
    version = data.get("version")
    if not isinstance(version, str) or "jsonfeed.org/version/" not in version:
        raise FeedParseError("missing or unknown JSON Feed version")
    items = data.get("items")
    if not isinstance(items, list):
        raise FeedParseError("JSON feed has no items array")

    site_url = resolve(base_url, _str(data.get("home_page_url")))
    feed_author = _author(data)
    return ParsedFeed(
        kind=FeedKind.JSON,
        title=_str(data.get("title")),
        site_url=site_url,
        description=_str(data.get("description")),
        entries=[
            _parse_item(item, site_url or base_url, feed_author)
            for item in items
            if isinstance(item, dict)
        ],
    )
