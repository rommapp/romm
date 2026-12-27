import re
import sqlite3
import time
import warnings
from collections.abc import Callable
from itertools import batched
from operator import and_, or_
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.sqlite.base import SQLiteCompiler, SQLiteTypeCompiler
from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite
from sqlalchemy.engine.interfaces import ReflectedColumn, ReflectedIndex

DRIVER_NAME = "sqlite+romm"
BUSY_TIMEOUT_MS = 15_000
MAX_FLAT_CONDITIONS = 100
PROGRESS_CHECK_INSTRUCTIONS = 10_000
NOW_SQL = "strftime('%Y-%m-%d %H:%M:%f000', 'now')"

SCHEMA_CHANGE = re.compile(r"\s*(CREATE|DROP|ALTER)\b", re.IGNORECASE)
GENERATED_AS = re.compile(
    r"GENERATED\s+ALWAYS\s+AS\s*\((.*)\)\s*(?:STORED|VIRTUAL)?\b.*$",
    re.IGNORECASE | re.DOTALL,
)

CONNECTION_PRAGMAS = (
    "PRAGMA journal_mode = WAL",
    "PRAGMA synchronous = FULL",
    "PRAGMA foreign_keys = ON",
    "PRAGMA recursive_triggers = OFF",
    f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}",
    "PRAGMA temp_store = MEMORY",
)


def table_definitions(create_table: str) -> list[str]:
    """Split a CREATE TABLE into its column and constraint definitions."""
    body = create_table[create_table.index("(") + 1 : create_table.rindex(")")]
    parts, depth, quote, start = [], 0, "", 0
    for position, char in enumerate(body):
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        else:
            depth += (char == "(") - (char == ")")
            if char == "," and depth == 0:
                parts.append(body[start:position].strip())
                start = position + 1
    return [*parts, body[start:].strip()]


def begin_write(dbapi_connection: Any) -> None:
    if not dbapi_connection.in_transaction:
        dbapi_connection.execute("BEGIN IMMEDIATE")


def limit_statement(dbapi_connection: Any, seconds: float | None) -> None:
    if seconds is None:
        dbapi_connection.set_progress_handler(None, 0)
        return
    deadline = time.monotonic() + seconds
    dbapi_connection.set_progress_handler(
        lambda: time.monotonic() > deadline, PROGRESS_CHECK_INSTRUCTIONS
    )


def is_interrupted(exc: BaseException) -> bool:
    return getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT


class RommSQLiteCompiler(SQLiteCompiler):
    def visit_now_func(self, fn: Any, **kw: Any) -> str:
        return NOW_SQL

    def visit_expression_clauselist(self, clauselist: Any, **kw: Any) -> str:
        clauses = clauselist.clauses
        if clauselist.operator not in (and_, or_) or len(clauses) < MAX_FLAT_CONDITIONS:
            flat: str = super().visit_expression_clauselist(clauselist, **kw)  # type: ignore[no-untyped-call]
            return flat
        separator = f" {clauselist.operator.__name__.strip('_').upper()} "
        return separator.join(
            f"({separator.join(clause._compiler_dispatch(self, **kw) for clause in chunk)})"
            for chunk in batched(clauses, MAX_FLAT_CONDITIONS, strict=False)
        )

    def visit_select_statement_grouping(self, grouping: Any, **kw: Any) -> str:
        select = grouping.element._compiler_dispatch(self, **kw)
        return f"SELECT * FROM ({select})"  # nosec B608 - compiled by SQLAlchemy


class RommSQLiteTypeCompiler(SQLiteTypeCompiler):
    def visit_BIGINT(self, type_: sa.BigInteger, **kw: Any) -> str:
        return "INTEGER"


class RommSQLiteDialect(SQLiteDialect_pysqlite):
    driver = "romm"
    supports_statement_cache = True
    statement_compiler = RommSQLiteCompiler
    type_compiler_cls = RommSQLiteTypeCompiler

    def on_connect(self) -> Callable[[Any], None]:
        inherited = super().on_connect()

        def configure(dbapi_connection: Any) -> None:
            inherited(dbapi_connection)
            for pragma in CONNECTION_PRAGMAS:
                dbapi_connection.execute(pragma)
            dbapi_connection.isolation_level = "IMMEDIATE"

        return configure

    def do_execute(
        self, cursor: Any, statement: Any, parameters: Any, context: Any = None
    ) -> None:
        compiled = getattr(context, "compiled", None)
        statement_object = getattr(compiled, "statement", None)
        locks_rows = getattr(statement_object, "_for_update_arg", None) is not None
        # The driver only opens a transaction for INSERT, UPDATE and DELETE.
        if locks_rows or SCHEMA_CHANGE.match(statement):
            begin_write(cursor.connection)
        super().do_execute(cursor, statement, parameters, context)  # type: ignore[no-untyped-call]

    def get_columns(
        self,
        connection: sa.Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> list[ReflectedColumn]:
        columns: list[ReflectedColumn] = super().get_columns(  # type: ignore[no-untyped-call]
            connection, table_name, schema, **kw
        )
        if any("computed" in column for column in columns):
            # SQLAlchemy reads an expression up to the end of the whole table.
            create_table = self._get_table_sql(connection, table_name, schema, **kw)  # type: ignore[no-untyped-call]
            expressions = {
                definition.split()[0].strip('"'): match[1]
                for definition in table_definitions(create_table)
                if (match := GENERATED_AS.search(definition))
            }
            for column in columns:
                if "computed" in column:
                    column["computed"]["sqltext"] = expressions[column["name"]]
        return columns

    def get_indexes(
        self,
        connection: sa.Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> list[ReflectedIndex]:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", "Skipped unsupported reflection")
            indexes: list[ReflectedIndex] = super().get_indexes(  # type: ignore[no-untyped-call]
                connection, table_name, schema, **kw
            )
        return indexes

    def do_savepoint(self, connection: sa.Connection, name: str) -> None:
        begin_write(connection.connection.driver_connection)
        super().do_savepoint(connection, name)  # type: ignore[no-untyped-call]
