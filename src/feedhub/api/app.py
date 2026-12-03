"""ASGI application factory."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from feedhub.api.deps import AppResources
from feedhub.api.routes import auth, entries, library, misc
from feedhub.config import Settings, get_settings
from feedhub.db import make_engine, make_sessionmaker
from feedhub.fetcher.http import make_client
from feedhub.fetcher.queue import RedisRefreshQueue
from feedhub.services.errors import (
    AuthenticationError,
    ConflictError,
    InvalidInputError,
    NotFoundError,
    ServiceError,
)

_STATUS_FOR_ERROR: dict[type[ServiceError], int] = {
    NotFoundError: status.HTTP_404_NOT_FOUND,
    ConflictError: status.HTTP_409_CONFLICT,
    InvalidInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    AuthenticationError: status.HTTP_401_UNAUTHORIZED,
}


async def _service_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ServiceError)
    code = next(
        (c for kind, c in _STATUS_FOR_ERROR.items() if isinstance(exc, kind)),
        status.HTTP_400_BAD_REQUEST,
    )
    headers = {"WWW-Authenticate": "Bearer"} if code == status.HTTP_401_UNAUTHORIZED else None
    return JSONResponse({"detail": exc.message}, status_code=code, headers=headers)


@asynccontextmanager
async def _default_resources(settings: Settings) -> AsyncIterator[AppResources]:
    async with AsyncExitStack() as stack:
        engine = make_engine(settings.database_url)
        stack.push_async_callback(engine.dispose)
        redis = Redis.from_url(settings.redis_url)
        stack.push_async_callback(redis.aclose)
        client = await stack.enter_async_context(make_client(settings))

        async def ping() -> bool:
            return bool(await redis.ping())

        yield AppResources(
            settings=settings,
            sessionmaker=make_sessionmaker(engine),
            queue=RedisRefreshQueue(redis),
            http_client=client,
            redis_ping=ping,
        )


def create_app(settings: Settings | None = None, resources: AppResources | None = None) -> FastAPI:
    """Build the app. Pass resources to inject test doubles instead of real connections."""
    settings = settings or (resources.settings if resources else get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if resources is not None:
            app.state.resources = resources
            yield
            return
        async with _default_resources(settings) as built:
            app.state.resources = built
            yield

    app = FastAPI(title="feedhub", version="0.1.0", lifespan=lifespan)
    if resources is not None:
        # Set eagerly too: ASGI test transports don't run the lifespan.
        app.state.resources = resources
    app.add_exception_handler(ServiceError, _service_error_handler)
    for module in (auth, library, entries, misc):
        app.include_router(module.router)
    return app


def app_factory() -> FastAPI:
    """Entry point for `uvicorn --factory feedhub.api.app:app_factory`."""
    return create_app()
