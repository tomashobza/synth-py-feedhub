"""Turn a URL the user typed (often a homepage) into a feed URL."""

from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

import httpx

from feedhub.config import Settings
from feedhub.fetcher.http import FetchError, fetch_feed
from feedhub.parsing import FeedParseError, parse_feed
from feedhub.services.errors import InvalidInputError
from feedhub.urls import InvalidFeedURLError, normalize_feed_url

FEED_TYPES = {
    "application/rss+xml": 0,
    "application/atom+xml": 0,
    "application/feed+json": 1,
    "application/json": 2,
    "application/rdf+xml": 3,
    "text/xml": 4,
    "application/xml": 4,
}


class _AlternateLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[int, str]] = []
        self.base: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k.lower(): (v or "") for k, v in attrs}
        if tag == "base" and values.get("href") and self.base is None:
            self.base = values["href"]
        if tag != "link":
            return
        rels = values.get("rel", "").lower().split()
        kind = values.get("type", "").lower().split(";")[0].strip()
        href = values.get("href", "").strip()
        if "alternate" in rels and kind in FEED_TYPES and href:
            self.links.append((FEED_TYPES[kind], href))


def find_feed_links(page: str, page_url: str) -> list[str]:
    """Feed URLs advertised by an HTML page, best format first, in document order."""
    parser = _AlternateLinkParser()
    parser.feed(page)
    parser.close()
    base = urljoin(page_url, parser.base) if parser.base else page_url
    ordered = sorted(enumerate(parser.links), key=lambda item: (item[1][0], item[0]))
    seen: list[str] = []
    for _, (_, href) in ordered:
        absolute = urljoin(base, href)
        if absolute not in seen:
            seen.append(absolute)
    return seen


@dataclass(slots=True)
class Discovered:
    url: str
    title: str | None


async def discover_feed(client: httpx.AsyncClient, url: str, settings: Settings) -> Discovered:
    """Return the feed at url, or the first feed an HTML page at url links to."""
    allow_private = settings.allow_private_networks
    for _ in range(2):
        try:
            result = await fetch_feed(client, url, settings)
        except FetchError as exc:
            raise InvalidInputError(f"could not fetch {url}: {exc}") from exc
        if not result.ok or result.content is None:
            raise InvalidInputError(f"could not fetch {url}: HTTP {result.status_code}")
        final = result.permanent_redirect or url
        try:
            parsed = parse_feed(result.content, result.final_url, result.content_type)
            return Discovered(url=final, title=parsed.title)
        except FeedParseError:
            pass
        page = result.content.decode("utf-8", errors="replace")
        candidates = find_feed_links(page, result.final_url)
        if not candidates:
            break
        try:
            url = normalize_feed_url(candidates[0], allow_private=allow_private)
        except InvalidFeedURLError as exc:
            raise InvalidInputError(f"page links to an invalid feed URL: {exc}") from exc
    raise InvalidInputError(f"no feed found at {url}")
