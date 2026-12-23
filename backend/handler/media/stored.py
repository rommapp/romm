import os
import stat
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

from config import (
    ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP,
    FRONTEND_RESOURCES_PATH,
)
from config.config_manager import MetadataMediaType
from endpoints.responses.rom import RomMediaSchema
from handler.filesystem import fs_resource_handler
from handler.media.artwork import (
    ROMM_MEDIA_SOURCE,
    library_media,
    pick_artwork,
    provider_metadata,
    rom_file_content_path,
)
from models.rom import Rom, RomFile
from tasks.scheduled.convert_images_to_webp import is_convertible_image_path

# The source of media files next to the rom in the library.
LIBRARY_MEDIA_SOURCE: Final = "library"

# Stats are I/O-bound, and a network mount answers each one slowly.
STAT_WORKERS: Final = 16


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
    # Library and media folder files carry their size and time from the scan;
    # resources are stat'ed.
    size_bytes: int | None = None
    modified_at: datetime | None = None
    # For a file served from an API URL rather than as a resource, its name,
    # which gives the format the URL can't.
    file_name: str | None = None

    @property
    def is_resource(self) -> bool:
        return self.source != LIBRARY_MEDIA_SOURCE and self.file_name is None


def _file_format(name: str) -> str | None:
    return os.path.splitext(name)[1].lstrip(".").lower() or None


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
    ] + [
        MediaCandidate(
            type=override.media_type.value,
            source=ROMM_MEDIA_SOURCE,
            path=override.url,
            shadowed=False,
            size_bytes=override.file_size_bytes,
            modified_at=datetime.fromtimestamp(override.last_modified, tz=timezone.utc),
            file_name=override.file_path,
        )
        for override in rom.media_overrides
    ]


def _provider_candidates(rom: Rom, claimed_paths: set[str]) -> list[MediaCandidate]:
    shown = {pick.path for pick in pick_artwork(rom)}
    candidates: list[MediaCandidate] = []
    for source, metadata in provider_metadata(rom).items():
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
    return [
        MediaCandidate(
            type="video" if is_video else "image",
            source=LIBRARY_MEDIA_SOURCE,
            path=rom_file_content_path(file),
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
        for file, is_video in library_media(files)
    ]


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


def _stat_file(
    relative_path: str, resolve: Callable[[str], Path]
) -> os.stat_result | None:
    try:
        st = os.stat(resolve(relative_path))
    except (OSError, ValueError):
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def _stat(
    relative_path: str, resolve: Callable[[str], Path]
) -> tuple[str, os.stat_result] | None:
    if (st := _stat_file(relative_path, resolve)) is not None:
        return relative_path, st
    if ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP and is_convertible_image_path(
        relative_path
    ):
        webp_path = str(Path(relative_path).with_suffix(".webp"))
        if (st := _stat_file(webp_path, resolve)) is not None:
            return webp_path, st
    return None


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
        format=_file_format(candidate.file_name or candidate.path),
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
                resolved = stats[candidate.path]
                if resolved is None:
                    continue
                actual_path, st = resolved
                candidate = replace(
                    candidate,
                    path=actual_path,
                    size_bytes=st.st_size,
                    modified_at=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc),
                )
            media.append(_to_schema(candidate))
        described[rom_id] = media
    return described
