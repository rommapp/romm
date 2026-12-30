"""A new ROM scanned with no metadata source skips the provider pipeline."""

import itertools
from typing import Any

import pytest
from sqlalchemy import inspect
from tests.factories import make_platform, make_rom

from handler.database import db_rom_handler
from handler.database.roms_handler import ScannedRom, rom_columns_differ
from handler.filesystem import fs_resource_handler, fs_rom_handler
from handler.filesystem.roms_handler import FSRom
from handler.scan.lookups import RomLookups
from handler.scan.merge import fs_rom_file_attrs
from handler.scan.new_roms import NO_ARTWORK_PATHS
from handler.scan.sources import ScanType
from handler.scan_handler import has_resources, scan_rom
from models.platform import Platform
from models.rom import Rom, RomFile, RomIdentity
from utils.context import initialize_context

# Names no provider, so the whole pipeline runs and nothing answers.
UNKNOWN_SOURCE = "no-such-source"


def listed_rom(platform: Platform, fs_name: str, *, hashed: bool = True) -> FSRom:
    fs_path = f"{platform.fs_slug}/roms"
    fs_rom: FSRom = {
        "fs_name": fs_name,
        "fs_path": fs_path,
        "flat": True,
        "files": [RomFile(file_name=fs_name, file_path=fs_path, file_size_bytes=1024)],
        "crc_hash": "aabbccdd" if hashed else "",
        "md5_hash": "b" * 32 if hashed else "",
        "sha1_hash": "c" * 40 if hashed else "",
        "ra_hash": "",
    }
    if hashed:
        fs_rom["identity"] = RomIdentity(title_id="SLUS-20312")
    return fs_rom


def store(platform: Platform, fs_rom: FSRom) -> Rom:
    """Store a listed ROM with the columns a scan creates its row with."""
    tags = fs_rom_handler.parse_tags(fs_rom["fs_name"])
    attrs: dict[str, Any] = {
        "fs_name": fs_rom["fs_name"],
        "fs_path": fs_rom["fs_path"],
        "platform_id": platform.id,
        "name": fs_rom_handler.get_file_name_with_no_tags(fs_rom["fs_name"]),
        "regions": tags.regions,
        "revision": tags.revision,
        "version": tags.version,
        "languages": tags.languages,
        "tags": tags.other_tags,
        "url_cover": "",
        "url_manual": "",
        "url_screenshots": [],
        **fs_rom_file_attrs(fs_rom),
        **NO_ARTWORK_PATHS,
    }
    ((rom, _),) = db_rom_handler.add_scanned_roms([ScannedRom(attrs, fs_rom["files"])])
    return rom


async def scan_new(
    platform: Platform, rom: Rom, fs_rom: FSRom, scan_type: ScanType, sources: list[str]
) -> Rom:
    async with initialize_context():
        return await scan_rom(
            scan_type=scan_type,
            platform=platform,
            rom=rom,
            fs_rom=fs_rom,
            metadata_sources=sources,
            newly_added=True,
        )


def written_columns(rom: Rom) -> dict[str, Any]:
    """The columns that merging `rom` writes."""
    return {
        key: value
        for key, value in inspect(rom).dict.items()
        if key in Rom.__mapper__.column_attrs
    }


@pytest.mark.parametrize(
    ("slug", "fs_name"),
    [
        *itertools.product(
            ("n64", "psx", "switch", "arcade", "win", "pico"),
            (
                "Game.zip",
                "The Game, Vol. 2 (USA, Europe) (En,Fr) (Rev 1) [!].zip",
                "Pokémon - 日本語 (Japan).zip",
            ),
        ),
        ("pico", "celeste.p8.png"),
        ("pico", "Celeste (v1.2).P8.PNG"),
        ("n64", "celeste.p8.png"),
        ("n64", "Game (igdb-1234) (ss-5678).z64"),
        ("switch", "Game [0100ABCD12340000][v0].nsp"),
        ("win", "Folder Without Extension"),
        ("n64", "(USA).zip"),
    ],
)
@pytest.mark.parametrize("scan_type", [ScanType.QUICK, ScanType.COMPLETE])
async def test_returns_what_the_whole_pipeline_returns(
    slug: str, fs_name: str, scan_type: ScanType
):
    platform = make_platform(slug)
    fs_rom = listed_rom(platform, fs_name)
    rom = store(platform, fs_rom)

    shortcut = await scan_new(platform, rom, fs_rom, scan_type, [])
    whole = await scan_new(platform, rom, fs_rom, scan_type, [UNKNOWN_SOURCE])

    assert written_columns(shortcut) == written_columns(whole)
    assert shortcut.fs_name == fs_name


async def test_returns_what_the_whole_pipeline_returns_without_hashes():
    platform = make_platform("n64")
    fs_rom = listed_rom(platform, "Game.z64", hashed=False)
    rom = store(platform, fs_rom)

    shortcut = await scan_new(platform, rom, fs_rom, ScanType.QUICK, [])
    whole = await scan_new(platform, rom, fs_rom, ScanType.QUICK, [UNKNOWN_SOURCE])

    assert written_columns(shortcut) == written_columns(whole)


async def test_a_title_id_embedded_in_the_file_name_becomes_a_tag():
    platform = make_platform("switch")
    fs_rom = listed_rom(platform, "Game.nsp")
    rom = store(platform, fs_rom)
    fs_rom["fs_name"] = rom.fs_name = "Game [0100ABCD12340000][v0].nsp"

    shortcut = await scan_new(platform, rom, fs_rom, ScanType.QUICK, [])
    whole = await scan_new(platform, rom, fs_rom, ScanType.QUICK, [UNKNOWN_SOURCE])

    assert shortcut.tags == whole.tags == ["0100ABCD12340000"]


async def test_a_plain_file_changes_nothing_and_a_cartridge_gets_its_cover():
    platform = make_platform("pico")
    plain, cartridge = (
        listed_rom(platform, name) for name in ("celeste.p8", "celeste.p8.png")
    )
    plain_rom, cartridge_rom = store(platform, plain), store(platform, cartridge)

    scanned = await scan_new(platform, plain_rom, plain, ScanType.QUICK, [])
    assert not rom_columns_differ(plain_rom, scanned)

    scanned = await scan_new(platform, cartridge_rom, cartridge, ScanType.QUICK, [])
    assert scanned.url_cover == "file://pico/roms/celeste.p8.png"
    assert rom_columns_differ(cartridge_rom, scanned)


@pytest.mark.parametrize("newly_added", [True, False])
async def test_only_a_new_rom_skips_the_lookups(
    monkeypatch: pytest.MonkeyPatch, newly_added: bool
):
    """An existing ROM still has stored matches the pipeline settles."""
    platform = make_platform("n64")
    fs_rom = listed_rom(platform, "Game.z64")
    rom = store(platform, fs_rom)
    calls: list[RomLookups] = []

    async def fetch(self: RomLookups) -> None:
        calls.append(self)

    monkeypatch.setattr(RomLookups, "fetch_playmatch_hash_match", fetch)

    async with initialize_context():
        await scan_rom(
            scan_type=ScanType.UPDATE,
            platform=platform,
            rom=rom,
            fs_rom=fs_rom,
            metadata_sources=[],
            newly_added=newly_added,
        )

    assert bool(calls) is not newly_added


class TestHasResources:
    @pytest.fixture(autouse=True)
    def _resources_dir(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)

    async def test_a_rom_without_media_has_none(self, platform: Platform):
        rom = make_rom(platform, "Game", **NO_ARTWORK_PATHS)

        assert not await has_resources(rom)

    @pytest.mark.parametrize(
        "media",
        [
            {"url_cover": "file://pico/roms/celeste.p8.png"},
            {"url_manual": "https://example.com/manual.pdf"},
            {"url_screenshots": ["https://example.com/1.png"]},
            {"url_hero": "https://example.com/hero.png"},
            {"ss_metadata": {"bezel_url": "https://example.com/bezel.png"}},
        ],
        ids=lambda media: "-".join(media),
    )
    async def test_media_to_fetch_counts(
        self, platform: Platform, media: dict[str, Any]
    ):
        assert await has_resources(make_rom(platform, "Game", **media))

    async def test_files_left_by_an_earlier_rom_count(
        self, platform: Platform, tmp_path
    ):
        """A database restored without its resources folder hands out used ids."""
        rom = make_rom(platform, "Game")
        (tmp_path / rom.fs_resources_path).mkdir(parents=True)

        assert await has_resources(rom)
