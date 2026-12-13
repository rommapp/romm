import asyncio
import fcntl
import os
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from pytest_mock import MockerFixture

from adapters.services.rom_converto import (
    RomConvertoBinaryNotFoundError,
    RomConvertoOperationError,
    RomConvertoTimeoutError,
    resolve_operation,
    rom_converto_service,
)
from config import LIBRARY_BASE_PATH, ROM_CONVERTO_CACHE_PATH
from config.config_manager import Config, ConvertoConfig
from handler.filesystem.firmware_handler import platform_firmware_dir
from islands.conversion import cache as conversion_cache
from islands.conversion.cache import (
    FAILED_FILE,
    PARTIAL_DIR,
    SERVE_GRACE_SECONDS,
    SERVED_FILE,
    FormatOutcome,
    FormatResolution,
    converted_file_path,
    get_cached_converted,
    get_or_convert,
    get_redirect_path,
    offered_download_formats,
    parse_formats,
    resolve_format_download,
)
from models.rom import Rom, RomFile


def _rom_file(**overrides: Any) -> RomFile:
    defaults: dict[str, Any] = {
        "rom_id": 1,
        "file_name": "game.iso",
        "file_path": "psp/roms",
        "file_size_bytes": 1000,
        "last_modified": 1700000000.0,
    }
    defaults.update(overrides)
    return RomFile(**defaults)


def _final_path(rom_file: RomFile) -> Path:
    resolved = resolve_operation("psp", "chd", rom_file.file_name)
    assert resolved is not None
    return converted_file_path(1, rom_file, *resolved)


def _playlist_file() -> RomFile:
    return _rom_file(
        file_name="Game.m3u", file_path="psx/roms/Game", file_size_bytes=40
    )


def _pbp_path(rom_file: RomFile) -> Path:
    resolved = resolve_operation("psx", "pbp", rom_file.file_name)
    assert resolved is not None
    return converted_file_path(1, rom_file, *resolved)


def _partial_path(final: Path) -> Path:
    return final.parent / PARTIAL_DIR / final.name


def _seed_cached(rom_file: RomFile, *, age_seconds: float = 0) -> Path:
    """Write a converted copy for `rom_file`, last served `age_seconds` ago."""
    final = _final_path(rom_file)
    final.parent.mkdir(parents=True, exist_ok=True)
    final.write_bytes(b"cached")
    served = time.time() - age_seconds
    os.utime(final, (served, served))
    return final


@contextmanager
def _held_lock(key_dir: Path, *, shared: bool = False) -> Iterator[None]:
    """Hold a key dir lock while a request or worker uses it."""
    fd = os.open(key_dir, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
    try:
        yield
    finally:
        os.close(fd)


@pytest.fixture(autouse=True)
def converto(mocker) -> ConvertoConfig:
    """The converto.* settings every cache function reads, editable per test."""
    config = ConvertoConfig()
    mocker.patch(
        "islands.conversion.cache.cm.get_config",
        return_value=Config(STRUCTURE_TEMPLATES={}, CONVERTO=config),
    )
    return config


@pytest.fixture
def cache_root(tmp_path, mocker):
    mocker.patch.object(conversion_cache, "ROM_CONVERTO_CACHE_PATH", str(tmp_path))
    return tmp_path


@pytest.fixture
def game(tmp_path_factory: pytest.TempPathFactory, mocker: MockerFixture) -> Path:
    """The folder of `_playlist_file()`, in a library apart from the cache root that cleanup sweeps."""
    library = tmp_path_factory.mktemp("library")
    mocker.patch.object(conversion_cache, "LIBRARY_BASE_PATH", str(library))
    game = library / "psx/roms/Game"
    game.mkdir(parents=True)
    return game


@pytest.fixture
def convert_outputs(mocker) -> list[Path]:
    """Fake the adapter: write each requested output and record its path."""
    outputs: list[Path] = []

    async def convert(operation, src, out, firmware_dir=None) -> None:
        outputs.append(out)
        out.write_bytes(b"converted")

    mocker.patch(
        "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
    )
    return outputs


class TestGetOrConvert:
    async def test_archive_converts_the_stored_path(self, cache_root, convert_outputs):
        f = _rom_file(
            file_name="My Game.zip",
            archive_members=[
                {"name": "rom.iso", "size": 1000},
                {"name": "readme.txt", "size": 10},
            ],
        )

        final = await get_or_convert(1, f, "psp", "chd")

        assert final is not None
        assert final.name == "My Game.chd"
        assert final.read_bytes() == b"converted"
        convert = cast(AsyncMock, rom_converto_service.convert)
        convert.assert_awaited_once()
        call = convert.await_args
        assert call is not None
        assert call.args[0].argv == ("chd", "compress")
        assert call.kwargs["src"] == Path(LIBRARY_BASE_PATH) / f.full_path
        assert call.kwargs["out"].name == "My Game.chd"
        assert convert_outputs == [call.kwargs["out"]]

    @pytest.mark.parametrize("member_size", [20, 30])
    async def test_archive_reserves_the_member_size(
        self, cache_root, converto, convert_outputs, mocker, member_size
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        f = _rom_file(
            file_name="My Game.zip",
            file_size_bytes=1,
            archive_members=[{"name": "rom.chd", "size": member_size}],
        )

        final = await get_or_convert(1, f, "psp", "iso")

        if member_size * conversion_cache.EXPANSION_RESERVE_FACTOR > 100:
            assert final is None
            assert convert_outputs == []
        else:
            assert final is not None
            assert final.name == "My Game.iso"
            assert final.read_bytes() == b"converted"
            assert len(convert_outputs) == 1

    @pytest.mark.parametrize(("track_size", "converts"), [(50, True), (150, False)])
    async def test_cue_archive_reserves_its_tracks(
        self, cache_root, converto, convert_outputs, mocker, track_size, converts
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        f = _rom_file(
            file_name="Game.zip",
            file_size_bytes=1,
            archive_members=[
                {"name": "Game.cue", "size": 1},
                {"name": "Game (Track 1).bin", "size": track_size},
            ],
        )

        final = await get_or_convert(1, f, "psx", "chd")

        assert (final is not None) is converts
        assert len(convert_outputs) == int(converts)

    async def test_unresolvable_returns_none_without_touching_disk(
        self, cache_root, convert_outputs
    ):
        f = _rom_file(file_name="game.zip")

        assert await get_or_convert(1, f, "psp", "chd") is None
        assert convert_outputs == []
        assert not any(cache_root.iterdir())

    async def test_cache_hit_returns_path_and_records_the_serve(
        self, cache_root, convert_outputs
    ):
        f = _rom_file()
        final = _seed_cached(f, age_seconds=3600)
        mtime = final.stat().st_mtime

        assert await get_or_convert(1, f, "psp", "chd") == final
        assert final.stat().st_mtime == mtime
        assert (final.parent / SERVED_FILE).stat().st_mtime > time.time() - 60
        assert convert_outputs == []

    async def test_oversized_conversion_returns_none_without_converting(
        self, cache_root, converto, convert_outputs, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)

        assert (
            await get_or_convert(1, _rom_file(file_size_bytes=101), "psp", "chd")
            is None
        )
        assert convert_outputs == []

    async def test_admission_reserves_room_for_a_decompression(
        self, cache_root, converto, convert_outputs, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        f = _rom_file(file_name="game.chd", file_size_bytes=30)

        assert await get_or_convert(1, f, "psp", "iso") is None
        assert convert_outputs == []

    async def test_admission_reserves_room_for_a_decrypting_compress(
        self, cache_root, converto, convert_outputs, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        f = _rom_file(file_name="game.cia", file_size_bytes=60)

        assert await get_or_convert(1, f, "3ds", "z3ds") is None
        assert convert_outputs == []

    @pytest.mark.parametrize(
        ("disc_sizes", "converts"),
        [
            pytest.param((60, 50), False, id="discs-over-the-cap"),
            pytest.param((40, 30), True, id="discs-within-the-cap"),
        ],
    )
    async def test_admission_reserves_room_for_every_disc_a_playlist_lists(
        self,
        game: Path,
        cache_root,
        converto,
        convert_outputs,
        mocker,
        disc_sizes: tuple[int, ...],
        converts: bool,
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        names = [f"Game (Disc {n}).chd" for n in range(1, len(disc_sizes) + 1)]
        for name, size in zip(names, disc_sizes, strict=True):
            (game / name).write_bytes(b"x" * size)
        (game / "Game.m3u").write_text("\n".join(names))

        converted = await get_or_convert(1, _playlist_file(), "psx", "pbp")

        assert (converted is not None) is converts
        assert len(convert_outputs) == int(converts)

    async def test_admission_counts_the_tracks_a_listed_cue_references(
        self, game: Path, cache_root, converto, convert_outputs, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        (game / "Game (Disc 1).cue").write_text(
            'FILE "Game (Disc 1).bin" BINARY\n  TRACK 01 MODE2/2352\n'
        )
        (game / "Game (Disc 1).bin").write_bytes(b"x" * 110)
        (game / "Game.m3u").write_text("Game (Disc 1).cue\n")

        assert await get_or_convert(1, _playlist_file(), "psx", "pbp") is None
        assert convert_outputs == []

    async def test_a_failed_playlist_converts_once_its_missing_disc_is_restored(
        self, game: Path, cache_root, mocker
    ):
        disc_2 = game / "Game (Disc 2).chd"

        async def convert(operation, src, out, firmware_dir=None) -> None:
            if not disc_2.exists():
                raise RomConvertoOperationError("Game (Disc 2).chd not found")
            out.write_bytes(b"converted")

        mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
        )
        (game / "Game (Disc 1).chd").write_bytes(b"x")
        (game / "Game.m3u").write_text("Game (Disc 1).chd\nGame (Disc 2).chd\n")
        f = _playlist_file()

        assert await get_or_convert(1, f, "psx", "pbp") is None
        assert (_pbp_path(f).parent / FAILED_FILE).exists()

        disc_2.write_bytes(b"x")

        assert await get_or_convert(1, f, "psx", "pbp") == _pbp_path(f)

    async def test_admission_evicts_an_older_copy_to_make_room(
        self, cache_root, converto, convert_outputs, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        older = _seed_cached(_rom_file(file_name="older.iso"))
        older.write_bytes(b"x" * 40)
        served = time.time() - 300
        os.utime(older, (served, served))
        f = _rom_file(file_size_bytes=70)

        assert await get_or_convert(1, f, "psp", "chd") == _final_path(f)
        assert not older.parent.exists()
        assert _final_path(f).read_bytes() == b"converted"

    async def test_admission_does_not_evict_a_recently_served_copy(
        self, cache_root, converto, convert_outputs, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        recent = _seed_cached(_rom_file(file_name="recent.iso"))
        recent.write_bytes(b"x" * 80)
        f = _rom_file(file_size_bytes=50)

        assert await get_or_convert(1, f, "psp", "chd") is None
        assert recent.read_bytes() == b"x" * 80
        assert convert_outputs == []

    @pytest.mark.parametrize(
        ("size_bytes", "blocked"),
        [
            pytest.param(101, "none", id="larger-than-cap"),
            pytest.param(70, "grace", id="insufficient-outside-grace"),
            pytest.param(70, "exclusive", id="conversion-locked"),
            pytest.param(70, "shared", id="download-locked"),
        ],
    )
    async def test_impossible_admission_preserves_other_copies(
        self, cache_root, converto, convert_outputs, mocker, size_bytes, blocked
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        older = _seed_cached(_rom_file(file_name="older.iso"))
        protected = _seed_cached(_rom_file(file_name="protected.iso"))
        older.write_bytes(b"x" * 40)
        protected.write_bytes(b"x" * 50)
        now = time.time()
        os.utime(older, (now - 300, now - 300))
        protected_age = 0 if blocked == "grace" else SERVE_GRACE_SECONDS * 2
        os.utime(protected, (now - protected_age, now - protected_age))
        holder = (
            _held_lock(protected.parent, shared=blocked == "shared")
            if blocked in ("exclusive", "shared")
            else nullcontext()
        )

        with holder:
            assert (
                await get_or_convert(
                    1, _rom_file(file_size_bytes=size_bytes), "psp", "chd"
                )
                is None
            )

        assert older.read_bytes() == b"x" * 40
        assert protected.read_bytes() == b"x" * 50
        assert convert_outputs == []

    async def test_conversion_evicts_the_least_recently_served_other_copy(
        self, cache_root, converto, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        oldest = _seed_cached(_rom_file(file_name="old.iso"), age_seconds=300)
        newer = _seed_cached(_rom_file(file_name="newer.iso"), age_seconds=200)
        oldest.write_bytes(b"x" * 40)
        newer.write_bytes(b"x" * 40)
        now = time.time()
        os.utime(oldest, (now - 300, now - 300))
        os.utime(newer, (now - 200, now - 200))
        f = _rom_file(file_size_bytes=10)

        async def convert(op, src, out, firmware_dir=None) -> None:
            out.write_bytes(b"converted" * 6)

        mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
        )

        final = await get_or_convert(1, f, "psp", "chd")

        assert final == _final_path(f)
        assert final is not None
        assert final.read_bytes() == b"converted" * 6
        assert not oldest.parent.exists()
        assert newer.exists()
        assert conversion_cache.cache_size_bytes() <= 100

    async def test_post_conversion_cleanup_failure_still_serves_the_copy(
        self, cache_root, convert_outputs, mocker
    ):
        f = _rom_file()
        final = _final_path(f)
        cleanup = conversion_cache.cleanup_stale_conversions

        def fail_after_publication(*args, **kwargs):
            if final.exists():
                raise RuntimeError("cleanup failed")
            return cleanup(*args, **kwargs)

        mocker.patch.object(
            conversion_cache,
            "cleanup_stale_conversions",
            side_effect=fail_after_publication,
        )

        assert await get_or_convert(1, f, "psp", "chd") == final
        assert final.read_bytes() == b"converted"

    async def test_locked_key_dir_returns_none(self, cache_root, convert_outputs):
        f = _rom_file()
        key_dir = _final_path(f).parent
        key_dir.mkdir(parents=True)

        with _held_lock(key_dir):
            assert await get_or_convert(1, f, "psp", "chd") is None
        assert convert_outputs == []

    async def test_concurrent_request_returns_none_while_one_converts(
        self, cache_root, mocker
    ):
        f = _rom_file()
        started = asyncio.Event()
        release = asyncio.Event()

        async def convert(op, src, out, firmware_dir=None) -> None:
            started.set()
            await release.wait()
            out.write_bytes(b"converted")

        mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
        )

        first = asyncio.create_task(get_or_convert(1, f, "psp", "chd"))
        await started.wait()
        assert await get_or_convert(1, f, "psp", "chd") is None
        release.set()
        assert await first == _final_path(f)

    async def test_queued_conversion_checks_budget_after_a_slot_opens(
        self, cache_root, converto, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        mocker.patch.object(
            conversion_cache, "_convert_semaphore", asyncio.Semaphore(1)
        )
        first_file = _rom_file(file_size_bytes=10)
        second_file = _rom_file(file_name="second.iso", file_size_bytes=10)
        second_dir = _final_path(second_file).parent
        started = asyncio.Event()
        release = asyncio.Event()

        async def convert(op, src, out, firmware_dir=None) -> None:
            started.set()
            await release.wait()
            out.write_bytes(b"x" * 100)

        mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
        )

        first = asyncio.create_task(get_or_convert(1, first_file, "psp", "chd"))
        await started.wait()
        second = asyncio.create_task(get_or_convert(1, second_file, "psp", "chd"))
        try:
            while not second.done():
                if second_dir.exists():
                    with conversion_cache._try_lock(second_dir) as locked:
                        if not locked:
                            break
                await asyncio.sleep(0)
            queued = not second.done()
        finally:
            release.set()
            results = await asyncio.gather(first, second)

        assert queued
        assert list(results) == [_final_path(first_file), None]
        assert _final_path(first_file).read_bytes() == b"x" * 100
        assert not _final_path(second_file).exists()

    async def test_writes_in_partial_dir_then_renames_into_place(
        self, cache_root, convert_outputs
    ):
        f = _rom_file()
        final = _final_path(f)

        assert await get_or_convert(1, f, "psp", "chd") == final
        assert convert_outputs == [_partial_path(final)]
        assert final.read_bytes() == b"converted"
        assert [p.name for p in final.parent.iterdir()] == [final.name]

    async def test_leading_dot_copy_survives_cleanup(self, cache_root, convert_outputs):
        f = _rom_file(file_name=".hack - Infection (USA).iso")
        final = _final_path(f)

        assert await get_or_convert(1, f, "psp", "chd") == final
        assert final.name == ".hack - Infection (USA).chd"
        assert conversion_cache.cleanup_stale_conversions() == 0
        assert final.read_bytes() == b"converted"
        assert get_cached_converted(1, f, "psp", "chd") == final

    async def test_removes_all_a_crashed_runs_partial_outputs(
        self, cache_root, convert_outputs
    ):
        f = _rom_file()
        final = _final_path(f)
        final.parent.mkdir(parents=True)
        partial = _partial_path(final)
        partial.parent.mkdir()
        for path in (
            partial,
            partial.with_name(f".{partial.name}.ABCDEF.tmp"),
            partial.with_suffix(".bin"),
        ):
            path.write_bytes(b"leftover")

        assert await get_or_convert(1, f, "psp", "chd") == final
        assert final.read_bytes() == b"converted"
        assert list(final.parent.iterdir()) == [final]

    @pytest.mark.parametrize(
        ("error", "writes_partial"),
        [
            pytest.param(RomConvertoOperationError, False, id="nonzero-exit-no-output"),
            pytest.param(RomConvertoOperationError, True, id="nonzero-exit-partials"),
            pytest.param(RomConvertoTimeoutError, True, id="timeout-partials"),
        ],
    )
    async def test_failed_conversion_retries_only_after_marker_expires(
        self, cache_root, converto, mocker, error, writes_partial
    ):
        f = _rom_file()
        final = _final_path(f)
        marker = final.parent / FAILED_FILE

        async def convert(op, src, out, firmware_dir=None) -> None:
            if writes_partial:
                out.write_bytes(b"partial")
                out.with_name(f".{out.name}.ABCDEF.tmp").write_bytes(b"scratch")
                out.with_suffix(".bin").write_bytes(b"data")
            raise error("boom")

        convert_mock = mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
        )

        assert await get_or_convert(1, f, "psp", "chd") is None
        assert list(final.parent.iterdir()) == [marker]
        assert await get_or_convert(1, f, "psp", "chd") is None
        convert_mock.assert_awaited_once()
        expired = time.time() - converto.cache_ttl_hours * 3600 - 1
        os.utime(marker, (expired, expired))
        assert conversion_cache.cleanup_stale_conversions() == 1

        async def succeed(op, src, out, firmware_dir=None) -> None:
            out.write_bytes(b"converted")

        convert_mock.side_effect = succeed
        assert await get_or_convert(1, f, "psp", "chd") == final
        assert final.read_bytes() == b"converted"
        assert not marker.exists()

    @pytest.mark.parametrize(
        "stage",
        [
            pytest.param("mkdir", id="partial-dir-error"),
            pytest.param("replace", id="publication-error"),
            pytest.param("convert-os-error", id="subprocess-os-error"),
            pytest.param("missing-binary", id="binary-not-found"),
        ],
    )
    async def test_transient_failure_retries_the_next_download(
        self, cache_root, mocker, stage
    ):
        f = _rom_file()
        final = _final_path(f)
        failed = False

        async def convert(op, src, out, firmware_dir=None) -> None:
            nonlocal failed
            if not failed and stage in ("convert-os-error", "missing-binary"):
                failed = True
                error = (
                    RomConvertoBinaryNotFoundError
                    if stage == "missing-binary"
                    else OSError
                )
                raise error("temporary failure")
            out.write_bytes(b"converted")

        mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
        )
        if stage in ("mkdir", "replace"):
            write = Path.mkdir if stage == "mkdir" else os.replace

            def fail_write_once(*args, **kwargs):
                nonlocal failed
                if not failed and (stage == "replace" or args[0].name == PARTIAL_DIR):
                    failed = True
                    raise OSError("temporary filesystem failure")
                return write(*args, **kwargs)

            mocker.patch(
                "pathlib.Path.mkdir" if stage == "mkdir" else "os.replace",
                side_effect=fail_write_once,
                autospec=True,
            )

        assert await get_or_convert(1, f, "psp", "chd") is None
        assert not (final.parent / FAILED_FILE).exists()
        assert not (final.parent / PARTIAL_DIR).exists()
        assert await get_or_convert(1, f, "psp", "chd") == final
        assert final.read_bytes() == b"converted"

    async def test_cancellation_removes_every_partial_output(self, cache_root, mocker):
        f = _rom_file()
        final = _final_path(f)
        started = asyncio.Event()

        async def convert(op, src, out, firmware_dir=None) -> None:
            out.write_bytes(b"partial")
            out.with_name(f".{out.name}.ABCDEF.tmp").write_bytes(b"scratch")
            out.with_suffix(".bin").write_bytes(b"data")
            started.set()
            await asyncio.Event().wait()

        mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
        )

        conversion = asyncio.create_task(get_or_convert(1, f, "psp", "chd"))
        await started.wait()
        conversion.cancel()
        with pytest.raises(asyncio.CancelledError):
            await conversion

        assert not final.exists()
        assert list(final.parent.iterdir()) == []

    async def test_a_conversion_runs_from_the_firmware_dir(
        self, cache_root, convert_outputs, tmp_path
    ):
        firmware_dir = tmp_path / "bios"
        f = _rom_file()

        converted = await get_or_convert(1, f, "psp", "chd", firmware_dir=firmware_dir)

        assert converted == _final_path(f)
        await_args = cast(AsyncMock, rom_converto_service.convert).await_args
        assert await_args is not None
        assert await_args.kwargs["firmware_dir"] == firmware_dir

    @pytest.mark.parametrize("key_file", ["seeddb.bin", "aes_keys.txt"])
    async def test_a_firmware_change_retries_a_failed_conversion(
        self, cache_root, mocker, tmp_path, key_file
    ):
        firmware_dir = tmp_path / "bios"
        firmware_dir.mkdir()
        (firmware_dir / "aes_keys.txt").write_bytes(b"old keys")
        f = _rom_file()
        final = _final_path(f)
        marker = final.parent / FAILED_FILE
        convert_mock = mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert",
            side_effect=RomConvertoOperationError("missing keys"),
        )

        assert (
            await get_or_convert(1, f, "psp", "chd", firmware_dir=firmware_dir) is None
        )
        failed_at = time.time() - 10
        for path in (*firmware_dir.iterdir(), firmware_dir):
            os.utime(path, (failed_at - 5, failed_at - 5))
        os.utime(marker, (failed_at, failed_at))
        assert (
            await get_or_convert(1, f, "psp", "chd", firmware_dir=firmware_dir) is None
        )
        convert_mock.assert_awaited_once()

        # A new file changes the folder's mtime; a rewritten one changes only its own.
        (firmware_dir / key_file).write_bytes(b"new keys")

        async def succeed(op, src, out, firmware_dir=None) -> None:
            out.write_bytes(b"converted")

        convert_mock.side_effect = succeed
        assert (
            await get_or_convert(1, f, "psp", "chd", firmware_dir=firmware_dir) == final
        )
        assert not marker.exists()


class TestOfferedDownloadFormats:
    @staticmethod
    def _request(*, authenticated: bool = True, kiosk_guest: bool = False) -> Any:
        return SimpleNamespace(
            user=SimpleNamespace(
                is_authenticated=authenticated, is_kiosk_guest=kiosk_guest
            )
        )

    @pytest.fixture(autouse=True)
    def enabled(self, mocker, converto):
        mocker.patch.object(conversion_cache, "ROM_CONVERTO_ENABLED", True)
        converto.download_conversion_enabled = True

    def test_archive_offers_the_single_images_targets(self):
        f = _rom_file(
            file_name="My Game.zip",
            archive_members=[
                {"name": "rom.iso", "size": 1000},
                {"name": "readme.txt", "size": 10},
            ],
        )

        assert offered_download_formats("psp", [f], self._request()) == [
            "chd",
            "cso",
            "zso",
        ]

    @pytest.mark.parametrize(
        "members",
        [
            None,
            [{"name": "disc1.iso", "size": 100}, {"name": "disc2.iso", "size": 100}],
        ],
        ids=["unlisted", "two-images"],
    )
    def test_archive_without_one_image_offers_nothing(self, members):
        f = _rom_file(file_name="My Game.zip", archive_members=members)

        assert offered_download_formats("psp", [f], self._request()) == []

    def test_lists_what_the_single_file_converts_to(self):
        files = [_rom_file(file_name="game.chd")]

        assert offered_download_formats("psp", files, self._request()) == [
            "cso",
            "iso",
            "zso",
        ]

    @pytest.mark.parametrize(
        "request_kwargs",
        [{"authenticated": False}, {"kiosk_guest": True}],
    )
    def test_nothing_for_a_caller_who_cannot_start_one(self, request_kwargs):
        files = [_rom_file(file_name="game.chd")]

        assert (
            offered_download_formats("psp", files, self._request(**request_kwargs))
            == []
        )

    def test_nothing_for_a_lone_playlist(self):
        files = [_rom_file(file_name="Game.m3u", file_path="psx/roms")]

        assert offered_download_formats("psx", files, self._request()) == []

    def test_nothing_for_several_files(self):
        files = [_rom_file(file_name="a.chd"), _rom_file(file_name="b.chd")]

        assert offered_download_formats("psp", files, self._request()) == []

    def test_nothing_with_download_conversion_off(self, converto):
        converto.download_conversion_enabled = False

        assert offered_download_formats("psp", [_rom_file()], self._request()) == []

    def test_nothing_without_rom_converto(self, mocker):
        mocker.patch.object(conversion_cache, "ROM_CONVERTO_ENABLED", False)

        assert offered_download_formats("psp", [_rom_file()], self._request()) == []


class TestGetCachedConverted:
    @pytest.mark.parametrize("file_name", ["game.zip", "game.iso"])
    def test_returns_none_when_unresolvable_or_not_cached(self, cache_root, file_name):
        f = _rom_file(file_name=file_name)

        assert get_cached_converted(1, f, "psp", "chd") is None

    @pytest.mark.parametrize("touch", [False, True])
    def test_returns_the_copy_recording_the_serve_only_when_asked(
        self, cache_root, touch
    ):
        f = _rom_file()
        final = _seed_cached(f, age_seconds=3600)
        mtime = final.stat().st_mtime

        assert get_cached_converted(1, f, "psp", "chd", touch=touch) == final
        # nginx derives the ETag from the copy's mtime, so serving must not change it.
        assert final.stat().st_mtime == mtime
        assert (final.parent / SERVED_FILE).exists() is touch

    @pytest.mark.parametrize(
        "touch",
        [
            pytest.param(False, id="lookup"),
            pytest.param(True, id="download"),
        ],
    )
    def test_returns_none_while_key_dir_is_locked(self, cache_root, touch):
        f = _rom_file()
        final = _seed_cached(f)

        with _held_lock(final.parent):
            assert get_cached_converted(1, f, "psp", "chd", touch=touch) is None

    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(FileNotFoundError, id="touch-not-found"),
            pytest.param(PermissionError, id="permission-denied"),
        ],
    )
    def test_touch_failure_still_serves_the_copy(self, cache_root, mocker, error):
        f = _rom_file()
        final = _seed_cached(f)
        mocker.patch.object(Path, "touch", side_effect=error)

        assert get_cached_converted(1, f, "psp", "chd", touch=True) == final
        assert final.read_bytes() == b"cached"

    def test_lock_open_failure_returns_none(self, cache_root, mocker):
        f = _rom_file()
        _seed_cached(f)
        mocker.patch("os.open", side_effect=PermissionError)

        assert get_cached_converted(1, f, "psp", "chd") is None

    @pytest.mark.parametrize(
        "recreate",
        [
            pytest.param(False, id="removed"),
            pytest.param(True, id="recreated"),
        ],
    )
    def test_does_not_serve_a_replaced_key_dir(self, cache_root, mocker, recreate):
        f = _rom_file()
        final = _seed_cached(f)
        flock = fcntl.flock

        def replace_dir(fd, mode):
            flock(fd, mode)
            shutil.rmtree(final.parent)
            if recreate:
                final.parent.mkdir()
                final.write_bytes(b"replacement")

        mocker.patch("fcntl.flock", side_effect=replace_dir)

        assert get_cached_converted(1, f, "psp", "chd") is None


class TestHasRoomFor:
    def test_unbounded_when_cap_is_zero(self, cache_root, converto):
        converto.cache_max_size_gb = 0

        assert conversion_cache.has_room_for(10 * conversion_cache.BYTES_PER_GB)

    def test_counts_partial_output_against_the_cap(self, cache_root, converto, mocker):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        key_dir = cache_root / "1-a"
        key_dir.mkdir()
        (key_dir / "game.chd").write_bytes(b"x" * 40)
        partial_dir = key_dir / PARTIAL_DIR
        partial_dir.mkdir()
        (partial_dir / "other.chd").write_bytes(b"x" * 20)

        assert conversion_cache.has_room_for(40)
        assert not conversion_cache.has_room_for(41)

    @pytest.mark.parametrize(
        "vanishes",
        [
            pytest.param("file", id="vanishing-file"),
            pytest.param("dir", id="vanishing-dir"),
        ],
    )
    def test_size_walk_tolerates_vanishing_entries(self, cache_root, mocker, vanishes):
        vanished = _seed_cached(_rom_file(file_name="vanished.iso"))
        survivor = _seed_cached(_rom_file(file_name="survivor.iso"))
        stat = os.stat
        scandir = os.scandir

        if vanishes == "file":

            def stat_after_removal(path, *args, **kwargs):
                if path == str(vanished):
                    vanished.unlink(missing_ok=True)
                return stat(path, *args, **kwargs)

            mocker.patch("os.stat", side_effect=stat_after_removal)
        else:

            def scan_after_removal(path):
                if path == str(vanished.parent):
                    shutil.rmtree(vanished.parent)
                return scandir(path)

            mocker.patch("os.scandir", side_effect=scan_after_removal)

        assert conversion_cache.cache_size_bytes() == len(b"cached")
        assert survivor.read_bytes() == b"cached"


def _replace_disc(game: Path) -> None:
    (game / "Game (Disc 2).chd").write_bytes(b"redumped")


def _touch_track(game: Path) -> None:
    os.utime(game / "Game (Disc 1).bin", (1, 1))


def _remove_disc(game: Path) -> None:
    (game / "Game (Disc 2).chd").unlink()


class TestConvertedFilePath:
    @pytest.fixture
    def playlist(self, game: Path) -> RomFile:
        (game / "Game (Disc 1).cue").write_text(
            'FILE "Game (Disc 1).bin" BINARY\n  TRACK 01 MODE2/2352\n'
        )
        (game / "Game (Disc 1).bin").write_bytes(b"x")
        (game / "Game (Disc 2).chd").write_bytes(b"x")
        (game / "Game.m3u").write_text("Game (Disc 1).cue\nGame (Disc 2).chd\n")
        return _playlist_file()

    def test_a_playlist_keeps_its_key_while_its_discs_stay_put(self, playlist: RomFile):
        assert _pbp_path(playlist) == _pbp_path(playlist)

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param(_replace_disc, id="replaced-disc"),
            pytest.param(_touch_track, id="touched-cue-track"),
            pytest.param(_remove_disc, id="removed-disc"),
        ],
    )
    def test_a_playlist_key_follows_every_file_it_reads(
        self, game: Path, playlist: RomFile, change: Callable[[Path], None]
    ):
        before = _pbp_path(playlist)

        change(game)

        assert _pbp_path(playlist) != before

    def test_a_playlist_listing_a_nul_byte_still_gets_a_key(self, game: Path):
        # `Path.stat()` raises ValueError on a NUL byte, which would turn the download into a 500.
        (game / "Game.m3u").write_bytes(b"Game\x00.chd\n")

        assert _pbp_path(_playlist_file()).name == "Game.pbp"

    def test_any_other_file_keys_on_itself_alone(self, mocker):
        stat = mocker.patch.object(Path, "stat")

        _final_path(_rom_file())

        stat.assert_not_called()


class TestGetRedirectPath:
    def test_relative_to_converts_cache_path(self):
        converted_path = Path(ROM_CONVERTO_CACHE_PATH) / "1-abc/Game.chd"
        assert get_redirect_path(converted_path) == Path(
            "/cache/converts/1-abc/Game.chd"
        )


class TestCleanupStaleConversions:
    def test_missing_root_is_noop(self, tmp_path, mocker):
        mocker.patch.object(
            conversion_cache, "ROM_CONVERTO_CACHE_PATH", str(tmp_path / "nope")
        )
        assert conversion_cache.cleanup_stale_conversions() == 0

    def test_deletes_expired_and_keeps_fresh(self, cache_root):
        expired = _seed_cached(_rom_file(file_name="old.iso"), age_seconds=25 * 3600)
        fresh = _seed_cached(_rom_file(file_name="new.iso"))

        assert conversion_cache.cleanup_stale_conversions() == 1
        assert not expired.parent.exists()
        assert fresh.exists()

    def test_a_recent_serve_keeps_an_old_copy(self, cache_root):
        f = _rom_file()
        final = _seed_cached(f, age_seconds=25 * 3600)
        assert get_cached_converted(1, f, "psp", "chd", touch=True) == final

        assert conversion_cache.cleanup_stale_conversions() == 0
        assert final.read_bytes() == b"cached"

    def test_deletes_an_expired_copy_with_its_served_marker(self, cache_root):
        final = _seed_cached(_rom_file(), age_seconds=26 * 3600)
        marker = final.parent / SERVED_FILE
        marker.touch()
        served = time.time() - 25 * 3600
        os.utime(marker, (served, served))

        assert conversion_cache.cleanup_stale_conversions() == 1
        assert not final.parent.exists()

    def test_removes_partial_outputs_from_a_kept_dir(self, cache_root):
        final = _seed_cached(_rom_file())
        partial = _partial_path(final)
        partial.parent.mkdir()
        for path in (
            partial,
            partial.with_name(f".{partial.name}.ABCDEF.tmp"),
            partial.with_suffix(".bin"),
        ):
            path.write_bytes(b"leftover")

        assert conversion_cache.cleanup_stale_conversions() == 0
        assert final.read_bytes() == b"cached"
        assert list(final.parent.iterdir()) == [final]

    @pytest.mark.parametrize(
        "leftover",
        [
            pytest.param(False, id="empty"),
            pytest.param(True, id="partial"),
        ],
    )
    def test_deletes_dirs_without_a_served_copy(self, cache_root, leftover):
        key_dir = cache_root / "1-e"
        key_dir.mkdir()
        if leftover:
            partial_dir = key_dir / PARTIAL_DIR
            partial_dir.mkdir()
            (partial_dir / "game.chd").write_bytes(b"partial")

        assert conversion_cache.cleanup_stale_conversions() == 1
        assert not key_dir.exists()

    def test_skips_a_dir_whose_conversion_is_running(self, cache_root):
        key_dir = cache_root / "1-busy"
        key_dir.mkdir()
        partial_dir = key_dir / PARTIAL_DIR
        partial_dir.mkdir()
        (partial_dir / "game.chd").write_bytes(b"partial")

        with _held_lock(key_dir):
            assert conversion_cache.cleanup_stale_conversions() == 0
        assert key_dir.exists()

    def test_kept_copy_remains_available_during_cleanup(self, cache_root, mocker):
        f = _rom_file()
        final = _seed_cached(f)
        files = conversion_cache._files

        def serve_during_listing(key_dir):
            listed = files(key_dir)
            assert get_cached_converted(1, f, "psp", "chd") == final
            return listed

        mocker.patch.object(
            conversion_cache, "_files", side_effect=serve_during_listing
        )

        assert conversion_cache.cleanup_stale_conversions() == 0
        assert final.read_bytes() == b"cached"

    def test_evicts_least_recently_served_over_the_cap(
        self, cache_root, converto, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        dirs = {}
        for name, age in (("old", 300), ("mid", 200), ("new", 100)):
            final = _seed_cached(_rom_file(file_name=f"{name}.iso"))
            final.write_bytes(b"x" * 40)
            os.utime(final, (time.time() - age, time.time() - age))
            dirs[name] = final.parent

        assert conversion_cache.cleanup_stale_conversions() == 1
        assert not dirs["old"].exists()
        assert dirs["mid"].exists()
        assert dirs["new"].exists()

    def test_size_eviction_orders_by_last_serve(self, cache_root, converto, mocker):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        older = _seed_cached(_rom_file(file_name="older.iso"))
        older.write_bytes(b"x" * 40)
        os.utime(older, (time.time() - 300, time.time() - 300))
        served = _seed_cached(_rom_file(file_name="served.iso"))
        served.write_bytes(b"x" * 40)
        os.utime(served, (time.time() - 400, time.time() - 400))
        (served.parent / SERVED_FILE).touch()
        newer = _seed_cached(_rom_file(file_name="newer.iso"))
        newer.write_bytes(b"x" * 40)
        os.utime(newer, (time.time() - 200, time.time() - 200))

        assert conversion_cache.cleanup_stale_conversions() == 1
        assert not older.parent.exists()
        assert served.exists()
        assert newer.exists()

    @pytest.mark.parametrize(
        "reserve_bytes",
        [
            pytest.param(0, id="post-conversion"),
            pytest.param(70, id="admission"),
        ],
    )
    def test_size_eviction_preserves_failure_markers(
        self, cache_root, converto, mocker, reserve_bytes
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        marker_dir = cache_root / "1-failed"
        marker_dir.mkdir()
        marker = marker_dir / FAILED_FILE
        marker.touch()
        served = time.time() - 3600
        os.utime(marker, (served, served))
        recent = _seed_cached(_rom_file())
        recent.write_bytes(b"x" * 120)

        assert conversion_cache.cleanup_stale_conversions(reserve_bytes) == 0
        assert marker.exists()
        assert recent.read_bytes() == b"x" * 120

    @pytest.mark.parametrize(
        ("age_seconds", "kept"),
        [
            pytest.param(SERVE_GRACE_SECONDS // 2, True, id="within-grace"),
            pytest.param(SERVE_GRACE_SECONDS * 2, False, id="after-grace"),
        ],
    )
    def test_size_eviction_respects_serve_grace(
        self, cache_root, converto, mocker, age_seconds, kept
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        final = _seed_cached(_rom_file())
        final.write_bytes(b"x" * 120)
        served = time.time() - age_seconds
        os.utime(final, (served, served))

        assert conversion_cache.cleanup_stale_conversions() == (0 if kept else 1)
        assert final.exists() is kept

    def test_size_eviction_rechecks_a_copy_served_after_the_ttl_pass(
        self, cache_root, converto, mocker
    ):
        converto.cache_max_size_gb = 1
        mocker.patch.object(conversion_cache, "BYTES_PER_GB", 100)
        f = _rom_file()
        final = _seed_cached(f)
        final.write_bytes(b"x" * 120)
        served = time.time() - 120
        os.utime(final, (served, served))
        iterdir = Path.iterdir

        def serve_after_listing(path):
            yield from iterdir(path)
            if path == cache_root:
                assert get_cached_converted(1, f, "psp", "chd", touch=True) == final

        mocker.patch.object(
            Path, "iterdir", side_effect=serve_after_listing, autospec=True
        )

        assert conversion_cache.cleanup_stale_conversions() == 0
        assert final.read_bytes() == b"x" * 120


class TestParseFormats:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            pytest.param("zso,iso", ("zso", "iso"), id="in-order"),
            pytest.param(" ZSO , iso,zso ", ("zso", "iso"), id="trimmed-deduplicated"),
            pytest.param(",,", (), id="empty"),
            pytest.param("3ds,GCM", ("cci", "iso"), id="aliases"),
        ],
    )
    def test_parses_the_list(self, raw: str, expected: tuple[str, ...]):
        assert parse_formats(raw) == expected


class TestResolveFormatDownload:
    @pytest.fixture(autouse=True)
    def enabled(self, converto, mocker):
        converto.download_conversion_enabled = True
        mocker.patch(
            "islands.conversion.cache.rom_converto_service.is_enabled",
            AsyncMock(return_value=True),
        )

    @staticmethod
    def _rom() -> Rom:
        return cast(
            Rom, SimpleNamespace(id=1, platform_slug="psp", platform_fs_slug="psp")
        )

    @staticmethod
    def _psx_rom(full_path: str) -> Rom:
        return cast(
            Rom,
            SimpleNamespace(
                id=1, platform_slug="psx", platform_fs_slug="psx", full_path=full_path
            ),
        )

    async def test_a_playlist_that_is_the_whole_rom_is_never_converted_or_served(
        self, game: Path, cache_root, convert_outputs
    ):
        # Beside other ROMs in the platform folder, the playlist can list discs whose ROMs the caller can't see.
        flat = _playlist_file()
        (game / "Hidden.chd").write_bytes(b"x")
        (game / "Game.m3u").write_text("Hidden.chd\n")
        cached = _pbp_path(flat)
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b"cached")

        resolution = await resolve_format_download(
            self._psx_rom("psx/roms/Game/Game.m3u"),
            flat,
            ("pbp",),
            allowed=True,
            start=True,
            touch=True,
        )

        assert resolution == FormatResolution(FormatOutcome.UNAVAILABLE)
        assert convert_outputs == []

    async def test_a_playlist_inside_its_own_folder_rom_converts(
        self, game: Path, cache_root, convert_outputs
    ):
        (game / "Game (Disc 1).chd").write_bytes(b"x")
        (game / "Game.m3u").write_text("Game (Disc 1).chd\n")
        f = _playlist_file()

        resolution = await resolve_format_download(
            self._psx_rom("psx/roms/Game"),
            f,
            ("pbp",),
            allowed=True,
            start=True,
            touch=True,
        )

        assert resolution == FormatResolution(FormatOutcome.CONVERTED, _pbp_path(f))
        assert len(convert_outputs) == 1

    async def test_reading_a_playlist_leaves_the_event_loop_free(
        self, cache_root, mocker
    ):
        entered, release = threading.Event(), threading.Event()
        released_in_time: list[bool] = []

        def stalled_mount(
            rom_file: RomFile,
        ) -> list[tuple[Path, os.stat_result | None]]:
            entered.set()
            # Only the test below, running on the loop, can release this read.
            released_in_time.append(release.wait(timeout=5))
            return []

        mocker.patch.object(
            conversion_cache, "_playlist_state", side_effect=stalled_mount
        )
        download = asyncio.create_task(
            resolve_format_download(
                self._psx_rom("psx/roms/Game"),
                _playlist_file(),
                ("pbp",),
                allowed=False,
                start=False,
                touch=False,
            )
        )
        await asyncio.to_thread(entered.wait, 5)
        release.set()

        await download
        assert released_in_time == [True]

    async def test_archive_download_converts_and_caches(
        self, cache_root, convert_outputs
    ):
        f = _rom_file(
            file_name="My Game.zip",
            archive_members=[
                {"name": "rom.iso", "size": 1000},
                {"name": "readme.txt", "size": 10},
            ],
        )

        resolution = await resolve_format_download(
            self._rom(), f, ("chd",), allowed=True, start=True, touch=True
        )

        assert resolution.outcome == FormatOutcome.CONVERTED
        assert resolution.path is not None
        assert resolution.path.name == "My Game.chd"
        assert resolution.path.read_bytes() == b"converted"
        convert = cast(AsyncMock, rom_converto_service.convert)
        convert.assert_awaited_once()
        call = convert.await_args
        assert call is not None
        assert call.args[0].argv == ("chd", "compress")
        assert call.kwargs["src"] == Path(LIBRARY_BASE_PATH) / f.full_path
        assert call.kwargs["out"].name == "My Game.chd"

    @pytest.mark.parametrize(
        ("members", "target", "outcome"),
        [
            (None, "chd", FormatOutcome.UNAVAILABLE),
            (
                [
                    {"name": "disc1.iso", "size": 100},
                    {"name": "disc2.iso", "size": 100},
                ],
                "chd",
                FormatOutcome.UNAVAILABLE,
            ),
            ([{"name": "rom.iso", "size": 100}], "zip", FormatOutcome.ORIGINAL),
            ([{"name": "rom.iso", "size": 100}], "iso", FormatOutcome.UNAVAILABLE),
        ],
        ids=["unlisted", "two-images", "stored-zip", "member-format"],
    )
    async def test_archive_download_rejections_and_original(
        self, cache_root, convert_outputs, members, target, outcome
    ):
        f = _rom_file(file_name="My Game.zip", archive_members=members)

        resolution = await resolve_format_download(
            self._rom(), f, (target,), allowed=True, start=True, touch=True
        )

        assert resolution == FormatResolution(outcome)
        assert convert_outputs == []

    async def test_a_listed_stored_format_wins_over_a_cached_copy(self, cache_root):
        f = _rom_file()
        _seed_cached(f)

        resolution = await resolve_format_download(
            self._rom(), f, ("chd", "iso"), allowed=True, start=True, touch=True
        )

        assert resolution == FormatResolution(FormatOutcome.ORIGINAL)

    async def test_an_aliased_files_own_extension_serves_the_original(
        self, cache_root, convert_outputs
    ):
        rom = cast(Rom, SimpleNamespace(id=1, platform_slug="3ds"))

        resolution = await resolve_format_download(
            rom,
            _rom_file(file_name="game.3ds"),
            parse_formats("3ds,cia"),
            allowed=True,
            start=True,
            touch=True,
        )

        assert resolution == FormatResolution(FormatOutcome.ORIGINAL)
        assert convert_outputs == []

    async def test_a_cached_copy_wins_over_an_earlier_uncached_format(
        self, cache_root, convert_outputs
    ):
        f = _rom_file()
        final = _seed_cached(f)

        resolution = await resolve_format_download(
            self._rom(), f, ("cso", "chd"), allowed=True, start=True, touch=True
        )

        assert resolution == FormatResolution(FormatOutcome.CONVERTED, final)
        assert convert_outputs == []

    async def test_converts_to_the_first_listed_format_it_can_produce(
        self, cache_root, convert_outputs
    ):
        f = _rom_file()

        resolution = await resolve_format_download(
            self._rom(), f, ("rvz", "cso", "chd"), allowed=True, start=True, touch=True
        )

        assert resolution.outcome == FormatOutcome.CONVERTED
        assert resolution.path is not None and resolution.path.suffix == ".cso"
        assert [out.suffix for out in convert_outputs] == [".cso"]

    async def test_skips_a_format_whose_conversion_failed(
        self, cache_root, convert_outputs
    ):
        f = _rom_file()
        failed = _final_path(f).parent
        failed.mkdir(parents=True)
        (failed / FAILED_FILE).touch()

        resolution = await resolve_format_download(
            self._rom(), f, ("chd", "cso"), allowed=True, start=True, touch=True
        )

        assert resolution.path is not None and resolution.path.suffix == ".cso"

    async def test_reports_pending_without_starting(self, cache_root, convert_outputs):
        resolution = await resolve_format_download(
            self._rom(), _rom_file(), ("chd",), allowed=True, start=False, touch=False
        )

        assert resolution.outcome == FormatOutcome.PENDING
        assert convert_outputs == []

    async def test_falls_back_to_a_later_format_when_a_conversion_fails(
        self, cache_root, mocker
    ):
        async def convert(operation, src, out, firmware_dir=None) -> None:
            if out.suffix == ".cso":
                raise RomConvertoOperationError("bad image")
            out.write_bytes(b"converted")

        mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
        )

        resolution = await resolve_format_download(
            self._rom(),
            _rom_file(),
            ("cso", "chd"),
            allowed=True,
            start=True,
            touch=True,
        )

        assert resolution.path is not None and resolution.path.suffix == ".chd"

    async def test_a_locked_key_dir_without_partial_output_is_pending(
        self, cache_root, convert_outputs
    ):
        key_dir = _final_path(_rom_file()).parent
        key_dir.mkdir(parents=True)

        with _held_lock(key_dir):
            resolution = await resolve_format_download(
                self._rom(), _rom_file(), ("chd",), allowed=True, start=True, touch=True
            )

        assert resolution.outcome == FormatOutcome.PENDING
        assert convert_outputs == []

    async def test_a_finished_conversion_is_served_while_a_download_holds_its_dir(
        self, cache_root, mocker
    ):
        f = _rom_file()
        final = _final_path(f)

        async def convert(operation, src, out, firmware_dir=None) -> None:
            out.write_bytes(b"converted")

        async def convert_then_serve(*args, **kwargs) -> Path | None:
            converted = await get_or_convert(*args, **kwargs)
            stack.enter_context(_held_lock(final.parent, shared=True))
            return converted

        mocker.patch(
            "islands.conversion.cache.rom_converto_service.convert", side_effect=convert
        )
        mocker.patch.object(
            conversion_cache, "get_or_convert", side_effect=convert_then_serve
        )
        with ExitStack() as stack:
            resolution = await resolve_format_download(
                self._rom(), f, ("chd",), allowed=True, start=True, touch=True
            )

        assert resolution == FormatResolution(FormatOutcome.CONVERTED, final)

    async def test_is_pending_without_starting_once_too_many_conversions_run(
        self, cache_root, convert_outputs, mocker
    ):
        mocker.patch.object(conversion_cache, "MAX_STARTED_CONVERSIONS", 0)

        resolution = await resolve_format_download(
            self._rom(), _rom_file(), ("chd",), allowed=True, start=True, touch=True
        )

        assert resolution.outcome == FormatOutcome.PENDING
        assert convert_outputs == []

    async def test_a_conversion_runs_from_the_rom_platform_firmware_dir(
        self, cache_root, convert_outputs
    ):
        rom = cast(
            Rom,
            SimpleNamespace(id=1, platform_slug="psp", platform_fs_slug="sony-psp"),
        )

        await resolve_format_download(
            rom, _rom_file(), ("chd",), allowed=True, start=True, touch=True
        )

        await_args = cast(AsyncMock, rom_converto_service.convert).await_args
        assert await_args is not None
        assert await_args.kwargs["firmware_dir"] == platform_firmware_dir("sony-psp")
