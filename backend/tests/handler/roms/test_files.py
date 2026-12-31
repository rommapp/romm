import hashlib
import os
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from tests.factories import make_platform, make_rom

from adapters.services.rom_converto import (
    RomConvertoInfo,
    RomConvertoTimeoutError,
    rom_converto_service,
)
from adapters.services.sigil import SigilExtractionResult, SigilService
from handler.database import db_rom_handler
from handler.filesystem import fs_rom_handler
from handler.filesystem.roms_handler import ParsedRomFiles, category_for_path_parts
from handler.roms.files import refresh_rom_files, select_files
from models.platform import Platform
from models.rom import (
    Rom,
    RomFile,
    RomFileCategory,
    RomIdentity,
    SaveTargetLayout,
)
from models.user import User

FOLDER = "Multi"


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    lib = tmp_path / "library"
    lib.mkdir()
    monkeypatch.setattr(fs_rom_handler, "base_path", lib.resolve())
    return lib


def _write(lib: Path, rel: str, data: bytes) -> os.stat_result:
    path = lib / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path.stat()


def _folder_rom(
    platform: Platform, admin_user: User, lib: Path, files: dict[str, bytes]
) -> Rom:
    """A folder ROM whose rows describe the files on disk, with stored hashes."""
    rom = make_rom(
        platform,
        FOLDER,
        fs_extension="",
        fs_path=f"{platform.fs_slug}/roms",
        fs_size_bytes=sum(len(data) for data in files.values()),
        crc_hash="stored-crc",
        md5_hash="stored-md5",
        sha1_hash="stored-sha1",
    )
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)
    for rel, data in files.items():
        st = _write(lib, f"{rom.fs_path}/{FOLDER}/{rel}", data)
        db_rom_handler.add_rom_file(
            RomFile(
                rom_id=rom.id,
                file_name=Path(rel).name,
                file_path=str(Path(rom.fs_path, FOLDER, rel).parent),
                category=category_for_path_parts(
                    [part.lower() for part in Path(rel).parent.parts]
                ),
                file_size_bytes=st.st_size,
                last_modified=st.st_mtime,
                crc_hash="row-crc",
                md5_hash="row-md5",
                sha1_hash="row-sha1",
            )
        )
    return _reload(rom.id)


def _reload(rom_id: int) -> Rom:
    rom = db_rom_handler.get_rom(rom_id)
    assert rom is not None
    return rom


def _files_by_name(rom_id: int) -> dict[str, RomFile]:
    return {f.file_name: f for f in _reload(rom_id).files}


async def test_registers_new_nested_file(platform, admin_user, library):
    rom = _folder_rom(
        platform, admin_user, library, {"game.bin": b"game", "readme.txt": b"readme"}
    )
    _write(library, f"{rom.fs_path}/{FOLDER}/patches/v2/fix.ips", b"patch bytes")

    result = await refresh_rom_files(rom)

    assert (result.new_files, result.updated_files, result.removed_files) == (1, 0, 0)
    new = _files_by_name(rom.id)["fix.ips"]
    assert new.category == RomFileCategory.PATCH
    assert (
        new.md5_hash == hashlib.md5(b"patch bytes", usedforsecurity=False).hexdigest()
    )
    after = _reload(rom.id)
    assert after.fs_size_bytes == len(b"game") + len(b"readme") + len(b"patch bytes")
    assert after.md5_hash == "stored-md5"


async def test_top_level_addition_updates_rom_hashes_and_size(
    platform, admin_user, library
):
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})
    _write(library, f"{rom.fs_path}/{FOLDER}/extra.bin", b"extra")

    result = await refresh_rom_files(rom)

    assert result.new_files == 1
    either_order = {
        hashlib.md5(a + b, usedforsecurity=False).hexdigest()
        for a, b in ((b"game", b"extra"), (b"extra", b"game"))
    }
    after = _reload(rom.id)
    assert after.md5_hash in either_order
    assert after.fs_size_bytes == len(b"game") + len(b"extra")
    assert (
        _files_by_name(rom.id)["game.bin"].md5_hash
        == hashlib.md5(b"game", usedforsecurity=False).hexdigest()
    )


async def test_unchanged_rom_writes_nothing(platform, admin_user, library, mocker):
    rom = _folder_rom(
        platform, admin_user, library, {"game.bin": b"game", "hack/x.bin": b"hack"}
    )
    sync = mocker.spy(db_rom_handler, "sync_rom_files")
    update = mocker.spy(db_rom_handler, "update_rom")

    result = await refresh_rom_files(rom)

    assert not result.changed
    sync.assert_not_called()
    update.assert_not_called()


async def test_removes_rows_for_vanished_files(platform, admin_user, library):
    rom = _folder_rom(
        platform, admin_user, library, {"game.bin": b"game", "hack/old.bin": b"old"}
    )
    (library / rom.fs_path / FOLDER / "hack/old.bin").unlink()

    result = await refresh_rom_files(rom)

    assert result.removed_files == 1
    assert set(_files_by_name(rom.id)) == {"game.bin"}
    # A nested file leaves the top level, and so the rom hash, alone.
    assert _reload(rom.id).md5_hash == "stored-md5"


async def test_clears_missing_flag(platform, admin_user, library):
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})
    db_rom_handler.update_rom(rom.id, {"missing_from_fs": True})
    rom = _reload(rom.id)

    result = await refresh_rom_files(rom)

    assert not result.changed
    assert _reload(rom.id).missing_from_fs is False


async def test_empty_folder_keeps_recorded_rows(platform, admin_user, library):
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})
    (library / rom.fs_path / FOLDER / "game.bin").unlink()

    result = await refresh_rom_files(rom)

    assert not result.changed
    assert set(_files_by_name(rom.id)) == {"game.bin"}


async def test_edited_file_is_rehashed_in_place(platform, admin_user, library):
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"stale"})
    row_id = rom.files[0].id
    _write(library, f"{rom.fs_path}/{FOLDER}/game.bin", b"game")

    result = await refresh_rom_files(rom)

    assert result.updated_files == 1
    after = _reload(rom.id)
    assert after.files[0].id == row_id
    assert (
        after.files[0].md5_hash
        == hashlib.md5(b"game", usedforsecurity=False).hexdigest()
    )
    assert after.md5_hash == hashlib.md5(b"game", usedforsecurity=False).hexdigest()


async def test_loads_files_when_relationship_is_unloaded(platform, admin_user, library):
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})
    lean = db_rom_handler.get_roms_by_fs_name(
        platform_id=platform.id, fs_names={FOLDER}
    )[rom.full_path]
    _write(library, f"{rom.fs_path}/{FOLDER}/cheats/codes.cht", b"cheats")

    result = await refresh_rom_files(lean)

    assert result.new_files == 1
    assert _files_by_name(rom.id)["codes.cht"].category == RomFileCategory.CHEAT


async def test_disabled_hashing_keeps_stored_rom_hashes(
    platform, admin_user, library, mocker
):
    from config.config_manager import config_manager as cm

    config = cm.get_config()
    mocker.patch.object(config, "SKIP_HASH_CALCULATION", True)
    mocker.patch.object(cm, "get_config", return_value=config)
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})
    _write(library, f"{rom.fs_path}/{FOLDER}/extra.bin", b"extra")

    result = await refresh_rom_files(rom)

    assert result.new_files == 1
    after = _reload(rom.id)
    assert (after.crc_hash, after.md5_hash, after.sha1_hash) == (
        "stored-crc",
        "stored-md5",
        "stored-sha1",
    )
    assert _files_by_name(rom.id)["extra.bin"].md5_hash == ""


async def test_disabled_title_id_extraction_is_passed_through(
    platform, admin_user, library, mocker
):
    from config.config_manager import config_manager as cm

    config = cm.get_config()
    mocker.patch.object(config, "SKIP_TITLE_ID_EXTRACTION", True)
    mocker.patch.object(cm, "get_config", return_value=config)
    get_rom_files = mocker.spy(fs_rom_handler, "get_rom_files")
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})

    await refresh_rom_files(rom)

    assert get_rom_files.call_args.kwargs["extract_title_ids"] is False


def _unchanged_parse(rom: Rom, identity: RomIdentity) -> ParsedRomFiles:
    """A listing that found every file untouched, carrying the given identity."""
    return ParsedRomFiles(
        rom_files=list(rom.files),
        crc_hash=rom.crc_hash or "",
        md5_hash=rom.md5_hash or "",
        sha1_hash=rom.sha1_hash or "",
        ra_hash="",
        top_level_changed=False,
        identity=identity,
    )


async def test_a_newly_read_identity_is_persisted(platform, admin_user, library):
    """The refresh pays for the parse, so the id it reads has to land somewhere."""
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})
    identity = RomIdentity(
        title_id="0100ABCD12340000",
        save_target="0100ABCD12340000",
        save_target_layout=SaveTargetLayout.FOLDER_EXACT,
    )

    with patch.object(
        fs_rom_handler,
        "get_rom_files",
        AsyncMock(return_value=_unchanged_parse(rom, identity)),
    ):
        result = await refresh_rom_files(rom)

    assert result.changed
    refreshed = _reload(rom.id)
    assert refreshed.title_id == "0100ABCD12340000"
    assert refreshed.save_target == "0100ABCD12340000"
    assert refreshed.save_target_layout == SaveTargetLayout.FOLDER_EXACT


async def test_a_stored_identity_survives_a_parse_that_read_none(
    platform, admin_user, library
):
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})
    db_rom_handler.update_rom(rom.id, {"title_id": "ULUS-10041"})
    rom = _reload(rom.id)

    with patch.object(
        fs_rom_handler,
        "get_rom_files",
        AsyncMock(return_value=_unchanged_parse(rom, RomIdentity())),
    ):
        await refresh_rom_files(rom)

    assert _reload(rom.id).title_id == "ULUS-10041"


async def test_a_category_settled_on_a_reused_row_is_persisted(
    platform, admin_user, library
):
    """Extraction settles a Switch file's category on the row it reused."""
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})

    async def settle_category(*_args, **_kwargs) -> ParsedRomFiles:
        parsed = _unchanged_parse(rom, RomIdentity())
        parsed.rom_files[0].category = RomFileCategory.DLC
        return parsed

    with patch.object(fs_rom_handler, "get_rom_files", settle_category):
        result = await refresh_rom_files(rom)

    assert result.updated_files == 1
    assert _files_by_name(rom.id)["game.bin"].category == RomFileCategory.DLC


async def test_a_title_id_read_off_a_reused_row_is_persisted(
    platform, admin_user, library
):
    """Extraction writes a file's title id onto the row it reused."""
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})

    async def read_title_id(*_args, **_kwargs) -> ParsedRomFiles:
        parsed = _unchanged_parse(rom, RomIdentity())
        parsed.rom_files[0].title_id = "ULUS-10041"
        parsed.rom_files[0].title_version = 1
        return parsed

    with patch.object(fs_rom_handler, "get_rom_files", read_title_id):
        result = await refresh_rom_files(rom)

    stored = _files_by_name(rom.id)["game.bin"]
    assert result.updated_files == 1
    assert (stored.title_id, stored.title_version) == ("ULUS-10041", 1)


async def test_a_serial_read_off_a_reused_row_is_persisted(
    platform, admin_user, library
):
    """A rescan fills the serial onto rows written before sigil's was stored."""
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})

    async def read_serial(*_args, **_kwargs) -> ParsedRomFiles:
        parsed = _unchanged_parse(rom, RomIdentity())
        parsed.rom_files[0].raw_serial = "SLUS_200.01"
        parsed.rom_files[0].sigil_features = 0
        parsed.rom_files[0].n64_md5 = "FA27089C425DBAB99F19245C5C997613"
        parsed.rom_files[0].playlist_title_ids = ["SLUS-20001"]
        return parsed

    with patch.object(fs_rom_handler, "get_rom_files", read_serial):
        result = await refresh_rom_files(rom)

    stored = _files_by_name(rom.id)["game.bin"]
    assert result.updated_files == 1
    assert (stored.raw_serial, stored.sigil_features) == ("SLUS_200.01", 0)
    assert stored.n64_md5 == "FA27089C425DBAB99F19245C5C997613"
    assert stored.playlist_title_ids == ["SLUS-20001"]


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("n64_sha256", "0011AABB"),
        ("n64_gopher64_name", "0011AABB"),
        ("xbox_signature_key", "0011AABB"),
        ("header_title", "0011AABB"),
        ("genesis_ram_type", 0xF820),
        ("genesis_ram_start", 0x200001),
        ("genesis_ram_end", 0xFFFFFFFF),
        ("disc_number", 1),
        ("disc_count", 2),
    ],
)
async def test_a_sigil_value_read_off_a_reused_row_is_persisted(
    platform, admin_user, library, column: str, value: str | int
):
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})

    async def read_key(*_args, **_kwargs) -> ParsedRomFiles:
        parsed = _unchanged_parse(rom, RomIdentity())
        setattr(parsed.rom_files[0], column, value)
        return parsed

    with patch.object(fs_rom_handler, "get_rom_files", read_key):
        result = await refresh_rom_files(rom)

    assert result.updated_files == 1
    assert getattr(_files_by_name(rom.id)["game.bin"], column) == value


async def test_a_read_that_confirms_a_reused_rows_title_id_is_persisted(
    platform, admin_user, library
):
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})

    async def confirm_title_id(*_args, **_kwargs) -> ParsedRomFiles:
        parsed = _unchanged_parse(rom, RomIdentity())
        parsed.rom_files[0].converto_read_at = datetime.now(timezone.utc)
        return parsed

    with patch.object(fs_rom_handler, "get_rom_files", confirm_title_id):
        result = await refresh_rom_files(rom)

    assert result.updated_files == 1
    assert _files_by_name(rom.id)["game.bin"].converto_read_at is not None


async def test_refresh_writes_a_fresh_rom_converto_read(
    platform, admin_user, library, mocker
):
    rom = _folder_rom(platform, admin_user, library, {"game.bin": b"game"})
    stored_file = rom.files[0]
    scanned_file = RomFile(
        rom_id=rom.id,
        file_name=stored_file.file_name,
        file_path=stored_file.file_path,
        file_size_bytes=stored_file.file_size_bytes,
        last_modified=stored_file.last_modified,
        crc_hash=stored_file.crc_hash,
        md5_hash=stored_file.md5_hash,
        sha1_hash=stored_file.sha1_hash,
        category=stored_file.category,
        title_id="ULUS-10041",
        converto_read_at=datetime.now(timezone.utc),
    )
    parsed = ParsedRomFiles(
        rom_files=[scanned_file],
        crc_hash=rom.crc_hash or "",
        md5_hash=rom.md5_hash or "",
        sha1_hash=rom.sha1_hash or "",
        ra_hash="",
    )
    mocker.patch.object(fs_rom_handler, "get_rom_files", AsyncMock(return_value=parsed))

    await refresh_rom_files(rom)

    stored = _files_by_name(rom.id)["game.bin"]
    assert stored.title_id == "ULUS-10041"
    assert stored.converto_read_at is not None


async def test_failed_info_run_keeps_stored_title_ids(platform, library, mocker):
    file_path = f"{platform.fs_slug}/roms/{FOLDER}"
    st = _write(library, f"{file_path}/game.iso", b"game")
    metadata = {"title_id": "ULUS-10041", "title_version": 1}
    rom = make_rom(
        platform,
        FOLDER,
        fs_extension="",
        fs_path=f"{platform.fs_slug}/roms",
        fs_size_bytes=st.st_size,
        files=[
            RomFile(
                file_name="game.iso",
                file_path=file_path,
                file_size_bytes=st.st_size,
                last_modified=st.st_mtime,
                **metadata,
            )
        ],
    )
    rom = _reload(rom.id)
    file_id = rom.files[0].id
    _write(library, f"{file_path}/new.iso", b"new-game")
    mocker.patch.object(fs_rom_handler, "converto_active", AsyncMock(return_value=True))
    mocker.patch.object(rom_converto_service, "_info_extensions", frozenset({".iso"}))
    mocker.patch(
        "adapters.services.rom_converto._run",
        side_effect=RomConvertoTimeoutError("slow"),
    )

    result = await refresh_rom_files(rom)

    stored = _files_by_name(rom.id)["game.iso"]
    assert result.new_files == 1
    assert stored.id == file_id
    assert stored.file_size_bytes == st.st_size
    assert {column: getattr(stored, column) for column in metadata} == metadata


@pytest.fixture
def extract_title_id(mocker):
    mocker.patch.object(
        fs_rom_handler, "converto_active", AsyncMock(return_value=False)
    )
    return mocker.patch.object(
        SigilService,
        "extract_title_id",
        AsyncMock(
            return_value=SigilExtractionResult(
                title_id="0100ABCD12340000",
                save_target="",
                usage="",
                content_type="addon",
            )
        ),
    )


def _sigil_rom(
    slug: str,
    admin_user: User,
    lib: Path,
    title_id: str | None = None,
    layout: SaveTargetLayout | None = SaveTargetLayout.FOLDER_EXACT,
) -> Rom:
    rom = _folder_rom(
        make_platform(slug), admin_user, lib, {"a.nsp": b"a", "b.nsp": b"b"}
    )
    if title_id:
        db_rom_handler.update_rom(
            rom.id, {"title_id": title_id, "save_target_layout": layout}
        )
    return _reload(rom.id)


async def test_unchanged_rom_with_a_title_id_is_not_parsed_again(
    admin_user, library, extract_title_id
):
    rom = _sigil_rom("psx", admin_user, library, title_id="SLUS-00001")

    result = await refresh_rom_files(rom)

    extract_title_id.assert_not_awaited()
    assert not result.changed
    assert _reload(rom.id).title_id == "SLUS-00001"


async def test_unchanged_rom_without_a_title_id_is_parsed(
    admin_user, library, extract_title_id
):
    rom = _sigil_rom("psx", admin_user, library)

    await refresh_rom_files(rom)

    extract_title_id.assert_awaited()


async def test_a_title_id_sigil_never_read_is_parsed(
    admin_user, library, extract_title_id
):
    rom = _sigil_rom("psx", admin_user, library, title_id="SLUS-00001", layout=None)

    await refresh_rom_files(rom)

    extract_title_id.assert_awaited()


async def test_a_parse_outside_a_refresh_still_reads_unchanged_files(
    admin_user, library, extract_title_id
):
    rom = _sigil_rom("switch", admin_user, library, title_id="0100ABCD12340000")

    parsed = await fs_rom_handler.get_rom_files(rom, existing_files=list(rom.files))

    extract_title_id.assert_awaited()
    assert parsed.embed_candidates


async def test_a_changed_rom_is_parsed_again(admin_user, library, extract_title_id):
    rom = _sigil_rom("psx", admin_user, library, title_id="SLUS-00001")
    _write(library, f"{rom.fs_path}/{FOLDER}/c.nsp", b"c")

    await refresh_rom_files(rom)

    extract_title_id.assert_awaited()


async def test_unchanged_switch_rom_keeps_its_settled_categories(
    admin_user, library, extract_title_id
):
    rom = _sigil_rom("switch", admin_user, library, title_id="0100ABCD12340000")
    for rom_file in rom.files:
        db_rom_handler.update_rom_file(
            rom_file.id,
            {"category": RomFileCategory.DLC, "title_id": "0100ABCD12341001"},
        )
    rom = _reload(rom.id)

    result = await refresh_rom_files(rom)

    extract_title_id.assert_not_awaited()
    assert not result.changed
    assert {f.category for f in _reload(rom.id).files} == {RomFileCategory.DLC}


async def test_a_file_rom_converto_did_not_recognize_is_not_sent_again(
    platform, admin_user, library, mocker
):
    rom = _folder_rom(platform, admin_user, library, {"game.iso": b"game"})
    mocker.patch.object(fs_rom_handler, "converto_active", AsyncMock(return_value=True))
    mocker.patch.object(rom_converto_service, "_info_extensions", frozenset({".iso"}))
    read_infos = mocker.patch.object(
        rom_converto_service,
        "read_infos",
        AsyncMock(side_effect=lambda paths, firmware_dir=None: dict.fromkeys(paths)),
    )

    first = await refresh_rom_files(rom)
    await refresh_rom_files(_reload(rom.id))

    assert first.updated_files == 1
    assert read_infos.await_count == 1
    stored = _files_by_name(rom.id)["game.iso"]
    assert stored.converto_read_at is not None
    assert stored.title_id is None


async def test_a_switch_file_sigil_left_without_an_id_is_parsed(
    admin_user, library, extract_title_id
):
    rom = _sigil_rom("switch", admin_user, library, title_id="0100ABCD12340000")
    db_rom_handler.update_rom_file(rom.files[0].id, {"title_id": "0100ABCD12340000"})

    await refresh_rom_files(_reload(rom.id))

    extract_title_id.assert_awaited()


async def test_a_fresh_rom_converto_id_is_reconciled(
    admin_user, library, extract_title_id, mocker
):
    rom = _sigil_rom("psx", admin_user, library, title_id="SLUS-00001")
    mocker.patch.object(fs_rom_handler, "converto_active", AsyncMock(return_value=True))
    mocker.patch.object(rom_converto_service, "_info_extensions", frozenset({".nsp"}))
    mocker.patch.object(
        rom_converto_service,
        "read_infos",
        AsyncMock(
            side_effect=lambda paths, firmware_dir=None: {
                p: RomConvertoInfo(title_id="SLUS-00002", title_version=None)
                for p in paths
            }
        ),
    )

    await refresh_rom_files(rom)

    extract_title_id.assert_awaited()


async def test_a_switch_file_sigil_cannot_read_keeps_its_stored_category(
    admin_user, library, extract_title_id
):
    rom = _sigil_rom("switch", admin_user, library, title_id="0100ABCD12340000")
    for rom_file in rom.files:
        db_rom_handler.update_rom_file(rom_file.id, {"category": RomFileCategory.DLC})
    extract_title_id.return_value = None

    result = await refresh_rom_files(_reload(rom.id))

    extract_title_id.assert_awaited()
    assert not result.changed
    assert {f.category for f in _reload(rom.id).files} == {RomFileCategory.DLC}


async def _is_unchanged(rom: Rom, platform_slug: str) -> bool:
    """What a quick scan's check says of a ROM, from freshly read rows."""
    from config.config_manager import config_manager as cm

    cnfg = cm.get_config()
    [scanned] = db_rom_handler.get_quick_scan_roms(rom.platform_id, [rom.fs_name])
    files, _ = db_rom_handler.get_quick_scan_files([rom.id], max_files=100)
    rules = await fs_rom_handler.file_read_rules(
        platform_slug,
        cnfg,
        calculate_hashes=not cnfg.SKIP_HASH_CALCULATION,
        extract_title_ids=not cnfg.SKIP_TITLE_ID_EXTRACTION,
    )
    return fs_rom_handler.is_unchanged(
        scanned, files.get(rom.id, []), rules, fs_rom_handler.cached_path_validator()
    )


def _touch(path: Path) -> None:
    os.utime(path, (1_000_000, 1_000_000))


def _set_file(rom: Rom, file_name: str, **columns: object) -> None:
    db_rom_handler.update_rom_file(_files_by_name(rom.id)[file_name].id, columns)


def _empty_folder(rom: Rom, folder: Path) -> None:
    (folder / "game.bin").unlink()
    (folder / "hack/x.bin").unlink()


FOLDER_CHANGES: list[tuple[str, bool, Callable[[Rom, Path], object]]] = [
    ("nothing", True, lambda rom, d: None),
    ("excluded file added", True, lambda rom, d: (d / ".DS_Store").write_bytes(b"x")),
    ("empty folder added", True, lambda rom, d: (d / "empty").mkdir()),
    ("same bytes, touched", False, lambda rom, d: _touch(d / "game.bin")),
    ("other size", False, lambda rom, d: (d / "game.bin").write_bytes(b"longer")),
    ("nested file touched", False, lambda rom, d: _touch(d / "hack/x.bin")),
    ("file added", False, lambda rom, d: (d / "extra.bin").write_bytes(b"extra")),
    ("empty file added", False, lambda rom, d: (d / "extra.bin").write_bytes(b"")),
    ("file removed", False, lambda rom, d: (d / "hack/x.bin").unlink()),
    ("file renamed", False, lambda rom, d: (d / "game.bin").rename(d / "new.bin")),
    ("file moved", False, lambda rom, d: (d / "game.bin").rename(d / "hack/game.bin")),
    ("folder renamed", False, lambda rom, d: (d / "hack").rename(d / "mod")),
    ("folder emptied", False, _empty_folder),
    (
        "dangling link added",
        True,
        lambda rom, d: (d / "extra.bin").symlink_to(d / "none"),
    ),
    ("never hashed", False, lambda rom, d: _set_file(rom, "game.bin", md5_hash="")),
    ("no mtime", False, lambda rom, d: _set_file(rom, "game.bin", last_modified=None)),
    ("stale category", False, lambda rom, d: _set_file(rom, "x.bin", category=None)),
    (
        "stale ROM size",
        False,
        lambda rom, d: db_rom_handler.update_rom(rom.id, {"fs_size_bytes": 1}),
    ),
]


@pytest.mark.parametrize(
    "unchanged,change",
    [change[1:] for change in FOLDER_CHANGES],
    ids=[change[0] for change in FOLDER_CHANGES],
)
async def test_a_folder_called_unchanged_is_one_a_refresh_leaves_alone(
    platform, admin_user, library, mocker, unchanged, change
):
    rom = _folder_rom(
        platform, admin_user, library, {"game.bin": b"game", "hack/x.bin": b"hack"}
    )
    change(rom, library / rom.fs_path / FOLDER)

    assert await _is_unchanged(rom, platform.slug) is unchanged

    if unchanged:
        await _assert_refresh_writes_nothing(rom, mocker)


async def _assert_refresh_writes_nothing(rom: Rom, mocker) -> None:
    sync = mocker.spy(db_rom_handler, "sync_rom_files")
    update = mocker.spy(db_rom_handler, "update_rom")
    result = await refresh_rom_files(_reload(rom.id))
    assert not result.changed
    sync.assert_not_called()
    update.assert_not_called()


def _flat_rom(platform: Platform, lib: Path, file_name: str = "Game.bin") -> Rom:
    fs_path = f"{platform.fs_slug}/roms"
    st = _write(lib, f"{fs_path}/{file_name}", b"game")
    stem, _, extension = file_name.rpartition(".")
    rom = make_rom(
        platform,
        stem,
        fs_extension=extension,
        fs_path=fs_path,
        fs_size_bytes=st.st_size,
        files=[
            RomFile(
                file_name=file_name,
                file_path=fs_path,
                file_size_bytes=st.st_size,
                last_modified=st.st_mtime,
                md5_hash="row-md5",
            )
        ],
    )
    return _reload(rom.id)


def _become_folder(path: Path) -> None:
    path.unlink()
    path.mkdir()
    (path / path.name).write_bytes(b"game")


FLAT_CHANGES: list[tuple[str, bool, Callable[[Path], object]]] = [
    ("nothing", True, lambda path: None),
    ("touched", False, _touch),
    ("resized", False, lambda path: path.write_bytes(b"longer")),
    ("gone", False, lambda path: path.unlink()),
    ("now a folder", False, _become_folder),
]


@pytest.mark.parametrize("file_name", ["Game.bin", "Game.zip"])
@pytest.mark.parametrize(
    "unchanged,change",
    [change[1:] for change in FLAT_CHANGES],
    ids=[change[0] for change in FLAT_CHANGES],
)
async def test_a_file_called_unchanged_is_one_a_refresh_leaves_alone(
    platform, library, mocker, file_name, unchanged, change
):
    rom = _flat_rom(platform, library, file_name)
    change(library / rom.full_path)

    assert await _is_unchanged(rom, platform.slug) is unchanged

    if unchanged:
        await _assert_refresh_writes_nothing(rom, mocker)


async def test_a_rom_with_a_row_for_no_file_is_not_unchanged(platform, library):
    rom = _flat_rom(platform, library)
    db_rom_handler.add_rom_file(
        RomFile(rom_id=rom.id, file_name="old.bin", file_path=rom.fs_path)
    )

    assert not await _is_unchanged(rom, platform.slug)


@pytest.mark.parametrize("missing_binding", [False, True])
@pytest.mark.parametrize(
    "slug,title_id,layout,file_title_id,unchanged",
    [
        ("psx", "SLUS-00001", SaveTargetLayout.FOLDER_EXACT, None, True),
        ("psx", "SLUS-00001", None, None, False),
        ("psx", None, None, None, False),
        ("switch", "0100", SaveTargetLayout.FOLDER_EXACT, "0100", True),
        ("switch", "0100", SaveTargetLayout.FOLDER_EXACT, None, False),
    ],
)
async def test_a_file_sigil_would_read_is_not_unchanged(
    library,
    mocker,
    extract_title_id,
    missing_binding,
    slug,
    title_id,
    layout,
    file_title_id,
    unchanged,
):
    mocker.patch.object(SigilService, "is_enabled", return_value=not missing_binding)
    rom = _flat_rom(make_platform(slug), library)
    if title_id:
        db_rom_handler.update_rom(
            rom.id, {"title_id": title_id, "save_target_layout": layout}
        )
    _set_file(rom, "Game.bin", title_id=file_title_id)

    assert await _is_unchanged(rom, slug) is (unchanged or missing_binding)

    if unchanged:
        await _assert_refresh_writes_nothing(rom, mocker)
        extract_title_id.assert_not_awaited()


@pytest.mark.parametrize(
    ("slug", "read"),
    [
        ("n64", {"n64_sha256": "digest"}),
        # A cart whose header describes no save RAM.
        ("genesis", {"sigil_features": 0}),
    ],
)
async def test_a_cart_sigil_has_read_is_unchanged_without_a_title_id(
    library, mocker, extract_title_id, slug: str, read: dict[str, str | int]
):
    mocker.patch.object(SigilService, "is_enabled", return_value=True)
    rom = _flat_rom(make_platform(slug), library)
    assert not await _is_unchanged(rom, slug)
    _set_file(rom, "Game.bin", **read)

    assert await _is_unchanged(rom, slug)

    await _assert_refresh_writes_nothing(rom, mocker)
    extract_title_id.assert_not_awaited()


async def test_a_ps4_folder_is_read_from_the_games_own_param_sfo(
    admin_user, library, extract_title_id
):
    rom = _folder_rom(
        make_platform("ps4"),
        admin_user,
        library,
        {
            "dlc/sce_sys/param.sfo": b"dlc",
            "eboot.bin": b"elf",
            "sce_sys/icon0.png": b"png",
            "sce_sys/param.sfo": b"game",
            "update/sce_sys/param.sfo": b"update",
        },
    )
    extract_title_id.return_value = SigilExtractionResult(
        title_id="CUSA03173", save_target="CUSA00207", usage="folder-exact"
    )

    await refresh_rom_files(rom)

    extract_title_id.assert_awaited_once_with(
        "ps4", str(library.resolve() / rom.fs_path / FOLDER / "sce_sys/param.sfo")
    )
    stored = _reload(rom.id)
    assert (stored.title_id, stored.save_target) == ("CUSA03173", "CUSA00207")


@pytest.mark.parametrize(
    ("file_name", "is_read"), [("Game.zar", True), ("Game.pkg", False)]
)
async def test_a_quick_scan_reads_only_ps4_files_that_can_hold_an_id(
    library, mocker, extract_title_id, file_name: str, is_read: bool
):
    mocker.patch.object(SigilService, "is_enabled", return_value=True)
    rom = _flat_rom(make_platform("ps4"), library, file_name)

    assert await _is_unchanged(rom, "ps4") is not is_read

    await refresh_rom_files(_reload(rom.id))
    assert extract_title_id.await_count == is_read


async def test_a_file_rom_converto_has_not_read_is_not_unchanged(
    library, mocker, extract_title_id
):
    rom = _flat_rom(make_platform("psx"), library)
    db_rom_handler.update_rom(
        rom.id,
        {
            "title_id": "SLUS-00001",
            "save_target_layout": SaveTargetLayout.FOLDER_EXACT,
        },
    )
    mocker.patch.object(fs_rom_handler, "converto_active", AsyncMock(return_value=True))
    mocker.patch.object(rom_converto_service, "_info_extensions", frozenset({".bin"}))
    assert not await _is_unchanged(rom, "psx")

    _set_file(rom, "Game.bin", converto_read_at=datetime.now(timezone.utc))

    assert await _is_unchanged(rom, "psx")
    await _assert_refresh_writes_nothing(rom, mocker)


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, ["base.bin", "fix.ips", "game.bin", "manual.pdf"]),
        ({"include": {RomFileCategory.GAME}}, ["base.bin", "game.bin"]),
        ({"exclude": {RomFileCategory.GAME}}, ["fix.ips", "manual.pdf"]),
        ({"include": {RomFileCategory.PATCH}}, ["fix.ips"]),
        (
            {"exclude": {RomFileCategory.PATCH}},
            ["base.bin", "game.bin", "manual.pdf"],
        ),
        ({"ids": {1, 3}, "include": {RomFileCategory.GAME}}, ["base.bin"]),
        (
            {
                "include": {RomFileCategory.GAME, RomFileCategory.MANUAL},
                "exclude": {RomFileCategory.GAME},
            },
            ["manual.pdf"],
        ),
    ],
)
def test_select_files_matches_every_filter(filters, expected):
    files = [
        RomFile(id=1, file_name="manual.pdf", category=RomFileCategory.MANUAL),
        RomFile(id=2, file_name="game.bin", category=RomFileCategory.GAME),
        RomFile(id=3, file_name="base.bin", category=None),
        # A row scanned before patch formats were classified.
        RomFile(id=4, file_name="fix.ips", category=RomFileCategory.GAME),
    ]
    assert [f.file_name for f in select_files(files, **filters)] == expected
