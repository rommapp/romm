"""Search every length of term through one narrow index on the titles

Revision ID: 0164_roms_search_titles_index
Revises: 0163_roms_widen_search_indexes
Create Date: 2026-12-06 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from models.rom import (
    NAME_SORT_KEY_MAX_LENGTH,
    SEARCH_TITLES_COLLATION,
    SEARCH_TITLES_MAX_LENGTH,
    compute_search_titles,
)
from utils.database import (
    ROMS_SEARCH_FULLTEXT_INDEX,
    ROMS_SEARCH_TITLES_INDEX,
    ROMS_SEARCH_TITLES_TRGM_INDEX,
    SEARCH_TITLES_COLUMN,
    CustomJSON,
    is_postgresql,
)
from utils.roms_columns import restore_generated_indexes, search_titles_is_text

# revision identifiers, used by Alembic.
revision = "0164_roms_search_titles_index"
down_revision = "0163_roms_widen_search_indexes"
branch_labels = None
depends_on = None

# What the FULLTEXT index spanned, and 0084's trigram indexes on PostgreSQL.
FULLTEXT_COLUMNS = ("name", "fs_name", SEARCH_TITLES_COLUMN)
NAME_TRGM_INDEXES = {"idx_roms_name_trgm": "name", "idx_roms_fs_name_trgm": "fs_name"}
PREVIOUS_NAME_SORT_KEY_LENGTH = 500

# A frozen snapshot of `ALTERNATIVE_NAME_SOURCES`.
ALIAS_SOURCES = (
    ("manual_metadata", "alternative_names"),
    ("igdb_metadata", "alternative_names"),
    ("moby_metadata", "alternate_titles"),
    ("ss_metadata", "alternative_names"),
)

BATCH_SIZE = 1000

ROMS = sa.table(
    "roms",
    sa.column("id", sa.Integer()),
    sa.column("name", sa.String()),
    sa.column("fs_name", sa.String()),
    sa.column("name_sort_key", sa.String()),
    sa.column(SEARCH_TITLES_COLUMN, sa.Text()),
    *(sa.column(column, CustomJSON()) for column, _ in ALIAS_SOURCES),
)


def _index_names(conn: sa.Connection) -> set[str | None]:
    return {index["name"] for index in sa.inspect(conn).get_indexes("roms")}


def _name_sort_key_length(conn: sa.Connection) -> int | None:
    for column in sa.inspect(conn).get_columns("roms"):
        if column["name"] == "name_sort_key":
            return getattr(column["type"], "length", None)
    return None


def _titles_need_converting(conn: sa.Connection) -> bool:
    """Whether the titles are still TEXT, or lack the binary collation on MySQL/MariaDB."""
    if search_titles_is_text(conn):
        return True
    if is_postgresql(conn):
        return False
    for column in sa.inspect(conn).get_columns("roms"):
        if column["name"] == SEARCH_TITLES_COLUMN:
            return getattr(column["type"], "collation", None) != SEARCH_TITLES_COLLATION
    return False


def _drop_search_indexes(conn: sa.Connection) -> None:
    """Drop the indexes over the titles, so the refill maintains none."""
    if is_postgresql(conn):
        for index in (ROMS_SEARCH_TITLES_TRGM_INDEX, *NAME_TRGM_INDEXES):
            op.execute(f"DROP INDEX IF EXISTS {index}")
        return
    existing = _index_names(conn)
    for index in (ROMS_SEARCH_FULLTEXT_INDEX, ROMS_SEARCH_TITLES_INDEX):
        if index in existing:
            op.execute(f"ALTER TABLE roms DROP INDEX {index}")


def _refill_search_titles(conn: sa.Connection) -> None:
    """Recompute every row's titles with its filename and the new length limit."""
    titles = [ROMS.c[column][key] for column, key in ALIAS_SOURCES]
    last_id = 0
    while rows := conn.execute(
        sa.select(ROMS.c.id, ROMS.c.name, ROMS.c.fs_name, *titles)
        .where(ROMS.c.id > last_id)
        .order_by(ROMS.c.id)
        .limit(BATCH_SIZE)
    ).all():
        filled = {
            rom_id: compute_search_titles(
                name,
                {
                    column: {key: names}
                    for (column, key), names in zip(
                        ALIAS_SOURCES, source_titles, strict=True
                    )
                },
                fs_name=fs_name,
            )
            for rom_id, name, fs_name, *source_titles in rows
        }
        # One statement per batch, since a round trip per row dominates.
        conn.execute(
            sa.update(ROMS)
            .where(ROMS.c.id.in_(filled))
            .values({SEARCH_TITLES_COLUMN: sa.case(filled, value=ROMS.c.id)})
        )
        last_id = rows[-1][0]


def _shorten_name_sort_keys(conn: sa.Connection) -> None:
    key = ROMS.c.name_sort_key
    conn.execute(
        sa.update(ROMS)
        .where(sa.func.char_length(key) > NAME_SORT_KEY_MAX_LENGTH)
        .values(name_sort_key=sa.func.substr(key, 1, NAME_SORT_KEY_MAX_LENGTH))
    )


def upgrade() -> None:
    conn = op.get_bind()
    _drop_search_indexes(conn)
    _refill_search_titles(conn)
    _shorten_name_sort_keys(conn)

    titles_type = f"VARCHAR({SEARCH_TITLES_MAX_LENGTH})"
    if not is_postgresql(conn):
        titles_type += f" CHARACTER SET utf8mb4 COLLATE {SEARCH_TITLES_COLLATION}"
    key_type = f"VARCHAR({NAME_SORT_KEY_MAX_LENGTH})"
    changes = []
    if _titles_need_converting(conn):
        changes.append((SEARCH_TITLES_COLUMN, titles_type))
    if _name_sort_key_length(conn) != NAME_SORT_KEY_MAX_LENGTH:
        changes.append(("name_sort_key", key_type))
    if changes and is_postgresql(conn):
        op.execute(
            "ALTER TABLE roms "
            + ", ".join(f"ALTER COLUMN {c} TYPE {t}" for c, t in changes)
        )
    elif changes:
        # One table copy for both columns.
        op.execute(
            "ALTER TABLE roms "
            + ", ".join(f"MODIFY COLUMN {c} {t} NULL" for c, t in changes)
        )
    restore_generated_indexes(conn)


def downgrade() -> None:
    conn = op.get_bind()
    existing = _index_names(conn)
    key_type = f"VARCHAR({PREVIOUS_NAME_SORT_KEY_LENGTH})"

    if is_postgresql(conn):
        changes = [f"ALTER COLUMN name_sort_key TYPE {key_type}"]
        if not search_titles_is_text(conn):
            changes.append(f"ALTER COLUMN {SEARCH_TITLES_COLUMN} TYPE TEXT")
        op.execute("ALTER TABLE roms " + ", ".join(changes))
        for index, column in NAME_TRGM_INDEXES.items():
            op.execute(
                f"CREATE INDEX IF NOT EXISTS {index} ON roms "
                f"USING gin ({column} gin_trgm_ops)"
            )
        return

    actions = [f"MODIFY COLUMN name_sort_key {key_type} NULL"]
    if ROMS_SEARCH_TITLES_INDEX in existing:
        actions.insert(0, f"DROP INDEX {ROMS_SEARCH_TITLES_INDEX}")
    if not search_titles_is_text(conn):
        actions.append(f"MODIFY COLUMN {SEARCH_TITLES_COLUMN} TEXT NULL")
    op.execute("ALTER TABLE roms " + ", ".join(actions))
    if ROMS_SEARCH_FULLTEXT_INDEX not in existing:
        op.execute(
            f"CREATE FULLTEXT INDEX {ROMS_SEARCH_FULLTEXT_INDEX} ON roms "
            f"({', '.join(FULLTEXT_COLUMNS)})"
        )
