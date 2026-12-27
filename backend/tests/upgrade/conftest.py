"""A database of its own for each test, since these drop and rebuild whole schemas."""

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa

from upgrade.engine import Engine
from upgrade.mysql import MySQLEngine
from upgrade.postgres import PostgresEngine
from upgrade.runner import Runner, Settings
from upgrade.store import Store
from utils.database import get_db_url

OWN_TABLES = frozenset(
    {"users", "roms", "saves", "odd", "made_by_upgrade"}
    | {"rom_names", "a_view_on_a_view"}
)
JSON_TYPES = {"postgresql": "JSONB"}
VIEW = "CREATE VIEW rom_names AS SELECT id, name FROM roms"


@pytest.fixture(autouse=True)
def clear_database() -> None:
    """Replaces the suite-wide cleanup, as nothing here touches the shared database."""


@pytest.fixture
def database() -> Iterator[sa.Engine]:
    url = get_db_url()
    name = f"{url.database}_upgrade"
    server = sa.create_engine(url, isolation_level="AUTOCOMMIT", poolclass=sa.NullPool)
    quoted = server.dialect.identifier_preparer.quote(name)
    force = " WITH (FORCE)" if server.dialect.name == "postgresql" else ""
    with server.connect() as conn:
        conn.execute(sa.text(f"DROP DATABASE IF EXISTS {quoted}{force}"))
        conn.execute(sa.text(f"CREATE DATABASE {quoted}"))
    engine = sa.create_engine(url.set(database=name), poolclass=sa.NullPool)
    yield engine
    with server.connect() as conn:
        conn.execute(sa.text(f"DROP DATABASE IF EXISTS {quoted}{force}"))


@pytest.fixture
def library(database: sa.Engine) -> sa.Engine:
    """A small library with the parts of a schema that are hard to copy."""
    postgres = database.dialect.name == "postgresql"
    serial = "SERIAL" if postgres else "INTEGER AUTO_INCREMENT"
    json_type = "JSONB" if postgres else "JSON"
    blob = "BYTEA" if postgres else "LONGBLOB"
    double = "DOUBLE PRECISION" if postgres else "DOUBLE"
    enum = "role" if postgres else "ENUM('ADMIN', 'it''s; odd')"
    statements = [
        "CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)",
        "INSERT INTO alembic_version VALUES ('0056_gamelist_xml')",
        *(["CREATE TYPE role AS ENUM ('ADMIN', 'it''s; odd')"] if postgres else []),
        f"CREATE TABLE users (id {serial} PRIMARY KEY, name VARCHAR(255) NOT NULL "
        f"UNIQUE, role {enum}, last_active TIMESTAMP NULL)",
        f"CREATE TABLE roms (id {serial} PRIMARY KEY, name VARCHAR(400), "
        f"meta {json_type}, size FLOAT, ratio {double}, data {blob}, "
        "price DECIMAL(20, 6), seen TIMESTAMP NULL, day DATE, flag BOOLEAN, "
        "name_length INTEGER GENERATED ALWAYS AS (LENGTH(name)) STORED)",
        "CREATE INDEX idx_roms_name ON roms (name)",
        f"CREATE TABLE saves (id {serial} PRIMARY KEY, rom_id INTEGER NOT NULL, "
        "path VARCHAR(200), updated_at TIMESTAMP DEFAULT '2024-01-01 00:00:00', "
        "FOREIGN KEY (rom_id) REFERENCES roms (id) ON DELETE CASCADE)",
        VIEW,
        "CREATE VIEW a_view_on_a_view AS SELECT name FROM rom_names",
    ]
    if postgres:
        statements += [
            "CREATE FUNCTION touch() RETURNS trigger AS $$ BEGIN "
            "NEW.path := NEW.path || ';touched'; RETURN NEW; END $$ LANGUAGE plpgsql",
            "CREATE TRIGGER saves_touch BEFORE INSERT ON saves "
            "FOR EACH ROW EXECUTE FUNCTION touch()",
        ]
    else:
        statements.append(
            "CREATE TRIGGER saves_touch BEFORE INSERT ON saves FOR EACH ROW "
            "BEGIN\n  SET NEW.path = CONCAT(NEW.path, ';touched');\nEND"
        )
    rows: list[dict[str, object]] = [
        {"n": None, "m": None, "s": None, "d": None, "b": None},
        {"n": "", "m": "{}", "s": 0, "d": 0, "b": b""},
        {"n": "Pok\u00e9mon 100% \\n %s :x ? `q` \"d\" 'a'", "m": '["%s", "a\\nb"]'}
        | {"s": 1234567.1, "d": 0.1 + 0.2, "b": bytes(range(256))},
        {
            "n": "line\nbreak\ttab\r\n\\.\n-- romm:end\n;;",
            "m": '{"k": "\\u00e9\U0001f3ae"}',
        }
        | {"s": 3.4e38, "d": 1.7976931348623157e308, "b": b"\n\\.\n"},
        {
            "n": "\u30bc\u30eb\u30c0 \U0001f3ae " * 20,
            "m": '{"deep": {"a": [1.5, null, true]}}',
        }
        | {"s": 1e-30, "d": -5e-324, "b": b"x'"},
    ]
    with database.begin() as conn:
        if not postgres:
            conn.execute(sa.text("SET SESSION sql_mode='NO_ENGINE_SUBSTITUTION'"))
        for statement in statements:
            conn.exec_driver_sql(statement.replace("%", "%%"))
        conn.execute(
            sa.text(
                "INSERT INTO users (name, role, last_active) VALUES "
                "('admin', 'ADMIN', '2024-03-31 02:30:00'), ('b', :odd, NULL)"
            ),
            {"odd": "it's; odd"},
        )
        cast = "CAST(:m AS JSONB)" if postgres else ":m"
        for row in rows:
            conn.execute(
                sa.text(
                    "INSERT INTO roms (name, meta, size, ratio, data, price, seen, day, "
                    f"flag) VALUES (:n, {cast}, :s, :d, :b, 12345678901234.567891, "
                    "'2024-10-27 01:30:00', '1999-12-31', true)"
                ),
                row,
            )
        conn.execute(
            sa.text(
                "INSERT INTO saves (rom_id, path) SELECT id, 'users/1/a.sav' FROM roms"
            )
        )
    return database


@pytest.fixture
def engine(library: sa.Engine) -> Engine:
    kind = PostgresEngine if library.dialect.name == "postgresql" else MySQLEngine
    return kind(library, OWN_TABLES)


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "config" / "config.yml"
    path.parent.mkdir()
    path.write_text("exclude: {}\n")
    return path


type RunnerFactory = Callable[..., Runner]


@pytest.fixture
def make_runner(
    engine: Engine, tmp_path: Path, config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> RunnerFactory:
    """A runner whose migration is the Python given to it, run in its own process."""
    url = engine.engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("TEST_DB_URL", url)
    monkeypatch.setenv("TEST_FILES", str(tmp_path / "files"))
    monkeypatch.setenv("TEST_CONFIG", str(config_file))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))

    def make(migration: str, check: str = "", **options: object) -> Runner:
        settings = Settings(
            config_file=config_file,
            version="9.9.9",
            migrate_command=(sys.executable, "-c", PRELUDE + migration),
            check_command=(sys.executable, "-c", check),
            **options,  # type: ignore[arg-type]
        )
        return Runner(engine, Store(tmp_path / "backups"), settings)

    return make


PRELUDE = """
import os, signal, sys, time
from pathlib import Path
import sqlalchemy as sa
from upgrade import files
db = sa.create_engine(os.environ["TEST_DB_URL"], isolation_level="AUTOCOMMIT").connect()
run = lambda sql: db.exec_driver_sql(sql)
folder = Path(os.environ["TEST_FILES"])
config = Path(os.environ["TEST_CONFIG"])
def to_head():
    run("UPDATE alembic_version SET version_num = '%s'" % os.environ["TEST_HEAD"])
"""
