import io
import struct

import pytest

from utils import ifid
from utils.ifid import read_ifid

UUID = "7B5A779B-4653-43DB-A516-F475DDC12987"


def zcode(
    release: int = 88, serial: bytes = b"840726", checksum: int = 0, body: bytes = b""
) -> bytes:
    header = bytearray(0x40)
    header[0] = 3
    header[2:4] = struct.pack(">H", release)
    for offset in range(4, 15, 2):
        header[offset : offset + 2] = struct.pack(">H", 0x40)
    header[0x12:0x18] = serial
    header[0x1C:0x1E] = struct.pack(">H", checksum)
    return bytes(header) + body


def glulx(info: bytes = b"", body: bytes = b"") -> bytes:
    header = bytearray(256)
    header[:4] = b"Glul"
    header[12:16] = struct.pack(">I", 0x2A00)
    header[32:36] = struct.pack(">I", 0x2C56ABC1)
    header[36 : 36 + len(info)] = info
    return bytes(header) + body


def chunk(kind: bytes, data: bytes) -> bytes:
    return kind + struct.pack(">I", len(data)) + data + b"\0" * (len(data) % 2)


def blorb(*chunks: bytes) -> bytes:
    body = b"IFRS" + b"".join(chunks)
    return b"FORM" + struct.pack(">I", len(body)) + body


INFORM = b"Info" + b"\0" * 12 + struct.pack(">H", 5) + b"961209"


@pytest.mark.parametrize(
    "story, expected",
    [
        # Real IDs IFDB lists for Zork I, 9:05 and Colossal Cave Adventure.
        (zcode(), "ZCODE-88-840726"),
        (zcode(1, b"120724", 0x3A94), "ZCODE-1-120724-3A94"),
        (glulx(INFORM), "GLULX-5-961209-2C56ABC1"),
        (zcode(5, b"\0\0\0\0\0\0"), "ZCODE-5-------"),
        (zcode(1, b"000000", 7), "ZCODE-1-000000"),
        (zcode(15, b"UG3AU5"), "ZCODE-15-UG3AU5"),
        (glulx(), "GLULX-00002A00-2C56ABC1"),
        (zcode(1, b"120724", body=f"UUID://{UUID}//".encode()), UUID),
        (glulx(INFORM, f"UUID://{UUID}//".encode()), UUID),
        # An 1980s serial can't carry a UUID, so one in its text is ignored.
        (zcode(body=f"UUID://{UUID}//".encode()), "ZCODE-88-840726"),
    ],
)
def test_reads_the_ifid_of_a_bare_story(story: bytes, expected: str):
    assert read_ifid(io.BytesIO(story)) == expected


def test_a_blorb_names_its_ifid_in_its_metadata():
    metadata = f"<identification><ifid>{UUID}</ifid></identification>".encode()
    story = blorb(
        chunk(b"Pict", b"odd"), chunk(b"ZCOD", zcode()), chunk(b"IFmd", metadata)
    )

    assert read_ifid(io.BytesIO(story)) == UUID


@pytest.mark.parametrize("metadata", [[], [chunk(b"IFmd", b"<ifid>?</ifid>")]])
def test_a_blorb_without_a_usable_ifid_falls_back_to_its_story(metadata: list[bytes]):
    story = blorb(*metadata, chunk(b"ZCOD", zcode()))

    assert read_ifid(io.BytesIO(story)) == "ZCODE-88-840726"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x03",
        b"PK\x03\x04" + b"\0" * 100,
        b"Glul",
        b"\x03" + b"\0" * 100,
        blorb(),
        blorb() + b"IFmd\xff\xff\xff\xff",
    ],
)
def test_other_or_truncated_files_have_no_ifid(data: bytes):
    assert read_ifid(io.BytesIO(data)) is None


def test_an_oversized_story_is_not_read(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ifid, "MAX_STORY_BYTES", 0x40)

    assert read_ifid(io.BytesIO(zcode())) == "ZCODE-88-840726"
    assert read_ifid(io.BytesIO(zcode(body=b"x"))) is None


def test_a_blorb_is_walked_up_to_the_chunk_limit(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ifid, "MAX_BLORB_CHUNKS", 2)
    story = blorb(chunk(b"Pict", b""), chunk(b"Pict", b""), chunk(b"ZCOD", zcode()))

    assert read_ifid(io.BytesIO(story)) is None
