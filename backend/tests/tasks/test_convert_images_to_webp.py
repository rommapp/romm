import stat
from pathlib import Path
from typing import Any

import pytest
from PIL import ExifTags, Image, ImageCms
from pytest_mock import MockerFixture
from rq.timeouts import JobTimeoutException
from tests.utils.test_images import (
    DURATIONS,
    animated_image_bytes,
    png_header_bytes,
    truncated_animation_bytes,
)

import tasks.scheduled.convert_images_to_webp as webp_module
from handler.redis_handler import low_prio_queue
from tasks import tasks as tasks_module
from tasks.scheduled.convert_images_to_webp import (
    ConvertImagesToWebPTask,
    ImageConverter,
)
from utils.filesystem import SERVED_FILE_MODE, TEMP_FILE_PREFIX
from utils.images import WEBP_JPEG_QUALITY, WEBP_QUALITY, frame_durations


class TestImageConverter:
    @pytest.fixture
    def converter(self) -> ImageConverter:
        return ImageConverter()

    def test_converts_static_image(self, converter: ImageConverter, tmp_path: Path):
        source = tmp_path / "big.png"
        Image.new("RGB", (8, 8), "red").save(source)

        assert converter.convert_to_webp(source)

        with Image.open(tmp_path / "big.webp") as img:
            assert img.format == "WEBP"

    @pytest.mark.parametrize("fmt", ["GIF", "PNG", "AVIF"])
    def test_keeps_animation(self, converter: ImageConverter, tmp_path: Path, fmt: str):
        source = tmp_path / f"big.{fmt.lower()}"
        source.write_bytes(animated_image_bytes(fmt))

        assert converter.convert_to_webp(source)

        with Image.open(tmp_path / "big.webp") as img:
            assert img.format == "WEBP"
            assert frame_durations(img) == DURATIONS

    @pytest.mark.parametrize("animated", [False, True])
    def test_encodes_at_the_webp_quality(
        self,
        converter: ImageConverter,
        tmp_path: Path,
        mocker: MockerFixture,
        animated: bool,
    ):
        source = tmp_path / "big.png"
        if animated:
            source.write_bytes(animated_image_bytes("PNG"))
        else:
            Image.new("RGB", (8, 8), "red").save(source)
        save = mocker.spy(Image.Image, "save")

        assert converter.convert_to_webp(source)

        assert save.call_args.kwargs["quality"] == WEBP_QUALITY

    # Providers also save JPEGs under cover/big.png, so format detection keys on bytes.
    @pytest.mark.parametrize("name", ["0.jpg", "big.png"])
    def test_encodes_jpeg_sources_at_the_jpeg_webp_quality(
        self,
        converter: ImageConverter,
        tmp_path: Path,
        mocker: MockerFixture,
        name: str,
    ):
        source = tmp_path / name
        Image.new("RGB", (8, 8), "red").save(source, format="JPEG")
        save = mocker.spy(Image.Image, "save")

        assert converter.convert_to_webp(source)

        assert save.call_args.kwargs["quality"] == WEBP_JPEG_QUALITY

    def test_play_once_gif_stays_play_once(
        self, converter: ImageConverter, tmp_path: Path
    ):
        source = tmp_path / "big.gif"
        source.write_bytes(animated_image_bytes("GIF", [100, 100], loop=None))

        assert converter.convert_to_webp(source)

        with Image.open(tmp_path / "big.webp") as img:
            assert img.info["loop"] == 1

    def test_damaged_animation_keeps_first_frame(
        self, converter: ImageConverter, tmp_path: Path
    ):
        source = tmp_path / "big.gif"
        source.write_bytes(truncated_animation_bytes("GIF"))

        assert converter.convert_to_webp(source)

        with Image.open(tmp_path / "big.webp") as img:
            assert getattr(img, "n_frames", 1) == 1

    # Providers serve WebP under any name, and covers are stored as big.png
    @pytest.mark.parametrize("name", ["big.png", "big.webp"])
    def test_keeps_webp_source_bytes(
        self, converter: ImageConverter, tmp_path: Path, name: str
    ):
        data = animated_image_bytes("WEBP")
        (tmp_path / name).write_bytes(data)

        assert converter.convert_to_webp(tmp_path / name, force=True)

        assert (tmp_path / "big.webp").read_bytes() == data

    @pytest.mark.parametrize(
        ("mode", "color", "expected_mode"),
        [
            ("LA", (128, 0), "RGBA"),
            ("L", 128, "RGB"),
            ("CMYK", (0, 255, 255, 0), "RGB"),
        ],
    )
    def test_converts_the_color_mode_webp_cannot_hold(
        self,
        converter: ImageConverter,
        tmp_path: Path,
        mode: str,
        color: int | tuple[int, ...],
        expected_mode: str,
    ):
        source = tmp_path / "big.tiff"
        Image.new(mode, (4, 4), color).save(source)

        assert converter.convert_to_webp(source)

        with Image.open(tmp_path / "big.webp") as img:
            assert img.mode == expected_mode

    def test_keeps_a_palette_image_transparent(
        self, converter: ImageConverter, tmp_path: Path
    ):
        source = tmp_path / "big.png"
        palette = Image.new("P", (4, 4), 0)
        palette.putpalette([255, 0, 0, 0, 0, 255])
        palette.info["transparency"] = 0
        palette.save(source, transparency=0)

        assert converter.convert_to_webp(source)

        with Image.open(tmp_path / "big.webp") as img:
            pixel = img.getpixel((0, 0))
        assert isinstance(pixel, tuple)
        assert pixel[3] == 0

    @pytest.mark.parametrize(
        ("mode", "transparency"), [("RGB", (0, 0, 0)), ("L", 0), ("I;16", 0)]
    )
    def test_keeps_a_colour_key_image_transparent(
        self,
        converter: ImageConverter,
        tmp_path: Path,
        mode: str,
        transparency: int | tuple[int, ...],
    ):
        source = tmp_path / "logo.png"
        Image.new(mode, (4, 4)).save(source, transparency=transparency)

        assert converter.convert_to_webp(source)

        with Image.open(tmp_path / "logo.webp") as img:
            assert img.convert("RGBA").getpixel((0, 0))[3] == 0  # type: ignore[index]

    def test_applies_the_exif_rotation(self, converter: ImageConverter, tmp_path: Path):
        source = tmp_path / "0.jpg"
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6
        Image.new("RGB", (40, 20), "red").save(source, exif=exif)

        assert converter.convert_to_webp(source)

        with Image.open(tmp_path / "0.webp") as img:
            assert img.size == (20, 40)

    def test_scales_sixteen_bit_samples(
        self, converter: ImageConverter, tmp_path: Path
    ):
        source = tmp_path / "0.png"
        Image.new("I;16", (4, 4), 128 * 256).save(source)

        assert converter.convert_to_webp(source)

        with Image.open(tmp_path / "0.webp") as img:
            assert img.convert("L").getpixel((0, 0)) == pytest.approx(128, abs=3)

    def test_keeps_only_an_rgb_color_profile(
        self, converter: ImageConverter, tmp_path: Path
    ):
        rgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        gray = rgb[:16] + b"GRAY" + rgb[20:]
        Image.new("RGB", (4, 4)).save(tmp_path / "rgb.png", icc_profile=rgb)
        Image.new("L", (4, 4)).save(tmp_path / "gray.png", icc_profile=gray)

        assert converter.convert_to_webp(tmp_path / "rgb.png")
        assert converter.convert_to_webp(tmp_path / "gray.png")

        with Image.open(tmp_path / "rgb.webp") as img:
            assert img.info["icc_profile"] == rgb
        with Image.open(tmp_path / "gray.webp") as img:
            assert "icc_profile" not in img.info

    def test_pixel_art_never_outgrows_its_source(
        self, converter: ImageConverter, tmp_path: Path
    ):
        source = tmp_path / "0.png"
        art = Image.new("RGB", (128, 128), "red")
        for x in range(128):
            for y in range(128):
                if (x ^ y) & 3 == 0:
                    art.putpixel((x, y), (0, 0, 255))
        art.save(source)

        assert converter.convert_to_webp(source)

        assert (tmp_path / "0.webp").stat().st_size <= source.stat().st_size
        with Image.open(tmp_path / "0.webp") as img:
            assert img.convert("RGB").tobytes() == art.tobytes()

    @pytest.mark.parametrize(
        ("name", "converted"),
        [("title_screen/title_screen.png", False), ("cover/big.png", True)],
    )
    def test_only_a_cover_freezes_an_oversized_animation(
        self,
        converter: ImageConverter,
        tmp_path: Path,
        mocker: MockerFixture,
        name: str,
        converted: bool,
    ):
        source = tmp_path / name
        source.parent.mkdir()
        source.write_bytes(animated_image_bytes("PNG"))
        mocker.patch("utils.images.MAX_ANIMATION_PIXELS", 1)

        assert converter.convert_to_webp(source) is converted

        assert source.with_suffix(".webp").exists() is converted

    def test_leaves_an_existing_webp_alone(
        self, converter: ImageConverter, tmp_path: Path
    ):
        source = tmp_path / "big.png"
        Image.new("RGB", (4, 4), "red").save(source)
        (tmp_path / "big.webp").write_bytes(b"already converted")

        assert converter.convert_to_webp(source)

        assert (tmp_path / "big.webp").read_bytes() == b"already converted"

    def test_keeps_the_original(self, converter: ImageConverter, tmp_path: Path):
        source = tmp_path / "big.png"
        Image.new("RGB", (4, 4), "red").save(source)
        original = source.read_bytes()

        converter.convert_to_webp(source)

        assert source.read_bytes() == original

    def test_reports_an_unreadable_image(
        self, converter: ImageConverter, tmp_path: Path
    ):
        source = tmp_path / "big.png"
        source.write_bytes(b"not an image")

        assert not converter.convert_to_webp(source)
        assert not (tmp_path / "big.webp").exists()

    def test_writes_atomically_with_served_file_mode(
        self, converter: ImageConverter, tmp_path: Path
    ):
        source = tmp_path / "big.png"
        Image.new("RGB", (8, 8), "red").save(source)

        assert converter.convert_to_webp(source)

        webp = tmp_path / "big.webp"
        assert stat.S_IMODE(webp.stat().st_mode) == SERVED_FILE_MODE
        assert not list(tmp_path.glob(f"{TEMP_FILE_PREFIX}*"))

    def test_failed_save_leaves_no_partial_webp_or_temp_file(
        self, converter: ImageConverter, tmp_path: Path, mocker: MockerFixture
    ):
        source = tmp_path / "big.png"
        Image.new("RGB", (8, 8), "red").save(source)

        def fail_mid_write(fp: Path, *_args: Any, **_kwargs: Any) -> None:
            fp.write_bytes(b"")
            raise OSError("disk full")

        mocker.patch.object(Image.Image, "save", side_effect=fail_mid_write)

        assert not converter.convert_to_webp(source)
        assert not (tmp_path / "big.webp").exists()
        assert not list(tmp_path.glob(f"{TEMP_FILE_PREFIX}*"))

    def test_failed_force_save_removes_stale_webp_sibling(
        self, converter: ImageConverter, tmp_path: Path, mocker: MockerFixture
    ):
        source = tmp_path / "big.png"
        Image.new("RGB", (8, 8), "red").save(source)
        stale_webp = tmp_path / "big.webp"
        stale_webp.write_bytes(b"stale")
        mocker.patch.object(Image.Image, "save", side_effect=OSError("disk full"))

        assert not converter.convert_to_webp(source, force=True)
        assert not stale_webp.exists()
        assert not list(tmp_path.glob(f"{TEMP_FILE_PREFIX}*"))

    def test_cleanup_unlink_error_does_not_mask_result_or_timeout(
        self, converter: ImageConverter, tmp_path: Path, mocker: MockerFixture
    ):
        source = tmp_path / "big.png"
        Image.new("RGB", (8, 8), "red").save(source)
        mocker.patch.object(Image.Image, "save", side_effect=OSError("disk full"))
        mocker.patch.object(Path, "unlink", side_effect=PermissionError("read-only"))

        assert converter.convert_to_webp(source, force=True) is False

        mocker.patch.object(
            Image.Image, "save", side_effect=JobTimeoutException("timed out")
        )
        with pytest.raises(JobTimeoutException):
            converter.convert_to_webp(source, force=True)

    def test_skips_oversized_image_before_decoding(
        self, converter: ImageConverter, tmp_path: Path
    ):
        source = tmp_path / "bomb.png"
        source.write_bytes(png_header_bytes(10000, 8000))

        assert converter.convert_to_webp(source) is False
        assert not (tmp_path / "bomb.webp").exists()

    def test_does_not_overwrite_fresh_webp_when_source_changes_mid_encode(
        self, converter: ImageConverter, tmp_path: Path, mocker: MockerFixture
    ):
        source = tmp_path / "big.png"
        Image.new("RGB", (8, 8), "red").save(source)
        replacement = tmp_path / "fresh.png"
        Image.new("RGB", (8, 8), "blue").save(replacement)
        webp = tmp_path / "big.webp"
        real_save = Image.Image.save

        def replace_mid_encode(
            self_img: Image.Image, fp: Path, *args: Any, **kwargs: Any
        ) -> None:
            real_save(self_img, fp, *args, **kwargs)
            # Simulate a concurrent scan writing a newer source and WebP sibling.
            replacement.replace(source)
            webp.write_bytes(b"fresh-webp-from-scan")

        mocker.patch.object(
            Image.Image, "save", autospec=True, side_effect=replace_mid_encode
        )

        assert converter.convert_to_webp(source, force=False)
        assert webp.read_bytes() == b"fresh-webp-from-scan"
        assert not list(tmp_path.glob(f"{TEMP_FILE_PREFIX}*"))

    def test_does_not_overwrite_concurrent_webp_when_not_forced(
        self, converter: ImageConverter, tmp_path: Path, mocker: MockerFixture
    ):
        source = tmp_path / "big.png"
        Image.new("RGB", (8, 8), "red").save(source)
        webp = tmp_path / "big.webp"
        real_save = Image.Image.save

        def publish_sibling_mid_encode(
            self_img: Image.Image, fp: Path, *args: Any, **kwargs: Any
        ) -> None:
            real_save(self_img, fp, *args, **kwargs)
            webp.write_bytes(b"concurrent-webp")

        mocker.patch.object(
            Image.Image, "save", autospec=True, side_effect=publish_sibling_mid_encode
        )

        assert converter.convert_to_webp(source, force=False)
        assert webp.read_bytes() == b"concurrent-webp"
        assert not list(tmp_path.glob(f"{TEMP_FILE_PREFIX}*"))

    def test_reraises_job_timeout_and_cleans_up_temp_file(
        self, converter: ImageConverter, tmp_path: Path, mocker: MockerFixture
    ):
        source = tmp_path / "big.png"
        Image.new("RGB", (8, 8), "red").save(source)
        mocker.patch.object(
            Image.Image, "save", side_effect=JobTimeoutException("timed out")
        )

        with pytest.raises(JobTimeoutException):
            converter.convert_to_webp(source)

        assert not (tmp_path / "big.webp").exists()
        assert not list(tmp_path.glob(f"{TEMP_FILE_PREFIX}*"))


def _image(root: Path, rel: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    jpeg = path.suffix.lower() in (".jpg", ".jpeg")
    Image.new("RGB", (4, 4), "red").save(path, format="JPEG" if jpeg else "PNG")
    return path


def _cover(root: Path, rom: str, name: str = "big.png") -> Path:
    return _image(root, f"roms/gba/{rom}/cover/{name}")


class TestConvertImagesToWebPTask:
    @pytest.fixture
    def task(self, tmp_path: Path) -> ConvertImagesToWebPTask:
        task = ConvertImagesToWebPTask()
        task.resources_path = tmp_path
        return task

    @pytest.fixture
    def job_meta(self, mocker: MockerFixture) -> list[dict[str, Any]]:
        updates: list[dict[str, Any]] = []
        mocker.patch.object(tasks_module, "update_job_meta", side_effect=updates.append)
        return updates

    def test_finds_unconverted_resource_images(
        self, task: ConvertImagesToWebPTask, tmp_path: Path
    ):
        wanted = [
            _cover(tmp_path, "zelda"),
            _cover(tmp_path, "metroid", "small.jpg"),
            _image(tmp_path, "collections/1/cover/big.png"),
            _image(tmp_path, "roms/gba/zelda/screenshots/0.jpg"),
            _image(tmp_path, "roms/gba/zelda/box2d/box2d.png"),
            _image(tmp_path, "roms/gba/zelda/box3d/box3d.png"),
            _image(tmp_path, "roms/gba/zelda/fanart/fanart.jpg"),
            _image(tmp_path, "roms/gba/zelda/logo/logo.png"),
            _image(tmp_path, "roms/gba/zelda/retroachievements/badges/123.png"),
            _image(tmp_path, "roms/gba/zelda/steam/achievements/icon.jpg"),
            _image(tmp_path, "roms/gba/zelda/soundtracks/5.jpg"),
        ]
        # Already converted or non-convertible files in artwork trees.
        _cover(tmp_path, "mario")
        (tmp_path / "roms" / "gba" / "mario" / "cover" / "big.webp").write_bytes(b"")
        (tmp_path / "roms" / "gba" / "zelda" / "cover" / "notes.txt").write_text("")
        (tmp_path / "roms" / "gba" / "zelda" / "cover" / "small.webp").write_bytes(b"")
        (tmp_path / "roms" / "gba" / "zelda" / "video").mkdir(parents=True)
        (tmp_path / "roms" / "gba" / "zelda" / "video" / "video.mp4").write_bytes(b"")
        (tmp_path / "roms" / "gba" / "zelda" / "manual").mkdir(parents=True)
        (tmp_path / "roms" / "gba" / "zelda" / "manual" / "1.pdf").write_bytes(b"")
        (tmp_path / "roms" / "gba" / "zelda" / "logo" / "vector.svg").write_text(
            "<svg/>"
        )
        (tmp_path / "roms" / "gba" / "zelda" / "cover" / "animated.avif").write_bytes(
            animated_image_bytes("AVIF")
        )
        (tmp_path / "roms" / "gba" / "zelda" / "cover" / "link.png").symlink_to(
            tmp_path / "roms" / "gba" / "zelda" / "screenshots" / "0.jpg"
        )
        _image(tmp_path, f"roms/gba/zelda/cover/{TEMP_FILE_PREFIX}partial.png")
        # Non-artwork trees under resources/ are skipped.
        _image(tmp_path, "metadata/dump.png")
        _image(tmp_path, "tmp/uploads/chunk.png")

        assert task._find_convertible_images() == sorted(wanted)

    def test_a_missing_resources_folder_has_nothing_to_convert(
        self, task: ConvertImagesToWebPTask, tmp_path: Path
    ):
        task.resources_path = tmp_path / "missing"

        assert task._find_convertible_images() == []

    async def test_run_converts_every_cover_and_reports_the_counts(
        self,
        task: ConvertImagesToWebPTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
    ):
        covers = [_cover(tmp_path, f"rom{i}") for i in range(12)]

        result = await task.run()

        assert result == {"processed": 12, "errors": 0, "total": 12}
        assert all(cover.with_suffix(".webp").exists() for cover in covers)
        assert all(cover.exists() for cover in covers)
        assert job_meta == [
            {"conversion_stats": {"processed": done, "errors": 0, "total": 12}}
            for done in range(1, 13)
        ]

    async def test_run_counts_a_broken_image_and_carries_on(
        self,
        task: ConvertImagesToWebPTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
    ):
        good = _cover(tmp_path, "good")
        broken = _cover(tmp_path, "broken")
        broken.write_bytes(b"not an image")

        result = await task.run()

        assert result == {"processed": 1, "errors": 1, "total": 2}
        assert good.with_suffix(".webp").exists()
        assert not broken.with_suffix(".webp").exists()
        [error] = task.errors
        assert error.startswith(f"Invalid image file: {broken} - ")
        assert job_meta == [
            {"conversion_stats": {"processed": 0, "errors": 1, "total": 2}},
            {"conversion_stats": {"processed": 1, "errors": 1, "total": 2}},
        ]

    async def test_run_counts_a_failed_conversion(
        self,
        task: ConvertImagesToWebPTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
        mocker: MockerFixture,
    ):
        cover = _cover(tmp_path, "zelda")
        mocker.patch.object(task.converter, "convert_to_webp", return_value=False)

        result = await task.run()

        assert result == {"processed": 0, "errors": 1, "total": 1}
        assert task.errors == [f"Conversion failed: {cover}"]
        assert job_meta == [{"conversion_stats": result}]

    async def test_run_counts_an_unexpected_error(
        self,
        task: ConvertImagesToWebPTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
        mocker: MockerFixture,
    ):
        cover = _cover(tmp_path, "zelda")
        mocker.patch.object(
            task.converter, "convert_to_webp", side_effect=RuntimeError("boom")
        )

        result = await task.run()

        assert result == {"processed": 0, "errors": 1, "total": 1}
        assert task.errors == [f"Unexpected error: {cover} - boom"]
        assert job_meta == [{"conversion_stats": result}]

    async def test_slices_cover_every_image_once_and_then_stop(
        self,
        task: ConvertImagesToWebPTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
        mocker: MockerFixture,
    ):
        broken = _cover(tmp_path, "a")
        broken.write_bytes(b"not an image")
        covers = [_cover(tmp_path, rom) for rom in ("b", "c")]
        mocker.patch.object(webp_module, "SLICE_SECONDS", 0)
        mocker.patch.object(low_prio_queue, "get_jobs", return_value=[])
        enqueue = mocker.patch.object(webp_module, "enqueue_task")

        results = [await task.run()]
        while enqueue.call_count == len(results):
            results.append(await task.run(**enqueue.call_args.kwargs["task_kwargs"]))

        assert results == [
            {"processed": 0, "errors": 1, "total": 3},
            {"processed": 1, "errors": 0, "total": 2},
            {"processed": 1, "errors": 0, "total": 1},
        ]
        assert all(cover.with_suffix(".webp").exists() for cover in covers)

    async def test_a_slice_leaves_the_rest_to_a_pass_already_queued(
        self,
        task: ConvertImagesToWebPTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
        mocker: MockerFixture,
    ):
        _cover(tmp_path, "a")
        _cover(tmp_path, "b")
        mocker.patch.object(webp_module, "SLICE_SECONDS", 0)
        waiting = mocker.Mock(meta={"task_key": webp_module.TASK_NAME})
        mocker.patch.object(low_prio_queue, "get_jobs", return_value=[waiting])
        enqueue = mocker.patch.object(webp_module, "enqueue_task")

        await task.run()

        enqueue.assert_not_called()

    async def test_run_does_not_swallow_job_timeout(
        self,
        task: ConvertImagesToWebPTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
        mocker: MockerFixture,
    ):
        _cover(tmp_path, "zelda")
        mocker.patch.object(
            task.converter,
            "convert_to_webp",
            side_effect=JobTimeoutException("timed out"),
        )

        with pytest.raises(JobTimeoutException):
            await task.run()

    async def test_run_with_nothing_to_convert(
        self, task: ConvertImagesToWebPTask, job_meta: list[dict[str, Any]]
    ):
        result = await task.run()

        assert result == {"processed": 0, "errors": 0, "total": 0}
        assert job_meta == [{"conversion_stats": result}]

    async def test_a_second_run_starts_its_counts_from_zero(
        self,
        task: ConvertImagesToWebPTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
    ):
        _cover(tmp_path, "zelda")
        await task.run()
        _cover(tmp_path, "metroid")

        result = await task.run()

        assert result == {"processed": 1, "errors": 0, "total": 1}
