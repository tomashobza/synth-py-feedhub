import httpx

from feedhub.config import Settings
from feedhub.security import create_access_token
from tests.api.conftest import Register


async def test_register_and_login(app_client: httpx.AsyncClient) -> None:
    response = await app_client.post(
        "/auth/register", json={"email": "  New@Example.COM ", "password": "longenough"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["email"] == "new@example.com"
    assert body["is_admin"] is False
    assert "password" not in str(body)

    token = await app_client.post(
        "/auth/token", data={"username": "NEW@example.com", "password": "longenough"}
    )
    assert token.status_code == 200
    assert token.json()["token_type"] == "bearer"

    me = await app_client.get(
        "/me", headers={"Authorization": f"Bearer {token.json()['access_token']}"}
    )
    assert me.status_code == 200
    assert me.json()["email"] == "new@example.com"


async def test_duplicate_email(app_client: httpx.AsyncClient, register: Register) -> None:
    await register("dup@example.com")
    response = await app_client.post(
        "/auth/register", json={"email": "DUP@example.com", "password": "longenough"}
    )
    assert response.status_code == 409


async def test_registration_validation(app_client: httpx.AsyncClient) -> None:
    short = await app_client.post(
        "/auth/register", json={"email": "a@example.com", "password": "short"}
    )
    assert short.status_code == 422
    bad_email = await app_client.post(
        "/auth/register", json={"email": "not-an-email", "password": "longenough"}
    )
    assert bad_email.status_code == 422
    blank = await app_client.post(
        "/auth/register", json={"email": "b@example.com", "password": "          "}
    )
    assert blank.status_code == 422


async def test_wrong_password_and_unknown_user(
    app_client: httpx.AsyncClient, register: Register
) -> None:
    await register("who@example.com", "right-password")
    wrong = await app_client.post(
        "/auth/token", data={"username": "who@example.com", "password": "wrong-password"}
    )
    assert wrong.status_code == 401
    assert wrong.headers["WWW-Authenticate"] == "Bearer"
    unknown = await app_client.post(
        "/auth/token", data={"username": "nobody@example.com", "password": "whatever1"}
    )
    assert unknown.status_code == 401
    assert wrong.json() == unknown.json()


async def test_protected_routes_need_a_valid_token(
    app_client: httpx.AsyncClient, settings: Settings
) -> None:
    assert (await app_client.get("/me")).status_code == 401
    garbage = await app_client.get("/me", headers={"Authorization": "Bearer not.a.jwt"})
    assert garbage.status_code == 401
    # Valid signature, but the user does not exist.
    ghost = create_access_token(999_999, settings)
    response = await app_client.get("/me", headers={"Authorization": f"Bearer {ghost}"})
    assert response.status_code == 401


async def test_change_password(app_client: httpx.AsyncClient, register: Register) -> None:
    client = await register("pw@example.com", "old-password")
    wrong = await client.post(
        "/me/password", json={"current_password": "nope-nope", "new_password": "new-password"}
    )
    assert wrong.status_code == 401
    ok = await client.post(
        "/me/password", json={"current_password": "old-password", "new_password": "new-password"}
    )
    assert ok.status_code == 204
    old = await app_client.post(
        "/auth/token", data={"username": "pw@example.com", "password": "old-password"}
    )
    assert old.status_code == 401
    new = await app_client.post(
        "/auth/token", data={"username": "pw@example.com", "password": "new-password"}
    )
    assert new.status_code == 200


async def test_registration_can_be_disabled(
    app_client: httpx.AsyncClient, settings: Settings
) -> None:
    settings.allow_registration = False
    response = await app_client.post(
        "/auth/register", json={"email": "x@example.com", "password": "longenough"}
    )
    assert response.status_code == 403


async def test_health(app_client: httpx.AsyncClient) -> None:
    response = await app_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": True, "redis": True}
