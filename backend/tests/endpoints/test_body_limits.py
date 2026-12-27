from fastapi import status

from handler.middleware.upload_size_middleware import (
    MAX_ANONYMOUS_BODY_BYTES,
    MAX_BODY_BYTES,
)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_a_large_body_is_refused_before_it_is_parsed(client, viewer_access_token):
    signed_out = client.post(
        "/api/setup/platforms", content=b"[" + b" " * MAX_ANONYMOUS_BODY_BYTES + b"]"
    )
    signed_in = client.post(
        "/api/devices",
        content=iter([b"[", b" " * MAX_BODY_BYTES, b"]"]),
        headers=_auth(viewer_access_token),
    )

    assert signed_out.status_code == status.HTTP_401_UNAUTHORIZED
    assert signed_in.status_code == status.HTTP_413_CONTENT_TOO_LARGE


def test_a_full_sync_manifest_fits(client, viewer_access_token):
    padding = "x" * (MAX_BODY_BYTES * 2)
    response = client.post(
        "/api/sync/negotiate",
        json={"saves": [], "padding": padding},
        headers=_auth(viewer_access_token),
    )

    assert response.status_code != status.HTTP_413_CONTENT_TOO_LARGE
