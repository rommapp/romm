from collections.abc import Sequence

from models.assets import Save
from models.rom import Rom, RomMediaOverride


def continue_playing_screenshot(
    rom: Rom,
    latest_save: Save | None,
    overrides: Sequence[RomMediaOverride] | None = None,
) -> str | None:
    """The "where you left off" image for a rom, in priority order: the latest
    save's screenshot, then the title screen, then the first gameplay
    screenshot. None lets the frontend fall back to cover art. Shared by the
    continue-playing rail and the live-activity board."""
    if latest_save is not None and latest_save.screenshot is not None:
        return latest_save.screenshot.download_path

    from handler.media.artwork import resolved_media_urls

    if title_screen := resolved_media_urls(rom, overrides).get("title_screen"):
        return title_screen

    if rom.merged_screenshots:
        return rom.merged_screenshots[0]

    return None
