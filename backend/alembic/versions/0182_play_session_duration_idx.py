"""Cover `duration_ms` in the play session index that playtime totals read

Revision ID: 0182_play_session_duration_idx
Revises: 0181_demoscene_identity_keys
Create Date: 2026-12-30 00:00:00.000000

"""

from alembic import op

revision = "0182_play_session_duration_idx"
down_revision = "0181_demoscene_identity_keys"
branch_labels = None
depends_on = None

OLD_INDEX = "ix_play_sessions_user_rom"
NEW_INDEX = "ix_play_sessions_user_rom_duration"


def upgrade() -> None:
    op.create_index(
        NEW_INDEX,
        "play_sessions",
        ["user_id", "rom_id", "duration_ms"],
        if_not_exists=True,
    )
    op.drop_index(OLD_INDEX, table_name="play_sessions", if_exists=True)


def downgrade() -> None:
    op.create_index(
        OLD_INDEX, "play_sessions", ["user_id", "rom_id"], if_not_exists=True
    )
    op.drop_index(NEW_INDEX, table_name="play_sessions", if_exists=True)
