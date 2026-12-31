from pathlib import Path
from typing import TypedDict, cast
from unittest.mock import MagicMock

import pytest
from tests.factories import make_platform, make_rom

from config.config_manager import PLATFORM_MEDIA_DIRS, MetadataMediaType
from handler.database import db_rom_handler
from handler.filesystem import (
    fs_platform_handler,
    fs_resource_handler,
    fs_rom_handler,
)
from models.platform import Platform
from models.rom import Rom, RomMediaOverride
from models.user import User
from utils.pegasus_exporter import (
    PEGASUS_MEDIA_KEYS,
    PegasusExporter,
    canonical_pegasus_key,
    parse_pegasus,
)


class ParsedPegasus(TypedDict):
    collection: dict[str, str]
    games: list[dict[str, str | list[str]]]


def _mock_rom(**overrides) -> Rom:
    defaults = {
        "id": 1,
        "name": None,
        "fs_name": "rom.bin",
        "fs_name_no_tags": "rom",
        "fs_name_no_ext": "rom",
        "fs_resources_path": "roms/1/1",
        "summary": None,
        "regions": None,
        "languages": None,
        "tags": None,
        "ss_metadata": None,
        "gamelist_metadata": None,
        "launchbox_metadata": None,
        "gog_metadata": None,
        "path_cover_l": None,
        "path_screenshots": None,
        "path_video": None,
        "metadatum": None,
        "hltb_metadata": None,
        "ra_id": None,
        "ra_metadata": None,
    }
    defaults.update(overrides)
    mock = MagicMock(spec=Rom)
    for k, v in defaults.items():
        setattr(mock, k, v)
    return mock


def _parse_pegasus(content: str) -> ParsedPegasus:
    result: ParsedPegasus = {"collection": {}, "games": []}
    current_game: dict[str, str | list[str]] | None = None
    current_key = None

    for line in content.splitlines():
        if not line.strip():
            if current_game:
                result["games"].append(current_game)
                current_game = None
                current_key = None
            continue

        if line.startswith("  "):
            if current_game and current_key:
                val = line.strip()
                if val == ".":
                    val = ""
                existing = current_game[current_key]
                if isinstance(existing, str):
                    current_game[current_key] = existing + "\n" + val
            continue

        if ":" not in line:
            continue

        key, _, value = line.partition(": ")
        value = value.strip()

        if key == "collection":
            result["collection"]["name"] = value
        elif key == "shortname":
            result["collection"]["shortname"] = value
        elif key == "game":
            if current_game:
                result["games"].append(current_game)
            current_game = {"game": value}
            current_key = None
        elif current_game is not None:
            if key in current_game:
                existing_value = current_game[key]
                if isinstance(existing_value, list):
                    existing_value.append(value)
                else:
                    current_game[key] = [existing_value, value]
            else:
                current_game[key] = value
            current_key = key

    if current_game:
        result["games"].append(current_game)

    return result


class TestExportMetadata:
    def test_full_metadata(self, admin_user: User):
        platform = make_platform("snes", name="Super Nintendo", custom_name="SNES")

        rom = make_rom(
            platform,
            "Super Mario World",
            fs_stem="Super Mario World (USA)",
            fs_extension="sfc",
            fs_name_no_tags="Super Mario World",
            summary="A classic platformer game.",
            regions=["USA"],
            languages=["en"],
            tags=["Retro"],
        )
        db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)

        db_rom_handler.update_rom(
            rom.id,
            {
                "igdb_metadata": {
                    "genres": ["Platformer", "Adventure"],
                    "companies": ["Nintendo", "Nintendo EAD"],
                    "first_release_date": 709257600,  # 1992-06-23 UTC in seconds; view *1000
                    "total_rating": 92.0,  # view uses this directly as a 0-100 igdb_rating
                }
            },
        )

        exporter = PegasusExporter(local_export=True)
        parsed = _parse_pegasus(
            exporter.export_platform_to_pegasus(platform.id, request=None)
        )

        assert parsed["collection"] == {
            "name": "Super Nintendo Entertainment System",
            "shortname": "snes",
        }
        assert len(parsed["games"]) == 1
        game = parsed["games"][0]

        assert game["game"] == "Super Mario World"
        assert game["file"] == "Super Mario World (USA).sfc"
        assert game["developer"] == "Nintendo"
        assert game["publisher"] == "Nintendo EAD"
        assert game["genre"] == ["Platformer", "Adventure"]
        assert game["tag"] == "Retro"
        assert game["description"] == "A classic platformer game."
        assert game["rating"] == "92%"
        assert game["release"] == "1992-06-23"
        assert game["x-region"] == "USA"
        assert game["x-language"] == "en"
        assert "x-romm-id" in game
        assert "sort-by" not in game

    def test_prefers_explicit_publisher_developer(self, admin_user: User):
        platform = make_platform("nes", name="NES")

        rom = make_rom(platform, "Test Game", fs_stem="test", fs_extension="nes")
        db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)

        # companies order would give developer=Atari / publisher=Artech; the
        # explicit split fields (reversed here) must take precedence.
        db_rom_handler.update_rom(
            rom.id,
            {
                "igdb_metadata": {
                    "companies": ["Atari", "Artech Studios"],
                    "publishers": ["Atari"],
                    "developers": ["Artech Studios"],
                }
            },
        )

        parsed = _parse_pegasus(
            PegasusExporter(local_export=True).export_platform_to_pegasus(
                platform.id, request=None
            )
        )
        game = parsed["games"][0]
        assert game["developer"] == "Artech Studios"
        assert game["publisher"] == "Atari"

    def test_minimal_rom(self, admin_user: User):
        platform = make_platform("gb", name="Game Boy")

        make_rom(platform, "unknown", fs_extension="gb", name=None)

        parsed = _parse_pegasus(
            PegasusExporter(local_export=True).export_platform_to_pegasus(
                platform.id, request=None
            )
        )
        game = parsed["games"][0]
        assert game["game"] == "unknown.gb"
        assert game["file"] == "unknown.gb"
        for key in ("developer", "genre", "description", "rating", "release"):
            assert key not in game

    def test_skips_missing_roms(self, admin_user: User):
        platform = make_platform("nes", name="NES")

        make_rom(
            platform,
            "missing.nes",
            fs_stem="missing",
            fs_extension="nes",
            missing_from_fs=True,
        )

        parsed = _parse_pegasus(
            PegasusExporter(local_export=True).export_platform_to_pegasus(
                platform.id, request=None
            )
        )
        assert len(parsed["games"]) == 0

    def test_skips_physical_roms(self, admin_user: User):
        platform = make_platform("nes", name="NES")

        make_rom(
            platform,
            "Boxed Copy",
            fs_extension="",
            fs_path="nes/roms/.physical",
            is_physical=True,
        )

        parsed = _parse_pegasus(
            PegasusExporter(local_export=True).export_platform_to_pegasus(
                platform.id, request=None
            )
        )
        assert len(parsed["games"]) == 0

    def test_invalid_platform(self):
        with pytest.raises(ValueError, match="not found"):
            PegasusExporter(local_export=True).export_platform_to_pegasus(
                99999, request=None
            )

    def test_collection_name_mapped_slug(self, admin_user: User):
        """Known slug → canonical Pegasus name overrides RomM custom_name."""
        platform = make_platform("gba", name="Game Boy Advance", custom_name="GBA")

        parsed = _parse_pegasus(
            PegasusExporter(local_export=True).export_platform_to_pegasus(
                platform.id, request=None
            )
        )
        assert parsed["collection"] == {
            "name": "Game Boy Advance",
            "shortname": "gba",
        }

    def test_collection_name_unmapped_slug_uses_custom_name(self, admin_user: User):
        """Unknown slug → falls back to custom_name (or name) and raw slug."""
        platform = make_platform(
            "my-homebrew", name="My Homebrew Console", custom_name="Homebrew"
        )

        parsed = _parse_pegasus(
            PegasusExporter(local_export=True).export_platform_to_pegasus(
                platform.id, request=None
            )
        )
        assert parsed["collection"] == {
            "name": "Homebrew",
            "shortname": "my-homebrew",
        }

    def test_collection_name_unmapped_slug_no_custom_name(self, admin_user: User):
        """Unknown slug, no custom_name → falls back to platform.name and raw slug."""
        platform = make_platform("obscure-plat", name="Obscure Platform")

        parsed = _parse_pegasus(
            PegasusExporter(local_export=True).export_platform_to_pegasus(
                platform.id, request=None
            )
        )
        assert parsed["collection"] == {
            "name": "Obscure Platform",
            "shortname": "obscure-plat",
        }

    def test_multiline_description(self, admin_user: User):
        platform = make_platform("gba", name="GBA")

        make_rom(
            platform,
            "Test",
            fs_stem="test",
            fs_extension="gba",
            summary="First line.\n\nThird line.",
        )

        content = PegasusExporter(local_export=True).export_platform_to_pegasus(
            platform.id, request=None
        )
        assert "description: First line." in content
        assert "  ." in content
        assert "  Third line." in content

    def test_line_breaks_cannot_add_fields(self, admin_user: User):
        platform = make_platform(
            "my-homebrew", name="Homebrew", custom_name="Homebrew\nlaunch: evil"
        )
        rom = make_rom(
            platform,
            "Innocent Game\nlaunch: /tmp/pwned.sh",
            fs_stem="innocent",
            fs_extension="nes",
        )
        db_rom_handler.update_rom(
            rom.id,
            {
                "manual_metadata": {
                    "developers": ["Dev\r\nlaunch: dev"],
                    "publishers": ["Pub launch: pub"],
                    "genres": ["Action\rlaunch: genre"],
                }
            },
        )

        content = PegasusExporter(local_export=True).export_platform_to_pegasus(
            platform.id, request=None
        )
        blocks = parse_pegasus(content)
        assert all("launch" not in block.keys() for block in blocks)
        assert "collection: Homebrew launch: evil" in content
        assert "game: Innocent Game launch: /tmp/pwned.sh" in content
        assert "developer: Dev launch: dev" in content
        assert "publisher: Pub launch: pub" in content
        assert "genre: Action launch: genre" in content


class TestFormatHelpers:
    def test_format_rating(self):
        exporter = PegasusExporter()
        assert exporter._format_rating(100.0) == "100%"
        assert exporter._format_rating(0.0) == "0%"
        assert exporter._format_rating(75.0) == "75%"

    def test_escape_multiline(self):
        exporter = PegasusExporter()
        assert exporter._escape_multiline("single line") == "single line"
        assert exporter._escape_multiline("line1\nline2") == "line1\n  line2"
        assert exporter._escape_multiline("line1\n\nline3") == "line1\n  .\n  line3"


class TestCollectAssets:
    def test_empty_when_no_paths(self):
        rom = _mock_rom(ss_metadata=None, gamelist_metadata=None)
        assert PegasusExporter(local_export=True)._collect_assets(rom) == {}

    def test_core_media(self, tmp_path, monkeypatch):
        monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)

        for rel in ["cover/big.png", "screenshots/0.jpg", "video/video.mp4"]:
            f = tmp_path / "roms" / "1" / "1" / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x")

        rom = _mock_rom(
            path_cover_l="roms/1/1/cover/big.png",
            path_screenshots=["roms/1/1/screenshots/0.jpg"],
            ss_metadata={"video_path": "roms/1/1/video/video.mp4"},
            gamelist_metadata=None,
        )
        assets = PegasusExporter(local_export=True)._collect_assets(rom)

        assert assets["box_front"] == tmp_path / "roms/1/1/cover/big.png"
        assert assets["screenshot"] == tmp_path / "roms/1/1/screenshots/0.jpg"
        assert assets["video"] == tmp_path / "roms/1/1/video/video.mp4"

    def test_an_uploaded_box_front_beats_the_cover(self, tmp_path, monkeypatch):
        monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path / "res")
        monkeypatch.setattr(fs_rom_handler, "base_path", tmp_path / "lib")
        upload = tmp_path / "lib/snes/covers/Game.png"
        upload.parent.mkdir(parents=True)
        upload.write_bytes(b"x")
        override = RomMediaOverride(
            rom_id=1,
            media_type=MetadataMediaType.BOX2D,
            file_path="snes/covers/Game.png",
            file_size_bytes=1,
            last_modified=1700000000.0,
            uploaded=True,
        )

        rom = _mock_rom(
            path_cover_l="roms/1/1/cover/big.png", media_overrides=[override]
        )
        assets = PegasusExporter(local_export=True)._collect_assets(rom)

        assert assets["box_front"] == upload

    @pytest.mark.parametrize(
        "ss_key, ss_value, expected_pegasus_key",
        [
            ("box3d_path", "roms/1/1/box3d/f.png", "box_full"),
            ("box2d_back_path", "roms/1/1/back/f.png", "box_back"),
            ("logo_path", "roms/1/1/logo/f.png", "logo"),
            ("physical_path", "roms/1/1/phys/f.png", "cartridge"),
            ("fanart_path", "roms/1/1/fan/f.jpg", "background"),
            ("title_screen_path", "roms/1/1/ts/f.png", "titlescreen"),
            ("bezel_path", "roms/1/1/bez/f.png", "bezel"),
        ],
    )
    def test_ss_metadata(
        self, tmp_path, monkeypatch, ss_key, ss_value, expected_pegasus_key
    ):
        monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)
        f = tmp_path / ss_value
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")

        rom = _mock_rom(ss_metadata={ss_key: ss_value}, gamelist_metadata=None)
        assets = PegasusExporter(local_export=True)._collect_assets(rom)
        assert assets[expected_pegasus_key] == f

    def test_gog_logo_when_screenscraper_has_none(self, tmp_path, monkeypatch):
        monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)
        f = tmp_path / "roms/1/1/logo/logo.png"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")

        rom = _mock_rom(gog_metadata={"logo_path": "roms/1/1/logo/logo.png"})
        assets = PegasusExporter(local_export=True)._collect_assets(rom)
        assert assets["logo"] == f

    @pytest.mark.parametrize(
        "gl_key, gl_value, expected_pegasus_key",
        [
            ("marquee_path", "roms/1/1/marquee/m.png", "marquee"),
            ("box2d_back_path", "roms/1/1/box2d_back/b.png", "box_back"),
            ("fanart_path", "roms/1/1/fanart/f.jpg", "background"),
        ],
    )
    def test_gamelist_metadata(
        self, tmp_path, monkeypatch, gl_key, gl_value, expected_pegasus_key
    ):
        monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)
        f = tmp_path / gl_value
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")

        rom = _mock_rom(ss_metadata=None, gamelist_metadata={gl_key: gl_value})
        assets = PegasusExporter(local_export=True)._collect_assets(rom)
        assert assets[expected_pegasus_key] == f

    @pytest.mark.parametrize(
        "lb_key, lb_value, expected_pegasus_key",
        [
            ("box3d_path", "roms/1/1/box3d/box3d.png", "box_full"),
            ("box2d_back_path", "roms/1/1/box2d_back/box2d_back.png", "box_back"),
        ],
    )
    def test_launchbox_metadata(
        self, tmp_path, monkeypatch, lb_key, lb_value, expected_pegasus_key
    ):
        monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)
        f = tmp_path / lb_value
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")

        rom = _mock_rom(launchbox_metadata={lb_key: lb_value})
        assets = PegasusExporter(local_export=True)._collect_assets(rom)
        assert assets[expected_pegasus_key] == f


class TestGameEntry:
    def test_game_entry_with_assets(self):
        metadatum = MagicMock()
        metadatum.companies = metadatum.genres = metadatum.player_count = None
        metadatum.publishers = metadatum.developers = None
        metadatum.first_release_date = metadatum.average_rating = None

        rom = _mock_rom(
            name="Test", fs_name="test.sfc", fs_name_no_tags="test", metadatum=metadatum
        )
        exported_assets = {
            "box_front": "covers/test.png",
            "screenshot": "screenshots/test.jpg",
            "video": "videos/test.mp4",
        }

        entry = PegasusExporter(local_export=True)._create_game_entry(
            rom, request=None, exported_assets=exported_assets
        )
        for key, path in exported_assets.items():
            assert f"assets.{key}: {path}" in entry

    def test_game_entry_with_hltb_and_retroachievements(self):
        rom = _mock_rom(
            id=42,
            hltb_metadata={
                "main_story": 3600,
                "main_plus_extra": 7200,
                "completionist": 18000,
            },
            ra_id=123,
            ra_metadata={
                "achievements": [
                    {"points": 10},
                    {"points": 5},
                    {"points": 0},
                ]
            },
        )

        entry = PegasusExporter(local_export=True)._create_game_entry(rom, request=None)

        assert "x-hltb-main: 3600" in entry
        assert "x-hltb-extra: 7200" in entry
        assert "x-hltb-100: 18000" in entry
        assert "x-ra-id: 123" in entry
        assert "x-ra-count: 3" in entry
        assert "x-ra-points: 15" in entry

    def test_game_entry_skips_malformed_hltb_and_ra_values(self):
        rom = _mock_rom(
            id=42,
            hltb_metadata={
                "main_story": "abc",
                "main_plus_extra": True,
                "completionist": 18000,
            },
            ra_id=123,
            ra_metadata={"achievements": ["bad", {"points": "x"}, {"points": 7}]},
        )

        entry = PegasusExporter(local_export=True)._create_game_entry(rom, request=None)

        assert "x-hltb-main" not in entry
        assert "x-hltb-extra" not in entry
        assert "x-hltb-100: 18000" in entry
        assert "x-ra-count: 2" in entry
        assert "x-ra-points: 7" in entry

    def test_game_entry_ra_id_without_achievements(self):
        rom = _mock_rom(id=42, ra_id=123, ra_metadata={"achievements": []})

        entry = PegasusExporter(local_export=True)._create_game_entry(rom, request=None)

        assert "x-ra-id: 123" in entry
        assert "x-ra-count" not in entry
        assert "x-ra-points" not in entry


@pytest.fixture
def snes_platform(admin_user: User) -> Platform:
    platform = make_platform("snes", name="Super Nintendo")
    rom = make_rom(
        platform,
        "Super Mario World",
        fs_stem="Super Mario World (USA)",
        fs_extension="sfc",
        fs_name_no_tags="Super Mario World",
        summary="A classic platformer game.",
    )
    db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)
    db_rom_handler.update_rom(
        rom.id, {"igdb_metadata": {"genres": ["Platformer", "Adventure"]}}
    )
    return platform


@pytest.fixture
def metadata_file(tmp_path, monkeypatch, snes_platform: Platform) -> Path:
    """Path of the platform's metadata.pegasus.txt inside a temp library."""
    library_base = tmp_path / "library"
    monkeypatch.setattr(fs_platform_handler, "base_path", library_base)
    platform_dir = library_base / fs_platform_handler.get_platform_fs_structure(
        snes_platform.fs_slug
    )
    platform_dir.mkdir(parents=True)
    return cast(Path, platform_dir / "metadata.pegasus.txt")


def _write_metadata(metadata_file: Path, content: str | bytes) -> None:
    if isinstance(content, bytes):
        metadata_file.write_bytes(content)
    else:
        metadata_file.write_text(content, encoding="utf-8")


def _read_metadata(metadata_file: Path) -> str:
    return metadata_file.read_text(encoding="utf-8")


def _read_metadata_bytes(metadata_file: Path) -> bytes:
    return metadata_file.read_bytes()


class TestExportToFile:
    async def test_keeps_collection_and_game_extras(
        self, snes_platform: Platform, metadata_file: Path
    ):
        """Launch commands and custom fields survive; RomM's own keys replace
        the old values; unknown games are carried over untouched."""
        _write_metadata(
            metadata_file,
            """# hand-maintained
collection: Old SNES
shortname: oldsnes
launch: retroarch -L snes9x_libretro.so {file.path}
extensions: sfc, smc

game: Old Title
file: ./Super Mario World (USA).sfc
launch: custom-launcher {file.path}
x-favorite: yes
genre: Old Genre
description: Old description

game: Not In RomM
file: Missing.sfc
description: kept as is
""",
        )

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(snes_platform.id, request=None)
            is True
        )

        content = _read_metadata(metadata_file)
        assert content.startswith("# hand-maintained\n")
        header, _, _ = content.partition("\n\n")
        assert header.splitlines() == [
            "# hand-maintained",
            "collection: Super Nintendo Entertainment System",
            "shortname: snes",
            "launch: retroarch -L snes9x_libretro.so {file.path}",
            "extensions: sfc, smc",
        ]

        parsed = _parse_pegasus(content)
        assert len(parsed["games"]) == 2
        mario, missing = parsed["games"]
        assert mario["game"] == "Super Mario World"
        assert mario["file"] == "Super Mario World (USA).sfc"
        assert mario["launch"] == "custom-launcher {file.path}"
        assert mario["x-favorite"] == "yes"
        assert mario["genre"] == ["Platformer", "Adventure"]
        assert mario["description"] == "A classic platformer game."
        assert missing == {
            "game": "Not In RomM",
            "file": "Missing.sfc",
            "description": "kept as is",
        }

    async def test_matches_files_list_and_keeps_later_collections(
        self, snes_platform: Platform, metadata_file: Path
    ):
        """A ROM listed under `files:` is recognised, and any collection after
        the first is written back verbatim after RomM's entries."""
        _write_metadata(
            metadata_file,
            """collection: SNES
shortname: snes

game: Multi
files:
  Disc1.chd
  Super Mario World (USA).sfc
x-note: multi

collection: Hacks
shortname: hacks
launch: other-emulator {file.path}

game: Hack
file: hack.sfc
""",
        )

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(snes_platform.id, request=None)
            is True
        )

        content = _read_metadata(metadata_file)
        assert "files:" not in content
        assert "game: Multi" not in content
        assert content.index("x-romm-id") < content.index("collection: Hacks")
        assert content.endswith(
            "collection: Hacks\n"
            "shortname: hacks\n"
            "launch: other-emulator {file.path}\n"
            "\n"
            "game: Hack\n"
            "file: hack.sfc\n"
        )

        mario = _parse_pegasus(content)["games"][0]
        assert mario["game"] == "Super Mario World"
        assert mario["file"] == "Super Mario World (USA).sfc"
        assert mario["x-note"] == "multi"

    async def test_drops_stale_hltb_and_retroachievements_keys(
        self, snes_platform: Platform, metadata_file: Path
    ):
        """A ROM with no HLTB or RA match loses the values an earlier export wrote."""
        _write_metadata(
            metadata_file,
            "collection: SNES\nshortname: snes\n\n"
            "game: Old\nfile: Super Mario World (USA).sfc\n"
            "x-hltb-main: 3600\nx-hltb-extra: 7200\nx-hltb-100: 18000\n"
            "x-ra-id: 123\nx-ra-count: 3\nx-ra-points: 15\nx-favorite: yes\n",
        )

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(snes_platform.id, request=None)
            is True
        )

        content = _read_metadata(metadata_file)
        assert "x-hltb-" not in content
        assert "x-ra-" not in content
        assert _parse_pegasus(content)["games"][0]["x-favorite"] == "yes"

    async def test_refuses_to_overwrite_undecodable_file(
        self, snes_platform: Platform, metadata_file: Path
    ):
        _write_metadata(metadata_file, b"\xff\xfe not utf-8")

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(snes_platform.id, request=None)
            is False
        )
        assert _read_metadata_bytes(metadata_file) == b"\xff\xfe not utf-8"

    async def test_reads_bom_prefixed_file(
        self, snes_platform: Platform, metadata_file: Path
    ):
        """A UTF-8 BOM does not hide the collection header or the game keys."""
        _write_metadata(
            metadata_file,
            "﻿collection: SNES\nshortname: snes\n\n"
            "game: Old\nfile: Super Mario World (USA).sfc\nx-favorite: yes\n",
        )

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(snes_platform.id, request=None)
            is True
        )

        content = _read_metadata(metadata_file)
        assert content.count("collection:") == 1
        assert content.startswith("collection: Super Nintendo Entertainment System\n")
        assert content.count("game:") == 1
        assert _parse_pegasus(content)["games"][0]["x-favorite"] == "yes"

    async def test_matches_multi_file_rom_by_folder(
        self, admin_user: User, snes_platform: Platform, metadata_file: Path
    ):
        """A block listing the discs of a game folder merges into RomM's entry
        for that folder instead of being duplicated."""
        rom = make_rom(
            snes_platform,
            "Multi Disc Game",
            fs_stem="Multi Disc Game (USA)",
            fs_extension="",
            fs_name_no_tags="Multi Disc Game",
            multi_file=True,
        )
        db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)
        _write_metadata(
            metadata_file,
            """collection: SNES
shortname: snes

game: Multi Disc
files:
  ./Multi Disc Game (USA)/disc1.chd
  ./Multi Disc Game (USA)/disc2.chd
x-note: discs
""",
        )

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(snes_platform.id, request=None)
            is True
        )

        content = _read_metadata(metadata_file)
        assert "files:" not in content
        assert "game: Multi Disc\n" not in content
        games = {g["game"]: g for g in _parse_pegasus(content)["games"]}
        assert set(games) == {"Super Mario World", "Multi Disc Game"}
        assert games["Multi Disc Game"]["file"] == "Multi Disc Game (USA)"
        assert games["Multi Disc Game"]["x-note"] == "discs"

    @pytest.mark.parametrize(
        "alias",
        [
            "sort_by",
            "sortby",
            "sort-title",
            "sort_title",
            "sorttitle",
            "sort-name",
            "sort_name",
            "sortname",
        ],
    )
    async def test_sort_aliases_are_replaced(
        self, alias: str, snes_platform: Platform, metadata_file: Path
    ):
        """Every spelling Pegasus accepts for the sort title is replaced by
        RomM's `sort-by`, since Pegasus would otherwise apply the stale one."""
        rom = db_rom_handler.get_roms_scalar(platform_ids=[snes_platform.id])[0]
        db_rom_handler.update_rom(rom.id, {"name": "Super Mario World: SNES"})
        _write_metadata(
            metadata_file,
            f"collection: SNES\nshortname: snes\n\n"
            f"game: Old\nfile: Super Mario World (USA).sfc\n{alias}: Zzz\n",
        )

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(snes_platform.id, request=None)
            is True
        )

        content = _read_metadata(metadata_file)
        assert "Zzz" not in content
        mario = _parse_pegasus(content)["games"][0]
        assert mario["sort-by"] == "Super Mario World"
        assert parse_pegasus(content)[-1].keys() >= {"game", "file", "sort-by"}

    async def test_asset_aliases_are_replaced(
        self, tmp_path, monkeypatch, snes_platform: Platform, metadata_file: Path
    ):
        """`asset.` and `assets.` prefixes and Pegasus's asset-name spellings
        all count as the same key, so RomM's cover replaces the old one while
        assets RomM does not emit are kept verbatim."""
        monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)
        cover = tmp_path / "roms/snes/1/cover/big.png"
        cover.parent.mkdir(parents=True)
        cover.write_bytes(b"x")
        rom = db_rom_handler.get_roms_scalar(platform_ids=[snes_platform.id])[0]
        db_rom_handler.update_rom(rom.id, {"path_cover_l": "roms/snes/1/cover/big.png"})
        _write_metadata(
            metadata_file,
            """collection: SNES
shortname: snes

game: Old
file: Super Mario World (USA).sfc
asset.boxFront: old-cover.png
assets.videos: old-video.mp4
asset.wheel: keep-logo.png
""",
        )

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(snes_platform.id, request=None)
            is True
        )

        content = _read_metadata(metadata_file)
        assert "old-cover.png" not in content
        assert "assets.box_front: covers/Super Mario World (USA).png" in content
        assert "assets.videos: old-video.mp4" in content
        assert "asset.wheel: keep-logo.png" in content
        assert content.count("box_front") == 1

    def test_media_keys_resolve_to_esde_dirs(self):
        assert set(PEGASUS_MEDIA_KEYS.values()).issubset(PLATFORM_MEDIA_DIRS.keys())

    @staticmethod
    async def _export(
        admin_user: User,
        tmp_path: Path,
        monkeypatch,
        rom_fields: dict[str, object],
        sources: dict[str, bytes],
        fs_stem: str = "Super Mario World (USA)",
    ) -> tuple[Path, str]:
        """Export one SNES ROM with ``rom_fields`` applied and ``sources``
        present under the resources base. Returns the platform dir and the
        written metadata.pegasus.txt."""
        resources_base = tmp_path / "resources"
        library_base = tmp_path / "library"
        monkeypatch.setattr(fs_resource_handler, "base_path", resources_base)
        monkeypatch.setattr(fs_platform_handler, "base_path", library_base)

        platform = make_platform("snes", name="Super Nintendo")
        rom = make_rom(
            platform,
            "Super Mario World",
            fs_stem=fs_stem,
            fs_extension="sfc",
            fs_name_no_tags="Super Mario World",
        )
        db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)
        db_rom_handler.update_rom(rom.id, rom_fields)
        for rel, content in sources.items():
            src = resources_base / rel
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_bytes(content)

        exporter = PegasusExporter(local_export=True)
        assert await exporter.export_platform_to_file(platform.id, request=None)

        platform_dir = library_base / fs_platform_handler.get_platform_fs_structure(
            platform.fs_slug
        )
        return platform_dir, (platform_dir / "metadata.pegasus.txt").read_text()

    async def test_media_shares_esde_dirs(
        self, admin_user: User, tmp_path, monkeypatch
    ):
        """Media lands in the same per-type folders the gamelist export uses, so
        exporting for both frontends yields one copy and no assets/ tree."""
        platform_dir, content = await self._export(
            admin_user,
            tmp_path,
            monkeypatch,
            {
                "path_cover_l": "snes/covers/smw.jpg",
                "path_screenshots": ["snes/screenshots/smw-1.jpg"],
                "ss_metadata": {
                    "logo_path": "snes-ss/logo/smw.png",
                    "physical_path": "snes-ss/physical/smw.png",
                    "fanart_path": "snes-ss/fanart/smw.jpg",
                },
            },
            {
                rel: b"x"
                for rel in (
                    "snes/covers/smw.jpg",
                    "snes/screenshots/smw-1.jpg",
                    "snes-ss/logo/smw.png",
                    "snes-ss/physical/smw.png",
                    "snes-ss/fanart/smw.jpg",
                )
            },
        )

        expected = {
            "box_front": "covers/Super Mario World (USA).jpg",
            "screenshot": "screenshots/Super Mario World (USA).jpg",
            "logo": "marquees/Super Mario World (USA).png",
            "cartridge": "physicalmedia/Super Mario World (USA).png",
            "background": "fanart/Super Mario World (USA).jpg",
        }
        for rel in expected.values():
            assert (platform_dir / rel).is_file(), f"missing media {rel}"
        assert not (platform_dir / "assets").exists()

        for key, rel in expected.items():
            assert f"assets.{key}: {rel}" in content

        written_dirs = [p.name for p in platform_dir.iterdir() if p.is_dir()]
        assert written_dirs
        assert fs_rom_handler.exclude_multi_roms(written_dirs) == []

    async def test_line_breaks_in_file_names_cannot_add_fields(
        self, admin_user: User, tmp_path, monkeypatch
    ):
        platform_dir, content = await self._export(
            admin_user,
            tmp_path,
            monkeypatch,
            {"path_cover_l": "snes/covers/smw.jpg"},
            {"snes/covers/smw.jpg": b"cover"},
            fs_stem="Game\nlaunch: evil\nend",
        )

        assert (platform_dir / "covers/Game\nlaunch: evil\nend.jpg").is_file()
        assert all("launch" not in block.keys() for block in parse_pegasus(content))
        assert "assets.box_front: covers/Game launch: evil end.jpg" in content
        assert "file: Game launch: evil end.sfc" in content

    async def test_logo_and_marquee_both_survive(
        self, admin_user: User, tmp_path, monkeypatch
    ):
        """Both map to marquees/; the second gets its own filename instead of
        being dropped or pointed at the first."""
        platform_dir, content = await self._export(
            admin_user,
            tmp_path,
            monkeypatch,
            {
                "ss_metadata": {"logo_path": "snes-ss/logo/smw.png"},
                "gamelist_metadata": {"marquee_path": "snes-gl/marquee/smw.png"},
            },
            {
                "snes-ss/logo/smw.png": b"logo",
                "snes-gl/marquee/smw.png": b"marquee",
            },
        )

        logo = platform_dir / "marquees/Super Mario World (USA).png"
        marquee = platform_dir / "marquees/Super Mario World (USA)-marquee.png"
        assert logo.read_bytes() == b"logo"
        assert marquee.read_bytes() == b"marquee"
        assert "assets.logo: marquees/Super Mario World (USA).png" in content
        assert "assets.marquee: marquees/Super Mario World (USA)-marquee.png" in content


@pytest.mark.parametrize(
    "key, expected",
    [
        ("asset.boxfront", "assets.box_front"),
        ("assets.boxart2d", "assets.box_front"),
        ("asset.box_front", "assets.box_front"),
        ("assets.screenshots", "assets.screenshot"),
        ("asset.videos", "assets.video"),
        ("asset.wheel", "assets.logo"),
        ("assets.border", "assets.bezel"),
        ("assets.titlescreen", "assets.titlescreen"),
        ("assets.custom", "assets.custom"),
        ("sortname", "sort-by"),
        ("files", "file"),
        ("x-favorite", "x-favorite"),
    ],
)
def test_canonical_pegasus_key(key: str, expected: str):
    assert canonical_pegasus_key(key) == expected


@pytest.fixture
def structured_platform(tmp_path, monkeypatch, admin_user: User) -> Platform:
    """A platform whose roms sit in nested folders, as a custom library structure
    leaves them, with two of them sharing a file name."""
    monkeypatch.setattr(fs_platform_handler, "base_path", tmp_path / "library")
    platform = make_platform("apple-iigs", name="Apple IIGS")
    platform_fs_path = fs_platform_handler.get_platform_fs_structure(platform.fs_slug)
    (fs_platform_handler.base_path / platform_fs_path).mkdir(parents=True)

    for rel_folder in ("USA", "Disks/Set A"):
        rom = make_rom(
            platform,
            "Zany Golf",
            fs_stem="Zany Golf (USA)",
            fs_extension="2mg",
            fs_name_no_tags="Zany Golf",
            fs_path=f"{platform_fs_path}/{rel_folder}",
        )
        db_rom_handler.add_rom_user(rom_id=rom.id, user_id=admin_user.id)

    return platform


def _structured_metadata_file(platform: Platform) -> Path:
    platform_dir = fs_platform_handler.base_path / (
        fs_platform_handler.get_platform_fs_structure(platform.fs_slug)
    )
    return platform_dir / "metadata.pegasus.txt"


class TestLibraryStructure:
    def test_file_paths_follow_the_library_structure(
        self, structured_platform: Platform
    ):
        content = PegasusExporter(local_export=True).export_platform_to_pegasus(
            structured_platform.id, request=None
        )

        files = {game["file"] for game in _parse_pegasus(content)["games"]}
        assert files == {"USA/Zany Golf (USA).2mg", "Disks/Set A/Zany Golf (USA).2mg"}

    async def test_media_follows_the_library_structure(
        self, structured_platform: Platform, tmp_path, monkeypatch
    ):
        """Two roms sharing a file name keep their own media, under their own folder."""
        monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path / "resources")
        roms = db_rom_handler.get_roms_scalar(platform_ids=[structured_platform.id])
        for rom, content in zip(roms, (b"one-cover", b"two-cover"), strict=True):
            cover = fs_resource_handler.base_path / f"apple-iigs/covers/{rom.id}.jpg"
            cover.parent.mkdir(parents=True, exist_ok=True)
            cover.write_bytes(content)
            db_rom_handler.update_rom(
                rom.id, {"path_cover_l": f"apple-iigs/covers/{rom.id}.jpg"}
            )

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(structured_platform.id, request=None)
            is True
        )

        metadata_file = _structured_metadata_file(structured_platform)
        platform_dir = metadata_file.parent
        covers_dir = PLATFORM_MEDIA_DIRS[PEGASUS_MEDIA_KEYS["box_front"]]
        expected = {
            f"{covers_dir}/USA/Zany Golf (USA).jpg",
            f"{covers_dir}/Disks/Set A/Zany Golf (USA).jpg",
        }
        assert {
            path for path in expected if (platform_dir / path).is_file()
        } == expected

        exported = {
            game["assets.box_front"]
            for game in _parse_pegasus(_read_metadata(metadata_file))["games"]
        }
        assert exported == expected

    async def test_existing_entries_are_matched_by_path(
        self, structured_platform: Platform
    ):
        """Identically named roms in different folders keep their own block rather
        than both merging into the first one."""
        metadata_file = _structured_metadata_file(structured_platform)
        _write_metadata(
            metadata_file,
            """collection: Apple IIGS
shortname: apple-iigs

game: Old USA Title
file: ./USA/Zany Golf (USA).2mg
x-favorite: yes

game: Old Set A Title
file: Disks/Set A/Zany Golf (USA).2mg
x-playcount: 9
""",
        )

        exporter = PegasusExporter(local_export=True)
        assert (
            await exporter.export_platform_to_file(structured_platform.id, request=None)
            is True
        )

        games = _parse_pegasus(_read_metadata(metadata_file))["games"]
        assert len(games) == 2
        kept = {
            game["file"]: (game.get("x-favorite"), game.get("x-playcount"))
            for game in games
        }
        assert kept == {
            "USA/Zany Golf (USA).2mg": ("yes", None),
            "Disks/Set A/Zany Golf (USA).2mg": (None, "9"),
        }

    def test_block_file_paths_include_the_folders_holding_them(self):
        """A multi-file rom is matched by the folder its files sit in."""
        (block,) = parse_pegasus("""game: Cosmic Osmo
file: Disks/Set A/Cosmic Osmo/disk1.2mg
""")[1:]

        assert block.file_paths() == {
            "Disks/Set A/Cosmic Osmo/disk1.2mg",
            "Disks/Set A/Cosmic Osmo",
            "Disks/Set A",
            "Disks",
        }
