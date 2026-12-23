import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from tests.utils.test_ifid import blorb, chunk, zcode

from adapters.services.ifdb_types import IfdbGame
from handler.filesystem import fs_rom_handler
from handler.metadata import ifdb_handler
from handler.metadata.ifdb_handler import (
    IFDB_MAX_IFID_LOOKUPS,
    IFDB_SEARCH_RESULT_LIMIT,
    MAX_STORIES_READ,
    IfdbHandler,
    build_ifdb_rom,
    find_ifids,
)
from models.rom import RomFile
from utils.ifid import MAX_STORY_BYTES
from utils.platform_slugs import UniversalPlatformSlug as UPS

ROM_DIR = "z-machine"
ZORK_ID = "0dbnusxunq7fw5ro"
ZORK: IfdbGame = {
    "identification": {"ifids": ["ZCODE-88-840726"], "format": "zcode"},
    "bibliographic": {
        "title": "Zork I",
        "author": "Marc Blank and Dave Lebling",
        "firstpublished": "1980",
        "genre": "Zorkian/Cave crawl",
        "description": "Many strange tales. <br>It&#039;s dark.",
        "series": "Zork",
    },
    "ifdb": {
        "tuid": ZORK_ID,
        "coverart": {"url": f"https://ifdb.org/coverart?id={ZORK_ID}&version=49"},
        "averageRating": 3.826086956,
    },
}


@pytest.fixture
def handler():
    handler = IfdbHandler()
    with (
        patch.object(IfdbHandler, "is_enabled", return_value=True),
        patch.object(
            handler,
            "service",
            AsyncMock(
                get_game=AsyncMock(return_value=ZORK),
                get_game_by_ifid=AsyncMock(return_value=None),
                search_games=AsyncMock(return_value=[]),
            ),
        ),
    ):
        yield handler


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(fs_rom_handler, "base_path", tmp_path)
    folder = tmp_path / ROM_DIR
    folder.mkdir()
    return folder


def _story(library: Path, name: str, data: bytes) -> RomFile:
    (library / name).write_bytes(data)
    return RomFile(file_name=name, file_path=ROM_DIR)


def test_build_ifdb_rom_maps_a_listing():
    assert build_ifdb_rom(ZORK) == {
        "ifdb_id": ZORK_ID,
        "name": "Zork I",
        "summary": "Many strange tales.\nIt's dark.",
        "url_cover": f"https://ifdb.org/coverart?id={ZORK_ID}&version=49",
        "ifdb_metadata": {
            "genres": ["Zorkian", "Cave crawl"],
            "franchises": ["Zork"],
            "developers": ["Marc Blank", "Dave Lebling"],
            "companies": ["Marc Blank", "Dave Lebling"],
            "first_release_date": 315532800,
            "average_rating": 3.83,
            "format": "zcode",
        },
    }


def test_build_ifdb_rom_leaves_out_what_a_listing_lacks():
    assert build_ifdb_rom({"ifdb": {"tuid": "abc"}}) == {
        "ifdb_id": "abc",
        "ifdb_metadata": {},
    }
    assert build_ifdb_rom({}) == {"ifdb_id": None}


@pytest.mark.parametrize(
    "author, expected",
    [
        ("Emily Short", ["Emily Short"]),
        ("Tim Anderson, Marc Blank, and Dave Lebling", ["Tim Anderson", "Marc Blank", "Dave Lebling"]),  # fmt: skip
        ("Sandy Anderson", ["Sandy Anderson"]),
    ],
)
def test_authors_are_split(author: str, expected: list[str]):
    rom = build_ifdb_rom({"bibliographic": {"author": author}, "ifdb": {"tuid": "a"}})

    assert rom["ifdb_metadata"]["developers"] == expected


async def test_a_filename_tag_wins(handler):
    rom = await handler.get_rom(f"Zork (ifdb-{ZORK_ID}).z3", UPS.Z_MACHINE, [])

    assert rom["ifdb_id"] == ZORK_ID
    handler.service.get_game.assert_awaited_once_with(ZORK_ID)
    handler.service.get_game_by_ifid.assert_not_awaited()


async def test_a_story_is_matched_by_its_ifid(handler, library):
    handler.service.get_game_by_ifid.return_value = ZORK
    story = _story(library, "misnamed.dat", zcode())

    rom = await handler.get_rom("misnamed.dat", UPS.Z_MACHINE, [story])

    assert rom["ifdb_id"] == ZORK_ID
    handler.service.get_game_by_ifid.assert_awaited_once_with("ZCODE-88-840726")
    handler.service.search_games.assert_not_awaited()


async def test_an_unlisted_ifid_falls_back_to_the_title(handler, library):
    handler.service.search_games.return_value = [
        {"tuid": "yzzm4puxyjakk8c4", "title": "Zork II"},
        {"tuid": ZORK_ID, "title": "Zork I"},
    ]
    story = _story(library, "Zork I (USA).z3", zcode())

    rom = await handler.get_rom("Zork I (USA).z3", UPS.Z_MACHINE, [story])

    assert rom["ifdb_id"] == ZORK_ID
    handler.service.search_games.assert_awaited_once_with("Zork I")
    handler.service.get_game.assert_awaited_once_with(ZORK_ID)


@pytest.mark.parametrize(
    "titles", [["Adventure Quest"], ["Adventure", "Adventure"]], ids=["near", "shared"]
)
async def test_a_near_or_shared_title_is_not_a_match(handler, titles):
    handler.service.search_games.return_value = [
        {"tuid": f"id{i}", "title": title} for i, title in enumerate(titles)
    ]

    rom = await handler.get_rom("Adventure.gam", UPS.TADS, [])

    assert rom == {"ifdb_id": None}


async def test_other_platforms_are_skipped(handler):
    rom = await handler.get_rom("Zork I.nes", UPS.NES, [])

    assert rom == {"ifdb_id": None}
    assert await handler.get_matched_roms_by_name("Zork", UPS.NES) == []
    handler.service.search_games.assert_not_awaited()


async def test_a_disabled_provider_sends_nothing(handler):
    with patch.object(IfdbHandler, "is_enabled", return_value=False):
        assert await handler.get_rom("Zork I.z3", UPS.Z_MACHINE, []) == {
            "ifdb_id": None
        }
        assert await handler.get_rom_by_id(ZORK_ID) == {"ifdb_id": None}
        assert await handler.get_matched_roms_by_name("Zork", UPS.Z_MACHINE) == []

    handler.service.get_game.assert_not_awaited()
    handler.service.search_games.assert_not_awaited()


async def test_get_rom_by_id_normalizes_and_checks_the_id(handler):
    await handler.get_rom_by_id(f" {ZORK_ID.upper()} ")
    handler.service.get_game.assert_awaited_once_with(ZORK_ID)

    assert await handler.get_rom_by_id("not an id") == {"ifdb_id": None}
    handler.service.get_game.assert_awaited_once()


async def test_manual_matches_are_capped(handler):
    handler.service.search_games.return_value = [
        {"tuid": f"id{i}", "title": f"Game {i}", "coverArtLink": f"https://c/{i}"}
        for i in range(IFDB_SEARCH_RESULT_LIMIT + 5)
    ]

    matches = await handler.get_matched_roms_by_name("Game", UPS.GLULX)

    assert len(matches) == IFDB_SEARCH_RESULT_LIMIT
    assert matches[0] == {
        "ifdb_id": "id0",
        "name": "Game 0",
        "url_cover": "https://c/0",
    }


@pytest.mark.parametrize("name", ["zork1.z3", "ZORK1.DAT"])
def test_find_ifids_reads_a_story_inside_a_zip(library, name):
    with zipfile.ZipFile(library / "zork.zip", "w") as archive:
        archive.writestr("readme.txt", "hello")
        archive.writestr(name, zcode())

    files = [RomFile(file_name="zork.zip", file_path=ROM_DIR)]
    assert find_ifids(files) == ["ZCODE-88-840726"]


def test_find_ifids_reads_a_zipped_blorb_with_large_pictures(library):
    story = blorb(chunk(b"Pict", bytes(MAX_STORY_BYTES + 1)), chunk(b"ZCOD", zcode()))
    with zipfile.ZipFile(library / "zork.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("zork1.zblorb", story)

    files = [RomFile(file_name="zork.zip", file_path=ROM_DIR)]
    assert find_ifids(files) == ["ZCODE-88-840726"]


def test_find_ifids_skips_an_unreadable_archive_member(library, monkeypatch):
    monkeypatch.setattr(ifdb_handler, "MAX_ARCHIVED_STORY_BYTES", len(zcode()))
    with zipfile.ZipFile(library / "zork.zip", "w") as archive:
        archive.writestr("a-oversized.z3", zcode(1, body=b"x"))
        archive.writestr("zork1.z3", zcode())

    files = [RomFile(file_name="zork.zip", file_path=ROM_DIR)]
    assert find_ifids(files) == ["ZCODE-88-840726"]


def test_find_ifids_reads_dat_and_zipped_stories_in_a_folder(library):
    with zipfile.ZipFile(library / "a.zip", "w") as archive:
        archive.writestr("zork1.z3", zcode(2))
    files = [
        RomFile(file_name="a.zip", file_path=ROM_DIR),
        _story(library, "README.TXT", b"hello"),
        _story(library, "ZORK1.DAT", zcode(1)),
        _story(library, "zork1.z3", zcode(3)),
    ]

    # The file named as a story comes first.
    assert find_ifids(files) == [
        "ZCODE-3-840726",
        "ZCODE-1-840726",
        "ZCODE-2-840726",
    ]


def test_find_ifids_is_distinct_and_capped_in_a_folder(library):
    files = [
        _story(library, f"zork-r{release}{copy}.z3", zcode(release))
        for release in range(1, IFDB_MAX_IFID_LOOKUPS + 3)
        for copy in ("a", "b")
    ]

    assert find_ifids(files) == [
        f"ZCODE-{release}-840726" for release in range(1, IFDB_MAX_IFID_LOOKUPS + 1)
    ]


def test_find_ifids_skips_unreadable_files(library):
    (library / "broken.zip").write_bytes(b"PK\x03\x04broken")

    assert find_ifids([RomFile(file_name="broken.zip", file_path=ROM_DIR)]) == []
    assert find_ifids([RomFile(file_name="missing.z3", file_path=ROM_DIR)]) == []


def test_find_ifids_reads_a_capped_number_of_archive_members(library, monkeypatch):
    with zipfile.ZipFile(library / "many.zip", "w") as archive:
        for index in range(MAX_STORIES_READ + 5):
            archive.writestr(f"{index}.z5", b"")
    read: list[str] = []

    def read_member(_path: Path, member: str, _limit: int) -> bytes:
        read.append(member)
        return b""

    monkeypatch.setattr(ifdb_handler, "read_archive_member", read_member)

    assert find_ifids([RomFile(file_name="many.zip", file_path=ROM_DIR)]) == []
    assert len(read) == MAX_STORIES_READ


def test_build_ifdb_rom_drops_an_id_or_cover_it_cannot_trust():
    local_cover: IfdbGame = {
        "ifdb": {"tuid": ZORK_ID, "coverart": {"url": "file:///romm/library/a.png"}}
    }

    assert "url_cover" not in build_ifdb_rom(local_cover)
    assert build_ifdb_rom({"ifdb": {"tuid": "x" * 40}}) == {"ifdb_id": None}
