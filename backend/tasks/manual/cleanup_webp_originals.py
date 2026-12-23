"""Manual task to remove original raster images that already have a valid WebP sibling."""

import asyncio
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import ClassVar, cast

from PIL import Image, ImageSequence
from rq.timeouts import JobTimeoutException

from config import RESOURCES_BASE_PATH
from endpoints.responses import WebpOriginalsCleanupStats
from logger.logger import log
from tasks.registry import CLEANUP_WEBP_ORIGINALS_SPEC
from tasks.scheduled.convert_images_to_webp import (
    CONVERTIBLE_RESOURCE_ROOTS,
    is_convertible_image_path,
)
from tasks.tasks import JobMetaStats, Task
from utils.filesystem import TEMP_FILE_PREFIX
from utils.images import IMAGE_DECODE_ERRORS

META_FLUSH_EVERY = 100


def _is_valid_webp(webp_path: Path) -> bool:
    """Whether `webp_path` is a non-empty, decodable WebP image."""
    try:
        if (
            webp_path.is_symlink()
            or not webp_path.is_file()
            or webp_path.stat().st_size == 0
        ):
            return False
        with Image.open(webp_path) as img:
            if img.format != "WEBP":
                return False
            # Pillow's verify() is a no-op for WebP; load every frame for animations.
            if getattr(img, "n_frames", 1) > 1:
                for frame in ImageSequence.Iterator(img):
                    frame.load()
            else:
                img.load()
        return True
    except IMAGE_DECODE_ERRORS:
        return False


@dataclass
class CleanupWebpOriginalsStats(JobMetaStats):
    """Statistics for WebP original image cleanup operations."""

    meta_key: ClassVar[str] = "cleanup_stats"

    deleted: int = 0
    skipped: int = 0
    errors: int = 0
    total: int = 0
    bytes_freed: int = 0

    def to_dict(self) -> WebpOriginalsCleanupStats:
        return cast(WebpOriginalsCleanupStats, asdict(self))


class CleanupWebpOriginalsTask(Task):
    """Task to delete original raster images that have a verified WebP sibling."""

    def __init__(self) -> None:
        super().__init__(CLEANUP_WEBP_ORIGINALS_SPEC)
        self.resources_path = Path(RESOURCES_BASE_PATH)

    def _find_candidates(self) -> list[Path]:
        """Find original raster images under artwork trees that have a `.webp` sibling."""
        if not self.resources_path.exists():
            log.warning(f"Resources path does not exist: {self.resources_path}")
            return []

        candidates = [
            p
            for root_name in CONVERTIBLE_RESOURCE_ROOTS
            if (root := self.resources_path / root_name).is_dir()
            and not root.is_symlink()
            for p in root.rglob("*")
            if not p.name.startswith(TEMP_FILE_PREFIX)
            and is_convertible_image_path(p)
            and not p.is_symlink()
            and p.is_file()
            and not (webp := p.with_suffix(".webp")).is_symlink()
            and webp.is_file()
        ]
        return sorted(candidates)

    async def run(self) -> WebpOriginalsCleanupStats:
        """Delete original images whose `.webp` sibling verifies cleanly."""
        log.info(f"Starting {self.spec.title} task")

        stats = CleanupWebpOriginalsStats()
        candidates = self._find_candidates()
        total = len(candidates)

        if total == 0:
            stats.update(total=0)
            log.info("No converted original images found to clean up")
            return stats.to_dict()

        log.info(f"Found {total} converted original image(s) to check")
        stats.update(total=total)

        try:
            for i, image_path in enumerate(candidates, 1):
                webp_path = image_path.with_suffix(".webp")
                try:
                    if not _is_valid_webp(webp_path):
                        log.warning(
                            f"Skipping {image_path}: WebP sibling {webp_path} is invalid"
                        )
                        stats.skipped += 1
                    else:
                        orig_stat = image_path.lstat()
                        webp_stat = webp_path.lstat()
                        if orig_stat.st_mtime_ns > webp_stat.st_mtime_ns:
                            log.warning(
                                f"Skipping {image_path}: newer than WebP sibling {webp_path}"
                            )
                            stats.skipped += 1
                        else:
                            image_path.unlink()
                            stats.deleted += 1
                            stats.bytes_freed += orig_stat.st_size
                except JobTimeoutException:
                    raise
                except FileNotFoundError:
                    stats.skipped += 1
                except Exception as exc:
                    log.error(f"Failed to remove original image {image_path}: {exc}")
                    stats.errors += 1

                if i % META_FLUSH_EVERY == 0:
                    stats.update()
                    log.info(
                        f"Progress: {i}/{total} - Deleted: {stats.deleted}, "
                        f"Skipped: {stats.skipped}, Errors: {stats.errors}"
                    )

                if i % 50 == 0:
                    await asyncio.sleep(0.1)
        finally:
            stats.update()

        log.info(
            f"Cleanup of converted original images completed: "
            f"{stats.deleted} deleted ({stats.bytes_freed} bytes freed), "
            f"{stats.skipped} skipped, {stats.errors} error(s)"
        )
        return stats.to_dict()


cleanup_webp_originals_task = CleanupWebpOriginalsTask()
