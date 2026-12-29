import asyncio
import base64
import json
import threading
from datetime import timedelta
from http import HTTPStatus
from typing import Any, cast
from unittest import mock

import httpx2
import pytest
from authlib.integrations.base_client.errors import MismatchingStateError, OAuthError
from fastapi import status
from fastapi.testclient import TestClient
from joserfc.errors import InvalidClaimError
from tests.audit_events import recorded_events
from tests.auth_helpers import user_headers
from tests.factories import make_device_token
from tests.ra_connect_stub import (
    INVALID_CREDENTIALS,
    RA_PASSWORD,
    RA_TOKEN,
    RA_USER,
    UNVERIFIED_EMAIL,
    json_reply,
    ra_connect,
    success,
)
from tests.utils.test_images import jxl_image_bytes

from config import OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS
from endpoints import user as user_endpoints
from endpoints.responses.identity import UserSchema
from handler.auth import base_handler as auth_handler_module
from handler.auth import permission_events
from handler.auth.base_handler import (
    MAX_INVITE_EXPIRY_SECONDS,
    auth_handler,
    oauth_handler,
)
from handler.auth.constants import SESSION_COOKIE_NAME
from handler.auth.middleware.redis_session_middleware import RedisSessionMiddleware
from handler.database import (
    db_device_handler,
    db_notification_handler,
    db_permission_handler,
    db_user_handler,
)
from handler.database.users_handler import DBUsersHandler
from handler.device_install import device_install_handler
from handler.redis_handler import async_cache, redis_client
from handler.socket_handler import ADMIN_ROOM, socket_handler
from islands.streaming.containers.ra_login import ra_login_for_activate
from models.device import Device
from models.notification import NotificationKind
from models.permission import PermAction, PermEntity
from models.user import Role, User
from utils.secret_box import seal


def test_login_logout(client, admin_user: User):
    response = client.get("/api/login")

    assert response.status_code == status.HTTP_405_METHOD_NOT_ALLOWED

    basic_auth = base64.b64encode(b"test_admin:test_admin_password").decode("ascii")
    response = client.post(
        "/api/login", headers={"Authorization": f"Basic {basic_auth}"}
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.cookies.get("romm_session")

    response = client.post("/api/logout")

    assert response.status_code == status.HTTP_200_OK


@pytest.mark.parametrize("known", [True, False])
def test_forgot_password_answers_alike_and_sends_the_link_afterwards(
    client, admin_user: User, known: bool
):
    with mock.patch.object(auth_handler, "send_password_reset_link") as send_link:
        response = client.post(
            "/api/forgot-password",
            json={"username": admin_user.username if known else "nobody"},
        )

    assert response.status_code == status.HTTP_200_OK
    assert response.json() is None
    if known:
        send_link.assert_called_once()
        assert send_link.call_args.args[0].id == admin_user.id
    else:
        send_link.assert_not_called()


def test_get_all_users(client, access_token: str):
    response = client.get(
        "/api/users", headers={"Authorization": f"Bearer {access_token}"}
    )
    assert response.status_code == status.HTTP_200_OK

    users = response.json()
    assert len(users) == 1
    assert users[0]["username"] == "test_admin"


def test_get_user(client, access_token: str, editor_user: User):
    response = client.get(
        f"/api/users/{editor_user.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    user = response.json()
    assert user["username"] == "test_editor"


@mock.patch("endpoints.user.fs_asset_handler.validate_path")
def test_get_user_avatar(
    mock_validate_path, client, viewer_access_token: str, admin_user: User, tmp_path
):
    from handler.database import db_user_handler

    db_user_handler.update_user(
        admin_user.id,
        {"avatar_path": f"users/{admin_user.fs_safe_folder_name}/profile/avatar.png"},
    )
    avatar = tmp_path / "avatar.png"
    avatar.write_bytes(b"PNGDATA")
    mock_validate_path.return_value = avatar

    # Any authenticated user can read any user's avatar.
    response = client.get(
        f"/api/users/{admin_user.id}/avatar",
        headers={"Authorization": f"Bearer {viewer_access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.content == b"PNGDATA"
    assert response.headers["content-type"].startswith("image/")


def test_refresh_ra_for_another_user_is_forbidden(
    client, viewer_access_token: str, admin_user: User
):
    # Rejected on ownership before the user is looked up, so it does not depend
    # on the target having a RetroAchievements username set.
    response = client.post(
        f"/api/users/{admin_user.id}/ra/refresh",
        headers={"Authorization": f"Bearer {viewer_access_token}"},
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_get_user_avatar_none_set(client, access_token: str, admin_user: User):
    response = client.get(
        f"/api/users/{admin_user.id}/avatar",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.parametrize("new_user_role", [Role.USER, Role.ADMIN])
def test_add_user_from_admin_user(client, access_token: str, new_user_role: Role):
    response = client.post(
        "/api/users",
        json={
            "username": "new_user",
            "password": "new_user_password",
            "email": "new_user@example.com",
            "role": new_user_role.value,
        },
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.CREATED

    user = response.json()
    assert user["username"] == "new_user"
    assert user["role"] == new_user_role.value


@pytest.mark.parametrize(
    "fixture_requesting_user, existing_admin_users, expected_status_code",
    [
        ("editor_user", False, HTTPStatus.CREATED),
        ("editor_user", True, HTTPStatus.FORBIDDEN),
        ("viewer_user", False, HTTPStatus.CREATED),
        ("viewer_user", True, HTTPStatus.FORBIDDEN),
    ],
)
def test_add_user_from_unauthorized_user(
    request,
    client,
    admin_user: User,
    fixture_requesting_user: User,
    existing_admin_users: list[User],
    expected_status_code: int,
):
    requesting_user = request.getfixturevalue(fixture_requesting_user)

    data = {
        "sub": requesting_user.username,
        "iss": "romm:oauth",
        "scopes": " ".join(requesting_user.oauth_scopes),
    }
    access_token = oauth_handler.create_access_token(
        data=data, expires_delta=timedelta(seconds=OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS)
    )

    with mock.patch.object(
        DBUsersHandler,
        "get_admin_users",
        return_value=[admin_user] if existing_admin_users else [],
    ):
        response = client.post(
            "/api/users",
            json={
                "username": "new_user",
                "password": "new_user_password",
                "email": "new_user@example.com",
                "role": Role.USER.value,
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == expected_status_code


def test_add_user_with_existing_username(client, access_token: str, admin_user: User):
    response = client.post(
        "/api/users",
        json={
            "username": admin_user.username,
            "password": "new_user_password",
            "email": "new_user@example.com",
            "role": Role.USER.value,
        },
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST

    response = response.json()
    assert response["detail"] == f"Username {admin_user.username} already exists"


def test_update_user(client, access_token: str, editor_user: User):
    assert editor_user.role == Role.USER

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"username": "editor_user_new_username", "role": "user"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    user = response.json()
    assert user["role"] == "user"


def test_role_change_notifies_the_user(
    client, access_token: str, admin_user: User, editor_user: User
):
    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"role": "admin"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    [notification] = db_notification_handler.get_notifications(editor_user.id)
    assert notification.kind == NotificationKind.ROLE_CHANGED
    assert notification.actor_id == admin_user.id
    assert notification.data == {"role": "admin"}


def test_resubmitting_the_same_role_notifies_nobody(
    client, access_token: str, editor_user: User
):
    client.put(
        f"/api/users/{editor_user.id}",
        data={"role": "user"},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert db_notification_handler.get_notifications(editor_user.id) == []


def test_update_user_rejects_non_image_avatar(
    client, access_token: str, editor_user: User
):
    response = client.put(
        f"/api/users/{editor_user.id}",
        files={"avatar": ("avatar.png", b"<script>alert(1)</script>", "image/png")},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "PNG, JPEG, WebP, or GIF" in response.json()["detail"]


def test_update_user_rejects_jpeg_xl_avatar(
    client, access_token: str, editor_user: User
):
    response = client.put(
        f"/api/users/{editor_user.id}",
        files={"avatar": ("avatar.jxl", jxl_image_bytes(), "image/jxl")},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "PNG, JPEG, WebP, or GIF image" in response.json()["detail"]


def test_update_user_accepts_png_avatar(client, access_token: str, editor_user: User):
    # Minimal valid PNG (1x1 transparent pixel)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
        b"\x00\x00\x00\rIDATx\x9cc\xfc\xff\xff?\x00\x05\xfe\x02\xfe\xa75\x81\x84"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    response = client.put(
        f"/api/users/{editor_user.id}",
        files={"avatar": ("payload.html", png_bytes, "image/png")},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    # Server picks the extension from the detected MIME, not the user-supplied filename.
    assert response.json()["avatar_path"].endswith("avatar.png")


def _invite_token(client, access_token: str) -> str:
    response = client.post(
        "/api/users/invite-link",
        params={"role": Role.USER.value},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.CREATED
    return cast(str, response.json()["token"])


def test_register_with_a_bad_token_does_not_disclose_existing_accounts(
    client, access_token: str, editor_user: User
):
    """The token is checked first, so the duplicate-account errors below it
    cannot be used to enumerate accounts without a valid invite."""
    response = client.post(
        "/api/users/register",
        json={
            "username": editor_user.username,
            "email": "someone@example.com",
            "password": "a-good-password",
            "token": "not-a-real-token",
        },
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert editor_user.username not in response.json()["detail"]


def test_a_rejected_registration_leaves_the_invite_usable(
    client, access_token: str, editor_user: User
):
    token = _invite_token(client, access_token)

    # Rejected on the duplicate username, after the token was checked.
    response = client.post(
        "/api/users/register",
        json={
            "username": editor_user.username,
            "email": "someone@example.com",
            "password": "a-good-password",
            "token": token,
        },
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST

    # The invite was verified, not spent, so it still registers an account.
    response = client.post(
        "/api/users/register",
        json={
            "username": "test_invitee",
            "email": "invitee@example.com",
            "password": "a-good-password",
            "token": token,
        },
    )
    assert response.status_code == HTTPStatus.CREATED

    # And now it is spent.
    response = client.post(
        "/api/users/register",
        json={
            "username": "test_invitee_2",
            "email": "invitee2@example.com",
            "password": "a-good-password",
            "token": token,
        },
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST


def test_overlapping_registrations_spend_one_invite_once(client, access_token: str):
    """Two registrations racing on one invite must not both create an account."""
    from handler.database import db_user_handler

    token = _invite_token(client, access_token)
    # Hold each request at the token check until the other arrives, so the only
    # thing that can keep the second out is the consume being one operation.
    rendezvous = threading.Barrier(2)
    live_redis = redis_client

    class _RendezvousRedis:
        def get(self, key, *args, **kwargs):
            value = live_redis.get(key, *args, **kwargs)
            if key.startswith("invite-jti:"):
                rendezvous.wait(timeout=30)
            return value

        def __getattr__(self, name):
            return getattr(live_redis, name)

    responses: list[httpx2.Response] = []

    def register(index: int) -> None:
        responses.append(
            client.post(
                "/api/users/register",
                json={
                    "username": f"test_racer_{index}",
                    "email": f"racer{index}@example.com",
                    "password": "a-good-password",
                    "token": token,
                },
            )
        )

    with mock.patch.object(auth_handler_module, "redis_client", _RendezvousRedis()):
        threads = [threading.Thread(target=register, args=(i,)) for i in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    created = [r for r in responses if r.status_code == HTTPStatus.CREATED]
    assert len(created) == 1

    rejected = [r for r in responses if r.status_code == HTTPStatus.BAD_REQUEST]
    assert [r.json()["detail"] for r in rejected] == [
        "Invite token has already been used or is invalid."
    ]

    # And the loser left no account behind.
    assert (
        sum(
            db_user_handler.get_user_by_username(f"test_racer_{i}") is not None
            for i in range(2)
        )
        == 1
    )


@pytest.mark.parametrize(
    "base_url, expected_url",
    [
        ("https://romm.example.com/", "https://romm.example.com/register?token="),
        ("http://0.0.0.0", None),
        ("http://localhost:3000", None),
        ("http://127.0.0.2:8080", None),
        ("http://[::1]:8080", None),
        ("romm.example.com", None),
        ("ftp://romm.example.com", None),
    ],
)
def test_create_invite_link_url(
    client, access_token: str, base_url: str, expected_url: str | None
):
    with mock.patch("config.ROMM_BASE_URL", base_url):
        response = client.post(
            "/api/users/invite-link",
            params={"role": Role.USER.value},
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == HTTPStatus.CREATED
    invite = response.json()
    if expected_url is None:
        assert invite["url"] is None
    else:
        assert invite["url"] == f"{expected_url}{invite['token']}"


def test_delete_user(client, access_token: str, editor_user: User):
    response = client.delete(
        f"/api/users/{editor_user.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.OK


def test_delete_user_closes_their_device_sockets(
    mocker, client, access_token: str, editor_user: User
):
    token, _ = make_device_token(editor_user, None, scopes="devices.read")
    close = mocker.patch.object(
        user_endpoints, "close_client_token_sockets", mock.AsyncMock()
    )

    response = client.delete(
        f"/api/users/{editor_user.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    close.assert_awaited_once_with([token.id])


def test_delete_user_drops_their_install_requests(
    client, access_token: str, editor_user: User
):
    db_device_handler.add_device(
        Device(id="deleted-user-device", user_id=editor_user.id, name="Handheld")
    )
    install, _ = asyncio.run(
        device_install_handler.create(
            user_id=editor_user.id,
            device_id="deleted-user-device",
            rom_id=7,
            file_ids=[1],
        )
    )

    response = client.delete(
        f"/api/users/{editor_user.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    assert asyncio.run(device_install_handler.get(install.id)) is None


def test_disabling_a_user_closes_their_device_sockets(
    mocker, client, access_token: str, editor_user: User
):
    token, _ = make_device_token(editor_user, None, scopes="devices.read")
    close = mocker.patch.object(
        user_endpoints, "close_client_token_sockets", mock.AsyncMock()
    )

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"enabled": "false"},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    close.assert_awaited_once_with([token.id])


def test_changing_a_users_role_closes_their_device_sockets(
    mocker, client, access_token: str, editor_user: User
):
    token, _ = make_device_token(editor_user, None, scopes="devices.read")
    close = mocker.patch.object(
        permission_events, "close_client_token_sockets", mock.AsyncMock()
    )

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"role": "admin"},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    close.assert_awaited_once_with([token.id], netplay=False)


@pytest.mark.parametrize("form", [{"ra_username": "someone"}, {"enabled": "true"}])
def test_other_user_edits_leave_their_device_sockets_open(
    mocker, client, access_token: str, editor_user: User, form
):
    make_device_token(editor_user, None, scopes="devices.read")
    close = mocker.patch.object(
        user_endpoints, "close_client_token_sockets", mock.AsyncMock()
    )

    response = client.put(
        f"/api/users/{editor_user.id}",
        data=form,
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    close.assert_not_awaited()


@pytest.mark.asyncio
async def test_admin_password_reset_invalidates_the_target_user_sessions(
    client, access_token: str, editor_user: User
):
    """The reason the revocation is not scoped to the caller: an admin resetting
    a compromised account has to end that account's sessions, not their own."""
    basic_auth = base64.b64encode(
        f"{editor_user.username}:test_editor_password".encode("ascii")
    ).decode("ascii")
    response = client.post(
        "/api/login", headers={"Authorization": f"Basic {basic_auth}"}
    )
    assert response.status_code == HTTPStatus.OK
    target_session = response.cookies.get("romm_session")
    assert target_session is not None

    target_cookie = {"Cookie": f"romm_session={target_session}"}
    assert client.get("/api/users/me", headers=target_cookie).status_code == (
        HTTPStatus.OK
    )

    client.cookies.clear()

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"password": "reset_by_admin_password"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.OK

    response = client.get("/api/users/me", headers=target_cookie)
    assert response.status_code in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN)

    # The admin's own credentials still work.
    response = client.get(
        "/api/users", headers={"Authorization": f"Bearer {access_token}"}
    )
    assert response.status_code == HTTPStatus.OK


@pytest.mark.asyncio
async def test_a_failed_revocation_leaves_the_password_unchanged(
    client, access_token: str, editor_user: User
):
    """An unreachable Redis aborts the change instead of committing it."""
    original_hash = editor_user.hashed_password

    with mock.patch.object(
        RedisSessionMiddleware,
        "clear_user_sessions",
        side_effect=ConnectionError("redis is down"),
    ):
        with pytest.raises(ConnectionError):
            client.put(
                f"/api/users/{editor_user.id}",
                data={"password": "reset_while_redis_is_down"},
                headers={"Authorization": f"Bearer {access_token}"},
            )

    db_user = DBUsersHandler().get_user(editor_user.id)
    assert db_user is not None
    assert db_user.hashed_password == original_hash


@pytest.mark.asyncio
async def test_a_failed_post_write_revocation_does_not_fail_the_change(
    client, access_token: str, editor_user: User
):
    """The write has committed by the second pass, so its failure is logged."""
    original_hash = editor_user.hashed_password
    calls: list[str] = []

    async def revoke_then_fail(user_id: str) -> None:
        calls.append(user_id)
        if len(calls) == 2:
            raise ConnectionError("redis went down mid-update")

    with mock.patch.object(
        RedisSessionMiddleware, "clear_user_sessions", side_effect=revoke_then_fail
    ):
        response = client.put(
            f"/api/users/{editor_user.id}",
            data={"password": "reset_with_redis_failing_late"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == HTTPStatus.OK
    assert len(calls) == 2

    db_user = DBUsersHandler().get_user(editor_user.id)
    assert db_user is not None
    assert db_user.hashed_password != original_hash


@pytest.mark.asyncio
async def test_sessions_are_revoked_on_both_sides_of_the_write(
    client, access_token: str, editor_user: User
):
    """The second pass catches a login the old password was still good for."""
    calls: list[str] = []
    real_update = DBUsersHandler.update_user

    def record_update(
        self: DBUsersHandler, id: int, data: dict[str, Any], *args: Any, **kwargs: Any
    ) -> User:
        # `set_last_active` writes on every authenticated request; only the
        # credential write is being ordered here.
        if "hashed_password" in data:
            calls.append("write")
        return real_update(self, id, data, *args, **kwargs)

    async def record_revoke(user_id: str) -> None:
        calls.append("revoke")

    with (
        mock.patch.object(DBUsersHandler, "update_user", record_update),
        mock.patch.object(
            RedisSessionMiddleware, "clear_user_sessions", side_effect=record_revoke
        ),
    ):
        response = client.put(
            f"/api/users/{editor_user.id}",
            data={"password": "another_reset_password"},
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == HTTPStatus.OK
    assert calls == ["revoke", "write", "revoke"]


@pytest.mark.asyncio
async def test_password_change_invalidates_sessions(client, admin_user: User):
    # Get the user's session cookie
    basic_auth = base64.b64encode(
        f"{admin_user.username}:test_admin_password".encode("ascii")
    ).decode("ascii")
    response = client.post(
        "/api/login", headers={"Authorization": f"Basic {basic_auth}"}
    )
    assert response.status_code == HTTPStatus.OK
    old_session_cookie = response.cookies.get("romm_session")
    assert old_session_cookie is not None

    def _cookie_header(cookie_value: str) -> dict[str, str]:
        return {"Cookie": f"romm_session={cookie_value}"}

    # Verify session works
    response = client.get("/api/users/me", headers=_cookie_header(old_session_cookie))
    assert response.status_code == HTTPStatus.OK

    # Update the user's password
    response = client.put(
        f"/api/users/{admin_user.id}",
        data={
            "password": "new_admin_password",
            "current_password": "test_admin_password",
        },
        headers={"Authorization": f"Basic {basic_auth}"},
    )
    assert response.status_code == HTTPStatus.OK

    # Attempt to access a protected resource using the old session cookie
    response = client.get("/api/users/me", headers=_cookie_header(old_session_cookie))
    assert response.status_code in [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN]

    # Login with the new credentials
    basic_auth_new = base64.b64encode(
        f"{admin_user.username}:new_admin_password".encode("ascii")
    ).decode("ascii")
    response = client.post(
        "/api/login", headers={"Authorization": f"Basic {basic_auth_new}"}
    )
    assert response.status_code == HTTPStatus.OK
    new_session_cookie = response.cookies.get("romm_session")
    assert new_session_cookie is not None
    assert new_session_cookie != old_session_cookie

    # Attempt to access a protected resource using the new session cookie
    response = client.get("/api/users/me", headers=_cookie_header(new_session_cookie))
    assert response.status_code == HTTPStatus.OK

    await RedisSessionMiddleware.clear_user_sessions(admin_user.username)


def _password_grant(client, username: str, password: str) -> httpx2.Response:
    response: httpx2.Response = client.post(
        "/api/token",
        data={
            "grant_type": "password",
            "username": username,
            "password": password,
            "scope": "me.read me.write",
        },
    )
    return response


def test_password_change_revokes_oauth_tokens(
    client, admin_user: User, editor_user: User
):
    old = _password_grant(client, admin_user.username, "test_admin_password").json()
    other = _password_grant(client, editor_user.username, "test_editor_password")
    other_tokens = other.json()

    response = client.put(
        f"/api/users/{admin_user.id}",
        data={
            "password": "new_admin_password",
            "current_password": "test_admin_password",
        },
        headers={"Authorization": f"Bearer {old['access_token']}"},
    )
    assert response.status_code == HTTPStatus.OK

    response = client.get(
        "/api/users/me", headers={"Authorization": f"Bearer {old['access_token']}"}
    )
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    response = client.post(
        "/api/token",
        data={"grant_type": "refresh_token", "refresh_token": old["refresh_token"]},
    )
    assert response.status_code == HTTPStatus.UNAUTHORIZED

    new = _password_grant(client, admin_user.username, "new_admin_password")
    assert new.status_code == HTTPStatus.OK
    new_tokens = new.json()
    response = client.get(
        "/api/users/me",
        headers={"Authorization": f"Bearer {new_tokens['access_token']}"},
    )
    assert response.status_code == HTTPStatus.OK
    response = client.post(
        "/api/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": new_tokens["refresh_token"],
        },
    )
    assert response.status_code == HTTPStatus.OK

    response = client.get(
        "/api/users/me",
        headers={"Authorization": f"Bearer {other_tokens['access_token']}"},
    )
    assert response.status_code == HTTPStatus.OK
    response = client.post(
        "/api/token",
        data={
            "grant_type": "refresh_token",
            "refresh_token": other_tokens["refresh_token"],
        },
    )
    assert response.status_code == HTTPStatus.OK


def test_a_rename_revokes_tokens_for_whoever_takes_the_old_username(
    client, access_token: str, editor_user: User
):
    old = _password_grant(client, editor_user.username, "test_editor_password").json()

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"username": "renamed_editor"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.OK
    DBUsersHandler().add_user(
        User(username=editor_user.username, hashed_password="x", role=Role.USER)
    )

    response = client.post(
        "/api/token",
        data={"grant_type": "refresh_token", "refresh_token": old["refresh_token"]},
    )
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    new = _password_grant(client, "renamed_editor", "test_editor_password")
    assert new.status_code == HTTPStatus.OK


def test_a_deletion_revokes_tokens_for_whoever_takes_the_username(
    client, access_token: str, editor_user: User
):
    old = _password_grant(client, editor_user.username, "test_editor_password").json()

    response = client.delete(
        f"/api/users/{editor_user.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.OK
    DBUsersHandler().add_user(
        User(username=editor_user.username, hashed_password="x", role=Role.USER)
    )

    response = client.get(
        "/api/users/me", headers={"Authorization": f"Bearer {old['access_token']}"}
    )
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    response = client.post(
        "/api/token",
        data={"grant_type": "refresh_token", "refresh_token": old["refresh_token"]},
    )
    assert response.status_code == HTTPStatus.UNAUTHORIZED


@pytest.mark.asyncio
async def test_logout_invalidates_session(client, admin_user: User):
    # Get the user's session cookie
    basic_auth = base64.b64encode(
        f"{admin_user.username}:test_admin_password".encode("ascii")
    ).decode("ascii")
    response = client.post(
        "/api/login", headers={"Authorization": f"Basic {basic_auth}"}
    )
    assert response.status_code == HTTPStatus.OK
    session_cookie = response.cookies.get("romm_session")
    assert session_cookie is not None

    def _cookie_header(cookie_value: str) -> dict[str, str]:
        return {"Cookie": f"romm_session={cookie_value}"}

    # Verify session works
    response = client.get("/api/users/me", headers=_cookie_header(session_cookie))
    assert response.status_code == HTTPStatus.OK

    # Log out the user
    response = client.post("/api/logout", headers=_cookie_header(session_cookie))
    assert response.status_code == HTTPStatus.OK

    # Attempt to access a protected resource using the old session cookie
    response = client.get("/api/users/me", headers=_cookie_header(session_cookie))
    assert response.status_code in [HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN]

    await RedisSessionMiddleware.clear_user_sessions(admin_user.username)


def test_logout_without_oidc_returns_no_body(client, admin_user: User):
    """Test that logout without OIDC session returns no OIDC logout URL."""
    basic_auth = base64.b64encode(b"test_admin:test_admin_password").decode("ascii")
    response = client.post(
        "/api/login", headers={"Authorization": f"Basic {basic_auth}"}
    )
    assert response.status_code == HTTPStatus.OK

    response = client.post("/api/logout")
    assert response.status_code == HTTPStatus.OK
    # Non-OIDC session should not return an oidc_logout_url
    assert response.json() is None


@pytest.mark.asyncio
async def test_logout_with_oidc_rp_initiated_logout(client, admin_user: User):
    """Test that logout with OIDC RP-Initiated Logout returns the end-session URL."""
    basic_auth = base64.b64encode(b"test_admin:test_admin_password").decode("ascii")
    response = client.post(
        "/api/login", headers={"Authorization": f"Basic {basic_auth}"}
    )
    assert response.status_code == HTTPStatus.OK
    session_cookie = response.cookies.get("romm_session")
    assert session_cookie is not None

    end_session_url = "https://auth.example.com/application/o/romm/end-session/"
    fake_id_token = "fake.id.token"

    # The session middleware uses async_cache (not sync_cache), so we must use
    # async_cache to inject oidc_id_token into the session data in Redis.
    session_data_raw = await async_cache.get(f"session:{session_cookie}")
    assert session_data_raw is not None
    session_dict = json.loads(session_data_raw)
    session_dict["oidc_id_token"] = fake_id_token
    await async_cache.set(f"session:{session_cookie}", json.dumps(session_dict))

    with (
        mock.patch("endpoints.auth.OIDC_RP_INITIATED_LOGOUT", True),
        mock.patch("endpoints.auth.OIDC_END_SESSION_ENDPOINT", end_session_url),
    ):
        response = client.post(
            "/api/logout",
            headers={"Cookie": f"romm_session={session_cookie}"},
        )
        assert response.status_code == HTTPStatus.OK
        data = response.json()
        assert data is not None
        assert "oidc_logout_url" in data
        assert data["oidc_logout_url"].startswith(end_session_url)
        assert f"id_token_hint={fake_id_token}" in data["oidc_logout_url"]


def _rejected_oidc_callback(
    client: TestClient,
    error: Exception | None = None,
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    fake_oauth = mock.MagicMock()
    fake_oauth.openid.authorize_access_token = mock.AsyncMock(
        side_effect=error or MismatchingStateError()
    )
    with (
        mock.patch("endpoints.auth.OIDC_ENABLED", True),
        mock.patch("endpoints.auth.oauth", fake_oauth),
    ):
        return client.get(
            "/api/oauth/openid?code=new&state=spent",
            headers=headers,
            follow_redirects=False,
        )


@pytest.mark.parametrize(
    "error",
    [
        MismatchingStateError(),
        OAuthError(error="access_denied"),
        InvalidClaimError("nonce"),
    ],
    ids=["spent_state", "provider_error", "invalid_id_token"],
)
def test_oidc_callback_rejected_redirects_to_login(
    client: TestClient, error: Exception
):
    response = _rejected_oidc_callback(client, error)

    assert response.status_code == HTTPStatus.TEMPORARY_REDIRECT
    assert response.headers["location"] == "/login?bypass_autologin=true"


def test_oidc_callback_rejected_in_kiosk_mode_redirects_to_login(
    client: TestClient,
):
    with mock.patch("handler.auth.hybrid_auth.KIOSK_MODE", True):
        response = _rejected_oidc_callback(client)

    assert response.status_code == HTTPStatus.TEMPORARY_REDIRECT
    assert response.headers["location"] == "/login?bypass_autologin=true"


def test_oidc_callback_with_spent_state_keeps_existing_session(
    client: TestClient, admin_user: User
):
    basic_auth = base64.b64encode(b"test_admin:test_admin_password").decode("ascii")
    response = client.post(
        "/api/login", headers={"Authorization": f"Basic {basic_auth}"}
    )
    session_cookie = response.cookies.get(SESSION_COOKIE_NAME)
    assert session_cookie is not None
    cookie_header = {"Cookie": f"{SESSION_COOKIE_NAME}={session_cookie}"}

    response = _rejected_oidc_callback(client, headers=cookie_header)

    assert response.status_code == HTTPStatus.TEMPORARY_REDIRECT
    assert response.headers["location"] == "/"
    assert client.get("/api/users/me", headers=cookie_header).status_code == (
        status.HTTP_200_OK
    )


def test_update_user_with_valid_ui_settings(
    client, access_token: str, editor_user: User
):
    """Test updating a user with valid ui_settings JSON object."""
    valid_ui_settings = {
        "theme": "dark",
        "language": "en",
        "notifications_enabled": True,
        "items_per_page": 50,
    }

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"ui_settings": json.dumps(valid_ui_settings)},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.OK

    user = response.json()
    assert user["ui_settings"] == valid_ui_settings

    # Verify settings are properly stored by retrieving the user again
    response = client.get(
        f"/api/users/{editor_user.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.OK
    user = response.json()
    assert user["ui_settings"] == valid_ui_settings


def test_update_user_with_invalid_ui_settings_json(
    client, access_token: str, editor_user: User
):
    """Test that updating ui_settings with invalid JSON returns 400."""
    invalid_json = '{"theme": "dark", "language": "en"'  # Missing closing brace

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"ui_settings": invalid_json},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert "Invalid ui_settings JSON" in response.json()["detail"]


@pytest.mark.parametrize(
    "non_object_value",
    [
        '["array", "value"]',  # Array
        '"string_value"',  # String
        "123",  # Number
        "true",  # Boolean
        "null",  # Null
    ],
)
def test_update_user_with_non_object_ui_settings(
    client, access_token: str, editor_user: User, non_object_value: str
):
    """Test that updating ui_settings with non-object JSON returns 400."""
    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"ui_settings": non_object_value},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert "Invalid ui_settings JSON" in response.json()["detail"]


def test_update_user_ui_settings_empty_object(
    client, access_token: str, editor_user: User
):
    """Test that updating ui_settings with an empty object is valid."""
    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"ui_settings": "{}"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.OK

    user = response.json()
    assert user["ui_settings"] == {}


def test_update_user_ui_settings_nested_object(
    client, access_token: str, editor_user: User
):
    """Test that nested objects in ui_settings are properly handled."""
    nested_settings = {
        "theme": {"mode": "dark", "accent": "blue"},
        "layout": {"sidebar": {"collapsed": False, "width": 250}},
        "preferences": {"autoSave": True, "confirmDelete": True},
    }

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"ui_settings": json.dumps(nested_settings)},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == HTTPStatus.OK

    user = response.json()
    assert user["ui_settings"] == nested_settings


def test_overlong_ra_username_rejected(client, access_token: str, admin_user: User):
    response = client.put(
        f"/api/users/{admin_user.id}",
        data={"ra_username": "x" * 256},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def _seal_login_for(user_id: int, username: str, token: str) -> None:
    db_user_handler.update_user(
        user_id, {"ra_login_sealed": seal({"username": username, "token": token})}
    )


def test_the_user_schema_has_no_field_for_the_sealed_login(
    client, access_token: str, admin_user: User
):
    _seal_login_for(admin_user.id, "alice", "tok456secret")

    response = client.get(
        "/api/users/me", headers={"Authorization": f"Bearer {access_token}"}
    )

    assert response.status_code == HTTPStatus.OK
    assert "ra_login_sealed" not in UserSchema.model_fields
    assert "ra_login_sealed" not in response.json()
    assert "tok456secret" not in response.text


def test_changing_ra_username_drops_the_stored_login(
    client, access_token: str, editor_user: User
):
    DBUsersHandler().update_user(editor_user.id, {"ra_username": "alice"})
    _seal_login_for(editor_user.id, "alice", "tok456secret")

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"ra_username": "someone-else"},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    db_user = DBUsersHandler().get_user(editor_user.id)
    assert db_user is not None
    assert db_user.ra_username == "someone-else"
    assert db_user.ra_login_sealed is None
    [event] = [e for e in recorded_events() if e.action == "user.edit"]
    assert event.data["changed"] == ["ra_username"]
    assert "alice" not in str(event.data)


def test_resaving_the_same_ra_username_keeps_the_stored_login(
    client, access_token: str, editor_user: User
):
    DBUsersHandler().update_user(editor_user.id, {"ra_username": "alice"})
    _seal_login_for(editor_user.id, "alice", "tok456secret")

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"ra_username": "alice"},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    db_user = DBUsersHandler().get_user(editor_user.id)
    assert db_user is not None
    assert ra_login_for_activate(db_user) == {
        "username": "alice",
        "token": "tok456secret",
    }
    assert [e for e in recorded_events() if e.action == "user.edit"] == []


def test_correcting_ra_username_to_the_stored_logins_account_keeps_it(
    client, access_token: str, editor_user: User
):
    """Naming the account the emulator logged in to, in any case, keeps the login."""
    DBUsersHandler().update_user(editor_user.id, {"ra_username": "bob"})
    _seal_login_for(editor_user.id, "Alice", "tok456secret")

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"ra_username": "alice"},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    db_user = DBUsersHandler().get_user(editor_user.id)
    assert db_user is not None
    assert db_user.ra_username == "alice"
    assert ra_login_for_activate(db_user) == {
        "username": "Alice",
        "token": "tok456secret",
    }


def test_an_empty_ra_username_clears_it_and_drops_the_login(
    client, access_token: str, editor_user: User
):
    """An empty value unlinks the profile, so the login for that account goes too."""
    DBUsersHandler().update_user(editor_user.id, {"ra_username": "alice"})
    _seal_login_for(editor_user.id, "alice", "tok456secret")

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"ra_username": ""},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    db_user = DBUsersHandler().get_user(editor_user.id)
    assert db_user is not None
    assert not db_user.ra_username
    assert db_user.ra_login_sealed is None


# ── RetroAchievements link and unlink ───────────────────────────────────────


def _link(client, token: str, user_id: int, **body: Any):
    payload = {"username": "alice", "password": RA_PASSWORD, **body}
    return client.post(
        f"/api/users/{user_id}/ra/login",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )


def _unlink(client, token: str, user_id: int):
    return client.delete(
        f"/api/users/{user_id}/ra/login",
        headers={"Authorization": f"Bearer {token}"},
    )


def test_linking_stores_the_sealed_login_and_reports_it(
    client, editor_access_token: str, editor_user: User
):
    with ra_connect(json_reply(success())):
        response = _link(client, editor_access_token, editor_user.id)

    assert response.status_code == HTTPStatus.OK, response.text
    assert response.json()["ra_login_stored"] is True
    assert response.json()["ra_username"] == RA_USER
    assert RA_TOKEN not in response.text
    assert RA_PASSWORD not in response.text
    db_user = db_user_handler.get_user(editor_user.id)
    assert db_user is not None
    assert ra_login_for_activate(db_user) == {"username": RA_USER, "token": RA_TOKEN}
    [event] = [e for e in recorded_events() if e.action == "user.ra_login_set"]
    assert event.actor_id == editor_user.id
    assert not event.data


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(json_reply(INVALID_CREDENTIALS, status=401), id="wrong-password"),
        pytest.param(json_reply(INVALID_CREDENTIALS, status=401), id="unknown-user"),
        pytest.param(json_reply({"Success": False}), id="success-false"),
        pytest.param(json_reply(UNVERIFIED_EMAIL, status=403), id="unverified"),
    ],
)
def test_a_rejected_link_is_a_400_with_one_message(
    client, editor_access_token: str, editor_user: User, reply
):
    """400, not 401: the frontend signs the user out of RomM on any 401."""
    with ra_connect(reply):
        response = _link(client, editor_access_token, editor_user.id)

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["detail"] == (
        "RetroAchievements rejected the username or password."
    )
    assert RA_PASSWORD not in response.text


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        pytest.param(
            httpx2.ReadTimeout("slow"), HTTPStatus.GATEWAY_TIMEOUT, id="timeout"
        ),
        pytest.param(httpx2.ConnectError("refused"), HTTPStatus.BAD_GATEWAY, id="down"),
        pytest.param(
            httpx2.Response(200, text="<html/>"), HTTPStatus.BAD_GATEWAY, id="not-json"
        ),
    ],
)
def test_an_unreachable_ra_is_a_502_or_504(
    client, editor_access_token: str, editor_user: User, reply, code
):
    with ra_connect(reply, reply):
        response = _link(client, editor_access_token, editor_user.id)

    assert response.status_code == code
    assert (
        response.json()["detail"]
        == "RetroAchievements could not be reached. Try again."
    )
    assert RA_PASSWORD not in response.text


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(json_reply(INVALID_CREDENTIALS, status=401), id="rejected"),
        pytest.param(httpx2.ReadTimeout("slow"), id="timeout"),
        pytest.param(httpx2.ConnectError("refused"), id="down"),
        pytest.param(httpx2.Response(200, text="<html/>"), id="not-json"),
    ],
)
def test_a_failed_link_leaves_the_user_as_it_was(
    client, editor_access_token: str, editor_user: User, reply
):
    db_user_handler.update_user(editor_user.id, {"ra_username": "old"})
    _seal_login_for(editor_user.id, "old", "old-token")
    before = db_user_handler.get_user(editor_user.id)
    assert before is not None

    with ra_connect(reply, reply):
        _link(client, editor_access_token, editor_user.id)

    after = db_user_handler.get_user(editor_user.id)
    assert after is not None
    assert after.ra_login_sealed == before.ra_login_sealed
    assert after.ra_username == "old"
    assert [e for e in recorded_events() if e.action == "user.ra_login_set"] == []


def test_linking_again_replaces_the_login_and_the_username(
    client, editor_access_token: str, editor_user: User
):
    with ra_connect(
        json_reply(success(user="Alice_RA", token="first-token")),
        json_reply(success(user="Bob_RA", token="second-token")),
    ):
        _link(client, editor_access_token, editor_user.id)
        response = _link(client, editor_access_token, editor_user.id, username="bob")

    assert response.json()["ra_username"] == "Bob_RA"
    db_user = db_user_handler.get_user(editor_user.id)
    assert db_user is not None
    assert ra_login_for_activate(db_user) == {
        "username": "Bob_RA",
        "token": "second-token",
    }


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"username": ""}, id="no-username"),
        pytest.param({"password": ""}, id="no-password"),
        pytest.param({"username": "x" * 256}, id="long-username"),
        pytest.param({"password": "x" * 257}, id="long-password"),
    ],
)
def test_a_missing_or_overlong_field_is_a_400_that_never_calls_ra(
    client, editor_access_token: str, editor_user: User, body
):
    with ra_connect() as stub:
        response = _link(client, editor_access_token, editor_user.id, **body)

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert stub.requests == []
    assert RA_PASSWORD not in response.text


def test_a_malformed_body_does_not_echo_the_password(
    client, editor_access_token: str, editor_user: User
):
    response = client.post(
        f"/api/users/{editor_user.id}/ra/login",
        json={"username": ["not", "a", "string"], "password": RA_PASSWORD},
        headers={"Authorization": f"Bearer {editor_access_token}"},
    )

    assert response.status_code >= 400
    assert RA_PASSWORD not in response.text


def test_linking_is_throttled_to_five_a_minute(
    client, editor_access_token: str, editor_user: User
):
    rejected = [json_reply(INVALID_CREDENTIALS, status=401) for _ in range(5)]
    with ra_connect(*rejected) as stub:
        codes = [
            _link(client, editor_access_token, editor_user.id).status_code
            for _ in range(6)
        ]

    assert codes == [HTTPStatus.BAD_REQUEST] * 5 + [HTTPStatus.TOO_MANY_REQUESTS]
    assert len(stub.requests) == 5


def test_nobody_links_or_unlinks_another_users_account(
    client, access_token: str, editor_user: User
):
    """Admins included: the login is the account holder's to give."""
    _seal_login_for(editor_user.id, "alice", "tok456secret")

    with ra_connect() as stub:
        linked = _link(client, access_token, editor_user.id)
    unlinked = _unlink(client, access_token, editor_user.id)

    assert linked.status_code == HTTPStatus.FORBIDDEN
    assert unlinked.status_code == HTTPStatus.FORBIDDEN
    assert stub.requests == []
    db_user = db_user_handler.get_user(editor_user.id)
    assert db_user is not None
    assert db_user.ra_login_sealed is not None


def test_linking_and_unlinking_need_a_signed_in_user(client, editor_user: User):
    linked = client.post(
        f"/api/users/{editor_user.id}/ra/login",
        json={"username": "alice", "password": RA_PASSWORD},
    )
    unlinked = client.delete(f"/api/users/{editor_user.id}/ra/login")

    assert linked.status_code == HTTPStatus.UNAUTHORIZED
    assert unlinked.status_code == HTTPStatus.UNAUTHORIZED


def test_unlinking_keeps_the_linked_account(
    client, editor_access_token: str, editor_user: User
):
    progression = {"count": 1, "results": []}
    db_user_handler.update_user(
        editor_user.id, {"ra_username": "alice", "ra_progression": progression}
    )
    _seal_login_for(editor_user.id, "alice", "tok456secret")

    response = _unlink(client, editor_access_token, editor_user.id)

    assert response.status_code == HTTPStatus.OK
    assert response.json()["ra_username"] == "alice"
    assert response.json()["ra_login_stored"] is False
    assert "tok456secret" not in response.text
    db_user = db_user_handler.get_user(editor_user.id)
    assert db_user is not None
    assert db_user.ra_login_sealed is None
    assert db_user.ra_username == "alice"
    assert db_user.ra_progression == progression
    [clear] = [e for e in recorded_events() if e.action == "user.ra_login_clear"]
    assert clear.actor_id == editor_user.id
    assert not clear.data


def test_unlinking_twice_succeeds_and_records_once(
    client, editor_access_token: str, editor_user: User
):
    _seal_login_for(editor_user.id, "alice", "tok456secret")

    first = _unlink(client, editor_access_token, editor_user.id)
    second = _unlink(client, editor_access_token, editor_user.id)

    assert first.status_code == second.status_code == HTTPStatus.OK
    assert second.json()["ra_login_stored"] is False
    assert len([e for e in recorded_events() if e.action == "user.ra_login_clear"]) == 1


def test_the_serialized_user_says_only_whether_a_login_is_linked(
    client, editor_access_token: str, editor_user: User
):
    _seal_login_for(editor_user.id, "alice", "tok456secret")
    db_user = db_user_handler.get_user(editor_user.id)
    assert db_user is not None
    sealed = db_user.ra_login_sealed
    assert sealed is not None

    me = client.get(
        "/api/users/me", headers={"Authorization": f"Bearer {editor_access_token}"}
    )
    schema = UserSchema.model_validate(db_user).model_dump_json()

    assert me.json()["ra_login_stored"] is True
    for text in (me.text, schema):
        assert sealed not in text
        assert "tok456secret" not in text
        assert "ra_login_sealed" not in text


def _register(client, token: str, username: str = "invitee"):
    return client.post(
        "/api/users/register",
        json={
            "username": username,
            "email": "",
            "password": "a-good-password",
            "token": token,
        },
    )


@pytest.mark.parametrize("change", ["demoted", "disabled", "deleted"])
def test_an_admin_invite_stops_working_when_its_inviter_is_no_admin(
    client, admin_user: User, change: str
):
    inviter = db_user_handler.add_user(
        User(username="other_admin", hashed_password="x", role=Role.ADMIN)
    )
    token = auth_handler.generate_invite_link_token(inviter, role="admin")

    if change == "deleted":
        db_user_handler.delete_user(inviter.id)
    else:
        db_user_handler.update_user(
            inviter.id,
            {"role": Role.USER} if change == "demoted" else {"enabled": False},
        )

    assert _register(client, token).status_code == HTTPStatus.BAD_REQUEST
    assert db_user_handler.get_user_by_username("invitee") is None


def test_an_admin_invite_stops_working_when_its_inviter_only_manages_users(
    client, admin_user: User
):
    inviter = db_user_handler.add_user(
        User(username="other_admin", hashed_password="x", role=Role.ADMIN)
    )
    admin_invite, user_invite = (
        auth_handler.generate_invite_link_token(inviter, role=role)
        for role in ("admin", "user")
    )

    db_user_handler.update_user(inviter.id, {"role": Role.USER})
    db_permission_handler.replace_user_overrides(
        inviter.id, [(PermEntity.USERS, PermAction.WRITE, True, False)]
    )

    refused = _register(client, admin_invite, "invitee_1")
    assert refused.status_code == HTTPStatus.BAD_REQUEST
    assert db_user_handler.get_user_by_username("invitee_1") is None
    assert _register(client, user_invite, "invitee_2").status_code == HTTPStatus.CREATED


def test_a_user_managers_invite_lasts_as_long_as_their_grant(
    client, admin_user: User, viewer_user: User
):
    write = (PermEntity.USERS, PermAction.WRITE)
    db_permission_handler.replace_user_overrides(
        viewer_user.id, [(*write, True, False)]
    )
    used, unused = (
        auth_handler.generate_invite_link_token(viewer_user, role="user")
        for _ in range(2)
    )
    assert _register(client, used, "invitee_1").status_code == HTTPStatus.CREATED

    db_permission_handler.replace_user_overrides(
        viewer_user.id, [(*write, False, False)]
    )

    assert _register(client, unused, "invitee_2").status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.parametrize("signed_in", [True, False])
def test_nobody_can_invite_before_there_is_an_admin(
    client, viewer_user: User, signed_in: bool
):
    response = client.post(
        "/api/users/invite-link",
        params={"role": "admin"},
        headers=user_headers(viewer_user) if signed_in else {},
    )

    assert response.status_code in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN)


@pytest.mark.parametrize("expiration", [MAX_INVITE_EXPIRY_SECONDS + 1, 10**18])
def test_an_invite_cannot_outlast_the_maximum(
    client, access_token: str, expiration: int
):
    def invite(seconds: int):
        return client.post(
            "/api/users/invite-link",
            params={"role": "user", "expiration": seconds},
            headers={"Authorization": f"Bearer {access_token}"},
        ).status_code

    assert invite(expiration) == HTTPStatus.BAD_REQUEST
    assert invite(MAX_INVITE_EXPIRY_SECONDS) == HTTPStatus.CREATED


async def test_disabling_a_user_ends_their_sessions(
    client, access_token: str, editor_user: User
):
    credentials = base64.b64encode(
        f"{editor_user.username}:test_editor_password".encode()
    ).decode()
    login = client.post("/api/login", headers={"Authorization": f"Basic {credentials}"})
    session_key = f"session:{login.cookies[SESSION_COOKIE_NAME]}"
    client.cookies.clear()
    assert await async_cache.exists(session_key)

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"enabled": "false"},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == HTTPStatus.OK
    assert not await async_cache.exists(session_key)


@pytest.mark.parametrize("role, joined", [(Role.ADMIN, True), (Role.USER, False)])
async def test_a_role_change_moves_open_sockets_in_or_out_of_the_admin_room(
    mocker, editor_user: User, role: Role, joined: bool
):
    move = mocker.patch.object(socket_handler, "set_user_room", mock.AsyncMock())
    user = db_user_handler.update_user(editor_user.id, {"role": role})

    await permission_events.apply_role_change(user)

    move.assert_awaited_once_with(user.username, ADMIN_ROOM, joined=joined)
