import asyncio
import json
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import status
from main import app
from tests.factories import make_device_token

from config import OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS
from endpoints import client_tokens as client_tokens_endpoints
from handler.auth.base_handler import auth_handler, oauth_handler
from handler.database import (
    db_client_token_handler,
    db_device_handler,
    db_permission_handler,
    db_user_handler,
)
from handler.redis_handler import sync_cache
from models.client_token import CLIENT_TOKEN_NAME_MAX_LENGTH, ClientToken
from models.device import Device
from models.permission import PermAction, PermEntity
from models.user import Role, User


@pytest.fixture
def viewer_access_token(viewer_user):
    return oauth_handler.create_access_token(
        data={
            "sub": viewer_user.username,
            "iss": "romm:oauth",
            "scopes": " ".join(viewer_user.oauth_scopes),
        },
        expires_delta=timedelta(seconds=OAUTH_ACCESS_TOKEN_EXPIRE_SECONDS),
    )


class TestClientTokenCRUD:
    def test_create_token(self, client, access_token, admin_user):
        response = client.post(
            "/api/client-tokens",
            json={
                "name": "My Device",
                "scopes": ["roms.read", "assets.read"],
                "expires_in": "90d",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_201_CREATED
        body = response.json()
        assert body["name"] == "My Device"
        assert body["raw_token"].startswith("rmm_")
        assert len(body["raw_token"]) == 68
        assert set(body["scopes"]) == {"roms.read", "assets.read"}
        assert body["expires_at"] is not None
        assert body["user_id"] == admin_user.id
        # Manually-created tokens are unbound until a device-flow binds them
        assert body["device_id"] is None

    def test_create_token_minimal(self, client, access_token, admin_user):
        response = client.post(
            "/api/client-tokens",
            json={
                "name": "Never Expires",
                "scopes": ["roms.read"],
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_201_CREATED
        body = response.json()
        assert body["expires_at"] is None
        assert body["raw_token"].startswith("rmm_")

    def test_list_tokens(self, client, access_token, admin_user):
        for name in ["Token A", "Token B"]:
            client.post(
                "/api/client-tokens",
                json={"name": name, "scopes": ["roms.read"]},
                headers={"Authorization": f"Bearer {access_token}"},
            )

        response = client.get(
            "/api/client-tokens",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        tokens = response.json()
        assert len(tokens) == 2
        names = {t["name"] for t in tokens}
        assert names == {"Token A", "Token B"}
        for t in tokens:
            assert "raw_token" not in t
            assert t["device_id"] is None

    def test_delete_token(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "To Delete", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        token_id = create_resp.json()["id"]

        response = client.delete(
            f"/api/client-tokens/{token_id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK

        list_resp = client.get(
            "/api/client-tokens",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert len(list_resp.json()) == 0

    def test_delete_token_not_found(self, client, access_token, admin_user):
        response = client.delete(
            "/api/client-tokens/99999",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_regenerate_token(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={
                "name": "Regenerable",
                "scopes": ["roms.read"],
                "expires_in": "30d",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        old_raw = create_resp.json()["raw_token"]
        token_id = create_resp.json()["id"]

        regen_resp = client.put(
            f"/api/client-tokens/{token_id}/regenerate",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert regen_resp.status_code == status.HTTP_200_OK
        body = regen_resp.json()
        new_raw = body["raw_token"]
        assert new_raw.startswith("rmm_")
        assert new_raw != old_raw
        assert body["name"] == "Regenerable"
        assert body["scopes"] == ["roms.read"]
        assert body["expires_at"] is not None

        # Old token should no longer work
        old_hash = auth_handler.hash_client_token(old_raw)
        assert db_client_token_handler.get_token_by_hash(old_hash) is None

        # New token should work
        new_hash = auth_handler.hash_client_token(new_raw)
        assert db_client_token_handler.get_token_by_hash(new_hash) is not None

    def test_create_token_limit(self, client, access_token, admin_user):
        for i in range(25):
            resp = client.post(
                "/api/client-tokens",
                json={"name": f"Token {i}", "scopes": ["roms.read"]},
                headers={"Authorization": f"Bearer {access_token}"},
            )
            assert resp.status_code == status.HTTP_201_CREATED

        resp = client.post(
            "/api/client-tokens",
            json={"name": "Token 26", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert resp.status_code == status.HTTP_400_BAD_REQUEST

    def test_create_token_name_too_long(self, client, access_token, admin_user):
        response = client.post(
            "/api/client-tokens",
            json={
                "name": "x" * (CLIENT_TOKEN_NAME_MAX_LENGTH + 1),
                "scopes": ["roms.read"],
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_create_token_invalid_expiry(self, client, access_token, admin_user):
        response = client.post(
            "/api/client-tokens",
            json={
                "name": "Bad Expiry",
                "scopes": ["roms.read"],
                "expires_in": "999x",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


class TestClientTokenAuth:
    def test_authenticate_with_client_token(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Auth Test", "scopes": ["roms.read", "platforms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        raw_token = create_resp.json()["raw_token"]

        # Use the client token to hit a protected endpoint
        response = client.get(
            "/api/platforms",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert response.status_code == status.HTTP_200_OK

    def test_expired_token_rejected(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={
                "name": "Expired",
                "scopes": ["roms.read", "platforms.read"],
                "expires_in": "30d",
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        raw_token = create_resp.json()["raw_token"]
        token_id = create_resp.json()["id"]

        # Manually set expires_at to the past
        from tests.conftest import session

        with session.begin() as s:
            from datetime import datetime, timezone

            s.query(ClientToken).filter_by(id=token_id).update(
                {"expires_at": datetime(2020, 1, 1, tzinfo=timezone.utc)}
            )

        response = client.get(
            "/api/platforms",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_revoked_token_rejected(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Revoked", "scopes": ["roms.read", "platforms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        raw_token = create_resp.json()["raw_token"]
        token_id = create_resp.json()["id"]

        client.delete(
            f"/api/client-tokens/{token_id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        response = client.get(
            "/api/platforms",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_scope_enforcement(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Read Only", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        raw_token = create_resp.json()["raw_token"]

        # roms.read should allow listing platforms? No -- need platforms.read
        response = client.get(
            "/api/platforms",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_scope_intersection_on_demotion(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={
                "name": "Admin Token",
                "scopes": ["users.write", "roms.read", "platforms.read"],
            },
            headers={"Authorization": f"Bearer {access_token}"},
        )
        raw_token = create_resp.json()["raw_token"]

        # Demote admin to a regular user
        db_user_handler.update_user(admin_user.id, {"role": Role.USER})

        # users.write should no longer be effective
        response = client.get(
            "/api/users",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

        # Restore admin role for other tests
        db_user_handler.update_user(admin_user.id, {"role": Role.ADMIN})

    def test_disabled_user_rejected(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Disabled", "scopes": ["roms.read", "platforms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        raw_token = create_resp.json()["raw_token"]

        db_user_handler.update_user(admin_user.id, {"enabled": False})

        response = client.get(
            "/api/platforms",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

        # Re-enable for other tests
        db_user_handler.update_user(admin_user.id, {"enabled": True})

    def test_invalid_token_format(self, client, admin_user):
        response = client.get(
            "/api/platforms",
            headers={"Authorization": "Bearer rmm_invalidgarbage"},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_scopes_subset_validation(self, client, viewer_access_token, viewer_user):
        response = client.post(
            "/api/client-tokens",
            json={
                "name": "Overreach",
                "scopes": ["users.write"],
            },
            headers={"Authorization": f"Bearer {viewer_access_token}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN


class TestClientTokenScopeCeiling:
    @pytest.fixture
    def narrow_headers(self, admin_user) -> dict[str, str]:
        _, raw = make_device_token(admin_user, None, scopes="me.read me.write")
        return {"Authorization": f"Bearer {raw}"}

    @pytest.fixture
    def broad_token_id(self, admin_user) -> int:
        token, _ = make_device_token(
            admin_user, None, scopes="me.read me.write users.write roms.read"
        )
        return token.id

    def test_cannot_create_a_broader_token(self, client, narrow_headers):
        response = client.post(
            "/api/client-tokens",
            json={"name": "Escalated", "scopes": ["users.write", "me.write"]},
            headers=narrow_headers,
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert "users.write" in response.json()["detail"]

    def test_can_create_a_token_within_its_scopes(self, client, narrow_headers):
        response = client.post(
            "/api/client-tokens",
            json={"name": "Narrower", "scopes": ["me.read"]},
            headers=narrow_headers,
        )
        assert response.status_code == status.HTTP_201_CREATED

    def test_cannot_regenerate_a_broader_token(
        self, client, narrow_headers, broad_token_id
    ):
        response = client.put(
            f"/api/client-tokens/{broad_token_id}/regenerate",
            headers=narrow_headers,
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_cannot_pair_a_broader_token(self, client, narrow_headers, broad_token_id):
        response = client.post(
            f"/api/client-tokens/{broad_token_id}/pair",
            headers=narrow_headers,
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_full_scope_caller_can_regenerate_a_broad_token(
        self, client, access_token, broad_token_id
    ):
        response = client.put(
            f"/api/client-tokens/{broad_token_id}/regenerate",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK

    def test_cannot_delete_a_broader_token(
        self, client, narrow_headers, broad_token_id
    ):
        response = client.delete(
            f"/api/client-tokens/{broad_token_id}", headers=narrow_headers
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert db_client_token_handler.get_token(token_id=broad_token_id)

    def test_cannot_reissue_a_token_storing_a_lapsed_scope(
        self, client, viewer_access_token, viewer_user
    ):
        token, _ = make_device_token(viewer_user, None, scopes="me.read users.write")
        headers = {"Authorization": f"Bearer {viewer_access_token}"}

        regenerate = client.put(
            f"/api/client-tokens/{token.id}/regenerate", headers=headers
        )
        pair = client.post(f"/api/client-tokens/{token.id}/pair", headers=headers)

        assert regenerate.status_code == status.HTTP_403_FORBIDDEN
        assert pair.status_code == status.HTTP_403_FORBIDDEN

    def test_owner_can_delete_a_token_storing_a_lapsed_scope(
        self, client, viewer_access_token, viewer_user
    ):
        token, _ = make_device_token(viewer_user, None, scopes="me.read users.write")

        response = client.delete(
            f"/api/client-tokens/{token.id}",
            headers={"Authorization": f"Bearer {viewer_access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK


class TestClientTokenUpdate:
    @pytest.fixture
    def headers(self, access_token) -> dict[str, str]:
        return {"Authorization": f"Bearer {access_token}"}

    def test_renames_and_changes_scopes_but_keeps_the_secret(
        self, client, headers, admin_user
    ):
        token, raw = make_device_token(admin_user, None, scopes="me.read")

        response = client.patch(
            f"/api/client-tokens/{token.id}",
            json={"name": "  Deck  ", "scopes": ["roms.read", "roms.read"]},
            headers=headers,
        )

        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert (body["name"], body["scopes"]) == ("Deck", ["roms.read"])
        assert "raw_token" not in body
        bearer = {"Authorization": f"Bearer {raw}"}
        assert client.get("/api/roms", headers=bearer).status_code == 200
        assert client.get("/api/users/me", headers=bearer).status_code == 403

    def test_fields_left_out_keep_their_values(self, client, headers, admin_user):
        token, _ = make_device_token(admin_user, None, scopes="me.read")

        body = client.patch(
            f"/api/client-tokens/{token.id}", json={"name": "Deck"}, headers=headers
        ).json()

        assert body["scopes"] == ["me.read"]
        assert body["enabled"] is True

    def test_a_disabled_token_is_refused_until_enabled(
        self, client, headers, admin_user
    ):
        token, raw = make_device_token(admin_user, None, scopes="me.read")
        bearer = {"Authorization": f"Bearer {raw}"}
        url = f"/api/client-tokens/{token.id}"

        client.patch(url, json={"enabled": False}, headers=headers)
        assert client.get("/api/users/me", headers=bearer).status_code == 401

        client.patch(url, json={"enabled": True}, headers=headers)
        assert client.get("/api/users/me", headers=bearer).status_code == 200

    def test_regenerating_keeps_a_token_disabled(self, client, headers, admin_user):
        token, _ = make_device_token(admin_user, None, scopes="me.read", enabled=False)

        response = client.put(
            f"/api/client-tokens/{token.id}/regenerate", headers=headers
        )

        assert response.json()["enabled"] is False

    @pytest.mark.parametrize(
        "payload",
        [
            {"name": "   "},
            {"name": "x" * (CLIENT_TOKEN_NAME_MAX_LENGTH + 1)},
            {"scopes": []},
        ],
    )
    def test_rejects_invalid_values(self, client, headers, admin_user, payload):
        token, _ = make_device_token(admin_user, None)

        response = client.patch(
            f"/api/client-tokens/{token.id}", json=payload, headers=headers
        )

        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_a_token_cannot_widen_its_own_scopes(self, client, admin_user):
        token, raw = make_device_token(admin_user, None, scopes="me.read me.write")

        response = client.patch(
            f"/api/client-tokens/{token.id}",
            json={"scopes": ["me.read", "me.write", "users.write"]},
            headers={"Authorization": f"Bearer {raw}"},
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        stored = db_client_token_handler.get_token(token.id)
        assert stored is not None
        assert stored.scopes == "me.read me.write"

    def test_a_token_cannot_edit_a_broader_one(self, client, admin_user):
        _, raw = make_device_token(admin_user, None, scopes="me.read me.write")
        broad, _ = make_device_token(admin_user, None, scopes="me.read users.write")

        response = client.patch(
            f"/api/client-tokens/{broad.id}",
            json={"enabled": False},
            headers={"Authorization": f"Bearer {raw}"},
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_a_lapsed_scope_can_stay_but_not_be_added(
        self, client, viewer_access_token, viewer_user
    ):
        headers = {"Authorization": f"Bearer {viewer_access_token}"}
        lapsed, _ = make_device_token(viewer_user, None, scopes="me.read users.write")
        plain, _ = make_device_token(viewer_user, None, scopes="me.read")
        payload = {"scopes": ["me.read", "users.write", "roms.read"]}

        kept = client.patch(
            f"/api/client-tokens/{lapsed.id}", json=payload, headers=headers
        )
        added = client.patch(
            f"/api/client-tokens/{plain.id}", json=payload, headers=headers
        )

        assert kept.status_code == status.HTTP_200_OK
        assert added.status_code == status.HTTP_403_FORBIDDEN

    def test_a_device_bound_token_cannot_gain_user_management(
        self, client, headers, admin_user
    ):
        db_device_handler.add_device(Device(id="deck", user_id=admin_user.id))
        token, _ = make_device_token(admin_user, "deck", scopes="me.read")

        response = client.patch(
            f"/api/client-tokens/{token.id}",
            json={"scopes": ["me.read", "users.write"]},
            headers=headers,
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        stored = db_client_token_handler.get_token(token.id)
        assert stored is not None
        assert stored.scopes == "me.read"

    def test_another_users_token_is_not_found(self, client, headers, viewer_user):
        token, _ = make_device_token(viewer_user, None)

        response = client.patch(
            f"/api/client-tokens/{token.id}", json={"name": "Mine"}, headers=headers
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND


def _held_request(
    method: str, path: str, raw: str, body: dict[str, Any], change: dict[str, Any]
) -> int:
    """Send a request whose token changes after its headers and before its body.

    Returns:
        The response status.
    """
    token = db_client_token_handler.get_token_by_hash(
        auth_handler.hash_client_token(raw)
    )
    assert token is not None
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        assert db_client_token_handler.update_token(token, change) is not None
        return {"type": "http.request", "body": json.dumps(body).encode()}

    async def send(message: Any) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"authorization", f"Bearer {raw}".encode()),
            (b"content-type", b"application/json"),
        ],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
        "state": {},
    }
    asyncio.run(app(scope, receive, send))
    return int(sent[0]["status"])


class TestHeldRequests:
    SCOPES = "me.read me.write users.write"

    @pytest.mark.parametrize(
        "change, body, expected",
        [
            ({"enabled": False}, {"enabled": True}, 401),
            ({"hashed_token": "0" * 64}, {"name": "Mine"}, 401),
            ({"scopes": "me.read me.write"}, {"scopes": SCOPES.split()}, 403),
            ({"scopes": "me.read"}, {"name": "Mine"}, 403),
        ],
    )
    def test_a_token_cannot_undo_a_change_to_itself(
        self, client, admin_user, change, body, expected
    ):
        token, raw = make_device_token(admin_user, None, scopes=self.SCOPES)

        code = _held_request(
            "PATCH", f"/api/client-tokens/{token.id}", raw, body, change
        )

        assert code == expected
        stored = db_client_token_handler.get_token(token.id)
        assert stored is not None
        assert stored.name == token.name
        for field, value in change.items():
            assert getattr(stored, field) == value

    @pytest.mark.parametrize(
        "change, expected",
        [({"enabled": False}, 401), ({"scopes": "me.read me.write"}, 403)],
    )
    def test_a_changed_token_cannot_create_another(
        self, client, admin_user, change, expected
    ):
        _, raw = make_device_token(admin_user, None, scopes=self.SCOPES)
        body = {"name": "Spare", "scopes": ["users.write"]}

        assert (
            _held_request("POST", "/api/client-tokens", raw, body, change) == expected
        )
        assert db_client_token_handler.count_tokens_by_user(admin_user.id) == 1

    def test_an_edit_based_on_a_stale_read_is_refused(
        self, client, access_token, admin_user, mocker
    ):
        token, _ = make_device_token(admin_user, None, scopes=self.SCOPES)
        stale = db_client_token_handler.get_token(token.id)
        db_client_token_handler.update_token(token, {"enabled": False})
        mocker.patch.object(
            client_tokens_endpoints.db_client_token_handler,
            "get_token",
            return_value=stale,
        )

        response = client.patch(
            f"/api/client-tokens/{token.id}",
            json={"scopes": ["me.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_409_CONFLICT


class TestClientTokenSelfRevoke:
    def test_a_token_revokes_itself_without_me_write(self, client, admin_user):
        token, raw = make_device_token(admin_user, None, scopes="roms.read")

        response = client.delete(
            f"/api/client-tokens/{token.id}",
            headers={"Authorization": f"Bearer {raw}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert db_client_token_handler.get_token(token_id=token.id) is None
        after = client.get("/api/platforms", headers={"Authorization": f"Bearer {raw}"})
        assert after.status_code == status.HTTP_401_UNAUTHORIZED

    def test_a_token_with_me_write_revokes_a_sibling(self, client, admin_user):
        _, raw = make_device_token(admin_user, None, scopes="me.write roms.read")
        sibling, _ = make_device_token(admin_user, None, scopes="roms.read")

        response = client.delete(
            f"/api/client-tokens/{sibling.id}",
            headers={"Authorization": f"Bearer {raw}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert db_client_token_handler.get_token(token_id=sibling.id) is None

    def test_a_token_cannot_revoke_a_sibling_without_me_write(self, client, admin_user):
        _, raw = make_device_token(admin_user, None, scopes="roms.read")
        sibling, _ = make_device_token(admin_user, None, scopes="roms.read")

        response = client.delete(
            f"/api/client-tokens/{sibling.id}",
            headers={"Authorization": f"Bearer {raw}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert db_client_token_handler.get_token(token_id=sibling.id)

    def test_an_anonymous_caller_is_unauthorized(self, client, admin_user):
        token, _ = make_device_token(admin_user, None, scopes="roms.read")

        response = client.delete(f"/api/client-tokens/{token.id}")
        assert response.status_code == status.HTTP_401_UNAUTHORIZED
        assert db_client_token_handler.get_token(token_id=token.id)


class TestClientTokenUserIsolation:
    def test_list_only_own_tokens(
        self,
        client,
        access_token,
        editor_access_token,
        admin_user,
        editor_user,
    ):
        client.post(
            "/api/client-tokens",
            json={"name": "Admin Token", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        client.post(
            "/api/client-tokens",
            json={"name": "Editor Token", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )

        admin_list = client.get(
            "/api/client-tokens",
            headers={"Authorization": f"Bearer {access_token}"},
        ).json()
        editor_list = client.get(
            "/api/client-tokens",
            headers={"Authorization": f"Bearer {editor_access_token}"},
        ).json()

        assert len(admin_list) == 1
        assert admin_list[0]["name"] == "Admin Token"
        assert len(editor_list) == 1
        assert editor_list[0]["name"] == "Editor Token"

    def test_cannot_delete_other_users_token(
        self,
        client,
        access_token,
        editor_access_token,
        admin_user,
        editor_user,
    ):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Editor's Token", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        token_id = create_resp.json()["id"]

        # Admin tries to delete via user endpoint (not admin endpoint)
        response = client.delete(
            f"/api/client-tokens/{token_id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

        # Verify token still exists
        editor_tokens = client.get(
            "/api/client-tokens",
            headers={"Authorization": f"Bearer {editor_access_token}"},
        ).json()
        assert len(editor_tokens) == 1

    def test_cannot_regenerate_other_users_token(
        self,
        client,
        access_token,
        editor_access_token,
        admin_user,
        editor_user,
    ):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Editor's Token", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        token_id = create_resp.json()["id"]

        response = client.put(
            f"/api/client-tokens/{token_id}/regenerate",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_admin_can_list_all_tokens(
        self,
        client,
        access_token,
        editor_access_token,
        admin_user,
        editor_user,
    ):
        client.post(
            "/api/client-tokens",
            json={"name": "Admin Token", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        client.post(
            "/api/client-tokens",
            json={"name": "Editor Token", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )

        response = client.get(
            "/api/client-tokens/all",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        tokens = response.json()
        assert len(tokens) == 2
        usernames = {t["username"] for t in tokens}
        assert usernames == {"test_admin", "test_editor"}


class TestClientTokenPairing:
    def test_pair_creates_code(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Pair Test", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        token_id = create_resp.json()["id"]

        response = client.post(
            f"/api/client-tokens/{token_id}/pair",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert len(body["code"]) == 8
        assert body["expires_in"] == 60

    def test_exchange_returns_token(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Exchange Test", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        token_id = create_resp.json()["id"]
        old_raw = create_resp.json()["raw_token"]

        pair_resp = client.post(
            f"/api/client-tokens/{token_id}/pair",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        code = pair_resp.json()["code"]

        exchange_resp = client.post(
            "/api/client-tokens/exchange",
            json={"code": code},
        )
        assert exchange_resp.status_code == status.HTTP_200_OK
        new_raw = exchange_resp.json()["raw_token"]
        assert new_raw.startswith("rmm_")
        assert new_raw != old_raw

        # Old credential should be dead
        old_hash = auth_handler.hash_client_token(old_raw)
        assert db_client_token_handler.get_token_by_hash(old_hash) is None

        # New credential should work
        new_hash = auth_handler.hash_client_token(new_raw)
        assert db_client_token_handler.get_token_by_hash(new_hash) is not None

    def test_exchange_expired_code(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Expired Code", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        token_id = create_resp.json()["id"]

        pair_resp = client.post(
            f"/api/client-tokens/{token_id}/pair",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        code = pair_resp.json()["code"]

        # Delete the Redis key to simulate expiry
        sync_cache.delete(f"pair:{code}")

        exchange_resp = client.post(
            "/api/client-tokens/exchange",
            json={"code": code},
        )
        assert exchange_resp.status_code == status.HTTP_404_NOT_FOUND

    def test_exchange_replay_rejected(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Replay Test", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        token_id = create_resp.json()["id"]

        pair_resp = client.post(
            f"/api/client-tokens/{token_id}/pair",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        code = pair_resp.json()["code"]

        # First exchange succeeds
        resp1 = client.post(
            "/api/client-tokens/exchange",
            json={"code": code},
        )
        assert resp1.status_code == status.HTTP_200_OK

        # Second exchange with same code fails
        resp2 = client.post(
            "/api/client-tokens/exchange",
            json={"code": code},
        )
        assert resp2.status_code == status.HTTP_404_NOT_FOUND

    def test_exchange_invalid_code(self, client):
        response = client.post(
            "/api/client-tokens/exchange",
            json={"code": "ZZZZZZZZ"},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND

    def test_exchange_case_insensitive(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Case Test", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        token_id = create_resp.json()["id"]

        pair_resp = client.post(
            f"/api/client-tokens/{token_id}/pair",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        code = pair_resp.json()["code"]

        exchange_resp = client.post(
            "/api/client-tokens/exchange",
            json={"code": code.lower()},
        )
        assert exchange_resp.status_code == status.HTTP_200_OK

    def test_a_disabled_token_cannot_be_paired(self, client, access_token, admin_user):
        token, _ = make_device_token(admin_user, None, enabled=False)

        response = client.post(
            f"/api/client-tokens/{token.id}/pair",
            headers={"Authorization": f"Bearer {access_token}"},
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_disabling_a_token_stops_its_pending_code(
        self, client, access_token, admin_user
    ):
        headers = {"Authorization": f"Bearer {access_token}"}
        token, _ = make_device_token(admin_user, None)
        code = client.post(
            f"/api/client-tokens/{token.id}/pair", headers=headers
        ).json()["code"]
        client.patch(
            f"/api/client-tokens/{token.id}", json={"enabled": False}, headers=headers
        )

        response = client.post("/api/client-tokens/exchange", json={"code": code})

        assert response.status_code == status.HTTP_403_FORBIDDEN
        stored = db_client_token_handler.get_token(token.id)
        assert stored is not None
        assert stored.hashed_token == token.hashed_token

    def test_pair_status_pending(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Status Test", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        token_id = create_resp.json()["id"]

        pair_resp = client.post(
            f"/api/client-tokens/{token_id}/pair",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        code = pair_resp.json()["code"]

        status_resp = client.get(f"/api/client-tokens/pair/{code}/status")
        assert status_resp.status_code == status.HTTP_200_OK

    def test_pair_status_after_exchange(self, client, access_token, admin_user):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Status After", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        token_id = create_resp.json()["id"]

        pair_resp = client.post(
            f"/api/client-tokens/{token_id}/pair",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        code = pair_resp.json()["code"]

        client.post(
            "/api/client-tokens/exchange",
            json={"code": code},
        )

        status_resp = client.get(f"/api/client-tokens/pair/{code}/status")
        assert status_resp.status_code == status.HTTP_404_NOT_FOUND

    def test_exchange_rate_limit(self, client):
        for _ in range(5):
            client.post(
                "/api/client-tokens/exchange",
                json={"code": "BADCODE1"},
            )

        response = client.post(
            "/api/client-tokens/exchange",
            json={"code": "BADCODE2"},
        )
        assert response.status_code == status.HTTP_429_TOO_MANY_REQUESTS


class TestClientTokenAdmin:
    def test_admin_list_all(
        self,
        client,
        access_token,
        editor_access_token,
        admin_user,
        editor_user,
    ):
        client.post(
            "/api/client-tokens",
            json={"name": "Admin's", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        client.post(
            "/api/client-tokens",
            json={"name": "Editor's", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )

        response = client.get(
            "/api/client-tokens/all",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        tokens = response.json()
        assert len(tokens) == 2
        for t in tokens:
            assert "username" in t

    def test_admin_revoke_other_user_token(
        self,
        client,
        access_token,
        editor_access_token,
        admin_user,
        editor_user,
    ):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Editor Token", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        token_id = create_resp.json()["id"]
        raw_token = create_resp.json()["raw_token"]

        response = client.delete(
            f"/api/client-tokens/{token_id}/admin",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK

        # Verify token no longer authenticates
        hashed = auth_handler.hash_client_token(raw_token)
        assert db_client_token_handler.get_token_by_hash(hashed) is None

    def test_non_admin_cannot_list_all(self, client, editor_access_token, editor_user):
        response = client.get(
            "/api/client-tokens/all",
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_non_admin_cannot_admin_revoke(
        self,
        client,
        access_token,
        editor_access_token,
        admin_user,
        editor_user,
    ):
        create_resp = client.post(
            "/api/client-tokens",
            json={"name": "Admin's Token", "scopes": ["roms.read"]},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        token_id = create_resp.json()["id"]

        response = client.delete(
            f"/api/client-tokens/{token_id}/admin",
            headers={"Authorization": f"Bearer {editor_access_token}"},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_a_delegated_user_manager_revokes_only_non_admin_tokens(
        self, client, admin_user, editor_user, viewer_user
    ):
        db_permission_handler.replace_user_overrides(
            viewer_user.id, [(PermEntity.USERS, PermAction.WRITE, True, False)]
        )
        _, raw = make_device_token(viewer_user, None, scopes="users.write")
        headers = {"Authorization": f"Bearer {raw}"}
        admin_token, _ = make_device_token(admin_user, None)
        editor_token, _ = make_device_token(editor_user, None)

        admin_resp = client.delete(
            f"/api/client-tokens/{admin_token.id}/admin", headers=headers
        )
        editor_resp = client.delete(
            f"/api/client-tokens/{editor_token.id}/admin", headers=headers
        )

        assert admin_resp.status_code == status.HTTP_403_FORBIDDEN
        assert db_client_token_handler.get_token(token_id=admin_token.id)
        assert editor_resp.status_code == status.HTTP_200_OK


class TestRevocationClosesDeviceSockets:
    @pytest.fixture
    def close(self, mocker) -> AsyncMock:
        close = AsyncMock()
        mocker.patch.object(
            client_tokens_endpoints, "close_client_token_sockets", close
        )
        return close

    @pytest.fixture
    def headers(self, access_token) -> dict[str, str]:
        return {"Authorization": f"Bearer {access_token}"}

    @pytest.fixture
    def token_id(self, client, headers) -> int:
        response = client.post(
            "/api/client-tokens",
            json={"name": "Handheld", "scopes": ["devices.read"]},
            headers=headers,
        )
        assert response.status_code == status.HTTP_201_CREATED
        return int(response.json()["id"])

    def test_deleting_a_token(self, client, headers, token_id, close):
        response = client.delete(f"/api/client-tokens/{token_id}", headers=headers)

        assert response.status_code == status.HTTP_200_OK
        close.assert_awaited_once_with([token_id])

    def test_a_token_revoking_itself(self, client, admin_user, close):
        token, raw = make_device_token(admin_user, None, scopes="devices.read")

        response = client.delete(
            f"/api/client-tokens/{token.id}",
            headers={"Authorization": f"Bearer {raw}"},
        )

        assert response.status_code == status.HTTP_200_OK
        close.assert_awaited_once_with([token.id])

    def test_regenerating_a_token(self, client, headers, token_id, close):
        response = client.put(
            f"/api/client-tokens/{token_id}/regenerate", headers=headers
        )

        assert response.status_code == status.HTTP_200_OK
        close.assert_awaited_once_with([token_id])

    @pytest.mark.parametrize("payload", [{"enabled": False}, {"scopes": ["me.read"]}])
    def test_disabling_or_rescoping_a_token(
        self, client, headers, token_id, close, payload
    ):
        response = client.patch(
            f"/api/client-tokens/{token_id}", json=payload, headers=headers
        )

        assert response.status_code == status.HTTP_200_OK
        close.assert_awaited_once_with([token_id])

    def test_renaming_a_token_closes_nothing(self, client, headers, token_id, close):
        response = client.patch(
            f"/api/client-tokens/{token_id}", json={"name": "Deck"}, headers=headers
        )

        assert response.status_code == status.HTTP_200_OK
        close.assert_not_awaited()

    def test_exchanging_a_pair_code(self, client, headers, token_id, close):
        code = client.post(
            f"/api/client-tokens/{token_id}/pair", headers=headers
        ).json()["code"]

        response = client.post("/api/client-tokens/exchange", json={"code": code})

        assert response.status_code == status.HTTP_200_OK
        close.assert_awaited_once_with([token_id])

    def test_an_admin_revoking_a_token(
        self, client, headers, editor_access_token, editor_user, close
    ):
        token_id = client.post(
            "/api/client-tokens",
            json={"name": "Editor handheld", "scopes": ["devices.read"]},
            headers={"Authorization": f"Bearer {editor_access_token}"},
        ).json()["id"]

        response = client.delete(
            f"/api/client-tokens/{token_id}/admin", headers=headers
        )

        assert response.status_code == status.HTTP_200_OK
        close.assert_awaited_once_with([token_id])

    def test_a_missing_token_closes_nothing(self, client, headers, close):
        response = client.delete("/api/client-tokens/99999", headers=headers)

        assert response.status_code == status.HTTP_404_NOT_FOUND
        close.assert_not_awaited()


class TestDeviceBoundTokenManagement:
    @pytest.fixture
    def bound_headers(self, admin_user: User) -> dict[str, str]:
        for device_id in ("deck", "tv-box"):
            db_device_handler.add_device(Device(id=device_id, user_id=admin_user.id))
        _, raw = make_device_token(admin_user, "deck", scopes="me.read me.write")
        return {"Authorization": f"Bearer {raw}"}

    def test_cannot_create_a_token(self, client, bound_headers):
        response = client.post(
            "/api/client-tokens",
            json={"name": "Unbound", "scopes": ["me.read"]},
            headers=bound_headers,
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN

    def test_lists_only_tokens_of_its_own_device(
        self, client, admin_user: User, bound_headers: dict[str, str]
    ):
        sibling, _ = make_device_token(admin_user, "deck", scopes="me.read")
        make_device_token(admin_user, "tv-box", scopes="me.read")
        make_device_token(admin_user, None, scopes="me.read")

        response = client.get("/api/client-tokens", headers=bound_headers)

        assert response.status_code == status.HTTP_200_OK
        listed = response.json()
        assert sibling.id in {t["id"] for t in listed}
        assert {t["device_id"] for t in listed} == {"deck"}

    @pytest.mark.parametrize("device_id", ["tv-box", None])
    @pytest.mark.parametrize(
        "method, path",
        [
            ("patch", "/api/client-tokens/{id}"),
            ("put", "/api/client-tokens/{id}/regenerate"),
            ("post", "/api/client-tokens/{id}/pair"),
            ("delete", "/api/client-tokens/{id}"),
        ],
    )
    def test_another_devices_or_an_unbound_token_is_not_found(
        self,
        client,
        admin_user: User,
        bound_headers,
        device_id: str | None,
        method: str,
        path: str,
    ):
        target, _ = make_device_token(admin_user, device_id, scopes="me.read")

        response = client.request(
            method,
            path.format(id=target.id),
            json={"name": "Taken"} if method == "patch" else None,
            headers=bound_headers,
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        stored = db_client_token_handler.get_token(token_id=target.id)
        assert stored is not None
        assert stored.hashed_token == target.hashed_token

    @pytest.mark.parametrize(
        "method, path",
        [
            ("get", "/api/client-tokens/all"),
            ("delete", "/api/client-tokens/{id}/admin"),
        ],
    )
    def test_user_management_scopes_do_not_reach_admin_routes(
        self, client, admin_user: User, method: str, path: str
    ):
        db_device_handler.add_device(Device(id="deck", user_id=admin_user.id))
        _, raw = make_device_token(admin_user, "deck", scopes="users.read users.write")
        target, _ = make_device_token(admin_user, None, scopes="me.read")

        response = client.request(
            method,
            path.format(id=target.id),
            headers={"Authorization": f"Bearer {raw}"},
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert db_client_token_handler.get_token(token_id=target.id) is not None

    def test_regenerates_a_token_of_its_own_device(
        self, client, admin_user: User, bound_headers
    ):
        sibling, _ = make_device_token(admin_user, "deck", scopes="me.read")

        response = client.put(
            f"/api/client-tokens/{sibling.id}/regenerate", headers=bound_headers
        )

        assert response.status_code == status.HTTP_200_OK
