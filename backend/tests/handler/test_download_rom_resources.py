import asyncio
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tests.concurrency_stubs import InFlight

from handler.metadata.arcadedb_handler import (
    ARCADEDB_MEDIA_PENDING_KEY,
    is_media_pending,
    mark_media_pending,
)
from handler.redis_handler import async_cache
from handler.scan.sources import MetadataSource
from handler.scan_handler import download_rom_resources
from models.rom import Rom


def _rom() -> Rom:
    return Rom(
        id=7,
        url_cover="http://x/cover.png",
        url_manual="http://x/manual.pdf",
        url_screenshots=["http://x/ss.jpg"],
        ss_metadata={"fanart_path": "roms/1/7/fanart/fanart.png"},
        gamelist_metadata={"video_path": "roms/1/7/video/video.mp4"},
        launchbox_metadata=None,
        ra_metadata={
            "achievements": [
                {
                    "badge_url": "http://x/1.png",
                    "badge_path": "roms/1/7/badges/1.png",
                    "badge_url_lock": "http://x/1_lock.png",
                    "badge_path_lock": "roms/1/7/badges/1_lock.png",
                }
            ]
        },
    )


@pytest.fixture
def resources() -> Iterator[SimpleNamespace]:
    """Stub every download, so each test overrides only the ones it checks."""
    downloads = {
        "get_cover": AsyncMock(return_value=(None, None)),
        "get_manual": AsyncMock(return_value=None),
        "get_rom_screenshots": AsyncMock(return_value=[]),
        "store_metadata_media": AsyncMock(return_value=False),
        "remove_stale_media": AsyncMock(return_value=None),
        "remove_screenshots_past": AsyncMock(return_value=None),
        "store_ra_badge": AsyncMock(return_value=None),
    }
    with (
        patch("handler.scan_handler.get_preferred_media_types", return_value=[]),
        patch("handler.scan_handler.db_rom_handler.update_rom") as update_rom,
        patch.multiple("handler.scan_handler.fs_resource_handler", **downloads),
    ):
        yield SimpleNamespace(update_rom=update_rom, **downloads)


async def _download(rom: Rom, metadata_sources: list[str]) -> None:
    await download_rom_resources(
        added_rom=rom,
        previous_url_cover=None,
        previous_url_manual=None,
        previous_url_screenshots=None,
        metadata_sources=metadata_sources,
    )


@pytest.mark.asyncio
async def test_downloads_every_file_of_a_rom_together(resources: SimpleNamespace):
    tracker = InFlight()
    resources.get_cover.side_effect = tracker.returning(("small.png", "big.png"))
    resources.get_manual.side_effect = tracker.returning("manual.pdf")
    resources.get_rom_screenshots.side_effect = tracker.returning(["0.jpg"])
    resources.store_metadata_media.side_effect = tracker.returning(False)
    resources.store_ra_badge.side_effect = tracker.returning(None)

    await _download(
        _rom(), [MetadataSource.SS, MetadataSource.GAMELIST, MetadataSource.RA]
    )

    # Cover, manual, screenshots, one provider dict at a time and two badges.
    assert tracker.peak == 6
    resources.update_rom.assert_called_once_with(
        7,
        {
            "path_cover_s": "small.png",
            "path_cover_l": "big.png",
            "path_screenshots": ["0.jpg"],
            "path_manual": "manual.pdf",
        },
    )


@pytest.mark.asyncio
async def test_provider_media_dicts_take_turns_in_priority_order(
    resources: SimpleNamespace,
):
    rom = _rom()
    rom.launchbox_metadata = {"video_path": "roms/1/7/video/video.mp4"}
    tracker = InFlight()
    order: list[dict[str, Any]] = []

    async def store_metadata_media(metadata: dict[str, Any], *_args: Any) -> bool:
        await tracker.hold()
        order.append(metadata)
        return False

    resources.store_metadata_media.side_effect = store_metadata_media

    await _download(
        rom, [MetadataSource.SS, MetadataSource.GAMELIST, MetadataSource.LAUNCHBOX]
    )

    assert tracker.peak == 1
    assert order == [rom.ss_metadata, rom.gamelist_metadata, rom.launchbox_metadata]


@pytest.mark.asyncio
async def test_stale_media_is_compared_across_providers_before_any_stores(
    resources: SimpleNamespace,
):
    rom = _rom()
    previous_ss = {"fanart_path": "roms/1/7/fanart/fanart.png", "fanart_url": "old"}
    calls: list[str] = []

    async def remove_stale_media(*_args: Any) -> None:
        calls.append("remove")

    async def store_metadata_media(*_args: Any) -> bool:
        calls.append("store")
        return False

    resources.remove_stale_media.side_effect = remove_stale_media
    resources.store_metadata_media.side_effect = store_metadata_media

    await download_rom_resources(
        added_rom=rom,
        previous_url_cover=None,
        previous_url_manual=None,
        previous_url_screenshots=None,
        metadata_sources=[MetadataSource.SS, MetadataSource.GAMELIST],
        previous_media={"ss_metadata": previous_ss},
    )

    resources.remove_stale_media.assert_awaited_once_with(
        [previous_ss, None, None],
        [rom.ss_metadata, rom.gamelist_metadata, rom.launchbox_metadata],
        [[], [], ()],
    )
    assert calls == ["remove", "store", "store"]


@pytest.mark.asyncio
async def test_a_provider_outside_the_scan_still_counts_toward_stale_media(
    resources: SimpleNamespace,
):
    # Gamelist isn't rescanned, but its files still sit in paths it shares.
    rom = _rom()
    previous = {
        "ss_metadata": rom.ss_metadata,
        "gamelist_metadata": rom.gamelist_metadata,
    }

    await download_rom_resources(
        added_rom=rom,
        previous_url_cover=None,
        previous_url_manual=None,
        previous_url_screenshots=None,
        metadata_sources=[MetadataSource.SS],
        previous_media=previous,
    )

    current = resources.remove_stale_media.await_args
    assert current is not None
    assert current.args[1] == [rom.ss_metadata, rom.gamelist_metadata, None]
    # Its claims count, but it fetches nothing again.
    assert current.args[2] == [[], (), ()]


@pytest.mark.asyncio
async def test_a_new_rom_has_no_stale_media(resources: SimpleNamespace):
    await _download(_rom(), [MetadataSource.SS])

    resources.remove_stale_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_screenshots_past_the_list_go_after_the_paths_are_saved(
    resources: SimpleNamespace,
):
    rom = _rom()
    rom.url_screenshots = ["http://x/a.jpg"]
    calls: list[str] = []
    resources.update_rom.side_effect = lambda *_args: calls.append("save")
    resources.remove_screenshots_past.side_effect = lambda *_args: calls.append("prune")

    await _download(rom, [])

    resources.remove_screenshots_past.assert_awaited_once_with(rom, 1)
    assert calls == ["save", "prune"]


@pytest.mark.asyncio
async def test_screenshots_stay_when_the_paths_are_not_saved(
    resources: SimpleNamespace,
):
    rom = _rom()
    rom.url_screenshots = ["http://x/a.jpg"]
    resources.get_cover.side_effect = OSError("cover")

    with pytest.raises(OSError):
        await _download(rom, [])

    resources.remove_screenshots_past.assert_not_awaited()


@pytest.mark.parametrize(
    "previous, expected",
    [
        (["http://x/a.jpg", "http://x/b.jpg"], False),
        (["http://x/b.jpg", "http://x/a.jpg"], True),
        (["http://x/a.jpg"], True),
    ],
    ids=["unchanged", "reordered", "added"],
)
@pytest.mark.asyncio
async def test_screenshots_are_redownloaded_when_their_order_changes(
    resources: SimpleNamespace, previous: list[str], expected: bool
):
    rom = _rom()
    rom.url_screenshots = ["http://x/a.jpg", "http://x/b.jpg"]

    await download_rom_resources(
        added_rom=rom,
        previous_url_cover=rom.url_cover,
        previous_url_manual=rom.url_manual,
        previous_url_screenshots=previous,
        metadata_sources=[],
    )

    screenshot_call = resources.get_rom_screenshots.await_args
    assert screenshot_call is not None
    assert screenshot_call.kwargs["overwrite"] is expected


@pytest.mark.asyncio
async def test_writes_back_only_the_provider_media_that_changed(
    resources: SimpleNamespace,
):
    rom = _rom()
    resources.store_metadata_media.side_effect = (
        lambda metadata, *_args: metadata is rom.gamelist_metadata
    )

    await _download(rom, [MetadataSource.SS, MetadataSource.GAMELIST])

    written = resources.update_rom.call_args.args[1]
    assert written["gamelist_metadata"] is rom.gamelist_metadata
    assert "ss_metadata" not in written


@pytest.mark.asyncio
async def test_a_failed_download_leaves_none_running(resources: SimpleNamespace):
    finished = MagicMock()

    async def manual(*_args: Any, **_kwargs: Any) -> None:
        await asyncio.sleep(0.01)
        finished()

    resources.get_cover.side_effect = ValueError("bad cover url")
    resources.get_manual.side_effect = manual

    with pytest.raises(ValueError):
        await _download(_rom(), [MetadataSource.SS])

    finished.assert_called_once()
    resources.update_rom.assert_not_called()


@pytest.mark.asyncio
async def test_a_failed_provider_download_still_saves_the_paths_that_landed(
    resources: SimpleNamespace,
):
    resources.get_cover.return_value = ("small.png", "big.png")
    resources.store_ra_badge.side_effect = OSError("disk full")

    with pytest.raises(OSError):
        await _download(_rom(), [MetadataSource.RA])

    written = resources.update_rom.call_args.args[1]
    assert written["path_cover_l"] == "big.png"


@pytest.mark.asyncio
async def test_a_failed_badge_download_still_saves_changed_provider_media(
    resources: SimpleNamespace,
):
    rom = _rom()
    resources.store_metadata_media.side_effect = (
        lambda metadata, *_args: metadata is rom.gamelist_metadata
    )
    resources.store_ra_badge.side_effect = OSError("disk full")

    with pytest.raises(OSError):
        await _download(rom, [MetadataSource.GAMELIST, MetadataSource.RA])

    written = resources.update_rom.call_args.args[1]
    assert written["gamelist_metadata"] is rom.gamelist_metadata


ARCADEDB_FLYER = "https://adb.arcadeitalia.net/?mame=sf2ce&type=flyer"


def _arcade_rom() -> Rom:
    return Rom(
        id=8,
        url_cover=ARCADEDB_FLYER,
        url_screenshots=["https://adb.arcadeitalia.net/?mame=sf2ce&type=ingame"],
    )


@pytest.fixture
async def pending() -> AsyncIterator[None]:
    await async_cache.delete(ARCADEDB_MEDIA_PENDING_KEY)
    yield
    await async_cache.delete(ARCADEDB_MEDIA_PENDING_KEY)


@pytest.mark.asyncio
async def test_marks_arcadedb_artwork_skipped_while_paused(
    resources: SimpleNamespace, pending: None
):
    with patch("handler.scan_handler.arcadedb_is_paused", return_value=True):
        await _download(_arcade_rom(), [])

    assert await is_media_pending(8)


@pytest.mark.asyncio
async def test_does_not_mark_artwork_that_failed_outside_a_pause(
    resources: SimpleNamespace, pending: None
):
    with patch("handler.scan_handler.arcadedb_is_paused", return_value=False):
        await _download(_arcade_rom(), [])

    assert not await is_media_pending(8)


@pytest.mark.asyncio
async def test_clears_the_mark_once_the_artwork_lands(
    resources: SimpleNamespace, pending: None
):
    await mark_media_pending(8)
    resources.get_cover.return_value = ("small.png", "big.png")
    resources.get_rom_screenshots.return_value = ["0.jpg"]

    with patch("handler.scan_handler.arcadedb_is_paused", return_value=True):
        await _download(_arcade_rom(), [])

    assert not await is_media_pending(8)
