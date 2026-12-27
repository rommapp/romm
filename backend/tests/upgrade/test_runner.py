import errno
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import sqlalchemy as sa

from upgrade import mysql, postgres
from upgrade.archive import read_statements
from upgrade.engine import MARKER_TABLE, Engine, Snapshot
from upgrade.locks import take_migration_lock
from upgrade.runner import MAX_INTERRUPTIONS, Runner, UpgradeError
from upgrade.store import State, Store

HARM = """
run("CREATE TABLE made_by_upgrade (id INTEGER PRIMARY KEY)")
run("DELETE FROM saves")
run("ALTER TABLE users ADD COLUMN extra INTEGER")
run("UPDATE alembic_version SET version_num = '0057_multi_notes'")
files.move_all([(folder / "old" / "a.sav", folder / "new" / "a.sav")])
files.remove(folder / "covers", folder)
"""
TO_HEAD = "to_head()\n"


@pytest.fixture(autouse=True)
def assets(tmp_path: Path) -> Path:
    folder = tmp_path / "files"
    for name in ("old/a.sav", "covers/1.png"):
        (folder / name).parent.mkdir(parents=True)
        (folder / name).write_text(name)
    return folder


@pytest.fixture(autouse=True)
def head(make_runner, monkeypatch: pytest.MonkeyPatch) -> str:
    revision = str(*make_runner("").heads)
    monkeypatch.setenv("TEST_HEAD", revision)
    return revision


def _files(folder: Path) -> dict[str, str]:
    return {
        str(p.relative_to(folder)): p.read_text()
        for p in folder.rglob("*")
        if p.is_file()
    }


def _assert_untouched(
    engine: Engine, before: Snapshot, assets: Path, config_file: Path
) -> None:
    now = engine.snapshot()
    assert before.differences(now) == []
    assert before.ddl_differences(now) == []
    assert engine.read_marker() is None
    assert _files(assets) == {"old/a.sav": "old/a.sav", "covers/1.png": "covers/1.png"}
    assert config_file.read_text() == "exclude: {}\n"


def test_a_good_upgrade_keeps_its_backup_and_leaves_no_trace(
    make_runner, engine: Engine, assets: Path, head: str
):
    runner = make_runner(HARM + TO_HEAD)
    runner.upgrade()

    assert engine.revisions() == {head}
    assert engine.read_marker() is None
    assert _files(assets) == {"new/a.sav": "old/a.sav"}
    assert [b.version for b in runner.store.backups()] == ["4.4.1"]


def test_a_database_already_up_to_date_makes_no_backup(make_runner):
    make_runner(TO_HEAD).upgrade()
    runner = make_runner("raise SystemExit('must not run')")
    runner.upgrade()
    assert len(runner.store.backups()) == 1


@pytest.mark.parametrize(
    ("migration", "check"),
    [
        (HARM + "raise ValueError('broken migration')", ""),
        (HARM + "os.kill(os.getpid(), signal.SIGKILL)", ""),
        (HARM, ""),
        (HARM + TO_HEAD, "raise ValueError('a save is missing')"),
        ("raise ValueError('failed before changing anything')", ""),
    ],
    ids=["error", "killed", "stopped short", "check failed", "nothing changed"],
)
def test_a_failed_upgrade_puts_everything_back(
    make_runner, engine, assets: Path, config_file: Path, migration: str, check: str
):
    before = engine.snapshot()
    with pytest.raises(UpgradeError, match=r"was undone.*rommapp/romm:4\.4\.1"):
        make_runner(migration, check).upgrade()
    _assert_untouched(engine, before, assets, config_file)


def test_a_version_that_failed_twice_is_not_tried_again(make_runner, engine: Engine):
    for _ in range(2):
        with pytest.raises(UpgradeError):
            make_runner("raise ValueError('no')").upgrade()

    held = make_runner(TO_HEAD)
    with pytest.raises(UpgradeError, match="ROMM_UPGRADE_RETRY"):
        held.upgrade()
    assert engine.revisions() == {"0056_gamelist_xml"}

    make_runner(TO_HEAD, retry=True).upgrade()
    assert held.store.read_state().failed_attempts == 0


class PowerCutError(BaseException):
    """Stands in for the whole container dying: nothing after it gets to run."""


STEPS = {
    "before the marker": ("engine", "write_marker", False),
    "after the marker": ("engine", "write_marker", True),
    "mid migration": ("runner", "_run_child", True),
    "before the undo": ("runner", "undo", False),
    "before the restore": ("engine", "restore", False),
    "after the restore": ("engine", "restore", True),
    "before files go back": ("runner", "_put_files_back", False),
    "before the marker goes": ("engine", "drop_marker", False),
    "after the marker goes": ("engine", "drop_marker", True),
}


@pytest.mark.parametrize("step", STEPS)
def test_an_upgrade_cut_off_at_any_step_is_settled_by_the_next_start(
    make_runner, engine, assets: Path, config_file: Path, head: str, mocker, step: str
):
    before = engine.snapshot()
    owner, method, after = STEPS[step]
    runner = make_runner(HARM + "raise ValueError('broken migration')")
    target: Runner | Engine = runner if owner == "runner" else engine
    real = getattr(target, method)

    def cut(*args: object, **kwargs: object) -> None:
        if after:
            real(*args, **kwargs)
        raise PowerCutError

    patch = mocker.patch.object(target, method, side_effect=cut)
    with pytest.raises(PowerCutError):
        runner.upgrade()
    mocker.stop(patch)

    # The next start: first with the same broken version, then with a good one.
    with pytest.raises(UpgradeError, match="was undone"):
        make_runner(HARM + "raise ValueError('broken migration')").upgrade()
    _assert_untouched(engine, before, assets, config_file)
    make_runner(TO_HEAD, retry=True).upgrade()
    assert engine.revisions() == {head}


def test_a_backup_is_not_put_over_newer_data(make_runner, engine: Engine, mocker):
    # Still at the old revision, so the old version could be started again.
    runner = make_runner(HARM.replace("0057_multi_notes", "0056_gamelist_xml"))
    _cut_off(mocker, runner, "undo", runner)
    with engine.engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO users (name) VALUES ('joined since')"))

    make_runner(TO_HEAD).upgrade()

    assert engine.scalar("SELECT COUNT(*) FROM users") == 3
    assert len(runner.store.backups()) == 2


def test_a_database_that_was_replaced_is_not_overwritten(make_runner, engine, mocker):
    runner = make_runner(HARM)
    patch = mocker.patch.object(runner, "undo", side_effect=PowerCutError)
    with pytest.raises(PowerCutError):
        runner.upgrade()
    mocker.stop(patch)
    # The owner put their own backup in, which never holds the marker.
    engine.drop_marker()
    with engine.engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE users SET name = 'from my own backup' WHERE id = 1")
        )

    make_runner(TO_HEAD).upgrade()

    assert engine.scalar("SELECT name FROM users WHERE id = 1") == "from my own backup"


def test_too_little_space_changes_nothing(make_runner, engine: Engine, mocker):
    before = engine.snapshot()
    make_runner("raise ValueError('leaves one good backup')", retry=True)
    runner = make_runner(TO_HEAD)
    mocker.patch.object(engine, "dump", side_effect=OSError(errno.ENOSPC, "full"))
    with pytest.raises(UpgradeError, match="Nothing was changed"):
        runner.upgrade()
    mocker.stopall()

    assert before.differences(engine.snapshot()) == []
    assert not sa.inspect(engine.engine).has_table(MARKER_TABLE)
    assert list(runner.store.root.glob("*.partial")) == []


def test_running_out_of_space_never_deletes_the_newest_backup(
    make_runner, engine, mocker
):
    for name in ("one", "two"):
        with pytest.raises(UpgradeError):
            make_runner("raise ValueError('no')", retry=True).upgrade()
        _join(engine, name)
    runner = make_runner(TO_HEAD, retry=True)
    newest = runner.store.backups()[-1].id
    mocker.patch.object(engine, "dump", side_effect=OSError(errno.ENOSPC, "full"))
    with pytest.raises(UpgradeError, match="not enough free space"):
        runner.upgrade()
    assert [b.id for b in runner.store.backups()] == [newest]


def test_a_damaged_backup_is_never_restored(make_runner, engine: Engine, mocker):
    runner = make_runner(HARM + "raise ValueError('broken')")
    real = runner.store.finish

    def damaged(*args):
        backup = real(*args)
        with backup.database_file.open("ab") as stream:
            stream.write(b"x")
        return backup

    mocker.patch.object(runner.store, "finish", side_effect=damaged)
    restore = mocker.spy(engine, "restore")
    with pytest.raises(Exception, match="damaged"):
        runner.upgrade()
    assert restore.call_count == 0


def test_a_database_from_a_newer_release_is_left_alone(make_runner, engine: Engine):
    with engine.engine.begin() as conn:
        conn.execute(sa.text("UPDATE alembic_version SET version_num = '9999_future'"))
    with pytest.raises(UpgradeError, match="newer RomM"):
        make_runner(TO_HEAD).upgrade()
    assert engine.revisions() == {"9999_future"}


def test_a_chosen_backup_can_be_put_back_after_a_good_upgrade(
    make_runner, engine, assets: Path, config_file: Path
):
    before = engine.snapshot()
    runner = make_runner(HARM + TO_HEAD)
    runner.upgrade()
    backup = runner.store.backups()[0]

    make_runner("").restore(backup.id)

    assert before.differences(engine.snapshot()) == []
    assert config_file.read_text() == "exclude: {}\n"
    assert (assets / "old" / "a.sav").exists()
    assert len(runner.store.backups()) == 2


def test_a_statement_left_running_is_stopped_before_the_undo(
    make_runner, engine: Engine, assets: Path, config_file: Path
):
    before = engine.snapshot()
    sleep = (
        "SELECT pg_sleep(60)"
        if engine.engine.dialect.name == "postgresql"
        else "SELECT SLEEP(60)"
    )
    migration = f"""
import subprocess
from upgrade.locks import take_migration_lock
if os.fork() == 0:
    os.setsid()
    stray = sa.create_engine(os.environ["TEST_DB_URL"]).connect()
    take_migration_lock(stray)
    (folder / "locked").touch()
    os.close(1); os.close(2)
    stray.exec_driver_sql("{sleep}")
    os._exit(0)
while not (folder / "locked").exists(): time.sleep(0.05)
(folder / "locked").unlink()
raise ValueError("died with a statement running")
"""
    started = time.monotonic()
    with pytest.raises(UpgradeError, match="was undone"):
        make_runner(migration).upgrade()
    assert time.monotonic() - started < 30
    _assert_untouched(engine, before, assets, config_file)


def test_a_stopping_container_leaves_the_undo_to_the_next_start(
    make_runner, engine, assets: Path, config_file: Path, tmp_path: Path
):
    """The real process gets the real signal."""
    before = engine.snapshot()
    script = tmp_path / "start.py"
    script.write_text(f"""
import sys
import sqlalchemy as sa
from pathlib import Path
from tests.upgrade.conftest import OWN_TABLES, PRELUDE
from upgrade.runner import Runner, Settings
from upgrade.store import Store
from upgrade.{'postgres' if engine.engine.dialect.name == 'postgresql' else 'mysql'} import {type(engine).__name__} as Kind
import os
db = sa.create_engine(os.environ["TEST_DB_URL"], poolclass=sa.NullPool)
harm = {HARM!r} + "(folder / 'harmed').touch(); time.sleep(60)"
Runner(Kind(db, OWN_TABLES), Store(Path({str(tmp_path / "backups")!r})), Settings(
    config_file=Path({str(config_file)!r}), version="9.9.9",
    migrate_command=(sys.executable, "-c", PRELUDE + harm))).upgrade()
""")
    process = subprocess.Popen([sys.executable, str(script)], env=os.environ.copy())
    deadline = time.monotonic() + 60
    while not (assets / "harmed").exists():
        assert process.poll() is None and time.monotonic() < deadline
        time.sleep(0.05)
    process.send_signal(signal.SIGTERM)
    assert process.wait(10) == 128 + signal.SIGTERM
    (assets / "harmed").unlink()

    with pytest.raises(UpgradeError):
        make_runner("raise ValueError('no')").upgrade()
    _assert_untouched(engine, before, assets, config_file)


@pytest.mark.parametrize("content", [None, "", '{"phase": "from a newer RomM"}'])
def test_a_lost_state_file_does_not_stop_the_undo(
    make_runner, engine, assets: Path, config_file: Path, mocker, content: str | None
):
    before = engine.snapshot()
    runner = make_runner(HARM)
    patch = mocker.patch.object(runner, "undo", side_effect=PowerCutError)
    with pytest.raises(PowerCutError):
        runner.upgrade()
    mocker.stop(patch)
    state = runner.store.root / "state.json"
    state.unlink(missing_ok=True) if content is None else state.write_text(content)

    with pytest.raises(UpgradeError):
        make_runner("raise ValueError('no')").upgrade()
    _assert_untouched(engine, before, assets, config_file)


def test_a_state_file_with_unknown_fields_is_still_read(make_runner):
    runner = make_runner(TO_HEAD)
    runner.upgrade()
    state = runner.store.root / "state.json"
    state.write_text(state.read_text().replace("{", '{"added_later": 1,', 1))
    assert runner.store.read_state().running_version == "9.9.9"


def _join(engine: Engine, name: str) -> None:
    with engine.engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO users (name) VALUES (:name)"), {"name": name})


def _cut_off(mocker, target: object, method: str, runner: Runner) -> None:
    """Run an upgrade that dies on reaching `method`."""
    patch = mocker.patch.object(target, method, side_effect=PowerCutError)
    with pytest.raises(PowerCutError):
        runner.upgrade()
    mocker.stop(patch)


def _cut_off_mid_restore(make_runner, engine: Engine, mocker, statements: int) -> None:
    """Die with the database half put back, which only MariaDB and MySQL show."""

    # MariaDB and MySQL try the script out twice before: once made, and once needed.
    calls = iter([False, False, True] if engine.family == "mysql" else [True])

    def some(*args: object):
        dies = next(calls)
        for number, statement in enumerate(read_statements(*args)):  # type: ignore[arg-type]
            if dies and number == statements:
                raise PowerCutError
            yield statement

    patches = [
        mocker.patch.object(module, "read_statements", side_effect=some)
        for module in (mysql, postgres)
    ]
    with pytest.raises(PowerCutError):
        make_runner(HARM + "raise ValueError('broken')").upgrade()
    for patch in patches:
        mocker.stop(patch)


@pytest.mark.parametrize("statements", [1, 8, 10])
def test_a_restore_cut_off_halfway_is_done_again(
    make_runner, engine, assets, config_file, mocker, statements: int
):
    before = engine.snapshot()
    _cut_off_mid_restore(make_runner, engine, mocker, statements)
    if engine.engine.dialect.name != "postgresql":
        # An old release that is started now has to stop at a revision it can't know.
        assert engine.revisions() == {mysql.HALF_RESTORED}
    (make_runner("").store.root / "state.json").unlink(missing_ok=True)

    with pytest.raises(UpgradeError, match="was undone"):
        make_runner("raise ValueError('no')").upgrade()
    _assert_untouched(engine, before, assets, config_file)


@pytest.mark.parametrize("harm", ["gone", "database", "manifest"])
def test_a_half_restored_database_is_not_upgraded_without_its_backup(
    make_runner, engine: Engine, mocker, tmp_path: Path, harm: str
):
    before = engine.snapshot()
    _cut_off_mid_restore(make_runner, engine, mocker, 8)
    half = engine.snapshot()
    folder = engine.read_marker().backup  # type: ignore[union-attr]
    shutil.copytree(folder, tmp_path / "kept")
    if harm == "gone":
        shutil.rmtree(folder)
    else:
        name = {"database": "database.sql.zst", "manifest": "manifest.json"}[harm]
        (folder / name).write_bytes((folder / name).read_bytes()[:-20])

    with pytest.raises(UpgradeError, match="missing or damaged"):
        make_runner(TO_HEAD).upgrade()
    assert half.differences(engine.snapshot()) == []

    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(tmp_path / "kept", folder)
    with pytest.raises(UpgradeError, match="was undone"):
        make_runner("raise ValueError('no')").upgrade()
    assert before.differences(engine.snapshot()) == []


def test_an_upgrade_without_its_backup_only_carries_on_when_told_to(
    make_runner, engine: Engine, mocker, head: str
):
    runner = make_runner(HARM)
    _cut_off(mocker, runner, "undo", runner)
    folder = engine.read_marker().backup  # type: ignore[union-attr]
    shutil.rmtree(folder)
    half = engine.snapshot()
    with pytest.raises(UpgradeError, match="ROMM_UPGRADE_WITHOUT_BACKUP") as stopped:
        make_runner(TO_HEAD).upgrade()
    assert str(folder) in str(stopped.value)
    assert half.differences(engine.snapshot()) == []

    make_runner(TO_HEAD, without_backup=True).upgrade()
    assert engine.revisions() == {head}


def test_the_backup_is_found_when_the_backup_folder_changed(
    make_runner, engine, assets, config_file, mocker, tmp_path: Path
):
    before = engine.snapshot()
    runner = make_runner(HARM)
    _cut_off(mocker, runner, "undo", runner)
    moved = make_runner("raise ValueError('no')")
    moved.store = Store(tmp_path / "elsewhere")
    with pytest.raises(UpgradeError, match="was undone"):
        moved.upgrade()
    _assert_untouched(engine, before, assets, config_file)


def test_an_accepted_upgrade_is_only_tidied_up(
    make_runner, engine: Engine, assets: Path, mocker, head: str
):
    runner = make_runner(HARM + TO_HEAD)
    _cut_off(mocker, runner, "_finish", runner)
    make_runner("raise SystemExit('must not run')").upgrade()
    assert engine.revisions() == {head}
    assert engine.read_marker() is None
    assert _files(assets) == {"new/a.sav": "old/a.sav"}


def test_a_save_written_over_since_the_interruption_is_kept(
    make_runner, engine: Engine, mocker
):
    runner = make_runner("")
    _cut_off(mocker, runner, "_migrate_and_check", runner)
    with engine.engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE saves SET updated_at = '2024-05-05 05:05:05' WHERE id = 1")
        )
    make_runner(TO_HEAD).upgrade()
    newest = engine.scalar("SELECT MAX(updated_at) FROM saves")
    assert newest.month == 5


def test_a_backup_folder_that_refuses_changes_nothing(make_runner, engine, tmp_path):
    before = engine.snapshot()
    runner = make_runner(TO_HEAD)
    (tmp_path / "a file").touch()
    runner.store = Store(tmp_path / "a file" / "backups")
    with pytest.raises(UpgradeError, match="Nothing was changed"):
        runner.upgrade()
    assert before.differences(engine.snapshot()) == []


def test_a_container_that_lost_its_lock_leaves_the_upgrade_to_the_other(
    make_runner, engine: Engine, mocker, head: str
):
    runner = make_runner(HARM + "raise ValueError('broken')")
    real = runner._run_child

    def overtaken(*args: object) -> str | None:
        error = real(*args)
        # What a restarted server leaves of a connection.
        runner._lock.connection.dbapi_connection.close()
        make_runner(TO_HEAD).upgrade()
        return error

    mocker.patch.object(runner, "_run_child", side_effect=overtaken)
    with pytest.raises(UpgradeError, match="took this upgrade over"):
        runner.upgrade()
    assert engine.revisions() == {head}


def test_a_backup_by_hand_waits_for_an_interrupted_upgrade(make_runner, mocker):
    runner = make_runner(HARM)
    _cut_off(mocker, runner, "undo", runner)
    with pytest.raises(UpgradeError, match="interrupted"):
        make_runner("").backup_now()


def test_a_finished_restore_is_not_done_again_over_newer_data(
    make_runner, engine: Engine, mocker, assets: Path
):
    runner = make_runner(HARM + "raise ValueError('broken')")
    _cut_off(mocker, runner, "_verify_restored", runner)
    assert engine.revisions() == {"0056_gamelist_xml"}
    _join(engine, "weeks later")

    with pytest.raises(UpgradeError, match="was undone"):
        make_runner("raise ValueError('no')").upgrade()
    assert engine.scalar("SELECT COUNT(*) FROM users") == 3
    assert (assets / "old" / "a.sav").exists()


def test_files_go_back_without_the_database_file(
    make_runner, engine: Engine, mocker, assets: Path
):
    """Once the database is back, only the list of moved files is still needed."""
    runner = make_runner(HARM + "raise ValueError('broken')")
    _cut_off(mocker, runner, "_verify_restored", runner)
    folder = runner.store.backups()[0].path
    with (folder / "database.sql.zst").open("ab") as damaged:
        damaged.write(b"x")
    away = folder.rename(folder.with_name("away"))
    with pytest.raises(UpgradeError, match="Nothing was changed"):
        make_runner(TO_HEAD).upgrade()
    assert not (assets / "old" / "a.sav").exists()

    away.rename(folder)
    with pytest.raises(UpgradeError, match="was undone"):
        make_runner("raise ValueError('no')").upgrade()
    assert (assets / "old" / "a.sav").exists()


JOIN = "run(\"INSERT INTO users (name) VALUES ('joined meanwhile')\")\n"


def test_what_another_container_wrote_during_a_failing_upgrade_is_kept(
    make_runner, engine: Engine
):
    before = engine.snapshot()
    runner = make_runner(HARM + JOIN + "raise ValueError('broken')")
    with pytest.raises(UpgradeError, match="only in backup") as failed:
        runner.upgrade()
    assert before.differences(engine.snapshot()) == []

    newer = runner.store.backups()[-1]
    assert newer.id in str(failed.value)
    assert newer.snapshot.tables["users"].rows == 3


def test_a_backup_of_another_kind_of_database_is_refused(make_runner, engine: Engine):
    backup = make_runner("").backup_now()
    backup.driver = "mysql" if engine.family == "postgresql" else "postgresql"
    backup.write_manifest(backup.path)
    before = engine.snapshot()
    with pytest.raises(UpgradeError, match="Nothing was changed"):
        make_runner("").restore(backup.id)
    assert before.differences(engine.snapshot()) == []
    assert engine.read_marker() is None


def test_a_running_migration_is_waited_for(make_runner, engine: Engine, mocker):
    """A runner that lost its lock for a moment still gets to finish."""
    lock = engine.engine.connect()
    take_migration_lock(lock)
    stopped = mocker.spy(engine, "end_stray_migration")
    release = threading.Timer(3, lock.close)
    release.start()
    make_runner(TO_HEAD).upgrade()
    assert release.finished.is_set()
    assert stopped.call_count == 0


def test_a_broken_lock_is_taken_again(make_runner, engine: Engine, mocker, head: str):
    mocker.patch("upgrade.runner.LOCK_CHECK_SECONDS", 0.2)
    runner = make_runner("time.sleep(2)\n" + TO_HEAD)
    real = runner._run_child

    def broken(*args: object) -> str | None:
        runner._lock.connection.dbapi_connection.close()
        error = real(*args)
        assert engine.hold_lock() is None
        return error

    mocker.patch.object(
        runner,
        "_migrate_and_check",
        side_effect=lambda backup: broken(runner.settings.migrate_command, backup),
    )
    runner.upgrade()
    assert engine.revisions() == {head}


CONFIG = """
with files.edited(config) as draft:
    draft.write_text(draft.read_text() + "added: true\\n")
"""


def test_a_config_the_migration_wrote_goes_back(make_runner, config_file: Path):
    with pytest.raises(UpgradeError):
        make_runner(CONFIG + "raise ValueError('no')").upgrade()
    assert config_file.read_text() == "exclude: {}\n"


def test_a_config_edited_since_is_left_alone(make_runner, mocker, config_file: Path):
    runner = make_runner(CONFIG)
    _cut_off(mocker, runner, "undo", runner)
    assert config_file.read_text() == "exclude: {}\nadded: true\n"
    config_file.write_text("edited: true\n")
    with pytest.raises(UpgradeError):
        make_runner("raise ValueError('no')").upgrade()
    assert config_file.read_text() == "edited: true\n"


def test_views_nobody_could_make_again_stop_the_upgrade_first(
    make_runner, engine: Engine, mocker
):
    mocker.patch.object(engine, "cannot_put_back", return_value=["view stats.top"])
    runner = make_runner(TO_HEAD)
    with pytest.raises(UpgradeError, match=r"stats\.top.*Nothing was changed"):
        runner.upgrade()
    assert runner.store.backups() == []


def test_an_older_version_undoes_tables_only_the_newer_one_knows(
    make_runner, engine: Engine, mocker
):
    before = engine.snapshot()
    engine.own_tables |= {"brand_new"}
    runner = make_runner("run('CREATE TABLE brand_new (id INTEGER PRIMARY KEY)')")
    _cut_off(mocker, runner, "undo", runner)
    engine.own_tables -= {"brand_new"}
    with pytest.raises(UpgradeError):
        make_runner("raise ValueError('no')").upgrade()
    assert not sa.inspect(engine.engine).has_table("brand_new")
    assert before.differences(engine.snapshot()) == []


def test_interruptions_of_one_build_do_not_hold_the_next(
    make_runner, engine: Engine, mocker, head: str
):
    for _ in range(MAX_INTERRUPTIONS):
        runner = make_runner(HARM)
        _cut_off(mocker, runner, "_undo_failed_upgrade", runner)
    with pytest.raises(UpgradeError, match="was interrupted 5 times"):
        make_runner(TO_HEAD).upgrade()
    fixed = make_runner(TO_HEAD)
    fixed.build = "another"
    fixed.upgrade()
    assert engine.revisions() == {head}


def test_the_release_to_go_back_to_fits_the_database(make_runner):
    runner = make_runner("raise ValueError('no')")
    runner.store.prepare()
    runner.store.write_state(State(running_version="5.7.0"))
    with pytest.raises(UpgradeError, match=r"rommapp/romm:4\.4\.1"):
        runner.upgrade()


def test_tries_of_one_database_share_a_backup(make_runner):
    for _ in range(3):
        with pytest.raises(UpgradeError):
            make_runner(HARM + "raise ValueError('no')", retry=True).upgrade()
    assert len(make_runner("").store.backups()) == 1


def test_backups_are_pruned_after_an_undo_too(make_runner, engine: Engine):
    for number in range(4):
        _join(engine, f"user {number}")
        with pytest.raises(UpgradeError):
            make_runner("raise ValueError('no')", retry=True, keep_backups=2).upgrade()
    assert len(make_runner("").store.backups()) == 2
