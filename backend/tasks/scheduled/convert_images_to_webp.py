"""Background task to convert existing images to WebP format."""

import asyncio
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Final, List

from PIL import Image, ImageOps, UnidentifiedImageError
from rq.timeouts import JobTimeoutException

from config import (
    RESOURCES_BASE_PATH,
)
from handler.redis_handler import low_prio_queue
from logger.logger import log
from tasks.registry import CONVERT_IMAGES_TO_WEBP_SPEC, enqueue_task
from tasks.tasks import JobMetaStats, PeriodicTask
from utils.filesystem import LINK_FALLBACK_ERRNOS, SERVED_FILE_MODE, TEMP_FILE_PREFIX
from utils.images import (
    WEBP_JPEG_QUALITY,
    WEBP_QUALITY,
    frame_durations,
    is_convertible_image_path,
    is_oversized_animation,
    is_oversized_cover,
    rgb_icc_profile,
    webp_loop,
)

# Compact formats whose pixels are exact, so a lossless copy can be smaller.
LOSSLESS_SOURCE_FORMATS: Final[frozenset[str]] = frozenset({"PNG", "GIF"})
# Only walk artwork subtrees; resources/ also holds metadata/ dumps and tmp/ uploads.
CONVERTIBLE_RESOURCE_ROOTS: Final[tuple[str, ...]] = ("roms", "collections")

TASK_NAME: Final = "convert_images_to_webp"
# One worker serves every general queue, so a long backfill yields it this often.
SLICE_SECONDS: Final = 4 * 60


def _is_requested_as_webp(path: Path) -> bool:
    """Whether the frontend asks for the `.webp` itself, with no fallback to `path`."""
    return path.parent.name == "cover" and path.suffix.lower() in {
        ".png",
        ".jpg",
        ".jpeg",
    }


def _file_identity(path: Path) -> tuple[int, int, int, int] | None:
    """Return values that identify the file at `path`, or None if it can't be found."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)


@dataclass
class ConversionResult:
    """Result of image conversion operation."""

    success: bool
    processed_count: int
    error_count: int
    total_files: int
    errors: List[str]


class ImageConverter:
    """Handles image format conversion to WebP."""

    # Image mode conversion mapping
    MODE_CONVERSIONS = {
        "P": "RGBA",  # Palette-based to RGBA (preserves transparency)
        "LA": "RGBA",  # Grayscale with alpha to RGBA
        "L": "RGB",  # Grayscale to RGB
        "CMYK": "RGB",  # CMYK to RGB
        "YCbCr": "RGB",  # YCbCr to RGB
    }

    def __init__(
        self, quality: int = WEBP_QUALITY, jpeg_quality: int = WEBP_JPEG_QUALITY
    ) -> None:
        self.quality = quality
        self.jpeg_quality = jpeg_quality

    def _quality_for(self, img: Image.Image) -> int:
        return self.jpeg_quality if img.format == "JPEG" else self.quality

    def _convert_image_mode(self, img: Image.Image) -> Image.Image:
        """Convert image to appropriate mode for WebP conversion.
        Args:
            img: PIL Image object
        Returns:
            Converted PIL Image object
        """
        # WebP output carries no EXIF, so the rotation has to be in the pixels
        ImageOps.exif_transpose(img, in_place=True)

        if img.mode.startswith("I;16"):
            # Pillow clips 16-bit samples to white instead of scaling them
            transparency = img.info.get("transparency")
            img = img.point(lambda value: value / 256).convert("L")
            if transparency is not None:
                img.info["transparency"] = transparency // 256

        # A colour-key image (tRNS) is transparent without an alpha band
        if img.has_transparency_data:
            return img if img.mode == "RGBA" else img.convert("RGBA")
        if img.mode in ("RGB", "RGBA"):
            return img

        target_mode = self.MODE_CONVERSIONS.get(img.mode, "RGB")
        return img.convert(target_mode)

    def convert_to_webp(self, image_path: Path, force: bool = False) -> bool:
        """Convert a single image to WebP format.
        Args:
            image_path: Path to the source image
            force: Replace an existing WebP, and remove it if conversion fails
        Returns:
            True if conversion was successful, False otherwise
        """
        webp_path = image_path.with_suffix(".webp")

        # Skip if WebP already exists
        if webp_path.exists() and not force:
            log.debug(f"WebP already exists for {image_path}")
            return True

        tmp_path: Path | None = None
        keep_existing_webp = False
        try:
            source_id = _file_identity(image_path)
            if source_id is None:
                log.warning(f"Source image disappeared before conversion: {image_path}")
                return False

            with Image.open(image_path) as img:
                if is_oversized_cover(img):
                    log.warning(
                        f"Skipping oversized image for WebP conversion: {image_path} "
                        f"({img.width}x{img.height})"
                    )
                    return False

                if img.format == "WEBP" and webp_path == image_path:
                    # Re-encoding would only lose quality, and writing over the
                    # source in place would truncate it mid-read.
                    keep_existing_webp = True
                    log.info(f"Created WebP version: {webp_path}")
                    return True

                if (
                    img.format != "WEBP"
                    and is_oversized_animation(img)
                    and not _is_requested_as_webp(image_path)
                ):
                    log.warning(
                        f"Skipping oversized animation for WebP conversion: {image_path}"
                    )
                    return False

                fd, tmp_name = tempfile.mkstemp(
                    dir=webp_path.parent,
                    prefix=TEMP_FILE_PREFIX,
                    suffix=".webp",
                )
                tmp_path = Path(tmp_name)
                os.close(fd)

                if img.format == "WEBP":
                    shutil.copyfile(image_path, tmp_path)
                elif durations := frame_durations(img):
                    img.save(
                        tmp_path,
                        "WEBP",
                        save_all=True,
                        duration=durations,
                        loop=webp_loop(img),
                        quality=self.quality,
                        icc_profile=rgb_icc_profile(img),
                    )
                else:
                    converted = self._convert_image_mode(img)
                    icc_profile = rgb_icc_profile(img)
                    converted.save(
                        tmp_path,
                        "WEBP",
                        quality=self._quality_for(img),
                        icc_profile=icc_profile,
                    )
                    # Lossy WebP outgrows a flat or pixel-art source, and blurs it
                    if (
                        img.format in LOSSLESS_SOURCE_FORMATS
                        and tmp_path.stat().st_size > image_path.stat().st_size
                    ):
                        converted.save(
                            tmp_path, "WEBP", lossless=True, icc_profile=icc_profile
                        )

            os.chmod(tmp_path, SERVED_FILE_MODE)

            # Another worker may have replaced or deleted the source during encoding,
            # so this output must not overwrite a newer sibling.
            if _file_identity(image_path) != source_id:
                log.debug(
                    f"Source changed during WebP conversion, discarding stale output: {image_path}"
                )
                keep_existing_webp = True
                return True

            if force:
                os.replace(tmp_path, webp_path)
                tmp_path = None
            else:
                try:
                    os.link(tmp_path, webp_path)
                except FileExistsError:
                    log.debug(f"WebP already exists for {image_path}")
                    keep_existing_webp = True
                    return True
                except OSError as exc:
                    if exc.errno not in LINK_FALLBACK_ERRNOS:
                        raise
                    if webp_path.exists():
                        log.debug(f"WebP already exists for {image_path}")
                        keep_existing_webp = True
                        return True
                    os.replace(tmp_path, webp_path)
                    tmp_path = None

            keep_existing_webp = True
            log.info(f"Created WebP version: {webp_path}")
            return True

        except JobTimeoutException:
            raise
        except Exception as exc:
            log.error(f"Failed to create WebP version of {image_path}: {str(exc)}")
            return False
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError as exc:
                    log.warning(f"Failed to remove temp file {tmp_path}: {exc}")
            # If an overwrite fails, remove the stale sibling so nginx serves the new source.
            if not keep_existing_webp and force and webp_path != image_path:
                try:
                    webp_path.unlink(missing_ok=True)
                except OSError as exc:
                    log.warning(f"Failed to remove stale WebP {webp_path}: {exc}")


@dataclass
class ConversionStats(JobMetaStats):
    """Statistics for cleanup operations."""

    meta_key: ClassVar[str] = "conversion_stats"

    processed: int = 0
    errors: int = 0
    total: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "processed": self.processed,
            "errors": self.errors,
            "total": self.total,
        }


class ConvertImagesToWebPTask(PeriodicTask):
    """Task to convert existing images to WebP format."""

    def __init__(self) -> None:
        super().__init__(CONVERT_IMAGES_TO_WEBP_SPEC)
        self.resources_path = Path(RESOURCES_BASE_PATH)
        self.converter = ImageConverter()
        self._reset_counters()

    def _reset_counters(self) -> None:
        """Reset processing counters."""
        self.processed_count = 0
        self.error_count = 0
        self.errors: list[str] = []

    def _find_convertible_images(self) -> List[Path]:
        """Find all convertible images in the resources directory.
        Returns:
            List of paths to image files that can be converted to WebP
        """
        if not self.resources_path.exists():
            log.warning(f"Resources path does not exist: {self.resources_path}")
            return []

        image_files = [
            p
            for root_name in CONVERTIBLE_RESOURCE_ROOTS
            if (root := self.resources_path / root_name).is_dir()
            and not root.is_symlink()
            for p in root.rglob("*")
            if not p.name.startswith(TEMP_FILE_PREFIX)
            and is_convertible_image_path(p)
            and not p.is_symlink()
            and p.is_file()
            and not p.with_suffix(".webp").exists()
        ]

        return sorted(image_files)  # Sort for consistent processing order

    def _process_single_image(self, image_path: Path) -> bool:
        """Process a single image file.
        Args:
            image_path: Path to the image file
        Returns:
            True if processing was successful, False otherwise
        """
        try:
            # Validate image file first
            with Image.open(image_path) as img:
                img.verify()

            # Convert to WebP
            if self.converter.convert_to_webp(image_path):
                self.processed_count += 1
                return True
            else:
                self.error_count += 1
                self.errors.append(f"Conversion failed: {image_path}")
                return False

        except JobTimeoutException:
            raise
        except (UnidentifiedImageError, OSError) as exc:
            log.warning(f"Skipping invalid image file {image_path}: {str(exc)}")
            self.error_count += 1
            self.errors.append(f"Invalid image file: {image_path} - {str(exc)}")
            return False
        except Exception as exc:
            log.error(f"Unexpected error processing {image_path}: {str(exc)}")
            self.error_count += 1
            self.errors.append(f"Unexpected error: {image_path} - {str(exc)}")
            return False

    def _get_progress_message(self) -> str:
        """Get current progress message."""
        return f"Processed: {self.processed_count}, Errors: {self.error_count}"

    def _enqueue_next_slice(self, last_image: Path) -> None:
        """Queue the images after `last_image`, unless another pass is waiting."""
        # A waiting pass covers them: it is either a full one or further along.
        if any(
            job.meta.get("task_key") == TASK_NAME for job in low_prio_queue.get_jobs()
        ):
            log.info("Another WebP conversion pass is queued, leaving the rest to it")
            return
        enqueue_task(TASK_NAME, task_kwargs={"after": str(last_image)})

    async def run(self, after: str | None = None) -> dict[str, Any]:
        """Convert images for up to SLICE_SECONDS, then queue the rest.
        Args:
            after: Path of the last image the previous slice handled.
        Returns:
            Dictionary with task results
        """
        log.info("Starting image to WebP conversion task")

        # Find all convertible images
        conversion_stats = ConversionStats()
        image_files = self._find_convertible_images()
        if after is not None:
            image_files = [path for path in image_files if path > Path(after)]
        total_files = len(image_files)

        if total_files == 0:
            conversion_stats.update(processed=0, errors=0, total=total_files)
            log.info("No convertible images found")
            return conversion_stats.to_dict()

        log.info(f"Found {total_files} image files to process")

        # Reset counters
        self._reset_counters()

        # Process images
        deadline = time.monotonic() + SLICE_SECONDS
        for i, image_file in enumerate(image_files, 1):
            self._process_single_image(image_file)
            conversion_stats.update(
                processed=self.processed_count,
                errors=self.error_count,
                total=total_files,
            )

            # Log progress periodically
            if i % 50 == 0 or i == total_files:
                log.info(
                    f"Progress: {i}/{total_files} - {self._get_progress_message()}"
                )

            if i < total_files and time.monotonic() >= deadline:
                log.info(f"Pausing WebP conversion with {total_files - i} images left")
                self._enqueue_next_slice(image_file)
                return conversion_stats.to_dict()

            # Yield control to prevent blocking
            if i % 10 == 0:
                await asyncio.sleep(0.1)

        # Log final results
        log.info(f"Image to WebP conversion completed. {self._get_progress_message()}")

        return conversion_stats.to_dict()


# Task instance
convert_images_to_webp_task = ConvertImagesToWebPTask()
