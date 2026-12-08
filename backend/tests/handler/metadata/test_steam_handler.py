import asyncio
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from adapters.services.steam_types import SteamAppDetails, SteamSchemaAchievement
from handler.metadata.steam_handler import (
    STEAM_SEARCH_RESULT_LIMIT,
    SteamHandler,
    _parse_release_date,
    _sequel_numbers,
    extract_steam_achievements,
    extract_steam_metadata,
)

CYBERPUNK: SteamAppDetails = {
    "type": "game",
    "name": "Cyberpunk 2077",
    "steam_appid": 1091500,
    "required_age": "18",
    "is_free": False,
    "short_description": "An open-world, action-adventure RPG.",
    "header_image": "https://cdn.example/header.jpg",
    "website": "https://www.cyberpunk.net",
    "developers": ["CD PROJEKT RED"],
    "publishers": ["CD PROJEKT RED"],
    "platforms": {"windows": True, "mac": True, "linux": False},
    "metacritic": {"score": 86, "url": "https://www.metacritic.com/game/cyberpunk"},
    "categories": [
        {"id": 2, "description": "Single-player"},
        {"id": 22, "description": "Steam Achievements"},
    ],
    "genres": [{"id": "3", "description": "RPG"}],
    "screenshots": [
        {
            "id": 0,
            "path_thumbnail": "https://cdn.example/t0.jpg",
            "path_full": "https://cdn.example/f0.jpg",
        },
    ],
    "release_date": {"coming_soon": False, "date": "10 Dec, 2020"},
    "controller_support": "full",
}


def _handler(search_result=None, details=None) -> tuple[SteamHandler, MagicMock]:
    handler = SteamHandler()
    service = MagicMock()
    service.search_apps = AsyncMock(return_value=search_result or [])
    service.get_app_details = AsyncMock(return_value=details)
    service.get_library_capsule_url = AsyncMock(
        return_value="https://cdn.example/library_600x900.jpg"
    )
    service.get_header_image_url = AsyncMock(
        return_value="https://cdn.example/header.jpg"
    )
    handler.steam_service = service
    return handler, service


@pytest.fixture(autouse=True)
def steam_enabled():
    """Enabled is the default; the disabled-path tests override it."""
    with patch("handler.metadata.steam_handler.STEAM_API_ENABLED", True):
        yield


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("10 Dec, 2020", 1607558400),
        ("Dec 10, 2020", 1607558400),
        ("2020", None),
        ("Q1 2021", None),
        ("", None),
    ],
)
def test_parse_release_date(raw, expected):
    assert _parse_release_date(raw) == expected


def test_extract_metadata_shapes_shared_keys():
    metadata = extract_steam_metadata(CYBERPUNK)

    # Keys shared with the other providers keep their names and shapes.
    assert metadata["genres"] == ["RPG"]
    assert metadata["companies"] == ["CD PROJEKT RED"]
    assert metadata["game_modes"] == ["Single player"]
    assert metadata["total_rating"] == "86"
    assert metadata["first_release_date"] == 1607558400
    # Steam-specific extras.
    assert metadata["developers"] == ["CD PROJEKT RED"]
    assert metadata["publishers"] == ["CD PROJEKT RED"]
    assert metadata["platforms"] == {"windows": True, "mac": True, "linux": False}
    assert metadata["required_age"] == 18
    assert metadata["is_free"] is False


def test_extract_metadata_skips_unreleased_dates():
    details = cast(
        SteamAppDetails,
        {**CYBERPUNK, "release_date": {"coming_soon": True, "date": "Q1 2027"}},
    )
    assert "first_release_date" not in extract_steam_metadata(details)


def test_extract_metadata_dedupes_companies():
    details = cast(
        SteamAppDetails,
        {**CYBERPUNK, "developers": ["Valve"], "publishers": ["Valve", "Sierra"]},
    )
    assert extract_steam_metadata(details)["companies"] == ["Valve", "Sierra"]


@patch("handler.metadata.steam_handler.STEAM_API_ENABLED", False)
async def test_get_rom_returns_empty_when_disabled():
    handler, service = _handler()
    rom = await handler.get_rom("Cyberpunk 2077.zip", "win")

    assert rom == {"steam_id": None}
    service.search_apps.assert_not_awaited()


async def test_get_rom_skips_non_pc_platforms():
    """A retro platform can have no Steam counterpart, so spend no requests."""
    handler, service = _handler()
    rom = await handler.get_rom("Super Mario World.sfc", "snes")

    assert rom == {"steam_id": None}
    service.search_apps.assert_not_awaited()
    service.get_app_details.assert_not_awaited()


async def test_get_rom_matches_by_name():
    handler, service = _handler(
        search_result=[
            {"type": "app", "name": "Cyberpunk 2077", "id": 1091500},
            {"type": "dlc", "name": "Cyberpunk 2077: Phantom Liberty", "id": 2138330},
        ],
        details=CYBERPUNK,
    )

    rom = await handler.get_rom("Cyberpunk 2077 (2020).zip", "win")

    assert rom["steam_id"] == 1091500
    assert rom["name"] == "Cyberpunk 2077"
    assert rom["summary"] == "An open-world, action-adventure RPG."
    assert rom["url_screenshots"] == ["https://cdn.example/f0.jpg"]
    assert rom["steam_metadata"]["genres"] == ["RPG"]
    service.get_app_details.assert_awaited_once_with(1091500)


async def test_get_rom_ignores_non_app_search_hits():
    """Soundtracks and DLC share the search index with games."""
    handler, service = _handler(
        search_result=[
            {"type": "dlc", "name": "Cyberpunk 2077", "id": 2138330},
        ]
    )

    rom = await handler.get_rom("Cyberpunk 2077.zip", "win")

    assert rom == {"steam_id": None}
    service.get_app_details.assert_not_awaited()


async def test_get_rom_rejects_apps_that_are_not_games():
    """The search hit's coarse type does not distinguish a demo or a video."""
    handler, service = _handler(
        search_result=[{"type": "app", "name": "Cyberpunk 2077", "id": 1091500}],
        details=cast(SteamAppDetails, {**CYBERPUNK, "type": "demo"}),
    )

    rom = await handler.get_rom("Cyberpunk 2077.zip", "win")

    assert rom == {"steam_id": None}


@pytest.mark.parametrize(
    ("file_name", "hit_name", "hit_id"),
    [
        ("Red Dead Redemption.zip", "Red Dead Redemption 2", 1174180),
        ("Red Dead Redemption 2.zip", "Red Dead Redemption", 2668510),
        ("Half-Life.zip", "Half-Life 2", 220),
        ("Doom II.zip", "Doom 3", 9050),
    ],
)
async def test_get_rom_does_not_match_another_installment(
    file_name: str, hit_name: str, hit_id: int
):
    handler, service = _handler(
        search_result=[{"type": "app", "name": hit_name, "id": hit_id}]
    )

    rom = await handler.get_rom(file_name, "win")

    assert rom == {"steam_id": None}
    service.get_app_details.assert_not_awaited()


async def test_get_rom_picks_its_own_installment_among_the_hits():
    handler, service = _handler(
        search_result=[
            {"type": "app", "name": "Red Dead Redemption 2", "id": 1174180},
            {"type": "app", "name": "Red Dead Redemption", "id": 2668510},
        ],
        details=cast(
            SteamAppDetails,
            {**CYBERPUNK, "name": "Red Dead Redemption", "steam_appid": 2668510},
        ),
    )

    rom = await handler.get_rom("Red Dead Redemption.zip", "win")

    assert rom["steam_id"] == 2668510


@pytest.mark.parametrize(
    ("title", "numbers"),
    [
        ("Red Dead Redemption", ()),
        ("Red Dead Redemption 2", (2,)),
        ("Final Fantasy VII", (7,)),
        ("Left 4 Dead 2", (4, 2)),
        ("Cyberpunk 2077", ()),
        ("Portal 1", ()),
        ("Mega Man X", ()),
    ],
)
def test_sequel_numbers(title: str, numbers: tuple[int, ...]):
    assert _sequel_numbers(title) == numbers


async def test_get_rom_rejects_weak_name_matches():
    handler, service = _handler(
        search_result=[{"type": "app", "name": "Totally Unrelated Game", "id": 42}]
    )

    rom = await handler.get_rom("Cyberpunk 2077.zip", "win")

    assert rom == {"steam_id": None}
    service.get_app_details.assert_not_awaited()


async def test_get_rom_honours_filename_tag():
    """A pinned id skips search entirely, which is the point of the tag."""
    handler, service = _handler(details=CYBERPUNK)

    rom = await handler.get_rom("Some Ambiguous Name (steam-1091500).zip", "win")

    assert rom["steam_id"] == 1091500
    service.search_apps.assert_not_awaited()
    service.get_app_details.assert_awaited_once_with(1091500)


async def test_get_rom_by_id_missing_app():
    handler, service = _handler(details=None)

    assert await handler.get_rom_by_id(999999999) == {"steam_id": None}


async def test_cover_falls_back_to_the_header_image():
    handler, service = _handler(details=CYBERPUNK)
    service.get_library_capsule_url = AsyncMock(return_value=None)

    rom = await handler.get_rom_by_id(1091500)

    assert rom["url_cover"] == "https://cdn.example/header.jpg"


async def test_heartbeat_reports_reachability():
    handler, service = _handler(details=CYBERPUNK)
    assert await handler.heartbeat() is True
    # Reachability only, so don't pull the whole store page.
    await_args = service.get_app_details.await_args
    assert await_args is not None
    assert await_args.kwargs["filters"] == "basic"

    assert await _handler(details=None)[0].heartbeat() is False


@patch("handler.metadata.steam_handler.STEAM_API_ENABLED", False)
async def test_heartbeat_false_when_disabled():
    assert await _handler(details=CYBERPUNK)[0].heartbeat() is False


async def test_get_matched_roms_by_name_lists_candidates():
    """The picker offers the store hits, not just the best-scoring one."""
    handler, service = _handler(
        search_result=[
            {"type": "app", "name": "Blur", "id": 49800},
            {"type": "app", "name": "Blur Demo", "id": 49801},
            {"type": "dlc", "name": "Blur: Powered Up Pack", "id": 49802},
        ]
    )

    roms = await handler.get_matched_roms_by_name("Blur", "win")

    assert [rom["steam_id"] for rom in roms] == [49800, 49801]
    assert roms[0]["name"] == "Blur"
    assert roms[0]["url_cover"] == "https://cdn.example/library_600x900.jpg"
    # Applying a match refetches the app by ID, so the picker skips the pages.
    service.get_app_details.assert_not_awaited()


async def test_get_matched_roms_by_name_filters_by_operating_system():
    handler, _ = _handler(
        search_result=[
            {
                "type": "app",
                "name": "Windows Only",
                "id": 1,
                "platforms": {"windows": True, "mac": False, "linux": False},
            },
            {
                "type": "app",
                "name": "Also On Mac",
                "id": 2,
                "platforms": {"windows": True, "mac": True, "linux": False},
            },
        ]
    )

    roms = await handler.get_matched_roms_by_name("Game", "mac")

    assert [rom["steam_id"] for rom in roms] == [2]


async def test_get_matched_roms_by_name_caps_the_candidate_list():
    handler, _ = _handler(
        search_result=[
            {"type": "app", "name": f"Game {index}", "id": index}
            for index in range(1, 31)
        ]
    )

    roms = await handler.get_matched_roms_by_name("Game", "win")

    assert len(roms) == STEAM_SEARCH_RESULT_LIMIT


async def test_get_matched_roms_by_name_keeps_covers_optional():
    handler, service = _handler(
        search_result=[{"type": "app", "name": "Blur", "id": 1}]
    )
    service.get_library_capsule_url = AsyncMock(return_value=None)

    roms = await handler.get_matched_roms_by_name("Blur", "win")

    assert roms[0]["url_cover"] == ""


@pytest.mark.parametrize("platform_slug", ["snes", "n64"])
async def test_get_matched_roms_by_name_skips_non_pc_platforms(platform_slug: str):
    handler, service = _handler(
        search_result=[{"type": "app", "name": "Blur", "id": 1}]
    )

    assert await handler.get_matched_roms_by_name("Blur", platform_slug) == []
    service.search_apps.assert_not_awaited()


@patch("handler.metadata.steam_handler.STEAM_API_ENABLED", False)
async def test_get_matched_roms_by_name_returns_empty_when_disabled():
    handler, service = _handler(
        search_result=[{"type": "app", "name": "Blur", "id": 1}]
    )

    assert await handler.get_matched_roms_by_name("Blur", "win") == []
    service.search_apps.assert_not_awaited()


async def test_get_matched_rom_by_id_skips_non_pc_platforms():
    handler, service = _handler(details=CYBERPUNK)

    assert await handler.get_matched_rom_by_id(1091500, "snes") == {"steam_id": None}
    service.get_app_details.assert_not_awaited()


async def test_get_matched_rom_by_id_returns_the_app():
    handler, _ = _handler(details=CYBERPUNK)

    rom = await handler.get_matched_rom_by_id(1091500, "win")

    assert rom["steam_id"] == 1091500
    assert rom["name"] == "Cyberpunk 2077"


async def test_get_matched_roms_by_name_gives_up_on_slow_covers():
    """A CDN that never answers must not hold the picker open."""
    handler, service = _handler(
        search_result=[{"type": "app", "name": "Blur", "id": 1}]
    )

    async def never_answers(app_id: int) -> str:
        await asyncio.sleep(30)
        return "https://cdn.example/never.jpg"

    service.get_library_capsule_url = never_answers

    with patch("handler.metadata.steam_handler.STEAM_COVER_PROBE_TIMEOUT", 0.01):
        roms = await handler.get_matched_roms_by_name("Blur", "win")

    assert [rom["steam_id"] for rom in roms] == [1]
    assert roms[0]["url_cover"] == ""


async def test_get_details_offers_the_capsule_and_the_header_per_hit():
    """The cover picker gets both store assets, portrait first."""
    handler, service = _handler(
        search_result=[
            {"type": "app", "name": "Blur", "id": 49800},
            {"type": "dlc", "name": "Blur: Powered Up Pack", "id": 49802},
        ]
    )

    covers = await handler.get_details("Blur")

    assert [cover["name"] for cover in covers] == ["Blur"]
    resources = covers[0]["resources"]
    assert [(r["url"], r["width"], r["height"]) for r in resources] == [
        ("https://cdn.example/library_600x900.jpg", 600, 900),
        ("https://cdn.example/header.jpg", 460, 215),
    ]
    assert all(r["type"] == "static" and not r["nsfw"] for r in resources)
    service.get_app_details.assert_not_awaited()


async def test_get_details_drops_hits_with_no_artwork():
    handler, service = _handler(
        search_result=[
            {"type": "app", "name": "Blur", "id": 1},
            {"type": "app", "name": "Blur Demo", "id": 2},
        ]
    )
    service.get_library_capsule_url = AsyncMock(
        side_effect=lambda app_id: "https://cdn.example/1.jpg" if app_id == 1 else None
    )
    service.get_header_image_url = AsyncMock(return_value=None)

    covers = await handler.get_details("Blur")

    assert [cover["name"] for cover in covers] == ["Blur"]
    assert [r["url"] for r in covers[0]["resources"]] == ["https://cdn.example/1.jpg"]


async def test_get_details_returns_empty_when_disabled():
    handler, service = _handler(
        search_result=[{"type": "app", "name": "Blur", "id": 1}]
    )

    with patch("handler.metadata.steam_handler.STEAM_API_ENABLED", False):
        assert await handler.get_details("Blur") == []

    service.search_apps.assert_not_awaited()


async def test_get_details_gives_up_on_slow_covers():
    """A CDN that never answers costs the Steam covers, not the dialog."""
    handler, service = _handler(
        search_result=[{"type": "app", "name": "Blur", "id": 1}]
    )

    async def never_answers(app_id: int) -> str:
        await asyncio.sleep(30)
        return "https://cdn.example/never.jpg"

    service.get_library_capsule_url = never_answers
    service.get_header_image_url = never_answers

    with patch("handler.metadata.steam_handler.STEAM_COVER_PROBE_TIMEOUT", 0.01):
        assert await handler.get_details("Blur") == []


PORTAL_SCHEMA: list[SteamSchemaAchievement] = [
    {
        "name": "PORTAL_GET_PORTALGUNS",
        "displayName": "Lab Rat",
        "hidden": 0,
        "description": "Maintain a portal",
        "icon": "https://cdn.example/apps/400/a.jpg",
        "icongray": "https://cdn.example/apps/400/a_gray.jpg",
    },
    {
        "name": "PORTAL_BEAT_GAME",
        "displayName": "Heartbreaker",
        "hidden": 1,
        "icon": "https://cdn.example/apps/400/b.jpg",
        "icongray": "https://cdn.example/apps/400/b_gray.jpg",
    },
]
CYBERPUNK_WITH_ACHIEVEMENTS: SteamAppDetails = {
    **CYBERPUNK,
    "achievements": {"total": 2},
}


def test_extract_steam_achievements_joins_the_global_rates_in_schema_order():
    achievements = extract_steam_achievements(
        PORTAL_SCHEMA,
        [
            {"name": "PORTAL_BEAT_GAME", "percent": "52.1"},
            {"name": "PORTAL_GET_PORTALGUNS", "percent": 80.9},
        ],
    )

    assert achievements == [
        {
            "api_name": "PORTAL_GET_PORTALGUNS",
            "title": "Lab Rat",
            "description": "Maintain a portal",
            "hidden": False,
            "icon_url": "https://cdn.example/apps/400/a.jpg",
            "icon_gray_url": "https://cdn.example/apps/400/a_gray.jpg",
            "icon_file": "a.jpg",
            "icon_gray_file": "a_gray.jpg",
            "global_percent": 80.9,
        },
        {
            "api_name": "PORTAL_BEAT_GAME",
            "title": "Heartbreaker",
            "description": None,
            "hidden": True,
            "icon_url": "https://cdn.example/apps/400/b.jpg",
            "icon_gray_url": "https://cdn.example/apps/400/b_gray.jpg",
            "icon_file": "b.jpg",
            "icon_gray_file": "b_gray.jpg",
            "global_percent": 52.1,
        },
    ]


def test_extract_steam_achievements_has_no_file_for_a_malformed_icon_url():
    schema: list[SteamSchemaAchievement] = [
        {"name": "X", "displayName": "X", "hidden": 0, "icon": "https://["}
    ]

    [achievement] = extract_steam_achievements(schema, [])

    assert achievement["icon_file"] is None
    assert achievement["icon_gray_file"] is None


@pytest.mark.parametrize(
    "rate",
    [
        {"percent": "n/a"},
        {"percent": "NaN"},
        {"percent": "inf"},
        {},
    ],
    ids=["not-a-number", "nan", "infinite", "no-percent"],
)
def test_extract_steam_achievements_tolerates_missing_or_bad_rates(rate):
    achievements = extract_steam_achievements(
        PORTAL_SCHEMA, cast(Any, [{"name": "PORTAL_BEAT_GAME", **rate}])
    )

    assert [a["global_percent"] for a in achievements] == [None, None]


def _web_api(handler: SteamHandler) -> MagicMock:
    web_api = MagicMock()
    web_api.get_schema_achievements = AsyncMock(return_value=PORTAL_SCHEMA)
    web_api.get_global_achievement_percentages = AsyncMock(return_value=[])
    handler.steam_web_api = web_api
    return web_api


async def test_rom_gains_achievements_when_a_key_is_set():
    handler, _ = _handler(details=CYBERPUNK_WITH_ACHIEVEMENTS)
    web_api = _web_api(handler)

    with patch("handler.metadata.steam_handler.STEAM_API_KEY", "secret"):
        rom = await handler.get_rom_by_id(1091500)

    metadata = rom.get("steam_metadata")
    assert metadata is not None
    assert [a["api_name"] for a in metadata.get("achievements", [])] == [
        "PORTAL_GET_PORTALGUNS",
        "PORTAL_BEAT_GAME",
    ]
    web_api.get_schema_achievements.assert_awaited_once_with(1091500)


@pytest.mark.parametrize(
    ("key", "details"),
    [
        (None, CYBERPUNK_WITH_ACHIEVEMENTS),
        ("secret", {**CYBERPUNK, "achievements": {"total": 0}}),
        ("secret", CYBERPUNK),
    ],
    ids=["no-key", "store-lists-none", "store-omits-count"],
)
async def test_rom_skips_the_web_api_without_a_key_or_achievements(key, details):
    handler, _ = _handler(details=details)
    web_api = _web_api(handler)

    with patch("handler.metadata.steam_handler.STEAM_API_KEY", key):
        rom = await handler.get_rom_by_id(1091500)

    assert "achievements" not in rom.get("steam_metadata", {})
    web_api.get_schema_achievements.assert_not_awaited()


async def test_a_search_by_id_skips_the_achievements():
    """Applying the picked match refetches the app, achievements included."""
    handler, _ = _handler(details=CYBERPUNK_WITH_ACHIEVEMENTS)
    web_api = _web_api(handler)

    with patch("handler.metadata.steam_handler.STEAM_API_KEY", "secret"):
        rom = await handler.get_matched_rom_by_id(1091500, "win")

    assert rom["steam_id"] == 1091500
    web_api.get_schema_achievements.assert_not_awaited()


async def test_rom_keeps_the_schema_without_unlock_rates():
    handler, _ = _handler(details=CYBERPUNK_WITH_ACHIEVEMENTS)
    _web_api(handler)

    with patch("handler.metadata.steam_handler.STEAM_API_KEY", "secret"):
        rom = await handler.get_rom_by_id(1091500)

    achievements = rom.get("steam_metadata", {}).get("achievements", [])
    assert [a["global_percent"] for a in achievements] == [None, None]
