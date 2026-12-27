import bz2
import gzip
import hashlib
import io
import lzma
import tarfile
import tracemalloc
from collections.abc import Callable
from compression import zstd
from pathlib import Path

import pytest

from utils import tar_bounds
from utils.archives import ArchiveReadError, hash_largest_member, read_tar_archive_files
from utils.tar_bounds import open_tar

_MB = 1024 * 1024


def _unlimited() -> None:
    return None


def _members(path: Path) -> list[tuple[str, int]]:
    with open_tar(path, _unlimited) as archive:
        return [(member.name, member.size) for member in archive]


def _header(kind: bytes, size: int) -> bytes:
    info = tarfile.TarInfo("x")
    info.type = kind
    info.size = size
    return info.tobuf(tarfile.GNU_FORMAT)


@pytest.mark.parametrize(
    "compress",
    [bytes, gzip.compress, bz2.compress, lzma.compress, zstd.compress],
    ids=["plain", "gzip", "bzip2", "xz", "zstd"],
)
def test_reads_members_with_long_names_in_every_compression(
    tmp_path: Path, compress: Callable[[bytes], bytes]
):
    names = ["a.bin", "folder/" + "n" * 200 + ".bin", "ünï" * 60 + ".bin"]
    for fmt in (tarfile.GNU_FORMAT, tarfile.PAX_FORMAT):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w", format=fmt) as archive:
            for i, name in enumerate(names):
                info = tarfile.TarInfo(name)
                info.size = 1000 + i
                archive.addfile(info, io.BytesIO(bytes([i]) * info.size))
        path = tmp_path / "game.tar"
        path.write_bytes(compress(buffer.getvalue()))

        assert _members(path) == [(n, 1000 + i) for i, n in enumerate(names)]
        read = [
            (name, b"".join(chunks))
            for name, _, chunks in read_tar_archive_files(path, [], [])
        ]
        assert sorted(read) == sorted(
            (Path(n).name, bytes([i]) * (1000 + i)) for i, n in enumerate(names)
        ) or sorted(read) == sorted(
            (n, bytes([i]) * (1000 + i)) for i, n in enumerate(names)
        )


def test_reads_an_archive_of_thousands_of_members(tmp_path: Path):
    path = tmp_path / "set.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for i in range(5000):
            info = tarfile.TarInfo(f"{i}.bin")
            info.size = 10
            archive.addfile(info, io.BytesIO(b"0123456789"))

    assert len(_members(path)) == 5000


@pytest.mark.parametrize("kind", [b"L", b"x", b"g"], ids=["longname", "pax", "global"])
@pytest.mark.parametrize("compress", [gzip.compress, bz2.compress])
def test_a_member_header_is_not_read_past_its_limit(
    tmp_path: Path, kind: bytes, compress: Callable[[bytes], bytes]
):
    path = tmp_path / "game.tar.gz"
    path.write_bytes(compress(_header(kind, 64 * _MB) + b"a" * 64 * _MB))

    tracemalloc.start()
    try:
        with pytest.raises(tarfile.TarError):
            _members(path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert peak < 16 * _MB


def test_headers_chained_too_deep_are_a_read_error(tmp_path: Path):
    path = tmp_path / "game.tar"
    path.write_bytes((_header(b"L", 1) + b"a".ljust(512, b"\0")) * 3000)

    with pytest.raises(tarfile.ReadError):
        _members(path)
    with pytest.raises(ArchiveReadError):
        list(read_tar_archive_files(path, [], []))


def test_an_archive_stops_at_the_member_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "game.tar"
    path.write_bytes(_header(b"0", 0) * 30 + b"\0" * 1024)
    monkeypatch.setattr(tar_bounds, "MAX_ARCHIVE_MEMBERS", 30)
    assert len(_members(path)) == 30

    monkeypatch.setattr(tar_bounds, "MAX_ARCHIVE_MEMBERS", 29)
    with pytest.raises(tarfile.ReadError, match="too many members"):
        _members(path)


def test_the_deadline_is_checked_while_a_member_is_skipped(tmp_path: Path):
    path = tmp_path / "game.tar.gz"
    path.write_bytes(
        gzip.compress(_header(b"0", 64 * _MB) + b"\0" * 64 * _MB + b"\0" * 1024)
    )
    reads = 0

    def give_up() -> None:
        nonlocal reads
        reads += 1
        if reads > 20:
            raise TimeoutError

    with pytest.raises(TimeoutError), open_tar(path, give_up) as archive:
        list(archive)


def test_an_unreadable_tar_has_no_largest_member(tmp_path: Path):
    path = tmp_path / "game.tar"
    path.write_bytes(_header(b"L", 64 * _MB) + b"a" * 4096)

    hasher = hashlib.md5(usedforsecurity=False)
    assert hash_largest_member(path, hasher, "application/x-tar") is None
