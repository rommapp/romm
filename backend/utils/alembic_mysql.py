"""Alembic DDL for MariaDB and MySQL Server.

These servers commit every schema change, so an upgrade that died part way left a
migration half applied. Running it again has to finish the rest, so a change the schema
already shows is skipped.
"""

# Importing this module registers the implementations for both dialects.

from typing import Any

import sqlalchemy as sa
from alembic import op
from alembic.ddl.mysql import MySQLImpl

from utils.database import is_postgresql


class ResumableMySQLImpl(MySQLImpl):
    """Look at the schema before each change, and leave out the ones already made."""

    __dialect__ = "mysql"

    def _inspector(self, table: str) -> sa.Inspector | None:
        """A fresh reading of `table`, or None when it is missing or this only prints SQL."""
        if self.as_sql or self.connection is None:
            return None
        inspector = sa.inspect(self.connection)
        return inspector if inspector.has_table(table) else None

    def _is_missing(self, table: str) -> bool:
        return not self.as_sql and self._inspector(table) is None

    def _columns(self, table: str) -> set[str] | None:
        inspector = self._inspector(table)
        if inspector is None:
            return None
        return {column["name"] for column in inspector.get_columns(table)}

    def _has_index(self, table: str, name: str | None) -> bool:
        inspector = self._inspector(table)
        return inspector is not None and any(
            found["name"] == name
            for found in (
                *inspector.get_indexes(table),
                *inspector.get_unique_constraints(table),
            )
        )

    def _has_constraint(self, const: Any) -> bool:
        table = const.table.name
        inspector = self._inspector(table)
        if inspector is None:
            return False
        if isinstance(const, sa.PrimaryKeyConstraint):
            columns = inspector.get_pk_constraint(table)["constrained_columns"]
            # One to drop is named without its columns.
            wanted = [column.name for column in const.columns]
            return bool(columns) and wanted in ([], columns)
        # Dropping a foreign key leaves an index of its name, so the kinds stay apart.
        if isinstance(const, sa.ForeignKeyConstraint):
            keys = inspector.get_foreign_keys(table)
            if const.name is not None:
                return any(key["name"] == const.name for key in keys)
            return any(
                key["constrained_columns"] == list(const.column_keys)
                and key["referred_table"] == const.referred_table.name
                for key in keys
            )
        if isinstance(const, sa.CheckConstraint):
            checks = inspector.get_check_constraints(table)
            return any(check["name"] == const.name for check in checks)
        return self._has_index(table, const.name)

    def create_table(self, table: sa.Table, **kw: Any) -> None:
        if self._inspector(table.name) is None:
            super().create_table(table, **kw)
            return
        for index in table.indexes:
            self.create_index(index)

    def drop_table(self, table: sa.Table, **kw: Any) -> None:
        if not self._is_missing(table.name):
            super().drop_table(table, **kw)

    def rename_table(
        self, old_table_name: str, new_table_name: str, schema: str | None = None
    ) -> None:
        if self._is_missing(old_table_name) and self._inspector(new_table_name):
            return
        super().rename_table(old_table_name, new_table_name, schema=schema)

    def add_column(self, table_name: str, column: sa.Column[Any], **kw: Any) -> None:
        kw["if_not_exists"] = None
        if column.name not in (self._columns(table_name) or ()):
            super().add_column(table_name, column, **kw)

    def drop_column(self, table_name: str, column: sa.Column[Any], **kw: Any) -> None:
        kw["if_exists"] = None
        columns = self._columns(table_name)
        if columns is None or column.name in columns:
            super().drop_column(table_name, column, **kw)

    def alter_column(
        self, table_name: str, column_name: str, *, name: str | None = None, **kw: Any
    ) -> None:
        if name is not None:
            columns = self._columns(table_name) or set()
            if name in columns and column_name not in columns:
                column_name = name
        super().alter_column(table_name, column_name, name=name, **kw)

    def create_index(self, index: sa.Index, **kw: Any) -> None:
        kw.pop("if_not_exists", None)
        assert index.table is not None
        if not self._has_index(index.table.name, index.name):
            super().create_index(index, **kw)

    def drop_index(self, index: sa.Index, **kw: Any) -> None:
        kw.pop("if_exists", None)
        assert index.table is not None
        if self.as_sql or self._has_index(index.table.name, index.name):
            super().drop_index(index, **kw)

    def add_constraint(self, const: Any, **kw: Any) -> None:
        if not self._has_constraint(const):
            super().add_constraint(const, **kw)

    def drop_constraint(self, const: Any, **kw: Any) -> None:
        if self.as_sql or self._has_constraint(const):
            super().drop_constraint(const, **kw)


class ResumableMariaDBImpl(ResumableMySQLImpl):
    __dialect__ = "mariadb"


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
        if is_postgresql(conn)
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
