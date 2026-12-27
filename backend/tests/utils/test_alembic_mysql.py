from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from alembic.ddl.impl import DefaultImpl
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects.mysql import mariadb

from handler.database.base_handler import sync_engine
from utils.alembic_mysql import (
    ResumableMariaDBImpl,
    ResumableMySQLImpl,
    drop_index_backing_foreign_keys,
)
from utils.database import is_postgresql

PARENT = "alembic_guard_parent"
CHILD = "alembic_guard_child"


@pytest.fixture
def operations() -> Iterator[Operations]:
    with sync_engine.begin() as connection:
        connection.execute(sa.text(f"DROP TABLE IF EXISTS {CHILD}"))
        connection.execute(sa.text(f"DROP TABLE IF EXISTS {PARENT}"))
        ops = Operations(MigrationContext.configure(connection))
        ops.create_table(PARENT, sa.Column("id", sa.Integer, primary_key=True))
        ops.create_table(
            CHILD,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("parent_id", sa.Integer, nullable=False),
            sa.Column("name", sa.String(50)),
            sa.ForeignKeyConstraint(
                ["parent_id"], [f"{PARENT}.id"], name=f"fk_{CHILD}", ondelete="CASCADE"
            ),
        )
        try:
            with Operations.context(ops.migration_context):
                yield ops
        finally:
            ops.drop_table(CHILD)
            ops.drop_table(PARENT)


def _indexes(ops: Operations) -> set[str | None]:
    return {i["name"] for i in sa.inspect(ops.get_bind()).get_indexes(CHILD)}


def _columns(ops: Operations) -> set[str]:
    return {c["name"] for c in sa.inspect(ops.get_bind()).get_columns(CHILD)}


def test_both_dialects_get_the_resumable_implementation():
    assert DefaultImpl.get_by_dialect(mysql.dialect()) is ResumableMySQLImpl
    assert DefaultImpl.get_by_dialect(mariadb.MariaDBDialect()) is ResumableMariaDBImpl


def test_guarded_index_ddl_runs_twice(operations: Operations):
    for _ in range(2):
        operations.create_index("ix_guard_name", CHILD, ["name"], if_not_exists=True)
    assert "ix_guard_name" in _indexes(operations)

    for _ in range(2):
        operations.drop_index("ix_guard_name", CHILD, if_exists=True)
    assert "ix_guard_name" not in _indexes(operations)


def test_guarded_column_ddl_runs_twice(operations: Operations):
    for _ in range(2):
        operations.add_column(CHILD, sa.Column("extra", sa.Integer), if_not_exists=True)
    assert "extra" in _columns(operations)

    for _ in range(2):
        operations.drop_column(CHILD, "extra", if_exists=True)
    assert "extra" not in _columns(operations)


def test_an_index_backing_a_foreign_key_drops_and_keeps_the_key(
    operations: Operations,
):
    operations.create_index("ix_guard_parent_name", CHILD, ["parent_id", "name"])

    drop_index_backing_foreign_keys(CHILD, "ix_guard_parent_name")

    inspector = sa.inspect(operations.get_bind())
    assert "ix_guard_parent_name" not in _indexes(operations)
    [key] = inspector.get_foreign_keys(CHILD)
    assert key["name"] == f"fk_{CHILD}"
    assert key["options"].get("ondelete") == "CASCADE"


def test_dropping_a_missing_index_does_nothing(operations: Operations):
    drop_index_backing_foreign_keys(CHILD, "ix_guard_missing")


@pytest.mark.skipif(
    is_postgresql(sync_engine), reason="PostgreSQL rolls a failed migration back"
)
class TestResuming:
    """Each change, made a second time without asking for a guard."""

    def test_columns_and_indexes(self, operations: Operations):
        for _ in range(2):
            operations.add_column(CHILD, sa.Column("extra", sa.Integer))
            operations.create_index("ix_guard_extra", CHILD, ["extra"])
        assert "ix_guard_extra" in _indexes(operations)

        for _ in range(2):
            operations.drop_index("ix_guard_extra", CHILD)
            operations.drop_column(CHILD, "extra")
        assert "extra" not in _columns(operations)

    def test_a_renamed_column_still_gets_its_new_type(self, operations: Operations):
        for length in (60, 70):
            operations.alter_column(
                CHILD,
                "name",
                new_column_name="title",
                existing_type=sa.String(50),
                type_=sa.String(length),
            )

        [title] = [
            column
            for column in sa.inspect(operations.get_bind()).get_columns(CHILD)
            if column["name"] == "title"
        ]
        assert isinstance(title["type"], sa.String) and title["type"].length == 70
        assert "name" not in _columns(operations)

    def test_a_table_lacking_one_of_its_indexes_gets_it(self, operations: Operations):
        table = "alembic_guard_new"
        try:
            for _ in range(2):
                operations.create_table(
                    table,
                    sa.Column("id", sa.Integer, primary_key=True),
                    sa.Column("a", sa.Integer, index=True),
                )
                inspector = sa.inspect(operations.get_bind())
                [index] = inspector.get_indexes(table)
                operations.drop_index(str(index["name"]), table)
        finally:
            for _ in range(2):
                operations.drop_table(table)

    def test_a_foreign_key_returns_though_its_index_kept_the_name(
        self, operations: Operations
    ):
        name = f"fk_{CHILD}"
        for _ in range(2):
            operations.drop_constraint(name, CHILD, type_="foreignkey")
        assert name in _indexes(operations)

        for _ in range(2):
            operations.create_foreign_key(name, CHILD, PARENT, ["parent_id"], ["id"])
        [key] = sa.inspect(operations.get_bind()).get_foreign_keys(CHILD)
        assert key["name"] == name

    def test_a_primary_key_moves_once(self, operations: Operations):
        operations.add_column(PARENT, sa.Column("slug", sa.String(9), nullable=False))
        operations.drop_constraint(f"fk_{CHILD}", CHILD, type_="foreignkey")
        operations.alter_column(
            PARENT,
            "id",
            existing_type=sa.Integer(),
            existing_nullable=False,
            autoincrement=False,
        )
        for _ in range(2):
            operations.drop_constraint("PRIMARY", PARENT, type_="primary")
        for _ in range(2):
            operations.create_primary_key("pk", PARENT, ["slug"])
        key = sa.inspect(operations.get_bind()).get_pk_constraint(PARENT)
        assert key["constrained_columns"] == ["slug"]
