"""Record which provider's genres each ROM shows, so the metadata priority can pick it

Existing ROMs keep a NULL source, which leaves their genres as they were until
a scan or an edit ranks their providers.

Revision ID: 0177_genre_source
Revises: 0176_sigil_save_keys
Create Date: 2026-12-27 00:00:00.000000

"""

from alembic import op

from utils.database import column_names, is_postgresql
from utils.roms_columns import (
    GENRE_SOURCE_COLUMN,
    ROMS_METADATA_VIEW_COLUMNS,
    ensure_roms_columns,
    genre_columns,
    rebuild_generated_columns,
)

revision = "0177_genre_source"
down_revision = "0176_sigil_save_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_roms_columns(op.get_bind())


def downgrade() -> None:
    conn = op.get_bind()
    if GENRE_SOURCE_COLUMN not in column_names(conn, "roms"):
        return

    # A real write, so the triggers re-mirror the genres into roms_facets;
    # rebuilding a generated column fires none.
    op.execute(
        f"UPDATE roms SET {GENRE_SOURCE_COLUMN} = NULL "  # nosec B608
        f"WHERE {GENRE_SOURCE_COLUMN} IS NOT NULL"
    )
    rebuild_generated_columns(
        conn,
        add=genre_columns(is_postgresql(conn), with_genre_source=False),
        drop=[GENRE_SOURCE_COLUMN],
        view_columns=ROMS_METADATA_VIEW_COLUMNS,
    )
