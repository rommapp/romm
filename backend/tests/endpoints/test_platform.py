from unittest.mock import patch

import pytest
from fastapi import status

from handler.database import db_rom_handler
from models.platform import CUSTOM_NAME_MAX_LENGTH, DESCRIPTION_MAX_LENGTH


def test_get_platforms(client, access_token, platform):
    response = client.get("/api/platforms")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED

    response = client.get(
        "/api/platforms", headers={"Authorization": f"Bearer {access_token}"}
    )
    assert response.status_code == status.HTTP_200_OK

    platforms = response.json()
    assert len(platforms) == 1


def test_get_platforms_with_invalid_bearer_token(client):
    response = client.get("/api/platforms", headers={"Authorization": "Bearer bogus"})
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_get_filesystem_platforms(client, access_token, platform):
    with patch(
        "utils.platforms.fs_platform_handler.get_platforms"
    ) as mock_get_platforms:
        # A folder already backed by a database row is excluded; a brand-new
        # folder with no database row is returned as an id -1 / 0-rom entry.
        mock_get_platforms.return_value = [platform.fs_slug, "segacd"]

        response = client.get("/api/platforms/filesystem")
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

        response = client.get(
            "/api/platforms/filesystem",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK

    platforms = response.json()
    fs_slugs = [p["fs_slug"] for p in platforms]
    assert platform.fs_slug not in fs_slugs
    assert "segacd" in fs_slugs

    segacd = next(p for p in platforms if p["fs_slug"] == "segacd")
    assert segacd["id"] == -1
    assert segacd["rom_count"] == 0


def test_supported_platforms_include_doom(client, access_token):
    # Doom boots in EmulatorJS, so its folder has to be bindable in the picker,
    # which is built from UniversalPlatformSlug rather than from the core map.
    response = client.get(
        "/api/platforms/supported",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    slugs = {p["slug"] for p in response.json()}
    assert "doom" in slugs


def test_update_platform_custom_name(client, access_token, platform):
    # The body is an embedded key, not a bare scalar; sending {"custom_name": ...}
    # must be accepted (regression against the single-body-param 422).
    response = client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"custom_name": "My Custom Name"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["custom_name"] == "My Custom Name"


@pytest.mark.parametrize(
    ("body", "clears"),
    [({"custom_name": "Renamed"}, True), ({"description": "Notes"}, False)],
)
def test_renaming_a_platform_clears_the_cached_groups(
    client, access_token, platform, body, clears
):
    with patch.object(db_rom_handler, "invalidate_filter_values_cache") as clear:
        response = client.put(
            f"/api/platforms/{platform.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            json=body,
        )

    assert response.status_code == status.HTTP_200_OK
    assert clear.called is clears


def test_get_platform_description_defaults_to_empty(client, access_token, platform):
    response = client.get(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["description"] == ""


def test_update_platform_description(client, access_token, platform):
    response = client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={
            "description": "Contains all Aftermarket, Beta, Demo, Proto, Unl, etc. roms"
        },
    )
    assert response.status_code == status.HTTP_200_OK
    assert (
        response.json()["description"]
        == "Contains all Aftermarket, Beta, Demo, Proto, Unl, etc. roms"
    )


def test_update_platform_description_and_custom_name_together(
    client, access_token, platform
):
    response = client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={
            "custom_name": "Sega - Genesis/ Mega Drive (Unofficial)",
            "description": "Aftermarket and unlicensed titles only",
        },
    )
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["custom_name"] == "Sega - Genesis/ Mega Drive (Unofficial)"
    assert body["description"] == "Aftermarket and unlicensed titles only"


def test_update_platform_omitted_description_is_preserved(
    client, access_token, platform
):
    # An omitted field must not blank the stored value; the endpoint patches
    # only what the caller sent.
    client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"description": "Keep me"},
    )

    response = client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"custom_name": "Renamed"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["description"] == "Keep me"


def test_update_platform_description_can_be_cleared(client, access_token, platform):
    client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"description": "Temporary"},
    )

    response = client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"description": ""},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["description"] == ""


def test_update_platform_oversized_description_is_rejected(
    client, access_token, platform
):
    # Without a bound the oversized value reaches the database and surfaces as
    # an unhandled DataError (500); it must be a validation error instead.
    response = client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"description": "A" * (DESCRIPTION_MAX_LENGTH + 1)},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_update_platform_oversized_custom_name_is_rejected(
    client, access_token, platform
):
    response = client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"custom_name": "A" * (CUSTOM_NAME_MAX_LENGTH + 1)},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_update_platform_description_at_max_length_is_accepted(
    client, access_token, platform
):
    response = client.put(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"description": "A" * DESCRIPTION_MAX_LENGTH},
    )
    assert response.status_code == status.HTTP_200_OK
    assert len(response.json()["description"]) == DESCRIPTION_MAX_LENGTH


def test_update_platform_description_requires_write_scope(client, platform):
    response = client.put(
        f"/api/platforms/{platform.id}",
        json={"description": "Nope"},
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_firmware_count_matches_the_rows_it_ships(
    client, access_token, platform, firmware, missing_firmware
):
    """`firmware_count` means the same as `rom_count`: every row, missing
    ones included. Deciding what counts as usable BIOS is the caller's job,
    and the rows ship alongside the count so it can."""
    response = client.get(
        f"/api/platforms/{platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["firmware_count"] == 2
    assert len(body["firmware"]) == 2
    assert sum(1 for f in body["firmware"] if f["missing_from_fs"]) == 1
