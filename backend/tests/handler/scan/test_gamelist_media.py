import pytest
from tests.factories import make_rom

from handler.metadata.gamelist_handler import GamelistRom
from handler.scan.lookups import drop_media_of_other_roms
from models.platform import Platform
from models.rom import Rom


@pytest.fixture
def folder_rom(platform: Platform) -> Rom:
    return make_rom(platform, "Mine", fs_extension="")


def _entry(rom: Rom, target: str) -> GamelistRom:
    url = f"file://{rom.fs_path}/{target}"
    return GamelistRom(
        gamelist_id="1",
        url_cover=url,
        url_manual=url,
        url_screenshots=[url],
        gamelist_metadata={  # type: ignore[typeddict-item]
            "video_url": url,
            "video_path": "roms/1/1/video/video.mp4",
            "genres": ["Action"],
        },
    )


@pytest.mark.parametrize("target", ["Other/scan.pdf", "Other/a/b.png", "solo.png"])
def test_drops_media_held_by_another_rom(
    platform: Platform, folder_rom: Rom, target: str
):
    make_rom(platform, "Other", fs_extension="")
    make_rom(platform, "solo", fs_extension="png")
    entry = _entry(folder_rom, target)

    drop_media_of_other_roms(entry, folder_rom)

    assert entry == {
        "gamelist_id": "1",
        "url_cover": "",
        "url_manual": "",
        "url_screenshots": [],
        "gamelist_metadata": {"video_url": None, "genres": ["Action"]},
    }


@pytest.mark.parametrize("target", ["Mine/manual.pdf", "media/images/mine.png"])
def test_keeps_its_own_and_shared_media(
    platform: Platform, folder_rom: Rom, target: str
):
    make_rom(platform, "Other", fs_extension="")
    entry = _entry(folder_rom, target)

    drop_media_of_other_roms(entry, folder_rom)

    assert entry == _entry(folder_rom, target)


def test_keeps_media_in_a_folder_that_is_no_longer_a_rom(
    platform: Platform, folder_rom: Rom
):
    """Excluding a scraper's folder leaves its row behind as missing."""
    make_rom(platform, "artwork", fs_extension="", missing_from_fs=True)
    entry = _entry(folder_rom, "artwork/mine.png")

    drop_media_of_other_roms(entry, folder_rom)

    assert entry == _entry(folder_rom, "artwork/mine.png")
