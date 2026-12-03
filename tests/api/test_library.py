import httpx
import respx

from tests.api.conftest import FakeQueue, Register, SeedFeed, subscribe_to_seeded
from tests.helpers import fixture_bytes

FEED = "https://blog.example.com/feed.xml"


class TestFolders:
    async def test_crud(self, client: httpx.AsyncClient) -> None:
        created = await client.post("/folders", json={"name": "  Tech   News "})
        assert created.status_code == 201
        folder = created.json()
        assert folder["name"] == "Tech News"

        await client.post("/folders", json={"name": "art"})
        listing = await client.get("/folders")
        assert [f["name"] for f in listing.json()] == ["art", "Tech News"]

        renamed = await client.patch(f"/folders/{folder['id']}", json={"name": "Tech"})
        assert renamed.json()["name"] == "Tech"

        assert (await client.delete(f"/folders/{folder['id']}")).status_code == 204
        assert (await client.delete(f"/folders/{folder['id']}")).status_code == 404

    async def test_duplicates_and_validation(self, client: httpx.AsyncClient) -> None:
        await client.post("/folders", json={"name": "Tech"})
        assert (await client.post("/folders", json={"name": "Tech"})).status_code == 409
        assert (await client.post("/folders", json={"name": "   "})).status_code == 422
        other = (await client.post("/folders", json={"name": "Other"})).json()
        clash = await client.patch(f"/folders/{other['id']}", json={"name": "Tech"})
        assert clash.status_code == 409

    async def test_folders_are_private(self, client: httpx.AsyncClient, register: Register) -> None:
        folder = (await client.post("/folders", json={"name": "Mine"})).json()
        intruder = await register("intruder@example.com")
        assert (await intruder.get("/folders")).json() == []
        response = await intruder.patch(f"/folders/{folder['id']}", json={"name": "x"})
        assert response.status_code == 404
        assert (await intruder.delete(f"/folders/{folder['id']}")).status_code == 404


class TestSubscriptions:
    async def test_subscribe_with_discovery(
        self, client: httpx.AsyncClient, queue: FakeQueue, respx_mock: respx.MockRouter
    ) -> None:
        respx_mock.get("http://blog.example.com/").respond(
            301, headers={"Location": "https://blog.example.com/"}
        )
        respx_mock.get("https://blog.example.com/").respond(
            200,
            content=b'<html><head><link rel="alternate" type="application/rss+xml" '
            b'href="/feed.xml"></head></html>',
        )
        respx_mock.get(FEED).respond(200, content=fixture_bytes("rss2.xml"))
        response = await client.post("/subscriptions", json={"url": "blog.example.com"})
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["feed"]["url"] == FEED
        assert body["unread_count"] == 0
        assert queue.queued == [body["feed"]["id"]]

    async def test_discovery_failure(
        self, client: httpx.AsyncClient, respx_mock: respx.MockRouter
    ) -> None:
        respx_mock.get("https://nothing.example.com/").respond(200, content=b"<html></html>")
        response = await client.post("/subscriptions", json={"url": "https://nothing.example.com"})
        assert response.status_code == 422
        assert "no feed found" in response.json()["detail"]

    async def test_invalid_and_private_urls(self, client: httpx.AsyncClient) -> None:
        for url in ("ftp://x.example/feed", "http://127.0.0.1/feed", "http://localhost:9000/"):
            response = await client.post("/subscriptions", json={"url": url, "discover": False})
            assert response.status_code == 422, url

    async def test_full_lifecycle(
        self, client: httpx.AsyncClient, seed_feed: SeedFeed, queue: FakeQueue
    ) -> None:
        await seed_feed(
            FEED,
            [{"guid": "1", "title": "One"}, {"guid": "2", "title": "Two"}],
            title="Example Blog",
        )
        folder = (await client.post("/folders", json={"name": "Tech"})).json()
        sub = await subscribe_to_seeded(
            client, FEED, folder_id=folder["id"], tags=["Python", "python", "db"]
        )
        assert sub["title"] == "Example Blog"
        assert sub["custom_title"] is None
        assert sub["folder"]["name"] == "Tech"
        assert sub["tags"] == ["db", "python"]

        detail = (await client.get(f"/subscriptions/{sub['id']}")).json()
        assert detail["unread_count"] == 2

        duplicate = await client.post("/subscriptions", json={"url": FEED, "discover": False})
        assert duplicate.status_code == 409

        patched = await client.patch(
            f"/subscriptions/{sub['id']}", json={"title": "My Blog", "tags": ["reading"]}
        )
        assert patched.status_code == 200
        assert patched.json()["title"] == "My Blog"
        assert patched.json()["tags"] == ["reading"]
        # Fields not in the body are left alone.
        assert patched.json()["folder"]["name"] == "Tech"

        cleared = await client.patch(
            f"/subscriptions/{sub['id']}", json={"title": None, "folder_id": None}
        )
        assert cleared.json()["title"] == "Example Blog"
        assert cleared.json()["folder"] is None

        refreshed = await client.post(f"/subscriptions/{sub['id']}/refresh")
        assert refreshed.status_code == 202
        # Already queued by the subscribe call, so the fake queue reports a no-op.
        assert refreshed.json() == {"queued": False}

        assert (await client.delete(f"/subscriptions/{sub['id']}")).status_code == 204
        assert (await client.get(f"/subscriptions/{sub['id']}")).status_code == 404
        assert queue.queued

    async def test_listing_filters_and_order(
        self, client: httpx.AsyncClient, seed_feed: SeedFeed
    ) -> None:
        await seed_feed("https://a.example/feed", [], title="zeta")
        await seed_feed("https://b.example/feed", [], title="Alpha")
        await seed_feed("https://c.example/feed", [], title="beta")
        folder = (await client.post("/folders", json={"name": "F"})).json()
        await subscribe_to_seeded(client, "https://a.example/feed", tags=["x"])
        await subscribe_to_seeded(client, "https://b.example/feed", folder_id=folder["id"])
        await subscribe_to_seeded(client, "https://c.example/feed", tags=["x"])

        titles = [s["title"] for s in (await client.get("/subscriptions")).json()]
        assert titles == ["Alpha", "beta", "zeta"]
        in_folder = (await client.get("/subscriptions", params={"folder_id": folder["id"]})).json()
        assert [s["title"] for s in in_folder] == ["Alpha"]
        tagged = (await client.get("/subscriptions", params={"tag": "X"})).json()
        assert [s["title"] for s in tagged] == ["beta", "zeta"]

    async def test_folder_must_belong_to_user(
        self, client: httpx.AsyncClient, register: Register, seed_feed: SeedFeed
    ) -> None:
        await seed_feed(FEED, [])
        other = await register("other@example.com")
        foreign = (await other.post("/folders", json={"name": "Theirs"})).json()
        response = await client.post(
            "/subscriptions", json={"url": FEED, "discover": False, "folder_id": foreign["id"]}
        )
        assert response.status_code == 404

    async def test_deleting_folder_keeps_subscriptions(
        self, client: httpx.AsyncClient, seed_feed: SeedFeed
    ) -> None:
        await seed_feed(FEED, [])
        folder = (await client.post("/folders", json={"name": "Tmp"})).json()
        sub = await subscribe_to_seeded(client, FEED, folder_id=folder["id"])
        await client.delete(f"/folders/{folder['id']}")
        assert (await client.get(f"/subscriptions/{sub['id']}")).json()["folder"] is None

    async def test_feeds_are_shared_between_users(
        self, client: httpx.AsyncClient, register: Register, seed_feed: SeedFeed
    ) -> None:
        await seed_feed(FEED, [{"guid": "1", "title": "One"}])
        mine = await subscribe_to_seeded(client, FEED)
        other = await register("second@example.com")
        theirs = await subscribe_to_seeded(other, FEED, title="Their name")
        assert mine["feed"]["id"] == theirs["feed"]["id"]
        assert theirs["title"] == "Their name"
        assert (await other.get(f"/subscriptions/{mine['id']}")).status_code == 404


class TestTags:
    async def test_list_rename_delete(self, client: httpx.AsyncClient, seed_feed: SeedFeed) -> None:
        await seed_feed("https://a.example/feed", [])
        await seed_feed("https://b.example/feed", [])
        await subscribe_to_seeded(client, "https://a.example/feed", tags=["news", "daily"])
        sub = await subscribe_to_seeded(client, "https://b.example/feed", tags=["news"])

        tags = (await client.get("/tags")).json()
        assert [(t["name"], t["subscription_count"]) for t in tags] == [("daily", 1), ("news", 2)]
        news = next(t for t in tags if t["name"] == "news")
        daily = next(t for t in tags if t["name"] == "daily")

        renamed = await client.patch(f"/tags/{news['id']}", json={"name": "Headlines"})
        assert renamed.json() == {"id": news["id"], "name": "headlines", "subscription_count": 2}
        clash = await client.patch(f"/tags/{daily['id']}", json={"name": "headlines"})
        assert clash.status_code == 409

        assert (await client.delete(f"/tags/{news['id']}")).status_code == 204
        assert (await client.get(f"/subscriptions/{sub['id']}")).json()["tags"] == []
        assert (await client.delete(f"/tags/{news['id']}")).status_code == 404
