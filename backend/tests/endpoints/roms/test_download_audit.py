from fastapi import status
from fastapi.testclient import TestClient
from tests.audit_events import recorded_events
from tests.auth_helpers import bearer

from endpoints import roms as rom_endpoints
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_audit_event_handler,
    db_collection_handler,
    db_rom_handler,
)
from models.collection import Collection
from models.platform import Platform
from models.rom import Rom, RomFile, RomFileCategory
from models.user import User


class TestRomContent:
    def test_a_download_is_recorded_once(
        self, client: TestClient, access_token: str, rom: Rom, rom_file: RomFile
    ):
        for _ in range(2):
            response = client.get(
                f"/api/roms/{rom.id}/content/test_rom.zip",
                headers=bearer(access_token),
                follow_redirects=False,
            )
            assert response.status_code == status.HTTP_200_OK

        [event] = recorded_events()
        assert event.action == "rom.download"
        assert event.actor_name == "test_admin"
        assert (event.target_type, event.target_id) == ("rom", str(rom.id))
        assert event.data["file_name"] == "test_rom.zip"

    def test_a_category_filtered_download_is_its_own_selection(
        self, client: TestClient, access_token: str, multi_file_rom: Rom
    ):
        manual = db_rom_handler.add_rom_file(
            RomFile(
                rom_id=multi_file_rom.id,
                file_name="manual.pdf",
                file_path=f"{multi_file_rom.full_path}/manual",
                file_size_bytes=1,
                category=RomFileCategory.MANUAL,
            )
        )
        for params in (
            {},
            {"include_categories": "manual"},
            {"exclude_categories": "manual"},
        ):
            response = client.get(
                f"/api/roms/{multi_file_rom.id}/content/game",
                params=params,
                headers=bearer(access_token),
                follow_redirects=False,
            )
            assert response.status_code == status.HTTP_200_OK

        events = recorded_events()
        assert len(events) == 3
        filters = [
            (event.data["include_categories"], event.data["exclude_categories"])
            for event in events
        ]
        assert sorted(filters, key=str) == sorted(
            [(None, None), (["manual"], None), (None, ["manual"])], key=str
        )
        selections = [event.data["file_ids"] for event in events]
        assert None in selections
        assert [manual.id] in selections
        assert sorted(f.id for f in multi_file_rom.files) in [
            sorted(ids) for ids in selections if ids
        ]

    def test_a_players_fetch_is_a_player_load(
        self, client: TestClient, access_token: str, rom: Rom, rom_file: RomFile
    ):
        for purpose in ("play", "download"):
            response = client.get(
                f"/api/roms/{rom.id}/content/test_rom.zip",
                params={"purpose": purpose},
                headers=bearer(access_token),
                follow_redirects=False,
            )
            assert response.status_code == status.HTTP_200_OK

        assert sorted(event.action for event in recorded_events()) == [
            "rom.download",
            "rom.player_load",
        ]

    def test_a_file_missing_from_disk_is_not_a_download(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        rom_file: RomFile,
        mocker,
    ):
        mocker.patch.object(rom_endpoints, "DEV_MODE", True)

        response = client.get(
            f"/api/roms/{rom.id}/content/test_rom.zip",
            headers=bearer(access_token),
            follow_redirects=False,
        )

        assert response.status_code == status.HTTP_404_NOT_FOUND
        assert recorded_events() == []

    def test_a_resumed_transfer_is_not_a_new_download(
        self, client: TestClient, access_token: str, rom: Rom, rom_file: RomFile
    ):
        client.get(
            f"/api/roms/{rom.id}/content/test_rom.zip",
            headers={**bearer(access_token), "Range": "bytes=1024-"},
            follow_redirects=False,
        )

        assert recorded_events() == []

    def test_a_head_request_is_not_a_download(
        self, client: TestClient, access_token: str, rom: Rom, rom_file: RomFile
    ):
        client.head(
            f"/api/roms/{rom.id}/content/test_rom.zip",
            headers=bearer(access_token),
            follow_redirects=False,
        )

        assert recorded_events() == []

    def test_a_failing_recorder_still_serves_the_file(
        self,
        client: TestClient,
        access_token: str,
        rom: Rom,
        rom_file: RomFile,
        mocker,
    ):
        mocker.patch.object(
            db_audit_event_handler, "add_events", side_effect=RuntimeError("down")
        )

        response = client.get(
            f"/api/roms/{rom.id}/content/test_rom.zip",
            headers=bearer(access_token),
            follow_redirects=False,
        )

        assert response.status_code == status.HTTP_200_OK


class TestRomFileContent:
    def _add_file(self, rom: Rom, name: str, category: RomFileCategory) -> RomFile:
        return db_rom_handler.add_rom_file(
            RomFile(
                rom_id=rom.id,
                file_name=name,
                file_path=f"{rom.fs_path}/{rom.fs_name}",
                file_size_bytes=10,
                category=category,
            )
        )

    def test_a_game_file_is_a_download(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        file = self._add_file(rom, "game.bin", RomFileCategory.GAME)

        client.get(
            f"/api/roms/{file.id}/files/content/game.bin",
            headers=bearer(access_token),
        )

        [event] = recorded_events()
        assert event.action == "rom.download"
        assert event.data["file_ids"] == [file.id]

    def test_a_manual_read_in_the_viewer_is_not(
        self, client: TestClient, access_token: str, rom: Rom
    ):
        file = self._add_file(rom, "manual.pdf", RomFileCategory.MANUAL)

        client.get(
            f"/api/roms/{file.id}/files/content/manual.pdf",
            headers=bearer(access_token),
        )

        assert recorded_events() == []


def test_a_bulk_download_is_one_event_on_its_platform(
    client: TestClient, access_token: str, platform: Platform, rom_file: RomFile
):
    response = client.get(
        "/api/roms/download",
        params={"platform_id": platform.id},
        headers=bearer(access_token),
    )

    assert response.status_code == status.HTTP_200_OK
    [event] = recorded_events()
    assert event.action == "rom.bulk_download"
    assert (event.target_type, event.target_id) == ("platform", str(platform.id))
    assert event.data["count"] == 1


def test_someone_elses_private_collection_is_not_downloaded(
    client: TestClient,
    access_token: str,
    editor_user: User,
    rom: Rom,
    rom_file: RomFile,
):
    private = db_collection_handler.add_collection(
        Collection(
            name="Secret shelf",
            description="",
            is_public=False,
            is_favorite=False,
            user_id=editor_user.id,
        ),
        visibility=UNRESTRICTED,
    )
    db_collection_handler.add_roms_to_collection(
        private.id, [rom.id], visibility=UNRESTRICTED
    )

    response = client.get(
        "/api/roms/download",
        params={"collection_id": private.id},
        headers=bearer(access_token),
    )

    assert response.status_code == 404
    assert recorded_events() == []
