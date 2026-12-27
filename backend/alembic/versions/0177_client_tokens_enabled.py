"""Let a client token be disabled without revoking it

Revision ID: 0177_client_tokens_enabled
Revises: 0176_sigil_save_keys
Create Date: 2026-12-27 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "0177_client_tokens_enabled"
down_revision = "0176_sigil_save_keys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("client_tokens", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
            if_not_exists=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("client_tokens", schema=None) as batch_op:
        batch_op.drop_column("enabled", if_exists=True)
