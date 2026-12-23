from typing import Any

import pytest

from config import FRONTEND_RESOURCES_PATH
from config.config_manager import MetadataMediaType
from handler.media.artwork import (
    ARTWORK_SLOTS,
    ROMM_MEDIA_SOURCE,
    ProviderMedia,
    box_front_file,
    pick_artwork,
    resolved_media_files,
    resolved_media_urls,
)
from handler.scan.sources import MetadataSource
from models.rom import MEDIA_OVERRIDES_KEY, Rom, RomMediaOverride

COLUMNS = {
    MetadataSource.SS: "ss_metadata",
    MetadataSource.GAMELIST: "gamelist_metadata",
    MetadataSource.LAUNCHBOX: "launchbox_metadata",
    MetadataSource.GOG: "gog_metadata",
}


def _rom(candidates: list[ProviderMedia], **extra: dict[str, Any]) -> Rom:
    metadata: dict[str, dict[str, Any]] = {column: {} for column in COLUMNS.values()}
    for candidate in candidates:
        metadata[COLUMNS[candidate.source]][
            f"{candidate.type.value}_path"
        ] = f"{candidate.source}/{candidate.type.value}"
    for column, fields in extra.items():
        metadata[column].update(fields)
    return Rom(id=1, platform_id=1, fs_path="nes/roms", fs_name="Game", **metadata)


@pytest.mark.parametrize("slot", list(ARTWORK_SLOTS))
def test_each_slot_shows_its_candidates_in_order(slot: str) -> None:
    chain = ARTWORK_SLOTS[slot]
    main_type = chain[0].type
    unlisted = [
        ProviderMedia(source, main_type)
        for source in COLUMNS
        if all(c.source != source for c in chain)
    ]

    for start, winner in enumerate(chain):
        picks = pick_artwork(_rom([*chain[start:], *unlisted]))
        # An earlier slot may already show the winner's file, as `video` does for
        # a lone SS normalized video; the slot then isn't repeated.
        winner_path = f"{winner.source}/{winner.type.value}"
        assert winner_path in {p.path for p in picks}
        assert all(p.path == winner_path for p in picks if p.slot == slot)

    assert slot not in {p.slot for p in pick_artwork(_rom(unlisted))}


def test_the_video_slot_matches_rom_path_video() -> None:
    chain = ARTWORK_SLOTS["video"]
    for start, expected in enumerate(chain):
        assert _rom(list(chain[start:])).path_video == (
            f"{expected.source}/{expected.type.value}"
        )


def test_slots_come_in_display_order_without_repeating_a_path() -> None:
    rom = _rom(
        [
            ProviderMedia(MetadataSource.SS, ARTWORK_SLOTS["logo"][0].type),
            ProviderMedia(MetadataSource.SS, ARTWORK_SLOTS["title_screen"][0].type),
            # With no SS video, the video slot shows the normalized one.
            ProviderMedia(MetadataSource.SS, ARTWORK_SLOTS["video_normalized"][0].type),
        ]
    )

    assert [(p.slot, p.is_video) for p in pick_artwork(rom)] == [
        ("title_screen", False),
        ("logo", False),
        ("video", True),
    ]


def test_extra_discs_follow_their_slot_from_listed_sources_only() -> None:
    disc2 = [{"disc": 2, "path": "disc2.png", "url": None}]
    rom = _rom(
        [ProviderMedia(MetadataSource.SS, ARTWORK_SLOTS["physical"][0].type)],
        ss_metadata={"physical_disc": 1, "physical_extra_discs": disc2},
        launchbox_metadata={"box2d_extra_discs": [{**disc2[0], "path": "lb.png"}]},
    )

    assert [(p.slot, p.path, p.disc) for p in pick_artwork(rom)] == [
        ("physical", "ss/physical", 1),
        ("physical_disc2", "disc2.png", 2),
    ]


def _override(media_type: MetadataMediaType, path: str) -> RomMediaOverride:
    return RomMediaOverride(
        rom_id=1,
        media_type=media_type,
        file_path=path,
        file_size_bytes=3,
        last_modified=1700000000.5,
    )


def _with_overrides(rom: Rom, *overrides: RomMediaOverride) -> Rom:
    rom.manual_metadata = {
        MEDIA_OVERRIDES_KEY: {o.media_type.value: o.to_json() for o in overrides}
    }
    return rom


def test_a_media_folder_override_wins_its_slot() -> None:
    rom = _rom([ProviderMedia(MetadataSource.SS, MetadataMediaType.BEZEL)])
    override = _override(MetadataMediaType.BEZEL, "snes/bezels/Game.png")

    picks = pick_artwork(_with_overrides(rom, override))

    assert [(p.slot, p.path, p.source) for p in picks] == [
        ("bezel", "snes/bezels/Game.png", ROMM_MEDIA_SOURCE)
    ]
    assert picks[0].url(rom) == "/api/roms/1/media/bezel?ts=1700000000500"


def test_resolved_urls_key_each_slot_once() -> None:
    rom = _rom(
        [
            ProviderMedia(MetadataSource.SS, MetadataMediaType.LOGO),
            ProviderMedia(MetadataSource.LAUNCHBOX, MetadataMediaType.BOX2D_BACK),
        ],
        ss_metadata={"physical_extra_discs": [{"path": "ss/disc2", "disc": 2}]},
    )

    urls = resolved_media_urls(
        _with_overrides(rom, _override(MetadataMediaType.MARQUEE, "m.png"))
    )

    assert set(urls) == {"logo", "box2d_back", "marquee"}
    assert urls["logo"].startswith(f"{FRONTEND_RESOURCES_PATH}/ss/logo?ts=")
    assert urls["marquee"] == "/api/roms/1/media/marquee?ts=1700000000500"


def test_resolved_files_and_box_front_fall_back_to_webp_when_original_removed(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import handler.filesystem.resources_handler as rh_module
    from handler.filesystem import fs_resource_handler

    monkeypatch.setattr(fs_resource_handler, "base_path", tmp_path)
    monkeypatch.setattr(rh_module, "ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP", True)

    cover_webp = tmp_path / "roms/1/1/cover/big.webp"
    cover_webp.parent.mkdir(parents=True)
    cover_webp.write_bytes(b"webp")

    box_webp = tmp_path / "roms/1/1/box2d_back/box2d_back.webp"
    box_webp.parent.mkdir(parents=True)
    box_webp.write_bytes(b"webp")

    rom = _rom(
        [],
        ss_metadata={"box2d_back_path": "roms/1/1/box2d_back/box2d_back.png"},
    )
    rom.path_cover_l = "roms/1/1/cover/big.png"

    assert box_front_file(rom) == cover_webp
    assert resolved_media_files(rom)["box2d_back"] == box_webp
