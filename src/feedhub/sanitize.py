"""HTML sanitization and text extraction for untrusted feed content."""

import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import nh3

ALLOWED_TAGS = {
    "a", "abbr", "acronym", "b", "blockquote", "br", "caption", "cite", "code", "col",
    "colgroup", "dd", "del", "details", "dfn", "div", "dl", "dt", "em", "figcaption", "figure",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "ins", "kbd", "li", "mark", "ol", "p",
    "picture", "pre", "q", "s", "samp", "small", "source", "span", "strike", "strong", "sub",
    "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "time", "tr", "u", "ul",
    "var", "audio", "video",
}  # fmt: skip

ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "*": {"title", "lang", "dir"},
    "a": {"href"},
    "abbr": {"title"},
    "img": {"src", "alt", "width", "height", "srcset"},
    "source": {"src", "srcset", "type", "media"},
    "audio": {"src", "controls"},
    "video": {"src", "controls", "poster", "width", "height"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan", "scope"},
    "time": {"datetime"},
    "blockquote": {"cite"},
    "q": {"cite"},
    "ol": {"start", "reversed"},
}

URL_SCHEMES = {"http", "https", "mailto"}
_URL_ATTRIBUTES = {"href", "src", "poster", "cite"}
# Tracking pixels are noise in a reader and leak read receipts to the publisher.
_PIXEL_SIZES = {"0", "1"}


def _absolutize(base_url: str, value: str) -> str | None:
    value = value.strip()
    if not value:
        return None
    absolute = urljoin(base_url, value) if base_url else value
    scheme = urlsplit(absolute).scheme.lower()
    if scheme and scheme not in URL_SCHEMES:
        return None
    return absolute


def _srcset(base_url: str, value: str) -> str | None:
    candidates = []
    for candidate in value.split(","):
        parts = candidate.strip().split()
        if not parts:
            continue
        url = _absolutize(base_url, parts[0])
        if url is None:
            continue
        candidates.append(" ".join([url, *parts[1:]]))
    return ", ".join(candidates) or None


def sanitize_html(content: str | None, base_url: str = "") -> str | None:
    """Strip scripts, styles, event handlers and unsafe URLs; make relative URLs absolute."""
    if not content:
        return None

    def attribute_filter(tag: str, attribute: str, value: str) -> str | None:
        if attribute in _URL_ATTRIBUTES:
            return _absolutize(base_url, value)
        if attribute == "srcset":
            return _srcset(base_url, value)
        if tag == "img" and attribute in ("width", "height") and value.strip() in _PIXEL_SIZES:
            return None
        return value

    cleaned = nh3.clean(
        _drop_tracking_pixels(content),
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        url_schemes=URL_SCHEMES,
        attribute_filter=attribute_filter,
        link_rel="noopener noreferrer nofollow",
        strip_comments=True,
    ).strip()
    return cleaned or None


_PIXEL_RE = re.compile(
    r"<img\b(?=[^>]*\bwidth\s*=\s*[\"']?[01][\"'\s/>])(?=[^>]*\bheight\s*=\s*[\"']?[01][\"'\s/>])"
    r"[^>]*>",
    re.IGNORECASE,
)


def _drop_tracking_pixels(content: str) -> str:
    return _PIXEL_RE.sub("", content)


class _TextExtractor(HTMLParser):
    _BLOCK = frozenset({
        "p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre",
        "section", "article", "table", "ul", "ol", "dd", "dt", "figcaption", "hr",
    })  # fmt: skip
    _SKIP = frozenset({"script", "style", "template", "noscript", "head"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


_SPACES_RE = re.compile(r"[ \t\r\f\v\u00a0]+")
_NEWLINES_RE = re.compile(r"\s*\n\s*")


def html_to_text(content: str | None) -> str:
    """Readable plain text from HTML: block elements become line breaks, whitespace collapsed."""
    if not content:
        return ""
    if "<" not in content and "&" not in content:
        return " ".join(content.split())
    parser = _TextExtractor()
    parser.feed(content)
    parser.close()
    joined = _SPACES_RE.sub(" ", "".join(parser.parts))
    return _NEWLINES_RE.sub("\n", joined).strip()


def excerpt(content: str | None, limit: int = 300) -> str | None:
    """A single-line plain-text preview cut on a word boundary."""
    flat = " ".join(html_to_text(content).split())
    if not flat:
        return None
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    if flat[limit] != " ":
        cut = cut.rsplit(" ", 1)[0] or cut
    return cut.rstrip(",.;:-") + "…"


def plain_title(value: str | None) -> str | None:
    """Titles occasionally arrive with markup or entities; store them as plain text."""
    if value is None:
        return None
    text = " ".join(html_to_text(value).split())
    return text or None
