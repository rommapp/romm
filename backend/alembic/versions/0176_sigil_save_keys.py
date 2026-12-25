"""Store the N64 names, Xbox signature key and Sega disc header title sigil reads

Revision ID: 0176_sigil_save_keys
Revises: 0175_ifdb_metadata
Create Date: 2026-12-24 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "0176_sigil_save_keys"
down_revision = "0175_ifdb_metadata"
branch_labels = None
depends_on = None

COLUMNS = {
    "n64_sha256": 100,
    "n64_gopher64_name": 100,
    "xbox_signature_key": 100,
    "header_title": 128,
}


def upgrade() -> None:
    with op.batch_alter_table("rom_files", schema=None) as batch_op:
        for column, length in COLUMNS.items():
            batch_op.add_column(
                sa.Column(column, sa.String(length=length), nullable=True),
                if_not_exists=True,
            )


def downgrade() -> None:
    with op.batch_alter_table("rom_files", schema=None) as batch_op:
        for column in reversed(COLUMNS):
            batch_op.drop_column(column, if_exists=True)
