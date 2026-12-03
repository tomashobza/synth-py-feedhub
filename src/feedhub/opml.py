"""OPML 1.0/2.0 reading and writing (subscription lists)."""

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import format_datetime

from feedhub.parsing.model import FeedParseError
from feedhub.parsing.xmlutil import load_xml, local_name

MAX_OUTLINES = 5000


class OPMLError(ValueError):
    pass


@dataclass(slots=True)
class OPMLFeed:
    url: str
    title: str | None = None
    site_url: str | None = None
    folder: str | None = None
    tags: list[str] = field(default_factory=list)


def _attr(element: ET.Element, *names: str) -> str | None:
    # OPML in the wild uses inconsistent casing (xmlUrl, xmlurl, XMLURL).
    lowered = {k.lower(): v for k, v in element.attrib.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value and value.strip():
            return value.strip()
    return None


def _categories(element: ET.Element) -> list[str]:
    raw = _attr(element, "category")
    if not raw:
        return []
    tags: list[str] = []
    for part in raw.split(","):
        # OPML 2.0 categories are slash-delimited paths; the leaf is the useful tag.
        leaf = part.strip().strip("/").rsplit("/", 1)[-1].strip()
        if leaf and leaf not in tags:
            tags.append(leaf)
    return tags


def parse_opml(content: bytes) -> list[OPMLFeed]:
    try:
        root = load_xml(content)
    except FeedParseError as exc:
        raise OPMLError(str(exc)) from exc
    if local_name(root.tag).lower() != "opml":
        raise OPMLError("not an OPML document")
    body = next((c for c in root if local_name(c.tag).lower() == "body"), None)
    if body is None:
        raise OPMLError("OPML document has no <body>")

    feeds: list[OPMLFeed] = []
    seen: set[str] = set()

    def walk(element: ET.Element, folder: str | None) -> None:
        for outline in element:
            if local_name(outline.tag).lower() != "outline":
                continue
            url = _attr(outline, "xmlUrl")
            label = _attr(outline, "title", "text")
            if url:
                if url not in seen:
                    if len(feeds) >= MAX_OUTLINES:
                        raise OPMLError(f"too many feeds (max {MAX_OUTLINES})")
                    seen.add(url)
                    feeds.append(
                        OPMLFeed(
                            url=url,
                            title=label,
                            site_url=_attr(outline, "htmlUrl"),
                            folder=folder,
                            tags=_categories(outline),
                        )
                    )
            else:
                # Nested folders are flattened: the innermost named folder wins.
                walk(outline, label or folder)

    walk(body, None)
    return feeds


def render_opml(feeds: list[OPMLFeed], *, title: str, created: datetime) -> bytes:
    root = ET.Element("opml", version="2.0")
    head = ET.SubElement(root, "head")
    ET.SubElement(head, "title").text = title
    ET.SubElement(head, "dateCreated").text = format_datetime(created)
    body = ET.SubElement(root, "body")

    folders: dict[str, ET.Element] = {}
    for feed in feeds:
        parent = body
        if feed.folder:
            if feed.folder not in folders:
                folders[feed.folder] = ET.SubElement(
                    body, "outline", text=feed.folder, title=feed.folder
                )
            parent = folders[feed.folder]
        attrs = {"type": "rss", "text": feed.title or feed.url, "xmlUrl": feed.url}
        if feed.title:
            attrs["title"] = feed.title
        if feed.site_url:
            attrs["htmlUrl"] = feed.site_url
        if feed.tags:
            attrs["category"] = ",".join(feed.tags)
        ET.SubElement(parent, "outline", attrs)

    ET.indent(root)
    document: bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return document
