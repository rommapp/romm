"""Add GOG match id and metadata, and read GOG in the generated metadata columns

Revision ID: 0169_add_gog_metadata
Revises: 0168_rom_release_types
Create Date: 2026-12-03 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from utils.age_ratings import compute_min_age
from utils.database import MIN_AGE_COLUMN, CustomJSON, column_names, is_postgresql
from utils.roms_columns import (
    DROP_POSTGRES_GOG_AGE_RATINGS_FN,
    ROMS_METADATA_VIEW_COLUMNS,
    TAG_COLUMNS,
    ensure_roms_columns,
    gog_fed_columns,
    rebuild_generated_columns,
    store_fed_columns,
)

# revision identifiers, used by Alembic.
revision = "0169_add_gog_metadata"
down_revision = "0168_rom_release_types"
branch_labels = None
depends_on = None

# The columns the triggers mirror into roms_facets, as 0168 listed them.
_MIRRORED_COLUMNS_BEFORE = [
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
    *((facet, generated) for generated, facet in TAG_COLUMNS),
    (MIN_AGE_COLUMN, MIN_AGE_COLUMN),
    ("release_types", "release_types"),
]
_MIRRORED_COLUMNS_AFTER = _MIRRORED_COLUMNS_BEFORE + [("gog_id", "gog_id")]

_MYSQL_TRIGGERS = {
    "roms_facets_after_insert": "AFTER INSERT",
    "roms_facets_after_update": "AFTER UPDATE",
}

# The (column, key) pairs migration 0148 rates by, so the downgrade can re-rate without GOG.
_AGE_SOURCES = (
    ("manual_metadata", "age_ratings"),
    ("igdb_metadata", "age_ratings"),
    ("ss_metadata", "age_ratings"),
    ("launchbox_metadata", "esrb"),
    ("steam_metadata", "required_age"),
)
_BATCH_SIZE = 1000

_ROMS = sa.table(
    "roms",
    sa.column("id", sa.Integer()),
    sa.column("gog_id", sa.BigInteger()),
    sa.column(MIN_AGE_COLUMN, sa.Integer()),
    *(sa.column(column, CustomJSON()) for column, _ in _AGE_SOURCES),
)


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


def _rerate_without_gog(conn: sa.Connection) -> None:
    """Recompute each GOG-matched ROM's minimum age from the other ratings."""
    ratings = [_ROMS.c[column][key] for column, key in _AGE_SOURCES]
    last_id = 0
    while rows := conn.execute(
        sa.select(_ROMS.c.id, *ratings)
        .where(_ROMS.c.gog_id.is_not(None), _ROMS.c.id > last_id)
        .order_by(_ROMS.c.id)
        .limit(_BATCH_SIZE)
    ).all():
        ages = {
            rom_id: compute_min_age(
                {
                    column: {key: value}
                    for (column, key), value in zip(_AGE_SOURCES, values, strict=True)
                }
            )
            for rom_id, *values in rows
        }
        rated = {rom_id: age for rom_id, age in ages.items() if age is not None}
        unrated = [rom_id for rom_id, age in ages.items() if age is None]
        # Separate statements, since an all-NULL CASE types as text on PostgreSQL.
        if rated:
            conn.execute(
                sa.update(_ROMS)
                .where(_ROMS.c.id.in_(rated))
                .values({MIN_AGE_COLUMN: sa.case(rated, value=_ROMS.c.id)})
            )
        if unrated:
            conn.execute(
                sa.update(_ROMS)
                .where(_ROMS.c.id.in_(unrated))
                .values({MIN_AGE_COLUMN: None})
            )
        last_id = rows[-1][0]


def upgrade() -> None:
    conn = op.get_bind()

    ensure_roms_columns(conn)
    with op.batch_alter_table("roms", schema=None) as batch_op:
        batch_op.create_index(
            "idx_roms_gog_id", ["gog_id"], unique=False, if_not_exists=True
        )
    op.add_column(
        "roms_facets",
        sa.Column("gog_id", sa.BigInteger(), nullable=True),
        if_not_exists=True,
    )
    _rebuild_triggers(is_postgresql(conn), _MIRRORED_COLUMNS_AFTER)


def downgrade() -> None:
    conn = op.get_bind()
    pg = is_postgresql(conn)

    # Clear GOG with a real write so the triggers re-mirror roms_facets and the
    # virtual collections; rebuilding a generated column fires no trigger.
    present = column_names(conn, "roms")
    if {"gog_id", "gog_metadata"} <= present:
        _rerate_without_gog(conn)
        op.execute(
            "UPDATE roms SET gog_id = NULL, gog_metadata = NULL "
            "WHERE gog_id IS NOT NULL OR gog_metadata IS NOT NULL"
        )
    if "gog_metadata" in present:
        rebuild_generated_columns(
            conn,
            add=[
                *store_fed_columns(pg, with_steam=True, with_gog=False),
                *gog_fed_columns(pg, with_gog=False),
            ],
            drop=[],
            view_columns=ROMS_METADATA_VIEW_COLUMNS,
        )
    if pg:
        op.execute(DROP_POSTGRES_GOG_AGE_RATINGS_FN)

    _rebuild_triggers(pg, _MIRRORED_COLUMNS_BEFORE)
    with op.batch_alter_table("roms", schema=None) as batch_op:
        batch_op.drop_index("idx_roms_gog_id", if_exists=True)
    # MySQL has no DROP COLUMN IF EXISTS.
    if "gog_id" in column_names(conn, "roms_facets"):
        op.drop_column("roms_facets", "gog_id")
    for column in ("gog_metadata", "gog_id"):
        if column in column_names(conn, "roms"):
            op.drop_column("roms", column)
