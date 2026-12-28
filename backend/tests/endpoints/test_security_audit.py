import base64
import uuid
from typing import cast
from unittest.mock import Mock, patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from tests.audit_events import recorded_events
from tests.auth_helpers import bearer, user_headers

from endpoints import permissions as permission_endpoints
from handler.auth import sign_in_failures
from handler.auth.base_handler import auth_handler
from models.user import User
from tasks.tasks import TaskSpec, TaskType


def _basic(username: str, password: str) -> dict[str, str]:
    encoded = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {encoded}"}


class TestLogin:
    def test_a_session_login_names_its_device(
        self, client: TestClient, admin_user: User
    ):
        response = client.post(
            "/api/login", headers=_basic("test_admin", "test_admin_password")
        )

        assert response.status_code == status.HTTP_200_OK
        [event] = recorded_events()
        assert event.action == "auth.login"
        assert event.actor_id == admin_user.id
        assert event.device_id is not None
        assert event.data == {"method": "password"}

    def test_repeated_failures_from_one_address_are_one_attempt(
        self, client: TestClient, admin_user: User
    ):
        for _ in range(3):
            response = client.post("/api/login", headers=_basic("test_admin", "wrong"))
            assert response.status_code == status.HTTP_401_UNAUTHORIZED

        [event] = recorded_events()
        assert event.action == "auth.login_failed"
        assert event.actor_id == admin_user.id
        assert event.data["reason"] == "credentials"

    def test_a_failure_for_an_unknown_name_keeps_no_name(self, client: TestClient):
        client.post("/api/login", headers=_basic("hunter2", "wrong"))

        [event] = recorded_events()
        assert event.actor_kind == "anonymous"
        assert event.data["username"] is None

    def test_every_failure_logs_the_account_name(
        self, client: TestClient, admin_user: User, mocker
    ):
        log = mocker.patch.object(sign_in_failures, "log")

        for _ in range(3):
            client.post("/api/login", headers=_basic("test_admin", "s3cret-guess"))

        lines = [c.args[0] for c in log.warning.call_args_list]
        assert (
            lines
            == [
                "auth.login_failed method=password reason=credentials "
                "username=test_admin ip=testclient"
            ]
            * 3
        )

    def test_a_disabled_account_logs_its_reason(
        self, client: TestClient, admin_user: User, mocker
    ):
        log = mocker.patch.object(sign_in_failures, "log")
        mocker.patch.object(
            auth_handler, "authenticate_user", return_value=Mock(enabled=False)
        )

        client.post("/api/login", headers=_basic("test_admin", "test_admin_password"))

        [line] = [c.args[0] for c in log.warning.call_args_list]
        assert "reason=disabled username=test_admin " in line

    def test_an_unknown_name_is_logged_as_a_stable_hash(
        self, client: TestClient, mocker
    ):
        log = mocker.patch.object(sign_in_failures, "log")

        client.post("/api/login", headers=_basic("hunter2", "wrong"))
        client.post("/api/login", headers=_basic("hunter2", "wrong"))
        client.post("/api/login", headers=_basic("hunter3", "wrong"))

        lines = [c.args[0] for c in log.warning.call_args_list]
        assert not any("hunter" in line for line in lines)
        names = [line.split("username=")[1].split()[0] for line in lines]
        assert names[0] == names[1] != names[2]
        assert names[0].startswith("unknown:")

    def test_a_token_grant_failure_logs_its_method(
        self, client: TestClient, admin_user: User, mocker
    ):
        log = mocker.patch.object(sign_in_failures, "log")

        client.post(
            "/api/token",
            data={
                "grant_type": "password",
                "username": "test_admin",
                "password": "wrong",
            },
        )

        [line] = [c.args[0] for c in log.warning.call_args_list]
        assert line.startswith("auth.login_failed method=token reason=credentials ")

    def test_a_basic_failure_is_logged_once_for_the_same_credentials(
        self, client: TestClient, admin_user: User, mocker
    ):
        log = mocker.patch.object(sign_in_failures, "log")

        for password in ("outdated", "outdated", "outdated", "other"):
            client.get("/api/users/me", headers=_basic("test_admin", password))

        line = (
            "auth.login_failed method=basic reason=credentials "
            "username=test_admin ip=testclient"
        )
        assert [c.args[0] for c in log.warning.call_args_list] == [line, line]
        [event] = recorded_events()
        assert event.action == "auth.login_failed"

    def test_a_working_basic_client_records_nothing(
        self, client: TestClient, admin_user: User
    ):
        response = client.get(
            "/api/users/me", headers=_basic("test_admin", "test_admin_password")
        )

        assert response.status_code == status.HTTP_200_OK
        assert recorded_events() == []

    def test_a_wrong_current_password_is_recorded(
        self, client: TestClient, admin_user: User
    ):
        response = client.put(
            f"/api/users/{admin_user.id}",
            data={"password": "a_new_password", "current_password": "wrong"},
            headers=user_headers(admin_user),
        )

        assert response.status_code == status.HTTP_403_FORBIDDEN
        [event] = recorded_events()
        assert event.action == "auth.login_failed"
        assert event.data["method"] == "confirm"

    def test_log_safe_keeps_a_name_on_one_token(self):
        assert sign_in_failures._log_safe("a b\nc\x1bd") == "a\\x20b\\x0ac\\x1bd"

    def test_one_address_cycling_usernames_is_capped(self, client: TestClient, mocker):
        mocker.patch.object(sign_in_failures, "LOGIN_FAILURES_PER_ADDRESS", 3)

        for i in range(6):
            client.post("/api/login", headers=_basic(f"guess{i}", "wrong"))

        assert len(recorded_events()) == 3

    def test_repeated_reset_requests_are_one(
        self, client: TestClient, admin_user: User, mocker
    ):
        mocker.patch.object(auth_handler, "send_password_reset_link")

        for _ in range(2):
            client.post("/api/forgot-password", json={"username": "test_admin"})

        [event] = recorded_events()
        assert event.action == "auth.password_reset_request"
        assert (event.actor_kind, event.target_name) == ("anonymous", "test_admin")

    def test_a_reset_request_is_recorded_when_its_link_fails(
        self, client: TestClient, admin_user: User, mocker
    ):
        mocker.patch.object(
            auth_handler, "send_password_reset_link", side_effect=RuntimeError("smtp")
        )

        with pytest.raises(RuntimeError):
            client.post("/api/forgot-password", json={"username": "test_admin"})

        [event] = recorded_events()
        assert event.action == "auth.password_reset_request"

    def test_a_token_grant_is_a_login(self, client: TestClient, admin_user: User):
        response = client.post(
            "/api/token",
            data={
                "grant_type": "password",
                "username": "test_admin",
                "password": "test_admin_password",
            },
        )

        assert response.status_code == status.HTTP_200_OK
        [event] = recorded_events()
        assert (event.action, event.data["method"]) == ("auth.login", "token")


class TestUsers:
    def test_a_role_change_records_both_roles(
        self, client: TestClient, access_token: str, viewer_user: User
    ):
        client.put(
            f"/api/users/{viewer_user.id}",
            data={"role": "admin"},
            headers=bearer(access_token),
        )

        [event] = recorded_events()
        assert event.action == "user.edit"
        assert event.target_name == "test_viewer"
        assert event.data["changed"] == ["role"]
        assert event.data["role"] == {"from": "user", "to": "admin"}

    def test_saving_ui_settings_is_not_an_edit(
        self, client: TestClient, access_token: str, admin_user: User
    ):
        client.put(
            f"/api/users/{admin_user.id}",
            data={"ui_settings": '{"theme": "dark"}'},
            headers=bearer(access_token),
        )

        assert recorded_events() == []

    def test_a_deleted_user_keeps_their_name(
        self, client: TestClient, access_token: str, viewer_user: User
    ):
        client.delete(f"/api/users/{viewer_user.id}", headers=bearer(access_token))

        [event] = recorded_events()
        assert (event.action, event.target_name) == ("user.delete", "test_viewer")


@patch("endpoints.tasks.has_live_worker", return_value=True)
@patch(
    "endpoints.tasks.enqueue_task",
    return_value=Mock(
        id="job-1",
        created_at=None,
        enqueued_at=None,
        **{"get_status.return_value": "queued"},
    ),
)
def test_a_manual_task_run_is_recorded(
    _enqueue, _worker, client: TestClient, access_token: str
):
    task = Mock(spec=TaskSpec)
    task.title = "Cleanup"
    task.task_type = TaskType.CLEANUP
    task.can_run_manually = True
    task.single_instance = False
    with patch("endpoints.tasks.RUNNABLE_TASKS", {"cleanup": task}):
        client.post("/api/tasks/run/cleanup", headers=bearer(access_token))

    [event] = recorded_events()
    assert event.action == "task.run"
    assert (event.target_id, event.target_name) == ("cleanup", "Cleanup")
    assert event.data["job_id"] == "job-1"


class TestClientTokens:
    @pytest.fixture
    def token_id(self, client: TestClient, access_token: str) -> int:
        response = client.post(
            "/api/client-tokens",
            json={"name": "Argosy", "scopes": ["roms.read"]},
            headers=bearer(access_token),
        )
        return cast(int, response.json()["id"])

    def test_creating_and_revoking_are_recorded(
        self, client: TestClient, access_token: str, token_id: int
    ):
        client.delete(f"/api/client-tokens/{token_id}", headers=bearer(access_token))

        revoke, create = recorded_events()
        assert create.action == "client_token.create"
        assert revoke.action == "client_token.revoke"
        assert revoke.target_name == "Argosy"
        assert revoke.data["scopes"] == ["roms.read"]

    def test_editing_records_only_what_changed(
        self, client: TestClient, access_token: str, token_id: int
    ):
        url = f"/api/client-tokens/{token_id}"
        payload = {"name": "Deck", "scopes": ["roms.read"], "enabled": False}
        for _ in range(2):
            client.patch(url, json=payload, headers=bearer(access_token))

        edit, _create = recorded_events()
        assert edit.action == "client_token.edit"
        assert edit.data["changed"] == ["name", "enabled"]
        assert edit.data["name"] == {"from": "Argosy", "to": "Deck"}
        assert edit.data["enabled"] == {"from": True, "to": False}


def test_a_hide_succeeds_when_naming_it_for_the_log_fails(
    client: TestClient, access_token: str, viewer_user: User, rom, mocker
):
    mocker.patch.object(
        permission_endpoints, "_principal", side_effect=RuntimeError("db gone")
    )

    response = client.post(
        "/api/permissions/hidden",
        headers=bearer(access_token),
        json={"entity": "roms", "entity_id": rom.id, "user_id": viewer_user.id},
    )

    assert response.status_code == status.HTTP_200_OK
    assert recorded_events() == []


def test_a_new_permission_group_is_recorded(client: TestClient, access_token: str):
    # Groups outlive a test, so the name has to be one no earlier run left behind.
    name = f"Kids {uuid.uuid4().hex[:8]}"
    client.post(
        "/api/permissions/groups",
        json={"name": name, "grants": []},
        headers=bearer(access_token),
    )

    [event] = recorded_events()
    assert (event.action, event.target_name) == ("permission_group.create", name)
