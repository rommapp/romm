import hashlib
import struct
import time
import tracemalloc
import zlib

import pytest

from utils.psp_hasher import (
    PSP_NATIVE_HASH_EXTENSIONS,
    _inflate,
    _lz4_decompress_block,
    calculate_psp_ra_hash,
    is_psp_native_hash_file,
)

ISO_SECTOR_SIZE = 2048

# Sector layout used by the synthetic ISO builder below.
_ROOT_LBA = 18
_PSP_GAME_LBA = 19
_SYSDIR_LBA = 20
_PARAM_LBA = 21
_EBOOT_LBA = 22


def _dir_record(name: bytes, lba: int, size: int, is_dir: bool) -> bytes:
    """Build a minimal ISO9660 directory record (only the fields we parse)."""
    record_len = 33 + len(name)
    if record_len % 2:
        record_len += 1  # records are padded to an even length
    record = bytearray(record_len)
    record[0] = record_len
    struct.pack_into("<I", record, 2, lba)
    struct.pack_into("<I", record, 10, size)
    record[25] = 0x02 if is_dir else 0x00
    record[32] = len(name)
    record[33 : 33 + len(name)] = name
    return bytes(record)


def _extent(records: list[bytes]) -> bytes:
    data = b"".join(records)
    assert len(data) <= ISO_SECTOR_SIZE
    return data + b"\x00" * (ISO_SECTOR_SIZE - len(data))


def build_psp_iso(param_sfo: bytes, eboot_bin: bytes) -> bytes:
    """Build a tiny but valid-enough ISO9660 holding the two PSP hash files."""
    eboot_sectors = max(1, (len(eboot_bin) + ISO_SECTOR_SIZE - 1) // ISO_SECTOR_SIZE)
    total_sectors = _EBOOT_LBA + eboot_sectors
    iso = bytearray(total_sectors * ISO_SECTOR_SIZE)

    pvd = bytearray(ISO_SECTOR_SIZE)
    pvd[0] = 1
    pvd[1:6] = b"CD001"
    pvd[6] = 1
    pvd[156 : 156 + 34] = _dir_record(b"\x00", _ROOT_LBA, ISO_SECTOR_SIZE, True)
    iso[16 * ISO_SECTOR_SIZE : 17 * ISO_SECTOR_SIZE] = pvd

    iso[_ROOT_LBA * ISO_SECTOR_SIZE : (_ROOT_LBA + 1) * ISO_SECTOR_SIZE] = _extent(
        [
            _dir_record(b"\x00", _ROOT_LBA, ISO_SECTOR_SIZE, True),
            _dir_record(b"\x01", _ROOT_LBA, ISO_SECTOR_SIZE, True),
            _dir_record(b"PSP_GAME", _PSP_GAME_LBA, ISO_SECTOR_SIZE, True),
        ]
    )
    iso[_PSP_GAME_LBA * ISO_SECTOR_SIZE : (_PSP_GAME_LBA + 1) * ISO_SECTOR_SIZE] = (
        _extent(
            [
                _dir_record(b"\x00", _PSP_GAME_LBA, ISO_SECTOR_SIZE, True),
                _dir_record(b"\x01", _ROOT_LBA, ISO_SECTOR_SIZE, True),
                # ";1" version suffix must be stripped during lookup
                _dir_record(b"PARAM.SFO;1", _PARAM_LBA, len(param_sfo), False),
                _dir_record(b"SYSDIR", _SYSDIR_LBA, ISO_SECTOR_SIZE, True),
            ]
        )
    )
    iso[_SYSDIR_LBA * ISO_SECTOR_SIZE : (_SYSDIR_LBA + 1) * ISO_SECTOR_SIZE] = _extent(
        [
            _dir_record(b"\x00", _SYSDIR_LBA, ISO_SECTOR_SIZE, True),
            _dir_record(b"\x01", _PSP_GAME_LBA, ISO_SECTOR_SIZE, True),
            _dir_record(b"EBOOT.BIN;1", _EBOOT_LBA, len(eboot_bin), False),
        ]
    )

    iso[
        _PARAM_LBA * ISO_SECTOR_SIZE : _PARAM_LBA * ISO_SECTOR_SIZE + len(param_sfo)
    ] = param_sfo
    iso[
        _EBOOT_LBA * ISO_SECTOR_SIZE : _EBOOT_LBA * ISO_SECTOR_SIZE + len(eboot_bin)
    ] = eboot_bin
    return bytes(iso)


def _lz4_literal_block(data: bytes) -> bytes:
    """Encode ``data`` as a single literals-only LZ4 block (no matches)."""
    out = bytearray()
    out.append((15 if len(data) >= 15 else len(data)) << 4)
    if len(data) >= 15:
        remaining = len(data) - 15
        while remaining >= 255:
            out.append(255)
            remaining -= 255
        out.append(remaining)
    out += data
    return bytes(out)


def build_ciso(iso: bytes, lz4: bool = False, block_size: int = 2048) -> bytes:
    """Wrap a raw ISO in a CISO (.cso) or ZISO (.zso) container."""
    num_blocks = (len(iso) + block_size - 1) // block_size
    header = bytearray(24)
    header[:4] = b"ZISO" if lz4 else b"CISO"
    struct.pack_into("<I", header, 4, 24)
    struct.pack_into("<Q", header, 8, len(iso))
    struct.pack_into("<I", header, 16, block_size)
    header[20] = 1

    index: list[int] = []
    body = bytearray()
    pos = 24 + (num_blocks + 1) * 4
    for i in range(num_blocks):
        block = iso[i * block_size : (i + 1) * block_size]
        if len(block) < block_size:
            block = block + b"\x00" * (block_size - len(block))
        if lz4:
            # Store as a (non-plain) LZ4 block so the decoder path is exercised.
            stored = _lz4_literal_block(block)
            index.append(pos)
        else:
            compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
            compressed = compressor.compress(block) + compressor.flush()
            if len(compressed) >= block_size:
                stored = block
                index.append(pos | 0x80000000)  # plain block flag
            else:
                stored = compressed
                index.append(pos)
        body += stored
        pos += len(stored)
    index.append(pos)  # sentinel pointing past the last block

    out = bytearray(header)
    for entry in index:
        out += struct.pack("<I", entry)
    out += body
    return bytes(out)


def build_dax(iso: bytes) -> bytes:
    """Wrap a raw ISO in a DAX (.dax) container (zlib blocks, no NC areas)."""
    block_size = 0x2000
    num_blocks = (len(iso) + block_size - 1) // block_size
    offsets: list[int] = []
    sizes: list[int] = []
    body = bytearray()
    pos = 32 + num_blocks * 4 + num_blocks * 2
    for i in range(num_blocks):
        block = iso[i * block_size : (i + 1) * block_size]
        if len(block) < block_size:
            block = block + b"\x00" * (block_size - len(block))
        compressed = zlib.compress(block, 9)
        offsets.append(pos)
        sizes.append(len(compressed))
        body += compressed
        pos += len(compressed)

    header = bytearray(32)
    header[:4] = b"DAX\x00"
    struct.pack_into("<I", header, 4, len(iso))
    struct.pack_into("<I", header, 8, 1)  # version
    struct.pack_into("<I", header, 12, 0)  # nc_areas

    out = bytearray(header)
    for offset in offsets:
        out += struct.pack("<I", offset)
    for size in sizes:
        out += struct.pack("<H", size)
    out += body
    return bytes(out)


def _stored_dax(iso: bytes, areas: list[tuple[int, int]]) -> bytes:
    """A .dax whose blocks are all stored as they are, covered by `areas`."""
    block_size = 0x2000
    blocks = [
        iso[at : at + block_size].ljust(block_size, b"\0")
        for at in range(0, len(iso), block_size)
    ]
    data_start = 32 + len(blocks) * 6 + len(areas) * 8
    out = b"DAX\0" + struct.pack("<III", len(iso), 1, len(areas)) + b"\0" * 16
    for i in range(len(blocks)):
        out += struct.pack("<I", data_start + i * block_size)
    out += struct.pack("<H", block_size) * len(blocks)
    for area in areas:
        out += struct.pack("<II", *area)
    return out + b"".join(blocks)


@pytest.fixture
def psp_files():
    """Deterministic PARAM.SFO / EBOOT.BIN bytes and their expected RA hash."""
    param_sfo = bytes((i * 37 + 11) & 0xFF for i in range(800))
    eboot_bin = bytes((i * 53 + 7) & 0xFF for i in range(5000)) + b"\x00" * 1000
    expected = hashlib.md5(param_sfo + eboot_bin, usedforsecurity=False).hexdigest()
    return param_sfo, eboot_bin, expected


class TestCalculatePspRaHash:
    """End-to-end native hashing of each compressed-ISO container format."""

    def test_cso_matches_expected_hash(self, tmp_path, psp_files):
        param_sfo, eboot_bin, expected = psp_files
        iso = build_psp_iso(param_sfo, eboot_bin)
        path = tmp_path / "game.cso"
        path.write_bytes(build_ciso(iso, lz4=False))

        assert calculate_psp_ra_hash(str(path)) == expected

    def test_zso_matches_expected_hash(self, tmp_path, psp_files):
        param_sfo, eboot_bin, expected = psp_files
        iso = build_psp_iso(param_sfo, eboot_bin)
        path = tmp_path / "game.zso"
        path.write_bytes(build_ciso(iso, lz4=True))

        assert calculate_psp_ra_hash(str(path)) == expected

    def test_dax_matches_expected_hash(self, tmp_path, psp_files):
        param_sfo, eboot_bin, expected = psp_files
        iso = build_psp_iso(param_sfo, eboot_bin)
        path = tmp_path / "game.dax"
        path.write_bytes(build_dax(iso))

        assert calculate_psp_ra_hash(str(path)) == expected

    def test_hash_is_independent_of_container(self, tmp_path, psp_files):
        """A .cso and the equivalent .dax must yield the same RA hash."""
        param_sfo, eboot_bin, _ = psp_files
        iso = build_psp_iso(param_sfo, eboot_bin)
        cso = tmp_path / "game.cso"
        dax = tmp_path / "game.dax"
        cso.write_bytes(build_ciso(iso, lz4=False))
        dax.write_bytes(build_dax(iso))

        assert calculate_psp_ra_hash(str(cso)) == calculate_psp_ra_hash(str(dax))

    def test_returns_empty_for_unknown_magic(self, tmp_path):
        path = tmp_path / "game.cso"
        path.write_bytes(b"NOPE" + b"\x00" * 64)

        assert calculate_psp_ra_hash(str(path)) == ""

    def test_returns_empty_for_missing_file(self, tmp_path):
        assert calculate_psp_ra_hash(str(tmp_path / "does-not-exist.cso")) == ""

    def test_returns_empty_when_psp_files_absent(self, tmp_path):
        """A valid ISO without PSP_GAME/PARAM.SFO can't be hashed natively."""
        iso = bytearray(20 * ISO_SECTOR_SIZE)
        pvd = bytearray(ISO_SECTOR_SIZE)
        pvd[0] = 1
        pvd[1:6] = b"CD001"
        pvd[156 : 156 + 34] = _dir_record(b"\x00", _ROOT_LBA, ISO_SECTOR_SIZE, True)
        iso[16 * ISO_SECTOR_SIZE : 17 * ISO_SECTOR_SIZE] = pvd
        iso[_ROOT_LBA * ISO_SECTOR_SIZE : (_ROOT_LBA + 1) * ISO_SECTOR_SIZE] = _extent(
            [
                _dir_record(b"\x00", _ROOT_LBA, ISO_SECTOR_SIZE, True),
                _dir_record(b"\x01", _ROOT_LBA, ISO_SECTOR_SIZE, True),
            ]
        )
        path = tmp_path / "movie.cso"
        path.write_bytes(build_ciso(bytes(iso), lz4=False))

        assert calculate_psp_ra_hash(str(path)) == ""

    @pytest.mark.parametrize("block_size", [0, 2 * 1024 * 1024])
    def test_rejects_an_out_of_range_block_size(self, tmp_path, block_size):
        header = bytearray(24)
        header[:4] = b"ZISO"
        struct.pack_into("<Q", header, 8, 4 * 1024 * 1024)
        struct.pack_into("<I", header, 16, block_size)
        path = tmp_path / "game.zso"
        path.write_bytes(bytes(header) + b"\x00" * 64)

        assert calculate_psp_ra_hash(str(path)) == ""

    def test_rejects_an_index_larger_than_the_file(self, tmp_path):
        header = bytearray(24)
        header[:4] = b"CISO"
        struct.pack_into("<Q", header, 8, 2**62)
        struct.pack_into("<I", header, 16, 2048)
        path = tmp_path / "game.cso"
        path.write_bytes(bytes(header) + b"\x00" * 64)

        assert calculate_psp_ra_hash(str(path)) == ""

    def test_rejects_out_of_order_index_entries(self, tmp_path, psp_files):
        param_sfo, eboot_bin, _ = psp_files
        container = bytearray(build_ciso(build_psp_iso(param_sfo, eboot_bin)))
        # Entry 17 ends block 16, which holds the primary volume descriptor.
        struct.pack_into("<I", container, 24 + 17 * 4, 0)
        path = tmp_path / "game.cso"
        path.write_bytes(bytes(container))

        assert calculate_psp_ra_hash(str(path)) == ""


class TestDeclaredSizes:
    """No size or count in a header is trusted past the bytes in the file."""

    @pytest.mark.parametrize("count", [20_000_000, 0xFFFFFFFF])
    def test_uncompressed_areas_stop_at_the_last_block(self, tmp_path, count):
        header = b"DAX\0" + struct.pack("<III", 0x2000, 1, 3) + b"\0" * 16
        index = struct.pack("<IH", 32 + 6 + 24, 10)
        areas = struct.pack("<6I", 0, count, 0, count, 5, count)
        path = tmp_path / "game.dax"
        path.write_bytes(header + index + areas + b"\0" * 10)

        tracemalloc.start()
        try:
            assert calculate_psp_ra_hash(str(path)) == ""
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 1024 * 1024

    def test_overlapping_uncompressed_areas_are_merged(self, tmp_path, psp_files):
        param_sfo, eboot_bin, expected = psp_files
        iso = build_psp_iso(param_sfo, eboot_bin)
        path = tmp_path / "game.dax"
        path.write_bytes(_stored_dax(iso, [(2, 3), (0, 4), (1, 1), (4, 1000)]))

        assert calculate_psp_ra_hash(str(path)) == expected

    def test_a_block_past_the_end_of_the_file_has_no_hash(self, tmp_path):
        blocks = 40
        header = struct.pack("<IQIBBH", 24, blocks * 2048, 2048, 1, 200, 0)
        path = tmp_path / "game.cso"
        path.write_bytes(
            b"CISO" + header + struct.pack("<I", 0x7FFFFFFF) * (blocks + 1)
        )

        assert calculate_psp_ra_hash(str(path)) == ""

    def test_a_container_larger_than_a_disc_has_no_hash(self, tmp_path):
        header = struct.pack("<IQIBBH", 24, 2**60, 2048, 1, 0, 0)
        path = tmp_path / "game.cso"
        path.write_bytes(b"CISO" + header + b"\0" * 64)

        assert calculate_psp_ra_hash(str(path)) == ""


class TestInflate:
    def test_output_stops_at_max_size(self):
        compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
        bomb = compressor.compress(b"\x00" * (16 * 1024 * 1024)) + compressor.flush()

        assert _inflate(bomb, 2048) == b"\x00" * 2048

    def test_reads_a_zlib_wrapped_block(self):
        assert _inflate(zlib.compress(b"PSP" * 100), 2048) == b"PSP" * 100

    @pytest.mark.parametrize("wbits", [-zlib.MAX_WBITS, zlib.MAX_WBITS])
    def test_rejects_a_truncated_stream(self, wbits):
        compressor = zlib.compressobj(9, zlib.DEFLATED, wbits)
        stream = compressor.compress(bytes(range(256)) * 8) + compressor.flush()

        with pytest.raises(zlib.error):
            _inflate(stream[: len(stream) // 2], 2048)


class TestLz4DecompressBlock:
    """The hand-rolled LZ4 block decoder used for ZISO."""

    def test_literals_only_round_trip(self):
        data = bytes(range(256)) * 8  # 2048 bytes, all literals
        block = _lz4_literal_block(data)

        assert _lz4_decompress_block(block, len(data)) == data

    def test_match_run_decodes(self):
        """A single literal followed by a long back-reference (RLE)."""
        block = bytearray()
        block.append((1 << 4) | 0x0F)  # 1 literal, extended match length
        block.append(0x41)
        block += struct.pack("<H", 1)  # match offset 1
        remaining = 2047 - 4 - 15  # total match length 2047, minus base 4 and nibble 15
        while remaining >= 255:
            block.append(255)
            remaining -= 255
        block.append(remaining)

        assert _lz4_decompress_block(bytes(block), 2048) == b"\x41" * 2048

    @pytest.mark.parametrize("offset", [1, 2, 3, 5, 7, 8])
    def test_overlapping_match_repeats_the_pattern(self, offset: int):
        literals = b"ABCDEFGH"[:offset]
        block = bytearray([(len(literals) << 4) | 0x0F])
        block += literals
        block += struct.pack("<H", offset)
        block.append(20 - 4 - 15)  # match length 20
        expected = bytearray(literals)
        for _ in range(20):
            expected.append(expected[-offset])

        assert _lz4_decompress_block(bytes(block), 64) == bytes(expected)

    def test_huge_match_length_stops_at_max_size(self):
        block = bytearray([(1 << 4) | 0x0F, 0x41])
        block += struct.pack("<H", 1)
        block += b"\xff" * (1024 * 1024)  # match length past 250 MiB
        block.append(0)

        start = time.monotonic()
        result = _lz4_decompress_block(bytes(block), 2048)

        assert result == b"\x41" * 2048
        assert time.monotonic() - start < 5

    def test_huge_literal_length_stops_at_max_size(self):
        data = bytes(range(256)) * 64
        block = _lz4_literal_block(data)

        assert _lz4_decompress_block(block, 100) == data[:100]

    def test_truncated_match_offset_ends_the_block(self):
        assert _lz4_decompress_block(bytes([0x10, 0x41, 0x01]), 16) == b"\x41"


class TestIsPspNativeHashFile:
    def test_recognizes_native_extensions(self):
        for ext in PSP_NATIVE_HASH_EXTENSIONS:
            assert is_psp_native_hash_file(f"/roms/psp/game{ext}")
            assert is_psp_native_hash_file(f"/roms/psp/game{ext.upper()}")

    def test_rejects_other_extensions(self):
        assert not is_psp_native_hash_file("/roms/psp/game.iso")
        assert not is_psp_native_hash_file("/roms/psp/game.chd")
        assert not is_psp_native_hash_file("/roms/psp/game.zip")
