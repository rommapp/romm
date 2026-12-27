import ast

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import mysqldb
from sqlalchemy.exc import DBAPIError
from tests.app_sources import BACKEND_ROOT
from tests.sql_dialects import MARIADB_DIALECT, POSTGRESQL_DIALECT

from exceptions.database_exceptions import UnstorableValueError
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
from utils.database import is_mysql_server, is_postgresql, is_statement_timeout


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
}


def test_a_select_past_its_time_limit_is_stopped():
    slow = SLOW_SELECT["postgresql" if is_postgresql(sync_engine) else "mysql"]

    with pytest.raises(DBAPIError) as raised:
        with sync_session.begin() as session, statement_timeout(0.2):
            session.execute(sa.text(slow)).all()

    assert is_statement_timeout(raised.value)


def test_statements_outside_the_block_have_no_time_limit():
    with statement_timeout(0.2):
        pass

    with sync_session.begin() as session:
        sleep = "pg_sleep(0.4)" if is_postgresql(sync_engine) else "SLEEP(0.4)"
        session.execute(sa.text(f"SELECT {sleep}")).all()


@pytest.mark.parametrize("value", ["\ud800", float("inf"), float("nan")])
@pytest.mark.parametrize("bulk", [False, True])
def test_a_value_no_driver_can_send_is_refused_before_a_cursor_opens(
    mocker, value: object, bulk: bool
) -> None:
    ctx_cls = sync_engine.dialect.execution_ctx_cls
    opened = mocker.spy(ctx_cls, "create_default_cursor")
    column: sa.ColumnClause[object] = sa.column("a")

    with sync_engine.connect() as conn:
        opened.reset_mock()
        with pytest.raises(UnstorableValueError):
            if bulk:
                conn.execute(sa.text("SELECT :a"), [{"a": 1}, {"a": value}])
            else:
                # An ORM-style value, bound inside the statement.
                conn.execute(sa.select(sa.literal(1)).where(column == value))
        assert opened.call_count == 0

        assert conn.execute(sa.text("SELECT 1")).scalar() == 1


def test_a_value_inside_a_list_or_json_is_refused() -> None:
    column: sa.ColumnClause[object] = sa.column("a")
    json_value = sa.literal({"theme": ["\ud800"]}, sa.JSON)

    with sync_engine.connect() as conn:
        with pytest.raises(UnstorableValueError):
            conn.execute(sa.select(1).where(column.in_(["ok", "\ud800"])))
        with pytest.raises(UnstorableValueError):
            conn.execute(sa.select(json_value))


def test_a_database_error_leaves_the_values_out():
    with pytest.raises(DBAPIError) as failed, sync_engine.connect() as connection:
        connection.execute(sa.text("SELECT :value FROM no_such_table"), {"value": "pw"})

    assert "no_such_table" in str(failed.value)
    assert "'pw'" not in str(failed.value)


def test_every_engine_leaves_the_values_out_of_its_errors():
    sources = [
        path
        for path in BACKEND_ROOT.rglob("*.py")
        if path.relative_to(BACKEND_ROOT).parts[0] != "tests"
    ]
    engines = [
        (path.name, {keyword.arg for keyword in node.keywords})
        for path in sources
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "create_engine"
    ]

    assert engines
    assert [name for name, options in engines if "hide_parameters" not in options] == []
