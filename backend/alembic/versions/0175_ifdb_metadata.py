"""IFDB metadata: each ROM's Interactive Fiction Database id and metadata

IFDB feeds the facet chains at the lowest precedence, and no ROM has
its metadata yet, so the upgrade leaves every derived value as it was.

Revision ID: 0175_ifdb_metadata
Revises: 0174_save_appdata_hash
Create Date: 2026-12-22 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from models.rom import IFDB_ID_MAX_LENGTH
from utils.database import MIN_AGE_COLUMN, column_names, is_postgresql, is_sqlite
from utils.roms_columns import (
    IFDB_METADATA_COLUMN,
    ROMS_METADATA_VIEW_COLUMNS,
    TAG_COLUMNS,
    ensure_roms_columns,
    ifdb_fed_columns,
    rebuild_generated_columns,
    rebuild_sqlite_facet_triggers,
)

# revision identifiers, used by Alembic.
revision = "0175_ifdb_metadata"
down_revision = "0174_save_appdata_hash"
branch_labels = None
depends_on = None

IFDB_ID_COLUMN = "ifdb_id"
IFDB_ID_INDEX = "idx_roms_ifdb_id"

# The columns the triggers mirror into roms_facets, in the order 0171 lists them.
_BASE_MIRRORED_COLUMNS = [
    ("platform_id", "platform_id"),
    ("genres", "generated_genres"),
    ("franchises", "generated_franchises"),
    ("collections", "generated_collections"),
    ("companies", "generated_companies"),
    ("game_modes", "generated_game_modes"),
    ("age_ratings", "generated_age_ratings"),
    ("player_count", "generated_player_count"),
    ("regions", "regions"),
    ("languages", "languages"),
    ("tags", "tags"),
    ("publishers", "generated_publishers"),
    ("developers", "generated_developers"),
    ("igdb_id", "igdb_id"),
    ("ss_id", "ss_id"),
    ("moby_id", "moby_id"),
    ("launchbox_id", "launchbox_id"),
    ("ra_id", "ra_id"),
    ("hasheous_id", "hasheous_id"),
    ("tgdb_id", "tgdb_id"),
    ("flashpoint_id", "flashpoint_id"),
    ("hltb_id", "hltb_id"),
    ("demozoo_id", "demozoo_id"),
    ("pouet_id", "pouet_id"),
    ("csdb_id", "csdb_id"),
    ("gamelist_id", "gamelist_id"),
    ("libretro_id", "libretro_id"),
    ("steam_id", "steam_id"),
    *[(facet, generated) for generated, facet in TAG_COLUMNS],
    (MIN_AGE_COLUMN, MIN_AGE_COLUMN),
    ("release_types", "release_types"),
    ("gog_id", "gog_id"),
    ("arcadedb_id", "arcadedb_id"),
]

# Each trigger runs before its `roms_search` twin: MySQL 8.4 and later lose the
# full-text write when a trigger that runs after it hits ON DUPLICATE KEY.
_MYSQL_TRIGGERS = {
    "roms_facets_after_insert": ("AFTER INSERT", "roms_search_after_insert"),
    "roms_facets_after_update": ("AFTER UPDATE", "roms_search_after_update"),
}


def _rebuild_triggers(pg: bool, mirrored: list[tuple[str, str]]) -> None:
    """Recreate the roms_facets sync triggers over the given column list."""
    conn = op.get_bind()
    if is_sqlite(conn):
        rebuild_sqlite_facet_triggers(conn, mirrored)
        return

    targets = ", ".join(target for target, _ in mirrored)
    values = ", ".join(f"NEW.{source}" for _, source in mirrored)

    if pg:
        assignments = ", ".join(
            f"{target} = EXCLUDED.{target}" for target, _ in mirrored
        )
        op.execute(f"""
CREATE OR REPLACE FUNCTION romm_sync_rom_facets() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO roms_facets (rom_id, {targets})
    VALUES (NEW.id, {values})
    ON CONFLICT (rom_id) DO UPDATE SET
        {assignments},
        updated_at = NOW();
    RETURN NULL;
END $$
""")  # nosec B608
        return

    updates = ",\n".join(f"{target} = VALUES({target})" for target, _ in mirrored)
    body = (
        f"INSERT INTO roms_facets (rom_id, {targets})\n"  # nosec B608
        f"VALUES (NEW.id, {values})\n"
        f"ON DUPLICATE KEY UPDATE\n{updates},\nupdated_at = CURRENT_TIMESTAMP"
    )
    for name, (timing, search_trigger) in _MYSQL_TRIGGERS.items():
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
        op.execute(
            f"CREATE TRIGGER {name} {timing} ON roms\n"
            f"FOR EACH ROW PRECEDES {search_trigger}\n{body}"
        )


def upgrade() -> None:
    conn = op.get_bind()

    # An earlier revision's `ensure_roms_columns` may have added the columns already.
    ensure_roms_columns(conn)
    op.create_index(IFDB_ID_INDEX, "roms", [IFDB_ID_COLUMN], if_not_exists=True)

    op.add_column(
        "roms_facets",
        sa.Column(IFDB_ID_COLUMN, sa.String(length=IFDB_ID_MAX_LENGTH), nullable=True),
        if_not_exists=True,
    )
    _rebuild_triggers(
        is_postgresql(conn),
        _BASE_MIRRORED_COLUMNS + [(IFDB_ID_COLUMN, IFDB_ID_COLUMN)],
    )


def downgrade() -> None:
    conn = op.get_bind()
    pg = is_postgresql(conn)

    # Clear IFDB with a real write so the triggers re-mirror roms_facets
    # and the virtual collections; rebuilding a generated column fires no trigger.
    present = column_names(conn, "roms")
    if {IFDB_ID_COLUMN, IFDB_METADATA_COLUMN} <= present:
        op.execute(
            f"UPDATE roms SET {IFDB_ID_COLUMN} = NULL, "  # nosec B608
            f"{IFDB_METADATA_COLUMN} = NULL "
            f"WHERE {IFDB_ID_COLUMN} IS NOT NULL "
            f"OR {IFDB_METADATA_COLUMN} IS NOT NULL"
        )

    _rebuild_triggers(pg, _BASE_MIRRORED_COLUMNS)
    op.drop_index(IFDB_ID_INDEX, "roms", if_exists=True)
    # One ALTER TABLE takes IFDB out of the chains and drops its
    # columns, since each one copies the whole roms table.
    rebuild_generated_columns(
        conn,
        add=ifdb_fed_columns(pg, with_ifdb=False, sqlite=is_sqlite(conn)),
        drop=[
            column
            for column in (IFDB_METADATA_COLUMN, IFDB_ID_COLUMN)
            if column in present
        ],
        view_columns=ROMS_METADATA_VIEW_COLUMNS,
    )

    # MySQL has no DROP COLUMN IF EXISTS.
    if IFDB_ID_COLUMN in column_names(conn, "roms_facets"):
        op.drop_column("roms_facets", IFDB_ID_COLUMN)
