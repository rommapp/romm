"""Push-pull sync with PS3 and PS4 consoles, through the engine every device shares."""

import io
import ipaddress
import zipfile
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from unittest.mock import ANY, AsyncMock, patch

import pytest
from tests.factories import make_platform, make_rom, make_save
from tests.handler.sync.push_pull.fakes import FakeRemote
from tests.handler.sync.retroarch.test_psp import _build_fake_sfo

from endpoints.sockets import sync as sync_sockets
from handler.auth.rom_visibility import UNRESTRICTED
from handler.database import (
    db_device_handler,
    db_save_handler,
    db_sync_session_handler,
)
from handler.filesystem import fs_asset_handler
from handler.redis_handler import async_cache
from handler.sync.push_pull import consoles, engine
from handler.sync.push_pull.consoles import PS3, PS4, ConsoleLocation, ConsoleProfile
from handler.sync.push_pull.engine import (
    CACHE_PREFIX,
    SyncCounts,
    _PushPullSync,
    sync_device,
)
from handler.sync.push_pull.ftp import FtpRemote
from models.assets import Save
from models.device import Device, SyncMode
from models.platform import Platform
from models.rom import Rom
from models.sync_session import SyncSessionStatus
from models.user import User
from utils.memory_cards import content_hash_of_bytes

PS3_USER = "00000001"
PS3_SAVEDATA = PS3.savedata_path(PS3_USER)
PS4_USER = "1cabafc9"
PS4_SAVEDATA = PS4.savedata_path(PS4_USER)
FOLDER = "BLES01138SAVAUTOSAVE_SLOT1_SAV"
SFO = _build_fake_sfo({"TITLE_ID": "BLES01138", "TITLE": " Far Cry® 3"})
PS4_FOLDER = "CUSA18886"
PS4_SAVE = {"sdimg_SaveGame": b"encrypted image", "SaveGame.bin": b"sealed key"}


@pytest.fixture(autouse=True)
def console_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        consoles, "CONSOLE_NETWORKS", (ipaddress.ip_network("192.168.1.0/24"),)
    )


@pytest.fixture(autouse=True)
def quiet_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "emit_sync_started",
        "emit_sync_progress",
        "emit_sync_completed",
        "emit_sync_conflict",
        "emit_sync_error",
    ):
        monkeypatch.setattr(sync_sockets, name, AsyncMock())


@pytest.fixture(autouse=True)
async def clear_cache():
    yield
    async for key in async_cache.scan_iter(f"{CACHE_PREFIX}:*"):
        await async_cache.delete(key)


@pytest.fixture
def ps3() -> Platform:
    return make_platform("ps3", name="PlayStation 3")


@pytest.fixture
def far_cry(ps3: Platform) -> Rom:
    return make_rom(ps3, "Far Cry 3", fs_extension="iso", title_id="BLES-01138")


@pytest.fixture
def ps4() -> Platform:
    return make_platform("ps4", name="PlayStation 4")


@pytest.fixture
def sackboy(ps4: Platform) -> Rom:
    return make_rom(
        ps4, "Sackboy A Big Adventure", fs_extension="pkg", title_id=PS4_FOLDER
    )


def _console(admin_user: User, profile: ConsoleProfile, address: str) -> Device:
    return db_device_handler.add_device(
        Device(
            id=f"{profile.client}-device",
            user_id=admin_user.id,
            name=f"Living room {profile.title}",
            client=profile.client,
            sync_mode=SyncMode.PUSH_PULL,
            ip_address=address,
            sync_config={"user_id": PS3_USER if profile is PS3 else PS4_USER},
        )
    )


@pytest.fixture
def device(admin_user: User) -> Device:
    return _console(admin_user, PS3, "192.168.1.115")


@pytest.fixture
def ps4_device(admin_user: User) -> Device:
    return _console(admin_user, PS4, "192.168.1.177")


@pytest.fixture
def remote() -> FakeRemote:
    remote = FakeRemote()
    remote.add_dir(PS3_SAVEDATA)
    remote.add_dir(PS4_SAVEDATA)
    return remote


def location(platform: Platform, profile: ConsoleProfile = PS3) -> ConsoleLocation:
    user_id = PS3_USER if profile is PS3 else PS4_USER
    return ConsoleLocation(
        platform=platform, path=profile.savedata_path(user_id), profile=profile
    )


async def run_sync(
    device: Device, remote: FakeRemote, place: ConsoleLocation
) -> SyncCounts:
    session = db_sync_session_handler.create_session(
        device_id=device.id, user_id=device.user_id
    )
    return await _PushPullSync(device, remote, [place], session.id, UNRESTRICTED).run()


def slot_versions(user: User, rom: Rom, slot: str = FOLDER) -> list[Save]:
    return list(
        db_save_handler.get_saves(
            user_id=user.id,
            rom_ids=[rom.id],
            slot=slot,
            order_by="updated_at",
            visibility=UNRESTRICTED,
        )
    )


def _zip_folder(folder: str, members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(members):
            zf.writestr(f"{folder}/{name}", members[name])
    return buffer.getvalue()


async def store_server_version(
    user: User,
    rom: Rom,
    files: dict[str, bytes],
    *,
    origin: str | None,
    slot: str = FOLDER,
    emulator: str = PS3.client,
) -> Save:
    """A server version as another sync would have filed it."""
    zip_bytes = _zip_folder(slot, files)
    path = fs_asset_handler.build_saves_file_path(
        user=user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=emulator,
    )
    updated_at = datetime.now(timezone.utc) + timedelta(minutes=1)
    name = f"{slot} [{updated_at:%Y-%m-%d_%H-%M-%S}].zip"
    await fs_asset_handler.write_file(file=zip_bytes, path=path, filename=name)
    save = make_save(
        rom,
        user,
        name,
        file_path=path,
        slot=slot,
        emulator=emulator,
        content_hash=content_hash_of_bytes(zip_bytes),
        origin_device_id=origin,
    )
    return db_save_handler.update_save(save.id, {"updated_at": updated_at})


class TestPS3:
    async def test_pulls_a_save_folder_as_the_slot_first_version(
        self, device, remote, ps3, far_cry, admin_user
    ):
        remote.add_folder(
            f"{PS3_SAVEDATA}/{FOLDER}", {"PARAM.SFO": SFO, "SAVEDATA.000": b"x"}
        )

        counts = await run_sync(device, remote, location(ps3))

        assert counts.pulled == 1
        [save] = slot_versions(admin_user, far_cry)
        assert save.emulator == PS3.client
        assert save.origin_device_id == device.id

    async def test_skips_a_partly_written_save(
        self, device, remote, ps3, far_cry, admin_user
    ):
        remote.add_folder(f"{PS3_SAVEDATA}/{FOLDER}", {"SAVEDATA.000": b"x"})

        counts = await run_sync(device, remote, location(ps3))

        assert counts.pulled == 0
        remote.add_file(f"{PS3_SAVEDATA}/{FOLDER}/PARAM.SFO", SFO)
        assert (await run_sync(device, remote, location(ps3))).pulled == 1

    async def test_matches_a_rom_by_the_save_title(
        self, device, remote, ps3, admin_user
    ):
        rom = make_rom(ps3, "Far Cry 3", fs_extension="iso")
        remote.add_folder(f"{PS3_SAVEDATA}/{FOLDER}", {"PARAM.SFO": SFO})

        counts = await run_sync(device, remote, location(ps3))

        assert counts.pulled == 1
        assert len(slot_versions(admin_user, rom)) == 1

    async def test_counts_a_folder_no_rom_matches(self, device, remote, ps3):
        remote.add_folder(
            f"{PS3_SAVEDATA}/BLES99999SAVE",
            {"PARAM.SFO": _build_fake_sfo({"TITLE": "Other"})},
        )

        counts = await run_sync(device, remote, location(ps3))

        assert counts == SyncCounts(unmatched=1)

    async def test_skips_folders_that_are_not_saves(self, device, remote, ps3):
        remote.add_folder(f"{PS3_SAVEDATA}/NP0APOLLO-OPTIONS", {"PARAM.SFO": b""})

        counts = await run_sync(device, remote, location(ps3))

        assert counts == SyncCounts()

    async def test_pushes_a_newer_version_this_console_filed(
        self, device, remote, ps3, far_cry, admin_user
    ):
        remote.add_folder(
            f"{PS3_SAVEDATA}/{FOLDER}", {"PARAM.SFO": SFO, "SAVEDATA.000": b"old"}
        )
        await run_sync(device, remote, location(ps3))
        restored = {"PARAM.SFO": SFO, "SAVEDATA.000": b"restored"}
        await store_server_version(admin_user, far_cry, restored, origin=device.id)

        counts = await run_sync(device, remote, location(ps3))

        assert counts.pushed == 1
        assert remote.folder(f"{PS3_SAVEDATA}/{FOLDER}") == restored
        assert remote.names(PS3_SAVEDATA) == {FOLDER}

    async def test_does_not_push_a_version_from_another_device(
        self, device, remote, ps3, far_cry, admin_user
    ):
        remote.add_folder(
            f"{PS3_SAVEDATA}/{FOLDER}", {"PARAM.SFO": SFO, "SAVEDATA.000": b"old"}
        )
        await run_sync(device, remote, location(ps3))
        await store_server_version(
            admin_user,
            far_cry,
            {"PARAM.SFO": SFO, "SAVEDATA.000": b"from rpcs3"},
            origin=None,
        )

        counts = await run_sync(device, remote, location(ps3))

        assert counts.pushed == 0
        assert remote.folder(f"{PS3_SAVEDATA}/{FOLDER}")["SAVEDATA.000"] == b"old"

    async def test_a_second_profile_keeps_its_own_versions(
        self, device, ps3, far_cry, admin_user, monkeypatch
    ):
        monkeypatch.setattr(engine, "MAX_SAVES_PER_SLOT", 1)
        await store_server_version(
            admin_user,
            far_cry,
            {"PARAM.SFO": SFO, "SAVEDATA.000": b"first profile"},
            origin=device.id,
        )
        other_user = "00000002"
        other = db_device_handler.add_device(
            Device(
                id="ps3-second-profile",
                user_id=admin_user.id,
                name="Second profile",
                client=PS3.client,
                sync_mode=SyncMode.PUSH_PULL,
                ip_address="192.168.1.115",
                sync_config={"user_id": other_user},
            )
        )
        other_remote = FakeRemote()
        other_remote.add_folder(
            f"{PS3.savedata_path(other_user)}/{FOLDER}",
            {"PARAM.SFO": SFO, "SAVEDATA.000": b"second profile"},
        )
        other_location = ConsoleLocation(
            platform=ps3, path=PS3.savedata_path(other_user), profile=PS3
        )

        counts = await run_sync(other, other_remote, other_location)

        assert counts.pulled == 1
        assert {s.origin_device_id for s in slot_versions(admin_user, far_cry)} == {
            device.id,
            other.id,
        }

    async def test_never_pushes_a_slot_the_console_does_not_have(
        self, device, remote, ps3, far_cry, admin_user
    ):
        await store_server_version(
            admin_user, far_cry, {"PARAM.SFO": SFO}, origin=device.id
        )

        counts = await run_sync(device, remote, location(ps3))

        assert counts.pushed == 0
        assert remote.names(PS3_SAVEDATA) == set()


class TestPS4:
    async def test_pulls_a_title_folder_as_one_slot(
        self, ps4_device, remote, ps4, sackboy, admin_user
    ):
        remote.add_folder(f"{PS4_SAVEDATA}/{PS4_FOLDER}", PS4_SAVE)

        counts = await run_sync(ps4_device, remote, location(ps4, PS4))

        assert counts.pulled == 1
        [save] = slot_versions(admin_user, sackboy, PS4_FOLDER)
        assert save.emulator == PS4.client
        with zipfile.ZipFile(fs_asset_handler.validate_path(save.full_path)) as zf:
            assert sorted(zf.namelist()) == [
                f"{PS4_FOLDER}/SaveGame.bin",
                f"{PS4_FOLDER}/sdimg_SaveGame",
            ]

    async def test_matches_a_rom_by_the_installed_game_title(
        self, ps4_device, remote, ps4, admin_user
    ):
        rom = make_rom(ps4, "Sackboy A Big Adventure", fs_extension="pkg")
        remote.add_file(
            f"/system_data/priv/appmeta/{PS4_FOLDER}/param.sfo",
            _build_fake_sfo({"TITLE": "Sackboy™: A Big Adventure"}),
        )
        remote.add_folder(f"{PS4_SAVEDATA}/{PS4_FOLDER}", PS4_SAVE)

        counts = await run_sync(ps4_device, remote, location(ps4, PS4))

        assert counts.pulled == 1
        assert len(slot_versions(admin_user, rom, PS4_FOLDER)) == 1

    async def test_skips_the_system_backup_folders(self, ps4_device, remote, ps4):
        remote.add_folder(f"{PS4_SAVEDATA}/sce_backup", PS4_SAVE)

        counts = await run_sync(ps4_device, remote, location(ps4, PS4))

        assert counts == SyncCounts()

    async def test_does_not_push_a_version_that_is_not_a_ps4_save(
        self, ps4_device, remote, ps4, sackboy, admin_user
    ):
        remote.add_folder(f"{PS4_SAVEDATA}/{PS4_FOLDER}", PS4_SAVE)
        await run_sync(ps4_device, remote, location(ps4, PS4))
        await store_server_version(
            admin_user,
            sackboy,
            {"sdimg_SaveGame": b"image without its key"},
            origin=ps4_device.id,
            slot=PS4_FOLDER,
            emulator=PS4.client,
        )

        counts = await run_sync(ps4_device, remote, location(ps4, PS4))

        assert counts.failed == 1
        assert remote.folder(f"{PS4_SAVEDATA}/{PS4_FOLDER}") == PS4_SAVE


class TestSyncConsoleDevice:
    @pytest.fixture
    def connect(self, remote: FakeRemote) -> Iterator[AsyncMock]:
        with patch.object(
            FtpRemote, "connect", AsyncMock(return_value=remote)
        ) as connect:
            yield connect

    async def test_syncs_over_ftp_at_the_console_address(
        self, ps4_device, connect, remote, ps4, sackboy
    ):
        remote.add_folder(f"{PS4_SAVEDATA}/{PS4_FOLDER}", PS4_SAVE)

        result = await sync_device(ps4_device)

        assert result["status"] == "completed" and result["pulled"] == 1
        connect.assert_awaited_once_with("192.168.1.177", 2121, deadline=ANY)
        [session] = db_sync_session_handler.get_sessions(
            user_id=ps4_device.user_id, device_id=ps4_device.id
        )
        assert session.status == SyncSessionStatus.COMPLETED

    async def test_refuses_a_second_sync_of_the_same_save_directory(
        self, device, connect, ps3
    ):
        # Another record of the console, even another user's, holds the same key.
        await async_cache.set(
            f"{CACHE_PREFIX}:lock:ftp:192.168.1.115:21:{PS3_USER}", "1"
        )

        result = await sync_device(device)

        assert result["status"] == "busy"
        connect.assert_not_called()

    @pytest.mark.parametrize("address", ["127.0.0.1", "8.8.8.8", "console.local"])
    async def test_refuses_an_address_off_the_local_network(
        self, device, connect, ps3, address: str
    ):
        db_device_handler.update_device(
            device_id=device.id, user_id=device.user_id, data={"ip_address": address}
        )
        moved = db_device_handler.get_device_by_id(device.id)
        assert moved is not None

        result = await sync_device(moved)

        assert result["status"] == "error"
        connect.assert_not_called()

    async def test_refuses_an_address_the_admin_no_longer_allows(
        self, device, connect, ps3, monkeypatch
    ):
        monkeypatch.setattr(consoles, "CONSOLE_NETWORKS", ())

        result = await sync_device(device)

        assert result["status"] == "error"
        assert "SYNC_CONSOLE_HOSTS" in result["error"]
        connect.assert_not_called()

    async def test_needs_the_console_platform(self, ps4_device, connect, ps3):
        result = await sync_device(ps4_device)

        assert result["status"] == "error"
        assert "PlayStation 4" in result["error"]
        connect.assert_not_called()
