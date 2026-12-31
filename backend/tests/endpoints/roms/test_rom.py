import json
import re
from base64 import b64decode
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import pytest
from fastapi import FastAPI, status
from fastapi.testclient import TestClient
from httpx2 import Response
from pytest_mock import MockerFixture
from sqlalchemy.exc import IntegrityError
from tests.auth_helpers import bearer, hide
from tests.factories import make_platform, make_rom
from tests.utils.test_images import png_header_bytes

from config.config_manager import MetadataMediaType
from endpoints.responses.rom import PROVIDER_METADATA_FIELDS
from exceptions.fs_exceptions import RomAlreadyExistsException
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_collection_handler, db_rom_handler
from handler.database.roms.rom_filters import RomFiltersDict
from handler.filesystem import fs_rom_handler
from handler.filesystem.resources_handler import FSResourcesHandler
from handler.filesystem.roms_handler import FSRomsHandler
from handler.metadata.arcadedb_handler import ArcadeDBHandler, ArcadeDBRom
from handler.metadata.csdb_handler import CsdbHandler
from handler.metadata.demozoo_handler import DemozooHandler
from handler.metadata.flashpoint_handler import FlashpointHandler, FlashpointRom
from handler.metadata.hltb_handler import HLTBHandler, HLTBRom
from handler.metadata.ifdb_handler import IfdbHandler, IfdbRom
from handler.metadata.igdb_handler import IGDBHandler, IGDBRom
from handler.metadata.launchbox_handler.handler import LaunchboxHandler
from handler.metadata.launchbox_handler.types import LaunchboxRom
from handler.metadata.moby_handler import MobyGamesHandler, MobyGamesRom
from handler.metadata.pouet_handler import PouetHandler
from handler.metadata.ra_handler import RAGameRom, RAHandler
from handler.metadata.sgdb_handler import SGDBBaseHandler
from handler.metadata.ss_handler import (
    ScreenScraperExhaustedError,
    SSHandler,
    SSRom,
)
from handler.metadata.steam_handler import SteamHandler, SteamRom
from models.collection import Collection, SmartCollection
from models.permission import PermEntity
from models.platform import Platform
from models.rom import (
    ARCADEDB_ID_MAX_LENGTH,
    PINNED_MEDIA_KEY_MAX_LENGTH,
    PINNED_MEDIA_MAX_ITEMS,
    Rom,
    RomFile,
    RomFileCategory,
    compute_name_sort_key,
)
from models.user import User
from utils.validation import ValidationError

MOCK_IGDB_ID = 11111
MOCK_MOBY_ID = 22222
MOCK_SS_ID = 33333
MOCK_RA_ID = 44444
MOCK_LAUNCHBOX_ID = 55555
MOCK_FLASHPOINT_ID = 66666
MOCK_HLTB_ID = 77777
MOCK_SGDB_ID = 88888
MOCK_HASHEOUS_ID = 99999
MOCK_STEAM_ID = 101010


def test_get_rom(client: TestClient, access_token: str, rom: Rom):
    response = client.get(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["id"] == rom.id


def test_get_rom_lists_no_download_formats_by_default(
    client: TestClient, access_token: str, rom: Rom
):
    response = client.get(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.json()["download_formats"] == []


def test_get_rom_lists_the_download_formats_offered(
    client: TestClient, access_token: str, rom: Rom, rom_file: RomFile
):
    with patch(
        "endpoints.responses.rom.offered_download_formats", return_value=["iso"]
    ) as offered:
        response = client.get(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.json()["download_formats"] == ["iso"]
    platform_slug, files, _request = offered.call_args.args
    assert platform_slug == rom.platform_slug
    assert [f.id for f in files] == [rom_file.id]


def test_get_rom_simple(client: TestClient, access_token: str, rom: Rom):
    response = client.get(
        f"/api/roms/{rom.id}/simple",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["id"] == rom.id
    # SimpleRomSchema stays lightweight: none of the detail-only arrays are
    # present, so the endpoint must not eager-load them.
    assert "user_saves" not in body
    assert "download_formats" not in body
    assert "user_states" not in body
    assert "user_screenshots" not in body
    assert "user_collections" not in body
    assert "all_user_notes" not in body


def test_get_rom_simple_missing_returns_404(client: TestClient, access_token: str):
    response = client.get(
        "/api/roms/999999/simple",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def _user_collections_by_name(body: dict[str, Any]) -> dict[str, Any]:
    return {c["name"]: c for c in body["user_collections"]}


def test_get_rom_lists_standard_and_smart_collections(
    client: TestClient, access_token: str, admin_user: User, rom: Rom
):
    """The detail response lists both standard and smart collections the ROM
    belongs to, tagging smart ones with `is_smart` (issue #3934)."""
    standard = db_collection_handler.add_collection(
        Collection(name="My Standard", description="", user_id=admin_user.id),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        standard.id, [rom.id], visibility=UNRESTRICTED
    )

    smart = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="My Smart",
            description="",
            user_id=admin_user.id,
            rom_ids=[rom.id],
            filter_criteria={},
        )
    )

    response = client.get(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    collections = _user_collections_by_name(response.json())
    assert set(collections) == {"My Standard", "My Smart"}
    assert collections["My Standard"]["id"] == standard.id
    assert collections["My Standard"]["is_smart"] is False
    assert collections["My Smart"]["id"] == smart.id
    assert collections["My Smart"]["is_smart"] is True


def test_get_rom_omits_smart_collection_without_rom(
    client: TestClient, access_token: str, admin_user: User, rom: Rom
):
    """A smart collection whose membership doesn't include the ROM is not listed."""
    db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Unrelated Smart",
            description="",
            user_id=admin_user.id,
            rom_ids=[rom.id + 999],
            filter_criteria={},
        )
    )

    response = client.get(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    assert "Unrelated Smart" not in _user_collections_by_name(response.json())


def test_get_rom_omits_other_users_private_smart_collection(
    client: TestClient, access_token: str, viewer_user: User, rom: Rom
):
    """A private smart collection owned by another user is hidden even when it
    contains the ROM."""
    db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Private Smart",
            description="",
            user_id=viewer_user.id,
            is_public=False,
            rom_ids=[rom.id],
            filter_criteria={},
        )
    )

    response = client.get(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    assert "Private Smart" not in _user_collections_by_name(response.json())


def test_get_rom_lists_public_smart_collection_from_other_user(
    client: TestClient, access_token: str, viewer_user: User, rom: Rom
):
    """A public smart collection owned by another user is listed when it contains
    the ROM."""
    smart = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Public Smart",
            description="",
            user_id=viewer_user.id,
            is_public=True,
            rom_ids=[rom.id],
            filter_criteria={},
        )
    )

    response = client.get(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    collections = _user_collections_by_name(response.json())
    assert "Public Smart" in collections
    assert collections["Public Smart"]["id"] == smart.id
    assert collections["Public Smart"]["is_smart"] is True


def test_download_multi_file_rom_content(
    client: TestClient, access_token: str, multi_file_rom: Rom
):
    """Downloading a multi-file (game folder) ROM must not 500.

    The download endpoint builds each manifest entry's name from
    `file.rom.full_path` after the handler session has closed; a missing
    `RomFile.rom` back-reference previously raised `DetachedInstanceError`.
    """
    response = client.get(
        f"/api/roms/{multi_file_rom.id}/content/{multi_file_rom.fs_name}",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    # mod_zip manifest: one line per file, plus a generated .m3u playlist.
    assert response.headers["X-Archive-Files"] == "zip"
    body = response.text
    assert "disc1.bin" in body
    assert "disc2.bin" in body
    assert f"{multi_file_rom.fs_name}.m3u" in body


def test_download_selected_files_generates_playlist_beside_a_variant_one(
    client: TestClient, access_token: str, multi_file_rom: Rom
):
    """A translation's .m3u does not list the base discs, so the base set gets its own."""
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=multi_file_rom.id,
            file_name="Game (T-Es).m3u",
            file_path=f"{multi_file_rom.fs_path}/{multi_file_rom.fs_name}/translations",
            file_size_bytes=1,
            category=RomFileCategory.TRANSLATION,
        )
    )
    base_ids = ",".join(str(f.id) for f in multi_file_rom.files)

    response = client.get(
        f"/api/roms/{multi_file_rom.id}/content/{multi_file_rom.fs_name}",
        params={"file_ids": base_ids},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.text
    assert "Game (T-Es).m3u" not in body
    assert f"{multi_file_rom.fs_name}.m3u" in body


def _add_manual(rom: Rom, file_name: str) -> RomFile:
    return db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name=file_name,
            file_path=f"{rom.fs_path}/{rom.fs_name}/manuals",
            file_size_bytes=1,
            category=RomFileCategory.MANUAL,
        )
    )


def _generated_playlist(body: str) -> str | None:
    match = re.search(r"/decode\?value=(\S+) ", body)
    return b64decode(unquote(match.group(1))).decode() if match else None


def test_download_selected_media_carries_no_playlist(
    client: TestClient, access_token: str, multi_file_rom: Rom
):
    manuals = [
        _add_manual(multi_file_rom, "Manual.pdf"),
        _add_manual(multi_file_rom, "Guide.pdf"),
    ]

    response = client.get(
        f"/api/roms/{multi_file_rom.id}/content/{multi_file_rom.fs_name}",
        params={"file_ids": ",".join(str(f.id) for f in manuals)},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert ".m3u" not in response.text


def test_download_selected_disc_and_manual_lists_only_the_disc(
    client: TestClient, access_token: str, multi_file_rom: Rom
):
    manual = _add_manual(multi_file_rom, "Manual.pdf")
    disc = next(f for f in multi_file_rom.files if f.file_name == "disc1.bin")

    response = client.get(
        f"/api/roms/{multi_file_rom.id}/content/{multi_file_rom.fs_name}",
        params={"file_ids": f"{disc.id},{manual.id}"},
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    playlist = _generated_playlist(response.text)
    assert playlist is not None
    assert "disc1.bin" in playlist
    assert "Manual.pdf" not in playlist


def test_download_roms_by_platform(
    client: TestClient,
    access_token: str,
    platform: Platform,
    rom_file: RomFile,
):
    """The `platform_id` selector expands server-side to every ROM in the
    platform, so no ID list rides in the URL."""
    response = client.get(
        f"/api/roms/download?platform_id={platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["X-Archive-Files"] == "zip"
    assert rom_file.file_name in response.text


def test_download_roms_by_platform_skips_roms_without_a_file(
    client: TestClient,
    access_token: str,
    platform: Platform,
    rom_file: RomFile,
):
    """A physical game has no files to zip, so it must not swell the archive's
    ROM count (and therefore its generated name)."""
    make_rom(
        platform,
        "Physical Game",
        fs_extension="",
        fs_path=f"{platform.slug}/roms/.physical",
        fs_size_bytes=0,
        is_physical=True,
    )

    response = client.get(
        f"/api/roms/download?platform_id={platform.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert "1 ROMs" in unquote(response.headers["Content-Disposition"])
    assert rom_file.file_name in response.text


def test_download_roms_by_collection(
    client: TestClient,
    access_token: str,
    admin_user: User,
    rom_file: RomFile,
):
    """The `collection_id` selector expands to the collection's ROMs."""
    collection = db_collection_handler.add_collection(
        Collection(
            name="Download Test",
            description="",
            is_public=False,
            is_favorite=False,
            user_id=admin_user.id,
        ),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        collection.id, [rom_file.rom_id], visibility=UNRESTRICTED
    )

    response = client.get(
        f"/api/roms/download?collection_id={collection.id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.headers["X-Archive-Files"] == "zip"
    assert rom_file.file_name in response.text


def test_download_roms_without_selector_is_bad_request(
    client: TestClient, access_token: str
):
    """Neither an ID list nor a platform/collection selector -> 400."""
    response = client.get(
        "/api/roms/download",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_get_all_roms(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()

    assert body["total"] == 1
    assert body["limit"] == 50
    assert body["offset"] == 0

    items = body["items"]
    assert len(items) == 1
    assert items[0]["id"] == rom.id
    assert items[0]["files"] == []
    assert items[0]["sibling_roms"] == []


def test_get_roms_without_rom_id_index(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={
            "platform_id": platform.id,
            "limit": 15,
            "with_rom_id_index": False,
        },
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()

    # The page and total stay correct, but the full id index is not built.
    assert body["total"] == 1
    assert body["rom_id_index"] == []

    items = body["items"]
    assert len(items) == 1
    assert items[0]["id"] == rom.id


def test_get_roms_without_total(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    params = {
        "platform_id": platform.id,
        "limit": 15,
        "with_rom_id_index": False,
    }

    with patch.object(
        db_rom_handler, "get_rom_count", wraps=db_rom_handler.get_rom_count
    ) as get_rom_count:
        response = client.get(
            "/api/roms",
            headers={"Authorization": f"Bearer {access_token}"},
            params={**params, "with_total": False},
        )
        assert response.status_code == status.HTTP_200_OK

        # The point of the opt-out: no second scan of the filtered set.
        get_rom_count.assert_not_called()

        body = response.json()
        assert body["total"] is None

        items = body["items"]
        assert len(items) == 1
        assert items[0]["id"] == rom.id

        # Control: the count still runs for callers that ask for it.
        response = client.get(
            "/api/roms",
            headers={"Authorization": f"Bearer {access_token}"},
            params=params,
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["total"] == 1
        get_rom_count.assert_called_once()


@pytest.mark.parametrize("with_total", [True, False])
def test_get_grouped_roms_without_the_index_regroups_once(
    client: TestClient, access_token: str, rom: Rom, with_total: bool
):
    with patch.object(
        db_rom_handler, "get_rom_count", wraps=db_rom_handler.get_rom_count
    ) as get_rom_count:
        response = client.get(
            "/api/roms",
            headers={"Authorization": f"Bearer {access_token}"},
            params={
                "group_by_meta_id": True,
                "order_by": "created_at",
                "with_rom_id_index": False,
                "with_total": with_total,
            },
        )

    assert response.status_code == status.HTTP_200_OK
    get_rom_count.assert_not_called()

    body = response.json()
    assert [item["id"] for item in body["items"]] == [rom.id]
    assert body["total"] == (1 if with_total else None)
    assert body["rom_id_index"] == []
    assert list(body["char_index"].values()) == [0]


def test_get_roms_keeps_total_from_the_rom_id_index(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    # The index already carries the count, so opting out of the separate
    # count query costs the caller nothing there.
    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "with_total": False},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["total"] == 1
    assert body["rom_id_index"] == [rom.id]


def test_get_roms_without_provider_metadata(
    client: TestClient, access_token: str, platform: Platform
) -> None:
    make_rom(
        platform,
        "test_rom",
        igdb_metadata={"alternative_names": ["Test Rom Alt"]},
        ra_metadata={"achievements": [], "hash_match": True},
        manual_metadata={"genres": ["Puzzle"]},
    )
    headers = {"Authorization": f"Bearer {access_token}"}
    params = {"platform_id": platform.id}

    (item,) = client.get(
        "/api/roms", headers=headers, params={**params, "with_provider_metadata": False}
    ).json()["items"]
    assert all(item[field] is None for field in PROVIDER_METADATA_FIELDS)
    assert item["manual_metadata"] == {"genres": ["Puzzle"]}
    assert item["alternative_names"] == ["Test Rom Alt"]

    (default,) = client.get("/api/roms", headers=headers, params=params).json()["items"]
    assert default["igdb_metadata"] and default["merged_ra_metadata"]


def test_get_rom_serves_the_ra_player_count(
    client: TestClient, access_token: str, platform: Platform
) -> None:
    # A client divides an achievement's num_awarded by it for the unlock rate.
    rom = make_rom(
        platform,
        "ra_rom",
        ra_metadata={"achievements": [], "num_distinct_players": 1234},
    )

    response = client.get(
        f"/api/roms/{rom.id}", headers={"Authorization": f"Bearer {access_token}"}
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["merged_ra_metadata"]["num_distinct_players"] == 1234


def test_get_rom_serves_a_gog_logo_that_failed_to_download(
    client: TestClient, access_token: str, platform: Platform
) -> None:
    # A failed download leaves the logo path None.
    rom = make_rom(
        platform, "gog_rom", gog_id=1207658934, gog_metadata={"logo_path": None}
    )

    response = client.get(
        f"/api/roms/{rom.id}", headers={"Authorization": f"Bearer {access_token}"}
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["gog_metadata"]["logo_path"] is None


def test_get_roms_sorted_by_user_field_keeps_all_roms(
    client: TestClient,
    access_token: str,
    admin_user: User,
    rom: Rom,
    platform: Platform,
):
    rom_user = db_rom_handler.get_rom_user(rom.id, admin_user.id)
    assert rom_user is not None
    db_rom_handler.update_rom_user(
        rom_user.id, {"last_played": datetime(2024, 1, 1, tzinfo=timezone.utc)}
    )
    never_played = make_rom(platform, "never_played")

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={
            "platform_ids": [platform.id],
            "order_by": "last_played",
            "order_dir": "asc",
        },
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["total"] == 2
    assert [item["id"] for item in body["items"]] == [rom.id, never_played.id]


def test_get_roms_filter_by_platforms_logic(
    client: TestClient,
    access_token: str,
    rom: Rom,
    platform: Platform,
    other_platform: Platform,
):
    other_rom = make_rom(other_platform, "other_rom", fs_extension="gba")
    headers = {"Authorization": f"Bearer {access_token}"}

    response = client.get(
        "/api/roms",
        headers=headers,
        params={"platform_ids": [platform.id], "platforms_logic": "none"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert {item["id"] for item in response.json()["items"]} == {other_rom.id}

    response = client.get(
        "/api/roms",
        headers=headers,
        params={
            "platform_ids": [platform.id, other_platform.id],
            "platforms_logic": "none",
        },
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["items"] == []

    response = client.get(
        "/api/roms",
        headers=headers,
        params={"platform_ids": [platform.id], "platforms_logic": "all"},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_get_roms_rejects_an_unknown_statuses_logic(
    client: TestClient, access_token: str
):
    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"statuses": ["finished"], "statuses_logic": "NONE"},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_get_roms_filter_by_metadata_providers(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    rom_igdb = make_rom(
        platform,
        "rom_igdb",
        igdb_id=MOCK_IGDB_ID,
    )

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "metadata_providers": ["igdb"]},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert {item["id"] for item in body["items"]} == {rom_igdb.id}

    # "none" logic returns the ROMs not matched to the selected provider.
    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={
            "platform_id": platform.id,
            "metadata_providers": ["igdb"],
            "metadata_providers_logic": "none",
        },
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert {item["id"] for item in body["items"]} == {rom.id}


def test_get_roms_filter_by_hltb_main_story(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    """`rom` carries no HowLongToBeat time, so a length range must drop it."""
    ten_hours = 10 * 3600
    rom_ten_hours = make_rom(
        platform,
        "rom_ten_hours",
        hltb_metadata={"main_story": ten_hours},
    )

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "hltb_main_story_max": ten_hours},
    )
    assert response.status_code == status.HTTP_200_OK
    assert {item["id"] for item in response.json()["items"]} == {rom_ten_hours.id}

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "hltb_main_story_min": ten_hours + 1},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["items"] == []


def test_get_roms_rejects_a_negative_hltb_main_story_bound(
    client: TestClient, access_token: str, platform: Platform
):
    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "hltb_main_story_min": -1},
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_get_roms_filter_by_release_year_rating_and_game_mode(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    """`rom` carries none of the three values, so each filter must drop it."""
    match = make_rom(
        platform,
        "match",
        manual_metadata={
            "first_release_date": 662688000000,  # 1991-01-01
            "game_modes": ["Co-operative"],
        },
        igdb_metadata={"total_rating": "85"},
    )

    for params in (
        {"release_year_min": 1991, "release_year_max": 1991},
        {"average_rating_min": 84.5},
        {"game_modes": ["Co-operative", "Split screen"], "game_modes_logic": "any"},
    ):
        response = client.get(
            "/api/roms",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"platform_ids": [platform.id], **params},
        )
        assert response.status_code == status.HTTP_200_OK
        assert {item["id"] for item in response.json()["items"]} == {match.id}


@pytest.mark.parametrize(
    "params",
    [
        {"release_year_min": 0},
        {"release_year_max": 10000},
        {"average_rating_min": -1},
        {"average_rating_min": 100.5},
        {"average_rating_max": 101},
        {"average_rating_max": "nan"},
    ],
)
def test_get_roms_rejects_an_impossible_range_bound(
    client: TestClient, access_token: str, params: dict[str, int | str]
):
    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params=params,
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_get_roms_filter_by_duplicate(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    """The gallery's "Versions" filter, which reads `sibling_roms`.

    `rom_japan` and `rom_korea` share nothing directly, only a key with `rom_usa`.
    """
    siblings = [
        make_rom(platform, "rom_usa", igdb_id=MOCK_IGDB_ID, ss_id=MOCK_SS_ID),
        make_rom(platform, "rom_japan", igdb_id=MOCK_IGDB_ID),
        make_rom(platform, "rom_korea", ss_id=MOCK_SS_ID),
    ]

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "duplicate": True},
    )
    assert response.status_code == status.HTTP_200_OK
    assert {item["id"] for item in response.json()["items"]} == {
        sibling.id for sibling in siblings
    }

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "duplicate": False},
    )
    assert response.status_code == status.HTTP_200_OK
    assert {item["id"] for item in response.json()["items"]} == {rom.id}


def test_get_rom_sibling_matched_by_two_providers_appears_once(
    client: TestClient, access_token: str, platform: Platform
):
    """A pair matched by two providers is still listed once."""
    roms = [
        make_rom(platform, name, igdb_id=MOCK_IGDB_ID, ss_id=MOCK_SS_ID)
        for name in ("twin_usa", "twin_japan")
    ]

    response = client.get(
        f"/api/roms/{roms[0].id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert [s["id"] for s in response.json()["sibling_roms"]] == [roms[1].id]

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id},
    )
    assert response.status_code == status.HTTP_200_OK
    items = {item["id"]: item for item in response.json()["items"]}
    assert [s["id"] for s in items[roms[0].id]["sibling_roms"]] == [roms[1].id]
    assert [s["id"] for s in items[roms[1].id]["sibling_roms"]] == [roms[0].id]


def test_get_roms_filter_by_tags(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    rom_proto = make_rom(
        platform,
        "rom_proto",
        tags=["Proto"],
    )

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "tags": ["Proto"]},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert {item["id"] for item in body["items"]} == {rom_proto.id}

    filter_values = _get_filter_values(client, access_token, platform_ids=platform.id)
    assert "Proto" in filter_values["tags"]

    # "none" logic returns the ROMs not carrying the selected tag.
    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={
            "platform_id": platform.id,
            "tags": ["Proto"],
            "tags_logic": "none",
        },
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert {item["id"] for item in body["items"]} == {rom.id}


def _get_filter_values(
    client: TestClient, access_token: str, **params: Any
) -> dict[str, Any]:
    response = client.get(
        "/api/roms/filter-values",
        headers={"Authorization": f"Bearer {access_token}"},
        params=params,
    )
    assert response.status_code == status.HTTP_200_OK
    return cast(dict[str, Any], response.json())


def test_get_roms_filter_by_release_types(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    hack = make_rom(platform, "rom_hack", tags=["Hack"])

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "release_types": ["hack"]},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert {item["id"] for item in body["items"]} == {hack.id}

    filter_values = _get_filter_values(client, access_token, platform_ids=platform.id)
    assert filter_values["release_types"] == ["hack"]

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={
            "platform_id": platform.id,
            "release_types": ["hack"],
            "release_types_logic": "none",
        },
    )
    assert response.status_code == status.HTTP_200_OK
    assert {item["id"] for item in response.json()["items"]} == {rom.id}


def assert_filter_values_are_lists(filter_values: dict[str, object]) -> None:
    assert filter_values.keys() == RomFiltersDict.__annotations__.keys()
    assert all(isinstance(value, list) for value in filter_values.values())


def test_get_roms_omits_filter_values(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
) -> None:
    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id},
    )
    assert response.status_code == status.HTTP_200_OK
    assert "filter_values" not in response.json()


def test_get_filter_values_are_never_null(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
) -> None:
    # `rom` carries no metadata, so every facet column is null.
    filter_values = _get_filter_values(client, access_token, platform_ids=platform.id)
    assert_filter_values_are_lists(filter_values)
    assert filter_values["genres"] == []
    assert filter_values["platforms"] == [platform.id]


def test_get_filter_values_follow_the_scope_and_ignore_other_filters(
    client: TestClient,
    access_token: str,
    rom: Rom,
    platform: Platform,
    other_platform: Platform,
) -> None:
    db_rom_handler.update_rom(rom.id, {"igdb_metadata": {"genres": ["RPG"]}})
    make_rom(other_platform, "other_rom", igdb_metadata={"genres": ["Shooter"]})

    def genres(**params: Any) -> list[str]:
        values: list[str] = _get_filter_values(client, access_token, **params)["genres"]
        return values

    assert genres() == ["RPG", "Shooter"]
    assert genres(platform_ids=platform.id) == ["RPG"]
    assert genres(platform_ids=platform.id, platforms_logic="none") == ["Shooter"]
    # The dropdowns keep offering what the applied filters would narrow away.
    assert genres(platform_ids=platform.id, genres="Shooter", missing=True) == ["RPG"]


def test_get_filter_values_omit_values_of_hidden_roms(
    client: TestClient,
    viewer_access_token: str,
    viewer_user: User,
    rom: Rom,
    platform: Platform,
) -> None:
    db_rom_handler.update_rom(rom.id, {"igdb_metadata": {"genres": ["Secret"]}})

    def genres() -> list[str]:
        values: list[str] = _get_filter_values(
            client, viewer_access_token, platform_ids=platform.id
        )["genres"]
        return values

    assert genres() == ["Secret"]

    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    assert genres() == []


def test_get_filter_values_drop_a_rom_hidden_after_the_unscoped_lists_are_cached(
    client: TestClient,
    access_token: str,
    viewer_access_token: str,
    viewer_user: User,
    rom: Rom,
) -> None:
    db_rom_handler.update_rom(rom.id, {"igdb_metadata": {"genres": ["Secret"]}})
    assert _get_filter_values(client, viewer_access_token)["genres"] == ["Secret"]

    hidden = client.post(
        "/api/permissions/hidden",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"entity": "roms", "entity_id": rom.id, "user_id": viewer_user.id},
    )
    assert hidden.status_code == status.HTTP_200_OK

    assert _get_filter_values(client, viewer_access_token)["genres"] == []


def test_get_filter_values_ignore_another_users_private_collections(
    client: TestClient,
    access_token: str,
    viewer_access_token: str,
    admin_user: User,
    rom: Rom,
) -> None:
    db_rom_handler.update_rom(rom.id, {"igdb_metadata": {"genres": ["Secret"]}})
    collection = db_collection_handler.add_collection(
        Collection(name="Private", description="", user_id=admin_user.id),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        collection.id, [rom.id], visibility=UNRESTRICTED
    )
    smart = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="Private Smart",
            description="",
            user_id=admin_user.id,
            rom_ids=[rom.id],
            filter_criteria={},
        )
    )

    for scope in ({"collection_id": collection.id}, {"smart_collection_id": smart.id}):
        owner_values = _get_filter_values(client, access_token, **scope)
        assert owner_values["genres"] == ["Secret"]
        viewer_values = _get_filter_values(client, viewer_access_token, **scope)
        assert viewer_values["genres"] == []


def test_get_roms_reads_names_from_metadata_objects(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
) -> None:
    db_rom_handler.update_rom(
        rom.id,
        {"igdb_metadata": {"genres": [{"id": 12, "name": "RPG"}, " Action "]}},
    )

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["items"][0]["igdb_metadata"]["genres"] == ["RPG", "Action"]
    assert body["items"][0]["metadatum"]["genres"] == ["Action", "RPG"]

    filter_values = _get_filter_values(client, access_token, platform_ids=platform.id)
    assert filter_values["genres"] == ["Action", "RPG"]


def test_get_rom_filters_are_never_null(
    client: TestClient, access_token: str, rom: Rom
) -> None:
    response = client.get(
        "/api/roms/filters",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert_filter_values_are_lists(response.json())


def test_get_all_roms_with_files(
    client: TestClient, access_token: str, rom: Rom, platform: Platform
):
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="test_rom.zip",
            file_path=f"{platform.slug}/roms",
            file_size_bytes=1024,
            last_modified=1700000000.0,
        )
    )

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"platform_id": platform.id, "with_files": True},
    )
    assert response.status_code == status.HTTP_200_OK

    item = response.json()["items"][0]
    assert item["id"] == rom.id
    assert len(item["files"]) == 1
    assert item["files"][0]["file_name"] == "test_rom.zip"
    # with_files alone must not pull in sibling_roms
    assert item["sibling_roms"] == []


def test_get_rom_content_requires_auth(client: TestClient, rom: Rom, rom_file):
    response = client.get(f"/api/roms/{rom.id}/content/test_rom.zip")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_get_rom_content_single_file(
    client: TestClient, access_token: str, rom: Rom, rom_file
):
    response = client.get(
        f"/api/roms/{rom.id}/content/test_rom.zip",
        headers={"Authorization": f"Bearer {access_token}"},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_200_OK
    # Single-file roms are proxied through nginx via X-Accel-Redirect.
    assert "X-Accel-Redirect" in response.headers


def test_get_rom_content_single_file_missing_on_disk_returns_404(
    client: TestClient, access_token: str, rom: Rom, rom_file, mocker
):
    # In DEV_MODE the endpoint serves the file directly. If the file is gone
    # from disk (e.g. a renamed/moved ROM whose old entry is now missing), it
    # must return a clean 404 instead of raising a RuntimeError from
    # FileResponse when starlette fails to stat the path.
    mocker.patch("endpoints.roms.DEV_MODE", True)
    response = client.get(
        f"/api/roms/{rom.id}/content/test_rom.zip",
        headers={"Authorization": f"Bearer {access_token}"},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_get_rom_content_valid_file_id(
    client: TestClient, access_token: str, rom: Rom, rom_file
):
    response = client.get(
        f"/api/roms/{rom.id}/content/test_rom.zip",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"file_ids": str(rom_file.id)},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_200_OK
    assert "X-Accel-Redirect" in response.headers


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_get_rom_content_refuses_file_ids_that_are_not_integers(
    client: TestClient, access_token: str, rom: Rom, rom_file, method: str
):
    response = client.request(
        method,
        f"/api/roms/{rom.id}/content/test_rom.zip",
        headers=bearer(access_token),
        params={"file_ids": f"{rom_file.id},x"},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_get_rom_content_stale_file_id_returns_404(
    client: TestClient, access_token: str, rom: Rom, rom_file
):
    # Regression test for #3470: a remembered file id that no longer exists
    # (e.g. after a rename gave the file a new id) must return a clean 404
    # instead of an empty-.m3u ZIP that nginx aborts as a 0-byte response.
    stale_file_id = rom_file.id + 999
    response = client.get(
        f"/api/roms/{rom.id}/content/test_rom.zip",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"file_ids": str(stale_file_id)},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_get_rom_content_missing_rom_returns_404(client: TestClient, access_token: str):
    response = client.get(
        "/api/roms/999999/content/missing.zip",
        headers={"Authorization": f"Bearer {access_token}"},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_get_romfile_content_visible_rom(
    client: TestClient, viewer_access_token: str, rom: Rom, rom_file
):
    # Baseline: a rom the viewer can see is downloadable by direct RomFile.id.
    response = client.get(
        f"/api/roms/{rom_file.id}/files/content/whatever.bin",
        headers={"Authorization": f"Bearer {viewer_access_token}"},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_200_OK
    assert "X-Accel-Redirect" in response.headers


def test_get_romfile_content_hidden_rom_returns_404(
    client: TestClient, viewer_access_token: str, viewer_user, rom: Rom, rom_file
):
    # A file belonging to a hidden rom must 404 even by direct RomFile.id,
    # matching the ROM-level content endpoint (visibility-bypass regression).
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
    response = client.get(
        f"/api/roms/{rom_file.id}/files/content/whatever.bin",
        headers={"Authorization": f"Bearer {viewer_access_token}"},
        follow_redirects=False,
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_get_romfile_hidden_rom_returns_404(
    client: TestClient, viewer_access_token: str, viewer_user, rom: Rom, rom_file
):
    # The file metadata endpoint must not leak files of a hidden rom either.
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)
    response = client.get(
        f"/api/roms/{rom_file.id}/files",
        headers={"Authorization": f"Bearer {viewer_access_token}"},
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_get_romfile_returns_a_visible_file(
    client: TestClient, access_token: str, rom: Rom, rom_file
):
    # Validating the schema reads `is_top_level` off a RomFile the handler has
    # already detached, so the parent rom has to come along in the load.
    response = client.get(
        f"/api/roms/{rom_file.id}/files",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["rom_id"] == rom.id
    assert body["full_path"] == rom_file.full_path
    assert body["is_top_level"] is True
    # No category stored, so the schema defaults a top-level file to a game file.
    assert body["category"] == "game"
    # Never scanned, so no mtime was recorded.
    assert body["last_modified"] is None


def test_get_romfile_nested_file_is_not_top_level(
    client: TestClient, access_token: str, rom: Rom
):
    nested = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="EBOOT.BIN",
            file_path=f"{rom.fs_path}/{rom.fs_name}/PS3_GAME/USRDIR",
            file_size_bytes=10,
        )
    )

    response = client.get(
        f"/api/roms/{nested.id}/files",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["is_top_level"] is False
    # A nested file below no category folder is part of the game too.
    assert body["category"] == "game"


def test_get_romfile_keeps_a_category_folder_category(
    client: TestClient, access_token: str, rom: Rom
):
    manual = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="manual.pdf",
            file_path=f"{rom.fs_path}/{rom.fs_name}/manual",
            file_size_bytes=10,
            category=RomFileCategory.MANUAL,
        )
    )

    response = client.get(
        f"/api/roms/{manual.id}/files",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["category"] == "manual"


def test_get_romfile_reads_a_patch_format_as_a_patch(
    client: TestClient, access_token: str, rom: Rom
):
    # A row scanned before patch formats were classified keeps its folder's category.
    patch_file = db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Game (T-Es).ips",
            file_path=f"{rom.fs_path}/{rom.fs_name}/translations",
            file_size_bytes=10,
            category=RomFileCategory.TRANSLATION,
        )
    )

    response = client.get(
        f"/api/roms/{patch_file.id}/files",
        headers={"Authorization": f"Bearer {access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["category"] == "patch"


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
@patch.object(
    FSResourcesHandler,
    "get_cover",
    new_callable=AsyncMock,
    return_value=("path/to/small.png", "path/to/big.png"),
)
def test_update_rom(
    get_cover_mock: AsyncMock,
    get_rom_by_id_mock: AsyncMock,
    rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={
            "igdb_id": str(MOCK_IGDB_ID),
            "name": "Metroid Prime Remastered",
            "name_sort_key": "Metroid Prime",
            "slug": "metroid-prime-remastered",
            "fs_name": "Metroid Prime Remastered.zip",
            "summary": "summary test",
            "url_cover": "https://images.igdb.com/igdb/image/upload/t_cover_big/co2l7z.jpg",
            "genres": '[{"id": 5, "name": "Shooter"}, {"id": 8, "name": "Platform"}, {"id": 31, "name": "Adventure"}]',
            "franchises": '[{"id": 756, "name": "Metroid"}]',
            "collections": '[{"id": 243, "name": "Metroid"}, {"id": 6240, "name": "Metroid Prime"}]',
            "player_count": "1",
            "expansions": "[]",
            "dlcs": "[]",
            "companies": '[{"id": 203227, "company": {"id": 70, "name": "Nintendo"}}, {"id": 203307, "company": {"id": 766, "name": "Retro Studios"}}]',
            "first_release_date": "1675814400",
            "youtube_video_id": "dQw4w9WgXcQ",
            "remasters": "[]",
            "remakes": "[]",
            "expanded_games": "[]",
            "ports": "[]",
            "similar_games": "[]",
            "age_ratings": "[1, 2]",
        },
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["fs_name"] == "Metroid Prime Remastered.zip"
    assert body["name_sort_key"] == compute_name_sort_key("Metroid Prime", articles=())

    assert rename_fs_rom_mock.called
    assert get_rom_by_id_mock.called


def test_update_rom_keeps_a_custom_sort_keys_leading_article(
    client: TestClient, access_token: str, rom: Rom
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"name_sort_key": "The Simpsons"},
    )
    assert response.status_code == status.HTTP_200_OK

    assert response.json()["name_sort_key"] == "the simpsons"


def test_update_rom_leaves_unsent_fields_alone(
    client: TestClient, access_token: str, rom: Rom
):
    db_rom_handler.update_rom(rom.id, {"steam_id": 620, "summary": "Portals."})

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"name_sort_key": "portal"},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["steam_id"] == 620
    assert body["summary"] == "Portals."


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_reparses_tags_on_fs_name_change(
    rename_fs_rom_mock: AsyncMock,
    get_rom_by_id_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"fs_name": "Patapon (Fr, En) (Rev 1).iso"},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["fs_name"] == "Patapon (Fr, En) (Rev 1).iso"
    assert body["languages"] == ["French", "English"]
    assert body["regions"] == []
    assert body["revision"] == "1"
    assert body["tags"] == []


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_rom_responses_include_the_parsed_version_tag(
    get_rom_by_id_mock: AsyncMock,
    rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    # The version tag is taken out of `tags`, so this field is the only
    # parsed copy a client gets.
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"fs_name": "Helmet (version CN-07).nes"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["version"] == "CN-07"
    assert response.json()["tags"] == []

    for path in (f"/api/roms/{rom.id}", f"/api/roms/{rom.id}/simple"):
        response = client.get(path, headers={"Authorization": f"Bearer {access_token}"})
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["version"] == "CN-07"


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_rom_responses_return_null_for_missing_revision_and_version(
    get_rom_by_id_mock: AsyncMock,
    rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"fs_name": "Helmet (USA).nes"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["revision"] is None
    assert response.json()["version"] is None


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_unmatch_metadata_clears_revision_and_version(
    get_rom_by_id_mock: AsyncMock,
    rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    headers = {"Authorization": f"Bearer {access_token}"}
    response = client.put(
        f"/api/roms/{rom.id}",
        headers=headers,
        data={"fs_name": "Helmet (Rev 1) (v1.1).nes"},
    )
    assert response.json()["revision"] == "1"
    assert response.json()["version"] == "1.1"

    response = client.put(
        f"/api/roms/{rom.id}", headers=headers, params={"unmatch_metadata": True}
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["revision"] is None
    assert response.json()["version"] is None


def test_unmatching_deletes_the_providers_media_files(
    client: TestClient, access_token: str, rom: Rom
):
    hero = f"roms/{rom.platform_id}/{rom.id}/hero/hero.png"
    db_rom_handler.update_rom(
        rom.id, {"igdb_id": 1, "igdb_metadata": {"hero_path": hero}}
    )

    with patch.object(FSResourcesHandler, "_remove_media_file") as remove:
        response = client.put(
            f"/api/roms/{rom.id}",
            headers=bearer(access_token),
            params={"unmatch_metadata": True},
        )
    assert response.status_code == status.HTTP_200_OK

    remove.assert_awaited_once_with(hero)


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_manual_alternative_names_are_searchable(
    _get_rom_by_id_mock: AsyncMock,
    _rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"raw_manual_metadata": json.dumps({"alternative_names": ["ACNH"]})},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["manual_metadata"]["alternative_names"] == ["ACNH"]

    response = client.get(
        "/api/roms",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"search_term": "acnh"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert [item["id"] for item in response.json()["items"]] == [rom.id]


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_manual_release_types_replace_the_tagged_ones(
    _get_rom_by_id_mock: AsyncMock,
    _rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    platform: Platform,
):
    rom = make_rom(platform, "rom_hack", tags=["Hack"])
    manual = {"release_types": ["color_patch", "hack"]}

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"raw_manual_metadata": json.dumps(manual)},
    )
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["manual_metadata"]["release_types"] == ["color_patch", "hack"]
    assert body["release_types"] == ["hack", "color_patch"]


@pytest.mark.parametrize(
    "manual_metadata",
    [
        {"alternative_names": "ACNH"},
        {"alternative_names": [5]},
        {"genres": "Racing"},
        {"release_types": ["bogus"]},
    ],
)
@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_rejects_malformed_manual_metadata(
    _get_rom_by_id_mock: AsyncMock,
    _rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    manual_metadata: dict[str, Any],
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"raw_manual_metadata": json.dumps(manual_metadata)},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    response = client.get(
        f"/api/roms/{rom.id}", headers={"Authorization": f"Bearer {access_token}"}
    )
    assert response.status_code == status.HTTP_200_OK
    assert not response.json()["manual_metadata"]


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_stores_names_from_raw_metadata_objects(
    _get_rom_by_id_mock: AsyncMock,
    _rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    raw_igdb_metadata = {
        "genres": [{"id": 12, "name": "RPG"}, " Action "],
        "youtube_video_id": "dQw4w9WgXcQ",
    }
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={
            "igdb_id": str(MOCK_IGDB_ID),
            "raw_igdb_metadata": json.dumps(raw_igdb_metadata),
        },
    )
    assert response.status_code == status.HTTP_200_OK

    stored = db_rom_handler.get_rom(rom.id)
    assert stored is not None
    assert stored.igdb_metadata == {
        "genres": ["RPG", "Action"],
        "youtube_video_id": "dQw4w9WgXcQ",
    }


@pytest.mark.parametrize(
    ("igdb_id", "kept"),
    [
        pytest.param(MOCK_IGDB_ID, {"name": "Mario Kart 64"}, id="same-match"),
        pytest.param(MOCK_IGDB_ID + 1, None, id="new-match"),
    ],
)
@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_keeps_scan_claims_only_while_the_match_stands(
    _get_rom_by_id_mock: AsyncMock,
    _rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    igdb_id: int,
    kept: dict[str, str] | None,
):
    db_rom_handler.update_rom(
        rom.id,
        {
            "igdb_id": MOCK_IGDB_ID,
            "igdb_metadata": {"scan_claims": {"name": "Mario Kart 64"}},
        },
    )

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={
            "igdb_id": str(igdb_id),
            "raw_igdb_metadata": json.dumps(
                {"scan_claims": {"name": "Forged"}, "youtube_video_id": "x"}
            ),
        },
    )
    assert response.status_code == status.HTTP_200_OK

    stored = db_rom_handler.get_rom(rom.id)
    assert stored is not None
    assert stored.igdb_metadata is not None
    assert stored.igdb_metadata.get("scan_claims") == kept
    assert stored.igdb_metadata["youtube_video_id"] == "x"


@pytest.mark.parametrize(
    ("sgdb_id", "fetched", "expected"),
    [
        pytest.param("7", None, {"hero_url": "old"}, id="same-match"),
        pytest.param("8", {"hero_url": "new"}, {"hero_url": "new"}, id="new-match"),
        pytest.param("8", None, {}, id="new-match-request-failed"),
        pytest.param("", None, {}, id="cleared-match"),
    ],
)
def test_update_rom_takes_the_hero_of_a_new_steamgriddb_match(
    client: TestClient,
    access_token: str,
    rom: Rom,
    sgdb_id: str,
    fetched: dict[str, str] | None,
    expected: dict[str, str],
):
    db_rom_handler.update_rom(
        rom.id, {"sgdb_id": 7, "sgdb_metadata": {"hero_url": "old"}}
    )

    with patch.object(SGDBBaseHandler, "get_metadata", return_value=fetched):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"sgdb_id": sgdb_id},
        )
    assert response.status_code == status.HTTP_200_OK

    stored = db_rom_handler.get_rom(rom.id)
    assert stored is not None
    assert stored.sgdb_metadata == expected


@patch.object(FSRomsHandler, "rename_fs_rom")
def test_update_rom_clears_a_match_id_that_is_not_a_number(
    _rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    db_rom_handler.update_rom(rom.id, {"sgdb_id": 5})

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"sgdb_id": "abc"},
    )
    assert response.status_code == status.HTTP_200_OK

    stored = db_rom_handler.get_rom(rom.id)
    assert stored is not None
    assert stored.sgdb_id is None


def test_get_rom_hides_scan_claims(client: TestClient, access_token: str, rom: Rom):
    db_rom_handler.update_rom(
        rom.id,
        {
            "igdb_metadata": {
                "scan_claims": {"name": "Mario Kart 64"},
                "youtube_video_id": "x",
            }
        },
    )

    response = client.get(
        f"/api/roms/{rom.id}", headers={"Authorization": f"Bearer {access_token}"}
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["igdb_metadata"] == {"youtube_video_id": "x"}


@pytest.mark.parametrize(
    "provider,provider_id,metadata",
    [
        ("igdb", "1", {"age_ratings": "M"}),
        ("launchbox", "1", {"video_url": None}),
        ("hltb", "1", {"main_story": "long"}),
        ("steam", "1", {"achievements": 5}),
    ],
)
def test_update_rom_rejects_raw_metadata_its_response_cannot_hold(
    client: TestClient,
    access_token: str,
    rom: Rom,
    provider: str,
    provider_id: str,
    metadata: dict[str, Any],
):
    headers = {"Authorization": f"Bearer {access_token}"}
    # The stored match, so that no provider is asked again.
    db_rom_handler.update_rom(rom.id, {f"{provider}_id": int(provider_id)})

    response = client.put(
        f"/api/roms/{rom.id}",
        headers=headers,
        data={
            f"{provider}_id": provider_id,
            f"raw_{provider}_metadata": json.dumps(metadata),
        },
    )

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    shown = client.get(f"/api/roms/{rom.id}", headers=headers)
    assert shown.status_code == status.HTTP_200_OK


@pytest.mark.parametrize("form_key", ["raw_igdb_metadata", "raw_manual_metadata"])
@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_rejects_raw_metadata_that_is_not_an_object(
    _get_rom_by_id_mock: AsyncMock,
    _rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    form_key: str,
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"igdb_id": str(MOCK_IGDB_ID), form_key: '["RPG"]'},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_rejects_fs_name_over_255_bytes(
    _get_rom_by_id_mock: AsyncMock,
    rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    """The row must not take a name the filesystem would refuse to move to."""
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"fs_name": "あ" * 86 + ".zip"},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "255 bytes" in response.json()["detail"]
    rename_fs_rom_mock.assert_not_called()

    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.fs_name == rom.fs_name


@pytest.mark.parametrize(
    ("error", "expected_status"),
    [
        (RomAlreadyExistsException("taken.zip"), status.HTTP_409_CONFLICT),
        (OSError(13, "Permission denied"), status.HTTP_500_INTERNAL_SERVER_ERROR),
    ],
    ids=["target-exists", "move-fails"],
)
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_failed_move_leaves_the_row_unchanged(
    _get_rom_by_id_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    error: Exception,
    expected_status: int,
):
    with patch.object(FSRomsHandler, "rename_fs_rom", side_effect=error):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"fs_name": "taken.zip"},
        )

    assert response.status_code == expected_status
    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.fs_name == rom.fs_name


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_refuses_a_name_another_rom_holds(
    _get_rom_by_id_mock: AsyncMock,
    rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    platform: Platform,
):
    make_rom(platform, "taken", fs_path=rom.fs_path)

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"fs_name": "taken.zip"},
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    rename_fs_rom_mock.assert_not_called()


@patch.object(FSResourcesHandler, "remove_cover")
def test_update_rom_keeps_the_cover_when_a_folder_has_the_new_name(
    remove_cover_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(fs_rom_handler, "base_path", tmp_path)
    (tmp_path / rom.fs_path / "taken").mkdir(parents=True)

    response = client.put(
        f"/api/roms/{rom.id}",
        params={"remove_cover": True},
        headers={"Authorization": f"Bearer {access_token}"},
        data={"fs_name": "taken"},
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    remove_cover_mock.assert_not_called()


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_moves_the_file_back_when_the_row_update_fails(
    _get_rom_by_id_mock: AsyncMock,
    rename_fs_rom_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    with patch.object(
        db_rom_handler,
        "update_rom",
        side_effect=IntegrityError("UPDATE roms", {}, Exception("duplicate")),
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"fs_name": "renamed.zip"},
        )

    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
    assert [c.kwargs for c in rename_fs_rom_mock.await_args_list] == [
        {"old_name": rom.fs_name, "new_name": "renamed.zip", "fs_path": rom.fs_path},
        {"old_name": "renamed.zip", "new_name": rom.fs_name, "fs_path": rom.fs_path},
    ]


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_adds_region_tag_on_rename(
    rename_fs_rom_mock: AsyncMock,
    get_rom_by_id_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    """Renaming an untagged ROM to add ``(Europe)`` surfaces the region (issue #3471)."""
    assert rom.regions == []

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"fs_name": "test_rom (Europe).zip"},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["fs_name"] == "test_rom (Europe).zip"
    assert body["regions"] == ["Europe"]


@patch.object(FSRomsHandler, "rename_fs_rom")
@patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
def test_update_rom_refreshes_smart_collection_membership(
    rename_fs_rom_mock: AsyncMock,
    get_rom_by_id_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    admin_user: User,
    rom: Rom,
):
    # An edit changes what the saved filters match, so the cached counts have
    # to follow it rather than wait for the next scan.
    smart_collection = db_collection_handler.add_smart_collection(
        SmartCollection(
            name="European games",
            description="",
            user_id=admin_user.id,
            filter_criteria={"regions": ["Europe"]},
        )
    )
    db_collection_handler.refresh_smart_collection(smart_collection.id)

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"fs_name": "test_rom (Europe).zip"},
    )
    assert response.status_code == status.HTTP_200_OK

    refreshed = db_collection_handler.get_smart_collection(smart_collection.id)
    assert refreshed is not None
    assert refreshed.rom_ids == [rom.id]


@pytest.mark.parametrize(
    "previous, expected",
    [
        (["http://x/a.jpg", "http://x/b.jpg"], False),
        (["http://x/b.jpg", "http://x/a.jpg"], True),
        (["http://x/a.jpg"], True),
    ],
    ids=["unchanged", "reordered", "added"],
)
@patch.object(
    FSResourcesHandler, "get_rom_screenshots", new_callable=AsyncMock, return_value=[]
)
@patch.object(
    IGDBHandler,
    "get_rom_by_id",
    return_value=IGDBRom(
        igdb_id=MOCK_IGDB_ID, url_screenshots=["http://x/a.jpg", "http://x/b.jpg"]
    ),
)
def test_update_rom_redownloads_screenshots_when_their_order_changes(
    _get_rom_by_id_mock: AsyncMock,
    get_rom_screenshots_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    previous: list[str],
    expected: bool,
):
    db_rom_handler.update_rom(rom.id, {"url_screenshots": previous})

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"igdb_id": str(MOCK_IGDB_ID)},
    )
    assert response.status_code == status.HTTP_200_OK

    screenshot_call = get_rom_screenshots_mock.await_args
    assert screenshot_call is not None
    assert screenshot_call.kwargs["overwrite"] is expected


@patch.object(FSResourcesHandler, "remove_screenshots_past", new_callable=AsyncMock)
@patch.object(
    FSResourcesHandler,
    "get_rom_screenshots",
    new_callable=AsyncMock,
    return_value=["roms/1/1/screenshots/0.jpg"],
)
@patch.object(
    IGDBHandler,
    "get_rom_by_id",
    return_value=IGDBRom(igdb_id=MOCK_IGDB_ID, url_screenshots=["http://x/a.jpg"]),
)
def test_update_rom_prunes_screenshots_after_saving_their_paths(
    _get_rom_by_id_mock: AsyncMock,
    _get_rom_screenshots_mock: AsyncMock,
    remove_screenshots_past_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    saved: list[list[str] | None] = []

    async def prune(pruned_rom: Rom, _count: int) -> None:
        stored = db_rom_handler.get_rom(pruned_rom.id)
        assert stored is not None
        saved.append(stored.path_screenshots)

    remove_screenshots_past_mock.side_effect = prune

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"igdb_id": str(MOCK_IGDB_ID)},
    )

    assert response.status_code == status.HTTP_200_OK
    assert saved == [["roms/1/1/screenshots/0.jpg"]]
    call = remove_screenshots_past_mock.await_args
    assert call is not None
    assert call.args[1] == 1


@patch.object(FSResourcesHandler, "remove_screenshots_past", new_callable=AsyncMock)
@patch.object(
    FSResourcesHandler,
    "get_cover",
    new_callable=AsyncMock,
    side_effect=ValidationError("Invalid URL"),
)
@patch.object(
    FSResourcesHandler, "get_rom_screenshots", new_callable=AsyncMock, return_value=[]
)
@patch.object(
    IGDBHandler,
    "get_rom_by_id",
    return_value=IGDBRom(igdb_id=MOCK_IGDB_ID, url_screenshots=["http://x/a.jpg"]),
)
def test_update_rom_keeps_screenshots_when_the_save_is_refused(
    _get_rom_by_id_mock: AsyncMock,
    _get_rom_screenshots_mock: AsyncMock,
    _get_cover_mock: AsyncMock,
    remove_screenshots_past_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"igdb_id": str(MOCK_IGDB_ID), "url_cover": "http://x/cover.png"},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    remove_screenshots_past_mock.assert_not_awaited()


@pytest.mark.parametrize(
    "field,url",
    [
        ("url_cover", "file://n64/cover.png"),
        ("url_cover", "launchbox-file://Images/a.png"),
        ("url_manual", "file://n64/manual.pdf"),
        ("url_manual", "\thttps://example.com/manual.pdf"),
        ("url_manual", "\tlaunchbox-file://Data/a.pdf"),
        ("url_manual", "https://[::1"),
        ("url_cover", "https://example.com:port/cover.png"),
        ("url_cover", "https://example.com:99999/cover.png"),
        ("url_cover", "https://example.com/cover\x00.png"),
    ],
)
@patch.object(FSResourcesHandler, "get_manual", new_callable=AsyncMock)
@patch.object(FSResourcesHandler, "get_cover", new_callable=AsyncMock)
def test_update_rom_rejects_a_url_it_cant_fetch(
    get_cover_mock: AsyncMock,
    get_manual_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
    field: str,
    url: str,
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={field: url},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    get_cover_mock.assert_not_awaited()
    get_manual_mock.assert_not_awaited()


@patch.object(
    FSResourcesHandler, "get_manual", new_callable=AsyncMock, return_value=None
)
@patch.object(
    FSResourcesHandler,
    "get_cover",
    new_callable=AsyncMock,
    return_value=("small.png", "big.png"),
)
def test_update_rom_keeps_a_scanned_local_file_url(
    _get_cover_mock: AsyncMock,
    _get_manual_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    # The edit form posts the stored url back on every save
    db_rom_handler.update_rom(rom.id, {"url_cover": "file://n64/cover.png"})

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={"url_cover": "file://n64/cover.png"},
    )

    assert response.status_code == status.HTTP_200_OK


INTERNAL_URL = "http://192.168.1.50:8000/any/path"


@pytest.fixture
def internal_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "utils.ssrf.INTERNAL_ORIGIN_ALLOWLIST", frozenset({("192.168.1.50", 8000)})
    )


@pytest.mark.usefixtures("internal_origin")
@pytest.mark.parametrize("field", ["url_cover", "url_manual"])
@pytest.mark.parametrize(
    "stored,expected",
    [("", status.HTTP_400_BAD_REQUEST), (INTERNAL_URL, status.HTTP_200_OK)],
)
def test_update_rom_takes_an_internal_origin_url_only_as_stored(
    client: TestClient,
    access_token: str,
    rom: Rom,
    field: str,
    stored: str,
    expected: int,
):
    db_rom_handler.update_rom(rom.id, {field: stored})

    with (
        patch.object(
            FSResourcesHandler, "get_cover", AsyncMock(return_value=("s.png", "b.png"))
        ) as get_cover_mock,
        patch.object(
            FSResourcesHandler, "get_manual", AsyncMock(return_value=None)
        ) as get_manual_mock,
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={field: INTERNAL_URL},
        )

    assert response.status_code == expected
    if expected == status.HTTP_400_BAD_REQUEST:
        get_cover_mock.assert_not_awaited()
        get_manual_mock.assert_not_awaited()


# Minimal valid PNG (1x1 transparent pixel)
_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\rIDATx\x9cc\xfc\xff\xff?\x00\x05\xfe\x02\xfe\xa75\x81\x84"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_update_rom_rejects_non_image_artwork(
    client: TestClient, access_token: str, rom: Rom
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        files={"artwork": ("cover.png", b"<script>alert(1)</script>", "image/png")},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "PNG, JPEG, WebP, GIF, or JPEG XL" in response.json()["detail"]


def test_update_rom_rejects_artwork_with_oversized_dimensions(
    client: TestClient, access_token: str, rom: Rom
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        files={"artwork": ("cover.png", png_header_bytes(10000, 8000), "image/png")},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert "too large" in response.json()["detail"]


@patch.object(
    FSResourcesHandler,
    "store_artwork",
    new_callable=AsyncMock,
    return_value=("path/to/big.png", "path/to/small.png"),
)
def test_update_rom_artwork_uses_detected_extension(
    store_artwork_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        files={"artwork": ("payload.html", _PNG_BYTES, "image/png")},
    )
    assert response.status_code == status.HTTP_200_OK

    # The handler is called with the trusted extension from libmagic, not the
    # extension parsed off the user-supplied filename.
    assert store_artwork_mock.called
    _, _, file_ext = store_artwork_mock.call_args.args
    assert file_ext == "png"


@patch.object(
    FSResourcesHandler,
    "store_artwork",
    new_callable=AsyncMock,
    return_value=("path/to/big.png", "path/to/small.png"),
)
def test_update_rom_artwork_locks_the_cover(
    store_artwork_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    # Supplying a file is the explicit act that locks the cover.
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        files={"artwork": ("cover.png", _PNG_BYTES, "image/png")},
    )
    assert response.status_code == status.HTTP_200_OK

    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.locked_fields == ["url_cover"]


@patch.object(
    FSResourcesHandler,
    "remove_cover",
    new_callable=AsyncMock,
    return_value={"path_cover_s": "", "path_cover_l": ""},
)
def test_remove_cover_releases_the_lock(
    remove_cover_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    # Dropping the hand-supplied cover hands the slot back to the providers.
    db_rom_handler.update_rom(rom.id, {"locked_fields": ["url_cover"]})

    response = client.put(
        f"/api/roms/{rom.id}?remove_cover=true",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.locked_fields == []


@patch.object(
    FSResourcesHandler,
    "get_manual",
    new_callable=AsyncMock,
    return_value="path/to/manual.pdf",
)
@patch.object(
    FSResourcesHandler,
    "get_cover",
    new_callable=AsyncMock,
    return_value=("path/to/small.png", "path/to/big.png"),
)
def test_saving_without_changing_urls_keeps_locks(
    get_cover_mock: AsyncMock,
    get_manual_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    # The client posts the stored urls on every save, so a url merely being
    # present must not release the lock.
    db_rom_handler.update_rom(
        rom.id,
        {
            "url_cover": "",
            "url_manual": "https://www.screenscraper.fr/manual?id=1",
            "locked_fields": ["url_cover", "url_manual"],
        },
    )

    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={
            "url_cover": "",
            "url_manual": "https://www.screenscraper.fr/manual?id=1",
        },
    )
    assert response.status_code == status.HTTP_200_OK

    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.locked_fields == [
        "url_cover",
        "url_manual",
    ]


@patch.object(
    FSResourcesHandler,
    "get_manual",
    new_callable=AsyncMock,
    return_value="path/to/manual.pdf",
)
@patch.object(
    FSResourcesHandler,
    "get_cover",
    new_callable=AsyncMock,
    return_value=("path/to/small.png", "path/to/big.png"),
)
def test_naming_new_urls_locks_both(
    get_cover_mock: AsyncMock,
    get_manual_mock: AsyncMock,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    response = client.put(
        f"/api/roms/{rom.id}",
        headers={"Authorization": f"Bearer {access_token}"},
        data={
            "url_cover": "https://www.screenscraper.fr/cover?id=2",
            "url_manual": "https://www.screenscraper.fr/manual?id=2",
        },
    )
    assert response.status_code == status.HTTP_200_OK

    refreshed = db_rom_handler.get_rom(rom.id)
    assert refreshed is not None
    assert refreshed.locked_fields == ["url_cover", "url_manual"]


class TestRomLocks:
    def test_an_edit_locks_the_name_and_summary_it_changes(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"name": "My Title", "summary": "My summary"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["locked_fields"] == ["name", "summary"]

    def test_saving_the_stored_values_locks_nothing(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"name": rom.name, "summary": rom.summary or ""},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["locked_fields"] == []

    def test_sent_lock_changes_apply_over_the_stored_locks(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        db_rom_handler.update_rom(
            rom.id, {"locked_fields": ["url_cover", "url_manual"]}
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"lock_fields": '["summary"]', "unlock_fields": '["url_cover"]'},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["locked_fields"] == ["summary", "url_manual"]

    def test_an_unlocked_field_stays_unlocked_after_its_edit(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        db_rom_handler.update_rom(rom.id, {"locked_fields": ["name"]})

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"name": "My Title", "unlock_fields": '["name"]'},
        )
        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert body["name"] == "My Title"
        assert body["locked_fields"] == []

    @pytest.mark.parametrize("form_key", ["lock_fields", "unlock_fields"])
    @pytest.mark.parametrize("sent", ['["title"]', "name", '{"name": true}'])
    def test_an_invalid_lock_change_is_refused(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        form_key: str,
        sent: str,
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={form_key: sent},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_a_match_to_the_current_entry_keeps_locked_fields(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        db_rom_handler.update_rom(
            rom.id,
            {
                "igdb_id": MOCK_IGDB_ID,
                "name": "My Title",
                "summary": "Old summary",
                "locked_fields": ["name"],
            },
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"rematch": True},
            data={
                "igdb_id": str(MOCK_IGDB_ID),
                "name": "Match Name",
                "summary": "Match summary",
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["name"] == "My Title"
        assert body["summary"] == "Match summary"
        assert body["locked_fields"] == ["name"]

    def test_a_rematch_keeps_locked_fields_and_locks_nothing_new(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        db_rom_handler.update_rom(
            rom.id,
            {"name": "My Title", "summary": "Old summary", "locked_fields": ["name"]},
        )
        match = IGDBRom(
            igdb_id=MOCK_IGDB_ID, name="Match Name", summary="Match summary"
        )
        with patch.object(IGDBHandler, "get_rom_by_id", return_value=match):
            # The match dialog sends the match's values with the new id.
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data={
                    "igdb_id": str(MOCK_IGDB_ID),
                    "name": "Match Name",
                    "summary": "Match summary",
                },
            )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["igdb_id"] == MOCK_IGDB_ID
        assert body["name"] == "My Title"
        assert body["summary"] == "Match summary"
        assert body["locked_fields"] == ["name"]

    def test_a_rematch_skips_the_screenshots_of_a_locked_set(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        db_rom_handler.update_rom(
            rom.id,
            {
                "url_screenshots": ["https://example.com/mine.png"],
                "locked_fields": ["url_screenshots"],
            },
        )
        match = IGDBRom(
            igdb_id=MOCK_IGDB_ID, url_screenshots=["https://example.com/shot.png"]
        )
        with (
            patch.object(IGDBHandler, "get_rom_by_id", return_value=match),
            patch.object(
                FSResourcesHandler, "get_rom_screenshots", new_callable=AsyncMock
            ) as get_screenshots,
        ):
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data={"igdb_id": str(MOCK_IGDB_ID)},
            )
        assert response.status_code == status.HTTP_200_OK
        get_screenshots.assert_not_awaited()
        stored = db_rom_handler.get_rom(rom.id)
        assert stored is not None
        assert stored.url_screenshots == ["https://example.com/mine.png"]

    def test_unmatching_keeps_locked_fields(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        db_rom_handler.update_rom(
            rom.id,
            {
                "igdb_id": MOCK_IGDB_ID,
                "name": "My Title",
                "summary": "Provider summary",
                "url_cover": "https://example.com/cover.png",
                "path_cover_s": "roms/1/1/cover/small.png",
                "path_cover_l": "roms/1/1/cover/big.png",
                "locked_fields": ["name", "url_cover"],
            },
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"unmatch_metadata": True},
        )
        assert response.status_code == status.HTTP_200_OK

        refreshed = db_rom_handler.get_rom(rom.id)
        assert refreshed is not None
        assert refreshed.igdb_id is None
        assert refreshed.name == "My Title"
        assert refreshed.summary == ""
        assert refreshed.url_cover == "https://example.com/cover.png"
        assert refreshed.path_cover_l == "roms/1/1/cover/big.png"
        assert refreshed.locked_fields == ["name", "url_cover"]


class TestBulkRomLocks:
    def test_locks_the_listed_roms(
        self, client: TestClient, access_token: str, platform: Platform, rom: Rom
    ):
        other = make_rom(platform, "other", locked_fields=["summary"])
        untouched = make_rom(platform, "untouched")

        response = client.post(
            "/api/roms/locks",
            headers={"Authorization": f"Bearer {access_token}"},
            json={
                "rom_ids": [rom.id, other.id],
                "fields": ["name", "url_cover"],
                "locked": True,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "successful_items": 2,
            "failed_ids": [],
            "errors": [],
        }

        locks = {
            r.id: r.locked_fields
            for r in map(db_rom_handler.get_rom, (rom.id, other.id, untouched.id))
            if r is not None
        }
        assert locks == {
            rom.id: ["name", "url_cover"],
            other.id: ["name", "summary", "url_cover"],
            untouched.id: [],
        }

    def test_reads_the_listed_roms_in_chunks(
        self, client: TestClient, access_token: str, platform: Platform, rom: Rom
    ):
        other = make_rom(platform, "other")

        with patch("handler.database.roms_handler._ROM_USER_WRITE_BATCH_SIZE", 1):
            response = client.post(
                "/api/roms/locks",
                headers={"Authorization": f"Bearer {access_token}"},
                json={
                    "rom_ids": [rom.id, other.id, rom.id],
                    "fields": ["name"],
                    "locked": True,
                },
            )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["successful_items"] == 2
        for rom_id in (rom.id, other.id):
            stored = db_rom_handler.get_rom(rom_id)
            assert stored is not None
            assert stored.locked_fields == ["name"]

    def test_unlocks_a_platforms_roms(
        self, client: TestClient, access_token: str, platform: Platform, rom: Rom
    ):
        db_rom_handler.update_rom(rom.id, {"locked_fields": ["name", "summary"]})
        elsewhere = make_rom(
            make_platform("other_platform"), "elsewhere", locked_fields=["name"]
        )

        response = client.post(
            "/api/roms/locks",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"platform_id": platform.id, "fields": ["name"], "locked": False},
        )
        assert response.status_code == status.HTTP_200_OK

        refreshed = db_rom_handler.get_rom(rom.id)
        other = db_rom_handler.get_rom(elsewhere.id)
        assert refreshed is not None and other is not None
        assert refreshed.locked_fields == ["summary"]
        assert other.locked_fields == ["name"]

    def test_with_no_target_covers_the_whole_library(
        self, client: TestClient, access_token: str, platform: Platform, rom: Rom
    ):
        elsewhere = make_rom(make_platform("other_platform"), "elsewhere")

        response = client.post(
            "/api/roms/locks",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"fields": ["summary"], "locked": True},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["successful_items"] == 2

        for rom_id in (rom.id, elsewhere.id):
            refreshed = db_rom_handler.get_rom(rom_id)
            assert refreshed is not None
            assert refreshed.locked_fields == ["summary"]

    def test_a_hidden_rom_is_reported_like_a_missing_one(
        self,
        client: TestClient,
        editor_user: User,
        editor_access_token: str,
        platform: Platform,
        rom: Rom,
    ):
        visible = make_rom(platform, "visible")
        hide(PermEntity.ROMS, rom.id, user_id=editor_user.id)

        response = client.post(
            "/api/roms/locks",
            headers={"Authorization": f"Bearer {editor_access_token}"},
            json={
                "rom_ids": [visible.id, rom.id, 999999],
                "fields": ["name"],
                "locked": True,
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "successful_items": 1,
            "failed_ids": [rom.id, 999999],
            "errors": [
                f"ROM with ID {rom.id} not found",
                "ROM with ID 999999 not found",
            ],
        }
        hidden = db_rom_handler.get_rom(rom.id)
        assert hidden is not None
        assert hidden.locked_fields == []

    def test_a_hidden_platform_is_not_found(
        self,
        client: TestClient,
        editor_user: User,
        editor_access_token: str,
        platform: Platform,
        rom: Rom,
    ):
        hide(PermEntity.PLATFORMS, platform.id, user_id=editor_user.id)

        response = client.post(
            "/api/roms/locks",
            headers={"Authorization": f"Bearer {editor_access_token}"},
            json={"platform_id": platform.id, "fields": ["name"], "locked": True},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND
        refreshed = db_rom_handler.get_rom(rom.id)
        assert refreshed is not None
        assert refreshed.locked_fields == []

    @pytest.mark.parametrize("fields", [[], ["title"]])
    def test_refuses_an_invalid_field_list(
        self, client: TestClient, access_token: str, fields: list[str]
    ):
        response = client.post(
            "/api/roms/locks",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"fields": fields, "locked": True},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_a_viewer_cannot_change_locks(
        self, client: TestClient, viewer_access_token: str, rom: Rom
    ):
        response = client.post(
            "/api/roms/locks",
            headers={"Authorization": f"Bearer {viewer_access_token}"},
            json={"rom_ids": [rom.id], "fields": ["name"], "locked": True},
        )
        assert response.status_code == status.HTTP_403_FORBIDDEN


class TestRomLocksSummary:
    def test_counts_the_locks_on_the_listed_roms(
        self, client: TestClient, access_token: str, platform: Platform, rom: Rom
    ):
        db_rom_handler.update_rom(rom.id, {"locked_fields": ["name", "summary"]})
        other = make_rom(platform, "other", locked_fields=["name"])
        make_rom(platform, "unlisted", locked_fields=["url_cover"])

        response = client.post(
            "/api/roms/locks/summary",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"rom_ids": [rom.id, other.id]},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json() == {
            "total": 2,
            "locked": {
                "name": 2,
                "summary": 1,
                "url_cover": 0,
                "url_screenshots": 0,
                "url_manual": 0,
            },
        }

    def test_counts_the_locks_on_a_platforms_roms(
        self, client: TestClient, access_token: str, platform: Platform, rom: Rom
    ):
        db_rom_handler.update_rom(rom.id, {"locked_fields": ["url_manual"]})
        make_rom(make_platform("other_platform"), "elsewhere", locked_fields=["name"])

        response = client.post(
            "/api/roms/locks/summary",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"platform_id": platform.id},
        )
        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert body["total"] == 1
        assert body["locked"]["url_manual"] == 1
        assert body["locked"]["name"] == 0

    def test_leaves_a_hidden_rom_out(
        self,
        client: TestClient,
        editor_user: User,
        editor_access_token: str,
        platform: Platform,
        rom: Rom,
    ):
        db_rom_handler.update_rom(rom.id, {"locked_fields": ["name"]})
        visible = make_rom(platform, "visible")
        hide(PermEntity.ROMS, rom.id, user_id=editor_user.id)

        response = client.post(
            "/api/roms/locks/summary",
            headers={"Authorization": f"Bearer {editor_access_token}"},
            json={"rom_ids": [visible.id, rom.id]},
        )
        assert response.status_code == status.HTTP_200_OK
        body = response.json()
        assert body["total"] == 1
        assert body["locked"]["name"] == 0

    def test_a_hidden_platform_is_not_found(
        self,
        client: TestClient,
        editor_user: User,
        editor_access_token: str,
        platform: Platform,
    ):
        hide(PermEntity.PLATFORMS, platform.id, user_id=editor_user.id)

        response = client.post(
            "/api/roms/locks/summary",
            headers={"Authorization": f"Bearer {editor_access_token}"},
            json={"platform_id": platform.id},
        )
        assert response.status_code == status.HTTP_404_NOT_FOUND


def test_delete_roms(client: TestClient, access_token: str, rom: Rom):
    response = client.post(
        "/api/roms/delete",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"roms": [rom.id], "delete_from_fs": []},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["successful_items"] == 1


def test_delete_roms_reports_results_when_the_refresh_fails(
    client: TestClient, access_token: str, rom: Rom, mocker
):
    # The deletes are already committed by this point, so a failure updating
    # cached smart collection membership must not cost the caller its report.
    mocker.patch.object(
        db_collection_handler,
        "refresh_smart_collections_for_roms",
        side_effect=RuntimeError("refresh exploded"),
    )

    response = client.post(
        "/api/roms/delete",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"roms": [rom.id], "delete_from_fs": []},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["successful_items"] == 1
    assert db_rom_handler.get_rom(rom.id) is None


def test_delete_roms_reports_failed_ids(
    client: TestClient, access_token: str, rom: Rom
):
    missing_id = rom.id + 999999
    response = client.post(
        "/api/roms/delete",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"roms": [rom.id, missing_id], "delete_from_fs": []},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["successful_items"] == 1
    # The failed id stays reported so the client can keep it selected for retry.
    assert body["failed_ids"] == [missing_id]


@patch(
    "endpoints.roms.fs_rom_handler.remove_directory",
    new_callable=AsyncMock,
)
@patch(
    "endpoints.roms.fs_rom_handler.remove_file",
    new_callable=AsyncMock,
)
@patch(
    "endpoints.roms.fs_rom_handler.validate_path",
)
def test_delete_roms_from_fs_flat(
    mock_validate_path,
    mock_remove_file,
    mock_remove_directory,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    """Test that flat (non-directory) ROM files are deleted from filesystem."""
    from pathlib import Path
    from unittest.mock import MagicMock

    mock_path = MagicMock(spec=Path)
    mock_path.is_dir.return_value = False
    mock_path.parent.is_dir.return_value = False
    mock_validate_path.return_value = mock_path

    response = client.post(
        "/api/roms/delete",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"roms": [rom.id], "delete_from_fs": [rom.id]},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["successful_items"] == 1
    assert body["failed_ids"] == []
    mock_remove_file.assert_called_once()
    mock_remove_directory.assert_not_called()


@patch(
    "endpoints.roms.fs_rom_handler.remove_directory",
    new_callable=AsyncMock,
)
@patch(
    "endpoints.roms.fs_rom_handler.remove_file",
    new_callable=AsyncMock,
)
@patch(
    "endpoints.roms.fs_rom_handler.validate_path",
)
def test_delete_roms_from_fs_flat_cleans_empty_parent(
    mock_validate_path,
    mock_remove_file,
    mock_remove_directory,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    """Test that empty parent directories are cleaned up after flat ROM file deletion."""
    from pathlib import Path
    from unittest.mock import MagicMock

    mock_path = MagicMock(spec=Path)
    mock_path.is_dir.return_value = False
    # Parent is not the base_path (a MagicMock will not equal a real Path), is a dir, and is empty
    mock_path.parent.is_dir.return_value = True
    mock_path.parent.__iter__ = lambda self: iter([])  # empty directory
    mock_validate_path.return_value = mock_path

    response = client.post(
        "/api/roms/delete",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"roms": [rom.id], "delete_from_fs": [rom.id]},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["successful_items"] == 1
    assert body["failed_ids"] == []
    mock_remove_file.assert_called_once()
    # remove_directory should be called to clean up the empty parent dir
    mock_remove_directory.assert_called_once()


@patch(
    "endpoints.roms.fs_rom_handler.remove_directory",
    new_callable=AsyncMock,
)
@patch(
    "endpoints.roms.fs_rom_handler.validate_path",
)
def test_delete_roms_from_fs_nested(
    mock_validate_path,
    mock_remove_directory,
    client: TestClient,
    access_token: str,
    platform: Platform,
):
    """Test that nested (directory) ROMs are deleted using remove_directory."""
    from pathlib import Path
    from unittest.mock import MagicMock

    nested_rom = make_rom(platform, "Nested Game", fs_extension="")

    mock_path = MagicMock(spec=Path)
    mock_path.is_dir.return_value = True
    mock_validate_path.return_value = mock_path

    response = client.post(
        "/api/roms/delete",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"roms": [nested_rom.id], "delete_from_fs": [nested_rom.id]},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["successful_items"] == 1
    assert body["failed_ids"] == []
    mock_remove_directory.assert_called_once()


@patch("endpoints.roms.fs_rom_handler.validate_path")
def test_delete_roms_from_fs_missing_file_still_deletes_db_entry(
    mock_validate_path,
    client: TestClient,
    access_token: str,
    rom: Rom,
):
    """Test that missing ROM files do not block database deletion."""
    from handler.database import db_rom_handler

    mock_validate_path.side_effect = FileNotFoundError

    response = client.post(
        "/api/roms/delete",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"roms": [rom.id], "delete_from_fs": [rom.id]},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["successful_items"] == 1
    assert body["failed_ids"] == []
    assert body["errors"] == []
    assert db_rom_handler.get_rom(rom.id) is None


def test_update_rom_user_props_flat_payload(
    client: TestClient, access_token: str, rom: Rom
):
    response = client.put(
        f"/api/roms/{rom.id}/props",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"backlogged": True, "rating": 7},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["backlogged"] is True
    assert body["rating"] == 7


def test_update_rom_user_props_partial_update(
    client: TestClient, access_token: str, rom: Rom
):
    # Set initial values
    setup_response = client.put(
        f"/api/roms/{rom.id}/props",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"backlogged": True, "rating": 5, "hidden": True},
    )
    assert setup_response.status_code == status.HTTP_200_OK

    # Partial update: only update rating, backlogged and hidden should remain unchanged
    response = client.put(
        f"/api/roms/{rom.id}/props",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"rating": 9},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["rating"] == 9
    assert body["backlogged"] is True
    assert body["hidden"] is True


def test_update_rom_user_props_last_played_flags(
    client: TestClient, access_token: str, rom: Rom
):
    mark_played_response = client.put(
        f"/api/roms/{rom.id}/props?update_last_played=true",
        headers={"Authorization": f"Bearer {access_token}"},
        json={},
    )
    assert mark_played_response.status_code == status.HTTP_200_OK
    assert mark_played_response.json()["last_played"] is not None

    clear_played_response = client.put(
        f"/api/roms/{rom.id}/props?remove_last_played=true",
        headers={"Authorization": f"Bearer {access_token}"},
        json={},
    )
    assert clear_played_response.status_code == status.HTTP_200_OK
    assert clear_played_response.json()["last_played"] is None


def test_update_rom_user_props_pinned_media(
    client: TestClient, access_token: str, rom: Rom
):
    headers = {"Authorization": f"Bearer {access_token}"}
    pinned = ["file:12", "artwork:bezel", "screenshot:3"]

    response = client.put(
        f"/api/roms/{rom.id}/props", headers=headers, json={"pinned_media": pinned}
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["pinned_media"] == pinned

    unrelated = client.put(
        f"/api/roms/{rom.id}/props", headers=headers, json={"rating": 4}
    )
    assert unrelated.json()["pinned_media"] == pinned

    reset = client.put(
        f"/api/roms/{rom.id}/props", headers=headers, json={"pinned_media": None}
    )
    assert reset.status_code == status.HTTP_200_OK
    assert reset.json()["pinned_media"] is None


def test_update_rom_user_props_dedupes_pinned_media(
    client: TestClient, access_token: str, rom: Rom
):
    response = client.put(
        f"/api/roms/{rom.id}/props",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"pinned_media": ["file:2", "file:1", "file:2"]},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["pinned_media"] == ["file:2", "file:1"]


@pytest.mark.parametrize(
    "pinned_media",
    [
        ["bogus:1"],
        ["file:"],
        ["file:" + "1" * PINNED_MEDIA_KEY_MAX_LENGTH],
        [f"file:{i}" for i in range(PINNED_MEDIA_MAX_ITEMS + 1)],
    ],
)
def test_update_rom_user_props_rejects_invalid_pinned_media(
    client: TestClient, access_token: str, rom: Rom, pinned_media: list[str]
):
    response = client.put(
        f"/api/roms/{rom.id}/props",
        headers={"Authorization": f"Bearer {access_token}"},
        json={"pinned_media": pinned_media},
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


class TestUpdateMetadataIDs:
    @patch.object(
        IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=MOCK_IGDB_ID)
    )
    def test_update_rom_igdb_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating IGDB ID."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"igdb_id": str(MOCK_IGDB_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["igdb_id"] == MOCK_IGDB_ID
        assert get_rom_by_id_mock.called

    @patch.object(IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=None))
    def test_update_rom_igdb_id_persists_when_handler_disabled(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test that IGDB ID persists when handler is disabled or game not found."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "igdb_id": str(MOCK_IGDB_ID),
                "name_sort_key": "Imported sort title",
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["igdb_id"] == MOCK_IGDB_ID
        assert get_rom_by_id_mock.called

    @patch.object(
        MobyGamesHandler,
        "get_rom_by_id",
        return_value=MobyGamesRom(moby_id=MOCK_MOBY_ID),
    )
    def test_update_rom_moby_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating MobyGames ID."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"moby_id": str(MOCK_MOBY_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["moby_id"] == MOCK_MOBY_ID
        assert get_rom_by_id_mock.called

    @patch.object(
        MobyGamesHandler,
        "get_rom_by_id",
        return_value=MobyGamesRom(moby_id=None),
    )
    def test_update_rom_moby_id_persists_when_handler_disabled(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test that MobyGames ID persists when handler is disabled or game not found."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"moby_id": str(MOCK_MOBY_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["moby_id"] == MOCK_MOBY_ID
        assert get_rom_by_id_mock.called

    @patch.object(SSHandler, "get_rom_by_id", return_value=SSRom(ss_id=MOCK_SS_ID))
    def test_update_rom_ss_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating ScreenScraper ID."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ss_id": str(MOCK_SS_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["ss_id"] == MOCK_SS_ID
        assert get_rom_by_id_mock.called

    @patch.object(
        SSHandler,
        "get_rom_by_id",
        return_value=SSRom(
            ss_id=MOCK_SS_ID,
            url_cover="file://n64/roms/private.z64",
            ss_metadata={"logo_url": "file://n64/roms/private.z64"},  # type: ignore[typeddict-item]
        ),
    )
    def test_a_refetched_match_cannot_name_a_local_file(
        self,
        _get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ss_id": str(MOCK_SS_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        updated = db_rom_handler.get_rom(rom.id)
        assert updated is not None
        assert not updated.url_cover
        assert updated.ss_metadata == {"logo_url": ""}

    @patch.object(SSHandler, "get_rom_by_id", return_value=SSRom(ss_id=None))
    def test_update_rom_ss_id_persists_when_handler_disabled(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test that ScreenScraper ID persists when handler is disabled or game not found."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ss_id": str(MOCK_SS_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["ss_id"] == MOCK_SS_ID
        assert get_rom_by_id_mock.called

    @patch.object(FSResourcesHandler, "remove_file", new_callable=AsyncMock)
    @patch.object(
        FSResourcesHandler, "remove_media_resources_path", new_callable=AsyncMock
    )
    @patch(
        "handler.scan_handler.get_preferred_media_types",
        return_value=[MetadataMediaType.PHYSICAL],
    )
    @patch.object(SSHandler, "get_rom_by_id", return_value=SSRom(ss_id=MOCK_SS_ID))
    def test_update_rom_ss_id_clears_later_disc_art(
        self,
        _get_rom_by_id_mock: AsyncMock,
        _get_preferred_media_mock: AsyncMock,
        remove_media_mock: AsyncMock,
        remove_file_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """A rematch deletes the old game's later-disc files but keeps the shared folder."""
        db_rom_handler.update_rom(
            rom.id,
            {
                "ss_metadata": {
                    "physical_path": None,
                    "physical_extra_discs": [
                        {
                            "disc": 2,
                            "url": "https://example.com/disc2.png",
                            "path": f"roms/{rom.platform_id}/{rom.id}/physical/physical_disc2.png",
                        }
                    ],
                }
            },
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ss_id": str(MOCK_SS_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        remove_media_mock.assert_not_awaited()
        remove_file_mock.assert_awaited_once_with(
            f"roms/{rom.platform_id}/{rom.id}/physical/physical_disc2.png"
        )

    @patch.object(FSResourcesHandler, "remove_directory", new_callable=AsyncMock)
    @patch.object(FSResourcesHandler, "remove_file", new_callable=AsyncMock)
    @patch.object(
        FSResourcesHandler,
        "store_media_file",
        new_callable=AsyncMock,
        return_value=True,
    )
    @patch(
        "handler.scan_handler.get_preferred_media_types",
        return_value=[MetadataMediaType.BOX2D_BACK],
    )
    @patch.object(
        SSHandler,
        "get_rom_by_id",
        return_value=SSRom(ss_id=MOCK_SS_ID, ss_metadata={}),  # type: ignore[typeddict-item]
    )
    def test_update_rom_ss_id_hands_shared_media_to_launchbox(
        self,
        _get_rom_by_id_mock: AsyncMock,
        _get_preferred_media_mock: AsyncMock,
        store_media_file_mock: AsyncMock,
        remove_file_mock: AsyncMock,
        remove_directory_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """A rematch whose game lacks a box back fetches the LaunchBox one instead."""
        back_path = f"roms/{rom.platform_id}/{rom.id}/box2d_back/box2d_back.png"
        launchbox_url = "https://images.launchbox-app.com/back.png"
        db_rom_handler.update_rom(
            rom.id,
            {
                "ss_metadata": {
                    "box2d_back_url": "https://screenscraper.example/back.png",
                    "box2d_back_path": back_path,
                },
                "launchbox_metadata": {
                    "box2d_back_url": launchbox_url,
                    "box2d_back_path": back_path,
                },
            },
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ss_id": str(MOCK_SS_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        remove_file_mock.assert_awaited_once_with(back_path)
        remove_directory_mock.assert_not_awaited()
        store_media_file_mock.assert_awaited_once_with(launchbox_url, back_path)
        assert response.json()["launchbox_metadata"]["box2d_back_path"] == back_path

    @patch.object(FSResourcesHandler, "remove_file", new_callable=AsyncMock)
    @patch.object(
        FSResourcesHandler,
        "store_media_file",
        new_callable=AsyncMock,
        return_value=True,
    )
    @patch(
        "handler.metadata.launchbox_handler.media.get_preferred_media_types",
        return_value=[MetadataMediaType.BOX2D_BACK],
    )
    @patch(
        "handler.scan_handler.get_preferred_media_types",
        return_value=[MetadataMediaType.BOX2D_BACK],
    )
    @patch.object(
        LaunchboxHandler,
        "get_rom_by_id",
        return_value=LaunchboxRom(
            launchbox_id=MOCK_LAUNCHBOX_ID,
            launchbox_metadata={  # type: ignore[typeddict-item]
                "box2d_back_url": "https://images.launchbox-app.com/back.png",
            },
        ),
    )
    def test_update_rom_clearing_ss_while_rematching_launchbox_swaps_media(
        self,
        _get_rom_by_id_mock: AsyncMock,
        _get_preferred_scan_mock: AsyncMock,
        _get_preferred_media_mock: AsyncMock,
        store_media_file_mock: AsyncMock,
        remove_file_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """A cleared ScreenScraper match no longer holds the shared box back."""
        back_path = f"roms/{rom.platform_id}/{rom.id}/box2d_back/box2d_back.png"
        db_rom_handler.update_rom(
            rom.id,
            {
                "ss_id": MOCK_SS_ID,
                "ss_metadata": {
                    "box2d_back_url": "https://screenscraper.example/back.png",
                    "box2d_back_path": back_path,
                },
            },
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ss_id": "", "launchbox_id": str(MOCK_LAUNCHBOX_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        remove_file_mock.assert_awaited_once_with(back_path)
        store_media_file_mock.assert_awaited_once_with(
            "https://images.launchbox-app.com/back.png", back_path
        )

    def test_get_rom_with_cleared_launchbox_media_paths(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        """A LaunchBox media path cleared by a failed download still serializes."""
        db_rom_handler.update_rom(
            rom.id,
            {
                "launchbox_metadata": {
                    "box2d_back_url": "https://images.launchbox-app.com/back.png",
                    "box2d_back_path": None,
                    "video_path": None,
                }
            },
        )

        response = client.get(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["launchbox_metadata"]["box2d_back_path"] is None

    @patch.object(RAHandler, "get_rom_by_id", return_value=RAGameRom(ra_id=MOCK_RA_ID))
    def test_update_rom_ra_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating RetroAchievements ID."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ra_id": str(MOCK_RA_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["ra_id"] == MOCK_RA_ID
        assert get_rom_by_id_mock.called

    @patch.object(RAHandler, "get_rom_by_id", return_value=RAGameRom(ra_id=None))
    def test_update_rom_ra_id_persists_when_handler_disabled(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test that RetroAchievements ID persists when handler is disabled or game not found."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ra_id": str(MOCK_RA_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["ra_id"] == MOCK_RA_ID
        assert get_rom_by_id_mock.called

    @patch.object(RAHandler, "get_rom_by_id", return_value=RAGameRom(ra_id=None))
    def test_update_rom_ra_id_drops_the_previous_games_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """A relink RA can't resolve keeps the new id but none of the old game's data."""
        db_rom_handler.update_rom(
            rom.id,
            {
                "ra_id": 1,
                "ra_metadata": {
                    "achievements": [{"ra_id": 7, "points": 10}],
                    "genres": ["Platform"],
                    "hash_match": True,
                },
            },
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ra_id": str(MOCK_RA_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["ra_id"] == MOCK_RA_ID
        assert not body["merged_ra_metadata"]

    @patch.object(
        LaunchboxHandler,
        "get_rom_by_id",
        return_value=LaunchboxRom(launchbox_id=MOCK_LAUNCHBOX_ID),
    )
    def test_update_rom_launchbox_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating LaunchBox ID."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"launchbox_id": str(MOCK_LAUNCHBOX_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["launchbox_id"] == MOCK_LAUNCHBOX_ID
        assert get_rom_by_id_mock.called

    @patch.object(FSResourcesHandler, "store_media_file", new_callable=AsyncMock)
    @patch(
        "handler.metadata.launchbox_handler.media.get_preferred_media_types",
        return_value=[MetadataMediaType.VIDEO],
    )
    @patch(
        "handler.scan_handler.get_preferred_media_types",
        return_value=[MetadataMediaType.VIDEO],
    )
    @patch.object(
        LaunchboxHandler,
        "get_rom_by_id",
        return_value=LaunchboxRom(
            launchbox_id=MOCK_LAUNCHBOX_ID,
            launchbox_metadata={  # type: ignore[typeddict-item]
                "video_url": "launchbox-file://Videos/NES/Mario.mp4",
            },
        ),
    )
    def test_update_rom_launchbox_id_imports_local_video(
        self,
        get_rom_by_id_mock: AsyncMock,
        _get_preferred_endpoint_mock: AsyncMock,
        _get_preferred_media_mock: AsyncMock,
        store_media_file_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """A LaunchBox match with a local video resolves a path and copies the file."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"launchbox_id": str(MOCK_LAUNCHBOX_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["launchbox_id"] == MOCK_LAUNCHBOX_ID
        # get_rom_by_id must receive fs_name/platform_slug so local media resolves
        assert get_rom_by_id_mock.call_args.kwargs.get("fs_name") == rom.fs_name
        assert (
            get_rom_by_id_mock.call_args.kwargs.get("platform_slug")
            == rom.platform_slug
        )
        # populate_rom_specific_paths must have set video_path
        video_path = body["launchbox_metadata"].get("video_path", "")
        assert video_path.endswith("/video.mp4")
        # and the video file must have been copied into the resource store
        store_media_file_mock.assert_awaited_once()
        await_args = store_media_file_mock.await_args
        assert await_args is not None
        called_url, called_path = await_args.args
        assert called_url == "launchbox-file://Videos/NES/Mario.mp4"
        assert called_path == video_path

    @patch.object(FSResourcesHandler, "remove_directory", new_callable=AsyncMock)
    @patch.object(FSResourcesHandler, "remove_file", new_callable=AsyncMock)
    @patch.object(FSResourcesHandler, "store_media_file", new_callable=AsyncMock)
    @patch(
        "handler.metadata.launchbox_handler.media.get_preferred_media_types",
        return_value=[MetadataMediaType.BOX2D_BACK, MetadataMediaType.BOX3D],
    )
    @patch(
        "handler.scan_handler.get_preferred_media_types",
        return_value=[MetadataMediaType.BOX2D_BACK, MetadataMediaType.BOX3D],
    )
    @patch.object(
        LaunchboxHandler,
        "get_rom_by_id",
        return_value=LaunchboxRom(
            launchbox_id=MOCK_LAUNCHBOX_ID,
            launchbox_metadata={  # type: ignore[typeddict-item]
                "box2d_back_url": "https://images.launchbox-app.com/new-back.png",
                "box3d_url": "https://images.launchbox-app.com/new-3d.png",
            },
        ),
    )
    def test_update_rom_launchbox_id_keeps_media_shared_with_ss(
        self,
        _get_rom_by_id_mock: AsyncMock,
        _get_preferred_endpoint_mock: AsyncMock,
        _get_preferred_media_mock: AsyncMock,
        _store_media_file_mock: AsyncMock,
        remove_file_mock: AsyncMock,
        remove_directory_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Re-matching LaunchBox replaces only the box art ScreenScraper doesn't own."""
        back_path = f"roms/{rom.platform_id}/{rom.id}/box2d_back/box2d_back.png"
        box3d_path = f"roms/{rom.platform_id}/{rom.id}/box3d/box3d.png"
        db_rom_handler.update_rom(
            rom.id,
            {
                "launchbox_id": 1,
                "ss_metadata": {
                    "box2d_back_url": "https://screenscraper.example/back.png",
                    "box2d_back_path": back_path,
                },
                "launchbox_metadata": {
                    "box2d_back_url": "https://images.launchbox-app.com/old-back.png",
                    "box2d_back_path": back_path,
                    "box3d_url": "https://images.launchbox-app.com/old-3d.png",
                    "box3d_path": box3d_path,
                },
            },
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"launchbox_id": str(MOCK_LAUNCHBOX_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        removed = [call.args[0] for call in remove_file_mock.await_args_list]
        assert removed == [box3d_path]
        remove_directory_mock.assert_not_awaited()

    @patch.object(
        LaunchboxHandler,
        "get_rom_by_id",
        return_value=LaunchboxRom(launchbox_id=None),
    )
    def test_update_rom_launchbox_id_persists_when_handler_disabled(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test that LaunchBox ID persists when handler is disabled or game not found."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"launchbox_id": str(MOCK_LAUNCHBOX_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["launchbox_id"] == MOCK_LAUNCHBOX_ID
        assert get_rom_by_id_mock.called

    @patch.object(
        FlashpointHandler,
        "get_rom_by_id",
        return_value=FlashpointRom(flashpoint_id=str(MOCK_FLASHPOINT_ID)),
    )
    def test_update_rom_flashpoint_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating Flashpoint ID."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"flashpoint_id": str(MOCK_FLASHPOINT_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["flashpoint_id"] == str(MOCK_FLASHPOINT_ID)
        assert get_rom_by_id_mock.called

    @patch.object(
        FlashpointHandler,
        "get_rom_by_id",
        return_value=FlashpointRom(flashpoint_id=None),
    )
    def test_update_rom_flashpoint_id_persists_when_handler_disabled(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test that Flashpoint ID persists when handler is disabled or game not found."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"flashpoint_id": str(MOCK_FLASHPOINT_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["flashpoint_id"] == str(MOCK_FLASHPOINT_ID)
        assert get_rom_by_id_mock.called

    # These metadata sources are not called when updating roms
    def test_update_rom_sgdb_id(self, client: TestClient, access_token: str, rom: Rom):
        """Test updating SteamGridDB ID."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"sgdb_id": str(MOCK_SGDB_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["sgdb_id"] == MOCK_SGDB_ID

    def test_update_rom_hasheous_id(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        """Test updating Hasheous ID."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"hasheous_id": str(MOCK_HASHEOUS_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["hasheous_id"] == MOCK_HASHEOUS_ID

    @patch.object(
        HLTBHandler,
        "get_rom_by_id",
        return_value=HLTBRom(hltb_id=MOCK_HLTB_ID, hltb_metadata={"main_story": 92822}),
    )
    def test_update_rom_hltb_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """A hand-entered HowLongToBeat ID has to pull its times down with it."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"hltb_id": str(MOCK_HLTB_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["hltb_id"] == MOCK_HLTB_ID
        assert body["hltb_metadata"]["main_story"] == 92822
        assert get_rom_by_id_mock.called

    @patch.object(HLTBHandler, "get_rom_by_id", return_value=HLTBRom(hltb_id=None))
    def test_update_rom_hltb_id_persists_when_handler_disabled(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test that HLTB ID persists when handler is disabled or game not found."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"hltb_id": str(MOCK_HLTB_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["hltb_id"] == MOCK_HLTB_ID
        assert get_rom_by_id_mock.called

    @patch.object(
        SteamHandler,
        "get_rom_by_id",
        return_value=SteamRom(
            steam_id=MOCK_STEAM_ID, steam_metadata={"total_rating": "86"}
        ),
    )
    def test_update_rom_steam_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """A hand-entered Steam app ID has to pull its store payload down with it."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"steam_id": str(MOCK_STEAM_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["steam_id"] == MOCK_STEAM_ID
        assert body["steam_metadata"]["total_rating"] == "86"
        assert get_rom_by_id_mock.called

    @patch.object(
        SteamHandler,
        "get_rom_by_id",
        return_value=SteamRom(
            steam_id=MOCK_STEAM_ID,
            steam_metadata={
                "achievements": [
                    {
                        "api_name": "WIN",
                        "title": "Win",
                        "description": None,
                        "hidden": False,
                        "icon_url": "https://cdn.example/apps/400/a.jpg",
                        "icon_gray_url": "https://cdn.example/apps/400/a_gray.jpg",
                        "icon_file": "a.jpg",
                        "icon_gray_file": "a_gray.jpg",
                        "global_percent": 12.5,
                    }
                ]
            },
        ),
    )
    def test_update_rom_steam_id_stores_and_serves_achievement_icons(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        with patch.object(
            FSResourcesHandler, "store_achievement_image", new_callable=AsyncMock
        ) as store:
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data={"steam_id": str(MOCK_STEAM_ID)},
            )
        assert response.status_code == status.HTTP_200_OK

        icons_dir = f"roms/{rom.platform_id}/{rom.id}/steam/achievements"
        assert sorted(c.args for c in store.await_args_list) == [
            ("https://cdn.example/apps/400/a.jpg", f"{icons_dir}/a.jpg"),
            ("https://cdn.example/apps/400/a_gray.jpg", f"{icons_dir}/a_gray.jpg"),
        ]
        achievement = response.json()["steam_metadata"]["achievements"][0]
        assert achievement["icon_path"].endswith(f"{icons_dir}/a.jpg")
        assert achievement["icon_gray_path"].endswith(f"{icons_dir}/a_gray.jpg")
        assert achievement["global_percent"] == 12.5

    @patch.object(
        ArcadeDBHandler,
        "get_rom_by_id",
        return_value=ArcadeDBRom(
            arcadedb_id="sf2ce", arcadedb_metadata={"emulation_status": "GOOD"}
        ),
    )
    def test_update_rom_arcadedb_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """A typed romset name is refetched, and stored as the name the service gives back."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"arcadedb_id": "SF2CE"},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["arcadedb_id"] == "sf2ce"
        assert body["arcadedb_metadata"]["emulation_status"] == "GOOD"
        get_rom_by_id_mock.assert_called_once_with("SF2CE")

    @patch.object(
        ArcadeDBHandler, "get_rom_by_id", return_value=ArcadeDBRom(arcadedb_id=None)
    )
    def test_update_rom_rejects_an_arcadedb_id_longer_than_the_column(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"arcadedb_id": "a" * (ARCADEDB_ID_MAX_LENGTH + 1)},
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        get_rom_by_id_mock.assert_not_called()

    def test_update_rom_clears_the_arcadedb_match(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        db_rom_handler.update_rom(
            rom.id,
            {"arcadedb_id": "sf2ce", "arcadedb_metadata": {"emulation_status": "GOOD"}},
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"arcadedb_id": ""},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["arcadedb_id"] is None
        assert body["arcadedb_metadata"] == {}

    @patch.object(
        IfdbHandler,
        "get_rom_by_id",
        return_value=IfdbRom(
            ifdb_id="0dbnusxunq7fw5ro", ifdb_metadata={"genres": ["Cave crawl"]}
        ),
    )
    def test_update_rom_ifdb_id(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"ifdb_id": "0dbnusxunq7fw5ro"},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["ifdb_id"] == "0dbnusxunq7fw5ro"
        assert body["ifdb_metadata"]["genres"] == ["Cave crawl"]
        get_rom_by_id_mock.assert_called_once_with("0dbnusxunq7fw5ro")

    @patch.object(SteamHandler, "get_rom_by_id", return_value=SteamRom(steam_id=None))
    def test_update_rom_steam_id_persists_when_handler_disabled(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test that Steam ID persists when handler is disabled or game not found."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"steam_id": str(MOCK_STEAM_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["steam_id"] == MOCK_STEAM_ID
        assert get_rom_by_id_mock.called

    @pytest.mark.parametrize("steam_id", ["0", "-5"])
    @patch.object(SteamHandler, "get_rom_by_id", return_value=SteamRom(steam_id=None))
    def test_update_rom_non_positive_steam_id_clears_the_match(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
        steam_id: str,
    ):
        db_rom_handler.update_rom(rom.id, {"steam_id": MOCK_STEAM_ID})

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"steam_id": steam_id},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["steam_id"] is None
        assert not get_rom_by_id_mock.called

    @patch.object(
        SteamHandler,
        "get_rom_by_id",
        return_value=SteamRom(
            steam_id=MOCK_STEAM_ID,
            name="Portal 2",
            summary="The Perpetual Testing Initiative has been expanded.",
        ),
    )
    def test_update_rom_takes_the_summary_the_provider_fetched(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """The match picker sends no summary for a provider that lists none."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"steam_id": str(MOCK_STEAM_ID), "name": "Portal 2"},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["summary"] == "The Perpetual Testing Initiative has been expanded."

    @patch.object(
        FSResourcesHandler,
        "get_cover",
        new_callable=AsyncMock,
        return_value=("path/to/small.png", "path/to/big.png"),
    )
    @patch.object(
        SteamHandler,
        "get_rom_by_id",
        return_value=SteamRom(
            steam_id=MOCK_STEAM_ID, url_cover="https://cdn.example/header.jpg"
        ),
    )
    def test_update_rom_takes_the_cover_the_provider_fetched(
        self,
        get_rom_by_id_mock: AsyncMock,
        get_cover_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """A match whose row carried no artwork still gets the provider's."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"steam_id": str(MOCK_STEAM_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        assert response.json()["url_cover"] == "https://cdn.example/header.jpg"

    @patch.object(
        FSResourcesHandler,
        "get_cover",
        new_callable=AsyncMock,
        return_value=("path/to/small.png", "path/to/big.png"),
    )
    @patch.object(
        SteamHandler,
        "get_rom_by_id",
        return_value=SteamRom(
            steam_id=MOCK_STEAM_ID, url_cover="https://cdn.example/header.jpg"
        ),
    )
    def test_update_rom_leaves_a_locked_cover_to_the_user(
        self,
        get_rom_by_id_mock: AsyncMock,
        get_cover_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Hand-supplied artwork outranks whatever the provider fetched."""
        db_rom_handler.update_rom(
            rom.id, {"url_cover": "", "locked_fields": ["url_cover"]}
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"steam_id": str(MOCK_STEAM_ID)},
        )
        assert response.status_code == status.HTTP_200_OK

        assert response.json()["url_cover"] == ""
        refreshed = db_rom_handler.get_rom(rom.id)
        assert refreshed is not None
        assert refreshed.locked_fields == ["url_cover"]

    @patch.object(
        SteamHandler,
        "get_rom_by_id",
        return_value=SteamRom(
            steam_id=MOCK_STEAM_ID, steam_metadata={"total_rating": "86"}
        ),
    )
    def test_update_rom_clearing_steam_id_drops_its_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Clearing the ID has to take the stored store payload with it."""
        matched = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"steam_id": str(MOCK_STEAM_ID)},
        )
        assert matched.status_code == status.HTTP_200_OK
        assert matched.json()["steam_metadata"]["total_rating"] == "86"

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"steam_id": ""},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["steam_id"] is None
        assert body["steam_metadata"] == {}


# (id field, handler, form value, id the handler receives and the row stores)
REFETCH_CASES: list[tuple[str, type, str, int | str]] = [
    ("flashpoint_id", FlashpointHandler, "fp-game", "fp-game"),
    ("launchbox_id", LaunchboxHandler, "11", 11),
    ("ra_id", RAHandler, "12", 12),
    ("moby_id", MobyGamesHandler, "13", 13),
    ("ss_id", SSHandler, "14", 14),
    ("steam_id", SteamHandler, "15", 15),
    ("igdb_id", IGDBHandler, "16", 16),
    ("demozoo_id", DemozooHandler, "17", 17),
    ("pouet_id", PouetHandler, "18", 18),
    ("csdb_id", CsdbHandler, "19", 19),
    ("hltb_id", HLTBHandler, "20", 20),
]


def _metadata_field(id_field: str) -> str:
    return id_field.removesuffix("_id") + "_metadata"


class TestUpdateRomProviderRefetch:
    @pytest.mark.parametrize(
        ("id_field", "handler", "form_value", "stored_id"), REFETCH_CASES
    )
    def test_a_changed_id_refetches_that_provider(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        id_field: str,
        handler: type,
        form_value: str,
        stored_id: int | str,
    ):
        metadata_field = _metadata_field(id_field)
        with patch.object(
            handler,
            "get_rom_by_id",
            return_value={
                id_field: stored_id,
                metadata_field: {"marker": id_field},
                "summary": f"from {id_field}",
            },
        ) as get_rom_by_id:
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data={id_field: form_value},
            )
        assert response.status_code == status.HTTP_200_OK

        get_rom_by_id.assert_awaited_once()
        call = get_rom_by_id.await_args
        assert call is not None
        assert stored_id in (*call.args, *call.kwargs.values())
        refreshed = db_rom_handler.get_rom(rom.id)
        assert refreshed is not None
        assert getattr(refreshed, id_field) == stored_id
        assert getattr(refreshed, metadata_field)["marker"] == id_field
        assert refreshed.summary == f"from {id_field}"

    @pytest.mark.parametrize("id_field", ["demozoo_id", "pouet_id", "csdb_id"])
    def test_a_zero_scene_id_is_no_match(
        self, client: TestClient, access_token: str, rom: Rom, id_field: str
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={id_field: "0"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()[id_field] is None

    @pytest.mark.parametrize(
        ("id_field", "handler", "form_value", "stored_id"), REFETCH_CASES
    )
    def test_a_cleared_id_drops_that_providers_metadata(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        id_field: str,
        handler: type,
        form_value: str,
        stored_id: int | str,
    ):
        metadata_field = _metadata_field(id_field)
        db_rom_handler.update_rom(
            rom.id, {id_field: stored_id, metadata_field: {"marker": id_field}}
        )
        with patch.object(handler, "get_rom_by_id") as get_rom_by_id:
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data={id_field: ""},
            )
        assert response.status_code == status.HTTP_200_OK

        get_rom_by_id.assert_not_called()
        refreshed = db_rom_handler.get_rom(rom.id)
        assert refreshed is not None
        assert getattr(refreshed, id_field) is None
        assert getattr(refreshed, metadata_field) == {}

    @pytest.mark.parametrize(
        ("id_field", "handler", "form_value", "stored_id"), REFETCH_CASES
    )
    def test_a_missed_refetch_drops_the_previous_games_metadata(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        id_field: str,
        handler: type,
        form_value: str,
        stored_id: int | str,
    ):
        """The typed id is kept, but the old game's metadata must not ride along."""
        metadata_field = _metadata_field(id_field)
        previous_id = "fp-previous" if isinstance(stored_id, str) else 99
        db_rom_handler.update_rom(
            rom.id, {id_field: previous_id, metadata_field: {"marker": id_field}}
        )
        with patch.object(handler, "get_rom_by_id", return_value={}):
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data={id_field: form_value},
            )
        assert response.status_code == status.HTTP_200_OK

        refreshed = db_rom_handler.get_rom(rom.id)
        assert refreshed is not None
        assert getattr(refreshed, id_field) == stored_id
        assert getattr(refreshed, metadata_field) == {}

    def test_an_exhausted_screenscraper_drops_the_previous_games_metadata(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        db_rom_handler.update_rom(rom.id, {"ss_id": 99, "ss_metadata": {"marker": 1}})
        with patch.object(
            SSHandler,
            "get_rom_by_id",
            side_effect=ScreenScraperExhaustedError(SSRom(ss_id=None)),
        ):
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data={"ss_id": "14"},
            )
        assert response.status_code == status.HTTP_200_OK

        refreshed = db_rom_handler.get_rom(rom.id)
        assert refreshed is not None
        assert refreshed.ss_id == 14
        assert refreshed.ss_metadata == {}

    @pytest.mark.parametrize(
        ("id_field", "handler", "form_value", "stored_id"), REFETCH_CASES
    )
    def test_an_unchanged_id_is_not_refetched(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        id_field: str,
        handler: type,
        form_value: str,
        stored_id: int | str,
    ):
        db_rom_handler.update_rom(rom.id, {id_field: stored_id})
        with patch.object(handler, "get_rom_by_id") as get_rom_by_id:
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data={id_field: form_value},
            )
        assert response.status_code == status.HTTP_200_OK
        get_rom_by_id.assert_not_called()

    def test_a_padded_string_id_is_the_stored_one(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        db_rom_handler.update_rom(
            rom.id,
            {"flashpoint_id": "fp-game", "flashpoint_metadata": {"marker": 1}},
        )
        with patch.object(FlashpointHandler, "get_rom_by_id") as get_rom_by_id:
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data={"flashpoint_id": " fp-game "},
            )
        assert response.status_code == status.HTTP_200_OK

        get_rom_by_id.assert_not_called()
        refreshed = db_rom_handler.get_rom(rom.id)
        assert refreshed is not None
        assert refreshed.flashpoint_id == "fp-game"
        assert refreshed.flashpoint_metadata == {"marker": 1}

    @patch.object(
        IGDBHandler,
        "get_rom_by_id",
        return_value={"igdb_id": 16, "summary": "from IGDB"},
    )
    @patch.object(
        MobyGamesHandler,
        "get_rom_by_id",
        return_value={"moby_id": 13, "summary": "from MobyGames"},
    )
    def test_a_later_provider_wins_a_shared_field(
        self,
        _moby_mock: AsyncMock,
        _igdb_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """IGDB refetches after MobyGames, so its summary is the one kept."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"moby_id": "13", "igdb_id": "16"},
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["summary"] == "from IGDB"

    @pytest.mark.parametrize(
        ("id_field", "handler", "form_value", "stored_id"),
        # RetroAchievements takes no raw metadata from the form.
        [
            *(case for case in REFETCH_CASES if case[0] != "ra_id"),
            ("hasheous_id", None, "21", 21),
        ],
    )
    def test_raw_metadata_is_stored_when_the_refetch_misses(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        id_field: str,
        handler: type | None,
        form_value: str,
        stored_id: int | str,
    ):
        metadata_field = _metadata_field(id_field)
        data = {
            id_field: form_value,
            f"raw_{metadata_field}": json.dumps({"marker": "raw"}),
        }
        if handler is None:
            response = client.put(
                f"/api/roms/{rom.id}",
                headers={"Authorization": f"Bearer {access_token}"},
                data=data,
            )
        else:
            with patch.object(handler, "get_rom_by_id", return_value={}):
                response = client.put(
                    f"/api/roms/{rom.id}",
                    headers={"Authorization": f"Bearer {access_token}"},
                    data=data,
                )
        assert response.status_code == status.HTTP_200_OK

        refreshed = db_rom_handler.get_rom(rom.id)
        assert refreshed is not None
        assert getattr(refreshed, id_field) == stored_id
        assert getattr(refreshed, metadata_field)["marker"] == "raw"


class TestUpdateRawMetadata:
    @pytest.fixture
    def store_metadata_media_mock(self) -> Iterator[AsyncMock]:
        with (
            patch.object(
                FSResourcesHandler, "remove_stale_media", new_callable=AsyncMock
            ),
            patch.object(
                FSResourcesHandler,
                "store_metadata_media",
                new_callable=AsyncMock,
                return_value=False,
            ) as store_mock,
        ):
            yield store_mock

    @patch.object(
        IGDBHandler,
        "get_rom_by_id",
        return_value=IGDBRom(igdb_id=MOCK_IGDB_ID),
    )
    def test_update_raw_igdb_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating raw IGDB metadata."""
        raw_metadata = {
            "genres": ["Action"],
            "franchises": ["Metroid"],
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "igdb_id": str(MOCK_IGDB_ID),
                "raw_igdb_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["igdb_metadata"] is not None
        assert body["igdb_metadata"]["genres"] == ["Action"]
        assert body["igdb_metadata"]["franchises"] == ["Metroid"]

    @pytest.mark.usefixtures("store_metadata_media_mock")
    @patch.object(
        IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=MOCK_IGDB_ID)
    )
    def test_update_raw_igdb_metadata_drops_a_foreign_hero(
        self,
        _get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        raw_metadata = {
            "hero_url": "file://some/library/file.bin",
            "hero_path": f"roms/{rom.platform_id}/{rom.id + 1}/hero/hero.png",
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "igdb_id": str(MOCK_IGDB_ID),
                "raw_igdb_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        stored = response.json()["igdb_metadata"]
        assert "hero_url" not in stored
        assert stored["hero_path"] is None

    @patch.object(
        MobyGamesHandler,
        "get_rom_by_id",
        return_value=MobyGamesRom(moby_id=MOCK_MOBY_ID),
    )
    def test_update_raw_moby_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating raw MobyGames metadata."""
        raw_metadata = {
            "genres": ["Action", "Adventure"],
            "moby_score": "90",
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "moby_id": str(MOCK_MOBY_ID),
                "raw_moby_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["moby_metadata"] is not None
        assert body["moby_metadata"]["moby_score"] == "90"
        assert body["moby_metadata"]["genres"] == ["Action", "Adventure"]

    @patch.object(
        SSHandler,
        "get_rom_by_id",
        return_value=SSRom(ss_id=MOCK_SS_ID),
    )
    def test_update_raw_ss_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating raw ScreenScraper metadata."""
        raw_metadata = {
            "ss_score": "85",
            "alternative_names": ["Test SS Game"],
            "player_count": "1-4",
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "ss_id": str(MOCK_SS_ID),
                "raw_ss_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["ss_metadata"] is not None
        assert body["ss_metadata"]["ss_score"] == "85"
        assert body["ss_metadata"]["alternative_names"] == ["Test SS Game"]
        assert body["ss_metadata"]["player_count"] == "1-4"

    @patch.object(
        LaunchboxHandler,
        "get_rom_by_id",
        return_value=LaunchboxRom(launchbox_id=MOCK_LAUNCHBOX_ID),
    )
    def test_update_raw_launchbox_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating raw LaunchBox metadata."""
        raw_metadata = {
            "first_release_date": "1675814400",
            "max_players": 4,
            "release_type": "Single",
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "launchbox_id": str(MOCK_LAUNCHBOX_ID),
                "raw_launchbox_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["launchbox_metadata"] is not None
        assert body["launchbox_metadata"]["first_release_date"] == 1675814400
        assert body["launchbox_metadata"]["max_players"] == 4
        assert body["launchbox_metadata"]["release_type"] == "Single"

    @patch.object(SSHandler, "get_rom_by_id", return_value=SSRom(ss_id=MOCK_SS_ID))
    def test_update_raw_ss_metadata_keeps_only_the_roms_media_paths(
        self,
        get_rom_by_id_mock: AsyncMock,
        store_metadata_media_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        box2d = f"roms/{rom.platform_id}/{rom.id}/box2d/box2d.png"
        video = f"roms/{rom.platform_id}/{rom.id}/video/video.mp4"
        physical = f"roms/{rom.platform_id}/{rom.id}/physical"
        raw_metadata = {
            "box2d_url": "https://example.com/box2d.png",
            "box2d_path": box2d,
            "video_url": "https://example.com/video.mp4",
            "video_path": video,
            "fanart_url": "https://example.com/fanart.png",
            "fanart_path": f"roms/{rom.platform_id}/{rom.id}/fanart/x.html",
            "logo_url": "https://example.com/logo.png",
            "logo_path": f"roms/{rom.platform_id}/{rom.id + 1}/logo/logo.png",
            "marquee_url": "https://example.com/marquee.png",
            "marquee_path": f"roms/{rom.platform_id}/{rom.id}/logo/marquee.png",
            "bezel_url": "https://example.com/bezel.png",
            "bezel_path": f"roms/{rom.platform_id}/{rom.id}/bezel/../../x.png",
            "miximage_url": "https://example.com/miximage.png",
            "miximage_path": f"roms/{rom.platform_id}/{rom.id}/miximage/a\x00.png",
            "title_screen_url": "https://example.com/title_screen.png",
            "title_screen_path": (
                f"roms/{rom.platform_id}/{rom.id}/title_screen/{'a' * 300}.png"
            ),
            "physical_url": "https://example.com/physical.png",
            "physical_path": f"{physical}/physical.png",
            "physical_extra_discs": [
                {"disc": 2, "url": "https://example.com/2.png", "path": "x/2.png"},
                {
                    "disc": 3,
                    "url": "https://example.com/3.png",
                    "path": f"{physical}/physical_disc3.png",
                },
            ],
        }
        # The URLs are the rom's own, so only the paths are on trial. PostgreSQL
        # jsonb rejects the NUL byte, so the seed leaves the paths out.
        seeded = {k: v for k, v in raw_metadata.items() if not k.endswith("_path")}
        db_rom_handler.update_rom(rom.id, {"ss_metadata": seeded})

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "ss_id": str(MOCK_SS_ID),
                "raw_ss_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        stored = response.json()["ss_metadata"]
        assert stored["box2d_path"] == box2d
        assert stored["video_path"] == video
        assert stored["physical_path"] == f"{physical}/physical.png"
        for key in (
            "fanart_path",
            "logo_path",
            "marquee_path",
            "bezel_path",
            "miximage_path",
            "title_screen_path",
        ):
            assert stored[key] is None
        assert [disc["path"] for disc in stored["physical_extra_discs"]] == [
            None,
            f"{physical}/physical_disc3.png",
        ]
        fetched = store_metadata_media_mock.call_args_list[0].args[0]
        assert fetched["fanart_path"] is None

    @patch.object(SSHandler, "get_rom_by_id", return_value=SSRom(ss_id=MOCK_SS_ID))
    def test_update_raw_ss_metadata_keeps_only_the_roms_media_urls(
        self,
        get_rom_by_id_mock: AsyncMock,
        store_metadata_media_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        folder = f"roms/{rom.platform_id}/{rom.id}"
        box2d_url = "https://example.com/box2d.png"
        disc2 = {"disc": 2, "url": "https://example.com/2.png", "path": None}
        db_rom_handler.update_rom(
            rom.id,
            {"ss_metadata": {"box2d_url": box2d_url, "physical_extra_discs": [disc2]}},
        )
        raw_metadata = {
            "box2d_url": box2d_url,
            "box2d_path": f"{folder}/box2d/box2d.png",
            "fanart_url": "file://some/library/file.bin",
            "fanart_path": f"{folder}/fanart/fanart.png",
            "video_url": "http://10.0.0.1/internal.mp4",
            "video_path": f"{folder}/video/video.mp4",
            "physical_extra_discs": [
                disc2,
                {"disc": 3, "url": "http://10.0.0.1/3.png", "path": None},
            ],
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "ss_id": str(MOCK_SS_ID),
                "raw_ss_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        stored = response.json()["ss_metadata"]
        assert stored["box2d_url"] == box2d_url
        assert "fanart_url" not in stored
        assert "video_url" not in stored
        assert stored["physical_extra_discs"] == [disc2]
        fetched = store_metadata_media_mock.call_args_list[0].args[0]
        assert "fanart_url" not in fetched

    @pytest.mark.usefixtures("store_metadata_media_mock")
    @patch.object(
        LaunchboxHandler,
        "get_rom_by_id",
        return_value=LaunchboxRom(launchbox_id=MOCK_LAUNCHBOX_ID),
    )
    def test_update_raw_launchbox_metadata_keeps_only_the_roms_media_paths(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        raw_metadata = {
            "box3d_url": "https://example.com/box3d.png",
            "box3d_path": (
                f"roms/{rom.platform_id}/{rom.id}/box3d/box3d.png/../../../../index.html"
            ),
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "launchbox_id": str(MOCK_LAUNCHBOX_ID),
                "raw_launchbox_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert response.json()["launchbox_metadata"]["box3d_path"] is None

    @pytest.mark.parametrize(
        "raw_metadata",
        [
            ["box2d_path"],
            {"physical_extra_discs": ["roms/1/1/physical/x.png"]},
            {"box2d_url": 5, "box2d_path": "roms/1/1/box2d/box2d.png"},
        ],
    )
    @patch.object(SSHandler, "get_rom_by_id", return_value=SSRom(ss_id=MOCK_SS_ID))
    def test_update_rom_rejects_malformed_raw_ss_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        raw_metadata: Any,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "ss_id": str(MOCK_SS_ID),
                "raw_ss_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT

    def test_update_raw_hasheous_metadata(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        """Test updating raw Hasheous metadata."""
        raw_metadata = {
            "tosec_match": True,
            "mame_arcade_match": False,
            "mame_mess_match": True,
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "hasheous_id": str(MOCK_HASHEOUS_ID),
                "raw_hasheous_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["hasheous_metadata"] is not None
        assert body["hasheous_metadata"]["tosec_match"] is True
        assert body["hasheous_metadata"]["mame_arcade_match"] is False
        assert body["hasheous_metadata"]["mame_mess_match"] is True

    @patch.object(
        FlashpointHandler,
        "get_rom_by_id",
        return_value=FlashpointRom(flashpoint_id=str(MOCK_FLASHPOINT_ID)),
    )
    def test_update_raw_flashpoint_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating raw Flashpoint metadata."""
        raw_metadata = {
            "franchises": ["Metroid"],
            "companies": ["Nintendo"],
            "source": "Flashpoint",
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "flashpoint_id": str(MOCK_FLASHPOINT_ID),
                "raw_flashpoint_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["flashpoint_metadata"] is not None
        assert body["flashpoint_metadata"]["franchises"] == ["Metroid"]
        assert body["flashpoint_metadata"]["companies"] == ["Nintendo"]
        assert body["flashpoint_metadata"]["source"] == "Flashpoint"

    @patch.object(
        HLTBHandler, "get_rom_by_id", return_value=HLTBRom(hltb_id=MOCK_HLTB_ID)
    )
    def test_update_raw_hltb_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating raw HowLongToBeat metadata."""
        raw_metadata = {
            "main_story": 10000,
            "main_story_count": 1,
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "hltb_id": str(MOCK_HLTB_ID),
                "raw_hltb_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["hltb_metadata"] is not None
        assert body["hltb_metadata"]["main_story"] == 10000
        assert body["hltb_metadata"]["main_story_count"] == 1

    @patch.object(
        SteamHandler, "get_rom_by_id", return_value=SteamRom(steam_id=MOCK_STEAM_ID)
    )
    def test_update_raw_steam_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating raw Steam metadata."""
        raw_metadata = {
            "total_rating": "91",
            "genres": ["Action"],
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "steam_id": str(MOCK_STEAM_ID),
                "raw_steam_metadata": json.dumps(raw_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["steam_metadata"] is not None
        assert body["steam_metadata"]["total_rating"] == "91"
        assert body["steam_metadata"]["genres"] == ["Action"]

    # Tests for combined updates
    @patch.object(
        IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=MOCK_IGDB_ID)
    )
    def test_update_rom_metadata_id_and_raw_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating both metadata ID and raw metadata in the same request."""
        raw_igdb_metadata = {
            "genres": ["Action"],
            "franchises": ["Metroid"],
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "igdb_id": str(MOCK_IGDB_ID),
                "raw_igdb_metadata": json.dumps(raw_igdb_metadata),
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert get_rom_by_id_mock.called

        body = response.json()
        assert body["igdb_id"] == MOCK_IGDB_ID
        assert body["igdb_metadata"] is not None
        assert body["igdb_metadata"]["genres"] == ["Action"]
        assert body["igdb_metadata"]["franchises"] == ["Metroid"]

    @patch.object(
        IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=MOCK_IGDB_ID)
    )
    @patch.object(
        MobyGamesHandler,
        "get_rom_by_id",
        return_value=MobyGamesRom(moby_id=MOCK_MOBY_ID),
    )
    @patch.object(SSHandler, "get_rom_by_id", return_value=SSRom(ss_id=MOCK_SS_ID))
    def test_update_rom_multiple_metadata_ids(
        self,
        igdb_get_rom_by_id_mock: AsyncMock,
        moby_get_rom_by_id_mock: AsyncMock,
        ss_get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating multiple metadata IDs in the same request."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "igdb_id": str(MOCK_IGDB_ID),
                "moby_id": str(MOCK_MOBY_ID),
                "ss_id": str(MOCK_SS_ID),
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert igdb_get_rom_by_id_mock.called
        assert moby_get_rom_by_id_mock.called
        assert ss_get_rom_by_id_mock.called

        body = response.json()
        assert body["igdb_id"] == MOCK_IGDB_ID
        assert body["moby_id"] == MOCK_MOBY_ID
        assert body["ss_id"] == MOCK_SS_ID

    @patch.object(
        IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=MOCK_IGDB_ID)
    )
    @patch.object(
        MobyGamesHandler,
        "get_rom_by_id",
        return_value=MobyGamesRom(moby_id=MOCK_MOBY_ID),
    )
    @patch.object(SSHandler, "get_rom_by_id", return_value=SSRom(ss_id=MOCK_SS_ID))
    def test_update_rom_multiple_raw_metadata(
        self,
        igdb_get_rom_by_id_mock: AsyncMock,
        moby_get_rom_by_id_mock: AsyncMock,
        ss_get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test updating multiple raw metadata fields in the same request."""
        raw_igdb = {
            "genres": ["Action"],
            "franchises": ["Metroid"],
        }
        raw_moby = {
            "genres": ["Action", "Adventure"],
            "moby_score": "90",
        }
        raw_ss = {
            "ss_score": "85",
            "alternative_names": ["Test SS Game"],
        }

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "igdb_id": str(MOCK_IGDB_ID),
                "moby_id": str(MOCK_MOBY_ID),
                "ss_id": str(MOCK_SS_ID),
                "raw_igdb_metadata": json.dumps(raw_igdb),
                "raw_moby_metadata": json.dumps(raw_moby),
                "raw_ss_metadata": json.dumps(raw_ss),
            },
        )
        assert response.status_code == status.HTTP_200_OK
        assert igdb_get_rom_by_id_mock.called
        assert moby_get_rom_by_id_mock.called
        assert ss_get_rom_by_id_mock.called

        body = response.json()
        assert body["igdb_metadata"] is not None
        assert body["igdb_metadata"]["genres"] == ["Action"]
        assert body["igdb_metadata"]["franchises"] == ["Metroid"]

        assert body["moby_metadata"] is not None
        assert body["moby_metadata"]["genres"] == ["Action", "Adventure"]
        assert body["moby_metadata"]["moby_score"] == "90"

        assert body["ss_metadata"] is not None
        assert body["ss_metadata"]["ss_score"] == "85"
        assert body["ss_metadata"]["alternative_names"] == ["Test SS Game"]

    # Tests for invalid JSON handling
    def test_update_rom_invalid_json_raw_metadata(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test that invalid JSON in raw metadata is handled gracefully."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"raw_igdb_metadata": "invalid json {["},
        )
        # Should still succeed, but raw metadata should not be updated
        assert response.status_code == status.HTTP_200_OK
        # The invalid JSON should be ignored, so igdb_metadata should remain unchanged
        body = response.json()
        assert body["igdb_metadata"] == {}

    def test_update_rom_empty_raw_metadata(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        """Test that empty raw metadata is handled correctly."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={"raw_igdb_metadata": ""},
        )
        assert response.status_code == status.HTTP_200_OK
        # Empty string should be ignored, so igdb_metadata should remain unchanged
        body = response.json()
        assert body["igdb_metadata"] == {}


class TestUnmatchMetadata:
    @patch.object(
        IGDBHandler, "get_rom_by_id", return_value=IGDBRom(igdb_id=MOCK_IGDB_ID)
    )
    def test_update_rom_unmatch_metadata(
        self,
        get_rom_by_id_mock: AsyncMock,
        client: TestClient,
        access_token: str,
        rom: Rom,
    ):
        """Test the unmatch_metadata functionality that clears all metadata."""
        # Verify the ROM has existing metadata
        initial_response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            data={
                "igdb_id": str(MOCK_IGDB_ID),
                "name_sort_key": "Imported sort title",
            },
        )
        assert initial_response.status_code == status.HTTP_200_OK
        assert get_rom_by_id_mock.called

        initial_body = initial_response.json()
        assert initial_body["igdb_id"] == MOCK_IGDB_ID
        assert initial_body["igdb_metadata"] is not None
        assert initial_body["name_sort_key"] == compute_name_sort_key(
            "Imported sort title"
        )

        # Now unmatch all metadata
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"unmatch_metadata": True},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()

        assert body["igdb_id"] is None
        assert body["moby_id"] is None
        assert body["ss_id"] is None
        assert body["ra_id"] is None
        assert body["launchbox_id"] is None
        assert body["hasheous_id"] is None
        assert body["tgdb_id"] is None
        assert body["flashpoint_id"] is None
        assert body["hltb_id"] is None
        assert body["steam_id"] is None

        assert body["name"] == rom.fs_name
        assert body["name_sort_key"] == compute_name_sort_key(rom.fs_name)
        assert body["summary"] == ""
        assert body["url_cover"] == ""
        assert body["slug"] == ""

        assert body["igdb_metadata"] == {}
        assert body["moby_metadata"] == {}
        assert body["ss_metadata"] == {}
        assert body["merged_ra_metadata"] == {}  # Special case
        assert body["launchbox_metadata"] == {}
        assert body["hasheous_metadata"] == {}
        assert body["flashpoint_metadata"] == {}
        assert body["hltb_metadata"] == {}
        assert body["steam_metadata"] == {}

    def test_update_rom_unmatch_metadata_with_other_data(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        """Test that unmatch_metadata works even when other data is provided."""
        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"unmatch_metadata": True},
            data={
                "igdb_id": str(MOCK_IGDB_ID),  # This should be ignored
                "name": "Should be ignored",  # This should be ignored
                "summary": "Should be ignored",  # This should be ignored
            },
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()

        # All metadata should still be cleared despite other data being provided
        assert body["igdb_id"] is None
        assert body["name"] == rom.fs_name
        assert body["summary"] == ""

    def test_update_rom_unmatch_metadata_clears_every_match_id(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        """Ids the edit form doesn't expose (gamelist) still keep a rom identified."""
        db_rom_handler.update_rom(
            rom.id,
            {
                "gamelist_id": "./Mario Kart 64.z64",
                "libretro_id": "Mario Kart 64 (USA)",
                "csdb_id": 42,
            },
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"unmatch_metadata": True},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["gamelist_id"] is None
        assert body["libretro_id"] is None
        assert body["csdb_id"] is None

        unmatched = db_rom_handler.get_rom(rom.id)
        assert unmatched is not None
        assert not unmatched.is_identified

    @pytest.mark.parametrize(
        "manual, kept_path",
        [
            ({"url_manual": "https://ss.fr/manual?id=1"}, ""),
            (
                {
                    "url_manual": "https://ss.fr/manual?id=1",
                    "locked_fields": ["url_manual"],
                },
                "roms/1/1/manual/1.pdf",
            ),
            ({"url_manual": ""}, "roms/1/1/manual/1.pdf"),
        ],
        ids=["scraped", "uploaded-over-scraped", "uploaded"],
    )
    def test_update_rom_unmatch_metadata_drops_only_a_scraped_manual(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        manual: dict[str, Any],
        kept_path: str,
    ):
        db_rom_handler.update_rom(
            rom.id, {"path_manual": "roms/1/1/manual/1.pdf", **manual}
        )

        response = client.put(
            f"/api/roms/{rom.id}",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"unmatch_metadata": True},
        )
        assert response.status_code == status.HTTP_200_OK

        body = response.json()
        assert body["url_manual"] == ""
        assert body["path_manual"] == kept_path


def test_rom_filters_stay_individual_query_parameters(client: TestClient):
    """The filter model must reach clients as one parameter per field.

    FastAPI expands a Pydantic query model only when it is a route's sole query
    parameter, and `/api/roms` has several others, so the fields are carried by
    a dependency built from the model. Were that to collapse, the route would
    document (and accept) a single `filters` parameter instead, which the
    generated frontend client is built from.
    """
    schema = cast(FastAPI, client.app).openapi()
    parameters = schema["paths"]["/api/roms"]["get"]["parameters"]
    names = {parameter["name"] for parameter in parameters}

    assert "filters" not in names
    assert {"genres", "genres_logic", "matched", "platform_ids"} <= names


def test_get_rom_by_metadata_provider_skips_a_hidden_rom_sharing_the_id(
    client: TestClient,
    viewer_access_token: str,
    viewer_user: User,
    rom: Rom,
    second_rom: Rom,
) -> None:
    for shared in (rom, second_rom):
        db_rom_handler.update_rom(shared.id, {"gog_id": 1207664663})
    hide(PermEntity.ROMS, rom.id, user_id=viewer_user.id)

    response = client.get(
        "/api/roms/by-metadata-provider",
        params={"gog_id": 1207664663},
        headers={"Authorization": f"Bearer {viewer_access_token}"},
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["id"] == second_rom.id


def test_a_changed_rating_checks_who_is_playing(
    client: TestClient, access_token: str, rom: Rom, mocker: MockerFixture
):
    close = mocker.patch("endpoints.roms.close_unplayable_games", AsyncMock())

    def edit(**request: Any) -> int:
        client.put(
            f"/api/roms/{rom.id}", headers=bearer(access_token), **request
        ).raise_for_status()
        calls: int = close.call_count
        close.reset_mock()
        return calls

    rated = {"raw_manual_metadata": json.dumps({"age_ratings": ["PEGI:18"]})}
    assert edit(data=rated) == 1
    assert edit(data={"summary": "Another"}) == 0
    # Losing the rating hides it from users who may not see unrated games.
    assert edit(data={"raw_manual_metadata": json.dumps({"age_ratings": []})}) == 1


class TestContentCategoryFilters:
    @pytest.fixture
    def categorized_rom(self, multi_file_rom: Rom) -> Rom:
        """Two discs outside any category folder, and one file in each of four folders."""
        for file_name, folder, category in (
            ("bonus.bin", "game", RomFileCategory.GAME),
            ("update.pkg", "update", RomFileCategory.UPDATE),
            ("manual.pdf", "manual", RomFileCategory.MANUAL),
            ("theme.mp3", "soundtrack", RomFileCategory.SOUNDTRACK),
        ):
            db_rom_handler.add_rom_file(
                RomFile(
                    rom_id=multi_file_rom.id,
                    file_name=file_name,
                    file_path=f"{multi_file_rom.full_path}/{folder}",
                    file_size_bytes=1,
                    category=category,
                )
            )
        rom = db_rom_handler.get_rom(multi_file_rom.id)
        assert rom is not None
        return rom

    def _request(
        self,
        client: TestClient,
        token: str,
        rom: Rom,
        params: dict[str, str],
        method: str = "GET",
    ) -> Response:
        return client.request(
            method,
            f"/api/roms/{rom.id}/content/{rom.fs_name}",
            headers=bearer(token),
            params=params,
            follow_redirects=False,
        )

    @pytest.mark.parametrize(
        ("params", "expected"),
        [
            (
                {},
                {
                    "bonus.bin",
                    "disc1.bin",
                    "disc2.bin",
                    "manual.pdf",
                    "theme.mp3",
                    "update.pkg",
                },
            ),
            (
                {"include_categories": "game"},
                {"bonus.bin", "disc1.bin", "disc2.bin"},
            ),
            (
                {"include_categories": "update, manual"},
                {"manual.pdf", "update.pkg"},
            ),
            (
                {"exclude_categories": "manual,soundtrack"},
                {"bonus.bin", "disc1.bin", "disc2.bin", "update.pkg"},
            ),
            (
                {"exclude_categories": "game"},
                {"manual.pdf", "theme.mp3", "update.pkg"},
            ),
            (
                {
                    "include_categories": "manual,soundtrack,update",
                    "exclude_categories": "manual",
                },
                {"theme.mp3", "update.pkg"},
            ),
        ],
    )
    def test_the_zip_holds_the_selected_files(
        self,
        client: TestClient,
        access_token: str,
        categorized_rom: Rom,
        params: dict[str, str],
        expected: set[str],
    ):
        response = self._request(client, access_token, categorized_rom, params)

        assert response.status_code == status.HTTP_200_OK
        names = {f.file_name for f in categorized_rom.files}
        assert {name for name in names if name in response.text} == expected

    def test_the_playlist_lists_only_the_selected_discs(
        self, client: TestClient, access_token: str, categorized_rom: Rom
    ):
        game = self._request(
            client, access_token, categorized_rom, {"include_categories": "game"}
        )
        extras = self._request(
            client, access_token, categorized_rom, {"exclude_categories": "game,update"}
        )

        playlist = _generated_playlist(game.text)
        assert playlist is not None
        assert "disc1.bin" in playlist
        assert "update.pkg" not in playlist
        assert _generated_playlist(extras.text) is None

    def test_file_ids_and_categories_both_apply(
        self, client: TestClient, access_token: str, categorized_rom: Rom
    ):
        ids = {f.file_name: f.id for f in categorized_rom.files}

        response = self._request(
            client,
            access_token,
            categorized_rom,
            {
                "file_ids": f"{ids['disc1.bin']},{ids['manual.pdf']}",
                "include_categories": "game",
            },
        )

        assert response.status_code == status.HTTP_200_OK
        assert response.headers["X-Accel-Redirect"].endswith("/disc1.bin")

    @pytest.mark.parametrize(
        ("params", "expected_status"),
        [
            ({"include_categories": "game"}, status.HTTP_200_OK),
            ({"include_categories": "manual"}, status.HTTP_200_OK),
            ({"include_categories": "game,nope"}, status.HTTP_400_BAD_REQUEST),
            ({"exclude_categories": "nope"}, status.HTTP_400_BAD_REQUEST),
            ({"include_categories": "dlc"}, status.HTTP_404_NOT_FOUND),
            (
                {"include_categories": "manual", "exclude_categories": "manual"},
                status.HTTP_404_NOT_FOUND,
            ),
            # One file can be converted, several can't.
            (
                {"exclude_categories": "manual", "format": "iso"},
                status.HTTP_406_NOT_ACCEPTABLE,
            ),
            ({"include_categories": "manual", "format": "pdf"}, status.HTTP_200_OK),
        ],
    )
    def test_get_and_head_agree(
        self,
        client: TestClient,
        access_token: str,
        categorized_rom: Rom,
        params: dict[str, str],
        expected_status: int,
    ):
        get = self._request(client, access_token, categorized_rom, params)
        head = self._request(client, access_token, categorized_rom, params, "HEAD")

        assert get.status_code == head.status_code == expected_status
        for header in ("X-Accel-Redirect", "Content-Disposition"):
            assert get.headers.get(header) == head.headers.get(header)

    def test_an_unknown_category_is_named(
        self, client: TestClient, access_token: str, categorized_rom: Rom
    ):
        response = self._request(
            client, access_token, categorized_rom, {"include_categories": "game,nope"}
        )

        assert response.json()["detail"].startswith("Unknown file category: nope.")

    def test_a_resumable_zip_holds_only_the_selected_files(
        self,
        client: TestClient,
        access_token: str,
        categorized_rom: Rom,
        mocker: MockerFixture,
    ):
        resolve = mocker.patch(
            "endpoints.roms.resolve_cached_zip", AsyncMock(return_value=None)
        )

        client.get(
            f"/api/roms/{categorized_rom.id}/content/{categorized_rom.fs_name}",
            headers={**bearer(access_token), "Range": "bytes=0-"},
            params={"exclude_categories": "game"},
        )

        assert resolve.await_args is not None
        entries = resolve.await_args.args[1]
        assert {Path(entry.download_name).name for entry in entries} == {
            "manual.pdf",
            "theme.mp3",
            "update.pkg",
        }
