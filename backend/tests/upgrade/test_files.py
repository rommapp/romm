import errno
from pathlib import Path

import pytest

from upgrade import files
from upgrade.archive import ArchiveCorruptError, BackupError


@pytest.fixture
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "20240101-000000" / files.JOURNAL_NAME
    path.parent.mkdir()
    monkeypatch.setenv(files.JOURNAL_ENV, str(path))
    return path


def _full(*args: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


def test_a_copy_that_does_not_fit_stops_the_upgrade(journal, tmp_path: Path, mocker):
    source, target = tmp_path / "a.sav", tmp_path / "copies" / "a.sav"
    source.write_text("progress")

    def half(_: Path, to: Path) -> None:
        to.write_text("prog")
        _full()

    mocker.patch("upgrade.files.shutil.copy2", side_effect=half)
    with pytest.raises(OSError, match="No space"):
        files.copy_all([(source, target)])
    assert not target.exists()

    files.undo(journal)
    assert list(target.parent.iterdir()) == []


def test_an_undo_only_deletes_copies_nobody_wrote_to(journal, tmp_path: Path):
    source, same, changed = (tmp_path / name for name in ("a", "same", "changed"))
    source.write_text("progress")
    files.copy_all([(source, same), (source, changed)])
    changed.write_text("more progress")
    files.undo(journal)
    assert not same.exists()
    assert changed.read_text() == "more progress"


def test_a_move_that_fails_stops_the_upgrade(journal, tmp_path: Path, mocker):
    source = tmp_path / "a.sav"
    source.write_text("progress")
    mocker.patch.object(Path, "rename", side_effect=_full)
    with pytest.raises(OSError, match="No space"):
        files.move_all([(source, tmp_path / "b.sav")])
    assert source.read_text() == "progress"


def test_an_undo_the_disk_refuses_can_be_done_again(journal, tmp_path: Path, mocker):
    source, target = tmp_path / "a.sav", tmp_path / "b.sav"
    source.write_text("progress")
    files.move_all([(source, target)])
    patch = mocker.patch.object(Path, "rename", side_effect=_full)
    with pytest.raises(BackupError, match="could not go back"):
        files.undo(journal)
    mocker.stop(patch)

    assert files.undo(journal) == []
    assert source.read_text() == "progress"


def test_a_damaged_journal_is_noticed(journal: Path):
    journal.write_text('{"from": "a", "to\n{"from": "c", "to": "d"}\n')
    with pytest.raises(ArchiveCorruptError, match="damaged"):
        files.entries(journal)
