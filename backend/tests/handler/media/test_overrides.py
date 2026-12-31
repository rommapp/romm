import io
import math
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tests.factories import make_rom, make_rom_file

from config.config_manager import MetadataMediaType
from handler.database import db_rom_handler, db_rom_media_override_handler
from handler.filesystem import fs_platform_handler, fs_resource_handler, fs_rom_handler
from handler.media.overrides import (
    InvalidMediaFileException,
    media_folder,
    remove_override,
    rename_overrides,
    store_override,
    sync_platform_overrides,
)
from models.platform import Platform
from models.rom import MEDIA_OVERRIDES_KEY, Rom


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    lib = (tmp_path / "library").resolve()
    lib.mkdir()
    monkeypatch.setattr(fs_rom_handler, "base_path", lib)
    return lib


@pytest.fixture
def resources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    res = (tmp_path / "resources").resolve()
    res.mkdir()
    monkeypatch.setattr(fs_resource_handler, "base_path", res)
    return res


def _games_dir(platform: Platform) -> str:
    return fs_platform_handler.get_platform_fs_structure(platform.fs_slug)


def _rom(
    platform: Platform,
    name: str = "Game",
    *,
    fs_extension: str = "sfc",
    fs_path: str | None = None,
    **overrides: Any,
) -> Rom:
    return make_rom(
        platform,
        name,
        fs_extension=fs_extension,
        fs_path=fs_path or _games_dir(platform),
        **overrides,
    )


def _folder_rom(platform: Platform, name: str) -> Rom:
    rom = _rom(platform, name, fs_extension="", fs_name_no_ext="Game v1")
    make_rom_file(rom, "disc.bin")
    folder_rom = db_rom_handler.get_rom(rom.id)
    assert folder_rom is not None and folder_rom.multi_file
    return folder_rom


def _put(library: Path, relative_path: str, content: bytes = b"art") -> Path:
    target = library / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    return target


def _overrides(rom: Rom) -> dict[MetadataMediaType, str]:
    stored = db_rom_handler.get_rom(rom.id)
    assert stored is not None
    return {o.media_type: o.file_path for o in stored.media_overrides}


def test_media_folders_sit_in_the_games_folder(platform: Platform) -> None:
    rom = _rom(platform)

    assert media_folder(platform, rom.fs_path, MetadataMediaType.BEZEL) == (
        f"{_games_dir(platform)}/bezels"
    )
    assert media_folder(platform, rom.fs_path, MetadataMediaType.BOX2D_SIDE) == (
        f"{_games_dir(platform)}/sidecovers"
    )


def test_a_scan_records_the_file_named_after_the_rom(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    folder = media_folder(platform, rom.fs_path, MetadataMediaType.BEZEL)
    _put(library, f"{folder}/Game.png")
    _put(library, f"{folder}/Other Game.png")

    assert sync_platform_overrides(platform) == {rom.id}
    assert _overrides(rom) == {MetadataMediaType.BEZEL: f"{folder}/Game.png"}


def test_the_format_es_de_prefers_wins(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    folder = media_folder(platform, rom.fs_path, MetadataMediaType.LOGO)
    _put(library, f"{folder}/Game.jpg")
    _put(library, f"{folder}/Game.png")

    sync_platform_overrides(platform)

    assert _overrides(rom) == {MetadataMediaType.LOGO: f"{folder}/Game.png"}


def test_a_folder_rom_matches_its_whole_name(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _folder_rom(platform, "Game v1.1")
    folder = media_folder(platform, rom.fs_path, MetadataMediaType.FANART)
    _put(library, f"{folder}/Game v1.png")
    _put(library, f"{folder}/Game v1.1.png")

    sync_platform_overrides(platform)

    assert _overrides(rom) == {MetadataMediaType.FANART: f"{folder}/Game v1.1.png"}


def test_a_nested_rom_reads_the_mirrored_subfolder(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform, fs_path=f"{_games_dir(platform)}/Disks")
    _put(library, f"{_games_dir(platform)}/marquees/Game.png")
    _put(library, f"{_games_dir(platform)}/marquees/Disks/Game.png")

    sync_platform_overrides(platform)

    assert _overrides(rom) == {
        MetadataMediaType.MARQUEE: f"{_games_dir(platform)}/marquees/Disks/Game.png"
    }


def test_a_file_the_kind_cannot_take_is_ignored(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    _put(library, f"{_games_dir(platform)}/bezels/Game.mp4")
    _put(library, f"{_games_dir(platform)}/videos/Game.mp4")

    sync_platform_overrides(platform)

    assert _overrides(rom) == {
        MetadataMediaType.VIDEO: f"{_games_dir(platform)}/videos/Game.mp4"
    }


def test_an_unchanged_folder_changes_nothing(
    library: Path, resources: Path, platform: Platform
) -> None:
    _rom(platform)
    _put(library, f"{_games_dir(platform)}/bezels/Game.png")
    sync_platform_overrides(platform)

    assert sync_platform_overrides(platform) == set()


def test_a_stored_mtime_off_by_a_rounding_error_changes_nothing(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    _put(library, f"{_games_dir(platform)}/bezels/Game.png")
    sync_platform_overrides(platform)
    bezel = MetadataMediaType.BEZEL
    stored = db_rom_media_override_handler.get_override(rom.id, bezel)
    assert stored is not None
    rounded = replace(
        stored, last_modified=math.nextafter(stored.last_modified, math.inf)
    )
    db_rom_media_override_handler.set_overrides({rom.id: {bezel: rounded}})

    assert sync_platform_overrides(platform) == set()


def test_a_file_replaced_by_one_of_the_same_size_is_recorded_again(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    bezel = _put(library, f"{_games_dir(platform)}/bezels/Game.png", b"old")
    os.utime(bezel, (1_700_000_000, 1_700_000_000))
    sync_platform_overrides(platform)
    bezel.write_bytes(b"new")
    os.utime(bezel, (1_700_000_000.01, 1_700_000_000.01))

    assert sync_platform_overrides(platform) == {rom.id}


def _is_upload(rom: Rom, media_type: MetadataMediaType) -> bool:
    override = db_rom_media_override_handler.get_override(rom.id, media_type)
    assert override is not None
    return override.uploaded


async def test_an_upload_stays_one_when_only_its_mtime_changes(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    bezel = MetadataMediaType.BEZEL
    stored = await store_override(platform, rom, bezel, io.BytesIO(b"mine"), "a.png")
    file = library / stored.file_path

    os.utime(file, (1_700_000_000, 1_700_000_000))
    assert sync_platform_overrides(platform) == {rom.id}
    assert _is_upload(rom, bezel)

    file.write_bytes(b"dropped in by hand")
    sync_platform_overrides(platform)
    assert not _is_upload(rom, bezel)


async def test_an_upload_matching_held_art_stays_one_when_its_mtime_changes(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform, path_cover_l="cover.png")
    (resources / "cover.png").write_bytes(b"mine")
    box2d = MetadataMediaType.BOX2D
    stored = await store_override(platform, rom, box2d, io.BytesIO(b"mine"), "a.png")

    os.utime(library / stored.file_path, (1_700_000_000, 1_700_000_000))
    sync_platform_overrides(platform)

    assert _is_upload(rom, box2d)


async def test_an_upload_stays_one_when_it_moves_with_its_rom(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    bezel = MetadataMediaType.BEZEL
    stored = await store_override(platform, rom, bezel, io.BytesIO(b"mine"), "a.png")
    file = library / stored.file_path

    file.rename(file.with_name("Renamed.png"))
    db_rom_handler.update_rom(
        rom.id, {"fs_name": "Renamed.sfc", "fs_name_no_ext": "Renamed"}
    )
    assert sync_platform_overrides(platform) == {rom.id}

    assert _overrides(rom)[bezel].endswith("/Renamed.png")
    assert _is_upload(rom, bezel)


def test_a_record_that_does_not_say_is_taken_for_an_upload(platform: Platform) -> None:
    entry = {"file_path": "a.png", "file_size_bytes": 1, "last_modified": 1.0}
    rom = _rom(platform, manual_metadata={MEDIA_OVERRIDES_KEY: {"bezel": entry}})

    assert _is_upload(rom, MetadataMediaType.BEZEL)


def test_a_removed_file_drops_its_override(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    bezel = _put(library, f"{_games_dir(platform)}/bezels/Game.png")
    sync_platform_overrides(platform)
    bezel.unlink()

    assert sync_platform_overrides(platform) == {rom.id}
    assert _overrides(rom) == {}


def test_only_the_named_roms_are_synced(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    other = _rom(platform, "Other")
    _put(library, f"{_games_dir(platform)}/bezels/Game.png")
    _put(library, f"{_games_dir(platform)}/bezels/Other.png")

    sync_platform_overrides(platform, [other.id])

    assert _overrides(rom) == {}
    assert MetadataMediaType.BEZEL in _overrides(other)


def test_an_exported_copy_of_scraped_art_is_not_an_override(
    library: Path, resources: Path, platform: Platform
) -> None:
    _put(resources, "roms/1/1/bezel/bezel.png", b"scraped")
    rom = _rom(platform, ss_metadata={"bezel_path": "roms/1/1/bezel/bezel.png"})
    _put(library, f"{_games_dir(platform)}/bezels/Game.png", b"scraped")

    assert sync_platform_overrides(platform) == set()
    assert _overrides(rom) == {}


def test_a_copy_of_the_gamelist_art_still_counts(
    library: Path, resources: Path, platform: Platform
) -> None:
    # The gamelist provider reads these same folders, so its copy is the user's file.
    _put(resources, "roms/1/1/fanart/fanart.png", b"mine")
    rom = _rom(
        platform, gamelist_metadata={"fanart_path": "roms/1/1/fanart/fanart.png"}
    )
    _put(library, f"{_games_dir(platform)}/fanart/Game.png", b"mine")

    sync_platform_overrides(platform)

    assert MetadataMediaType.FANART in _overrides(rom)


async def test_an_upload_lands_named_after_the_rom_and_replaces_other_formats(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    folder = f"{_games_dir(platform)}/bezels"
    old = _put(library, f"{folder}/Game.jpg", b"old")

    override = await store_override(
        platform, rom, MetadataMediaType.BEZEL, io.BytesIO(b"new"), "frame.PNG"
    )

    assert override.file_path == f"{folder}/Game.png"
    assert (library / folder / "Game.png").read_bytes() == b"new"
    assert not old.exists()
    assert _overrides(rom) == {MetadataMediaType.BEZEL: f"{folder}/Game.png"}


async def test_folder_roms_sharing_a_stem_keep_their_own_files(
    library: Path, resources: Path, platform: Platform
) -> None:
    v11, v12 = (_folder_rom(platform, name) for name in ("Game v1.1", "Game v1.2"))
    folder = f"{_games_dir(platform)}/bezels"

    await store_override(
        platform, v11, MetadataMediaType.BEZEL, io.BytesIO(b"a"), "a.png"
    )
    await store_override(
        platform, v12, MetadataMediaType.BEZEL, io.BytesIO(b"b"), "b.png"
    )
    await remove_override(platform, v12, MetadataMediaType.BEZEL)

    assert (library / folder / "Game v1.1.png").read_bytes() == b"a"
    assert not (library / folder / "Game v1.2.png").exists()
    assert not (library / folder / "Game v1.png").exists()
    assert _overrides(v11) == {MetadataMediaType.BEZEL: f"{folder}/Game v1.1.png"}


async def test_an_upload_the_kind_cannot_take_is_refused(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)

    with pytest.raises(InvalidMediaFileException):
        await store_override(
            platform, rom, MetadataMediaType.BEZEL, io.BytesIO(b"x"), "clip.mp4"
        )

    assert not (library / _games_dir(platform) / "bezels").exists()


async def test_removing_an_override_deletes_every_candidate_file(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    png = _put(library, f"{_games_dir(platform)}/logos/Game.png")
    jpg = _put(library, f"{_games_dir(platform)}/logos/Game.jpg")
    sync_platform_overrides(platform)

    await remove_override(platform, rom, MetadataMediaType.LOGO)

    assert not png.exists()
    assert not jpg.exists()
    assert _overrides(rom) == {}


async def test_a_renamed_rom_keeps_its_folder_files(
    library: Path, resources: Path, platform: Platform
) -> None:
    rom = _rom(platform)
    folder = f"{_games_dir(platform)}/bezels"
    await store_override(
        platform, rom, MetadataMediaType.BEZEL, io.BytesIO(b"a"), "a.png"
    )
    db_rom_handler.update_rom(
        rom.id, {"fs_name": "Renamed.sfc", "fs_name_no_ext": "Renamed"}
    )
    renamed = db_rom_handler.get_rom(rom.id)
    assert renamed is not None

    await rename_overrides(renamed)

    assert not (library / folder / "Game.png").exists()
    assert (library / folder / "Renamed.png").read_bytes() == b"a"
    assert _overrides(rom) == {MetadataMediaType.BEZEL: f"{folder}/Renamed.png"}
