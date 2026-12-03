from typing import Annotated

from fastapi import APIRouter, File, Query, Response, UploadFile, status
from sqlalchemy import select, text

from feedhub.api.deps import AdminUser, CurrentUser, Resources, SessionDep
from feedhub.api.schemas import FeedOut, HealthOut, ImportResponse, RefreshResponse
from feedhub.models import Feed, FeedStatus
from feedhub.opml import OPMLError
from feedhub.services import opml_io
from feedhub.services.errors import InvalidInputError, NotFoundError

router = APIRouter()

MAX_OPML_BYTES = 5 * 1024 * 1024


@router.get("/health", response_model=HealthOut, tags=["meta"])
async def health(session: SessionDep, resources: Resources, response: Response) -> HealthOut:
    try:
        await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    try:
        redis_ok = await resources.redis_ping()
    except Exception:
        redis_ok = False
    healthy = db_ok and redis_ok
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthOut(status="ok" if healthy else "degraded", database=db_ok, redis=redis_ok)


@router.post("/opml/import", response_model=ImportResponse, tags=["opml"])
async def import_opml(
    file: Annotated[UploadFile, File(description="OPML document")],
    user: CurrentUser,
    session: SessionDep,
    resources: Resources,
) -> ImportResponse:
    content = await file.read(MAX_OPML_BYTES + 1)
    if len(content) > MAX_OPML_BYTES:
        raise InvalidInputError("OPML file is too large")
    try:
        result = await opml_io.import_opml(
            session, user, content, allow_private=resources.settings.allow_private_networks
        )
    except OPMLError as exc:
        raise InvalidInputError(f"invalid OPML: {exc}") from exc
    await session.commit()
    for feed_id in result.new_feed_ids:
        await resources.queue.enqueue(feed_id)
    return ImportResponse(
        added=result.added,
        already_subscribed=result.already_subscribed,
        invalid=result.invalid,
    )


@router.get("/opml/export", tags=["opml"])
async def export_opml(user: CurrentUser, session: SessionDep) -> Response:
    return Response(
        content=await opml_io.export_opml(session, user),
        media_type="text/x-opml+xml",
        headers={"Content-Disposition": 'attachment; filename="feedhub.opml"'},
    )


@router.get("/admin/feeds", response_model=list[FeedOut], tags=["admin"])
async def admin_feeds(
    _: AdminUser,
    session: SessionDep,
    failing: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[FeedOut]:
    stmt = select(Feed).order_by(Feed.id).limit(limit).offset(offset)
    if failing:
        stmt = stmt.where((Feed.error_count > 0) | (Feed.status == FeedStatus.DISABLED))
    return [FeedOut.model_validate(f) for f in (await session.scalars(stmt)).all()]


@router.post(
    "/admin/feeds/{feed_id}/enable",
    response_model=RefreshResponse,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["admin"],
)
async def admin_enable_feed(
    feed_id: int, _: AdminUser, session: SessionDep, resources: Resources
) -> RefreshResponse:
    feed = await session.get(Feed, feed_id)
    if feed is None:
        raise NotFoundError("feed not found")
    feed.status = FeedStatus.ACTIVE
    feed.error_count = 0
    await session.commit()
    return RefreshResponse(queued=await resources.queue.enqueue(feed_id))
