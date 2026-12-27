from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from alembic.ddl.impl import DefaultImpl
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.dialects import mysql

from handler.database.base_handler import sync_engine
from utils.alembic_mysql import GuardedMySQLImpl, drop_index_backing_foreign_keys

pytestmark = pytest.mark.usefixtures("sqlite_without_foreign_keys")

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


def test_the_mysql_dialect_gets_the_guarded_implementation():
    assert DefaultImpl.get_by_dialect(mysql.dialect()) is GuardedMySQLImpl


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
