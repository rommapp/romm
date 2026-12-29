import asyncio
import json
import os
import resource
import stat
import threading
import zipfile
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import patch

import anyio
import pytest

from adapters.services import rom_converto
from adapters.services.rom_converto import (
    LIBRARY_TARGETS_BY_PLATFORM,
    OPERATIONS,
    Operation,
    RomConvertoBinaryNotFoundError,
    RomConvertoError,
    RomConvertoInfo,
    RomConvertoOperationError,
    RomConvertoService,
    RomConvertoTimeoutError,
    RomConvertoUnsafeSourceError,
    canonical_format,
    check_cue_tracks,
    conversion_source,
    cue_file_names,
    cue_track_names,
    cue_tracks,
    download_targets,
    file_format,
    is_archive,
    m3u_discs,
    playlist_sources,
    resolve_operation,
)
from models.limits import TITLE_ID_MAX_LENGTH
from models.rom import RomArchiveMember, RomFile
from utils.filesystem import SERVED_FILE_MODE

# rom-converto carries the images a file embeds in its info output.
_FAKE_PNG = "iVBORw0KGgpmYWtl"


class FakeProc:
    def __init__(
        self,
        returncode: int = 0,
        stdout: bytes = b"",
        stderr: bytes = b"",
        delay: float = 0.0,
    ):
        self._stdout = stdout
        self._stderr = stderr
        self._delay = delay
        self.killed = False
        self.returncode = returncode
        self.communicating = asyncio.Event()

    async def communicate(self) -> tuple[bytes, bytes]:
        self.communicating.set()
        if self._delay and not self.killed:
            await asyncio.sleep(self._delay)
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True


@pytest.fixture
def cueless_archives():
    """Archive paths that don't exist on disk list no cue sheets."""
    with patch.object(rom_converto, "list_archive_members", return_value=[]):
        yield


@pytest.fixture
def service() -> RomConvertoService:
    return RomConvertoService()


class TestRun:
    async def test_binary_missing_raises(self) -> None:
        with (
            patch("shutil.which", return_value=None),
            pytest.raises(RomConvertoBinaryNotFoundError),
        ):
            await rom_converto._run(["info", "--json", "x"], timeout_seconds=1)

    async def test_timeout_kills_process(self) -> None:
        proc = FakeProc(delay=5.0)
        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", return_value=proc),
            pytest.raises(RomConvertoTimeoutError),
        ):
            await rom_converto._run(["info", "--json", "x"], timeout_seconds=0.01)
        assert proc.killed is True

    async def test_cancellation_kills_process(self) -> None:
        proc = FakeProc(delay=5.0)
        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", return_value=proc),
        ):
            run = asyncio.create_task(
                rom_converto._run(["info", "--json", "x"], timeout_seconds=10)
            )
            await asyncio.wait_for(proc.communicating.wait(), timeout=5)
            run.cancel()
            with pytest.raises(asyncio.CancelledError):
                await run
        assert proc.killed is True

    async def test_tmpdir_is_the_sandbox_and_inherits_environment(self):
        seen: list[Path] = []

        async def spawn(*args, cwd, env=None, **kwargs):
            assert env is not None
            assert Path(env["TMPDIR"]) == Path(cwd)
            assert env["ROMM_TEST_INHERITED"] == "inherited"
            assert await anyio.Path(cwd).is_dir()
            seen.append(Path(cwd))
            return FakeProc()

        with (
            patch.dict(os.environ, {"ROMM_TEST_INHERITED": "inherited"}),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            await rom_converto._run(["info", "--json", "Game.zip"], timeout_seconds=1)

        assert len(seen) == 1
        assert not seen[0].exists()

    async def test_sandbox_sits_under_romm_tmp_path(self, tmp_path: Path):
        root = tmp_path / "romm-tmp"
        seen: list[Path] = []

        async def spawn(*args, cwd, **kwargs):
            seen.append(Path(cwd))
            return FakeProc()

        with (
            patch.object(rom_converto, "ROMM_TMP_PATH", str(root)),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            await rom_converto._run(["info", "--json", "Game.zip"], timeout_seconds=1)

        assert seen[0].parent == root


class TestIsEnabled:
    async def test_disabled_when_config_disabled(self, service: RomConvertoService):
        with (
            patch.object(rom_converto, "ROM_CONVERTO_ENABLED", False),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
        ):
            assert await service.is_enabled() is False

    async def test_probe_fail_cached_false(self, service: RomConvertoService):
        proc = FakeProc(returncode=1)
        spawn_count = 0

        async def spawn(*args, **kwargs):
            nonlocal spawn_count
            spawn_count += 1
            return proc

        with (
            patch.object(rom_converto, "ROM_CONVERTO_ENABLED", True),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            assert await service.is_enabled() is False
            assert await service.is_enabled() is False
        assert spawn_count == 1

    @pytest.mark.parametrize(
        "error",
        [OSError(8, "Exec format error"), RomConvertoTimeoutError("timed out")],
    )
    async def test_probe_that_cannot_run_is_cached_false(
        self, service: RomConvertoService, error: Exception
    ):
        spawn_count = 0

        async def spawn(*args, **kwargs):
            nonlocal spawn_count
            spawn_count += 1
            raise error

        with (
            patch.object(rom_converto, "ROM_CONVERTO_ENABLED", True),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            assert await service.is_enabled() is False
            assert await service.is_enabled() is False
        assert spawn_count == 1

    async def test_probe_ok_logs_version(self, service: RomConvertoService, mocker):
        log_info = mocker.patch("adapters.services.rom_converto.log.info")
        proc = FakeProc(stdout=b'{"version": "0.21.0"}')
        with (
            patch.object(rom_converto, "ROM_CONVERTO_ENABLED", True),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", return_value=proc),
        ):
            assert await service.is_enabled() is True
        assert log_info.call_count == 1

    async def test_missing_binary_not_cached(self, service: RomConvertoService):
        with (
            patch.object(rom_converto, "ROM_CONVERTO_ENABLED", True),
            patch("shutil.which", return_value=None),
        ):
            assert await service.is_enabled() is False

        proc = FakeProc(stdout=b'{"version": "0.21.0"}')
        with (
            patch.object(rom_converto, "ROM_CONVERTO_ENABLED", True),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", return_value=proc),
        ):
            assert await service.is_enabled() is True


def _capture_spawn(proc: FakeProc, calls: list[tuple[str, ...]]):
    async def spawn(*args, **kwargs):
        calls.append(args)
        return proc

    return spawn


class TestReadInfos:
    async def test_batches_paths_and_keys_recognized_files(
        self, service: RomConvertoService
    ):
        records = [
            {
                "path": "/roms/game.nsp",
                "ok": True,
                "info": {
                    "kind": "nx",
                    "full": {
                        "application_title_id_hex": "0100ABCD12345000",
                        "title_version": 65536,
                    },
                },
            },
            {"path": "/roms/junk.bin", "ok": False, "error": "could not detect"},
        ]
        calls: list[tuple[str, ...]] = []
        listed: list[str] = []
        proc = FakeProc(stdout=json.dumps(records).encode())

        async def spawn(*args, **kwargs):
            calls.append(args)
            paths_file = anyio.Path(args[args.index("--paths-file") + 1])
            listed.extend((await paths_file.read_text()).split())
            return proc

        with (
            patch("shutil.which", return_value="rc"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            infos = await service.read_infos(
                [Path("/roms/game.nsp"), Path("/roms/junk.bin")]
            )

        assert len(calls) == 1
        assert listed == ["/roms/game.nsp", "/roms/junk.bin"]
        assert infos == {
            Path("/roms/game.nsp"): RomConvertoInfo(
                title_id="0100ABCD12345000", title_version=65536
            ),
            Path("/roms/junk.bin"): None,
        }

    async def test_splits_paths_into_runs_of_the_run_limit(
        self, service: RomConvertoService
    ):
        runs: list[list[str]] = []

        async def spawn(*args, **kwargs):
            paths_file = anyio.Path(args[args.index("--paths-file") + 1])
            listed = (await paths_file.read_text()).split()
            runs.append(listed)
            records = [
                {"path": p, "ok": True, "info": {"kind": "psx", "title_id": p}}
                for p in listed
            ]
            return FakeProc(stdout=json.dumps(records).encode())

        paths = [Path("/roms/a.chd"), Path("/roms/b.chd"), Path("/roms/c.chd")]
        with (
            patch("shutil.which", return_value="rc"),
            patch("asyncio.create_subprocess_exec", spawn),
            patch.object(rom_converto, "INFO_RUN_MAX_FILES", 2),
        ):
            infos = await service.read_infos(paths)

        assert runs == [["/roms/a.chd", "/roms/b.chd"], ["/roms/c.chd"]]
        assert set(infos) == set(paths)

    @pytest.mark.usefixtures("cueless_archives")
    async def test_archives_have_separate_runs(self, service: RomConvertoService):
        runs: list[list[str]] = []
        plain = [Path(f"/roms/plain-{i}.iso") for i in range(3)]
        archives = [Path("/roms/My Game.zip"), Path("/roms/Other.7Z")]
        paths = [plain[0], archives[0], plain[1], archives[1], plain[2]]

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            assert argv[:2] == ["info", "--json"]
            paths_file = anyio.Path(argv[argv.index("--paths-file") + 1])
            listed = (await paths_file.read_text()).splitlines()
            runs.append(listed)
            records = [
                {
                    "path": p,
                    "ok": True,
                    "info": {"kind": "psx", "title_id": Path(p).stem},
                }
                for p in listed
            ]
            return 0, json.dumps(records), ""

        with (
            patch.object(rom_converto, "_run", fake_run),
            patch.object(rom_converto, "INFO_RUN_MAX_FILES", 2),
        ):
            infos = await service.read_infos(paths)

        assert len(runs) == 4
        for archive in archives:
            assert [str(archive)] in runs
        plain_runs = [run for run in runs if run not in [[str(p)] for p in archives]]
        assert sorted(map(len, plain_runs)) == [1, 2]
        assert sorted(p for run in plain_runs for p in run) == sorted(map(str, plain))
        assert infos == {path: RomConvertoInfo(title_id=path.stem) for path in paths}

    @pytest.mark.usefixtures("cueless_archives")
    async def test_archive_runs_share_the_concurrency_cap(
        self, service: RomConvertoService
    ):
        running = peak = 0

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return 0, "[]", ""

        with (
            patch.object(rom_converto, "_run", fake_run),
            patch.object(rom_converto, "ROM_CONVERTO_MAX_CONCURRENCY", 3),
        ):
            await asyncio.gather(
                *(service.read_infos([Path(f"/roms/{i}.zip")]) for i in range(5))
            )

        assert peak == 3

    async def test_paths_file_is_removed(self, service: RomConvertoService):
        calls: list[tuple[str, ...]] = []
        with (
            patch("shutil.which", return_value="rc"),
            patch(
                "asyncio.create_subprocess_exec",
                _capture_spawn(FakeProc(stdout=b"[]"), calls),
            ),
        ):
            await service.read_infos([Path("/roms/game.iso")])

        paths_file = calls[0][calls[0].index("--paths-file") + 1]
        assert not await anyio.Path(paths_file).exists()

    async def test_runs_from_the_firmware_dir(
        self, service: RomConvertoService, tmp_path: Path
    ):
        cwds: list[Path] = []

        async def spawn(*args, cwd, **kwargs):
            cwds.append(Path(cwd))
            return FakeProc(stdout=b"[]")

        with (
            patch("shutil.which", return_value="rc"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            await service.read_infos([Path("/roms/game.iso")], firmware_dir=tmp_path)

        assert cwds == [tmp_path]

    @pytest.mark.parametrize("file_name", ["game.iso", "game.zip"])
    async def test_nonzero_exit_stamps_nothing(
        self, service: RomConvertoService, file_name: str
    ):
        path = Path("/roms") / file_name
        records = [{"path": str(path), "ok": False, "error": "could not detect"}]
        proc = FakeProc(
            returncode=2,
            stdout=json.dumps(records).encode(),
            stderr=b"error: bad arguments",
        )
        with (
            patch("shutil.which", return_value="rc"),
            patch("asyncio.create_subprocess_exec", return_value=proc),
        ):
            assert await service.read_infos([path]) == {}

    @pytest.mark.parametrize(
        ("file_name", "expected"),
        [("game.iso", {}), ("game.zip", {Path("/roms/game.zip"): None})],
    )
    @pytest.mark.usefixtures("cueless_archives")
    async def test_timeout_stamps_only_archives(
        self, service: RomConvertoService, file_name: str, expected
    ):
        path = Path("/roms") / file_name
        with patch.object(
            rom_converto, "_run", side_effect=RomConvertoTimeoutError("slow")
        ):
            assert await service.read_infos([path]) == expected

    @pytest.mark.parametrize(
        "stdout",
        [
            pytest.param(b"not json at all", id="non-json"),
            pytest.param(b"{}", id="object"),
            pytest.param(b"null", id="null"),
        ],
    )
    async def test_invalid_output_returns_empty(
        self, service: RomConvertoService, stdout: bytes
    ):
        proc = FakeProc(stdout=stdout)
        with (
            patch("shutil.which", return_value="rc"),
            patch("asyncio.create_subprocess_exec", return_value=proc),
        ):
            assert await service.read_infos([Path("/roms/game.iso")]) == {}

    async def test_unrecognized_files_map_to_none(self, service: RomConvertoService):
        records = [{"path": "/roms/game.iso", "ok": False, "error": "could not detect"}]
        with patch.object(
            rom_converto, "_run", return_value=(0, json.dumps(records), "")
        ):
            assert await service.read_infos([Path("/roms/game.iso")]) == {
                Path("/roms/game.iso"): None
            }

    @pytest.mark.parametrize(
        "record",
        [
            pytest.param({"path": "/roms/game.iso", "ok": True}, id="ok-without-info"),
            pytest.param({"path": "/roms/game.iso", "info": {}}, id="no-ok"),
        ],
    )
    async def test_malformed_records_are_left_out(
        self, service: RomConvertoService, record: dict[str, Any]
    ):
        with patch.object(
            rom_converto, "_run", return_value=(0, json.dumps([record]), "")
        ):
            assert await service.read_infos([Path("/roms/game.iso")]) == {}

    @pytest.mark.parametrize(
        "record",
        [
            pytest.param({"ok": False, "error": "could not detect"}, id="miss"),
            pytest.param({"info": {}}, id="no-ok"),
        ],
    )
    @pytest.mark.usefixtures("cueless_archives")
    async def test_unread_archive_maps_to_none(
        self, service: RomConvertoService, record: dict[str, Any]
    ):
        path = Path("/roms/game.zip")
        records = [{"path": str(path), **record}]
        with patch.object(
            rom_converto, "_run", return_value=(0, json.dumps(records), "")
        ):
            assert await service.read_infos([path]) == {path: None}

    @pytest.mark.parametrize(
        "path",
        [
            pytest.param(Path("/roms/bad\nname.iso"), id="newline"),
            pytest.param(Path(os.fsdecode(b"/roms/\xff.iso")), id="not-utf8"),
            pytest.param(Path("/roms/game.iso "), id="trailing-space"),
        ],
    )
    async def test_no_listable_paths_skips_the_subprocess(
        self, service: RomConvertoService, path: Path
    ):
        with patch("asyncio.create_subprocess_exec") as spawn:
            assert await service.read_infos([path]) == {}
        spawn.assert_not_called()

    async def test_a_cue_reaching_outside_its_folder_is_not_listed(
        self, service: RomConvertoService, tmp_path: Path
    ):
        unsafe = tmp_path / "unsafe.cue"
        unsafe.write_text('FILE "../secret.bin" BINARY\n')
        safe = tmp_path / "safe.cue"
        safe.write_text('FILE "safe.bin" BINARY\n')
        listed: list[str] = []

        async def spawn(*args, **kwargs):
            paths_file = anyio.Path(args[args.index("--paths-file") + 1])
            listed.extend((await paths_file.read_text()).split())
            return FakeProc(stdout=b"[]")

        with (
            patch("shutil.which", return_value="rc"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            await service.read_infos([unsafe, safe])

        assert listed == [str(safe)]

    async def test_an_archived_cue_reaching_outside_its_folder_is_not_listed(
        self, service: RomConvertoService, tmp_path: Path
    ):
        unsafe = _zip(tmp_path / "unsafe.zip", {"g.cue": 'FILE "../s.bin" BINARY\n'})

        with patch("asyncio.create_subprocess_exec") as spawn:
            assert await service.read_infos([unsafe]) == {}
        spawn.assert_not_called()


class TestReadInfosFailures:
    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(RomConvertoError("failed"), id="run-error"),
            pytest.param(RomConvertoTimeoutError("slow"), id="timeout"),
            pytest.param(OSError(8, "Exec format error"), id="os-error"),
        ],
    )
    async def test_run_failure_returns_empty(
        self, service: RomConvertoService, error: Exception
    ):
        with patch.object(rom_converto, "_run", side_effect=error):
            assert await service.read_infos([Path("/roms/game.iso")]) == {}

    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(RomConvertoBinaryNotFoundError("missing"), id="no-binary"),
            pytest.param(RomConvertoError("failed"), id="run-error"),
            pytest.param(OSError(8, "Exec format error"), id="os-error"),
        ],
    )
    async def test_archive_stays_unread_when_the_run_cannot_start(
        self, service: RomConvertoService, error: Exception
    ):
        with patch.object(rom_converto, "_run", side_effect=error):
            assert await service.read_infos([Path("/roms/game.zip")]) == {}


class TestIsolation:
    async def test_every_run_skips_the_update_check_config_and_cache(self):
        calls: list[tuple[str, ...]] = []
        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", _capture_spawn(FakeProc(), calls)),
        ):
            await rom_converto._run(["capabilities"], timeout_seconds=1)

        binary, *flags, config, subcommand = calls[0]
        assert binary == "/usr/bin/rom-converto"
        assert flags == ["--no-update-check", "--no-cache", "--config"]
        assert subcommand == "capabilities"
        assert Path(config).name == "config.toml"

    async def test_runs_from_an_empty_dir_it_removes_after(self):
        seen: list[tuple[Path, list[str], int]] = []

        def record(cwd: Path, config: str) -> None:
            assert Path(config).parent == cwd
            seen.append((cwd, os.listdir(cwd), Path(config).stat().st_size))

        async def spawn(*args, cwd, **kwargs):
            record(Path(cwd), args[args.index("--config") + 1])
            return FakeProc()

        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            await rom_converto._run(["capabilities"], timeout_seconds=1)

        [(cwd, listing, config_size)] = seen
        assert listing == ["config.toml"]
        assert config_size == 0
        assert not await asyncio.to_thread(cwd.exists)

    async def test_runs_from_the_firmware_dir_with_the_config_in_a_sandbox(
        self, tmp_path: Path
    ):
        firmware_dir = tmp_path / "bios"
        firmware_dir.mkdir()
        seen: list[tuple[Path, Path]] = []

        async def spawn(*args, cwd, **kwargs):
            config = Path(args[args.index("--config") + 1])
            assert os.listdir(config.parent) == ["config.toml"]
            assert await asyncio.to_thread(os.path.getsize, config) == 0
            assert {"--no-update-check", "--no-cache"} <= set(args)
            seen.append((Path(cwd), config.parent))
            return FakeProc()

        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            await rom_converto._run(
                ["capabilities"], timeout_seconds=1, firmware_dir=firmware_dir
            )

        [(cwd, sandbox)] = seen
        assert cwd == firmware_dir
        assert sandbox != firmware_dir
        assert not await asyncio.to_thread(sandbox.exists)
        assert firmware_dir.is_dir()

    @pytest.mark.parametrize(
        "firmware_dir_name",
        [pytest.param(None, id="none"), pytest.param("missing", id="missing-dir")],
    )
    async def test_no_existing_firmware_dir_runs_from_the_sandbox(
        self, tmp_path: Path, firmware_dir_name: str | None
    ):
        firmware_dir = (
            None if firmware_dir_name is None else tmp_path / firmware_dir_name
        )
        seen: list[tuple[Path, Path]] = []

        async def spawn(*args, cwd, **kwargs):
            config = Path(args[args.index("--config") + 1])
            seen.append((Path(cwd), config.parent))
            return FakeProc()

        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            await rom_converto._run(
                ["capabilities"], timeout_seconds=1, firmware_dir=firmware_dir
            )

        [(cwd, sandbox)] = seen
        assert cwd == sandbox

    async def test_a_firmware_dir_it_cannot_enter_runs_from_the_sandbox(
        self, tmp_path: Path
    ):
        seen: list[tuple[Path, Path]] = []

        async def spawn(*args, cwd, **kwargs):
            config = Path(args[args.index("--config") + 1])
            seen.append((Path(cwd), config.parent))
            return FakeProc()

        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
            patch("adapters.services.rom_converto.os.access", return_value=False),
        ):
            await rom_converto._run(
                ["capabilities"], timeout_seconds=1, firmware_dir=tmp_path
            )

        [(cwd, sandbox)] = seen
        assert cwd == sandbox

    @pytest.mark.parametrize(
        ("dotenv_dir", "runs_from_firmware_dir"),
        [
            pytest.param("library/bios/psp", False, id="in-firmware-dir"),
            pytest.param("library", False, id="in-library-root"),
            pytest.param(".", True, id="above-library"),
        ],
    )
    async def test_a_dotenv_the_cli_would_load_runs_it_from_the_sandbox(
        self, tmp_path: Path, dotenv_dir: str, runs_from_firmware_dir: bool
    ):
        firmware_dir = tmp_path / "library" / "bios" / "psp"
        firmware_dir.mkdir(parents=True)
        (tmp_path / dotenv_dir / ".env").write_text("RUST_LOG=trace\n")
        seen: list[tuple[Path, Path]] = []

        async def spawn(*args, cwd, **kwargs):
            config = Path(args[args.index("--config") + 1])
            seen.append((Path(cwd), config.parent))
            return FakeProc()

        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
            patch(
                "adapters.services.rom_converto.LIBRARY_BASE_PATH",
                str(tmp_path / "library"),
            ),
        ):
            await rom_converto._run(
                ["capabilities"], timeout_seconds=1, firmware_dir=firmware_dir
            )

        [(cwd, sandbox)] = seen
        assert cwd == (firmware_dir if runs_from_firmware_dir else sandbox)

    async def test_the_cli_runs_without_core_dumps(self):
        soft, hard = resource.getrlimit(resource.RLIMIT_CORE)
        if hard == 0:
            pytest.skip("core dumps are already off for this process")
        resource.setrlimit(resource.RLIMIT_CORE, (hard, hard))
        limits: list[int] = []

        async def spawn(*args, **kwargs):
            limits.append(resource.getrlimit(resource.RLIMIT_CORE)[0])
            return FakeProc()

        try:
            with (
                patch("shutil.which", return_value="/usr/bin/rom-converto"),
                patch("asyncio.create_subprocess_exec", spawn),
            ):
                await rom_converto._run(["capabilities"], timeout_seconds=1)
        finally:
            resource.setrlimit(resource.RLIMIT_CORE, (soft, hard))

        assert limits == [0]

    async def test_a_run_cancelled_while_making_its_dir_still_removes_it(self):
        made: list[Path] = []
        release = threading.Event()

        def slow_sandbox(firmware_dir: Path | None) -> tuple[Path, Path, Path]:
            release.wait(timeout=5)
            sandbox, config, cwd = make_sandbox(firmware_dir)
            made.append(sandbox)
            return sandbox, config, cwd

        make_sandbox = rom_converto._make_sandbox
        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch.object(rom_converto, "_make_sandbox", slow_sandbox),
        ):
            run = asyncio.create_task(
                rom_converto._run(["capabilities"], timeout_seconds=1)
            )
            await asyncio.sleep(0.05)
            run.cancel()
            with pytest.raises(asyncio.CancelledError):
                await run
            release.set()
            for _ in range(100):
                if made and not await asyncio.to_thread(made[0].exists):
                    break
                await asyncio.sleep(0.01)

        assert made
        assert not await asyncio.to_thread(made[0].exists)


class TestCanInspect:
    async def test_manifest_extensions_gate_inspection(
        self, service: RomConvertoService
    ):
        proc = FakeProc(
            stdout=b'{"version": "0.21.0", "info_extensions": ["ISO", "nsp"]}'
        )
        with (
            patch.object(rom_converto, "ROM_CONVERTO_ENABLED", True),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", return_value=proc),
        ):
            assert await service.is_enabled() is True

        assert service.can_inspect(Path("/roms/Game.iso")) is True
        assert service.can_inspect(Path("/roms/game.NSP")) is True
        assert service.can_inspect(Path("/roms/readme.nfo")) is False

    def test_unknown_manifest_inspects_everything(self, service: RomConvertoService):
        assert service.can_inspect(Path("/roms/anything.xyz")) is True

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Game.zip", True),
            ("Game.7Z", True),
            ("Game.rar", True),
            ("Game.tar", True),
            ("Game.tar.gz", True),
            ("Game.TGZ", True),
            ("Game.gz", False),
        ],
    )
    async def test_unrecorded_archives_are_inspected(
        self, service: RomConvertoService, name: str, expected: bool
    ):
        proc = FakeProc(stdout=b'{"version": "0.24.0", "info_extensions": ["iso"]}')
        with (
            patch.object(rom_converto, "ROM_CONVERTO_ENABLED", True),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", return_value=proc),
        ):
            assert await service.is_enabled() is True

        assert service.can_inspect(Path("/roms") / name) is expected

    @pytest.mark.parametrize(
        ("members", "expected"),
        [
            pytest.param(["Game/GAME.ISO", "readme.txt"], True, id="image"),
            pytest.param(["setup.exe", "readme.txt"], False, id="no-image"),
            pytest.param([], False, id="empty"),
        ],
    )
    async def test_recorded_archive_needs_an_inspectable_member(
        self, service: RomConvertoService, members: list[str], expected: bool
    ):
        proc = FakeProc(stdout=b'{"version": "0.24.0", "info_extensions": ["iso"]}')
        with (
            patch.object(rom_converto, "ROM_CONVERTO_ENABLED", True),
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", return_value=proc),
        ):
            assert await service.is_enabled() is True

        recorded: list[RomArchiveMember] = [
            {"name": name, "size": 1, "crc_hash": "", "md5_hash": "", "sha1_hash": ""}
            for name in members
        ]
        assert service.can_inspect(Path("/roms/Game.zip"), recorded) is expected


class TestParseInfo:

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            pytest.param(
                {
                    "kind": "nx",
                    "container_kind": "nsz",
                    "is_compressed": True,
                    "full": {
                        "title_kind": "application",
                        "required_system_version": 1073741824,
                        "title_version": 65536,
                        "application_title_id_hex": "0100000000010000",
                        "control": {
                            "icon": {"png_base64": _FAKE_PNG},
                            "display_version": "1.0.0",
                            "supported_languages": [
                                "AmericanEnglish",
                                "CanadianFrench",
                            ],
                            "titles": [
                                {
                                    "language": "Japanese",
                                    "name": "ゼルダの伝説",
                                    "publisher": "任天堂",
                                },
                                {
                                    "language": "AmericanEnglish",
                                    "name": "The Legend of Zelda",
                                    "publisher": "Nintendo",
                                },
                            ],
                        },
                    },
                },
                RomConvertoInfo(title_id="0100000000010000", title_version=65536),
                id="nx-reads-the-application-id",
            ),
            pytest.param(
                {"kind": "nx", "container_kind": "nsp"},
                RomConvertoInfo(),
                id="nx-without-prod-keys-has-no-title-id",
            ),
            pytest.param(
                {
                    "kind": "ctr",
                    "title_id": "0004000000123456",
                    "product_code": "CTR-P-AZRE",
                    "content_kind": "game",
                    "compressed": True,
                    "format": "cia",
                    "icon": {"png_base64": _FAKE_PNG},
                    "small_icon": {"png_base64": _FAKE_PNG},
                    "smdh": {
                        "region_names": ["North America", "Japan"],
                        "titles": [
                            {
                                "language": "Japanese",
                                "short_description": "ロックマンゼロ",
                                "publisher": "カプコン",
                            },
                            {
                                "language": "English",
                                "short_description": "Mega Man Zero",
                                "long_description": "Mega Man Zero",
                                "publisher": "Capcom",
                            },
                        ],
                    },
                },
                RomConvertoInfo(title_id="0004000000123456"),
                id="ctr-reads-the-title-id",
            ),
            pytest.param(
                {
                    "kind": "wup",
                    "title_id_hex": "0005000010143500",
                    "title_version": 16,
                    "content_kind": "game",
                    "image": {"png_base64": _FAKE_PNG},
                    "source_kind": "disc (GM0005000010143500)",
                    "meta": {
                        "product_code": "WUP-P-ARZE",
                        "company_name": "Nintendo",
                        "region_names": ["Europe", "Australia"],
                        "long_names": {
                            "entries": [
                                ["japanese", "ゼルダの伝説"],
                                ["english", "The Legend of Zelda"],
                            ]
                        },
                        "publishers": {
                            "entries": [["japanese", "任天堂"], ["english", "Nintendo"]]
                        },
                    },
                },
                RomConvertoInfo(title_id="10143500", title_version=16),
                id="wup-reads-the-title-id",
            ),
            pytest.param(
                {
                    "kind": "wup",
                    "title_id_hex": "0005000010143500",
                    "title_version": 16,
                },
                RomConvertoInfo(title_id="10143500", title_version=16),
                id="wup-last-8-of-title-id",
            ),
            pytest.param(
                {
                    "kind": "dol",
                    "game_id": "GZLE01",
                    "game_name": "The Legend of Zelda",
                    "disc_version": 2,
                    "region": "Usa",
                    "container": "RVZ",
                    "banner_image": {"png_base64": _FAKE_PNG},
                    "banner": {
                        "titles": [
                            {"language": "Default", "long_game_name": "ZELDA"},
                            {"language": "German", "long_game_name": ""},
                            {
                                "language": "English",
                                "long_game_name": "The Legend of Zelda",
                                "short_game_name": "Zelda",
                                "long_maker": "Nintendo",
                            },
                        ]
                    },
                },
                RomConvertoInfo(title_id="475A4C45"),
                id="dol-reads-the-game-id",
            ),
            pytest.param(
                {"kind": "dol", "game_id": "GZLE01"},
                RomConvertoInfo(title_id="475A4C45"),
                id="dol-hex-encodes-game-id",
            ),
            pytest.param(
                {
                    "kind": "rvl",
                    "game_id": "SMNE01",
                    "game_name": "New Super Mario Bros. Wii",
                    "disc_version": 1,
                    "region": "PAL",
                    "container": "iso",
                    "tmd": {"title_version": 3},
                    "imet_names": {
                        "entries": [
                            ["Japanese", "ニュースーパーマリオブラザーズWii"],
                            ["English", "New Super Mario Bros. Wii"],
                        ]
                    },
                    "maker_name": "Nintendo",
                    "image": {"png_base64": _FAKE_PNG},
                },
                RomConvertoInfo(title_id="534D4E45", title_version=3),
                id="rvl-prefers-the-tmd-title-version",
            ),
            pytest.param(
                {"kind": "rvl", "game_id": "RZTE01"},
                RomConvertoInfo(title_id="525A5445"),
                id="rvl-hex-encodes-game-id",
            ),
            pytest.param(
                {
                    "kind": "wad",
                    "container": "WAD",
                    "title_id": "00010001574B5445",
                    "title_version": 1,
                    "image": {"png_base64": _FAKE_PNG},
                },
                RomConvertoInfo(title_id="00010001574B5445", title_version=1),
                id="wad-reads-the-full-title-id",
            ),
            pytest.param(
                {
                    "kind": "ntr",
                    "game_code": "ARZE",
                    "game_title": "Single Line",
                    "rom_version": 2,
                    "banner": {
                        "titles": {
                            "entries": [
                                ["Japanese", "ホームブルー\n作者不明"],
                                ["English", "Homebrew Game\nby TestDev\nfinal release"],
                            ]
                        },
                        "icon": {"png_base64": _FAKE_PNG},
                    },
                },
                RomConvertoInfo(title_id="ARZE"),
                id="ntr-reads-the-game-code",
            ),
            pytest.param(
                {
                    "kind": "xbox",
                    "xbe": {
                        "title_id_code": "TT-027",
                        "title_name": "Stubbs the Zombie",
                        "version": 1,
                        "region_names": ["NTSC-U"],
                        "icon": {"png_base64": _FAKE_PNG},
                    },
                    "xex": {"icon": {"png_base64": _FAKE_PNG}},
                },
                RomConvertoInfo(title_id="TT-027"),
                id="xbox-reads-the-xbe-title-id",
            ),
            pytest.param(
                {
                    "kind": "xbox",
                    "xex": {
                        "title_id_hex": "4D5307E6",
                        "title_name": "Halo 3",
                        "version": "1.0.0.0",
                        "region_names": ["NTSC-U", "PAL"],
                        "icon": {"png_base64": _FAKE_PNG},
                    },
                },
                RomConvertoInfo(title_id="4D5307E6"),
                id="xbox-360-iso-reads-the-xex-title-id",
            ),
            pytest.param(
                {
                    "kind": "xbox",
                    "xbe": {"title_id_code": "TT-027", "title_id_hex": "5454001B"},
                },
                RomConvertoInfo(title_id="TT-027"),
                id="xbox-nested-xbe-code",
            ),
            pytest.param(
                {
                    "kind": "xenon",
                    "compressed_size": 725614592,
                    "logical_size": 786432000,
                    "xex": {
                        "title_id_hex": "4D5307DC",
                        "title_name": "Halo 3",
                        "version": "2.0.4552.0",
                        "region_names": ["RegionFree"],
                        "icon": {"png_base64": _FAKE_PNG},
                    },
                },
                RomConvertoInfo(title_id="4D5307DC"),
                id="xenon-reads-the-xex-title-id",
            ),
            pytest.param(
                {"kind": "xenon", "xex": {"title_id_hex": "4D5307DC"}},
                RomConvertoInfo(title_id="4D5307DC"),
                id="xenon-nested-xex-hex",
            ),
            pytest.param(
                {"kind": "psx", "title_id": "SCUS-94163", "version": "1.1"},
                RomConvertoInfo(title_id="SCUS-94163"),
                id="psx-reads-the-disc-serial",
            ),
            pytest.param(
                {
                    "kind": "psp",
                    "title": "Patapon",
                    "title_id": "UCUS98696",
                    "content_kind": "game",
                    "version": "1.0",
                    "firmware": "5.00",
                },
                RomConvertoInfo(title_id="UCUS-98696"),
                id="psp-reads-the-disc-serial",
            ),
            pytest.param(
                {
                    "kind": "pbp",
                    "title": "Patapon",
                    "disc_id": "UCUS98696",
                    "content_kind": "update",
                    "disc_version": "1.00",
                    "psp_system_ver": "5.55",
                    "icon": {"png_base64": _FAKE_PNG},
                },
                RomConvertoInfo(title_id="UCUS-98696"),
                id="pbp-reads-the-disc-id",
            ),
            pytest.param(
                {"kind": "psp", "title_id": "HOMEBREW"},
                RomConvertoInfo(title_id="HOMEBREW"),
                id="psp-keeps-nonmatching-title-id",
            ),
            pytest.param(
                {"kind": "psp", "title_id": "ulus10041"},
                RomConvertoInfo(title_id="ulus10041"),
                id="psp-keeps-lowercase-title-id",
            ),
            pytest.param(
                {
                    "kind": "ps3",
                    "title": "Gran Turismo 5",
                    "title_id": "BCUS98114",
                    "content_kind": "dlc",
                    "version": "01.02",
                    "region": "USA",
                    "firmware": "3.50",
                },
                RomConvertoInfo(title_id="BCUS98114"),
                id="ps3-reads-the-disc-serial",
            ),
            pytest.param(
                {
                    "kind": "chd",
                    "compressors": ["zstd"],
                    "logical_bytes": 1234567890,
                    "content": {
                        "kind": "psp",
                        "title": "Daxter",
                        "title_id": "UCUS98718",
                        "content_kind": "game",
                        "version": "1.00",
                        "icon": {"png_base64": _FAKE_PNG},
                        "background": {"png_base64": _FAKE_PNG},
                    },
                },
                RomConvertoInfo(title_id="UCUS-98718"),
                id="chd-reads-the-inner-psp-disc",
            ),
            pytest.param(
                {"kind": "chd", "compressors": [], "logical_bytes": 786432000},
                RomConvertoInfo(),
                id="chd-without-an-inner-disc-has-no-title-id",
            ),
            pytest.param(
                {
                    "kind": "cso",
                    "format": "zso",
                    "uncompressed_size": 456789012,
                    "content": {
                        "kind": "psx",
                        "title_id": "SCUS-94163",
                        "version": "1.1",
                    },
                },
                RomConvertoInfo(title_id="SCUS-94163"),
                id="cso-reads-the-inner-psx-disc",
            ),
            pytest.param(
                {"kind": "nds", "game_code": "AXXE"},
                RomConvertoInfo(title_id="AXXE", title_version=None),
                id="nds-falls-back-to-game-code",
            ),
            pytest.param(
                {"kind": "ps3", "title_id": "BLUS31426\x00\x00" + "X" * 150},
                RomConvertoInfo(
                    title_id=("BLUS31426" + "X" * 150)[:TITLE_ID_MAX_LENGTH]
                ),
                id="title-id-drops-nul-bytes-and-clips-at-its-column-limit",
            ),
            pytest.param(
                {"kind": "psp", "title_id": "UCUS98696\x00"},
                RomConvertoInfo(title_id="UCUS-98696"),
                id="psp-title-id-is-cleaned-before-it-is-formatted",
            ),
            pytest.param(
                {"kind": "wup", "title_id_hex": ""},
                RomConvertoInfo(),
                id="wup-empty-title-id-is-none",
            ),
            pytest.param(
                {
                    "kind": "nx",
                    "is_compressed": "yes",
                    "full": {
                        "title_kind": ["patch"],
                        "control": {"titles": {"language": "English"}},
                    },
                },
                RomConvertoInfo(),
                id="malformed-shapes-yield-nothing",
            ),
        ],
    )
    def test_parse_info(self, payload: dict[str, Any], expected: RomConvertoInfo):
        assert rom_converto._parse_info(payload) == expected


class TestConvert:
    def _op(self) -> Operation:
        return Operation(
            target="chd",
            platforms=frozenset({"psp"}),
            argv=("chd", "compress"),
            input_exts=frozenset({".iso"}),
            output_ext=".chd",
        )

    async def test_argv_is_operation_argv_plus_src_and_out(
        self, service: RomConvertoService, tmp_path: Path
    ):
        recorded: list[list[str]] = []

        src = tmp_path / "game.iso"
        out = tmp_path / "stage" / "game.chd"
        out.parent.mkdir()

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            recorded.append(argv)
            out.write_bytes(b"converted")
            return 0, "", ""

        with patch.object(rom_converto, "_run", fake_run):
            await service.convert(self._op(), src, out)

        assert recorded == [["chd", "compress", str(src), str(out)]]

    async def test_3ds_compress_passes_decrypt_before_src_and_out(
        self, service: RomConvertoService, tmp_path: Path
    ):
        recorded: list[list[str]] = []

        src = tmp_path / "game.cia"
        out = tmp_path / "stage" / "game.zcia"
        out.parent.mkdir()

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            recorded.append(argv)
            out.write_bytes(b"converted")
            return 0, "", ""

        resolved = resolve_operation("3ds", "z3ds", src.name)
        assert resolved is not None
        with patch.object(rom_converto, "_run", fake_run):
            await service.convert(resolved[0], src, out)

        assert recorded == [["ctr", "compress", "--decrypt", str(src), str(out)]]

    async def test_runs_from_the_firmware_dir(
        self, service: RomConvertoService, tmp_path: Path
    ):
        firmware_dir = tmp_path / "bios"
        firmware_dir.mkdir()
        cwds: list[Path] = []
        out = tmp_path / "stage" / "game.chd"
        out.parent.mkdir()

        async def spawn(*args, cwd, **kwargs):
            cwds.append(Path(cwd))
            out.write_bytes(b"converted")
            return FakeProc()

        with (
            patch("shutil.which", return_value="/usr/bin/rom-converto"),
            patch("asyncio.create_subprocess_exec", spawn),
        ):
            await service.convert(
                self._op(),
                tmp_path / "game.iso",
                out,
                firmware_dir=firmware_dir,
            )

        assert cwds == [firmware_dir]

    async def test_an_owner_only_output_is_made_readable_for_nginx(
        self, service: RomConvertoService, tmp_path: Path
    ):
        out = tmp_path / "game.chd"

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            out.write_bytes(b"converted")
            out.chmod(0o600)
            return 0, "", ""

        with patch.object(rom_converto, "_run", fake_run):
            await service.convert(self._op(), tmp_path / "src" / "game.iso", out)

        assert stat.S_IMODE(out.stat().st_mode) == SERVED_FILE_MODE

    @pytest.mark.parametrize(
        "written",
        [
            pytest.param(["game.chd", "game.bin"], id="split"),
            pytest.param([], id="nothing"),
        ],
    )
    async def test_output_other_than_out_raises_operation_error(
        self, service: RomConvertoService, tmp_path: Path, written: list[str]
    ):
        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            for name in written:
                (tmp_path / name).write_bytes(b"x")
            return 0, "", ""

        with (
            patch.object(rom_converto, "_run", fake_run),
            pytest.raises(RomConvertoOperationError, match="did not write exactly"),
        ):
            await service.convert(self._op(), tmp_path / "x.iso", tmp_path / "game.chd")

    async def test_nonzero_raises_operation_error_with_diagnostic(
        self, service: RomConvertoService, tmp_path: Path
    ):
        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            return 1, "", "error: bad disc key"

        src = tmp_path / "game.iso"
        out = tmp_path / "game.chd"
        with (
            patch.object(rom_converto, "_run", fake_run),
            pytest.raises(RomConvertoOperationError) as exc_info,
        ):
            await service.convert(self._op(), src, out)

        assert "bad disc key" in str(exc_info.value)

    async def test_a_cue_reaching_outside_its_folder_never_runs(
        self, service: RomConvertoService, tmp_path: Path
    ):
        cue = tmp_path / "game.cue"
        cue.write_text('FILE "/romm/config/config.yml" BINARY\n')

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            raise AssertionError("rom-converto must not run")

        with (
            patch.object(rom_converto, "_run", fake_run),
            pytest.raises(RomConvertoUnsafeSourceError),
        ):
            await service.convert(self._op(), cue, tmp_path / "stage" / "game.chd")

    async def test_an_archived_cue_reaching_outside_its_folder_never_runs(
        self, service: RomConvertoService, tmp_path: Path
    ):
        archive = _zip(
            tmp_path / "game.zip",
            {
                "disc/game.cue": '﻿FILE "/romm/config/config.yml" BINARY\n',
                "disc/game.bin": "",
            },
        )

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            raise AssertionError("rom-converto must not run")

        with (
            patch.object(rom_converto, "_run", fake_run),
            pytest.raises(RomConvertoUnsafeSourceError),
        ):
            await service.convert(self._op(), archive, tmp_path / "stage" / "g.chd")

    async def test_an_unreadable_archive_never_runs(
        self, service: RomConvertoService, tmp_path: Path
    ):
        archive = tmp_path / "game.zip"
        archive.write_bytes(b"not a zip")

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            raise AssertionError("rom-converto must not run")

        with (
            patch.object(rom_converto, "_run", fake_run),
            pytest.raises(RomConvertoUnsafeSourceError),
        ):
            await service.convert(self._op(), archive, tmp_path / "stage" / "g.chd")

    @pytest.mark.parametrize(
        "playlist",
        [
            pytest.param("../other/Game (Disc 1).chd\n", id="disc-outside"),
            pytest.param("Game (Disc 1).cue\n", id="listed-cue-track-outside"),
            pytest.param(
                "\ufeff\ufeff/romm/library/psx/private/Game.chd\n",
                id="absolute-disc-behind-repeated-boms",
            ),
            pytest.param(
                "\ufeff\ufeff../other/Game (Disc 1).chd\n",
                id="parent-disc-behind-repeated-boms",
            ),
        ],
    )
    async def test_a_playlist_reaching_outside_its_folder_never_runs(
        self, service: RomConvertoService, tmp_path: Path, playlist: str
    ):
        (tmp_path / "Game (Disc 1).cue").write_text(
            'FILE "/romm/config/config.yml" BINARY\n'
        )
        m3u = tmp_path / "Game.m3u"
        m3u.write_text(playlist)

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            raise AssertionError("rom-converto must not run")

        with (
            patch.object(rom_converto, "_run", fake_run),
            pytest.raises(RomConvertoUnsafeSourceError),
        ):
            await service.convert(_pbp_op(), m3u, tmp_path / "stage" / "Game.pbp")

    async def test_an_archived_playlist_never_runs_for_a_playlist_command(
        self, service: RomConvertoService, tmp_path: Path
    ):
        archive = _zip(
            tmp_path / "Game.zip", {"Game.chd": "", "Game.m3u": "/etc/passwd\n"}
        )

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            raise AssertionError("rom-converto must not run")

        with (
            patch.object(rom_converto, "_run", fake_run),
            pytest.raises(RomConvertoUnsafeSourceError, match="holds a playlist"),
        ):
            await service.convert(_pbp_op(), archive, tmp_path / "stage" / "Game.pbp")

    async def test_a_playlist_inside_its_folder_runs_on_the_playlist(
        self, service: RomConvertoService, tmp_path: Path
    ):
        (tmp_path / "Game (Disc 2).cue").write_text('FILE "Game (Disc 2).bin" BINARY\n')
        m3u = tmp_path / "Game.m3u"
        m3u.write_text("Game (Disc 1).chd\nGame (Disc 2).cue\n")
        out = tmp_path / "stage" / "Game.pbp"
        out.parent.mkdir()
        recorded: list[list[str]] = []

        async def fake_run(
            argv: list[str], timeout_seconds: float, firmware_dir: Path | None = None
        ):
            recorded.append(argv)
            out.write_bytes(b"converted")
            return 0, "", ""

        with patch.object(rom_converto, "_run", fake_run):
            await service.convert(_pbp_op(), m3u, out)

        assert recorded == [["psx", "to-pbp", str(m3u), str(out)]]


def _zip(path: Path, members: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in members.items():
            archive.writestr(name, text)
    return path


class TestCheckCueTracks:
    def test_accepts_an_archived_cue_with_its_tracks_beside_it(self, tmp_path: Path):
        archive = _zip(
            tmp_path / "game.zip",
            {"game.cue": 'FILE "game.bin" BINARY\n  TRACK 01 MODE1/2352\n'},
        )
        check_cue_tracks(archive)

    @pytest.mark.parametrize(
        "line",
        [
            pytest.param('FILE "../../secret.bin" BINARY', id="parent"),
            pytest.param('FILE "/etc/passwd" BINARY', id="absolute"),
            pytest.param('file "../x.bin" binary', id="lowercase"),
        ],
    )
    def test_refuses_an_archived_cue_track_outside_its_folder(
        self, tmp_path: Path, line: str
    ):
        archive = _zip(tmp_path / "game.zip", {"a.iso": "", "game.cue": line + "\n"})
        with pytest.raises(RomConvertoUnsafeSourceError):
            check_cue_tracks(archive)

    def test_refuses_an_archived_cue_too_large_to_check(self, tmp_path: Path):
        archive = _zip(tmp_path / "game.zip", {"game.cue": "REM x\n" * 10})
        with (
            patch.object(rom_converto, "SHEET_MAX_BYTES", 8),
            pytest.raises(RomConvertoUnsafeSourceError),
        ):
            check_cue_tracks(archive)

    def test_ignores_an_archive_without_a_cue(self, tmp_path: Path):
        check_cue_tracks(_zip(tmp_path / "game.zip", {"game.iso": ""}))

    @pytest.mark.parametrize("playlists", [True, False])
    def test_refuses_an_archived_playlist_only_when_asked(
        self, tmp_path: Path, playlists: bool
    ):
        archive = _zip(
            tmp_path / "game.zip", {"game.chd": "", "game.m3u": "/etc/passwd\n"}
        )
        with (
            pytest.raises(RomConvertoUnsafeSourceError, match="holds a playlist")
            if playlists
            else nullcontext()
        ):
            check_cue_tracks(archive, playlists=playlists)


def _pbp_op() -> Operation:
    resolved = resolve_operation("psx", "pbp", "Game.m3u")
    assert resolved is not None
    return resolved[0]


class TestM3uDiscs:
    def test_reads_every_disc_in_order(self, tmp_path: Path):
        (tmp_path / "Game (Disc 2).cue").write_text('FILE "Game (Disc 2).bin" BINARY\n')
        m3u = tmp_path / "Game.m3u"
        m3u.write_bytes(
            "\ufeff# Game\r\n\r\n  Game (Disc 1).chd  \r\nGame (Disc 2).cue\r\n"
            ".hidden/Game (Disc 3).chd\r\n".encode()
        )

        assert m3u_discs(m3u) == [
            tmp_path / "Game (Disc 1).chd",
            tmp_path / "Game (Disc 2).cue",
            tmp_path / ".hidden" / "Game (Disc 3).chd",
        ]

    def test_refuses_a_disc_with_a_nul_byte(self, tmp_path: Path):
        m3u = tmp_path / "Game.m3u"
        m3u.write_bytes(b"Game (Disc 1).chd\nGame\x00(Disc 2).chd\n")

        with pytest.raises(RomConvertoUnsafeSourceError, match="NUL byte"):
            m3u_discs(m3u)

    @pytest.mark.parametrize(
        "entry",
        [
            pytest.param("../Game (Disc 1).chd", id="parent"),
            pytest.param(
                "discs/../../Game (Disc 1).chd", id="climbs-out-of-a-subfolder"
            ),
            pytest.param("..", id="dotdot"),
            pytest.param("/romm/library/psx/Game (Disc 1).chd", id="absolute"),
        ],
    )
    def test_refuses_a_disc_outside_the_playlist_folder(
        self, tmp_path: Path, entry: str
    ):
        m3u = tmp_path / "Game.m3u"
        m3u.write_text(f"Game (Disc 1).chd\n{entry}\n")

        with pytest.raises(RomConvertoUnsafeSourceError, match="outside its folder"):
            m3u_discs(m3u)

    @pytest.mark.parametrize(
        "text",
        [
            pytest.param("\ufeff\ufeff\ufeffGame (Disc 1).chd\n", id="repeated-boms"),
            pytest.param("Game (Disc 1).chd\x1c\n", id="non-rust-whitespace-kept"),
            pytest.param("Game (Disc 1).chd\u2028\n", id="rust-whitespace-trimmed"),
        ],
    )
    def test_reads_an_entry_the_way_the_cli_does(self, tmp_path: Path, text: str):
        m3u = tmp_path / "Game.m3u"
        m3u.write_text(text)

        # The CLI drops every leading BOM, splits on "\n" alone, and trims Rust's whitespace.
        expected = text.lstrip("\ufeff").rstrip("\n").rstrip("\u2028")
        assert m3u_discs(m3u) == [tmp_path / expected]

    def test_a_lone_carriage_return_stays_inside_the_entry_it_splits(
        self, tmp_path: Path
    ):
        # The CLI opens this whole name, not a disc followed by a comment.
        name = "Game (Disc 1).chd\r#Game (Disc 2).chd"
        m3u = tmp_path / "Game.m3u"
        m3u.write_bytes(f"{name}\n".encode())

        assert m3u_discs(m3u) == [tmp_path / name]

    def test_refuses_more_discs_than_one_eboot_holds_before_reading_any_cue(
        self, tmp_path: Path
    ):
        # Game.cue doesn't exist: reading it would raise FileNotFoundError instead.
        m3u = tmp_path / "Game.m3u"
        m3u.write_text("Game.cue\n" * (rom_converto.PBP_MAX_DISCS + 1))

        with pytest.raises(RomConvertoUnsafeSourceError, match="more discs"):
            playlist_sources(m3u)

    @pytest.mark.parametrize(
        "entry",
        [
            pytest.param("\ufeff/etc/passwd", id="absolute"),
            pytest.param("\ufeff../Game (Disc 1).chd", id="parent"),
            pytest.param(" \ufeffGame (Disc 1).chd", id="behind-whitespace"),
        ],
    )
    def test_refuses_a_bom_past_the_first_line(self, tmp_path: Path, entry: str):
        m3u = tmp_path / "Game.m3u"
        m3u.write_text(f"Game (Disc 1).chd\n{entry}\n")

        with pytest.raises(RomConvertoUnsafeSourceError, match="BOM"):
            m3u_discs(m3u)

    def test_takes_as_many_discs_as_one_eboot_holds(self, tmp_path: Path):
        names = [
            f"Game (Disc {n}).chd" for n in range(1, rom_converto.PBP_MAX_DISCS + 1)
        ]
        m3u = tmp_path / "Game.m3u"
        m3u.write_text("\n".join(names))

        assert m3u_discs(m3u) == [tmp_path / name for name in names]


class TestPlaylistSources:
    @pytest.mark.parametrize(
        ("playlist", "cue"),
        [
            pytest.param(
                b"#" * rom_converto.SHEET_MAX_BYTES + b"\nGame.chd\n",
                None,
                id="playlist",
            ),
            pytest.param(
                b"Game.cue\n",
                b"REM" + b" " * rom_converto.SHEET_MAX_BYTES + b"\n",
                id="listed-cue",
            ),
        ],
    )
    def test_refuses_a_sheet_larger_than_any_real_one(
        self, tmp_path: Path, playlist: bytes, cue: bytes | None
    ):
        if cue is not None:
            (tmp_path / "Game.cue").write_bytes(cue)
        m3u = tmp_path / "Game.m3u"
        m3u.write_bytes(playlist)

        with pytest.raises(RomConvertoUnsafeSourceError, match="larger than"):
            playlist_sources(m3u)

    def test_checks_a_cue_whose_name_holds_a_lone_carriage_return(self, tmp_path: Path):
        name = "Game (Disc 1).chd\r#Game (Disc 2).cue"
        (tmp_path / name).write_text('FILE "../secret.bin" BINARY\n')
        m3u = tmp_path / "Game.m3u"
        m3u.write_bytes(f"{name}\n".encode())

        with pytest.raises(RomConvertoUnsafeSourceError, match="references a track"):
            playlist_sources(m3u)

    def test_refuses_a_listed_cue_whose_track_is_outside_its_folder(
        self, tmp_path: Path
    ):
        (tmp_path / "Game (Disc 1).cue").write_text('FILE "../secret.bin" BINARY\n')
        m3u = tmp_path / "Game.m3u"
        m3u.write_text("Game (Disc 1).cue\n")

        with pytest.raises(RomConvertoUnsafeSourceError, match="references a track"):
            playlist_sources(m3u)

    def test_lists_each_disc_and_each_listed_cue_followed_by_its_tracks(
        self, tmp_path: Path
    ):
        (tmp_path / "Game (Disc 1).cue").write_text(
            'FILE "Game (Disc 1) (Track 1).bin" BINARY\n'
            "  TRACK 01 MODE2/2352\n"
            'FILE "Game (Disc 1) (Track 2).bin" BINARY\n'
            "  TRACK 02 AUDIO\n"
        )
        m3u = tmp_path / "Game.m3u"
        m3u.write_text("Game (Disc 1).cue\nGame (Disc 2).chd\n")

        assert playlist_sources(m3u) == [
            tmp_path / "Game (Disc 1).cue",
            tmp_path / "Game (Disc 1) (Track 1).bin",
            tmp_path / "Game (Disc 1) (Track 2).bin",
            tmp_path / "Game (Disc 2).chd",
        ]

    def test_refuses_a_playlist_reaching_outside_its_folder(self, tmp_path: Path):
        m3u = tmp_path / "Game.m3u"
        m3u.write_text("../Game (Disc 1).chd\n")

        with pytest.raises(RomConvertoUnsafeSourceError, match="outside its folder"):
            playlist_sources(m3u)

    @pytest.mark.parametrize(
        "entry",
        [
            pytest.param("Inner.m3u", id="playlist"),
            pytest.param("Game (Disc 1).zip", id="archive"),
            pytest.param("notes.txt", id="cue-sheet-under-another-name"),
        ],
    )
    def test_refuses_a_disc_the_cli_does_not_build(self, tmp_path: Path, entry: str):
        # Never opened: the CLI's space check would parse it as a cue unchecked.
        (tmp_path / entry).write_text('FILE "/etc/shadow" BINARY\n')
        m3u = tmp_path / "Game.m3u"
        m3u.write_text(f"Game (Disc 1).chd\n{entry}\n")

        with pytest.raises(RomConvertoUnsafeSourceError, match="not a .cue or .chd"):
            playlist_sources(m3u)

    def test_a_missing_listed_cue_is_an_os_error(self, tmp_path: Path):
        m3u = tmp_path / "Game.m3u"
        m3u.write_text("Game (Disc 1).cue\n")

        with pytest.raises(FileNotFoundError):
            playlist_sources(m3u)


class TestCueTracks:
    @pytest.mark.parametrize(
        "line",
        [
            pytest.param('FILE "game (Track 1).bin" BINARY', id="quoted"),
            pytest.param("FILE track.bin BINARY", id="bare"),
            pytest.param('  FILE "track.bin" BINARY', id="indented"),
            pytest.param('\ufeff\ufeffFILE "track.bin" BINARY', id="behind-boms"),
        ],
    )
    def test_reads_a_track_beside_the_cue(self, tmp_path: Path, line: str):
        cue = tmp_path / "game.cue"
        cue.write_text(f'REM FILE "../ignored.bin" BINARY\n{line}\n  TRACK 01 AUDIO\n')

        [track] = cue_tracks(cue)

        assert track.parent == tmp_path
        assert track.name in ("game (Track 1).bin", "track.bin")

    def test_refuses_a_track_with_a_nul_byte(self, tmp_path: Path):
        cue = tmp_path / "game.cue"
        cue.write_bytes(b'FILE "track\x00.bin" BINARY\n')

        with pytest.raises(RomConvertoUnsafeSourceError, match="NUL byte"):
            cue_tracks(cue)

    def test_refuses_a_cue_larger_than_any_real_sheet(self, tmp_path: Path):
        # Past the CLI's 16 MiB line cut, RomM and the CLI would read different tracks.
        cue = tmp_path / "game.cue"
        cue.write_bytes(
            b"FILE track.bin BINARY"
            + b" " * rom_converto.SHEET_MAX_BYTES
            + b'"decoy.bin" BINARY\n'
        )

        with pytest.raises(RomConvertoUnsafeSourceError, match="larger than"):
            cue_tracks(cue)

    def test_a_bare_name_splits_only_on_what_the_cli_counts_as_whitespace(
        self, tmp_path: Path
    ):
        cue = tmp_path / "game.cue"
        cue.write_text("FILE tiny.bin\x1cactual.bin BINARY\n  TRACK 01 MODE2/2352\n")

        assert cue_tracks(cue) == [tmp_path / "tiny.bin\x1cactual.bin"]

    @pytest.mark.parametrize(
        "line",
        [
            pytest.param('FILE "../other.bin" BINARY', id="parent"),
            pytest.param('FILE "/etc/passwd" BINARY', id="absolute"),
            pytest.param("FILE ../other.bin BINARY", id="bare-parent"),
            pytest.param('FILE "sub/track.bin" BINARY', id="subfolder"),
            pytest.param('FILE ".." BINARY', id="dotdot"),
            pytest.param('FILE "" BINARY', id="empty"),
            pytest.param('FILE "track.bin BINARY', id="unbalanced-quote"),
            # The CLI reads from the first quote to the last, not the first pair.
            pytest.param('FILE "a.bin" "/../../etc/passwd" BINARY', id="two-quoted"),
            pytest.param(' \ufeffFILE "../x.bin" BINARY', id="bom-behind-whitespace"),
        ],
    )
    def test_refuses_a_track_outside_the_cue_folder(self, tmp_path: Path, line: str):
        cue = tmp_path / "game.cue"
        cue.write_text(f"{line}\n")

        with pytest.raises(RomConvertoUnsafeSourceError):
            cue_tracks(cue)

    def test_reads_names_from_text(self):
        text = (
            'REM FILE "../ignored.bin" BINARY\n'
            'FILE "Game (Track 1).bin" BINARY\n'
            "  TRACK 01 MODE2/2352\n"
            "  file track2.bin BINARY\n"
            "  TRACK 02 AUDIO\n"
        )

        assert cue_track_names(text, "Game.cue") == ["Game (Track 1).bin"]

    def test_file_names_read_leniently(self):
        text = (
            'file "lower.bin" binary\r'
            "  track 01 AUDIO\r"
            'FILE "untracked.bin" BINARY\n'
            "REM a comment\n"
        )

        assert cue_file_names(text) == ["lower.bin", "untracked.bin"]

    def test_file_names_take_a_bare_name_without_a_type(self):
        assert cue_file_names("FILE track.bin\n") == ["track.bin"]

    @pytest.mark.parametrize(
        "line",
        [
            pytest.param('file "../secret.bin" binary', id="lowercase"),
            pytest.param("File /etc/passwd BINARY", id="mixed-case-bare"),
        ],
    )
    def test_refuses_an_unsafe_name_in_any_keyword_case(self, line: str):
        with pytest.raises(RomConvertoUnsafeSourceError):
            cue_track_names(f"{line}\n  TRACK 01 MODE2/2352\n", "Game.cue")

    def test_skips_files_without_tracks(self):
        text = (
            'FILE "unused.bin" BINARY\n'
            "  track 01 AUDIO\n"
            'FILE "game.bin" BINARY\n'
            "  TRACK 01 MODE2/2352\n"
            'FILE "trailing.bin" BINARY\n'
        )

        assert cue_track_names(text, "Game.cue") == ["game.bin"]

    @pytest.mark.parametrize("separator", ["\u2028", "\x0b"])
    def test_rem_line_does_not_hide_a_track(self, separator: str):
        text = (
            'FILE "game.bin" BINARY\n'
            "  TRACK 01 MODE2/2352\n"
            'FILE "unused.bin" BINARY\n'
            f"REM ignored{separator}TRACK 02 AUDIO\n"
        )

        assert cue_track_names(text, "Game.cue") == ["game.bin"]

    def test_reads_crlf_lines(self):
        text = 'FILE "game.bin" BINARY\r\n  TRACK 01 MODE2/2352\r\n'

        assert cue_track_names(text, "Game.cue") == ["game.bin"]

    @pytest.mark.parametrize(
        "line",
        [
            pytest.param("\x1cTRACK 02 AUDIO", id="before-track"),
            pytest.param("TRACK\x1f02 AUDIO", id="inside-track"),
        ],
    )
    def test_words_split_only_on_the_cli_whitespace(self, line: str):
        text = (
            'FILE "game.bin" BINARY\n'
            "  TRACK 01 MODE2/2352\n"
            'FILE "unused.bin" BINARY\n'
            f"{line}\n"
        )

        assert cue_track_names(text, "Game.cue") == ["game.bin"]

    def test_a_lone_carriage_return_does_not_end_a_line(self, tmp_path: Path):
        cue = tmp_path / "game.cue"
        cue.write_bytes(b'FILE "game.bin" BINARY\r  TRACK 01 MODE2/2352\r')

        assert cue_tracks(cue) == []

    def test_unsafe_untracked_file_still_raises(self):
        text = (
            'FILE "game.bin" BINARY\n'
            "  TRACK 01 MODE2/2352\n"
            'FILE "../unused.bin" BINARY\n'
        )

        with pytest.raises(RomConvertoUnsafeSourceError):
            cue_track_names(text, "Game.cue")

    def test_lists_a_file_with_several_tracks_once(self):
        text = 'FILE "game.bin" BINARY\n' "  TRACK 01 MODE2/2352\n" "  TRACK 02 AUDIO\n"

        assert cue_track_names(text, "Game.cue") == ["game.bin"]

    @pytest.mark.parametrize("name", ["../x.bin", "", ".", "..", "sub/x.bin", "/x.bin"])
    def test_text_refuses_unsafe_names(self, name: str):
        with pytest.raises(RomConvertoUnsafeSourceError):
            cue_track_names(f'FILE "{name}" BINARY\n', "Game.cue")


class TestArchiveSource:
    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("Game.ZIP", True),
            ("Game.7z", True),
            ("Game.rar", True),
            ("Game.tar", True),
            ("Game.TAR.GZ", True),
            ("Game.tgz", True),
            ("Game.gz", False),
            ("Game.zip.iso", False),
        ],
    )
    def test_archive_suffix(self, name: str, expected: bool):
        assert is_archive(name) is expected

    @pytest.mark.parametrize(
        ("file_name", "members", "expected"),
        [
            pytest.param(
                "My Game.zip",
                [{"name": "rom.iso", "size": 900}, {"name": "readme.txt", "size": 10}],
                ("rom.iso", 900),
                id="single-image",
            ),
            pytest.param("Game.iso", None, ("Game.iso", 123), id="plain"),
            pytest.param(
                "Game.zip",
                [
                    {"name": "Game.cue", "size": 90},
                    {"name": "Game (Track 1).bin", "size": 900},
                    {"name": "Game (Track 2).bin", "size": 800},
                ],
                ("Game.cue", 90),
                id="cue-tracks",
            ),
            pytest.param(
                "Game.zip",
                [
                    {"name": "Game.cue", "size": 90},
                    {"name": "Game.bin", "size": 900},
                    {"name": "Game.m3u", "size": 10},
                ],
                ("Game.cue", 90),
                id="playlist-beside-cue",
            ),
            pytest.param(
                "Game.TGZ",
                [{"name": "Game.ISO", "size": 900}],
                ("Game.ISO", 900),
                id="case-insensitive",
            ),
        ],
    )
    def test_conversion_source(self, file_name, members, expected):
        rom_file = RomFile(
            file_name=file_name,
            file_path="psp/roms",
            file_size_bytes=123,
            archive_members=members,
        )

        assert conversion_source(rom_file) == expected

    @pytest.mark.parametrize(
        "names",
        [
            pytest.param(None, id="no-listing"),
            pytest.param([], id="empty"),
            pytest.param(["readme.txt"], id="no-image"),
            pytest.param(["Game.m3u"], id="playlist-only"),
            pytest.param(["d1.cue", "d2.cue"], id="two-cues"),
            pytest.param(["game.cue", "game.iso"], id="cue-and-iso"),
            pytest.param(["Bonus.avi", "Game.iso"], id="video-and-iso"),
            pytest.param(["Game.gdi", "game.cue"], id="gdi-and-cue"),
            pytest.param(["Game.3dsx", "Game.cia"], id="3dsx-and-cia"),
            pytest.param(["Game.nsp", "x.nca"], id="nca-and-nsp"),
            pytest.param(["game.iso", "__MACOSX/._game.iso"], id="appledouble-image"),
        ],
    )
    def test_ambiguous_archive_has_no_source(self, names):
        rom_file = RomFile(
            file_name="Game.zip",
            file_path="psp/roms",
            file_size_bytes=123,
            archive_members=(
                [{"name": name, "size": 900} for name in names]
                if names is not None
                else None
            ),
        )

        assert conversion_source(rom_file) is None


class TestFileFormat:
    @pytest.mark.parametrize(
        ("file_name", "expected"),
        [
            pytest.param("Game.ISO", "iso", id="target-extension"),
            pytest.param("game.zcia", "z3ds", id="compressed-3ds"),
            pytest.param("game.3ds", "cci", id="alias"),
            pytest.param("game.nkit.iso", "nkit-iso", id="compound-extension"),
            pytest.param("game.pbp", "pbp", id="input-only-extension"),
            pytest.param("game.zip", "zip", id="unknown-extension"),
            pytest.param("README", "", id="no-extension"),
        ],
    )
    def test_names_the_format(self, file_name: str, expected: str):
        assert file_format(file_name) == expected

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            pytest.param("iso", "iso", id="plain"),
            pytest.param("3ds", "cci", id="alias"),
            pytest.param("zcia", "z3ds", id="compressed-alias"),
            pytest.param("nkit-iso", "nkit-iso", id="compound-not-iso"),
        ],
    )
    def test_canonical_format_reads_aliases(self, name: str, expected: str):
        assert canonical_format(name) == expected


class TestResolveOperation:
    @pytest.mark.parametrize(
        ("platform", "target", "file_name", "argv", "input_ext", "output_name"),
        [
            (
                "ngc",
                "rvz",
                "Game.nkit.iso",
                ("dol", "migrate"),
                ".nkit.iso",
                "Game.rvz",
            ),
            ("ngc", "rvz", "Game.iso", ("dol", "compress"), ".iso", "Game.rvz"),
            ("wii", "wbfs", "Game.rvz", ("rvl", "decompress"), ".rvz", "Game.wbfs"),
            (
                "3ds",
                "z3ds",
                "Game.cia",
                ("ctr", "compress", "--decrypt"),
                ".cia",
                "Game.zcia",
            ),
            (
                "3ds",
                "z3ds",
                "Game.cci",
                ("ctr", "compress", "--decrypt"),
                ".cci",
                "Game.zcci",
            ),
            (
                "3ds",
                "z3ds",
                "Game.3ds",
                ("ctr", "compress", "--decrypt"),
                ".3ds",
                "Game.zcci",
            ),
            (
                "3ds",
                "z3ds",
                "Game.cxi",
                ("ctr", "compress", "--decrypt"),
                ".cxi",
                "Game.zcxi",
            ),
            ("3ds", "cci", "My Game.CIA", ("ctr", "convert"), ".cia", "My Game.cci"),
            ("psp", "chd", "Game.ISO", ("chd", "compress"), ".iso", "Game.chd"),
            ("psx", "pbp", "Game.chd", ("psx", "to-pbp"), ".chd", "Game.pbp"),
            ("psx", "pbp", "Game.cue", ("psx", "to-pbp"), ".cue", "Game.pbp"),
            ("psx", "pbp", "Game.M3U", ("psx", "to-pbp"), ".m3u", "Game.pbp"),
        ],
    )
    def test_resolves_operation_and_output_name(
        self,
        platform: str,
        target: str,
        file_name: str,
        argv: tuple[str, ...],
        input_ext: str,
        output_name: str,
    ):
        resolved = resolve_operation(platform, target, file_name)

        assert resolved is not None
        op, ext = resolved
        assert (op.argv, ext) == (argv, input_ext)
        assert op.output_name(Path(file_name), ext) == output_name

    @pytest.mark.parametrize(
        ("file_name", "target", "input_ext", "expected"),
        [
            ("My Game.zip", "iso", ".cso", "My Game.iso"),
            ("Game.ISO.7z", "chd", ".iso", "Game.chd"),
            ("x.TAR.GZ", "chd", ".iso", "x.chd"),
            ("Game.cso.zip", "chd", ".iso", "Game.cso.chd"),
            ("Game.ISO", "chd", ".iso", "Game.chd"),
        ],
    )
    def test_output_name_strips_archive_then_matching_input(
        self, file_name: str, target: str, input_ext: str, expected: str
    ):
        resolved = resolve_operation("psp", target, f"member{input_ext}")

        assert resolved is not None
        op, ext = resolved
        assert op.output_name(Path(file_name), ext) == expected

    @pytest.mark.parametrize(
        ("platform", "target", "file_name"),
        [
            pytest.param("psp", "iso", "Game.iso", id="already-in-target-format"),
            pytest.param("psx", "iso", "Game.chd", id="cd-chd-has-no-extract"),
            pytest.param("psx", "iso", "Game.cue", id="psx-cue-can-have-audio"),
            pytest.param("psp", "pbp", "Game.chd", id="psp-chd-is-no-ps1-disc"),
            pytest.param("saturn", "iso", "Game.cue", id="saturn-cue-can-have-audio"),
            pytest.param("segacd", "iso", "Game.cue", id="segacd-cue-can-have-audio"),
            pytest.param("dc", "iso", "Game.cue", id="dc-cue-can-have-audio"),
        ],
    )
    def test_returns_none_when_nothing_applies(
        self, platform: str, target: str, file_name: str
    ):
        assert resolve_operation(platform, target, file_name) is None

    @pytest.mark.parametrize(
        "platform",
        [
            pytest.param("psp", id="psp"),
            pytest.param("ps2", id="ps2"),
        ],
    )
    def test_dvd_cue_still_converts_to_iso(self, platform: str):
        resolved = resolve_operation(platform, "iso", "Game.cue")

        assert resolved is not None
        op, ext = resolved
        assert op.argv == ("cue", "to-iso")
        assert op.output_name(Path("Game.cue"), ext) == "Game.iso"
        assert resolve_operation(platform, "iso", "Game.cue", lossless=True) is None


class TestLibraryTargetsByPlatform:
    def test_psp_targets(self):
        assert LIBRARY_TARGETS_BY_PLATFORM["psp"] == {"chd", "cso", "iso", "zso"}

    def test_ps2_still_supports_iso(self):
        assert "iso" in LIBRARY_TARGETS_BY_PLATFORM["ps2"]

    def test_platforms_without_format_conversions(self):
        for slug in ("wiiu", "psvita", "nds", "ps3"):
            assert slug not in LIBRARY_TARGETS_BY_PLATFORM

    def test_a_lossy_conversion_is_no_library_target(self):
        assert "xbox" not in LIBRARY_TARGETS_BY_PLATFORM
        assert resolve_operation("xbox", "xiso", "game.iso") is not None
        assert resolve_operation("xbox", "xiso", "game.iso", lossless=True) is None

    def test_a_psp_eboot_is_no_library_target_for_ps1(self):
        assert LIBRARY_TARGETS_BY_PLATFORM["psx"] == {"chd"}
        assert resolve_operation("psx", "pbp", "game.chd", lossless=True) is None

    def test_3ds_compress_with_decrypt_is_a_library_target(self):
        assert "z3ds" in LIBRARY_TARGETS_BY_PLATFORM["3ds"]
        resolved = resolve_operation("3ds", "z3ds", "game.cia", lossless=True)
        assert resolved is not None
        assert resolved[0].argv == ("ctr", "compress", "--decrypt")


class TestDownloadTargets:
    @pytest.mark.parametrize(
        "platform_slug, file_name, expected",
        [
            ("psp", "game.chd", ["cso", "iso", "zso"]),
            ("psp", "game.iso", ["chd", "cso", "zso"]),
            ("xbox", "game.iso", ["xiso"]),
            ("psx", "game.chd", ["pbp"]),
            ("psx", "game.cue", ["chd", "pbp"]),
            ("psx", "game.m3u", ["pbp"]),
            ("psx", "game.pbp", []),
            ("psp", "game.txt", []),
            ("gb", "game.gb", []),
        ],
    )
    def test_lists_the_targets_a_file_converts_to(
        self, platform_slug: str, file_name: str, expected: list[str]
    ):
        assert download_targets(platform_slug, file_name) == expected

    def test_leaves_out_the_stored_format(self):
        assert "iso" not in download_targets("psp", "GAME.ISO")

    def test_no_decrypt_or_encrypt_targets(self):
        targets = {
            target
            for op in OPERATIONS
            for slug in op.platforms
            for ext in op.input_exts
            for target in download_targets(slug, f"game{ext}")
        }
        assert not targets & {"decrypted", "encrypted"}
