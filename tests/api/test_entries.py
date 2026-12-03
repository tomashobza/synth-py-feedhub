from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from tests.api.conftest import Register, SeedFeed, subscribe_to_seeded

A = "https://a.example/feed"
B = "https://b.example/feed"
T0 = datetime(2024, 1, 1, tzinfo=UTC)


def entries_for(prefix: str, count: int, start: datetime = T0) -> list[dict[str, Any]]:
    return [
        {
            "guid": f"{prefix}-{i}",
            "title": f"{prefix} entry {i}",
            "url": f"https://{prefix}.example/{i}",
            "content": f"<p>Body of {prefix} number {i}</p>",
            "published": start + timedelta(hours=i),
        }
        for i in range(count)
    ]


@pytest.fixture
async def library(client: httpx.AsyncClient, seed_feed: SeedFeed) -> dict[str, Any]:
    await seed_feed(A, entries_for("a", 5), title="Feed A")
    await seed_feed(B, entries_for("b", 3, T0 + timedelta(minutes=30)), title="Feed B")
    folder = (await client.post("/folders", json={"name": "Folder"})).json()
    sub_a = await subscribe_to_seeded(client, A, folder_id=folder["id"], tags=["alpha"])
    sub_b = await subscribe_to_seeded(client, B)
    return {"a": sub_a, "b": sub_b, "folder": folder}


async def all_titles(client: httpx.AsyncClient, **params: Any) -> list[str]:
    response = await client.get("/entries", params={"limit": 200, **params})
    assert response.status_code == 200, response.text
    return [e["title"] for e in response.json()["items"]]


async def test_lists_newest_first_with_feed_titles(
    client: httpx.AsyncClient, library: dict[str, Any]
) -> None:
    response = await client.get("/entries")
    items = response.json()["items"]
    assert len(items) == 8
    stamps = [i["published_at"] for i in items]
    assert stamps == sorted(stamps, reverse=True)
    first = items[0]
    assert first["title"] == "a entry 4"
    assert first["feed_title"] == "Feed A"
    assert first["subscription_id"] == library["a"]["id"]
    assert first["read"] is False
    assert first["starred"] is False
    assert first["content_html"] == "<p>Body of a number 4</p>"
    assert response.json()["next_cursor"] is None


async def test_custom_subscription_title_is_used(
    client: httpx.AsyncClient, library: dict[str, Any]
) -> None:
    await client.patch(f"/subscriptions/{library['b']['id']}", json={"title": "Renamed"})
    items = (await client.get("/entries", params={"subscription_id": library["b"]["id"]})).json()
    assert {i["feed_title"] for i in items["items"]} == {"Renamed"}


async def test_cursor_pagination_walks_everything_once(
    client: httpx.AsyncClient, library: dict[str, Any]
) -> None:
    for order in ("newest", "oldest"):
        seen: list[int] = []
        cursor = None
        pages = 0
        while True:
            params: dict[str, Any] = {"limit": 3, "order": order}
            if cursor:
                params["cursor"] = cursor
            page = (await client.get("/entries", params=params)).json()
            seen.extend(i["id"] for i in page["items"])
            pages += 1
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert pages == 3
        assert len(seen) == len(set(seen)) == 8


async def test_filters(client: httpx.AsyncClient, library: dict[str, Any]) -> None:
    assert len(await all_titles(client, subscription_id=library["a"]["id"])) == 5
    assert len(await all_titles(client, folder_id=library["folder"]["id"])) == 5
    assert len(await all_titles(client, tag="ALPHA")) == 5
    assert len(await all_titles(client, feed_id=library["b"]["feed"]["id"])) == 3
    since = (T0 + timedelta(hours=3)).isoformat()
    assert await all_titles(client, since=since) == ["a entry 4", "a entry 3"]
    until = (T0 + timedelta(minutes=31)).isoformat()
    assert await all_titles(client, until=until) == ["b entry 0", "a entry 0"]
    assert await all_titles(client, q="number 2") == ["b entry 2", "a entry 2"]


async def test_invalid_params(client: httpx.AsyncClient, library: dict[str, Any]) -> None:
    assert (await client.get("/entries", params={"cursor": "garbage!"})).status_code == 422
    assert (await client.get("/entries", params={"limit": 0})).status_code == 422
    assert (await client.get("/entries", params={"limit": 1000})).status_code == 422
    assert (await client.get("/entries", params={"status": "nope"})).status_code == 422
    naive = await client.get("/entries", params={"since": "2024-01-01T00:00:00"})
    assert naive.status_code == 422


async def test_read_and_star_state(client: httpx.AsyncClient, library: dict[str, Any]) -> None:
    items = (await client.get("/entries", params={"limit": 2})).json()["items"]
    first, second = items[0]["id"], items[1]["id"]

    updated = await client.patch(f"/entries/{first}", json={"read": True, "starred": True})
    assert updated.status_code == 200
    assert updated.json()["read"] is True
    assert updated.json()["starred"] is True
    await client.patch(f"/entries/{second}", json={"read": True})
    await client.patch(f"/entries/{second}", json={"read": False})

    assert len(await all_titles(client, status="unread")) == 7
    assert len(await all_titles(client, status="read")) == 1
    assert len(await all_titles(client, status="starred")) == 1
    assert (await client.get("/entries/counts")).json() == {"unread": 7, "starred": 1}

    single = (await client.get(f"/entries/{first}")).json()
    assert single["read"]
    assert single["starred"]

    # Partial update: only starred changes.
    await client.patch(f"/entries/{first}", json={"starred": False})
    single = (await client.get(f"/entries/{first}")).json()
    assert single["read"] is True
    assert single["starred"] is False

    sub = (await client.get(f"/subscriptions/{library['a']['id']}")).json()
    assert sub["unread_count"] == 4


async def test_entries_of_other_users_feeds_are_invisible(
    client: httpx.AsyncClient, register: Register, library: dict[str, Any]
) -> None:
    entry_id = (await client.get("/entries")).json()["items"][0]["id"]
    stranger = await register("stranger@example.com")
    assert (await stranger.get("/entries")).json()["items"] == []
    assert (await stranger.get(f"/entries/{entry_id}")).status_code == 404
    patch = await stranger.patch(f"/entries/{entry_id}", json={"starred": True})
    assert patch.status_code == 404


async def test_state_is_per_user(
    client: httpx.AsyncClient, register: Register, library: dict[str, Any]
) -> None:
    other = await register("other@example.com")
    await subscribe_to_seeded(other, A)
    entry_id = (await client.get("/entries")).json()["items"][0]["id"]
    await client.patch(f"/entries/{entry_id}", json={"read": True})
    theirs = (await other.get(f"/entries/{entry_id}")).json()
    assert theirs["read"] is False


async def test_starred_entries_survive_unsubscribe(
    client: httpx.AsyncClient, library: dict[str, Any]
) -> None:
    items = (await client.get("/entries", params={"subscription_id": library["b"]["id"]})).json()
    starred_id = items["items"][0]["id"]
    read_id = items["items"][1]["id"]
    await client.patch(f"/entries/{starred_id}", json={"starred": True, "read": True})
    await client.patch(f"/entries/{read_id}", json={"read": True})
    await client.delete(f"/subscriptions/{library['b']['id']}")

    assert len(await all_titles(client)) == 5
    starred = (await client.get("/entries", params={"status": "starred"})).json()["items"]
    assert [e["id"] for e in starred] == [starred_id]
    assert starred[0]["subscription_id"] is None
    assert (await client.get(f"/entries/{starred_id}")).status_code == 200
    assert (await client.get(f"/entries/{read_id}")).status_code == 404


class TestMarkRead:
    async def test_requires_scope(self, client: httpx.AsyncClient, library: dict[str, Any]) -> None:
        response = await client.post("/entries/mark-read", json={})
        assert response.status_code == 422

    async def test_by_ids(self, client: httpx.AsyncClient, library: dict[str, Any]) -> None:
        ids = [e["id"] for e in (await client.get("/entries", params={"limit": 3})).json()["items"]]
        response = await client.post("/entries/mark-read", json={"entry_ids": ids})
        assert response.json() == {"marked": 3}
        again = await client.post("/entries/mark-read", json={"entry_ids": ids})
        assert again.json() == {"marked": 0}
        assert len(await all_titles(client, status="unread")) == 5

    async def test_by_subscription_and_folder(
        self, client: httpx.AsyncClient, library: dict[str, Any]
    ) -> None:
        marked = await client.post(
            "/entries/mark-read", json={"subscription_id": library["b"]["id"]}
        )
        assert marked.json() == {"marked": 3}
        marked = await client.post(
            "/entries/mark-read", json={"folder_id": library["folder"]["id"]}
        )
        assert marked.json() == {"marked": 5}
        assert (await client.get("/entries/counts")).json()["unread"] == 0

    async def test_all_with_before(
        self, client: httpx.AsyncClient, library: dict[str, Any]
    ) -> None:
        past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        response = await client.post("/entries/mark-read", json={"all": True, "before": past})
        assert response.json() == {"marked": 0}
        response = await client.post("/entries/mark-read", json={"all": True})
        assert response.json() == {"marked": 8}

    async def test_ids_of_other_users_are_ignored(
        self, client: httpx.AsyncClient, register: Register, library: dict[str, Any]
    ) -> None:
        ids = [e["id"] for e in (await client.get("/entries")).json()["items"]]
        stranger = await register("s@example.com")
        response = await stranger.post("/entries/mark-read", json={"entry_ids": ids})
        assert response.json() == {"marked": 0}


class TestSearch:
    @pytest.fixture
    async def corpus(self, client: httpx.AsyncClient, seed_feed: SeedFeed) -> None:
        await seed_feed(
            "https://db.example/feed",
            [
                {
                    "guid": "pg",
                    "title": "Tuning PostgreSQL indexes",
                    "content": "<p>GIN indexes make <b>full-text</b> search fast. "
                    "We tuned postgres for our workload.</p>",
                    "published": T0,
                },
                {
                    "guid": "redis",
                    "title": "Redis queues",
                    "content": "<p>A reliable queue with BLMOVE. Mentions postgres once.</p>",
                    "published": T0 + timedelta(days=1),
                },
                {
                    "guid": "xss",
                    "title": "Escaping",
                    "content": "<p>The text &lt;script&gt;alert(1)&lt;/script&gt; with a &lt; b "
                    "is postgres-safe</p>",
                    "published": T0 + timedelta(days=2),
                },
                {
                    "guid": "cats",
                    "title": "Cats",
                    "content": "<p>Nothing about databases or queues.</p>",
                    "published": T0 + timedelta(days=3),
                },
            ],
        )
        await subscribe_to_seeded(client, "https://db.example/feed")

    async def test_ranked_results_with_highlights(
        self, client: httpx.AsyncClient, corpus: None
    ) -> None:
        response = await client.get("/search", params={"q": "postgres indexes"})
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 1
        hit = body["items"][0]
        assert hit["entry"]["title"] == "Tuning PostgreSQL indexes"
        assert hit["entry"]["content_html"] is None
        assert "<mark>" in hit["headline"]
        assert hit["rank"] > 0

    async def test_stemming_and_ordering(self, client: httpx.AsyncClient, corpus: None) -> None:
        body = (await client.get("/search", params={"q": "postgres"})).json()
        assert body["total"] == 3
        queue = (await client.get("/search", params={"q": "queue"})).json()
        # Title matches are weighted above body-only matches.
        assert [h["entry"]["title"] for h in queue["items"]] == ["Redis queues", "Cats"]

    async def test_websearch_syntax(self, client: httpx.AsyncClient, corpus: None) -> None:
        negated = (await client.get("/search", params={"q": "postgres -redis"})).json()
        assert negated["total"] == 2
        phrase = (await client.get("/search", params={"q": '"reliable queue"'})).json()
        assert [h["entry"]["title"] for h in phrase["items"]] == ["Redis queues"]
        # Unbalanced quotes and operators must not produce a 500.
        weird = await client.get("/search", params={"q": '"unterminated & | !'})
        assert weird.status_code == 200

    async def test_headline_is_escaped(self, client: httpx.AsyncClient, corpus: None) -> None:
        body = (await client.get("/search", params={"q": "escaping safe"})).json()
        headline = body["items"][0]["headline"]
        assert "<script" not in headline
        assert "a &lt; b" in headline
        assert headline.count("<mark>") == headline.count("</mark>") >= 1

    async def test_pagination_and_filters(self, client: httpx.AsyncClient, corpus: None) -> None:
        page = (
            await client.get("/search", params={"q": "postgres", "limit": 1, "offset": 1})
        ).json()
        assert page["total"] == 3
        assert len(page["items"]) == 1
        starred = (
            await client.get("/search", params={"q": "postgres", "status": "starred"})
        ).json()
        assert starred["total"] == 0

    async def test_q_filter_on_listing(self, client: httpx.AsyncClient, corpus: None) -> None:
        titles = await all_titles(client, q="postgres")
        assert titles == ["Escaping", "Redis queues", "Tuning PostgreSQL indexes"]

    async def test_validation(self, client: httpx.AsyncClient) -> None:
        assert (await client.get("/search")).status_code == 422
        assert (await client.get("/search", params={"q": "   "})).status_code == 422
