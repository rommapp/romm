import errno
import importlib.util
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


def _edit(path: Path) -> None:
    with files.edited(path) as draft:
        draft.write_text("new content")


@pytest.mark.parametrize(
    ("now", "after"),
    [("new content", "old"), ("new co", "old"), ("ol", "old"), ("mine", "mine")],
    ids=["as written", "write cut off", "undo cut off", "edited since"],
)
def test_an_edit_is_undone_unless_the_file_changed_since(
    journal, tmp_path: Path, now: str, after: str
):
    path = tmp_path / "config.yml"
    path.write_text("old")
    _edit(path)
    assert path.read_text() == "new content"
    path.write_text(now)
    files.undo(journal)
    assert path.read_text() == after


@pytest.mark.parametrize("lost", [9, 60, 1000])
def test_a_journal_that_lost_its_end_is_noticed(journal, tmp_path: Path, lost: int):
    for number in range(3):
        source = tmp_path / f"old{number}"
        source.write_text("a")
        files.move_all([(source, tmp_path / f"new{number}")])
    assert len(files.entries(journal)) == 3
    whole = journal.read_bytes()
    journal.write_bytes(whole[: max(len(whole) - lost, 5)])
    with pytest.raises(ArchiveCorruptError):
        files.undo(journal)
    # The upgrade itself is done by then, so it only leaves something to tidy.
    files.commit(journal)


def test_an_edit_that_fails_changes_nothing(journal, tmp_path: Path):
    path = tmp_path / "config.yml"
    path.write_text("old")
    with pytest.raises(ValueError, match="no"), files.edited(path) as draft:
        draft.write_text("new")
        raise ValueError("no")
    assert path.read_text() == "old"
    assert files.entries(journal) == []


def test_new_platform_names_in_the_config_can_be_undone(
    journal, tmp_path: Path, monkeypatch, mocker
):
    path = tmp_path / "config.yml"
    path.write_text("# mine\n")
    versions = Path(__file__).parents[2] / "alembic" / "versions"
    spec = importlib.util.spec_from_file_location(
        "platform_slugs", versions / "0046_migrate_platform_slugs.py"
    )
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    monkeypatch.setattr(migration.cm, "config_file", str(path))

    def bind(old: str, new: str) -> None:
        with open(migration.cm.config_file, "a") as config:
            config.write(f"{old}: {new}\n")

    mocker.patch.object(migration.cm, "add_platform_binding", side_effect=bind)
    migration.bind_platforms({"gamecube": "ngc", "ps": "psx"})
    assert path.read_text() == "# mine\ngamecube: ngc\nps: psx\n"
    assert migration.cm.config_file == str(path)
    files.undo(journal)
    assert path.read_text() == "# mine\n"
