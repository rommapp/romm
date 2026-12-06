import lzma
import re
import zipfile
from pathlib import Path

import pytest
from tests.installer_files import (
    distribution_xml,
    inno_setup_installer,
    makeself_installer,
    makeself_script,
    xar_package,
    zip_archive,
)
from tests.pe_files import pe_file

import utils.installer_metadata
from utils.installer_metadata import (
    MAKESELF_HEADER_SIZE,
    ZIP_END_MAGIC,
    XarDistribution,
    find_in_inno_setup_header,
    read_makeself_label,
    read_xar_distribution,
    read_zip_member_names,
)

GOG_PACKAGE_ID = "com.gog.pkg-installer"
FTL_DISTRIBUTION = distribution_xml("FTL: Advanced Edition", GOG_PACKAGE_ID)


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


class TestReadMakeselfLabel:
    def test_reads_the_label(self, tmp_path: Path):
        path = _write(
            tmp_path,
            "ftl_advanced_edition_1_6_12_2_35269.sh",
            makeself_script("FTL: Advanced Edition (GOG.com)"),
        )

        assert read_makeself_label(path) == "FTL: Advanced Edition (GOG.com)"

    def test_unescapes_shell_quoting(self, tmp_path: Path):
        path = _write(tmp_path, "game.sh", makeself_script(r"The \"Quoted\" Game"))

        assert read_makeself_label(path) == 'The "Quoted" Game'

    def test_returns_none_without_a_label(self, tmp_path: Path):
        path = _write(tmp_path, "game.sh", makeself_script(None))

        assert read_makeself_label(path) is None

    def test_returns_none_for_a_file_that_is_not_a_script(self, tmp_path: Path):
        path = _write(tmp_path, "game.sh", b'\x7fELF\nlabel="Game"\n')

        assert read_makeself_label(path) is None

    def test_ignores_a_label_past_the_header(self, tmp_path: Path):
        data = b"#!/bin/sh\n" + b"#" * MAKESELF_HEADER_SIZE + b'\nlabel="Game"\n'
        path = _write(tmp_path, "game.sh", data)

        assert read_makeself_label(path) is None

    def test_returns_none_for_a_missing_file(self, tmp_path: Path):
        assert read_makeself_label(tmp_path / "missing.sh") is None


class TestReadXarDistribution:
    @pytest.mark.parametrize(
        "encoding",
        ["application/x-gzip", "application/x-bzip2", "application/octet-stream"],
    )
    def test_reads_the_title_and_package_ids(self, tmp_path: Path, encoding: str):
        path = _write(tmp_path, "ftl.pkg", xar_package(FTL_DISTRIBUTION, encoding))

        assert read_xar_distribution(path) == XarDistribution(
            title="FTL: Advanced Edition",
            package_ids=frozenset({GOG_PACKAGE_ID}),
        )

    def test_returns_none_without_a_distribution(self, tmp_path: Path):
        path = _write(tmp_path, "game.pkg", xar_package(None))

        assert read_xar_distribution(path) is None

    def test_returns_none_for_a_playstation_package(self, tmp_path: Path):
        path = _write(tmp_path, "game.pkg", b"\x7fCNT" + b"\0" * 64)

        assert read_xar_distribution(path) is None

    def test_returns_none_for_a_truncated_archive(self, tmp_path: Path):
        data = xar_package(FTL_DISTRIBUTION, payload=b"x" * 1024)
        path = _write(tmp_path, "game.pkg", data[:200])

        assert read_xar_distribution(path) is None

    def test_rejects_an_oversized_distribution(self, tmp_path: Path):
        data = xar_package(FTL_DISTRIBUTION, length=10 * 1024 * 1024)
        path = _write(tmp_path, "game.pkg", data)

        assert read_xar_distribution(path) is None

    def test_refuses_xml_entities(self, tmp_path: Path):
        bomb = (
            b'<?xml version="1.0"?><!DOCTYPE t [<!ENTITY a "aaaa">]>'
            b"<installer-gui-script><title>&a;</title></installer-gui-script>"
        )
        path = _write(tmp_path, "game.pkg", xar_package(bomb))

        assert read_xar_distribution(path) is None


GOG_FILES = ["data/noarch/game/goggame-1207665503.info", "data/noarch/start.sh"]


class TestReadZipMemberNames:
    def test_reads_the_zip_a_makeself_installer_carries(self, tmp_path: Path):
        path = _write(
            tmp_path, "terraria_v1_4_6_2_95705.sh", makeself_installer("T", GOG_FILES)
        )

        assert read_zip_member_names(path) == GOG_FILES

    def test_reads_a_zip64_file_list(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        # Past this offset zipfile writes the zip64 end records.
        monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 16)
        path = _write(tmp_path, "game.sh", makeself_installer("T", GOG_FILES))

        assert read_zip_member_names(path) == GOG_FILES

    def test_decodes_utf8_names(self, tmp_path: Path):
        path = _write(tmp_path, "game.zip", zip_archive(["données/goggame-1.info"]))

        assert read_zip_member_names(path) == ["données/goggame-1.info"]

    def test_returns_empty_without_a_zip(self, tmp_path: Path):
        path = _write(tmp_path, "game.sh", makeself_script("Game"))

        assert read_zip_member_names(path) == []

    def test_rejects_a_file_list_claiming_a_huge_size(self, tmp_path: Path):
        data = bytearray(makeself_installer("T", GOG_FILES))
        end = data.rfind(ZIP_END_MAGIC)
        data[end + 12 : end + 16] = (1 << 30).to_bytes(4, "little")
        path = _write(tmp_path, "game.sh", bytes(data))

        assert read_zip_member_names(path) == []

    def test_returns_empty_for_a_missing_file(self, tmp_path: Path):
        assert read_zip_member_names(tmp_path / "missing.sh") == []


GOG_ID_FILE = re.compile(rb"g\0o\0g\0g\0a\0m\0e\0-\0((?:\d\0)+)")
DK2_FILES = ["{app}\\goggame-1207658934.info", "{app}\\DKII.exe"]
GOG_STRINGS = {"CompanyName": "GOG.com", "ProductName": "Dungeon Keeper 2"}


class TestFindInInnoSetupHeader:
    def test_finds_a_file_the_header_lists(self, tmp_path: Path):
        path = _write(
            tmp_path, "setup.exe", inno_setup_installer(GOG_STRINGS, DK2_FILES)
        )

        assert find_in_inno_setup_header(path, GOG_ID_FILE) == {
            "1207658934".encode("utf-16-le")
        }

    def test_finds_a_match_split_between_two_steps(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(utils.installer_metadata, "_INNO_OUTPUT_STEP", 7)
        path = _write(
            tmp_path, "setup.exe", inno_setup_installer(GOG_STRINGS, DK2_FILES)
        )

        assert find_in_inno_setup_header(path, GOG_ID_FILE) == {
            "1207658934".encode("utf-16-le")
        }

    def test_caps_a_declared_dictionary_at_the_header_size_cap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        declared: list[int] = []
        decompressor = lzma.LZMADecompressor

        def spy(*args, filters, **kwargs):
            declared.append(filters[0]["dict_size"])
            return decompressor(*args, filters=filters, **kwargs)

        monkeypatch.setattr(lzma, "LZMADecompressor", spy)
        data = inno_setup_installer(GOG_STRINGS, DK2_FILES, dict_size=0xFFFFFFFF)
        path = _write(tmp_path, "setup.exe", data)

        assert find_in_inno_setup_header(path, GOG_ID_FILE) == {
            "1207658934".encode("utf-16-le")
        }
        assert declared == [
            utils.installer_metadata._MAX_INNO_HEADER_SIZE
            + utils.installer_metadata._INNO_OUTPUT_STEP
        ]

    def test_returns_empty_for_an_executable_without_inno_setup(self, tmp_path: Path):
        path = _write(tmp_path, "setup.exe", pe_file(GOG_STRINGS))

        assert find_in_inno_setup_header(path, GOG_ID_FILE) == set()

    def test_returns_empty_when_a_chunk_fails_its_check(self, tmp_path: Path):
        data = inno_setup_installer(GOG_STRINGS, DK2_FILES, corrupt=True)
        path = _write(tmp_path, "setup.exe", data)

        assert find_in_inno_setup_header(path, GOG_ID_FILE) == set()

    def test_returns_empty_for_a_truncated_installer(self, tmp_path: Path):
        data = inno_setup_installer(GOG_STRINGS, DK2_FILES)
        path = _write(tmp_path, "setup.exe", data[:-10])

        assert find_in_inno_setup_header(path, GOG_ID_FILE) == set()

    def test_stops_at_the_header_size_cap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(utils.installer_metadata, "_MAX_INNO_HEADER_SIZE", 16)
        monkeypatch.setattr(utils.installer_metadata, "_INNO_OUTPUT_STEP", 16)
        path = _write(
            tmp_path, "setup.exe", inno_setup_installer(GOG_STRINGS, DK2_FILES)
        )

        assert find_in_inno_setup_header(path, GOG_ID_FILE) == set()
