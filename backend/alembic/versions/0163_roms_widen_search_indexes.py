"""Widen the roms indexes and copy the searched text into its own table

The wider indexes let name-sorted filters read only the index. A search term too
short for the FULLTEXT index is a LIKE over the name, filename and aliases, which
reads every `roms` row and its metadata blobs; the narrow `roms_search`
table holds the same text in a few MB. It is not `roms_facets`, which the filters
and visibility checks scan and which a wider row would push out of a small cache.

Revision ID: 0163_roms_widen_search_indexes
Revises: 0162_rom_sibling_groups
Create Date: 2026-12-01 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

from models.rom import SEARCH_MIRROR_COLLATION
from utils.database import SEARCH_TITLES_COLUMN, is_postgresql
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

SEARCH_TEXT_COLUMNS = ("name", "fs_name", SEARCH_TITLES_COLUMN)
TABLE = "roms_search"
_COLUMNS = ", ".join(SEARCH_TEXT_COLUMNS)
_MYSQL_TRIGGERS = {
    "roms_search_after_insert": "AFTER INSERT",
    "roms_search_after_update": "AFTER UPDATE",
}
_MYSQL_UPSERT = (
    f"INSERT INTO {TABLE} (rom_id, {_COLUMNS})\n"  # nosec B608
    f"VALUES (NEW.id, {', '.join(f'NEW.{column}' for column in SEARCH_TEXT_COLUMNS)})\n"
    "ON DUPLICATE KEY UPDATE "
    + ", ".join(f"{column} = VALUES({column})" for column in SEARCH_TEXT_COLUMNS)
)
_POSTGRES_SYNC_FN = f"""
CREATE OR REPLACE FUNCTION romm_sync_rom_search() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO {TABLE} (rom_id, {_COLUMNS})
    VALUES (NEW.id, {", ".join(f"NEW.{column}" for column in SEARCH_TEXT_COLUMNS)})
    ON CONFLICT (rom_id) DO UPDATE SET
        {", ".join(f"{column} = EXCLUDED.{column}" for column in SEARCH_TEXT_COLUMNS)};
    RETURN NULL;
END $$
"""  # nosec B608


def _mirror_search_text() -> None:
    """Create `roms_search`, fill it, and keep it in step with `roms`."""
    conn = op.get_bind()
    pg = is_postgresql(conn)
    # MariaDB's default collation makes LIKE about 20x slower than this one.
    collation = None if pg else SEARCH_MIRROR_COLLATION
    op.create_table(
        TABLE,
        sa.Column(
            "rom_id",
            sa.Integer(),
            sa.ForeignKey("roms.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("name", sa.String(length=350, collation=collation)),
        sa.Column("fs_name", sa.String(length=450, collation=collation)),
        sa.Column(SEARCH_TITLES_COLUMN, sa.Text(collation=collation)),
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
    # The anti-join fills only what a partial run left missing.
    op.execute(
        f"INSERT INTO {TABLE} (rom_id, {_COLUMNS}) SELECT id, {_COLUMNS} FROM roms "  # nosec B608
        f"WHERE id NOT IN (SELECT rom_id FROM {TABLE})"
    )
    if pg:
        op.execute(_POSTGRES_SYNC_FN)
        op.execute("DROP TRIGGER IF EXISTS roms_search_sync ON roms")
        op.execute(
            "CREATE TRIGGER roms_search_sync AFTER INSERT OR UPDATE ON roms "
            "FOR EACH ROW EXECUTE FUNCTION romm_sync_rom_search()"
        )
        return
    for name, timing in _MYSQL_TRIGGERS.items():
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
        op.execute(
            f"CREATE TRIGGER {name} {timing} ON roms\nFOR EACH ROW\n{_MYSQL_UPSERT}"
        )


def _drop_search_text_mirror() -> None:
    if is_postgresql(op.get_bind()):
        op.execute("DROP TRIGGER IF EXISTS roms_search_sync ON roms")
        op.execute("DROP FUNCTION IF EXISTS romm_sync_rom_search()")
    else:
        for name in _MYSQL_TRIGGERS:
            op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_table(TABLE, if_exists=True)


def upgrade() -> None:
    # Rebuilds each index that is missing or narrower than its declaration.
    conn = op.get_bind()
    restore_generated_indexes(conn, widen_search_indexes=True)
    _mirror_search_text()
    if not is_postgresql(conn):
        # A table bulk-filled by 0162 has no statistics, so the sibling lookup
        # starts at the wrong end of its self-join.
        op.execute("ANALYZE TABLE rom_sibling_groups")


def downgrade() -> None:
    _drop_search_text_mirror()
    for name in ADDED_INDEXES:
        op.drop_index(name, table_name="roms", if_exists=True)
    for name, columns in PREVIOUS_INDEXES.items():
        op.drop_index(name, table_name="roms", if_exists=True)
        op.create_index(name, "roms", columns, if_not_exists=True)
