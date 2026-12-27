import asyncio
import binascii
import bz2
import gzip
import io
import json
import lzma
import os
import resource
import shutil
import struct
import tarfile
import time
import zipfile
import zlib
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from anyio import Path as AnyioPath
from tests.rom_patcher_stubs import APPEND_PATCH, install_fake_node

from utils.rom_patcher import (
    PATCHER_SCRIPT,
    SUPPORTED_PATCH_EXTENSIONS,
    PatcherError,
    PatcherInputError,
    apply_patch,
)
from utils.rom_patcher import patcher as rom_patcher
from utils.rom_patcher.patcher import (
    MIN_PATCH_OUTPUT_GROWTH_BYTES,
    max_patch_output_size,
)


def _write_zip(
    path: Path,
    members: dict[str, bytes],
    *,
    comment: bytes = b"",
) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.comment = comment
        for name, content in members.items():
            archive.writestr(name, content)


def _fake_patcher(
    expected_source: bytes,
    patched_content: bytes,
    *,
    validated: bool = True,
) -> Callable[[Path, Path, Path], Awaitable[bool]]:
    async def patch(rom_path: Path, _patch_path: Path, output_path: Path) -> bool:
        assert await AnyioPath(rom_path).read_bytes() == expected_source
        await AnyioPath(output_path).write_bytes(patched_content)
        return validated

    return patch


@pytest.mark.parametrize(
    ("rom_size", "cap", "expected"),
    [
        (4, 4 * 1024**3, 4 + MIN_PATCH_OUTPUT_GROWTH_BYTES),
        (512 * 1024**2, 4 * 1024**3, 1024 * 1024**2),
        (3 * 1024**3, 4 * 1024**3, 4 * 1024**3),
    ],
    ids=["small_rom_grows_by_the_minimum", "large_rom_doubles", "global_cap"],
)
def test_max_patch_output_size(
    monkeypatch: pytest.MonkeyPatch, rom_size: int, cap: int, expected: int
):
    monkeypatch.setattr(rom_patcher, "ROM_PATCHER_MAX_FILE_SIZE_BYTES", cap)

    assert max_patch_output_size(rom_size) == expected


def test_supported_patch_extensions_include_xdelta():
    assert ".xdelta" in SUPPORTED_PATCH_EXTENSIONS


@pytest.mark.asyncio
async def test_apply_patch_keeps_raw_rom_behavior(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.sfc"
    patch = tmp_path / "translation.bps"
    output = tmp_path / "patched.sfc"
    source.write_bytes(b"source")
    patch.write_bytes(b"patch")
    monkeypatch.setattr(
        rom_patcher,
        "_apply_binary_patch",
        _fake_patcher(b"source", b"patched", validated=False),
    )

    validated = await apply_patch(source, patch, output)

    assert validated is False
    assert output.read_bytes() == b"patched"


@pytest.mark.asyncio
async def test_apply_patch_rebuilds_single_member_snes_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    patch = tmp_path / "translation.bps"
    output = tmp_path / "patched.zip"
    _write_zip(source, {"Super Metroid.sfc": b"source"}, comment=b"archive comment")
    patch.write_bytes(b"patch")
    monkeypatch.setattr(
        rom_patcher,
        "_apply_binary_patch",
        _fake_patcher(b"source", b"patched"),
    )

    validated = await apply_patch(source, patch, output)

    assert validated is True
    assert source.read_bytes() != output.read_bytes()
    with zipfile.ZipFile(source) as archive:
        assert archive.read("Super Metroid.sfc") == b"source"
    with zipfile.ZipFile(output) as archive:
        assert archive.comment == b"archive comment"
        assert archive.namelist() == ["Super Metroid.sfc"]
        assert archive.read("Super Metroid.sfc") == b"patched"
        member = archive.getinfo("Super Metroid.sfc")
        assert member.compress_type == zipfile.ZIP_DEFLATED
        # A small member must stay readable by minimal unzip implementations.
        assert member.extract_version < zipfile.ZIP64_VERSION
        assert archive.testzip() is None
    # The full-size intermediates are dropped once the archive is rebuilt.
    assert not (tmp_path / "source_rom").exists()
    assert not (tmp_path / "patched_rom").exists()


@pytest.mark.asyncio
async def test_apply_patch_uses_archive_fallback_for_unsupported_zip_method(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    output = tmp_path / "patched.zip"
    member_name = "game.sfc"
    _write_zip(source, {member_name: b"source"})
    data = bytearray(source.read_bytes())
    encoded_name = member_name.encode()
    local_header = data.index(encoded_name, data.index(b"PK\x03\x04")) - 30
    central_header = data.index(encoded_name, data.index(b"PK\x01\x02")) - 46
    data[local_header + 8 : local_header + 10] = (0xFFFF).to_bytes(2, "little")
    data[central_header + 10 : central_header + 12] = (0xFFFF).to_bytes(2, "little")
    source.write_bytes(data)
    archive_reader = MagicMock(
        return_value=iter([(member_name, len(b"source"), iter([b"source"]))])
    )
    monkeypatch.setattr(rom_patcher, "read_zip_archive_files", archive_reader)
    monkeypatch.setattr(
        rom_patcher,
        "_apply_binary_patch",
        _fake_patcher(b"source", b"patched"),
    )

    await apply_patch(source, tmp_path / "patch.bps", output)

    archive_reader.assert_called_once_with(source, [], [])
    with zipfile.ZipFile(output) as archive:
        assert archive.read(member_name) == b"patched"


@pytest.mark.asyncio
async def test_apply_patch_replaces_selected_member_and_preserves_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    patch = tmp_path / "translation.ips"
    output = tmp_path / "patched.zip"
    _write_zip(
        source,
        {
            "docs/readme.txt": b"instructions",
            "roms/game.smc": b"source",
        },
    )
    patch.write_bytes(b"patch")
    monkeypatch.setattr(
        rom_patcher,
        "_apply_binary_patch",
        _fake_patcher(b"source", b"patched"),
    )

    await apply_patch(source, patch, output, "roms/game.smc")

    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == ["docs/readme.txt", "roms/game.smc"]
        assert archive.read("docs/readme.txt") == b"instructions"
        assert archive.read("roms/game.smc") == b"patched"


@pytest.mark.asyncio
async def test_apply_patch_requires_member_for_multi_file_zip(tmp_path: Path):
    source = tmp_path / "game.zip"
    _write_zip(source, {"game.sfc": b"source", "readme.txt": b"readme"})

    with pytest.raises(PatcherInputError, match="Select which file"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


@pytest.mark.asyncio
async def test_apply_patch_rejects_missing_archive_member(tmp_path: Path):
    source = tmp_path / "game.zip"
    _write_zip(source, {"game.sfc": b"source", "readme.txt": b"readme"})

    with pytest.raises(PatcherInputError, match="not found uniquely"):
        await apply_patch(
            source,
            tmp_path / "patch.bps",
            tmp_path / "patched.zip",
            "missing.sfc",
        )


@pytest.mark.asyncio
async def test_apply_patch_does_not_extract_member_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    output = tmp_path / "patched.zip"
    _write_zip(source, {"../../game.sfc": b"source", "readme.txt": b"readme"})
    monkeypatch.setattr(
        rom_patcher,
        "_apply_binary_patch",
        _fake_patcher(b"source", b"patched"),
    )

    await apply_patch(source, tmp_path / "patch.bps", output, "../../game.sfc")

    assert not (tmp_path.parent / "game.sfc").exists()
    with zipfile.ZipFile(output) as archive:
        assert archive.read("../../game.sfc") == b"patched"


@pytest.mark.asyncio
async def test_apply_patch_rejects_corrupt_zip(tmp_path: Path):
    source = tmp_path / "game.zip"
    source.write_bytes(b"not a zip")

    with pytest.raises(PatcherInputError, match="could not be read"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


@pytest.mark.asyncio
async def test_apply_patch_reports_zip_input_oserror_as_input_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    source.write_bytes(b"input")

    def raise_input_error(*_args: object, **_kwargs: object) -> None:
        raise OSError("input read failed")

    monkeypatch.setattr(zipfile, "ZipFile", raise_input_error)

    with pytest.raises(PatcherInputError, match="could not be read"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


@pytest.mark.asyncio
async def test_apply_patch_does_not_report_extraction_output_oserror_as_input_error(
    tmp_path: Path,
):
    source = tmp_path / "game.zip"
    _write_zip(source, {"game.sfc": b"source"})
    output = tmp_path / "missing" / "patched.zip"

    with pytest.raises(OSError):
        await apply_patch(source, tmp_path / "patch.bps", output)


@pytest.mark.asyncio
async def test_apply_patch_does_not_report_rebuild_output_oserror_as_input_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    output = tmp_path / "patched.zip"
    _write_zip(source, {"game.sfc": b"source"})
    output.mkdir()
    monkeypatch.setattr(
        rom_patcher,
        "_apply_binary_patch",
        _fake_patcher(b"source", b"patched"),
    )

    with pytest.raises(OSError):
        await apply_patch(source, tmp_path / "patch.bps", output)


@pytest.mark.asyncio
async def test_apply_patch_rejects_oversized_uncompressed_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    _write_zip(source, {"game.sfc": b"large"})
    monkeypatch.setattr(rom_patcher, "ROM_PATCHER_MAX_FILE_SIZE_BYTES", 4)

    with pytest.raises(PatcherInputError, match="uncompressed ROM is too large"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


@pytest.mark.asyncio
async def test_apply_patch_stops_a_member_that_outgrows_its_declared_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # An archive zipfile cannot decode is read through 7zz, which decompresses
    # it itself, so the entry's declared size is only the uploader's word.
    source = tmp_path / "game.zip"
    _write_zip(source, {"game.sfc": b"rom"})
    monkeypatch.setattr(rom_patcher, "ROM_PATCHER_MAX_FILE_SIZE_BYTES", 8)

    pulled = 0

    def _lying_reader(
        _file_path: Path, _excluded_names: list[str], _excluded_exts: list[str]
    ) -> Iterator[tuple[str, int, Iterator[bytes]]]:
        def _chunks() -> Iterator[bytes]:
            nonlocal pulled
            for _ in range(100):
                pulled += 1
                yield b"X" * 16

        yield "game.sfc", 3, _chunks()

    monkeypatch.setattr(rom_patcher, "read_zip_archive_files", _lying_reader)

    with pytest.raises(PatcherInputError, match="uncompressed ROM is too large"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")

    # Bailed on the first chunk past the budget rather than writing all 1600 bytes.
    assert pulled == 1


@pytest.mark.asyncio
async def test_apply_patch_rejects_oversized_patched_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    _write_zip(source, {"game.sfc": b"rom"})
    monkeypatch.setattr(rom_patcher, "ROM_PATCHER_MAX_FILE_SIZE_BYTES", 4)
    monkeypatch.setattr(
        rom_patcher,
        "_apply_binary_patch",
        _fake_patcher(b"rom", b"large"),
    )

    with pytest.raises(PatcherInputError, match="patched ROM is too large"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


@pytest.mark.asyncio
async def test_apply_patch_rejects_encrypted_zip(tmp_path: Path):
    source = tmp_path / "game.zip"
    _write_zip(source, {"game.sfc": b"rom"})
    data = bytearray(source.read_bytes())
    for signature, flag_offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        index = data.index(signature)
        flags = int.from_bytes(
            data[index + flag_offset : index + flag_offset + 2], "little"
        )
        data[index + flag_offset : index + flag_offset + 2] = (flags | 1).to_bytes(
            2, "little"
        )
    source.write_bytes(data)

    with pytest.raises(PatcherInputError, match="Encrypted"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


def _write_tar(path: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))


def _zip_contents(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


@pytest.mark.asyncio
async def test_apply_patch_repacks_a_tarball_as_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.tar.gz"
    output = tmp_path / "patched.zip"
    _write_tar(source, {"readme.txt": b"hi", "roms/game.sfc": b"source"})
    monkeypatch.setattr(
        rom_patcher, "_apply_binary_patch", _fake_patcher(b"source", b"patched")
    )

    await apply_patch(source, tmp_path / "patch.bps", output, "roms/game.sfc")

    assert _zip_contents(output) == {"readme.txt": b"hi", "roms/game.sfc": b"patched"}
    left = [p.name async for p in AnyioPath(tmp_path).iterdir()]
    assert sorted(left) == ["game.tar.gz", "patched.zip"]


@pytest.mark.parametrize(
    ("suffix", "compress"),
    [(".gz", gzip.compress), (".bz2", bz2.compress), (".xz", lzma.compress)],
)
@pytest.mark.asyncio
async def test_apply_patch_repacks_a_compressed_rom_as_zip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    compress: Callable[[bytes], bytes],
):
    source = tmp_path / f"game.sfc{suffix}"
    output = tmp_path / "patched.zip"
    source.write_bytes(compress(b"source"))
    monkeypatch.setattr(
        rom_patcher, "_apply_binary_patch", _fake_patcher(b"source", b"patched")
    )

    await apply_patch(source, tmp_path / "patch.bps", output)

    assert _zip_contents(output) == {"game.sfc": b"patched"}


@pytest.mark.asyncio
async def test_apply_patch_keeps_repacked_member_paths_inside_the_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.tar.gz"
    output = tmp_path / "patched.zip"
    _write_tar(source, {"../../escape.txt": b"hi", "/abs/game.sfc": b"source"})
    monkeypatch.setattr(
        rom_patcher, "_apply_binary_patch", _fake_patcher(b"source", b"patched")
    )

    await apply_patch(source, tmp_path / "patch.bps", output, "/abs/game.sfc")

    assert _zip_contents(output) == {"escape.txt": b"hi", "abs/game.sfc": b"patched"}


@pytest.mark.parametrize("name", ["game.gz", "game.sfc.gz"])
@pytest.mark.asyncio
async def test_apply_patch_opens_a_tarball_under_a_plain_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
):
    source = tmp_path / name
    output = tmp_path / "patched.zip"
    _write_tar(source, {"game.sfc": b"source"})
    monkeypatch.setattr(
        rom_patcher, "_apply_binary_patch", _fake_patcher(b"source", b"patched")
    )

    await apply_patch(source, tmp_path / "patch.bps", output)

    assert _zip_contents(output) == {"game.sfc": b"patched"}


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE])
@pytest.mark.asyncio
async def test_apply_patch_rejects_a_tar_with_links(tmp_path: Path, kind: bytes):
    source = tmp_path / "game.tar"
    with tarfile.open(source, "w") as archive:
        link = tarfile.TarInfo("alias.sfc")
        link.type = kind
        link.linkname = "game.sfc"
        archive.addfile(link)

    with pytest.raises(PatcherInputError, match="links"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


@pytest.mark.asyncio
async def test_apply_patch_rejects_names_that_would_collide(tmp_path: Path):
    source = tmp_path / "game.tar.gz"
    _write_tar(source, {"game.sfc": b"a", "../game.sfc": b"b"})

    with pytest.raises(PatcherInputError, match="collide"):
        await apply_patch(
            source, tmp_path / "patch.bps", tmp_path / "patched.zip", "game.sfc"
        )


@pytest.mark.asyncio
async def test_apply_patch_stops_listing_a_tar_at_the_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.tar.gz"
    _write_tar(source, {"big.bin": b"x" * 65, "game.sfc": b"a"})
    # Truncated inside the first member, so reading on would fail differently.
    data = gzip.decompress(source.read_bytes())
    source.write_bytes(gzip.compress(data[: tarfile.BLOCKSIZE + 1]))
    monkeypatch.setattr(rom_patcher, "ROM_PATCHER_MAX_FILE_SIZE_BYTES", 64)

    with pytest.raises(PatcherInputError, match="too large"):
        await apply_patch(
            source, tmp_path / "patch.bps", tmp_path / "patched.zip", "game.sfc"
        )


@pytest.mark.asyncio
async def test_apply_patch_keeps_small_repacked_members_without_zip64(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.tar.gz"
    output = tmp_path / "patched.zip"
    _write_tar(source, {"game.sfc": b"source", "readme.txt": b"hi"})
    monkeypatch.setattr(
        rom_patcher, "_apply_binary_patch", _fake_patcher(b"source", b"patched")
    )

    await apply_patch(source, tmp_path / "patch.bps", output, "game.sfc")

    with zipfile.ZipFile(output) as archive:
        assert [info.extract_version for info in archive.infolist()] == [20, 20]


@pytest.mark.parametrize("name", ["game.tar.gz", "game.gz", "game.xz"])
@pytest.mark.asyncio
async def test_apply_patch_rejects_a_corrupt_archive(tmp_path: Path, name: str):
    source = tmp_path / name
    source.write_bytes(b"not an archive")

    with pytest.raises(PatcherInputError, match="could not be read"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


@pytest.mark.asyncio
async def test_apply_patch_rejects_a_repacked_archive_too_large(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.sfc.gz"
    source.write_bytes(gzip.compress(b"x" * 65))
    monkeypatch.setattr(rom_patcher, "ROM_PATCHER_MAX_FILE_SIZE_BYTES", 64)

    with pytest.raises(PatcherInputError, match="too large"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


@pytest.mark.asyncio
async def test_apply_patch_rejects_a_member_name_for_a_raw_rom(tmp_path: Path):
    with pytest.raises(PatcherInputError, match="requires an archive"):
        await apply_patch(
            tmp_path / "game.sfc",
            tmp_path / "patch.bps",
            tmp_path / "patched.sfc",
            archive_member_name="game.sfc",
        )


def _written_pid(path: Path) -> int:
    while not path.exists() or not path.read_text():
        time.sleep(0.02)
    return int(path.read_text())


def _exits(pid: int) -> bool:
    """Whether a process is gone within a few seconds."""
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.05)
    return False


class TestPatcherProcess:
    """The Node subprocess, run as a stand-in `node` on PATH."""

    @pytest.fixture
    def files(self, tmp_path: Path) -> tuple[Path, Path, Path]:
        rom = tmp_path / "game.sfc"
        patch = tmp_path / "translation.bps"
        rom.write_bytes(b"rom")
        patch.write_bytes(b"+patch")
        return rom, patch, tmp_path / "out" / "patched.sfc"

    async def test_runs_the_patcher_script_on_the_paths_and_output_cap(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: tuple[Path, Path, Path],
    ):
        rom, patch, output = files
        output.parent.mkdir()
        install_fake_node(
            tmp_path,
            monkeypatch,
            f"open({str(tmp_path / 'argv.json')!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
            + APPEND_PATCH,
        )

        assert await apply_patch(rom, patch, output) is True

        assert output.read_bytes() == b"rom+patch"
        argv = json.loads((tmp_path / "argv.json").read_text())
        assert argv == [
            str(PATCHER_SCRIPT),
            str(rom),
            str(patch),
            str(output),
            str(max_patch_output_size(len(b"rom"))),
        ]

    @pytest.mark.skipif(
        not hasattr(resource, "prlimit"), reason="needs prlimit, which only Linux has"
    )
    async def test_the_patcher_runs_under_a_memory_limit(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: tuple[Path, Path, Path],
    ):
        rom, patch, output = files
        limit = rom_patcher._patcher_memory_limit(len(b"rom"), len(b"+patch"))
        install_fake_node(
            tmp_path,
            monkeypatch,
            f"""
            time.sleep(0.2)
            try:
                bytearray({limit})
            except MemoryError:
                sys.stderr.write(json.dumps({{"error": "out of memory"}}))
                sys.exit(2)
            """,
        )

        with pytest.raises(PatcherError, match="out of memory"):
            await apply_patch(rom, patch, output)

    async def test_the_patcher_stops_when_its_caller_does(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: tuple[Path, Path, Path],
    ):
        pid_file = tmp_path / "pid"
        install_fake_node(
            tmp_path,
            monkeypatch,
            f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)",
        )
        task = asyncio.create_task(apply_patch(*files))
        pid = await asyncio.to_thread(_written_pid, pid_file)

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert await asyncio.to_thread(_exits, pid)

    async def test_an_output_over_the_cap_is_an_input_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: tuple[Path, Path, Path],
    ):
        rom, patch, output = files
        install_fake_node(
            tmp_path,
            monkeypatch,
            """
            sys.stderr.write(json.dumps({"error": "declares 2147483647 bytes"}))
            sys.exit(3)
            """,
        )

        with pytest.raises(PatcherInputError, match="too large"):
            await apply_patch(rom, patch, output)

    @pytest.mark.parametrize(
        "stdout",
        [
            '{"success": true, "validated": false}',
            # The PMSR format logs "a" and "b" while applying.
            'a\nb\n{"success": true, "validated": false}',
        ],
        ids=["json_only", "after_log_lines"],
    )
    async def test_reports_a_source_checksum_mismatch(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: tuple[Path, Path, Path],
        stdout: str,
    ):
        rom, patch, output = files
        output.parent.mkdir()
        install_fake_node(
            tmp_path,
            monkeypatch,
            f"""
            open(sys.argv[4], "wb").write(b"patched")
            print({stdout!r})
            """,
        )

        assert await apply_patch(rom, patch, output) is False

    @pytest.mark.parametrize(
        "stdout",
        ["", "patched", "null", '{"success": true}'],
        ids=["silent", "not_json", "not_an_object", "no_validated_key"],
    )
    async def test_an_unreported_validation_counts_as_validated(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: tuple[Path, Path, Path],
        stdout: str,
    ):
        rom, patch, output = files
        output.parent.mkdir()
        install_fake_node(
            tmp_path,
            monkeypatch,
            f"""
            open(sys.argv[4], "wb").write(b"patched")
            print({stdout!r}, end="")
            """,
        )

        assert await apply_patch(rom, patch, output) is True

    @pytest.mark.parametrize(
        ("stderr", "message"),
        [
            ('{"success": false, "error": "Invalid patch"}', "Invalid patch"),
            (
                '(node:1) Warning: something\n{"success": false, "error": "Invalid patch"}',
                "Invalid patch",
            ),
            ("Segmentation fault\n", "Segmentation fault"),
            ('["not", "an", "object"]', '["not", "an", "object"]'),
            ("", "Patching failed"),
        ],
        ids=["json_error", "after_a_warning", "plain_text", "json_list", "silent"],
    )
    async def test_a_failed_run_raises_its_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: tuple[Path, Path, Path],
        stderr: str,
        message: str,
    ):
        rom, patch, output = files
        install_fake_node(
            tmp_path,
            monkeypatch,
            f"""
            sys.stderr.write({stderr!r})
            sys.exit(2)
            """,
        )

        with pytest.raises(PatcherError) as exc:
            await apply_patch(rom, patch, output)

        assert str(exc.value) == message
        assert not isinstance(exc.value, PatcherInputError)

    async def test_a_run_without_output_is_an_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: tuple[Path, Path, Path],
    ):
        rom, patch, output = files
        install_fake_node(tmp_path, monkeypatch, 'print(json.dumps({"success": True}))')

        with pytest.raises(PatcherError, match="did not produce an output file"):
            await apply_patch(rom, patch, output)

    async def test_a_hung_run_is_killed_at_the_timeout(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        files: tuple[Path, Path, Path],
    ):
        rom, patch, output = files
        pid_file = tmp_path / "pid"
        install_fake_node(
            tmp_path,
            monkeypatch,
            f"""
            open({str(pid_file)!r}, "w").write(str(os.getpid()))
            time.sleep(30)
            """,
        )
        monkeypatch.setattr(rom_patcher, "ROM_PATCHER_TIMEOUT", 1)

        with pytest.raises(PatcherError, match="timed out after 1s"):
            await apply_patch(rom, patch, output)

        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)

    async def test_a_zip_member_is_patched_through_the_process(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        source = tmp_path / "game.zip"
        patch = tmp_path / "translation.bps"
        output = tmp_path / "patched.zip"
        _write_zip(source, {"game.sfc": b"rom", "readme.txt": b"hi"})
        patch.write_bytes(b"+patch")
        install_fake_node(tmp_path, monkeypatch, APPEND_PATCH)

        assert await apply_patch(source, patch, output, "game.sfc") is True

        with zipfile.ZipFile(output) as archive:
            assert archive.read("game.sfc") == b"rom+patch"
            assert archive.read("readme.txt") == b"hi"
        assert sorted([p.name async for p in AnyioPath(tmp_path).iterdir()]) == [
            "fake-node-bin",
            "game.zip",
            "patched.zip",
            "translation.bps",
        ]


def _ups_number(value: int) -> bytes:
    encoded = bytearray()
    while True:
        low = value & 0x7F
        value >>= 7
        if value == 0:
            encoded.append(0x80 | low)
            return bytes(encoded)
        encoded.append(low)
        value -= 1


def _ups_patch(source: bytes, target_size: int, target: bytes) -> bytes:
    """A UPS patch with no records, declaring ``target_size`` as its output."""
    body = b"UPS1" + _ups_number(len(source)) + _ups_number(target_size)
    body += struct.pack("<II", zlib.crc32(source), zlib.crc32(target))
    return body + struct.pack("<I", zlib.crc32(body))


@pytest.mark.skipif(
    shutil.which("node") is None
    or not (
        (PATCHER_SCRIPT.parent / "rom-patcher-js").exists()
        or (PATCHER_SCRIPT.parent / "node_modules" / "rom-patcher").exists()
    ),
    reason="needs node and RomPatcher.js (npm ci in utils/rom_patcher)",
)
class TestRealPatcher:
    """patcher.js with the real RomPatcher.js, as the size guard lives there."""

    async def test_a_patch_declaring_a_huge_output_is_rejected(self, tmp_path: Path):
        rom = tmp_path / "game.bin"
        patch = tmp_path / "bomb.ups"
        output = tmp_path / "patched.bin"
        rom.write_bytes(b"ABCD")
        patch.write_bytes(_ups_patch(b"ABCD", 2**31 - 1, b""))

        with pytest.raises(PatcherInputError, match="too large"):
            await apply_patch(rom, patch, output)

        assert not output.exists()

    async def test_a_patch_growing_the_rom_within_the_cap_applies(self, tmp_path: Path):
        rom = tmp_path / "game.bin"
        patch = tmp_path / "expand.ups"
        output = tmp_path / "patched.bin"
        rom.write_bytes(b"ABCD")
        patch.write_bytes(_ups_patch(b"ABCD", 6, b"ABCD\0\0"))

        assert await apply_patch(rom, patch, output) is True

        assert output.read_bytes() == b"ABCD\0\0"

    @pytest.mark.parametrize(
        "patch_bytes",
        [
            b"PMSR" + struct.pack(">I", 0xFFFFFFF0) + b"\0" * 20,
            b"PMSR" + struct.pack(">III", 1, 0, 0x40000000) + b"\0" * 20,
            b"UPS1" + b"\0" * 64,
            b"BPS1" + b"\0" * 64,
            # An app header whose length overflows to a negative number.
            b"\xd6\xc3\xc4\0\x04\x8f\xff\xff\xff\x70" + b"\0" * 64,
        ],
        ids=["pmsr-records", "pmsr-length", "ups", "bps", "vcdiff"],
    )
    async def test_a_patch_ending_before_its_data_fails_at_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, patch_bytes: bytes
    ):
        rom = tmp_path / "game.bin"
        patch = tmp_path / "patch.bin"
        rom.write_bytes(b"ABCD")
        patch.write_bytes(patch_bytes)
        monkeypatch.setattr(rom_patcher, "ROM_PATCHER_TIMEOUT", 20)

        with pytest.raises(PatcherError, match="The patch"):
            await apply_patch(rom, patch, tmp_path / "patched.bin")

    async def test_a_patch_of_single_byte_changes_fits_the_memory_limit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """UPS spends the most memory per patch byte, at three bytes a change."""
        # Leaves a patch this small little more than its own share.
        monkeypatch.setattr(rom_patcher, "_PATCHER_BASE_MEMORY_BYTES", 640 << 20)
        changes = (8 << 20) // 3
        source = b"\0" * changes * 2
        target = b"\x01\0" * changes
        body = b"UPS1" + _ups_number(len(source)) * 2 + b"\x80\x01\0" * changes
        body += struct.pack("<II", zlib.crc32(source), zlib.crc32(target))
        rom = tmp_path / "game.bin"
        patch = tmp_path / "patch.ups"
        output = tmp_path / "patched.bin"
        rom.write_bytes(source)
        patch.write_bytes(body + struct.pack("<I", zlib.crc32(body)))

        assert await apply_patch(rom, patch, output) is True

        assert output.read_bytes() == target

    async def test_a_pmsr_patch_applies(self, tmp_path: Path):
        rom = tmp_path / "game.bin"
        patch = tmp_path / "patch.pmsr"
        output = tmp_path / "patched.bin"
        # The format is for one game, whose size every output is padded to.
        size = 40 << 20
        expected = bytearray(b"rom" * 1000 + bytes(size - 3000 + 10))
        records = [(5, b"a" * 10), (12, b"b" * 300), (size - 90, b"c" * 100)]
        rom.write_bytes(b"rom" * 1000)
        data = b"PMSR" + struct.pack(">I", len(records))
        for offset, change in records:
            data += struct.pack(">II", offset, len(change)) + change
            expected[offset : offset + len(change)] = change
        patch.write_bytes(data)

        await apply_patch(rom, patch, output)

        assert output.read_bytes() == expected

    async def test_a_vcdiff_patch_applies(self, tmp_path: Path):
        rom = tmp_path / "game.bin"
        patch = tmp_path / "patch.xdelta"
        output = tmp_path / "patched.bin"
        rom.write_bytes(bytes(range(100)))
        # Add 3 bytes, run 5, copy 20 from the ROM and 10 from the output.
        instructions = bytes([4, 0, 5, 19, 20, 19, 10])
        data, addresses = b"newz", bytes([40, 100])
        lengths = bytes([38, 0, len(data), len(instructions), len(addresses)])
        delta = lengths + data + instructions + addresses
        window = bytes([1, 100, 0, len(delta)]) + delta
        # Each window copies from the start of its own output.
        patch.write_bytes(b"\xd6\xc3\xc4\0\x04\x03app" + window * 2)

        assert await apply_patch(rom, patch, output) is True

        once = b"newzzzzz" + bytes(range(40, 60)) + b"newzzzzz" + b"\x28\x29"
        assert output.read_bytes() == once * 2

    async def test_a_gba_aps_patch_applies_to_a_rom_with_an_uneven_last_block(
        self, tmp_path: Path
    ):
        rom = tmp_path / "game.gba"
        patch = tmp_path / "patch.aps"
        output = tmp_path / "patched.gba"
        block = 1 << 16
        source = b"\x11" * (block + 1000)
        target = source[:block] + b"\x22" * 1000
        rom.write_bytes(source)
        patch.write_bytes(
            b"APS1"
            + struct.pack("<II", len(source), len(target))
            + struct.pack(
                "<IHH",
                block,
                binascii.crc_hqx(source[block:], 0xFFFF),
                binascii.crc_hqx(target[block:], 0xFFFF),
            )
            + (b"\x33" * 1000).ljust(block, b"\0")
        )

        assert await apply_patch(rom, patch, output) is True

        assert output.read_bytes() == target

    async def test_an_ips_patch_with_long_records_and_a_stray_end_byte_applies(
        self, tmp_path: Path
    ):
        rom = tmp_path / "game.bin"
        patch = tmp_path / "patch.ips"
        output = tmp_path / "patched.bin"
        rom.write_bytes(b"\0" * 1000)
        patch.write_bytes(
            b"PATCH"
            + b"\0\0\x0a"
            + struct.pack(">H", 300)
            + b"x" * 300
            + b"\0\x01\xf4"
            + struct.pack(">HHB", 0, 100, 0x79)
            + b"EOF\n"
        )

        await apply_patch(rom, patch, output)

        expected = bytearray(1000)
        expected[10:310] = b"x" * 300
        expected[500:600] = b"y" * 100
        # The stray byte reads as an empty record past the end, which grows the file.
        assert output.read_bytes()[:1000] == expected


@pytest.mark.asyncio
async def test_apply_patch_rejects_an_empty_zip(tmp_path: Path):
    source = tmp_path / "game.zip"
    _write_zip(source, {"saves/": b""})

    with pytest.raises(PatcherInputError, match="contains no files"):
        await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")


@pytest.mark.asyncio
async def test_apply_patch_rejects_a_zip_too_large_in_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    _write_zip(source, {"game.sfc": b"rom", "extra.bin": b"x" * 8})
    monkeypatch.setattr(rom_patcher, "ROM_PATCHER_MAX_FILE_SIZE_BYTES", 8)

    with pytest.raises(PatcherInputError, match="archive is too large"):
        await apply_patch(
            source, tmp_path / "patch.bps", tmp_path / "patched.zip", "game.sfc"
        )


@pytest.mark.asyncio
async def test_apply_patch_keeps_the_archives_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    source = tmp_path / "game.zip"
    _write_zip(source, {"docs/": b"", "game.sfc": b"source"})
    monkeypatch.setattr(
        rom_patcher, "_apply_binary_patch", _fake_patcher(b"source", b"patched")
    )

    await apply_patch(source, tmp_path / "patch.bps", tmp_path / "patched.zip")

    with zipfile.ZipFile(tmp_path / "patched.zip") as archive:
        assert archive.namelist() == ["docs/", "game.sfc"]
        assert archive.read("game.sfc") == b"patched"
