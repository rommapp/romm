import json

import httpx2
import pytest
from fastapi import Request, status
from fastapi.exceptions import RequestValidationError
from tests.config.test_config_loader import capture_romm_logs

from endpoints.error_handlers import MAX_VALIDATION_ERRORS, validation_error_response
from handler.database import db_user_handler


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("username", ["\ud800", "a\udfffb"])
def test_text_that_cannot_be_encoded_is_a_client_error(client, admin_user, username):
    response = client.post(
        "/api/forgot-password",
        content=json.dumps({"username": username}),
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_a_form_charset_cannot_carry_text_that_does_not_encode(client, admin_user):
    response = client.post(
        "/api/token",
        headers={"Content-Type": "multipart/form-data; boundary=b; charset=utf-7"},
        content=(
            b'--b\r\nContent-Disposition: form-data; name="username"\r\n\r\n+2AA-\r\n'
            b'--b\r\nContent-Disposition: form-data; name="password"\r\n\r\nx\r\n--b--\r\n'
        ),
    )

    assert 400 <= response.status_code < 500


@pytest.mark.parametrize("value", ["inf", "-inf", "nan"])
def test_a_filter_that_is_not_a_finite_number_is_a_client_error(
    client, viewer_access_token, value
):
    response = client.get(
        "/api/music/years",
        params={"min_duration": value},
        headers=_auth(viewer_access_token),
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_unencodable_text_nested_in_settings_is_not_stored(
    client, viewer_user, viewer_access_token
):
    response = client.put(
        f"/api/users/{viewer_user.id}",
        data={"ui_settings": '{"theme": ["\\ud800"]}'},
        headers=_auth(viewer_access_token),
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    stored = db_user_handler.get_user(viewer_user.id)
    assert stored is not None and "theme" not in (stored.ui_settings or {})


def test_a_validation_error_is_short_and_leaves_the_input_out(client, admin_user):
    response = client.post("/api/setup/platforms", json=[{"secret-input": 1}] * 1000)

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    errors = response.json()["detail"]
    assert 0 < len(errors) <= MAX_VALIDATION_ERRORS
    assert {"type", "loc", "msg"} <= errors[0].keys()
    assert "secret-input" not in response.text


async def test_a_validation_error_clips_a_long_or_unencodable_key():
    error = {"type": "int_type", "loc": ("body", "k\ud800" * 1000), "msg": "bad"}

    response = await validation_error_response(
        Request({"type": "http"}), RequestValidationError([error])
    )

    assert len(response.body) < 1000
    assert json.loads(bytes(response.body))["detail"][0]["loc"][0] == "body"


# MariaDB stores a NUL character and PostgreSQL has none; neither is a server error.
def test_a_nul_character_is_never_a_server_error(client, admin_user):
    forgotten = client.post("/api/forgot-password", json={"username": "a\0b"})
    signed_in = client.get("/api/users/me", auth=("a\0b", "password"))

    assert forgotten.status_code < 500
    assert signed_in.status_code == status.HTTP_401_UNAUTHORIZED


def test_a_value_too_long_for_its_column_is_a_client_error(
    client, access_token, platform, caplog
):
    with capture_romm_logs(caplog):
        response = client.post(
            "/api/roms/physical",
            json={"platform_id": platform.id, "name": "Game", "upc": "secret" * 20},
            headers=_auth(access_token),
        )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "refused by the database" in caplog.text
    assert "secret" not in response.text + caplog.text


def test_a_clash_with_a_stored_row_is_a_conflict(client, access_token, rom, caplog):
    def add_note() -> httpx2.Response:
        response: httpx2.Response = client.post(
            f"/api/roms/{rom.id}/notes",
            json={"title": "secret"},
            headers=_auth(access_token),
        )
        return response

    assert add_note().status_code == status.HTTP_200_OK
    with capture_romm_logs(caplog):
        clash = add_note()

    assert clash.status_code == status.HTTP_409_CONFLICT
    assert "refused by the database" in caplog.text
    assert "secret" not in clash.text + caplog.text
