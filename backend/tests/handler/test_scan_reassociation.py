from tests.factories import make_rom

from handler.filesystem.roms_handler import ParsedRomFiles, build_empty_fs_rom
from handler.scan.reassociation import (
    find_missing_rom,
    find_shared_fs_names,
    matched_identity,
)
from models.platform import Platform
from models.rom import Rom, RomIdentity

HASHES = {"crc_hash": "aabbccdd", "md5_hash": "md5val", "sha1_hash": "sha1val"}


def make_parsed(
    crc_hash: str = "", md5_hash: str = "", sha1_hash: str = "", title_id: str = ""
) -> ParsedRomFiles:
    return ParsedRomFiles(
        rom_files=[],
        crc_hash=crc_hash,
        md5_hash=md5_hash,
        sha1_hash=sha1_hash,
        ra_hash="",
        identity=RomIdentity(title_id=title_id or None),
    )


def test_find_shared_fs_names_lists_names_in_several_folders() -> None:
    fs_roms = [
        build_empty_fs_rom("Game.zip", "test/roms/a", flat=True),
        build_empty_fs_rom("Game.zip", "test/roms/b", flat=True),
        build_empty_fs_rom("Other.zip", "test/roms", flat=True),
    ]

    assert find_shared_fs_names(fs_roms) == frozenset({"Game.zip"})


def test_find_shared_fs_names_is_empty_when_every_name_is_unique() -> None:
    fs_roms = [
        build_empty_fs_rom("A.zip", "test/roms", flat=True),
        build_empty_fs_rom("B.zip", "test/roms", flat=True),
    ]

    assert find_shared_fs_names(fs_roms) == frozenset()


def test_find_missing_rom_matches_a_moved_file_by_its_hashes(
    platform: Platform,
) -> None:
    missing = make_rom(platform, "Old Name", missing_from_fs=True, **HASHES)

    match = find_missing_rom(
        platform.id, make_parsed(**HASHES), "New Name.zip", frozenset()
    )

    assert match is not None
    assert match.id == missing.id


def test_find_missing_rom_matches_a_moved_file_by_its_title_id(
    platform: Platform,
) -> None:
    missing = make_rom(
        platform, "Old Name", missing_from_fs=True, title_id="0100ABCD12340000"
    )

    match = find_missing_rom(
        platform.id,
        make_parsed(title_id="0100ABCD12340000"),
        "New Name.nsp",
        frozenset(),
    )

    assert match is not None
    assert match.id == missing.id


def test_find_missing_rom_matches_a_unique_filename(platform: Platform) -> None:
    missing = make_rom(platform, "Game", missing_from_fs=True)

    match = find_missing_rom(platform.id, make_parsed(), "Game.zip", frozenset())

    assert match is not None
    assert match.id == missing.id


def test_find_missing_rom_skips_a_filename_several_files_share(
    platform: Platform,
) -> None:
    """Two discovered `Game.zip` files leave neither one able to claim it by name."""
    make_rom(platform, "Game", missing_from_fs=True)

    assert (
        find_missing_rom(
            platform.id, make_parsed(), "Game.zip", frozenset({"Game.zip"})
        )
        is None
    )


def test_find_missing_rom_still_matches_hashes_under_a_shared_filename(
    platform: Platform,
) -> None:
    missing = make_rom(platform, "Game", missing_from_fs=True, **HASHES)

    match = find_missing_rom(
        platform.id, make_parsed(**HASHES), "Game.zip", frozenset({"Game.zip"})
    )

    assert match is not None
    assert match.id == missing.id


class TestMatchedIdentity:
    """The log names the identity `get_matching_missing_rom` decided on."""

    PARSED = make_parsed(
        crc_hash="crc", md5_hash="md5", sha1_hash="sha1", title_id="0100ABCD12340000"
    )

    def test_matching_hashes(self) -> None:
        match = Rom(crc_hash="crc", md5_hash="md5", sha1_hash="sha1")
        assert matched_identity(match, self.PARSED) == "file hash"

    def test_matching_title_id(self) -> None:
        match = Rom(crc_hash="other", title_id="0100ABCD12340000")
        assert matched_identity(match, self.PARSED) == "title id"

    def test_filename_only(self) -> None:
        assert matched_identity(Rom(), self.PARSED) == "filename"
