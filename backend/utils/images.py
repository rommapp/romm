from collections.abc import Callable
from pathlib import Path
from typing import Final

from PIL import Image, ImageSequence

import utils.jxl  # noqa: F401  # registers the size-checked JPEG XL decoder
from utils.media_types import ALLOWED_IMAGE_EXTENSIONS

# Multi-frame formats browsers play as animations (MPO/TIFF pages are not)
ANIMATED_FORMATS = frozenset({"GIF", "PNG", "WEBP", "AVIF"})

# Pixels decoded across all frames past which an animation keeps only its
# first frame, since re-encoding one holds every frame in memory.
MAX_ANIMATION_PIXELS = 100_000_000

# Largest image a logo trim decodes; real wheels are about half a million pixels.
MAX_TRIM_PIXELS = 16_000_000

# Largest still cover decoded, far above any provider's box art.
MAX_COVER_PIXELS = 40_000_000

# Lossy WebP keeps chroma subsampled at any quality.
WEBP_QUALITY = 95
# Re-encoding an already-lossy JPEG at 95 bloats output without adding detail.
WEBP_JPEG_QUALITY = 80

CONVERTIBLE_IMAGE_EXTENSIONS: Final[frozenset[str]] = ALLOWED_IMAGE_EXTENSIONS - {
    ".webp",
    ".avif",
}

# Largest loop count a WebP animation can store
_MAX_WEBP_LOOP = 0xFFFF

# What Pillow raises for an undecodable image: a broken PNG chunk is a
# SyntaxError, and an oversized canvas is refused before any pixel is read.
IMAGE_DECODE_ERRORS = (OSError, SyntaxError, ValueError, Image.DecompressionBombError)


def is_convertible_image_path(path: Path | str) -> bool:
    """Whether `path` has a raster image extension that converts to WebP."""
    return Path(path).suffix.lower() in CONVERTIBLE_IMAGE_EXTENSIONS


def remove_webp_sibling(path: Path | str) -> None:
    """Delete the `.webp` copy beside a convertible image, if there is one."""
    if is_convertible_image_path(path):
        Path(path).with_suffix(".webp").unlink(missing_ok=True)


def is_animated(img: Image.Image) -> bool:
    """True for a multi-frame image that browsers play as an animation."""
    n_frames = getattr(img, "n_frames", 1)
    return (
        img.format in ANIMATED_FORMATS
        and 1 < n_frames
        and n_frames * img.width * img.height <= MAX_ANIMATION_PIXELS
    )


def is_oversized_animation(img: Image.Image) -> bool:
    """True for an animation past MAX_ANIMATION_PIXELS, which re-encodes to a still."""
    return (
        img.format in ANIMATED_FORMATS
        and getattr(img, "n_frames", 1) > 1
        and not is_animated(img)
    )


def is_oversized_cover(img: Image.Image) -> bool:
    """True when the header declares more pixels than a cover may decode."""
    return img.width * img.height > MAX_COVER_PIXELS


def frame_durations(
    img: Image.Image, on_frame: Callable[[Image.Image], None] | None = None
) -> list[float] | None:
    """Display time in milliseconds of each frame, leaving img on its first frame.

    Args:
        on_frame: Called with each frame once decoded.
    Returns:
        None for a still image, or an animation that fails to decode or
        outgrows MAX_ANIMATION_PIXELS.
    """
    if not is_animated(img):
        return None

    durations: list[float] = []
    pixels = 0
    try:
        for frame in ImageSequence.Iterator(img):
            # Counted per frame since a GIF canvas can grow mid-animation
            pixels += frame.width * frame.height
            if pixels > MAX_ANIMATION_PIXELS:
                return None
            # WebP only fills in a frame's duration once the frame is decoded
            frame.load()
            if on_frame:
                on_frame(frame)
            durations.append(frame.info.get("duration", 0))
    except IMAGE_DECODE_ERRORS:
        return None
    finally:
        img.seek(0)
    return durations


def rgb_icc_profile(img: Image.Image) -> bytes | None:
    """The embedded colour profile, when it still describes the image as RGB."""
    profile = img.info.get("icc_profile")
    # Bytes 16-20 of an ICC header name the colour space the profile applies to
    return profile if profile and profile[16:20] == b"RGB " else None


def webp_loop(img: Image.Image) -> int:
    """WebP loop count (0 is forever) that plays img as often as browsers do."""
    loop = img.info.get("loop")
    if img.format != "GIF":
        return loop or 0
    # A GIF counts replays after the first play, and plays once without a count
    if loop is None:
        return 1
    return min(loop + 1, _MAX_WEBP_LOOP) if loop else 0
