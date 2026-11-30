import base64
import io
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import status
from PIL import Image
from tests.audit_events import recorded_events
from tests.auth_helpers import bearer

from endpoints import user as user_endpoints
from exceptions.database_exceptions import LastAdminError
from handler.auth.base_handler import auth_handler, oauth_handler
from handler.auth.middleware.redis_session_middleware import RedisSessionMiddleware
from handler.database import db_permission_handler, db_user_handler
from handler.filesystem import fs_asset_handler
from handler.metadata import meta_ra_handler
from models.permission import PermAction, PermEntity
from models.user import Role, User


def test_an_unknown_user_is_not_found(client, access_token: str):
    response = client.put(
        "/api/users/999999", data={"ra_username": "x"}, headers=bearer(access_token)
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_non_admin_cannot_edit_another_user(
    client, viewer_access_token: str, admin_user: User
):
    response = client.put(
        f"/api/users/{admin_user.id}",
        data={"password": "hijacked_password"},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    unchanged = db_user_handler.get_user(admin_user.id)
    assert unchanged and unchanged.hashed_password == admin_user.hashed_password


def test_non_admin_can_edit_themselves(
    client, viewer_access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={
            "email": "Viewer@Example.com",
            "current_password": "test_viewer_password",
        },
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["email"] == "viewer@example.com"


def test_non_admin_cannot_promote_or_disable_themselves(
    client, viewer_access_token: str, viewer_user: User
):
    client.put(
        f"/api/users/{viewer_user.id}",
        data={"role": "admin", "enabled": "false"},
        headers=bearer(viewer_access_token),
    )

    updated = db_user_handler.get_user(viewer_user.id)
    assert updated and (updated.role, updated.enabled) == (Role.USER, True)


def test_admin_cannot_demote_or_disable_themselves(
    client, access_token: str, admin_user: User
):
    client.put(
        f"/api/users/{admin_user.id}",
        data={"role": "user", "enabled": "false"},
        headers=bearer(access_token),
    )

    updated = db_user_handler.get_user(admin_user.id)
    assert updated and (updated.role, updated.enabled) == (Role.ADMIN, True)


def test_admin_can_demote_another_admin(client, access_token: str, admin_user: User):
    other = db_user_handler.add_user(
        User(username="other_admin", hashed_password="x", role=Role.ADMIN)
    )

    response = client.put(
        f"/api/users/{other.id}", data={"role": "user"}, headers=bearer(access_token)
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["role"] == Role.USER


def test_a_role_only_edit_keeps_the_account_enabled(
    client, access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"role": "admin"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["enabled"] is True


def test_rename_is_lowercased(client, access_token: str, viewer_user: User):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"username": "Renamed_Viewer"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["username"] == "renamed_viewer"


def test_rename_to_a_taken_username_is_rejected(
    client, access_token: str, viewer_user: User, admin_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"username": admin_user.username},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    unchanged = db_user_handler.get_user(viewer_user.id)
    assert unchanged and unchanged.username == "test_viewer"


def test_rename_to_an_invalid_username_is_rejected(
    client, access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"username": "ab"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.parametrize("suffix", ["\n", "\r\n", "\t"])
def test_rename_with_trailing_control_characters_is_rejected(
    client, access_token: str, viewer_user: User, suffix: str
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"username": f"renamed_viewer{suffix}"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    unchanged = db_user_handler.get_user(viewer_user.id)
    assert unchanged and unchanged.username == "test_viewer"


def test_update_to_a_taken_email_is_rejected(
    client, access_token: str, viewer_user: User, editor_user: User
):
    db_user_handler.update_user(editor_user.id, {"email": "taken@example.com"})

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": "taken@example.com"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.parametrize("suffix", ["\n", "\r\n", "\t"])
def test_update_email_with_trailing_control_characters_is_rejected(
    client, access_token: str, viewer_user: User, suffix: str
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": f"viewer@example.com{suffix}"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["detail"] == "Invalid email format"
    unchanged = db_user_handler.get_user(viewer_user.id)
    assert unchanged and unchanged.email is None


def test_update_with_an_empty_email_clears_it(
    client, access_token: str, viewer_user: User
):
    db_user_handler.update_user(viewer_user.id, {"email": "viewer@example.com"})

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": ""},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["email"] is None


def test_an_empty_ra_username_unlinks_the_profile(
    client, access_token: str, viewer_user: User
):
    db_user_handler.update_user(
        viewer_user.id,
        {"ra_username": "retro_viewer", "ra_progression": {"total": 3}},
    )

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"ra_username": ""},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["ra_username"] is None
    unlinked = db_user_handler.get_user(viewer_user.id)
    assert unlinked and unlinked.ra_progression == {}


@pytest.mark.parametrize(
    ("submitted", "kept"), [("other_profile", False), ("retro_viewer", True)]
)
def test_only_a_new_ra_username_drops_the_synced_progression(
    client, access_token: str, viewer_user: User, submitted: str, kept: bool
):
    stored = {"total": 0, "results": []}
    db_user_handler.update_user(
        viewer_user.id, {"ra_username": "retro_viewer", "ra_progression": stored}
    )

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"ra_username": submitted},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    updated = db_user_handler.get_user(viewer_user.id)
    assert updated and updated.ra_progression == (stored if kept else {})


@pytest.mark.parametrize("incremental", [False, True])
def test_a_refresh_queues_the_sync_in_the_background(
    client, access_token: str, viewer_user: User, mocker, incremental: bool
):
    db_user_handler.update_user(viewer_user.id, {"ra_username": "retro_viewer"})
    queue = mocker.patch.object(user_endpoints, "queue_ra_progress_sync")
    fetch = mocker.patch.object(meta_ra_handler, "get_user_progression")

    response = client.post(
        f"/api/users/{viewer_user.id}/ra/refresh",
        json={"incremental": incremental},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_202_ACCEPTED
    queue.assert_called_once_with(viewer_user.id, refresh_all=not incremental)
    fetch.assert_not_called()


def test_a_refresh_that_cannot_be_queued_is_unavailable(
    client, access_token: str, viewer_user: User, mocker
):
    db_user_handler.update_user(viewer_user.id, {"ra_username": "retro_viewer"})
    mocker.patch.object(user_endpoints, "queue_ra_progress_sync", return_value=False)

    response = client.post(
        f"/api/users/{viewer_user.id}/ra/refresh", headers=bearer(access_token)
    )

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


def test_an_omitted_ra_username_keeps_the_link(
    client, access_token: str, viewer_user: User
):
    db_user_handler.update_user(viewer_user.id, {"ra_username": "retro_viewer"})

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"ui_settings": "{}"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["ra_username"] == "retro_viewer"


def test_update_to_a_short_password_is_rejected(
    client, access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"password": "short"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def _delegated_user_manager_token(user: User) -> str:
    db_permission_handler.replace_user_overrides(
        user.id, [(PermEntity.USERS, PermAction.WRITE, True, False)]
    )
    manager = db_user_handler.get_user(user.id)
    assert manager
    return oauth_handler.create_access_token(
        data={
            "sub": manager.username,
            "iss": "romm:oauth",
            "scopes": " ".join(manager.oauth_scopes),
        },
        expires_delta=timedelta(minutes=5),
    )


def test_a_delegated_user_manager_cannot_delete_an_admin(
    client, admin_user: User, viewer_user: User
):
    other = db_user_handler.add_user(
        User(username="other_admin", hashed_password="x", role=Role.ADMIN)
    )
    token = _delegated_user_manager_token(viewer_user)

    for target in (admin_user, other):
        response = client.delete(f"/api/users/{target.id}", headers=bearer(token))

        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert db_user_handler.get_user(target.id) is not None


def test_a_delegated_user_manager_can_delete_a_non_admin(
    client, admin_user: User, viewer_user: User, editor_user: User
):
    token = _delegated_user_manager_token(viewer_user)

    response = client.delete(f"/api/users/{editor_user.id}", headers=bearer(token))

    assert response.status_code == status.HTTP_200_OK
    assert db_user_handler.get_user(editor_user.id) is None


def test_a_delegated_user_manager_can_edit_a_non_admin(
    client, admin_user: User, viewer_user: User, editor_user: User
):
    token = _delegated_user_manager_token(viewer_user)

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"email": "editor@example.com"},
        headers=bearer(token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["email"] == "editor@example.com"


def test_a_delegated_user_manager_cannot_edit_an_admin(
    client, admin_user: User, viewer_user: User
):
    token = _delegated_user_manager_token(viewer_user)

    response = client.put(
        f"/api/users/{admin_user.id}",
        data={"password": "hijacked_password"},
        headers=bearer(token),
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    unchanged = db_user_handler.get_user(admin_user.id)
    assert unchanged and unchanged.hashed_password == admin_user.hashed_password


def test_a_delegated_user_manager_cannot_promote_to_admin(
    client, admin_user: User, viewer_user: User, editor_user: User
):
    token = _delegated_user_manager_token(viewer_user)

    response = client.put(
        f"/api/users/{editor_user.id}", data={"role": "admin"}, headers=bearer(token)
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    unchanged = db_user_handler.get_user(editor_user.id)
    assert unchanged and unchanged.role == editor_user.role


def test_deleting_the_last_admin_is_refused(
    client, access_token: str, admin_user: User, mocker
):
    other = db_user_handler.add_user(
        User(username="other_admin", hashed_password="x", role=Role.ADMIN)
    )
    # Only reachable when another request removes this admin at the same time.
    mocker.patch.object(
        db_user_handler,
        "refuse_removing_the_last_admin",
        side_effect=LastAdminError(other.id),
    )

    response = client.delete(f"/api/users/{other.id}", headers=bearer(access_token))

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["detail"] == "You cannot delete the last admin user"
    assert db_user_handler.get_user(other.id) is not None


def test_an_admin_token_without_users_write_cannot_edit_another_user(
    client, admin_user: User, viewer_user: User
):
    token = oauth_handler.create_access_token(
        data={"sub": admin_user.username, "iss": "romm:oauth", "scopes": "me.write"},
        expires_delta=timedelta(minutes=5),
    )

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"password": "hijacked_password"},
        headers=bearer(token),
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    unchanged = db_user_handler.get_user(viewer_user.id)
    assert unchanged and unchanged.hashed_password == viewer_user.hashed_password


def test_an_admin_token_without_users_write_cannot_refresh_another_users_ra(
    client, admin_user: User, viewer_user: User
):
    token = oauth_handler.create_access_token(
        data={"sub": admin_user.username, "iss": "romm:oauth", "scopes": "me.write"},
        expires_delta=timedelta(minutes=5),
    )

    response = client.post(
        f"/api/users/{viewer_user.id}/ra/refresh", headers=bearer(token)
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_a_demotion_that_would_leave_no_admin_is_refused(
    client, access_token: str, admin_user: User, mocker
):
    other = db_user_handler.add_user(
        User(username="other_admin", hashed_password="x", role=Role.ADMIN)
    )
    # Only reachable when another request demotes this admin at the same time.
    mocker.patch.object(
        db_user_handler,
        "refuse_removing_the_last_admin",
        side_effect=LastAdminError(other.id),
    )

    response = client.put(
        f"/api/users/{other.id}", data={"role": "user"}, headers=bearer(access_token)
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["detail"] == "You cannot demote the last admin user"
    unchanged = db_user_handler.get_user(other.id)
    assert unchanged and unchanged.role == Role.ADMIN


def test_a_refused_demotion_does_not_log_the_admin_out(
    client, access_token: str, admin_user: User, mocker
):
    other = db_user_handler.add_user(
        User(username="other_admin", hashed_password="x", role=Role.ADMIN)
    )
    mocker.patch.object(
        db_user_handler,
        "refuse_removing_the_last_admin",
        side_effect=LastAdminError(other.id),
    )
    clear_sessions = mocker.patch.object(
        RedisSessionMiddleware, "clear_user_sessions", mocker.AsyncMock()
    )

    response = client.put(
        f"/api/users/{other.id}",
        data={"role": "user", "password": "a_new_password"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    clear_sessions.assert_not_awaited()
    unchanged = db_user_handler.get_user(other.id)
    assert unchanged and unchanged.hashed_password == "x"


def _password_matches(user_id: int, password: str) -> bool:
    user = db_user_handler.get_user(user_id)
    assert user
    return auth_handler.verify_password(password, user.hashed_password)


def test_own_password_change_with_the_current_password(
    client, viewer_access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={
            "password": "a_new_password",
            "current_password": "test_viewer_password",
        },
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert _password_matches(viewer_user.id, "a_new_password")


def test_own_password_change_with_a_wrong_current_password_is_refused(
    client, viewer_access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"password": "a_new_password", "current_password": "not_my_password"},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert response.json()["detail"] == "Current password is incorrect"
    assert _password_matches(viewer_user.id, "test_viewer_password")


def test_own_password_change_without_the_current_password_is_refused(
    client, viewer_access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"password": "a_new_password"},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _password_matches(viewer_user.id, "test_viewer_password")


def test_admin_changes_their_own_password_only_with_the_current_one(
    client, access_token: str, admin_user: User
):
    response = client.put(
        f"/api/users/{admin_user.id}",
        data={"password": "a_new_password"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _password_matches(admin_user.id, "test_admin_password")


def test_admin_resets_another_users_password_without_theirs(
    client, access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"password": "reset_by_admin"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert _password_matches(viewer_user.id, "reset_by_admin")


def test_own_email_change_without_the_current_password_is_refused(
    client, viewer_access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": "attacker@example.com"},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    unchanged = db_user_handler.get_user(viewer_user.id)
    assert unchanged and unchanged.email is None


def test_resending_the_unchanged_email_needs_no_current_password(
    client, viewer_access_token: str, viewer_user: User
):
    db_user_handler.update_user(viewer_user.id, {"email": "viewer@example.com"})

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": "viewer@example.com", "ra_username": "retro_viewer"},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["ra_username"] == "retro_viewer"


def test_own_username_change_needs_the_current_password(
    client, viewer_access_token: str, viewer_user: User
):
    refused = client.put(
        f"/api/users/{viewer_user.id}",
        data={"username": "renamed_viewer"},
        headers=bearer(viewer_access_token),
    )
    assert refused.status_code == status.HTTP_400_BAD_REQUEST
    unchanged = db_user_handler.get_user(viewer_user.id)
    assert unchanged and unchanged.username == viewer_user.username

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={
            "username": "renamed_viewer",
            "current_password": "test_viewer_password",
        },
        headers=bearer(viewer_access_token),
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["username"] == "renamed_viewer"


def test_a_case_only_username_edit_is_no_change(
    client, viewer_access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"username": viewer_user.username.upper()},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["username"] == viewer_user.username


def test_admin_renames_another_user_without_their_password(
    client, access_token: str, viewer_user: User
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"username": "renamed_by_admin"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["username"] == "renamed_by_admin"


def test_a_case_only_email_edit_is_no_change(
    client, viewer_access_token: str, viewer_user: User
):
    db_user_handler.update_user(viewer_user.id, {"email": "Viewer@Example.com"})

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": "viewer@example.com"},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["email"] == "Viewer@Example.com"


def test_an_oidc_linked_account_cannot_change_its_own_email(
    client, viewer_access_token: str, viewer_user: User, mocker
):
    mocker.patch("models.user.OIDC_ENABLED", True)
    db_user_handler.update_user(
        viewer_user.id, {"oidc_issuer": "https://idp", "oidc_sub": "viewer-sub"}
    )

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={
            "email": "new@example.com",
            "current_password": "test_viewer_password",
        },
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert (
        response.json()["detail"] == "Your email is managed by your identity provider"
    )
    unchanged = db_user_handler.get_user(viewer_user.id)
    assert unchanged and unchanged.email is None


def test_admin_changes_an_oidc_linked_users_email(
    client, access_token: str, viewer_user: User, mocker
):
    mocker.patch("models.user.OIDC_ENABLED", True)
    db_user_handler.update_user(
        viewer_user.id, {"oidc_issuer": "https://idp", "oidc_sub": "viewer-sub"}
    )

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": "fixed@example.com"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["email"] == "fixed@example.com"


def test_an_email_a_user_sets_for_themselves_is_not_trusted(
    client, viewer_access_token: str, viewer_user: User
):
    db_user_handler.update_user(
        viewer_user.id, {"email": "viewer@example.com", "email_trusted": True}
    )

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={
            "email": "someone-else@example.com",
            "current_password": "test_viewer_password",
        },
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    updated = db_user_handler.get_user(viewer_user.id)
    assert updated and not updated.email_trusted


def test_an_email_a_delegated_user_manager_sets_is_not_trusted(
    client, admin_user: User, viewer_user: User, editor_user: User
):
    db_user_handler.update_user(
        editor_user.id, {"email": "old-editor@example.com", "email_trusted": True}
    )
    token = _delegated_user_manager_token(viewer_user)

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"email": "editor@example.com"},
        headers=bearer(token),
    )

    assert response.status_code == status.HTTP_200_OK
    updated = db_user_handler.get_user(editor_user.id)
    assert updated and not updated.email_trusted


def test_a_user_a_delegated_user_manager_creates_has_an_untrusted_email(
    client, admin_user: User, viewer_user: User
):
    token = _delegated_user_manager_token(viewer_user)

    response = client.post(
        "/api/users",
        json={
            "username": "managed_user",
            "email": "managed@example.com",
            "password": "a-good-password",
            "role": Role.USER.value,
        },
        headers=bearer(token),
    )

    assert response.status_code == status.HTTP_201_CREATED
    created = db_user_handler.get_user(response.json()["id"])
    assert created and not created.email_trusted


def test_an_admin_setting_a_new_email_trusts_it(
    client, access_token: str, viewer_user: User
):
    db_user_handler.update_user(viewer_user.id, {"email": "viewer@example.com"})

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": "new@example.com"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["email_trusted"] is True


def test_an_admin_save_that_resends_the_email_does_not_trust_it(
    client, access_token: str, viewer_user: User
):
    db_user_handler.update_user(
        viewer_user.id, {"email": "viewer@example.com", "enabled": False}
    )

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": "viewer@example.com", "enabled": "true"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    updated = db_user_handler.get_user(viewer_user.id)
    assert updated and updated.enabled and not updated.email_trusted


def test_an_admin_confirms_a_users_email(client, access_token: str, viewer_user: User):
    db_user_handler.update_user(viewer_user.id, {"email": "viewer@example.com"})

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"email": "viewer@example.com", "confirm_email": "Viewer@Example.com"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["email_trusted"] is True
    edit = next(e for e in recorded_events() if e.action == "user.edit")
    assert edit.data == {"changed": ["email_trusted"]}


def test_a_delegated_user_manager_cannot_confirm_an_email(
    client, admin_user: User, viewer_user: User, editor_user: User
):
    db_user_handler.update_user(editor_user.id, {"email": "editor@example.com"})
    token = _delegated_user_manager_token(viewer_user)

    response = client.put(
        f"/api/users/{editor_user.id}",
        data={"confirm_email": "editor@example.com"},
        headers=bearer(token),
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    updated = db_user_handler.get_user(editor_user.id)
    assert updated and not updated.email_trusted


def test_an_admin_confirms_only_the_email_they_saw(
    client, access_token: str, viewer_user: User
):
    db_user_handler.update_user(
        viewer_user.id, {"email": "taken@example.com", "enabled": False}
    )

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"confirm_email": "viewer@example.com", "enabled": "true"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    current = db_user_handler.get_user(viewer_user.id)
    assert current and not current.email_trusted
    assert not current.enabled


def test_a_confirmation_racing_an_email_change_is_refused(
    client, access_token: str, viewer_user: User, mocker
):
    db_user_handler.update_user(viewer_user.id, {"email": "viewer@example.com"})
    stale = db_user_handler.get_user(viewer_user.id)
    # The user changes their email after the admin's request has read the old one.
    db_user_handler.update_user(viewer_user.id, {"email": "taken@example.com"})
    get_user = db_user_handler.get_user
    reads = iter([stale])
    mocker.patch.object(
        db_user_handler,
        "get_user",
        side_effect=lambda id: next(reads, None) or get_user(id),
    )

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"confirm_email": "viewer@example.com"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    current = get_user(viewer_user.id)
    assert current and current.email == "taken@example.com"
    assert not current.email_trusted


def test_a_refused_edit_does_not_confirm_the_email(
    client, access_token: str, viewer_user: User
):
    db_user_handler.update_user(viewer_user.id, {"email": "viewer@example.com"})

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"confirm_email": "viewer@example.com", "ui_settings": "[]"},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    current = db_user_handler.get_user(viewer_user.id)
    assert current and not current.email_trusted


def test_a_password_less_account_cannot_set_a_password_with_a_token(
    client, viewer_access_token: str, viewer_user: User
):
    db_user_handler.update_user(viewer_user.id, {"hashed_password": "placeholder"})

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"password": "a_first_password"},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert not _password_matches(viewer_user.id, "a_first_password")


async def test_a_password_less_account_sets_a_first_password_from_its_session(
    client, viewer_user: User
):
    basic_auth = base64.b64encode(b"test_viewer:test_viewer_password").decode()
    login = client.post("/api/login", headers={"Authorization": f"Basic {basic_auth}"})
    assert login.status_code == status.HTTP_200_OK
    session = {"Cookie": f"romm_session={login.cookies['romm_session']}"}
    # What an OIDC-provisioned account holds instead of a bcrypt hash.
    db_user_handler.update_user(viewer_user.id, {"hashed_password": "placeholder"})

    me = client.get("/api/users/me", headers=session)
    assert me.json()["has_password"] is False

    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"password": "a_first_password"},
        headers=session,
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["has_password"] is True
    assert _password_matches(viewer_user.id, "a_first_password")
    await RedisSessionMiddleware.clear_user_sessions(viewer_user.username)


def test_uploading_an_avatar_removes_the_synced_oidc_one(
    client,
    viewer_access_token: str,
    viewer_user: User,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(fs_asset_handler, "base_path", tmp_path.resolve())
    avatar_dir = fs_asset_handler.build_avatar_path(user=viewer_user)
    synced = tmp_path / avatar_dir / "oidc-avatar.png"
    synced.parent.mkdir(parents=True)
    synced.write_bytes(b"synced")
    db_user_handler.update_user(
        viewer_user.id, {"avatar_path": f"{avatar_dir}/oidc-avatar.png"}
    )
    png = io.BytesIO()
    Image.new("RGB", (4, 4)).save(png, format="PNG")

    response = client.put(
        f"/api/users/{viewer_user.id}",
        files={"avatar": ("me.png", png.getvalue(), "image/png")},
        headers=bearer(viewer_access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["avatar_path"] == f"{avatar_dir}/avatar.png"
    assert not synced.exists()
    assert (tmp_path / avatar_dir / "avatar.png").exists()
