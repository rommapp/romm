from pathlib import Path
from typing import Any

import pytest

from config.config_manager import MetadataMediaType
from endpoints.responses.rom import RomMediaSchema
from handler.filesystem import fs_resource_handler
from handler.rom_media import (
    ARTWORK_SLOTS,
    describe_media,
    rom_media_candidates,
)
from handler.scan.sources import MetadataSource
from models.rom import Rom, RomFile


@pytest.fixture
def resources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)
    return tmp_path


def _store(resources: Path, relative_path: str, size: int) -> str:
    target = resources / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"x" * size)
    return relative_path


def _rom(**fields: Any) -> Rom:
    return Rom(id=1, platform_id=1, fs_path="nes/roms", fs_name="Game", **fields)


def describe(rom: Rom, files: list[RomFile] | None = None) -> list[RomMediaSchema]:
    candidates = {rom.id: rom_media_candidates(rom, files or [])}
    return describe_media(candidates, fs_resource_handler.lexical_path_validator())[
        rom.id
    ]


def _shadowing(media: list[RomMediaSchema]) -> dict[str, tuple[str, bool]]:
    return {
        m.path.removeprefix("/assets/romm/resources/"): (m.source, m.shadowed)
        for m in media
    }


def test_rom_slots_are_sized_from_disk(resources: Path) -> None:
    rom = _rom(
        path_cover_l=_store(resources, "roms/1/1/cover/big.png", 300),
        path_cover_s=_store(resources, "roms/1/1/cover/small.png", 100),
        path_manual=_store(resources, "roms/1/1/manual/1.pdf", 900),
        path_screenshots=[
            _store(resources, "roms/1/1/screenshots/0.jpg", 50),
            _store(resources, "roms/1/1/screenshots/1.JPG", 60),
        ],
    )

    media = describe(rom)

    assert [
        (m.type, m.source, m.size_bytes, m.format, m.index, m.shadowed) for m in media
    ] == [
        ("cover_large", "romm", 300, "png", None, False),
        ("cover_small", "romm", 100, "png", None, False),
        ("manual", "romm", 900, "pdf", None, False),
        ("screenshot", "romm", 50, "jpg", 0, False),
        ("screenshot", "romm", 60, "jpg", 1, False),
    ]
    assert media[0].path == "/assets/romm/resources/roms/1/1/cover/big.png"
    assert all(m.modified_at is not None for m in media)


def test_the_first_source_of_a_slot_shadows_the_rest(resources: Path) -> None:
    rom = _rom(
        ss_metadata={"box3d_path": _store(resources, "roms/1/1/box3d/ss.png", 10)},
        gamelist_metadata={
            "box3d_path": _store(resources, "roms/1/1/box3d/gl.png", 20),
            "marquee_path": _store(resources, "roms/1/1/marquee/gl.png", 30),
        },
        launchbox_metadata={
            "box3d_path": _store(resources, "roms/1/1/box3d/lb.png", 40)
        },
    )

    assert _shadowing(describe(rom)) == {
        "roms/1/1/box3d/ss.png": ("ss", False),
        "roms/1/1/box3d/gl.png": ("gamelist", True),
        "roms/1/1/box3d/lb.png": ("launchbox", True),
        "roms/1/1/marquee/gl.png": ("gamelist", False),
    }


def test_a_kind_a_source_never_shows_is_shadowed(resources: Path) -> None:
    rom = _rom(
        gamelist_metadata={
            "title_screen_path": _store(resources, "roms/1/1/title/gl.png", 10),
            "screenshot_path": _store(resources, "roms/1/1/shot/gl.png", 10),
        },
        launchbox_metadata={
            "marquee_path": _store(resources, "roms/1/1/marquee/lb.png", 10)
        },
    )

    assert all(m.shadowed for m in describe(rom))


def test_a_missing_winner_still_shadows_the_rest(resources: Path) -> None:
    rom = _rom(
        ss_metadata={"box3d_path": "roms/1/1/box3d/ss.png"},
        gamelist_metadata={
            "box3d_path": _store(resources, "roms/1/1/box3d/gl.png", 20)
        },
    )

    assert _shadowing(describe(rom)) == {"roms/1/1/box3d/gl.png": ("gamelist", True)}


def test_a_shared_path_is_listed_once_for_its_first_source(resources: Path) -> None:
    shared = _store(resources, "roms/1/1/fanart/fanart.jpg", 10)
    rom = _rom(
        path_cover_l=_store(resources, "roms/1/1/cover/big.png", 10),
        ss_metadata={"fanart_path": shared, "box2d_path": "roms/1/1/cover/big.png"},
        gamelist_metadata={"fanart_path": shared},
    )

    assert [(m.type, m.source, m.shadowed) for m in describe(rom)] == [
        ("cover_large", "romm", False),
        ("fanart", "ss", False),
    ]


def test_extra_discs_show_only_from_their_listed_sources(resources: Path) -> None:
    rom = _rom(
        ss_metadata={
            "physical_path": _store(resources, "roms/1/1/physical/ss.png", 10),
            "physical_disc": 1,
            "physical_extra_discs": [
                {
                    "disc": 2,
                    "path": _store(resources, "roms/1/1/physical/ss_disc2.png", 20),
                    "url": None,
                }
            ],
        },
        launchbox_metadata={
            "box2d_path": _store(resources, "roms/1/1/box2d/lb.png", 10),
            "box2d_extra_discs": [
                {
                    "disc": 2,
                    "path": _store(resources, "roms/1/1/box2d/lb_disc2.png", 20),
                    "url": None,
                }
            ],
        },
        gamelist_metadata={
            "physical_path": _store(resources, "roms/1/1/physical/gl.png", 30)
        },
    )

    media = {
        m.path.removeprefix("/assets/romm/resources/"): (m.disc, m.shadowed)
        for m in describe(rom)
    }

    assert media == {
        "roms/1/1/physical/ss.png": (1, False),
        "roms/1/1/physical/ss_disc2.png": (2, False),
        "roms/1/1/box2d/lb.png": (None, False),
        "roms/1/1/box2d/lb_disc2.png": (2, True),
        "roms/1/1/physical/gl.png": (None, True),
    }


def test_the_video_slot_falls_back_across_kinds(resources: Path) -> None:
    rom = _rom(
        ss_metadata={
            "video_normalized_path": _store(resources, "roms/1/1/video/ssn.mp4", 10)
        },
        gamelist_metadata={
            "video_path": _store(resources, "roms/1/1/video/gl.mp4", 10)
        },
    )

    assert _shadowing(describe(rom)) == {
        "roms/1/1/video/ssn.mp4": ("ss", False),
        "roms/1/1/video/gl.mp4": ("gamelist", True),
    }


def test_the_video_slot_matches_rom_path_video() -> None:
    chain = ARTWORK_SLOTS["video"]
    columns = {
        MetadataSource.SS: "ss_metadata",
        MetadataSource.GAMELIST: "gamelist_metadata",
        MetadataSource.LAUNCHBOX: "launchbox_metadata",
    }

    for start, expected in enumerate(chain):
        metadata: dict[str, dict[str, str]] = {
            column: {} for column in columns.values()
        }
        for candidate in chain[start:]:
            metadata[columns[candidate.source]][
                f"{candidate.type.value}_path"
            ] = f"{candidate.source}/{candidate.type.value}"

        assert _rom(**metadata).path_video == f"{expected.source}/{expected.type.value}"


def test_every_slot_names_a_known_media_type() -> None:
    assert all(
        isinstance(candidate.type, MetadataMediaType)
        for candidates in ARTWORK_SLOTS.values()
        for candidate in candidates
    )


def test_recorded_paths_without_a_file_are_left_out(resources: Path) -> None:
    (resources / "roms/1/1/logo").mkdir(parents=True)
    rom = _rom(
        path_cover_l="roms/1/1/cover/big.png",
        ss_metadata={
            "logo_path": "roms/1/1/logo",
            "bezel_path": "../outside.png",
        },
    )

    assert describe(rom) == []


def test_library_images_and_videos_are_listed_from_their_rows(
    resources: Path,
) -> None:
    rom = _rom()

    def file(file_id: int, file_name: str, **fields: Any) -> RomFile:
        return RomFile(
            id=file_id,
            rom=rom,
            file_name=file_name,
            file_path=fields.pop("file_path", "nes/roms/Game"),
            file_size_bytes=file_id * 1000,
            missing_from_fs=fields.pop("missing_from_fs", False),
            **fields,
        )

    files = [
        file(1, "Box Art.PNG", md5_hash="abc", last_modified=1700000000.0),
        file(2, "trailer.mp4"),
        file(3, "game.nes"),
        file(4, "nested.png", file_path="nes/roms/Game/extras"),
        file(5, "gone.png", missing_from_fs=True),
    ]

    assert [m.model_dump(exclude_none=True) for m in describe(rom, files)] == [
        dict(
            type="image",
            source="library",
            path="/api/roms/1/files/content/Box%20Art.PNG",
            size_bytes=1000,
            format="png",
            modified_at="2023-11-14T22:13:20+00:00",
            file_id=1,
            md5="abc",
            shadowed=False,
        ),
        dict(
            type="video",
            source="library",
            path="/api/roms/2/files/content/trailer.mp4",
            size_bytes=2000,
            format="mp4",
            file_id=2,
            shadowed=False,
        ),
    ]
