"""Listing, searching and marking entries for one user."""

import base64
import binascii
import enum
import html
import typing
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    Select,
    and_,
    cast,
    false,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import REGCONFIG, insert
from sqlalchemy.ext.asyncio import AsyncSession

from feedhub.models import Entry, EntryState, Feed, Subscription, Tag, User
from feedhub.services.errors import InvalidInputError, NotFoundError

MAX_PAGE_SIZE = 200
MAX_BULK_IDS = 1000
SEARCH_CONFIG = "english"
_HL_START, _HL_STOP = "\x02", "\x03"

type EntrySelect = Select[Entry, bool, bool, int, str]


class EntryStatus(enum.StrEnum):
    ALL = "all"
    UNREAD = "unread"
    READ = "read"
    STARRED = "starred"


class Order(enum.StrEnum):
    NEWEST = "newest"
    OLDEST = "oldest"


@dataclass(slots=True, kw_only=True)
class EntryFilter:
    status: EntryStatus = EntryStatus.ALL
    subscription_id: int | None = None
    feed_id: int | None = None
    folder_id: int | None = None
    tag: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    q: str | None = None
    order: Order = Order.NEWEST


@dataclass(slots=True)
class EntryView:
    entry: Entry
    read: bool
    starred: bool
    subscription_id: int | None
    feed_title: str | None


@dataclass(slots=True)
class EntryPage:
    items: list[EntryView]
    next_cursor: str | None


@dataclass(slots=True)
class SearchHit:
    view: EntryView
    rank: float
    headline: str | None


# --- cursors -----------------------------------------------------------------------------


def encode_cursor(published_at: datetime, entry_id: int) -> str:
    raw = f"{published_at.isoformat()}|{entry_id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        stamp, entry_id = base64.urlsafe_b64decode(padded).decode().split("|", 1)
        published_at = datetime.fromisoformat(stamp)
        if published_at.tzinfo is None:
            raise ValueError("naive timestamp")
        return published_at, int(entry_id)
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise InvalidInputError("invalid cursor") from exc


# --- queries -----------------------------------------------------------------------------


def _config() -> ColumnElement[str]:
    return cast(literal(SEARCH_CONFIG), REGCONFIG)


def _ts_query(q: str) -> ColumnElement[str]:
    return func.websearch_to_tsquery(_config(), q)


def _base_query(user: User, *, include_unsubscribed_starred: bool) -> EntrySelect:
    state_join = and_(EntryState.entry_id == Entry.id, EntryState.user_id == user.id)
    sub_join = and_(Subscription.feed_id == Entry.feed_id, Subscription.user_id == user.id)
    stmt = select(
        Entry,
        func.coalesce(EntryState.read, false()),
        func.coalesce(EntryState.starred, false()),
        Subscription.id,
        func.coalesce(Subscription.title, Feed.title),
    ).join(Feed, Feed.id == Entry.feed_id)
    if include_unsubscribed_starred:
        stmt = stmt.outerjoin(Subscription, sub_join).outerjoin(EntryState, state_join)
        stmt = stmt.where(or_(Subscription.id.is_not(None), EntryState.starred.is_(True)))
    else:
        stmt = stmt.join(Subscription, sub_join).outerjoin(EntryState, state_join)
    return stmt


def _apply_filters(stmt: EntrySelect, f: EntryFilter) -> EntrySelect:
    if f.status is EntryStatus.UNREAD:
        stmt = stmt.where(or_(EntryState.read.is_(None), EntryState.read.is_(False)))
    elif f.status is EntryStatus.READ:
        stmt = stmt.where(EntryState.read.is_(True))
    elif f.status is EntryStatus.STARRED:
        stmt = stmt.where(EntryState.starred.is_(True))
    if f.subscription_id is not None:
        stmt = stmt.where(Subscription.id == f.subscription_id)
    if f.feed_id is not None:
        stmt = stmt.where(Entry.feed_id == f.feed_id)
    if f.folder_id is not None:
        stmt = stmt.where(Subscription.folder_id == f.folder_id)
    if f.tag is not None:
        stmt = stmt.where(Subscription.tags.any(Tag.name == f.tag.strip().lower()))
    if f.since is not None:
        stmt = stmt.where(Entry.published_at >= f.since)
    if f.until is not None:
        stmt = stmt.where(Entry.published_at < f.until)
    if f.q:
        stmt = stmt.where(Entry.search_vector.bool_op("@@")(_ts_query(f.q)))
    return stmt


def _view(row: tuple[object, ...]) -> EntryView:
    entry, read, starred, subscription_id, feed_title = row
    assert isinstance(entry, Entry)
    return EntryView(
        entry=entry,
        read=bool(read),
        starred=bool(starred),
        subscription_id=subscription_id if isinstance(subscription_id, int) else None,
        feed_title=feed_title if isinstance(feed_title, str) else None,
    )


async def list_entries(
    session: AsyncSession,
    user: User,
    filters: EntryFilter,
    *,
    limit: int = 50,
    cursor: str | None = None,
) -> EntryPage:
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise InvalidInputError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
    stmt = _apply_filters(
        _base_query(user, include_unsubscribed_starred=filters.status is EntryStatus.STARRED),
        filters,
    )
    key = tuple_(Entry.published_at, Entry.id)
    if cursor is not None:
        position = tuple_(*(literal(v) for v in decode_cursor(cursor)))
        stmt = stmt.where(key < position if filters.order is Order.NEWEST else key > position)
    if filters.order is Order.NEWEST:
        stmt = stmt.order_by(Entry.published_at.desc(), Entry.id.desc())
    else:
        stmt = stmt.order_by(Entry.published_at.asc(), Entry.id.asc())
    # One extra row tells us whether another page exists without a COUNT(*).
    rows = (await session.execute(stmt.limit(limit + 1))).all()
    items = [_view(tuple(row)) for row in rows[:limit]]
    next_cursor = None
    if len(rows) > limit and items:
        last = items[-1].entry
        next_cursor = encode_cursor(last.published_at, last.id)
    return EntryPage(items=items, next_cursor=next_cursor)


async def get_entry(session: AsyncSession, user: User, entry_id: int) -> EntryView:
    stmt = (
        _base_query(user, include_unsubscribed_starred=True)
        .where(Entry.id == entry_id)
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise NotFoundError("entry not found")
    return _view(tuple(row))


async def search_entries(
    session: AsyncSession,
    user: User,
    q: str,
    *,
    limit: int = 20,
    offset: int = 0,
    filters: EntryFilter | None = None,
) -> tuple[list[SearchHit], int]:
    """Ranked full-text search with highlighted snippets. Returns (hits, total matches)."""
    q = q.strip()
    if not q:
        raise InvalidInputError("search query must not be empty")
    if not 1 <= limit <= MAX_PAGE_SIZE or offset < 0:
        raise InvalidInputError("invalid limit or offset")
    f = filters or EntryFilter()
    f.q = q
    base = _apply_filters(
        _base_query(user, include_unsubscribed_starred=f.status is EntryStatus.STARRED), f
    )
    total = await session.scalar(select(func.count()).select_from(base.subquery()))

    query = _ts_query(q)
    rank = func.ts_rank_cd(Entry.search_vector, query, 32).label("rank")
    headline = func.ts_headline(
        _config(),
        func.coalesce(Entry.content_text, Entry.title, ""),
        query,
        f"StartSel={_HL_START}, StopSel={_HL_STOP}, MaxWords=35, MinWords=15, MaxFragments=2",
    ).label("headline")
    stmt = (
        base.add_columns(rank, headline)
        .order_by(rank.desc(), Entry.published_at.desc(), Entry.id.desc())
        .limit(limit)
        .offset(offset)
    )
    hits = []
    for row in (await session.execute(stmt)).all():
        values = tuple(row)
        hits.append(
            SearchHit(
                view=_view(values[:5]),
                rank=float(typing.cast(float, values[5])),
                headline=_render_headline(values[6]),
            )
        )
    return hits, int(total or 0)


def _render_headline(raw: object) -> str | None:
    """Escape the snippet ourselves so only our <mark> tags survive as markup."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    escaped = html.escape(raw, quote=False)
    return escaped.replace(_HL_START, "<mark>").replace(_HL_STOP, "</mark>")


# --- state -------------------------------------------------------------------------------


async def set_state(
    session: AsyncSession,
    user: User,
    entry_id: int,
    *,
    read: bool | None = None,
    starred: bool | None = None,
) -> EntryView:
    await get_entry(session, user, entry_id)
    now = datetime.now(UTC)
    values: dict[str, object] = {"user_id": user.id, "entry_id": entry_id}
    updates: dict[str, object] = {}
    if read is not None:
        values |= {"read": read, "read_at": now if read else None}
        updates |= {"read": read, "read_at": now if read else None}
    if starred is not None:
        values |= {"starred": starred, "starred_at": now if starred else None}
        updates |= {"starred": starred, "starred_at": now if starred else None}
    if updates:
        stmt = insert(EntryState).values(values)
        await session.execute(
            stmt.on_conflict_do_update(index_elements=["user_id", "entry_id"], set_=updates)
        )
    return await get_entry(session, user, entry_id)


@dataclass(slots=True, kw_only=True)
class MarkReadScope:
    entry_ids: list[int] | None = None
    subscription_id: int | None = None
    folder_id: int | None = None
    # Only entries that arrived up to this moment, so items fetched while the user was
    # reading are not marked read unseen.
    before: datetime | None = None


async def mark_read(session: AsyncSession, user: User, scope: MarkReadScope) -> int:
    if scope.entry_ids is not None and len(scope.entry_ids) > MAX_BULK_IDS:
        raise InvalidInputError(f"at most {MAX_BULK_IDS} entry ids per request")
    now = datetime.now(UTC)
    targets = (
        select(
            literal(user.id).label("user_id"),
            Entry.id.label("entry_id"),
            true().label("read"),
            literal(now).label("read_at"),
        )
        .join(
            Subscription,
            and_(Subscription.feed_id == Entry.feed_id, Subscription.user_id == user.id),
        )
        .outerjoin(EntryState, and_(EntryState.entry_id == Entry.id, EntryState.user_id == user.id))
        .where(or_(EntryState.read.is_(None), EntryState.read.is_(False)))
    )
    if scope.entry_ids is not None:
        targets = targets.where(Entry.id.in_(scope.entry_ids))
    if scope.subscription_id is not None:
        targets = targets.where(Subscription.id == scope.subscription_id)
    if scope.folder_id is not None:
        targets = targets.where(Subscription.folder_id == scope.folder_id)
    if scope.before is not None:
        targets = targets.where(Entry.created_at <= scope.before)

    stmt = insert(EntryState).from_select(["user_id", "entry_id", "read", "read_at"], targets)
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "entry_id"],
        set_={"read": True, "read_at": stmt.excluded.read_at},
    )
    result = await session.execute(stmt)
    return typing.cast(CursorResult[Any], result).rowcount


async def counts(session: AsyncSession, user: User) -> dict[str, int]:
    unread = await session.scalar(
        _apply_filters(
            _base_query(user, include_unsubscribed_starred=False),
            EntryFilter(status=EntryStatus.UNREAD),
        )
        .with_only_columns(func.count(Entry.id))
        .order_by(None)
    )
    starred = await session.scalar(
        select(func.count())
        .select_from(EntryState)
        .where(EntryState.user_id == user.id, EntryState.starred.is_(True))
    )
    return {"unread": int(unread or 0), "starred": int(starred or 0)}
