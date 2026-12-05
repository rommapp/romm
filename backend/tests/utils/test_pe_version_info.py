import io
from pathlib import Path

import pytest
from tests.pe_files import pe_file

from utils.pe_version_info import (
    PE32_MAGIC,
    PE32_PLUS_MAGIC,
    RT_RCDATA,
    read_resource,
    read_version_strings,
)

GOG_STRINGS = {
    "CompanyName": "GOG.com",
    "FileDescription": "Dungeon Keeper™ 2 Setup",
    "ProductName": "Dungeon Keeper™ 2",
    "ProductVersion": "1.7_alttab_hotfix.[58102778973821641]",
}


def _write(tmp_path: Path, data: bytes) -> Path:
    path = tmp_path / "setup_dungeon_keepertm_2_1.7_alttab_hotfix_(77775).exe"
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("magic", [PE32_MAGIC, PE32_PLUS_MAGIC])
def test_reads_the_string_table(tmp_path: Path, magic: int):
    path = _write(tmp_path, pe_file(GOG_STRINGS, magic=magic))

    assert read_version_strings(path) == GOG_STRINGS


def test_the_first_string_table_wins(tmp_path: Path):
    path = _write(
        tmp_path,
        pe_file(
            {"ProductName": "Caesar IV"},
            extra_tables=({"ProductName": "César IV", "Comments": "fr"},),
        ),
    )

    assert read_version_strings(path) == {"ProductName": "Caesar IV", "Comments": "fr"}


class _CountingReader(io.BufferedReader):
    bytes_read = 0

    def read(self, size: int | None = -1, /) -> bytes:
        data = super().read(size)
        _CountingReader.bytes_read += len(data)
        return data


def test_reads_only_the_headers_of_a_large_installer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = _write(tmp_path, pe_file(GOG_STRINGS, trailing_bytes=8 * 1024 * 1024))
    monkeypatch.setattr(
        Path, "open", lambda self, mode: _CountingReader(io.FileIO(self, mode))
    )
    _CountingReader.bytes_read = 0

    assert read_version_strings(path) == GOG_STRINGS
    assert _CountingReader.bytes_read < 4096


def test_ignores_a_version_block_claiming_a_huge_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = _write(
        tmp_path,
        pe_file(
            GOG_STRINGS,
            trailing_bytes=8 * 1024 * 1024,
            declared_size=8 * 1024 * 1024,
        ),
    )
    monkeypatch.setattr(
        Path, "open", lambda self, mode: _CountingReader(io.FileIO(self, mode))
    )
    _CountingReader.bytes_read = 0

    assert read_version_strings(path) == {}
    assert _CountingReader.bytes_read < 4096


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"#!/bin/sh\necho installer\n", id="shell script"),
        pytest.param(b"MZ" + b"\0" * 30, id="truncated DOS header"),
        pytest.param(pe_file(GOG_STRINGS)[:300], id="truncated headers"),
        pytest.param(pe_file(with_resources=False), id="no resources"),
        pytest.param(pe_file(GOG_STRINGS, resource_type=3), id="only an icon"),
    ],
)
def test_returns_nothing_for_files_without_a_version_resource(
    tmp_path: Path, data: bytes
):
    assert read_version_strings(_write(tmp_path, data)) == {}


def test_returns_nothing_for_a_missing_file(tmp_path: Path):
    assert read_version_strings(tmp_path / "missing.exe") == {}


class TestReadResource:
    def test_reads_a_resource_by_type_and_name(self, tmp_path: Path):
        path = _write(
            tmp_path,
            pe_file(GOG_STRINGS, extra_resources=[(RT_RCDATA, 11111, b"table")]),
        )

        assert read_resource(path, RT_RCDATA, 11111, 64) == b"table"

    def test_returns_none_for_another_name(self, tmp_path: Path):
        path = _write(
            tmp_path,
            pe_file(GOG_STRINGS, extra_resources=[(RT_RCDATA, 22222, b"table")]),
        )

        assert read_resource(path, RT_RCDATA, 11111, 64) is None

    def test_returns_none_for_a_resource_over_the_size_cap(self, tmp_path: Path):
        path = _write(
            tmp_path,
            pe_file(GOG_STRINGS, extra_resources=[(RT_RCDATA, 11111, b"x" * 128)]),
        )

        assert read_resource(path, RT_RCDATA, 11111, 64) is None

    def test_keeps_reading_version_strings_beside_other_resources(self, tmp_path: Path):
        path = _write(
            tmp_path,
            pe_file(GOG_STRINGS, extra_resources=[(RT_RCDATA, 11111, b"table")]),
        )

        assert read_version_strings(path) == GOG_STRINGS
