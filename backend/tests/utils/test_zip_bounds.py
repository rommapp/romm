import io
import struct
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from handler.filesystem.assets_handler import MAX_ARCHIVE_ENTRIES, open_zip_archive
from utils import zip_bounds
from utils.zip_bounds import ArchiveTooLarge, holds_more_members

_DEFLATE64 = 9


def _deflate64_run(copies: int) -> tuple[bytes, int]:
    """A Deflate64 stream of one byte repeated, and the size it inflates to."""
    bits: list[int] = []

    def put(value: int, count: int) -> None:
        bits.extend(value >> i & 1 for i in range(count))

    def code(value: int, count: int) -> None:
        bits.extend(value >> i & 1 for i in reversed(range(count)))

    put(0b011, 3)  # last block, fixed codes
    code(0x30 + ord("a"), 8)
    for _ in range(copies):
        code(0b11000101, 8)  # length code 285, which Deflate64 extends by 16 bits
        put(0xFFFF, 16)
        code(0, 5)
    code(0, 7)
    value = int("".join(map(str, reversed(bits))), 2)
    return value.to_bytes((len(bits) + 7) // 8, "little"), 1 + copies * 65538


def _single_member_zip(method: int, data: bytes, size: int) -> bytes:
    fields = (method, 0, 33, 0, len(data), size, 1, 0)
    local = struct.pack("<4s2B4HL2L2H", b"PK\3\4", 20, 0, 0, *fields) + b"a" + data
    central = struct.pack(
        "<4s4B4HL2L5H2L", b"PK\1\2", 20, 0, 20, 0, 0, *fields, 0, 0, 0, 0, 0
    )
    central += b"a"
    end = struct.pack("<4s4H2LH", b"PK\5\6", 0, 0, 1, 1, len(central), len(local), 0)
    return local + central + end


def _empty_members_zip(count: int, declared: int | None = None) -> bytes:
    """A zip of empty members, whose end record may declare another count."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for i in range(count):
            archive.writestr(str(i), b"")
    content = bytearray(buffer.getvalue())
    if declared is not None:
        struct.pack_into("<HH", content, len(content) - 22 + 8, declared, declared)
    return bytes(content)


def test_a_deflate64_member_inflates_no_further_than_each_read_asks():
    data, size = _deflate64_run(4000)  # 262 MB
    archive = zipfile.ZipFile(io.BytesIO(_single_member_zip(_DEFLATE64, data, size)))

    tracemalloc.start()
    try:
        with archive.open("a") as member:
            assert member.read(1024) == b"a" * 1024
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert peak < 64 * 1024 * 1024


@pytest.mark.parametrize("read_size", [1000, 256 * 1024, -1])
def test_a_deflate64_member_reads_back_whole(tmp_path: Path, read_size: int):
    content = bytes((i * i >> 7) & 0xFF for i in range(400_000)) + b"\0" * 400_000
    path = tmp_path / "game.zip"
    with zipfile.ZipFile(path, "w", _DEFLATE64) as archive:
        archive.writestr("game.bin", content)

    with zipfile.ZipFile(path) as archive, archive.open("game.bin") as member:
        read = b"".join(iter(lambda: member.read(read_size), b""))

    assert read == content


@pytest.mark.parametrize("declared", [None, 1])
def test_members_are_counted_whatever_the_end_record_declares(declared: int | None):
    source = io.BytesIO(_empty_members_zip(30, declared))
    source.seek(5)

    assert holds_more_members(source, 29)
    assert not holds_more_members(source, 30)
    assert source.tell() == 5


def test_an_archive_past_the_member_limit_does_not_open(
    monkeypatch: pytest.MonkeyPatch,
):
    content = _empty_members_zip(30)
    monkeypatch.setattr(zip_bounds, "MAX_ARCHIVE_MEMBERS", 30)
    assert len(zipfile.ZipFile(io.BytesIO(content)).namelist()) == 30

    monkeypatch.setattr(zip_bounds, "MAX_ARCHIVE_MEMBERS", 29)
    with pytest.raises(zipfile.BadZipFile, match="more than 29 members"):
        zipfile.ZipFile(io.BytesIO(content))


def test_a_save_archive_is_counted_before_its_directory_is_parsed(
    monkeypatch: pytest.MonkeyPatch,
):
    content = _empty_members_zip(MAX_ARCHIVE_ENTRIES + 1)

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the directory was parsed")

    monkeypatch.setattr(zipfile, "ZipFile", refuse)
    with (
        pytest.raises(ArchiveTooLarge),
        open_zip_archive(io.BytesIO(content)),
    ):
        pass
