import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import Request, status
from fastapi.exceptions import HTTPException
from joserfc import jwt

from decorators.auth import protected_route
from exceptions.auth_exceptions import OAuthCredentialsException, UserDisabledException
from handler.auth.base_handler import oauth_handler, oct_key
from handler.auth.constants import ALGORITHM
from handler.database import db_user_handler
from handler.redis_handler import redis_client, sync_cache
from models.user import User
from utils.router import APIRouter


def test_create_oauth_token() -> None:
    token = oauth_handler.create_access_token(data={"sub": "test_user"})

    assert isinstance(token, str)


async def test_get_current_active_user_from_bearer_token(admin_user: User) -> None:
    token = oauth_handler.create_access_token(
        data={
            "sub": admin_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(admin_user.oauth_scopes),
        },
    )
    user, claims = await oauth_handler.get_current_active_user_from_bearer_token(token)
    if not user or not claims:
        pytest.fail("User or claims not found")

    assert user.id == admin_user.id
    assert claims["sub"] == admin_user.username
    assert claims["iss"] == "romm:oauth"
    assert set(claims["scopes"].split()).issubset(admin_user.oauth_scopes)
    assert claims["type"] == "access"


async def test_get_current_active_user_from_bearer_token_invalid_token() -> None:
    with pytest.raises(HTTPException):
        await oauth_handler.get_current_active_user_from_bearer_token("invalid_token")


async def test_get_current_active_user_from_bearer_token_invalid_user() -> None:
    token = oauth_handler.create_access_token(
        data={"sub": "invalid_user", "iss": "romm:oauth"}
    )

    with pytest.raises(HTTPException):
        await oauth_handler.get_current_active_user_from_bearer_token(token)


async def test_get_current_active_user_from_bearer_token_disabled_user(
    admin_user: User,
) -> None:
    token = oauth_handler.create_access_token(
        data={
            "sub": admin_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(admin_user.oauth_scopes),
        },
    )

    db_user_handler.update_user(admin_user.id, {"enabled": False})

    try:
        await oauth_handler.get_current_active_user_from_bearer_token(token)
    except HTTPException as e:
        assert e.status_code == status.HTTP_401_UNAUTHORIZED
        assert e.detail == "Disabled user"


async def test_get_current_active_user_from_bearer_token_expired_token(
    admin_user: User,
) -> None:
    token = oauth_handler.create_access_token(
        data={
            "sub": admin_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(admin_user.oauth_scopes),
        },
        expires_delta=timedelta(seconds=-1),
    )

    with pytest.raises(HTTPException) as exc:
        await oauth_handler.get_current_active_user_from_bearer_token(token)

    assert exc.value.status_code == status.HTTP_401_UNAUTHORIZED


def _live_refresh_token(claims: dict[str, str]) -> str:
    """Sign a token whose jti is registered in Redis, so only the given claims can reject it."""
    jti = str(uuid.uuid4())
    expire = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
    redis_client.set(f"refresh-jti:{jti}", "valid", ex=300)
    return jwt.encode(
        {"alg": ALGORITHM}, {**claims, "jti": jti, "exp": expire}, oct_key
    )


async def test_consume_refresh_token_rejects_foreign_issuer(admin_user: User) -> None:
    token = _live_refresh_token(
        {"sub": admin_user.username, "iss": "someone-else", "type": "refresh"}
    )

    with pytest.raises(HTTPException) as exc:
        await oauth_handler.consume_refresh_token(token)

    assert exc.value is OAuthCredentialsException


async def test_consume_refresh_token_rejects_access_token(admin_user: User) -> None:
    token = _live_refresh_token(
        {"sub": admin_user.username, "iss": "romm:oauth", "type": "access"}
    )

    with pytest.raises(HTTPException) as exc:
        await oauth_handler.consume_refresh_token(token)

    assert exc.value is OAuthCredentialsException


async def test_consume_refresh_token_rejects_missing_subject() -> None:
    token = oauth_handler.create_refresh_token(
        data={"iss": "romm:oauth"}, expires_delta=timedelta(minutes=5)
    )

    with pytest.raises(HTTPException) as exc:
        await oauth_handler.consume_refresh_token(token)

    assert exc.value is OAuthCredentialsException


async def test_consume_refresh_token_rejects_deleted_user(admin_user: User) -> None:
    token = oauth_handler.create_refresh_token(
        data={"sub": admin_user.username, "iss": "romm:oauth"},
        expires_delta=timedelta(minutes=5),
    )
    db_user_handler.delete_user(admin_user.id)

    with pytest.raises(HTTPException) as exc:
        await oauth_handler.consume_refresh_token(token)

    assert exc.value is OAuthCredentialsException


async def test_consume_refresh_token_rejects_disabled_user(admin_user: User) -> None:
    token = oauth_handler.create_refresh_token(
        data={"sub": admin_user.username, "iss": "romm:oauth"},
        expires_delta=timedelta(minutes=5),
    )
    db_user_handler.update_user(admin_user.id, {"enabled": False})

    with pytest.raises(HTTPException) as exc:
        await oauth_handler.consume_refresh_token(token)

    assert exc.value is UserDisabledException


def test_protected_route() -> None:
    router = APIRouter()

    @protected_route(router.get, "/test")
    def test_route(request: Request) -> dict[str, str]:
        return {"test": "test"}

    req = Request({"type": "http", "method": "GET", "url": "/test"})

    assert test_route(req) == {"test": "test"}


@pytest.fixture
def clear_revocations() -> Iterator[None]:
    yield
    for key in sync_cache.scan_iter("oauth-revoked-before:*"):
        sync_cache.delete(key)


def _oauth_tokens(user: User) -> tuple[str, str]:
    data = {"sub": user.username, "iss": "romm:oauth"}
    return (
        oauth_handler.create_access_token(data=data),
        oauth_handler.create_refresh_token(
            data=data, expires_delta=timedelta(minutes=5)
        ),
    )


@pytest.mark.usefixtures("clear_revocations")
async def test_revoked_tokens_are_rejected(admin_user: User) -> None:
    access, refresh = _oauth_tokens(admin_user)

    oauth_handler.revoke_user_tokens(admin_user.username)

    with pytest.raises(HTTPException) as exc:
        await oauth_handler.get_current_active_user_from_bearer_token(access)
    assert exc.value is OAuthCredentialsException
    with pytest.raises(HTTPException) as exc:
        await oauth_handler.consume_refresh_token(refresh)
    assert exc.value is OAuthCredentialsException


@pytest.mark.usefixtures("clear_revocations")
async def test_tokens_issued_right_after_a_revocation_work(admin_user: User) -> None:
    oauth_handler.revoke_user_tokens(admin_user.username)

    access, refresh = _oauth_tokens(admin_user)

    user, _ = await oauth_handler.get_current_active_user_from_bearer_token(access)
    assert user and user.id == admin_user.id
    user, _ = await oauth_handler.consume_refresh_token(refresh)
    assert user.id == admin_user.id


@pytest.mark.usefixtures("clear_revocations")
async def test_a_revocation_leaves_other_users_tokens_alone(
    admin_user: User, editor_user: User
) -> None:
    access, refresh = _oauth_tokens(editor_user)

    oauth_handler.revoke_user_tokens(admin_user.username)

    user, _ = await oauth_handler.get_current_active_user_from_bearer_token(access)
    assert user and user.id == editor_user.id
    user, _ = await oauth_handler.consume_refresh_token(refresh)
    assert user.id == editor_user.id


@pytest.mark.usefixtures("clear_revocations")
async def test_a_revocation_rejects_a_token_without_iat(admin_user: User) -> None:
    expire = int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())
    token = jwt.encode(
        {"alg": ALGORITHM},
        {
            "sub": admin_user.username,
            "iss": "romm:oauth",
            "type": "access",
            "exp": expire,
        },
        oct_key,
    )

    oauth_handler.revoke_user_tokens(admin_user.username)

    with pytest.raises(HTTPException) as exc:
        await oauth_handler.get_current_active_user_from_bearer_token(token)
    assert exc.value is OAuthCredentialsException
