"""Admin CRUD for groups, memberships, overrides and hidden entities, and the
end-to-end effect on a member's /permissions/me."""

from unittest.mock import AsyncMock

from tests.auth_helpers import bearer, hide, user_headers
from tests.factories import make_device_token, make_platform, make_rom

from handler.auth import permission_events
from handler.database import db_permission_handler, db_user_handler
from handler.database.base_handler import sync_session
from handler.database.permissions_handler import DBPermissionsHandler
from models.permission import PermEntity, PermissionGroup


def _fresh_user_auth(user_id):
    # Reload the user so the token carries the post-change projected scopes.
    user = db_user_handler.get_user(user_id)
    assert user is not None
    return user_headers(user)


def _me_actions(client, user_id):
    body = client.get("/api/permissions/me", headers=_fresh_user_auth(user_id)).json()
    return {g["action"] for g in body["grants"]}, body


def _cleanup():
    with sync_session.begin() as s:
        s.query(PermissionGroup).filter(PermissionGroup.system_key.is_(None)).delete(
            synchronize_session="evaluate"
        )


def test_non_admin_forbidden(client, viewer_access_token):
    h = bearer(viewer_access_token)
    assert client.get("/api/permissions/groups", headers=h).status_code == 403
    assert client.get("/api/permissions/catalog", headers=h).status_code == 403
    assert (
        client.post(
            "/api/permissions/groups", headers=h, json={"name": "x"}
        ).status_code
        == 403
    )


def test_catalog_lists_vocabulary(client, access_token):
    body = client.get("/api/permissions/catalog", headers=bearer(access_token)).json()
    assert "roms" in body["entities"] and "platforms" in body["entities"]
    assert set(body["actions"]) == {"read", "write", "delete"}


def test_catalog_lists_the_ownable_entities(client, access_token):
    body = client.get("/api/permissions/catalog", headers=bearer(access_token)).json()
    assert "collections" in body["ownable_entities"]
    assert not {"users", "tasks", "logs", "roms"} & set(body["ownable_entities"])


def test_own_only_is_rejected_on_an_entity_without_owners(client, access_token):
    h = bearer(access_token)
    own_users = {"entity": "users", "action": "write", "own_only": True}
    try:
        created = client.post(
            "/api/permissions/groups",
            headers=h,
            json={"name": "x", "grants": [own_users]},
        )
        assert created.status_code == 422

        gid = client.post(
            "/api/permissions/groups",
            headers=h,
            json={
                "name": "Own collections",
                "grants": [
                    {"entity": "collections", "action": "write", "own_only": True}
                ],
            },
        ).json()["id"]
        updated = client.put(
            f"/api/permissions/groups/{gid}", headers=h, json={"grants": [own_users]}
        )
        assert updated.status_code == 422
    finally:
        _cleanup()


def test_own_only_override_is_rejected_on_an_entity_without_owners(
    client, access_token, viewer_user
):
    response = client.put(
        f"/api/permissions/users/{viewer_user.id}",
        headers=bearer(access_token),
        json={
            "overrides": [
                {
                    "entity": "tasks",
                    "action": "write",
                    "granted": True,
                    "own_only": True,
                }
            ]
        },
    )
    assert response.status_code == 422


def test_own_only_revoke_override_is_accepted_on_an_entity_without_owners(
    client, access_token, viewer_user
):
    response = client.put(
        f"/api/permissions/users/{viewer_user.id}",
        headers=bearer(access_token),
        json={
            "overrides": [
                {
                    "entity": "tasks",
                    "action": "write",
                    "granted": False,
                    "own_only": True,
                }
            ]
        },
    )
    assert response.status_code == 200


def test_groups_expose_the_system_key(client, access_token):
    groups = client.get("/api/permissions/groups", headers=bearer(access_token)).json()
    keys = {g["name"]: g["system_key"] for g in groups}
    assert keys["Viewer"] == "viewer"
    assert keys["Editor"] == "editor"
    assert "is_system" not in groups[0]


def test_group_create_assign_and_effective_permissions(
    client, access_token, viewer_user
):
    try:
        created = client.post(
            "/api/permissions/groups",
            headers=bearer(access_token),
            json={
                "name": "Curators",
                "description": "roms + platform read",
                "grants": [
                    {"entity": "roms", "action": "read"},
                    {"entity": "roms", "action": "write"},
                    {"entity": "platforms", "action": "read"},
                ],
            },
        )
        assert created.status_code == 201
        group = created.json()
        assert group["member_count"] == 0
        assert {(g["entity"], g["action"]) for g in group["grants"]} == {
            ("roms", "read"),
            ("roms", "write"),
            ("platforms", "read"),
        }
        gid = group["id"]

        assigned = client.put(
            f"/api/permissions/users/{viewer_user.id}",
            headers=bearer(access_token),
            json={"set_group": True, "permission_group_id": gid},
        )
        assert assigned.status_code == 200
        assert assigned.json()["permission_group_id"] == gid

        actions, _ = _me_actions(client, viewer_user.id)
        # Group grants -> these actions; nothing from the default viewer matrix.
        assert {"rom.view", "rom.upload", "platform.view"} <= actions
        assert "collection.create" not in actions  # group grants no collections
    finally:
        _cleanup()


def test_user_override_adds_capability(client, access_token, viewer_user):
    try:
        gid = client.post(
            "/api/permissions/groups",
            headers=bearer(access_token),
            json={"name": "RO", "grants": [{"entity": "roms", "action": "read"}]},
        ).json()["id"]
        client.put(
            f"/api/permissions/users/{viewer_user.id}",
            headers=bearer(access_token),
            json={
                "set_group": True,
                "permission_group_id": gid,
                "overrides": [{"entity": "roms", "action": "delete", "granted": True}],
            },
        )
        actions, _ = _me_actions(client, viewer_user.id)
        assert "rom.delete" in actions  # granted by override on top of read-only group
    finally:
        _cleanup()


def test_a_permission_change_closes_the_users_device_sockets(
    mocker, client, access_token, viewer_user
):
    token, _ = make_device_token(viewer_user, None, scopes="devices.read")
    close = mocker.patch.object(
        permission_events, "close_client_token_sockets", AsyncMock()
    )

    response = client.put(
        f"/api/permissions/users/{viewer_user.id}",
        headers=bearer(access_token),
        json={"overrides": [{"entity": "roms", "action": "delete", "granted": True}]},
    )

    assert response.status_code == 200
    close.assert_awaited_once_with([token.id], netplay=False)


def test_a_group_edit_closes_every_members_device_sockets_at_once(
    mocker, client, access_token, viewer_user, editor_user
):
    try:
        gid = client.post(
            "/api/permissions/groups",
            headers=bearer(access_token),
            json={"name": "Handhelds"},
        ).json()["id"]
        for user in (viewer_user, editor_user):
            client.put(
                f"/api/permissions/users/{user.id}",
                headers=bearer(access_token),
                json={"set_group": True, "permission_group_id": gid},
            )
        viewer_token, _ = make_device_token(viewer_user, None, scopes="devices.read")
        editor_token, _ = make_device_token(editor_user, None, scopes="devices.read")
        close = mocker.patch.object(
            permission_events, "close_client_token_sockets", AsyncMock()
        )

        response = client.put(
            f"/api/permissions/groups/{gid}",
            headers=bearer(access_token),
            json={"grants": [{"entity": "roms", "action": "read"}]},
        )

        assert response.status_code == 200
        close.assert_awaited_once()
        assert close.await_args is not None
        assert sorted(close.await_args.args[0]) == sorted(
            [viewer_token.id, editor_token.id]
        )
    finally:
        _cleanup()


def test_hiding_a_game_ends_the_users_play_of_it(
    mocker, client, access_token, viewer_user
):
    close_rooms = mocker.patch.object(
        permission_events, "close_unplayable_rooms", AsyncMock()
    )
    end_streams = mocker.patch.object(permission_events, "enforce_access", AsyncMock())
    try:
        client.post(
            "/api/permissions/hidden",
            headers=bearer(access_token),
            json={"entity": "roms", "entity_id": 11, "user_id": viewer_user.id},
        )
        close_rooms.assert_awaited_once_with((viewer_user.id,))
        end_streams.assert_called_once_with((viewer_user.id,))
    finally:
        _cleanup()


def test_hide_entity_for_user(client, access_token, viewer_user):
    resp = client.post(
        "/api/permissions/hidden",
        headers=bearer(access_token),
        json={"entity": "platforms", "entity_id": 11, "user_id": viewer_user.id},
    )
    assert resp.status_code == 200

    _, body = _me_actions(client, viewer_user.id)
    assert body["hidden"]["platforms"] == [11]

    # Idempotent + removable.
    client.post(
        "/api/permissions/hidden",
        headers=bearer(access_token),
        json={"entity": "platforms", "entity_id": 11, "user_id": viewer_user.id},
    )
    removed = client.request(
        "DELETE",
        "/api/permissions/hidden",
        headers=bearer(access_token),
        json={"entity": "platforms", "entity_id": 11, "user_id": viewer_user.id},
    )
    assert removed.status_code == 204
    _, body = _me_actions(client, viewer_user.id)
    assert body["hidden"]["platforms"] == []


def test_hidden_requires_exactly_one_principal(client, access_token):
    resp = client.post(
        "/api/permissions/hidden",
        headers=bearer(access_token),
        json={"entity": "roms", "entity_id": 1, "user_id": 1, "group_id": 1},
    )
    assert resp.status_code == 400


def test_cannot_delete_default_group(client, access_token):
    groups = client.get("/api/permissions/groups", headers=bearer(access_token)).json()
    default = next(g for g in groups if g["is_default"])
    resp = client.delete(
        f"/api/permissions/groups/{default['id']}", headers=bearer(access_token)
    )
    assert resp.status_code == 400


def test_update_group_deleted_mid_update_returns_404(client, access_token, mocker):
    try:
        gid = client.post(
            "/api/permissions/groups",
            headers=bearer(access_token),
            json={"name": "Vanishing"},
        ).json()["id"]
        mocker.patch.object(DBPermissionsHandler, "update_group", return_value=None)

        resp = client.put(
            f"/api/permissions/groups/{gid}",
            headers=bearer(access_token),
            json={"description": "renamed"},
        )
        assert resp.status_code == 404
    finally:
        _cleanup()


def test_delete_group_falls_members_back(client, access_token, viewer_user):
    gid = client.post(
        "/api/permissions/groups",
        headers=bearer(access_token),
        json={"name": "Temp", "grants": [{"entity": "roms", "action": "read"}]},
    ).json()["id"]
    client.put(
        f"/api/permissions/users/{viewer_user.id}",
        headers=bearer(access_token),
        json={"set_group": True, "permission_group_id": gid},
    )

    resp = client.delete(f"/api/permissions/groups/{gid}", headers=bearer(access_token))
    assert resp.status_code == 200

    # FK SET NULL -> user falls back to the default (viewer) matrix.
    user = db_user_handler.get_user(viewer_user.id)
    assert user is not None
    assert user.permission_group_id is None
    actions, _ = _me_actions(client, viewer_user.id)
    assert "collection.create" in actions  # default viewer behaviour restored


def test_hiding_a_platform_covers_every_row_on_its_folder(
    client, access_token, viewer_user
):
    hidden, respelled, spaced, other = (
        make_platform("gba", fs_slug=fs_slug)
        for fs_slug in ("gba", "./GBA", " gba", "snes")
    )

    def change(method: str, entity_id: int) -> list[int]:
        client.request(
            method,
            "/api/permissions/hidden",
            headers=bearer(access_token),
            json={
                "entity": "platforms",
                "entity_id": entity_id,
                "user_id": viewer_user.id,
            },
        ).raise_for_status()
        return sorted(_me_actions(client, viewer_user.id)[1]["hidden"]["platforms"])

    shared = sorted([hidden.id, respelled.id, spaced.id])
    assert change("POST", hidden.id) == shared
    # A hide on some of the rows is completed, not refused.
    assert change("POST", spaced.id) == shared
    assert change("POST", other.id) == sorted([*shared, other.id])
    assert change("DELETE", respelled.id) == [other.id]


def test_hiding_a_rom_covers_the_same_file_on_every_row(
    client, access_token, viewer_user
):
    platform, twin, other = (
        make_platform("gba", fs_slug=fs_slug) for fs_slug in ("gba", "./gba", "snes")
    )
    secret, secret_twin = make_rom(platform, "Secret"), make_rom(twin, "Secret")
    make_rom(twin, "secret")
    make_rom(twin, "Open")
    make_rom(other, "Secret")

    def change(method: str, entity_id: int) -> list[int]:
        client.request(
            method,
            "/api/permissions/hidden",
            headers=bearer(access_token),
            json={"entity": "roms", "entity_id": entity_id, "user_id": viewer_user.id},
        ).raise_for_status()
        return sorted(_me_actions(client, viewer_user.id)[1]["hidden"]["roms"])

    assert change("POST", secret.id) == sorted([secret.id, secret_twin.id])
    assert change("DELETE", secret_twin.id) == []


def test_a_new_row_for_a_hidden_file_is_hidden_too(viewer_user):
    platform, twin, other = (
        make_platform("gba", fs_slug=fs_slug) for fs_slug in ("gba", "./gba", "snes")
    )
    secret = make_rom(platform, "Secret")
    group_id = db_permission_handler.get_default_group_id()
    hide(PermEntity.ROMS, secret.id, user_id=viewer_user.id)
    hide(PermEntity.ROMS, secret.id, group_id=group_id)

    added = make_rom(twin, "Secret")
    make_rom(twin, "secret")
    make_rom(other, "Secret")
    # A rescan of a known ROM leaves its hides as they are.
    db_permission_handler.remove_hidden_entity(
        PermEntity.ROMS, added.id, group_id=group_id
    )
    make_rom(twin, "Secret", id=added.id)

    hidden = db_permission_handler.get_hidden_entities()
    assert {(h.entity_id, h.user_id, h.group_id) for h in hidden} == {
        (secret.id, viewer_user.id, None),
        (added.id, viewer_user.id, None),
    }
