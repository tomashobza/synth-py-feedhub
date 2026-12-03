from datetime import UTC, datetime, timedelta

import jwt
import pytest

from feedhub.config import Settings
from feedhub.security import (
    InvalidTokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    needs_rehash,
    verify_password,
)

SETTINGS = Settings(jwt_secret="unit-test-secret-0123456789abcdefghij", access_token_ttl_seconds=60)


def test_password_roundtrip() -> None:
    hashed = hash_password("correct horse battery staple")
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "correct horse battery staple")
    assert not verify_password(hashed, "wrong")
    assert not needs_rehash(hashed)


def test_verify_garbage_hash_is_false() -> None:
    assert not verify_password("not-a-hash", "whatever")


def test_token_roundtrip() -> None:
    token = create_access_token(42, SETTINGS)
    claims = decode_access_token(token, SETTINGS)
    assert claims.user_id == 42
    assert claims.expires_at > datetime.now(UTC)


def test_expired_token() -> None:
    token = create_access_token(1, SETTINGS, now=datetime.now(UTC) - timedelta(hours=1))
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, SETTINGS)


def test_wrong_secret() -> None:
    other = Settings(jwt_secret="another-secret-abcdefghijkl0123456789")
    with pytest.raises(InvalidTokenError):
        decode_access_token(create_access_token(1, other), SETTINGS)


def test_none_algorithm_is_rejected() -> None:
    forged = jwt.encode({"sub": "1", "exp": 9999999999, "iat": 0, "typ": "access"}, None, "none")
    with pytest.raises(InvalidTokenError):
        decode_access_token(forged, SETTINGS)


@pytest.mark.parametrize(
    "payload",
    [
        {"sub": "1", "exp": 9999999999, "iat": 0, "typ": "refresh"},
        {"sub": "abc", "exp": 9999999999, "iat": 0, "typ": "access"},
        {"exp": 9999999999, "iat": 0, "typ": "access"},
    ],
)
def test_bad_claims(payload: dict[str, object]) -> None:
    token = jwt.encode(payload, SETTINGS.jwt_secret, algorithm="HS256")
    with pytest.raises(InvalidTokenError):
        decode_access_token(token, SETTINGS)
