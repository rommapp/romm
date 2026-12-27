import importlib
from pathlib import Path

import pytest
from fastapi import FastAPI, status
from fastapi.testclient import TestClient
from tests.auth_helpers import bearer
from tests.factories import make_pkg_header, make_platform, make_rom
from tests.timezones import local_timezone

from endpoints.feeds import format_release_date
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import db_platform_handler, db_rom_handler
from handler.filesystem import fs_rom_handler
from models.platform import Platform
from models.rom import Rom, RomFile, RomFileCategory
from models.user import User
from utils.platform_slugs import UniversalPlatformSlug as UPS


def test_webrcade_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id,
        {"name": "Nintendo Entertainment System", "slug": UPS.NES, "fs_slug": UPS.NES},
    )
    rom = db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Super Test Bros",
            "fs_name": "Super Test Bros.zip",
            "fs_name_no_tags": "Super Test Bros",
            "fs_name_no_ext": "Super Test Bros",
            "fs_extension": "zip",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )

    response = client.get(
        "/api/feeds/webrcade",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert body["title"] == "RomM Feed"
    assert len(body["categories"]) == 1
    assert body["categories"][0]["title"] == platform.name
    assert len(body["categories"][0]["items"]) == 1


def test_webrcade_feed_skips_roms_without_a_file(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id,
        {"name": "Nintendo Entertainment System", "slug": UPS.NES, "fs_slug": UPS.NES},
    )
    db_rom_handler.update_rom(rom.id, {"platform_id": platform.id})
    make_rom(
        platform,
        "Physical Game",
        fs_extension="",
        fs_path=f"{platform.slug}/roms/.physical",
        fs_size_bytes=0,
        is_physical=True,
    )
    make_rom(platform, "Gone Game", fs_size_bytes=123, missing_from_fs=True)

    response = client.get(
        "/api/feeds/webrcade",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    items = response.json()["categories"][0]["items"]
    assert [item["title"] for item in items] == [rom.name]


def _make_switch_rom(platform: Platform, rom: Rom, file_name: str) -> None:
    platform = db_platform_handler.update_platform(
        platform.id,
        {"name": "Nintendo Switch", "slug": UPS.SWITCH, "fs_slug": UPS.SWITCH},
    )
    rom = db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test Switch",
            "fs_name": "Test Switch.nsp",
            "fs_name_no_tags": "Test Switch",
            "fs_name_no_ext": "Test Switch",
            "fs_extension": "nsp",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name=file_name,
            file_path=rom.fs_path,
            file_size_bytes=456,
            sha1_hash="beadfeed",
        )
    )


@pytest.mark.parametrize("file_name", ["Test Switch.nsp", "Test Switch.NSP"])
def test_tinfoil_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom, file_name: str
):
    _make_switch_rom(platform, rom, file_name)

    response = client.get(
        "/api/feeds/tinfoil?slug=switch",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert len(body["files"]) == 1
    assert body["files"][0]["size"] > 0


def test_tinfoil_feed_accepts_basic_auth(
    client: TestClient, viewer_user: User, platform: Platform, rom: Rom
):
    _make_switch_rom(platform, rom, "Test Switch.nsp")

    # Tinfoil sends the shop's username and password as HTTP Basic credentials.
    response = client.get(
        "/api/feeds/tinfoil?slug=switch",
        auth=(viewer_user.username, "test_viewer_password"),
    )
    assert response.status_code == status.HTTP_200_OK
    assert len(response.json()["files"]) == 1


def test_tinfoil_feed_requires_auth(client: TestClient, platform: Platform, rom: Rom):
    _make_switch_rom(platform, rom, "Test Switch.nsp")

    response = client.get("/api/feeds/tinfoil?slug=switch")
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.fixture
def feeds_without_download_auth(monkeypatch: pytest.MonkeyPatch):
    """A client on a copy of the app whose feeds were registered with download auth disabled."""
    from main import app, lifespan

    import config
    import endpoints.feeds

    # The flag picks each route's scopes at import, so the router is rebuilt.
    monkeypatch.setattr(config, "DISABLE_DOWNLOAD_ENDPOINT_AUTH", True)
    feeds = importlib.reload(endpoints.feeds)
    open_app = FastAPI(lifespan=lifespan)
    open_app.user_middleware = list(app.user_middleware)
    open_app.include_router(feeds.router, prefix="/api")
    # The rebuilt feeds match first; the rest serve the download URLs they build.
    open_app.router.routes.extend(app.routes)
    try:
        with TestClient(open_app) as client:
            yield client
    finally:
        monkeypatch.undo()
        importlib.reload(endpoints.feeds)


def test_tinfoil_feed_is_open_when_download_auth_is_disabled(
    feeds_without_download_auth: TestClient, platform: Platform, rom: Rom
):
    _make_switch_rom(platform, rom, "Test Switch.nsp")

    response = feeds_without_download_auth.get("/api/feeds/tinfoil?slug=switch")
    assert response.status_code == status.HTTP_200_OK
    assert len(response.json()["files"]) == 1


def test_pkgi_ps3_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id, {"name": "PlayStation 3", "slug": UPS.PS3, "fs_slug": UPS.PS3}
    )
    rom = db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PS3",
            "fs_name": "Test PS3.pkg",
            "fs_name_no_tags": "Test PS3",
            "fs_name_no_ext": "Test PS3",
            "fs_extension": "pkg",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Test PS3.pkg",
            file_path=rom.fs_path,
            file_size_bytes=456,
            sha1_hash="beadfeed",
            category=RomFileCategory.GAME,
        )
    )

    response = client.get(
        "/api/feeds/pkgi/ps3/game",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-disposition"] == "filename=pkgi_game.txt"
    assert "Test PS3" in response.text


def test_pkgi_ps3_feed_reads_content_id_and_rap_key(
    client: TestClient,
    access_token: str,
    platform: Platform,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    content_id = "UP9000-NPUA80001_00-FLOWPLAYSTATION3"
    monkeypatch.setattr(fs_rom_handler, "base_path", tmp_path)
    platform = db_platform_handler.update_platform(
        platform.id, {"name": "PlayStation 3", "slug": UPS.PS3, "fs_slug": UPS.PS3}
    )
    rom = make_rom(platform, "Flow", fs_extension="")
    rom_dir = tmp_path / rom.full_path
    rom_dir.mkdir(parents=True)

    files = {
        "Flow.pkg": make_pkg_header(content_id),
        f"{content_id}.rap": bytes(range(16)),
        "UP9000-NPUA80002_00-SOMEOTHERLICENSE.rap": bytes(16),
    }
    for name, data in files.items():
        (rom_dir / name).write_bytes(data)
        db_rom_handler.add_rom_file(
            RomFile(
                rom_id=rom.id,
                file_name=name,
                file_path=rom.full_path,
                file_size_bytes=len(data),
                category=RomFileCategory.GAME,
            )
        )

    response = client.get(
        "/api/feeds/pkgi/ps3/game",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    (line,) = response.text.splitlines()
    fields = line.split(",")
    assert fields[0] == content_id
    assert fields[4] == "000102030405060708090A0B0C0D0E0F"


def test_pkgi_psvita_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id,
        {"name": "PlayStation Vita", "slug": UPS.PSVITA, "fs_slug": UPS.PSVITA},
    )
    rom = db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PSV",
            "fs_name": "Test PSV.pkg",
            "fs_name_no_tags": "Test PSV",
            "fs_name_no_ext": "Test PSV",
            "fs_extension": "pkg",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Test PSV.pkg",
            file_path=rom.fs_path,
            file_size_bytes=456,
            sha1_hash="beadfeed",
            category=RomFileCategory.GAME,
        )
    )

    response = client.get(
        "/api/feeds/pkgi/psvita/game",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-disposition"] == "filename=pkgi_game.txt"
    assert "Test PSV" in response.text


def test_pkgi_psp_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id,
        {"name": "PlayStation Portable", "slug": UPS.PSP, "fs_slug": UPS.PSP},
    )
    rom = db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PSP",
            "fs_name": "Test PSP.pkg",
            "fs_name_no_tags": "Test PSP",
            "fs_name_no_ext": "Test PSP",
            "fs_extension": "pkg",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Test PSP.pkg",
            file_path=rom.fs_path,
            file_size_bytes=456,
            sha1_hash="beadfeed",
            category=RomFileCategory.GAME,
        )
    )

    response = client.get(
        "/api/feeds/pkgi/psp/game",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-disposition"] == "filename=pkgi_game.txt"
    assert "Test PSP" in response.text


def test_fpkgi_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id, {"name": "PlayStation 4", "slug": UPS.PS4, "fs_slug": UPS.PS4}
    )
    rom = db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PS4",
            "fs_name": "Test PS4.pkg",
            "fs_name_no_tags": "Test PS4",
            "fs_name_no_ext": "Test PS4",
            "fs_extension": "pkg",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Test PS4 [CUSA12345].pkg",
            file_path=rom.fs_path,
            file_size_bytes=456,
            sha1_hash="beadfeed",
        )
    )

    response = client.get(
        "/api/feeds/fpkgi/ps4",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    body = response.json()
    assert "DATA" in body
    assert len(body["DATA"]) == 1

    entry = next(iter(body["DATA"].values()))
    assert entry["name"] == "Test PS4"
    assert entry["size"] == 456
    assert entry["title_id"] == "CUSA12345"


def test_fpkgi_feed_multi_file_rom(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id, {"name": "PlayStation 4", "slug": UPS.PS4, "fs_slug": UPS.PS4}
    )
    rom = db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PS4",
            "fs_name": "Test PS4",
            "fs_name_no_tags": "Test PS4",
            "fs_name_no_ext": "Test PS4",
            "fs_extension": "",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 369,
            "regions": ["US"],
        },
    )
    for file_name, category, missing_from_fs in (
        ("Test PS4 base.pkg", None, False),
        ("Test PS4 update.pkg", RomFileCategory.UPDATE, False),
        ("Test PS4 dlc.pkg", RomFileCategory.DLC, False),
        ("Test PS4 cover.png", None, False),
        ("Test PS4 deleted.pkg", None, True),
    ):
        db_rom_handler.add_rom_file(
            RomFile(
                rom_id=rom.id,
                file_name=file_name,
                file_path=f"{rom.fs_path}/{rom.fs_name}",
                file_size_bytes=123,
                category=category,
                missing_from_fs=missing_from_fs,
            )
        )

    response = client.get(
        "/api/feeds/fpkgi/ps4",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    data = response.json()["DATA"]
    assert len(data) == 3
    assert all(url.endswith(".pkg") for url in data)
    assert not any("deleted" in url for url in data)
    assert all(entry["size"] == 123 for entry in data.values())
    assert sorted(entry["name"] for entry in data.values()) == [
        "Test PS4 - DLC",
        "Test PS4 - Test PS4 base",
        "Test PS4 - Update",
    ]
    # Packages of the same game stay grouped under one title id
    assert len({entry["title_id"] for entry in data.values()}) == 1

    response = client.get(
        "/api/feeds/fpkgi/ps4?content_type=update",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    data = response.json()["DATA"]
    assert len(data) == 1
    assert next(iter(data.values()))["name"] == "Test PS4 - Update"

    response = client.get(
        "/api/feeds/fpkgi/ps4?content_type=not-a-category",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_fpkgi_feed_names_are_unique_within_a_rom(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id, {"name": "PlayStation 4", "slug": UPS.PS4, "fs_slug": UPS.PS4}
    )
    rom = db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PS4",
            "fs_name": "Test PS4",
            "fs_name_no_tags": "Test PS4",
            "fs_name_no_ext": "Test PS4",
            "fs_extension": "",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 369,
            "regions": ["US"],
        },
    )
    for sub_path, file_name, category in (
        ("", "Test PS4 base.pkg", None),
        ("update", "Test PS4 patch.pkg", RomFileCategory.UPDATE),
        ("dlc", "Test PS4 brawler.pkg", RomFileCategory.DLC),
        ("dlc", "Test PS4 loadout.pkg", RomFileCategory.DLC),
        # Same file name in two categories, so the file name alone is ambiguous
        ("dlc", "Test PS4 extra.pkg", RomFileCategory.DLC),
        ("demo", "Test PS4 extra.pkg", RomFileCategory.DEMO),
        ("demo", "Test PS4 trial.pkg", RomFileCategory.DEMO),
    ):
        db_rom_handler.add_rom_file(
            RomFile(
                rom_id=rom.id,
                file_name=file_name,
                file_path=f"{rom.fs_path}/{rom.fs_name}/{sub_path}".rstrip("/"),
                file_size_bytes=123,
                category=category,
            )
        )

    response = client.get(
        "/api/feeds/fpkgi/ps4",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    data = response.json()["DATA"]
    assert len(data) == 7
    assert sorted(entry["name"] for entry in data.values()) == [
        "Test PS4 - DLC - Test PS4 extra",
        "Test PS4 - Demo - Test PS4 extra",
        "Test PS4 - Test PS4 base",
        "Test PS4 - Test PS4 brawler",
        "Test PS4 - Test PS4 loadout",
        "Test PS4 - Test PS4 trial",
        "Test PS4 - Update",
    ]

    # Filtering must not change the name a package is served under
    response = client.get(
        "/api/feeds/fpkgi/ps4?content_type=dlc",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK

    dlc_data = response.json()["DATA"]
    assert sorted(entry["name"] for entry in dlc_data.values()) == [
        "Test PS4 - DLC - Test PS4 extra",
        "Test PS4 - Test PS4 brawler",
        "Test PS4 - Test PS4 loadout",
    ]


def test_kekatsu_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id, {"name": "Nintendo DS", "slug": UPS.NDS, "fs_slug": UPS.NDS}
    )
    db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test DS",
            "fs_name": "Test DS.nds",
            "fs_name_no_tags": "Test DS",
            "fs_name_no_ext": "Test DS",
            "fs_extension": "nds",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )

    response = client.get(
        "/api/feeds/kekatsu/nds",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.text.startswith("1")
    assert "Test DS" in response.text


def test_pkgj_psp_games_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id,
        {"name": "PlayStation Portable", "slug": UPS.PSP, "fs_slug": UPS.PSP},
    )
    db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PSP Game",
            "fs_name": "Test PSP Game.pkg",
            "fs_name_no_tags": "Test PSP Game",
            "fs_name_no_ext": "Test PSP Game",
            "fs_extension": "pkg",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )

    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Test PSP Game.pkg",
            file_path=f"{platform.slug}/roms",
            file_size_bytes=456,
            sha1_hash="beadfeed",
            category=RomFileCategory.GAME,
        )
    )

    response = client.get(
        "/api/feeds/pkgj/psp/games",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-disposition"] == "filename=pkgj_psp_games.txt"
    assert "Test PSP Game" in response.text


def test_pkgj_psp_dlc_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id,
        {"name": "PlayStation Portable", "slug": UPS.PSP, "fs_slug": UPS.PSP},
    )
    db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PSP DLC",
            "fs_name": "Test PSP DLC.pkg",
            "fs_name_no_tags": "Test PSP DLC",
            "fs_name_no_ext": "Test PSP DLC",
            "fs_extension": "pkg",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )

    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Test PSP DLC.pkg",
            file_path=f"{platform.slug}/roms",
            file_size_bytes=456,
            sha1_hash="beadfeed",
            category=RomFileCategory.DLC,
        )
    )

    response = client.get(
        "/api/feeds/pkgj/psp/dlc",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-disposition"] == "filename=pkgj_psp_dlc.txt"
    assert "Test PSP DLC" in response.text


def test_pkgj_psvita_games_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id,
        {"name": "PlayStation Vita", "slug": UPS.PSVITA, "fs_slug": UPS.PSVITA},
    )
    db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PSV Game",
            "fs_name": "Test PSV Game.pkg",
            "fs_name_no_tags": "Test PSV Game",
            "fs_name_no_ext": "Test PSV Game",
            "fs_extension": "pkg",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )

    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Test PSV Game.pkg",
            file_path=f"{platform.slug}/roms",
            file_size_bytes=456,
            sha1_hash="beadfeed",
            category=RomFileCategory.GAME,
        )
    )

    response = client.get(
        "/api/feeds/pkgj/psvita/games",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-disposition"] == "filename=pkgj_psvita_games.txt"
    assert "Test PSV Game" in response.text


def test_pkgj_psvita_dlc_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id,
        {"name": "PlayStation Vita", "slug": UPS.PSVITA, "fs_slug": UPS.PSVITA},
    )
    db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PSV DLC",
            "fs_name": "Test PSV DLC.pkg",
            "fs_name_no_tags": "Test PSV DLC",
            "fs_name_no_ext": "Test PSV DLC",
            "fs_extension": "pkg",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )

    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Test PSV DLC.pkg",
            file_path=f"{platform.slug}/roms",
            file_size_bytes=456,
            sha1_hash="beadfeed",
            category=RomFileCategory.DLC,
        )
    )

    response = client.get(
        "/api/feeds/pkgj/psvita/dlc",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-disposition"] == "filename=pkgj_psvita_dlc.txt"
    assert "Test PSV DLC" in response.text


def test_pkgj_psx_games_feed(
    client: TestClient, access_token: str, platform: Platform, rom: Rom
):
    platform = db_platform_handler.update_platform(
        platform.id, {"name": "PlayStation", "slug": UPS.PSX, "fs_slug": UPS.PSX}
    )
    db_rom_handler.update_rom(
        rom.id,
        {
            "platform_id": platform.id,
            "name": "Test PSX Game",
            "fs_name": "Test PSX Game.pkg",
            "fs_name_no_tags": "Test PSX Game",
            "fs_name_no_ext": "Test PSX Game",
            "fs_extension": "pkg",
            "fs_path": f"{platform.slug}/roms",
            "fs_size_bytes": 123,
            "sha1_hash": "deadbeef",
            "regions": ["US"],
        },
    )

    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name="Test PSX Game.pkg",
            file_path=f"{platform.slug}/roms",
            file_size_bytes=456,
            sha1_hash="beadfeed",
            category=RomFileCategory.GAME,
        )
    )

    response = client.get(
        "/api/feeds/pkgj/psx/games",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.headers["content-disposition"] == "filename=pkgj_psx_games.txt"
    assert "Test PSX Game" in response.text


def test_a_release_date_is_formatted_in_utc():
    # Release dates are stored as UTC midnight; west of UTC that is the day before.
    with local_timezone("America/Los_Angeles"):
        assert format_release_date(1110758400000) == "03-14-2005"


LINE_BREAKING = "a\tb\r\nc\x0bd\x85e\u2028f"


def _lines_of(client: TestClient, token: str, path: str) -> list[str]:
    response = client.get(f"/api/feeds/{path}", headers=bearer(token))
    assert response.status_code == status.HTTP_200_OK
    return response.text.splitlines()


@pytest.mark.parametrize("name", [LINE_BREAKING, "\x01\t\n"])
def test_a_kekatsu_entry_is_one_line_of_nine_fields(
    client: TestClient, access_token: str, name: str
):
    platform = make_platform(UPS.NDS)
    make_rom(
        platform,
        "Game",
        fs_stem=LINE_BREAKING,
        fs_extension="nds",
        regions=[LINE_BREAKING],
        revision=LINE_BREAKING,
        path_cover_s="cover.png",
    )
    rom = db_rom_handler.get_roms_scalar(
        platform_ids=[platform.id], visibility=UNRESTRICTED
    )[0]
    db_rom_handler.update_rom(rom.id, {"name": name})

    # The version, then the delimiter on a line of its own.
    version, delimiter, *entries = _lines_of(client, access_token, "kekatsu/nds")

    assert (version, delimiter, len(entries)) == ("1", "\t", 1)
    assert len(entries[0].split("\t")) == 9
    assert entries[0].split("\t")[1] == UPS.NDS


@pytest.mark.parametrize(
    ("slug", "path", "category", "header_lines"),
    [
        (UPS.PS3, "pkgi/ps3/game", RomFileCategory.GAME, 0),
        (UPS.PSVITA, "pkgi/psvita/game", RomFileCategory.GAME, 0),
        (UPS.PSP, "pkgi/psp/game", RomFileCategory.GAME, 0),
        (UPS.PSP, "pkgj/psp/games", RomFileCategory.GAME, 1),
        (UPS.PSP, "pkgj/psp/dlc", RomFileCategory.DLC, 1),
        (UPS.PSVITA, "pkgj/psvita/games", RomFileCategory.GAME, 1),
        (UPS.PSVITA, "pkgj/psvita/dlc", RomFileCategory.DLC, 1),
        (UPS.PSX, "pkgj/psx/games", RomFileCategory.GAME, 1),
    ],
)
def test_a_package_feed_entry_is_one_line(
    client: TestClient,
    access_token: str,
    slug: str,
    path: str,
    category: RomFileCategory,
    header_lines: int,
):
    rom = make_rom(
        make_platform(slug),
        "Game",
        fs_stem=LINE_BREAKING,
        fs_extension="pkg",
        regions=[LINE_BREAKING],
    )
    db_rom_handler.add_rom_file(
        RomFile(
            rom_id=rom.id,
            file_name=f"{LINE_BREAKING}.pkg",
            file_path=rom.fs_path,
            file_size_bytes=1,
            category=category,
        )
    )

    assert len(_lines_of(client, access_token, path)) == header_lines + 1
