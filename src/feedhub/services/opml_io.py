"""Import and export a user's subscriptions as OPML."""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from feedhub.models import Subscription, User
from feedhub.opml import OPMLFeed, parse_opml, render_opml
from feedhub.services import library
from feedhub.services.errors import ConflictError
from feedhub.urls import InvalidFeedURLError, normalize_feed_url


@dataclass(slots=True)
class ImportResult:
    added: int = 0
    already_subscribed: int = 0
    invalid: list[str] = field(default_factory=list)
    # Feeds nobody had subscribed to before; the caller queues them for a first fetch.
    new_feed_ids: list[int] = field(default_factory=list)
    subscribed_feed_ids: list[int] = field(default_factory=list)


async def import_opml(
    session: AsyncSession, user: User, content: bytes, *, allow_private: bool = False
) -> ImportResult:
    result = ImportResult()
    outlines = parse_opml(content)
    folder_ids: dict[str, int] = {}
    for outline in outlines:
        try:
            url = normalize_feed_url(outline.url, allow_private=allow_private)
        except InvalidFeedURLError:
            result.invalid.append(outline.url)
            continue
        folder_id = None
        if outline.folder:
            if outline.folder not in folder_ids:
                folder = await library.get_or_create_folder(session, user, outline.folder)
                folder_ids[outline.folder] = folder.id
            folder_id = folder_ids[outline.folder]
        try:
            # A savepoint keeps one duplicate from rolling back the whole import.
            async with session.begin_nested():
                subscription, feed_created = await library.subscribe(
                    session,
                    user,
                    url,
                    title=outline.title,
                    folder_id=folder_id,
                    tags=outline.tags,
                )
        except ConflictError:
            result.already_subscribed += 1
            continue
        result.added += 1
        result.subscribed_feed_ids.append(subscription.feed_id)
        if feed_created:
            result.new_feed_ids.append(subscription.feed_id)
        if outline.site_url and not subscription.feed.site_url:
            subscription.feed.site_url = outline.site_url[:2048]
    await session.flush()
    return result


async def export_opml(session: AsyncSession, user: User) -> bytes:
    stmt = select(Subscription).where(Subscription.user_id == user.id).order_by(Subscription.id)
    subscriptions = (await session.scalars(stmt)).unique().all()
    feeds = [
        OPMLFeed(
            url=s.feed.url,
            title=s.title or s.feed.title,
            site_url=s.feed.site_url,
            folder=s.folder.name if s.folder else None,
            tags=[t.name for t in s.tags],
        )
        for s in subscriptions
    ]
    return render_opml(
        feeds, title=f"feedhub subscriptions for {user.email}", created=datetime.now(UTC)
    )
