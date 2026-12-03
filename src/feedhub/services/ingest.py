"""Turn parsed feed entries into stored, sanitized, deduplicated Entry rows."""

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import Boolean, CursorResult, delete, exists, literal_column
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from feedhub.models import Entry, EntryState
from feedhub.parsing import ParsedEntry
from feedhub.sanitize import excerpt, html_to_text, sanitize_html

# Some feeds ship their whole archive; the newest few hundred are all a reader needs.
MAX_ENTRIES_PER_FETCH = 500
MAX_GUID_LENGTH = 2048


def _sha256(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8", "surrogatepass"))
        digest.update(b"\x00")
    return digest.hexdigest()


def entry_identity(entry: ParsedEntry) -> str:
    """Stable identity: guid, else link, else title + date, else the content itself."""
    if entry.guid:
        return "guid:" + entry.guid.strip()
    if entry.url:
        return "link:" + entry.url.strip()
    if entry.title:
        date = entry.published.isoformat() if entry.published else ""
        return f"title:{entry.title.strip()}|{date}"
    return "content:" + _sha256(entry.content or entry.summary or "")


def guid_hash(entry: ParsedEntry) -> str:
    return _sha256(entry_identity(entry))


@dataclass(slots=True)
class IngestResult:
    inserted: int = 0
    updated: int = 0
    skipped: int = 0


def build_row(
    entry: ParsedEntry, *, feed_id: int, base_url: str, fetched_at: datetime
) -> dict[str, Any]:
    content_html = sanitize_html(entry.content, entry.base_url or entry.url or base_url)
    content_text = html_to_text(content_html) or None
    title = " ".join(entry.title.split()) if entry.title else None
    summary = excerpt(entry.summary) or excerpt(content_html)
    if title is None:
        title = excerpt(content_html, limit=80)
    identity = entry_identity(entry)
    return {
        "feed_id": feed_id,
        "guid": identity.split(":", 1)[1][:MAX_GUID_LENGTH],
        "guid_hash": _sha256(identity),
        "content_hash": _sha256(title or "", content_html or "", entry.url or ""),
        "url": entry.url[:2048] if entry.url else None,
        "title": title,
        "author": entry.author[:512] if entry.author else None,
        "summary": summary,
        "content_html": content_html,
        "content_text": content_text,
        "published_at": entry.published or entry.updated or fetched_at,
        "updated_at": entry.updated,
    }


def dedupe(entries: list[ParsedEntry]) -> tuple[list[ParsedEntry], int]:
    """Drop repeats within one document; Postgres refuses to upsert the same key twice."""
    seen: set[str] = set()
    unique: list[ParsedEntry] = []
    for entry in entries:
        key = guid_hash(entry)
        if key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    return unique, len(entries) - len(unique)


async def store_entries(
    session: AsyncSession,
    *,
    feed_id: int,
    entries: list[ParsedEntry],
    base_url: str,
    fetched_at: datetime,
) -> IngestResult:
    unique, skipped = dedupe(entries[:MAX_ENTRIES_PER_FETCH])
    result = IngestResult(skipped=skipped + max(0, len(entries) - MAX_ENTRIES_PER_FETCH))
    if not unique:
        return result

    rows = [
        build_row(entry, feed_id=feed_id, base_url=base_url, fetched_at=fetched_at)
        for entry in unique
    ]
    upsert = insert(Entry).values(rows)
    excluded = upsert.excluded
    stmt = upsert.on_conflict_do_update(
        constraint="uq_entries_feed_id_guid_hash",
        set_={
            "content_hash": excluded.content_hash,
            "url": excluded.url,
            "title": excluded.title,
            "author": excluded.author,
            "summary": excluded.summary,
            "content_html": excluded.content_html,
            "content_text": excluded.content_text,
            "updated_at": excluded.updated_at,
        },
        # Unchanged entries are left alone so refetches don't churn rows or the search index.
        where=Entry.content_hash != excluded.content_hash,
    ).returning(
        # note: xmax = 0 only for freshly inserted tuples, which tells inserts from updates
        literal_column("(xmax = 0)", Boolean).label("inserted")
    )
    outcome = await session.execute(stmt)
    flags = [bool(row.inserted) for row in outcome]
    result.inserted = sum(flags)
    result.updated = len(flags) - result.inserted
    result.skipped += len(unique) - len(flags)
    return result


async def prune_entries(session: AsyncSession, *, older_than: datetime) -> int:
    """Delete old entries nobody starred."""
    starred = exists().where(EntryState.entry_id == Entry.id, EntryState.starred.is_(True))
    outcome = await session.execute(delete(Entry).where(Entry.published_at < older_than, ~starred))
    return cast(CursorResult[Any], outcome).rowcount
