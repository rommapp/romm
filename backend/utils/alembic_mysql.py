"""Alembic DDL for MariaDB and MySQL Server."""

# Importing this module registers the implementation for the `mysql` dialect.

from typing import Any

import sqlalchemy as sa
from alembic import op
from alembic.ddl.mysql import MySQLImpl

from utils.database import is_mysql_server, is_postgresql, is_sqlite


class GuardedMySQLImpl(MySQLImpl):
    """Check the catalog for a guarded index or column, since MySQL rejects the syntax."""

    __dialect__ = "mysql"

    def _emulate(self) -> bool:
        return is_mysql_server(self.dialect)

    def _index_names(self, table: str) -> set[str | None]:
        inspector = sa.inspect(self.connection)
        if not inspector.has_table(table):
            return set()
        return {index["name"] for index in inspector.get_indexes(table)} | {
            constraint["name"] for constraint in inspector.get_unique_constraints(table)
        }

    def _column_names(self, table: str) -> set[str]:
        return {c["name"] for c in sa.inspect(self.connection).get_columns(table)}

    def create_index(self, index: sa.Index, **kw: Any) -> None:
        if kw.get("if_not_exists") and self._emulate():
            kw.pop("if_not_exists")
            if index.name in self._index_names(index.table.name):  # type: ignore[union-attr]
                return
        super().create_index(index, **kw)

    def drop_index(self, index: sa.Index, **kw: Any) -> None:
        if kw.get("if_exists") and self._emulate():
            kw.pop("if_exists")
            if index.name not in self._index_names(index.table.name):  # type: ignore[union-attr]
                return
        super().drop_index(index, **kw)

    def add_column(self, table_name: str, column: sa.Column[Any], **kw: Any) -> None:
        if kw.get("if_not_exists") and self._emulate():
            kw["if_not_exists"] = None
            if column.name in self._column_names(table_name):
                return
        super().add_column(table_name, column, **kw)

    def drop_column(self, table_name: str, column: sa.Column[Any], **kw: Any) -> None:
        if kw.get("if_exists") and self._emulate():
            kw["if_exists"] = None
            if column.name not in self._column_names(table_name):
                return
        super().drop_column(table_name, column, **kw)


def drop_index_backing_foreign_keys(table: str, index: str) -> None:
    """Drop an index even when it is the last one backing a foreign key."""
    # InnoDB refuses, so the keys on its leading columns go and come back, which
    # rebuilds the implicit index each key had before.
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    columns = next(
        (i["column_names"] for i in inspector.get_indexes(table) if i["name"] == index),
        None,
    )
    if columns is None:
        return
    keys = (
        []
        if is_postgresql(conn) or is_sqlite(conn)
        else [
            (name, fk)
            for fk in inspector.get_foreign_keys(table)
            if (name := fk["name"])
            and fk["constrained_columns"] == columns[: len(fk["constrained_columns"])]
        ]
    )
    for name, _ in keys:
        op.drop_constraint(name, table, type_="foreignkey")
    op.drop_index(index, table_name=table)
    for name, fk in keys:
        op.create_foreign_key(
            name,
            table,
            fk["referred_table"],
            fk["constrained_columns"],
            fk["referred_columns"],
            **fk["options"],
        )
