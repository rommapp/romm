import io
import struct
import zipfile
from pathlib import Path

import pytest

from handler.filesystem.assets_handler import MAX_ARCHIVE_ENTRIES, open_zip_archive
from utils.zip_bounds import ArchiveTooLarge, holds_more_members

_DEFLATE64 = 9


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
