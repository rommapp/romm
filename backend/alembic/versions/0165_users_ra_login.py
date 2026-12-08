"""Store the user's sealed RetroAchievements login for streaming sessions

Revision ID: 0165_users_ra_login
Revises: 0164_player_count_unset
Create Date: 2026-12-05 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "0165_users_ra_login"
down_revision = "0164_player_count_unset"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Holds a utils.secret_box seal, so plain Text with no collation.
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("ra_login_sealed", sa.Text(), nullable=True),
            if_not_exists=True,
        )
    # A value from the old emulator-collect flow may be for an account the user
    # never linked in RomM, so every user links once again.
    op.execute(sa.text("UPDATE users SET ra_login_sealed = NULL"))


def downgrade() -> None:
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_column("ra_login_sealed", if_exists=True)
