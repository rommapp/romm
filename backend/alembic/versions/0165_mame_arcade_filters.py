"""Arcade filters: each MAME set's record, and the columns the filters read off it

`roms.mame_metadata` holds MAME's record of a set. The database reads the set
type, source driver, driver status, orientation, display, controls and the
mechanical flag off it, and the player count chain reads it last. The filtered
columns are mirrored into `roms_facets` for the dropdowns.

Revision ID: 0165_mame_arcade_filters
Revises: 0164_player_count_unset
Create Date: 2026-12-08 00:00:00.000000

"""

from typing import Any

import sqlalchemy as sa
from alembic import op

from utils.database import CustomJSON, column_names, is_postgresql
from utils.roms_columns import (
    MAME_GENERATED_COLUMNS,
    MAME_METADATA_COLUMN,
    ROMS_METADATA_VIEW_COLUMNS,
    TAG_COLUMNS,
    ensure_roms_columns,
    player_count_column,
    rebuild_generated_columns,
    refresh_facet_player_counts,
)

# revision identifiers, used by Alembic.
revision = "0165_mame_arcade_filters"
down_revision = "0164_player_count_unset"
branch_labels = None
depends_on = None

# Mirrored into roms_facets by the triggers: 0148's list, in its order.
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
    ("min_age", "min_age"),
]

# (facet column, its type, the `roms` column it mirrors)
_MAME_FACETS: list[tuple[str, sa.types.TypeEngine[Any], str]] = [
    ("mame_set_type", sa.String(length=16), "generated_mame_set_type"),
    ("mame_source", sa.String(length=100), "generated_mame_source"),
    ("mame_status", sa.String(length=16), "generated_mame_status"),
    ("mame_orientation", sa.String(length=16), "generated_mame_orientation"),
    ("mame_display", sa.String(length=16), "generated_mame_display"),
    ("mame_controls", CustomJSON(), "generated_mame_controls"),
]

_MYSQL_TRIGGERS = {
    "roms_facets_after_insert": "AFTER INSERT",
    "roms_facets_after_update": "AFTER UPDATE",
}


def _rebuild_triggers(pg: bool, mirrored: list[tuple[str, str]]) -> None:
    """Recreate the roms_facets sync triggers over the given column list."""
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
    for name, timing in _MYSQL_TRIGGERS.items():
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
        op.execute(f"CREATE TRIGGER {name} {timing} ON roms\nFOR EACH ROW\n{body}")


def upgrade() -> None:
    conn = op.get_bind()

    # Adds `mame_metadata` and the columns read off it, and rebuilds the player
    # count to read it. No row has a record yet, so nothing needs mirroring.
    ensure_roms_columns(conn)
    for facet, type_, _ in _MAME_FACETS:
        op.add_column(
            "roms_facets",
            sa.Column(facet, type_, nullable=True),
            if_not_exists=True,
        )
    _rebuild_triggers(
        is_postgresql(conn),
        _BASE_MIRRORED_COLUMNS + [(facet, source) for facet, _, source in _MAME_FACETS],
    )


def downgrade() -> None:
    conn = op.get_bind()
    pg = is_postgresql(conn)

    # The triggers read the columns about to go, so they are rebuilt first.
    _rebuild_triggers(pg, _BASE_MIRRORED_COLUMNS)

    present = column_names(conn, "roms")
    rebuild_generated_columns(
        conn,
        add=[player_count_column(pg, with_mame=False)],
        drop=[
            name
            for name in [*MAME_GENERATED_COLUMNS, MAME_METADATA_COLUMN]
            if name in present
        ],
        view_columns=ROMS_METADATA_VIEW_COLUMNS,
    )
    refresh_facet_player_counts(conn)

    # MySQL has no DROP COLUMN IF EXISTS.
    facets_present = column_names(conn, "roms_facets")
    for facet, _, _ in _MAME_FACETS:
        if facet in facets_present:
            op.drop_column("roms_facets", facet)
