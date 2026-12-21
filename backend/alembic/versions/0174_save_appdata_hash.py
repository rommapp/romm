"""Record the app data value a save was made with

Revision ID: 0174_save_appdata_hash
Revises: 0173_state_save_pairing
Create Date: 2026-12-21 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "0174_save_appdata_hash"
down_revision = "0173_state_save_pairing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("saves", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("appdata_hash", sa.String(length=32), nullable=True),
            if_not_exists=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("saves", schema=None) as batch_op:
        batch_op.drop_column("appdata_hash", if_exists=True)
