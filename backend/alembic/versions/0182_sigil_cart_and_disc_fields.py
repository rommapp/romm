"""Store the Genesis save RAM and disc numbers sigil reads

Revision ID: 0182_sigil_cart_and_disc_fields
Revises: 0181_demoscene_identity_keys
Create Date: 2026-12-31 00:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "0182_sigil_cart_and_disc_fields"
down_revision = "0181_demoscene_identity_keys"
branch_labels = None
depends_on = None

COLUMNS = {
    "genesis_ram_type": sa.BigInteger,
    "genesis_ram_start": sa.BigInteger,
    "genesis_ram_end": sa.BigInteger,
    "disc_number": sa.Integer,
    "disc_count": sa.Integer,
}


def upgrade() -> None:
    with op.batch_alter_table("rom_files", schema=None) as batch_op:
        for column, column_type in COLUMNS.items():
            batch_op.add_column(
                sa.Column(column, column_type(), nullable=True),
                if_not_exists=True,
            )


def downgrade() -> None:
    with op.batch_alter_table("rom_files", schema=None) as batch_op:
        for column in reversed(COLUMNS):
            batch_op.drop_column(column, if_exists=True)
