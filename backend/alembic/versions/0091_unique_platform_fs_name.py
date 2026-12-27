"""Merge duplicate roms entries for one file

Two entries for the same file become one (the lowest id), which takes over the
other's saves, states, notes and collections. 0126 then keeps paths unique.

Revision ID: 0091_unique_platform_fs_name
Revises: 0090_roms_sibling_cover_index
Create Date: 2026-06-25 00:00:00.000000

"""

from datetime import datetime
from itertools import count
from types import SimpleNamespace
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
    """A numbered title, unused as far as the database's own comparison goes."""
    for number in count(2):
        title = f"{note.title[:390]} ({number})"
        used = sa.select(notes.c.id).where(
            notes.c.rom_id.in_(roms),
            notes.c.user_id == note.user_id,
            notes.c.title == title,
        )
        if conn.execute(used).first() is None:
            return title
    raise AssertionError("unreachable")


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
    if table.name == "rom_notes" and newer.is_public and not older.is_public:
        # The private note's tags are private too.
        return
    filled = {}
    for column in table.columns:
        if column.name in {*keys, reference.column.name, *KEPT_AS_IS}:
            continue
        old, new = getattr(older, column.name), getattr(newer, column.name)
        if old and (not new or (isinstance(old, datetime) and old > new)):
            filled[column.name] = old
    if filled:
        conn.execute(sa.update(table).where(is_row(newer)).values(filled))


def _unhide(conn: sa.Connection, rom_user: sa.Table, roms: tuple[int, int]) -> None:
    """Show both entries to users who hid only one, since they still saw the other."""
    hidden = sa.and_(rom_user.c.rom_id.in_(roms), rom_user.c.hidden == sa.true())
    users = conn.scalars(
        sa.select(rom_user.c.user_id)
        .where(hidden)
        .group_by(rom_user.c.user_id)
        .having(sa.func.count() == 1)
    ).all()
    if users:
        conn.execute(
            sa.update(rom_user)
            .where(hidden, rom_user.c.user_id.in_(users))
            .values(hidden=False)
        )


def _merge(
    conn: sa.Connection, references: list[Reference], duplicate: int, keep: int
) -> None:
    """Point everything attached to `duplicate` at `keep`."""
    for reference in references:
        table, column, uniques = reference
        if table.name == "rom_user":
            _unhide(conn, table, (duplicate, keep))
        kept = table.alias("kept")
        for others in uniques:
            # Compared by the database, whose collation decides what is equal.
            clashes = conn.execute(
                sa.select(
                    *(table.c[key].label(f"old_{key}") for key in table.c.keys()),
                    *(kept.c[key].label(f"new_{key}") for key in table.c.keys()),
                ).where(
                    column == duplicate,
                    kept.c[column.name] == keep,
                    *(other == kept.c[other.name] for other in others),
                )
            ).all()
            for clash in clashes:
                values = clash._mapping
                pair = [
                    SimpleNamespace(
                        **{key: values[f"{side}_{key}"] for key in table.c.keys()}
                    )
                    for side in ("old", "new")
                ]
                # Of two as old, the kept entry's row counts as the newer.
                pair.sort(key=lambda row: str(getattr(row, "updated_at", "")))
                _settle_clash(conn, reference, pair[0], pair[1], (duplicate, keep))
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
