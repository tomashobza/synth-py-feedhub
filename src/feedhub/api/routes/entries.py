from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query

from feedhub.api.deps import CurrentUser, SessionDep
from feedhub.api.schemas import (
    CountsOut,
    EntryOut,
    EntryPageOut,
    EntryStateUpdate,
    MarkReadRequest,
    MarkReadResponse,
    SearchHitOut,
    SearchResponse,
)
from feedhub.services import entries
from feedhub.services.entries import EntryFilter, EntryStatus, EntryView, MarkReadScope, Order
from feedhub.services.errors import InvalidInputError

router = APIRouter(tags=["entries"])


def entry_out(view: EntryView, *, include_content: bool = True) -> EntryOut:
    e = view.entry
    return EntryOut(
        id=e.id,
        feed_id=e.feed_id,
        subscription_id=view.subscription_id,
        feed_title=view.feed_title,
        url=e.url,
        title=e.title,
        author=e.author,
        summary=e.summary,
        content_html=e.content_html if include_content else None,
        published_at=e.published_at,
        updated_at=e.updated_at,
        read=view.read,
        starred=view.starred,
    )


@router.get("/entries", response_model=EntryPageOut)
async def list_entries(
    user: CurrentUser,
    session: SessionDep,
    status: EntryStatus = EntryStatus.ALL,
    subscription_id: int | None = None,
    feed_id: int | None = None,
    folder_id: int | None = None,
    tag: Annotated[str | None, Query(max_length=64)] = None,
    since: datetime | None = None,
    until: datetime | None = None,
    q: Annotated[str | None, Query(max_length=256)] = None,
    order: Order = Order.NEWEST,
    limit: Annotated[int, Query(ge=1, le=entries.MAX_PAGE_SIZE)] = 50,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    include_content: bool = True,
) -> EntryPageOut:
    for value in (since, until):
        if value is not None and value.tzinfo is None:
            raise InvalidInputError("since/until must include a timezone")
    filters = EntryFilter(
        status=status,
        subscription_id=subscription_id,
        feed_id=feed_id,
        folder_id=folder_id,
        tag=tag,
        since=since,
        until=until,
        q=q.strip() if q and q.strip() else None,
        order=order,
    )
    page = await entries.list_entries(session, user, filters, limit=limit, cursor=cursor)
    return EntryPageOut(
        items=[entry_out(v, include_content=include_content) for v in page.items],
        next_cursor=page.next_cursor,
    )


@router.get("/entries/counts", response_model=CountsOut)
async def entry_counts(user: CurrentUser, session: SessionDep) -> CountsOut:
    return CountsOut(**await entries.counts(session, user))


@router.post("/entries/mark-read", response_model=MarkReadResponse)
async def mark_read(
    body: MarkReadRequest, user: CurrentUser, session: SessionDep
) -> MarkReadResponse:
    scoped = (
        body.entry_ids is not None or body.subscription_id is not None or body.folder_id is not None
    )
    if not scoped and not body.all:
        raise InvalidInputError("give entry_ids, subscription_id or folder_id, or set all=true")
    if body.before is not None and body.before.tzinfo is None:
        raise InvalidInputError("before must include a timezone")
    marked = await entries.mark_read(
        session,
        user,
        MarkReadScope(
            entry_ids=body.entry_ids,
            subscription_id=body.subscription_id,
            folder_id=body.folder_id,
            before=body.before,
        ),
    )
    await session.commit()
    return MarkReadResponse(marked=marked)


@router.get("/entries/{entry_id}", response_model=EntryOut)
async def get_entry(entry_id: int, user: CurrentUser, session: SessionDep) -> EntryOut:
    return entry_out(await entries.get_entry(session, user, entry_id))


@router.patch("/entries/{entry_id}", response_model=EntryOut)
async def update_entry(
    entry_id: int, body: EntryStateUpdate, user: CurrentUser, session: SessionDep
) -> EntryOut:
    view = await entries.set_state(session, user, entry_id, read=body.read, starred=body.starred)
    await session.commit()
    return entry_out(view)


@router.get("/search", response_model=SearchResponse)
async def search(
    user: CurrentUser,
    session: SessionDep,
    q: Annotated[str, Query(min_length=1, max_length=256)],
    status: EntryStatus = EntryStatus.ALL,
    subscription_id: int | None = None,
    folder_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> SearchResponse:
    hits, total = await entries.search_entries(
        session,
        user,
        q,
        limit=limit,
        offset=offset,
        filters=EntryFilter(status=status, subscription_id=subscription_id, folder_id=folder_id),
    )
    return SearchResponse(
        total=total,
        items=[
            SearchHitOut(
                entry=entry_out(h.view, include_content=False), rank=h.rank, headline=h.headline
            )
            for h in hits
        ],
    )
