from pathlib import Path

import pytest

from upgrade import store
from upgrade.archive import BackupError
from upgrade.store import State, Store, choose_root, survives_recreation

ID = "a" * 64
OVERLAY = "/ / rw - overlay overlay rw"


def _mount(root: str, point: str, kind: str = "ext4", source: str = "/dev/sda1") -> str:
    return f"{root} {point} rw - {kind} {source} rw"


@pytest.fixture
def mounted(mocker):
    real = Path.read_text

    def set_mounts(*mounts: str) -> None:
        text = "\n".join(f"36 35 98:0 {mount}" for mount in mounts)

        def read(path: Path, *args: str, **kwargs: str) -> str:
            is_table = str(path) == "/proc/self/mountinfo"
            return text if is_table else real(path, *args, **kwargs)

        mocker.patch.object(Path, "read_text", read)

    return set_mounts


@pytest.mark.parametrize(
    ("lasts", "mounts"),
    [
        (False, []),
        (True, [_mount("/srv/romm", "/romm")]),
        (True, [_mount("/var/lib/docker/volumes/romm/_data", "/romm")]),
        (False, [_mount(f"/var/lib/docker/volumes/{ID}/_data", "/romm")]),
        (False, [_mount(f"/io.containerd.grpc.v1.cri/containers/{ID}/v", "/romm")]),
        (False, [_mount("/pods/1/volumes/kubernetes.io~empty-dir/x", "/romm")]),
        (False, [_mount("/", "/romm", "tmpfs", "tmpfs")]),
        (False, [_mount(f"/docker/btrfs/subvolumes/{ID}", "/", "btrfs")]),
        (True, [_mount("/", "/")]),
    ],
)
def test_what_outlives_a_container(mounted, lasts: bool, mounts: list[str]):
    mounted(OVERLAY, *mounts)
    assert survives_recreation(Path("/romm/backups")) is lasts


def test_a_mount_point_with_a_space_is_found(mounted):
    mounted(OVERLAY, _mount("/srv", "/my\\040romm"))
    assert survives_recreation(Path("/my romm/backups"))


def test_backups_never_go_to_assets_by_themselves(tmp_path: Path, mocker):
    for name in ("assets", "config", "resources"):
        (tmp_path / name).mkdir()
    lasting = {tmp_path / "assets", tmp_path / "config"}
    mocker.patch.object(store, "survives_recreation", lasting.__contains__)
    assert choose_root(tmp_path, None) == tmp_path / "config" / ".backups"
    lasting.remove(tmp_path / "config")
    assert choose_root(tmp_path, None) == tmp_path / "backups"


def test_a_backup_folder_that_anyone_can_download_is_refused(tmp_path: Path):
    (tmp_path / "resources").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "resources")
    for chosen in ("resources", "resources/backups", "link/backups"):
        with pytest.raises(BackupError, match="without a login"):
            choose_root(tmp_path, str(tmp_path / chosen))


def test_a_disk_without_rights_or_folder_sync_still_works(tmp_path: Path, mocker):
    mocker.patch("upgrade.archive.os.open", side_effect=PermissionError)
    mocker.patch("upgrade.archive.os.chmod", side_effect=PermissionError)
    backups = Store(tmp_path / "backups")
    backups.prepare()
    backups.write_state(State(running_version="1"))
    assert backups.read_state().running_version == "1"


def test_notes_are_kept_in_a_folder_that_was_not_there(tmp_path: Path):
    backups = Store(tmp_path / "config" / ".backups")
    backups.write_state(State(running_version="1"))
    assert backups.read_state().running_version == "1"
