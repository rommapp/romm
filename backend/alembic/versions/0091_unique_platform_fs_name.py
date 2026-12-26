"""Merge duplicate roms entries for one file

Two entries for the same file become one (the lowest id), which takes over the
other's saves, states, notes and collections. 0126 then keeps paths unique.

Revision ID: 0091_unique_platform_fs_name
Revises: 0090_roms_sibling_cover_index
Create Date: 2026-06-25 00:00:00.000000

"""

from datetime import datetime
from typing import Any, NamedTuple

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


# Never combined from two rows, so that no private note turns public.
KEPT_AS_IS = {
    "created_at",
    "updated_at",
    "is_public",
    "note_is_public",
    "note_raw_markdown",
}

# Rows that describe the file itself, so the kept entry has its own.
FILE_TABLES = ("rom_files",)


class Reference(NamedTuple):
    """A column that points at `roms`, and the unique keys it takes part in."""

    table: sa.Table
    column: sa.Column[Any]
    uniques: list[list[sa.Column[Any]]]


def _references(conn: sa.Connection) -> list[Reference]:
    inspector = sa.inspect(conn)
    found = []
    for name in inspector.get_table_names():
        if name in FILE_TABLES:
            continue
        for key in inspector.get_foreign_keys(name):
            if key["referred_table"] != "roms" or len(key["constrained_columns"]) != 1:
                continue
            table = sa.Table(name, sa.MetaData(), autoload_with=conn)
            column = table.c[key["constrained_columns"][0]]
            uniques = {tuple(table.primary_key.columns.keys())}
            uniques |= {
                tuple(c for c in index["column_names"] if c)
                for index in inspector.get_indexes(name)
                if index["unique"]
            }
            uniques |= {
                tuple(unique["column_names"])
                for unique in inspector.get_unique_constraints(name)
            }
            others = [
                [table.c[c] for c in unique if c != column.name]
                for unique in uniques
                if column.name in unique
            ]
            found.append(Reference(table, column, others))
    return found


def _free_title(conn: sa.Connection, notes: sa.Table, note: Any, roms: Any) -> str:
    taken = set(
        conn.scalars(
            sa.select(notes.c.title).where(
                notes.c.rom_id.in_(roms), notes.c.user_id == note.user_id
            )
        )
    )
    # MariaDB compares titles without case.
    lowered = {title.lower() for title in taken}
    number = 2
    while f"{note.title[:390]} ({number})".lower() in lowered:
        number += 1
    return f"{note.title[:390]} ({number})"


def _settle_clash(
    conn: sa.Connection, reference: Reference, older: Any, newer: Any, roms: Any
) -> None:
    """Make one row out of two that can't both belong to the kept entry."""
    table = reference.table
    keys = [column.name for column in table.primary_key.columns]

    def is_row(row: Any) -> sa.ColumnElement[bool]:
        return sa.and_(*(table.c[key] == getattr(row, key) for key in keys))

    if table.name == "rom_notes" and older.content not in ("", newer.content):
        if newer.content:
            title = _free_title(conn, table, older, roms)
            conn.execute(sa.update(table).where(is_row(older)).values(title=title))
            return
        older, newer = newer, older

    conn.execute(sa.delete(table).where(is_row(older)))
    filled = {}
    for column in table.columns:
        if column.name in {*keys, reference.column.name, *KEPT_AS_IS}:
            continue
        old, new = getattr(older, column.name), getattr(newer, column.name)
        if old and (not new or (isinstance(old, datetime) and old > new)):
            filled[column.name] = old
    if filled:
        conn.execute(sa.update(table).where(is_row(newer)).values(filled))


def _merge(
    conn: sa.Connection, references: list[Reference], duplicate: int, keep: int
) -> None:
    """Point everything attached to `duplicate` at `keep`."""
    roms = (duplicate, keep)
    for reference in references:
        table, column, uniques = reference
        for others in uniques:
            rows = conn.execute(sa.select(table).where(column.in_(roms))).all()
            # Oldest first, and of two as old, the kept entry's counts as newer.
            rows = sorted(
                rows,
                key=lambda row: (
                    str(getattr(row, "updated_at", "")),
                    getattr(row, column.name) == keep,
                ),
            )
            newest: dict[tuple[Any, ...], Any] = {}
            for row in rows:
                values = tuple(
                    value.lower() if isinstance(value, str) else value
                    for value in (getattr(row, other.name) for other in others)
                )
                clash = newest.get(values)
                if clash is not None and getattr(clash, column.name) != getattr(
                    row, column.name
                ):
                    _settle_clash(conn, reference, clash, row, roms)
                newest[values] = row
        conn.execute(
            sa.update(table).where(column == duplicate).values({column.name: keep})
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
    references = _references(connection) if groups else []
    for duplicate, keep in groups:
        _merge(connection, references, duplicate, keep)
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
