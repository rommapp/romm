"""Tests for filesystem sync handler."""

import errno
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from handler.filesystem.sync_handler import FSSyncHandler


class TestFSSyncHandler:
    @pytest.fixture
    def temp_dir(self):
        temp_dir = tempfile.mkdtemp()
        yield temp_dir
        shutil.rmtree(temp_dir, ignore_errors=True)

    @pytest.fixture
    def handler(self):
        return FSSyncHandler.__new__(FSSyncHandler)

    @pytest.fixture(autouse=True)
    def patch_base_path(self, handler: FSSyncHandler, temp_dir):
        handler.base_path = Path(temp_dir)

    def test_build_incoming_path(self, handler: FSSyncHandler):
        path = handler.build_incoming_path("device-1")
        assert path == os.path.join("device-1", "incoming")

    def test_build_incoming_path_with_platform(self, handler):
        path = handler.build_incoming_path("device-1", "gba")
        assert path == os.path.join("device-1", "incoming", "gba")

    def test_build_outgoing_path(self, handler: FSSyncHandler):
        path = handler.build_outgoing_path("device-1")
        assert path == os.path.join("device-1", "outgoing")

    def test_build_outgoing_path_with_platform(self, handler: FSSyncHandler):
        path = handler.build_outgoing_path("device-1", "snes")
        assert path == os.path.join("device-1", "outgoing", "snes")

    def test_build_conflicts_path(self, handler: FSSyncHandler):
        path = handler.build_conflicts_path("device-1", "gba")
        assert path == os.path.join("device-1", "conflicts", "gba")

    def test_ensure_device_directories(self, handler: FSSyncHandler, temp_dir):
        handler.ensure_device_directories("test-device")
        incoming = handler.base_path / handler.build_incoming_path("test-device")
        outgoing = handler.base_path / handler.build_outgoing_path("test-device")
        assert os.path.isdir(incoming)
        assert os.path.isdir(outgoing)

    def test_list_incoming_files_empty(self, handler: FSSyncHandler):
        result = handler.list_incoming_files("nonexistent-device")
        assert result == []

    def test_list_incoming_files(self, handler: FSSyncHandler, temp_dir):
        handler.ensure_device_directories("dev-1")
        incoming_path = str(
            handler.base_path / handler.build_incoming_path("dev-1", "gba")
        )
        os.makedirs(incoming_path, exist_ok=True)
        test_file = os.path.join(incoming_path, "save.sav")
        with open(test_file, "wb") as f:
            f.write(b"test save content")

        result = handler.list_incoming_files("dev-1")
        assert len(result) == 1
        assert result[0]["platform_slug"] == "gba"
        assert result[0]["file_name"] == "save.sav"
        assert result[0]["file_size"] == 17

    def test_write_outgoing_file(self, handler: FSSyncHandler, temp_dir):
        path = handler.write_outgoing_file(
            device_id="dev-1",
            platform_slug="gba",
            file_name="save.sav",
            data=b"outgoing save data",
        )
        assert os.path.isfile(path)
        with open(path, "rb") as f:
            assert f.read() == b"outgoing save data"

    def test_remove_incoming_file(self, handler: FSSyncHandler, temp_dir):
        handler.ensure_device_directories("dev-1")
        incoming = str(handler.base_path / handler.build_incoming_path("dev-1", "gba"))
        os.makedirs(incoming, exist_ok=True)
        test_file = os.path.join(incoming, "to_remove.sav")
        with open(test_file, "wb") as f:
            f.write(b"data")

        assert os.path.exists(test_file)
        handler.remove_incoming_file(test_file)
        assert not os.path.exists(test_file)

    def test_remove_incoming_file_outside_base_raises(
        self, handler: FSSyncHandler, temp_dir
    ):
        outside_file = os.path.join(tempfile.gettempdir(), "outside.txt")
        with open(outside_file, "w") as f:
            f.write("should not be deleted")

        with pytest.raises(ValueError, match="outside the sync base directory"):
            handler.remove_incoming_file(outside_file)

        # Cleanup
        os.unlink(outside_file)

    def test_remove_incoming_file_nonexistent(self, handler: FSSyncHandler):
        # Should not raise for nonexistent files
        handler.remove_incoming_file(
            str(handler.base_path / "dev-1" / "incoming" / "gba" / "file.sav")
        )


class TestLinksInADeviceFolder:
    """A device's folder gives access to the files in it, never to what a link names."""

    @pytest.fixture
    def handler(self, tmp_path: Path) -> FSSyncHandler:
        handler = FSSyncHandler.__new__(FSSyncHandler)
        handler.base_path = tmp_path / "sync"
        handler.ensure_device_directories("deck")
        return handler

    @pytest.fixture
    def private(self, tmp_path: Path) -> Path:
        """A file outside the device's folder, in a folder shaped like it."""
        path = tmp_path / "private" / "gba" / "a.srm"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"private")
        return path

    @pytest.fixture(params=["file", "platform", "root"])
    def level(self, request: pytest.FixtureRequest) -> str:
        return str(request.param)

    def _link(
        self, handler: FSSyncHandler, private: Path, folder: str, level: str
    ) -> Path:
        """Replace one level of `<folder>/gba/a.srm` with a link to `private`'s."""
        path = handler.base_path / "deck" / folder / "gba" / "a.srm"
        depth = {"file": 0, "platform": 1, "root": 2}[level]
        link = [path, *path.parents][depth]
        target = [private, *private.parents][depth]
        if link.is_dir():
            link.rmdir()
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)
        return path

    def test_incoming_links_are_not_listed_or_read(
        self, handler: FSSyncHandler, private: Path, level: str
    ):
        path = str(self._link(handler, private, "incoming", level))

        assert handler.list_incoming_files("deck") == []
        assert not handler.is_incoming_file(path)
        with pytest.raises(OSError), handler.open_incoming_file(path):
            pass

    @pytest.mark.parametrize("level", ["platform", "root"], indirect=True)
    def test_nothing_is_removed_or_moved_through_a_link(
        self, handler: FSSyncHandler, private: Path, level: str
    ):
        path = str(self._link(handler, private, "incoming", level))

        with pytest.raises(OSError):
            handler.remove_incoming_file(path)
        with pytest.raises(OSError):
            handler.move_to_conflicts("deck", "gba", path)

        assert private.read_bytes() == b"private"

    @pytest.mark.parametrize("level", ["platform", "root"], indirect=True)
    def test_no_folder_link_is_written_through(
        self, handler: FSSyncHandler, private: Path, level: str
    ):
        self._link(handler, private, "outgoing", level)

        with pytest.raises(OSError):
            handler.write_outgoing_file("deck", "gba", "a.srm", b"new")

        assert private.read_bytes() == b"private"
        assert [p.name for p in private.parent.iterdir()] == ["a.srm"]

    def test_writing_replaces_a_link_of_that_name(
        self, handler: FSSyncHandler, private: Path
    ):
        path = self._link(handler, private, "outgoing", "file")

        handler.write_outgoing_file("deck", "gba", "a.srm", b"new")

        assert private.read_bytes() == b"private"
        assert not path.is_symlink()
        assert path.read_bytes() == b"new"
        assert [p.name for p in path.parent.iterdir()] == ["a.srm"]

    def test_a_conflict_is_not_moved_through_a_link(
        self, handler: FSSyncHandler, private: Path
    ):
        self._link(handler, private, "conflicts", "platform")
        incoming = handler.base_path / "deck" / "incoming" / "gba" / "a.srm"
        incoming.parent.mkdir()
        incoming.write_bytes(b"device")

        with pytest.raises(OSError):
            handler.move_to_conflicts("deck", "gba", str(incoming))

        assert private.read_bytes() == b"private"
        assert incoming.read_bytes() == b"device"

    def test_opening_a_pipe_does_not_wait_for_a_writer(self, handler: FSSyncHandler):
        path = handler.base_path / "deck" / "incoming" / "gba" / "a.srm"
        path.parent.mkdir()
        os.mkfifo(path)

        assert not handler.is_incoming_file(str(path))
        with (
            pytest.raises(OSError, match="Not a regular file"),
            handler.open_incoming_file(str(path)),
        ):
            pass

    def test_an_admin_may_link_the_whole_device_folder(
        self, handler: FSSyncHandler, tmp_path: Path
    ):
        elsewhere = tmp_path / "volume"
        (elsewhere / "incoming" / "gba").mkdir(parents=True)
        (elsewhere / "incoming" / "gba" / "a.srm").write_bytes(b"device")
        (handler.base_path / "retroid").symlink_to(elsewhere)

        [listed] = handler.list_incoming_files("retroid")
        with handler.open_incoming_file(listed["full_path"]) as file:
            assert file.read() == b"device"
        handler.write_outgoing_file("retroid", "gba", "a.srm", b"server")

        assert (elsewhere / "outgoing" / "gba" / "a.srm").read_bytes() == b"server"


class TestMoveToConflicts:
    @pytest.mark.parametrize("separate_mounts", [False, True])
    def test_moves_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, separate_mounts: bool
    ):
        handler = FSSyncHandler.__new__(FSSyncHandler)
        handler.base_path = tmp_path
        incoming = tmp_path / "deck" / "incoming" / "gba" / "sub" / "a.srm"
        incoming.parent.mkdir(parents=True)
        incoming.write_bytes(b"device")
        if separate_mounts:
            rename = os.rename

            def refuse_across(source: str, target: str, **handles: int) -> None:
                if handles["src_dir_fd"] != handles["dst_dir_fd"]:
                    raise OSError(errno.EXDEV, "Invalid cross-device link")
                rename(source, target, **handles)

            monkeypatch.setattr(os, "rename", refuse_across)

        moved = handler.move_to_conflicts("deck", "gba", str(incoming))

        assert moved == str(tmp_path / "deck" / "conflicts" / "gba" / "a.srm")
        assert Path(moved).read_bytes() == b"device"
        assert not incoming.exists()
