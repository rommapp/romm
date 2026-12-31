from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import quote

from config import FRONTEND_RESOURCES_PATH
from config.config_manager import MetadataMediaType
from handler.filesystem import fs_resource_handler, fs_rom_handler
from handler.scan.sources import MetadataSource
from handler.scan_handler import MEDIA_PROVIDERS
from models.rom import Rom, RomFile, RomFileCategory, RomMediaOverride
from utils.media_types import is_allowed_image_file, is_allowed_video_file


@dataclass(frozen=True)
class ProviderMedia:
    source: MetadataSource
    type: MetadataMediaType


def _chain(
    *candidates: tuple[MetadataSource, MetadataMediaType]
) -> tuple[ProviderMedia, ...]:
    return tuple(ProviderMedia(source, media_type) for source, media_type in candidates)


_SS, _GL, _LB = MetadataSource.SS, MetadataSource.GAMELIST, MetadataSource.LAUNCHBOX
_GOG = MetadataSource.GOG
_SGDB, _IGDB = MetadataSource.SGDB, MetadataSource.IGDB
_T = MetadataMediaType

# Each artwork slot shows its media folder override, or otherwise its first candidate
# with a recorded path, in this display order.
ARTWORK_SLOTS: Final[dict[str, tuple[ProviderMedia, ...]]] = {
    "title_screen": _chain((_SS, _T.TITLE_SCREEN), (_GL, _T.TITLE_SCREEN)),
    "logo": _chain((_SS, _T.LOGO), (_GOG, _T.LOGO)),
    "marquee": _chain((_SS, _T.MARQUEE), (_GL, _T.MARQUEE)),
    "bezel": _chain((_SS, _T.BEZEL)),
    "fanart": _chain((_SS, _T.FANART), (_GL, _T.FANART)),
    "hero": _chain((_SGDB, _T.HERO), (_IGDB, _T.HERO)),
    "box3d": _chain((_SS, _T.BOX3D), (_GL, _T.BOX3D), (_LB, _T.BOX3D)),
    "box2d": _chain((_SS, _T.BOX2D), (_LB, _T.BOX2D)),
    "box2d_back": _chain(
        (_SS, _T.BOX2D_BACK), (_GL, _T.BOX2D_BACK), (_LB, _T.BOX2D_BACK)
    ),
    "box2d_side": _chain((_SS, _T.BOX2D_SIDE), (_LB, _T.BOX2D_SIDE)),
    "physical": _chain((_SS, _T.PHYSICAL), (_GL, _T.PHYSICAL)),
    "miximage": _chain((_SS, _T.MIXIMAGE), (_GL, _T.MIXIMAGE)),
    "miximage_v2": _chain((_SS, _T.MIXIMAGE_V2), (_GL, _T.MIXIMAGE_V2)),
    # The same fallback as Rom.path_video.
    "video": _chain(
        (_SS, _T.VIDEO), (_SS, _T.VIDEO_NORMALIZED), (_GL, _T.VIDEO), (_LB, _T.VIDEO)
    ),
    "video_normalized": _chain((_SS, _T.VIDEO_NORMALIZED)),
}

# Per-disc art listed after the slot, from these sources only.
EXTRA_DISC_SOURCES: Final[dict[str, tuple[MetadataSource, ...]]] = {
    "physical": (_SS,),
}

VIDEO_TYPES: Final = frozenset({_T.VIDEO, _T.VIDEO_NORMALIZED})

# File categories the details view shows on their own surfaces.
SURFACED_ELSEWHERE: Final = frozenset(
    {RomFileCategory.SCREENSHOT, RomFileCategory.SOUNDTRACK, RomFileCategory.MANUAL}
)


# The source of RomM's own art: the rom's cover, manual, screenshot and
# media folder slots.
ROMM_MEDIA_SOURCE: Final = "romm"


@dataclass(frozen=True)
class ArtworkPick:
    """The file a slot shows: a media folder override, or a resource path a provider recorded."""

    slot: str
    path: str
    source: MetadataSource | Literal["romm"]
    type: MetadataMediaType
    disc: int | None
    override: RomMediaOverride | None = None

    @property
    def is_video(self) -> bool:
        return self.type in VIDEO_TYPES

    def url(self, rom: Rom) -> str:
        """Where the browser fetches the file, versioned so a change is refetched."""
        if self.override is not None:
            return self.override.url
        return f"{FRONTEND_RESOURCES_PATH}/{self.path}?ts={quote(str(rom.updated_at))}"

    def source_file(self) -> Path:
        """The file on disk, for exports that copy it."""
        if self.override is not None:
            return fs_rom_handler.validate_path(self.override.file_path)
        return fs_resource_handler.validate_path(self.path)


def provider_metadata(rom: Rom) -> dict[MetadataSource, dict[str, Any]]:
    """Each provider's metadata dict, in ``MEDIA_PROVIDERS`` priority order."""
    return {
        MetadataSource(source): getattr(rom, column) or {}
        for column, source, _ in MEDIA_PROVIDERS
    }


def pick_artwork(
    rom: Rom, overrides: Iterable[RomMediaOverride] | None = None
) -> list[ArtworkPick]:
    """The artwork the details view shows, in display order.

    A slot shows its media folder override, or otherwise its first candidate with a
    recorded path, whether or not the file is still on disk. A path an earlier
    slot shows is not repeated.

    Args:
        rom: The rom whose artwork is picked.
        overrides: The media folder overrides to show, or all of the rom's when None.
    """
    if overrides is None:
        overrides = rom.media_overrides
    metadata = provider_metadata(rom)
    by_type = {o.media_type.value: o for o in overrides}
    picks: list[ArtworkPick] = []
    seen: set[str] = set()

    def add(pick: ArtworkPick) -> None:
        if pick.path not in seen:
            seen.add(pick.path)
            picks.append(pick)

    for slot, candidates in ARTWORK_SLOTS.items():
        if override := by_type.get(slot):
            add(
                ArtworkPick(
                    slot=slot,
                    path=override.file_path,
                    source=ROMM_MEDIA_SOURCE,
                    type=MetadataMediaType(slot),
                    disc=None,
                    override=override,
                )
            )
            candidates = ()
        for candidate in candidates:
            fields = metadata[candidate.source]
            if path := fields.get(f"{candidate.type.value}_path"):
                add(
                    ArtworkPick(
                        slot=slot,
                        path=path,
                        source=candidate.source,
                        type=candidate.type,
                        disc=fields.get(f"{candidate.type.value}_disc"),
                    )
                )
                break
        for source in EXTRA_DISC_SOURCES.get(slot, ()):
            for extra in metadata[source].get(f"{slot}_extra_discs") or []:
                if extra.get("path") and extra.get("disc"):
                    add(
                        ArtworkPick(
                            slot=f"{slot}_disc{extra['disc']}",
                            path=extra["path"],
                            source=source,
                            type=MetadataMediaType(slot),
                            disc=extra["disc"],
                        )
                    )
    return picks


def resolved_media_urls(rom: Rom) -> dict[str, str]:
    """The URL of the file each artwork slot shows, keyed by slot."""
    return {
        pick.slot: pick.url(rom)
        for pick in pick_artwork(rom)
        if pick.slot in ARTWORK_SLOTS
    }


def resolved_media_files(
    rom: Rom, overrides: Iterable[RomMediaOverride] | None = None
) -> dict[str, Path]:
    """The file on disk each artwork slot shows, keyed by slot, for exports.

    Args:
        rom: The rom whose artwork is resolved.
        overrides: The media folder overrides to use, or all of the rom's when None.
    """
    files: dict[str, Path] = {}
    for pick in pick_artwork(rom, overrides):
        if pick.slot not in ARTWORK_SLOTS:
            continue
        try:
            files[pick.slot] = pick.source_file()
        except ValueError:
            continue
    return files


def box_front_file(
    rom: Rom, overrides: Iterable[RomMediaOverride] | None = None
) -> Path | None:
    """The box front exports carry: a media folder override, or otherwise the rom's cover.

    Args:
        rom: The rom whose box front is resolved.
        overrides: The media folder overrides to use, or all of the rom's when None.
    """
    for override in rom.media_overrides if overrides is None else overrides:
        if override.media_type == MetadataMediaType.BOX2D:
            return fs_rom_handler.validate_path(override.file_path)
    if rom.path_cover_l:
        return fs_resource_handler.validate_path(rom.path_cover_l)
    return None


def rom_file_content_path(file: RomFile) -> str:
    return f"/api/roms/{file.id}/files/content/{quote(file.file_name)}"


def library_media(files: Iterable[RomFile]) -> list[tuple[RomFile, bool]]:
    """Top-level images and videos beside the rom, each with whether it's a video.

    Nested files belong to the game's own data, such as a Wii U dump's cutscenes.
    """
    media: list[tuple[RomFile, bool]] = []
    for file in files:
        if not file.is_top_level or file.missing_from_fs:
            continue
        if is_allowed_image_file(file.file_name):
            media.append((file, False))
        elif is_allowed_video_file(file.file_name):
            media.append((file, True))
    return media
