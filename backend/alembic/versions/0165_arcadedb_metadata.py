"""Arcade Database metadata: each ROM's romset id and metadata

Arcade Database joins the genre, company, franchise, release-date and
player-count chains behind the generated facet columns, at the lowest
precedence. `ensure_roms_columns` redefines them in the same table copy that
adds the two columns, and no row has Arcade Database metadata yet, so the
upgrade leaves every derived value as it was.

Revision ID: 0165_arcadedb_metadata
Revises: 0164_player_count_unset
Create Date: 2026-12-05 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from utils.database import MIN_AGE_COLUMN, column_names, is_postgresql
from utils.roms_columns import (
    ROMS_METADATA_VIEW_COLUMNS,
    TAG_COLUMNS,
    arcadedb_fed_columns,
    ensure_roms_columns,
    rebuild_generated_columns,
)

# revision identifiers, used by Alembic.
revision = "0165_arcadedb_metadata"
down_revision = "0164_player_count_unset"
branch_labels = None
depends_on = None

ARCADEDB_ID_COLUMN = "arcadedb_id"
ARCADEDB_METADATA_COLUMN = "arcadedb_metadata"
ARCADEDB_ID_INDEX = "idx_roms_arcadedb_id"
ARCADEDB_ID_MAX_LENGTH = 32
BATCH_SIZE = 1000

# roms_facets mirrors and virtual collection types fed by the chains Arcade
# Database joined, which a downgrade has to bring back in line.
_FACET_COLUMNS = [
    ("genres", "generated_genres"),
    ("companies", "generated_companies"),
    ("franchises", "generated_franchises"),
    ("player_count", "generated_player_count"),
]
_VC_TYPES = [
    ("genre", "generated_genres"),
    ("company", "generated_companies"),
    ("franchise", "generated_franchises"),
]
_VC_TABLE = "virtual_collection_roms"
_VC_NAME_MAX_LENGTH = 400
_VC_COLUMNS = "rom_id, type, name, path_cover_s, path_cover_l, created_at, updated_at"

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
    (MIN_AGE_COLUMN, MIN_AGE_COLUMN),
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


def _matched_rom_ids(conn: sa.Connection) -> list[int]:
    if ARCADEDB_ID_COLUMN not in column_names(conn, "roms"):
        return []
    roms = sa.table("roms", sa.column("id"), sa.column(ARCADEDB_ID_COLUMN))
    matched = sa.select(roms.c.id).where(roms.c[ARCADEDB_ID_COLUMN].is_not(None))
    return list(conn.execute(matched).scalars())


def _vc_rows(pg: bool, ids: str) -> str:
    """Membership rows for the given ROMs, per 0112's shape."""
    branches = []
    for type_, column in _VC_TYPES:
        if pg:
            array = (
                f"CASE WHEN jsonb_typeof(r.{column}) = 'array' "
                f"THEN r.{column} ELSE '[]'::jsonb END"
            )
            source = f"roms r CROSS JOIN LATERAL jsonb_array_elements_text({array}) AS j(value)"
        else:
            source = (
                f"roms r CROSS JOIN JSON_TABLE(r.{column}, '$[*]' "
                f"COLUMNS (value TEXT PATH '$')) j"
            )
        branches.append(
            f"SELECT DISTINCT r.id, '{type_}', LEFT(j.value, {_VC_NAME_MAX_LENGTH}), "  # nosec B608
            f"r.path_cover_s, r.path_cover_l, NOW(), NOW()\n"
            f"FROM {source}\n"
            f"WHERE r.id IN ({ids}) AND j.value IS NOT NULL AND j.value != ''"
        )
    return "\nUNION ALL\n".join(branches)


def _resync(pg: bool, rom_ids: list[int]) -> None:
    """Re-mirror roms_facets and virtual collections for the given ROMs.

    Their triggers only fire on a write to `roms`, and rebuilding a generated
    column is not one.
    """
    types = ", ".join(f"'{type_}'" for type_, _ in _VC_TYPES)
    insert = "INSERT INTO" if pg else "INSERT IGNORE INTO"
    conflict = "\nON CONFLICT DO NOTHING" if pg else ""
    for start in range(0, len(rom_ids), BATCH_SIZE):
        ids = ", ".join(
            str(int(rom_id)) for rom_id in rom_ids[start : start + BATCH_SIZE]
        )
        if pg:
            assignments = ", ".join(
                f"{facet} = r.{generated}" for facet, generated in _FACET_COLUMNS
            )
            op.execute(
                f"UPDATE roms_facets f SET {assignments} "  # nosec B608
                f"FROM roms r WHERE r.id = f.rom_id AND r.id IN ({ids})"
            )
        else:
            assignments = ", ".join(
                f"f.{facet} = r.{generated}" for facet, generated in _FACET_COLUMNS
            )
            op.execute(
                f"UPDATE roms_facets f JOIN roms r ON r.id = f.rom_id "  # nosec B608
                f"SET {assignments} WHERE r.id IN ({ids})"
            )
        op.execute(
            f"DELETE FROM {_VC_TABLE} WHERE type IN ({types}) AND rom_id IN ({ids})"  # nosec B608
        )
        op.execute(
            f"{insert} {_VC_TABLE} ({_VC_COLUMNS})\n{_vc_rows(pg, ids)}{conflict}"  # nosec B608
        )


def upgrade() -> None:
    conn = op.get_bind()

    # An earlier revision's `ensure_roms_columns` may have added the columns already.
    ensure_roms_columns(conn)
    op.create_index(ARCADEDB_ID_INDEX, "roms", [ARCADEDB_ID_COLUMN], if_not_exists=True)

    op.add_column(
        "roms_facets",
        sa.Column(
            ARCADEDB_ID_COLUMN, sa.String(length=ARCADEDB_ID_MAX_LENGTH), nullable=True
        ),
        if_not_exists=True,
    )
    _rebuild_triggers(
        is_postgresql(conn),
        _BASE_MIRRORED_COLUMNS + [(ARCADEDB_ID_COLUMN, ARCADEDB_ID_COLUMN)],
    )


def downgrade() -> None:
    conn = op.get_bind()
    pg = is_postgresql(conn)
    rom_ids = _matched_rom_ids(conn)

    _rebuild_triggers(pg, _BASE_MIRRORED_COLUMNS)
    op.drop_index(ARCADEDB_ID_INDEX, "roms", if_exists=True)
    present = column_names(conn, "roms")
    # One ALTER TABLE takes Arcade Database out of the chains and drops its
    # columns, since each one copies the whole roms table.
    rebuild_generated_columns(
        conn,
        add=arcadedb_fed_columns(pg, with_arcadedb=False),
        drop=[
            column
            for column in (ARCADEDB_METADATA_COLUMN, ARCADEDB_ID_COLUMN)
            if column in present
        ],
        view_columns=ROMS_METADATA_VIEW_COLUMNS,
    )
    _resync(pg, rom_ids)

    # MySQL has no DROP COLUMN IF EXISTS.
    if ARCADEDB_ID_COLUMN in column_names(conn, "roms_facets"):
        op.drop_column("roms_facets", ARCADEDB_ID_COLUMN)
