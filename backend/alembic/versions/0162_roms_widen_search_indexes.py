"""Widen the roms indexes behind name-sorted range filters

A filter on release date, average rating or time to beat, sorted by name, read the
whole wide `roms` table, JSON metadata blobs and all: the indexes held the value but
not the sort key, so every candidate row was fetched to be sorted. At 100,000 ROMs on
MariaDB's defaults that was seconds to half a minute.

Each index now carries what the query reads, as 0107 did for the grouping window:

- `idx_roms_name_sort_key` gains `id`, `platform_id` and the three range columns, so
  a name sort over several platforms reads only the index.
- `idx_roms_sibling_cover` gains the three range columns, so a grouped filter reads
  only the index.
- The three value indexes gain `id` and `name_sort_key`, so a narrow range reads
  only its slice of the index.
- `idx_roms_platform_name_sort_key` gains `id` and the range columns, so a platform's
  filtered name sort reads only the index.
- `idx_roms_ra_id` gains `id` and `name_sort_key`, and a new `idx_roms_is_physical`
  leads with the flag, so those two filters read only their index.

`utils.roms_columns` declares the definitions, so a later rebuild of these generated
columns restores them instead of leaving MariaDB's narrowed copy behind.

Revision ID: 0162_roms_widen_search_indexes
Revises: 0161_save_channels
Create Date: 2026-12-01 00:00:00.000000

"""

from alembic import op

from utils.roms_columns import restore_generated_indexes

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


def upgrade() -> None:
    # Rebuilds each index that is missing or narrower than its declaration.
    restore_generated_indexes(op.get_bind(), widen_search_indexes=True)


def downgrade() -> None:
    for name in ADDED_INDEXES:
        op.drop_index(name, table_name="roms", if_exists=True)
    for name, columns in PREVIOUS_INDEXES.items():
        op.drop_index(name, table_name="roms", if_exists=True)
        op.create_index(name, "roms", columns, if_not_exists=True)
