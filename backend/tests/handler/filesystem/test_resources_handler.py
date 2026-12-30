import asyncio
import errno
import os
import struct
import threading
import zlib
from collections.abc import AsyncIterator, Container
from io import BytesIO
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, Mock, patch

import httpx2
import pytest
from anyio import Path as AnyioPath
from fastapi import HTTPException
from PIL import Image, ImageFile, ImageSequence
from PIL.PngImagePlugin import Blend
from pytest_mock import MockerFixture
from tests.concurrency_stubs import InFlight
from tests.utils.test_images import (
    DURATIONS,
    FRAME_SIZE,
    animated_image_bytes,
    encode_animation,
    jxl_image_bytes,
    png_header_bytes,
    truncated_animation_bytes,
)

import adapters.services.screenscraper as ss_module
import handler.filesystem.resources_handler as resources_module
from adapters.services.screenscraper import (
    SS_DEFAULT_MAX_THREADS,
    SS_DEFAULT_MEDIA_TIMEOUT,
)
from config import RESOURCES_BASE_PATH
from config.config_manager import MetadataMediaType
from handler.filesystem.base_handler import CoverSize
from handler.filesystem.resources_handler import (
    ACHIEVEMENT_IMAGE_MAX_CONCURRENCY,
    FSResourcesHandler,
    _check_content_type,
    _content_type_essence,
    _is_chroma_key_placeholder,
    _trim_transparent_border,
)
from models.collection import Collection
from models.rom import Rom
from utils.context import initialize_context
from utils.images import WEBP_QUALITY, frame_durations
from utils.rate_limiter import ConcurrencyLimiter, RateLimiter


class TestContentTypeEssence:
    """Tests for the _content_type_essence helper."""

    def test_simple_mime_type(self):
        assert _content_type_essence("image/png") == "image/png"

    def test_with_charset_parameter(self):
        assert _content_type_essence("text/html; charset=utf-8") == "text/html"

    def test_with_multiple_parameters(self):
        assert (
            _content_type_essence("text/html; charset=utf-8; boundary=something")
            == "text/html"
        )

    def test_leading_whitespace(self):
        assert _content_type_essence("  image/jpeg") == "image/jpeg"

    def test_trailing_whitespace(self):
        assert _content_type_essence("image/jpeg  ") == "image/jpeg"

    def test_whitespace_around_semicolon(self):
        assert _content_type_essence("image/jpeg ; charset=utf-8") == "image/jpeg"

    def test_uppercase_normalized_to_lower(self):
        assert _content_type_essence("Image/PNG") == "image/png"

    def test_mixed_case_with_params(self):
        assert (
            _content_type_essence("Application/PDF; charset=utf-8") == "application/pdf"
        )

    def test_utf8_bom_prefix(self):
        assert _content_type_essence("\ufeffimage/png") == "image/png"

    def test_utf8_bom_with_params(self):
        assert (
            _content_type_essence("\ufeffapplication/pdf; charset=utf-8")
            == "application/pdf"
        )

    def test_empty_string(self):
        assert _content_type_essence("") == ""

    def test_none_like_empty(self):
        """Falsy input returns empty string."""
        assert _content_type_essence("") == ""

    def test_only_whitespace(self):
        assert _content_type_essence("   ") == ""

    def test_octet_stream(self):
        assert (
            _content_type_essence("application/octet-stream")
            == "application/octet-stream"
        )

    def test_force_download(self):
        assert (
            _content_type_essence("application/force-download")
            == "application/force-download"
        )


class TestCheckContentType:
    """Tests for the _check_content_type helper."""

    @staticmethod
    def _make_response(content_type: str | None) -> httpx2.Response:
        headers = {}
        if content_type is not None:
            headers["content-type"] = content_type
        return httpx2.Response(200, headers=headers)

    def test_valid_image_prefix(self):
        resp = self._make_response("image/png")
        assert _check_content_type(resp, ("image/",), "cover") is True

    def test_valid_image_with_charset(self):
        resp = self._make_response("image/jpeg; charset=utf-8")
        assert _check_content_type(resp, ("image/",), "cover") is True

    def test_valid_pdf(self):
        resp = self._make_response("application/pdf")
        assert (
            _check_content_type(
                resp,
                ("application/pdf", "application/octet-stream"),
                "manual",
            )
            is True
        )

    def test_valid_octet_stream(self):
        resp = self._make_response("application/octet-stream")
        assert (
            _check_content_type(
                resp,
                ("application/pdf", "application/octet-stream"),
                "manual",
            )
            is True
        )

    def test_wrong_content_type(self):
        resp = self._make_response("text/html")
        assert _check_content_type(resp, ("image/",), "cover") is False

    def test_missing_header(self):
        resp = self._make_response(None)
        assert _check_content_type(resp, ("image/",), "cover") is False

    def test_empty_header(self):
        resp = self._make_response("")
        assert _check_content_type(resp, ("image/",), "cover") is False

    def test_leading_whitespace_still_matches(self):
        resp = self._make_response("  image/png")
        assert _check_content_type(resp, ("image/",), "cover") is True

    def test_bom_still_matches(self):
        # httpx rejects non-ASCII header values, so mock the response
        resp = Mock(spec=httpx2.Response)
        resp.headers = {"content-type": "\ufeffimage/png"}
        assert _check_content_type(resp, ("image/",), "cover") is True

    def test_case_insensitive(self):
        resp = self._make_response("Image/PNG")
        assert _check_content_type(resp, ("image/",), "cover") is True


# Sub-1000px covers shrink by 0.4
SMALL_FRAME_SIZE = (int(FRAME_SIZE[0] * 0.4), int(FRAME_SIZE[1] * 0.4))


class TestFSResourcesHandler:
    """Test suite for FSResourcesHandler class"""

    @pytest.fixture
    def handler(self):
        return FSResourcesHandler()

    @pytest.fixture
    def rom(self):
        """Create a mock ROM object for testing"""
        rom = Mock(spec=Rom)
        rom.id = 1
        rom.platform_id = 1
        rom.fs_resources_path = "roms/1/1"
        return rom

    def test_init_uses_resources_base_path(self, handler: FSResourcesHandler):
        """Test that FSResourcesHandler initializes with RESOURCES_BASE_PATH"""
        assert handler.base_path == Path(RESOURCES_BASE_PATH).resolve()

    def test_get_platform_resources_path(self, handler: FSResourcesHandler):
        """Test get_platform_resources_path method"""
        platform_id = 1
        result = handler.get_platform_resources_path(platform_id)
        expected = os.path.join("roms", "1")
        assert result == expected

    def test_get_platform_resources_path_different_ids(
        self, handler: FSResourcesHandler
    ):
        """Test get_platform_resources_path with different platform IDs"""
        test_ids = [1, 42, 123, 999]
        for platform_id in test_ids:
            result = handler.get_platform_resources_path(platform_id)
            expected = os.path.join("roms", str(platform_id))
            assert result == expected

    def test_cover_exists_no_cover(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        """Test cover_exists when no cover exists"""
        # Point at an isolated empty tree so a cover leaked by another test
        # (shared RESOURCES_BASE_PATH) can't make this assertion flaky.
        handler.base_path = tmp_path
        assert not handler.cover_exists(rom, CoverSize.SMALL)
        assert not handler.cover_exists(rom, CoverSize.BIG)

    def test_cover_exists_with_existing_covers(self, handler: FSResourcesHandler):
        """Test cover_exists with existing covers from the test data"""
        # Use existing test data structure - check directories that might exist
        # Check platform 35, rom 35 (from the find output we saw earlier)
        rom = Mock(spec=Rom)
        rom.id = 35
        rom.platform_id = 35
        rom.fs_resources_path = "roms/35/35"

        # These might exist based on the test data structure
        small_exists = handler.cover_exists(rom, CoverSize.SMALL)
        big_exists = handler.cover_exists(rom, CoverSize.BIG)

        # We can't guarantee they exist, so just test the method works
        assert isinstance(small_exists, bool)
        assert isinstance(big_exists, bool)

    def test_resize_cover_to_small_high_resolution(self, handler: FSResourcesHandler):
        """Test resize_cover_to_small with high resolution image"""
        # Create a mock image with high resolution
        mock_image = Mock()
        mock_image.height = 1500
        mock_image.width = 1000
        mock_image.resize.return_value = mock_image

        save_path = "/tmp/test_small.png"

        handler.resize_cover_to_small(mock_image, save_path)

        # Should use 0.2 ratio for high resolution
        expected_width = int(1000 * 0.2)
        expected_height = int(1500 * 0.2)
        mock_image.resize.assert_called_once_with((expected_width, expected_height))
        mock_image.save.assert_called_once_with(save_path)

    def test_resize_cover_to_small_low_resolution(self, handler: FSResourcesHandler):
        """Test resize_cover_to_small with low resolution image"""
        # Create a mock image with low resolution
        mock_image = Mock()
        mock_image.height = 800
        mock_image.width = 600
        mock_image.resize.return_value = mock_image

        save_path = "/tmp/test_small.png"

        handler.resize_cover_to_small(mock_image, save_path)

        # Should use 0.4 ratio for low resolution
        expected_width = int(600 * 0.4)
        expected_height = int(800 * 0.4)
        mock_image.resize.assert_called_once_with((expected_width, expected_height))
        mock_image.save.assert_called_once_with(save_path)

    @pytest.mark.parametrize("fmt", ["GIF", "PNG", "WEBP", "AVIF"])
    def test_resize_cover_to_small_keeps_animation(
        self, handler: FSResourcesHandler, tmp_path: Path, fmt: str
    ):
        # Downloaded covers are stored as .png whatever the provider served
        save_path = tmp_path / "small.png"

        with Image.open(BytesIO(animated_image_bytes(fmt))) as img:
            handler.resize_cover_to_small(img, save_path=str(save_path))

        with Image.open(save_path) as small:
            assert small.format == "WEBP"
            assert small.size == SMALL_FRAME_SIZE
            assert frame_durations(small) == DURATIONS

    def test_resize_cover_to_small_encodes_animation_at_the_webp_quality(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        with (
            Image.open(BytesIO(animated_image_bytes("GIF"))) as img,
            patch.object(Image.Image, "save", autospec=True) as save,
        ):
            handler.resize_cover_to_small(img, save_path=str(tmp_path / "small.png"))

        assert save.call_args.kwargs["quality"] == WEBP_QUALITY

    @pytest.mark.parametrize(
        "fmt, source_params",
        [
            ("GIF", {"disposal": 2}),
            ("AVIF", {}),
            ("PNG", {"blend": [Blend.OP_OVER, Blend.OP_SOURCE, Blend.OP_SOURCE]}),
        ],
    )
    def test_resize_cover_to_small_clears_vacated_pixels(
        self,
        handler: FSResourcesHandler,
        tmp_path: Path,
        fmt: str,
        source_params: dict[str, Any],
    ):
        # A sprite moving over a transparent background must not leave a trail
        frames = []
        for i in range(3):
            frame = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
            frame.paste((255, 0, 0, 255), (i * 30, 0, i * 30 + 30, 30))
            frames.append(frame)
        source = encode_animation(frames, fmt, [100] * len(frames), **source_params)
        save_path = tmp_path / "small.png"

        with Image.open(BytesIO(source)) as img:
            handler.resize_cover_to_small(img, save_path=str(save_path))

        with Image.open(save_path) as small:
            alphas = []
            for frame in ImageSequence.Iterator(small):
                pixel = frame.convert("RGBA").getpixel((2, 2))
                assert isinstance(pixel, tuple)
                alphas.append(pixel[3])
        assert alphas == [255, 0, 0]

    def test_resize_cover_to_small_damaged_animation(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        save_path = tmp_path / "small.gif"

        with Image.open(BytesIO(truncated_animation_bytes("GIF"))) as img:
            handler.resize_cover_to_small(img, save_path=str(save_path))

        with Image.open(save_path) as small:
            assert getattr(small, "n_frames", 1) == 1
            assert small.size == SMALL_FRAME_SIZE

    async def test_store_artwork_keeps_animation(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        data = animated_image_bytes("GIF")

        with patch(
            "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
            False,
        ):
            path_cover_l, path_cover_s = await handler.store_artwork(
                rom, BytesIO(data), "gif"
            )

        assert path_cover_l is not None and path_cover_s is not None
        assert (tmp_path / path_cover_l).read_bytes() == data
        with Image.open(tmp_path / path_cover_s) as small:
            assert small.format == "WEBP"
            assert frame_durations(small) == DURATIONS

    async def test_store_artwork_reencodes_jpeg_xl_as_png(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path

        with patch(
            "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
            False,
        ):
            path_cover_l, path_cover_s = await handler.store_artwork(
                rom, BytesIO(jxl_image_bytes()), "png"
            )

        assert path_cover_l is not None and path_cover_l.endswith("big.png")
        assert path_cover_s is not None
        with Image.open(tmp_path / path_cover_l) as big:
            assert big.format == "PNG"
            assert big.size == FRAME_SIZE
        assert (tmp_path / path_cover_s).is_file()

    async def test_store_artwork_leaves_the_event_loop_free(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        threads: set[int] = set()
        opened = Image.open

        def record(*args: Any, **kwargs: Any) -> Any:
            threads.add(threading.get_ident())
            return opened(*args, **kwargs)

        with patch.object(Image, "open", record):
            paths = await handler.store_artwork(
                rom, BytesIO(_png_bytes((64, 64))), "png"
            )

        assert None not in paths
        assert threads
        assert threading.get_ident() not in threads

    @pytest.mark.parametrize("size", [(1, 1), (1, 4000), (4000, 1)])
    async def test_store_artwork_keeps_a_thin_cover_a_pixel_wide(
        self,
        handler: FSResourcesHandler,
        rom: Rom,
        tmp_path: Path,
        size: tuple[int, int],
    ):
        handler.base_path = tmp_path

        _, path_cover_s = await handler.store_artwork(
            rom, BytesIO(_png_bytes(size)), "png"
        )

        assert path_cover_s is not None
        with Image.open(tmp_path / path_cover_s) as small:
            assert min(small.size) == 1

    async def test_store_artwork_rejects_a_corrupt_jpeg_xl(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        data = jxl_image_bytes()

        paths = await handler.store_artwork(rom, BytesIO(data[: len(data) // 2]), "png")

        assert paths == (None, None)

    def test_get_cover_path_no_cover(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        """Test _get_cover_path when no cover exists"""
        handler.base_path = tmp_path
        result_small = handler._get_cover_path(rom, CoverSize.SMALL)
        result_big = handler._get_cover_path(rom, CoverSize.BIG)

        assert result_small is None
        assert result_big is None

    def test_get_cover_path_with_existing_cover(self, handler: FSResourcesHandler):
        """Test _get_cover_path with existing cover files"""
        # Use test data that might exist
        rom = Mock(spec=Rom)
        rom.id = 27
        rom.platform_id = 27
        rom.fs_resources_path = "roms/27/27"

        # Test both sizes
        small_path = handler._get_cover_path(rom, CoverSize.SMALL)
        big_path = handler._get_cover_path(rom, CoverSize.BIG)

        # If paths exist, they should be relative to base path
        if small_path:
            assert not os.path.isabs(small_path)
            assert "small" in small_path
        if big_path:
            assert not os.path.isabs(big_path)
            assert "big" in big_path

    @pytest.mark.asyncio
    async def test_get_cover_no_entity(self, handler: FSResourcesHandler):
        """Test get_cover with no entity"""
        result = await handler.get_cover(None, False, "http://example.com/cover.png")
        assert result == (None, None)

    @pytest.mark.asyncio
    async def test_get_cover_no_url(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        """Test get_cover with no URL"""
        handler.base_path = tmp_path
        result = await handler.get_cover(rom, False, None)
        # Should return empty strings since no covers exist and no URL provided
        assert result == (None, None)

    async def test_remove_cover_no_entity(self, handler: FSResourcesHandler):
        """Test remove_cover with no entity"""
        result = await handler.remove_cover(None)
        assert result == {"path_cover_s": "", "path_cover_l": ""}

    async def test_remove_cover_with_entity(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        """Test remove_cover with entity"""
        with patch.object(handler, "remove_directory") as mock_remove:
            result = await handler.remove_cover(rom)

            mock_remove.assert_called_once_with(f"{rom.fs_resources_path}/cover")
            assert result == {"path_cover_s": "", "path_cover_l": ""}

    async def test_build_artwork_path(self, handler: FSResourcesHandler, rom: Rom):
        """Test build_artwork_path method"""
        file_ext = "png"

        with patch.object(handler, "make_directory") as mock_make_dir:
            with patch.object(handler, "validate_path") as mock_validate:
                mock_validate.side_effect = lambda x: Path(x)

                path_cover_l, path_cover_s = await handler._build_artwork_path(
                    rom, file_ext
                )

                expected_cover_path = f"{rom.fs_resources_path}/cover"
                expected_big_path = f"{expected_cover_path}/big.{file_ext}"
                expected_small_path = f"{expected_cover_path}/small.{file_ext}"

                mock_make_dir.assert_called_once_with(expected_cover_path)
                assert str(path_cover_l) == expected_big_path
                assert str(path_cover_s) == expected_small_path

    async def test_build_artwork_path_different_extensions(
        self, handler: FSResourcesHandler, rom
    ):
        """Test build_artwork_path with different file extensions"""
        extensions = ["png", "jpg", "jpeg", "gif", "webp"]

        for ext in extensions:
            with patch.object(handler, "make_directory"):
                with patch.object(handler, "validate_path") as mock_validate:
                    mock_validate.side_effect = lambda x: Path(x)

                    path_cover_l, path_cover_s = await handler._build_artwork_path(
                        rom, ext
                    )

                    # Check that the extension is properly included
                    assert str(path_cover_l).endswith(f"big.{ext}")
                    assert str(path_cover_s).endswith(f"small.{ext}")

    def test_get_screenshot_path(self, handler: FSResourcesHandler, rom: Rom):
        """Test _get_screenshot_path method"""
        idx = "0"
        result = handler._get_screenshot_path(rom, idx)
        expected = f"{rom.fs_resources_path}/screenshots/{idx}.jpg"
        assert result == expected

    def test_get_screenshot_path_different_indices(
        self, handler: FSResourcesHandler, rom
    ):
        """Test _get_screenshot_path with different indices"""
        indices = ["0", "1", "2", "10", "99"]

        for idx in indices:
            result = handler._get_screenshot_path(rom, idx)
            expected = f"{rom.fs_resources_path}/screenshots/{idx}.jpg"
            assert result == expected

    @pytest.mark.asyncio
    async def test_get_rom_screenshots_no_urls(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        """Test get_rom_screenshots with no URLs"""
        result = await handler.get_rom_screenshots(rom, True, None)
        assert result == rom.path_screenshots

        result = await handler.get_rom_screenshots(rom, True, [])
        assert result == rom.path_screenshots

    @pytest.mark.asyncio
    async def test_get_rom_screenshots_with_urls(
        self, handler: FSResourcesHandler, rom, tmp_path
    ):
        """Test get_rom_screenshots with URLs"""
        handler.base_path = tmp_path
        urls = [
            "http://example.com/screenshot1.jpg",
            "http://example.com/screenshot2.jpg",
        ]

        # Only screenshots that reached the disk get a recorded path, so the
        # stand-in has to write them.
        async def store(_rom, _url, idx):
            directory = tmp_path / f"{rom.fs_resources_path}/screenshots"
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"{idx}.jpg").write_bytes(b"jpeg")
            return True

        with patch.object(
            handler, "_store_screenshot", side_effect=store
        ) as mock_store:
            result = await handler.get_rom_screenshots(rom, True, urls)

            # Should call _store_screenshot for each URL
            assert mock_store.call_count == 2
            mock_store.assert_any_call(rom, urls[0], 0)
            mock_store.assert_any_call(rom, urls[1], 1)

            # Should return paths for each screenshot
            expected_paths = [
                f"{rom.fs_resources_path}/screenshots/0.jpg",
                f"{rom.fs_resources_path}/screenshots/1.jpg",
            ]
            assert result == expected_paths

    @pytest.mark.asyncio
    async def test_get_rom_screenshots_leaves_indexes_past_a_shorter_list(
        self, handler: FSResourcesHandler, rom, tmp_path
    ):
        handler.base_path = tmp_path
        directory = tmp_path / f"{rom.fs_resources_path}/screenshots"
        directory.mkdir(parents=True)
        for name in ("0.jpg", "1.jpg"):
            (directory / name).write_bytes(b"jpeg")

        with patch.object(handler, "_store_screenshot", return_value=True):
            result = await handler.get_rom_screenshots(
                rom, True, ["http://example.com/only.jpg"]
            )

        assert result == [f"{rom.fs_resources_path}/screenshots/0.jpg"]
        assert (directory / "1.jpg").exists()

    @pytest.mark.asyncio
    async def test_remove_screenshots_past_removes_only_numbered_leftovers(
        self, handler: FSResourcesHandler, rom, tmp_path
    ):
        handler.base_path = tmp_path
        directory = tmp_path / f"{rom.fs_resources_path}/screenshots"
        directory.mkdir(parents=True)
        for name in ("0.jpg", "1.jpg", "2.jpg", "cover.jpg"):
            (directory / name).write_bytes(b"jpeg")

        await handler.remove_screenshots_past(rom, 1)

        assert sorted(path.name for path in directory.iterdir()) == [
            "0.jpg",
            "cover.jpg",
        ]

    @pytest.mark.asyncio
    async def test_remove_screenshots_past_survives_a_leftover_it_cannot_remove(
        self, handler: FSResourcesHandler, rom, tmp_path
    ):
        handler.base_path = tmp_path
        directory = tmp_path / f"{rom.fs_resources_path}/screenshots"
        directory.mkdir(parents=True)
        (directory / "1.jpg").write_bytes(b"jpeg")

        with patch.object(handler, "remove_file", side_effect=PermissionError("ro")):
            await handler.remove_screenshots_past(rom, 1)

        assert (directory / "1.jpg").exists()

    def test_manual_exists_no_manual(self, handler: FSResourcesHandler, rom: Rom):
        """Test manual_exists when no manual exists"""
        assert not handler.manual_exists(rom)

    def test_get_manual_path_no_manual(self, handler: FSResourcesHandler, rom: Rom):
        """Test _get_manual_path when no manual exists"""
        result = handler._get_manual_path(rom)
        assert result is None

    @pytest.mark.parametrize("ext", [".pdf", ".md", ".txt"])
    def test_manual_exists_finds_extension(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path, ext: str
    ):
        """manual_exists locates both PDF and Markdown manuals."""
        handler.base_path = tmp_path
        manual_dir = tmp_path / rom.fs_resources_path / "manual"
        manual_dir.mkdir(parents=True)
        (manual_dir / f"{rom.id}{ext}").write_bytes(b"manual")

        assert handler.manual_exists(rom)

    @pytest.mark.parametrize("ext", [".pdf", ".md", ".txt"])
    def test_get_manual_path_finds_extension(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path, ext: str
    ):
        """_get_manual_path returns the relative path for PDF and Markdown."""
        handler.base_path = tmp_path
        manual_dir = tmp_path / rom.fs_resources_path / "manual"
        manual_dir.mkdir(parents=True)
        (manual_dir / f"{rom.id}{ext}").write_bytes(b"manual")

        result = handler._get_manual_path(rom)
        assert result == f"{rom.fs_resources_path}/manual/{rom.id}{ext}"

    @pytest.mark.parametrize("ext", [".part", ".bak", ".tmp", ".exe"])
    def test_manual_exists_ignores_disallowed_extensions(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path, ext: str
    ):
        """Files that aren't an allowed manual document must not count as manuals."""
        handler.base_path = tmp_path
        manual_dir = tmp_path / rom.fs_resources_path / "manual"
        manual_dir.mkdir(parents=True)
        (manual_dir / f"{rom.id}{ext}").write_bytes(b"not a manual")

        assert not handler.manual_exists(rom)
        assert handler._get_manual_path(rom) is None

    def test_get_manual_path_prefers_newest_when_multiple_exist(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        """When several allowed manuals coexist, the newest one wins."""
        handler.base_path = tmp_path
        manual_dir = tmp_path / rom.fs_resources_path / "manual"
        manual_dir.mkdir(parents=True)

        older = manual_dir / f"{rom.id}.md"
        newer = manual_dir / f"{rom.id}.pdf"
        older.write_bytes(b"old manual")
        newer.write_bytes(b"new manual")
        os.utime(older, (1000, 1000))
        os.utime(newer, (2000, 2000))

        result = handler._get_manual_path(rom)
        assert result == f"{rom.fs_resources_path}/manual/{rom.id}.pdf"

    @pytest.mark.asyncio
    async def test_get_manual_no_url(self, handler: FSResourcesHandler, rom: Rom):
        """Test get_manual with no URL"""
        result = await handler.get_manual(rom, False, None)
        assert result is rom.path_manual

    @pytest.mark.asyncio
    async def test_get_manual_with_url_no_overwrite(
        self, handler: FSResourcesHandler, rom
    ):
        """Test get_manual with URL but no overwrite when manual doesn't exist"""
        url = "http://example.com/manual.pdf"

        with patch.object(handler, "_store_manual") as mock_store:
            with patch.object(handler, "manual_exists") as mock_exists:
                mock_exists.return_value = False

                await handler.get_manual(rom, False, url)

                # Should call _store_manual since manual doesn't exist
                mock_store.assert_called_once_with(rom, url)

    @pytest.mark.asyncio
    async def test_get_manual_with_overwrite(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        """Test get_manual with overwrite enabled"""
        url = "http://example.com/manual.pdf"

        with patch.object(handler, "_store_manual") as mock_store:
            await handler.get_manual(rom, True, url)

            # Should call _store_manual regardless of existence
            mock_store.assert_called_once_with(rom, url)

    def test_get_ra_resources_path(self, handler: FSResourcesHandler):
        """Test get_ra_resources_path method"""
        platform_id = 1
        rom_id = 42

        result = handler.get_ra_resources_path(platform_id, rom_id)
        expected = os.path.join("roms", "1", "42", "retroachievements")
        assert result == expected

    def test_get_ra_resources_path_different_ids(self, handler: FSResourcesHandler):
        """Test get_ra_resources_path with different IDs"""
        test_cases = [(1, 1), (42, 123), (999, 456), (10, 999)]

        for platform_id, rom_id in test_cases:
            result = handler.get_ra_resources_path(platform_id, rom_id)
            expected = os.path.join(
                "roms", str(platform_id), str(rom_id), "retroachievements"
            )
            assert result == expected

    def test_get_ra_badges_path(self, handler: FSResourcesHandler):
        """Test get_ra_badges_path method"""
        platform_id = 1
        rom_id = 42

        result = handler.get_ra_badges_path(platform_id, rom_id)
        expected = os.path.join("roms", "1", "42", "retroachievements", "badges")
        assert result == expected

    def test_get_ra_badges_path_different_ids(self, handler: FSResourcesHandler):
        """Test get_ra_badges_path with different IDs"""
        test_cases = [(1, 1), (42, 123), (999, 456), (10, 999)]

        for platform_id, rom_id in test_cases:
            result = handler.get_ra_badges_path(platform_id, rom_id)
            expected = os.path.join(
                "roms", str(platform_id), str(rom_id), "retroachievements", "badges"
            )
            assert result == expected

    def test_integration_with_base_handler_methods(self, handler: FSResourcesHandler):
        """Test that FSResourcesHandler properly inherits from FSHandler"""
        # Test that handler has base methods
        assert hasattr(handler, "validate_path")
        assert hasattr(handler, "make_directory")
        assert hasattr(handler, "remove_directory")
        assert hasattr(handler, "write_file_streamed")
        assert hasattr(handler, "file_exists")
        assert hasattr(handler, "stream_file")

    def test_cover_size_enum_values(self, handler: FSResourcesHandler, rom: Rom):
        """Test that cover size enum values are handled correctly"""
        # Test that the enum values are used correctly in path construction
        with patch.object(handler, "validate_path") as mock_validate:
            mock_validate.return_value = Path("test_path")

            # Test SMALL size
            handler._get_cover_path(rom, CoverSize.SMALL)
            # Should look for files with "small" in the name
            call_args = mock_validate.call_args[0][0]
            assert "cover" in call_args

            # Test BIG size
            handler._get_cover_path(rom, CoverSize.BIG)
            call_args = mock_validate.call_args[0][0]
            assert "cover" in call_args

    def test_path_construction_consistency(self, handler: FSResourcesHandler):
        """Test that path construction is consistent across methods"""
        platform_id = 1
        rom_id = 42

        # Test platform resources path
        platform_path = handler.get_platform_resources_path(platform_id)
        assert platform_path.endswith(f"roms/{platform_id}")

        # Test RA base path
        ra_base = handler.get_ra_resources_path(platform_id, rom_id)
        assert ra_base.startswith(f"roms/{platform_id}/{rom_id}")

        # Test RA badges path
        ra_badges = handler.get_ra_badges_path(platform_id, rom_id)
        assert ra_badges.startswith(f"roms/{platform_id}/{rom_id}")
        assert ra_badges.endswith("badges")

    def test_entity_types_handling(self, rom, handler: FSResourcesHandler):
        """Test that both Rom and Collection entities are handled correctly"""
        collection = Mock(spec=Collection)
        collection.id = 1
        collection.fs_resources_path = "collections/1"

        # Both should work with cover_exists
        rom_result = handler.cover_exists(rom, CoverSize.SMALL)
        collection_result = handler.cover_exists(collection, CoverSize.SMALL)

        assert isinstance(rom_result, bool)
        assert isinstance(collection_result, bool)

    def test_error_handling_edge_cases(self, handler: FSResourcesHandler):
        """Test error handling for edge cases"""
        # Test with invalid path
        invalid_entity = Mock()
        invalid_entity.fs_resources_path = ""

        # Should raise a ValueError
        with pytest.raises(ValueError):
            handler.cover_exists(invalid_entity, CoverSize.SMALL)

    def test_existing_resources_structure(self, handler: FSResourcesHandler):
        """Test with the existing resources structure in romm_test"""
        # Test that the handler can work with the existing directory structure
        # without creating new files

        # Test platform resources path with existing structure
        platform_path = handler.get_platform_resources_path(35)
        assert isinstance(platform_path, str)
        assert "roms" in platform_path
        assert "35" in platform_path

        # Test RA paths with existing structure
        ra_base = handler.get_ra_resources_path(35, 35)
        ra_badges = handler.get_ra_badges_path(35, 35)

        assert isinstance(ra_base, str)
        assert isinstance(ra_badges, str)
        assert "retroachievements" in ra_base
        assert "badges" in ra_badges

    @pytest.mark.asyncio
    async def test_failed_screenshot_is_not_recorded(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        # Recording a path for a screenshot that never landed points the
        # database at a missing file, and the gallery at a broken image.
        handler.base_path = tmp_path

        async def store_only_the_first(_rom, _url, idx):
            if idx != 0:
                return False
            path = tmp_path / "roms/1/1/screenshots"
            path.mkdir(parents=True, exist_ok=True)
            (path / "0.jpg").write_bytes(b"jpeg")
            return True

        with patch.object(
            handler, "_store_screenshot", side_effect=store_only_the_first
        ):
            paths = await handler.get_rom_screenshots(
                rom=rom,
                overwrite=True,
                url_screenshots=["http://x/a.jpg", "http://x/b.jpg"],
            )

        assert paths == ["roms/1/1/screenshots/0.jpg"]

    @pytest.mark.asyncio
    async def test_failed_overwrite_removes_the_old_screenshot(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        handler.base_path = tmp_path
        screenshots = tmp_path / "roms/1/1/screenshots"
        screenshots.mkdir(parents=True)
        (screenshots / "0.jpg").write_bytes(b"old")
        (screenshots / "1.jpg").write_bytes(b"old")

        async def fail_the_second(_rom, _url, idx):
            if idx == 1:
                return False
            (screenshots / "0.jpg").write_bytes(b"new")
            return True

        with patch.object(handler, "_store_screenshot", side_effect=fail_the_second):
            paths = await handler.get_rom_screenshots(
                rom=rom,
                overwrite=True,
                url_screenshots=["http://x/b.jpg", "http://x/a.jpg"],
            )

        assert paths == ["roms/1/1/screenshots/0.jpg"]
        assert (screenshots / "0.jpg").read_bytes() == b"new"
        assert not (screenshots / "1.jpg").exists()

    @pytest.mark.asyncio
    async def test_only_the_missing_screenshot_is_fetched(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        # The url set is unchanged after a partial failure, so the gap is only
        # visible on disk.
        handler.base_path = tmp_path
        rom.path_screenshots = ["roms/1/1/screenshots/0.jpg"]
        screenshots = tmp_path / "roms/1/1/screenshots"
        screenshots.mkdir(parents=True)
        (screenshots / "0.jpg").write_bytes(b"jpeg")

        attempted: list[int] = []

        async def record(_rom, _url, idx):
            attempted.append(idx)
            (screenshots / f"{idx}.jpg").write_bytes(b"jpeg")
            return True

        with patch.object(handler, "_store_screenshot", side_effect=record):
            paths = await handler.get_rom_screenshots(
                rom=rom,
                overwrite=False,
                url_screenshots=["http://x/a.jpg", "http://x/b.jpg"],
            )

        assert attempted == [1]
        assert paths == [
            "roms/1/1/screenshots/0.jpg",
            "roms/1/1/screenshots/1.jpg",
        ]

    @pytest.mark.asyncio
    async def test_cover_with_no_source_url_is_rederived_from_disk(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        # Second half of what keeps a locked cover alive through an unmatch,
        # which clears the stored paths but never deletes the files.
        handler.base_path = tmp_path
        cover = tmp_path / "roms/1/1/cover"
        cover.mkdir(parents=True)
        (cover / "big.png").write_bytes(b"uploaded")
        (cover / "small.png").write_bytes(b"uploaded")

        path_s, path_l = await handler.get_cover(
            entity=rom, overwrite=False, url_cover=""
        )

        assert path_s == "roms/1/1/cover/small.png"
        assert path_l == "roms/1/1/cover/big.png"
        assert (cover / "big.png").read_bytes() == b"uploaded"


class TestChromaKeyDetection:
    """Tests for ScreenScraper chroma-key green placeholder handling."""

    @pytest.fixture
    def handler(self):
        return FSResourcesHandler()

    def _write_image(self, path: Path, color: tuple[int, int, int]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 64), color).save(path)

    def test_detects_solid_chroma_key_green(self, tmp_path):
        image = tmp_path / "green.png"
        self._write_image(image, (0, 255, 0))
        assert _is_chroma_key_placeholder(image) is True

    def test_detects_near_chroma_key_green(self, tmp_path):
        # Within tolerance of pure #00FF00.
        image = tmp_path / "near_green.png"
        self._write_image(image, (10, 250, 8))
        assert _is_chroma_key_placeholder(image) is True

    def test_ignores_normal_artwork(self, tmp_path):
        image = tmp_path / "cover.png"
        self._write_image(image, (85, 62, 152))  # the placeholder purple
        assert _is_chroma_key_placeholder(image) is False

    def test_ignores_forest_green_artwork(self, tmp_path):
        # A dark/natural green cover must not be mistaken for the chroma key.
        image = tmp_path / "forest.png"
        self._write_image(image, (34, 139, 34))
        assert _is_chroma_key_placeholder(image) is False

    def test_ignores_non_image_file(self, tmp_path):
        not_an_image = tmp_path / "data.bin"
        not_an_image.write_bytes(b"not an image")
        assert _is_chroma_key_placeholder(not_an_image) is False

    @pytest.mark.asyncio
    async def test_discard_removes_chroma_key_file(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/box2d_back/box2d_back.png"
        self._write_image(tmp_path / rel, (0, 255, 0))

        discarded = await handler._discard_if_chroma_key(rel)

        assert discarded is True
        assert not (tmp_path / rel).exists()

    @pytest.mark.asyncio
    async def test_discard_keeps_real_artwork(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/box2d_back/box2d_back.png"
        self._write_image(tmp_path / rel, (85, 62, 152))

        discarded = await handler._discard_if_chroma_key(rel)

        assert discarded is False
        assert (tmp_path / rel).exists()

    @pytest.mark.asyncio
    async def test_discard_checks_the_image_off_the_event_loop(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/box2d_back/box2d_back.png"
        self._write_image(tmp_path / rel, (85, 62, 152))
        threads: list[threading.Thread] = []

        def record_thread(_path: Path) -> bool:
            threads.append(threading.current_thread())
            return False

        with patch(
            "handler.filesystem.resources_handler._is_chroma_key_placeholder",
            side_effect=record_thread,
        ):
            await handler._discard_if_chroma_key(rel)

        assert threads and threads[0] is not threading.main_thread()

    @pytest.mark.asyncio
    async def test_discard_keeps_a_file_replaced_during_the_check(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        folder, name = "roms/1/1/box2d_back", "box2d_back.png"
        self._write_image(tmp_path / folder / name, (0, 255, 0))
        checking, release = threading.Event(), threading.Event()

        def slow_check(_path: Path) -> bool:
            checking.set()
            release.wait(5)
            return True

        async def replace() -> None:
            async with handler.write_file_streamed(path=folder, filename=name) as f:
                await f.write(b"real artwork")

        with patch(
            "handler.filesystem.resources_handler._is_chroma_key_placeholder",
            side_effect=slow_check,
        ):
            discard = asyncio.create_task(
                handler._discard_if_chroma_key(f"{folder}/{name}")
            )
            await asyncio.to_thread(checking.wait, 5)
            lock = await handler._get_file_lock(
                str(handler.validate_path(f"{folder}/{name}"))
            )
            assert lock.locked()
            writer = asyncio.create_task(replace())
            for _ in range(20):
                await asyncio.sleep(0)
            assert not writer.done()
            release.set()
            assert await discard is True
            await writer

        assert (tmp_path / folder / name).read_bytes() == b"real artwork"

    @pytest.mark.asyncio
    async def test_discard_missing_file_is_noop(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        assert await handler._discard_if_chroma_key("roms/1/1/nope.png") is False

    @pytest.mark.asyncio
    async def test_store_media_file_discards_existing_chroma_key(
        self, handler: FSResourcesHandler, tmp_path
    ):
        # A green placeholder already on disk is dropped on rescan, so the box
        # face falls back to the dark placeholder instead of rendering green.
        handler.base_path = tmp_path
        rel = "roms/1/1/box2d_back/box2d_back.png"
        self._write_image(tmp_path / rel, (0, 255, 0))

        await handler.store_media_file("http://example.com/x.png", rel)

        assert not (tmp_path / rel).exists()

    @pytest.mark.asyncio
    async def test_store_media_file_keeps_existing_real_art(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/box2d_back/box2d_back.png"
        self._write_image(tmp_path / rel, (85, 62, 152))

        await handler.store_media_file("http://example.com/x.png", rel)

        assert (tmp_path / rel).exists()


def _write_padded_logo(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGBA", (100, 50), (0, 0, 0, 0))
    img.paste((255, 0, 0, 255), (20, 10, 80, 40))
    img.save(path)


class TestTrimTransparentBorder:
    """Tests for cropping logos down to their visible pixels."""

    @pytest.fixture
    def handler(self, tmp_path):
        handler = FSResourcesHandler()
        handler.base_path = tmp_path
        return handler

    def _png_chunk(self, kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    def test_crops_to_the_visible_pixels(self, tmp_path):
        logo = tmp_path / "logo.png"
        _write_padded_logo(logo)

        trimmed = _trim_transparent_border(logo)

        assert trimmed is not None
        assert trimmed.size == (60, 30)
        assert trimmed.getpixel((0, 0)) == (255, 0, 0, 255)

    def test_keeps_a_palette_logo_in_palette_mode(self, tmp_path):
        logo = tmp_path / "logo.png"
        img = Image.new("P", (100, 50), 0)
        img.putpalette([0, 0, 0, 255, 0, 0])
        img.paste(1, (20, 10, 80, 40))
        img.save(logo, transparency=0)

        trimmed = _trim_transparent_border(logo)

        assert trimmed is not None
        assert trimmed.mode == "P"
        assert trimmed.size == (60, 30)

    def test_leaves_an_unpadded_logo_untouched(self, tmp_path):
        logo = tmp_path / "logo.png"
        Image.new("RGBA", (40, 20), (255, 0, 0, 255)).save(logo)

        assert _trim_transparent_border(logo) is None

    def test_leaves_an_opaque_image_untouched(self, tmp_path):
        logo = tmp_path / "logo.png"
        Image.new("RGB", (40, 20), (255, 0, 0)).save(logo)

        assert _trim_transparent_border(logo) is None

    def test_leaves_a_fully_transparent_image_untouched(self, tmp_path):
        logo = tmp_path / "logo.png"
        Image.new("RGBA", (40, 20), (0, 0, 0, 0)).save(logo)

        assert _trim_transparent_border(logo) is None

    def test_skips_an_oversized_image_without_decoding_it(self, tmp_path):
        logo = tmp_path / "logo.png"
        _write_padded_logo(logo)

        with (
            patch("handler.filesystem.resources_handler.MAX_TRIM_PIXELS", 100),
            patch.object(
                ImageFile.ImageFile, "load", side_effect=AssertionError("decoded")
            ),
        ):
            assert _trim_transparent_border(logo) is None

    def test_leaves_an_animated_logo_untouched(self, tmp_path):
        logo = tmp_path / "logo.png"
        frames = []
        for color in ("red", "blue"):
            frame = Image.new("RGBA", (100, 50), (0, 0, 0, 0))
            frame.paste(color, (20, 10, 80, 40))
            frames.append(frame)
        logo.write_bytes(encode_animation(frames, "PNG", [100, 100]))

        assert _trim_transparent_border(logo) is None

    def test_ignores_non_image_file(self, tmp_path):
        not_an_image = tmp_path / "logo.png"
        not_an_image.write_bytes(b"not an image")

        assert _trim_transparent_border(not_an_image) is None

    def test_ignores_a_decompression_bomb(self, tmp_path):
        logo = tmp_path / "logo.png"
        header = struct.pack(">IIBBBBB", 20000, 20000, 8, 6, 0, 0, 0)
        logo.write_bytes(
            b"\x89PNG\r\n\x1a\n"
            + self._png_chunk(b"IHDR", header)
            + self._png_chunk(b"IEND", b"")
        )

        assert _trim_transparent_border(logo) is None

    def test_ignores_a_broken_png_chunk(self, tmp_path):
        logo = tmp_path / "logo.png"
        _write_padded_logo(logo)
        data = logo.read_bytes()
        idat = data.index(b"IDAT") - 4
        (length,) = struct.unpack(">I", data[idat : idat + 4])
        body = data[idat + 8 : idat + 8 + length]
        half = len(body) // 2
        logo.write_bytes(
            data[:idat]
            + self._png_chunk(b"IDAT", body[:half])
            + b"\x00\x00\x00\x04\x01\x02\x03\x04junkjunk"
            + self._png_chunk(b"IDAT", body[half:])
            + data[idat + 12 + length :]
        )

        assert _trim_transparent_border(logo) is None

    @pytest.mark.asyncio
    async def test_store_metadata_media_trims_only_logos(self, handler, tmp_path):
        logo = "roms/1/1/logo/logo.png"
        fanart = "roms/1/1/fanart/fanart.png"
        _write_padded_logo(tmp_path / logo)
        _write_padded_logo(tmp_path / fanart)
        metadata = {"logo_path": logo, "fanart_path": fanart}

        await handler.store_metadata_media(
            metadata, [MetadataMediaType.LOGO, MetadataMediaType.FANART]
        )

        with Image.open(tmp_path / logo) as img:
            assert img.size == (60, 30)
        with Image.open(tmp_path / fanart) as img:
            assert img.size == (100, 50)

    @pytest.mark.asyncio
    async def test_trim_leaves_a_hardlinked_source_intact(self, handler, tmp_path):
        handler.base_path = tmp_path / "resources"
        source = tmp_path / "library" / "logo.png"
        _write_padded_logo(source)
        before = source.read_bytes()
        logo = "roms/1/1/logo/logo.png"
        (handler.base_path / logo).parent.mkdir(parents=True)
        os.link(source, handler.base_path / logo)

        await handler.store_metadata_media(
            {"logo_path": logo}, [MetadataMediaType.LOGO]
        )

        with Image.open(handler.base_path / logo) as img:
            assert img.size == (60, 30)
        assert source.read_bytes() == before

    @pytest.mark.asyncio
    async def test_failed_trim_keeps_the_original_logo(self, handler, tmp_path):
        logo = "roms/1/1/logo/logo.png"
        _write_padded_logo(tmp_path / logo)
        before = (tmp_path / logo).read_bytes()

        def save_partially(_img: Image.Image, fp: Path, **_kwargs: Any) -> None:
            Path(fp).write_bytes(b"\x89PNG")
            raise OSError("disk full")

        with patch.object(Image.Image, "save", save_partially):
            metadata = {"logo_path": logo}
            await handler.store_metadata_media(metadata, [MetadataMediaType.LOGO])

        assert (tmp_path / logo).read_bytes() == before
        assert metadata["logo_path"] == logo
        assert [p.name for p in (tmp_path / logo).parent.iterdir()] == ["logo.png"]


class TestStoreMediaFileResult:
    """store_media_file reports whether the media actually landed on disk, so
    callers can drop the recorded path instead of pointing at a missing file."""

    @pytest.fixture
    def handler(self):
        return FSResourcesHandler()

    @pytest.mark.asyncio
    async def test_returns_true_for_downloaded_file(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/box2d_back/box2d_back.png"

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(_FakeResponse())
            assert await handler.store_media_file("http://example.com/x.png", rel)

        assert (tmp_path / rel).exists()

    @pytest.mark.asyncio
    async def test_returns_true_for_pre_existing_file(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/box2d_back/box2d_back.png"
        (tmp_path / rel).parent.mkdir(parents=True)
        (tmp_path / rel).write_bytes(b"art")

        assert await handler.store_media_file("http://example.com/x.png", rel)

    @pytest.mark.asyncio
    async def test_returns_false_on_error_response(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        response = _FakeResponse()
        response.status_code = 404

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(response)
            stored = await handler.store_media_file(
                "http://example.com/x.png", "roms/1/1/box2d_back/box2d_back.png"
            )

        assert stored is False

    @pytest.mark.asyncio
    async def test_returns_false_on_unexpected_content_type(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        response = _FakeResponse()
        response.headers = {"content-type": "text/html"}

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(response)
            stored = await handler.store_media_file(
                "http://example.com/x.png", "roms/1/1/box2d_back/box2d_back.png"
            )

        assert stored is False

    @pytest.mark.asyncio
    async def test_returns_false_on_transport_error(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            client = Mock()
            client.stream.side_effect = httpx2.ConnectError("no route")
            mock_ctx.get.return_value = client
            stored = await handler.store_media_file(
                "http://example.com/x.png", "roms/1/1/box2d_back/box2d_back.png"
            )

        assert stored is False

    @pytest.mark.asyncio
    async def test_returns_false_for_discarded_chroma_key(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/box2d_back/box2d_back.png"
        (tmp_path / rel).parent.mkdir(parents=True)
        Image.new("RGB", (64, 64), (0, 255, 0)).save(tmp_path / rel)

        assert await handler.store_media_file("http://example.com/x.png", rel) is False

    @pytest.mark.asyncio
    async def test_returns_false_for_unresolvable_local_uri(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        stored = await handler.store_media_file(
            "launchbox-file://Videos/NES/missing.mp4", "roms/1/1/video/video.mp4"
        )

        assert stored is False


class TestStoreMetadataMedia:
    """Recorded media paths must not survive a download that didn't produce a
    file, or exports and artwork URLs would point at nothing."""

    @pytest.fixture
    def handler(self):
        return FSResourcesHandler()

    @pytest.mark.asyncio
    async def test_clears_paths_for_media_that_did_not_land(
        self, handler: FSResourcesHandler
    ):
        metadata = {
            "box2d_back_url": "http://example.com/back.png",
            "box2d_back_path": "roms/1/1/box2d_back/box2d_back.png",
            "fanart_url": "http://example.com/fanart.png",
            "fanart_path": "roms/1/1/fanart/fanart.png",
        }

        async def fake_store(_url: str, dest_path: str) -> bool:
            return "fanart" in dest_path

        with patch.object(handler, "store_media_file", side_effect=fake_store):
            changed = await handler.store_metadata_media(
                metadata,
                [MetadataMediaType.BOX2D_BACK, MetadataMediaType.FANART],
            )

        assert changed is True
        assert metadata["box2d_back_path"] is None
        assert metadata["fanart_path"] == "roms/1/1/fanart/fanart.png"
        # The URL is kept so a later scan can retry the download
        assert metadata["box2d_back_url"] == "http://example.com/back.png"

    @pytest.mark.asyncio
    async def test_leaves_metadata_untouched_when_all_media_lands(
        self, handler: FSResourcesHandler
    ):
        metadata = {
            "fanart_url": "http://example.com/fanart.png",
            "fanart_path": "roms/1/1/fanart/fanart.png",
        }

        with patch.object(handler, "store_media_file", return_value=True):
            changed = await handler.store_metadata_media(
                metadata, [MetadataMediaType.FANART]
            )

        assert changed is False
        assert metadata["fanart_path"] == "roms/1/1/fanart/fanart.png"

    @pytest.mark.asyncio
    async def test_skips_media_types_without_a_path(self, handler: FSResourcesHandler):
        metadata = {"fanart_url": "http://example.com/fanart.png"}

        with patch.object(handler, "store_media_file") as store_mock:
            changed = await handler.store_metadata_media(
                metadata,
                [MetadataMediaType.FANART, MetadataMediaType.BOX2D_BACK],
            )

        assert changed is False
        store_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_clears_a_urlless_path_when_the_file_is_missing(
        self, handler: FSResourcesHandler, tmp_path
    ):
        # A path with no URL can never be fetched, so it must not survive when
        # the file it names isn't there.
        handler.base_path = tmp_path
        metadata = {"fanart_path": "roms/1/1/fanart/fanart.png"}

        changed = await handler.store_metadata_media(
            metadata, [MetadataMediaType.FANART]
        )

        assert changed is True
        assert metadata["fanart_path"] is None

    @pytest.mark.asyncio
    async def test_keeps_a_urlless_path_when_the_file_exists(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/fanart/fanart.png"
        (tmp_path / rel).parent.mkdir(parents=True)
        (tmp_path / rel).write_bytes(b"art")
        metadata = {"fanart_path": rel}

        changed = await handler.store_metadata_media(
            metadata, [MetadataMediaType.FANART]
        )

        assert changed is False
        assert metadata["fanart_path"] == rel

    @pytest.mark.asyncio
    async def test_applies_the_url_transform(self, handler: FSResourcesHandler):
        metadata = {
            "fanart_url": "http://example.com/fanart.png",
            "fanart_path": "roms/1/1/fanart/fanart.png",
        }

        with patch.object(handler, "store_media_file", return_value=True) as store_mock:
            await handler.store_metadata_media(
                metadata,
                [MetadataMediaType.FANART],
                lambda url: f"{url}?ssid=user",
            )

        store_mock.assert_awaited_once_with(
            "http://example.com/fanart.png?ssid=user", "roms/1/1/fanart/fanart.png"
        )

    @pytest.mark.asyncio
    async def test_stores_every_extra_disc(self, handler: FSResourcesHandler):
        metadata: dict[str, Any] = {
            "physical_url": "http://example.com/disc1.png",
            "physical_path": "roms/1/1/physical/physical.png",
            "physical_extra_discs": [
                {
                    "disc": 2,
                    "url": "http://example.com/disc2.png",
                    "path": "roms/1/1/physical/physical_disc2.png",
                },
                {
                    "disc": 3,
                    "url": "http://example.com/disc3.png",
                    "path": "roms/1/1/physical/physical_disc3.png",
                },
            ],
        }

        async def fake_store(_url: str, dest_path: str) -> bool:
            return "disc3" not in dest_path

        with patch.object(
            handler, "store_media_file", side_effect=fake_store
        ) as store_mock:
            changed = await handler.store_metadata_media(
                metadata,
                [MetadataMediaType.PHYSICAL],
                lambda url: f"{url}?ssid=user",
            )

        assert store_mock.await_count == 3
        store_mock.assert_any_await(
            "http://example.com/disc2.png?ssid=user",
            "roms/1/1/physical/physical_disc2.png",
        )
        assert changed is True
        assert metadata["physical_path"] == "roms/1/1/physical/physical.png"
        discs = metadata["physical_extra_discs"]
        assert discs[0]["path"] == "roms/1/1/physical/physical_disc2.png"
        assert discs[1]["path"] is None
        assert discs[1]["url"] == "http://example.com/disc3.png"

    @pytest.mark.asyncio
    async def test_skips_extra_discs_when_physical_is_not_preferred(
        self, handler: FSResourcesHandler
    ):
        metadata = {
            "physical_extra_discs": [
                {
                    "disc": 2,
                    "url": "http://example.com/disc2.png",
                    "path": "roms/1/1/physical/physical_disc2.png",
                }
            ],
        }

        with patch.object(handler, "store_media_file") as store_mock:
            changed = await handler.store_metadata_media(
                metadata, [MetadataMediaType.FANART]
            )

        assert changed is False
        store_mock.assert_not_called()


class TestRemoveStaleMedia:
    """Stored media whose owner or source changed is deleted before a store."""

    shared = "roms/1/1/physical/physical.png"
    disc2 = "roms/1/1/physical/physical_disc2.png"

    @pytest.fixture
    def handler(self, tmp_path):
        handler = FSResourcesHandler()
        handler.base_path = tmp_path
        return handler

    @staticmethod
    def _write(tmp_path, rel: str) -> None:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"art")

    @classmethod
    def _physical(cls, url: str | None) -> dict[str, Any]:
        return {"physical_url": url, "physical_path": cls.shared}

    async def _remove(
        self,
        handler: FSResourcesHandler,
        previous: list[dict[str, Any] | None],
        current: list[dict[str, Any] | None],
        refetched: list[Container[MetadataMediaType]] | None = None,
    ) -> None:
        await handler.remove_stale_media(
            previous,
            current,
            refetched or [list(MetadataMediaType)] * len(current),
        )

    @pytest.mark.asyncio
    async def test_removes_a_file_whose_url_changed(
        self, handler: FSResourcesHandler, tmp_path
    ):
        self._write(tmp_path, self.shared)

        await self._remove(
            handler,
            [self._physical("http://ss/disc2.png")],
            [self._physical("http://ss/disc1.png")],
        )

        assert not (tmp_path / self.shared).exists()

    @pytest.mark.asyncio
    async def test_keeps_a_file_whose_url_is_unchanged_or_unknown(
        self, handler: FSResourcesHandler, tmp_path
    ):
        self._write(tmp_path, self.shared)

        await self._remove(
            handler, [self._physical("http://ss/disc1.png")], [self._physical(None)]
        )

        assert (tmp_path / self.shared).exists()

    @pytest.mark.asyncio
    async def test_removes_a_dropped_disc(self, handler: FSResourcesHandler, tmp_path):
        self._write(tmp_path, self.disc2)
        previous = {
            "physical_extra_discs": [
                {"disc": 2, "url": "http://ss/disc2.png", "path": self.disc2}
            ]
        }

        await self._remove(handler, [previous], [{"physical_extra_discs": []}])

        assert not (tmp_path / self.disc2).exists()

    @pytest.mark.asyncio
    async def test_a_lower_priority_change_keeps_a_higher_ones_file(
        self, handler: FSResourcesHandler, tmp_path
    ):
        self._write(tmp_path, self.shared)
        screenscraper = self._physical("http://ss/disc1.png")

        await self._remove(
            handler,
            [screenscraper, self._physical("file://old.png")],
            [screenscraper, self._physical("file://new.png")],
        )

        assert (tmp_path / self.shared).exists()

    @pytest.mark.asyncio
    async def test_removes_a_file_a_higher_priority_provider_takes_over(
        self, handler: FSResourcesHandler, tmp_path
    ):
        # The file on disk is gamelist's, so ScreenScraper's new claim refetches it.
        self._write(tmp_path, self.shared)
        gamelist = self._physical("file://gamelist.png")

        await self._remove(
            handler,
            [{}, gamelist],
            [self._physical("http://ss/disc1.png"), gamelist],
        )

        assert not (tmp_path / self.shared).exists()

    @pytest.mark.asyncio
    async def test_removes_a_file_a_lower_priority_provider_takes_over(
        self, handler: FSResourcesHandler, tmp_path
    ):
        self._write(tmp_path, self.shared)
        gamelist = self._physical("file://gamelist.png")

        await self._remove(
            handler,
            [self._physical("http://ss/disc1.png"), gamelist],
            [{}, gamelist],
        )

        assert not (tmp_path / self.shared).exists()

    @pytest.mark.asyncio
    async def test_removes_a_type_that_left_the_preferences(
        self, handler: FSResourcesHandler, tmp_path
    ):
        # A provider records no path for a type that is no longer preferred.
        fanart = "roms/1/1/fanart/fanart.png"
        self._write(tmp_path, fanart)

        await self._remove(
            handler,
            [{"fanart_url": "http://ss/fanart.png", "fanart_path": fanart}],
            [{"fanart_url": "http://ss/fanart.png", "fanart_path": None}],
        )

        assert not (tmp_path / fanart).exists()

    @pytest.mark.asyncio
    async def test_keeps_a_file_whose_new_owner_wont_refetch_it(
        self, handler: FSResourcesHandler, tmp_path
    ):
        # Gamelist still records the path but isn't stored this pass.
        self._write(tmp_path, self.shared)
        gamelist = self._physical("file://gamelist.png")

        await self._remove(
            handler,
            [self._physical("http://ss/disc1.png"), gamelist],
            [{}, gamelist],
            [list(MetadataMediaType), []],
        )

        assert (tmp_path / self.shared).exists()


class TestRemoveRecordedMedia:
    @pytest.fixture
    def handler(self):
        return FSResourcesHandler()

    @pytest.mark.asyncio
    async def test_removes_the_folder_of_a_top_level_path(
        self, handler: FSResourcesHandler
    ):
        with (
            patch.object(
                handler, "remove_media_resources_path", new_callable=AsyncMock
            ) as remove_dir,
            patch.object(handler, "remove_file", new_callable=AsyncMock) as remove_file,
        ):
            await handler.remove_recorded_media(
                1,
                7,
                {"fanart_path": "roms/1/7/fanart/fanart.png"},
                [MetadataMediaType.FANART],
            )

        remove_dir.assert_awaited_once_with(1, 7, MetadataMediaType.FANART)
        remove_file.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_removes_only_the_file_of_a_later_disc(
        self, handler: FSResourcesHandler
    ):
        disc2 = "roms/1/7/physical/physical_disc2.png"
        with (
            patch.object(
                handler, "remove_media_resources_path", new_callable=AsyncMock
            ) as remove_dir,
            patch.object(
                handler,
                "remove_file",
                new_callable=AsyncMock,
                side_effect=FileNotFoundError,
            ) as remove_file,
        ):
            await handler.remove_recorded_media(
                1,
                7,
                {
                    "physical_path": None,
                    "physical_extra_discs": [
                        {"disc": 2, "url": "http://example.com/2.png", "path": disc2}
                    ],
                },
                [MetadataMediaType.PHYSICAL],
            )

        remove_dir.assert_not_awaited()
        remove_file.assert_awaited_once_with(disc2)


class _FakeResponse:
    """Minimal stand-in for an httpx streaming response."""

    def __init__(self):
        self.status_code = 200
        self.headers = {"content-type": "image/png"}

    async def aiter_raw(self):
        yield b"partial"


class _DroppedResponse:
    """Streams one chunk, then drops the connection mid-transfer."""

    def __init__(self):
        self.status_code = 200
        self.headers = {"content-type": "image/png"}

    async def aiter_raw(self):
        yield b"partial"
        raise httpx2.ReadError("connection reset")


class _FakeStreamContext:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *_args):
        return False


class _FakeHttpxClient:
    def __init__(self, response):
        self._response = response

    def stream(self, *_args, **_kwargs):
        return _FakeStreamContext(self._response)


class _EnospcResponse:
    """Streams one chunk, then fails the way a full disk does."""

    def __init__(self, content_type: str = "image/png"):
        self.status_code = 200
        self.headers = {"content-type": content_type}

    async def aiter_raw(self):
        yield b"partial"
        raise OSError(errno.ENOSPC, "No space left on device")


class TestDiskFullHandling:
    """Resource writes must not leave truncated files when the disk fills up."""

    @pytest.fixture
    def handler(self):
        return FSResourcesHandler()

    @pytest.fixture
    def rom(self):
        rom = Mock(spec=Rom)
        rom.id = 1
        rom.platform_id = 1
        rom.fs_resources_path = "roms/1/1"
        return rom

    @pytest.mark.asyncio
    async def test_discard_file_removes_file(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/cover/big.png"
        (tmp_path / rel).parent.mkdir(parents=True)
        (tmp_path / rel).write_bytes(b"truncated")

        await handler._discard_file(rel)

        assert not (tmp_path / rel).exists()

    @pytest.mark.asyncio
    async def test_discard_file_missing_is_noop(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        await handler._discard_file("roms/1/1/cover/big.png")

    @pytest.mark.asyncio
    async def test_discard_file_survives_removal_failure(
        self, handler: FSResourcesHandler, tmp_path
    ):
        # Cleanup runs inside an error path, so it must never mask the
        # original failure with one of its own.
        handler.base_path = tmp_path
        rel = "roms/1/1/cover/big.png"
        (tmp_path / rel).parent.mkdir(parents=True)
        (tmp_path / rel).write_bytes(b"truncated")

        with patch.object(handler, "remove_file", side_effect=OSError("read-only")):
            await handler._discard_file(rel)

    @pytest.mark.asyncio
    async def test_store_cover_discards_partial_download(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        handler.base_path = tmp_path
        target = tmp_path / "roms/1/1/cover/big.png"

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(_EnospcResponse())

            await handler._store_cover(rom, "http://example.com/cover.png")

        assert not target.exists()

    @pytest.mark.asyncio
    async def test_store_cover_discards_partial_on_dropped_connection(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        # A stream that dies mid-transfer leaves the same truncated file a
        # full disk does, and must be cleaned up the same way.
        handler.base_path = tmp_path
        target = tmp_path / "roms/1/1/cover/big.png"

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(_DroppedResponse())

            await handler._store_cover(rom, "http://example.com/cover.png")

        assert not target.exists()

    @pytest.mark.asyncio
    async def test_store_cover_keeps_existing_file_when_refresh_dies(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        # Refreshing a cover that is already on disk must not cost the good copy
        # when the transfer dies: the stream lands in a temp file, so the
        # existing bytes survive untouched.
        handler.base_path = tmp_path
        target = tmp_path / "roms/1/1/cover/big.png"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"the good cover")

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(_DroppedResponse())

            await handler._store_cover(rom, "http://example.com/cover.png")

        assert target.read_bytes() == b"the good cover"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("webp", [False, True])
    async def test_store_cover_replaces_a_cover_in_another_format(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path, webp: bool
    ):
        handler.base_path = tmp_path
        cover_dir = tmp_path / "roms/1/1/cover"
        cover_dir.mkdir(parents=True)
        (cover_dir / "big.jpg").write_bytes(b"uploaded")
        (cover_dir / "small.jpg").write_bytes(b"uploaded")
        source = tmp_path / "new.png"
        Image.new("RGB", (40, 60), "red").save(source)

        with (
            patch(
                "handler.filesystem.resources_handler._resolve_local_file_uri",
                return_value=source,
            ),
            patch(
                "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
                webp,
            ),
        ):
            await handler._store_cover(rom, "file://new.png")

        expected = {"big.png", "small.png"}
        if webp:
            expected |= {"big.webp", "small.webp"}
        assert {p.name for p in cover_dir.iterdir()} == expected
        assert handler._get_cover_path(rom, CoverSize.BIG) in {
            f"roms/1/1/cover/{name}" for name in expected
        }

    @pytest.mark.asyncio
    async def test_cancelled_download_leaves_no_temp_file(
        self, handler: FSResourcesHandler, tmp_path
    ):
        # Stopping a scan raises CancelledError, which derives from
        # BaseException. Cleanup has to catch it or every cancel strands a
        # temp file in the resource directory.
        handler.base_path = tmp_path
        cover_dir = tmp_path / "roms/1/1/cover"
        cover_dir.mkdir(parents=True)

        with pytest.raises(asyncio.CancelledError):
            async with handler.write_file_streamed(
                path="roms/1/1/cover", filename="big.png"
            ) as f:
                await f.write(b"partial")
                raise asyncio.CancelledError()

        assert list(cover_dir.iterdir()) == []

    @pytest.mark.asyncio
    async def test_interrupted_download_leaves_no_temp_file(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        # A temp file left in the cover directory would be served as a resource
        # and would accumulate one per failed scan.
        handler.base_path = tmp_path
        cover_dir = tmp_path / "roms/1/1/cover"

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(_DroppedResponse())

            await handler._store_cover(rom, "http://example.com/cover.png")

        assert list(cover_dir.iterdir()) == []

    @pytest.mark.asyncio
    async def test_store_ra_badge_discards_partial_download(
        self, handler: FSResourcesHandler, tmp_path
    ):
        # Badges are skipped when already present, so a truncated one would
        # never be refetched.
        handler.base_path = tmp_path
        rel = "roms/1/1/ra/badge.png"
        target = tmp_path / rel

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(_EnospcResponse())

            await handler.store_achievement_image("http://example.com/badge.png", rel)

        assert not target.exists()


class _ChunkStream(httpx2.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk


def _chunked_response(
    chunks: list[bytes], headers: dict[str, str] | None = None
) -> httpx2.Response:
    """A 200 response streaming `chunks` raw, an image unless `headers` say otherwise."""
    return httpx2.Response(
        200,
        headers={"content-type": "image/png", **(headers or {})},
        stream=_ChunkStream(chunks),
    )


def _gzip_chunks(data: bytes, size: int = 1024) -> list[bytes]:
    compressor = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
    body = compressor.compress(data) + compressor.flush()
    return [body[i : i + size] for i in range(0, len(body), size)]


class TestDownloadLimits:
    """Downloads and decodes stay bounded whatever a remote server sends."""

    @pytest.fixture
    def handler(self):
        return FSResourcesHandler()

    @pytest.fixture
    def rom(self):
        rom = Mock(spec=Rom)
        rom.id = 1
        rom.platform_id = 1
        rom.fs_resources_path = "roms/1/1"
        return rom

    async def _store_cover(
        self, handler: FSResourcesHandler, rom: Rom, response: httpx2.Response
    ) -> None:
        with (
            patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx,
            patch(
                "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
                False,
            ),
        ):
            mock_ctx.get.return_value = _FakeHttpxClient(response)
            await handler._store_cover(rom, "http://example.com/cover.png")

    @pytest.mark.asyncio
    async def test_cover_past_the_byte_cap_is_dropped(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        cover_dir = tmp_path / "roms/1/1/cover"

        with patch(
            "handler.filesystem.resources_handler.MAX_ASSET_UPLOAD_SIZE_BYTES", 1000
        ):
            await self._store_cover(handler, rom, _chunked_response([b"x" * 400] * 3))

        assert list(cover_dir.iterdir()) == []

    @pytest.mark.asyncio
    async def test_cover_past_the_byte_cap_keeps_the_existing_cover(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        target = tmp_path / "roms/1/1/cover/big.png"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"the good cover")

        with patch(
            "handler.filesystem.resources_handler.MAX_ASSET_UPLOAD_SIZE_BYTES", 1000
        ):
            await self._store_cover(handler, rom, _chunked_response([b"x" * 400] * 3))

        assert target.read_bytes() == b"the good cover"

    @pytest.mark.asyncio
    async def test_gzip_bomb_is_dropped(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        cover_dir = tmp_path / "roms/1/1/cover"
        # A few KiB that inflate to 10 MiB
        chunks = _gzip_chunks(b"\0" * (10 * 1024 * 1024))

        with patch(
            "handler.filesystem.resources_handler.MAX_ASSET_UPLOAD_SIZE_BYTES",
            64 * 1024,
        ):
            await self._store_cover(
                handler, rom, _chunked_response(chunks, {"content-encoding": "gzip"})
            )

        assert list(cover_dir.iterdir()) == []

    @pytest.mark.asyncio
    async def test_gzipped_cover_is_inflated(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        png = _png_bytes()

        await self._store_cover(
            handler,
            rom,
            _chunked_response(_gzip_chunks(png, 64), {"content-encoding": "gzip"}),
        )

        assert (tmp_path / "roms/1/1/cover/big.png").read_bytes() == png

    @pytest.mark.asyncio
    async def test_truncated_gzip_keeps_the_existing_cover(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        target = tmp_path / "roms/1/1/cover/big.png"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"the good cover")
        chunks = _gzip_chunks(_png_bytes(), 64)

        await self._store_cover(
            handler,
            rom,
            _chunked_response(chunks[:-1], {"content-encoding": "gzip"}),
        )

        assert target.read_bytes() == b"the good cover"

    @pytest.mark.asyncio
    async def test_multi_member_gzip_is_inflated_whole(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        png = _png_bytes()
        half = len(png) // 2
        body = b"".join(
            b"".join(_gzip_chunks(part)) for part in (png[:half], png[half:])
        )

        await self._store_cover(
            handler,
            rom,
            _chunked_response(
                [body[i : i + 64] for i in range(0, len(body), 64)],
                {"content-encoding": "gzip"},
            ),
        )

        assert (tmp_path / "roms/1/1/cover/big.png").read_bytes() == png

    @pytest.mark.asyncio
    async def test_plain_cover_labelled_gzip_is_kept_as_sent(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        png = _png_bytes()

        await self._store_cover(
            handler, rom, _chunked_response([png], {"content-encoding": "gzip"})
        )

        assert (tmp_path / "roms/1/1/cover/big.png").read_bytes() == png

    @pytest.mark.asyncio
    async def test_cover_with_oversized_dimensions_is_dropped(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        cover_dir = tmp_path / "roms/1/1/cover"

        await self._store_cover(
            handler, rom, _chunked_response([png_header_bytes(10000, 8000)])
        )

        assert list(cover_dir.iterdir()) == []

    @pytest.mark.asyncio
    async def test_decompression_bomb_cover_is_dropped(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path
        cover_dir = tmp_path / "roms/1/1/cover"

        with patch.object(
            handler,
            "_write_derived_covers",
            side_effect=Image.DecompressionBombError("too many pixels"),
        ):
            await self._store_cover(handler, rom, _chunked_response([_png_bytes()]))

        assert list(cover_dir.iterdir()) == []

    @pytest.mark.asyncio
    async def test_media_file_past_the_byte_cap_is_dropped(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/video/video.mp4"

        with (
            patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx,
            patch(
                "handler.filesystem.resources_handler.MAX_ASSET_UPLOAD_SIZE_BYTES", 1000
            ),
        ):
            mock_ctx.get.return_value = _FakeHttpxClient(
                _chunked_response([b"x" * 400] * 3, {"content-type": "video/mp4"})
            )
            stored = await handler.store_media_file("http://example.com/v.mp4", rel)

        assert stored is False
        assert list((tmp_path / "roms/1/1/video").iterdir()) == []

    @pytest.mark.asyncio
    async def test_gzipped_media_file_is_inflated(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        handler.base_path = tmp_path
        rel = "roms/1/1/box2d_back/box2d_back.png"
        png = _png_bytes()

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(
                _chunked_response(_gzip_chunks(png, 64), {"content-encoding": "gzip"})
            )
            stored = await handler.store_media_file("http://example.com/x.png", rel)

        assert stored is True
        assert (tmp_path / rel).read_bytes() == png

    @pytest.mark.asyncio
    async def test_artwork_with_oversized_dimensions_is_refused(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path: Path
    ):
        handler.base_path = tmp_path

        with pytest.raises(HTTPException) as exc_info:
            await handler.store_artwork(
                rom, BytesIO(png_header_bytes(10000, 8000)), "png"
            )

        assert exc_info.value.status_code == 400
        assert list((tmp_path / "roms/1/1/cover").iterdir()) == []


class _SlotAwareClient:
    """Records the limiter state and timeout seen at the moment of the request."""

    def __init__(self, response):
        self._response = response
        self.calls: list[dict[str, Any]] = []

    def stream(self, *_args, **kwargs):
        self.calls.append(
            {
                "timeout": kwargs.get("timeout"),
                "in_flight": ss_module._concurrency_limiter.in_flight,
            }
        )
        return _FakeStreamContext(self._response)


class TestScreenScraperMediaThrottling:
    """ScreenScraper counts media downloads against the same per-account thread
    allowance as API calls, so they must share its limiter instead of bypassing
    it (which is what let a multi-worker scan overrun the account)."""

    @pytest.fixture(autouse=True)
    def _isolate_limiters(self, monkeypatch):
        """Swap in fresh limiters so these tests neither sleep on the real
        per-minute pacing nor leave reserved slots behind for later tests."""
        monkeypatch.setattr(ss_module, "_rate_limiter", RateLimiter(1_000))
        monkeypatch.setattr(
            ss_module,
            "_concurrency_limiter",
            ConcurrencyLimiter(SS_DEFAULT_MAX_THREADS),
        )

    @pytest.fixture
    def handler(self):
        return FSResourcesHandler()

    @pytest.fixture
    def rom(self):
        rom = Mock(spec=Rom)
        rom.id = 1
        rom.platform_id = 1
        rom.fs_resources_path = "roms/1/1"
        return rom

    @pytest.mark.asyncio
    async def test_media_file_download_holds_a_screenscraper_slot(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        client = _SlotAwareClient(_FakeResponse())

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = client
            await handler.store_media_file(
                "https://www.screenscraper.fr/image.php?gameid=1",
                "roms/1/1/box2d/big.png",
            )

        assert client.calls == [
            {"timeout": SS_DEFAULT_MEDIA_TIMEOUT, "in_flight": 1},
        ]
        assert ss_module._concurrency_limiter.in_flight == 0

    @pytest.mark.asyncio
    async def test_cover_download_holds_a_screenscraper_slot(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        handler.base_path = tmp_path
        client = _SlotAwareClient(_FakeResponse())

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = client
            await handler._store_cover(
                rom, "https://www.screenscraper.fr/image.php?gameid=1"
            )

        assert client.calls[0]["in_flight"] == 1
        assert ss_module._concurrency_limiter.in_flight == 0

    @pytest.mark.asyncio
    async def test_manual_download_holds_a_screenscraper_slot(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        handler.base_path = tmp_path
        response = _FakeResponse()
        response.headers = {"content-type": "application/pdf"}
        client = _SlotAwareClient(response)

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = client
            await handler._store_manual(
                rom, "https://www.screenscraper.fr/media.php?media=manual"
            )

        assert client.calls[0]["in_flight"] == 1

    @pytest.mark.asyncio
    async def test_screenshot_download_holds_a_screenscraper_slot(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        handler.base_path = tmp_path
        client = _SlotAwareClient(_FakeResponse())

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = client
            await handler._store_screenshot(
                rom, "https://www.screenscraper.fr/image.php?media=ss", 0
            )

        assert client.calls[0]["in_flight"] == 1

    @pytest.mark.asyncio
    async def test_a_stored_url_no_client_can_request_fetches_nothing(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        handler.base_path = tmp_path
        url = "\thttps://example.com/media"

        async with initialize_context():
            await handler._store_cover(rom, url)
            await handler._store_screenshot(rom, url, 0)
            await handler._store_manual(rom, url)

        assert not [path for path in tmp_path.rglob("*") if path.is_file()]

    @pytest.mark.asyncio
    async def test_other_providers_are_not_throttled(
        self, handler: FSResourcesHandler, tmp_path
    ):
        handler.base_path = tmp_path
        client = _SlotAwareClient(_FakeResponse())

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = client
            await handler.store_media_file(
                "https://cdn.example.com/cover.png", "roms/1/1/box2d/big.png"
            )

        assert client.calls == [
            {"timeout": SS_DEFAULT_MEDIA_TIMEOUT, "in_flight": 0},
        ]


COVER_URL = "http://example.com/cover.png"


def _png_bytes(
    size: tuple[int, int] = (900, 1200), color: tuple[int, int, int] = (85, 62, 152)
) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


class _CountingResponse:
    def __init__(self, payload: bytes):
        self.status_code = 200
        self.headers = {"content-type": "image/png"}
        self._payload = payload

    async def aiter_raw(self):
        yield self._payload


class _CountingClient:
    """Records every request, so a redundant refetch of a cover is visible."""

    def __init__(self, payload: bytes):
        self._payload = payload
        self.requests: list[str] = []

    def stream(self, _method: str, url: str, **_kwargs):
        self.requests.append(url)
        return _FakeStreamContext(_CountingResponse(self._payload))


class TestCoverSingleFetch:
    """A cover must be fetched exactly once.

    `small` is a downscale of `big`, so a second request for the same URL only
    re-downloads bytes RomM already holds. That doubles cover bandwidth, and on
    ScreenScraper burns a second billable api2 request per cover.
    """

    @pytest.fixture
    def handler(self, tmp_path):
        handler = FSResourcesHandler()
        handler.base_path = tmp_path
        return handler

    @pytest.fixture
    def rom(self):
        rom = Mock(spec=Rom)
        rom.id = 1
        rom.platform_id = 1
        rom.fs_resources_path = "roms/1/1"
        return rom

    @staticmethod
    def _cover_dir(handler: FSResourcesHandler, entity) -> Path:
        return cast(Path, handler.base_path / entity.fs_resources_path / "cover")

    @staticmethod
    def _image_size(path: Path) -> tuple[int, int]:
        with Image.open(path) as img:
            return img.size

    @staticmethod
    def _write_cover(
        path: Path,
        color: tuple[int, int, int] = (10, 20, 30),
        size: tuple[int, int] = (16, 16),
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, color).save(path)

    @staticmethod
    async def _get_cover(
        handler: FSResourcesHandler,
        entity,
        overwrite: bool,
        client,
        url: str | None = COVER_URL,
    ) -> tuple[str | None, str | None]:
        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = client
            return await handler.get_cover(entity, overwrite, url)

    async def test_fetches_the_cover_once_when_no_covers_exist(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        client = _CountingClient(_png_bytes())

        path_small, path_big = await self._get_cover(handler, rom, False, client)

        assert client.requests == [COVER_URL]
        cover_dir = self._cover_dir(handler, rom)
        assert self._image_size(cover_dir / "big.png") == (900, 1200)
        assert self._image_size(cover_dir / "small.png") == (180, 240)
        assert path_big == "roms/1/1/cover/big.png"
        assert path_small == "roms/1/1/cover/small.png"

    async def test_fetches_the_cover_once_when_overwriting(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        cover_dir = self._cover_dir(handler, rom)
        self._write_cover(cover_dir / "big.png")
        self._write_cover(cover_dir / "small.png")
        client = _CountingClient(_png_bytes())

        await self._get_cover(handler, rom, True, client)

        assert client.requests == [COVER_URL]
        assert self._image_size(cover_dir / "big.png") == (900, 1200)
        assert self._image_size(cover_dir / "small.png") == (180, 240)

    async def test_does_not_fetch_when_both_covers_exist(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        cover_dir = self._cover_dir(handler, rom)
        self._write_cover(cover_dir / "big.png")
        self._write_cover(cover_dir / "small.png")
        client = _CountingClient(_png_bytes())

        path_small, path_big = await self._get_cover(handler, rom, False, client)

        assert client.requests == []
        assert path_small == "roms/1/1/cover/small.png"
        assert path_big == "roms/1/1/cover/big.png"

    async def test_fetches_once_when_only_the_small_cover_exists(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        cover_dir = self._cover_dir(handler, rom)
        self._write_cover(cover_dir / "small.png")
        client = _CountingClient(_png_bytes())

        await self._get_cover(handler, rom, False, client)

        assert client.requests == [COVER_URL]
        assert self._image_size(cover_dir / "big.png") == (900, 1200)
        assert self._image_size(cover_dir / "small.png") == (180, 240)

    async def test_rebuilds_a_missing_small_cover_without_fetching(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        cover_dir = self._cover_dir(handler, rom)
        self._write_cover(cover_dir / "big.png", size=(900, 1200))
        before = (cover_dir / "big.png").read_bytes()
        client = _CountingClient(_png_bytes())

        path_small, path_big = await self._get_cover(handler, rom, False, client)

        assert client.requests == []
        assert (cover_dir / "big.png").read_bytes() == before
        assert self._image_size(cover_dir / "small.png") == (180, 240)
        assert path_big == "roms/1/1/cover/big.png"
        assert path_small == "roms/1/1/cover/small.png"

    async def test_a_broken_provider_cannot_destroy_an_existing_large_cover(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        # Fetching into big.png to recover a missing small.png would put a good
        # large cover at the mercy of the download.
        cover_dir = self._cover_dir(handler, rom)
        self._write_cover(cover_dir / "big.png", size=(900, 1200))
        before = (cover_dir / "big.png").read_bytes()

        path_small, path_big = await self._get_cover(
            handler, rom, False, _FakeHttpxClient(_DroppedResponse())
        )

        assert (cover_dir / "big.png").read_bytes() == before
        assert path_big == "roms/1/1/cover/big.png"
        assert path_small == "roms/1/1/cover/small.png"

    async def test_rebuilds_the_small_cover_with_the_large_covers_extension(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        cover_dir = self._cover_dir(handler, rom)
        self._write_cover(cover_dir / "big.jpg", size=(900, 1200))
        client = _CountingClient(_png_bytes())

        path_small, _ = await self._get_cover(handler, rom, False, client)

        assert client.requests == []
        assert self._image_size(cover_dir / "small.jpg") == (180, 240)
        assert path_small == "roms/1/1/cover/small.jpg"

    async def test_leaves_an_unreadable_large_cover_in_place(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        cover_dir = self._cover_dir(handler, rom)
        cover_dir.mkdir(parents=True)
        (cover_dir / "big.png").write_bytes(b"not an image")
        client = _CountingClient(_png_bytes())

        path_small, path_big = await self._get_cover(handler, rom, False, client)

        assert client.requests == []
        assert (cover_dir / "big.png").exists()
        assert not (cover_dir / "small.png").exists()
        assert path_big == "roms/1/1/cover/big.png"
        assert path_small is None

    async def test_does_not_fetch_without_a_url(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        cover_dir = self._cover_dir(handler, rom)
        self._write_cover(cover_dir / "big.png")
        self._write_cover(cover_dir / "small.png")
        client = _CountingClient(_png_bytes())

        path_small, path_big = await self._get_cover(handler, rom, True, client, None)

        assert client.requests == []
        assert path_small == "roms/1/1/cover/small.png"
        assert path_big == "roms/1/1/cover/big.png"

    async def test_copies_a_local_cover_once(
        self, handler: FSResourcesHandler, rom: Rom, tmp_path
    ):
        source = tmp_path / "library" / "art.png"
        source.parent.mkdir(parents=True)
        Image.new("RGB", (900, 1200), (85, 62, 152)).save(source)

        copied_to: list[str] = []
        original_copy = handler.copy_file

        async def counting_copy(src, dest, allow_link=False):
            copied_to.append(dest)
            await original_copy(src, dest, allow_link=allow_link)

        with (
            patch(
                "handler.filesystem.resources_handler._resolve_local_file_uri",
                return_value=source,
            ),
            patch.object(
                handler, "copy_file", new=AsyncMock(side_effect=counting_copy)
            ),
        ):
            await handler.get_cover(rom, False, "file://art.png")

        assert copied_to == ["roms/1/1/cover/big.png"]
        cover_dir = self._cover_dir(handler, rom)
        assert self._image_size(cover_dir / "big.png") == (900, 1200)
        assert self._image_size(cover_dir / "small.png") == (180, 240)
        # A hardlinked destination would be rewritten in place by a later scan,
        # mutating the user's source image.
        assert (cover_dir / "big.png").stat().st_nlink == 1
        assert self._image_size(source) == (900, 1200)

    async def test_discards_both_sizes_for_a_chroma_key_placeholder(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        cover_dir = self._cover_dir(handler, rom)
        self._write_cover(cover_dir / "small.png")
        client = _CountingClient(_png_bytes(color=(0, 255, 0)))

        result = await self._get_cover(handler, rom, True, client)

        assert client.requests == [COVER_URL]
        assert not (cover_dir / "big.png").exists()
        assert not (cover_dir / "small.png").exists()
        assert result == (None, None)

    async def test_leaves_no_cover_behind_on_a_dropped_connection(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        result = await self._get_cover(
            handler, rom, True, _FakeHttpxClient(_DroppedResponse())
        )

        cover_dir = self._cover_dir(handler, rom)
        assert not (cover_dir / "big.png").exists()
        assert not (cover_dir / "small.png").exists()
        assert result == (None, None)

    async def test_leaves_no_cover_behind_for_undecodable_bytes(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        # A file PIL can't open satisfies cover_exists(), so leaving it would
        # stop every later scan from refetching a working cover.
        client = _CountingClient(b"not an image")

        result = await self._get_cover(handler, rom, True, client)

        assert client.requests == [COVER_URL]
        cover_dir = self._cover_dir(handler, rom)
        assert not (cover_dir / "big.png").exists()
        assert not (cover_dir / "small.png").exists()
        assert result == (None, None)

    async def test_converts_both_sizes_to_webp(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        client = _CountingClient(_png_bytes())

        with patch(
            "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
            True,
        ):
            await self._get_cover(handler, rom, False, client)

        cover_dir = self._cover_dir(handler, rom)
        assert (cover_dir / "big.webp").exists()
        assert (cover_dir / "small.webp").exists()

    async def test_low_resolution_cover_uses_the_larger_ratio(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        client = _CountingClient(_png_bytes(size=(600, 800)))

        await self._get_cover(handler, rom, False, client)

        cover_dir = self._cover_dir(handler, rom)
        assert self._image_size(cover_dir / "big.png") == (600, 800)
        assert self._image_size(cover_dir / "small.png") == (240, 320)

    async def test_fetches_a_collection_cover_once(self, handler: FSResourcesHandler):
        collection = Mock(spec=Collection)
        collection.id = 3
        collection.fs_resources_path = "collections/3"
        client = _CountingClient(_png_bytes())

        path_small, path_big = await self._get_cover(handler, collection, False, client)

        assert client.requests == [COVER_URL]
        assert path_small == "collections/3/cover/small.png"
        assert path_big == "collections/3/cover/big.png"


class _InFlightStreamContext(_FakeStreamContext):
    def __init__(self, tracker: InFlight):
        super().__init__(_FakeResponse())
        self._tracker = tracker

    async def __aenter__(self) -> Any:
        self._tracker.enter()
        await asyncio.sleep(0.01)
        return await super().__aenter__()

    async def __aexit__(self, *exc: Any) -> bool:
        self._tracker.leave()
        return bool(await super().__aexit__(*exc))


class _InFlightClient:
    def __init__(self, tracker: InFlight):
        self._tracker = tracker

    def stream(self, *_args: Any, **_kwargs: Any) -> _InFlightStreamContext:
        return _InFlightStreamContext(self._tracker)


class TestConcurrentDownloads:
    """A rom's media files are fetched together rather than one at a time."""

    @pytest.fixture
    def handler(self, tmp_path):
        handler = FSResourcesHandler()
        handler.base_path = tmp_path
        return handler

    @pytest.fixture
    def rom(self):
        rom = Mock(spec=Rom)
        rom.id = 1
        rom.platform_id = 1
        rom.fs_resources_path = "roms/1/1"
        return rom

    @pytest.mark.asyncio
    async def test_badges_download_together_up_to_the_cap(
        self, handler: FSResourcesHandler, tmp_path
    ):
        tracker = InFlight()
        paths = [
            f"roms/1/1/badges/{i}.png"
            for i in range(ACHIEVEMENT_IMAGE_MAX_CONCURRENCY * 2)
        ]

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _InFlightClient(tracker)
            await asyncio.gather(
                *(
                    handler.store_achievement_image("http://x/badge.png", p)
                    for p in paths
                )
            )

        assert tracker.peak == ACHIEVEMENT_IMAGE_MAX_CONCURRENCY
        assert all((tmp_path / p).exists() for p in paths)

    @pytest.mark.asyncio
    async def test_screenshots_download_together_and_keep_their_order(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        tracker = InFlight()

        async def store(_rom, _url, idx):
            # The first screenshot finishes last, so order can't come from timing.
            await tracker.hold(0.03 if idx == 0 else 0.01)
            return idx != 1

        with patch.object(handler, "_store_screenshot", side_effect=store):
            paths = await handler.get_rom_screenshots(
                rom=rom,
                overwrite=True,
                url_screenshots=["http://x/a.jpg", "http://x/b.jpg", "http://x/c.jpg"],
            )

        assert tracker.peak == 3
        assert paths == ["roms/1/1/screenshots/0.jpg", "roms/1/1/screenshots/2.jpg"]

    @pytest.mark.asyncio
    async def test_provider_media_downloads_together(self, handler: FSResourcesHandler):
        tracker = InFlight()
        metadata = {
            "box2d_back_url": "http://x/back.png",
            "box2d_back_path": "roms/1/1/box2d_back/box2d_back.png",
            "fanart_url": "http://x/fanart.png",
            "fanart_path": "roms/1/1/fanart/fanart.png",
            "video_url": "http://x/video.mp4",
            "video_path": "roms/1/1/video/video.mp4",
        }

        async def store(_url: str, dest_path: str) -> bool:
            await tracker.hold()
            return "video" not in dest_path

        with patch.object(handler, "store_media_file", side_effect=store):
            changed = await handler.store_metadata_media(
                metadata,
                [
                    MetadataMediaType.BOX2D_BACK,
                    MetadataMediaType.FANART,
                    MetadataMediaType.VIDEO,
                ],
            )

        assert tracker.peak == 3
        assert changed is True
        assert metadata["video_path"] is None
        assert metadata["fanart_path"] == "roms/1/1/fanart/fanart.png"

    @pytest.mark.asyncio
    async def test_media_type_listed_twice_is_fetched_once(
        self, handler: FSResourcesHandler
    ):
        metadata = {
            "fanart_url": "http://x/fanart.png",
            "fanart_path": "roms/1/1/fanart/fanart.png",
        }
        store = AsyncMock(return_value=True)

        with patch.object(handler, "store_media_file", store):
            await handler.store_metadata_media(
                metadata, [MetadataMediaType.FANART, MetadataMediaType.FANART]
            )

        store.assert_awaited_once_with(
            "http://x/fanart.png", "roms/1/1/fanart/fanart.png"
        )

    @pytest.mark.asyncio
    async def test_badges_shared_by_achievements_are_fetched_once(
        self, handler: FSResourcesHandler
    ):
        badge = {
            "badge_url": "http://x/1.png",
            "badge_path": "roms/1/1/badges/1.png",
            "badge_url_lock": "http://x/1_lock.png",
            "badge_path_lock": "roms/1/1/badges/1_lock.png",
        }
        store = AsyncMock()

        with patch.object(handler, "store_achievement_image", store):
            await handler.store_ra_badges([badge, dict(badge), {"badge_url": "x"}])

        assert sorted(call.args for call in store.await_args_list) == [
            ("http://x/1.png", "roms/1/1/badges/1.png"),
            ("http://x/1_lock.png", "roms/1/1/badges/1_lock.png"),
        ]

    @pytest.mark.asyncio
    async def test_steam_icons_shared_by_achievements_are_fetched_once(
        self, handler: FSResourcesHandler
    ):
        icons = {
            "icon_url": "https://cdn.example/apps/400/a.jpg",
            "icon_gray_url": "https://cdn.example/apps/400/a_gray.jpg",
            "icon_file": "a.jpg",
            "icon_gray_file": "a_gray.jpg",
        }
        unusable = {"icon_url": "https://cdn.example/x", "icon_file": "../a.jpg"}
        store = AsyncMock()

        with patch.object(handler, "store_achievement_image", store):
            await handler.store_steam_achievement_icons(
                Rom(id=5, platform_id=3), [icons, dict(icons), unusable]
            )

        assert sorted(call.args for call in store.await_args_list) == [
            (
                "https://cdn.example/apps/400/a.jpg",
                "roms/3/5/steam/achievements/a.jpg",
            ),
            (
                "https://cdn.example/apps/400/a_gray.jpg",
                "roms/3/5/steam/achievements/a_gray.jpg",
            ),
        ]


class TestNonCoverWebpSiblings:
    @pytest.fixture
    def handler(self, tmp_path: Path) -> FSResourcesHandler:
        h = FSResourcesHandler()
        h.base_path = tmp_path
        return h

    @staticmethod
    def _jpg_bytes(size: tuple[int, int] = (8, 8)) -> bytes:
        buf = BytesIO()
        Image.new("RGB", size, (0, 128, 255)).save(buf, format="JPEG")
        return buf.getvalue()

    @staticmethod
    def _stream_client(
        body: bytes, content_type: str = "image/png"
    ) -> _FakeHttpxClient:
        return _FakeHttpxClient(
            _chunked_response([body], {"content-type": content_type})
        )

    @pytest.mark.asyncio
    async def test_store_screenshot_creates_and_cleans_webp_sibling(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        rom = Mock(spec=Rom)
        rom.fs_resources_path = "roms/1/1"
        client = self._stream_client(self._jpg_bytes(), "image/jpeg")

        with (
            patch(
                "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
                True,
            ),
            patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx,
        ):
            mock_ctx.get.return_value = client
            assert await handler._store_screenshot(rom, "http://x/0.jpg", 0)

        shot_dir = tmp_path / "roms/1/1/screenshots"
        assert (shot_dir / "0.jpg").is_file()
        assert (shot_dir / "0.webp").is_file()

        await handler.remove_screenshots_past(rom, 0)
        assert not (shot_dir / "0.jpg").exists()
        assert not (shot_dir / "0.webp").exists()

    @pytest.mark.asyncio
    async def test_a_scan_killed_before_encoding_leaves_no_stale_webp(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        rom = Mock(spec=Rom)
        rom.fs_resources_path = "roms/1/1"
        shot_dir = tmp_path / "roms/1/1/screenshots"
        shot_dir.mkdir(parents=True)
        (shot_dir / "0.jpg").write_bytes(b"old")
        (shot_dir / "0.webp").write_bytes(b"old")
        body = self._jpg_bytes()

        with (
            patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx,
            patch.object(
                handler, "_refresh_webp_sibling", side_effect=asyncio.CancelledError
            ),
        ):
            mock_ctx.get.return_value = self._stream_client(body, "image/jpeg")
            with pytest.raises(asyncio.CancelledError):
                await handler._store_screenshot(rom, "http://x/0.jpg", 0)

        assert (shot_dir / "0.jpg").read_bytes() == body
        assert not (shot_dir / "0.webp").exists()

    @pytest.mark.asyncio
    async def test_store_metadata_media_creates_webp_for_images_and_skips_videos(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        img_client = self._stream_client(_png_bytes((8, 8)), "image/png")
        vid_client = self._stream_client(b"\x00\x00\x00\x18ftypmp42", "video/mp4")

        with (
            patch(
                "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
                True,
            ),
            patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx,
        ):
            mock_ctx.get.return_value = img_client
            await handler.store_metadata_media(
                {
                    "box2d_url": "http://x/box2d.png",
                    "box2d_path": "roms/1/1/box2d/box2d.png",
                },
                [MetadataMediaType.BOX2D],
            )
            mock_ctx.get.return_value = vid_client
            await handler.store_metadata_media(
                {
                    "video_url": "http://x/video.mp4",
                    "video_path": "roms/1/1/video/video.mp4",
                },
                [MetadataMediaType.VIDEO],
            )

        assert (tmp_path / "roms/1/1/box2d/box2d.webp").is_file()
        assert not (tmp_path / "roms/1/1/video/video.webp").exists()

    @pytest.mark.asyncio
    async def test_trim_logo_refreshes_webp_sibling_once(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        logo_path = "roms/1/1/logo/logo.png"
        full_path = tmp_path / logo_path
        source = tmp_path / "source.png"
        _write_padded_logo(source)
        client = self._stream_client(source.read_bytes())

        with (
            patch(
                "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
                True,
            ),
            patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx,
            patch.object(
                handler.image_converter,
                "convert_to_webp",
                wraps=handler.image_converter.convert_to_webp,
            ) as convert_spy,
        ):
            mock_ctx.get.return_value = client
            await handler.store_metadata_media(
                {"logo_url": "http://x/logo.png", "logo_path": logo_path},
                [MetadataMediaType.LOGO],
            )

        assert convert_spy.call_count == 1
        with Image.open(full_path.with_suffix(".webp")) as webp:
            assert webp.size == (60, 30)

    @pytest.mark.asyncio
    async def test_overwrite_when_webp_disabled_drops_stale_webp_siblings(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        rom = Mock(spec=Rom)
        rom.fs_resources_path = "roms/1/1"

        shot_dir = tmp_path / "roms/1/1/screenshots"
        shot_dir.mkdir(parents=True)
        (shot_dir / "0.webp").write_bytes(b"stale")
        client = self._stream_client(self._jpg_bytes(), "image/jpeg")

        logo_path = "roms/1/1/logo/logo.png"
        full_logo = tmp_path / logo_path
        _write_padded_logo(full_logo)
        full_logo.with_suffix(".webp").write_bytes(b"stale")

        cover_dir = tmp_path / "roms/1/1/cover"
        cover_dir.mkdir(parents=True)
        (cover_dir / "big.webp").write_bytes(b"stale")
        (cover_dir / "small.webp").write_bytes(b"stale")

        with (
            patch(
                "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
                False,
            ),
            patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx,
        ):
            mock_ctx.get.return_value = client
            assert await handler._store_screenshot(rom, "http://x/0.jpg", 0)
            await handler.store_metadata_media(
                {"logo_path": logo_path}, [MetadataMediaType.LOGO]
            )
            await handler.store_artwork(rom, BytesIO(_png_bytes((8, 8))), "png")

        assert not (shot_dir / "0.webp").exists()
        assert not full_logo.with_suffix(".webp").exists()
        assert not (cover_dir / "big.webp").exists()
        assert not (cover_dir / "small.webp").exists()

    @pytest.mark.asyncio
    async def test_remove_recorded_media_cleans_extra_disc_webp_sibling(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        disc2_path = "roms/1/1/physical/physical_disc2.png"
        disc2 = tmp_path / disc2_path
        disc2.parent.mkdir(parents=True)
        disc2.write_bytes(_png_bytes((8, 8)))
        disc2.with_suffix(".webp").write_bytes(b"webp")

        await handler.remove_recorded_media(
            1,
            1,
            {"physical_extra_discs": [{"disc": 2, "path": disc2_path}]},
            [MetadataMediaType.PHYSICAL],
        )

        assert not disc2.exists()
        assert not disc2.with_suffix(".webp").exists()

    @pytest.mark.asyncio
    async def test_remove_stale_media_and_chroma_key_clean_webp_sibling(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        box_path = "roms/1/1/box2d/box2d.png"
        full = tmp_path / box_path
        full.parent.mkdir(parents=True)
        Image.new("RGB", (8, 8), (0, 255, 0)).save(full, format="PNG")
        full.with_suffix(".webp").write_bytes(b"stale")

        assert await handler._discard_if_chroma_key(box_path)
        assert not full.exists()
        assert not full.with_suffix(".webp").exists()

        fanart_path = "roms/1/1/fanart/fanart.png"
        fanart = tmp_path / fanart_path
        fanart.parent.mkdir(parents=True)
        fanart.write_bytes(_png_bytes((8, 8)))
        fanart.with_suffix(".webp").write_bytes(b"webp")

        await handler.remove_stale_media(
            previous=[{"fanart_path": fanart_path, "fanart_url": "http://x/old.png"}],
            current=[{}],
            refetched=[set()],
        )
        assert not fanart.exists()
        assert not fanart.with_suffix(".webp").exists()

    @pytest.mark.asyncio
    async def test_store_achievement_image_creates_webp_sibling(
        self, handler: FSResourcesHandler, tmp_path: Path
    ):
        badge_path = "roms/1/1/retroachievements/badges/123.png"
        client = self._stream_client(_png_bytes((8, 8)), "image/png")

        with (
            patch(
                "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
                True,
            ),
            patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx,
        ):
            mock_ctx.get.return_value = client
            await handler.store_achievement_image("http://x/123.png", badge_path)

        assert (tmp_path / badge_path).is_file()
        assert (tmp_path / badge_path).with_suffix(".webp").is_file()


class TestSoundtrackCovers:
    COVER_PATH = "roms/4/7/soundtracks/12.png"

    @pytest.fixture
    def handler(self, tmp_path: Path) -> FSResourcesHandler:
        handler = FSResourcesHandler()
        handler.base_path = tmp_path / "resources"
        return handler

    @pytest.fixture
    def rom(self) -> Rom:
        return Rom(id=7, platform_id=4)

    @pytest.fixture(autouse=True)
    def embedded_cover(self, mocker: MockerFixture) -> Mock:
        return mocker.patch.object(
            resources_module,
            "extract_embedded_cover",
            return_value=(_png_bytes((8, 8)), "image/png"),
        )

    @pytest.fixture
    def webp_enabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            resources_module, "ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP", True
        )

    @pytest.fixture
    def webp_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            resources_module, "ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP", False
        )

    @staticmethod
    async def _store(handler: FSResourcesHandler, rom: Rom) -> str | None:
        return await handler.store_soundtrack_cover(Path("/audio/track.mp3"), rom, 12)

    async def test_writes_the_cover_under_the_rom(
        self, handler: FSResourcesHandler, rom: Rom, embedded_cover: Mock
    ):
        embedded_cover.return_value = (b"jpeg bytes", "image/jpeg")

        cover_path = await self._store(handler, rom)

        assert cover_path == "roms/4/7/soundtracks/12.jpg"
        assert (handler.base_path / cover_path).read_bytes() == b"jpeg bytes"

    async def test_writes_nothing_without_a_cover(
        self, handler: FSResourcesHandler, rom: Rom, embedded_cover: Mock
    ):
        embedded_cover.return_value = None

        assert await self._store(handler, rom) is None
        assert not (handler.base_path / "roms").exists()

    async def test_an_unreadable_cover_is_none(
        self, handler: FSResourcesHandler, rom: Rom, embedded_cover: Mock
    ):
        embedded_cover.side_effect = ValueError("embedded cover is not JPEG or PNG")

        assert await self._store(handler, rom) is None
        assert not (handler.base_path / "roms").exists()

    async def test_a_failed_write_is_none(self, handler: FSResourcesHandler, rom: Rom):
        handler.base_path.mkdir()
        (handler.base_path / "roms").write_text("a file where the folder should be")

        assert await self._store(handler, rom) is None

    @pytest.mark.usefixtures("webp_enabled")
    async def test_stores_and_removes_the_webp_sibling(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        assert await self._store(handler, rom) == self.COVER_PATH
        cover = handler.base_path / self.COVER_PATH
        assert cover.with_suffix(".webp").is_file()

        assert await handler.remove_soundtrack_cover(self.COVER_PATH)
        assert not cover.exists()
        assert not cover.with_suffix(".webp").exists()

    @pytest.mark.usefixtures("webp_enabled")
    async def test_encodes_an_unchanged_cover_once(
        self, handler: FSResourcesHandler, rom: Rom, mocker: MockerFixture
    ):
        convert = mocker.spy(handler.image_converter, "convert_to_webp")

        await self._store(handler, rom)
        assert await self._store(handler, rom) == self.COVER_PATH
        assert convert.call_count == 1

        # A source newer than its sibling means the sibling may be stale.
        os.utime((handler.base_path / self.COVER_PATH).with_suffix(".webp"), (0, 0))
        assert await self._store(handler, rom) == self.COVER_PATH
        assert convert.call_count == 2

    @pytest.mark.usefixtures("webp_disabled")
    async def test_overwrite_drops_a_stale_webp_when_disabled(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        stale = (handler.base_path / self.COVER_PATH).with_suffix(".webp")
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"stale")

        assert await self._store(handler, rom) == self.COVER_PATH
        assert not stale.exists()

    @pytest.mark.usefixtures("webp_disabled")
    async def test_overwrite_survives_an_unremovable_webp_when_disabled(
        self, handler: FSResourcesHandler, rom: Rom
    ):
        stale = (handler.base_path / self.COVER_PATH).with_suffix(".webp")
        stale.mkdir(parents=True)

        assert await self._store(handler, rom) == self.COVER_PATH

    async def test_a_missing_cover_counts_as_removed(self, handler: FSResourcesHandler):
        assert await handler.remove_soundtrack_cover(self.COVER_PATH)

    async def test_a_cover_that_cannot_be_removed_is_reported(
        self, handler: FSResourcesHandler
    ):
        stuck = handler.base_path / self.COVER_PATH
        stuck.mkdir(parents=True)

        assert not await handler.remove_soundtrack_cover(self.COVER_PATH)
        assert stuck.exists()


class TestGetHero:
    PATH = "roms/1/7/hero/hero.png"

    @pytest.fixture
    def handler(self, tmp_path: Path) -> FSResourcesHandler:
        handler = FSResourcesHandler()
        handler.base_path = tmp_path
        return handler

    @pytest.fixture
    def stored(self, handler: FSResourcesHandler) -> Path:
        file = handler.base_path / self.PATH
        file.parent.mkdir(parents=True)
        file.write_bytes(b"old hero")
        return file

    @pytest.mark.parametrize("overwrite", [True, False])
    async def test_only_a_changed_url_replaces_the_file(
        self, handler: FSResourcesHandler, stored: Path, overwrite: bool
    ):
        rom = Rom(id=7, platform_id=1, path_hero=self.PATH)

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(_FakeResponse())
            hero = await handler.get_hero(rom, overwrite, "http://example.com/h.png")

        assert hero == (self.PATH, True)
        content = await AnyioPath(stored).read_bytes()
        assert (content == b"old hero") is not overwrite

    @pytest.mark.parametrize("convert", [True, False])
    async def test_a_replaced_hero_drops_the_old_webp_copy(
        self, handler: FSResourcesHandler, stored: Path, convert: bool
    ):
        sibling = stored.with_suffix(".webp")
        sibling.write_bytes(b"old webp")
        buf = BytesIO()
        Image.new("RGB", (8, 4), (0, 128, 255)).save(buf, format="PNG")
        client = _FakeHttpxClient(
            _chunked_response([buf.getvalue()], {"content-type": "image/png"})
        )

        with (
            patch(
                "handler.filesystem.resources_handler.ENABLE_SCHEDULED_CONVERT_IMAGES_TO_WEBP",
                convert,
            ),
            patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx,
        ):
            mock_ctx.get.return_value = client
            hero = await handler.get_hero(
                Rom(id=7, platform_id=1, path_hero=self.PATH),
                True,
                "http://example.com/h.png",
            )

        assert hero == (self.PATH, True)
        assert await AnyioPath(sibling).exists() is convert
        if convert:
            assert await AnyioPath(sibling).read_bytes() != b"old webp"

    async def test_no_url_keeps_the_stored_hero(
        self, handler: FSResourcesHandler, stored: Path
    ):
        rom = Rom(id=7, platform_id=1, path_hero=self.PATH)

        assert await handler.get_hero(rom, True, None) == (self.PATH, True)
        assert await AnyioPath(stored).exists()

    @pytest.mark.parametrize("rematched", [False, True])
    async def test_a_failed_replacement_keeps_only_the_same_games_hero(
        self, handler: FSResourcesHandler, stored: Path, rematched: bool
    ):
        rom = Rom(id=7, platform_id=1, path_hero=self.PATH, url_hero="http://old/h.png")
        response = _FakeResponse()
        response.status_code = 503
        url = "http://example.com/h.png"

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(response)
            if rematched:
                assert await handler.replace_matched_hero(rom, url) == {
                    "url_hero": url,
                    "path_hero": "",
                }
            else:
                assert await handler.get_hero(rom, True, url) == (self.PATH, False)

        assert await AnyioPath(stored).exists() is not rematched

    async def test_a_failed_download_records_no_path(self, handler: FSResourcesHandler):
        response = _FakeResponse()
        response.status_code = 404

        with patch("handler.filesystem.resources_handler.ctx_httpx_client") as mock_ctx:
            mock_ctx.get.return_value = _FakeHttpxClient(response)
            hero = await handler.get_hero(
                Rom(id=7, platform_id=1), True, "http://example.com/h.png"
            )

        assert hero == (None, False)
