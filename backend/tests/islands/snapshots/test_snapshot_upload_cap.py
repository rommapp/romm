import json
from unittest import mock

from fastapi import status
from fastapi.testclient import TestClient

from handler.middleware.upload_size_middleware import (
    MAX_BODY_BYTES,
    UploadSizeLimitMiddleware,
)


def test_a_push_over_the_upload_cap_is_refused_before_it_is_spooled(
    client: TestClient, access_token: str
):
    app = client.app
    layer = app.middleware_stack or app.build_middleware_stack()  # type: ignore[attr-defined]
    app.middleware_stack = layer  # type: ignore[attr-defined]
    while not (
        isinstance(layer, UploadSizeLimitMiddleware)
        and any(pattern.match("/api/snapshots") for pattern in layer.paths)
    ):
        layer = getattr(layer, "app", None)
        assert layer is not None, "No upload size limit guards /api/snapshots"

    with mock.patch.object(layer, "max_size", 4):
        response = client.post(
            "/api/snapshots",
            files={"save": ("save.srm", b"x" * 64, "application/octet-stream")},
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE


def test_a_manifest_sent_as_a_file_is_held_to_the_json_limit(
    client: TestClient, headers: dict[str, str]
):
    def push(size: int) -> int:
        body = json.dumps({"padding": ""}).encode()
        body = body[:-2] + b"x" * (size - len(body)) + body[-2:]
        return client.post(
            "/api/snapshots",
            files={"manifest": ("manifest.json", body, "application/json")},
            headers=headers,
        ).status_code

    assert push(MAX_BODY_BYTES + 1) == status.HTTP_413_CONTENT_TOO_LARGE
    # Read in full, then refused for naming no game.
    assert push(MAX_BODY_BYTES) == status.HTTP_422_UNPROCESSABLE_CONTENT
