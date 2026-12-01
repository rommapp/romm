from pathlib import Path

import pytest

from utils.psn import (
    PKG_CONTENT_ID_OFFSET,
    PKG_MAGIC,
    read_pkg_content_id,
    read_rap_key,
)

CONTENT_ID = "UP9000-NPUA80001_00-FLOWPLAYSTATION3"


def pkg_bytes(content_id: str, magic: bytes = PKG_MAGIC) -> bytes:
    header = bytearray(0xC0)
    header[: len(magic)] = magic
    raw = content_id.encode()
    header[PKG_CONTENT_ID_OFFSET : PKG_CONTENT_ID_OFFSET + len(raw)] = raw
    return bytes(header)


def test_read_pkg_content_id(tmp_path: Path) -> None:
    path = tmp_path / "game.pkg"
    path.write_bytes(pkg_bytes(CONTENT_ID))

    assert read_pkg_content_id(path) == CONTENT_ID


@pytest.mark.parametrize(
    "data",
    [
        pkg_bytes(CONTENT_ID, magic=b"\x7fCNT"),
        pkg_bytes("not a content id"),
        PKG_MAGIC,
    ],
    ids=["other-magic", "malformed-id", "truncated"],
)
def test_read_pkg_content_id_rejects(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "game.pkg"
    path.write_bytes(data)

    assert read_pkg_content_id(path) is None


def test_read_pkg_content_id_missing_file(tmp_path: Path) -> None:
    assert read_pkg_content_id(tmp_path / "missing.pkg") is None


def test_read_rap_key(tmp_path: Path) -> None:
    path = tmp_path / f"{CONTENT_ID}.rap"
    path.write_bytes(bytes(range(16)))

    assert read_rap_key(path) == "000102030405060708090A0B0C0D0E0F"


def test_read_rap_key_wrong_size(tmp_path: Path) -> None:
    path = tmp_path / f"{CONTENT_ID}.rap"
    path.write_bytes(bytes(20))

    assert read_rap_key(path) is None


def test_read_rap_key_missing_file(tmp_path: Path) -> None:
    assert read_rap_key(tmp_path / "missing.rap") is None
