from pathlib import Path
from typing import Any

import pytest
from tests.factories import make_rom, make_rom_file

from handler.database import db_rom_handler
from handler.filesystem import fs_rom_handler
from handler.filesystem.roms_handler import ParsedRomFiles, build_empty_fs_rom
from handler.scan.reassociation import (
    MissingRoms,
    find_missing_rom,
    find_shared_fs_names,
    list_new_folder_files,
    matched_identity,
)
from models.platform import Platform
from models.rom import Rom, RomFile, RomIdentity

FS_PATH = "test_platform_slug/roms"
HASHES = {"crc_hash": "aabbccdd", "md5_hash": "md5val", "sha1_hash": "sha1val"}


def make_parsed(
    *rom_files: RomFile,
    crc_hash: str = "",
    md5_hash: str = "",
    sha1_hash: str = "",
    title_id: str = "",
) -> ParsedRomFiles:
    return ParsedRomFiles(
        rom_files=list(rom_files),
        crc_hash=crc_hash,
        md5_hash=md5_hash,
        sha1_hash=sha1_hash,
        ra_hash="",
        identity=RomIdentity(title_id=title_id or None),
    )


def test_find_shared_fs_names_lists_names_in_several_folders():
    fs_roms = [
        build_empty_fs_rom("Game.zip", "test/roms/a", flat=True),
        build_empty_fs_rom("Game.zip", "test/roms/b", flat=True),
        build_empty_fs_rom("Other.zip", "test/roms", flat=True),
    ]

    assert find_shared_fs_names(fs_roms) == frozenset({"Game.zip"})


def test_find_shared_fs_names_is_empty_when_every_name_is_unique():
    fs_roms = [
        build_empty_fs_rom("A.zip", "test/roms", flat=True),
        build_empty_fs_rom("B.zip", "test/roms", flat=True),
    ]

    assert find_shared_fs_names(fs_roms) == frozenset()


def test_find_missing_rom_matches_a_moved_file_by_its_hashes(platform: Platform):
    missing = make_rom(platform, "Old Name", missing_from_fs=True, **HASHES)

    match = find_missing_rom(
        platform.id, make_parsed(**HASHES), "New Name.zip", FS_PATH, frozenset()
    )

    assert match is not None
    assert match.id == missing.id


def test_find_missing_rom_matches_a_moved_file_by_its_title_id(platform: Platform):
    missing = make_rom(
        platform, "Old Name", missing_from_fs=True, title_id="0100ABCD12340000"
    )

    match = find_missing_rom(
        platform.id,
        make_parsed(title_id="0100ABCD12340000"),
        "New Name.nsp",
        FS_PATH,
        frozenset(),
    )

    assert match is not None
    assert match.id == missing.id


def test_find_missing_rom_matches_a_unique_filename(platform: Platform):
    missing = make_rom(platform, "Game", missing_from_fs=True)

    match = find_missing_rom(
        platform.id, make_parsed(), "Game.zip", FS_PATH, frozenset()
    )

    assert match is not None
    assert match.id == missing.id


def test_find_missing_rom_skips_a_filename_several_files_share(platform: Platform):
    """Two discovered `Game.zip` files leave neither one able to claim it by name."""
    make_rom(platform, "Game", missing_from_fs=True)

    assert (
        find_missing_rom(
            platform.id, make_parsed(), "Game.zip", FS_PATH, frozenset({"Game.zip"})
        )
        is None
    )


def test_find_missing_rom_still_matches_hashes_under_a_shared_filename(
    platform: Platform,
):
    missing = make_rom(platform, "Game", missing_from_fs=True, **HASHES)

    match = find_missing_rom(
        platform.id, make_parsed(**HASHES), "Game.zip", FS_PATH, frozenset({"Game.zip"})
    )

    assert match is not None
    assert match.id == missing.id


def scanned_file(
    name: str, folder: str = "", *, size: int = 1024, **hashes: str
) -> RomFile:
    return RomFile(
        file_name=name,
        file_path=f"{FS_PATH}/{folder}" if folder else FS_PATH,
        file_size_bytes=size,
        **hashes,
    )


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The platform's roms folder in an empty library."""
    monkeypatch.setattr(fs_rom_handler, "base_path", tmp_path.resolve())
    roms = tmp_path / FS_PATH
    roms.mkdir(parents=True)
    return roms


class TestFileMovedIntoFolder:
    """`Game.rar` becomes `Game/Game.rar`, which changes the entry's own name."""

    @staticmethod
    def add_missing(platform: Platform, name: str = "Game", **overrides: Any) -> Rom:
        rom = make_rom(platform, name, fs_extension="rar", missing_from_fs=True)
        make_rom_file(
            rom,
            f"{name}.rar",
            file_path=rom.fs_path,
            **({"file_size_bytes": 1024} | overrides),
        )
        return rom

    @staticmethod
    def find(
        platform: Platform,
        *files: RomFile,
        title_id: str = "",
        shared: frozenset[str] = frozenset(),
    ) -> int | None:
        match = find_missing_rom(
            platform.id,
            make_parsed(*files, title_id=title_id),
            "Game",
            FS_PATH,
            shared,
        )
        return match.id if match else None

    def test_matches_beside_dlc_and_extra_files(self, platform: Platform):
        missing = self.add_missing(platform)

        assert (
            self.find(
                platform,
                scanned_file("Game.rar", "Game"),
                scanned_file("notes.txt", "Game", size=5),
                scanned_file("Pack.rar", "Game/DLC"),
            )
            == missing.id
        )

    @pytest.mark.parametrize(
        "file",
        [
            scanned_file("Game.rar", "Game", size=2048),
            scanned_file("game.rar", "Game"),
            scanned_file("Game.rar", "Game/DLC"),
            scanned_file("Game.rar", "Game", crc_hash="other"),
        ],
        ids=["other size", "other case", "in a subfolder", "other hash"],
    )
    def test_skips_a_different_file(self, platform: Platform, file: RomFile):
        self.add_missing(platform, crc_hash="aabbccdd")

        assert self.find(platform, file) is None

    def test_skips_an_entry_with_another_title_id(self, platform: Platform):
        rom = self.add_missing(platform)
        db_rom_handler.update_rom(rom.id, {"title_id": "AAAA0001"})

        file = scanned_file("Game.rar", "Game")
        assert self.find(platform, file, title_id="BBBB0002") is None

    def test_skips_a_folder_that_gathers_several_entries(self, platform: Platform):
        self.add_missing(platform, "Disc 1")
        self.add_missing(platform, "Disc 2")

        assert (
            self.find(
                platform,
                scanned_file("Disc 1.rar", "Game"),
                scanned_file("Disc 2.rar", "Game"),
            )
            is None
        )

    @pytest.mark.parametrize("second_is_flat", [False, True])
    async def test_skips_a_file_that_two_discovered_roms_hold(
        self, platform: Platform, library: Path, second_is_flat: bool
    ):
        """Whichever is scanned first must not take the entry."""
        missing = self.add_missing(platform)
        other = "elsewhere" if second_is_flat else "Other"
        for folder in ("Game", other):
            (library / folder).mkdir()
            (library / folder / "Game.rar").touch()
        fs_roms = [
            build_empty_fs_rom("Game", FS_PATH, flat=False),
            (
                build_empty_fs_rom("Game.rar", f"{FS_PATH}/{other}", flat=True)
                if second_is_flat
                else build_empty_fs_rom(other, FS_PATH, flat=False)
            ),
        ]

        shared = find_shared_fs_names(
            fs_roms, await list_new_folder_files(platform.id, fs_roms, [missing])
        )

        assert shared == {"Game.rar"}
        assert (
            self.find(platform, scanned_file("Game.rar", "Game"), shared=shared) is None
        )

    async def test_a_folder_with_an_entry_does_not_compete(
        self, platform: Platform, library: Path
    ):
        missing = self.add_missing(platform)
        make_rom(platform, "Known", fs_extension="")
        for folder in ("Game", "Known"):
            (library / folder).mkdir()
            (library / folder / "Game.rar").touch()
        fs_roms = [
            build_empty_fs_rom(name, FS_PATH, flat=False) for name in ("Game", "Known")
        ]

        assert await list_new_folder_files(platform.id, fs_roms, [missing]) == [
            "Game.rar"
        ]

    def test_skips_an_entry_still_on_disk(self, platform: Platform):
        rom = self.add_missing(platform)
        db_rom_handler.claim_missing_rom(rom.id)

        assert self.find(platform, scanned_file("Game.rar", "Game")) is None


class TestFileMovedOutOfFolder:
    """`Game/Game.rar` becomes `Game.rar`."""

    @staticmethod
    def add_missing(platform: Platform, *file_names: str) -> Rom:
        rom = make_rom(platform, "Game", fs_extension="", missing_from_fs=True)
        for file_name in file_names:
            make_rom_file(rom, file_name, file_size_bytes=1024)
        return rom

    @staticmethod
    def find(platform: Platform, shared: frozenset[str] = frozenset()) -> int | None:
        match = find_missing_rom(
            platform.id,
            make_parsed(scanned_file("Game.rar")),
            "Game.rar",
            FS_PATH,
            shared,
        )
        return match.id if match else None

    def test_matches_the_folders_only_file(self, platform: Platform):
        missing = self.add_missing(platform, "Game.rar")
        make_rom_file(missing, "Pack.rar", file_path=f"{FS_PATH}/Game/DLC")

        assert self.find(platform) == missing.id

    def test_skips_a_folder_of_several_files(self, platform: Platform):
        self.add_missing(platform, "Game.rar", "Game 2.rar")

        assert self.find(platform) is None

    def test_skips_a_filename_several_files_share(self, platform: Platform):
        self.add_missing(platform, "Game.rar")

        assert self.find(platform, frozenset({"Game.rar"})) is None


class TestMatchedIdentity:
    """The log names the identity `get_matching_missing_rom` decided on."""

    PARSED = make_parsed(
        crc_hash="crc", md5_hash="md5", sha1_hash="sha1", title_id="0100ABCD12340000"
    )

    def test_matching_hashes(self):
        match = Rom(crc_hash="crc", md5_hash="md5", sha1_hash="sha1")
        assert matched_identity(match, self.PARSED) == "file hash"

    def test_matching_title_id(self):
        match = Rom(crc_hash="other", title_id="0100ABCD12340000")
        assert matched_identity(match, self.PARSED) == "title id"

    def test_filename_only(self):
        assert matched_identity(Rom(), self.PARSED) == "filename"


HASH_VALUES = ("aabbccdd", "md5val", "sha1val")


class TestMissingRomsMayHold:
    """Whatever `find_missing_rom` finds, `may_hold` must not have ruled out."""

    def _found(
        self,
        platform: Platform,
        parsed: ParsedRomFiles,
        fs_name: str,
        shared: frozenset[str] = frozenset(),
    ) -> tuple[bool, bool]:
        """Whether a match exists, and whether `may_hold` lets the search run."""
        missing_roms = MissingRoms(platform.id, any_missing=True)
        match = find_missing_rom(platform.id, parsed, fs_name, FS_PATH, shared)
        return match is not None, missing_roms.may_hold(parsed, fs_name)

    def test_rules_out_a_file_no_entry_resembles(self, platform: Platform):
        rom = make_rom(platform, "Old", missing_from_fs=True, title_id="ID-1", **HASHES)
        make_rom_file(rom, "Old.zip", file_path=FS_PATH)
        parsed = make_parsed(
            RomFile(file_name="New.zip", file_path=FS_PATH, file_size_bytes=1),
            crc_hash="other",
            md5_hash="md5val",
            sha1_hash="sha1val",
            title_id="ID-2",
        )

        assert self._found(platform, parsed, "New.zip") == (False, False)

    def test_rules_out_everything_without_missing_entries(self, platform: Platform):
        missing_roms = MissingRoms(platform.id, any_missing=False)

        assert not missing_roms.may_hold(make_parsed(**HASHES), "Game.zip")

    @pytest.mark.parametrize(
        "scanned",
        [HASH_VALUES, tuple(value.upper() for value in HASH_VALUES)],
        ids=["same", "other-case"],
    )
    def test_hashes(self, platform: Platform, scanned: tuple[str, str, str]):
        make_rom(platform, "Old", missing_from_fs=True, **HASHES)
        crc_hash, md5_hash, sha1_hash = scanned
        parsed = make_parsed(crc_hash=crc_hash, md5_hash=md5_hash, sha1_hash=sha1_hash)

        found, may_hold = self._found(platform, parsed, "New.zip")

        assert may_hold or not found
        assert found or scanned != HASH_VALUES

    @pytest.mark.parametrize(
        ("stored", "scanned"),
        [
            ("SLUS-20312", "SLUS-20312"),
            ("SLUS-20312", "slus-20312"),
            ("SLUS-20312 ", "SLUS-20312"),
            ("SLUS-20312", "SLUS-20312  "),
            ("POKÉMON-1", "POKEMON-1"),
            ("POKEMON-1", "pokémon-1"),
            ("STRAẞE-1", "STRASE-1"),
            ("STRASE-1", "straße-1"),
            ("ØRE-1", "ORE-1"),
        ],
    )
    def test_title_ids(self, platform: Platform, stored: str, scanned: str):
        make_rom(platform, "Old", missing_from_fs=True, title_id=stored)

        found, may_hold = self._found(
            platform, make_parsed(title_id=scanned), "New.zip"
        )

        assert may_hold or not found
        assert found or stored != scanned

    @pytest.mark.parametrize(
        ("stored", "scanned"),
        [
            ("Game", "Game"),
            ("Game", "GAME"),
            ("Game ", "Game"),
            ("Pokémon", "Pokemon"),
            ("Pokémon", "Pokémon"),
        ],
    )
    def test_file_names(self, platform: Platform, stored: str, scanned: str):
        make_rom(platform, stored, fs_extension="", missing_from_fs=True)

        found, may_hold = self._found(platform, make_parsed(), scanned)

        assert may_hold or not found
        assert found == (stored == scanned)

    @pytest.mark.parametrize("fs_stem", ["Game", "GAME", "Gamé"])
    def test_a_file_moved_into_a_folder(self, platform: Platform, fs_stem: str):
        """The entry's own name is compared by the collation, its file's name isn't."""
        rom = make_rom(platform, "Game", fs_stem=fs_stem, missing_from_fs=True)
        make_rom_file(rom, "Game.zip", file_path=FS_PATH, file_size_bytes=5)
        parsed = make_parsed(
            RomFile(
                file_name="Game.zip", file_path=f"{FS_PATH}/Folder", file_size_bytes=5
            ),
            RomFile(
                file_name="readme.txt", file_path=f"{FS_PATH}/Folder", file_size_bytes=1
            ),
        )

        found, may_hold = self._found(platform, parsed, "Folder")

        assert may_hold or not found
        assert found or fs_stem != "Game"

    @pytest.mark.parametrize("stored_name", ["Pokémon.zip", "Game.zip", "Game.zip "])
    def test_a_file_moved_out_of_a_folder(self, platform: Platform, stored_name: str):
        rom = make_rom(platform, "Folder", fs_extension="", missing_from_fs=True)
        make_rom_file(rom, stored_name, file_size_bytes=5)
        parsed = make_parsed(
            RomFile(file_name=stored_name, file_path=FS_PATH, file_size_bytes=5)
        )

        assert self._found(platform, parsed, stored_name) == (True, True)
