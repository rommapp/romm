"""Alembic DDL for SQLite, and the schema a new SQLite database starts from."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

import sqlalchemy as sa
from alembic.ddl.sqlite import SQLiteImpl
from alembic.operations.batch import BatchOperationsImpl
from alembic.util import CommandError
from sqlalchemy.engine.interfaces import ReflectedColumn
from sqlalchemy.schema import CreateColumn

from utils.sqlite_dialect import begin_write
from utils.sqlite_rebuild import rebuild_table

BASELINE_REVISION: Final = "0174_save_appdata_hash"
BASELINE_PATH: Final = (
    Path(__file__).resolve().parent.parent / "alembic" / "sqlite_baseline.sql"
)
VERSION_TABLE: Final = "alembic_version"


class RommSQLiteImpl(SQLiteImpl):
    """Run the shared revisions on SQLite, copying a table only through `rebuild_table`."""

    __dialect__ = "sqlite"
    transactional_ddl = True

    @property
    def _conn(self) -> sa.Connection:
        assert self.connection is not None
        return self.connection

    def _columns(self, table: str) -> dict[str, ReflectedColumn]:
        return {c["name"]: c for c in sa.inspect(self._conn).get_columns(table)}

    def _definition(self, table: str, column: sa.Column[Any]) -> str:
        bound = column._copy()
        sa.Table(table, sa.MetaData(), bound)
        return CreateColumn(bound).compile(dialect=self.dialect).string

    def requires_recreate_in_batch(self, batch_op: BatchOperationsImpl) -> bool:
        return False

    def create_table(self, table: sa.Table, **kw: Any) -> None:
        if (
            len(table.primary_key.columns) == 1
            and table.autoincrement_column is not None
        ):
            table.dialect_options["sqlite"]["autoincrement"] = True
        super().create_table(table, **kw)

    def add_column(self, table_name: str, column: sa.Column[Any], **kw: Any) -> None:
        if kw.pop("if_not_exists", None) and column.name in self._columns(table_name):
            return
        default = column.server_default
        is_expression = isinstance(default, sa.Computed) or (
            isinstance(default, sa.DefaultClause) and not isinstance(default.arg, str)
        )
        if is_expression:
            rebuild_table(
                self._conn,
                table_name,
                {column.name: self._definition(table_name, column)},
            )
            return
        super().add_column(table_name, column, **kw)

    def drop_column(self, table_name: str, column: sa.Column[Any], **kw: Any) -> None:
        if kw.get("if_exists") and column.name not in self._columns(table_name):
            return
        rebuild_table(self._conn, table_name, {column.name: None})

    def add_constraint(self, const: sa.Constraint, **kw: Any) -> None:
        compiler = self.dialect.ddl_compiler(self.dialect, None)  # type: ignore[arg-type]
        rebuild_table(
            self._conn, const.table.name, {}, add_constraints=[compiler.process(const)]
        )

    def drop_constraint(self, const: sa.Constraint, **kw: Any) -> None:
        rebuild_table(
            self._conn, const.table.name, {}, drop_constraints=[str(const.name)]
        )

    def alter_column(
        self,
        table_name: str,
        column_name: str,
        *,
        nullable: bool | None = None,
        server_default: Any = False,
        name: str | None = None,
        type_: sa.types.TypeEngine[Any] | None = None,
        **kw: Any,
    ) -> None:
        if name is not None and name != column_name:
            quote = self.dialect.identifier_preparer.quote
            self._conn.exec_driver_sql(
                f"ALTER TABLE {quote(table_name)} "
                f"RENAME COLUMN {quote(column_name)} TO {quote(name)}"
            )
            column_name = name
        if nullable is None and server_default is False and type_ is None:
            return
        current = self._columns(table_name)[column_name]
        if current.get("computed"):
            raise CommandError(
                f"{table_name}.{column_name} is a generated column: redefine it with "
                "utils.roms_columns.rebuild_generated_columns."
            )
        kept_default = current["default"]
        if server_default is False:
            server_default = sa.text(kept_default) if kept_default else None
        altered: sa.Column[Any] = sa.Column(
            column_name,
            current["type"] if type_ is None else type_,
            nullable=current["nullable"] if nullable is None else nullable,
            server_default=server_default,
        )
        rebuild_table(
            self._conn,
            table_name,
            {column_name: self._definition(table_name, altered)},
        )


def _create_baseline(conn: sa.Connection) -> None:
    statement = ""
    for line in BASELINE_PATH.read_text().splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.exec_driver_sql(statement)
            statement = ""
    conn.exec_driver_sql(
        f"CREATE TABLE {VERSION_TABLE} (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
    )
    conn.exec_driver_sql(
        f"INSERT INTO {VERSION_TABLE} VALUES (?)", (BASELINE_REVISION,)  # nosec B608
    )


@contextmanager
def sqlite_migration(conn: sa.Connection) -> Iterator[None]:
    """Hold one write transaction, committed only if every foreign key still resolves.

    An empty database gets the baseline schema first.
    """
    driver_connection = conn.connection.driver_connection
    assert driver_connection is not None
    driver_connection.execute("PRAGMA foreign_keys = OFF")
    begin_write(driver_connection)
    try:
        if not sa.inspect(conn).get_table_names():
            _create_baseline(conn)
        yield
        broken = conn.exec_driver_sql("PRAGMA foreign_key_check").all()
        if broken:
            tables = sorted({row[0] for row in broken})
            raise CommandError(
                f"The migration left {len(broken)} broken references in "
                f"{', '.join(tables)}, so it was rolled back."
            )
        driver_connection.commit()
    finally:
        driver_connection.rollback()
        driver_connection.execute("PRAGMA foreign_keys = ON")
