"""Age limits end to end: the admin API that sets them and the routes they hide ROMs from."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tests.auth_helpers import user_headers
from tests.factories import make_esrb_rated_rom, make_rom

from handler.auth.permissions import resolve_permissions
from handler.database import db_permission_handler, db_user_handler
from handler.database.base_handler import sync_session
from models.permission import PermissionGroup
from models.platform import Platform
from models.user import User


@pytest.fixture(autouse=True)
def _cleanup_non_system_groups() -> Iterator[None]:
    yield
    with sync_session.begin() as s:
        s.query(PermissionGroup).filter(PermissionGroup.system_key.is_(None)).delete(
            synchronize_session="evaluate"
        )


def _make_kids_group(
    client: TestClient, headers: dict[str, str], **fields: Any
) -> dict[str, Any]:
    created = client.post(
        "/api/permissions/groups",
        headers=headers,
        json={
            "name": "Kids",
            "grants": [
                {"entity": "roms", "action": "read"},
                {"entity": "platforms", "action": "read"},
            ],
            **fields,
        },
    )
    assert created.status_code == status.HTTP_201_CREATED, created.text
    group: dict[str, Any] = created.json()
    return group


def _join(
    client: TestClient, headers: dict[str, str], user: User, group_id: int
) -> None:
    resp = client.put(
        f"/api/permissions/users/{user.id}",
        headers=headers,
        json={"set_group": True, "permission_group_id": group_id},
    )
    assert resp.status_code == status.HTTP_200_OK


def _listed_ids(client: TestClient, user: User) -> list[int]:
    listing = client.get("/api/roms", headers=user_headers(user))
    assert listing.status_code == status.HTTP_200_OK
    ids: list[int] = listing.json()["rom_id_index"]
    return ids


class TestAdminApi:
    def test_a_group_carries_its_age_settings(
        self, client: TestClient, headers: dict[str, str]
    ) -> None:
        group = _make_kids_group(client, headers, age_limit=12, hide_unrated_roms=True)

        assert group["age_limit"] == 12
        assert group["hide_unrated_roms"] is True

    def test_a_group_update_sets_clears_and_leaves_the_limit(
        self, client: TestClient, headers: dict[str, str]
    ) -> None:
        gid = _make_kids_group(client, headers, age_limit=12)["id"]
        url = f"/api/permissions/groups/{gid}"

        renamed = client.put(url, headers=headers, json={"name": "Teens"})
        assert renamed.json()["age_limit"] == 12

        raised = client.put(
            url,
            headers=headers,
            json={"set_age_settings": True, "age_limit": 16},
        )
        assert raised.json()["age_limit"] == 16

        cleared = client.put(
            url,
            headers=headers,
            json={"set_age_settings": True, "age_limit": None},
        )
        assert cleared.json()["age_limit"] is None

    def test_an_age_limit_outside_the_range_is_rejected(
        self, client: TestClient, headers: dict[str, str]
    ) -> None:
        resp = client.post(
            "/api/permissions/groups",
            headers=headers,
            json={"name": "Kids", "age_limit": 99},
        )

        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_a_user_carries_its_own_age_settings(
        self, client: TestClient, headers: dict[str, str], viewer_user: User
    ) -> None:
        url = f"/api/permissions/users/{viewer_user.id}"
        updated = client.put(
            url,
            headers=headers,
            json={
                "set_age_settings": True,
                "age_limit": 10,
                "hide_unrated_roms": False,
            },
        )
        assert updated.status_code == status.HTTP_200_OK

        body = client.get(url, headers=headers).json()
        assert body["age_limit"] == 10
        assert body["hide_unrated_roms"] is False

        # Without the flag the settings are left alone.
        client.put(url, headers=headers, json={"age_limit": None})
        assert client.get(url, headers=headers).json()["age_limit"] == 10


class TestResolution:
    def test_a_user_setting_replaces_the_groups(
        self, client: TestClient, headers: dict[str, str], viewer_user: User
    ) -> None:
        gid = _make_kids_group(client, headers, age_limit=12, hide_unrated_roms=True)[
            "id"
        ]
        _join(client, headers, viewer_user, gid)
        client.put(
            f"/api/permissions/users/{viewer_user.id}",
            headers=headers,
            json={"set_age_settings": True, "age_limit": 16},
        )

        user = db_user_handler.get_user(viewer_user.id)
        assert user is not None
        perms = resolve_permissions(user)

        assert perms.age_limit == 16
        # Not overridden, so inherited from the group.
        assert perms.hide_unrated_roms is True

    def test_admins_ignore_age_limits(self, admin_user: User) -> None:
        db_user_handler.update_user(admin_user.id, {"age_limit": 3})
        user = db_user_handler.get_user(admin_user.id)
        assert user is not None

        assert resolve_permissions(user).rom_visibility.is_unrestricted


class TestEnforcement:
    def test_a_limited_user_cannot_list_or_open_roms_above_it(
        self,
        client: TestClient,
        headers: dict[str, str],
        viewer_user: User,
        platform: Platform,
    ) -> None:
        mature = make_esrb_rated_rom(platform, "Mature", "M")
        everyone = make_esrb_rated_rom(platform, "Everyone", "E")
        gid = _make_kids_group(client, headers, age_limit=12)["id"]
        _join(client, headers, viewer_user, gid)

        ids = _listed_ids(client, viewer_user)
        assert everyone.id in ids
        assert mature.id not in ids

        detail = client.get(f"/api/roms/{mature.id}", headers=user_headers(viewer_user))
        assert detail.status_code == status.HTTP_404_NOT_FOUND

    def test_a_limited_user_does_not_count_roms_above_it_on_the_platform(
        self,
        client: TestClient,
        headers: dict[str, str],
        viewer_user: User,
        platform: Platform,
    ) -> None:
        make_esrb_rated_rom(platform, "Mature", "M")
        make_esrb_rated_rom(platform, "Everyone", "E")
        gid = _make_kids_group(client, headers, age_limit=12)["id"]
        _join(client, headers, viewer_user, gid)

        body = client.get(
            f"/api/platforms/{platform.id}", headers=user_headers(viewer_user)
        )

        assert body.json()["rom_count"] == 1

    def test_a_limit_change_reaches_the_cached_gallery(
        self,
        client: TestClient,
        headers: dict[str, str],
        viewer_user: User,
        platform: Platform,
    ) -> None:
        mature = make_esrb_rated_rom(platform, "Mature", "M")
        gid = _make_kids_group(client, headers)["id"]
        _join(client, headers, viewer_user, gid)
        # The unscoped listing caches the user's id index.
        assert mature.id in _listed_ids(client, viewer_user)

        client.put(
            f"/api/permissions/groups/{gid}",
            headers=headers,
            json={"set_age_settings": True, "age_limit": 12},
        )

        assert mature.id not in _listed_ids(client, viewer_user)

    def test_a_new_default_group_reaches_the_cached_gallery(
        self,
        client: TestClient,
        headers: dict[str, str],
        viewer_user: User,
        platform: Platform,
    ) -> None:
        mature = make_esrb_rated_rom(platform, "Mature", "M")
        previous_default = db_permission_handler.get_default_group_id()
        assert previous_default is not None
        client.put(
            f"/api/permissions/users/{viewer_user.id}",
            headers=headers,
            json={"set_group": True, "permission_group_id": None},
        )
        assert mature.id in _listed_ids(client, viewer_user)

        try:
            _make_kids_group(client, headers, is_default=True, age_limit=12)

            assert mature.id not in _listed_ids(client, viewer_user)
        finally:
            db_permission_handler.update_group(previous_default, is_default=True)

    def test_hide_unrated_hides_roms_without_a_rating(
        self,
        client: TestClient,
        headers: dict[str, str],
        viewer_user: User,
        platform: Platform,
    ) -> None:
        unrated = make_rom(platform, "Unrated")
        rated = make_esrb_rated_rom(platform, "Rated", "E")
        gid = _make_kids_group(client, headers, hide_unrated_roms=True)["id"]
        _join(client, headers, viewer_user, gid)

        ids = _listed_ids(client, viewer_user)
        assert rated.id in ids
        assert unrated.id not in ids


class TestGroupFollowers:
    def test_users_without_a_group_follow_only_the_default(
        self,
        client: TestClient,
        headers: dict[str, str],
        viewer_user: User,
        editor_user: User,
    ) -> None:
        client.put(
            f"/api/permissions/users/{viewer_user.id}",
            headers=headers,
            json={"set_group": True, "permission_group_id": None},
        )
        gid = _make_kids_group(client, headers)["id"]
        _join(client, headers, editor_user, gid)
        default_id = db_permission_handler.get_default_group_id()
        assert default_id is not None

        assert db_permission_handler.get_group_follower_ids(gid) == [editor_user.id]
        default_followers = db_permission_handler.get_group_follower_ids(default_id)
        assert viewer_user.id in default_followers
        assert editor_user.id not in default_followers
