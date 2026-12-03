from fastapi import APIRouter, Query, status

from feedhub.api.deps import CurrentUser, Resources, SessionDep
from feedhub.api.schemas import (
    FeedOut,
    FolderIn,
    FolderOut,
    RefreshResponse,
    SubscriptionCreate,
    SubscriptionOut,
    SubscriptionUpdate,
    TagIn,
    TagOut,
)
from feedhub.services import library
from feedhub.services.discovery import discover_feed
from feedhub.services.errors import InvalidInputError
from feedhub.services.library import UNSET, SubscriptionView
from feedhub.urls import InvalidFeedURLError, normalize_feed_url

router = APIRouter()


def _subscription_out(view: SubscriptionView) -> SubscriptionOut:
    s = view.subscription
    return SubscriptionOut(
        id=s.id,
        title=view.display_title,
        custom_title=s.title,
        folder=FolderOut.model_validate(s.folder) if s.folder else None,
        tags=sorted(t.name for t in s.tags),
        unread_count=view.unread_count,
        feed=FeedOut.model_validate(s.feed),
        created_at=s.created_at,
    )


# --- folders -----------------------------------------------------------------------------


@router.get("/folders", response_model=list[FolderOut], tags=["folders"])
async def list_folders(user: CurrentUser, session: SessionDep) -> list[FolderOut]:
    return [FolderOut.model_validate(f) for f in await library.list_folders(session, user)]


@router.post(
    "/folders", response_model=FolderOut, status_code=status.HTTP_201_CREATED, tags=["folders"]
)
async def create_folder(body: FolderIn, user: CurrentUser, session: SessionDep) -> FolderOut:
    folder = await library.create_folder(session, user, body.name)
    await session.commit()
    return FolderOut.model_validate(folder)


@router.patch("/folders/{folder_id}", response_model=FolderOut, tags=["folders"])
async def rename_folder(
    folder_id: int, body: FolderIn, user: CurrentUser, session: SessionDep
) -> FolderOut:
    folder = await library.rename_folder(session, user, folder_id, body.name)
    await session.commit()
    return FolderOut.model_validate(folder)


@router.delete("/folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["folders"])
async def delete_folder(folder_id: int, user: CurrentUser, session: SessionDep) -> None:
    await library.delete_folder(session, user, folder_id)
    await session.commit()


# --- tags --------------------------------------------------------------------------------


@router.get("/tags", response_model=list[TagOut], tags=["tags"])
async def list_tags(user: CurrentUser, session: SessionDep) -> list[TagOut]:
    return [
        TagOut(id=tag.id, name=tag.name, subscription_count=count)
        for tag, count in await library.list_tags(session, user)
    ]


@router.patch("/tags/{tag_id}", response_model=TagOut, tags=["tags"])
async def rename_tag(tag_id: int, body: TagIn, user: CurrentUser, session: SessionDep) -> TagOut:
    tag = await library.rename_tag(session, user, tag_id, body.name)
    await session.commit()
    count = next(c for t, c in await library.list_tags(session, user) if t.id == tag.id)
    return TagOut(id=tag.id, name=tag.name, subscription_count=count)


@router.delete("/tags/{tag_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["tags"])
async def delete_tag(tag_id: int, user: CurrentUser, session: SessionDep) -> None:
    await library.delete_tag(session, user, tag_id)
    await session.commit()


# --- subscriptions -----------------------------------------------------------------------


@router.get("/subscriptions", response_model=list[SubscriptionOut], tags=["subscriptions"])
async def list_subscriptions(
    user: CurrentUser,
    session: SessionDep,
    folder_id: int | None = None,
    tag: str | None = Query(default=None, max_length=64),
) -> list[SubscriptionOut]:
    views = await library.list_subscriptions(session, user, folder_id=folder_id, tag=tag)
    return [_subscription_out(v) for v in views]


@router.post(
    "/subscriptions",
    response_model=SubscriptionOut,
    status_code=status.HTTP_201_CREATED,
    tags=["subscriptions"],
)
async def subscribe(
    body: SubscriptionCreate, user: CurrentUser, session: SessionDep, resources: Resources
) -> SubscriptionOut:
    settings = resources.settings
    try:
        url = normalize_feed_url(body.url, allow_private=settings.allow_private_networks)
    except InvalidFeedURLError as exc:
        raise InvalidInputError(str(exc)) from exc
    if body.discover:
        url = (await discover_feed(resources.http_client, url, settings)).url
    subscription, _ = await library.subscribe(
        session, user, url, title=body.title, folder_id=body.folder_id, tags=body.tags
    )
    await session.commit()
    # Fetch right away (even for known feeds) so the user sees entries without waiting a cycle.
    await resources.queue.enqueue(subscription.feed_id)
    return _subscription_out(SubscriptionView(subscription, 0))


@router.get(
    "/subscriptions/{subscription_id}", response_model=SubscriptionOut, tags=["subscriptions"]
)
async def get_subscription(
    subscription_id: int, user: CurrentUser, session: SessionDep
) -> SubscriptionOut:
    subscription = await library.get_subscription(session, user, subscription_id)
    unread = await library.unread_count(session, user, subscription)
    return _subscription_out(SubscriptionView(subscription, unread))


@router.patch(
    "/subscriptions/{subscription_id}", response_model=SubscriptionOut, tags=["subscriptions"]
)
async def update_subscription(
    subscription_id: int, body: SubscriptionUpdate, user: CurrentUser, session: SessionDep
) -> SubscriptionOut:
    # Only fields present in the body change; an explicit null clears title or folder.
    fields = body.model_fields_set
    subscription = await library.update_subscription(
        session,
        user,
        subscription_id,
        title=body.title if "title" in fields else UNSET,
        folder_id=body.folder_id if "folder_id" in fields else UNSET,
        tags=body.tags,
    )
    await session.commit()
    unread = await library.unread_count(session, user, subscription)
    return _subscription_out(SubscriptionView(subscription, unread))


@router.delete(
    "/subscriptions/{subscription_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["subscriptions"],
)
async def unsubscribe(subscription_id: int, user: CurrentUser, session: SessionDep) -> None:
    await library.unsubscribe(session, user, subscription_id)
    await session.commit()


@router.post(
    "/subscriptions/{subscription_id}/refresh",
    response_model=RefreshResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["subscriptions"],
)
async def refresh_subscription(
    subscription_id: int, user: CurrentUser, session: SessionDep, resources: Resources
) -> RefreshResponse:
    subscription = await library.get_subscription(session, user, subscription_id)
    return RefreshResponse(queued=await resources.queue.enqueue(subscription.feed_id))
