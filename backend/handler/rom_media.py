import json
import os
import stat
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

from config import FRONTEND_RESOURCES_PATH
from config.config_manager import MetadataMediaType
from endpoints.responses.rom import RomMediaSchema
from handler.filesystem import fs_resource_handler
from handler.scan.sources import MetadataSource
from handler.scan_handler import MEDIA_PROVIDERS
from models.rom import Rom, RomFile
from utils.media_types import is_allowed_image_file, is_allowed_video_file

# Sources beside the metadata providers: the rom's own cover, manual and
# screenshot slots, and media files sitting next to the rom in the library.
ROMM_MEDIA_SOURCE: Final = "romm"
LIBRARY_MEDIA_SOURCE: Final = "library"

# Stats are I/O-bound, and a network mount answers each one slowly.
STAT_WORKERS: Final = 16

ARTWORK_PRECEDENCE_PATH: Final = (
    Path(__file__).parent / "fixtures" / "artwork_precedence.json"
)


@dataclass(frozen=True)
class ProviderMedia:
    source: MetadataSource
    type: MetadataMediaType


def _load_artwork_precedence() -> tuple[
    dict[str, tuple[ProviderMedia, ...]],
    dict[MetadataMediaType, tuple[MetadataSource, ...]],
]:
    # Shared with the v2 frontend tests, which check resolveRomArtwork against it.
    with ARTWORK_PRECEDENCE_PATH.open() as f:
        data = json.load(f)
    slots = {
        slot: tuple(
            ProviderMedia(MetadataSource(c["source"]), MetadataMediaType(c["type"]))
            for c in candidates
        )
        for slot, candidates in data["slots"].items()
    }
    extra_discs = {
        MetadataMediaType(media_type): tuple(MetadataSource(s) for s in sources)
        for media_type, sources in data["extra_discs"].items()
    }
    return slots, extra_discs


# Each artwork slot shows the first candidate with a recorded path.
ARTWORK_SLOTS, EXTRA_DISC_SOURCES = _load_artwork_precedence()


@dataclass(frozen=True)
class MediaCandidate:
    """A media file a rom records, before its size is read from disk."""

    type: str
    source: str
    path: str
    shadowed: bool
    disc: int | None = None
    index: int | None = None
    file_id: int | None = None
    md5: str | None = None
    # Library files carry their size and time from the scan; resources are stat'ed.
    size_bytes: int | None = None
    modified_at: datetime | None = None

    @property
    def is_resource(self) -> bool:
        return self.source != LIBRARY_MEDIA_SOURCE


def _file_format(name: str) -> str | None:
    return os.path.splitext(name)[1].lstrip(".").lower() or None


def _provider_metadata(rom: Rom) -> dict[str, dict[str, Any]]:
    return {source: getattr(rom, column) or {} for column, source, _ in MEDIA_PROVIDERS}


def shown_resource_paths(rom: Rom) -> set[str]:
    """The provider media paths RomM's artwork views show for a rom.

    A slot shows its first candidate with a recorded path, whether or not the
    file is still on disk, which is what the v2 artwork gallery does.
    """
    metadata = _provider_metadata(rom)
    shown: set[str] = set()
    for candidates in ARTWORK_SLOTS.values():
        for candidate in candidates:
            if path := metadata[candidate.source].get(f"{candidate.type.value}_path"):
                shown.add(path)
                break
    for media_type, sources in EXTRA_DISC_SOURCES.items():
        for source in sources:
            shown.update(
                disc["path"]
                for disc in metadata[source].get(f"{media_type.value}_extra_discs")
                or []
                if disc.get("path")
            )
    return shown


def _romm_candidates(rom: Rom) -> list[MediaCandidate]:
    slots: list[tuple[str, str | None, int | None]] = [
        ("cover_large", rom.path_cover_l, None),
        ("cover_small", rom.path_cover_s, None),
        (MetadataMediaType.MANUAL.value, rom.path_manual, None),
    ]
    slots += [
        (MetadataMediaType.SCREENSHOT.value, path, i)
        for i, path in enumerate(rom.path_screenshots or [])
    ]
    return [
        MediaCandidate(
            type=media_type,
            source=ROMM_MEDIA_SOURCE,
            path=path,
            shadowed=False,
            index=index,
        )
        for media_type, path, index in slots
        if path
    ]


def _provider_candidates(rom: Rom, claimed_paths: set[str]) -> list[MediaCandidate]:
    shown = shown_resource_paths(rom)
    candidates: list[MediaCandidate] = []
    for source, metadata in _provider_metadata(rom).items():
        for media in fs_resource_handler.recorded_media(metadata, MetadataMediaType):
            # A shared path holds the file of the first source recording it.
            if media.path in claimed_paths:
                continue
            claimed_paths.add(media.path)
            is_main = media.owner is metadata
            candidates.append(
                MediaCandidate(
                    type=media.media_type.value,
                    source=source,
                    path=media.path,
                    shadowed=media.path not in shown,
                    disc=(
                        metadata.get(f"{media.media_type.value}_disc")
                        if is_main
                        else media.owner.get("disc")
                    ),
                )
            )
    return candidates


def _library_candidates(files: Iterable[RomFile]) -> list[MediaCandidate]:
    candidates: list[MediaCandidate] = []
    for file in files:
        if not file.is_top_level or file.missing_from_fs:
            continue
        if is_allowed_image_file(file.file_name):
            media_type = "image"
        elif is_allowed_video_file(file.file_name):
            media_type = "video"
        else:
            continue
        candidates.append(
            MediaCandidate(
                type=media_type,
                source=LIBRARY_MEDIA_SOURCE,
                path=f"/api/roms/{file.id}/files/content/{quote(file.file_name)}",
                shadowed=False,
                file_id=file.id,
                md5=file.md5_hash,
                size_bytes=file.file_size_bytes,
                modified_at=(
                    datetime.fromtimestamp(file.last_modified, tz=timezone.utc)
                    if file.last_modified is not None
                    else None
                ),
            )
        )
    return candidates


def rom_media_candidates(rom: Rom, files: Iterable[RomFile]) -> list[MediaCandidate]:
    """Every media file a rom records, with no disk access.

    Args:
        rom: The rom, holding its cover, manual, screenshot and provider paths.
        files: The rom's files; top-level images and videos count as media.

    Returns:
        The rom's own slots, then each provider's files in ``MEDIA_PROVIDERS``
        order, then library files. A path two sources share is listed once.
    """
    romm = _romm_candidates(rom)
    claimed_paths = {c.path for c in romm}
    return [
        *romm,
        *_provider_candidates(rom, claimed_paths),
        *_library_candidates(files),
    ]


def _stat(relative_path: str, resolve: Callable[[str], Path]) -> os.stat_result | None:
    try:
        st = os.stat(resolve(relative_path))
    except (OSError, ValueError):
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def _to_schema(candidate: MediaCandidate) -> RomMediaSchema:
    path = (
        f"{FRONTEND_RESOURCES_PATH}/{candidate.path}"
        if candidate.is_resource
        else candidate.path
    )
    return RomMediaSchema(
        type=candidate.type,
        source=candidate.source,
        path=path,
        size_bytes=candidate.size_bytes or 0,
        format=_file_format(candidate.path),
        modified_at=candidate.modified_at,
        disc=candidate.disc,
        index=candidate.index,
        file_id=candidate.file_id,
        md5=candidate.md5,
        shadowed=candidate.shadowed,
    )


def describe_media(
    candidates_by_rom: Mapping[int, Sequence[MediaCandidate]],
    resolve: Callable[[str], Path],
) -> dict[int, list[RomMediaSchema]]:
    """Read the size and time of each resource from disk, in parallel.

    Args:
        candidates_by_rom: The candidates to describe, keyed by rom id.
        resolve: A ``lexical_path_validator``, shared across the request.

    Returns:
        The described media per rom, in candidate order; a resource whose
        file is gone is left out.
    """
    resource_paths = list(
        dict.fromkeys(
            c.path
            for candidates in candidates_by_rom.values()
            for c in candidates
            if c.is_resource
        )
    )
    with ThreadPoolExecutor(max_workers=STAT_WORKERS) as pool:
        stats = dict(
            zip(
                resource_paths,
                pool.map(lambda p: _stat(p, resolve), resource_paths),
                strict=True,
            )
        )

    described: dict[int, list[RomMediaSchema]] = {}
    for rom_id, candidates in candidates_by_rom.items():
        media: list[RomMediaSchema] = []
        for candidate in candidates:
            if candidate.is_resource:
                st = stats[candidate.path]
                if st is None:
                    continue
                candidate = replace(
                    candidate,
                    size_bytes=st.st_size,
                    modified_at=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc),
                )
            media.append(_to_schema(candidate))
        described[rom_id] = media
    return described
