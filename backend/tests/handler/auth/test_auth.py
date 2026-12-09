import threading
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import bcrypt
import pytest
from fastapi import status
from fastapi.exceptions import HTTPException
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from tests.factories import make_device_token

from config import OAUTH_REFRESH_TOKEN_EXPIRE_SECONDS
from handler.auth.base_handler import auth_handler, oauth_handler
from handler.auth.constants import EDIT_SCOPES
from handler.auth.hybrid_auth import HybridAuthBackend
from handler.database import (
    db_device_handler,
    db_user_handler,
)
from models.device import Device
from models.user import User


def test_verify_password() -> None:
    assert auth_handler.verify_password(
        "password", auth_handler.get_password_hash("password")
    )
    assert not auth_handler.verify_password(
        "password", auth_handler.get_password_hash("notpassword")
    )
    # OIDC-provisioned accounts hold a placeholder instead of a bcrypt hash;
    # it has to fail the check rather than raise.
    assert not auth_handler.verify_password(
        "password", "3f2b1c7e-0c1d-4f5a-9a2b-8e7d6c5b4a39"
    )
    assert not auth_handler.verify_password("password", None)


def test_verify_password_long_secret() -> None:
    long_password = "x" * 100
    assert auth_handler.verify_password(
        long_password, auth_handler.get_password_hash(long_password)
    )


@pytest.mark.parametrize(
    "password, legacy_hash",
    [
        (
            "password",
            "$2b$12$LMZZK1kiutIELMOo4/fpOeljO2j6NrutGrLk72/mJQfhueGMPCi/O",
        ),
        (
            "x" * 100,
            "$2b$12$6PshUF896mGxuAeJyKdlVewsFCgOlduOYYHWQo.VtTvXtuw.4tbou",
        ),
    ],
)
def test_verify_password_passlib_hash(password: str, legacy_hash: str) -> None:
    """Hashes stored by passlib 1.7 with bcrypt 4 keep verifying."""
    assert auth_handler.verify_password(password, legacy_hash)
    assert not auth_handler.verify_password("wrong", legacy_hash)


def test_authenticate_user(admin_user: User) -> None:
    current_user = auth_handler.authenticate_user("test_admin", "test_admin_password")

    assert current_user
    assert current_user.id == admin_user.id


def _assert_ran_real_bcrypt_check(checkpw: MagicMock) -> None:
    # A placeholder hash is rejected before bcrypt runs, so check the last call.
    hashed = checkpw.call_args.args[1]
    assert bcrypt.checkpw(b"probe", hashed) is False


def test_authenticate_user_unknown_username_runs_bcrypt() -> None:
    with patch.object(bcrypt, "checkpw", wraps=bcrypt.checkpw) as checkpw:
        assert auth_handler.authenticate_user("no_such_user", "password") is None

    _assert_ran_real_bcrypt_check(checkpw)


@pytest.mark.parametrize(
    "stored_hash", ["3f2b1c7e-0c1d-4f5a-9a2b-8e7d6c5b4a39", "", None]
)
def test_authenticate_user_unusable_hash_runs_bcrypt(
    admin_user: User, stored_hash: str | None
) -> None:
    db_user_handler.update_user(admin_user.id, {"hashed_password": stored_hash})

    with patch.object(bcrypt, "checkpw", wraps=bcrypt.checkpw) as checkpw:
        assert auth_handler.authenticate_user("test_admin", stored_hash or "") is None

    _assert_ran_real_bcrypt_check(checkpw)


def test_authenticate_user_wrong_password(admin_user: User) -> None:
    assert auth_handler.authenticate_user("test_admin", "wrong_password") is None


async def test_get_current_active_user_from_session(editor_user: User) -> None:
    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self.scope["session"] = {"iss": "romm:auth", "sub": editor_user.username}

    conn = MockConnection()
    current_user = await auth_handler.get_current_active_user_from_session(conn)

    assert current_user
    assert isinstance(current_user, User)
    assert current_user.id == editor_user.id


async def test_get_current_active_user_from_session_bad_username(
    editor_user: User,
) -> None:
    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self.scope["session"] = {"iss": "romm:auth", "sub": "not_real_username"}

    conn = MockConnection()

    try:
        await auth_handler.get_current_active_user_from_session(conn)
    except HTTPException as e:
        assert e.status_code == status.HTTP_403_FORBIDDEN
        assert e.detail == "User not found"


async def test_get_current_active_user_from_session_disabled_user(
    editor_user: User,
) -> None:
    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self.scope["session"] = {"iss": "romm:auth", "sub": editor_user.username}
            self._headers = Headers()

    conn = MockConnection()

    db_user_handler.update_user(editor_user.id, {"enabled": False})

    try:
        await auth_handler.get_current_active_user_from_session(conn)
    except HTTPException as e:
        assert e.status_code == status.HTTP_403_FORBIDDEN
        assert e.detail == "Inactive user test_editor"


async def test_hybrid_auth_backend_session(editor_user: User) -> None:
    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self.scope["session"] = {"iss": "romm:auth", "sub": editor_user.username}

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is not None

    creds, user = result
    assert user.id == editor_user.id
    assert creds.scopes == editor_user.oauth_scopes
    assert creds.scopes == EDIT_SCOPES


async def test_hybrid_auth_backend_empty_session_and_headers(editor_user: User) -> None:
    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers()

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is None


async def test_hybrid_auth_backend_bearer_auth_header(editor_user: User) -> None:
    access_token = oauth_handler.create_access_token(
        data={
            "sub": editor_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(editor_user.oauth_scopes),
        },
    )

    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers({"Authorization": f"Bearer {access_token}"})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is not None

    creds, user = result
    assert user.id == editor_user.id
    assert set(creds.scopes).issubset(editor_user.oauth_scopes)


async def test_hybrid_auth_backend_bearer_invalid_token(editor_user: User) -> None:
    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers({"Authorization": "Bearer invalid_token"})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is None


async def test_hybrid_auth_backend_bearer_expired_token(editor_user: User) -> None:
    expired_token = oauth_handler.create_access_token(
        data={
            "sub": editor_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(editor_user.oauth_scopes),
        },
        expires_delta=timedelta(seconds=-1),
    )

    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers({"Authorization": f"Bearer {expired_token}"})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is None


async def test_hybrid_auth_backend_basic_auth_header(editor_user: User) -> None:
    token = b64encode(b"test_editor:test_editor_password").decode()

    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers({"Authorization": f"Basic {token}"})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is not None

    creds, user = result
    assert user.id == editor_user.id
    assert creds.scopes == EDIT_SCOPES
    assert set(creds.scopes).issubset(editor_user.oauth_scopes)


async def test_hybrid_auth_backend_basic_auth_runs_db_and_bcrypt_off_event_loop(
    editor_user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = b64encode(b"test_editor:test_editor_password").decode()
    loop_thread = threading.get_ident()
    check_threads: list[int] = []
    active_threads: list[int] = []
    verify_password = auth_handler.verify_password
    set_last_active = User.set_last_active

    def recording_verify_password(*args: Any) -> bool:
        check_threads.append(threading.get_ident())
        return verify_password(*args)

    def recording_set_last_active(self: User) -> None:
        active_threads.append(threading.get_ident())
        set_last_active(self)

    monkeypatch.setattr(auth_handler, "verify_password", recording_verify_password)
    monkeypatch.setattr(User, "set_last_active", recording_set_last_active)

    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers({"Authorization": f"Basic {token}"})

    result = await HybridAuthBackend().authenticate(MockConnection())

    assert result is not None
    assert check_threads and loop_thread not in check_threads
    assert active_threads and loop_thread not in active_threads


async def test_hybrid_auth_backend_basic_auth_header_unencoded(
    editor_user: User,
) -> None:
    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers(
                {"Authorization": "Basic test_editor:test_editor_password"}
            )

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is None


async def test_hybrid_auth_backend_invalid_scheme() -> None:
    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers({"Authorization": "Some invalid_scheme"})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is None


@pytest.mark.parametrize("authorization_header", ["Bearer ", "Foo", "a b c"])
async def test_hybrid_auth_backend_malformed_authorization_header(
    authorization_header: str,
) -> None:
    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers({"Authorization": authorization_header})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is None


async def test_hybrid_auth_backend_with_refresh_token(editor_user: User) -> None:
    refresh_token = oauth_handler.create_refresh_token(
        data={
            "sub": editor_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(editor_user.oauth_scopes),
        },
        expires_delta=timedelta(seconds=OAUTH_REFRESH_TOKEN_EXPIRE_SECONDS),
    )

    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers({"Authorization": f"Bearer {refresh_token}"})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is None


async def test_hybrid_auth_backend_scope_subset(editor_user: User) -> None:
    scopes = editor_user.oauth_scopes[:3]
    access_token = oauth_handler.create_access_token(
        data={
            "sub": editor_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(scopes),
        },
    )

    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}}
            self._headers = Headers({"Authorization": f"Bearer {access_token}"})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is not None

    creds, user = result
    assert user.id == editor_user.id
    assert set(creds.scopes).issubset(editor_user.oauth_scopes)
    assert set(creds.scopes).issubset(scopes)


def _issue_client_token(user: User, device_id: str | None = None) -> str:
    _, raw_token = make_device_token(
        user, device_id, scopes=" ".join(user.oauth_scopes[:3])
    )
    return raw_token


async def test_hybrid_auth_client_token_unbound_sets_device_id_none(
    editor_user: User,
) -> None:
    raw_token = _issue_client_token(editor_user)

    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}, "state": {}}
            self._headers = Headers({"Authorization": f"Bearer {raw_token}"})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is not None
    _, user = result
    assert user.id == editor_user.id
    assert conn.scope["state"].get("device_id") is None


async def test_hybrid_auth_client_token_bound_sets_device_id_and_bumps_last_seen(
    editor_user: User,
) -> None:
    device = db_device_handler.add_device(
        Device(
            id="bound-device-1",
            user_id=editor_user.id,
            name="Bound Device",
            client_device_identifier="cid-bound-1",
        )
    )
    raw_token = _issue_client_token(editor_user, device_id=device.id)

    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}, "state": {}}
            self._headers = Headers({"Authorization": f"Bearer {raw_token}"})

    backend = HybridAuthBackend()
    conn = MockConnection()

    result = await backend.authenticate(conn)
    assert result is not None
    assert conn.scope["state"].get("device_id") == device.id

    refreshed = db_device_handler.get_device(
        device_id=device.id, user_id=editor_user.id
    )
    assert refreshed is not None
    assert refreshed.last_seen is not None


async def test_hybrid_auth_client_token_inside_the_debounce_window_writes_nothing(
    editor_user: User, executed_statements: list[str]
) -> None:
    device = db_device_handler.add_device(
        Device(id="debounced-device", user_id=editor_user.id)
    )
    now = datetime.now(timezone.utc)
    _, raw_token = make_device_token(
        editor_user,
        device.id,
        scopes=" ".join(editor_user.oauth_scopes[:3]),
        last_used_at=now,
    )
    db_user_handler.update_user(editor_user.id, {"last_active": now})
    executed_statements.clear()

    class MockConnection(HTTPConnection):
        def __init__(self) -> None:
            self.scope: dict[str, dict[str, Any]] = {"session": {}, "state": {}}
            self._headers = Headers({"Authorization": f"Bearer {raw_token}"})

    result = await HybridAuthBackend().authenticate(MockConnection())

    assert result is not None
    updates = [
        s for s in executed_statements if s.lstrip().upper().startswith("UPDATE")
    ]
    assert updates == []
