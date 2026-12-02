"""Widen the roms indexes and mirror the searched text into roms_facets

The wider indexes let name-sorted filters read only the index. A search term too
short for the FULLTEXT index is a LIKE over the name, filename and aliases, which
reads every `roms` row and its metadata blobs; the narrow `roms_facets` mirror
holds the same text in a few MB.

Revision ID: 0162_roms_widen_search_indexes
Revises: 0161_save_channels
Create Date: 2026-12-01 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from models.rom import SEARCH_MIRROR_COLLATION
from utils.database import SEARCH_TITLES_COLUMN, column_names, is_postgresql
from utils.roms_columns import TAG_COLUMNS, restore_generated_indexes

# revision identifiers, used by Alembic.
revision = "0162_roms_widen_search_indexes"
down_revision = "0161_save_channels"
branch_labels = None
depends_on = None

# What each index held before this revision.
PREVIOUS_INDEXES = {
    "idx_roms_name_sort_key": ["name_sort_key"],
    "idx_roms_sibling_cover": [
        "platform_id",
        "igdb_id",
        "moby_id",
        "ss_id",
        "launchbox_id",
        "ra_id",
        "hasheous_id",
        "tgdb_id",
        "flashpoint_id",
        "steam_id",
        "fs_name_no_ext",
        "generated_primary_region",
        "id",
    ],
    "idx_roms_generated_first_release_date": ["generated_first_release_date"],
    "idx_roms_generated_average_rating": ["generated_average_rating"],
    "idx_roms_hltb_main_story": ["generated_hltb_main_story"],
    "idx_roms_platform_name_sort_key": ["platform_id", "name_sort_key"],
    "idx_roms_ra_id": ["ra_id"],
}
# Added by this revision, so the downgrade only drops it.
ADDED_INDEXES = ["idx_roms_is_physical"]

SEARCH_TEXT_COLUMNS = ("name", "fs_name", SEARCH_TITLES_COLUMN)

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
    ("min_age", "min_age"),
] + [(facet, generated) for generated, facet in TAG_COLUMNS]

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


def _mirror_search_text() -> None:
    conn = op.get_bind()
    existing = column_names(conn, "roms_facets")
    # MariaDB's default collation makes LIKE about 20x slower than this one.
    collation = None if is_postgresql(conn) else SEARCH_MIRROR_COLLATION
    columns = {
        "name": sa.String(length=350, collation=collation),
        "fs_name": sa.String(length=450, collation=collation),
        SEARCH_TITLES_COLUMN: sa.Text(collation=collation),
    }
    with op.batch_alter_table("roms_facets") as batch_op:
        for column, column_type in columns.items():
            if column not in existing:
                batch_op.add_column(sa.Column(column, column_type))

    _rebuild_triggers(
        is_postgresql(conn),
        _BASE_MIRRORED_COLUMNS + [(column, column) for column in SEARCH_TEXT_COLUMNS],
    )

    assignments = ", ".join(
        f"f.{column} = r.{column}" for column in SEARCH_TEXT_COLUMNS
    )
    if is_postgresql(conn):
        assignments = ", ".join(
            f"{column} = r.{column}" for column in SEARCH_TEXT_COLUMNS
        )
        op.execute(
            f"UPDATE roms_facets f SET {assignments} FROM roms r WHERE f.rom_id = r.id"  # nosec B608
        )
    else:
        op.execute(
            f"UPDATE roms_facets f JOIN roms r ON f.rom_id = r.id SET {assignments}"  # nosec B608
        )


def _drop_search_text_mirror() -> None:
    conn = op.get_bind()
    _rebuild_triggers(is_postgresql(conn), _BASE_MIRRORED_COLUMNS)
    existing = column_names(conn, "roms_facets")
    with op.batch_alter_table("roms_facets") as batch_op:
        for column in SEARCH_TEXT_COLUMNS:
            if column in existing:
                batch_op.drop_column(column)


def upgrade() -> None:
    # Rebuilds each index that is missing or narrower than its declaration.
    restore_generated_indexes(op.get_bind(), widen_search_indexes=True)
    _mirror_search_text()


def downgrade() -> None:
    _drop_search_text_mirror()
    for name in ADDED_INDEXES:
        op.drop_index(name, table_name="roms", if_exists=True)
    for name, columns in PREVIOUS_INDEXES.items():
        op.drop_index(name, table_name="roms", if_exists=True)
        op.create_index(name, "roms", columns, if_not_exists=True)
