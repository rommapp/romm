"""Leave the player count unset when no provider reports one

0098's `generated_player_count` skipped every source's "1" for a larger count,
then fell back to "1", so a game no provider rated read as single player. The
column now prefers the first count above one, then the first count at all, and
is NULL otherwise. See issue #5870.

The expression lives in `utils.roms_columns`, so a database still before 0108
rebuilds it in the table copy that revision shares.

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
    # Again here for a run that died between the rebuild and the refresh.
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
