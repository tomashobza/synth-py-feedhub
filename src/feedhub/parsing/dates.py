"""Lenient date parsing for the formats feeds actually contain."""

import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

# note: parsedate_to_datetime only knows UT/GMT and the US zones; feeds in the wild use these too
_EXTRA_ZONES = {
    "CET": 1,
    "CEST": 2,
    "BST": 1,
    "IST": 5.5,
    "JST": 9,
    "AEST": 10,
    "AEDT": 11,
    "NZST": 12,
    "NZDT": 13,
    "Z": 0,
    "UTC": 0,
}

_ZONE_RE = re.compile(r"\s([A-Z]{1,4})$")
_ISO_FRACTION_RE = re.compile(r"(\.\d+)")
_ISO_NO_COLON_OFFSET_RE = re.compile(r"([+-]\d{2})(\d{2})$")


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_rfc822(value: str) -> datetime | None:
    match = _ZONE_RE.search(value)
    if match and match.group(1) in _EXTRA_ZONES:
        hours = _EXTRA_ZONES[match.group(1)]
        sign = "+" if hours >= 0 else "-"
        minutes_total = int(abs(hours) * 60)
        value = value[: match.start()] + f" {sign}{minutes_total // 60:02d}{minutes_total % 60:02d}"
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None


def _parse_iso(value: str) -> datetime | None:
    candidate = value.strip().replace(" ", "T", 1) if "T" not in value else value.strip()
    if candidate.endswith(("z", "Z")):
        candidate = candidate[:-1] + "+00:00"
    candidate = _ISO_NO_COLON_OFFSET_RE.sub(r"\1:\2", candidate)
    # Python only accepts up to 6 fractional digits; some generators emit 7 or 9.
    candidate = _ISO_FRACTION_RE.sub(lambda m: m.group(1)[:7], candidate, count=1)
    try:
        return datetime.fromisoformat(candidate)
    except ValueError:
        return None


def parse_date(value: str | None) -> datetime | None:
    """Parse an RFC 822 / RFC 3339 / ISO 8601 date into an aware UTC datetime."""
    if value is None:
        return None
    value = " ".join(value.split())
    if not value:
        return None
    parsed = _parse_iso(value) if value[:4].isdigit() else None
    if parsed is None:
        parsed = _parse_rfc822(value)
    if parsed is None:
        parsed = _parse_iso(value)
    if parsed is None:
        return None
    result = _as_utc(parsed)
    # Year 1 or far-future dates are generator bugs; treat them as unknown.
    if result.year < 1970 or result > datetime.now(UTC) + timedelta(days=365 * 2):
        return None
    return result
