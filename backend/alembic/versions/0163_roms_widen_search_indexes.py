"""Widen the roms indexes so name-sorted filters read only the index

Revision ID: 0163_roms_widen_search_indexes
Revises: 0162_rom_sibling_groups
Create Date: 2026-12-01 00:00:00.000000

"""

from alembic import op

from utils.database import is_postgresql
from utils.roms_columns import restore_generated_indexes

# revision identifiers, used by Alembic.
revision = "0163_roms_widen_search_indexes"
down_revision = "0162_rom_sibling_groups"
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


def upgrade() -> None:
    # Rebuilds each index that is missing or narrower than its declaration.
    conn = op.get_bind()
    restore_generated_indexes(conn, widen_search_indexes=True)
    if not is_postgresql(conn):
        # A table bulk-filled by 0162 has no statistics, so the sibling lookup
        # starts at the wrong end of its self-join.
        op.execute("ANALYZE TABLE rom_sibling_groups")


def downgrade() -> None:
    for name in ADDED_INDEXES:
        op.drop_index(name, table_name="roms", if_exists=True)
    for name, columns in PREVIOUS_INDEXES.items():
        op.drop_index(name, table_name="roms", if_exists=True)
        op.create_index(name, "roms", columns, if_not_exists=True)
