"""Search a narrow, trigger-maintained copy of the titles instead of `roms`

A search of one or two characters can't use the FULLTEXT index, so it scanned
`roms`, whose rows carry every provider's metadata blob: on a 100k-ROM library
each keystroke read hundreds of thousands of pages. `roms_search` holds only
each ROM's folded titles, a few percent of the table, and the search index
moves onto it. The titles are refolded first, with the filename among them, so
they compare byte for byte on every engine.

Revision ID: 0169_roms_search_table
Revises: 0168_rom_release_types
Create Date: 2026-12-12 00:00:00.000000

"""

from collections.abc import Callable, Mapping
from typing import Any

import sqlalchemy as sa
from alembic import op

from models.rom import (
    SEARCH_TEXT_MAX_LENGTH,
    compute_search_titles,
    resolve_alternative_names,
)
from utils.database import (
    ROMS_SEARCH_COVER_COLUMNS,
    ROMS_SEARCH_COVER_INDEX,
    ROMS_SEARCH_FULLTEXT_COLUMNS,
    ROMS_SEARCH_FULLTEXT_INDEX,
    ROMS_SEARCH_TITLES_FULLTEXT_INDEX,
    ROMS_SEARCH_TITLES_TRGM_INDEX,
    ROMS_SEARCH_TRGM_INDEX,
    SEARCH_TITLES_COLUMN,
    CustomJSON,
    ExactText,
    is_postgresql,
)
from utils.title_folding import SEARCH_TITLE_SEPARATOR

# revision identifiers, used by Alembic.
revision = "0169_roms_search_table"
down_revision = "0168_rom_release_types"
branch_labels = None
depends_on = None

TABLE = "roms_search"

_MYSQL_TRIGGERS = ("roms_search_after_insert", "roms_search_after_update")
_POSTGRES_TRIGGER = "roms_search_sync"
_POSTGRES_FUNCTION = "romm_sync_rom_search"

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
    sa.column(SEARCH_TITLES_COLUMN, sa.Text()),
    *(sa.column(column, CustomJSON()) for column, _ in ALIAS_SOURCES),
)

# (name, aliases by source column, filename) -> the stored titles.
_TitlesOf = Callable[[str | None, Mapping[str, Any], str | None], str]


def _previous_search_titles(
    name: str | None, metadata: Mapping[str, Any], _fs_name: str | None
) -> str:
    """The titles as 0168 stored them: name and aliases, only lowercased."""

    def fold(title: str) -> str:
        return " ".join(title.replace(SEARCH_TITLE_SEPARATOR, " ").split()).lower()

    sep = SEARCH_TITLE_SEPARATOR
    folded_name = fold(name or "")
    value = sep + folded_name + sep
    for alias in dict.fromkeys(fold(t) for t in resolve_alternative_names(metadata)):
        if alias and alias != folded_name:
            if len(value) + len(alias) + len(sep) <= SEARCH_TEXT_MAX_LENGTH:
                value += alias + sep
    return value


def _refill_search_titles(conn: sa.Connection, titles_of: _TitlesOf) -> None:
    """Recompute every row's titles, a batch at a time."""
    # Only each source's titles are read, not the whole metadata blob.
    titles = [ROMS.c[column][key] for column, key in ALIAS_SOURCES]
    last_id = 0
    while rows := conn.execute(
        sa.select(ROMS.c.id, ROMS.c.name, ROMS.c.fs_name, *titles)
        .where(ROMS.c.id > last_id)
        .order_by(ROMS.c.id)
        .limit(BATCH_SIZE)
    ).all():
        filled = {
            rom_id: titles_of(
                name,
                {
                    column: {key: names}
                    for (column, key), names in zip(
                        ALIAS_SOURCES, source_titles, strict=True
                    )
                },
                fs_name,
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


def _titles_sql(pg: bool, row: str) -> str:
    separator = "chr(31) || chr(31)" if pg else "CHAR(31, 31 USING utf8mb4)"
    return f"COALESCE({row}search_titles, {separator})"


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
        AND NEW.search_titles IS NOT DISTINCT FROM OLD.search_titles THEN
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
    # Most writes to `roms` leave the titles alone, so they skip the rewrite.
    op.execute(
        f"CREATE TRIGGER {update} AFTER UPDATE ON roms FOR EACH ROW\n"
        "BEGIN\n"
        "  IF NOT (NEW.search_titles <=> OLD.search_titles) THEN\n"
        f"    {upsert};\n"
        "  END IF;\n"
        "END"
    )


def upgrade() -> None:
    conn = op.get_bind()
    pg = is_postgresql(conn)

    # Dropped before the refill, so it rewrites no search index on `roms`.
    if pg:
        op.execute(f"DROP INDEX IF EXISTS {ROMS_SEARCH_TITLES_TRGM_INDEX}")
    elif ROMS_SEARCH_FULLTEXT_INDEX in _index_names(conn, "roms"):
        op.execute(f"ALTER TABLE roms DROP INDEX {ROMS_SEARCH_FULLTEXT_INDEX}")
    _refill_search_titles(conn, compute_search_titles)

    # Every step is guarded so a re-run after a partial failure recovers cleanly.
    op.create_table(
        TABLE,
        sa.Column(
            "rom_id",
            sa.Integer(),
            sa.ForeignKey("roms.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("titles", ExactText(), nullable=False),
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
        return

    if ROMS_SEARCH_TITLES_FULLTEXT_INDEX not in _index_names(conn, TABLE):
        op.execute(
            f"CREATE FULLTEXT INDEX {ROMS_SEARCH_TITLES_FULLTEXT_INDEX} "
            f"ON {TABLE} (titles)"
        )
    if ROMS_SEARCH_COVER_INDEX not in _index_names(conn, "roms"):
        op.execute(
            f"CREATE INDEX {ROMS_SEARCH_COVER_INDEX} ON roms "
            f"({', '.join(ROMS_SEARCH_COVER_COLUMNS)})"
        )


def downgrade() -> None:
    conn = op.get_bind()

    if is_postgresql(conn):
        op.execute(f"DROP TRIGGER IF EXISTS {_POSTGRES_TRIGGER} ON roms")
        op.execute(f"DROP FUNCTION IF EXISTS {_POSTGRES_FUNCTION}()")
        _refill_search_titles(conn, _previous_search_titles)
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {ROMS_SEARCH_TITLES_TRGM_INDEX} ON roms "
            "USING gin (search_titles gin_trgm_ops)"
        )
    else:
        for name in _MYSQL_TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name}")
        existing = _index_names(conn, "roms")
        if ROMS_SEARCH_COVER_INDEX in existing:
            op.execute(f"ALTER TABLE roms DROP INDEX {ROMS_SEARCH_COVER_INDEX}")
        _refill_search_titles(conn, _previous_search_titles)
        if ROMS_SEARCH_FULLTEXT_INDEX not in existing:
            op.execute(
                f"CREATE FULLTEXT INDEX {ROMS_SEARCH_FULLTEXT_INDEX} ON roms "
                f"({', '.join(ROMS_SEARCH_FULLTEXT_COLUMNS)})"
            )

    op.drop_table(TABLE, if_exists=True)
