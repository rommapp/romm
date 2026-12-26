import re
import shutil
import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa

from upgrade.archive import ArchiveCorruptError, read_statements
from upgrade.engine import Engine
from upgrade.store import Backup, Store
from upgrade.tables import own_tables


def _everything(engine: sa.Engine) -> dict[str, list[tuple[object, ...]]]:
    """All rows as the driver reads them, which shares no code with the backup."""
    tables = (
        "alembic_version",
        "users",
        "roms",
        "saves",
        "rom_names",
        "a_view_on_a_view",
    )
    with engine.connect() as conn:
        return {
            table: sorted(
                (tuple(row) for row in conn.execute(sa.text(f"SELECT * FROM {table}"))),
                key=repr,
            )
            for table in tables
        }


def test_a_restore_brings_back_every_value_and_definition(
    engine: Engine, tmp_path: Path
):
    before = _everything(engine.engine)
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)

    with engine.engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM saves"))
        conn.execute(sa.text("UPDATE roms SET name = 'changed'"))
        conn.execute(sa.text("ALTER TABLE users ADD COLUMN extra INTEGER"))
        conn.execute(sa.text("CREATE TABLE made_by_upgrade (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("DROP VIEW a_view_on_a_view"))
    engine.restore(path, snapshot)

    after = engine.snapshot()
    assert _everything(engine.engine) == before
    assert snapshot.differences(after) == []
    assert snapshot.ddl_differences(after) == []
    assert not sa.inspect(engine.engine).has_table("made_by_upgrade")


def test_new_rows_after_a_restore_continue_the_ids(engine: Engine, tmp_path: Path):
    path = tmp_path / "database.sql.zst"
    engine.restore(path, engine.dump(path))

    with engine.engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO saves (rom_id, path) VALUES (1, 'x')"))
        newest = conn.execute(
            sa.text("SELECT id, path FROM saves ORDER BY id DESC LIMIT 1")
        ).one()
    # InnoDB may have set ids aside, and the counter comes back with them skipped.
    assert newest.id > 5
    assert newest.path == "x;touched"


def test_a_restore_cut_short_can_be_run_again(engine: Engine, tmp_path: Path, mocker):
    before = _everything(engine.engine)
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)
    real = type(engine)._run  # type: ignore[attr-defined]
    calls = 0

    def dies_midway(conn: sa.Connection, sql: str) -> None:
        nonlocal calls
        calls += 1
        if calls > 25:
            raise ConnectionError("the server went away")
        real(conn, sql)

    mocker.patch.object(type(engine), "_run", staticmethod(dies_midway))
    with pytest.raises(ConnectionError):
        engine.restore(path, snapshot)
    mocker.stopall()

    engine.restore(path, snapshot)
    assert _everything(engine.engine) == before


def test_another_apps_table_keeps_what_it_wrote_since(engine: Engine, tmp_path: Path):
    if engine.engine.dialect.name == "postgresql":
        pytest.skip("PostgreSQL rolls back instead, and restores all tables as one")
    with engine.engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE theirs (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("INSERT INTO theirs VALUES (1)"))
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)
    with engine.engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO theirs VALUES (2)"))
        conn.execute(sa.text("CREATE TABLE theirs_too (id INTEGER PRIMARY KEY)"))

    engine.restore(path, snapshot)

    with engine.engine.connect() as conn:
        assert conn.scalar(sa.text("SELECT COUNT(*) FROM theirs")) == 2
        assert sa.inspect(conn).has_table("theirs_too")


def test_a_shortened_backup_is_never_read_as_complete(engine: Engine, tmp_path: Path):
    path = tmp_path / "database.sql.zst"
    engine.dump(path)
    path.write_bytes(path.read_bytes()[:-30])
    with pytest.raises((ArchiveCorruptError, EOFError)):
        list(read_statements(path, (";",)))


def test_the_backup_file_is_private(engine: Engine, tmp_path: Path):
    path = tmp_path / "database.sql.zst"
    engine.dump(path)
    assert path.stat().st_mode & 0o077 == 0


def test_the_script_also_loads_with_the_servers_own_client(
    engine: Engine, database: sa.Engine, tmp_path: Path
):
    """Someone without RomM at hand can still use the backup."""
    from compression import zstd

    postgres = database.dialect.name == "postgresql"
    if not shutil.which("psql" if postgres else "mysql"):
        pytest.skip("The server's command-line client is not installed")
    before = _everything(database)
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)
    with database.begin() as conn:
        for name in ("a_view_on_a_view", "rom_names"):
            conn.execute(sa.text(f"DROP VIEW {name}"))
        for name in ("saves", "roms", "users", "alembic_version"):
            conn.execute(sa.text(f"DROP TABLE {name}"))
        if postgres:
            conn.execute(sa.text("DROP FUNCTION touch()"))
            conn.execute(sa.text("DROP TYPE role"))

    url = database.url
    host = ["-h", str(url.host)]
    command = (
        ["psql", *host, "-p", str(url.port), "-U", str(url.username)]
        + ["-v", "ON_ERROR_STOP=1", "-q", str(url.database)]
        if postgres
        else ["mysql", *host, "-P", str(url.port), "--protocol=tcp"]
        + [f"-u{url.username}", "--binary-mode", str(url.database)]
    )
    done = subprocess.run(
        command,
        input=zstd.decompress(path.read_bytes()),
        env={"PGPASSWORD": str(url.password), "MYSQL_PWD": str(url.password)},
        capture_output=True,
    )
    assert done.returncode == 0, done.stderr
    assert _everything(database) == before
    assert snapshot.differences(engine.snapshot()) == []


def test_pruning_keeps_the_newest_and_the_protected(engine: Engine, tmp_path: Path):
    store = Store(tmp_path / "backups")
    store.prepare()
    ids = []
    for _ in range(4):
        folder = store.new_folder()
        (folder / "database.sql.zst").write_bytes(b"x")
        ids.append(store.finish(folder, Backup(folder, "", [], None, "x", "x")).id)

    store.prune(1, {ids[0]})

    assert [backup.id for backup in store.backups()] == [ids[0], ids[3]]


def test_every_table_a_revision_makes_is_known_to_the_undo():
    versions = Path(__file__).parents[2] / "alembic" / "versions"
    made = set()
    for revision in versions.glob("*.py"):
        made |= set(re.findall(r'create_table\(\s*"(\w+)"', revision.read_text()))
    assert made
    assert made <= own_tables()
