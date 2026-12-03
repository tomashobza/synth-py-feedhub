"""Format-independent result of parsing a feed document."""

import enum
from dataclasses import dataclass, field
from datetime import datetime


class FeedKind(enum.StrEnum):
    RSS = "rss"
    RDF = "rdf"
    ATOM = "atom"
    JSON = "json"


class FeedParseError(Exception):
    """The document is not a feed we understand."""


@dataclass(slots=True)
class ParsedEntry:
    guid: str | None = None
    url: str | None = None
    # Plain text, never markup.
    title: str | None = None
    author: str | None = None
    # Both are raw (unsanitized) HTML as published.
    summary: str | None = None
    content: str | None = None
    published: datetime | None = None
    updated: datetime | None = None
    # Base for relative URLs inside content when it differs from url (Atom xml:base).
    base_url: str | None = None


@dataclass(slots=True)
class ParsedFeed:
    kind: FeedKind
    title: str | None = None
    site_url: str | None = None
    description: str | None = None
    ttl_seconds: int | None = None
    entries: list[ParsedEntry] = field(default_factory=list)
