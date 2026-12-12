"""Search a narrow, trigger-maintained copy of the titles instead of `roms`

A search of one or two characters can't use the FULLTEXT index, so it scanned
`roms`, whose rows carry every provider's metadata blob: on a 100k-ROM library
each keystroke read hundreds of thousands of pages. `roms_search` holds only
each ROM's folded titles and filename, a few percent of the table, and the
search index moves onto it.

Revision ID: 0169_roms_search_table
Revises: 0168_rom_release_types
Create Date: 2026-12-12 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from utils.database import (
    ROMS_SEARCH_FULLTEXT_COLUMNS,
    ROMS_SEARCH_FULLTEXT_INDEX,
    ROMS_SEARCH_TITLES_FULLTEXT_INDEX,
    ROMS_SEARCH_TITLES_TRGM_INDEX,
    ROMS_SEARCH_TRGM_INDEX,
    is_postgresql,
)

# revision identifiers, used by Alembic.
revision = "0169_roms_search_table"
down_revision = "0168_rom_release_types"
branch_labels = None
depends_on = None

TABLE = "roms_search"

_MYSQL_TRIGGERS = ("roms_search_after_insert", "roms_search_after_update")
_POSTGRES_TRIGGER = "roms_search_sync"
_POSTGRES_FUNCTION = "romm_sync_rom_search"


def _titles_sql(pg: bool, row: str) -> str:
    """The folded titles, then the lowercased filename, each closed by the separator."""
    if pg:
        return (
            f"COALESCE({row}search_titles, chr(31)) || lower({row}fs_name) || chr(31)"
        )
    separator = "CHAR(31 USING utf8mb4)"
    return (
        f"CONCAT(COALESCE({row}search_titles, {separator}), "
        f"LOWER({row}fs_name), {separator})"
    )


def _index_names(conn: sa.Connection, table: str) -> set[str | None]:
    return {index["name"] for index in sa.inspect(conn).get_indexes(table)}


def _create_triggers(pg: bool) -> None:
    titles = _titles_sql(pg, "NEW.")
    if pg:
        op.execute(f"""
CREATE OR REPLACE FUNCTION {_POSTGRES_FUNCTION}() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE'
        AND NEW.search_titles IS NOT DISTINCT FROM OLD.search_titles
        AND NEW.fs_name IS NOT DISTINCT FROM OLD.fs_name THEN
        RETURN NULL;
    END IF;
    INSERT INTO {TABLE} (rom_id, titles)
    VALUES (NEW.id, {titles})
    ON CONFLICT (rom_id) DO UPDATE SET
        titles = EXCLUDED.titles,
        updated_at = NOW();
    RETURN NULL;
END $$
""")  # nosec B608
        op.execute(f"DROP TRIGGER IF EXISTS {_POSTGRES_TRIGGER} ON roms")
        # The column check lives in the function: `UPDATE OF` columns would
        # depend on the trigger, and earlier revisions drop `search_titles`.
        op.execute(
            f"CREATE TRIGGER {_POSTGRES_TRIGGER} AFTER INSERT OR UPDATE ON roms "
            f"FOR EACH ROW EXECUTE FUNCTION {_POSTGRES_FUNCTION}()"
        )
        return

    upsert = (
        f"INSERT INTO {TABLE} (rom_id, titles) VALUES (NEW.id, {titles}) "  # nosec B608
        "ON DUPLICATE KEY UPDATE titles = VALUES(titles), "
        "updated_at = CURRENT_TIMESTAMP"
    )
    insert, update = _MYSQL_TRIGGERS
    for name in _MYSQL_TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.execute(f"CREATE TRIGGER {insert} AFTER INSERT ON roms FOR EACH ROW {upsert}")
    # Most writes to `roms` touch neither column, so they skip the rewrite.
    op.execute(
        f"CREATE TRIGGER {update} AFTER UPDATE ON roms FOR EACH ROW\n"
        "BEGIN\n"
        "  IF NOT (NEW.search_titles <=> OLD.search_titles"
        " AND NEW.fs_name <=> OLD.fs_name) THEN\n"
        f"    {upsert};\n"
        "  END IF;\n"
        "END"
    )


def upgrade() -> None:
    conn = op.get_bind()
    pg = is_postgresql(conn)

    # Every step is guarded so a re-run after a partial failure recovers cleanly.
    op.create_table(
        TABLE,
        sa.Column(
            "rom_id",
            sa.Integer(),
            sa.ForeignKey("roms.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("titles", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        if_not_exists=True,
    )
    _create_triggers(pg)

    # Filled before the index exists, so the insert maintains none.
    op.execute(
        f"INSERT INTO {TABLE} (rom_id, titles) "  # nosec B608
        f"SELECT id, {_titles_sql(pg, 'roms.')} FROM roms "
        f"WHERE NOT EXISTS (SELECT 1 FROM {TABLE} s WHERE s.rom_id = roms.id)"
    )

    if pg:
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {ROMS_SEARCH_TRGM_INDEX} ON {TABLE} "
            "USING gin (titles gin_trgm_ops)"
        )
        op.execute(f"DROP INDEX IF EXISTS {ROMS_SEARCH_TITLES_TRGM_INDEX}")
        return

    if ROMS_SEARCH_TITLES_FULLTEXT_INDEX not in _index_names(conn, TABLE):
        op.execute(
            f"CREATE FULLTEXT INDEX {ROMS_SEARCH_TITLES_FULLTEXT_INDEX} "
            f"ON {TABLE} (titles)"
        )
    if ROMS_SEARCH_FULLTEXT_INDEX in _index_names(conn, "roms"):
        op.execute(f"ALTER TABLE roms DROP INDEX {ROMS_SEARCH_FULLTEXT_INDEX}")


def downgrade() -> None:
    conn = op.get_bind()

    if is_postgresql(conn):
        op.execute(f"DROP TRIGGER IF EXISTS {_POSTGRES_TRIGGER} ON roms")
        op.execute(f"DROP FUNCTION IF EXISTS {_POSTGRES_FUNCTION}()")
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {ROMS_SEARCH_TITLES_TRGM_INDEX} ON roms "
            "USING gin (search_titles gin_trgm_ops)"
        )
    else:
        for name in _MYSQL_TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name}")
        if ROMS_SEARCH_FULLTEXT_INDEX not in _index_names(conn, "roms"):
            op.execute(
                f"CREATE FULLTEXT INDEX {ROMS_SEARCH_FULLTEXT_INDEX} ON roms "
                f"({', '.join(ROMS_SEARCH_FULLTEXT_COLUMNS)})"
            )

    op.drop_table(TABLE, if_exists=True)
