import errno
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import sqlalchemy as sa

from upgrade.engine import MARKER_TABLE, Engine, Snapshot
from upgrade.runner import Runner, UpgradeError
from upgrade.store import Phase

HARM = """
run("CREATE TABLE made_by_upgrade (id INTEGER PRIMARY KEY)")
run("DELETE FROM saves")
run("ALTER TABLE users ADD COLUMN extra INTEGER")
run("UPDATE alembic_version SET version_num = '0057_multi_notes'")
files.move_all([(folder / "old" / "a.sav", folder / "new" / "a.sav")])
files.remove(folder / "covers", folder)
config.write_text("changed: true")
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
    assert runner.store.read_state().phase == Phase.IDLE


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
    assert len(held.store.backups()) == 2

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
    "before files go back": ("runner", "_restore_config", False),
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
    runner = make_runner(HARM)
    patch = mocker.patch.object(runner, "undo", side_effect=PowerCutError)
    with pytest.raises(PowerCutError):
        runner.upgrade()
    mocker.stop(patch)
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
    for _ in range(2):
        with pytest.raises(UpgradeError):
            make_runner("raise ValueError('no')", retry=True).upgrade()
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
    state.unlink() if content is None else state.write_text(content)

    with pytest.raises(UpgradeError):
        make_runner("raise ValueError('no')").upgrade()
    _assert_untouched(engine, before, assets, config_file)


def test_a_state_file_with_unknown_fields_is_still_read(make_runner):
    runner = make_runner(TO_HEAD)
    runner.upgrade()
    state = runner.store.root / "state.json"
    state.write_text(state.read_text().replace("{", '{"added_later": 1,', 1))
    assert runner.store.read_state().running_version == "9.9.9"
