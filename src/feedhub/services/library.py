"""A user's library: subscriptions, folders and tags."""

import enum
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ScalarSelect, and_, delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from feedhub.models import (
    Entry,
    EntryState,
    Feed,
    Folder,
    Subscription,
    Tag,
    User,
    subscription_tags,
)
from feedhub.services.errors import ConflictError, InvalidInputError, NotFoundError

MAX_NAME_LENGTH = 255
MAX_TAG_LENGTH = 64


def clean_name(value: str, limit: int = MAX_NAME_LENGTH) -> str:
    name = " ".join(value.split())
    if not name:
        raise InvalidInputError("name must not be empty")
    if len(name) > limit:
        raise InvalidInputError(f"name must be at most {limit} characters")
    return name


# --- folders -----------------------------------------------------------------------------


async def list_folders(session: AsyncSession, user: User) -> list[Folder]:
    stmt = select(Folder).where(Folder.user_id == user.id).order_by(func.lower(Folder.name))
    return list((await session.scalars(stmt)).all())


async def get_folder(session: AsyncSession, user: User, folder_id: int) -> Folder:
    folder = await session.get(Folder, folder_id)
    if folder is None or folder.user_id != user.id:
        raise NotFoundError("folder not found")
    return folder


async def find_folder(session: AsyncSession, user: User, name: str) -> Folder | None:
    return await session.scalar(
        select(Folder).where(Folder.user_id == user.id, Folder.name == clean_name(name))
    )


async def create_folder(session: AsyncSession, user: User, name: str) -> Folder:
    name = clean_name(name)
    if await find_folder(session, user, name) is not None:
        raise ConflictError(f"folder {name!r} already exists")
    folder = Folder(user_id=user.id, name=name)
    session.add(folder)
    await session.flush()
    return folder


async def get_or_create_folder(session: AsyncSession, user: User, name: str) -> Folder:
    return await find_folder(session, user, name) or await create_folder(session, user, name)


async def rename_folder(session: AsyncSession, user: User, folder_id: int, name: str) -> Folder:
    folder = await get_folder(session, user, folder_id)
    name = clean_name(name)
    existing = await find_folder(session, user, name)
    if existing is not None and existing.id != folder.id:
        raise ConflictError(f"folder {name!r} already exists")
    folder.name = name
    await session.flush()
    return folder


async def delete_folder(session: AsyncSession, user: User, folder_id: int) -> None:
    """Delete a folder. Its subscriptions move to the top level rather than being removed."""
    folder = await get_folder(session, user, folder_id)
    await session.delete(folder)
    await session.flush()


# --- tags --------------------------------------------------------------------------------


def clean_tag(value: str) -> str:
    return clean_name(value, MAX_TAG_LENGTH).lower()


async def list_tags(session: AsyncSession, user: User) -> list[tuple[Tag, int]]:
    stmt = (
        select(Tag, func.count(Subscription.id))
        .outerjoin(subscription_tags, subscription_tags.c.tag_id == Tag.id)
        .outerjoin(Subscription, Subscription.id == subscription_tags.c.subscription_id)
        .where(Tag.user_id == user.id)
        .group_by(Tag.id)
        .order_by(Tag.name)
    )
    return [(tag, int(count)) for tag, count in (await session.execute(stmt)).all()]


async def get_tag(session: AsyncSession, user: User, tag_id: int) -> Tag:
    tag = await session.get(Tag, tag_id)
    if tag is None or tag.user_id != user.id:
        raise NotFoundError("tag not found")
    return tag


async def get_or_create_tags(session: AsyncSession, user: User, names: list[str]) -> list[Tag]:
    wanted = sorted({clean_tag(n) for n in names})
    if not wanted:
        return []
    await session.execute(
        insert(Tag)
        .values([{"user_id": user.id, "name": n} for n in wanted])
        .on_conflict_do_nothing(constraint="uq_tags_user_id_name")
    )
    stmt = select(Tag).where(Tag.user_id == user.id, Tag.name.in_(wanted)).order_by(Tag.name)
    return list((await session.scalars(stmt)).all())


async def rename_tag(session: AsyncSession, user: User, tag_id: int, name: str) -> Tag:
    tag = await get_tag(session, user, tag_id)
    name = clean_tag(name)
    clash = await session.scalar(
        select(Tag.id).where(Tag.user_id == user.id, Tag.name == name, Tag.id != tag.id)
    )
    if clash is not None:
        raise ConflictError(f"tag {name!r} already exists")
    tag.name = name
    await session.flush()
    return tag


async def delete_tag(session: AsyncSession, user: User, tag_id: int) -> None:
    tag = await get_tag(session, user, tag_id)
    await session.delete(tag)
    await session.flush()


# --- subscriptions -----------------------------------------------------------------------


@dataclass(slots=True)
class SubscriptionView:
    subscription: Subscription
    unread_count: int

    @property
    def display_title(self) -> str:
        s = self.subscription
        return s.title or s.feed.title or s.feed.url


async def get_or_create_feed(session: AsyncSession, url: str) -> tuple[Feed, bool]:
    """Feed rows are shared across users; returns (feed, created)."""
    created = await session.scalar(
        insert(Feed)
        .values(url=url, next_fetch_at=datetime.now(UTC))
        .on_conflict_do_nothing(index_elements=[Feed.url])
        .returning(Feed.id)
    )
    feed = await session.scalar(select(Feed).where(Feed.url == url))
    assert feed is not None
    return feed, created is not None


async def subscribe(
    session: AsyncSession,
    user: User,
    url: str,
    *,
    title: str | None = None,
    folder_id: int | None = None,
    tags: list[str] | None = None,
) -> tuple[Subscription, bool]:
    """Subscribe a user to a (normalized) feed URL; returns (subscription, feed_was_new)."""
    feed, feed_created = await get_or_create_feed(session, url)
    existing = await session.scalar(
        select(Subscription.id).where(
            Subscription.user_id == user.id, Subscription.feed_id == feed.id
        )
    )
    if existing is not None:
        raise ConflictError("already subscribed to this feed")
    if folder_id is not None:
        await get_folder(session, user, folder_id)
    subscription = Subscription(
        user_id=user.id,
        feed_id=feed.id,
        folder_id=folder_id,
        title=clean_name(title, 1024) if title else None,
    )
    subscription.tags = await get_or_create_tags(session, user, tags or [])
    session.add(subscription)
    await session.flush()
    return await get_subscription(session, user, subscription.id), feed_created


async def get_subscription(session: AsyncSession, user: User, subscription_id: int) -> Subscription:
    subscription = await session.scalar(
        select(Subscription)
        .where(Subscription.id == subscription_id, Subscription.user_id == user.id)
        .execution_options(populate_existing=True)
    )
    if subscription is None:
        raise NotFoundError("subscription not found")
    return subscription


def _unread_count_subquery(user_id: int) -> ScalarSelect[int]:
    read_state = and_(
        EntryState.entry_id == Entry.id,
        EntryState.user_id == user_id,
        EntryState.read.is_(True),
    )
    return (
        select(func.count(Entry.id))
        .where(Entry.feed_id == Subscription.feed_id, ~exists().where(read_state))
        .correlate(Subscription)
        .scalar_subquery()
    )


async def list_subscriptions(
    session: AsyncSession,
    user: User,
    *,
    folder_id: int | None = None,
    tag: str | None = None,
) -> list[SubscriptionView]:
    stmt = select(Subscription, _unread_count_subquery(user.id)).where(
        Subscription.user_id == user.id
    )
    if folder_id is not None:
        stmt = stmt.where(Subscription.folder_id == folder_id)
    if tag is not None:
        stmt = stmt.where(Subscription.tags.any(Tag.name == clean_tag(tag)))
    stmt = stmt.join(Subscription.feed).order_by(
        func.lower(func.coalesce(Subscription.title, Feed.title, Feed.url))
    )
    rows = (await session.execute(stmt)).unique().all()
    return [SubscriptionView(sub, int(count or 0)) for sub, count in rows]


async def unread_count(session: AsyncSession, user: User, subscription: Subscription) -> int:
    stmt = (
        select(_unread_count_subquery(user.id))
        .select_from(Subscription)
        .where(Subscription.id == subscription.id)
    )
    return int(await session.scalar(stmt) or 0)


class Unset(enum.Enum):
    UNSET = 0


UNSET = Unset.UNSET


async def update_subscription(
    session: AsyncSession,
    user: User,
    subscription_id: int,
    *,
    title: str | Unset | None = UNSET,
    folder_id: int | Unset | None = UNSET,
    tags: list[str] | None = None,
) -> Subscription:
    subscription = await get_subscription(session, user, subscription_id)
    if title is not UNSET:
        subscription.title = clean_name(title, 1024) if title else None
    if folder_id is not UNSET:
        if folder_id is not None:
            await get_folder(session, user, folder_id)
            subscription.folder_id = folder_id
        else:
            subscription.folder_id = None
    if tags is not None:
        subscription.tags = await get_or_create_tags(session, user, tags)
    await session.flush()
    return await get_subscription(session, user, subscription_id)


async def unsubscribe(session: AsyncSession, user: User, subscription_id: int) -> None:
    subscription = await get_subscription(session, user, subscription_id)
    feed_id = subscription.feed_id
    await session.delete(subscription)
    # Read/star state for that feed is meaningless once unsubscribed, except stars, which the
    # user explicitly asked to keep.
    await session.execute(
        delete(EntryState).where(
            EntryState.user_id == user.id,
            EntryState.starred.is_(False),
            EntryState.entry_id.in_(select(Entry.id).where(Entry.feed_id == feed_id)),
        )
    )
    await session.flush()
