import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import mysqldb
from sqlalchemy.exc import DBAPIError
from tests.sql_dialects import MARIADB_DIALECT, POSTGRESQL_DIALECT

from handler.database.base_handler import (
    SORT_DATA_LIMIT_BYTES,
    bound_statement,
    raise_sort_data_limit,
    read_committed,
    statement_timeout,
    sync_engine,
    sync_session,
    truncate_fractional_seconds,
)
from utils.database import is_mysql_server, is_statement_timeout


class _Cursor:
    def __init__(self, log_bin: int, binlog_format: str) -> None:
        self.row = (log_bin, binlog_format)
        self.executed: list[str] = []

    def execute(self, statement: str) -> None:
        self.executed.append(statement)

    def fetchone(self) -> tuple[int, str]:
        return self.row

    def close(self) -> None: ...


class _Connection:
    def __init__(self, cursor: _Cursor) -> None:
        self._cursor = cursor
        self.committed = False

    def cursor(self) -> _Cursor:
        return self._cursor

    def commit(self) -> None:
        self.committed = True


@pytest.mark.skipif(
    sync_engine.dialect.name not in ("mariadb", "mysql"),
    reason="PostgreSQL runs at READ COMMITTED by default",
)
def test_sessions_run_at_read_committed():
    with sync_engine.connect() as conn:
        assert conn.get_isolation_level() == "READ COMMITTED"


@pytest.mark.skipif(
    sync_engine.dialect.name != "mariadb",
    reason="only MariaDB sorts by row id when the sort key is long",
)
def test_mariadb_sessions_keep_sort_values_with_the_rows():
    with sync_engine.connect() as conn:
        value = conn.execute(sa.text("SELECT @@max_length_for_sort_data")).scalar()

    assert value == SORT_DATA_LIMIT_BYTES


def test_raise_sort_data_limit_sets_the_session_variable(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(sync_engine.dialect, "is_mariadb", True, raising=False)
    cursor = _Cursor(0, "ROW")
    connection = _Connection(cursor)

    raise_sort_data_limit(connection, None)

    assert cursor.executed == [
        f"SET SESSION max_length_for_sort_data = {SORT_DATA_LIMIT_BYTES}"
    ]


def test_raise_sort_data_limit_skips_a_mysql_server(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sync_engine.dialect, "is_mariadb", False, raising=False)
    cursor = _Cursor(0, "ROW")

    raise_sort_data_limit(_Connection(cursor), None)

    assert cursor.executed == []


def test_mysql_server_sessions_truncate_fractional_seconds():
    with sync_engine.connect() as conn:
        if not is_mysql_server(conn.dialect):
            pytest.skip("only MySQL Server rounds fractional seconds")
        sql_mode = conn.execute(sa.text("SELECT @@sql_mode")).scalar_one()

    assert "TIME_TRUNCATE_FRACTIONAL" in sql_mode.split(",")


@pytest.mark.parametrize(
    ("is_mariadb", "expected"),
    [
        (
            False,
            ["SET SESSION sql_mode = CONCAT(@@sql_mode, ',TIME_TRUNCATE_FRACTIONAL')"],
        ),
        (True, []),
    ],
)
def test_truncate_fractional_seconds_only_on_mysql_server(
    monkeypatch: pytest.MonkeyPatch, is_mariadb: bool, expected: list[str]
):
    monkeypatch.setattr(sync_engine.dialect, "name", "mysql")
    monkeypatch.setattr(sync_engine.dialect, "is_mariadb", is_mariadb, raising=False)
    cursor = _Cursor(0, "ROW")

    truncate_fractional_seconds(_Connection(cursor), None)

    assert cursor.executed == expected


@pytest.mark.parametrize(
    ("log_bin", "binlog_format", "sets_it"),
    [
        (0, "STATEMENT", True),
        (1, "ROW", True),
        (1, "MIXED", True),
        (1, "STATEMENT", False),
    ],
)
def test_read_committed_unless_statement_binlog(
    log_bin: int, binlog_format: str, sets_it: bool
):
    cursor = _Cursor(log_bin, binlog_format)
    connection = _Connection(cursor)

    read_committed(connection, None)

    set_isolation = "SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED"
    assert (set_isolation in cursor.executed) is sets_it
    assert connection.committed


@pytest.mark.parametrize(
    ("dialect", "statement", "setup"),
    [
        (
            MARIADB_DIALECT,
            "SET STATEMENT max_statement_time=1.5 FOR SELECT roms.id FROM roms",
            None,
        ),
        (
            mysqldb.dialect(),
            "SELECT /*+ MAX_EXECUTION_TIME(1500) */ roms.id FROM roms",
            None,
        ),
        (
            POSTGRESQL_DIALECT,
            "SELECT roms.id FROM roms",
            "SET LOCAL statement_timeout = 1500",
        ),
    ],
)
def test_bound_statement_spells_each_engines_time_limit(
    dialect: sa.Dialect, statement: str, setup: str | None
):
    assert bound_statement(dialect, "SELECT roms.id FROM roms", 1.5) == (
        statement,
        setup,
    )


# Seconds of work on each engine. MySQL lets SLEEP() run out its limit without
# an error, so it reads a table instead.
SLOW_SELECT = {
    "postgresql": "SELECT pg_sleep(2)",
    "mysql": (
        "SELECT COUNT(*) FROM information_schema.collations a, "
        "information_schema.collations b, information_schema.collations c"
    ),
    "sqlite": (
        "SELECT COUNT(*) FROM (WITH RECURSIVE n(i) AS "
        "(SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 50000000) SELECT i FROM n)"
    ),
}
QUICK_SELECT = {
    "postgresql": "SELECT pg_sleep(0.4)",
    "mysql": "SELECT SLEEP(0.4)",
    "sqlite": SLOW_SELECT["sqlite"].replace("50000000", "2000000"),
}


def _for_engine(statements: dict[str, str]) -> str:
    return statements.get(sync_engine.dialect.name, statements["mysql"])


def test_a_select_past_its_time_limit_is_stopped():
    with pytest.raises(DBAPIError) as raised:
        with sync_session.begin() as session, statement_timeout(0.2):
            session.execute(sa.text(_for_engine(SLOW_SELECT))).all()

    assert is_statement_timeout(raised.value)


def test_statements_outside_the_block_have_no_time_limit():
    with statement_timeout(0.2):
        pass

    with sync_session.begin() as session:
        session.execute(sa.text(_for_engine(QUICK_SELECT))).all()
