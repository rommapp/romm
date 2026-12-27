"""Record which provider's genres each ROM shows, so the metadata priority can pick it

Revision ID: 0178_genre_source
Revises: 0177_client_tokens_enabled
Create Date: 2026-12-27 00:00:00.000000

"""

from alembic import op

from utils.database import column_names, is_postgresql, is_sqlite
from utils.roms_columns import (
    GENRE_SOURCE_COLUMN,
    ROMS_METADATA_VIEW_COLUMNS,
    ensure_roms_columns,
    genre_columns,
    rebuild_generated_columns,
)

revision = "0178_genre_source"
down_revision = "0177_client_tokens_enabled"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ensure_roms_columns(op.get_bind())


def downgrade() -> None:
    conn = op.get_bind()
    present = GENRE_SOURCE_COLUMN in column_names(conn, "roms")

    # This write fires the triggers that mirror the genres into roms_facets,
    # which rebuilding a generated column does not.
    if present:
        op.execute(
            f"UPDATE roms SET {GENRE_SOURCE_COLUMN} = NULL "  # nosec B608
            f"WHERE {GENRE_SOURCE_COLUMN} IS NOT NULL"
        )
    # This also runs on a replay, since a run that died after the ALTER left no view.
    rebuild_generated_columns(
        conn,
        add=genre_columns(
            is_postgresql(conn), with_genre_source=False, sqlite=is_sqlite(conn)
        ),
        drop=[GENRE_SOURCE_COLUMN] if present else [],
        view_columns=ROMS_METADATA_VIEW_COLUMNS,
    )
