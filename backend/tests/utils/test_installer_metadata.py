from pathlib import Path

import pytest
from tests.installer_files import distribution_xml, makeself_script, xar_package

from utils.installer_metadata import (
    MAKESELF_HEADER_SIZE,
    XarDistribution,
    read_makeself_label,
    read_xar_distribution,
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
