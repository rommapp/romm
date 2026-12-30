import asyncio
import os
import shutil
import zlib
from collections.abc import Callable, Container, Iterable, Sequence
from io import BytesIO
from pathlib import Path
from typing import Any, Final, NamedTuple, cast

import httpx2
from anyio import Path as AnyioPath
from fastapi import HTTPException, status
from PIL import Image, ImageFile, UnidentifiedImageError

from adapters.services.media_download import media_download_slot
from config import (
    ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP,
    MAX_ASSET_UPLOAD_SIZE_BYTES,
    RESOURCES_BASE_PATH,
)
from config.config_manager import MetadataMediaType
from logger.logger import log
from models.collection import Collection
from models.rom import Rom, steam_achievement_icon_path
from tasks.scheduled.convert_images_to_webp import ImageConverter
from utils.audio_tags import extract_embedded_cover
from utils.concurrency import gather_all
from utils.context import ctx_httpx_client
from utils.images import (
    IMAGE_DECODE_ERRORS,
    MAX_TRIM_PIXELS,
    WEBP_QUALITY,
    frame_durations,
    is_animated,
    is_convertible_image_path,
    is_oversized_cover,
    remove_webp_sibling,
    webp_loop,
)
from utils.media_types import ALLOWED_COMIC_ARCHIVE_EXTENSIONS, IMAGE_EXT_BY_MIME_TYPE
from utils.rate_limiter import ConcurrencyLimiter
from utils.urls import LOCAL_SCHEMES

from .base_handler import CoverSize, FSHandler

# A URL a provider or an older version stored may not be one a client can send to.
_FETCH_ERRORS: Final = (httpx2.TransportError, httpx2.InvalidURL)
LOCAL_FILE_SCHEMES = tuple(f"{scheme}://" for scheme in LOCAL_SCHEMES)

ALLOWED_MANUAL_EXTENSIONS = (
    frozenset({".pdf", ".md", ".txt"}) | ALLOWED_COMIC_ARCHIVE_EXTENSIONS
)

# An achievement set runs to hundreds of images, so they are fetched a few at a
# time across every scan rather than all at once.
ACHIEVEMENT_IMAGE_MAX_CONCURRENCY: Final[int] = 8
_achievement_image_limiter = ConcurrencyLimiter(ACHIEVEMENT_IMAGE_MAX_CONCURRENCY)

# Each upload holds a decoded cover in memory, so only this many run at a time.
ARTWORK_MAX_CONCURRENCY: Final[int] = 2
_artwork_slots = ConcurrencyLimiter(ARTWORK_MAX_CONCURRENCY)


def _resolve_local_file_uri(uri: str) -> Path | None:
    """Resolve a local-file URI to an absolute Path, or None if unsafe/unknown.

    `file://` resolves under the ROM library root. `launchbox-file://` resolves
    under the LaunchBox data root, since LaunchBox metadata produces paths
    relative to `/romm/launchbox`, which is not the same as the library root.
    """
    from handler.filesystem import fs_rom_handler, get_fs_launchbox_handler

    if uri.startswith("launchbox-file://"):
        try:
            return get_fs_launchbox_handler().validate_path(
                uri[len("launchbox-file://") :]
            )
        except ValueError:
            return None

    if uri.startswith("file://"):
        try:
            return fs_rom_handler.validate_path(uri[len("file://") :])
        except ValueError:
            return None

    return None


def _content_type_essence(header_value: str) -> str:
    """Return the MIME type token (before parameters), lowercased."""
    if not header_value:
        return ""

    return (
        header_value.split(";", 1)[0].strip().lower().lstrip("\ufeff")
    )  # Remove BOM if present


def _check_content_type(
    response: httpx2.Response, allowed_prefixes: tuple[str, ...], label: str
) -> bool:
    raw = response.headers.get("content-type", "")
    essence = _content_type_essence(raw)
    if not essence or not any(essence.startswith(p) for p in allowed_prefixes):
        log.warning(
            f"Unexpected content type for {label}: {raw or '(missing header)'}",
        )
        return False
    return True


# Some providers (notably ScreenScraper) serve a solid chroma-key green square
# as a stand-in when a requested image doesn't exist. Persisting it would paint
# a bright green cover or 3D-box face, so we detect and drop it instead.
_CHROMA_KEY_GREEN = (0, 255, 0)
_CHROMA_KEY_TOLERANCE = 24
_CHROMA_KEY_COVERAGE = 0.9


def _is_chroma_key_placeholder(image_path: Path) -> bool:
    """True if the image is (almost) entirely a chroma-key green fill."""
    try:
        with Image.open(image_path) as img:
            if is_oversized_cover(img):
                return False
            sample = img.convert("RGB")
            sample.thumbnail((32, 32))  # cheap: sample a downscaled copy
            raw = sample.tobytes()  # flat RGB triples
    except IMAGE_DECODE_ERRORS:
        return False

    total = len(raw) // 3
    if total == 0:
        return False

    r0, g0, b0 = _CHROMA_KEY_GREEN
    green = 0
    for i in range(0, total * 3, 3):
        if (
            abs(raw[i] - r0) <= _CHROMA_KEY_TOLERANCE
            and abs(raw[i + 1] - g0) <= _CHROMA_KEY_TOLERANCE
            and abs(raw[i + 2] - b0) <= _CHROMA_KEY_TOLERANCE
        ):
            green += 1
    return green / total >= _CHROMA_KEY_COVERAGE


def _trim_transparent_border(image_path: Path) -> Image.Image | None:
    """Crop an image to its visible pixels, dropping the empty canvas around
    a logo's artwork.

    Returns:
        The cropped image, or None when there is no transparent border to trim.
    """
    try:
        with Image.open(image_path) as img:
            has_alpha = "A" in img.getbands()
            if not (has_alpha or "transparency" in img.info):
                return None
            # Any multi-frame image, since a crop keeps only the first frame
            if getattr(img, "is_animated", False):
                return None
            # The size comes from the header, so this runs before any decode
            if img.width * img.height > MAX_TRIM_PIXELS:
                return None
            # getbbox measures the alpha band alone, so only a palette or
            # colour-key image needs converting first
            bbox = (img if has_alpha else img.convert("RGBA")).getbbox()
            if bbox is None or bbox == (0, 0, *img.size):
                return None
            # Cropped in its own mode, so a palette logo stays compact
            return img.crop(bbox)
    except IMAGE_DECODE_ERRORS:
        return None


def _inflate_gzip(
    inflater: "zlib._Decompress", chunk: bytes, max_length: int
) -> tuple[bytes, "zlib._Decompress"]:
    """Inflate a chunk that may span several gzip members, up to `max_length`
    bytes (0 for no cap); returns the bytes and the inflater to carry on with."""
    out = bytearray()
    pending = chunk
    while pending:
        if inflater.eof:
            inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
        out += inflater.decompress(pending, max_length - len(out) if max_length else 0)
        if max_length and len(out) >= max_length:
            break
        pending = inflater.unused_data
    return bytes(out), inflater


def _is_oversized_image(image_path: Path) -> bool:
    with Image.open(image_path) as img:
        return is_oversized_cover(img)


def small_cover_size(width: int, height: int) -> tuple[int, int]:
    """The small cover's size for a big cover of `width` x `height`."""
    ratio = 0.2 if height >= 1000 else 0.4
    return max(int(width * ratio), 1), max(int(height * ratio), 1)


class RecordedMedia(NamedTuple):
    """A media file a provider metadata dict records a path for."""

    media_type: MetadataMediaType
    # The provider dict itself, or one of its later-disc entries.
    owner: dict[str, Any]
    key: str
    url: str | None

    @property
    def path(self) -> str:
        return cast(str, self.owner[self.key])


class _PathClaim(NamedTuple):
    """Which provider a shared media path's file belongs to, and its source."""

    provider: int
    url: str | None
    media_type: MetadataMediaType


def _is_cover_current(cover_path: Path, data: bytes) -> bool:
    """Whether `cover_path` holds `data` and its WebP sibling was built from it."""
    try:
        return (
            cover_path.with_suffix(".webp").stat().st_mtime_ns
            >= cover_path.stat().st_mtime_ns
            and cover_path.read_bytes() == data
        )
    except OSError:
        return False


class FSResourcesHandler(FSHandler):
    def __init__(self) -> None:
        super().__init__(base_path=RESOURCES_BASE_PATH)
        self.image_converter = ImageConverter()

    def get_platform_resources_path(self, platform_id: int) -> str:
        return os.path.join("roms", str(platform_id))

    # Cover art
    def cover_exists(self, entity: Rom | Collection, size: CoverSize) -> bool:
        """Check if rom cover exists in filesystem

        Args:
            fs_slug: short name of the platform
            rom_name: name of rom file
            size: size of the cover
        Returns
            True if cover exists in filesystem else False
        """
        full_path = self.validate_path(f"{entity.fs_resources_path}/cover")
        for _ in full_path.glob(f"{size.value}.*"):
            return True  # At least one file found
        return False

    def resize_cover_to_small(self, cover: ImageFile.ImageFile, save_path: str) -> None:
        """Resize cover to small size, and save it to filesystem."""
        small_size = small_cover_size(cover.width, cover.height)
        frames: list[Image.Image] = []
        durations = frame_durations(
            cover, lambda frame: frames.append(frame.convert("RGBA").resize(small_size))
        )
        if durations:
            # WebP whatever the extension, as it encodes whole composited frames
            frames[0].save(
                save_path,
                format="WEBP",
                save_all=True,
                append_images=frames[1:],
                duration=durations,
                loop=webp_loop(cover),
                quality=WEBP_QUALITY,
            )
            return

        small_img = cover.resize(small_size)
        small_img.save(save_path)

    def _write_derived_covers(
        self, path_cover_l: Path, path_cover_s: Path, convert_large: bool = True
    ) -> None:
        """Write the small cover and the WebP copies; blocking, so run in a thread.

        Args:
            convert_large: Also refresh the large cover's WebP copy.
        """
        with Image.open(path_cover_l) as img:
            self.resize_cover_to_small(img, save_path=str(path_cover_s))

        targets = (path_cover_l, path_cover_s) if convert_large else (path_cover_s,)
        for path in targets:
            if ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP:
                self.image_converter.convert_to_webp(path, force=True)
            else:
                remove_webp_sibling(path)

    async def _refresh_webp_sibling(self, relative_path: str) -> None:
        """Rewrite the `.webp` sibling of a just-stored image, or drop it when disabled."""
        if not is_convertible_image_path(relative_path):
            return
        if not ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP:
            await self._discard_webp_sibling(relative_path)
            return
        full_path = self.validate_path(relative_path)
        lock = await self._get_file_lock(str(full_path))
        async with lock:
            if full_path.is_file():
                await asyncio.to_thread(
                    self.image_converter.convert_to_webp, full_path, force=True
                )

    async def _discard_webp_sibling(self, relative_path: str) -> None:
        """Remove the `.webp` sibling of a deleted or overwritten image."""
        if not is_convertible_image_path(relative_path):
            return
        webp_path = str(Path(relative_path).with_suffix(".webp"))
        full_path = self.validate_path(webp_path)
        lock = await self._get_file_lock(str(full_path))
        async with lock:
            try:
                full_path.unlink(missing_ok=True)
            except OSError as exc:
                log.error(f"Unable to remove WebP sibling {webp_path}: {str(exc)}")

    async def _remove_media_file(self, relative_path: str) -> None:
        """Remove a stored file that may already be gone, and its `.webp` sibling."""
        try:
            await self.remove_file(relative_path)
        except FileNotFoundError:
            pass
        await self._discard_webp_sibling(relative_path)

    async def store_soundtrack_cover(
        self, audio_path: Path, rom: Rom, file_id: int
    ) -> str | None:
        """Store the cover embedded in a soundtrack file.

        Returns:
            Its path relative to the resources folder, or None if the file has
            no cover or it couldn't be stored.
        """
        try:
            cover = await asyncio.to_thread(extract_embedded_cover, str(audio_path))
        except Exception as exc:
            log.error(f"Unable to read the cover embedded in {audio_path}: {exc}")
            return None
        if cover is None:
            return None

        data, mime_type = cover
        directory = f"{rom.fs_resources_path}/soundtracks"
        filename = f"{file_id}.{IMAGE_EXT_BY_MIME_TYPE[mime_type]}"
        cover_path = f"{directory}/{filename}"

        # Every rescan stores every track again, and encoding is the slow part.
        if ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP and await asyncio.to_thread(
            _is_cover_current, self.validate_path(cover_path), data
        ):
            return cover_path

        try:
            await self.write_file(data, directory, filename)
        except OSError as exc:
            log.warning(f"Unable to write soundtrack cover {cover_path}: {exc}")
            return None

        await self._refresh_webp_sibling(cover_path)
        return cover_path

    async def remove_soundtrack_cover(self, cover_path: str) -> bool:
        """Remove a stored soundtrack cover.

        Returns:
            Whether the file is gone, so a caller about to drop the only
            reference to it can keep that reference and retry later instead.
        """
        try:
            await self._remove_media_file(cover_path)
        except OSError as exc:
            log.warning(f"Unable to remove soundtrack cover {cover_path}: {exc}")
            return False
        return True

    async def _discard_if_chroma_key(self, relative_path: str) -> bool:
        """Remove a just-downloaded image if it's a chroma-key placeholder.

        Returns True when the file was discarded, so callers can treat the
        artwork as missing (falling back to the dark placeholder).
        """
        full_path = self.validate_path(relative_path)
        # Held from the check to the delete, so a file replaced while the check
        # runs is never removed on the old file's verdict.
        lock = await self._get_file_lock(str(full_path))
        async with lock:
            if not full_path.is_file():
                return False

            # Decoding the full image would otherwise stall the event loop
            if not await asyncio.to_thread(_is_chroma_key_placeholder, full_path):
                return False

            log.debug(f"Discarding chroma-key placeholder image {relative_path}")
            full_path.unlink()
            remove_webp_sibling(full_path)
        return True

    async def _discard_file(self, relative_path: str) -> None:
        """Remove a stale or partially written file, logging rather than raising.

        A truncated image is worse than a missing one: it satisfies the
        `*_exists` checks, so later scans skip it and never refetch it.
        """
        try:
            if await self.file_exists(relative_path):
                await self.remove_file(relative_path)
        except OSError as exc:
            log.error(f"Unable to remove file {relative_path}: {str(exc)}")
        await self._discard_webp_sibling(relative_path)

    async def _write_response(
        self,
        response: httpx2.Response,
        path: str,
        filename: str,
        decode_gzip: bool = False,
    ) -> None:
        """Stream a response body to a file, capped at MAX_ASSET_UPLOAD_SIZE_BYTES.

        Args:
            decode_gzip: Inflate a gzip content-encoding, or keep the body as sent.

        Raises:
            OSError: The body outgrew the cap; any earlier file is kept.
        """
        limit = MAX_ASSET_UPLOAD_SIZE_BYTES
        inflater = (
            zlib.decompressobj(16 + zlib.MAX_WBITS)
            if decode_gzip
            and response.headers.get("content-encoding", "").lower() == "gzip"
            else None
        )
        written = 0
        first_chunk = True
        async with self.write_file_streamed(path=path, filename=filename) as f:
            async for chunk in response.aiter_raw():
                data = chunk
                if inflater is not None:
                    try:
                        # One byte past the budget is enough to tell it overflowed
                        data, inflater = _inflate_gzip(
                            inflater, chunk, limit - written + 1 if limit else 0
                        )
                    except zlib.error as exc:
                        if not first_chunk:
                            raise OSError(f"Corrupt gzip body: {exc}") from exc
                        # Some servers label a plain body as gzip
                        inflater = None
                first_chunk = False
                written += len(data)
                if limit and written > limit:
                    raise OSError(f"Body exceeds {limit} bytes")
                await f.write(data)
            # Raised inside the block, so a cut-off body never replaces the file.
            if inflater is not None and not inflater.eof:
                raise OSError("Truncated gzip body")

    async def _store_cover(self, entity: Rom | Collection, url_cover: str) -> None:
        """Fetch a cover once and write both sizes.

        Args:
            entity: Rom or Collection object
            url_cover: url to get the cover
        """
        cover_file = f"{entity.fs_resources_path}/cover"
        big_path = f"{cover_file}/{CoverSize.BIG.value}.png"
        small_path = f"{cover_file}/{CoverSize.SMALL.value}.png"
        await self.make_directory(cover_file)

        # Handle local-file URIs from metadata handlers (gamelist, LaunchBox)
        if url_cover.startswith(LOCAL_FILE_SCHEMES):
            try:
                resolved = _resolve_local_file_uri(url_cover)
                if resolved is None or not await AnyioPath(resolved).exists():
                    log.warning(f"Cover file not found: {url_cover}")
                    return None
                # Covers are rewritten in place by later scans, which would
                # mutate the user's source image through a hardlink.
                await self.copy_file(resolved, big_path, allow_link=False)
            except Exception as exc:
                log.error(f"Unable to copy cover file {url_cover}: {str(exc)}")
                await self._discard_file(big_path)
                return None
        else:
            # Handle HTTP URLs
            httpx_client = ctx_httpx_client.get()
            downloaded = False
            try:
                async with media_download_slot(url_cover) as slot:
                    async with httpx_client.stream(
                        "GET", url_cover, timeout=slot.timeout
                    ) as response:
                        await slot.report_status(response.status_code)
                        if response.status_code == status.HTTP_200_OK:
                            if not _check_content_type(response, ("image/",), "cover"):
                                return None

                            await self._write_response(
                                response,
                                cover_file,
                                f"{CoverSize.BIG.value}.png",
                                decode_gzip=True,
                            )
                            downloaded = True
            except _FETCH_ERRORS as exc:
                log.error(f"Unable to fetch cover at {url_cover}: {str(exc)}")
                return None
            except OSError as exc:
                log.error(f"Unable to write cover for {url_cover}: {str(exc)}")
                return None

            if not downloaded:
                return None

        try:
            if await asyncio.to_thread(
                _is_oversized_image, self.validate_path(big_path)
            ):
                log.warning(f"Discarding oversized cover from {url_cover}")
                for path in (big_path, small_path):
                    await self._discard_file(path)
                return None

            if await self._discard_if_chroma_key(big_path):
                # A small cover left by an earlier scan would outlive the large
                # one it was derived from.
                await self._discard_file(small_path)
                return None

            await asyncio.to_thread(
                self._write_derived_covers,
                self.validate_path(big_path),
                self.validate_path(small_path),
            )
            await asyncio.to_thread(
                self._drop_other_cover_formats, self.validate_path(cover_file)
            )
        except UnidentifiedImageError as exc:
            # Undecodable bytes still satisfy cover_exists(), so keeping them
            # would stop every later scan from refetching a working cover.
            log.error(f"Unable to identify image {big_path}: {str(exc)}")
            for path in (big_path, small_path):
                await self._discard_file(path)
        except IMAGE_DECODE_ERRORS as exc:
            log.error(f"Unable to write cover for {url_cover}: {str(exc)}")
            for path in (big_path, small_path):
                await self._discard_file(path)

    def _drop_other_cover_formats(self, cover_dir: Path) -> None:
        """Remove covers left in another format, since lookups take the first match."""
        keep = (
            {".png", ".webp"} if ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP else {".png"}
        )
        for size in CoverSize:
            for path in cover_dir.glob(f"{size.value}.*"):
                if path.suffix not in keep:
                    path.unlink(missing_ok=True)

    async def _derive_small_cover(self, entity: Rom | Collection) -> None:
        """Rebuild a missing small cover from the large one already on disk.

        Args:
            entity: Rom or Collection object
        """
        path_cover_l = self._get_cover_path(entity, CoverSize.BIG)
        if not path_cover_l:
            return

        path_cover_s = (
            f"{entity.fs_resources_path}/cover/"
            f"{CoverSize.SMALL.value}{Path(path_cover_l).suffix}"
        )

        try:
            await asyncio.to_thread(
                self._write_derived_covers,
                self.validate_path(path_cover_l),
                self.validate_path(path_cover_s),
                convert_large=False,
            )
        except IMAGE_DECODE_ERRORS as exc:
            # Unlike a fresh download, these bytes weren't written here, so the
            # large cover stays put and only the partial small one is dropped.
            log.error(f"Unable to resize cover {path_cover_l}: {str(exc)}")
            await self._discard_file(path_cover_s)

    def _get_cover_path(self, entity: Rom | Collection, size: CoverSize) -> str | None:
        """Returns rom cover filesystem path adapted to frontend folder structure

        Args:
            entity: Rom or Collection object
            size: size of the cover
        """
        full_path = self.validate_path(f"{entity.fs_resources_path}/cover")
        for matched_file in full_path.glob(f"{size.value}.*"):
            return str(matched_file.relative_to(self.base_path))

        return None

    async def get_cover(
        self, entity: Rom | Collection | None, overwrite: bool, url_cover: str | None
    ) -> tuple[str | None, str | None]:
        if not entity:
            return None, None

        has_cover_l = self.cover_exists(entity, CoverSize.BIG)
        has_cover_s = self.cover_exists(entity, CoverSize.SMALL)

        # A single fetch writes both sizes
        if url_cover and (overwrite or not has_cover_l):
            await self._store_cover(entity, url_cover)
        elif has_cover_l and not has_cover_s:
            # Refetching to recover the small cover would overwrite a large one
            # that is already good, and lose it if the fetch fails.
            await self._derive_small_cover(entity)

        # Return paths for existing covers
        path_cover_s = (
            self._get_cover_path(entity, CoverSize.SMALL)
            if self.cover_exists(entity, CoverSize.SMALL)
            else None
        )
        path_cover_l = (
            self._get_cover_path(entity, CoverSize.BIG)
            if self.cover_exists(entity, CoverSize.BIG)
            else None
        )

        return path_cover_s, path_cover_l

    async def remove_cover(self, entity: Rom | Collection | None) -> dict[str, str]:
        if not entity:
            return {"path_cover_s": "", "path_cover_l": ""}

        await self.remove_directory(f"{entity.fs_resources_path}/cover")

        return {"path_cover_s": "", "path_cover_l": ""}

    async def _build_artwork_path(
        self, entity: Rom | Collection, file_ext: str
    ) -> tuple[Path, Path]:
        path_cover = f"{entity.fs_resources_path}/cover"
        path_cover_l = self.validate_path(
            f"{path_cover}/{CoverSize.BIG.value}.{file_ext}"
        )
        path_cover_s = self.validate_path(
            f"{path_cover}/{CoverSize.SMALL.value}.{file_ext}"
        )

        await self.make_directory(path_cover)

        return path_cover_l, path_cover_s

    def _write_artwork(
        self, artwork: BytesIO, path_cover_l: Path, path_cover_s: Path
    ) -> None:
        """Write an uploaded cover and its copies; blocking, so run in a thread.

        Raises:
            Image.DecompressionBombError: the image holds more pixels than a cover may.
        """
        with Image.open(artwork) as img:
            if is_oversized_cover(img):
                raise Image.DecompressionBombError(f"{img.size} is too large")
            if is_animated(img):
                # Kept as uploaded: re-encoding composited frames loses quality
                artwork.seek(0)
                with path_cover_l.open("wb") as cover_file:
                    shutil.copyfileobj(artwork, cover_file)
            else:
                img.save(path_cover_l)
        self._write_derived_covers(path_cover_l, path_cover_s)

    async def store_artwork(
        self, entity: Rom | Collection, artwork: BytesIO, file_ext: str
    ) -> tuple[str | None, str | None]:
        """Store artwork in filesystem and return paths."""
        path_cover_l, path_cover_s = await self._build_artwork_path(entity, file_ext)

        try:
            async with _artwork_slots:
                await asyncio.to_thread(
                    self._write_artwork, artwork, path_cover_l, path_cover_s
                )
        except Image.DecompressionBombError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Artwork dimensions are too large",
            ) from exc
        except UnidentifiedImageError as exc:
            log.error(
                f"Unable to identify image for {entity.fs_resources_path}: {str(exc)}"
            )
            return None, None
        except IMAGE_DECODE_ERRORS as exc:
            log.error(
                f"Unable to write artwork for {entity.fs_resources_path}: {str(exc)}"
            )
            for path in (path_cover_l, path_cover_s):
                await self._discard_file(str(path.relative_to(self.base_path)))
            return None, None

        return str(path_cover_l.relative_to(self.base_path)), str(
            path_cover_s.relative_to(self.base_path)
        )

    # Screenshots
    async def _store_screenshot(self, rom: Rom, url_screenhot: str, idx: int) -> bool:
        """Store roms resources in filesystem

        Args:
            rom: Rom object
            url_screenhot: URL to get the screenshot
        Returns
            True if the screenshot landed on disk else False
        """
        screenshot_path = f"{rom.fs_resources_path}/screenshots"
        await self.make_directory(screenshot_path)

        dest_path = f"{screenshot_path}/{idx}.jpg"

        # Handle local-file URIs from metadata handlers (gamelist, LaunchBox)
        if url_screenhot.startswith(LOCAL_FILE_SCHEMES):
            try:
                resolved = _resolve_local_file_uri(url_screenhot)
                if resolved is None or not await AnyioPath(resolved).exists():
                    log.warning(f"Screenshot file not found: {url_screenhot}")
                    return False
                # Dropped before the write, so a scan killed before the new
                # sibling lands never leaves the old image being served.
                await self._discard_webp_sibling(dest_path)
                await self.copy_file(resolved, dest_path, allow_link=True)
                await self._refresh_webp_sibling(dest_path)
                return True
            except Exception as exc:
                log.error(f"Unable to copy screenshot file {url_screenhot}: {str(exc)}")
                await self._discard_file(dest_path)
                return False
        else:
            # Handle HTTP URLs
            httpx_client = ctx_httpx_client.get()
            downloaded = False
            try:
                async with (
                    media_download_slot(url_screenhot) as slot,
                    httpx_client.stream(
                        "GET", url_screenhot, timeout=slot.timeout
                    ) as response,
                ):
                    await slot.report_status(response.status_code)
                    if response.status_code == status.HTTP_200_OK:
                        if not _check_content_type(response, ("image/",), "screenshot"):
                            return False

                        await self._discard_webp_sibling(dest_path)
                        await self._write_response(
                            response, screenshot_path, f"{idx}.jpg", decode_gzip=True
                        )
                        downloaded = True
            except _FETCH_ERRORS as exc:
                log.error(f"Unable to fetch screenshot at {url_screenhot}: {str(exc)}")
                return False
            except OSError as exc:
                log.error(f"Unable to write screenshot for {url_screenhot}: {str(exc)}")
                return False

            if downloaded:
                await self._refresh_webp_sibling(dest_path)
                return True

        return False

    def _stored_screenshot_indexes(self, rom: Rom) -> set[str]:
        """Screenshot indexes this rom already has on disk."""
        full_path = self.validate_path(f"{rom.fs_resources_path}/screenshots")
        return {path.stem for path in full_path.glob("*.jpg")}

    def _get_screenshot_path(self, rom: Rom, idx: str) -> str:
        """Returns rom cover filesystem path adapted to frontend folder structure

        Args:
            rom: Rom object
            idx: index number of screenshot
        """
        return f"{rom.fs_resources_path}/screenshots/{idx}.jpg"

    async def get_rom_screenshots(
        self, rom: Rom, overwrite: bool, url_screenshots: list[str] | None
    ) -> list[str]:
        """Get rom screenshots from filesystem

        Args:
            rom: Rom object
            overwrite: Whether to overwrite existing screenshots
            url_screenshots: List of URLs to download screenshots from
        Returns
            List of paths to screenshots
        """
        if not url_screenshots:
            return rom.path_screenshots or []

        # Go by what is on disk, not what was recorded: an unchanged url set
        # still has to replace whatever an earlier run failed to write.
        stored = set() if overwrite else self._stored_screenshot_indexes(rom)

        async def screenshot_path(idx: int, url_screenshot: str) -> str | None:
            path = self._get_screenshot_path(rom, str(idx))
            if str(idx) not in stored and not await self._store_screenshot(
                rom, url_screenshot, idx
            ):
                # Otherwise the old image at this index passes for the new one
                # on the next scan, and is never fetched again.
                if overwrite:
                    await self._discard_file(path)
                return None
            return path

        paths = await gather_all(
            *(screenshot_path(idx, url) for idx, url in enumerate(url_screenshots))
        )
        return [path for path in paths if path]

    async def remove_screenshots_past(self, rom: Rom, count: int) -> None:
        """Delete the stored screenshots indexed past a list of `count` urls.

        Callers run it once the new paths are saved, so a failed save never
        leaves the row listing deleted files.
        """
        for idx in self._stored_screenshot_indexes(rom):
            if idx.isdecimal() and int(idx) >= count:
                await self._discard_file(self._get_screenshot_path(rom, idx))

    # Manuals
    def manual_exists(self, rom: Rom) -> bool:
        """Check if rom manual exists in filesystem

        Args:
            rom: Rom object
        Returns
            True if manual exists in filesystem else False
        """
        full_path = self.validate_path(f"{rom.fs_resources_path}/manual")
        return any(
            (full_path / f"{rom.id}{ext}").is_file()
            for ext in ALLOWED_MANUAL_EXTENSIONS
        )

    async def _store_manual(self, rom: Rom, url_manual: str) -> None:
        manual_path = f"{rom.fs_resources_path}/manual"
        await self.make_directory(manual_path)

        # Handle local-file URIs from metadata handlers (gamelist, LaunchBox)
        if url_manual.startswith(LOCAL_FILE_SCHEMES):
            try:
                resolved = _resolve_local_file_uri(url_manual)
                if resolved is None or not await AnyioPath(resolved).exists():
                    log.warning(f"Manual file not found: {url_manual}")
                    return None
                await self.copy_file(
                    resolved, f"{manual_path}/{rom.id}.pdf", allow_link=True
                )
            except Exception as exc:
                log.error(f"Unable to copy manual file {url_manual}: {str(exc)}")
                await self._discard_file(f"{manual_path}/{rom.id}.pdf")
                return None
        else:
            # Handle HTTP URL
            httpx_client = ctx_httpx_client.get()
            try:
                async with (
                    media_download_slot(url_manual) as slot,
                    httpx_client.stream(
                        "GET", url_manual, timeout=slot.timeout
                    ) as response,
                ):
                    await slot.report_status(response.status_code)
                    if response.status_code == status.HTTP_200_OK:
                        if not _check_content_type(
                            response,
                            (
                                "application/pdf",
                                "application/force-download",
                                "application/octet-stream",
                            ),
                            "manual",
                        ):
                            return None

                        await self._write_response(
                            response, manual_path, f"{rom.id}.pdf", decode_gzip=True
                        )
            except _FETCH_ERRORS as exc:
                log.error(f"Unable to fetch manual at {url_manual}: {str(exc)}")
                return None
            except OSError as exc:
                log.error(f"Unable to write manual for {url_manual}: {str(exc)}")
                return None

    def _get_manual_path(self, rom: Rom) -> str | None:
        """Returns rom manual filesystem path adapted to frontend folder structure

        Args:
            rom: Rom object
        """
        full_path = self.validate_path(f"{rom.fs_resources_path}/manual")
        candidates = [
            candidate
            for ext in ALLOWED_MANUAL_EXTENSIONS
            if (candidate := full_path / f"{rom.id}{ext}").is_file()
        ]
        if not candidates:
            return None

        # Multiple allowed manuals can coexist (e.g. an uploaded `.md` and a
        # redownloaded `.pdf`). Pick the most recently written one, breaking
        # mtime ties by name so the result is deterministic.
        newest = max(candidates, key=lambda p: (p.stat().st_mtime, p.name))
        return str(newest.relative_to(self.base_path))

    async def get_manual(
        self, rom: Rom, overwrite: bool, url_manual: str | None
    ) -> str | None:
        if not url_manual or (not overwrite and self.manual_exists(rom)):
            return rom.path_manual or None

        # Download and store new manual
        await self._store_manual(rom, url_manual)
        return self._get_manual_path(rom)

    async def remove_manual(self, rom: Rom) -> None:
        await self.remove_directory(f"{rom.fs_resources_path}/manual")

    # Achievements
    async def store_achievement_image(self, url: str, path: str) -> None:
        httpx_client = ctx_httpx_client.get()
        directory, filename = os.path.split(path)

        if await self.file_exists(path):
            log.debug(f"Achievement image {path} already exists, skipping download")
            return

        downloaded = False
        try:
            async with (
                _achievement_image_limiter,
                httpx_client.stream("GET", url, timeout=120) as response,
            ):
                if response.status_code == status.HTTP_200_OK:
                    if not _check_content_type(
                        response, ("image/",), "achievement image"
                    ):
                        return

                    await self._write_response(response, directory, filename)
                    downloaded = True
        except _FETCH_ERRORS as exc:
            log.error(f"Unable to fetch achievement image at {url}: {str(exc)}")
        except OSError as exc:
            log.error(f"Unable to write achievement image for {url}: {str(exc)}")

        if downloaded:
            await self._refresh_webp_sibling(path)

    async def store_ra_badges(self, achievements: Iterable[dict[str, Any]]) -> None:
        """Fetch the normal and locked badge of every achievement."""
        # Keyed by path, since achievements can share a badge image.
        badges: dict[str, str] = {}
        for ach in achievements:
            for url_key, path_key in (
                ("badge_url_lock", "badge_path_lock"),
                ("badge_url", "badge_path"),
            ):
                if ach.get(url_key) and ach.get(path_key):
                    badges.setdefault(ach[path_key], ach[url_key])

        await gather_all(
            *(self.store_achievement_image(url, path) for path, url in badges.items())
        )

    async def store_steam_achievement_icons(
        self, rom: Rom, achievements: Iterable[dict[str, Any]]
    ) -> None:
        """Fetch the unlocked and locked icon of every Steam achievement."""
        icons: dict[str, str] = {}
        for ach in achievements:
            for url_key, file_key in (
                ("icon_url", "icon_file"),
                ("icon_gray_url", "icon_gray_file"),
            ):
                url = ach.get(url_key)
                path = steam_achievement_icon_path(
                    rom.platform_id, rom.id, ach.get(file_key)
                )
                if url and path:
                    icons.setdefault(path, url)

        await gather_all(
            *(self.store_achievement_image(url, path) for path, url in icons.items())
        )

    def get_ra_resources_path(self, platform_id: int, rom_id: int) -> str:
        return os.path.join(
            "roms",
            str(platform_id),
            str(rom_id),
            "retroachievements",
        )

    def get_ra_badges_path(self, platform_id: int, rom_id: int) -> str:
        return os.path.join(self.get_ra_resources_path(platform_id, rom_id), "badges")

    # Mixed media
    def get_media_resources_path(
        self,
        platform_id: int,
        rom_id: int,
        media_type: MetadataMediaType,
    ) -> str:
        return os.path.join("roms", str(platform_id), str(rom_id), media_type.value)

    async def get_hero(
        self, rom: Rom, overwrite: bool, url_hero: str | None
    ) -> tuple[str | None, bool]:
        """Store the rom's hero artwork.

        Returns:
            The path of the hero on disk, if any, and whether it is up to date
            with `url_hero`.
        """
        if not url_hero:
            return rom.path_hero or None, True

        folder = self.get_media_resources_path(
            rom.platform_id, rom.id, MetadataMediaType.HERO
        )
        path = f"{folder}/hero.png"
        fetch = overwrite or not await self.file_exists(path)
        if fetch:
            # Dropped before the write, so a scan killed before the new sibling
            # lands never leaves the old hero being served.
            await self._discard_webp_sibling(path)
        # A failed download keeps the hero that is already stored.
        stored = await self.store_media_file(url_hero, path, overwrite=overwrite)
        if not await self.file_exists(path):
            return None, False
        if fetch:
            await self._refresh_webp_sibling(path)
        return path, stored

    async def replace_matched_hero(self, rom: Rom, url_hero: str) -> dict[str, str]:
        """Swap the hero for the newly matched game's, dropping the old one even if none lands.

        Returns:
            The rom's new `url_hero` and `path_hero`.
        """
        changed = url_hero != rom.url_hero
        if changed or not url_hero:
            await self.remove_hero(rom)
        path_hero = None
        if url_hero:
            path_hero, _ = await self.get_hero(
                rom=rom, overwrite=changed, url_hero=url_hero
            )
        return {"url_hero": url_hero, "path_hero": path_hero or ""}

    async def remove_hero(self, rom: Rom) -> None:
        try:
            await self.remove_media_resources_path(
                rom.platform_id, rom.id, MetadataMediaType.HERO
            )
        except FileNotFoundError:
            pass

    async def store_media_file(
        self, url_media: str, dest_path: str, overwrite: bool = False
    ) -> bool:
        """Fetch a media file into ``dest_path``, keeping an existing one unless told to overwrite.

        Returns whether the requested media is on disk afterwards, so callers can
        stop recording a path for media that never landed.
        """
        directory, filename = os.path.split(dest_path)

        if not overwrite and await self.file_exists(dest_path):
            log.debug(f"Media file {dest_path} already exists, skipping download")
        else:
            # Ensure destination directory exists
            await self.make_directory(directory)

            # Handle local-file URIs from metadata handlers (gamelist, LaunchBox)
            if url_media.startswith(LOCAL_FILE_SCHEMES):
                try:
                    resolved = _resolve_local_file_uri(url_media)
                    if resolved is not None and await AnyioPath(resolved).exists():
                        await self.copy_file(resolved, dest_path, allow_link=True)
                except Exception as exc:
                    log.error(f"Unable to copy media file {url_media}: {str(exc)}")
                    await self._discard_file(dest_path)
                    return False
            else:
                # Handle HTTP URLs
                httpx_client = ctx_httpx_client.get()
                try:
                    async with (
                        media_download_slot(url_media) as slot,
                        httpx_client.stream(
                            "GET", url_media, timeout=slot.timeout
                        ) as response,
                    ):
                        await slot.report_status(response.status_code)
                        if response.status_code != status.HTTP_200_OK:
                            return False
                        if not _check_content_type(
                            response,
                            ("image/", "video/", "application/pdf"),
                            "media",
                        ):
                            return False

                        await self._write_response(
                            response, directory, filename, decode_gzip=True
                        )
                except _FETCH_ERRORS as exc:
                    log.error(f"Unable to fetch media file at {url_media}: {str(exc)}")
                    return False
                except OSError as exc:
                    log.error(f"Unable to write media file for {url_media}: {str(exc)}")
                    return False

        # Drop ScreenScraper's green "missing art" placeholder so a box face
        # (box-2D / box-2D-back / box-2D-side) falls back to the dark placeholder
        # rather than rendering bright green. Runs for pre-existing files too,
        # cleaning them up on rescan.
        if await self._discard_if_chroma_key(dest_path):
            return False

        # A local URI that resolved to nothing leaves no file behind without raising.
        return await self.file_exists(dest_path)

    async def _trim_logo(self, relative_path: str) -> bool:
        """Crop a stored logo to its visible pixels and return whether it changed."""
        full_path = self.validate_path(relative_path)
        lock = await self._get_file_lock(str(full_path))
        async with lock:
            trimmed = await asyncio.to_thread(_trim_transparent_border, full_path)
            if trimmed is None:
                return False
            await self._discard_webp_sibling(relative_path)
            # Saved to a temp file and swapped in, so a failed save keeps the
            # logo intact and a hardlinked source image is never cropped.
            try:
                async with self._atomic_write(full_path) as temp_path:
                    await asyncio.to_thread(trimmed.save, temp_path, format="PNG")
            except OSError as exc:
                log.error(
                    f"Unable to trim transparent border of {relative_path}: {str(exc)}"
                )
                return False
            return True

    @staticmethod
    def recorded_media(
        metadata: dict[str, Any], media_types: Iterable[MetadataMediaType]
    ) -> list[RecordedMedia]:
        """Every media file a provider metadata dict records a path for.

        Args:
            metadata: The provider dict. Beside each ``<type>_path`` and
                ``<type>_url``, a ``<type>_extra_discs`` list holds a ``path``
                and ``url`` per later disc.
            media_types: The types to look for; one listed twice counts once.

        Returns:
            One entry per recorded file.
        """
        recorded: list[RecordedMedia] = []
        for media_type in dict.fromkeys(media_types):
            path_key = f"{media_type.value}_path"
            if metadata.get(path_key):
                recorded.append(
                    RecordedMedia(
                        media_type,
                        metadata,
                        path_key,
                        metadata.get(f"{media_type.value}_url"),
                    )
                )
            recorded += [
                RecordedMedia(media_type, disc, "path", disc.get("url"))
                for disc in metadata.get(f"{media_type.value}_extra_discs") or []
                if disc.get("path")
            ]
        return recorded

    async def remove_recorded_media(
        self,
        platform_id: int,
        rom_id: int,
        metadata: dict[str, Any],
        media_types: Iterable[MetadataMediaType],
    ) -> None:
        """Delete the media files a provider dict records for a rom.

        Args:
            platform_id: The rom's platform.
            rom_id: The rom.
            metadata: The provider dict whose files go.
            media_types: The types to delete.
        """
        for media in self.recorded_media(metadata, media_types):
            try:
                if media.owner is metadata:
                    await self.remove_media_resources_path(
                        platform_id, rom_id, media.media_type
                    )
                else:
                    # A later disc shares its type's folder with other
                    # providers' files, so only the disc's own file goes.
                    await self._remove_media_file(media.path)
            except FileNotFoundError:
                pass

    async def remove_stale_media(
        self,
        previous: Sequence[dict[str, Any] | None],
        current: Sequence[dict[str, Any] | None],
        refetched: Sequence[Container[MetadataMediaType]],
    ) -> None:
        """Delete stored media nothing records, or whose owner or source changed.

        Args:
            previous: Every provider's dict before the scan, highest priority first.
            current: The same providers' dicts after it, in that order.
            refetched: The types each provider stores again in this pass, in
                that order. A changed file is kept when its new owner won't
                fetch it, so its recorded path never points at nothing.
        """

        def claims(dicts: Sequence[dict[str, Any] | None]) -> dict[str, _PathClaim]:
            # A shared path holds the file of the first provider that records it.
            owned: dict[str, _PathClaim] = {}
            for provider, metadata in enumerate(dicts):
                # Every type: a provider records no path for one no longer preferred.
                for media in self.recorded_media(metadata or {}, MetadataMediaType):
                    owned.setdefault(
                        media.path, _PathClaim(provider, media.url, media.media_type)
                    )
            return owned

        after = claims(current)
        stale = [
            path
            for path, before in claims(previous).items()
            if (claim := after.get(path)) is None
            or (
                claim.media_type in refetched[claim.provider]
                # A current claim without a URL keeps what its provider stored.
                and (
                    claim.provider != before.provider
                    or claim.url not in (None, before.url)
                )
            )
        ]
        for path in stale:
            await self._remove_media_file(path)

    async def store_metadata_media(
        self,
        metadata: dict[str, Any],
        media_types: Iterable[MetadataMediaType],
        url_transform: Callable[[str], str] | None = None,
    ) -> bool:
        """Fetch every recorded media file of a provider metadata dict.

        Providers record where each media file should live before it's fetched,
        so a failed download (or discarded placeholder art) would otherwise leave
        the dict pointing at a file that isn't there. Every ``*_path`` left in the
        dict afterwards points at a file that exists; the rest are cleared, and
        the ``*_url`` is kept so a later scan can retry. Returns whether the dict
        was modified.
        """

        async def store(
            media_type: MetadataMediaType, media_path: str, media_url: str | None
        ) -> bool:
            existed = await self.file_exists(media_path)
            if media_url:
                stored = await self.store_media_file(
                    url_transform(media_url) if url_transform else media_url,
                    media_path,
                )
            else:
                # Nothing to fetch from, so the path only holds if an earlier
                # scan already stored the file.
                stored = existed
            # Also runs for logos already on disk, trimming them on rescan.
            trimmed = (
                stored
                and media_type == MetadataMediaType.LOGO
                and await self._trim_logo(media_path)
            )
            if stored and (not existed or trimmed):
                await self._refresh_webp_sibling(media_path)
            return stored

        targets = self.recorded_media(metadata, media_types)
        stored = await gather_all(
            *(store(media.media_type, media.path, media.url) for media in targets)
        )
        for media, ok in zip(targets, stored, strict=True):
            if not ok:
                media.owner[media.key] = None
        return not all(stored)

    async def remove_media_resources_path(
        self,
        platform_id: int,
        rom_id: int,
        media_type: MetadataMediaType,
    ) -> None:
        await self.remove_directory(
            self.get_media_resources_path(platform_id, rom_id, media_type)
        )
