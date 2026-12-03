import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.api.app import create_app
from feedhub.config import Settings
from tests.conftest import make_test_settings


async def test_app_with_real_resources(
    factory: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/health")
            assert health.json() == {"status": "ok", "database": True, "redis": True}
            await client.post(
                "/auth/register", json={"email": "e2e@example.com", "password": "password123"}
            )
            token = await client.post(
                "/auth/token", data={"username": "e2e@example.com", "password": "password123"}
            )
            assert token.status_code == 200


async def test_health_degraded_when_redis_is_down(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    # Nothing listens on port 1, so the ping fails fast.
    app = create_app(make_test_settings(redis_url="redis://127.0.0.1:1/0"))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/health")
    assert health.status_code == 503
    assert health.json() == {"status": "degraded", "database": True, "redis": False}
