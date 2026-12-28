"""Library scans of new files, run against a real library folder and database."""

import asyncio
import hashlib
import io
import os
import shutil
import zlib
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fakeredis import FakeRedis
from mutagen.id3 import APIC, ID3
from PIL import Image
from sqlalchemy import func, select
from tests.factories import make_platform, make_rom

from endpoints.sockets import scan as scan_module
from endpoints.sockets.scan import STOP_SCAN_FLAG, ScanStats
from handler.auth.rom_visibility import UNRESTRICTED, RomVisibilityFilter
from handler.database import db_permission_handler, db_rom_handler
from handler.database.base_handler import sync_session
from handler.database.roms_handler import ScannedRom, StoredRom
from handler.filesystem import (
    fs_firmware_handler,
    fs_platform_handler,
    fs_resource_handler,
    fs_rom_handler,
)
from handler.scan import new_roms
from handler.scan.audience import ScanAudience
from handler.scan.sources import MetadataSource, ScanType
from handler.scan_handler import scan_rom
from handler.socket_handler import user_room
from logger.logger import log
from models.permission import PermEntity
from models.platform import Platform
from models.rom import Rom, RomFile, TrackMeta
from models.user import User
from utils.context import initialize_context
from utils.hashing import crc32_to_hex

SLUG = "gba"
SLOTS = 2
SILENCE = Path(__file__).parents[2] / "utils/fixtures/audio/silence.mp3"
# Far below the group delay these tests set, so only a lost waiter reaches it.
DEADLINE_SECONDS = 30


@pytest.fixture
def platform() -> Platform:
    return make_platform(SLUG)


@pytest.fixture(autouse=True)
def scan_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    """Parallel workers can share one Redis, and with it the stop flag."""
    redis = FakeRedis()
    monkeypatch.setattr(scan_module, "redis_client", redis)
    return redis


@pytest.fixture(autouse=True)
def _scan_setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    library = tmp_path / "library"
    for handler in (fs_rom_handler, fs_platform_handler, fs_firmware_handler):
        monkeypatch.setattr(handler, "base_path", library)
    monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path / "resources")
    # Looking the platform up would reach the providers.
    monkeypatch.setattr(scan_module, "scan_platform", scan_platform_offline)
    monkeypatch.setattr(scan_module, "SCAN_WORKERS", SLOTS)
    monkeypatch.setattr(new_roms, "MAX_GROUP_DELAY_SECONDS", 3600)


def roms_folder(tmp_path: Path, slug: str) -> Path:
    folder = tmp_path / "library" / fs_rom_handler.get_roms_fs_structure(slug)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


@pytest.fixture
def add_files(tmp_path: Path) -> Callable[..., None]:
    folder = roms_folder(tmp_path, SLUG)

    def add(*names: str) -> None:
        for name in names:
            (folder / name).write_bytes(content(name))

    return add


@pytest.fixture
def group_sizes(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    sizes: list[int] = []
    store = db_rom_handler.add_scanned_roms

    def record(scanned: Sequence[ScannedRom]) -> list[StoredRom]:
        sizes.append(len(scanned))
        return store(scanned)

    monkeypatch.setattr(db_rom_handler, "add_scanned_roms", record)
    return sizes


async def scan_platform_offline(fs_slug: str, _: list[str]) -> Platform:
    return Platform(slug=fs_slug, fs_slug=fs_slug, name=fs_slug)


def content(name: str) -> bytes:
    return f"content of {name}".encode()


async def run_scan(
    metadata_sources: Sequence[str] = (),
    socket_manager: AsyncMock | None = None,
    *,
    slug: str = SLUG,
    scan_type: ScanType = ScanType.QUICK,
) -> tuple[ScanStats, set[int]]:
    stats, scanned_ids = ScanStats(), set[int]()
    async with initialize_context(), asyncio.timeout(DEADLINE_SECONDS):
        await scan_module._identify_platform(
            platform_slug=slug,
            scan_type=scan_type,
            fs_platforms=[slug],
            roms_ids=[],
            metadata_sources=list(metadata_sources),
            launchbox_remote_enabled=False,
            audience=ScanAudience.load(socket_manager or AsyncMock()),
            scan_stats=stats,
            scanned_rom_ids=scanned_ids,
        )
    return stats, scanned_ids


def stored_roms(platform: Platform) -> dict[str, Rom]:
    return {
        rom.fs_name: rom
        for rom in db_rom_handler.get_roms_scalar(
            platform_ids=[platform.id], visibility=UNRESTRICTED
        )
    }


async def test_new_files_are_stored_together(
    platform: Platform, add_files, group_sizes: list[int]
):
    names = [f"Game {i} (USA).gba" for i in range(5)]
    add_files(*names)

    stats, scanned_ids = await run_scan()

    assert group_sizes == [5]
    roms = stored_roms(platform)
    assert set(roms) == set(names)
    assert scanned_ids == {rom.id for rom in roms.values()}
    assert (stats.scanned_roms, stats.new_roms) == (5, 5)
    for name, rom in roms.items():
        sha1 = hashlib.sha1(content(name), usedforsecurity=False).hexdigest()
        assert rom.sha1_hash == sha1
        assert rom.regions == ["USA"]
        with sync_session() as session:
            files = session.scalars(select(RomFile).where(RomFile.rom_id == rom.id))
            assert [(f.file_name, f.sha1_hash) for f in files] == [(name, sha1)]


@pytest.mark.parametrize(
    ("scan_type", "is_identifying"),
    [(ScanType.QUICK, False), (ScanType.HASHES, True)],
)
async def test_a_new_rom_without_a_lookup_is_reported_once(
    platform: Platform,
    admin_user: User,
    add_files,
    scan_type: ScanType,
    is_identifying: bool,
):
    add_files("A.gba")
    socket_manager = AsyncMock()

    await run_scan(socket_manager=socket_manager, scan_type=scan_type)

    assert [
        call.args[1]["is_identifying"]
        for call in socket_manager.emit.await_args_list
        if call.args[0] == "scan:scanning_rom"
    ] == [is_identifying]


@pytest.mark.parametrize("rule", ["hidden platform", "unrated hidden"])
async def test_a_grouped_rom_is_reported_only_to_users_who_can_see_it(
    platform: Platform,
    add_files,
    group_sizes: list[int],
    monkeypatch: pytest.MonkeyPatch,
    rule: str,
):
    viewer_id, restricted_id = 1, 2
    restricted = (
        RomVisibilityFilter(hidden_platform_ids=frozenset({platform.id}))
        if rule == "hidden platform"
        else RomVisibilityFilter(hide_unrated_roms=True)
    )
    monkeypatch.setattr(
        db_permission_handler,
        "get_user_visibilities",
        lambda: {viewer_id: UNRESTRICTED, restricted_id: restricted},
    )
    add_files("A.gba", "B.gba")
    socket_manager = AsyncMock()

    await run_scan(socket_manager=socket_manager)

    assert group_sizes == [2]
    assert [
        call.kwargs["to"]
        for call in socket_manager.emit.await_args_list
        if call.args[0] == "scan:scanning_rom"
    ] == [[user_room(viewer_id)]] * 2


@pytest.mark.parametrize("metadata_sources", [(), (MetadataSource.IGDB,)])
async def test_a_new_rom_takes_over_the_hides_of_the_same_file(
    platform: Platform,
    viewer_user: User,
    add_files,
    monkeypatch: pytest.MonkeyPatch,
    metadata_sources: tuple[str, ...],
):
    twin = make_platform(SLUG, fs_slug=f"./{SLUG}")
    hidden = make_rom(twin, "Hidden", fs_extension="gba")
    db_permission_handler.add_hidden_entity(
        PermEntity.ROMS, hidden.id, user_id=viewer_user.id
    )

    async def look_up(**kwargs: Any) -> Rom:
        kwargs["metadata_sources"] = []
        return await scan_rom(**kwargs)

    monkeypatch.setattr(scan_module, "scan_rom", look_up)
    add_files("Hidden.gba", "Shown.gba")
    socket_manager = AsyncMock()

    await run_scan(metadata_sources, socket_manager)

    roms = stored_roms(platform)
    assert db_permission_handler.is_rom_hidden(roms["Hidden.gba"].id)
    assert not db_permission_handler.is_rom_hidden(roms["Shown.gba"].id)
    assert {
        call.args[1]["fs_name"]
        for call in socket_manager.emit.await_args_list
        if call.args[0] == "scan:scanning_rom"
        and user_room(viewer_user.id) in call.kwargs["to"]
    } == {"Shown.gba"}


async def test_a_second_scan_stores_nothing(
    platform: Platform, add_files, group_sizes: list[int]
):
    add_files("A.gba", "B.gba")
    await run_scan()
    before = {name: rom.id for name, rom in stored_roms(platform).items()}

    await run_scan()

    assert group_sizes == [2]
    assert {name: rom.id for name, rom in stored_roms(platform).items()} == before


async def test_a_renamed_file_ends_its_read_and_keeps_its_entry(
    platform: Platform, add_files, group_sizes: list[int]
):
    """The other new files would wait on a reassociated one that held on to its read."""
    hashes = {
        f"{kind}_hash": hashlib.new(
            kind, content("Renamed.gba"), usedforsecurity=False
        ).hexdigest()
        for kind in ("md5", "sha1")
    }
    missing = make_rom(
        platform,
        "Old Name",
        fs_extension="gba",
        crc_hash=crc32_to_hex(zlib.crc32(content("Renamed.gba"))),
        **hashes,
    )
    add_files("A.gba", "B.gba", "Renamed.gba")

    await run_scan()

    roms = stored_roms(platform)
    assert set(roms) == {"A.gba", "B.gba", "Renamed.gba"}
    assert roms["Renamed.gba"].id == missing.id
    assert group_sizes == [2]


async def test_a_stopped_scan_stores_what_it_read(
    platform: Platform,
    scan_redis: FakeRedis,
    add_files,
    group_sizes: list[int],
    monkeypatch: pytest.MonkeyPatch,
):
    add_files(*(f"{i}.gba" for i in range(6)))
    rebuild = scan_module._rebuild_rom_files

    async def stop_after_reading(*args: Any, **kwargs: Any) -> Any:
        scan_redis.set(STOP_SCAN_FLAG, 1)
        return await rebuild(*args, **kwargs)

    monkeypatch.setattr(scan_module, "_rebuild_rom_files", stop_after_reading)
    stats, _ = await run_scan()

    stored = stored_roms(platform)
    assert 1 <= len(stored) <= SLOTS
    assert group_sizes == [len(stored)]
    assert stats.new_roms == len(stored)


def add_unstorable_file(folder: Path) -> None:
    """Add a file whose name isn't valid UTF-8 next to a plain one."""
    folder.mkdir(parents=True)
    (folder / "good.gba").write_bytes(b"good")
    Path(os.fsdecode(os.fsencode(folder) + b"/b\xc3x.gba")).write_bytes(b"odd")


@pytest.fixture
def no_log(monkeypatch: pytest.MonkeyPatch) -> None:
    """pytest-xdist can't send a captured log holding a name that isn't UTF-8."""
    monkeypatch.setattr(log, "disabled", True)


@pytest.mark.usefixtures("no_log")
@pytest.mark.parametrize("sources", [[], [MetadataSource.IGDB]])
async def test_files_the_database_refuses_leave_their_rom_stored(
    platform: Platform,
    admin_user: User,
    tmp_path: Path,
    add_files,
    sources: list[str],
):
    add_unstorable_file(roms_folder(tmp_path, SLUG) / "Folder" / "nested")
    add_files("A.gba", "B.gba")
    socket_manager = AsyncMock()

    await run_scan(sources, socket_manager)

    assert {
        call.args[1]["fs_name"]
        for call in socket_manager.emit.await_args_list
        if call.args[0] == "scan:scanning_rom"
    } == {"A.gba", "B.gba", "Folder"}

    roms = stored_roms(platform)
    assert set(roms) == {"A.gba", "B.gba", "Folder"}
    assert roms["Folder"].path_cover_s == ""
    with sync_session() as session:
        owners = session.scalars(select(RomFile.rom_id)).all()
    assert set(owners) == {roms["A.gba"].id, roms["B.gba"].id}


@pytest.mark.usefixtures("no_log")
async def test_a_folder_with_an_unstorable_name_at_its_top_is_not_stored(
    platform: Platform, tmp_path: Path, add_files
):
    add_unstorable_file(roms_folder(tmp_path, SLUG) / "Folder")
    add_files("A.gba")

    await run_scan()

    assert set(stored_roms(platform)) == {"A.gba"}


async def test_rows_waiting_for_a_lookup_never_outnumber_the_slots(
    platform: Platform, add_files, monkeypatch: pytest.MonkeyPatch
):
    """A scan stopped halfway leaves these rows without metadata, and a later
    quick scan skips them."""
    add_files(*(f"{i}.gba" for i in range(8)))
    identify_rom = scan_module._identify_rom
    finished = 0
    waiting: list[int] = []

    async def look_up(**kwargs: Any) -> Rom:
        # Give the other reads every chance to store their own rows first.
        await asyncio.sleep(0.05)
        with sync_session() as session:
            stored = session.scalar(select(func.count()).select_from(Rom)) or 0
        waiting.append(stored - finished)
        kwargs["metadata_sources"] = []
        return await scan_rom(**kwargs)

    async def identify(**kwargs: Any) -> None:
        nonlocal finished
        await identify_rom(**kwargs)
        finished += 1

    monkeypatch.setattr(scan_module, "scan_rom", look_up)
    monkeypatch.setattr(scan_module, "_identify_rom", identify)

    await run_scan([MetadataSource.IGDB])

    assert len(stored_roms(platform)) == len(waiting) == 8
    assert max(waiting) == SLOTS


def add_soundtrack_rom(folder: Path, name: str) -> None:
    """A folder ROM with one game file and one track that embeds a cover."""
    tracks = folder / name / "soundtrack"
    tracks.mkdir(parents=True)
    (folder / name / "game.gba").write_bytes(content(name))
    track = tracks / "01.mp3"
    shutil.copy(SILENCE, track)
    cover = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(cover, "PNG")
    tags = ID3()
    tags.add(APIC(encoding=3, mime="image/png", type=3, desc="", data=cover.getvalue()))
    tags.save(track)


def track_covers() -> list[tuple[bool, bool]]:
    """For each stored track, whether its file embeds a cover and one is saved."""
    with sync_session() as session:
        return [
            (meta.has_embedded_cover, bool(meta.cover_path))
            for meta in session.scalars(select(TrackMeta))
        ]


def stored_file_count() -> int:
    with sync_session() as session:
        return session.scalar(select(func.count()).select_from(RomFile)) or 0


@pytest.fixture
def dying_scan(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """Every scan ends right after storing its rows, until this patch is undone."""
    with monkeypatch.context() as patch:
        patch.setattr(
            scan_module, "scan_rom", AsyncMock(side_effect=RuntimeError("killed"))
        )
        yield patch


class TestSoundtrackCovers:
    async def test_the_rom_is_stored_alone_and_its_files_after_the_lookup(
        self,
        platform: Platform,
        add_files,
        tmp_path: Path,
        group_sizes: list[int],
        monkeypatch: pytest.MonkeyPatch,
    ):
        add_files("A.gba", "B.gba")
        add_soundtrack_rom(roms_folder(tmp_path, SLUG), "Album")
        files_at_lookup: list[int] = []

        async def look_up(**kwargs: Any) -> Rom:
            if kwargs["rom"].fs_name == "Album":
                with sync_session() as session:
                    rows = select(RomFile).where(RomFile.rom_id == kwargs["rom"].id)
                    files_at_lookup.append(len(session.scalars(rows).all()))
            return await scan_rom(**kwargs)

        monkeypatch.setattr(scan_module, "scan_rom", look_up)

        await run_scan()

        assert sorted(group_sizes) == [1, 2]
        assert files_at_lookup == [0]
        assert stored_file_count() == 4
        assert track_covers() == [(True, True)]

    @pytest.mark.parametrize("sources", [[], [MetadataSource.IGDB]])
    async def test_a_quick_rescan_repairs_a_scan_that_died(
        self,
        platform: Platform,
        tmp_path: Path,
        dying_scan: pytest.MonkeyPatch,
        sources: list[str],
    ):
        add_soundtrack_rom(roms_folder(tmp_path, SLUG), "Album")

        await run_scan(sources)
        assert set(stored_roms(platform)) == {"Album"}
        assert track_covers() == []

        dying_scan.undo()
        await run_scan()

        assert set(stored_roms(platform)) == {"Album"}
        assert stored_file_count() == 2
        assert track_covers() == [(True, True)]


async def test_a_pico8_cart_is_stored_alone_and_keeps_its_slot(
    tmp_path: Path, group_sizes: list[int], monkeypatch: pytest.MonkeyPatch
):
    """A cart row without its cover is never given one by a later quick scan."""
    platform = make_platform("pico")
    folder = roms_folder(tmp_path, "pico")
    for i in range(6):
        Image.new("RGB", (16, 16), (i, 0, 0)).save(folder / f"{i}.p8.png")
    uncovered: list[int] = []

    async def look_up(**kwargs: Any) -> Rom:
        await asyncio.sleep(0.05)
        uncovered.append(
            sum(not rom.url_cover for rom in stored_roms(platform).values())
        )
        return await scan_rom(**kwargs)

    monkeypatch.setattr(scan_module, "scan_rom", look_up)

    await run_scan(slug="pico")

    assert group_sizes == [1] * 6
    assert max(uncovered) == SLOTS
    roms = stored_roms(platform)
    assert len(roms) == 6
    assert all(rom.url_cover and rom.path_cover_s for rom in roms.values())


class TestArtworkPaths:
    """NULL says a finished scan found no artwork; "" says none has looked yet."""

    def _paths(self, platform: Platform) -> tuple[str | None, ...]:
        (rom,) = stored_roms(platform).values()
        return rom.path_cover_s, rom.path_cover_l, rom.path_manual

    @pytest.mark.parametrize(
        ("scan_type", "expected"),
        [(ScanType.QUICK, None), (ScanType.COMPLETE, None), (ScanType.HASHES, "")],
    )
    async def test_without_sources(
        self, platform: Platform, add_files, scan_type: ScanType, expected: str | None
    ):
        add_files("A.gba")

        await run_scan(scan_type=scan_type)

        assert self._paths(platform) == (expected,) * 3

    async def test_after_a_failed_lookup(
        self, platform: Platform, add_files, dying_scan: pytest.MonkeyPatch
    ):
        add_files("A.gba")

        await run_scan([MetadataSource.IGDB])

        assert self._paths(platform) == ("", "", "")

    async def test_after_a_lookup_without_artwork(
        self, platform: Platform, add_files, monkeypatch: pytest.MonkeyPatch
    ):
        async def look_up(**kwargs: Any) -> Rom:
            kwargs["metadata_sources"] = []
            return await scan_rom(**kwargs)

        monkeypatch.setattr(scan_module, "scan_rom", look_up)
        add_files("A.gba")

        await run_scan([MetadataSource.IGDB])

        assert self._paths(platform) == (None, None, None)
