from unittest.mock import AsyncMock, patch

import pytest

from handler.metadata.rawg_handler import RAWGHandler, extract_metadata_from_rawg_rom


@pytest.fixture
def rawg_handler() -> RAWGHandler:
    return RAWGHandler()


def test_is_disabled_without_a_key(rawg_handler: RAWGHandler) -> None:
    with patch("handler.metadata.rawg_handler.RAWG_API_KEY", None):
        assert rawg_handler.is_enabled() is False

    with patch("handler.metadata.rawg_handler.RAWG_API_KEY", "some-key"):
        assert rawg_handler.is_enabled() is True


@pytest.mark.asyncio
async def test_get_rom_returns_a_fallback_when_disabled(
    rawg_handler: RAWGHandler,
) -> None:
    with patch("handler.metadata.rawg_handler.RAWG_API_KEY", None):
        rom = await rawg_handler.get_rom("Chrono Trigger (USA).sfc", "snes")

    assert rom["rawg_id"] is None


@pytest.mark.asyncio
async def test_get_rom_returns_a_fallback_without_a_platform(
    rawg_handler: RAWGHandler,
) -> None:
    """An unmapped platform must not widen into a search across every platform."""
    with patch("handler.metadata.rawg_handler.RAWG_API_KEY", "some-key"):
        rom = await rawg_handler.get_rom("Chrono Trigger (USA).sfc", "")

    assert rom["rawg_id"] is None


@pytest.mark.parametrize(
    ("slug", "expected"),
    [("snes", "snes"), ("psx", "playstation1"), ("SNES", "snes")],
)
def test_get_platform_maps_known_slugs(
    rawg_handler: RAWGHandler, slug: str, expected: str
) -> None:
    assert rawg_handler.get_platform(slug)["rawg_slug"] == expected


def test_get_platform_returns_none_for_an_unmapped_slug(
    rawg_handler: RAWGHandler,
) -> None:
    platform = rawg_handler.get_platform("neo-geo-pocket-color")

    assert platform["rawg_slug"] is None
    assert platform["slug"] == "neo-geo-pocket-color"


@pytest.mark.parametrize(
    ("fs_name", "expected"),
    [
        ("Game (rawg-12345).sfc", 12345),
        ("Game (RAWG-99).sfc", 99),
        ("Game (USA).sfc", None),
    ],
)
def test_extract_rawg_id_from_filename(
    rawg_handler: RAWGHandler, fs_name: str, expected: int | None
) -> None:
    assert rawg_handler.extract_rawg_id_from_filename(fs_name) == expected


def test_extract_metadata_handles_a_sparse_response() -> None:
    """RAWG omits fields freely: `esrb_rating` is null for most retro titles."""
    metadata = extract_metadata_from_rawg_rom(
        {"rating": 4.5, "genres": [{"name": "RPG"}], "esrb_rating": None}
    )

    assert metadata["rawg_score"] == "4.5"
    assert metadata["genres"] == ["RPG"]
    assert metadata["esrb_rating"] == ""
    assert metadata["developers"] == []
    assert metadata["publishers"] == []


def test_extract_metadata_of_an_empty_response() -> None:
    metadata = extract_metadata_from_rawg_rom({})

    assert metadata["genres"] == []
    assert metadata["first_release_date"] is None


def test_extract_metadata_reads_the_release_date():
    metadata = extract_metadata_from_rawg_rom({"released": "1995-03-11"})

    assert metadata["first_release_date"] == 794880000


@pytest.mark.asyncio
async def test_get_rom_searches_without_tags_and_keeps_the_screenshots(rawg_handler):
    search = {
        "results": [
            {
                "id": 1,
                "name": "Chrono Trigger",
                "short_screenshots": [{"image": "https://media.rawg.io/a.jpg"}],
            }
        ]
    }
    detail = {"id": 1, "name": "Chrono Trigger", "description_raw": "Time travel."}
    platforms = {"results": [{"id": 79, "slug": "snes"}], "next": None}
    request = AsyncMock(side_effect=[platforms, search, detail])

    with (
        patch("handler.metadata.rawg_handler.RAWG_API_KEY", "some-key"),
        patch.object(rawg_handler, "_request", request),
    ):
        rom = await rawg_handler.get_rom("Chrono Trigger (USA).sfc", "snes")

    search_params = request.await_args_list[1].args[1]
    assert search_params["search"] == "chrono trigger"
    assert search_params["platforms"] == 79
    assert rom["rawg_id"] == 1
    assert rom["url_screenshots"] == ["https://media.rawg.io/a.jpg"]


def test_extract_metadata_of_a_null_rating() -> None:
    assert extract_metadata_from_rawg_rom({"rating": None})["rawg_score"] == ""


@pytest.mark.asyncio
async def test_platform_id_reads_every_page_once(rawg_handler: RAWGHandler) -> None:
    pages = [
        {"results": [{"id": 4, "slug": "pc"}], "next": "page-2"},
        {"results": [{"id": 79, "slug": "snes"}], "next": None},
    ]
    request = AsyncMock(side_effect=pages)

    with patch.object(rawg_handler, "_request", request):
        assert await rawg_handler._platform_id("snes") == 79
        assert await rawg_handler._platform_id("pc") == 4
        assert await rawg_handler._platform_id("unknown") is None

    assert request.await_count == 2


@pytest.mark.asyncio
async def test_get_rom_skips_the_search_when_the_platform_list_fails(
    rawg_handler: RAWGHandler,
) -> None:
    """An unfiltered search would match across every platform, so it never runs."""
    request = AsyncMock(return_value={})

    with (
        patch("handler.metadata.rawg_handler.RAWG_API_KEY", "some-key"),
        patch.object(rawg_handler, "_request", request),
    ):
        rom = await rawg_handler.get_rom("Chrono Trigger (USA).sfc", "snes")

    assert rom["rawg_id"] is None
    assert request.await_count == 1
    assert rawg_handler._platform_ids is None
