"""Merge duplicate roms entries for one file

Two entries for the same file become one (the lowest id), which takes over the
other's saves, states, notes and collections. 0126 then keeps paths unique.

Revision ID: 0091_unique_platform_fs_name
Revises: 0090_roms_sibling_cover_index
Create Date: 2026-06-25 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from utils.database import full_path_digest_sql

# revision identifiers, used by Alembic.
revision = "0091_unique_platform_fs_name"
down_revision = "0090_roms_sibling_cover_index"
branch_labels = None
depends_on = None

INDEX_NAME = "idx_roms_platform_id_fs_name"
INDEX_COLUMNS = ["platform_id", "fs_name"]


# Rows that describe the file itself, so the kept entry has its own.
FILE_TABLES = ("rom_files",)


def _merge_references(conn: sa.Connection, duplicate: int, keep: int) -> None:
    """Point everything attached to `duplicate` at `keep`."""
    inspector = sa.inspect(conn)
    for name in inspector.get_table_names():
        if name in FILE_TABLES:
            continue
        for key in inspector.get_foreign_keys(name):
            if key["referred_table"] != "roms" or len(key["constrained_columns"]) != 1:
                continue
            table = sa.Table(name, sa.MetaData(), autoload_with=conn)
            column = table.c[key["constrained_columns"][0]]
            _drop_clashes(conn, inspector, table, column, duplicate, keep)
            conn.execute(
                sa.update(table).where(column == duplicate).values({column.name: keep})
            )


def _drop_clashes(
    conn: sa.Connection,
    inspector: sa.Inspector,
    table: sa.Table,
    column: sa.Column[int],
    duplicate: int,
    keep: int,
) -> None:
    """Where a unique key allows one row for the merged entry, keep the newest."""
    uniques = [list(table.primary_key.columns.keys())]
    uniques += [
        [c for c in index["column_names"] if c]
        for index in inspector.get_indexes(table.name)
        if index["unique"]
    ]
    uniques += [
        unique["column_names"]
        for unique in inspector.get_unique_constraints(table.name)
    ]
    for unique in uniques:
        if column.name not in unique:
            continue
        others = [table.c[c] for c in unique if c != column.name]
        order = [table.c.updated_at] if "updated_at" in table.c else []
        rows = conn.execute(
            sa.select(column, *others)
            .where(column.in_((duplicate, keep)))
            .order_by(*order, sa.desc(column == keep))
        ).all()
        # The last row seen for a key is the one that stays.
        newest = {tuple(row[1:]): row[0] for row in rows}
        seen = [tuple(row[1:]) for row in rows]
        for other in {values for values in seen if seen.count(values) > 1}:
            loser = keep if newest[other] == duplicate else duplicate
            conn.execute(
                sa.delete(table).where(
                    column == loser,
                    *(c == v for c, v in zip(others, other, strict=True)),
                )
            )


def upgrade() -> None:
    connection = op.get_bind()

    # By digest, since MariaDB compares paths without case and disks may not.
    digest = full_path_digest_sql(connection)
    groups = connection.execute(sa.text(f"""
            SELECT roms.id, kept.keep_id
            FROM roms
            JOIN (
                SELECT platform_id, {digest} AS digest, MIN(id) AS keep_id
                FROM roms
                GROUP BY platform_id, {digest}
                HAVING COUNT(*) > 1
            ) AS kept
                ON kept.platform_id = roms.platform_id AND kept.digest = {digest}
            WHERE roms.id <> kept.keep_id
            ORDER BY roms.id
            """)).all()  # nosec B608
    for duplicate, keep in groups:
        _merge_references(connection, duplicate, keep)
        connection.execute(
            sa.text("DELETE FROM roms WHERE id = :id"), {"id": duplicate}
        )

    with op.batch_alter_table("roms", schema=None) as batch_op:
        batch_op.drop_index(INDEX_NAME, if_exists=True)
        batch_op.create_index(INDEX_NAME, INDEX_COLUMNS, if_not_exists=True)


def downgrade() -> None:
    with op.batch_alter_table("roms", schema=None) as batch_op:
        batch_op.drop_index(INDEX_NAME, if_exists=True)
        batch_op.create_index(
            INDEX_NAME,
            INDEX_COLUMNS,
            unique=False,
            if_not_exists=True,
        )
