import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from adapters.services.arcadedb import ARCADEDB_PROVIDER
from adapters.services.arcadedb_types import ArcadeDBGame
from adapters.services.provider_http import unavailable
from handler.metadata.arcadedb_handler import (
    ARCADEDB_CACHE_KEY,
    ArcadeDBHandler,
    build_arcadedb_rom,
    history_summary,
    romset_name,
)
from handler.redis_handler import async_cache

SF2CE: ArcadeDBGame = {
    "game_name": "sf2ce",
    "url": "https://adb.arcadeitalia.net/?mame=sf2ce",
    "title": "Street Fighter II': Champion Edition (World 920513)",
    "short_title": "Street Fighter II': Champion Edition",
    "cloneof": "",
    "manufacturer": "Capcom",
    "year": "1992",
    "genre": "Fighter / Versus",
    "serie": "Street Fighter",
    "players": 2,
    "nplayers": "2P sim",
    "input_controls": "joystick (8-way)",
    "input_buttons": 6,
    "screen_orientation": "Horizontal",
    "screen_resolution": "384x224px @59.637405Hz",
    "status": "GOOD",
    "rate": 100,
    "languages": "English",
    "history": (
        "Arcade Video game published 34 years ago:\r\n\r\n"
        "Street Fighter II' - Champion Edition (c) 1992 Capcom.\r\n\r\n"
        "Export release.\r\n\r\n"
        "- TECHNICAL -\r\n\r\nCapcom Play System hardware (CP-S)"
    ),
    "history_copyright_short": "(C) arcade-history.com",
    "history_copyright_long": "Information provided by Arcade History",
    "youtube_video_id": "N2XZLqRfZ6c",
    "emulator_name": "Mame 0.289 (jul-31 2026)",
    "url_image_flyer": "https://adb.arcadeitalia.net/?mame=sf2ce&type=flyer",
    "url_image_title": "https://adb.arcadeitalia.net/?mame=sf2ce&type=title",
    "url_image_ingame": "https://adb.arcadeitalia.net/?mame=sf2ce&type=ingame",
}


@pytest.mark.parametrize(
    "fs_name, expected",
    [
        ("sf2ce.zip", "sf2ce"),
        ("SF2CE.7z", "sf2ce"),
        ("mslug_x", "mslug_x"),
        ("Street Fighter II (USA).zip", None),
        ("a" * 33 + ".zip", None),
    ],
)
def test_romset_name(fs_name, expected):
    assert romset_name(fs_name) == expected


def test_history_summary_keeps_the_opening_section_and_credits_it():
    assert history_summary(SF2CE["history"], "(C) arcade-history.com") == (
        "Street Fighter II' - Champion Edition (c) 1992 Capcom.\n\n"
        "Export release.\n\n"
        "(C) arcade-history.com"
    )


def test_history_summary_is_empty_without_an_opening_section():
    assert history_summary("- TECHNICAL -\n\nCP-S", "(C) arcade-history.com") == ""


def test_build_arcadedb_rom_maps_the_romset():
    rom = build_arcadedb_rom(SF2CE)

    assert rom["arcadedb_id"] == "sf2ce"
    assert rom["name"] == "Street Fighter II': Champion Edition"
    assert rom["summary"].endswith("\n\n(C) arcade-history.com")
    assert rom["url_cover"] == SF2CE["url_image_flyer"]
    assert rom["url_screenshots"] == [
        SF2CE["url_image_title"],
        SF2CE["url_image_ingame"],
    ]
    metadata = rom["arcadedb_metadata"]
    assert metadata["genres"] == ["Fighter / Versus"]
    assert metadata["companies"] == ["Capcom"]
    assert metadata["franchises"] == ["Street Fighter"]
    assert metadata["players"] == 2
    assert metadata["player_count"] == "1-2"
    assert metadata["first_release_date"] == 694224000  # 1992-01-01T00:00:00Z
    assert metadata["buttons"] == 6
    assert metadata["rating"] == 100
    assert metadata["emulation_status"] == "GOOD"
    assert metadata["languages"] == ["English"]
    assert metadata["history_copyright_short"] == "(C) arcade-history.com"
    assert metadata["history"].startswith("Street Fighter II' - Champion Edition")
    assert "\r" not in metadata["history"]


def test_build_arcadedb_rom_falls_back_when_art_is_missing():
    rom = build_arcadedb_rom(
        {**SF2CE, "url_image_flyer": "", "url_image_title": "", "rate": 0}
    )

    assert rom["url_cover"] == SF2CE["url_image_ingame"]
    assert rom["url_screenshots"] == [SF2CE["url_image_ingame"]]
    assert "rating" not in rom["arcadedb_metadata"]


def test_build_arcadedb_rom_leaves_out_an_uncertain_year():
    metadata = build_arcadedb_rom({**SF2CE, "year": "199?", "players": 1})[
        "arcadedb_metadata"
    ]

    assert metadata["year"] == "199?"
    assert "first_release_date" not in metadata
    assert metadata["player_count"] == "1"


def test_build_arcadedb_rom_without_a_name_is_no_match():
    assert build_arcadedb_rom({"title": "Untitled"}) == {"arcadedb_id": None}


@pytest.fixture
async def handler():
    with patch("handler.metadata.arcadedb_handler.ARCADEDB_API_ENABLED", True):
        handler = ArcadeDBHandler()
        handler.service.query_mame = AsyncMock(return_value=SF2CE)  # type: ignore[method-assign]
        yield handler
    await async_cache.delete(
        ARCADEDB_CACHE_KEY.format(game_name="sf2ce"),
        ARCADEDB_CACHE_KEY.format(game_name="notaset"),
    )


async def test_get_rom_matches_a_romset_on_an_arcade_platform(handler):
    rom = await handler.get_rom("sf2ce.zip", "arcade")

    assert rom["arcadedb_id"] == "sf2ce"
    handler.service.query_mame.assert_awaited_once_with("sf2ce")


async def test_get_rom_skips_other_platforms(handler):
    assert await handler.get_rom("sf2ce.zip", "snes") == {"arcadedb_id": None}
    handler.service.query_mame.assert_not_awaited()


async def test_get_rom_skips_a_name_that_cannot_be_a_romset(handler):
    assert await handler.get_rom("Street Fighter II.zip", "arcade") == {
        "arcadedb_id": None
    }
    handler.service.query_mame.assert_not_awaited()


async def test_get_rom_by_id_reads_a_cached_reply(handler):
    await handler.get_rom_by_id("sf2ce")
    rom = await handler.get_rom_by_id("SF2CE")

    assert rom["arcadedb_id"] == "sf2ce"
    handler.service.query_mame.assert_awaited_once()


async def test_get_rom_by_id_does_not_ask_again_for_an_unknown_set(handler):
    handler.service.query_mame.return_value = None

    assert await handler.get_rom_by_id("notaset") == {"arcadedb_id": None}
    assert await handler.get_rom_by_id("notaset") == {"arcadedb_id": None}
    handler.service.query_mame.assert_awaited_once()
    cached = await async_cache.get(ARCADEDB_CACHE_KEY.format(game_name="notaset"))
    assert cached is not None
    assert json.loads(cached) == {}


async def test_get_rom_by_id_does_not_cache_a_failed_lookup(handler):
    handler.service.query_mame.side_effect = unavailable(ARCADEDB_PROVIDER)

    with pytest.raises(HTTPException):
        await handler.get_rom_by_id("sf2ce")
    assert await async_cache.get(ARCADEDB_CACHE_KEY.format(game_name="sf2ce")) is None


async def test_get_rom_by_id_does_nothing_when_disabled():
    handler = ArcadeDBHandler()
    handler.service.query_mame = AsyncMock()  # type: ignore[method-assign]

    assert await handler.get_rom_by_id("sf2ce") == {"arcadedb_id": None}
    handler.service.query_mame.assert_not_awaited()
