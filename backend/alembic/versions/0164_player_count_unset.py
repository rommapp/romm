"""Leave the player count unset when no provider reports one

Revision ID: 0164_player_count_unset
Revises: 0163_roms_widen_search_indexes
Create Date: 2026-12-07 00:00:00.000000

"""

from alembic import op

from utils.database import is_postgresql
from utils.roms_columns import (
    ROMS_METADATA_VIEW_COLUMNS,
    ensure_roms_columns,
    player_count_column,
    rebuild_generated_columns,
    refresh_facet_player_counts,
)

# revision identifiers, used by Alembic.
revision = "0164_player_count_unset"
down_revision = "0163_roms_widen_search_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    ensure_roms_columns(conn)
    # Refreshed again in case a run died between the rebuild and the refresh.
    refresh_facet_player_counts(conn)


def downgrade() -> None:
    conn = op.get_bind()
    rebuild_generated_columns(
        conn,
        add=[player_count_column(is_postgresql(conn), legacy=True)],
        drop=[],
        view_columns=ROMS_METADATA_VIEW_COLUMNS,
    )
    refresh_facet_player_counts(conn)
