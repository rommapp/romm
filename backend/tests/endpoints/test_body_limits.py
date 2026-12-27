import json

import pytest
from fastapi import status

from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_collection_handler
from handler.middleware.upload_size_middleware import (
    MAX_ANONYMOUS_BODY_BYTES,
    MAX_BODY_BYTES,
)
from models.collection import Collection
from utils.forms import MAX_FORM_TEXT_BYTES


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


@pytest.mark.parametrize(
    ("method", "path", "field"),
    [
        ("POST", "/api/snapshots", "manifest"),
        ("POST", "/api/collections", "description"),
        ("PUT", "/api/collections/{collection}", "rom_ids"),
        ("PUT", "/api/roms/{rom}", "raw_igdb_metadata"),
        ("PUT", "/api/users/{user}", "ui_settings"),
    ],
)
@pytest.mark.parametrize("as_multipart", [True, False])
def test_a_text_field_of_an_upload_route_is_held_to_the_json_limit(
    client, admin_user, access_token, rom, method, path, field, as_multipart
):
    collection = db_collection_handler.add_collection(
        Collection(name="Shelf", user_id=admin_user.id),
        visibility=UNRESTRICTED,
    )
    response = client.request(
        method,
        path.format(collection=collection.id, rom=rom.id, user=admin_user.id),
        data={field: "[" + " " * MAX_BODY_BYTES + "]"},
        # A file, even an empty one, makes the client send multipart.
        files={"unused": ("", b"")} if as_multipart else None,
        headers=_auth(access_token),
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "exceeded maximum size" in response.text


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/snapshots"),
        ("POST", "/api/saves?rom_id={rom}"),
        ("POST", "/api/states?rom_id={rom}"),
        ("POST", "/api/firmware?platform_id=1"),
        ("POST", "/api/collections"),
        ("PUT", "/api/roms/{rom}"),
        ("PUT", "/api/users/{user}"),
    ],
)
def test_the_text_of_an_upload_is_bounded_in_total(
    client, admin_user, access_token, rom, method, path
):
    part = "x" * (MAX_FORM_TEXT_BYTES // 4)
    response = client.request(
        method,
        path.format(rom=rom.id, user=admin_user.id),
        data={f"field{i}": part for i in range(5)},
        files={"unused": ("", b"")},
        headers=_auth(access_token),
    )

    assert response.status_code == status.HTTP_413_CONTENT_TOO_LARGE


def test_a_rom_edit_with_much_metadata_fits(client, access_token, rom):
    metadata = json.dumps({"summary": "x" * (MAX_BODY_BYTES // 2)})
    fields = ("raw_igdb_metadata", "raw_moby_metadata", "raw_ss_metadata")
    response = client.put(
        f"/api/roms/{rom.id}",
        data=dict.fromkeys(fields, metadata),
        files={"unused": ("", b"")},
        headers=_auth(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
