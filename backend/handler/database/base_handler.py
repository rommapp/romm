import functools
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, cast

from sqlalchemy import (
    Connection,
    CursorResult,
    Dialect,
    Engine,
    Result,
    create_engine,
    event,
)
from sqlalchemy.engine.default import DefaultExecutionContext
from sqlalchemy.engine.interfaces import DBAPICursor
from sqlalchemy.orm import sessionmaker

from config import DB_POOL_RECYCLE_SECONDS, DEV_SQL_ECHO
from exceptions.database_exceptions import UnstorableValueError
from logger.logger import log
from models import load_all_models
from utils.database import get_db_url, is_mysql_server, is_storable

# A ping on a socket the server already closed blocks the worker until TCP gives
# up, so `pool_pre_ping` alone is not enough.
sync_engine = create_engine(
    get_db_url(),
    pool_pre_ping=True,
    pool_recycle=DB_POOL_RECYCLE_SECONDS,
    echo=False,
    # Its errors are logged, and the values can hold credentials.
    hide_parameters=True,
)
sync_session = sessionmaker(bind=sync_engine, expire_on_commit=False)


class _CheckedValuesContext(DefaultExecutionContext):
    """Refuses a statement whose values the driver can't send, before it has a cursor."""

    # Raising once a cursor exists, as before_cursor_execute would, leaves it to the
    # garbage collector, and freeing it there corrupts the MariaDB connection.
    def create_cursor(self) -> DBAPICursor:
        # DDL gets its cursor before either is set, and has no values.
        rows: Any = getattr(self, "compiled_parameters", None) or getattr(
            self, "parameters", ()
        )
        for row in rows:
            values = row.values() if isinstance(row, dict) else row
            if not all(is_storable(value, self.dialect) for value in values):
                raise UnstorableValueError
        return super().create_cursor()


def check_bound_values(engine: Engine) -> None:
    """Check the values of every statement the engine runs, whoever runs it."""
    dialect = engine.dialect
    dialect.execution_ctx_cls = type(
        "CheckedValuesContext", (_CheckedValuesContext, dialect.execution_ctx_cls), {}
    )


check_bound_values(sync_engine)


@functools.cache
def _warn_statement_binlog() -> None:
    log.warning(
        "binlog_format is STATEMENT, so database sessions stay at REPEATABLE READ; "
        "concurrent writes may fail with 'Record has changed since last read'"
    )


def read_committed(dbapi_connection: Any, connection_record: Any) -> None:
    """Run the session at READ COMMITTED, unless statement binary logging forbids it."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("SELECT @@log_bin, @@binlog_format")
        log_bin, binlog_format = cursor.fetchone()
        # InnoDB refuses every write below REPEATABLE READ under STATEMENT logging.
        if log_bin and binlog_format == "STATEMENT":
            _warn_statement_binlog()
        else:
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
    finally:
        cursor.close()
    dbapi_connection.commit()


# MariaDB's 1,024-byte default makes a sort on a long key re-read each wide row by
# id afterwards. This limit keeps the selected values in the sort instead.
SORT_DATA_LIMIT_BYTES = 1024 * 1024


def raise_sort_data_limit(dbapi_connection: Any, connection_record: Any) -> None:
    """Raise MariaDB's sort data limit so a sort on a long key keeps the row values."""
    # MySQL deprecated this variable. The mysql driver can also reach a MariaDB server.
    if not getattr(sync_engine.dialect, "is_mariadb", False):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(
            f"SET SESSION max_length_for_sort_data = {SORT_DATA_LIMIT_BYTES}"
        )
    finally:
        cursor.close()


def truncate_fractional_seconds(dbapi_connection: Any, connection_record: Any) -> None:
    """Truncate fractional seconds into a DATETIME or TIMESTAMP column, as MariaDB does."""
    # MySQL Server rounds them, so a time can land a second after the one it was given.
    if not is_mysql_server(sync_engine.dialect):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(
            "SET SESSION sql_mode = CONCAT(@@sql_mode, ',TIME_TRUNCATE_FRACTIONAL')"
        )
    finally:
        cursor.close()


# MariaDB 11.6+ at REPEATABLE READ fails a write to a row the transaction read
# before another one committed to it (error 1020). PostgreSQL defaults to this.
if sync_engine.dialect.name in ("mariadb", "mysql"):
    event.listen(sync_engine, "connect", read_committed)
    event.listen(sync_engine, "connect", raise_sort_data_limit)
    event.listen(sync_engine, "connect", truncate_fractional_seconds)

_statement_timeout: ContextVar[float | None] = ContextVar(
    "statement_timeout", default=None
)


@contextmanager
def statement_timeout(seconds: float | None) -> Iterator[None]:
    """Stop each SELECT run inside the block once it runs longer than `seconds`, unless None."""
    token = _statement_timeout.set(seconds)
    try:
        yield
    finally:
        _statement_timeout.reset(token)


def bound_statement(
    dialect: Dialect, statement: str, seconds: float
) -> tuple[str, str | None]:
    """`statement` capped at `seconds`, and a SET to run before it, if the engine needs one."""
    milliseconds = int(seconds * 1000)
    if dialect.name == "postgresql":
        # Lasts until the transaction ends, which covers the statement.
        return statement, f"SET LOCAL statement_timeout = {milliseconds}"
    if getattr(dialect, "is_mariadb", False):
        return f"SET STATEMENT max_statement_time={seconds} FOR {statement}", None
    # MySQL reads the limit as an optimizer hint right after SELECT.
    end = statement.upper().index("SELECT") + len("SELECT")
    hint = f" /*+ MAX_EXECUTION_TIME({milliseconds}) */"
    return statement[:end] + hint + statement[end:], None


@event.listens_for(sync_engine, "before_cursor_execute", retval=True)
def _apply_statement_timeout(
    conn: Connection,
    cursor: Any,
    statement: str,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> tuple[str, Any]:
    seconds = _statement_timeout.get()
    if seconds is None or not statement.lstrip().upper().startswith("SELECT"):
        return statement, parameters
    statement, setup = bound_statement(conn.dialect, statement, seconds)
    if setup:
        cursor.execute(setup)
    return statement, parameters


# Disable SQLAlchemy logging as echo will print the queries
logging.getLogger("sqlalchemy.engine.Engine").handlers = [logging.NullHandler()]


if DEV_SQL_ECHO:

    @event.listens_for(sync_engine, "before_cursor_execute")
    def before_cursor_execute(
        conn: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        context._query_start_time = time.time()
        print("--------START--------")
        print(f"SQL: {statement}")
        print(f"Parameters: {parameters}")

    @event.listens_for(sync_engine, "after_cursor_execute")
    def after_cursor_execute(
        conn: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        total_time = time.time() - context._query_start_time
        print(f"Execution time: {total_time:.4f} seconds")
        print("--------END--------")


class DBBaseHandler: ...


def affected_rows(result: Result[*tuple[Any, ...]]) -> int:
    """How many rows an UPDATE or DELETE run through `Session.execute` matched."""
    # Session.execute is typed to return Result, but DML gets a CursorResult.
    return cast(CursorResult[*tuple[Any, ...]], result).rowcount


# A process may load one model, whose relationships name others by string, and
# the mappers configure only once every one of them is loaded.
load_all_models()
