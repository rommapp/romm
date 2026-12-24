import os
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from pytest_mock import MockerFixture
from rq.timeouts import JobTimeoutException
from tests.utils.test_images import animated_image_bytes, truncated_animation_bytes

from tasks import tasks as tasks_module
from tasks.manual.cleanup_webp_originals import CleanupWebpOriginalsTask
from utils.filesystem import TEMP_FILE_PREFIX


def _save_image(root: Path, rel: str, fmt: str = "PNG") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), "red").save(path, format=fmt)
    return path


class TestCleanupWebpOriginalsTask:
    @pytest.fixture
    def task(self, tmp_path: Path) -> CleanupWebpOriginalsTask:
        task = CleanupWebpOriginalsTask()
        task.resources_path = tmp_path
        return task

    @pytest.fixture
    def job_meta(self, mocker: MockerFixture) -> list[dict[str, Any]]:
        updates: list[dict[str, Any]] = []
        mocker.patch.object(tasks_module, "update_job_meta", side_effect=updates.append)
        return updates

    def test_finds_only_originals_with_webp_siblings_under_artwork_roots(
        self, task: CleanupWebpOriginalsTask, tmp_path: Path
    ):
        wanted = [
            _save_image(tmp_path, "roms/1/1/cover/big.png"),
            _save_image(tmp_path, "roms/1/1/screenshots/0.jpg", "JPEG"),
            _save_image(tmp_path, "roms/1/1/box2d/box2d.png"),
            _save_image(tmp_path, "collections/2/cover/small.png"),
        ]
        for orig in wanted:
            _save_image(
                tmp_path, str(orig.relative_to(tmp_path).with_suffix(".webp")), "WEBP"
            )

        # Unconverted original (no .webp sibling) must not be touched.
        _save_image(tmp_path, "roms/1/1/fanart/fanart.png")
        # Symlinks and temp files must be ignored.
        _save_image(tmp_path, f"roms/1/1/cover/{TEMP_FILE_PREFIX}tmp.png")
        _save_image(tmp_path, f"roms/1/1/cover/{TEMP_FILE_PREFIX}tmp.webp", "WEBP")
        symlink = tmp_path / "roms/1/1/cover/link.png"
        symlink.symlink_to(wanted[0])
        _save_image(tmp_path, "roms/1/1/cover/link.webp", "WEBP")
        # Non-artwork trees under resources/ must be ignored.
        _save_image(tmp_path, "metadata/dump.png")
        _save_image(tmp_path, "metadata/dump.webp", "WEBP")
        _save_image(tmp_path, "tmp/uploads/chunk.png")
        _save_image(tmp_path, "tmp/uploads/chunk.webp", "WEBP")

        assert task._find_candidates() == sorted(wanted)

    async def test_deletes_originals_with_valid_webp_and_reports_bytes_freed(
        self,
        task: CleanupWebpOriginalsTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
    ):
        cover = _save_image(tmp_path, "roms/1/1/cover/big.png")
        shot = _save_image(tmp_path, "roms/1/1/screenshots/0.jpg", "JPEG")
        cover_webp = _save_image(tmp_path, "roms/1/1/cover/big.webp", "WEBP")
        shot_webp = _save_image(tmp_path, "roms/1/1/screenshots/0.webp", "WEBP")
        expected_bytes = cover.stat().st_size + shot.stat().st_size

        result = await task.run()

        assert result == {
            "deleted": 2,
            "skipped": 0,
            "errors": 0,
            "total": 2,
            "bytes_freed": expected_bytes,
        }
        assert not cover.exists()
        assert not shot.exists()
        assert cover_webp.is_file()
        assert shot_webp.is_file()
        # Only initial total + final flush for a small batch (no per-file writes).
        assert len(job_meta) == 2
        assert job_meta[-1] == {"cleanup_stats": result}

    async def test_skips_original_when_webp_sibling_is_empty_corrupt_or_wrong_format(
        self,
        task: CleanupWebpOriginalsTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
    ):
        empty_orig = _save_image(tmp_path, "roms/1/1/cover/big.png")
        (tmp_path / "roms/1/1/cover/big.webp").write_bytes(b"")

        corrupt_orig = _save_image(tmp_path, "roms/1/1/box2d/box2d.png")
        (tmp_path / "roms/1/1/box2d/box2d.webp").write_bytes(b"not a webp")

        wrong_fmt_orig = _save_image(tmp_path, "roms/1/1/logo/logo.png")
        _save_image(tmp_path, "roms/1/1/logo/logo.webp", "PNG")

        truncated_anim_orig = _save_image(tmp_path, "roms/1/1/fanart/fanart.gif", "GIF")
        (tmp_path / "roms/1/1/fanart/fanart.webp").write_bytes(
            truncated_animation_bytes("WEBP")
        )

        result = await task.run()

        assert result == {
            "deleted": 0,
            "skipped": 4,
            "errors": 0,
            "total": 4,
            "bytes_freed": 0,
        }
        assert empty_orig.is_file()
        assert corrupt_orig.is_file()
        assert wrong_fmt_orig.is_file()
        assert truncated_anim_orig.is_file()

    async def test_deletes_original_for_valid_animated_webp(
        self,
        task: CleanupWebpOriginalsTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
    ):
        orig = _save_image(tmp_path, "roms/1/1/cover/big.gif", "GIF")
        (tmp_path / "roms/1/1/cover/big.webp").write_bytes(animated_image_bytes("WEBP"))

        result = await task.run()

        assert result["deleted"] == 1
        assert not orig.exists()

    async def test_skips_original_newer_than_webp_sibling(
        self,
        task: CleanupWebpOriginalsTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
    ):
        orig = _save_image(tmp_path, "roms/1/1/cover/big.png")
        webp = _save_image(tmp_path, "roms/1/1/cover/big.webp", "WEBP")
        os.utime(webp, (1_700_000_000, 1_700_000_000))
        os.utime(orig, (1_700_000_010, 1_700_000_010))

        result = await task.run()

        assert result == {
            "deleted": 0,
            "skipped": 1,
            "errors": 0,
            "total": 1,
            "bytes_freed": 0,
        }
        assert orig.is_file()

    async def test_run_does_not_swallow_job_timeout(
        self,
        task: CleanupWebpOriginalsTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
        mocker: MockerFixture,
    ):
        _save_image(tmp_path, "roms/1/1/cover/big.png")
        _save_image(tmp_path, "roms/1/1/cover/big.webp", "WEBP")
        mocker.patch(
            "tasks.manual.cleanup_webp_originals._is_valid_webp",
            side_effect=JobTimeoutException("timed out"),
        )

        with pytest.raises(JobTimeoutException):
            await task.run()

    async def test_run_with_missing_resources_dir(
        self,
        task: CleanupWebpOriginalsTask,
        tmp_path: Path,
        job_meta: list[dict[str, Any]],
    ):
        task.resources_path = tmp_path / "missing"

        result = await task.run()

        assert result == {
            "deleted": 0,
            "skipped": 0,
            "errors": 0,
            "total": 0,
            "bytes_freed": 0,
        }
