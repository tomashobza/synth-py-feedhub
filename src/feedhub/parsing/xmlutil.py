"""Safe XML loading and namespace-agnostic element helpers."""

import html.entities
import re
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

import defusedxml.ElementTree as SafeET
from defusedxml import DefusedXmlException

from feedhub.parsing.model import FeedParseError

NS_ATOM = "http://www.w3.org/2005/Atom"
NS_CONTENT = "http://purl.org/rss/1.0/modules/content/"
NS_DC = "http://purl.org/dc/elements/1.1/"
NS_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
NS_RSS1 = "http://purl.org/rss/1.0/"
NS_XML = "http://www.w3.org/XML/1998/namespace"

_XML_PREDEFINED = {"amp", "lt", "gt", "quot", "apos"}
_NAMED_ENTITY_RE = re.compile(rb"&([A-Za-z][A-Za-z0-9]{1,31});")


def _numeric_entities(content: bytes) -> bytes:
    """Rewrite HTML named entities (illegal in XML without a DTD) as numeric references."""

    def replace(match: re.Match[bytes]) -> bytes:
        name = match.group(1).decode("ascii")
        if name in _XML_PREDEFINED:
            return match.group(0)
        codepoint = html.entities.name2codepoint.get(name)
        if codepoint is None:
            return b"&amp;" + match.group(1) + b";"
        return f"&#{codepoint};".encode("ascii")

    return _NAMED_ENTITY_RE.sub(replace, content)


def load_xml(content: bytes) -> ET.Element:
    # note: expat rejects whitespace before the XML declaration, which many CMSes emit
    content = content.lstrip(b"\xef\xbb\xbf").lstrip()
    try:
        return SafeET.fromstring(content, forbid_dtd=False)
    except DefusedXmlException as exc:
        raise FeedParseError(f"forbidden XML construct: {exc}") from exc
    except ET.ParseError as first_error:
        try:
            return SafeET.fromstring(_numeric_entities(content), forbid_dtd=False)
        except (ET.ParseError, DefusedXmlException):
            raise FeedParseError(f"malformed XML: {first_error}") from first_error


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if tag.startswith("{") else tag


def namespace(tag: str) -> str | None:
    return tag[1:].split("}", 1)[0] if tag.startswith("{") else None


def child(element: ET.Element, name: str, ns: str | None = None) -> ET.Element | None:
    """First direct child with the given local name (and namespace, if given)."""
    for item in element:
        if not isinstance(item.tag, str):
            continue
        if local_name(item.tag) == name and (ns is None or namespace(item.tag) == ns):
            return item
    return None


def children(element: ET.Element, name: str, ns: str | None = None) -> list[ET.Element]:
    return [
        item
        for item in element
        if isinstance(item.tag, str)
        and local_name(item.tag) == name
        and (ns is None or namespace(item.tag) == ns)
    ]


def text(element: ET.Element | None) -> str | None:
    """All text inside the element, stripped; None when empty."""
    if element is None:
        return None
    value = "".join(element.itertext()).strip()
    return value or None


def child_text(element: ET.Element, name: str, ns: str | None = None) -> str | None:
    return text(child(element, name, ns))


def inner_xml(element: ET.Element) -> str:
    """Serialize the children of an element, e.g. an Atom xhtml <div>, as markup."""
    parts = [element.text or ""]
    for item in element:
        raw = ET.tostring(item, encoding="unicode", short_empty_elements=True)
        # Drop namespace prefixes ElementTree adds so the result is plain HTML.
        raw = re.sub(r"\sxmlns(:\w+)?=\"[^\"]*\"", "", raw)
        raw = re.sub(r"<(/?)\w+:", r"<\1", raw)
        parts.append(raw)
    return "".join(parts).strip()


def xml_base(element: ET.Element, inherited: str) -> str:
    base = element.get(f"{{{NS_XML}}}base")
    return urljoin(inherited, base) if base else inherited


def resolve(base: str, url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    if not url:
        return None
    return urljoin(base, url) if base else url
