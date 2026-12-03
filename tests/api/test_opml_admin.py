import httpx
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from feedhub.models import Feed, FeedStatus, User
from feedhub.opml import parse_opml
from tests.api.conftest import FakeQueue, Register, SeedFeed, subscribe_to_seeded
from tests.helpers import fixture_bytes


def upload(content: bytes) -> dict[str, tuple[str, bytes, str]]:
    return {"file": ("subs.opml", content, "text/x-opml")}


async def test_import_opml(client: httpx.AsyncClient, queue: FakeQueue) -> None:
    response = await client.post("/opml/import", files=upload(fixture_bytes("subscriptions.opml")))
    assert response.status_code == 200, response.text
    assert response.json() == {
        "added": 3,
        "already_subscribed": 0,
        "invalid": ["ftp://files.example.com/feed"],
    }
    assert len(queue.queued) == 3

    subs = {s["feed"]["url"]: s for s in (await client.get("/subscriptions")).json()}
    blog = subs["https://blog.example.com/feed.xml"]
    assert blog["title"] == "Example Blog"
    assert blog["folder"]["name"] == "Tech"
    assert blog["tags"] == ["postgres", "programming"]
    assert blog["feed"]["site_url"] == "https://blog.example.com/"
    assert subs["https://atom.example.com/blog/atom.xml"]["folder"]["name"] == "Nested"
    assert subs["https://json.example.com/feed.json"]["folder"] is None

    again = await client.post("/opml/import", files=upload(fixture_bytes("subscriptions.opml")))
    assert again.json()["added"] == 0
    assert again.json()["already_subscribed"] == 3
    assert len((await client.get("/folders")).json()) == 2


async def test_import_existing_feed_is_not_requeued(
    client: httpx.AsyncClient, queue: FakeQueue, seed_feed: SeedFeed
) -> None:
    await seed_feed("https://json.example.com/feed.json", [])
    await client.post("/opml/import", files=upload(fixture_bytes("subscriptions.opml")))
    assert len(queue.queued) == 2


async def test_import_invalid_opml(client: httpx.AsyncClient) -> None:
    response = await client.post("/opml/import", files=upload(b"<html>nope</html>"))
    assert response.status_code == 422
    assert "invalid OPML" in response.json()["detail"]


async def test_import_requires_auth(app_client: httpx.AsyncClient) -> None:
    response = await app_client.post("/opml/import", files=upload(b"<opml/>"))
    assert response.status_code == 401


async def test_export_roundtrip(client: httpx.AsyncClient, seed_feed: SeedFeed) -> None:
    await seed_feed("https://a.example/feed", [], title="A feed")
    await seed_feed("https://b.example/feed", [], title="B feed")
    folder = (await client.post("/folders", json={"name": "Reading"})).json()
    await subscribe_to_seeded(
        client, "https://a.example/feed", folder_id=folder["id"], tags=["t1"], title="Custom"
    )
    await subscribe_to_seeded(client, "https://b.example/feed")

    response = await client.get("/opml/export")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/x-opml+xml")
    assert "attachment" in response.headers["content-disposition"]
    feeds = {f.url: f for f in parse_opml(response.content)}
    assert feeds["https://a.example/feed"].title == "Custom"
    assert feeds["https://a.example/feed"].folder == "Reading"
    assert feeds["https://a.example/feed"].tags == ["t1"]
    assert feeds["https://b.example/feed"].title == "B feed"
    assert feeds["https://b.example/feed"].folder is None


async def make_admin(factory: async_sessionmaker[AsyncSession], email: str) -> None:
    async with factory() as session:
        await session.execute(update(User).where(User.email == email).values(is_admin=True))
        await session.commit()


async def test_admin_endpoints_require_admin(client: httpx.AsyncClient) -> None:
    assert (await client.get("/admin/feeds")).status_code == 403
    assert (await client.post("/admin/feeds/1/enable")).status_code == 403


async def test_admin_feed_listing_and_enable(
    register: Register,
    factory: async_sessionmaker[AsyncSession],
    seed_feed: SeedFeed,
    queue: FakeQueue,
) -> None:
    admin = await register("admin@example.com")
    await make_admin(factory, "admin@example.com")
    healthy = await seed_feed("https://ok.example/feed", [])
    broken = await seed_feed("https://broken.example/feed", [])
    async with factory() as session:
        await session.execute(
            update(Feed)
            .where(Feed.id == broken)
            .values(status=FeedStatus.DISABLED, error_count=50, last_error="HTTP 500")
        )
        await session.commit()

    listing = (await admin.get("/admin/feeds")).json()
    assert [f["id"] for f in listing] == [healthy, broken]
    failing = (await admin.get("/admin/feeds", params={"failing": True})).json()
    assert [(f["id"], f["status"], f["last_error"]) for f in failing] == [
        (broken, "disabled", "HTTP 500")
    ]

    enabled = await admin.post(f"/admin/feeds/{broken}/enable")
    assert enabled.status_code == 202
    assert queue.queued == [broken]
    assert (await admin.get("/admin/feeds", params={"failing": True})).json() == []
    assert (await admin.post("/admin/feeds/999999/enable")).status_code == 404
