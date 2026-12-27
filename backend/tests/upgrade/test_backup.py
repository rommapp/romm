import errno
import hashlib
import os
import random
import re
import shutil
import subprocess
import threading
from collections.abc import Iterator
from compression import zstd
from pathlib import Path

import pytest
import sqlalchemy as sa

from upgrade.archive import ArchiveCorruptError, BackupError, read_statements
from upgrade.engine import Engine
from upgrade.postgres import PostgresEngine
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


def _stored(store: Store, content: bytes = b"x") -> str:
    folder = store.new_folder()
    (folder / "database.sql.zst").write_bytes(content)
    sha256 = hashlib.sha256(b"x").hexdigest()
    return store.finish(folder, Backup(folder, "", [], None, "x", sha256)).id


def test_pruning_keeps_the_newest(tmp_path: Path):
    store = Store(tmp_path / "backups")
    store.prepare()
    ids = [_stored(store) for _ in range(4)]
    assert store.prune(1, set()) == 3
    assert [backup.id for backup in store.backups()] == ids[3:]


def test_pruning_spares_a_backup_that_is_still_needed(tmp_path: Path):
    store = Store(tmp_path / "backups")
    store.prepare()
    ids = [_stored(store) for _ in range(3)]
    store.prune(1, {ids[0]})
    assert [backup.id for backup in store.backups()] == [ids[0], ids[2]]


def test_pruning_never_leaves_only_damaged_backups(tmp_path: Path):
    store = Store(tmp_path / "backups")
    store.prepare()
    _stored(store)
    _stored(store, b"damaged")
    assert store.prune(1, set()) == 0


def test_what_another_app_built_on_our_tables_survives(engine: Engine, tmp_path: Path):
    postgres = engine.engine.dialect.name == "postgresql"
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)
    statements = [
        "CREATE TABLE their_notes (id INTEGER PRIMARY KEY, rom_id INTEGER, "
        "CONSTRAINT their_key FOREIGN KEY (rom_id) REFERENCES roms (id))",
        "INSERT INTO their_notes VALUES (1, 1)",
        "CREATE VIEW their_view AS SELECT name FROM roms",
    ]
    if postgres:
        statements += [
            "CREATE FUNCTION all_users() RETURNS SETOF users LANGUAGE sql "
            "AS 'SELECT * FROM users'",
            "CREATE TABLE their_ids (id INTEGER GENERATED ALWAYS AS IDENTITY, r role)",
            "INSERT INTO their_ids (r) VALUES ('ADMIN')",
            "CREATE TABLE parts (id INTEGER GENERATED ALWAYS AS IDENTITY) "
            "PARTITION BY RANGE (id)",
            "CREATE TABLE part PARTITION OF parts FOR VALUES FROM (0) TO (9)",
            "INSERT INTO parts DEFAULT VALUES",
        ]
    with engine.engine.begin() as conn:
        for statement in statements:
            conn.execute(sa.text(statement))
        conn.execute(sa.text("UPDATE roms SET name = 'changed'"))

    engine.restore(path, snapshot)

    assert snapshot.differences(engine.snapshot(frozenset(snapshot.tables))) == []
    counts = {"their_view": 5, "their_notes": 1}
    counts |= {"all_users()": 2, "their_ids": 1, "parts": 1} if postgres else {}
    for name, count in counts.items():
        assert engine.scalar(f"SELECT COUNT(*) FROM {name}") == count
    assert sa.inspect(engine.engine).get_foreign_keys("their_notes")


@pytest.fixture
def reader(engine: Engine) -> Iterator[str]:
    """Another app's database user, with a schema of its own."""
    if engine.engine.dialect.name != "postgresql":
        pytest.skip("Other databases keep these when a table is dropped")
    name = f"reader_{os.getpid()}"
    with engine.engine.begin() as conn:
        conn.execute(sa.text(f"CREATE ROLE {name}"))
        conn.execute(sa.text(f"CREATE SCHEMA stats AUTHORIZATION {name}"))
        conn.execute(sa.text(f"GRANT SELECT ON roms TO {name}"))
    yield name
    with engine.engine.begin() as conn:
        conn.execute(sa.text("DROP SCHEMA stats CASCADE"))
        conn.execute(sa.text(f"DROP OWNED BY {name}"))
        conn.execute(sa.text(f"DROP ROLE {name}"))


def test_another_schemas_views_and_rights_survive(
    engine: Engine, reader: str, tmp_path: Path
):
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)
    with engine.engine.begin() as conn:
        for statement in (
            "CREATE VIEW stats.names WITH (security_barrier=true) AS SELECT name FROM roms",
            "CREATE MATERIALIZED VIEW stats.top AS SELECT name FROM stats.names",
            "CREATE INDEX top_names ON stats.top (name)",
            f"ALTER VIEW stats.names OWNER TO {reader}",
            "GRANT SELECT ON stats.names TO PUBLIC",
            "CREATE FUNCTION stats.everyone() RETURNS SETOF users LANGUAGE sql "
            "AS 'SELECT * FROM public.users'",
        ):
            conn.execute(sa.text(statement))
    looks = (
        "SELECT string_agg(concat(relname, relowner, relacl, reloptions), ' ' "
        "ORDER BY relname) FROM pg_class WHERE relnamespace = 'stats'::regnamespace"
    )
    before = engine.scalar(looks)
    assert engine.cannot_put_back() == []

    engine.restore(path, snapshot)

    assert engine.scalar(looks) == before
    assert engine.scalar("SELECT COUNT(*) FROM stats.top") == 5
    assert engine.scalar("SELECT COUNT(*) FROM stats.everyone()") == 2
    assert engine.scalar(f"SELECT has_table_privilege('{reader}', 'roms', 'SELECT')")


def test_what_romm_may_not_make_again_is_named(
    engine: Engine, reader: str, mocker, tmp_path: Path
):
    with engine.engine.begin() as conn:
        conn.execute(sa.text("CREATE VIEW stats.names AS SELECT name FROM roms"))
        conn.execute(sa.text("GRANT CREATE ON SCHEMA public TO PUBLIC"))
    real = PostgresEngine._reader

    def as_somebody_else(self: PostgresEngine) -> sa.Connection:
        conn = real(self)
        self._run(conn, f"SET ROLE {reader}")
        return conn

    mocker.patch.object(PostgresEngine, "_reader", as_somebody_else)
    assert engine.cannot_put_back() == ["view stats.names"]


def test_a_backup_disk_that_fills_up_halfway_a_table_is_an_error(
    engine: Engine, mocker, tmp_path: Path
):
    """And not a wait for a connection that is still busy with that table."""
    with engine.engine.begin() as conn:
        for number in range(10, 2_000):
            conn.execute(
                sa.text("INSERT INTO users (name) VALUES (:name)"),
                {"name": f"{number}" * 40},
            )
    real, written = zstd.ZstdFile.write, 0

    def write(self: zstd.ZstdFile, data: bytes) -> int:
        nonlocal written
        written += len(data)
        if written > 20_000:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, data)

    mocker.patch.object(zstd.ZstdFile, "write", write)
    failed: list[BaseException] = []

    def dump() -> None:
        try:
            engine.dump(tmp_path / "database.sql.zst")
        except OSError as exc:
            failed.append(exc)

    thread = threading.Thread(target=dump, daemon=True)
    thread.start()
    thread.join(30)
    assert not thread.is_alive()
    assert failed


@pytest.mark.parametrize(
    ("good", "refused"),
    [
        # As from a server with collations this one does not have.
        (rb"COLLATE=\w+", b"COLLATE=utf8mb4_from_later"),
        (rb"(INSERT INTO `users` .*?VALUES \()", rb"\1'unended, "),
    ],
    ids=["table", "row"],
)
def test_a_backup_the_server_cannot_take_back_drops_nothing(
    engine: Engine, tmp_path: Path, good: bytes, refused: bytes
):
    if engine.engine.dialect.name == "postgresql":
        pytest.skip("PostgreSQL rolls back instead")
    before = _everything(engine.engine)
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)
    engine.prove(path)
    script, count = re.subn(good, refused, zstd.decompress(path.read_bytes()))
    assert count
    path.write_bytes(zstd.compress(script))
    with pytest.raises(BackupError, match="can't take the backup back"):
        engine.prove(path)
    with pytest.raises(
        BackupError, match="can't take the backup back.*free some space"
    ):
        engine.restore(path, snapshot)
    assert _everything(engine.engine) == before


def test_a_trigger_with_quotes_comes_back(engine: Engine, tmp_path: Path):
    if engine.engine.dialect.name == "postgresql":
        pytest.skip("MariaDB and MySQL only")
    trigger = (
        "CREATE TRIGGER romm_quotes BEFORE INSERT ON users FOR EACH ROW "
        "SET @seen = CONCAT(NEW.name, 'it''s ', 'who?')"
    )
    with engine.engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(trigger)
        cursor.close()
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)
    engine.prove(path)
    engine.restore(path, snapshot)
    assert snapshot.differences(engine.snapshot()) == []


def test_quotes_and_question_marks_come_back(engine: Engine, tmp_path: Path):
    """MariaDB's driver reads some of these as placeholders."""
    pieces = ["'", '"', "\\", "?", "%s", "%(a)s", "#", "-- ", "/*", "`", "\n", ";", "é"]
    chance = random.Random(1)  # nosec B311
    names = ["Who's there?", "\\'?", "?'"]
    names += ["".join(chance.choices(pieces, k=6)) for _ in range(300)]
    with engine.engine.begin() as conn:
        conn.execute(
            sa.text("INSERT INTO users (name) VALUES (:name)"),
            [{"name": name} for name in names],
        )
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)
    engine.restore(path, snapshot)
    assert snapshot.differences(engine.snapshot()) == []
    with engine.engine.connect() as conn:
        found = conn.scalars(sa.text("SELECT name FROM users ORDER BY id")).all()
    assert found[-len(names) :] == names


def test_the_default_charset_comes_back(engine: Engine, tmp_path: Path):
    if engine.engine.dialect.name == "postgresql":
        pytest.skip("MariaDB and MySQL only")
    current = "SELECT @@collation_database"
    before = engine.scalar(current)
    try:
        with engine.engine.begin() as conn:
            conn.execute(sa.text("ALTER DATABASE CHARACTER SET latin1"))
        old = engine.scalar(current)
        path = tmp_path / "database.sql.zst"
        snapshot = engine.dump(path)
        with engine.engine.begin() as conn:
            conn.execute(sa.text("ALTER DATABASE CHARACTER SET utf8mb4"))
        assert snapshot.ddl_differences(engine.snapshot())
        engine.restore(path, snapshot)
        assert engine.scalar(current) == old
    finally:
        charset = str(before).partition("_")[0]
        with engine.engine.begin() as conn:
            conn.execute(
                sa.text(f"ALTER DATABASE CHARACTER SET {charset} COLLATE {before}")
            )


def test_bit_columns_come_back(engine: Engine, tmp_path: Path):
    if engine.engine.dialect.name == "postgresql":
        pytest.skip("MariaDB and MySQL only")
    with engine.engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE odd (id INTEGER PRIMARY KEY, b BIT(64))"))
        conn.execute(
            sa.text("INSERT INTO odd VALUES (1, b'101'), (2, NULL), (3, ~0), (4, 0)")
        )
    path = tmp_path / "database.sql.zst"
    snapshot = engine.dump(path)
    engine.restore(path, snapshot)
    assert snapshot.differences(engine.snapshot()) == []
    assert engine.scalar("SELECT COUNT(*) FROM odd WHERE b = 5") == 1
    assert engine.scalar("SELECT COUNT(*) FROM odd WHERE b = ~0") == 1


def test_an_undo_removes_an_extension_the_upgrade_added(engine: Engine, tmp_path: Path):
    if engine.engine.dialect.name != "postgresql":
        pytest.skip("Only PostgreSQL has extensions")
    path = tmp_path / "database.sql.zst"
    before = engine.dump(path)
    with engine.engine.begin() as conn:
        conn.execute(sa.text("CREATE EXTENSION pg_trgm"))
        conn.execute(sa.text("CREATE INDEX trgm ON roms USING gin (name gin_trgm_ops)"))
    engine.restore(path, before)
    assert before.ddl_differences(engine.snapshot()) == []


def test_every_table_a_revision_makes_is_known_to_the_undo():
    versions = Path(__file__).parents[2] / "alembic" / "versions"
    made = set()
    for revision in versions.glob("*.py"):
        made |= set(re.findall(r'create_table\(\s*"(\w+)"', revision.read_text()))
    assert made
    assert made <= own_tables()
