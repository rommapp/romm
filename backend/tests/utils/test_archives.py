import bz2
import gzip
import hashlib
import io
import lzma
import shutil
import struct
import subprocess
import tarfile
import threading
import time
import zipfile
import zlib
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from logger.logger import log
from utils import archives
from utils.archives import list_archive_members, read_archive_member

CHUNK = archives.FILE_READ_CHUNK_SIZE


def _fake_7z_listing(names: list[str]) -> str:
    """Build a `7zz l -slt -ba` style listing for the given member names."""
    return "\n".join(f"Path = {name}\nSize = 10\nAttributes = A\n" for name in names)


def _fake_7z_listing_sized(
    entries: list[tuple[str, int]], attributes: bool = True
) -> str:
    """Build a `7zz l -slt -ba` style listing with explicit member sizes.

    Single-stream formats (.gz/.xz) list no Attributes line at all, which
    `attributes=False` reproduces.
    """
    blocks = []
    for name, size in entries:
        block = f"Path = {name}\nSize = {size}\n"
        if attributes:
            block += "Attributes = A -rw-rw-r--\n"
        blocks.append(block)
    return "\n".join(blocks)


def _fake_mtree_listing(lines: list[str]) -> bytes:
    """Build a `bsdtar --format=mtree` style listing (always bytes, ASCII-only:
    libarchive octal-escapes every other byte)."""
    return ("#mtree\n" + "\n".join(lines) + "\n").encode()


def _patch_listings(*listings: MagicMock):
    """Have consecutive archive listings print the given mocks' `stdout`."""
    lines = [
        (
            out.splitlines()
            if isinstance(out := x.stdout, bytes)
            else out.encode().splitlines()
        )
        for x in listings
    ]
    return patch.object(archives, "_iter_listing", side_effect=lines)


def _mock_popen_streaming(
    chunk_streams: list[list[bytes]],
    returncodes: list[int],
    stderr: bytes = b"",
):
    """Build a subprocess.Popen mock whose consecutive context-managed calls
    stream the given chunk lists and finish with the given return codes.

    `stderr` bytes are written into the file object the caller passes as the
    `stderr` argument, mirroring 7zz writing diagnostics to a file-backed
    stderr."""
    popen = MagicMock()
    processes = []
    for chunks, returncode in zip(chunk_streams, returncodes, strict=True):
        process = MagicMock()
        process.stdout.read.side_effect = [*chunks, b""]
        process.returncode = returncode
        processes.append(process)
    process_iter = iter(processes)

    def _popen_call(*args, **kwargs):
        stderr_target = kwargs.get("stderr")
        if stderr and stderr_target is not None:
            stderr_target.write(stderr)
        context = MagicMock()
        context.__enter__.return_value = next(process_iter)
        return context

    popen.side_effect = _popen_call
    return popen


@pytest.fixture
def member_archive(tmp_path, request):
    suffix = request.param
    path = tmp_path / f"Game{suffix}"
    members = {
        "folder/Game.cue": b'FILE "Game.bin" BINARY\n',
        "dump.log": b"keep log",
        ".DS_Store": b"keep metadata",
    }
    if suffix == ".zip":
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("folder/", b"")
            for name, data in members.items():
                archive.writestr(name, data)
    else:
        with tarfile.open(path, "w" if suffix == ".tar" else "w:gz") as archive:
            directory = tarfile.TarInfo("folder/")
            directory.type = tarfile.DIRTYPE
            archive.addfile(directory)
            for name, data in members.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
    return path, members


@pytest.mark.parametrize(
    "member_archive", [".zip", ".tar", ".tar.gz", ".tgz"], indirect=True
)
def test_list_archive_members_is_unfiltered(member_archive):
    path, members = member_archive

    assert sorted(list_archive_members(path)) == sorted(members)


@pytest.mark.parametrize("member_archive", [".zip", ".tar"], indirect=True)
def test_read_archive_member_returns_bytes(member_archive):
    path, members = member_archive

    data = members["folder/Game.cue"]
    assert read_archive_member(path, "folder/Game.cue", len(data)) == data


@pytest.mark.parametrize("member_archive", [".zip", ".tar"], indirect=True)
def test_archive_member_overflow_raises(member_archive):
    path, members = member_archive
    limit = len(members["folder/Game.cue"]) - 1

    with pytest.raises(archives.ArchiveReadError, match="exceeds"):
        read_archive_member(path, "folder/Game.cue", limit)


def test_zip_member_with_an_unbounded_codec_is_refused(tmp_path):
    path = tmp_path / "Game.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_BZIP2) as archive:
        archive.writestr("Game.cue", b'FILE "Game.bin" BINARY\n')

    with pytest.raises(archives.ArchiveReadError, match="compression method"):
        read_archive_member(path, "Game.cue", 1024)


@pytest.mark.parametrize("operation", ["list", "read"])
def test_corrupt_archive_raises(tmp_path, operation):
    path = tmp_path / "Game.zip"
    path.write_bytes(b"not a zip")

    with pytest.raises(archives.ArchiveReadError):
        if operation == "list":
            list_archive_members(path)
        else:
            read_archive_member(path, "missing.cue", 1024)


@pytest.mark.parametrize("member_archive", [".zip", ".tar"], indirect=True)
def test_missing_archive_member_raises(member_archive):
    path, _ = member_archive

    with pytest.raises(archives.ArchiveReadError):
        read_archive_member(path, "missing.cue", 1024)


@pytest.mark.parametrize("suffix", [".7z", ".rar"])
def test_external_archive_listing_is_unfiltered(suffix):
    names = ["folder/Game.cue", "dump.log", ".DS_Store"]
    stdout: str | bytes
    if suffix == ".7z":
        stdout = (
            "Path = folder\nSize = 0\nAttributes = D drwxr-xr-x\n\n"
            + _fake_7z_listing(names)
        )
    else:
        stdout = _fake_mtree_listing(
            ["./folder type=dir", *(f"./{name} type=file size=10" for name in names)]
        )

    with _patch_listings(MagicMock(stdout=stdout)):
        assert sorted(list_archive_members(Path(f"/fake/Game{suffix}"))) == sorted(
            names
        )


@pytest.mark.parametrize("suffix", [".7z", ".rar"])
@pytest.mark.parametrize(
    ("member", "rar_pattern"),
    [
        ("Game.cue", "Game.cue"),
        ("Game [1]*?.cue", r"Game \[1\]\*\?.cue"),
        ("@Game.cue", "@Game.cue"),
    ],
)
def test_external_archive_member_returns_bytes(suffix, member, rar_pattern):
    data = b'FILE "Game.bin" BINARY\n'
    path = Path(f"/fake/Game{suffix}")
    with patch.object(subprocess, "Popen") as popen:
        process = popen.return_value.__enter__.return_value
        process.stdout.read.return_value = data
        process.returncode = 0

        assert read_archive_member(path, member, len(data)) == data

    process.stdout.read.assert_called_once_with(len(data) + 1)

    expected = (
        [
            archives.SEVEN_ZIP_PATH,
            "e",
            str(path),
            "-so",
            "-y",
            "-spd",
            "--",
            member,
        ]
        if suffix == ".7z"
        else [archives.BSDTAR_PATH, "-xOf", str(path), "--", rar_pattern]
    )
    popen.assert_called_once_with(
        expected,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        shell=False,
    )


@pytest.mark.parametrize("suffix", [".7z", ".rar"])
def test_external_archive_member_overflow_kills_process(suffix):
    with patch.object(subprocess, "Popen") as popen:
        process = popen.return_value.__enter__.return_value
        process.stdout.read.return_value = b"12345"
        process.returncode = -9

        with pytest.raises(archives.ArchiveReadError, match="exceeds"):
            read_archive_member(Path(f"/fake/Game{suffix}"), "Game.cue", 4)

    process.stdout.read.assert_called_once_with(5)
    process.kill.assert_called_once()
    process.wait.assert_called_once()


@pytest.mark.parametrize("suffix", [".7z", ".rar"])
def test_external_archive_member_nonzero_exit_raises(suffix):
    with patch.object(subprocess, "Popen") as popen:
        process = popen.return_value.__enter__.return_value
        process.stdout.read.return_value = b""
        process.returncode = 2

        with pytest.raises(archives.ArchiveReadError, match="code 2"):
            read_archive_member(Path(f"/fake/Game{suffix}"), "Game.cue", 1024)


@pytest.mark.parametrize("suffix", [".7z", ".rar"])
def test_external_archive_listing_failure_raises(suffix):
    with (
        patch.object(
            archives,
            "_iter_listing",
            side_effect=archives.ArchiveReadError("extractor"),
        ),
        pytest.raises(archives.ArchiveReadError),
    ):
        list_archive_members(Path(f"/fake/Game{suffix}"))


def test_stream_7z_chunks_yields_until_eof():
    process = MagicMock()
    process.stdout.read.side_effect = [b"abc", b"def", b""]
    on_timeout = MagicMock()

    chunks = list(
        archives._stream_7z_chunks(
            process, deadline=time.monotonic() + 1000, on_timeout=on_timeout
        )
    )

    assert chunks == [b"abc", b"def"]
    on_timeout.assert_not_called()
    process.terminate.assert_not_called()


def test_stream_7z_chunks_timeout_terminates_and_signals_once():
    process = MagicMock()
    process.stdout.read.side_effect = [b"abc", b"def", b""]
    on_timeout = MagicMock()

    # A deadline in the past trips on the first chunk.
    chunks = list(
        archives._stream_7z_chunks(process, deadline=0.0, on_timeout=on_timeout)
    )

    assert chunks == []
    on_timeout.assert_called_once()
    process.terminate.assert_called_once()


def test_read_7z_archive_files_timeout_raises_without_spawning_per_member(monkeypatch):
    """Once the shared budget is spent, no subprocess is spawned per remaining
    member and the caller is told the archive was not read in full."""
    names = [f"file{i:02d}.bin" for i in range(20)]
    listing = MagicMock(stdout=_fake_7z_listing(names))

    # Force the per-archive deadline to be already in the past.
    monkeypatch.setattr(archives, "SEVEN_ZIP_TIMEOUT", -1)

    with (
        _patch_listings(listing),
        patch.object(subprocess, "Popen") as popen_patch,
        pytest.raises(archives.ArchiveReadError),
    ):
        list(archives.read_7z_archive_files(Path("/fake.7z"), [], []))

    popen_patch.assert_not_called()


def test_read_7z_archive_files_raises_when_a_member_fails_midway():
    """A member that fails after earlier ones streamed must not leave the
    caller with a usable-looking partial result."""
    listing = MagicMock(stdout=_fake_7z_listing(["a.bin", "b.bin"]))

    popen = _mock_popen_streaming([[b"aaa"], [b"bbb"]], [0, 2])

    with (
        _patch_listings(listing),
        patch.object(subprocess, "Popen", popen),
        pytest.raises(archives.ArchiveReadError),
    ):
        for _name, _size, chunks in archives.read_7z_archive_files(
            Path("/fake.7z"), [], []
        ):
            list(chunks)


def test_largest_member_hashing_terminates_switches_before_the_member():
    """The hashing path builds its own 7-Zip command, so a switch-shaped member
    name from the archive's own listing must reach it as a name too."""
    # The size comparison has to pick "-x" for it to be the name passed on.
    listing = MagicMock(stdout=_fake_7z_listing_sized([("game.bin", 5), ("-x", 99)]))
    popen = _mock_popen_streaming([[b"data"]], [0])

    with (
        _patch_listings(listing),
        patch.object(subprocess, "Popen", popen),
    ):
        assert _last_candidate(archives.read_7z_or_rar_file(Path("/fake/game.7z"))) == (
            b"data"
        )

    command = popen.call_args[0][0]
    assert command[-2:] == ["--", "-x"]


class TestStalledExtractorIsKilled:
    """A read of a stalled extractor's stdout blocks, so the clock check
    between chunks never runs; the deadline has to kill the process."""

    @pytest.fixture
    def stalling_7zz(self, tmp_path, monkeypatch):
        script = tmp_path / "7zz"
        script.write_text("#!/bin/sh\nprintf abc\nexec sleep 30\n")
        script.chmod(0o755)
        monkeypatch.setattr(archives, "SEVEN_ZIP_PATH", str(script))
        monkeypatch.setattr(archives, "SEVEN_ZIP_TIMEOUT", 1)
        listing = MagicMock(stdout=_fake_7z_listing_sized([("game.iso", 10)]))
        with _patch_listings(listing):
            yield

    @pytest.mark.usefixtures("stalling_7zz")
    def test_member_streaming_raises(self):
        start = time.monotonic()
        with pytest.raises(archives.ArchiveReadError, match="timed out"):
            for _name, _size, chunks in archives.read_7z_archive_files(
                Path("/fake.7z"), [], []
            ):
                list(chunks)
        assert time.monotonic() - start < 10

    @pytest.mark.usefixtures("stalling_7zz")
    def test_bounded_member_read_raises(self):
        start = time.monotonic()
        with pytest.raises(archives.ArchiveReadError, match="timed out"):
            read_archive_member(Path("/fake.7z"), "game.cue", 1024)
        assert time.monotonic() - start < 10

    @pytest.mark.usefixtures("stalling_7zz")
    def test_largest_member_hashing_fails(self):
        start = time.monotonic()
        with pytest.raises(archives.ArchiveReadError, match="timed out"):
            _last_candidate(archives.read_7z_or_rar_file(Path("/fake/game.7z")))
        assert time.monotonic() - start < 10

    @pytest.mark.usefixtures("stalling_7zz")
    def test_largest_member_extraction_leaves_no_file(self, tmp_path):
        dest = tmp_path / "out"
        dest.mkdir()
        start = time.monotonic()
        assert (
            archives.extract_largest_archive_member(Path("/fake/game.7z"), dest) is None
        )
        assert time.monotonic() - start < 10
        assert not any(dest.iterdir())


class TestExtractLargestArchiveMember:
    """Extraction of an archive's largest member to a destination directory,
    used to feed RAHasher a real ROM file instead of raw container bytes
    (GitHub issue #3808)."""

    def test_extracts_largest_member_to_dest_dir(self, tmp_path):
        listing = MagicMock(
            stdout=_fake_7z_listing_sized([("small.txt", 10), ("game.gba", 500)])
        )
        popen = _mock_popen_streaming([[b"abc", b"def"]], [0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.7z"), tmp_path
            )

        assert result is not None
        assert result == tmp_path / "game.gba"
        assert result.read_bytes() == b"abcdef"
        # The largest member, not the first, must be requested from 7zz, with
        # wildcard matching disabled so a member name containing "*" or "?"
        # can't select (and concatenate) other members.
        extract_args = popen.call_args[0][0]
        assert "game.gba" in extract_args
        assert "-spd" in extract_args

    def test_member_folder_prefix_is_stripped_from_dest_name(self, tmp_path):
        """Members nested in archive folders extract to a flat file name."""
        listing = MagicMock(stdout=_fake_7z_listing_sized([("subdir/game.gba", 500)]))
        popen = _mock_popen_streaming([[b"abc"]], [0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.7z"), tmp_path
            )

        assert result == tmp_path / "game.gba"

    def test_listing_without_attributes_still_finds_member(self, tmp_path):
        """Single-stream formats (.gz/.xz) list no Attributes line; the member
        must still be found (7zz omits it for them)."""
        listing = MagicMock(
            stdout=_fake_7z_listing_sized([("game.gba", 500)], attributes=False)
        )
        popen = _mock_popen_streaming([[b"abc"]], [0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.gba.gz"), tmp_path
            )

        assert result == tmp_path / "game.gba"

    def test_directory_members_are_ignored(self, tmp_path):
        listing = MagicMock(
            stdout=(
                "Path = folder\nSize = 0\nAttributes = D drwxr-xr-x\n\n"
                + _fake_7z_listing_sized([("game.gba", 500)])
            )
        )
        popen = _mock_popen_streaming([[b"abc"]], [0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.7z"), tmp_path
            )

        assert result == tmp_path / "game.gba"

    def test_nested_archive_is_extracted_once_more(self, tmp_path):
        """A .tgz lists only its inner .tar; the ROM inside the tar must be
        reached through a second extraction pass."""
        listings = [
            MagicMock(stdout=_fake_7z_listing_sized([("game.tar", 600)])),
            MagicMock(stdout=_fake_7z_listing_sized([("game.gba", 500)])),
        ]
        popen = _mock_popen_streaming([[b"tarbytes"], [b"rombytes"]], [0, 0])

        with (
            _patch_listings(*listings),
            patch.object(subprocess, "Popen", popen),
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.tgz"), tmp_path
            )

        assert result is not None
        assert result == tmp_path / "game.gba"
        assert result.read_bytes() == b"rombytes"
        # The intermediate tar must not be left behind.
        assert not (tmp_path / "game.tar").exists()

    def test_gives_up_on_doubly_nested_archives(self, tmp_path):
        """Two levels of nesting is the limit; deeper nesting returns None
        and leaves no partial files behind."""
        listings = [
            MagicMock(stdout=_fake_7z_listing_sized([("inner.tar", 600)])),
            MagicMock(stdout=_fake_7z_listing_sized([("innermost.7z", 500)])),
        ]
        popen = _mock_popen_streaming([[b"tarbytes"], [b"7zbytes"]], [0, 0])

        with (
            _patch_listings(*listings),
            patch.object(subprocess, "Popen", popen),
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.tgz"), tmp_path
            )

        assert result is None
        assert list(tmp_path.iterdir()) == []

    def test_returns_none_when_listing_fails(self, tmp_path):
        with patch.object(
            archives, "_iter_listing", side_effect=archives.ArchiveReadError("7zz")
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.7z"), tmp_path
            )

        assert result is None

    def test_returns_none_when_archive_has_no_members(self, tmp_path):
        listing = MagicMock(stdout="")

        with _patch_listings(listing):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.7z"), tmp_path
            )

        assert result is None

    def test_returns_none_and_cleans_up_on_extract_failure(self, tmp_path):
        """A codec the extractor can't decompress streams nothing and exits
        non-zero; no partial file may be left behind, and the reason must reach
        the error log so scans explain the missing hash."""
        listing = MagicMock(stdout=_fake_7z_listing_sized([("game.gba", 500)]))
        popen = _mock_popen_streaming(
            [[]], [2], stderr=b"ERROR: Unsupported Method : game.gba"
        )

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
            patch.object(log, "error") as log_error,
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.7z"), tmp_path
            )

        assert result is None
        assert list(tmp_path.iterdir()) == []
        assert "Unsupported Method" in log_error.call_args[0][0]

    @pytest.mark.parametrize(
        ("member", "extracted"),
        [
            ("folder/..", "rom"),
            ("n" * 300 + ".gba", "rom.gba"),
            ("ü" * 128 + ".gba", "rom.gba"),
            ("a." + "e" * 300, "rom"),
            ("caf\udce9.gba", "caf\udce9.gba"),
        ],
        ids=["parent", "long", "long-multibyte", "long-suffix", "not-utf8"],
    )
    def test_a_member_is_extracted_under_a_name_the_disk_can_hold(
        self, tmp_path, member, extracted
    ):
        popen = _mock_popen_streaming([[b"abc"]], [0])

        with (
            patch.object(
                archives, "_list_archive_file_members", return_value=[(member, 3)]
            ),
            patch.object(subprocess, "Popen", popen),
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.7z"), tmp_path
            )

        assert result == tmp_path / extracted
        assert (tmp_path / extracted).read_bytes() == b"abc"

    @pytest.fixture
    def small_disk(self, tmp_path, monkeypatch) -> Callable[[], int]:
        """`tmp_path` as a disk of 40 chunks, returning its free bytes."""
        usage = shutil.disk_usage(tmp_path)

        def free(_: Path = tmp_path) -> int:
            written: int = sum(
                path.stat().st_size for path in tmp_path.rglob("*") if path.is_file()
            )
            return 40 * CHUNK - written

        monkeypatch.setattr(
            shutil, "disk_usage", lambda path: usage._replace(free=free(path))
        )
        return free

    def test_an_extraction_stops_before_the_disk_is_full(self, tmp_path, small_disk):
        listing = MagicMock(stdout=_fake_7z_listing_sized([("game.gba", 3)]))
        popen = _mock_popen_streaming([[b"a" * CHUNK] * 50], [0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
            patch.object(log, "error") as log_error,
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.7z"), tmp_path
            )

        assert result is None
        assert list(tmp_path.iterdir()) == []
        assert "free disk space" in log_error.call_args[0][0]

    def test_extractions_at_once_leave_the_reserve_together(self, tmp_path, small_disk):
        workers = 4
        lowest = small_disk()
        measured = threading.Lock()
        started = threading.Barrier(workers)

        def popen(*_args, **_kwargs):
            process = MagicMock()
            process.returncode = 0
            chunks = iter([b"a" * CHUNK] * 50)

            def read(_size: int) -> bytes:
                nonlocal lowest
                with measured:
                    lowest = min(lowest, small_disk())
                time.sleep(0.001)
                return next(chunks, b"")

            process.stdout.read.side_effect = read
            context = MagicMock()
            context.__enter__.return_value = process
            started.wait(5)
            return context

        def extract(index: int) -> Path | None:
            dest = tmp_path / str(index)
            dest.mkdir()
            return archives.extract_largest_archive_member(Path("/fake/game.7z"), dest)

        with (
            patch.object(
                archives, "_list_archive_file_members", return_value=[("game.gba", 3)]
            ),
            patch.object(subprocess, "Popen", popen),
            ThreadPoolExecutor(workers) as pool,
        ):
            results = list(pool.map(extract, range(workers)))

        assert results == [None] * workers
        assert lowest >= 40 * CHUNK // 10
        assert small_disk() == 40 * CHUNK
        assert not any(archives._DISK_RESERVES.values())

    @pytest.mark.parametrize("suffix", [".7z", ".rar"])
    def test_an_archive_past_the_member_limit_lists_nothing(self, monkeypatch, suffix):
        names = ["a.gba", "b.gba", "c.gba"]
        lines = (
            _fake_7z_listing_sized([(name, 3) for name in names]).encode().splitlines()
            if suffix == ".7z"
            else [f"./{name} type=file size=3".encode() for name in names]
        )
        monkeypatch.setattr(archives, "_iter_listing", lambda _: iter(lines))
        assert len(archives._list_archive_file_members(Path(f"/x{suffix}"))) == 3

        monkeypatch.setattr(archives, "MAX_ARCHIVE_MEMBERS", 2)
        assert archives._list_archive_file_members(Path(f"/x{suffix}")) == []

    def test_returns_none_and_cleans_up_on_timeout(self, tmp_path, monkeypatch):
        monkeypatch.setattr(archives, "SEVEN_ZIP_TIMEOUT", -1)
        listing = MagicMock(stdout=_fake_7z_listing_sized([("game.gba", 500)]))
        popen = _mock_popen_streaming([[b"abc", b"def"]], [0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.7z"), tmp_path
            )

        assert result is None
        assert list(tmp_path.iterdir()) == []


class TestRarArchives:
    """RAR reading through bsdtar/libarchive: the bundled 7zz is built without
    the RAR codec, so it can neither list nor extract RAR members (GitHub issue
    #3884)."""

    def test_lists_file_members_with_sizes(self):
        listing = MagicMock(
            stdout=_fake_mtree_listing(
                [
                    "./game.gba type=file size=500",
                    "./readme.txt type=file size=12",
                ]
            )
        )

        with _patch_listings(listing) as run:
            members = archives._list_rar_file_members(Path("/fake/game.rar"))

        # The archive-root "./" prefix is not part of the stored member name.
        assert members == [("game.gba", 500), ("readme.txt", 12)]
        assert run.call_args[0][0][0] == archives.BSDTAR_PATH
        assert "@/fake/game.rar" in run.call_args[0][0]

    def test_directories_and_links_are_ignored(self):
        listing = MagicMock(
            stdout=_fake_mtree_listing(
                [
                    "./subdir type=dir",
                    "./subdir/link type=link",
                    "./subdir/game.gba type=file size=500",
                ]
            )
        )

        with _patch_listings(listing):
            members = archives._list_rar_file_members(Path("/fake/game.rar"))

        assert members == [("subdir/game.gba", 500)]

    def test_escaped_member_names_are_decoded(self):
        """libarchive octal-escapes the backslash and every byte outside
        printable ASCII, so a UTF-8 name comes back byte by byte."""
        listing = MagicMock(
            stdout=_fake_mtree_listing(
                [r"./caf\303\251\040\0431\134x.gba type=file size=500"]
            )
        )

        with _patch_listings(listing):
            members = archives._list_rar_file_members(Path("/fake/game.rar"))

        assert members == [("café #1\\x.gba", 500)]

    def test_returns_no_members_when_listing_fails(self):
        """Encrypted headers and corrupt archives make bsdtar exit non-zero."""
        with (
            patch.object(
                subprocess,
                "run",
                side_effect=subprocess.CalledProcessError(1, "bsdtar"),
            ),
            patch.object(log, "error") as log_error,
        ):
            members = archives._list_rar_file_members(Path("/fake/game.rar"))

        assert members == []
        log_error.assert_called_once()

    def test_member_pattern_escapes_glob_metacharacters(self):
        """bsdtar matches member arguments as globs, so a stored name holding
        "*" or "?" would otherwise select (and concatenate) other members."""
        assert archives._bsdtar_member_pattern("g*me?[1].gba") == r"g\*me\?\[1\].gba"
        assert archives._bsdtar_member_pattern("back\\slash.gba") == r"back\\slash.gba"

    def test_extraction_command_is_chosen_by_extension(self):
        rar_command = archives._archive_member_command(Path("/fake/GAME.RAR"), "a.gba")
        assert rar_command == [
            archives.BSDTAR_PATH,
            "-xOf",
            "/fake/GAME.RAR",
            "--",
            "a.gba",
        ]

        seven_zip_command = archives._archive_member_command(
            Path("/fake/game.7z"), "a.gba"
        )
        assert seven_zip_command[0] == archives.SEVEN_ZIP_PATH
        assert seven_zip_command[-2:] == ["--", "a.gba"]

    def test_extraction_command_terminates_switches_before_the_member(self):
        """Member names come from the archive's own listing, so one shaped like
        a switch has to reach 7-Zip as a name."""
        for member in ("-x", "@listfile", "-so"):
            command = archives._archive_member_command(Path("/fake/game.7z"), member)
            assert command[-2:] == ["--", member]

            rar_command = archives._archive_member_command(
                Path("/fake/GAME.RAR"), member
            )
            assert rar_command[-2:] == ["--", member]

    def test_read_rar_archive_files_streams_members_in_ascii_order(self):
        listing = MagicMock(
            stdout=_fake_mtree_listing(
                [
                    "./b.gba type=file size=3",
                    "./a.gba type=file size=3",
                    "./skip.nfo type=file size=3",
                    "./cover.jpg type=file size=3",
                ]
            )
        )
        popen = _mock_popen_streaming([[b"aaa"], [b"bbb"]], [0, 0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            results = [
                (name, size, b"".join(chunks))
                for name, size, chunks in archives.read_rar_archive_files(
                    Path("/fake/game.rar"), ["cover.jpg"], ["nfo"]
                )
            ]

        assert results == [("a.gba", 3, b"aaa"), ("b.gba", 3, b"bbb")]
        assert popen.call_args_list[0][0][0][:3] == [
            archives.BSDTAR_PATH,
            "-xOf",
            "/fake/game.rar",
        ]

    def test_largest_member_is_extracted_through_bsdtar(self, tmp_path):
        """RAHasher is fed a real ROM extracted from the RAR (GitHub issue
        #3808 left this broken for RAR only)."""
        listing = MagicMock(
            stdout=_fake_mtree_listing(
                [
                    "./readme.txt type=file size=12",
                    "./game.gba type=file size=500",
                ]
            )
        )
        popen = _mock_popen_streaming([[b"abc", b"def"]], [0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            result = archives.extract_largest_archive_member(
                Path("/fake/game.rar"), tmp_path
            )

        assert result is not None
        assert result == tmp_path / "game.gba"
        assert result.read_bytes() == b"abcdef"
        assert popen.call_args[0][0] == [
            archives.BSDTAR_PATH,
            "-xOf",
            "/fake/game.rar",
            "--",
            "game.gba",
        ]


class TestZipAndTarReadFailures:
    """Unreadable zip/tar archives must be reported, not silently swallowed.

    A swallowed failure yields no members, which the hashing path can't tell
    apart from an empty archive: it falls back to hashing the container's raw
    bytes, so the ROM ends up with hashes that match no hash database and no
    log line saying why (GitHub issue #4159).
    """

    def _write_zip(self, path: Path, members: dict[str, bytes]) -> None:
        path.write_bytes(_zip_bytes(members, zipfile.ZIP_STORED))

    def test_unopenable_zip_raises(self, tmp_path):
        path = tmp_path / "game.zip"
        path.write_bytes(b"not a zip at all")

        with pytest.raises(archives.ArchiveReadError):
            list(archives.read_zip_archive_files(path, [], []))

    def test_corrupt_zip_member_raises_while_streaming(self, tmp_path):
        """The failure surfaces as the member's bytes are consumed, which
        happens outside the reader's own error handling."""
        path = tmp_path / "game.zip"
        self._write_zip(path, {"a.bin": b"A" * 64, "b.bin": b"B" * 64})

        # Corrupt b.bin's stored data so its CRC check fails on read.
        raw = bytearray(path.read_bytes())
        start = raw.index(b"B" * 64)
        raw[start : start + 64] = b"C" * 64
        path.write_bytes(bytes(raw))

        with pytest.raises(archives.ArchiveReadError):
            for _name, _size, chunks in archives.read_zip_archive_files(path, [], []):
                list(chunks)

    def test_healthy_zip_streams_every_member(self, tmp_path):
        path = tmp_path / "game.zip"
        self._write_zip(path, {"b.bin": b"B" * 32, "a.bin": b"A" * 16})

        result = [
            (name, size, b"".join(chunks))
            for name, size, chunks in archives.read_zip_archive_files(path, [], [])
        ]

        assert result == [("a.bin", 16, b"A" * 16), ("b.bin", 32, b"B" * 32)]

    def test_unopenable_tar_raises(self, tmp_path):
        path = tmp_path / "game.tar"
        path.write_bytes(b"not a tar at all")

        with pytest.raises(archives.ArchiveReadError):
            list(archives.read_tar_archive_files(path, [], []))

    def test_truncated_tar_raises(self, tmp_path):
        path = tmp_path / "game.tar"
        with tarfile.open(path, "w") as tf:
            for name, data in (("a.bin", b"A" * 4096), ("b.bin", b"B" * 8192)):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))

        # Cut into the second member's data, not just the trailing padding.
        raw = path.read_bytes()
        path.write_bytes(raw[: len(raw) // 2])

        with pytest.raises(archives.ArchiveReadError):
            for _name, _size, chunks in archives.read_tar_archive_files(path, [], []):
                list(chunks)

    def test_member_read_failure_is_wrapped(self):
        """A member that fails mid-stream is reported as an archive error.

        Tar failures surface while listing rather than while streaming, since
        `getmembers()` walks the whole archive first, so the streaming guard is
        covered directly here for every archive type that uses it.
        """

        class _FailingReader(io.BytesIO):
            def read(self, size: int | None = -1) -> bytes:
                raise EOFError("Compressed file ended before the end-of-stream marker")

        with pytest.raises(archives.ArchiveReadError):
            list(
                archives._iter_chunks(
                    _FailingReader(),
                    Path("/fake.tar.gz"),
                    "a.bin",
                    time.monotonic() + 60,
                )
            )


class TestReadTarFile:
    def _write_tar(self, path: Path, members: dict[str, bytes]) -> None:
        path.write_bytes(_tar_bytes(members))

    def test_streams_the_largest_member(self, tmp_path):
        path = tmp_path / "game.tar"
        self._write_tar(path, {"small.bin": b"S" * 16, "large.bin": b"L" * 64})

        assert _last_candidate(archives.read_tar_file(path)) == b"L" * 64

    def test_a_later_larger_member_wins_in_one_pass(self, tmp_path):
        path = tmp_path / "game.tar.gz"
        path.write_bytes(
            gzip.compress(
                _tar_bytes({"a.bin": b"A" * 16, "b.bin": b"B" * 64, "c.bin": b"C" * 32})
            )
        )

        with patch.object(tarfile, "open", wraps=tarfile.open) as tar_open:
            candidates = [b"".join(chunks) for chunks in archives.read_tar_file(path)]

        assert candidates == [b"A" * 16, b"B" * 64]
        tar_open.assert_called_once()

    def test_equal_sizes_keep_the_first_member(self, tmp_path):
        path = tmp_path / "game.tar"
        self._write_tar(path, {"a.bin": b"A" * 16, "b.bin": b"B" * 16})

        assert _last_candidate(archives.read_tar_file(path)) == b"A" * 16

    def test_member_without_a_stream_raises(self, tmp_path):
        path = tmp_path / "game.tar"
        self._write_tar(path, {"game.bin": b"G" * 16})

        with (
            patch.object(tarfile.TarFile, "extractfile", return_value=None),
            pytest.raises(archives.ArchiveReadError),
        ):
            _last_candidate(archives.read_tar_file(path))


ROM = b"Tetris ROM bytes " * 64
DEFLATE64_METHOD = 9


def _tar_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _zip_bytes(
    members: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def _write_zip_with_method(
    path: Path, members: dict[str, bytes], stamped: frozenset[str], method: int
) -> None:
    """Write a stored zip, then relabel the `stamped` members' compression method."""
    raw = bytearray(_zip_bytes(members, zipfile.ZIP_STORED))
    for name in stamped:
        encoded = name.encode()
        # The name follows a 30-byte local header and a 46-byte central one.
        local = raw.index(encoded, raw.index(b"PK\x03\x04")) - 30
        struct.pack_into("<H", raw, local + 8, method)
        central = raw.index(encoded, raw.index(b"PK\x01\x02")) - 46
        struct.pack_into("<H", raw, central + 10, method)
    path.write_bytes(bytes(raw))


def _last_candidate(candidates: Iterator[Iterator[bytes]]) -> bytes:
    content = b""
    for chunks in candidates:
        content = b"".join(chunks)
    return content


class _ContentHasher:
    def __init__(self) -> None:
        self.content = bytearray()

    def update(self, chunk: bytes | bytearray, /) -> None:
        self.content += chunk

    def copy(self) -> "_ContentHasher":
        other = _ContentHasher()
        other.content = bytearray(self.content)
        return other


def _hash_content(path: Path) -> bytes | None:
    fed = archives.hash_largest_member(path, _ContentHasher())
    return None if fed is None else bytes(fed.content)


class TestHashLargestMember:
    """Every compressed format hashes its content, never its compressed bytes
    (GitHub issue #5328)."""

    TARBALL = _tar_bytes({"small.txt": b"readme", "game.gb": ROM})

    @pytest.mark.parametrize(
        ("name", "data"),
        [
            ("game.zip", _zip_bytes({"small.txt": b"readme", "game.gb": ROM})),
            ("game.tar", TARBALL),
            ("game.tar.gz", gzip.compress(TARBALL)),
            ("game.tgz", gzip.compress(TARBALL)),
            ("game.tar.bz2", bz2.compress(TARBALL)),
            ("game.tbz2", bz2.compress(TARBALL)),
            ("game.tar.xz", lzma.compress(TARBALL)),
            ("game.txz", lzma.compress(TARBALL)),
            ("game.gb.gz", gzip.compress(ROM)),
            ("game.gb.bz2", bz2.compress(ROM)),
            ("game.gb.xz", lzma.compress(ROM)),
            ("tarball.gz", gzip.compress(TARBALL)),
            ("trailing.gb.gz", gzip.compress(ROM) + b"padding!"),
            ("zero-padded.gb.gz", gzip.compress(ROM) + bytes(64)),
            ("multi-member.gb.gz", gzip.compress(ROM[:100]) + gzip.compress(ROM[100:])),
        ],
    )
    def test_hashes_the_content(self, tmp_path, name, data):
        path = tmp_path / name
        path.write_bytes(data)

        assert _hash_content(path) == ROM

    @pytest.mark.parametrize(
        "members",
        [{"game.gb": ROM}, {"game.gb": ROM, "small.txt": b"readme"}],
        ids=["one", "two"],
    )
    @pytest.mark.parametrize(
        ("suffix", "compress"),
        [
            (".tar", bytes),
            (".tar.gz", gzip.compress),
            (".tgz", gzip.compress),
            (".gb.gz", gzip.compress),
            (".tar.bz2", bz2.compress),
            (".tbz2", bz2.compress),
            (".gb.bz2", bz2.compress),
            (".tar.xz", lzma.compress),
            (".txz", lzma.compress),
            (".iso.xz", lzma.compress),
        ],
    )
    def test_a_tarballs_first_member_counts_under_any_suffix(
        self, tmp_path, suffix, compress, members
    ):
        path = tmp_path / f"game{suffix}"
        path.write_bytes(compress(_tar_bytes(members)))

        assert _hash_content(path) == ROM
        names, streams = archives.open_archive(path, 1 << 20)
        assert names == list(members)
        assert {n: b"".join(chunks) for n, _, chunks in streams} == members

    @pytest.mark.parametrize(
        ("name", "compress"),
        [
            ("disc.iso.gz", gzip.compress),
            ("disc.iso.bz2", bz2.compress),
            ("disc.iso.xz", lzma.compress),
        ],
    )
    def test_a_zero_filled_opening_is_not_a_tarball(self, tmp_path, name, compress):
        image = bytes(4096) + ROM
        path = tmp_path / name
        path.write_bytes(compress(image))

        assert _hash_content(path) == image

    @pytest.mark.parametrize(
        ("data", "mime"),
        [
            (gzip.compress(TARBALL), "application/gzip"),
            (gzip.compress(ROM), "application/x-gzip"),
            (lzma.compress(ROM), "application/x-xz"),
        ],
    )
    def test_detects_the_format_by_mime_type(self, tmp_path, data, mime):
        path = tmp_path / "game.bin"
        path.write_bytes(data)

        with patch.object(archives, "detect_mime_type", return_value=mime):
            assert _hash_content(path) == ROM

    @pytest.mark.parametrize(
        ("name", "data"),
        [
            ("empty.zip", _zip_bytes({})),
            ("empty.tar", _tar_bytes({})),
            ("empty.tar.gz", gzip.compress(_tar_bytes({}))),
            ("empty-member.zip", _zip_bytes({"game.gb": b""})),
            ("empty-stream.gb.gz", gzip.compress(b"")),
            ("empty-stream.gb.xz", lzma.compress(b"")),
            ("corrupt.zip", b"PK\x03\x04 not a zip"),
            ("corrupt.gz", gzip.compress(ROM)[:40]),
            ("corrupt.xz", lzma.compress(ROM)[:40]),
        ],
    )
    def test_empty_or_unreadable_archive_reports_failure(self, tmp_path, name, data):
        path = tmp_path / name
        path.write_bytes(data)

        assert _hash_content(path) is None

    def test_corrupt_deflate64_member_reports_failure(self, tmp_path):
        path = tmp_path / "game.zip"
        # A reserved deflate block type, so inflate64 rejects the stream.
        _write_zip_with_method(
            path, {"game.gb": b"\xff" * 64}, frozenset({"game.gb"}), DEFLATE64_METHOD
        )

        assert _hash_content(path) is None

    def test_reading_past_the_deadline_reports_failure(self, tmp_path, monkeypatch):
        path = tmp_path / "game.gb.xz"
        path.write_bytes(lzma.compress(ROM))
        monkeypatch.setattr(archives, "SEVEN_ZIP_TIMEOUT", -1)

        assert _hash_content(path) is None

    def test_rar_hashes_its_largest_member_through_bsdtar(self, tmp_path):
        path = tmp_path / "game.rar"
        path.write_bytes(b"Rar!\x1a\x07\x00")
        listing = MagicMock(
            stdout=_fake_mtree_listing(
                ["./readme.txt type=file size=12", "./game.gba type=file size=500"]
            )
        )
        popen = _mock_popen_streaming([[b"G" * 500]], [0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            assert _hash_content(path) == b"G" * 500

        command = popen.call_args[0][0]
        assert command[0] == archives.BSDTAR_PATH
        assert command[-1] == "game.gba"

    def test_a_given_mime_type_skips_detection(self, tmp_path):
        path = tmp_path / "game.bin"
        path.write_bytes(gzip.compress(ROM))

        with patch.object(archives, "detect_mime_type") as detect:
            fed = archives.hash_largest_member(
                path, _ContentHasher(), "application/gzip"
            )

        assert fed is not None and bytes(fed.content) == ROM
        detect.assert_not_called()

    def test_plain_file_is_not_an_archive(self, tmp_path):
        path = tmp_path / "game.gb"
        path.write_bytes(ROM)

        assert _hash_content(path) is None


class TestZipUndecodableCompression:
    """Zips using a method zipfile can't decode must be read through 7zz, not
    hashed as a container (GitHub issue #4159)."""

    # An id the zip spec never assigned, so no Python release can learn to decode it.
    UNASSIGNED_METHOD = 0xFFFF

    def _write_zip(
        self, path: Path, members: dict[str, bytes], stamped: frozenset[str]
    ) -> None:
        _write_zip_with_method(path, members, stamped, self.UNASSIGNED_METHOD)

    def test_stamped_zip_is_rejected_by_zipfile(self, tmp_path):
        path = tmp_path / "game.zip"
        self._write_zip(path, {"game.bin": b"G" * 64}, frozenset({"game.bin"}))

        with zipfile.ZipFile(path) as z, pytest.raises(NotImplementedError):
            z.open("game.bin").close()

    def test_undecodable_member_reads_whole_archive_through_7zz(self, tmp_path):
        path = tmp_path / "game.zip"
        self._write_zip(path, {"game.bin": b"G" * 64}, frozenset({"game.bin"}))
        listing = MagicMock(stdout=_fake_7z_listing_sized([("game.bin", 64)]))
        popen = _mock_popen_streaming([[b"G" * 32, b"G" * 32]], [0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            result = [
                (name, size, b"".join(chunks))
                for name, size, chunks in archives.read_zip_archive_files(path, [], [])
            ]

        assert result == [("game.bin", 64, b"G" * 64)]
        extract_args = popen.call_args[0][0]
        assert extract_args[:3] == [archives.SEVEN_ZIP_PATH, "e", str(path)]
        assert "game.bin" in extract_args

    def test_undecodable_largest_member_hashes_through_7zz(self, tmp_path):
        path = tmp_path / "game.zip"
        self._write_zip(path, {"game.bin": b"G" * 64}, frozenset({"game.bin"}))

        with patch.object(
            archives, "read_7z_or_rar_file", return_value=iter([iter([b"G" * 64])])
        ) as seven_zip:
            assert _hash_content(path) == b"G" * 64

        seven_zip.assert_called_once()

    def test_mixed_methods_do_not_split_the_read(self, tmp_path):
        """Splitting the read between zipfile and 7zz would double-count the composite hash."""
        path = tmp_path / "game.zip"
        self._write_zip(
            path,
            {"game.bin": b"B" * 64, "game.cue": b"C" * 16},
            frozenset({"game.bin"}),
        )
        listing = MagicMock(
            stdout=_fake_7z_listing_sized([("game.bin", 64), ("game.cue", 16)])
        )
        popen = _mock_popen_streaming([[b"B" * 64], [b"C" * 16]], [0, 0])

        with (
            _patch_listings(listing),
            patch.object(subprocess, "Popen", popen),
        ):
            result = [
                (name, size, b"".join(chunks))
                for name, size, chunks in archives.read_zip_archive_files(path, [], [])
            ]

        assert result == [("game.bin", 64, b"B" * 64), ("game.cue", 16, b"C" * 16)]
        assert popen.call_count == 2

    def test_excluded_undecodable_member_does_not_trigger_7zz(self, tmp_path):
        path = tmp_path / "game.zip"
        self._write_zip(
            path,
            {"game.bin": b"B" * 64, "readme.txt": b"R" * 8},
            frozenset({"readme.txt"}),
        )

        with (
            patch.object(archives, "_iter_listing", side_effect=AssertionError),
            patch.object(subprocess, "Popen", side_effect=AssertionError),
        ):
            result = [
                (name, size, b"".join(chunks))
                for name, size, chunks in archives.read_zip_archive_files(
                    path, [], ["txt"]
                )
            ]

        assert result == [("game.bin", 64, b"B" * 64)]

    def test_decodable_zip_never_spawns_7zz(self, tmp_path):
        path = tmp_path / "game.zip"
        self._write_zip(path, {"game.bin": b"B" * 64}, frozenset())

        with (
            patch.object(archives, "_iter_listing", side_effect=AssertionError),
            patch.object(subprocess, "Popen", side_effect=AssertionError),
        ):
            result = [
                (name, size, b"".join(chunks))
                for name, size, chunks in archives.read_zip_archive_files(path, [], [])
            ]

        assert result == [("game.bin", 64, b"B" * 64)]


# Debian and Ubuntu package the same tool as 7z.
_SEVEN_ZIP = shutil.which("7zz") or shutil.which("7z") or archives.SEVEN_ZIP_PATH

# Names a shell, a glob or an option parser would each read as something else.
_AWKWARD_MEMBERS = {
    "Game (USA) [!].bin": bytes(range(256)) * 40,
    "folder/-si": b"dash",
    "folder/@list": b"list",
    "folder/ga*e.bin": b"star",
    "folder/game.bin": b"plain",
    "Pokémon.gba": b"accent" * 100,
}


def _vint(value: int) -> bytes:
    encoded = bytearray()
    while value > 0x7F:
        encoded.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes(encoded + bytes([value]))


def _stored_rar(members: dict[str, bytes]) -> bytes:
    """A RAR5 archive of uncompressed members, as no free tool writes one."""

    def block(body: bytes) -> bytes:
        sized = _vint(len(body)) + body
        return struct.pack("<I", zlib.crc32(sized)) + sized

    archive = b"Rar!\x1a\x07\x01\x00" + block(_vint(1) + _vint(0) + _vint(0))
    for name, data in members.items():
        raw_name = name.encode()
        size = _vint(len(data))
        header = _vint(2) + _vint(2) + size + _vint(4) + size + _vint(0o100644)
        header += struct.pack("<I", zlib.crc32(data)) + _vint(0) + _vint(1)
        archive += block(header + _vint(len(raw_name)) + raw_name) + data
    return archive + block(_vint(5) + _vint(0) + _vint(0))


@pytest.fixture(params=["7z", "rar"])
def real_archive(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """`_AWKWARD_MEMBERS` in an archive the real tool reads."""
    archive = tmp_path / f"game.{request.param}"
    if request.param == "rar":
        if not shutil.which(archives.BSDTAR_PATH):
            pytest.skip("bsdtar not installed")
        archive.write_bytes(_stored_rar(_AWKWARD_MEMBERS))
        return archive
    if not shutil.which(_SEVEN_ZIP):
        pytest.skip("7-Zip not installed")
    monkeypatch.setattr(archives, "SEVEN_ZIP_PATH", _SEVEN_ZIP)
    source = tmp_path / "src"
    for name, data in _AWKWARD_MEMBERS.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_bytes(data)
    subprocess.run(
        [_SEVEN_ZIP, "a", str(archive), "."],
        cwd=source,
        check=True,
        capture_output=True,
    )
    return archive


class TestRealTools:
    def test_every_member_is_read_under_its_own_name(self, real_archive):
        names, members = archives.open_archive(real_archive, 1 << 20)

        assert set(names) == _AWKWARD_MEMBERS.keys()
        assert {n: b"".join(c) for n, _, c in members} == _AWKWARD_MEMBERS

    def test_the_largest_member_is_hashed_and_extracted(self, real_archive, tmp_path):
        name, data = max(_AWKWARD_MEMBERS.items(), key=lambda m: len(m[1]))
        dest = tmp_path / "dest"
        dest.mkdir()

        fed = archives.hash_largest_member(real_archive, hashlib.sha1())

        assert fed is not None
        assert fed.hexdigest() == hashlib.sha1(data).hexdigest()
        extracted = archives.extract_largest_archive_member(real_archive, dest)
        assert extracted == dest / name
        assert (dest / name).read_bytes() == data

    def test_a_truncated_archive_is_a_read_error(self, real_archive):
        real_archive.write_bytes(real_archive.read_bytes()[:-60])

        with pytest.raises(archives.ArchiveReadError):
            _, members = archives.open_archive(real_archive, 1 << 20)
            for _, _, chunks in members:
                b"".join(chunks)


@pytest.mark.skipif(not shutil.which(_SEVEN_ZIP), reason="7-Zip not installed")
def test_real_ppmd_zip_hashes_through_7zz(tmp_path):
    """End-to-end on a zip 7zz itself wrote: a PPMd .bin next to a stored .cue."""
    source = tmp_path / "src"
    source.mkdir()
    # Random bytes don't compress, so 7zz would silently store them instead.
    track = (b"sector data track audio pregap index " * 4000)[:150000]
    cue = b'FILE "Game (USA) (Track 01).cue" BINARY\n  TRACK 01 MODE2/2352\n'
    (source / "Game (USA) (Track 01).bin").write_bytes(track)
    (source / "Game (USA).cue").write_bytes(cue)
    zip_path = tmp_path / "Game (USA).zip"
    for member, method in (
        ("Game (USA) (Track 01).bin", "PPMd"),
        ("Game (USA).cue", "Copy"),
    ):
        subprocess.run(
            [_SEVEN_ZIP, "a", "-tzip", f"-mm={method}", str(zip_path), member],
            cwd=source,
            check=True,
            capture_output=True,
        )

    with zipfile.ZipFile(zip_path) as z, pytest.raises(NotImplementedError):
        z.open("Game (USA) (Track 01).bin").close()

    with patch.object(archives, "SEVEN_ZIP_PATH", _SEVEN_ZIP):
        result = [
            (name, size, hashlib.sha1(b"".join(chunks)).hexdigest())
            for name, size, chunks in archives.read_zip_archive_files(zip_path, [], [])
        ]

    assert result == [
        ("Game (USA) (Track 01).bin", len(track), hashlib.sha1(track).hexdigest()),
        ("Game (USA).cue", len(cue), hashlib.sha1(cue).hexdigest()),
    ]


@pytest.mark.parametrize(
    "compression",
    [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_ZSTANDARD],
)
def test_zip_writes_after_inflate64_patch(compression: int, tmp_path: Path) -> None:
    src = tmp_path / "src.bin"
    src.write_bytes(b"from disk")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression, compresslevel=1) as z:
        z.writestr("a.txt", b"hello")
        z.write(src, arcname="b.bin")
        with z.open("c.txt", "w") as member:
            member.write(b"streamed")

    with zipfile.ZipFile(buf) as z:
        assert z.read("a.txt") == b"hello"
        assert z.read("b.bin") == b"from disk"
        assert z.read("c.txt") == b"streamed"


def _tar_header(name: str, kind: bytes, data: bytes = b"") -> bytes:
    member = tarfile.TarInfo(name)
    member.type = kind
    member.size = len(data)
    padding = bytes(-len(data) % tarfile.BLOCKSIZE)
    return member.tobuf(tarfile.GNU_FORMAT) + data + padding


@pytest.mark.parametrize(
    "header",
    [
        pytest.param(
            _tar_header("pax", tarfile.XHDTYPE) * 3000, id="headers chained too deep"
        ),
        pytest.param(
            _tar_header("pax", tarfile.XHDTYPE, b"28 GNU.sparse.map=a,b,c,d,e\n")
            + _tar_header("game.gb", tarfile.REGTYPE),
            id="a sparse map that isn't numbers",
        ),
    ],
)
def test_a_tar_with_a_damaged_header_is_a_read_error(tmp_path: Path, header: bytes):
    path = tmp_path / "game.tar"
    path.write_bytes(header + bytes(2 * tarfile.BLOCKSIZE))

    with pytest.raises(archives.ArchiveReadError):
        list(archives.read_tar_file(path))
    with pytest.raises(archives.ArchiveReadError):
        list_archive_members(path)
