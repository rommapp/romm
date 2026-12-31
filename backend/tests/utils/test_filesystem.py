"""Tests for utils.filesystem helpers."""

import errno
import os
from unittest.mock import patch

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from utils.filesystem import (
    FILE_NAME_MAX_BYTES,
    fit_filename,
    iter_files,
    join_rel_path,
    link_or_copy_file,
    place_export_asset,
    rel_platform_folder,
    sanitize_filename,
)

INVALID_AFTER_SANITIZE = set('\\/:|*?"<>') | {chr(c) for c in (*range(0x20), 0x7F)}


class TestLinkOrCopyFile:
    """Test the hardlink-with-copy-fallback helper used by importers and exporters."""

    def test_same_filesystem_creates_hardlink(self, tmp_path):
        """When source and dest are on the same filesystem, the helper creates a
        hardlink — source and dest share an inode and st_nlink reflects both."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"payload")
        dest = tmp_path / "dest.bin"

        link_or_copy_file(source, dest)

        assert dest.read_bytes() == b"payload"
        # Hardlink: shared inode, link count >= 2
        assert source.stat().st_ino == dest.stat().st_ino
        assert source.stat().st_nlink >= 2

    def test_falls_back_to_copy_on_exdev(self, tmp_path):
        """When os.link raises EXDEV (cross-device), the helper falls back to
        shutil.copy2 — content matches but inodes differ."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"payload")
        dest = tmp_path / "dest.bin"

        exdev = OSError(errno.EXDEV, "Cross-device link")

        with patch("utils.filesystem.os.link", side_effect=exdev):
            link_or_copy_file(source, dest)

        assert dest.read_bytes() == b"payload"
        # Real copy: separate inodes
        assert source.stat().st_ino != dest.stat().st_ino

    def test_falls_back_to_copy_on_eperm(self, tmp_path):
        """EPERM (filesystem doesn't permit hardlinks, e.g. FAT32) must also
        trigger the copy fallback."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"payload")
        dest = tmp_path / "dest.bin"

        eperm = OSError(errno.EPERM, "Operation not permitted")

        with patch("utils.filesystem.os.link", side_effect=eperm):
            link_or_copy_file(source, dest)

        assert dest.read_bytes() == b"payload"
        assert source.stat().st_ino != dest.stat().st_ino

    def test_reraises_non_fallback_oserror(self, tmp_path):
        """An OSError that isn't in the fallback set (e.g. ENOSPC — disk full)
        must propagate; we don't want to mask real disk errors."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"payload")
        dest = tmp_path / "dest.bin"

        enospc = OSError(errno.ENOSPC, "No space left on device")

        with patch("utils.filesystem.os.link", side_effect=enospc):
            with pytest.raises(OSError) as excinfo:
                link_or_copy_file(source, dest)

        assert excinfo.value.errno == errno.ENOSPC
        assert not dest.exists()

    def test_mutation_after_link_affects_source(self, tmp_path):
        """Document hardlink semantics: writing through the dest path with
        O_TRUNC truncates the shared inode and therefore mutates the source.
        This is why callers that mutate dest in place (e.g. PIL resize) must
        not opt into hardlinking — copy_file defaults to allow_link=False to
        keep this hazard from being the easy path."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"original")
        dest = tmp_path / "dest.bin"

        link_or_copy_file(source, dest)

        # Truncating-write through dest affects source (same inode).
        with open(dest, "wb") as f:
            f.write(b"mutated")

        assert source.read_bytes() == b"mutated"

    def test_mutation_after_copy_does_not_affect_source(self, tmp_path):
        """When the helper falls back to copy, the inodes are independent —
        mutation through dest leaves the source untouched."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"original")
        dest = tmp_path / "dest.bin"

        with patch(
            "utils.filesystem.os.link",
            side_effect=OSError(errno.EXDEV, "Cross-device link"),
        ):
            link_or_copy_file(source, dest)

        with open(dest, "wb") as f:
            f.write(b"mutated")

        assert source.read_bytes() == b"original"

    def test_dest_already_exists_is_overwritten(self, tmp_path):
        """When dest already exists, link_or_copy_file atomically replaces it.
        This mirrors shutil.copy2's overwrite-on-exists semantics so callers
        re-fetching a resource don't have to pre-unlink to avoid EEXIST."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"new payload")
        dest = tmp_path / "dest.bin"
        dest.write_bytes(b"old payload")

        link_or_copy_file(source, dest)

        assert dest.read_bytes() == b"new payload"
        # Same-fs: dest is now a hardlink to source.
        assert source.stat().st_ino == dest.stat().st_ino

    def test_dest_already_exists_is_overwritten_on_copy_fallback(self, tmp_path):
        """Overwrite semantics also hold when the link fails and we fall back
        to copy — replace happens after the tempfile is populated either way."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"new payload")
        dest = tmp_path / "dest.bin"
        dest.write_bytes(b"old payload")

        with patch(
            "utils.filesystem.os.link",
            side_effect=OSError(errno.EXDEV, "Cross-device link"),
        ):
            link_or_copy_file(source, dest)

        assert dest.read_bytes() == b"new payload"
        # Fell back to copy: separate inodes.
        assert source.stat().st_ino != dest.stat().st_ino

    def test_tempfile_cleaned_up_on_failure(self, tmp_path):
        """If linking and the copy fallback both fail (e.g. ENOSPC), the helper
        must not leave a stray tempfile behind in dest's directory."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"payload")
        dest = tmp_path / "dest.bin"

        enospc = OSError(errno.ENOSPC, "No space left on device")

        with patch("utils.filesystem.os.link", side_effect=enospc):
            with pytest.raises(OSError) as excinfo:
                link_or_copy_file(source, dest)

        assert excinfo.value.errno == errno.ENOSPC
        assert not dest.exists()
        # No leftover .romm_link_tmp_* file in the directory.
        leftovers = [
            p for p in tmp_path.iterdir() if p.name.startswith(".romm_link_tmp_")
        ]
        assert leftovers == []

    def test_helper_uses_os_link_first(self, tmp_path):
        """Sanity-check that the helper calls os.link before any copy logic —
        guards against a future refactor regressing to copy-only. The second
        arg is a tempfile in dest's parent (not dest itself), since we
        link-then-replace for atomic overwrite."""
        source = tmp_path / "source.bin"
        source.write_bytes(b"payload")
        dest = tmp_path / "dest.bin"

        with patch("utils.filesystem.os.link", wraps=os.link) as link_spy:
            link_or_copy_file(source, dest)

        link_spy.assert_called_once()
        args = link_spy.call_args.args
        assert args[0] == source
        assert args[1].parent == dest.parent
        assert args[1].name.startswith(".romm_link_tmp_")


class TestPlaceExportAsset:
    def test_places_asset_in_new_directory(self, tmp_path):
        source = tmp_path / "source.png"
        source.write_bytes(b"data")
        dest = tmp_path / "out" / "dest.png"

        assert place_export_asset(source, dest)
        assert dest.read_bytes() == b"data"

    def test_keeps_existing_dest(self, tmp_path):
        source = tmp_path / "source.png"
        source.write_bytes(b"new")
        dest = tmp_path / "dest.png"
        dest.write_bytes(b"old")

        assert place_export_asset(source, dest)
        assert dest.read_bytes() == b"old"

    def test_overwrite_replaces_a_different_dest(self, tmp_path):
        source = tmp_path / "source.png"
        source.write_bytes(b"new cover")
        dest = tmp_path / "dest.png"
        dest.write_bytes(b"old")

        assert place_export_asset(source, dest, overwrite=True)
        assert dest.read_bytes() == b"new cover"

    def test_overwrite_leaves_the_old_source_of_a_hard_link_alone(self, tmp_path):
        old_source = tmp_path / "old.png"
        old_source.write_bytes(b"old")
        dest = tmp_path / "dest.png"
        os.link(old_source, dest)
        source = tmp_path / "source.png"
        source.write_bytes(b"new cover")

        assert place_export_asset(source, dest, overwrite=True)
        assert dest.read_bytes() == b"new cover"
        assert old_source.read_bytes() == b"old"

    @pytest.mark.parametrize("hard_link", [True, False])
    def test_overwrite_does_not_rewrite_an_identical_dest(self, tmp_path, hard_link):
        source = tmp_path / "source.png"
        source.write_bytes(b"same")
        dest = tmp_path / "dest.png"
        if hard_link:
            os.link(source, dest)
        else:
            dest.write_bytes(b"same")
            os.utime(dest, (1_700_000_000, 1_700_000_000))

        with patch("utils.filesystem.link_or_copy_file") as link_or_copy:
            assert place_export_asset(source, dest, overwrite=True)

        link_or_copy.assert_not_called()

    @pytest.mark.parametrize("unit_ns", [100, 10_000_000, 2_000_000_000])
    def test_overwrite_does_not_reread_a_copy_with_a_rounded_mtime(
        self, tmp_path, unit_ns
    ):
        source = tmp_path / "source.png"
        source.write_bytes(b"same")
        mtime_ns = 1_700_000_001_999_999_999
        os.utime(source, ns=(mtime_ns, mtime_ns))
        dest = tmp_path / "dest.png"
        dest.write_bytes(b"same")
        rounded_ns = mtime_ns - mtime_ns % unit_ns
        os.utime(dest, ns=(rounded_ns, rounded_ns))

        with patch("filecmp._do_cmp") as read_both:
            assert place_export_asset(source, dest, overwrite=True)

        read_both.assert_not_called()

    def test_overwrite_replaces_a_dest_of_the_same_size(self, tmp_path):
        source = tmp_path / "source.png"
        source.write_bytes(b"new")
        dest = tmp_path / "dest.png"
        dest.write_bytes(b"old")
        os.utime(dest, (1_700_000_000, 1_700_000_000))

        assert place_export_asset(source, dest, overwrite=True)
        assert dest.read_bytes() == b"new"

    def test_overwrite_keeps_dest_when_the_source_is_missing(self, tmp_path):
        dest = tmp_path / "dest.png"
        dest.write_bytes(b"old")

        assert place_export_asset(tmp_path / "missing.png", dest, overwrite=True)
        assert dest.read_bytes() == b"old"

    def test_overwrite_keeps_dest_when_the_copy_fails(self, tmp_path):
        source = tmp_path / "source.png"
        source.write_bytes(b"new cover")
        dest = tmp_path / "dest.png"
        dest.write_bytes(b"old")

        with patch("utils.filesystem.link_or_copy_file", side_effect=OSError):
            assert place_export_asset(source, dest, overwrite=True)

        assert dest.read_bytes() == b"old"

    def test_missing_source_leaves_no_directory(self, tmp_path):
        dest = tmp_path / "out" / "dest.png"

        assert not place_export_asset(tmp_path / "missing.png", dest)
        assert not dest.parent.exists()

    def test_copy_failure_returns_false(self, tmp_path):
        source = tmp_path / "source.png"
        source.write_bytes(b"data")
        dest = tmp_path / "dest.png"

        with patch("utils.filesystem.link_or_copy_file", side_effect=OSError):
            assert not place_export_asset(source, dest)


class TestSanitizeFilename:
    """Property-based tests for the cross-filesystem filename sanitizer."""

    def _sanitize_or_none(self, name: str) -> str | None:
        try:
            return sanitize_filename(name)
        except ValueError:
            return None

    @given(st.text())
    def test_output_contains_no_invalid_characters(self, name: str):
        result = self._sanitize_or_none(name)
        assume(result is not None)
        assert result is not None
        assert not (set(result) & INVALID_AFTER_SANITIZE)

    @given(st.text())
    def test_output_is_stripped(self, name: str):
        result = self._sanitize_or_none(name)
        assume(result is not None)
        assert result is not None
        assert result == result.strip()
        assert result != ""

    @given(st.text())
    def test_is_idempotent(self, name: str):
        once = self._sanitize_or_none(name)
        assume(once is not None)
        assert once is not None
        assert sanitize_filename(once) == once

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("save.sav", "save.sav"),
            ("../save.sav", "save.sav"),
            ("../../../etc/passwd", "passwd"),
            ("/etc/passwd", "passwd"),
            ("dir/../save.sav", "save.sav"),
            (r"..\..\windows\system32", "..-..-windows-system32"),
        ],
    )
    def test_strips_directory_components(self, name: str, expected: str):
        assert sanitize_filename(name) == expected

    @pytest.mark.parametrize("name", ["", ".", "..", "../", "some/dir/"])
    def test_rejects_names_without_a_basename(self, name: str):
        with pytest.raises(ValueError):
            sanitize_filename(name)

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("save\n.sav", "save.sav"),
            ("save\r\n.sav", "save.sav"),
            ("save\t.sav", "save.sav"),
            ("save\x7f.sav", "save.sav"),
            ("save\0.sav", "save.sav"),
            # A mod_zip manifest line forged through a rom folder rename: the
            # payload needs a URI, whose slash takes the line feed with it.
            ("game\n- 3 /decode?value=cG5n pwned", "decodevalue=cG5n pwned"),
            ("game\n- 3 decode pwned", "game- 3 decode pwned"),
        ],
    )
    def test_drops_control_characters(self, name: str, expected: str):
        assert sanitize_filename(name) == expected

    @pytest.mark.parametrize("name", ["\n", "\0", "\r\n\t"])
    def test_rejects_names_made_only_of_control_characters(self, name: str):
        with pytest.raises(ValueError):
            sanitize_filename(name)


class TestRelPlatformFolder:
    @pytest.mark.parametrize(
        ("fs_path", "expected"),
        [
            ("roms/snes", ""),
            ("roms/snes/USA", "USA"),
            ("roms/snes/Disks/Set A", "Disks/Set A"),
            # A path that is not under the platform folder cannot be made relative.
            ("roms/nes/USA", ""),
            ("snes/roms", ""),
        ],
    )
    def test_folder_below_the_platform(self, fs_path: str, expected: str):
        assert rel_platform_folder(fs_path, "roms/snes") == expected


class TestIterFiles:
    def test_files_of_one_folder_share_its_path(self, tmp_path):
        (tmp_path / "sub").mkdir()
        for name in ("a.bin", "b.bin", "sub/c.bin", "sub/d.bin"):
            (tmp_path / name).write_bytes(b"x")

        listing = list(iter_files(str(tmp_path), recursive=True))

        folders = {id(folder) for folder, _ in listing}
        assert len(listing) == 4
        assert len(folders) == 2


class TestJoinRelPath:
    def test_skips_the_empty_parts(self):
        assert join_rel_path("covers", "", "game.jpg") == "covers/game.jpg"
        assert join_rel_path("covers", "USA", "game.jpg") == "covers/USA/game.jpg"
        assert join_rel_path("", "") == ""


class TestFitFilename:
    def test_a_short_name_is_kept_whole(self):
        assert fit_filename("Game", " [tag].zip") == "Game [tag].zip"

    def test_cuts_between_characters_to_fit_the_byte_limit(self):
        fitted = fit_filename("あ" * 100, " [tag].zip")
        assert len(fitted.encode()) <= FILE_NAME_MAX_BYTES
        assert fitted.endswith(" [tag].zip")
        assert set(fitted.removesuffix(" [tag].zip")) == {"あ"}

    def test_a_tail_over_the_limit_leaves_no_name(self):
        tail = "t" * (FILE_NAME_MAX_BYTES + 1)
        assert fit_filename("Game", tail) == tail
