import asyncio
import io
import zipfile
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tests.auth_helpers import hide
from tests.factories import make_esrb_rated_rom, make_platform, make_rom, make_save
from tests.handler.sync.push_pull.fakes import WRITTEN_AT, FakeRemote

from endpoints.sockets import sync as sync_sockets
from handler.assets.store import prune_save_slot
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database import (
    db_deleted_asset_handler,
    db_device_handler,
    db_device_save_sync_handler,
    db_permission_handler,
    db_save_handler,
    db_sync_session_handler,
    db_user_handler,
)
from handler.filesystem import fs_asset_handler
from handler.filesystem.assets_handler import hash_zip_contents
from handler.redis_handler import async_cache
from handler.sync.push_pull import engine, targets
from handler.sync.push_pull.engine import (
    CACHE_PREFIX,
    SyncCounts,
    _PushPullSync,
    sync_device,
)
from handler.sync.push_pull.locations import SaveLocation
from handler.sync.push_pull.remote import RemoteUnreachable
from handler.sync.push_pull.sftp import SftpRemote
from models.assets import Save
from models.device import Device, SyncMode
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom
from models.sync_session import SyncSessionStatus
from models.user import User
from utils.memory_cards import content_hash_of_bytes

GBA_DIR = "/saves/gba"
SAVE = "Zelda.srm"
PSP_DIR = "/saves/PSP/SAVEDATA"
FOLDER = "ULUS10041DATA00"


def hash_of(data: bytes) -> str:
    content_hash = content_hash_of_bytes(data)
    assert content_hash is not None
    return content_hash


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


@pytest.fixture
def gba() -> Platform:
    return make_platform("gba")


@pytest.fixture
def zelda(gba: Platform) -> Rom:
    return make_rom(gba, "Zelda", fs_extension="gba")


@pytest.fixture
def psp() -> Platform:
    return make_platform("psp")


@pytest.fixture
def gta(psp: Platform) -> Rom:
    return make_rom(psp, FOLDER, fs_extension="iso")


def _config(**overrides: Any) -> dict[str, Any]:
    return {
        "ssh_host": "deck.local",
        "ssh_password": "hunter2",
        "save_directories": [
            {"platform_slug": "gba", "path": GBA_DIR, "extension": ".srm"}
        ],
    } | overrides


@pytest.fixture
def device(admin_user: User) -> Device:
    return db_device_handler.add_device(
        Device(
            id="deck",
            user_id=admin_user.id,
            name="Steam Deck",
            sync_mode=SyncMode.PUSH_PULL,
            sync_config=_config(),
        )
    )


@pytest.fixture
def remote() -> FakeRemote:
    remote = FakeRemote()
    remote.add_dir(GBA_DIR)
    remote.add_dir(PSP_DIR)
    return remote


@pytest.fixture(autouse=True)
async def clear_cache():
    yield
    async for key in async_cache.scan_iter(f"{CACHE_PREFIX}:*"):
        await async_cache.delete(key)


def gba_dir(gba: Platform, **overrides: Any) -> SaveLocation:
    return replace(
        SaveLocation(platform=gba, path=GBA_DIR, extension=".srm"), **overrides
    )


def psp_dir(psp: Platform, **overrides: Any) -> SaveLocation:
    return SaveLocation(platform=psp, path=PSP_DIR, unit="folder", **overrides)


async def run_sync(
    device: Device,
    remote: FakeRemote,
    *locations: SaveLocation,
    visibility: RomVisibilityFilter = UNRESTRICTED,
) -> SyncCounts:
    session = db_sync_session_handler.create_session(
        device_id=device.id, user_id=device.user_id
    )
    return await _PushPullSync(
        device, remote, list(locations), session.id, visibility
    ).run()


def slot_versions(user: User, rom: Rom, slot: str = SAVE) -> list[Save]:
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
    data: bytes,
    *,
    slot: str = SAVE,
    file_name: str | None = None,
    origin: str | None = None,
    updated_at: datetime | None = None,
    emulator: str | None = None,
) -> Save:
    """A server version as another sync would have filed it."""
    path = fs_asset_handler.build_saves_file_path(
        user=user,
        platform_fs_slug=rom.platform.fs_slug,
        rom_id=rom.id,
        emulator=emulator,
    )
    updated_at = updated_at or datetime.now(timezone.utc) + timedelta(minutes=1)
    stem, _, ext = (file_name or slot).rpartition(".")
    name = f"{stem} [{updated_at:%Y-%m-%d_%H-%M-%S}].{ext}"
    await fs_asset_handler.write_file(file=data, path=path, filename=name)
    save = make_save(
        rom,
        user,
        name,
        file_path=path,
        slot=slot,
        emulator=emulator,
        content_hash=content_hash_of_bytes(data),
        origin_device_id=origin,
    )
    return db_save_handler.update_save(save.id, {"updated_at": updated_at})


class TestPull:
    async def test_pulls_a_new_file_as_the_slot_first_version(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pulled == 1
        [save] = slot_versions(admin_user, zelda)
        assert save.origin_device_id == device.id
        assert save.file_name.startswith("Zelda [") and save.file_name.endswith(".srm")
        stored = fs_asset_handler.validate_path(save.full_path)
        assert stored.read_bytes() == b"progress"
        assert save.content_hash == content_hash_of_bytes(b"progress")
        sync = db_device_save_sync_handler.get_sync(
            device_id=device.id, save_id=save.id
        )
        assert sync and sync.last_sync_hash == save.content_hash

    async def test_a_pulled_version_joins_its_slot_channel(
        self, device, remote, gba, zelda, admin_user, monkeypatch
    ):
        bridge = AsyncMock()
        monkeypatch.setattr(engine, "hold_legacy_upload", bridge)
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")

        await run_sync(device, remote, gba_dir(gba))

        [save] = slot_versions(admin_user, zelda)
        call = bridge.await_args
        assert call is not None
        assert call.args[0].id == save.id and call.args[3] == device.id

    async def test_a_restored_version_moves_the_slot_channel(
        self, device, remote, gba, zelda, admin_user, monkeypatch
    ):
        old = await store_server_version(
            admin_user, zelda, b"old", updated_at=WRITTEN_AT - timedelta(hours=2)
        )
        await store_server_version(
            admin_user, zelda, b"new", updated_at=WRITTEN_AT - timedelta(hours=1)
        )
        bridge = AsyncMock()
        monkeypatch.setattr(engine, "hold_legacy_upload", bridge)
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"old")

        await run_sync(device, remote, gba_dir(gba))

        assert slot_versions(admin_user, zelda)[0].id == old.id
        call = bridge.await_args
        assert call is not None and call.args[0].id == old.id

    async def test_does_not_pull_back_a_save_deleted_on_the_server(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")
        db_deleted_asset_handler.record_deletion(
            admin_user.id, zelda.id, SAVE, hash_of(b"progress")
        )

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts == SyncCounts(unchanged=1)
        assert slot_versions(admin_user, zelda) == []
        assert remote.names(GBA_DIR) == {SAVE}

    async def test_pulls_deleted_bytes_written_again_after_the_deletion(
        self, device, remote, gba, zelda, admin_user
    ):
        db_deleted_asset_handler.record_deletion(
            admin_user.id, zelda.id, SAVE, hash_of(b"progress")
        )
        remote.add_file(
            f"{GBA_DIR}/{SAVE}",
            b"progress",
            datetime.now(timezone.utc) + timedelta(hours=1),
        )

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pulled == 1

    async def test_an_unchanged_file_is_not_downloaded_again(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")
        await run_sync(device, remote, gba_dir(gba))
        remote.reads.clear()

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.unchanged == 1 and counts.pulled == 0
        assert remote.reads == []
        assert len(slot_versions(admin_user, zelda)) == 1

    async def test_a_device_change_adds_a_version(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")
        await run_sync(device, remote, gba_dir(gba))
        # Older than the sync, as a device keeping local time can write.
        remote.add_file(
            f"{GBA_DIR}/{SAVE}", b"more progress", WRITTEN_AT - timedelta(hours=5)
        )

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pulled == 1
        assert len(slot_versions(admin_user, zelda)) == 2

    async def test_keeps_max_saves_per_slot_versions(
        self, device, remote, gba, zelda, admin_user, monkeypatch
    ):
        monkeypatch.setattr(engine, "MAX_SAVES_PER_SLOT", 1)
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"one")
        await run_sync(device, remote, gba_dir(gba))
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"two", WRITTEN_AT + timedelta(hours=1))

        await run_sync(device, remote, gba_dir(gba))

        [save] = slot_versions(admin_user, zelda)
        assert save.content_hash == content_hash_of_bytes(b"two")

    async def test_counts_a_file_no_rom_matches(self, device, remote, gba, zelda):
        remote.add_file(f"{GBA_DIR}/Metroid.srm", b"x")

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts == SyncCounts(unmatched=1)

    async def test_skips_other_files_and_folders(self, device, remote, gba, zelda):
        remote.add_file(f"{GBA_DIR}/Zelda.png", b"screenshot")
        remote.add_file(f"{GBA_DIR}/Zelda.srm.ROMMNEW", b"staged")
        remote.add_dir(f"{GBA_DIR}/Zelda.srm.d")

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts == SyncCounts()
        assert remote.reads == []

    async def test_a_missing_directory_skips_only_that_location(
        self, device, remote, gba, zelda, psp
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")

        counts = await run_sync(
            device,
            remote,
            SaveLocation(platform=psp, path="/missing"),
            gba_dir(gba),
        )

        assert counts.pulled == 1


class TestPush:
    async def test_pushes_a_newer_server_version(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"old")
        await run_sync(device, remote, gba_dir(gba))
        await store_server_version(admin_user, zelda, b"restored")

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pushed == 1
        assert remote.files[f"{GBA_DIR}/{SAVE}"][0] == b"restored"
        assert remote.names(GBA_DIR) == {SAVE}

    async def test_a_pushed_file_is_not_pulled_back(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"old")
        await run_sync(device, remote, gba_dir(gba))
        await store_server_version(admin_user, zelda, b"restored")
        await run_sync(device, remote, gba_dir(gba))
        remote.reads.clear()

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts == SyncCounts(unchanged=1)
        assert remote.reads == []

    async def test_pushes_a_slot_the_device_never_had(
        self, device, remote, gba, zelda, admin_user
    ):
        await store_server_version(admin_user, zelda, b"from the web")

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pushed == 1
        assert remote.files[f"{GBA_DIR}/{SAVE}"][0] == b"from the web"

    async def test_plans_and_reports_a_push_the_device_never_had(
        self, device, remote, gba, zelda, admin_user
    ):
        await store_server_version(admin_user, zelda, b"from the web")
        session = db_sync_session_handler.create_session(
            device_id=device.id, user_id=device.user_id
        )

        await _PushPullSync(
            device, remote, [gba_dir(gba)], session.id, UNRESTRICTED
        ).run()

        stored = db_sync_session_handler.get_session(
            session_id=session.id, user_id=device.user_id
        )
        assert stored and stored.operations_planned == 1
        progress = sync_sockets.emit_sync_progress
        assert isinstance(progress, AsyncMock) and progress.await_args
        assert progress.await_args.kwargs["operations_completed"] == 1
        assert progress.await_args.kwargs["operations_planned"] == 1
        assert progress.await_args.kwargs["current_file"] == SAVE

    async def test_does_not_restore_a_slot_dropped_on_the_device(
        self, device, remote, gba, zelda
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")
        await run_sync(device, remote, gba_dir(gba))
        await remote.remove(f"{GBA_DIR}/{SAVE}")

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pushed == 0
        assert remote.names(GBA_DIR) == set()

    async def test_a_dropped_slot_comes_back_with_a_newer_version(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")
        await run_sync(device, remote, gba_dir(gba))
        await remote.remove(f"{GBA_DIR}/{SAVE}")
        await store_server_version(admin_user, zelda, b"from another device")
        await prune_save_slot(admin_user.id, zelda.id, SAVE, 1)

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pushed == 1
        assert remote.files[f"{GBA_DIR}/{SAVE}"][0] == b"from another device"

    async def test_a_pushed_slot_the_device_drops_stays_dropped_until_a_newer_version(
        self, device, remote, gba, zelda, admin_user
    ):
        await store_server_version(
            admin_user,
            zelda,
            b"from the web",
            updated_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        await run_sync(device, remote, gba_dir(gba))
        await remote.remove(f"{GBA_DIR}/{SAVE}")
        assert (await run_sync(device, remote, gba_dir(gba))).pushed == 0
        await store_server_version(
            admin_user,
            zelda,
            b"newer",
            updated_at=datetime.now(timezone.utc) + timedelta(minutes=2),
        )

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pushed == 1
        assert remote.files[f"{GBA_DIR}/{SAVE}"][0] == b"newer"

    async def test_an_untracked_slot_stays_dropped_despite_a_newer_version(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")
        await run_sync(device, remote, gba_dir(gba))
        await remote.remove(f"{GBA_DIR}/{SAVE}")
        db_device_save_sync_handler.set_untracked(
            device_id=device.id,
            save_id=slot_versions(admin_user, zelda)[0].id,
            untracked=True,
        )
        await store_server_version(admin_user, zelda, b"from another device")

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pushed == 0
        assert remote.names(GBA_DIR) == set()

    async def test_a_slot_held_for_one_emulator_still_reaches_another(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")
        remote.add_dir("/saves/mgba")
        await store_server_version(admin_user, zelda, b"from mgba", emulator="mgba")
        mgba_dir = gba_dir(gba, path="/saves/mgba", emulator="mgba")

        await run_sync(device, remote, gba_dir(gba), mgba_dir)

        assert remote.files[f"/saves/mgba/{SAVE}"][0] == b"from mgba"

    async def test_a_reset_device_gets_a_dropped_slot_again(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")
        await run_sync(device, remote, gba_dir(gba))
        await remote.remove(f"{GBA_DIR}/{SAVE}")
        db_device_save_sync_handler.delete_syncs_for_device(device.id)

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pushed == 1
        assert remote.files[f"{GBA_DIR}/{SAVE}"][0] == b"progress"

    async def test_does_not_push_a_slot_another_client_names(
        self, device, remote, gba, zelda, admin_user
    ):
        await store_server_version(
            admin_user, zelda, b"retroarch", slot="autosave", file_name=SAVE
        )

        counts = await run_sync(device, remote, gba_dir(gba, extension=None))

        assert counts.pushed == 0
        assert remote.names(GBA_DIR) == set()

    async def test_a_non_portable_location_takes_only_its_own_versions(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"old")
        await run_sync(device, remote, gba_dir(gba, portable=False))
        await store_server_version(admin_user, zelda, b"from elsewhere")

        counts = await run_sync(device, remote, gba_dir(gba, portable=False))

        assert counts.pushed == 0
        assert remote.files[f"{GBA_DIR}/{SAVE}"][0] == b"old"

    @pytest.mark.parametrize(
        "leftovers, kept",
        [
            ({f"{SAVE}.ROMMOLD": b"old"}, b"old"),
            ({f"{SAVE}.ROMMOLD": b"old", SAVE: b"new"}, b"new"),
            ({f"{SAVE}.ROMMNEW": b"partial", SAVE: b"current"}, b"current"),
        ],
    )
    async def test_finishes_or_undoes_an_interrupted_push(
        self, device, remote, gba, leftovers, kept
    ):
        for name, data in leftovers.items():
            remote.add_file(f"{GBA_DIR}/{name}", data)

        await run_sync(device, remote, gba_dir(gba))

        assert remote.names(GBA_DIR) == {SAVE}
        assert remote.files[f"{GBA_DIR}/{SAVE}"][0] == kept


class TestConflict:
    async def test_leaves_both_sides_when_both_changed(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"base")
        await run_sync(device, remote, gba_dir(gba))
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"device", WRITTEN_AT + timedelta(hours=1))
        await store_server_version(admin_user, zelda, b"server")

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.conflicts == 1
        assert remote.files[f"{GBA_DIR}/{SAVE}"][0] == b"device"
        assert len(slot_versions(admin_user, zelda)) == 2


class TestWritesDuringSync:
    async def test_skips_a_file_rewritten_while_read(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"before")

        def game_saves(path: str) -> None:
            remote.on_read = None
            remote.add_file(path, b"after!", WRITTEN_AT + timedelta(hours=1))

        remote.on_read = game_saves

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pulled == 0
        assert slot_versions(admin_user, zelda) == []
        assert (await run_sync(device, remote, gba_dir(gba))).pulled == 1

    async def test_abandons_a_push_when_the_game_saves_meanwhile(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"old")
        await run_sync(device, remote, gba_dir(gba))
        await store_server_version(admin_user, zelda, b"restored")

        def game_saves(path: str) -> None:
            remote.on_write = None
            remote.add_file(f"{GBA_DIR}/{SAVE}", b"played")

        remote.on_write = game_saves

        counts = await run_sync(device, remote, gba_dir(gba))

        assert counts.pushed == 0
        assert remote.files[f"{GBA_DIR}/{SAVE}"][0] == b"played"
        assert remote.names(GBA_DIR) == {SAVE}

    async def test_stops_reading_past_the_byte_limit(
        self, device, remote, gba, zelda, admin_user
    ):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"x" * 20)
        # Listed small enough to pass, then the read returns more.
        remote.listed_sizes[f"{GBA_DIR}/{SAVE}"] = 1

        counts = await run_sync(device, remote, gba_dir(gba, max_bytes=10))

        assert counts.failed == 1
        assert slot_versions(admin_user, zelda) == []


def test_a_stored_deflate64_save_is_not_sent(psp: Platform, tmp_path: Path):
    path = tmp_path / "save.zip"
    with zipfile.ZipFile(path, "w", 9) as zf:
        zf.writestr(f"{FOLDER}/DATA.BIN", b"data" * 100)

    with pytest.raises(engine.SaveInvalid, match="Deflate64"):
        engine._stored_members(str(path), FOLDER, psp_dir(psp))


class TestFolders:
    async def test_pulls_a_folder_as_one_zipped_version(
        self, device, remote, psp, gta, admin_user
    ):
        remote.add_folder(
            f"{PSP_DIR}/{FOLDER}", {"PARAM.SFO": b"sfo", "DATA.BIN": b"progress"}
        )

        counts = await run_sync(device, remote, psp_dir(psp))

        assert counts.pulled == 1
        [save] = slot_versions(admin_user, gta, FOLDER)
        assert save.file_name.startswith(f"{FOLDER} [") and save.file_name.endswith(
            ".zip"
        )
        stored = fs_asset_handler.validate_path(save.full_path)
        with zipfile.ZipFile(stored) as zf:
            assert sorted(zf.namelist()) == [
                f"{FOLDER}/DATA.BIN",
                f"{FOLDER}/PARAM.SFO",
            ]
            assert save.content_hash == hash_zip_contents(zf)

    async def test_pushes_a_newer_folder_version(
        self, device, remote, psp, gta, admin_user
    ):
        remote.add_folder(f"{PSP_DIR}/{FOLDER}", {"DATA.BIN": b"old"})
        await run_sync(device, remote, psp_dir(psp))
        restored = {"PARAM.SFO": b"sfo", "DATA.BIN": b"restored"}
        await store_server_version(
            admin_user,
            gta,
            _zip_folder(FOLDER, restored),
            slot=FOLDER,
            file_name=f"{FOLDER}.zip",
        )

        counts = await run_sync(device, remote, psp_dir(psp))

        assert counts.pushed == 1
        assert remote.folder(f"{PSP_DIR}/{FOLDER}") == restored
        assert remote.names(PSP_DIR) == {FOLDER}

    async def test_does_not_push_a_zip_holding_another_path(
        self, device, remote, psp, gta, admin_user
    ):
        remote.add_folder(f"{PSP_DIR}/{FOLDER}", {"DATA.BIN": b"old"})
        await run_sync(device, remote, psp_dir(psp))
        await store_server_version(
            admin_user,
            gta,
            _zip_folder("../escape", {"DATA.BIN": b"bad"}),
            slot=FOLDER,
            file_name=f"{FOLDER}.zip",
        )

        counts = await run_sync(device, remote, psp_dir(psp))

        assert counts.failed == 1
        assert remote.folder(f"{PSP_DIR}/{FOLDER}") == {"DATA.BIN": b"old"}

    async def test_skips_a_folder_holding_a_subfolder(
        self, device, remote, psp, gta, admin_user
    ):
        remote.add_folder(f"{PSP_DIR}/{FOLDER}/nested", {"DATA.BIN": b"x"})

        counts = await run_sync(device, remote, psp_dir(psp))

        assert counts.failed == 1
        assert slot_versions(admin_user, gta, FOLDER) == []


def _owner_visibility(user: User) -> RomVisibilityFilter:
    return db_permission_handler.get_user_visibilities([user.id])[user.id]


class TestRomsHiddenFromTheOwner:
    @pytest.fixture
    def viewer_device(self, viewer_user: User) -> Device:
        return db_device_handler.add_device(
            Device(id="hidden", user_id=viewer_user.id, sync_mode=SyncMode.PUSH_PULL)
        )

    async def test_a_hidden_roms_save_is_not_pulled(
        self, viewer_device, remote, gba, zelda, viewer_user
    ):
        hide(PermEntity.ROMS, zelda.id, user_id=viewer_user.id)
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")

        counts = await run_sync(
            viewer_device,
            remote,
            gba_dir(gba),
            visibility=_owner_visibility(viewer_user),
        )

        assert counts == SyncCounts(unmatched=1)
        assert remote.reads == []

    async def test_a_hidden_roms_save_is_not_pushed(
        self, viewer_device, remote, gba, zelda, viewer_user
    ):
        await store_server_version(viewer_user, zelda, b"hidden")
        hide(PermEntity.ROMS, zelda.id, user_id=viewer_user.id)

        counts = await run_sync(
            viewer_device,
            remote,
            gba_dir(gba),
            visibility=_owner_visibility(viewer_user),
        )

        assert counts.pushed == 0
        assert remote.writes == []

    async def test_a_rom_above_the_owners_age_limit_is_not_pushed(
        self, viewer_device, remote, gba, viewer_user
    ):
        mature = make_esrb_rated_rom(gba, "Zelda", "M")
        await store_server_version(viewer_user, mature, b"mature")
        db_user_handler.update_user(viewer_user.id, {"age_limit": 12})

        counts = await run_sync(
            viewer_device,
            remote,
            gba_dir(gba),
            visibility=_owner_visibility(viewer_user),
        )

        assert counts.pushed == 0
        assert remote.writes == []


class TestSyncDevice:
    @pytest.fixture
    def ssh(self) -> Iterator[MagicMock]:
        handler = MagicMock()
        handler.connect = AsyncMock(return_value=MagicMock())
        with patch.object(targets, "get_ssh_sync_handler", return_value=handler):
            yield handler

    @pytest.fixture
    def connect(self, ssh: MagicMock, remote: FakeRemote) -> Iterator[AsyncMock]:
        with patch.object(
            SftpRemote, "open", AsyncMock(return_value=remote)
        ) as open_sftp:
            yield open_sftp

    async def test_completes_the_session(self, device, connect, remote, gba, zelda):
        remote.add_file(f"{GBA_DIR}/{SAVE}", b"progress")

        result = await sync_device(device)

        assert result["status"] == "completed" and result["pulled"] == 1
        [session] = db_sync_session_handler.get_sessions(
            user_id=device.user_id, device_id=device.id
        )
        assert session.status == SyncSessionStatus.COMPLETED
        assert session.operations_completed == 1
        refreshed = db_device_handler.get_device_by_id(device.id)
        assert refreshed and refreshed.last_seen is not None
        assert remote.closed

    async def test_reuses_the_session_the_trigger_created(
        self, device, connect, gba, zelda
    ):
        requested = db_sync_session_handler.create_session(
            device_id=device.id, user_id=device.user_id
        )

        await sync_device(device, session_id=requested.id)

        [session] = db_sync_session_handler.get_sessions(
            user_id=device.user_id, device_id=device.id
        )
        assert session.id == requested.id
        assert session.status == SyncSessionStatus.COMPLETED

    async def test_skips_an_unreachable_device_on_a_scheduled_run(
        self, device, ssh, gba
    ):
        ssh.connect.side_effect = RemoteUnreachable("deck.local port 22")

        result = await sync_device(device)

        assert result["status"] == "offline"
        assert not db_sync_session_handler.get_sessions(
            user_id=device.user_id, device_id=device.id
        )

    async def test_fails_a_requested_sync_of_an_unreachable_device(
        self, device, ssh, gba
    ):
        ssh.connect.side_effect = RemoteUnreachable("deck.local port 22")
        requested = db_sync_session_handler.create_session(
            device_id=device.id, user_id=device.user_id
        )

        result = await sync_device(device, session_id=requested.id)

        assert result["status"] == "connection_failed"
        [session] = db_sync_session_handler.get_sessions(
            user_id=device.user_id, device_id=device.id
        )
        assert session.status == SyncSessionStatus.FAILED

    async def test_a_misconfigured_connection_fails_even_a_scheduled_run(
        self, device, ssh, gba
    ):
        ssh.connect.side_effect = ValueError("deck.local is not in known_hosts")

        result = await sync_device(device)

        assert result["status"] == "connection_failed"
        [session] = db_sync_session_handler.get_sessions(
            user_id=device.user_id, device_id=device.id
        )
        assert session.status == SyncSessionStatus.FAILED

    async def test_a_sync_past_its_time_is_stopped(
        self, device, connect, remote, gba, zelda, monkeypatch
    ):
        async def never(_path: str) -> None:
            await asyncio.Event().wait()

        monkeypatch.setattr(engine, "DEVICE_SYNC_SECONDS", 0.05)
        monkeypatch.setattr(remote, "list", never)

        async with asyncio.timeout(5):
            result = await sync_device(device)

        assert result["status"] == "failed"
        assert result["error"].startswith("Stopped after")
        [session] = db_sync_session_handler.get_sessions(user_id=device.user_id)
        assert session.status == SyncSessionStatus.FAILED
        assert remote.closed
        # The next sync may start at once.
        monkeypatch.undo()
        assert not await async_cache.keys(f"{CACHE_PREFIX}:lock:*")

    async def test_a_device_that_stops_answering_ends_the_sync(
        self, device, connect, remote, gba, zelda, monkeypatch
    ):
        for index in range(3):
            remote.add_file(f"{GBA_DIR}/Zelda ({index}).srm", b"save")
        stat = AsyncMock(side_effect=RemoteUnreachable("gone"))
        monkeypatch.setattr(remote, "stat", stat)
        monkeypatch.setattr(SaveLocation, "match_rom", AsyncMock(return_value=zelda))

        result = await sync_device(device)

        assert result["status"] == "failed"
        stat.assert_awaited_once()

    async def test_refuses_more_saves_than_one_sync_takes(
        self, device, connect, remote, gba, zelda, monkeypatch
    ):
        monkeypatch.setattr(engine, "_MAX_SYNC_ENTRIES", 2)
        for index in range(3):
            remote.add_file(f"{GBA_DIR}/{index}.srm", b"save")

        result = await sync_device(device)

        assert result["status"] == "failed"
        assert "saves" in result["error"]

    async def test_refuses_a_second_sync_of_the_same_host(self, device, connect, gba):
        await async_cache.set(f"{CACHE_PREFIX}:lock:ssh:deck.local:22:root", "1")

        result = await sync_device(device)

        assert result["status"] == "busy"
        connect.assert_not_called()

    @pytest.mark.parametrize(
        "sync_config",
        [
            None,
            {"ssh_host": "deck.local"},
            _config(save_directories=[{"platform_slug": "nes", "path": "/saves"}]),
        ],
    )
    async def test_settings_that_name_nothing_to_sync_fail(
        self, device, connect, gba, sync_config
    ):
        db_device_handler.update_device(
            device_id=device.id,
            user_id=device.user_id,
            data={"sync_config": sync_config},
        )
        changed = db_device_handler.get_device_by_id(device.id)
        assert changed is not None

        result = await sync_device(changed)

        assert result["status"] == "error"
        connect.assert_not_called()

    async def test_a_disabled_owner_syncs_nothing(self, device, connect, gba):
        db_user_handler.update_user(device.user_id, {"enabled": False})

        result = await sync_device(device)

        assert result["status"] == "error"
        connect.assert_not_called()
